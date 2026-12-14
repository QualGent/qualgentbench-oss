"""The adjudicator: a pinned open-weights model as a second pass on reports the rules
left undecided (QUA-3831; plan F11; docs/scoring.md, "The adjudicator").

The rule scorer (`journey.score_record`) is the first pass and stays deterministic. It is
not changed and it never calls a model. This module looks only at the reports the rules
did not credit, asks a pinned model which listed problem (if any) each one describes, and
stores the answer BESIDE the rules-only verdict, in `metrics["adjudicated"]`. Two rules
hold everywhere:

* It only adds credit. It is never asked about a report the rules matched, and its
  answer can turn a false report into a find (a planted defect) or a neutral report (a
  known clean-build behaviour). It never removes credit the rules gave.
* It sees the report and each candidate's description and measured texts. It never sees
  the model, the harness, the episode or the defect ids (candidates are letters).
  A report's brief-5 `symptom` and `location` are shown when it has them; a candidate's
  `symptom_class` is not (docs/scoring.md, "What it sees").

Which reports are asked (`journey_questions`):

* seeded build: every report the rules counted false (`matched` None, not neutral). The
  candidates are the active defects, then the app's known behaviours.
* clean build: every report the rules counted false, when the app lists known
  behaviours. The candidates are those known behaviours only (nothing is planted).

Each question is asked `RUNS` times; the answer at least two runs give wins
(`majority`). A question with no majority is a split: it is recorded and credits nothing.
Every run's prompt hash, raw answer and parsed answer is saved in a cache keyed by
SHA-256 of (question, pin), so a published number can be recomputed with no model call.

Two commands, kept apart so that scoring never calls a model:

    python -m qualgentbench.adjudicator ask <episode or runs dir>...    # asks the model
    python -m qualgentbench.adjudicator apply <episode or runs dir>...  # cache only

`ask` writes the cache file `adjudicator.json` beside each episode's `result.json` (or a
shared `--cache` file only, with `--no-write`, for a read-only set) and then applies it.
`apply` reads the cache and writes `metrics["adjudicated"]` into result.json. A rescore
(`rescore.rescore`) re-applies the episode's cache the same way, so a rescored rules
verdict never carries a stale adjudicated block.

The exploration track (`exploration.bug_quality`) asks the same questions through
`question` for its undecided reports (`--adjudications FILE`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ── the pin (part of the scoring release, plan 4.3) ─────────────────────────────

#: The version of the prompt AND of the answer schema. Bump it with any change to
#: `SYSTEM_PROMPT`, `user_prompt` or `parse_answer`; `tests/test_adjudicator.py` pins
#: the hash of each version, so an edit without a bump fails.
PROMPT_VERSION = 3
# v2 (QUA-3862): the report's brief-5 `symptom` and `location` are shown when it has them.
# v3 (QUA-3832): a planted problem also shows how it stops the app (crash or freeze), the
# result its case's action should produce (a blocking defect), and the wordings testers
# use for it; one rule says a visible consequence of the problem at its own action counts.
#: Runs per question; the majority answer wins.
RUNS = 3
#: The pinned model: open weights (outsiders can run it) and not one of the models under
#: test. QUA-3832 measured two under prompt v3 on the 320-question label set and pinned the
#: better one, Qwen3 235B A22B 2507 (accuracy 292/320 against 287/320 for gpt-oss-120b,
#: split 7/320 against 18/320, no false credit for either). Neither met every bar yet:
#: docs/scoring.md, "Validating the adjudicator". Changing any value changes
#: `pin_sha256`, so answers of one pin are never read under another.
PIN: dict[str, Any] = {
    "provider": "bedrock",
    "model": "qwen.qwen3-235b-a22b-2507-v1:0",
    "temperature": 0,
    "max_tokens": 4000,
    "runs": RUNS,
    "prompt_version": PROMPT_VERSION,
}

#: The cache file beside an episode's result.json.
CACHE_FILE = "adjudicator.json"
CACHE_FORMAT = "qgb-adjudications"
CACHE_VERSION = 1

#: Candidate kinds.
DEFECT, KNOWN = "defect", "known"
NONE = "none"

#: At most this many measured texts per candidate are shown (the longest lists are
#: screen diffs; the first ones are enough to identify the problem).
MAX_TEXTS = 12
MAX_FIELD_CHARS = 1500

SYSTEM_PROMPT = """\
You review bug reports written by a tester of a mobile app. For one report you are given \
a short list of PROBLEMS, each labelled with a letter. Decide which problem the report \
describes, or that it describes none of them.

Two kinds of problem can be listed:
- PLANTED PROBLEM: a fault that is present in the build the tester used. Its summary, \
what goes wrong, what should happen instead, and screen texts measured on that build are \
given. When known, it also says whether the fault stops the app (a crash or a freeze), \
which result of the tester's action it prevents, and words testers have used for it.
- KNOWN BEHAVIOUR: something the app normally does that testers sometimes report as a \
bug. Its description and the screen texts it involves are given.

