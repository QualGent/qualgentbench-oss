"""Bug quality on the exploration track (QUA-3851, plan X10; docs/exploration-track.md
section 3).

Scores the bugs an explorer reported against the planted-defect truth, from episode
records only (docs/episode-record.md, contract v1). For each report in an episode:

1. Candidates = the episode's active defects that fired (`device_facts.fired`); every
   active defect when `fired` is null (the episode is flagged `fired_unmeasured`).
2. Each candidate d gets its own matcher spec: the seeded journey task's `bug_spec` for
   the case(s) that seed d, narrowed to d alone (`defect_specs`). `journey.py` is read,
   never changed.
3. M = {d : `journey.match_report(report, spec_d) == d`}. `grounded` is computed from the
   record's text observations (every source but `screenshot`), as the journey scorer
   computes it from device results.
4. |M| = 1 matched; |M| >= 2 retried on quote routes only (symptoms emptied), one left =
   matched, else undecided (for the adjudicator, QUA-3831); |M| = 0 a known clean-build
   behaviour is neutral, anything else unmatched (seeded: "unverified"; clean: false).
5. Clean twin: a match through symptom words only is caught only if no report in the
   same row's clean episodes of the same app matches spec_d; otherwise `also_on_clean`.
   With no clean episode it is `provisional`.

Then per row (harness, model, condition; `episode_record.row_identity`) the metrics of
section 3.2, each with its denominator and a 95% Wilson interval (`rates.rate`).

Inputs: record folders, the journey test-case and truth files, nothing else. Pure: the
same folders and corpus give the same numbers.

    python -m qualgentbench.exploration.bug_quality <record folder or root> [...] [--out F]
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from .. import adjudicator, bugs, corpus, journey, rates, scoring_release
from ..episode_record import row_identity, validate_record

#: Bump on any change that can move a number this module prints.
#: 2 (2026-12-10): a report's brief-5 `symptom` and `location` reach the journey matcher
#:   (`_bug_report`), so the structured route can match an explorer report; under 1 they
#:   were dropped and only the text routes ran. It can only add a match.
BUG_SCORER_VERSION = 2

#: Beside the record, written by the bench (`adapters.crawler.write_bench_files`): the
#: `stage-check` result after the run. Contract v1 has no field for it, so this is the one
#: file outside the contract the scorer reads, and only to void an episode whose flags file
#: was lost (docs/exploration-track.md 2.3). Kept as a literal: the scorer imports no adapter.
FLAGS_CHECK_FILE = "flags_check.json"

_BLOCKING_KEYS = ("blocking_texts", "crash_texts", "echo_texts", "absence_texts")

# Report outcomes.
MATCHED = "matched"
NEUTRAL = "neutral"
UNMATCHED = "unmatched"      # seeded: unverified; clean: false report
UNDECIDED = "undecided"
# Credit of a matched report (clean twin, step 5).
CAUGHT = "caught"
ALSO_ON_CLEAN = "also_on_clean"
PROVISIONAL = "provisional"


# ── the per-defect matcher specs ───────────────────────────────────────────────

def _narrow(spec: dict[str, Any], d: str) -> dict[str, Any]:
    """`spec` (a seeded journey task's bug_spec) with d as the only active defect: d's
    side entries, or d as the blocking bug with its four text lists."""
    out = copy.deepcopy(spec)
    out["active_bugs"] = [d]
    if spec.get("blocking") == d:
        out["side"] = []
    else:
        out["blocking"] = None
        for k in _BLOCKING_KEYS:
            out[k] = []
        out["side"] = [s for s in spec.get("side") or [] if s.get("bug") == d]
    return out


def _merge(a: dict[str, Any], b: dict[str, Any], d: str) -> dict[str, Any]:
    """The union of two narrowed specs of d from two cases (a defect seeded by two cases:
    medtimer `stock-left-display-low`, tasksorg `due-section-shifted`)."""
    out = copy.deepcopy(a)
    if b.get("blocking") == d:
        out["blocking"] = d
    for k in _BLOCKING_KEYS:
        out[k] = list(dict.fromkeys(list(a.get(k) or []) + list(b.get(k) or [])))
    out["side"] = list(a.get("side") or []) + [s for s in b.get("side") or []
                                                 if s not in (a.get("side") or [])]
    return out


@cache
def _suite(app_id: str) -> dict[str, Any] | None:
    return next((s for s in bugs.load_apps() if s["app"]["id"] == app_id), None)


@cache
def defect_specs(app_id: str) -> dict[str, dict[str, Any]]:
    """{defect id: matcher spec with only that defect active} for every defect a journey
    case of the app seeds."""
    suite = _suite(app_id)
    if suite is None:
        return {}
    specs: dict[str, dict[str, Any]] = {}
    for task in journey.journey_tasks(suite):
        spec = task.bug_spec
        if spec.get("version") != "seeded":
            continue
        for d in spec.get("active_bugs") or []:
            narrowed = _narrow(spec, d)
            specs[d] = _merge(specs[d], narrowed, d) if d in specs else narrowed
    return specs


@cache
def known_behaviours(app_id: str) -> tuple[dict[str, Any], ...]:
    return tuple(journey.load_known_behaviours(journey.load_cases(app_id)))


def _quote_only(spec: dict[str, Any], d: str) -> dict[str, Any]:
    """spec_d with d's symptom words emptied: only the quote routes can match."""
    out = dict(spec)
    defects = dict(out.get("defects") or {})
    defects[d] = {**(defects.get(d) or {}), "symptoms": []}
    out["defects"] = defects
    return out


# ── reading a record ───────────────────────────────────────────────────────────

@dataclass
class Episode:
    folder: Path
    status: str = "scored"            # scored | excluded | void
    reason: str = ""
    episode_id: str = ""
    row: tuple[str, str, str] = ("", "", "")
    pin: str = ""
    app_id: str = ""
    build: str = ""
    configuration: str | None = None
    active: list[str] = field(default_factory=list)
    fired: list[str] | None = None
    observations: str = ""            # capabilities level
    corpus_version: str = ""
    bugs: list[dict[str, Any]] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)      # normalised observation texts
    event_t: dict[str, float] = field(default_factory=dict)
    action_t: dict[str, float] = field(default_factory=dict)
    tests: dict[str, dict[str, Any]] = field(default_factory=dict)


