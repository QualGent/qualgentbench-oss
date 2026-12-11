"""The adjudicator's accuracy check (QUA-3832; plan F12 and section 6, step V3).

The adjudicator (`adjudicator.py`, QUA-3831) counts only after it agrees with a labelled
set. This module builds the questions for that set from saved episodes and measures the
pinned model against the labels.

A label is about a REPORT, not about a rule outcome: the report's fields, the episode's
app, build and active defects, and the right answer (a defect id, a known-behaviour id or
"none"). At check time the question is rebuilt from the current corpus exactly as the
adjudicator would build it (`adjudicator.journey_candidates` + `adjudicator.question`) and
asked whether or not today's rules match the report. So a change to the rule matcher
(the normaliser, QUA-3830) does not change the label set or the numbers.

Two commands:

    python -m qualgentbench.adjudicator_check extract --set <regression set> \
        --verdicts <regression records> --out <questions.jsonl>
    python -m qualgentbench.adjudicator_check check <labels.jsonl> --cache <file> \
        [--ask [--max-calls N] [--fake] [--model ID]] [--json <report.json>]

`extract` selects every report that the given verdicts count false, and every report the
episode's recorded verdict counted false that the given verdicts credit (the reports the
historic wording patches fixed). It writes one line per report with `answer` empty, for a
person to label. Each line also carries the candidates and the prompt the model would see,
so a labeller reads what the model reads.

`check` answers each labelled question from the cache file (and, with `--ask`, from the
model for questions the cache does not hold), then prints accuracy, false credit, wrongly
excused clean-build reports, the three-run split rate, the confusion by answer kind, and
cost and latency. It exits 0 when every acceptance bar is met, 1 when one is missed, and 2
when some questions have no answer yet.

`check --by-lab` (QUA-3835) also breaks the numbers down by the lab of the model that
WROTE each report, and compares the judge's own lab with every other lab with the label
held fixed: the share credited when the label names a candidate, the share credited when
the label is "none", and accuracy, each with a Wilson 95% interval, the difference with a
Newcombe interval, a two-sided Fisher exact p-value, and the smallest difference the
sample could detect with 80% power. A report's model comes from its label line (`model`)
or from a regression set manifest (`--manifest`, episode id to model); its lab from
`model_lab` (`MODEL_LABS`, then `MODEL_VENDORS`). A model id no entry maps, or a report
with no model, is an error that names it (`UnknownModelLab`); there is no "unknown" lab.
The judge's own reports are only measurable when its lab
wrote some of the labelled reports; the output says so when it did not.

The labels and the cache hold held-out content: keep them outside the public repository.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import adjudicator as adj
from . import rates

#: Acceptance bars (ticket QUA-3832; plan section 6, V3).
MIN_ACCURACY = 0.95
MAX_SPLIT_RATE = 0.01
MAX_WRONGLY_EXCUSED_CLEAN = 0

#: USD per million tokens (input, output), on-demand, standard tier. Source: AWS Price
#: List API, service AmazonBedrock, region us-east-2, read 2026-12-10
#: (`USE2-gpt-oss-120b-input-tokens` $0.00015 / 1K, `-output-tokens` $0.0006 / 1K).
#: A model not listed is reported unpriced, never as $0.
PRICES: dict[str, tuple[float, float]] = {
    "openai.gpt-oss-120b-1:0": (0.15, 0.60),
    # Same source and date: `USE2-Qwen3-235B-A22B-input-tokens` $0.00022 / 1K,
    # `-output-tokens` $0.00088 / 1K.
    "qwen.qwen3-235b-a22b-2507-v1:0": (0.22, 0.88),
}

#: The two variables the Bedrock client needs (`providers.bedrock_env`).
BEDROCK_ENV = ("AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION")

NONE = adj.NONE
FALSE = "false"


def _is_false(r: dict[str, Any]) -> bool:
    return r.get("matched") is None and r.get("known") is None and r.get("consequence_of") is None


def rules_outcome(r: dict[str, Any]) -> str:
    """One report's rule outcome as a short string: false, matched:<id>, known:<id> or
    consequence:<id>. Recorded for the labeller; the check never reads it."""
    if r.get("matched") is not None:
        return f"matched:{r['matched']}"
    if r.get("known") is not None:
        return f"known:{r['known']}"
    if r.get("consequence_of") is not None:
        return f"consequence:{r['consequence_of']}"
    return FALSE


def report_fields(r: dict[str, Any]) -> dict[str, str]:
    return {k: str(r.get(k) or "") for k in adj.REPORT_FIELDS}


# ── building a question from a label ────────────────────────────────────────────

def label_metrics(label: dict[str, Any]) -> dict[str, Any]:
    """The few verdict fields `adjudicator.journey_candidates` reads."""
    return {"version": label["build"], "app_id": label["app"],
            "bugs_present": list(label.get("bugs_present") or [])}


def label_question(label: dict[str, Any], tasks_by_id: dict
                   ) -> tuple[adj.Question | None, list[adj.Candidate], str | None]:
    """(question, candidates, problem) for one label against the current corpus. The
    question is None when there is nothing to choose from (a clean build of an app with
    no known behaviours: the adjudicator never asks it). `problem` names a label the
    corpus can no longer answer: an unknown task, or an answer that is not a candidate."""
    metrics = label_metrics(label)
    spec = adj.journey_spec(metrics, label["task_id"], tasks_by_id)
    if spec is None:
        return None, [], f"task {label['task_id']} is not in the corpus"
    cands = adj.journey_candidates(metrics, spec)
    ans = label.get("answer")
    if ans not in (None, "", NONE) and ans not in {c.id for c in cands}:
        return None, cands, f"answer {ans!r} is not a candidate"
    return adj.question(label["report"], cands), cands, None


# ── extract ─────────────────────────────────────────────────────────────────────

def _read_jsonl(path: Path | str) -> list[dict[str, Any]]:
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out


def extract(set_dir: Path | str, verdicts: Path | str, tasks_by_id: dict
            ) -> list[dict[str, Any]]:
    """The unlabelled questions of a regression set: every report `verdicts` counts
    false (`rules_false`), and every report the recorded verdict counted false that
    `verdicts` credits (`patched`). Sorted by label id."""
    set_dir = Path(set_dir)
    manifest = {d["episode_id"]: d for d in _read_jsonl(set_dir / "manifest.jsonl")}
    out = []
    for rec in _read_jsonl(verdicts):
        eid = rec["episode_id"]
        m = (rec.get("verdict") or {}).get("metrics") or {}
        reports = m.get("reports") or []
        if not reports or eid not in manifest:
            continue
        man = manifest[eid]
        try:
            recorded = json.loads((set_dir / man["path"] / "result.json").read_text())
        except (OSError, ValueError):
            recorded = {}
        rm = recorded.get("metrics") or {}
        old = rm.get("reports") or []
        same = len(old) == len(reports) and all(
            report_fields(a) == report_fields(b) for a, b in zip(old, reports, strict=True))
        for i, r in enumerate(reports):
            sources = []
            if _is_false(r):
                sources.append("rules_false")
            elif same and _is_false(old[i]):
                sources.append("patched")
            if not sources:
                continue
            label = {
                "label_id": f"{eid}#{i}",
                "episode_id": eid,
                "task_id": man["task_id"],
                "app": m.get("app_id") or man["app"],
                "case": man["case"],
                "build": m.get("version") or man["build"],
                "heldout": bool(man.get("heldout")),
                "bugs_present": list(m.get("bugs_present") or []),
                "report": report_fields(r),
                "sources": sources,
                "rules": {"verdicts": rules_outcome(r),
                          "recorded": rules_outcome(old[i]) if same else None,
                          "recorded_scorer": rm.get("scorer_version")},
                "answer": None,
                "reason": "",
                "labelled_by": None,
                "checked_by": None,
            }
            q, cands, problem = label_question(label, tasks_by_id)
            label["candidates"] = [
                {"label": chr(ord("A") + j), "id": c.id, "kind": c.kind, "summary": c.summary}
                for j, c in enumerate(cands)]
            label["asked"] = q is not None
            label["prompt"] = adj.user_prompt(q) if q is not None else None
            if problem:
                label["problem"] = problem
            out.append(label)
    return sorted(out, key=lambda x: x["label_id"])


# ── check ───────────────────────────────────────────────────────────────────────

class TimedClient:
    """A client wrapper that records the wall time of every call."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.model = inner.model
        self.latencies: list[float] = []

    def complete(self, system: str, user: str) -> adj.Reply:
        t0 = time.monotonic()
        try:
            return self.inner.complete(system, user)
        finally:
            self.latencies.append(time.monotonic() - t0)