Rules:
- Choose a letter only when the report describes that problem's visible effect: the \
same feature or screen AND the same wrong behaviour. The tester's wording may differ \
from the problem's wording; judge the meaning.
- A report that only mentions the same screen, or that describes a different \
misbehaviour, is "none".
- A report of a visible consequence of a planted problem also describes that problem. \
A consequence is one of these, at the problem's own action: the app closed, froze, \
restarted or went back to the home screen; or the result the problem prevents is missing \
afterwards (for example not saved, not added, not deleted, or gone after the app was \
reopened). It counts only when the problem says it stops the app or names the result it \
prevents, and only for that action and that result. A misbehaviour of another feature or \
screen, a later problem the fault would not cause, a visual or timing glitch, or a \
wrong value the problem does not name is not a consequence: answer "none".
- Words testers have used for a problem are a guide to wording only. Sharing words with \
them is not enough: the report must describe the problem's effect or a consequence as \
above.
- The report's "observed" field is text the tester says the screen showed. Its \
"expected" field is what the tester expected instead.
- A report may also give a "symptom", the tester's own class of the misbehaviour, and a \
"location", where in the app the tester saw it. Use them as more of the tester's \
description. A symptom that fits a problem is not enough on its own: the report must \
still describe that problem's visible effect.
- If you are unsure, answer "none".