def _json(path: Path) -> Any:
    return json.loads(path.read_text())


def load_episode(folder: str | Path) -> Episode:
    """One record folder, read through the contract's fields only. An invalid record, a
    failed staging, an agent never launched or a contaminated episode is `excluded`; a
    run whose flags file was lost or rewritten is `void`."""
    folder = Path(folder)
    ep = Episode(folder=folder)
    problems = validate_record(folder)
    if problems:
        ep.status, ep.reason = "excluded", f"invalid_record: {problems[0]}"
        try:                       # still counted against its row when the row can be read
            ep.row = tuple(row_identity(folder))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return ep
    episode = _json(folder / "episode.json")
    facts = _json(folder / "device_facts.json")
    caps = _json(folder / "capabilities.json")
    ep.episode_id = episode["episode_id"]
    ep.row = tuple(row_identity(folder))
    pin = caps["harness"].get("pin") or {}
    ep.pin = f"{pin.get('kind', 'none')}:{pin.get('value', '')}"
    ep.app_id = episode["app"]["id"]
    ep.build = episode["build"]
    ep.configuration = episode.get("configuration")
    ep.active = list(episode.get("active_defects") or [])
    ep.fired = facts.get("fired")
    ep.observations = caps["observations"]
    ep.corpus_version = episode.get("corpus_version") or ""
    if episode.get("track") != "exploration":
        ep.status, ep.reason = "excluded", "not_exploration"
        return ep
    if (facts.get("staging") or {}).get("status") == "failed" or facts.get("agent_launched") is False:
        ep.status, ep.reason = "excluded", "environment"
        return ep
    if ((episode.get("gates") or {}).get("contamination")) == "contaminated":
        ep.status, ep.reason = "excluded", "contaminated"
        return ep
    flags = folder / FLAGS_CHECK_FILE
    if flags.is_file():
        try:
            ok = bool(_json(flags).get("ok"))
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            ep.status, ep.reason = "void", "voided_by_harness"
            return ep
    ep.bugs = list(_json(folder / "report.json").get("bugs") or [])
    for line in (folder / "events.jsonl").read_text().splitlines():
        ev = json.loads(line)
        t = ev.get("t")
        if isinstance(t, (int, float)):
            ep.event_t[ev["id"]] = float(t)
            if ev.get("type") == "action":
                ep.action_t[ev["id"]] = float(t)
        if ev.get("type") == "observation" and ev.get("source") != "screenshot" and ev.get("text"):
            ep.texts.append(journey._device_text(ev["text"]))
    if (folder / "tests.json").is_file():
        ep.tests = {t["id"]: t for t in _json(folder / "tests.json").get("tests") or []}
    return ep