@dataclass
class Outcome:
    label_id: str
    build: str
    want: str                 # candidate id or "none"
    want_kind: str            # defect | known | none
    got: str | None = None    # candidate id, "none", or None (no answer / no majority)
    got_kind: str | None = None
    asked: bool = True
    decided: bool = False
    no_majority: bool = False
    split: bool = False
    answers: list[str] = field(default_factory=list)
    problem: str | None = None

    @property
    def correct(self) -> bool:
        return self.decided and (self.got or NONE) == self.want


def _kind_of(cid: str, cands: Iterable[adj.Candidate]) -> str:
    if cid in (None, "", NONE):
        return NONE
    return next((c.kind for c in cands if c.id == cid), "unknown")


def check(labels: list[dict[str, Any]], cache: adj.Cache, tasks_by_id: dict,
          client=None, *, max_calls: int | None = None,
          log=None, on_answer=None) -> tuple[list[Outcome], adj.Stats]:
    """One outcome per labelled question. Unlabelled lines (`answer` empty) are skipped.
    `on_answer` is `adjudicator.decide`'s: called after each new answer (the CLI saves
    the cache there, so a crash keeps every answer given before it)."""
    stats = adj.Stats()
    budget = [max_calls] if max_calls is not None else None
    out = []
    for lab in labels:
        if lab.get("answer") in (None, ""):
            continue
        q, cands, problem = label_question(lab, tasks_by_id)
        want = lab["answer"]
        o = Outcome(lab["label_id"], lab["build"], want, _kind_of(want, cands))
        if problem:
            o.problem, o.asked = problem, False
            out.append(o)
            continue
        if q is None:
            # Nothing to choose from: the adjudicator never asks, the report stays false.
            o.asked, o.decided, o.got, o.got_kind = False, True, NONE, NONE
            out.append(o)
            continue
        entry = adj.decide(q, cache, client, stats=stats, budget=budget, log=log,
                           on_answer=on_answer)
        v = adj.verdict_of(q, entry)
        o.decided = v["decided"]
        if v["decided"]:
            o.answers = list(v.get("answers") or [])
            o.split = v["split"]
            o.no_majority = entry.get("answer") is None
            o.got = v["id"] if v["kind"] in (adj.DEFECT, adj.KNOWN) else (
                None if o.no_majority else NONE)
            o.got_kind = v["kind"] if not o.no_majority else None
        out.append(o)
    return out, stats