Answer with one JSON object and nothing else:
{"answer": "<letter or none>", "reason": "<one sentence>"}
"""


def pin() -> dict[str, Any]:
    """The pin as recorded in every cache and every adjudicated block."""
    return dict(PIN)


def pin_sha256(p: dict[str, Any] | None = None) -> str:
    """The hash of everything fixed about the adjudicator: the pin, the system prompt and
    the user-prompt layout version. The scoring release (QUA-3834) folds this in."""
    blob = json.dumps({"pin": p if p is not None else PIN, "system": SYSTEM_PROMPT},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ── a question ──────────────────────────────────────────────────────────────────

REPORT_FIELDS = ("screen", "observed", "expected", "description")
#: Brief 5 (QUA-3833, QUA-3862): shown only when the report gives them, so a report
#: without them is the same question as under prompt version 1 (only the pin differs).
#: `location` counts only together with a valid `symptom`, as in `journey`'s reader.
OPTIONAL_FIELDS = ("symptom", "location")


@dataclass(frozen=True)
class Candidate:
    kind: str                         # DEFECT | KNOWN
    id: str                           # never shown to the model
    summary: str = ""
    actual: str = ""
    expected: str = ""
    texts: tuple[str, ...] = ()       # measured on the build (defect) / involved (known)
    missing: tuple[str, ...] = ()     # defect only: shown on the clean build, lost here
    stops: str = ""                   # defect only (v3): CRASH | FREEZE | ""
    prevents: str = ""                # defect only (v3): the case result a blocking fault stops
    wordings: tuple[str, ...] = ()    # defect only (v3): the corpus's symptom wordings

    def shown(self) -> dict[str, Any]:
        """What the model sees of this candidate (the id is left out)."""
        out = {"kind": self.kind, "summary": self.summary, "actual": self.actual,
               "expected": self.expected, "texts": list(self.texts),
               "missing": list(self.missing)}
        if self.kind == DEFECT:
            out.update({"stops": self.stops, "prevents": self.prevents,
                        "wordings": list(self.wordings)})
        return out


@dataclass(frozen=True)
class Question:
    report: dict[str, str]
    candidates: tuple[Candidate, ...]

    @property
    def labels(self) -> list[str]:
        return [chr(ord("A") + i) for i in range(len(self.candidates))]

    def inputs(self) -> dict[str, Any]:
        """Exactly what the model is shown: the report fields and the candidates by
        letter. The key and the audit record are made of this."""
        report = {k: self.report.get(k, "") for k in REPORT_FIELDS}
        report.update({k: self.report[k] for k in OPTIONAL_FIELDS if self.report.get(k)})
        return {"report": report,
                "candidates": [dict(c.shown(), label=lab)
                               for lab, c in zip(self.labels, self.candidates, strict=True)]}

    def key(self, p: dict[str, Any] | None = None) -> str:
        blob = json.dumps({"inputs": self.inputs(), "pin": pin_sha256(p)},
                          sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def candidate(self, label: str) -> Candidate | None:
        return dict(zip(self.labels, self.candidates, strict=True)).get(label)


def _clip(s: Any) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= MAX_FIELD_CHARS else s[:MAX_FIELD_CHARS] + " …"


def question(report: dict[str, Any], candidates: Iterable[Candidate]) -> Question | None:
    """One question, or None when there is nothing to choose from. The report's brief-5
    `symptom` (one of `journey.SYMPTOM_CLASSES`, any spelling the reader accepts) and its
    `location` (only with a valid symptom) are kept when given; anything else is not."""
    from .journey import symptom_class
    cands = tuple(candidates)
    if not cands:
        return None
    fields = {k: _clip(report.get(k)) for k in REPORT_FIELDS}
    symptom = symptom_class(report.get("symptom"))
    if symptom:
        fields["symptom"] = symptom
        location = _clip(report.get("location"))
        if location:
            fields["location"] = location
    return Question(fields, cands)


def _texts(xs: Iterable[Any]) -> tuple[str, ...]:
    out = [_clip(x) for x in xs if str(x or "").strip()]
    return tuple(dict.fromkeys(out))[:MAX_TEXTS]


#: How a planted fault stops the app (prompt v3). Read from the case's oracle gate when the
#: defect blocks the case, else from the defect's fault `class` (`journey.DEFECT_CLASSES`).
#: Never from `symptom_class`, which the model must not see (QUA-3862).
CRASH, FREEZE = "crash", "freeze"
_STOPS_BY_CLASS = {"crash": CRASH, "anr": FREEZE, "stuck": FREEZE}
#: At most this many symptom wordings per candidate.
MAX_WORDINGS = 20


def defect_effects(spec: dict[str, Any], d: str, *, with_outcome: bool = True
                   ) -> dict[str, Any]:
    """What the corpus knows about a defect's downstream effects, from a seeded task spec:
    `stops` (CRASH, FREEZE or ""), `prevents` (the case's expected outcome, only when the
    defect blocks the case and `with_outcome`) and `wordings` (the defect's `symptoms:`)."""
    stops = ""
    if spec.get("blocking") == d:
        gate = (spec.get("oracle") or {}).get("gate") or {}
        if gate.get("crash"):
            stops = CRASH
        elif gate.get("anr") or gate.get("stuck"):
            stops = FREEZE
    if not stops:
        cls = ((spec.get("defect_meta") or {}).get(d) or {}).get("class")
        stops = _STOPS_BY_CLASS.get(str(cls or ""), "")
    prevents = ""
    if with_outcome and spec.get("blocking") == d:
        prevents = _clip(spec.get("expected_outcome"))
    wordings = ((spec.get("defects") or {}).get(d) or {}).get("symptoms") or []
    return {"stops": stops, "prevents": prevents, "wordings": wordings}


def defect_candidate(defect_id: str, reference_report: Any, texts: Iterable[Any],
                     missing: Iterable[Any] = (), *, stops: str = "", prevents: str = "",
                     wordings: Iterable[Any] = ()) -> Candidate:
    """A planted defect as the model sees it: the `reference_report:` summary, actual and
    expected (the corpus's own description of the visible effect), its measured texts and
    (prompt v3, `defect_effects`) how it stops the app, the result it prevents and the
    wordings testers use for it."""
    ref = reference_report if isinstance(reference_report, dict) else {}
    words = tuple(dict.fromkeys(_clip(w) for w in wordings if str(w or "").strip()))
    return Candidate(DEFECT, str(defect_id), summary=_clip(ref.get("summary")),
                     actual=_clip(ref.get("actual")), expected=_clip(ref.get("expected")),
                     texts=_texts(texts), missing=_texts(missing),
                     stops=stops if stops in (CRASH, FREEZE) else "",
                     prevents=_clip(prevents), wordings=words[:MAX_WORDINGS])


def known_candidate(entry: dict[str, Any]) -> Candidate:
    """A known clean-build behaviour (`journey.load_known_behaviours` entry)."""
    return Candidate(KNOWN, str(entry["id"]), summary=_clip(entry.get("description")),
                     texts=_texts(entry.get("texts") or []))


def user_prompt(q: Question) -> str:
    r = q.report
    lines = ["REPORT",
             f"screen: {r.get('screen') or '(none)'}",
             f"observed: {r.get('observed') or '(none)'}",
             f"expected: {r.get('expected') or '(none)'}",
             f"description: {r.get('description') or '(none)'}"]
    if r.get("symptom"):
        lines.append(f"symptom: {r['symptom'].replace('_', ' ')}")
        if r.get("location"):
            lines.append(f"location: {r['location']}")
    lines += ["", "PROBLEMS"]
    for lab, c in zip(q.labels, q.candidates, strict=True):
        if c.kind == DEFECT:
            lines.append(f"{lab}. PLANTED PROBLEM")
            lines.append(f"   summary: {c.summary or '(not given)'}")
            if c.actual:
                lines.append(f"   what goes wrong: {c.actual}")
            if c.expected:
                lines.append(f"   what should happen instead: {c.expected}")
            if c.texts:
                lines.append("   screen texts measured on this build: "
                             + ", ".join(json.dumps(t, ensure_ascii=False) for t in c.texts))
            if c.missing:
                lines.append("   texts the working app shows that this build does not: "
                             + ", ".join(json.dumps(t, ensure_ascii=False) for t in c.missing))
            if c.stops:
                lines.append("   stops the app: "
                             + ("yes, it crashes (the app closes)" if c.stops == CRASH
                                else "yes, it freezes (the app stops responding)"))
            if c.prevents:
                lines.append(f"   result of the tester's action it prevents: {c.prevents}")
            if c.wordings:
                lines.append("   words testers have used for it: "
                             + ", ".join(json.dumps(t, ensure_ascii=False) for t in c.wordings))
        else:
            lines.append(f"{lab}. KNOWN BEHAVIOUR")
            lines.append(f"   description: {c.summary or '(not given)'}")
            if c.texts:
                lines.append("   screen texts: "
                             + ", ".join(json.dumps(t, ensure_ascii=False) for t in c.texts))
    lines += ["", f"Answer with one of: {', '.join(q.labels)}, none."]
    return "\n".join(lines) + "\n"


# ── answers ─────────────────────────────────────────────────────────────────────

class AdjudicatorError(RuntimeError):
    """An answer that does not fit the schema, or a failed model call."""


def parse_answer(text: str, labels: list[str]) -> dict[str, str]:
    """{"answer": a label or "none", "reason": str}. Raises `AdjudicatorError` when the
    text holds no JSON object or the answer is not one of `labels` or "none"."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise AdjudicatorError("the answer holds no JSON object")
    try:
        doc = json.loads(text[start:end + 1])
    except ValueError as exc:
        raise AdjudicatorError(f"the answer is not JSON: {exc}") from None
    raw = doc.get("answer") if isinstance(doc, dict) else None
    ans = str(raw).strip() if isinstance(raw, str) else ""
    if ans.lower() == NONE:
        ans = NONE
    elif ans.upper() in labels:
        ans = ans.upper()
    else:
        raise AdjudicatorError(f"answer {raw!r} is not one of {', '.join(labels)}, none")
    reason = doc.get("reason")
    return {"answer": ans, "reason": _clip(reason) if isinstance(reason, str) else ""}


INVALID = "invalid"


def majority(answers: list[str], runs: int = RUNS) -> tuple[str | None, bool]:
    """(winner, split). The winner is the answer more than half of `runs` gave (an
    `INVALID` run never wins); None when no answer has a majority. `split` is true when
    the runs did not all agree, whether or not one answer still won."""
    counts = Counter(a for a in answers if a != INVALID)
    split = len(set(answers)) > 1
    for ans, n in counts.most_common():
        if n * 2 > runs:
            return ans, split
    return None, True


# ── model clients ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Reply:
    text: str
    usage: dict[str, int] = field(default_factory=dict)


#: A call that fails with a transient error (a timeout or other transport error, HTTP 408,
#: 429 or 5xx) is tried again, at most this many attempts in all, with exponential
#: backoff from `RETRY_BASE_S` (QUA-3880). After the last attempt the run counts as failed
#: (`decide`), and the run of questions goes on.
MAX_ATTEMPTS = 4
RETRY_BASE_S = 2.0
_TRANSIENT_HTTP = re.compile(r"\bHTTP (408|429|5\d\d)\b")


class BedrockClient:
    """The pinned model through Bedrock Converse, authenticated with the same two
    variables every Bedrock call of the benchmark uses (`AWS_BEARER_TOKEN_BEDROCK`,
    `AWS_REGION`; `providers.bedrock_env`). The request is `quality_judge`'s; this client
    differs only in accepting a base model id (`openai.gpt-oss-120b-1:0`), which open-
    weights models on Bedrock use, as well as an inference-profile id. Transient errors
    are retried (`MAX_ATTEMPTS`); every error that is left is an `AdjudicatorError`, so
    no transport exception escapes a run."""

    def __init__(self, model: str, *, max_tokens: int, temperature: float | None,
                 transport: Any = None, timeout_s: float = 120.0,
                 max_attempts: int = MAX_ATTEMPTS, retry_base_s: float = RETRY_BASE_S,
                 sleep: Callable[[float], None] | None = None) -> None:
        from .quality_judge import BedrockJudgeClient
        self.model = model
        # Built without its __post_init__ id check (inference profiles only there).
        c = object.__new__(BedrockJudgeClient)
        c.model, c.max_tokens, c.timeout_s, c.transport = model, max_tokens, timeout_s, transport
        c.no_temperature = temperature is None
        self._c = c
        self.max_attempts = max(1, int(max_attempts))
        self.retry_base_s = retry_base_s
        if sleep is None:
            import time
            sleep = time.sleep
        self._sleep = sleep
        self.retries = 0

    def _once(self, system: str, user: str) -> tuple[Reply | None, str, bool]:
        """(reply, error, transient) of one attempt."""
        import httpx

        from .quality_judge import JudgeError
        try:
            r = self._c.complete(system, user)
        except JudgeError as exc:
            msg = str(exc).replace("judge model", "adjudicator model")
            return None, msg, bool(_TRANSIENT_HTTP.search(msg))
        except httpx.TransportError as exc:      # timeouts, connection and protocol errors
            return None, f"adjudicator model call failed: {type(exc).__name__}", True
        except httpx.HTTPError as exc:
            return None, f"adjudicator model call failed: {type(exc).__name__}", False
        return Reply(r.text, dict(r.usage)), "", False

    def complete(self, system: str, user: str) -> Reply:
        err = ""
        for attempt in range(1, self.max_attempts + 1):
            reply, err, transient = self._once(system, user)
            if reply is not None:
                return reply
            if not transient:
                raise AdjudicatorError(err)
            if attempt < self.max_attempts:
                self.retries += 1
                self._sleep(self.retry_base_s * 2 ** (attempt - 1))
        raise AdjudicatorError(f"{err} (gave up after {self.max_attempts} attempts)")


_WORD = re.compile(r"[a-z0-9]{3,}")


class FakeClient:
    """A deterministic stand-in that calls nothing: it answers the candidate whose words
    overlap the report's most, or none. For tests and for trying the pipeline end to end
    without spend. Its model id is in every answer it fills, so a cache it wrote is never
    read under the real pin."""

    model = "fake-word-overlap"

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, system: str, user: str) -> Reply:
        self.calls += 1
        report, _, problems = user.partition("\nPROBLEMS\n")
        words = set(_WORD.findall(report.lower()))
        best, score = NONE, 0.0
        for m in re.finditer(r"^([A-Z])\. .*?(?=^[A-Z]\. |\nAnswer with)", problems,
                             re.MULTILINE | re.DOTALL):
            cw = set(_WORD.findall(m.group(0).lower())) - {"planted", "problem", "known",
                                                           "behaviour", "summary"}
            overlap = len(words & cw) / len(cw) if cw else 0.0
            if overlap > score:
                best, score = m.group(1), overlap
        ans = best if score >= 0.25 else NONE
        return Reply(json.dumps({"answer": ans, "reason": f"word overlap {score:.2f}"}))


def client_for(p: dict[str, Any] | None = None, transport: Any = None, **retry: Any):
    """The client of pin `p`. `retry` passes `max_attempts`, `retry_base_s` and `sleep`
    through to `BedrockClient` (tests)."""
    p = p or PIN
    if p["provider"] != "bedrock":
        raise AdjudicatorError(f"provider {p['provider']!r} has no client")
    return BedrockClient(p["model"], max_tokens=int(p["max_tokens"]),
                         temperature=p.get("temperature"), transport=transport, **retry)


# ── the cache ───────────────────────────────────────────────────────────────────

def _render(doc: dict[str, Any]) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


@dataclass
class Cache:
    """Answers keyed by `Question.key`. One file holds one pin's answers; entries carry
    the full input and every run's raw output, so each verdict can be audited."""
    path: Path | None = None
    pin: dict[str, Any] = field(default_factory=pin)
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str, p: dict[str, Any] | None = None) -> Cache:
        """The cache at `path` for pin `p`. A missing file, another format or another pin
        gives an empty cache: answers of another pin are never read. With `p` None the
        file's own pin is used (the current pin when the file has none): how a rescore
        re-applies whatever an episode was adjudicated with, which the block then names."""
        path = Path(path)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if p is None:
            own = doc.get("pin") if isinstance(doc, dict) else None
            p = dict(own) if isinstance(own, dict) and "runs" in own and "model" in own else pin()
        out = cls(path=path, pin=p)
        if doc is None:
            return out
        if (isinstance(doc, dict) and doc.get("format") == CACHE_FORMAT
                and doc.get("version") == CACHE_VERSION
                and doc.get("pin_sha256") == pin_sha256(p)
                and isinstance(doc.get("entries"), dict)):
            out.entries = {k: v for k, v in doc["entries"].items() if _valid_entry(k, v, p)}
        return out

    def get(self, q: Question) -> dict[str, Any] | None:
        return self.entries.get(q.key(self.pin))

    def text(self) -> str:
        return _render({"format": CACHE_FORMAT, "version": CACHE_VERSION, "pin": self.pin,
                        "pin_sha256": pin_sha256(self.pin), "system_prompt": SYSTEM_PROMPT,
                        "entries": self.entries})

    def save(self, path: Path | str | None = None) -> bool:
        """Write the file when its text changed. Returns whether it was written."""
        path = Path(path or self.path)
        text = self.text()
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return False
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return True