def _bug_report(bug: dict[str, Any]) -> journey.BugReport:
    """A record bug as the journey matcher's report, read as `journey.record_report`
    reads one: brief 5's `symptom` (one of `journey.SYMPTOM_CLASSES`, else None) and
    `location` (kept only with a symptom), so an explorer's structured report reaches
    the structured route of `match_report` too."""
    step = bug.get("step")
    symptom = journey.symptom_class(bug.get("symptom"))
    return journey.BugReport(step=step if isinstance(step, int) else None,
                             screen=str(bug.get("screen") or ""),
                             observed=str(bug.get("observed") or ""),
                             expected=str(bug.get("expected") or ""),
                             description=str(bug.get("description") or ""),
                             repro_steps=[str(s) for s in bug.get("repro_steps") or []],
                             symptom=symptom,
                             location=str(bug.get("location") or "").strip() if symptom else "")


def _grounded(report: journey.BugReport, texts: list[str]) -> bool:
    """The journey scorer's rule (`journey_verdict`): the quote is in some text the
    device answered with."""
    obs = journey._evidence(report.observed)
    return bool(obs) and any(obs in t for t in texts)


def _found_at(ep: Episode, bug: dict[str, Any]) -> float | None:
    """Discovery time (section 2.3): earliest t among the bug's evidence_refs, else
    among its source test's recorded actions."""
    ts = [ep.event_t[r] for r in bug.get("evidence_refs") or [] if r in ep.event_t]
    if not ts and bug.get("source_test") in ep.tests:
        ts = [ep.action_t[a] for a in ep.tests[bug["source_test"]].get("recorded_actions") or []
              if a in ep.action_t]
    return min(ts) if ts else None


# ── one episode ────────────────────────────────────────────────────────────────

def match_one(report: journey.BugReport, candidates: list[str],
              specs: dict[str, dict[str, Any]], known: Iterable[dict] | None
              ) -> dict[str, Any]:
    """Steps 3 and 4 of section 3.1 for one report. Returns the outcome, the defect, whether
    a quote route matched it, and the candidates the matcher named."""
    m = [d for d in candidates if d in specs and journey.match_report(report, specs[d]) == d]
    quoted = [d for d in m if journey.match_report(report, _quote_only(specs[d], d)) == d]
    if len(m) == 1:
        return {"outcome": MATCHED, "defect": m[0], "quote_route": bool(quoted), "matched_by": m}
    if len(m) >= 2:
        if len(quoted) == 1:
            return {"outcome": MATCHED, "defect": quoted[0], "quote_route": True, "matched_by": m}
        return {"outcome": UNDECIDED, "defect": None, "quote_route": False, "matched_by": m}
    k = journey.match_known(report, list(known or []))
    if k is not None:
        return {"outcome": NEUTRAL, "defect": None, "quote_route": False, "matched_by": [], "known": k}
    return {"outcome": UNMATCHED, "defect": None, "quote_route": False, "matched_by": []}


def undecided_question(bug: dict[str, Any], res: dict[str, Any]) -> adjudicator.Question | None:
    """The adjudicator's question for one undecided report (QUA-3831): the report and its
    candidates' `reference_report`s and measured texts. The same question the journey
    scorer's second pass asks (`adjudicator.question`)."""
    return adjudicator.question(
        {"screen": bug.get("screen") or bug.get("location") or "",
         "observed": bug.get("observed") or "", "expected": bug.get("expected") or "",
         "description": bug.get("description") or "",
         # Brief 5: `adjudicator.question` keeps them only as `journey` reads them.
         "symptom": bug.get("symptom"), "location": bug.get("location")},
        [adjudicator.defect_candidate(c["defect"], c["reference_report"], c["measured_texts"],
                                      **(c.get("effects") or {}))
         for c in res.get("for_adjudicator") or []])