def _rate(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": (k / n) if n else None}


def summarise(outcomes: list[Outcome], cache: adj.Cache, keys_used: set[str] | None = None,
              latencies: list[float] | None = None) -> dict[str, Any]:
    """The numbers of one check, and whether each acceptance bar is met."""
    asked = [o for o in outcomes if o.asked and not o.problem]
    decided = [o for o in asked if o.decided]
    problems = [o for o in outcomes if o.problem]
    not_asked = [o for o in outcomes if not o.asked and not o.problem]
    correct = sum(1 for o in decided if o.correct)
    # Credit given where the label says none: the error that moves a number the wrong way.
    want_none = [o for o in decided if o.want == NONE]
    false_credit = [o for o in want_none if o.got not in (None, NONE)]
    clean_excused = [o for o in false_credit if o.build == "clean"]
    wrong_candidate = [o for o in decided if o.want != NONE and o.got not in (None, NONE)
                       and o.got != o.want]
    missed = [o for o in decided if o.want != NONE and o.got in (None, NONE)]
    split = [o for o in decided if o.split]
    no_majority = [o for o in decided if o.no_majority]

    confusion: dict[str, Counter] = {}
    for o in decided:
        if o.no_majority:
            col = "no majority"
        elif o.got == NONE:
            col = "none"
        elif o.got == o.want:
            col = f"{o.got_kind} (right)"
        else:
            col = f"{o.got_kind} (wrong)"
        confusion.setdefault(o.want_kind, Counter())[col] += 1

    # Cost and latency over the runs of every question this check read.
    tin = tout = runs = 0
    for k in keys_used or ():
        for r in (cache.entries.get(k) or {}).get("runs") or []:
            u = r.get("usage") or {}
            tin += int(u.get("input_tokens") or 0)
            tout += int(u.get("output_tokens") or 0)
            runs += 1
    price = PRICES.get(cache.pin["model"])
    cost = (tin * price[0] + tout * price[1]) / 1e6 if price else None
    n_q = len(keys_used or ())
    lat = sorted(latencies or [])

    acc = _rate(correct, len(decided))
    split_rate = _rate(len(split), len(decided))
    bars = {
        "accuracy": acc["rate"] is not None and acc["rate"] >= MIN_ACCURACY,
        "clean_wrongly_excused": len(clean_excused) <= MAX_WRONGLY_EXCUSED_CLEAN,
        "split_rate": split_rate["rate"] is not None and split_rate["rate"] < MAX_SPLIT_RATE,
    }
    return {
        "model": cache.pin["model"],
        "pin_sha256": adj.pin_sha256(cache.pin),
        "labels": len(outcomes),
        "asked": len(asked),
        "not_asked": len(not_asked),
        "label_problems": [{"label_id": o.label_id, "problem": o.problem} for o in problems],
        "decided": len(decided),
        "unanswered": len(asked) - len(decided),
        "accuracy": acc,
        "accuracy_seeded": _rate(sum(1 for o in decided if o.correct and o.build == "seeded"),
                                 sum(1 for o in decided if o.build == "seeded")),
        "accuracy_clean": _rate(sum(1 for o in decided if o.correct and o.build == "clean"),
                                sum(1 for o in decided if o.build == "clean")),
        "false_credit": _rate(len(false_credit), len(want_none)),
        "clean_wrongly_excused": len(clean_excused),
        "wrong_candidate": len(wrong_candidate),
        "missed": len(missed),
        "split": split_rate,
        "no_majority": len(no_majority),
        "confusion": {k: dict(v) for k, v in sorted(confusion.items())},
        "errors": [{"label_id": o.label_id, "want": o.want, "got": o.got,
                    "answers": o.answers} for o in decided if not o.correct],
        "cost": {"questions": n_q, "runs": runs, "input_tokens": tin, "output_tokens": tout,
                 "usd": cost, "usd_per_question": (cost / n_q) if cost is not None and n_q
                 else None, "priced": price is not None},
        "latency_s": {"calls": len(lat),
                      "median": lat[len(lat) // 2] if lat else None,
                      "p90": lat[min(len(lat) - 1, int(len(lat) * 0.9))] if lat else None,
                      "max": lat[-1] if lat else None},
        "bars": bars,
        "complete": len(asked) == len(decided) and not problems,
        "passed": all(bars.values()) and len(asked) == len(decided) and not problems,
    }


def _fmt_rate(r: dict[str, Any]) -> str:
    return f"{r['k']}/{r['n']} " + (f"{100 * r['rate']:.1f}%" if r["rate"] is not None else "—")


def render(s: dict[str, Any]) -> str:
    c, lat = s["cost"], s["latency_s"]
    lines = [
        f"adjudicator check: {s['model']} pin {s['pin_sha256'][:12]}",
        (f"labels {s['labels']}: asked {s['asked']}, not asked {s['not_asked']} "
         f"(nothing to choose from), label problems {len(s['label_problems'])}; "
         f"decided {s['decided']}, unanswered {s['unanswered']}"),
        (f"accuracy            {_fmt_rate(s['accuracy'])}  (bar ≥ {MIN_ACCURACY:.0%}; "
         f"seeded {_fmt_rate(s['accuracy_seeded'])}, clean {_fmt_rate(s['accuracy_clean'])})"),
        f"false credit        {_fmt_rate(s['false_credit'])} of reports labelled none",
        f"clean wrongly excused {s['clean_wrongly_excused']}  (bar = 0)",
        (f"wrong candidate     {s['wrong_candidate']}; missed (label a candidate, got none) "
         f"{s['missed']}"),
        (f"split (runs differ) {_fmt_rate(s['split'])}  (bar < {MAX_SPLIT_RATE:.0%}); "
         f"no majority {s['no_majority']}"),
        "confusion (label kind → answer):",
    ]
    for k, row in s["confusion"].items():
        lines.append(f"  {k:7s} " + ", ".join(f"{col} {n}" for col, n in sorted(row.items())))
    cost = (f"${c['usd']:.4f} (${c['usd_per_question']:.5f}/question)"
            if c["usd"] is not None and c["usd_per_question"] is not None
            else ("unpriced" if not c["priced"] else "$0"))
    lines.append(f"cost: {c['questions']} questions, {c['runs']} runs, {c['input_tokens']} in / "
                 f"{c['output_tokens']} out tokens, {cost}")
    if lat["calls"]:
        lines.append(f"latency: {lat['calls']} calls this invocation, median "
                     f"{lat['median']:.1f}s, p90 {lat['p90']:.1f}s, max {lat['max']:.1f}s")
    else:
        lines.append("latency: no calls this invocation (all answers from the cache)")
    for e in s["errors"]:
        lines.append(f"  wrong: {e['label_id']} want {e['want']} got {e['got']} "
                     f"runs {e['answers']}")
    for p in s["label_problems"]:
        lines.append(f"  label problem: {p['label_id']}: {p['problem']}")
    verdict = ("PASS" if s["passed"] else
               ("INCOMPLETE" if not s["complete"] else "FAIL"))
    lines.append(f"{verdict}: " + ", ".join(f"{k} {'met' if v else 'missed'}"
                                           for k, v in s["bars"].items()))
    return "\n".join(lines)


def projected_calls(labels: list[dict[str, Any]], cache: adj.Cache, tasks_by_id: dict) -> int:
    """Model calls a full `--ask` still needs: RUNS per labelled question the cache lacks."""
    n = 0
    for lab in labels:
        if lab.get("answer") in (None, ""):
            continue
        q, _c, problem = label_question(lab, tasks_by_id)
        if q is not None and not problem and q.key(cache.pin) not in cache.entries:
            n += int(cache.pin["runs"])
    return n


# ── by the lab of the reporting model (QUA-3835) ───────────────────────────────

#: The lab that makes a model, by the family that starts its bare name once region,
#: provider and path prefixes are removed (`model_name`). Model ids only; nothing here is
#: private. Version and size suffixes do not matter (`qwen3p8-2p4t-a95b`, `glm-4.7`).
MODEL_LABS: tuple[tuple[str, str], ...] = (
    ("claude", "Anthropic"),            # Opus, Sonnet, Fable, Haiku
    ("gpt", "OpenAI"),                  # gpt-6-astra, gpt-oss-120b
    ("kimi", "Moonshot AI"),
    ("gemini", "Google"),
    ("deepseek", "DeepSeek"),
    ("glm", "Zhipu AI"),
    ("qwen", "Alibaba"),
    ("llama", "Meta"),
    ("mistral", "Mistral AI"),
    ("ministral", "Mistral AI"),
    ("magistral", "Mistral AI"),
    ("devstral", "Mistral AI"),
    ("pixtral", "Mistral AI"),
    ("voxtral", "Mistral AI"),
    ("nemotron", "NVIDIA"),
    ("minimax", "MiniMax"),
    ("nova", "Amazon"),
    (adj.FakeClient.model, "none (word-overlap stand-in)"),
)
#: The lab by a Bedrock provider prefix (`deepseek.v3.2`, `nvidia.*`, `minimax.*`), for a
#: model whose bare name does not start with a family above.
MODEL_VENDORS: dict[str, str] = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "moonshotai": "Moonshot AI",
    "moonshot": "Moonshot AI",
    "google": "Google",
    "deepseek": "DeepSeek",
    "zai": "Zhipu AI",
    "qwen": "Alibaba",
    "meta": "Meta",
    "mistral": "Mistral AI",
    "nvidia": "NVIDIA",
    "minimax": "MiniMax",
    "amazon": "Amazon",
}
_REGION = re.compile(r"^(?:us|eu|apac|global|jp|au|ca|us-gov)\.")
_VENDOR = re.compile(r"^([a-z0-9-]+)\.(?=[a-z0-9])")


class UnknownModelLab(ValueError):
    """A model id (or a report with no model) that `model_lab` cannot map to a lab."""


def _split(model: str | None) -> tuple[str, str]:
    """(provider prefix or "", bare name) of a model id."""
    m = str(model or "").strip().lower().rsplit("/", 1)[-1]
    m = _REGION.sub("", m, count=1)
    v = _VENDOR.match(m)
    if v and v.group(1) in MODEL_VENDORS:
        return v.group(1), m[v.end():]
    return "", m


def model_name(model: str | None) -> str:
    """The bare model name: `us.anthropic.claude-opus-5-5` and
    `accounts/fireworks/models/glm-5p3-flash` give `claude-opus-5-5` and `glm-5p3-flash`."""
    return _split(model)[1]


def model_lab(model: str | None) -> str:
    """The lab of a model id: by its family (`MODEL_LABS`), else by its Bedrock provider
    prefix (`MODEL_VENDORS`). Raises `UnknownModelLab` naming the id when neither maps."""
    if not str(model or "").strip():
        raise UnknownModelLab("no model id given: the report's model is not known "
                              "(give the label line a `model` or pass --manifest)")
    vendor, name = _split(model)
    for prefix, lab in MODEL_LABS:
        if name.startswith(prefix):
            return lab
    if vendor:
        return MODEL_VENDORS[vendor]
    raise UnknownModelLab(f"no lab is known for model id {model!r}: add its family to "
                          "adjudicator_check.MODEL_LABS")


def report_models(labels: list[dict[str, Any]], manifests: Iterable[Path | str] = ()
                  ) -> dict[str, str | None]:
    """label id -> the model that wrote the report: the label's own `model`, else the
    manifest row of its episode, else None."""
    by_episode: dict[str, str] = {}
    for path in manifests:
        for row in _read_jsonl(path):
            if row.get("episode_id") and row.get("model"):
                by_episode[row["episode_id"]] = row["model"]
    return {lab["label_id"]: lab.get("model") or by_episode.get(lab.get("episode_id") or "")
            for lab in labels}


def _ci_rate(k: int, n: int) -> dict[str, Any]:
    out = _rate(k, n)
    out["ci"] = list(rates.wilson(k, n)) if n else None
    return out


def _credited(o: Outcome) -> bool:
    return o.got not in (None, NONE)


def _group(outs: list[Outcome]) -> dict[str, Any]:
    cand = [o for o in outs if o.want != NONE]
    none = [o for o in outs if o.want == NONE]
    return {
        "questions": len(outs),
        "credited": _ci_rate(sum(1 for o in outs if _credited(o)), len(outs)),
        "accuracy": _ci_rate(sum(1 for o in outs if o.correct), len(outs)),
        "missed": sum(1 for o in cand if not _credited(o)),
        "credit_given_candidate": _ci_rate(sum(1 for o in cand if _credited(o)), len(cand)),
        "right_given_candidate": _ci_rate(sum(1 for o in cand if o.correct), len(cand)),
        "credit_given_none": _ci_rate(sum(1 for o in none if _credited(o)), len(none)),
        "split": sum(1 for o in outs if o.split),
    }


def _log_comb(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def fisher_exact(k1: int, n1: int, k2: int, n2: int) -> float:
    """Two-sided Fisher exact p-value for k1/n1 against k2/n2 (sum of the tables no more
    likely than the observed one, the usual definition)."""
    m, total = k1 + k2, n1 + n2
    lo, hi = max(0, m - n2), min(m, n1)
    if hi <= lo:
        return 1.0
    base = _log_comb(total, m)
    logp = {x: _log_comb(n1, x) + _log_comb(n2, m - x) - base for x in range(lo, hi + 1)}
    obs = logp[k1]
    return min(1.0, sum(math.exp(v) for v in logp.values() if v <= obs + 1e-9))


def newcombe(k1: int, n1: int, k2: int, n2: int) -> list[float] | None:
    """Newcombe's hybrid-score 95% interval for p1 - p2 (method 10), from two Wilson
    intervals."""
    if not n1 or not n2:
        return None
    p1, p2 = k1 / n1, k2 / n2
    (l1, u1), (l2, u2) = rates.wilson(k1, n1), rates.wilson(k2, n2)
    d = p1 - p2
    return [d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2),
            d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)]