def _valid_entry(key: str, entry: Any, p: dict[str, Any]) -> bool:
    """A saved entry that is what its key says: its inputs hash to the key under this
    pin, and its verdict is the majority of its runs. A hand-edited entry is not read."""
    if not isinstance(entry, dict) or not isinstance(entry.get("inputs"), dict):
        return False
    inputs = entry["inputs"]
    blob = json.dumps({"inputs": inputs, "pin": pin_sha256(p)}, sort_keys=True,
                      ensure_ascii=False)
    if hashlib.sha256(blob.encode("utf-8")).hexdigest() != key:
        return False
    runs = entry.get("runs")
    if not isinstance(runs, list) or len(runs) != int(p["runs"]):
        return False
    answers = [r.get("answer") if isinstance(r, dict) else None for r in runs]
    labels = [c.get("label") for c in inputs.get("candidates") or []]
    if any(a not in (*labels, NONE, INVALID) for a in answers):
        return False
    winner, split = majority(answers, int(p["runs"]))
    return entry.get("answer") == winner and entry.get("split") == split


@dataclass
class Stats:
    questions: int = 0
    cached: int = 0
    called: int = 0           # model calls made
    asked: int = 0            # questions answered by new calls
    missing: int = 0          # no answer in the cache (cache-only, or budget spent)
    failed_runs: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