def score_episode(ep: Episode, adjudications: adjudicator.Cache | None = None) -> dict[str, Any]:
    """Every report of one scored episode, matched (before the clean-twin pass). With
    `adjudications`, every undecided report also carries the saved adjudicator verdict
    (`adjudicated`: decided or not), read from the cache only."""
    specs = defect_specs(ep.app_id)
    known = known_behaviours(ep.app_id)
    if ep.build == "seeded":
        candidates = [d for d in ep.active if ep.fired is None or d in ep.fired]
    else:
        candidates = []
    seen: set[str] = set()
    reports = []
    for bug in ep.bugs:
        r = _bug_report(bug)
        r.grounded = _grounded(r, ep.texts)
        res = match_one(r, candidates, specs, known)
        res.update({"id": bug["id"], "grounded": r.grounded,
                    "has_steps": bool(bug.get("repro_steps")),
                    "located": bool(str(bug.get("screen") or "").strip()
                                    or str(bug.get("location") or "").strip()),
                    "t": _found_at(ep, bug), "duplicate": False})
        if res["outcome"] == MATCHED:
            res["duplicate"] = res["defect"] in seen
            seen.add(res["defect"])
        if res["outcome"] == UNDECIDED:
            res["for_adjudicator"] = [{"defect": d,
                                       "reference_report": _reference_report(ep.app_id, d),
                                       "measured_texts": _measured_texts(specs[d]),
                                       # Prompt v3. No case outcome: an explorer follows no
                                       # case, so the result a case's action should produce
                                       # is not the result its report is about.
                                       "effects": adjudicator.defect_effects(
                                           specs[d], d, with_outcome=False)}
                                      for d in res["matched_by"]]
            q = undecided_question(bug, res)
            if adjudications is not None and q is not None:
                res["adjudicated"] = {"key": q.key(adjudications.pin),
                                      **adjudicator.verdict_of(q, adjudications.get(q))}
        reports.append(res)
    missing = [d for d in ep.active if d not in specs]
    return {"key": str(ep.folder), "episode_id": ep.episode_id, "folder": str(ep.folder), "app": ep.app_id,
            "build": ep.build, "configuration": ep.configuration, "active": ep.active,
            "fired": ep.fired, "fired_unmeasured": ep.build == "seeded" and ep.fired is None,
            "candidates": candidates, "defects_without_spec": missing,
            "observations": ep.observations, "pin": ep.pin,
            "corpus_version": ep.corpus_version, "reports": reports}


def _reference_report(app_id: str, d: str) -> Any:
    """The defect's `reference_report:` from the case file, for the adjudicator."""
    for case in (journey.load_cases(app_id) or {}).get("test_cases") or []:
        for b in case.get("bugs") or []:
            if isinstance(b, dict) and str(b.get("id")) == d and b.get("reference_report") is not None:
                return b["reference_report"]
    return None


def _measured_texts(spec: dict[str, Any]) -> list[str]:
    """The quote-route texts of a narrowed spec, for the adjudicator."""
    out = [t for s in spec.get("side") or [] for t in [s.get("marker") or ""] + list(s.get("texts") or [])]
    for k in _BLOCKING_KEYS:
        out += list(spec.get(k) or [])
    return [t for t in dict.fromkeys(out) if t]


def clean_twin(scored: list[dict[str, Any]], episodes: dict[str, Episode]) -> None:
    """Step 5: set `credit` on every matched report of a seeded episode. Clean episodes
    are paired by row and app. `episodes` is keyed by record folder (the record carries no repeat index, so every clean episode
    of the row on the app is a twin: the stricter reading)."""
    for s in scored:
        if s["build"] != "seeded":
            continue
        ep = episodes[s["key"]]
        twins = [episodes[c["key"]] for c in scored
                 if c["build"] == "clean" and c["app"] == s["app"]
                 and episodes[c["key"]].row == ep.row]
        specs = defect_specs(s["app"])
        for r in s["reports"]:
            if r["outcome"] != MATCHED:
                continue
            if r["quote_route"]:
                r["credit"] = CAUGHT
                continue
            if not twins:
                r["credit"] = PROVISIONAL
                continue
            d = r["defect"]
            on_clean = False
            for tw in twins:
                for bug in tw.bugs:
                    cr = _bug_report(bug)
                    cr.grounded = _grounded(cr, tw.texts)
                    if journey.match_report(cr, specs[d]) == d:
                        on_clean = True
                        break
                if on_clean:
                    break
            r["credit"] = ALSO_ON_CLEAN if on_clean else CAUGHT