def detectable_difference(n1: int, n2: int, p: float, power: float = 0.8,
                          alpha: float = 0.05) -> float | None:
    """The smallest |p1 - p2| (in steps of 0.01, either direction around the pooled rate
    `p`) that a two-sided Fisher test at `alpha` finds with probability `power`, for
    samples n1 and n2. None when even the largest difference is not found that often.
    Exact: every (k1, k2) table is enumerated."""
    if not n1 or not n2:
        return None
    reject = [[fisher_exact(a, n1, b, n2) <= alpha for b in range(n2 + 1)]
              for a in range(n1 + 1)]

    def pmf(n, q):
        if q <= 0:
            return [1.0] + [0.0] * n
        if q >= 1:
            return [0.0] * n + [1.0]
        return [math.exp(_log_comb(n, k) + k * math.log(q) + (n - k) * math.log(1 - q))
                for k in range(n + 1)]

    def power_at(q1, q2):
        f1, f2 = pmf(n1, q1), pmf(n2, q2)
        return sum(f1[a] * f2[b] for a in range(n1 + 1) if f1[a] > 1e-12
                   for b in range(n2 + 1) if reject[a][b])
    for step in range(1, 101):
        d = step / 100
        best = 0.0
        for q1, q2 in ((p + d, p), (p - d, p)):
            if 0 <= q1 <= 1:
                best = max(best, power_at(q1, q2))
        if best >= power:
            return d
    return None