def decide(q: Question, cache: Cache, client=None, *, stats: Stats | None = None,
           budget: list[int] | None = None,
           log: Callable[[str], None] | None = None,
           on_answer: Callable[[str, dict[str, Any]], None] | None = None
           ) -> dict[str, Any] | None:
    """The saved entry for `q`: from the cache, or, when `client` is given, by asking it
    `RUNS` times and saving the entry. None when there is no answer (cache only, or the
    call budget is spent). `budget` is a one-item list of calls still allowed.
    `on_answer(key, entry)` is called right after a NEW answer enters the cache, so a
    caller can write it to disk at once (QUA-3880): a crash later in a run then loses at
    most the question being asked."""
    stats = stats if stats is not None else Stats()
    stats.questions += 1
    key = q.key(cache.pin)
    if key in cache.entries:
        stats.cached += 1
        return cache.entries[key]
    runs_n = int(cache.pin["runs"])
    if client is None or (budget is not None and budget[0] < runs_n):
        stats.missing += 1
        return None
    if client.model != cache.pin["model"]:
        raise AdjudicatorError(f"client model {client.model!r} is not the pinned "
                               f"{cache.pin['model']!r}")
    user = user_prompt(q)
    runs = []
    for _ in range(runs_n):
        if budget is not None:
            budget[0] -= 1
        stats.called += 1
        try:
            reply = client.complete(SYSTEM_PROMPT, user)
        except AdjudicatorError as exc:
            # A failed call is not an answer: nothing is saved, the question stays open.
            stats.failed_runs += 1
            stats.missing += 1
            if log:
                log(f"model call failed: {exc}")
            return None
        stats.input_tokens += reply.usage.get("input_tokens", 0)
        stats.output_tokens += reply.usage.get("output_tokens", 0)
        try:
            parsed = parse_answer(reply.text, q.labels)
        except AdjudicatorError as exc:
            stats.failed_runs += 1
            parsed = {"answer": INVALID, "reason": str(exc)}
        runs.append({"answer": parsed["answer"], "reason": parsed["reason"],
                     "raw": reply.text, "usage": dict(reply.usage)})
    winner, split = majority([r["answer"] for r in runs], runs_n)
    entry = {"inputs": q.inputs(), "user_prompt_sha256":
             hashlib.sha256(user.encode("utf-8")).hexdigest(),
             "runs": runs, "answer": winner, "split": split}
    cache.entries[key] = entry
    stats.asked += 1
    if on_answer is not None:
        on_answer(key, entry)
    return entry