# ── a row ──────────────────────────────────────────────────────────────────────

def _r(k: int, n: int) -> dict[str, Any]:
    rt = rates.rate(k, n)
    if rt is None:
        return {"k": k, "n": n, "p": None, "ci": None}
    return {"k": k, "n": n, "p": round(rt.p, 4), "ci": [round(rt.lo, 4), round(rt.hi, 4)]}


def adjudicated_metrics(scored: list[dict[str, Any]]) -> dict[str, Any]:
    """The adjudicator's second pass over a row's undecided reports (QUA-3831): how many
    were asked and decided, and seeded defects caught with the defects it chose added to
    the rules' catch. Rules-only numbers are untouched."""
    asked = [r for s in scored for r in s["reports"] if "adjudicated" in r]
    seeded = [s for s in scored if s["build"] == "seeded"]
    active = sum(len(s["active"]) for s in seeded)
    caught = 0
    for s in seeded:
        ds = {r["defect"] for r in s["reports"] if r.get("credit") == CAUGHT}
        ds |= {r["adjudicated"]["id"] for r in s["reports"]
               if (r.get("adjudicated") or {}).get("kind") == adjudicator.DEFECT}
        caught += len(ds)
    return {"questions": len(asked),
            "decided": sum(1 for r in asked if r["adjudicated"]["decided"]),
            "split": sum(1 for r in asked if r["adjudicated"]["split"]),
            "credited": sum(1 for r in asked if r["adjudicated"]["kind"] == adjudicator.DEFECT),
            "seeded_caught": _r(caught, active)}


def row_metrics(scored: list[dict[str, Any]], dropped: list[Episode],
                adjudicated: bool = False) -> dict[str, Any]:
    """Section 3.2 for one row's scored episodes. `adjudicated`: the reports carry the
    adjudicator's verdicts (`score(..., adjudications=)`)."""
    seeded = [s for s in scored if s["build"] == "seeded"]
    clean = [s for s in scored if s["build"] == "clean"]
    active = sum(len(s["active"]) for s in seeded)
    caught = with_prov = 0
    caught_times: list[float] = []
    for s in seeded:
        ds = {r["defect"] for r in s["reports"] if r.get("credit") == CAUGHT}
        dp = ds | {r["defect"] for r in s["reports"] if r.get("credit") == PROVISIONAL}
        caught += len(ds)
        with_prov += len(dp)
        for d in ds:
            ts = [r["t"] for r in s["reports"] if r["defect"] == d and r["t"] is not None]
            if ts:
                caught_times.append(min(ts))
    measured = [s for s in seeded if not s["fired_unmeasured"]]
    m_active = sum(len(s["active"]) for s in measured)
    reached = sum(len(set(s["active"]) & set(s["fired"] or [])) for s in measured)
    caught_reached = sum(len({r["defect"] for r in s["reports"] if r.get("credit") == CAUGHT}
                             & set(s["fired"] or [])) for s in measured)

    def count(eps, pred):
        return sum(1 for s in eps for r in s["reports"] if pred(r))

    seeded_reports = count(seeded, lambda r: True)
    clean_reports = count(clean, lambda r: True)
    clean_false = count(clean, lambda r: r["outcome"] == UNMATCHED)
    dirty = sum(1 for s in clean if any(r["outcome"] == UNMATCHED for r in s["reports"]))
    true_reports = count(seeded, lambda r: r["outcome"] == NEUTRAL
                         or r.get("credit") in (CAUGHT, PROVISIONAL))
    all_reports = seeded_reports + clean_reports
    levels = sorted({s["observations"] for s in scored})
    grounding = ("not_checkable" if levels == ["none"] else
                 "checked" if "none" not in levels else "mixed")
    reasons: dict[str, int] = {}
    for e in dropped:
        key = e.reason.split(":")[0]
        reasons[key] = reasons.get(key, 0) + 1
    return {
        "episodes": {"seeded": len(seeded), "clean": len(clean),
                     "excluded": {k: v for k, v in reasons.items() if k != "voided_by_harness"},
                     "voided_by_harness": reasons.get("voided_by_harness", 0),
                     "fired_unmeasured": len(seeded) - len(measured)},
        "seeded_caught": _r(caught, active),
        "seeded_caught_with_provisional": _r(with_prov, active),
        "reached": _r(reached, m_active),
        "caught_given_reached": _r(caught_reached, reached),
        "clean_false_report_rate": _r(clean_false, clean_reports),
        "clean_episodes_with_false_report": _r(dirty, len(clean)),
        "true_report_share": _r(true_reports, seeded_reports),
        "unverified": _r(count(seeded, lambda r: r["outcome"] == UNMATCHED), seeded_reports),
        "undecided": _r(count(scored, lambda r: r["outcome"] == UNDECIDED), all_reports),
        "also_on_clean": _r(count(seeded, lambda r: r.get("credit") == ALSO_ON_CLEAN), seeded_reports),
        "provisional": _r(count(seeded, lambda r: r.get("credit") == PROVISIONAL), seeded_reports),
        "duplicates": _r(count(seeded, lambda r: r["duplicate"]), seeded_reports),
        "neutral": _r(count(scored, lambda r: r["outcome"] == NEUTRAL), all_reports),
        "report_form": {"repro_steps": _r(count(scored, lambda r: r["has_steps"]), all_reports),
                        "screen_or_location": _r(count(scored, lambda r: r["located"]), all_reports),
                        "grounded": _r(count(scored, lambda r: r["grounded"]), all_reports)},
        "caught_with_time": {"k": len(caught_times), "n": caught,
                             "minutes": sorted(round(t / 60, 2) for t in caught_times)},
        "grounding": grounding,
        "ranked": grounding == "checked",
        "pins": sorted({s["pin"] for s in scored}),
        "corpus_versions": sorted({s["corpus_version"] for s in scored}),
        # QUA-3831: the adjudicator's majority verdicts on the undecided reports; None
        # when the scoring was given no adjudications.
        "adjudicated": adjudicated_metrics(scored) if adjudicated else None,
    }