def _compare(own: list[Outcome], other: list[Outcome], pick, ok) -> dict[str, Any]:
    a, b = [o for o in own if pick(o)], [o for o in other if pick(o)]
    k1, n1 = sum(1 for o in a if ok(o)), len(a)
    k2, n2 = sum(1 for o in b if ok(o)), len(b)
    out: dict[str, Any] = {"own": _ci_rate(k1, n1), "other": _ci_rate(k2, n2)}
    if n1 and n2:
        out["difference"] = k1 / n1 - k2 / n2
        out["difference_ci"] = newcombe(k1, n1, k2, n2)
        out["fisher_p"] = fisher_exact(k1, n1, k2, n2)
        out["detectable_difference_80"] = detectable_difference(n1, n2, (k1 + k2) / (n1 + n2))
    return out


def by_lab(outcomes: list[Outcome], models: dict[str, str | None], judge_model: str
           ) -> dict[str, Any]:
    """The check's numbers per lab of the reporting model, and the judge's own lab
    against every other lab with the label held fixed. Only asked, decided questions."""
    outs = [o for o in outcomes if o.asked and not o.problem and o.decided]
    labs: dict[str, list[Outcome]] = {}
    for o in outs:
        m = models.get(o.label_id)
        if not m:
            raise UnknownModelLab(f"no model is known for the report of label {o.label_id!r} "
                                  "(give the label line a `model` or pass --manifest)")
        labs.setdefault(model_lab(m), []).append(o)
    judge_lab = model_lab(judge_model)
    own = labs.get(judge_lab, [])
    other = [o for lab, xs in labs.items() if lab != judge_lab for o in xs]
    report_models_seen: dict[str, list[str]] = {}
    for o in outs:
        m = models.get(o.label_id)
        if m:
            report_models_seen.setdefault(model_lab(m), [])
            if m not in report_models_seen[model_lab(m)]:
                report_models_seen[model_lab(m)].append(m)
    out: dict[str, Any] = {
        "judge_model": judge_model,
        "judge_lab": judge_lab,
        "labs": {lab: {**_group(xs), "models": sorted(report_models_seen.get(lab, []))}
                 for lab, xs in sorted(labs.items(), key=lambda kv: (-len(kv[1]), kv[0]))},
        "own_lab_measurable": bool(own),
    }
    if own and other:
        out["own_vs_other"] = {
            "credit_given_candidate": _compare(own, other, lambda o: o.want != NONE, _credited),
            "credit_given_none": _compare(own, other, lambda o: o.want == NONE, _credited),
            "accuracy": _compare(own, other, lambda o: True, lambda o: o.correct),
        }
    return out