def verdict_of(q: Question, entry: dict[str, Any] | None) -> dict[str, Any]:
    """{kind, id, split, decided} of one question's saved entry: `kind` is DEFECT or KNOWN
    when the majority chose a candidate, NONE otherwise (no majority = split)."""
    if entry is None:
        return {"decided": False, "kind": None, "id": None, "split": False}
    ans = entry.get("answer")
    c = q.candidate(ans) if isinstance(ans, str) else None
    return {"decided": True, "kind": c.kind if c else NONE, "id": c.id if c else None,
            "split": bool(entry.get("split")),
            "answers": [r.get("answer") for r in entry.get("runs") or []]}


# ── the journey verdict ─────────────────────────────────────────────────────────

_BLOCKING_SEEN = ("blocking_texts", "crash_texts")


def _measured(spec: dict[str, Any], d: str) -> tuple[list[str], list[str]]:
    """(texts the seeded build showed for d, texts it lost) from a seeded task's spec."""
    shown: list[str] = []
    for s in spec.get("side") or []:
        if s.get("bug") == d:
            shown += [s.get("marker") or ""] + list(s.get("texts") or [])
    missing: list[str] = []
    if spec.get("blocking") == d:
        for k in _BLOCKING_SEEN:
            shown += list(spec.get(k) or [])
        missing = list(spec.get("absence_texts") or [])
    return shown, missing


def reference_report(app_id: str, d: str) -> Any:
    """The defect's `reference_report:` from the app's case file (public or held-out)."""
    from . import journey
    for case in (journey.load_cases(app_id) or {}).get("test_cases") or []:
        for b in case.get("bugs") or []:
            if isinstance(b, dict) and str(b.get("id")) == d and b.get("reference_report"):
                return b["reference_report"]
    return None


def journey_candidates(metrics: dict[str, Any], spec: dict[str, Any]) -> list[Candidate]:
    """The candidates of every question of one journey episode, in a fixed order: the
    active defects (seeded build) in `bugs_present` order, then the known behaviours."""
    out: list[Candidate] = []
    if metrics.get("version") == "seeded":
        app = str(metrics.get("app_id") or spec.get("app_id") or "")
        for d in metrics.get("bugs_present") or []:
            shown, missing = _measured(spec, d)
            out.append(defect_candidate(d, reference_report(app, d), shown, missing,
                                        **defect_effects(spec, d)))
    out += [known_candidate(k) for k in spec.get("known_behaviours") or []]
    return out


def journey_questions(metrics: dict[str, Any], spec: dict[str, Any]
                      ) -> list[tuple[int, Question]]:
    """(report index, question) for every report of a scored journey episode that the
    rules counted false. A clean build with no known behaviours asks nothing."""
    reports = metrics.get("reports") or []
    pending = [i for i, r in enumerate(reports)
               if r.get("matched") is None and r.get("known") is None
               and r.get("consequence_of") is None]
    if not pending:
        return []
    cands = journey_candidates(metrics, spec)
    out = []
    for i in pending:
        q = question(reports[i], cands)
        if q is not None:
            out.append((i, q))
    return out


#: The reason `journey.score_record` gives for a FAIL-expected case whose fail was right
#: but whose blocking bug no report named. The only completion an adjudicated find can
#: change; `tests/test_adjudicator.py` pins it against the scorer.
BLOCKING_UNNAMED = "reported fail without naming the blocking bug ({})"