# ── the whole set ──────────────────────────────────────────────────────────────

def find_records(paths: Iterable[str | Path]) -> list[Path]:
    """Every record folder (a folder holding episode.json) at or under each path."""
    out: list[Path] = []
    for p in map(Path, paths):
        if (p / "episode.json").is_file():
            out.append(p)
        elif p.is_dir():
            out.extend(sorted(e.parent for e in p.rglob("episode.json")))
    return list(dict.fromkeys(out))


def score(folders: Iterable[str | Path],
          adjudications: adjudicator.Cache | None = None) -> dict[str, Any]:
    """Score every record under `folders`. Returns {scorer_version, corpus_version, rows,
    episodes, dropped}; rows are keyed by harness/model/condition. `adjudications` adds
    the adjudicator's saved verdicts on undecided reports (cache only, no model call)."""
    loaded = [load_episode(f) for f in find_records(folders)]
    ok = [e for e in loaded if e.status == "scored"]
    episodes = {str(e.folder): e for e in ok}
    scored = [score_episode(e, adjudications) for e in ok]
    clean_twin(scored, episodes)
    rows = []
    for key in sorted({e.row for e in loaded if e.row != ("", "", "")} ):
        mine = [s for s in scored if episodes[s["key"]].row == key]
        dropped = [e for e in loaded if e.status != "scored" and e.row == key]
        rows.append({"harness": key[0], "model": key[1], "condition": key[2],
                     **row_metrics(mine, dropped, adjudications is not None)})
    unrowed = [e for e in loaded if e.row == ("", "", "")]
    # The journey scoring release too (QUA-3834): this track matches reports with the
    # journey matcher, which the release covers; its own rules are BUG_SCORER_VERSION.
    return {"bug_scorer_version": BUG_SCORER_VERSION, "corpus_version": corpus.corpus_version(),
            "scoring_release": scoring_release.current()["scoring_release"],
            "rows": rows, "episodes": scored,
            "dropped": [{"folder": str(e.folder), "status": e.status, "reason": e.reason}
                        for e in loaded if e.status != "scored"],
            "unrowed": len(unrowed)}


def _cell(m: dict[str, Any]) -> str:
    return rates.fmt_pct_ci(m["p"], m["ci"], m["k"], m["n"])