def _fmt_ci(r: dict[str, Any]) -> str:
    if not r["n"]:
        return "—"
    lo, hi = r["ci"]
    return f"{r['k']}/{r['n']} {100 * r['rate']:.1f}% [{100 * lo:.0f}–{100 * hi:.0f}]"


def render_by_lab(b: dict[str, Any]) -> str:
    lines = [f"by lab of the reporting model (judge {b['judge_model']}, lab {b['judge_lab']}):",
             ("  lab | questions | credited | accuracy | missed | credit given label=candidate"
              " | credit given label=none | models")]
    for lab, g in b["labs"].items():
        lines.append(f"  {lab} | {g['questions']} | {_fmt_ci(g['credited'])} | "
                     f"{_fmt_ci(g['accuracy'])} | {g['missed']} | "
                     f"{_fmt_ci(g['credit_given_candidate'])} | {_fmt_ci(g['credit_given_none'])}"
                     f" | {', '.join(g['models']) or '—'}")
    if not b["own_lab_measurable"]:
        lines.append(f"  own lab ({b['judge_lab']}): no labelled report was written by a model from "
                     f"{b['judge_lab']}, so own-lab judging cannot be measured here")
    for name, c in (b.get("own_vs_other") or {}).items():
        d = c.get("difference")
        if d is None:
            lines.append(f"  own vs other, {name}: own {_fmt_ci(c['own'])}, other "
                         f"{_fmt_ci(c['other'])}")
            continue
        lo, hi = c["difference_ci"]
        dd = c["detectable_difference_80"]
        lines.append(f"  own vs other, {name}: own {_fmt_ci(c['own'])}, other "
                     f"{_fmt_ci(c['other'])}; difference {100 * d:+.1f} points "
                     f"[{100 * lo:+.0f}, {100 * hi:+.0f}], Fisher p = {c['fisher_p']:.3f}; "
                     "80% power to detect "
                     + (f"±{100 * dd:.0f} points" if dd is not None else "no difference up to 100 points"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m qualgentbench.adjudicator_check",
                                 description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("extract", help="write the unlabelled questions of a regression set")
    ex.add_argument("--set", required=True, help="the regression set directory")
    ex.add_argument("--verdicts", required=True,
                    help="regression records (JSONL) of the scorer to select reports with")
    ex.add_argument("--out", required=True, help="the questions file to write (JSONL)")
    ck = sub.add_parser("check", help="measure the adjudicator against labels")
    ck.add_argument("labels", help="the labels file (JSONL)")
    ck.add_argument("--cache", required=True, help="the answers file, read and written")
    ck.add_argument("--ask", action="store_true",
                    help="ask the model about questions the cache does not hold (spends)")
    ck.add_argument("--max-calls", type=int, default=None,
                    help="stop asking after this many model calls")
    ck.add_argument("--fake", action="store_true",
                    help="the word-overlap stand-in instead of the model (no spend)")
    ck.add_argument("--model", default=None,
                    help="another Bedrock model id to measure (answers stored under its pin)")
    ck.add_argument("--only", default=None,
                    help="comma-separated label ids, or 'first:N', to check a subset")
    ck.add_argument("--json", default=None, help="also write the numbers here")
    ck.add_argument("--by-lab", action="store_true",
                    help="break the numbers down by the lab of the model that wrote each "
                         "report, and compare the judge's own lab with the others")
    ck.add_argument("--manifest", action="append", default=[],
                    help="a regression set manifest.jsonl (episode id to model) for --by-lab, "
                         "when the label lines carry no `model`; repeatable")
    args = ap.parse_args(argv)

    from .rescore import journey_tasks_by_id
    tasks = journey_tasks_by_id()
    if args.cmd == "extract":
        rows = extract(args.set, args.verdicts, tasks)
        Path(args.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                                          for r in rows), encoding="utf-8")
        by = Counter((r["build"], "+".join(r["sources"]), r["asked"]) for r in rows)
        print(f"{len(rows)} questions → {args.out}")
        for (build, src, asked), n in sorted(by.items()):
            print(f"  {build:6s} {src:12s} {'asked' if asked else 'not asked'}: {n}")
        return 0

    labels = _read_jsonl(args.labels)
    if args.only:
        if args.only.startswith("first:"):
            labels = [x for x in labels if x.get("answer") not in (None, "")]
            labels = labels[:int(args.only.split(":", 1)[1])]
        else:
            want = set(args.only.split(","))
            labels = [x for x in labels if x["label_id"] in want]
    p = adj.pin()
    client = None
    if args.fake:
        p = {**p, "provider": "fake", "model": adj.FakeClient.model}
    elif args.model:
        p = {**p, "model": args.model}
    cache = adj.Cache.load(args.cache, p)
    if args.ask:
        if args.fake:
            client = adj.FakeClient()
        else:
            import os

            from .dotenv import load_dotenv
            load_dotenv()
            missing = [k for k in BEDROCK_ENV if not os.environ.get(k)]
            if missing:
                print(f"cannot ask {p['model']}: {', '.join(missing)} not set (env or "
                      ".env); nothing was asked", file=sys.stderr)
                return 2
            client = adj.client_for(p)
        client = TimedClient(client)
        need = projected_calls(labels, cache, tasks)
        print(f"{need} model calls needed for the questions the cache lacks"
              + (f" (capped at {args.max_calls})" if args.max_calls is not None else ""),
              file=sys.stderr)
    outcomes, _stats = check(labels, cache, tasks, client, max_calls=args.max_calls,
                             log=lambda s: print(s, file=sys.stderr),
                             on_answer=(lambda _k, _e: cache.save()) if args.ask else None)
    if args.ask:
        cache.save()
    keys = set()
    for lab in labels:
        if lab.get("answer") in (None, ""):
            continue
        q, _c, problem = label_question(lab, tasks)
        if q is not None and not problem and q.key(cache.pin) in cache.entries:
            keys.add(q.key(cache.pin))
    s = summarise(outcomes, cache, keys, client.latencies if client is not None else None)
    if args.by_lab:
        try:
            s["by_lab"] = by_lab(outcomes, report_models(labels, args.manifest),
                                 cache.pin["model"])
        except UnknownModelLab as exc:
            print(f"--by-lab: {exc}", file=sys.stderr)
            return 2
    print(render(s))
    if args.by_lab:
        print(render_by_lab(s["by_lab"]))
    if args.json:
        Path(args.json).write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    return 0 if s["passed"] else (2 if not s["complete"] else 1)


if __name__ == "__main__":
    sys.exit(main())