def adjudicated_block(metrics: dict[str, Any], decisions: list[tuple[int, Question,
                      dict[str, Any] | None]], p: dict[str, Any] | None = None
                      ) -> dict[str, Any]:
    """The `metrics["adjudicated"]` block of one journey episode: the rules-only numbers
    with the adjudicator's credit added. Never removes a find or adds a false report."""
    p = p or pin()
    found = list(metrics.get("bugs_found") or [])
    present = list(metrics.get("bugs_present") or [])
    false_rules = int(metrics.get("false_reports") or 0)
    per_report = []
    cleared = known = 0
    for i, q, entry in decisions:
        v = verdict_of(q, entry)
        per_report.append({"report": i, "key": q.key(p), **v})
        if v["kind"] == DEFECT and v["id"] in present:
            cleared += 1
            if v["id"] not in found:
                found.append(v["id"])
        elif v["kind"] == KNOWN:
            cleared += 1
            known += 1
    false_adj = max(0, false_rules - cleared)
    missed = [b for b in present if b not in found]
    precision = len(found) / (len(found) + false_adj) if (len(found) + false_adj) else None
    recall = len(found) / len(present) if present else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision is not None and recall is not None and (precision + recall) else
          (0.0 if (precision is not None and recall is not None) else None))
    completed = metrics.get("completed")
    blocking = metrics.get("blocking")
    if (completed is False and blocking and blocking in found
            and blocking not in (metrics.get("bugs_found") or [])
            and BLOCKING_UNNAMED.format(blocking)
            in str(metrics.get("completion_reason") or "").split("; ")):
        completed = True
    scored = metrics.get("completion_scored", True)
    passed = bool((completed if scored else True) and not missed and false_adj == 0)
    return {
        "pin_sha256": pin_sha256(p),
        "model": p["model"],
        "questions": len(decisions),
        "decided": sum(1 for r in per_report if r["decided"]),
        "not_decided": sum(1 for r in per_report if not r["decided"]),
        "split": sum(1 for r in per_report if r["split"]),
        "credited_defect": sum(1 for r in per_report if r["kind"] == DEFECT),
        "credited_known": known,
        "bugs_found": found,
        "bugs_missed": missed,
        "false_reports": false_adj,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "completed": completed,
        "blocking_named": bool(blocking and blocking in found),
        "passed": passed,
        "reports": per_report,
    }


def journey_spec(metrics: dict[str, Any], task_id: str | None,
                 tasks_by_id: dict | None = None) -> dict[str, Any] | None:
    """The corpus task spec of a saved episode (the same lookup `rescore` makes)."""
    from . import journey
    if not task_id:
        return None
    if tasks_by_id is None:
        from .rescore import journey_tasks_by_id
        tasks_by_id = journey_tasks_by_id()
    tid = task_id if task_id in tasks_by_id else journey.task_id(*journey.split_task_id(task_id))
    task = tasks_by_id.get(tid)
    return dict(task.bug_spec or {}) if task is not None else None