def lines(result: dict[str, Any]) -> list[str]:
    out = [(f"Exploration bug quality (bug scorer v{result['bug_scorer_version']}, "
            f"corpus {result['corpus_version']}; rules only, undecided counted as neither)")]
    for row in result["rows"]:
        eps = row["episodes"]
        out.append(f"\n{row['harness']} · {row['model']} · {row['condition']}  "
                   f"[{eps['seeded']} seeded, {eps['clean']} clean episodes; "
                   f"grounding {row['grounding']}{'' if row['ranked'] else ', not ranked'}]")
        for label, key in (("seeded defects caught", "seeded_caught"),
                           ("  with provisional", "seeded_caught_with_provisional"),
                           ("reached", "reached"), ("caught given reached", "caught_given_reached"),
                           ("clean false-report rate", "clean_false_report_rate"),
                           ("clean episodes with a false report", "clean_episodes_with_false_report"),
                           ("true-report share (seeded)", "true_report_share"),
                           ("unverified (seeded)", "unverified"), ("undecided", "undecided"),
                           ("also on clean", "also_on_clean"), ("duplicates", "duplicates")):
            out.append(f"  {label:<36} {_cell(row[key])}")
        if row.get("adjudicated"):
            a = row["adjudicated"]
            out.append(f"  {'with adjudicator: defects caught':<36} {_cell(a['seeded_caught'])}  "
                       f"(undecided {a['questions']}: decided {a['decided']}, "
                       f"credited {a['credited']}, split {a['split']})")
        form = row["report_form"]
        out.append(f"  {'report form: steps / located':<36} {_cell(form['repro_steps'])} / "
                   f"{_cell(form['screen_or_location'])}")
        extra = []
        if eps["voided_by_harness"]:
            extra.append(f"voided_by_harness {eps['voided_by_harness']}")
        if eps["excluded"]:
            extra.append("excluded " + ", ".join(f"{k} {v}" for k, v in eps["excluded"].items()))
        if eps["fired_unmeasured"]:
            extra.append(f"fired_unmeasured {eps['fired_unmeasured']}")
        if len(row["corpus_versions"]) > 1 or (row["corpus_versions"]
                                               and row["corpus_versions"] != [result["corpus_version"]]):
            extra.append("corpus versions " + ",".join(row["corpus_versions"]) + " (scored against current)")
        if extra:
            out.append("  " + "; ".join(extra))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m qualgentbench.exploration.bug_quality",
                                 description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="+", help="record folders, or folders holding them")
    ap.add_argument("--out", help="write the full result (rows, every report) as JSON here")
    ap.add_argument("--adjudications", help="an adjudicator cache file (QUA-3831): add its "
                    "saved verdicts on undecided reports; never calls a model")
    ap.add_argument("--ask-adjudicator", action="store_true",
                    help="ask the pinned adjudicator model about undecided reports the "
                         "--adjudications file does not hold, and save them there (spends)")
    ap.add_argument("--fake-adjudicator", action="store_true",
                    help="with --ask-adjudicator: the word-overlap stand-in, no spend")
    args = ap.parse_args(argv)
    cache = None
    if args.adjudications:
        p = adjudicator.pin()
        client = None
        if args.ask_adjudicator:
            if args.fake_adjudicator:
                client = adjudicator.FakeClient()
                p = {**p, "model": client.model, "provider": "fake"}
            else:
                from ..dotenv import load_dotenv
                load_dotenv()
                client = adjudicator.client_for(p)
        # Read only: the file's own pin (named in the output). Asking: this pin.
        cache = adjudicator.Cache.load(args.adjudications, p if client is not None else None)
        if client is not None:
            stats = adjudicator.Stats()
            for e in find_records(args.paths):
                ep = load_episode(e)
                if ep.status != "scored":
                    continue
                for bug, res in zip(ep.bugs, score_episode(ep)["reports"], strict=True):
                    q = undecided_question(bug, res) if res["outcome"] == UNDECIDED else None
                    if q is not None:
                        adjudicator.decide(q, cache, client, stats=stats,
                                           log=lambda m: print(m, file=sys.stderr))
            cache.save()
            print(f"adjudicator: {stats.questions} questions, {stats.cached} cached, "
                  f"{stats.asked} asked ({stats.called} calls)", file=sys.stderr)
    elif args.ask_adjudicator:
        ap.error("--ask-adjudicator needs --adjudications FILE")
    result = score(args.paths, cache)
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    print("\n".join(lines(result)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