def adjudicate_metrics(metrics: dict[str, Any], spec: dict[str, Any], cache: Cache,
                       client=None, *, stats: Stats | None = None,
                       budget: list[int] | None = None,
                       log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """The adjudicated block of one episode's rules verdict (`metrics`), answered from
    `cache` (and from `client` for a question the cache does not hold)."""
    decisions = [(i, q, decide(q, cache, client, stats=stats, budget=budget, log=log))
                 for i, q in journey_questions(metrics, spec)]
    return adjudicated_block(metrics, decisions, cache.pin)


def reapply(metrics: dict[str, Any], run_dir: Path | str, spec: dict[str, Any]) -> None:
    """The rescore hook (`rescore.rescore`): replace `metrics["adjudicated"]` with the
    block the episode's own cache gives for THIS rules verdict, cache only, no model
    call. With no cache file the key is removed, so a rescored rules verdict never keeps
    a block computed against another one."""
    metrics.pop("adjudicated", None)
    path = Path(run_dir) / CACHE_FILE
    if not path.is_file():
        return
    metrics["adjudicated"] = adjudicate_metrics(metrics, spec, Cache.load(path))


# ── the board (journey.summary) ─────────────────────────────────────────────────

def row_metrics(m: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The episodes' metrics with the adjudicated numbers in place of the rules ones, for
    the rates functions; None when no episode carries a block. An episode without a
    block counts with its rules numbers (the row says how many)."""
    if not any(isinstance(x.get("adjudicated"), dict) for x in m):
        return None
    out = []
    for x in m:
        a = x.get("adjudicated")
        if isinstance(a, dict):
            x = {**x, "bugs_found": a.get("bugs_found") or [],
                 "false_reports": a.get("false_reports") or 0,
                 "completed": a.get("completed")}
        out.append(x)
    return out


# ── commands ────────────────────────────────────────────────────────────────────

def episode_dirs(paths: Iterable[str | Path]) -> list[Path]:
    """Every episode directory (one holding result.json) at or under each path."""
    out: list[Path] = []
    for p in map(Path, paths):
        if (p / "result.json").is_file():
            out.append(p)
        elif p.is_dir():
            out.extend(sorted(r.parent for r in p.rglob("result.json")
                              if "_runs" not in r.parts))
    return list(dict.fromkeys(out))


def run(paths: Iterable[str | Path], *, client=None, shared: Cache | None = None,
        write: bool = True, max_calls: int | None = None, p: dict[str, Any] | None = None,
        log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Adjudicate every journey episode under `paths`. With `client`, questions the
    caches do not hold are asked; without, only cached answers are used. The answers are
    looked up in the episode's own `adjudicator.json`, then in `shared`. With `write`,
    each episode's cache file holds exactly its own questions' entries and its
    result.json gets `metrics["adjudicated"]`; `shared` (when given) gets every entry.
    Every new answer is written to disk as soon as it is given (`decide`'s `on_answer`;
    atomic, `Cache.save`): to `shared` when given, and with `write` to the episode's own
    cache file, so a crash mid-run keeps every answer paid for before it.
    Returns totals: episodes, questions, answers, false reports and finds rules → adjudicated."""
    from . import journey
    p = p or pin()
    stats = Stats()
    budget = [max_calls] if max_calls is not None else None
    tot = {"episodes": 0, "skipped": 0, "false_rules": 0, "false_adjudicated": 0,
           "found_rules": 0, "found_adjudicated": 0, "results_written": 0}
    from .rescore import journey_tasks_by_id
    tasks = journey_tasks_by_id()
    for d in episode_dirs(paths):
        try:
            result = json.loads((d / "result.json").read_text())
        except (OSError, ValueError):
            tot["skipped"] += 1
            continue
        metrics = result.get("metrics") or {}
        if result.get("task_type") != journey.TASK_TYPE or "reports" not in metrics:
            tot["skipped"] += 1
            continue
        spec = journey_spec(metrics, result.get("task_id"), tasks)
        if spec is None:
            tot["skipped"] += 1
            continue
        own = Cache.load(d / CACHE_FILE, p)
        on_disk = Cache(path=d / CACHE_FILE, pin=p, entries=dict(own.entries))
        if shared is not None:
            for k, v in shared.entries.items():
                own.entries.setdefault(k, v)

        def saved(key: str, entry: dict[str, Any], on_disk: Cache = on_disk) -> None:
            if write:
                on_disk.entries[key] = entry
                on_disk.save()
            if shared is not None:
                shared.entries[key] = entry
                if shared.path is not None:
                    shared.save()

        qs = journey_questions(metrics, spec)
        decisions = [(i, q, decide(q, own, client, stats=stats, budget=budget, log=log,
                                   on_answer=saved))
                     for i, q in qs]
        block = adjudicated_block(metrics, decisions, own.pin)
        used = {q.key(own.pin) for _, q, e in decisions if e is not None}
        if shared is not None:
            for k in used:
                shared.entries[k] = own.entries[k]
        tot["episodes"] += 1
        tot["false_rules"] += int(metrics.get("false_reports") or 0)
        tot["false_adjudicated"] += block["false_reports"]
        tot["found_rules"] += len(metrics.get("bugs_found") or [])
        tot["found_adjudicated"] += len(block["bugs_found"])
        if write:
            own.entries = {k: own.entries[k] for k in sorted(used)}
            if own.entries:
                own.save(d / CACHE_FILE)
            if metrics.get("adjudicated") != block:
                metrics["adjudicated"] = block
                result["metrics"] = metrics
                (d / "result.json").write_text(json.dumps(result, indent=2))
                tot["results_written"] += 1
    return {**tot, **stats.__dict__}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m qualgentbench.adjudicator",
                                 description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, helptext in (("ask", ("ask the pinned model about questions no cache holds, "
                                    "then apply")),
                           ("apply", "apply cached answers only; never calls a model")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("paths", nargs="+", help="episode directories or runs dirs")
        sp.add_argument("--cache", help="a shared cache file, read first and written with "
                        "every answer used")
        sp.add_argument("--no-write", action="store_true",
                        help="write nothing into the episode directories (a read-only set)")
        if name == "ask":
            sp.add_argument("--max-calls", type=int, default=None,
                            help="stop asking after this many model calls")
            sp.add_argument("--fake", action="store_true",
                            help="a word-overlap stand-in instead of the model (no spend); "
                                 "its answers are stored under its own pin")
    sub.add_parser("pin", help="print the pin and its hash")
    args = ap.parse_args(argv)
    if args.cmd == "pin":
        print(json.dumps({"pin": pin(), "pin_sha256": pin_sha256()}, indent=2))
        return 0
    client = None
    p = pin()
    if args.cmd == "ask":
        if args.fake:
            client = FakeClient()
            p = {**p, "model": client.model, "provider": "fake"}
        else:
            from .dotenv import load_dotenv
            load_dotenv()
            client = client_for(p)
    shared = Cache.load(args.cache, p) if args.cache else None
    tot = run(args.paths, client=client, shared=shared, write=not args.no_write,
              max_calls=getattr(args, "max_calls", None), p=p,
              log=lambda s: print(s, file=sys.stderr))
    if shared is not None:
        shared.save()
    print(f"adjudicator {p['provider']}:{p['model']} pin {pin_sha256(p)[:12]}: "
          f"{tot['episodes']} episodes ({tot['skipped']} skipped), {tot['questions']} "
          f"questions: {tot['cached']} cached, {tot['asked']} asked ({tot['called']} calls, "
          f"{tot['input_tokens']} in / {tot['output_tokens']} out tokens), "
          f"{tot['missing']} not answered; false reports {tot['false_rules']} rules → "
          f"{tot['false_adjudicated']} adjudicated; finds {tot['found_rules']} → "
          f"{tot['found_adjudicated']}; {tot['results_written']} result.json written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
