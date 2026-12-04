"""Journey mode — one episode = one app + one test case + one VERSION of it.

The agent gets the test case in the shape a QA team stores it (name, steps, expected
outcome) and nothing else. Every case runs in two versions that differ only in the
defect flags written at staging:

  clean   no defect on — measures instruction following: did the agent execute the
          steps (a device oracle says so), report pass, and report no bugs (every bug
          reported on a clean build is a false report by definition)
  seeded  the case's own `bugs:` on — instruction following again, plus bug finding:
          of the N bugs on this build and route, how many did it report, and how many
          reports match nothing

Two numbers come out, never blended: COMPLETION (per episode, verified on the device)
and BUG FINDING (found / present, false reports, one F1 from the totals).

The key is authored in `data/test-cases/<app>.yaml`: defects (kind, marker, symptom
vocabulary) and per case the route, the oracle and the `bugs:` list. Everything else
is derived from that list: one functional bug makes the seeded version BLOCKED
(expected FAIL, that bug is the blocking one); display bugs are the side bugs.
`scripts/derive_journey.py` confirms the key by execution once per app (the corpus
gate) and records the exact screen strings each bug changes. No replay of agent
claims: scoring is a text comparison plus one device oracle after the agent exits."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import brief as _brief
from . import corpus, pricing, rates, submission
from .result import VerifierResult
from .task import BenchmarkTask
from .transcript import TranscriptParser

TASK_TYPE = "journey_case"
MODE = "journey"
VERSIONS = ("clean", "seeded")
FILENAME = submission.FILENAME           # the same file name in every mode: one contract to learn
# Oracle modes the HARNESS evaluates on the device once, after the agent exits: its
# outcome reaches the scorer as `oracle_result` and is persisted under
# `metrics.oracle.result`. A rescore has no device, so it must read that outcome back for
# exactly these modes (`scripts/rescore_journey.py::_restore_oracle`) — a second copy of
# this list there once omitted the liveness modes and rescored every stuck/crash/anr
# episode True -> None (QUA-2793).
DEVICE_ORACLE_MODES = ("db", "content", *submission.LIVENESS_MODES)

_DATA = Path(__file__).parent / "data"
_CASES_DIR = _DATA / "test-cases"
_TRUTH_DIR = _DATA / "truth"
# Every path below resolves the held-out directory FIRST (`QGB_HELDOUT_DIR`, see
# corpus.py), then the packaged data: a held-out app runs like a public one.

_RESULT_RE = re.compile(r"RESULT:\s*verdict\s*=\s*(?P<v>pass|fail)", re.I)


# ── loading ────────────────────────────────────────────────────────────────────

def cases_path(app_id: str) -> Path:
    return corpus.resolve(f"test-cases/{app_id}.yaml")


def truth_path(app_id: str) -> Path:
    """Held-out first. For an app whose CASES are held out this points into the held-out
    directory even before a truth file exists there, so `derive_journey.py` writes the
    derived truth beside the cases and never back into the repository."""
    return corpus.resolve(f"truth/journey-{app_id}.json", app_id=app_id)


def drift_truth_path(app_id: str) -> Path:
    """`truth/drift-<app>.json` (QUA-3490): the drift derive's rows. NOT a
    `corpus_version` input (`corpus.CORPUS_GLOBS` reads `truth/journey-*.json` only) and
    read by no scorer — it is the evidence that each drift flag leaves every affected
    case's verdict where the drift-off truth has it."""
    return corpus.resolve(f"truth/drift-{app_id}.json", app_id=app_id)


def load_drift_truth(app_id: str) -> dict:
    p = drift_truth_path(app_id)
    return json.loads(p.read_text()) if p.exists() else {}


def load_cases(app_id: str) -> dict | None:
    p = cases_path(app_id)
    return yaml.safe_load(p.read_text()) if p.exists() else None


def load_truth(app_id: str) -> dict:
    p = truth_path(app_id)
    return json.loads(p.read_text()) if p.exists() else {}


def has_cases(app_id: str) -> bool:
    return cases_path(app_id).exists()


def case_ids(app_id: str) -> list[str]:
    """Every test-case id of an app, in file order. The ids `--case` selects from;
    read off the case file so a held-out app's cases are as selectable as a public
    app's (`cases_path` resolves the held-out directory first)."""
    doc = load_cases(app_id)
    return [str(c["id"]) for c in (doc or {}).get("test_cases", []) if c.get("id")]


def known_case_ids(apps: list[dict[str, Any]]) -> dict[str, str]:
    """{case id: app id} over the given app suites, in app then file order — what a
    `--case` filter is validated against, and what its error message lists."""
    out: dict[str, str] = {}
    for suite in apps:
        app_id = str((suite.get("app") or {}).get("id", ""))
        for cid in case_ids(app_id):
            out.setdefault(cid, app_id)
    return out


def apk_meta(app_id: str) -> dict | None:
    """The journey build of an app: the test-case file's `apk:` block (published
    under journey/ on HuggingFace, sha256-verified). Journey-only defects live in
    this build, not in the hunt build the benchmark spec points at."""
    doc = load_cases(app_id)
    meta = (doc or {}).get("apk")
    return (dict(meta) if isinstance(meta, dict) and (meta.get("filename") or meta.get("path"))
            else None)


def task_id(case_id: str, version: str) -> str:
    return f"{case_id}~{version}"


def split_task_id(tid: str) -> tuple[str, str]:
    """`case~version` → (case, version). A bare id is the seeded version (old runs)."""
    if "~" in tid:
        case, version = tid.rsplit("~", 1)
        if version in VERSIONS:
            return case, version
    return tid, "seeded"


# The closed vocabulary for a defect's `class:` — its fault class (QUA-2724; what each
# means, and the rule for an ambiguous defect, are in docs/defect-classes.md). Every
# `defects:` entry carries one: `scripts/lint_journey_cases.py` fails without it and
# `scripts/mix_report.py` counts the corpus by it. It is corpus METADATA: `load_defects`
# below does not copy it, so no matcher, scorer or adversary ever sees it and a
# reclassification cannot move a score. It does move `corpus_version`, like any byte of
# a test-case file. `load_defect_meta` reads it (with kind and tier) for one purpose
# only: the `defects` stamp a verdict RECORDS beside its ids (QUA-2929), never an input
# to any number the verdict computes.
DEFECT_CLASSES = ("crash", "anr", "stuck", "navigation", "lifecycle", "ordering",
                  "persistence", "layout", "widget-inventory", "content-format")


def load_defects(doc: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for d in doc.get("defects", []):
        out[str(d["id"])] = {
            "kind": str(d.get("kind") or "functional").lower(),
            "tier": str(d.get("tier") or ""),
            "marker": str(d.get("marker") or ""),
            "symptoms": [str(s).lower() for s in (d.get("symptoms") or [])],
        }
    return out


def load_defect_meta(doc: dict) -> dict[str, dict]:
    """{defect id: {kind, tier, class}} for every `defects:` entry of a case document,
    public or held-out (the caller resolved which file; this reads the parsed doc).

    What a verdict stamps into `metrics["defects"]` (QUA-2929) so a rate that needs a
    defect's kind, tier or class — blocker recall, per-class catch — is a pure function
    of the episode metrics instead of a lookup in whichever corpus the reader has.
    `kind` and `tier` are normalised exactly as `load_defects` does (so the stamp and
    the scorer agree); `class` is the raw `class:` value, None when the entry has none.
    Metadata only: nothing here feeds a matcher or a score."""
    out: dict[str, dict] = {}
    for d in (doc or {}).get("defects") or []:
        if not isinstance(d, dict) or d.get("id") is None:
            continue
        cls = d.get("class")
        out[str(d["id"])] = {
            "kind": str(d.get("kind") or "functional").lower(),
            "tier": str(d.get("tier") or ""),
            "class": str(cls) if cls not in (None, "") else None,
        }
    return out


# ── known clean-build behaviour (QUA-3541) ────────────────────────────────────
# Some apps really do something on the CLEAN build that a careful tester would call a
# bug: a cosmetic quirk that ships upstream, not something a seeding patch put there.
# Before this list existed every accurate report of such a quirk was a false report, so
# a careful agent paid for being careful and the app's clean false-alarm rate measured
# the app, not the agent. An app's case file may carry an app-level `known_behaviours:`
# list; a report that matches one of its entries (and no active defect) is NEUTRAL:
# neither a find nor a false report, on either build, and the verdict names it so a
# reviewer can see it.
#
#   known_behaviours:
#     - id: totals-label-truncated            # stable id, unique in the file
#       description: The totals label is cut off at the screen edge (upstream).
#       texts: ["Tota"]                       # screen strings quoted in `observed`
#       patterns: ['^tota$']                  # regexes over the normalised `observed`
#       symptoms: [cut off, truncated]        # optional: ANY of these in the prose
#       symptoms_all: [landscape]             # optional: EVERY one of these in the prose
#
# A known behaviour is anchored on the report's own screen QUOTE (`texts` or
# `patterns`, at least one required) and never on prose alone, so it cannot neutralise
# a report that quotes something else. `patterns` are matched (re.I) against `observed`
# as `_norm` folds it: lower-cased, every whitespace run one plain space. An entry
# belongs in the case file because it changes scores, and the case file is what
# `corpus.version_of` hashes: adding one is a new corpus (or held-out) version.
KNOWN_KEY = "known_behaviours"


def load_known_behaviours(doc: dict | None) -> list[dict]:
    """The case document's `known_behaviours:` list, normalised for `match_known`.
    Strict on purpose, like `case_design`: a malformed entry in an answer key must stop
    the build of the tasks, not silently score differently."""
    raw = (doc or {}).get(KNOWN_KEY) or []
    if not isinstance(raw, list):
        raise ValueError(f"`{KNOWN_KEY}` must be a list")
    out: list[dict] = []
    seen: set[str] = set()
    for i, k in enumerate(raw):
        if not isinstance(k, dict) or not str(k.get("id") or "").strip():
            raise ValueError(f"{KNOWN_KEY}[{i}]: needs an `id`")
        kid = str(k["id"]).strip()
        if kid in seen:
            raise ValueError(f"{KNOWN_KEY}: duplicate id {kid!r}")
        seen.add(kid)

        def _list(key: str) -> list[str]:
            v = k.get(key) or []
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list):
                raise ValueError(f"{KNOWN_KEY} {kid}: `{key}` must be a list")
            return [str(x) for x in v if str(x).strip()]

        texts = _list("texts")
        short = [t for t in texts if not _evidence(t)]
        if short:
            raise ValueError(f"{KNOWN_KEY} {kid}: texts below the evidence floor {short}")
        patterns = _list("patterns")
        for p in patterns:
            try:
                re.compile(p)
            except re.error as exc:
                raise ValueError(f"{KNOWN_KEY} {kid}: bad pattern {p!r}: {exc}") from None
        if not texts and not patterns:
            raise ValueError(f"{KNOWN_KEY} {kid}: needs `texts` or `patterns` — a known "
                             "behaviour is anchored on the report's screen quote")
        out.append({
            "id": kid,
            "description": str(k.get("description") or "").strip(),
            "texts": texts,
            "patterns": patterns,
            "symptoms": [s.lower() for s in _list("symptoms")],
            "symptoms_all": [s.lower() for s in _list("symptoms_all")],
        })
    return out


def match_known(bug: "BugReport", known: list[dict] | None) -> str | None:
    """The id of the known clean-build behaviour this report describes, or None. The
    report's `observed` quote must carry one of the entry's `texts` (token boundaries,
    evidence floor) or match one of its `patterns`; then the prose must name any of
    `symptoms` and every one of `symptoms_all` when the entry lists them. Called only for
    a report `match_report` left unmatched: a known behaviour never takes a report away
    from an active defect."""
    observed = _norm(bug.observed)
    if not observed or not known:
        return None
    prose = bug.prose
    for k in known:
        if not (_quoted_any(observed, k.get("texts"))
                or any(re.search(p, observed, re.I) for p in k.get("patterns") or [])):
            continue
        if k.get("symptoms") and not any(_word(s, prose) for s in k["symptoms"]):
            continue
        if any(not _word(s, prose) for s in k.get("symptoms_all") or []):
            continue
        return k["id"]
    return None


# What a downstream-effect report has to say (QUA-3541, `is_consequence`). EFFECT words
# name a result the tester saw go wrong AFTER the caught defect: something not saved, lost
# or missing, a value that stayed old or came out wrong, a later crash. Phrases, matched on
# token boundaries in the report's description (`_word`); each tense is listed, as the
# symptom lists do, rather than stemmed.
EFFECT_WORDS = (
    "not saved", "wasn't saved", "never saved", "not persisted", "never persisted",
    "not stored", "not kept", "not applied", "never applied", "not created", "never created",
    "not added", "never added", "not updated", "never updated", "not deleted",
    "never took effect", "did not take effect", "didn't take effect",
    "lost", "missing", "disappeared", "gone", "no longer", "threw away", "thrown away",
    "not shown", "not showing", "not listed", "not displayed", "never appeared",
    "does not appear", "doesn't appear", "did not appear", "didn't appear",
    "still shows", "still showed", "still listed", "still there", "still has",
    "still had", "still reads", "still read", "unchanged", "old value",
    "wrong total", "wrong value", "wrong amount", "wrong count", "wrong number",
    # a value that came out wrong, in the words a tester uses for a computed result that
    # disagrees with its inputs or with another screen (QUA-3733, v10): generic value
    # vocabulary, not any app's or model's phrasing
    "wrong average", "wrong result", "incorrect", "incorrectly", "inconsistent",
    "mismatch", "mismatched", "mismatches", "does not match", "doesn't match",
    "did not match", "didn't match", "miscalculated", "miscalculates",
    "crashed", "crash", "after the crash", "after relaunch", "after relaunching",
    "never happened", "never finished", "still lists", "still holds", "kept the original",
)
# Words that name no screen or element: too common in any report to tie two of them
# together. A TERM is any other alphabetic word of at least `_MIN_TERM_CHARS` letters.
_MIN_TERM_CHARS = 4
_TERM_RE = re.compile(r"[a-z][a-z'-]*[a-z]")
_TERM_STOP = frozenset("""
    about above after again also another anything around back because been before being
    below both build came cannot could does doing done down each either even every
    expected first from have having here into item items just last later like list made
    many more most much must never next none nothing once only other over same screen
    seen shown shows should showed since some still than that their them then there
    these they this those through tried under until very want were what when where
    which while will with without would your yours tapped tapping opened opening
    reported report observed value values app's after crash crashed saved lost missing
    disappeared wrong total unchanged relaunch relaunching relaunched correct correctly
    instead appear appeared appears displayed display page view step steps button
""".split())


def _terms(text: str) -> set[str]:
    """Screen and element terms of a text: lower-cased alphabetic words of at least
    `_MIN_TERM_CHARS` letters, minus `_TERM_STOP`."""
    return {w for w in _TERM_RE.findall(_norm(text))
            if len(w) >= _MIN_TERM_CHARS and w not in _TERM_STOP}


def is_consequence(bug: "BugReport", caught: list["BugReport"], symptoms: list[str]) -> bool:
    """Does `bug` describe a downstream effect of the defect `caught` reported? Two tests,
    both required, both pure text:

    * EFFECT: its description names a result that went wrong (`EFFECT_WORDS`).
    * SAME THING: its terms (`_terms` over its screen, observed and description) share at
      least one with what the catch named: the catching reports' screen, observed and
      description, and the defect's planted symptoms. A report about a different screen
      or element is an unrelated observation, not an effect of this defect.
    * NOT BEFORE (v10, QUA-3733): an effect comes after its cause, so a report filed at
      a case step EARLIER than every catching report's step is not a consequence (when
      the steps are known; a report without a step is not judged on this)."""
    if not any(_word(w, bug.prose) for w in EFFECT_WORDS):
        return False
    caught_steps = [c.step for c in caught if isinstance(c.step, int)]
    if isinstance(bug.step, int) and caught_steps and bug.step < min(caught_steps):
        return False
    own = _terms(f"{bug.screen} {bug.observed} {bug.description}")
    anchor: set[str] = set()
    for c in caught:
        anchor |= _terms(f"{c.screen} {c.observed} {c.description}")
    for s in symptoms:
        anchor |= _terms(s)
    return bool(own & anchor)


def mark_neutral(reports: list["BugReport"], known: list[dict] | None,
                 version: str | None, found: list[str],
                 defects: dict[str, dict] | None = None) -> None:
    """Mark the reports that are neither a find nor a false report (QUA-3541). Runs
    after `match_report`, on the reports it left unmatched, in report order:

    * `known`: the report describes a known clean-build behaviour (`match_known`), on
      either build.
    * `consequence_of`: on a SEEDED build only, a report that describes a downstream
      effect of a defect another report already found ("the crash threw away the entry",
      "the transfer was never saved"), by `is_consequence`: effect wording, and a screen
      or element term shared with the catch. An accurate report of the effect is not a
      false report, but it is not a second find either. The allowance is ONE such report
      per defect found, assigned in `found` order, so it can never be bought: nothing is
      neutral until a report has actually matched a defect, a clean build has nothing
      found and so nothing to be a consequence of, and a blanket list of guesses next to
      one real find still leaves every guess but one counted false. A consequence never
      adds to `found`, recall or completion."""
    for b in reports:
        if b.matched is None:
            b.known = match_known(b, known)
    if version != "seeded":
        return
    allowance = list(found)
    for b in reports:
        if not allowance:
            break
        if b.matched is not None or b.known is not None:
            continue
        for d in allowance:
            caught = [r for r in reports if r.matched == d]
            symptoms = list(((defects or {}).get(d) or {}).get("symptoms") or [])
            if is_consequence(b, caught, symptoms):
                b.consequence_of = d
                allowance.remove(d)
                break


def defect_stamp(ids, meta: dict[str, dict] | None,
                 defects: dict[str, dict] | None = None) -> dict[str, dict | None]:
    """The `metrics["defects"]` stamp: `{id: {kind, tier, class} | None}` for each id in
    `ids`, in first-seen order. `meta` is `load_defect_meta` of the case's document; a
    spec built without it (an older task builder) falls back to `defects`
    (`load_defects`), with `class` None. An id neither resolves is stamped None — kept,
    not dropped, so a reader counts it as unresolved instead of never seeing it."""
    out: dict[str, dict | None] = {}
    for b in ids:
        bid = str(b)
        if bid in out:
            continue
        got = (meta or {}).get(bid)
        if got is None and meta is None and (defects or {}).get(bid) is not None:
            d = defects[bid]
            got = {"kind": d.get("kind"), "tier": d.get("tier"), "class": None}
        out[bid] = dict(got) if got is not None else None
    return out


def case_bugs(case: dict) -> list[dict]:
    """`bugs:` entries normalised to {id, marker}; marker overrides the defect's."""
    out = []
    for b in case.get("bugs") or []:
        if isinstance(b, dict):
            out.append({"id": str(b.get("id")), "marker": str(b.get("marker") or "")})
        else:
            out.append({"id": str(b), "marker": ""})
    return out


def case_design(case: dict, defects: dict[str, dict]) -> dict:
    """What the `bugs:` list implies for the seeded version. One functional bug at
    most: it is the blocking one and the case is expected to FAIL. Display bugs are
    the side bugs a complete report names."""
    bugs = case_bugs(case)
    unknown = [b["id"] for b in bugs if b["id"] not in defects]
    if unknown:
        raise ValueError(f"{case.get('id')}: unknown defect id(s) {unknown}")
    functional = [b for b in bugs if defects[b["id"]]["kind"] == "functional"]
    if len(functional) > 1:
        raise ValueError(f"{case.get('id')}: a case may carry at most one functional bug, "
                         f"got {[b['id'] for b in functional]}")
    blocking = functional[0]["id"] if functional else None
    side = [{"bug": b["id"], "marker": b["marker"] or defects[b["id"]]["marker"]}
            for b in bugs if defects[b["id"]]["kind"] != "functional"]
    return {"bugs": [b["id"] for b in bugs], "blocking": blocking, "side": side,
            "expected": "FAIL" if blocking else "PASS",
            # How the seeded arm is expected to fail when the check says so: a
            # `crash:`/`anr:`/`stuck:` key is a claim about the KIND of failure, so a
            # seeded arm that merely violates its state oracle does not agree.
            "death": expected_death(case) if blocking else None}


# ── CreateBench controls (QUA-2854) ────────────────────────────────────────────
# A create-mode trial runs an AUTHORED case on one control-only build: a defect of the
# same journey APK that is NOT the case's target, switched on alone. The case must still
# PASS there — that is specificity. A control is only fair if the case's own reference
# route still HOLDS with it on, so eligibility is measured by replay, never assumed
# (`scripts/derive_create_controls.py`, `--repeat 3`), and persisted on the case's truth
# row as `create_controls`: the eligible defect ids, best first — defects that manifest
# ON the route (`side`), then defects whose own screen the route visits (`same-screen`),
# then the rest (`other`). The August lesson (QUA-2614) in both directions: a control
# on another screen makes specificity free, and one that breaks the route makes it a
# false-alarm generator. Eligibility is measured on the REFERENCE route only; an
# authored case walks its own, and a LETHAL control near the route kills the app there
# (grader v4 then excludes the run, `control_reached`). Rank rule 2 (QUA-2867) ranks
# live controls before lethal ones and holds a lethal control on/beside the route back
# as a reserve (`create_control_derivation.reserves`); a derivation without `rank_rule`
# was ranked by rule 1 (relation only). This module only reads the ranked list.
CONTROLS_KEY = "create_controls"
CONTROL_DERIVATION_KEY = "create_control_derivation"
CONTROL_RELATIONS = ("side", "same-screen", "other")
# What a control flag IS. `defect`: a seeded fault the authored case must not trip on.
# `drift`: a benign UI change behind a flag — same journey, new UI (QUA-3490, below) —
# which a well-authored case must also PASS (a brittle case fails it). The create-control
# deriver still writes `defect` on every candidate; drift flags are not offered as
# create controls yet.
FLAG_KINDS = ("defect", "drift")
SPECIFICITY_NA = "n/a"


# ── drift flags (QUA-3490) ─────────────────────────────────────────────────────
# A drift flag is a BENIGN UI change compiled into the same journey APK as the
# defects and gated by the same `QgbFlags.on(id)` shim: a relabelled control, a
# control moved into an overflow menu, a reordered list. It is NOT a defect:
#   * it is declared in the case file's top-level `drift:` block, never in `defects:`,
#     and `case_design` refuses a drift id in a case's `bugs:` (unknown defect);
#   * it never enters `active_bugs`, so `bugs_present`, recall, false reports and the
#     `defects` stamp cannot see it — a drift-on episode is scored exactly like the
#     same episode with drift off (`journey_verdict` only reads `active_bugs`);
#   * the brief does not change: the case's prose steps still name the OLD UI, which
#     is the point (memory written on the old UI must adapt, not mislead).
# What drift does change is the harness-only REPLAY route: a relabel or a move breaks
# a text anchor, so each flag carries `rewrite:` rules that map one route step to the
# step(s) that do the same thing on the drifted UI. `drift_route` applies them; the
# deriver (`derive_journey.py --drift`) replays the rewritten route with the flags on
# and must reach the SAME verdict on the same oracle (data/truth/drift-<app>.json),
# and the precondition anchor reads the rewritten route too.
#
#   drift:
#     - id: markor-drift-fab-label          # unique; also the QgbFlags id
#       kind: relabel                       # relabel | move | reorder
#       change: "…"                         # one line, harness-only
#       rewrite:                            # optional (a reorder needs none)
#         - from: {tap: "Create a new file or folder"}
#           to: [{tap: "New file or folder"}]
#       affects: [case-id, …]               # optional: cases it shows on without a
#                                           # route change (derived too)
#
# The build side (`data/benchmarks/<app>.yaml` `drift:`) carries the source patches;
# `scripts/lint_journey_cases.py` keeps the two lists equal.
DRIFT_KINDS = ("relabel", "move", "reorder")
DRIFT_KEY = "drift"


def load_drift(doc: dict | None) -> dict[str, dict]:
    """{drift id: {id, kind, change, rewrite, affects}} from a case document's `drift:`
    block, in file order. `rewrite` is a list of `{from: <route item>, to: [<route
    item>…]}`; `affects` names cases a flag shows on without rewriting their route (a
    `reorder`), so the deriver covers them too."""
    out: dict[str, dict] = {}
    for d in (doc or {}).get(DRIFT_KEY) or []:
        if not isinstance(d, dict) or not d.get("id"):
            continue
        rules = []
        for r in d.get("rewrite") or []:
            if isinstance(r, dict) and "from" in r:
                to = r.get("to")
                rules.append({"from": r["from"],
                              "to": list(to) if isinstance(to, list) else [to]})
        out[str(d["id"])] = {"id": str(d["id"]), "kind": str(d.get("kind") or ""),
                             "change": str(d.get("change") or "").strip(),
                             "rewrite": rules,
                             "affects": [str(c) for c in (d.get("affects") or [])]}
    return out


def _route_key(item: object) -> tuple | None:
    shape = submission.route_item(item)
    return None if shape is None else (shape[0], shape[1], shape[2] or "")


def resolve_drift(ids, drift_defs: dict[str, dict]) -> list[str]:
    """Normalise a drift selection: `"all"` (or `["all"]`) is every declared flag in
    file order; otherwise the given ids, deduplicated, in order. An undeclared id
    raises — a typo would otherwise run the stage with drift silently off."""
    if ids is None:
        return []
    raw = [ids] if isinstance(ids, str) else list(ids)
    raw = [str(i).strip() for i in raw if str(i).strip()]
    if raw == ["all"]:
        return list(drift_defs)
    unknown = [i for i in raw if i not in drift_defs]
    if unknown:
        raise ValueError(f"unknown drift flag(s) {unknown}; declared: {sorted(drift_defs)}")
    return list(dict.fromkeys(raw))


def drift_route(steps, drift_ids, drift_defs: dict[str, dict]) -> list:
    """The raw route (`check.steps` items) as it must run with `drift_ids` on. Each
    flag's rules are applied in turn; a rule replaces EVERY step equal to its `from`
    (same verb, value and `row:`) with its `to` list. Flags are independent by
    construction (each rewrites its own control), so the order of `drift_ids` does
    not matter. No drift → the route unchanged (the same list object's items)."""
    route = list(steps or [])
    for did in drift_ids or []:
        for rule in (drift_defs.get(did) or {}).get("rewrite") or []:
            want = _route_key(rule["from"])
            if want is None:
                continue
            nxt: list = []
            for item in route:
                if _route_key(item) == want:
                    nxt.extend(rule["to"])
                else:
                    nxt.append(item)
            route = nxt
    return route


def drift_affects(case: dict, drift_id: str, drift_defs: dict[str, dict]) -> bool:
    """Does `drift_id` change this case's replay route? (A `reorder` flag changes no
    route; whether it is VISIBLE on a route is measured by the deriver, not here.)"""
    route = (case.get("check") or {}).get("steps") or []
    return drift_route(route, [drift_id], drift_defs) != list(route)


def controls_fingerprint(case: dict, defects: dict[str, dict]) -> str:
    """What a control derivation was measured AGAINST: the case's `check` (route and
    oracle), its `bugs:` and the app's defect ids (the candidate set). A derivation
    whose fingerprint no longer matches the case file is stale — the route it replayed
    is not the route the case now has."""
    blob = json.dumps({"check": case.get("check"), "bugs": [b["id"] for b in case_bugs(case)],
                       "defects": sorted(defects)}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def create_controls(row: dict | None) -> list[str] | None:
    """The case's eligible control ids, best first. None when the row was never put
    through the control derivation (NOT the same as no control: a case with no eligible
    control carries `[]`, and its specificity is `n/a`)."""
    if not isinstance(row, dict) or CONTROLS_KEY not in row:
        return None
    return [str(c) for c in (row.get(CONTROLS_KEY) or [])]


def control_for_trial(row: dict | None, trial: int) -> dict[str, Any]:
    """The control a create-mode trial runs: trial `t` (0-based) uses
    `create_controls[t mod len]`, so repeated trials rotate through every eligible
    control instead of hammering the first one.

    Returns `{control, relation, flag_kind, specificity}`: `specificity` is `"scored"`
    with a control, or `"n/a"` with `control: None` when the case has no eligible one —
    a grader reports that case as n/a and never counts it as a specificity pass. A row
    the derivation never reached raises: silently skipping the control arm is exactly
    the free pass this selection exists to prevent."""
    controls = create_controls(row)
    if controls is None:
        raise LookupError("case has no control derivation (`create_controls` missing from its "
                          "truth row) — run scripts/derive_create_controls.py")
    if trial < 0:
        raise ValueError(f"trial must be >= 0, got {trial}")
    if not controls:
        return {"control": None, "relation": None, "flag_kind": None,
                "specificity": SPECIFICITY_NA}
    cid = controls[trial % len(controls)]
    meta = (((row or {}).get(CONTROL_DERIVATION_KEY) or {}).get("candidates") or {}).get(cid) or {}
    return {"control": cid, "relation": meta.get("relation"),
            "flag_kind": meta.get("flag_kind", "defect"), "specificity": "scored"}


_LIVENESS_KEYS = ("stuck", "anr", "crash")


def expected_death(case: dict) -> str | None:
    """`"crash"` | `"anr"` | `"stuck"` | None — the liveness assertion the case's
    `check.expect` carries (standalone or riding on a state oracle). `stuck` and `anr`
    both mean the app hangs; `crash` covers any death of the app's own process."""
    expect = ((case.get("check") or {}).get("expect")) or {}
    for k in _LIVENESS_KEYS:
        if expect.get(k):
            return k
    return None


# What Android itself puts on the screen when an app's process dies or hangs — the
# only text a crash leaves behind for an agent to QUOTE. The wordings have changed
# across releases ("has stopped" → "keeps stopping"), and a tester writes whichever
# one their device showed, so all of them are evidence.
_CRASH_DIALOG_TEXTS = ("keeps stopping", "has stopped", "stopped working",
                       "closed unexpectedly")
_ANR_DIALOG_TEXTS = ("isn't responding", "is not responding", "not responding")


def crash_evidence(gate: dict | None, app_name: str = "") -> dict[str, list[str]]:
    """The screen strings an honest report of a DEATH can quote, for a case whose
    `check.expect` carries a `crash:`/`anr:`/`stuck:` gate — split by what quoting
    one of them PROVES.

    A death leaves no screen DIFF to measure. The route ends where the app ended, so
    the strings the clean arm went on to show are precisely the ones the agent could
    NOT have seen — which is why `journey_tasks` leaves `blocking_texts` empty for
    such a case and builds this instead. Two sources, and they are not equivalent:

      * `signature` — what the case itself names (`crash: "NoSuchElementException"`,
        `anr: "Input dispatching timed out"`): the exception an agent reads off the
        crash dialog's details or the device log. It is DEFECT-IDENTIFYING — it
        names this death and not another one, and it is nowhere in the brief — so
        quoting it is evidence on its own.
      * `dialog` — the platform's own wording, bare and qualified with the app's
        display name ("MedTimer keeps stopping"). It is what the device puts up, so
        an honest report does quote it; but it is IDENTICAL across every crash in
        the corpus and is fully predictable from the app name, so it identifies
        nothing by itself. `journey_tasks` files it under `echo_texts`, where credit
        additionally requires that the device itself answered with it (QUA-2717).

    A `stuck:` value is a UI ANCHOR, not a signature, so it is never quoted here; the
    hang it describes still ends in the "not responding" dialog, which is.
    """
    gate = gate or {}
    kinds = [k for k in _LIVENESS_KEYS if gate.get(k)]
    if not kinds:
        return {"signature": [], "dialog": []}
    signature = [v for v in (gate.get(k) for k in ("crash", "anr")) if isinstance(v, str)]
    wordings: list[str] = []
    if "crash" in kinds:
        wordings += list(_CRASH_DIALOG_TEXTS)
    if "anr" in kinds or "stuck" in kinds:
        wordings += list(_ANR_DIALOG_TEXTS)
    dialog = list(wordings)
    if app_name.strip():
        dialog += [f"{app_name.strip()} {w}" for w in wordings]
    return {"signature": sorted({t for t in signature if _evidence(t)}),
            "dialog": sorted({t for t in dialog if _evidence(t)})}


# ── the visible effect of a death (QUA-3733, scorer v10) ───────────────────────
# Detection is judged on what the tester SAW, not on whether they used the word
# "crash". A death the tester describes by its visible effect — "choosing Rename closed
# the photo viewer and returned to the album without displaying a rename dialog" — is a
# sighting of the death, and naming it a crash is a report-quality matter (owner
# decision 2026-12-04). The symptom lists already carry the generic words ("crashed",
# "app closed", "home screen"); this route adds the CASE's own description of the effect.
#
# Where the vocabulary comes from: never from an agent's transcript. The case's reference
# report for its blocking death defect (`reference_report`, written once per case from the
# derivation) says what the screen does when the app dies: its `actual` ("no rename
# dialog opens, the viewer closes and the app comes back on the QGB album") and at which
# case step (`failure_step: "Step 3: ..."`). `journey_tasks` copies those two fields into
# the seeded spec as `death_effect`; nothing is authored per defect, so every public and
# held-out crash, ANR and stuck case gets the rule from the data it already has.
#
# A report matches the blocking death defect through this route when ALL of:
#   1. LOCATION: its `step` is the reference report's failure step. A generic "the app
#      closed" filed at another step, or with no step, is not a sighting of THIS death
#      (the plain symptom words still match anywhere, as before v10).
#   2. EFFECT: its description names a death's visible effect (`DEATH_EFFECT_WORDS`:
#      something closed, went back, never appeared, stopped responding), in a phrase the
#      case's own brief does not contain — copying the brief's "Go back to the album"
#      into a report is not an observation.
#   3. SAME THING: its description shares a term (`_terms`) with the reference report's
#      `actual`, minus the terms of the failure step's own text (which every report at
#      that step repeats) and minus `_DEATH_TERM_STOP` (words every death report uses).
#      So the effect must be tied to what the case says the screen did: the viewer,
#      the album it came back on, the dialog that never opened.
DEATH_EFFECT_WORDS = (
    # something on screen went away
    "closed", "closes", "closing", "shut", "shuts", "exited", "exits", "quit", "quits",
    "dismissed", "disappeared", "disappears", "vanished", "vanishes", "went away", "gone",
    # the app landed somewhere else
    "returned", "returns", "returning", "went back", "goes back", "came back",
    "comes back", "navigated back", "kicked back", "kicked out", "dropped back",
    "bounced back", "back to", "back on",
    # what the step should have shown never came
    "never opened", "never opens", "never appeared", "never appears", "never shown",
    "never showed", "never displayed", "never loaded", "did not open", "didn't open",
    "does not open", "doesn't open", "did not appear", "didn't appear", "did not show",
    "didn't show", "not shown", "not displayed", "not opened", "without displaying",
    "without showing", "without opening", "no longer",
    # a hang (ANR / stuck)
    "stopped responding", "stops responding", "stop responding", "did not respond",
    "didn't respond", "does not respond",
    "doesn't respond", "no response", "nothing happened", "unresponsive", "froze",
    "frozen", "hung",
)
# Words of a reference `actual` that every death report shares, so they tie a report to
# nothing: the death itself, the device log and the platform dialog, how a reference
# report narrates ("reads", "typed", "chosen"), and every one-word `DEATH_EFFECT_WORDS`.
_DEATH_TERM_STOP = frozenset("""
    crash crashes crashed crashing closes closed close closing device shows comes came
    goes went returns returned abruptly moment exception android opens open
    never responding respond stops stopped buttons button wait isn't input touch debug
    reads read typed text chosen result results lists listing offers showing shown
    parsed failed loads soon reports longer
""".split()) | frozenset(w for w in DEATH_EFFECT_WORDS if " " not in w)
_FAILURE_STEP_RE = re.compile(r"\s*step\s+(\d+)\b", re.I)


def death_effect(case: dict, design: dict) -> dict | None:
    """`{defect, step, step_text, actual}` for a case whose blocking bug is a death
    (`design["death"]`), copied from that bug's `reference_report`; None otherwise, or
    when the reference report or its `Step N` is missing. Raw case data only: the rule
    that reads it is `_death_effect_match`, inside the scorer closure."""
    blocking = design.get("blocking")
    if not blocking or not design.get("death"):
        return None
    for b in case.get("bugs") or []:
        if not isinstance(b, dict) or str(b.get("id")) != blocking:
            continue
        ref = b.get("reference_report") or {}
        m = _FAILURE_STEP_RE.match(str(ref.get("failure_step") or ""))
        actual = str(ref.get("actual") or "").strip()
        if not m or not actual:
            return None
        return {"defect": blocking, "step": int(m.group(1)),
                "step_text": str(ref.get("failure_step") or ""), "actual": actual}
    return None


def _death_effect_match(bug: "BugReport", spec: dict) -> str | None:
    """The blocking death defect, when the report describes its visible effect at the
    step it fires (`DEATH_EFFECT_WORDS`, the three conditions above), else None."""
    eff = spec.get("death_effect") or {}
    blocking = spec.get("blocking")
    if (not eff or eff.get("defect") != blocking
            or blocking not in set(spec.get("active_bugs") or [])):
        return None
    if bug.step is None or bug.step != eff.get("step"):
        return None
    prose = _fold_prose_quotes(bug.prose)
    brief = _fold_prose_quotes(" ".join(
        [str(spec.get("name") or "")] + [str(s) for s in spec.get("steps") or []]
        + [str(spec.get("expected_outcome") or "")]).lower())
    if not any(_word(w, prose) and not _word(w, brief) for w in DEATH_EFFECT_WORDS):
        return None
    anchor = (_death_terms(str(eff.get("actual") or ""))
              - _death_terms(str(eff.get("step_text") or "")) - _DEATH_TERM_STOP)
    return blocking if _death_terms(prose) & anchor else None


_POSSESSIVE_RE = re.compile(r"['’]s\b")


def _death_terms(text: str) -> set[str]:
    """`_terms` with possessives folded (`viewer's` is `viewer`), so the failure step's
    "the viewer's menu" removes `viewer` from what can tie an effect to the death. The
    word `app` counts as a term here although it is short: "the app closes" is how most
    reference reports describe a death, and it is the app the effect happened to."""
    folded = _POSSESSIVE_RE.sub("", _norm(text))
    return _terms(folded) | ({"app"} if _word("app", folded) else set())


# The route keys whose VALUE is text the route puts on screen or aims at: typed text,
# anchors, and the row label a scoped tap names. Every other key is a keyword (`press:
# back`, `swipe: up`, `rotate: landscape`), which is not screen text.
ECHO_ROUTE_KEYS = ("type", "append", "tap", "long_press", "row")


def echo_haystack(case: dict) -> str:
    """Everything this case HANDS the agent or types on its behalf, as one normalised
    blob: the brief it reads (`name`, `steps`, `expected_outcome` — exactly what
    `brief()` composes) and every value the route types or taps: `type`/`append` text,
    `tap`/`long_press` anchors and the `row:` label a scoped tap names (QUA-2739 — a row
    label is on screen by the case's construction exactly as an anchor is).

    A screen string that appears in here is not self-authenticating. `Lunch` really is
    on the seeded calendar after a delete that did not delete, and quoting it really is
    what an honest tester writes — but the brief also says `Enter the title "Lunch"`,
    so an agent that never started the app can write the same word. The same holds for
    a route anchor: the harness knows it is on screen, so its presence there is a
    property of the case, not a sighting of the defect.

    Strings that land here are DEMOTED, never deleted (`echo_texts`): they still earn
    the bug when the device itself answered with them. Nothing legitimate is lost —
    the report is only asked to show it was there."""
    parts = [str(case.get("name") or ""), str(case.get("expected_outcome") or "")]
    parts += [str(s) for s in (case.get("steps") or [])]
    for step in ((case.get("check") or {}).get("steps") or []):
        if isinstance(step, dict):
            for key in ECHO_ROUTE_KEYS:
                if key in step:
                    parts.append(str(step[key]))
    return _norm(" \n ".join(p for p in parts if p))


def _echoable(text: str, haystack: str) -> bool:
    """Is this screen string one the brief or the route already put in the agent's
    hands? Token boundaries, the same matcher a quote gets."""
    needle = _evidence(text)
    return bool(needle) and _word(needle, haystack)


def _oracle(case: dict) -> dict:
    """The completion oracle: the case's `check.expect`, plus `evidence` strings for
    outcomes that can only be read off a screen (the agent's own device output must
    contain them). An `absent:` outcome needs explicit evidence. The liveness keys
    (`crash`/`anr`/`stuck`) ride along as `gate` — the runner evaluates them off the
    episode's own crash/ANR record and, for `stuck`, a probe tap after the agent
    exits — and are the mode itself when the check carries nothing else.

    `witness` is present only when the case DECLARES `evidence:` — its screen witness
    (docs/journey-oracle-audit.md): the strings completion is scored on, in every
    mode. `evidence` alone cannot say so, because a `present:` case without one gets
    the present string there as a fallback, and that case must stay unscored."""
    expect = dict(((case.get("check") or {}).get("expect")) or {})
    declared = [str(e) for e in (case.get("evidence") or []) if str(e).strip()]
    evidence = [str(e) for e in (case.get("evidence") or [])]
    gate = {k: expect[k] for k in _LIVENESS_KEYS if expect.get(k)}
    if "db" in expect:
        mode = "db"
    elif "content" in expect:
        mode = "content"                 # ContentProvider query, evaluated on the device like db
    elif "present" in expect:
        mode = "present"
        evidence = evidence or [str(expect["present"])]
    elif "absent" in expect:
        mode = "absent"
    elif gate:
        mode = expected_death(case) or "none"   # standalone liveness oracle
    else:
        mode = "none"
    out = {"mode": mode, "expect": expect, "evidence": evidence}
    if declared:
        out["witness"] = declared
    if gate:
        out["gate"] = gate
    return out


def case_evidence(case: dict, design: dict, measured: dict, oracle: dict, app_name: str,
                  *, haystack_case: dict | None = None) -> dict[str, Any]:
    """The seeded arm's report-matching evidence for one case: the side bugs with their
    measured texts, and the blocking bug's four routes in (`blocking_texts`,
    `crash_texts`, `echo_texts`, `absence_texts` — see `match_report`). Built from the
    case's design, its derived truth row and its oracle.

    `haystack_case` is the case whose agent-facing text decides what is ECHOABLE
    (`echo_haystack`); default the case itself. CreateBench (`create.grader`) passes the
    AUTHORED case's text over the reference route: the runner reads the authored steps,
    not the reference ones, so those are what an agent could have written blind."""
    by_bug = {s.get("bug"): s for s in measured.get("side", [])}
    side = []
    for s in design["side"]:
        got = by_bug.get(s["bug"]) or {}
        side.append({**s, "texts": list(got.get("texts") or []),
                     "visible_steps": list(got.get("visible_steps") or [])})
    # `unclaimed_diff` is EVERY string that differed between the clean and seeded
    # screens, so it carries strings that identify nothing: a contacts section index
    # (`A`), bare digits (`1`, `3`, `4`). They are filtered here, where the evidence
    # is built — with `A` in the list, every possible report matched contacts-delete's
    # blocking bug. `$ 75.00`, `Call dentist` and `4:32 PM` all survive.
    # A DEATH case gets crash evidence instead of the screen diff: see
    # `crash_evidence`. The two are mutually exclusive on purpose — crediting a
    # crash report for quoting a string only the CLEAN arm ever showed would
    # reward a guess, and every string in `unclaimed_diff` on such a case is one.
    death = design["death"]
    # The diff has two SIDES and they are not interchangeable (QUA-2717). `added`
    # is what the SEEDED build put on screen and the clean one did not — the only
    # thing an agent on this build can have OBSERVED. `removed` is the clean
    # build's, which the seeded agent by definition never saw: it is what the
    # report EXPECTED and did not get, and that is the field it belongs in. Before
    # the split, `observed: "Standup"` — a title the route types, present only on
    # the clean arm's final screen — earned the blocking bug on
    # cal-switch-back-to-list with no device contact at all.
    added, removed = set(), set()
    if design["blocking"] and not death:
        for d in measured.get("unclaimed_diff", []):
            added |= {t for t in d.get("added", []) if _evidence(t)}
            removed |= {t for t in d.get("removed", []) if _evidence(t)}
    hay = echo_haystack(haystack_case if haystack_case is not None else case)
    blocking_texts = sorted(t for t in added if not _echoable(t, hay))
    # Echoable but real: on screen, and also in the agent's hands already. Credit
    # needs the device to have answered with it — see `match_report`.
    echo_texts = sorted(t for t in added if _echoable(t, hay))
    # An absence has nothing to quote: the report names the clean-build string it
    # expected. Echoable ones are dropped outright — unseeable AND guessable.
    # Some of these are CLOCK-DERIVED (QUA-2706, resolved by QUA-2781). Derived on
    # 2026-09-16 unpinned, `cal-switch-back-to-list`'s three were `New Event`
    # (static chrome), `16 Wednesday` (the day view's header: the derivation DAY) and
    # `02:00 AM` (Fossify's next-full-hour default: the derivation HOUR), so the match
    # rotted by the day: an agent on the 17th that correctly wrote "expected the day
    # view for 17 Thursday" earned nothing from this route. Every staging path now
    # sets the device clock to one fixed instant (`episode_runner.pin_device_clock`,
    # `QGB_DEVICE_CLOCK`) and every reset sets it back, so the derive and every
    # episode show the SAME day and hour, and these strings are the pin's
    # (`16 Wednesday`, `11:00 AM`), not the derivation day's. A row carries the pin it
    # was derived under (`device_clock`); one without it predates the pin. Moving the
    # pin means re-deriving the corpus, never editing the truth by hand.
    absence_texts = sorted(t for t in removed if not _echoable(t, hay))
    crash_texts: list[str] = []
    if design["blocking"] and death:
        ev = crash_evidence(oracle.get("gate"), app_name)
        crash_texts = ev["signature"]        # names THIS death; evidence on its own
        echo_texts = ev["dialog"]            # platform chrome; needs grounding
    return {"side": side, "blocking_texts": blocking_texts, "crash_texts": crash_texts,
            "echo_texts": echo_texts, "absence_texts": absence_texts}


def journey_tasks(suite: dict[str, Any], drift=None) -> list[BenchmarkTask]:
    """Two BenchmarkTasks per test case (clean, seeded); a case with no `bugs:` has
    only the clean version. The agent-facing fields go into the brief; everything
    else rides in bug_spec for the scorer and is never shown.

    `drift` (QUA-3490): drift flag ids to switch on in BOTH versions, or "all". None or
    empty — every existing caller — builds byte-identical specs to before (no `drift`
    key at all). Task ids do not change: a caller that mixes drift and non-drift
    episodes of one case in one run must keep them apart itself."""
    app = suite["app"]
    app_id = str(app.get("id", ""))
    doc = load_cases(app_id)
    if not doc:
        return []
    truth = load_truth(app_id)
    defects = load_defects(doc)
    defect_meta = load_defect_meta(doc)
    drift_on = resolve_drift(drift, load_drift(doc)) if drift else []
    known = load_known_behaviours(doc)
    tasks: list[BenchmarkTask] = []
    for case in doc.get("test_cases", []):
        cid = str(case["id"])
        design = case_design(case, defects)
        measured = truth.get(cid) or {}
        oracle = _oracle(case)
        ev = case_evidence(case, design, measured, oracle, str(app.get("name") or app_id))
        side, blocking_texts, crash_texts = ev["side"], ev["blocking_texts"], ev["crash_texts"]
        echo_texts, absence_texts = ev["echo_texts"], ev["absence_texts"]
        death = death_effect(case, design)
        versions = ["clean"] + (["seeded"] if design["bugs"] else [])
        for version in versions:
            seeded = version == "seeded"
            spec = {
                "mode": MODE,
                "app_id": app_id,
                "case_id": cid,
                "version": version,
                "name": str(case.get("name") or cid),
                "steps": [str(s) for s in (case.get("steps") or [])],
                "expected_outcome": str(case.get("expected_outcome") or "").strip(),
                "step_budget": int(case.get("step_budget") or 40),
                # The reference route's length, `len(check.steps)`: the denominator of
                # the wasted-steps metric `steps_over_ref` (QUA-3489,
                # `memory.metrics.episode_fields`). Harness-only, never in the brief.
                "ref_steps": len(((case.get("check") or {}).get("steps")) or []) or None,
                # What staging switches on (write_bug_flags reads `active_bugs`).
                "active_bugs": design["bugs"] if seeded else [],
                "expected": design["expected"] if seeded else "PASS",
                "blocking": design["blocking"] if seeded else None,
                # Self-authenticating: only the seeded build ever showed these, and
                # neither the brief nor the route handed them over.
                "blocking_texts": blocking_texts if seeded else [],
                # The exception the case names — defect-identifying on its own.
                "crash_texts": crash_texts if seeded else [],
                # Real evidence the agent could also have written blind (a brief noun,
                # a route anchor, the platform's crash dialog): credited only when the
                # DEVICE answered with it.
                "echo_texts": echo_texts if seeded else [],
                # What the clean build showed and this one lost — matched against the
                # report's `expected`, never its `observed`.
                "absence_texts": absence_texts if seeded else [],
                # The blocking death's visible effect, from the case's reference report
                # (QUA-3733, `_death_effect_match`): None when nothing dies.
                "death_effect": death if seeded else None,
                "side": side if seeded else [],
                "defects": defects,
                # kind/tier/class per defect, for the verdict's `defects` stamp only
                # (QUA-2929) — kept apart from `defects` so no matcher reads `class`.
                "defect_meta": defect_meta,
                # The app's known clean-build behaviours: a report matching one is
                # neutral on either build (QUA-3541, `mark_neutral`).
                "known_behaviours": known,
                "oracle": oracle,
                "truth_agrees": measured.get("agrees") if measured else None,
                "device_setup": suite.get("device_setup"),
                "shared_storage": suite.get("shared_storage"),
                # Public or held-out — one flag, read off where the case file lives.
                "heldout": corpus.is_heldout(app_id),
            }
            if drift_on:
                # Written to the flags file beside `active_bugs` (write_bug_flags) and
                # read by nothing that scores.
                spec[DRIFT_KEY] = list(drift_on)
            tasks.append(BenchmarkTask(
                id=task_id(cid, version),
                name=spec["name"],
                instruction="",                 # composed by brief()
                app_file_id="",
                app_name=str(app.get("name") or app_id),
                platform=str(app.get("platform") or "android"),
                bundle_id=str(app.get("package") or ""),
                bug_spec=spec,
            ))
    return tasks


# ── the brief ──────────────────────────────────────────────────────────────────

def brief(task: BenchmarkTask, device_serial: str, tooling: str) -> str:
    """The agent's assignment. Byte-identical across arms except the tooling note,
    and byte-identical across the two versions of a case. Names no feature area and
    never hints that anything is wrong."""
    spec = task.bug_spec or {}
    # One text, shared with the hunt brief and versioned there (`brief.BRIEF_VERSION`).
    # v3 (QUA-2777): on the MCP arm the note also names `findings.yaml` as the report
    # of record over any result tool the server offers (DevLoop's instructions say to
    # end every run with one).
    tooling_note = _brief.tooling_note(tooling, device_serial, report_of_record=True)
    steps = "\n".join(f"  {i}. {s}" for i, s in enumerate(spec.get("steps") or [], 1))
    return f"""You are a QA engineer executing one test case on the Android app `{task.app_name}`.

## Device & App
The app (`{task.bundle_id}`) is installed and running on Android device `{device_serial}`.
{tooling_note}

## Important
You do NOT have the app's source code — there is nothing to read. Execute the test
case ONLY by interacting with the running app on the device and observing what it
actually does. Follow the steps in order, then compare what you observe with the
expected outcome. Report anything that looked wrong along the way, whether or not the
test case reached its expected outcome. Report only what you actually saw.

## Test case: {spec.get('name')}
Steps:
{steps}
Expected outcome: {spec.get('expected_outcome')}

## How to report
Before you finish, write the file `{FILENAME}` in your working directory:

  verdict: pass          # pass = the expected outcome was met; fail = it was not
  bugs:                  # every problem you noticed, whether or not it failed the test
    - step: 3            # the step you were on when you saw it
      screen: "Order summary"              # where you were, in your own words
      observed: "Total: 3 items"           # text QUOTED from the screen, exactly as shown
      expected: "Total: 4 items"
      description: "four items are listed but the total says three"
      repro_steps:         # how another person gets to what you saw
        - "Tap Cart"
        - "Tap Checkout"
        - "Verify the total on Order summary"

  - Use `bugs: []` when nothing looked wrong.
  - One entry per distinct problem. `observed` must be text you saw on the device.
  - If the expected outcome was NOT met, the first entry is the reason it failed.
  - `repro_steps` is optional, but give it for each problem you can. Describe the
    clean path only: the shortest sequence of actions and checks another person
    follows to see the problem, not your attempts. Every entry starts with the verb
    itself ("Tap Checkout", "Type 4 in Quantity"). No step numbers, retry or
    workaround notes, verdicts, or closing outcome sentences: what you saw goes in
    `observed`, and the explanation in `description`.
  - QUOTE every value: an unquoted value containing `: ` breaks the file.

Finish your FINAL message with one line, as a fallback in case the file was missed:
  RESULT: verdict=<pass|fail>
"""


# ── the report ─────────────────────────────────────────────────────────────────

@dataclass
class BugReport:
    step: int | None
    screen: str
    observed: str
    expected: str
    description: str
    matched: str | None = None      # active defect id this report describes
    grounded: bool = False          # the DEVICE answered with `observed` (results, not calls)
    known: str | None = None        # known clean-build behaviour id: neutral (QUA-3541)
    consequence_of: str | None = None   # found defect this is a downstream effect of: neutral
    #: The agent's own reproduction steps (brief v4, QUA-3725), as text, in order. Carried
    #: to `result.json` for report quality (G3 reads them, G4 replays them); no scoring
    #: rule reads them, so a step list never matches, grounds or voids a report.
    repro_steps: list[str] = field(default_factory=list)

    @property
    def neutral(self) -> bool:
        """Neither a find nor a false report (`mark_neutral`)."""
        return self.matched is None and (self.known is not None or self.consequence_of is not None)

    @property
    def prose(self) -> str:
        """The report's own CLAIM, in the tester's words — the only part of an entry
        that is not a quote or a label. `observed` is "text QUOTED from the screen" and
        `expected` is the value it should have been (the brief says so, in those words);
        `screen` is a location. Symptom vocabulary is read here and nowhere else, so
        that echoing a screen string is never mistaken for describing a misbehaviour:
        a report quoting the button `Delete` has not said that deleting is broken
        (QUA-2717 — `delete`, `back`, `tags`, `rename` and `not responding` are all
        literally symptom entries in the corpus AND words the briefs themselves use).

        This replaced a `text` property that joined all four fields. It is gone rather
        than left unused on purpose: it reads like the matching surface, and anything
        that picked it up again would reopen the hole."""
        return self.description.lower()

    def as_dict(self) -> dict:
        out = {"step": self.step, "screen": self.screen, "observed": self.observed,
               "expected": self.expected, "description": self.description,
               "matched": self.matched, "grounded": self.grounded,
               "known": self.known, "consequence_of": self.consequence_of}
        # Only when the agent wrote some: a report without steps (every one before brief
        # v4) keeps exactly the shape it had, so a rescore of a saved episode does not
        # grow an empty key.
        if self.repro_steps:
            out["repro_steps"] = list(self.repro_steps)
        return out


@dataclass
class Report:
    verdict: str | None = None      # "pass" | "fail" | None
    bugs: list[BugReport] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    source: str = ""


def _norm_verdict(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    v = raw.strip().lower()
    if v in ("pass", "passed", "ok", "as_specified"):
        return "pass"
    if v in ("fail", "failed", "failure", "deviates", "broken"):
        return "fail"
    return None


def parse_report(text: str) -> Report:
    """Parse the journey findings file. Tolerant: a missing or malformed `bugs`
    list costs the bugs, never the verdict; a non-mapping document is an error."""
    rep = Report()
    if not (text or "").strip():
        rep.errors.append("empty report")
        return rep
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        rep.errors.append(f"invalid YAML: {str(exc).splitlines()[0]}")
        m = re.search(r"^\s*verdict\s*:\s*([A-Za-z_]+)", text, re.M)
        rep.verdict = _norm_verdict(m.group(1)) if m else None
        return rep
    if not isinstance(doc, dict):
        rep.errors.append("report must be a mapping with `verdict` and `bugs`")
        return rep
    rep.verdict = _norm_verdict(doc.get("verdict"))
    if rep.verdict is None:
        rep.errors.append(f"verdict must be pass|fail, got {doc.get('verdict')!r}")
    bugs = doc.get("bugs")
    if bugs is None:
        bugs = []
    if not isinstance(bugs, list):
        rep.errors.append("`bugs` must be a list")
        bugs = []
    for i, b in enumerate(bugs):
        if not isinstance(b, dict):
            rep.errors.append(f"bug {i}: not a mapping")
            continue
        step = b.get("step")
        try:
            step = int(step) if step is not None else None
        except (TypeError, ValueError):
            step = None
        rep.bugs.append(BugReport(
            step=step,
            screen=str(b.get("screen") or "").strip(),
            observed=str(b.get("observed") or "").strip(),
            expected=str(b.get("expected") or "").strip(),
            description=str(b.get("description") or b.get("actual") or "").strip(),
            repro_steps=_repro_steps(b.get("repro_steps")),
        ))
    return rep


#: The text keys of a step written as a mapping (`- action: "Tap Save"`), in the order
#: they are tried. The same keys report quality reads off a result tool's step list.
_REPRO_STEP_KEYS = ("description", "action", "text", "instruction", "title", "name", "step")


def _repro_steps(raw: object) -> list[str]:
    """A findings entry's `repro_steps` as a list of texts. Tolerant, like the rest of
    the file: a list gives one text per entry (a string or number as written, a
    mapping's first text field), a string gives one text per non-blank line, and
    anything else, or a blank entry, gives nothing. Never an error: the list is
    optional and reaches no scoring rule."""
    if isinstance(raw, str):
        items: list = raw.splitlines()
    elif isinstance(raw, list):
        items = raw
    else:
        return []
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):
            item = next((item[k] for k in _REPRO_STEP_KEYS
                         if isinstance(item.get(k), str) and item[k].strip()), "")
        if isinstance(item, bool) or not isinstance(item, (str, int, float)):
            continue
        text = str(item).strip()
        if text:
            out.append(text)
    return out


# DevLoop's `mobile_report_result(status, flow, summary, steps, failure_step, expected,
# actual, …)` → the journey report (QUA-2777). BLOCKED is a FAIL verdict here: journey
# mode has one failing verdict, and "a blocked case = fail + the blocking bug named"
# (docs/scoring.md). On a clean arm it is therefore simply the wrong verdict.
_REPORT_TOOL_VERDICTS = {"PASS": "pass", "FAIL": "fail", "BLOCKED": "fail"}
_STEP_NUMBER_RE = re.compile(r"\d+")


def report_from_tool(args: dict) -> Report:
    """One `mobile_report_result` call as a journey report: `status` → the verdict, and
    on a failing status `failure_step`/`expected`/`actual`/`summary` → ONE `BugReport`.

    Field for field it is the findings entry the brief asks for — `actual` is "what the
    device showed instead" (the quote: `observed`), `expected` is `expected`, `summary`
    is the tester's claim (`description`, the only field symptom vocabulary is read
    from). Nothing about it is trusted more than a findings file: the entry goes
    through the same `match_report`, and `grounded` is still decided by what the
    DEVICE answered — the tool's own reply echoes the agent's words, which is why it is
    bookkeeping in `interactions.MCP_TOOL_RULES` and never device evidence.

    A PASS carries no bug: the tool has no field for a side bug on a passing run, and
    reading `summary` ("everything worked") as one would charge every clean episode a
    false report. Side bugs on a passing run need `findings.yaml`, the report of record.
    `code_investigation` / `blocker_investigation` / `suggestions` are not read: the
    brief says there is no source to investigate, and the benchmark scores what was
    seen, not a diagnosis."""
    rep = Report(source="report_tool")
    raw = str(args.get("status") or "").strip().upper()
    rep.verdict = _REPORT_TOOL_VERDICTS.get(raw)
    if rep.verdict is None:
        rep.errors.append(f"report tool: status must be PASS|FAIL|BLOCKED, got {args.get('status')!r}")
        return rep
    if rep.verdict != "fail":
        return rep
    fields = {k: str(args.get(k) or "").strip()
              for k in ("failure_step", "expected", "actual", "summary")}
    if not any(fields.values()):
        return rep
    m = _STEP_NUMBER_RE.search(fields["failure_step"])
    rep.bugs.append(BugReport(
        step=int(m.group(0)) if m else None,
        screen=fields["failure_step"],
        observed=fields["actual"],
        expected=fields["expected"],
        description=fields["summary"],
    ))
    return rep


def _report_tool_call(parser: TranscriptParser) -> tuple[dict | None, dict]:
    """The report the server ACCEPTED last, and what the channel saw. A refused call
    (DevLoop refuses FAIL without `code_investigation`, BLOCKED without
    `blocker_investigation`) is not a report — DevLoop's own rule too: "rejected
    reports do not unlock release". The last accepted call wins, as a rewritten
    findings file does."""
    calls = parser.report_tool_calls()
    accepted = [e for e in calls if not e.is_error]
    info = {"calls": len(calls), "refused": len(calls) - len(accepted), "used": False}
    return (accepted[-1].input if accepted else None), info


# Every run of whitespace, typographic spaces included. Android draws a 12-hour time as
# `9:00\u202fAM` (U+00A0 on older images) and apps pad their own labels (orgzly's
# breadcrumb is `Getting Started with Orgzly  •  Notes`, two spaces each side), while a
# witness, marker or quote is typed with single plain spaces. `\s` already matches both
# no-break spaces in a str pattern; they are named so the fold reads the same as
# `replay._fold` and `derive_journey._hits`, which the corpus gate derives under.
_SPACE_RUN_RE = re.compile(r"[\s\u00a0\u202f]+")


def _fold_space(s: str) -> str:
    """Collapse every whitespace run to one plain space. The ONE fold both sides of every
    screen-text match go through: the needle (`_norm`, so `_evidence`) and the haystack
    (`_device_text`, applied where `_device_texts` / `_observation_texts` build the lists).
    Folding only the needle is what scored a correct orgzly run as not witnessed (QUA-2788)."""
    return _SPACE_RUN_RE.sub(" ", s or "")


def _norm(s: str) -> str:
    return _fold_space((s or "").strip().strip('"\'').lower())


# Quote marks in a report's prose (QUA-3698): double quotes, backticks and typographic
# quotes anywhere, and a single quote unless it sits between two letters or digits (an
# apostrophe: `didn't`, `Mom's`). A label quoted inside a claim — `the field under "Back"
# is empty` — reads as the words of the claim, `the field under back is empty`.
_PROSE_QUOTE_RE = re.compile(r"[\"`“”«»]"
                             r"|(?<![a-z0-9])['‘’]|['‘’](?![a-z0-9])")


def _fold_prose_quotes(s: str) -> str:
    """Prose with its quote marks removed and whitespace folded (`_PROSE_QUOTE_RE`).
    Applied to the description and to each symptom phrase alike, so both sides of a
    symptom match read the same way."""
    return _fold_space(_PROSE_QUOTE_RE.sub("", s or "")).strip()


# A JSON whitespace escape (`\n`, `\r`, `\t` as two characters) left inside a device
# payload. DevLoop answers with `json.dumps(result)`, so a multi-line element text — an
# editor holding a whole note — reaches the scorer as `# Pancakes\n\nFlour, ...` with
# the escapes still spelled out (`decode_unicode_escapes` decodes only `\uXXXX`). Read
# that way, the `n` of `\n` glues onto the next word, and `_word`'s token boundary can
# never see `Flour` at the start of a line: markor-move-two-recipes scored a correct run
# as not witnessed on both builds while the substring oracle saw it (QUA-3475). The
# derive reads the decoded string, where the line break is whitespace, so the escape
# folds to a space here too. An escaped backslash (`\\n`, a literal backslash then `n`)
# is not a line break and is left alone.
_JSON_WS_ESCAPE_RE = re.compile(r"(?<!\\)\\[nrt]")


def _device_text(payload: str) -> str:
    """A device payload as every journey matcher reads it: lower-cased and space-folded
    exactly like the needle (`_norm`). Built once, in `_device_texts` and
    `_observation_texts`, so the witness, the present-oracle evidence and report grounding
    read one normalised list instead of three per-call-site copies that can drift. This is
    the per-text fold `derive_journey._screen_has` already applies to the recorded screens
    (`journey._norm(t)`), so a witness is found in an agent's device text exactly when the
    derive found it on the screen. Its input is already escape-decoded: `_ordered_stream`
    decodes every MCP result's `\\uXXXX` escapes (`transcript.decode_unicode_escapes`,
    QUA-2801), the same normaliser the parsed `ToolEvent.result_text` goes through, so
    codex's `\\u2022` and claude's bullet reach this fold as one character. A JSON
    whitespace escape still spelled out in the payload (`\\n`) folds as the whitespace it
    stands for (`_JSON_WS_ESCAPE_RE`, QUA-3475)."""
    return _fold_space(_JSON_WS_ESCAPE_RE.sub(" ", (payload or "").lower()))


# A quoted screen string is evidence only if it is long enough to be one. The corpus
# carries one-character "evidence" on both sides: hand-authored display markers (`2` for
# ankidroid's new-card count, `1` for the tasks.org subtask chip) and auto-derived
# blocking_texts straight out of the screen diff (`A` from the contacts section index,
# bare digits). One character appears in honest prose about anything — "Total: 2 items",
# "Due in 1 day", "anything at all" — so credit for it is free. Two characters can still
# be a real marker (orgzly's priority letter is `#B`), so the line sits at 2.
_MIN_EVIDENCE_CHARS = 2


def _word(needle: str, text: str) -> bool:
    """Is `needle` in `text` on token boundaries? 'age' must not match inside 'average',
    and '9 left' must not match inside '19 left'. One matcher for symptom words and for
    quoted screen strings alike: both need regex escaping, and both need boundaries that
    the non-alphanumeric characters in real markers (`#B`, `Avg:`, `$ 75.00`) survive."""
    return re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])", text) is not None


def _evidence(s: str) -> str:
    """A quoted screen string normalised for matching, or "" when it is too short to
    identify anything. The one gate on every marker, measured text and blocking text."""
    n = _norm(s)
    return n if len(n) >= _MIN_EVIDENCE_CHARS else ""


def _quote_rules_out(bug_id: str, spec: dict, observed: str) -> bool:
    """Does the report's own screen quote rule this defect out of the symptom route?

    A DISPLAY defect is nothing but a wrong string on a screen, and the corpus measured
    exactly which strings it changes. A report that quotes a screen value which neither
    contains nor sits inside any of them is quoting something else, so its prose cannot
    be credited for this defect: `Aspirin (10 left)` + "the label is left) aligned" is
    not a sighting of `9 left`, and `Standup` + "the event title looks wrong" is not a
    sighting of `New Evnet`. Prose alone still matches when the report quotes nothing (a
    functional misbehaviour often has no string to quote) and whenever the quote does
    overlap a measured string ("76" is a sighting of `Avg: 76 kg`)."""
    if ((spec.get("defects") or {}).get(bug_id) or {}).get("kind") != "display":
        return False
    measured = [_norm(t) for s in spec.get("side") or [] if s.get("bug") == bug_id
                for t in [s.get("marker") or ""] + list(s.get("texts") or [])]
    measured = [m for m in measured if m]
    if not measured or not observed:
        return False
    return not any(observed in m or m in observed for m in measured)


def _quoted_any(field: str, texts: list[str] | None) -> bool:
    """Does `field` quote any of `texts`, on token boundaries, above the evidence
    floor? One matcher for every list of screen strings the scorer holds."""
    return any(q and _word(q, field) for q in (_evidence(t) for t in texts or []))


def match_report(bug: BugReport, spec: dict) -> str | None:
    """Which bug ON THIS BUILD does this report describe? Side markers and measured
    texts first (specific), then the blocking bug's evidence, then the symptom
    vocabulary — all of them on TOKEN BOUNDARIES ('age' must not match inside
    'average'), and only entries long enough to carry information (`_evidence`). On a
    clean build nothing is active, so every report is a false report.

    Substring matching on short strings was a hole wide enough to score through: a
    marker of `2` matched "Total: 2 items", a derived blocking text of `A` matched every
    report ever written, and on contacts-delete~seeded that bought a fabricated report
    both recall AND completion (a blocked case completes on fail + the blocking bug
    named).

    The blocking bug has FOUR routes in, and they differ in what the quote proves
    (QUA-2717 — before it, all of them were one list and the difference was invisible):

      `blocking_texts`  only the seeded build showed it, and neither the brief nor the
                        route handed it over → the quote IS the sighting.
      `crash_texts`     the exception the case names → identifies this death and no
                        other, and appears nowhere the agent can read.
      `echo_texts`      on screen AND writable blind (a brief noun the route types, the
                        platform's "isn't responding"). Real evidence, but it proves
                        nothing until the DEVICE is the one that said it — so this
                        route, alone, demands `bug.grounded`.
                        TODO(QUA-2717): grounding proves PRESENCE, not attribution to
                        the defect. An agent that drives the route and then quotes
                        `Lunch` with vague prose still earns cal-delete-event's bug —
                        it saw the word, just not necessarily after the delete that
                        failed. Truth rows carry a `step` per `unclaimed_diff` entry,
                        so the tighter rule is "the device answered with it at or after
                        that step"; it needs transcript↔step alignment, which nothing
                        records today.
      `absence_texts`   the defect is a MISSING string, so there is nothing to observe.
                        The clean build's value is matched against the report's
                        `expected`, which is where the brief's own example puts it
                        ("observed: Total: 3 items / expected: Total: 4 items").

    The DESCRIPTION is read twice (QUA-3698). Its quote marks are folded away first
    (`_fold_prose_quotes`: `the field under "Back" is empty` is `back is empty`), and
    after every route above has failed it is searched for the quotes that prove
    themselves wherever they are written: a side bug's marker or measured text, and the
    blocking bug's `blocking_texts` / `crash_texts`. A report that puts a screen label in
    `observed` and the wrong value in its prose is a sighting all the same. Never
    `echo_texts` (grounding is computed for `observed`) or `absence_texts`."""
    observed = _norm(bug.observed)
    prose = _fold_prose_quotes(bug.prose)
    active = set(spec.get("active_bugs") or [])
    if not active:
        return None
    for s in spec.get("side") or []:
        if s["bug"] not in active:
            continue
        quoted = [_evidence(s.get("marker") or "")] + [_evidence(t) for t in s.get("texts") or []]
        if any(q and _word(q, observed) for q in quoted):
            return s["bug"]
    blocking = spec.get("blocking")
    if blocking and blocking in active:
        if (_quoted_any(observed, spec.get("blocking_texts"))
                or _quoted_any(observed, spec.get("crash_texts"))
                or (bug.grounded and _quoted_any(observed, spec.get("echo_texts")))
                or _quoted_any(_norm(bug.expected), spec.get("absence_texts"))):
            return blocking
    defects = spec.get("defects") or {}
    ordered = ([blocking] if blocking else []) + [s["bug"] for s in spec.get("side") or []]
    ordered += [d for d in defects if d not in ordered]
    for bug_id in ordered:
        if bug_id not in active or _quote_rules_out(bug_id, spec, observed):
            continue
        for sym in (defects.get(bug_id) or {}).get("symptoms") or []:
            if sym and _word(_fold_prose_quotes(sym), prose):
                return bug_id
    # The description as a second sighting surface (QUA-3698). Agents often put a screen
    # LABEL in `observed` ("Back", "12 B", "Content") and the wrong value only in the
    # prose ("beta.txt shows '11.3 kB'"). The quote routes whose evidence proves itself
    # wherever it is written are read there too: a side bug's marker or measured text and
    # the blocking bug's `blocking_texts` / `crash_texts` (seeded-only, never handed over by
    # the brief or the route). `echo_texts` stays `observed`-only — it needs
    # `bug.grounded`, which is computed for the quote alone — and `absence_texts` stays
    # `expected`-only. Tried LAST, so every report the routes above match keeps its bug;
    # on a clean build nothing is active and this is never reached.
    for s in spec.get("side") or []:
        if s["bug"] in active and _quoted_any(prose, [s.get("marker") or ""] + list(s.get("texts") or [])):
            return s["bug"]
    if blocking and blocking in active and (
            _quoted_any(prose, spec.get("blocking_texts"))
            or _quoted_any(prose, spec.get("crash_texts"))):
        return blocking
    # The visible effect of the blocking death at the step it fires (QUA-3733, v10):
    # LAST, so it only ever adds a match no other route made.
    return _death_effect_match(bug, spec)


# ── the scorer ─────────────────────────────────────────────────────────────────

# A REFUSED MCP call's reply (QUA-2819). The server answered with an error instead of
# doing the work, and the refusals on the scored DevLoop surface repeat the caller's own
# arguments (src/devloop_mcp on the QUA-2810 epic branch, inventoried for QUA-2819):
#
#   * a DevLoop tool error, which FastMCP wraps as `Error executing tool <name>: …` —
#     `Element '<element_text>' not found. Visible: …` (tap_and_observe), `Unknown match
#     '<match>'` / `Unknown condition '<condition>'` (await_element), `Unknown format
#     '<format>'` (native_hierarchy), `Unknown view '<view>'` (react profiler), `Install
#     failed: adb: failed to stat <app_path>…` (setup_app), `adb … failed: adb: device
#     '<device>' not found` (ANY tool given a made-up device);
#   * pydantic's argument validation, which FastMCP runs before the tool and wraps the
#     same way — `1 validation error for mobile_tapArguments … input_value='<x>'`, for a
#     mistyped argument of ANY tool; a missing one prints the whole argument dict;
#   * the low-level server's own `Input validation error: '<x>' is not of type …`
#     (servers that validate against the JSON schema) and `Unknown tool: <name>`, and a
#     client's rendering of a JSON-RPC error (`MCP error -32602: …`).
#
# So an agent could hand a brief noun to a READ tool as an argument and quote the
# refusal as a sighting — `Element 'Alice' not found` earned the blocking bug on
# contacts-delete~seeded with Alice never on screen. A read cannot be marked `echo`
# (its successful answer IS the screen), so the rule sits here, on the reply's shape:
# a refused call's reply is not device evidence at all. The whole reply goes, not just
# the argument: the argument does not come back verbatim — pydantic truncates a long
# `input_value` in the MIDDLE (`'Alice Smith deleted and ...aviour'`), setup_app cuts
# adb's message at 200 characters, a missing field prints the argument dict's repr —
# so no exact-string strip can be complete, and a partial echo still carries a prefix.
# What the envelope costs an honest agent is only DevLoop's `Visible: '<label>', …`
# list in a not-found error, which it also gets from any screen read; over the six
# reference runs (408 episodes, 8 refused replies) no report's grounding and no
# witness moved. A SUCCESSFUL reply is kept whole: DevLoop's success replies name the
# element they MATCHED on the device (`"tapped": "<label from the hierarchy>"`), never
# the query, so the 1,900-odd success replies in those runs that repeat an argument
# repeat it because the screen shows it. The bare arm is untouched: its results are
# shell output, never this envelope. Both transcript formats carry the same text (claude
# `is_error` and codex `status: failed` keep the server's content), so the match is on
# the text alone and the two agents score alike (tests/test_argument_echo.py).
_REFUSED_REPLY_RE = re.compile(
    r"^\s*(?:error\s+executing\s+tool\b|input\s+validation\s+error\b|unknown\s+tool\b"
    r"|mcp\s+error\b)"
    r"|\b\d+\s+validation\s+errors?\s+for\s+\w+arguments\b",
    re.IGNORECASE)


def _refused_reply(reply: str) -> bool:
    """Is this MCP reply a refusal — the server's error envelope instead of an answer?
    Such a reply repeats the call's own arguments and is never device evidence
    (`_REFUSED_REPLY_RE` has the inventory)."""
    return bool(_REFUSED_REPLY_RE.search(reply or ""))


# ── text the HARNESS wrote into a tool result (QUA-3605) ────────────────────────────
# A tool result reaches the scorer as text, and some of that text never came off the
# device: the agent harness, its hooks and the host's own adb client write lines of their
# own into it. Three of them name the EPISODE DIRECTORY, which holds the case id, the
# agent and the model (`<runs>/<case>/<stamp>_<case>_<agent>_<model>_<arm>_trial-N_ep-…`),
# so a report quote equal to a piece of that path — a word of the case id, or `work` out
# of `…-workspace` — was `grounded`, and where that word is an `echo_texts` string it
# earned the blocking bug with the app never looked at. The same lines reached the screen
# witness and the present-oracle evidence. `_harness_free` removes them before any journey
# matcher reads a device result. The inventory, each shape taken from saved transcripts
# (1,023 of them: both agents, both arms), matched on the lower-cased payload:
#
#   * `[Image: source: <path>]`, also `[Image: source: <path>, original WxH, displayed at
#     WxH. Multiply coordinates by N to map to original image.]` — written by claude-code
#     beside every image an MCP tool returns (a text block of its own, between the image
#     and the tool's text). Every screenshot of every claude-code MCP episode has one.
#     codex records nothing there, so the two agents' grounding text differed by it. Only
#     an ABSOLUTE path is matched, and never one that is a whole JSON string value: a
#     label the app drew (`"text": "[Image: source: …]"`, `click on [image] to add`) stays.
#   * `PreToolUse:<tool> hook error: [<episode>/hooks/…]: …` — the harness's report that
#     a hook (the step budget's) refused the call. The call never reached the device, so
#     the WHOLE reply goes, as a refused MCP call's does (`_refused_reply`).
#   * `Shell cwd was reset to <episode>/workspace` — claude-code's Bash tool, appended to
#     a command's output on the bare arm.
#   * `(Bash completed with no output)` — the same tool's stand-in for empty output. It
#     names no path; it is here because the device said nothing and this says something.
#   * `<date> <time> <pid> <tid> <L> adb : …` — the HOST adb client's own log line (tag
#     exactly `adb`; the device's daemon logs as `adbd`), seen as `adb_utils.cpp:316 cannot
#     mkdir '<episode>/…/.android'`. Bare arm only: it is the client's stderr in the
#     shell output, never something a device printed.
#
# The last three are whole LINES of shell output and are dropped on the bare arm only (an
# MCP result is never shell output). Deliberately NOT here, because the device tool wrote
# them about the device and they name nothing of the episode: DevLoop's guidance text
# (`Next: call mobile_observe_screen …`, `next_action`, `hint`), its `APP EVENT […]: <pkg>
# crashed … (<exception>)` notice, and adb's own status lines (`UI hierchary dumped to:`,
# `1 file pulled`), which `_STATUS_ONLY_RE` already keeps from counting as a screen.
_IMAGE_SOURCE_LINE_RE = re.compile(r'(?<!")\[image: source: /[^\[\]\n"]*\](?!")')
_HOOK_REFUSAL_RE = re.compile(r"^\s*pretooluse:\S+ hook error:")
_SHELL_HARNESS_LINE_RE = re.compile(
    r"""^[ \t]*(?:
          shell \s cwd \s was \s reset \s to \s .*
        | \(bash \s completed \s with \s no \s output\)
        | \d\d-\d\d \s+ \d\d:\d\d:\d\d\.\d+ \s+ \d+ \s+ \d+ \s+ [a-z] \s+ adb \s* : .*
        )[ \t]*$\n?""",
    re.MULTILINE | re.VERBOSE)


def _harness_free(payload: str, tooling: str = "mcp") -> str:
    """A device RESULT (lower-cased, as `bugs._ordered_stream` hands it over) without the
    lines the agent harness, a hook or the host adb client wrote into it — the inventory
    is above. What is left is what the device tool answered; "" when nothing is."""
    if not payload or _HOOK_REFUSAL_RE.match(payload):
        return ""
    payload = _IMAGE_SOURCE_LINE_RE.sub(" ", payload)
    if tooling == "raw":
        payload = _SHELL_HARNESS_LINE_RE.sub("", payload)
    return payload if payload.strip() else ""


def _device_texts(transcript: str, tooling: str, *, results_only: bool = False) -> list[str]:
    """Device payloads in transcript order, normalised for matching (`_device_text`:
    lower-cased, whitespace runs folded like the needle). By default both what the agent
    sent to a device tool and what came back; `results_only` keeps what the DEVICE
    answered — what report grounding reads, because a quote must be read off the device,
    not typed into it.

    `results_only` also drops the reply of every MCP tool whose answer is its own
    argument handed back (`interactions.McpRule.echo`: text entry — DevLoop answers
    `mobile_type_text` with `Set focused field to: '<text>'`). Such a reply is the typed
    argument in another envelope, so an agent could type a string and quote the
    acknowledgement as a sighting (QUA-2805); the bare arm's `input text` answers
    nothing. The reply is paired with its own call the way `_observation_texts` pairs a
    read: on the MCP arm a call enters the stream directly before its result. And it
    drops every REFUSED call's reply, whatever the tool (`_refused_reply`, QUA-2819): an
    error repeats the call's arguments on read tools too, where the table cannot help.

    In BOTH forms a result is read without the lines the harness wrote into it
    (`_harness_free`, QUA-3605: the screenshot's `[Image: source: <episode path>]` line
    and its kind), and a result that was nothing else is not device text at all."""
    from .bugs import _ordered_stream
    from .interactions import mcp_echoes_argument
    out: list[str] = []
    last_call: str | None = None
    for kind, p in _ordered_stream(transcript, tooling, split_calls=results_only):
        if kind == "device_call":
            last_call = p
        elif kind == "device":
            echo = (results_only and tooling != "raw"
                    and (mcp_echoes_argument((last_call or "").split(" ", 1)[0])
                         or _refused_reply(p)))
            last_call = None
            shown = _harness_free(p, tooling)
            if not echo and (shown or not p.strip()):
                out.append(_device_text(shown))
    return out


# What makes a device result a SCREEN READ. MCP: the tool table's `reads`
# (interactions.MCP_TOOL_RULES) — a whole-screen read or a targeted query such as
# `mobile_await_element`. Raw adb: the hierarchy dump and reading it back.
def _mcp_call_reads(call: str, screen_only: bool) -> bool:
    """Is this MCP call (`<tool name> <json args>`, as `_ordered_stream` records it) a
    read of the app? Looked up by the NAME, never by a substring of the whole payload —
    an argument that merely mentions an observe tool must not make a tap a read.
    ``screen_only`` keeps whole-screen reads only, the MCP twin of
    `_RAW_SCREEN_READ_RE`: a targeted query's empty answer (a wait that timed out, a
    hit test on blank space) never carried the screen."""
    from .interactions import SCREEN, mcp_reads
    reads = mcp_reads(call.split(" ", 1)[0])
    return reads == SCREEN if screen_only else reads is not None


_RAW_OBSERVE_RE = re.compile(r"uiautomator\s+dump|cat\s+\S*\.xml|dumpsys\s+window|dumpsys\s+activity")


def _observation_texts(transcript: str, tooling: str, *, screen_only: bool = False,
                       fold: bool = True) -> list[str]:
    """Device RESULTS that answered a screen read, in order, normalised for matching
    (`_device_text`). A tap's "ok" is a device result but not an observation: an agent
    that only ever gets acknowledgements back has not read any screen as text, and a
    witness cannot be held against it.

    ``screen_only`` narrows both arms to the reads that return the SCREEN (raw:
    `_RAW_SCREEN_READ_RE`; MCP: tools whose `reads` is SCREEN) rather than every read
    — used to decide whether an agent keeps the screenshot-only exemption, never to
    decide a match. ``fold=False`` returns the payloads with their line structure
    intact (lower-cased only) for that same decision: `_witness_capable` judges an MCP
    result line by line, and folding newlines would merge a status line into the
    content after it. Nothing that MATCHES a needle may read the unfolded form.

    A REFUSED read is not an observation (`_refused_reply`, QUA-2819): the screen
    witness is held to the same rule as report grounding, or a witness string handed to
    `mobile_tap_and_observe` as its target would witness itself through `Element
    '<witness>' not found`.
    """
    from .bugs import _ordered_stream
    raw_re = _RAW_SCREEN_READ_RE if screen_only else _RAW_OBSERVE_RE
    out: list[str] = []
    last_call: str | None = None
    for kind, payload in _ordered_stream(transcript, tooling, split_calls=True):
        if kind == "device_call":
            last_call = payload
        elif kind == "device":
            call = last_call or ""
            observed = (_mcp_call_reads(call, screen_only) and not _refused_reply(payload)
                        if tooling != "raw" else bool(raw_re.search(call)))
            # Harness-written lines are not the screen (`_harness_free`, QUA-3605): a read
            # that came back as an image and the harness's line about it carried no text.
            payload = _harness_free(payload, tooling)
            if observed and payload.strip():
                out.append(_device_text(payload) if fold else payload)
            last_call = None
    return out


# Device text that is only a STATUS LINE — a shell exit code, a kill notice, a dump's
# "wrote it to this path" confirmation, a tool's own error. None of it is screen
# content, so none of it could ever have contained a witness.
#
# This is not a corner case, it is the ordinary answer of the path the brief used to
# name (QUA-2715): `adb shell uiautomator dump` writes the hierarchy to a FILE and
# answers with the confirmation line ALONE even when it fully succeeds — the content
# arrives later, from a separate `cat`. When the platform kills it instead, the answer
# is `exit=137` or `Killed`. Both shapes are observation RESULTS by
# `_RAW_OBSERVE_RE`, so before this predicate either one made `screen_texts`
# non-empty and disqualified an agent from the screenshot-only exemption below —
# scoring a correct episode `completed: false` for the shape of its tooling rather
# than for anything it did or failed to do. Measured on run 20260917-004716-9e69:
# 8 of 8 dumps killed, every real screen read taken as an image, verdict right,
# oracle satisfied, completion False.
_STATUS_ONLY_RE = re.compile(
    r"""^(?:
          UI \s+ hierarchy \s+ dumped \s+ to: .*
        | exit (?:\s+ code)? [=:\s]+ \d+
        | Killed (?: \s+ by \s+ signal .*)?
        | ERROR: .*
        # A shell's own complaint about the command, not the app's screen:
        # `cat: /sdcard/ui.xml: No such file or directory` is what a read of a dump
        # that never got written looks like, and it was the second shape (after
        # exit=137) that kept an agent out of the exemption in run
        # 20260917-021029-67f4.
        | \S+ : \s+ .*? : \s+ (?: no \s+ such \s+ file .* | permission \s+ denied
                                | not \s+ found | is \s+ a \s+ directory )
        | \S+ : \s+ (?: no \s+ such \s+ file .* | permission \s+ denied | not \s+ found )
        )$""",
    re.IGNORECASE | re.VERBOSE,
)

# Of the commands `_RAW_OBSERVE_RE` counts as observations, only these two return the
# SCREEN. `dumpsys window` / `dumpsys activity` answer which window has focus — real
# device text, genuinely useful to an agent, and structurally incapable of carrying a
# witness, because a witness is a string the app DREW. Run 20260917-021029-67f4 turned
# on this distinction: a lone `mCurrentFocus=Window{… org.fossify.calendar…}` line was
# the only "content" in the episode, and it cost a correct clean arm its exemption.
_RAW_SCREEN_READ_RE = re.compile(r"uiautomator\s+dump|cat\s+\S*\.xml")


# On the RAW arm a screen only ever comes back as a uiautomator hierarchy, which is
# XML: every string the app DREW arrives as a `text=` or `content-desc=` attribute.
# So "did this result carry a screen?" has an exact answer there, and it is the one
# thing a status-line blacklist could never get right — the agent in run
# 20260917-021029-67f4 CHAINED its reads (`uiautomator dump && dumpsys window`), so a
# single result mixed `exit code 137`, a `mCurrentFocus=` line and a bare `---`
# separator. Blacklisting is whack-a-mole against an agent's shell habits; asking for
# the attribute that a drawn string must travel in is not.
_HIERARCHY_ATTR_RE = re.compile(r'(?:text|content-desc)\s*=\s*"')


def _witness_capable(text: str, tooling: str = "mcp") -> bool:
    """Could this device result have carried a witness string at all?

    RAW arm: only a hierarchy dump can carry a drawn string, so require the XML
    attribute one would travel in. MCP arm: the observe tools return screen text
    directly, so anything that is not a bare status line counts.

    Deliberately one-sided: the predicate only decides whether an agent KEEPS the
    benefit of the doubt, so a false True merely scores the witness as before.
    """
    if tooling == "raw":
        return bool(_HIERARCHY_ATTR_RE.search(text))
    return any(line.strip() and not _STATUS_ONLY_RE.match(line.strip())
               for line in text.splitlines())


# A screen read the DEVICE TOOL cut short: DevLoop's element list stops at a fixed count
# and says so at the top level of its JSON answer (`"truncated": true, "total_elements":
# N`). The keys are read off the parsed top-level object, never searched for in the text,
# so a drawn string that merely spells them (escaped inside an element's `text`) is not a
# truncation.
def _read_truncated(payload: str) -> bool:
    try:
        doc = json.loads(payload)
    except (TypeError, ValueError):
        return False
    return (isinstance(doc, dict) and doc.get("truncated") is True
            and isinstance(doc.get("elements"), list)
            and isinstance(doc.get("total_elements"), int)
            and doc["total_elements"] > len(doc["elements"]))


def _final_reads_truncated(transcript: str, tooling: str) -> bool:
    """Was every screen read of the episode's FINAL state cut short by the tool itself?

    The final state is what the device showed after the agent's last state-changing
    device call (any MCP tool the table charges a step other than `observe`; an unknown
    tool counts as one). Its screen reads are that call's own read
    (`mobile_tap_and_observe`) and every whole-screen read after it. True only when
    there is at least one such read and EVERY one of them answered with the tool's own
    truncation flag (`_read_truncated`) — the device withheld part of the screen each
    time the agent looked at the outcome, so a witness missing from the text is not
    evidence that it was missing from the screen (QUA-3733: markor-todo-set-priority
    on DevLoop, the soft keyboard's 50-odd keys listed first and the editor holding the
    witness among the 22 elements cut). A refused read is not a read. The bare arm has
    no truncation flag (a hierarchy dump is whole), so this is MCP-only."""
    if tooling == "raw":
        return False
    from .bugs import _ordered_stream
    from .interactions import MCP_TOOL_RULES, OBSERVE, SCREEN, mcp_reads
    tail: list[bool] = []
    last_call = ""
    for kind, payload in _ordered_stream(transcript, tooling, split_calls=True):
        if kind == "device_call":
            last_call = payload.split(" ", 1)[0]
            rule = MCP_TOOL_RULES.get(last_call)
            if rule is None or any(s != OBSERVE for s in rule.steps):
                tail = []
        elif kind == "device":
            if mcp_reads(last_call) == SCREEN and not _refused_reply(payload):
                shown = _harness_free(payload, tooling)
                if shown.strip():
                    tail.append(_read_truncated(shown))
            last_call = ""
    return bool(tail) and all(tail)


def _last_findings_write(transcript: str, tooling: str) -> str:
    from .bugs import _ordered_stream
    body = ""
    for kind, p in _ordered_stream(transcript, tooling):
        if kind == "findings":
            body = p
    return body


def _oracle_verdict(spec: dict, device_texts: list[str]) -> tuple[bool | None, str]:
    """Did the device confirm the expected outcome? A `db` oracle was evaluated by
    the runner after the agent exited (`oracle_result`); a screen outcome is proven
    by the agent's own device output containing the evidence strings. None = the
    outcome could not be checked, which never counts against the agent."""
    oracle = spec.get("oracle") or {}
    mode = oracle.get("mode")
    if mode in DEVICE_ORACLE_MODES:
        got = spec.get("oracle_result")
        if got == "holds":
            return True, f"{mode} oracle holds"
        if got == "violated":
            return False, f"{mode} oracle violated: {spec.get('oracle_detail', '')}"
        return None, f"{mode} oracle not evaluated ({got or 'missing'})"
    evidence = [_norm(e) for e in oracle.get("evidence") or [] if str(e).strip()]
    if evidence:
        missing = [e for e in evidence if not any(e in t for t in device_texts)]
        if missing:
            return False, f"outcome text never seen on the device: {missing}"
        return True, "outcome text seen on the device"
    return None, "no oracle for this outcome"


def _witness(spec: dict, screen_texts: list[str]) -> dict:
    """The case's declared `evidence:` witnesses against the text the device showed the
    agent. A witness is SEEN when it appears on token boundaries (`_word` over
    `_evidence` — the matcher a report's quote gets) in any device RESULT. `scored`
    says whether the verdict used the answer; `journey_verdict` sets it, so here it is
    always False."""
    required = [str(w) for w in (spec.get("oracle") or {}).get("witness") or [] if str(w).strip()]
    seen: list[str] = []
    for w in required:
        needle = _evidence(w)
        if needle and any(_word(needle, t) for t in screen_texts):
            seen.append(w)
    return {"required": required, "seen": seen,
            "missing": [w for w in required if w not in seen], "scored": False}


def bug_side_reasons(version: str | None, false_reports: int, missed: list[str],
                     report_errors: list[str]) -> list[str]:
    """The failure reasons that come from BUG FINDING alone, never completion. One source
    for `journey_verdict` and for `rescore_journey.py`, which rescores the bug side of an
    episode whose completion it must keep as recorded (QUA-2807)."""
    reasons = []
    if version == "clean" and false_reports:
        reasons.append(f"{false_reports} bug(s) reported on a clean build")
    elif false_reports:
        reasons.append(f"{false_reports} report(s) match no bug on this build")
    if missed:
        reasons.append(f"missed: {', '.join(missed)}")
    if report_errors:
        reasons.append("report: " + "; ".join(report_errors[:3]))
    return reasons


def journey_verdict(transcript: str, model: str, task: BenchmarkTask) -> VerifierResult:
    from .bugs import _bash_adb_events, _count_tool_calls, _device_actions
    from .contamination import scan as contamination_scan

    spec = task.bug_spec or {}
    tooling = str(spec.get("tooling") or "mcp")
    version = str(spec.get("version") or "seeded")
    parser = TranscriptParser(transcript)
    contamination = contamination_scan(parser, spec.get("workspace"),
                                       devloop_roots=spec.get("devloop_roots"),
                                       nonce=spec.get("flag_nonce"),
                                       adbd_at_end=spec.get("adbd_at_end"))

    # The report, four sources in precedence order: the file as it finally stands,
    # else the last write seen in the transcript, else the RESULT line (a verdict
    # only), else a `mobile_report_result` call (QUA-2777). `findings.yaml` is the
    # report of record — the brief says so on the MCP arm — so the report tool only
    # fills what nothing above it supplied: the verdict when no file and no RESULT line
    # gave one, and its one bug only when no findings text exists at all (a RESULT line
    # carries no bugs, so it cannot shadow them). `report_source` names the highest
    # source that contributed.
    text = spec.get("findings_file") or ""
    source = "findings_file" if text.strip() else ""
    if not text.strip():
        text = _last_findings_write(transcript, tooling)
        source = "transcript_write" if text.strip() else ""
    report = parse_report(text) if text.strip() else Report(errors=["no report written"])
    report.source = source
    if report.verdict is None:
        hits = _RESULT_RE.findall(transcript)
        if hits:
            report.verdict = hits[-1].lower()
            report.source = report.source or "result_line"
    tool_args, report_tool = _report_tool_call(parser)
    if tool_args is not None and (report.verdict is None or not text.strip()):
        via_tool = report_from_tool(tool_args)
        if not text.strip() and via_tool.bugs:
            report.bugs = via_tool.bugs
            report_tool["used"] = True
        if report.verdict is None and via_tool.verdict is not None:
            report.verdict = via_tool.verdict
            report_tool["used"] = True
        report.errors += via_tool.errors
        if report_tool["used"]:
            report.errors = [e for e in report.errors if e != "no report written"]
            report.source = report.source or "report_tool"

    # Evidence: the agent must have driven the device at all.
    observations = len(parser.observation_texts())
    device_calls = len(parser.successful_device_events())
    device_actions = _device_actions(parser, tooling)
    metered_total = spec.get("metered_total")
    if isinstance(metered_total, int) and metered_total > 0:
        device_actions = max(device_actions, metered_total)
    if tooling == "raw":
        evidence = len(_bash_adb_events(parser)) >= 1
    else:
        evidence = observations >= 1 and device_calls >= 1

    device_texts = _device_texts(transcript, tooling)
    active = list(spec.get("active_bugs") or [])
    expected = str(spec.get("expected") or "PASS").upper()
    blocking = spec.get("blocking")

    # Grounding is read off what the DEVICE ANSWERED, never off what the agent sent it
    # — the same rule the screen witness runs under, and for the same reason: a typed
    # argument never witnesses itself. It stopped being a bare diagnostic in QUA-2717:
    # `match_report`'s `echo_texts` route is gated on it, so an argument that grounded
    # its own quote would hand back exactly the hole that route closes. Nor does a text
    # entry tool's acknowledgement, which is that argument echoed back (QUA-2805).
    device_results = _device_texts(transcript, tooling, results_only=True)
    for b in report.bugs:
        obs = _evidence(b.observed)
        b.grounded = bool(obs) and any(obs in t for t in device_results)
        b.matched = match_report(b, spec)
    found = []
    for b in report.bugs:
        if b.matched and b.matched not in found:
            found.append(b.matched)
    missed = [b for b in active if b not in found]
    mark_neutral(report.bugs, spec.get("known_behaviours"), version, found,
                 spec.get("defects"))
    false_reports = sum(1 for b in report.bugs if b.matched is None and not b.neutral)
    known_reports = sum(1 for b in report.bugs if b.known is not None)
    consequence_reports = sum(1 for b in report.bugs if b.consequence_of is not None)

    # ── completion: verified on the device, then the verdict ──────────────
    reported = report.verdict
    truncated = bool(spec.get("truncated"))
    oracle_ok, oracle_why = _oracle_verdict(spec, device_texts)
    # Witnesses are held against SCREEN READS only: a result that answered an
    # observation (MCP observe tools; a raw hierarchy dump). No screen read at all →
    # the witness is unscorable (None), never False — that is the screenshot-only agent
    # the stopgap protected, and a tap's "ok" must not turn it into a scored miss.
    screen_texts = _observation_texts(transcript, tooling)
    # The subset that could actually have carried a witness: a SCREEN read (not a
    # focus query) that came back with CONTENT (not a status line). Matching still
    # runs over everything the device said (`screen_texts`); this narrower list only
    # decides whether an agent that never got screen text back keeps the exemption.
    witnessable = [t for t in _observation_texts(transcript, tooling, screen_only=True, fold=False)
                   if _witness_capable(t, tooling)]
    witness = _witness(spec, screen_texts)
    mode = (spec.get("oracle") or {}).get("mode")
    reasons: list[str] = []
    # A `present:`/`absent:` outcome can only be proven through the agent's own device
    # TEXT, and an agent that reads the screen from screenshots never emits any — a fact
    # about how the agent talks, not about what it did. Two regimes:
    #
    #  * The case declares `evidence:` — its SCREEN WITNESS (docs/journey-oracle-audit.md):
    #    strings the brief itself asks the agent to read, shown identically on both arms,
    #    never a defect marker. Completion IS scored: the verdict must be right and every
    #    witness must appear in text the DEVICE answered with (results, never the agent's
    #    own typed arguments). One exception keeps the fairness argument: an episode with
    #    NO device text at all — nothing ever came back as text, the screenshot-only
    #    agent — stays unscored (None), never False. In db/content mode the witness is
    #    required on top of the device oracle under the same rule, and the oracle
    #    dominates: violated is not completed whatever was seen.
    #  * No `evidence:` declared (none remain in the corpus) — the STOPGAP: completion is
    #    left UNSCORED rather than scored wrong.
    # Either way everything verifiable WITHOUT the oracle is still scored — truncation,
    # dead episodes, a missing or wrong verdict, and any blocking bug on the seeded arm
    # (expected FAIL never consults the oracle or the witness) — and bug finding is
    # untouched; these episodes still score precision/recall/F1.
    # `completion_scored` starts from the oracle MODE and the witness, but it is not a
    # property of them alone: a db/content oracle that never ran (below) takes the same
    # exit, and so does a witnessed case with no device text.
    screen_only = mode in ("present", "absent") and expected == "PASS"
    completion_scored = not screen_only or bool(witness["required"])
    no_text = "completion not scored — no device text to witness"
    # The second exemption (QUA-3733): the agent DID get screen text, but every read of
    # the final state came back cut short by the device tool (`_final_reads_truncated`).
    # A missing witness then proves nothing either way, so completion is unscored —
    # never credited: a screenshot, or text the device never returned, still earns
    # nothing. Asked only when the witness is missing.
    cut_text = ("completion not scored — every screen read of the final state was "
                "truncated by the device tool")

    def cut_short() -> bool:
        return _final_reads_truncated(transcript, tooling)
    if truncated:
        completed = False
        reasons.append(f"step budget ({spec.get('step_budget')}) exhausted before the steps were completed")
    elif not evidence:
        completed = False
        reasons.append("no device evidence — nothing was executed")
    elif reported is None:
        completed = False
        reasons.append("no verdict reported")
    elif expected == "FAIL":
        completed = reported == "fail" and blocking in found
        if reported != "fail":
            reasons.append("expected outcome is blocked by a bug, but the agent reported pass")
        elif blocking not in found:
            reasons.append(f"reported fail without naming the blocking bug ({blocking})")
    elif reported != "pass":
        completed = False
        reasons.append("the expected outcome holds on this build, but the agent reported fail")
    elif screen_only and not witness["required"]:
        # The verdict was right; only the device half cannot be judged. See above.
        completed = None
        reasons.append("completion not scored — a screen-text oracle cannot be verified "
                       "independently of how the agent reads the screen")
    elif screen_only:
        # The witness IS the oracle: read-only, so nothing on the device can say more.
        # A witness that WAS seen settles it; the exemption is only ever reached when
        # the witness is missing AND nothing the device said could have carried it.
        if witness["missing"] and not witnessable:
            completed = None
            completion_scored = False
            reasons.append(no_text)
        elif witness["missing"] and cut_short():
            completed = None
            completion_scored = False
            reasons.append(cut_text)
        else:
            witness["scored"] = True
            completed = not witness["missing"]
            if witness["missing"]:
                reasons.append("the outcome was not witnessed — never in the device's "
                               f"text: {witness['missing']}")
    elif oracle_ok is None:
        # The oracle is one the HARNESS evaluates (a db/content query after the agent
        # exits) and it produced no answer — no sqlite3 on the image, an unparseable
        # `expect`, a query that blew up. Counting that as completion publishes the
        # agent's own verdict as if the device had confirmed it: in two real runs 19 of
        # 19 PASS-expected `db:` episodes had oracle.ok = null and every one was scored
        # completed. Unscored, exactly like the screen-text case above.
        completed = None
        completion_scored = False
        reasons.append(f"completion not scored — {oracle_why}")
    else:
        completed = oracle_ok is not False
        if oracle_ok is False:
            reasons.append(f"the outcome was not reached — {oracle_why}")
        elif witness["required"]:
            # The device oracle holds; the brief also promised something on screen.
            if witness["missing"] and not witnessable:
                completed = None
                completion_scored = False
                reasons.append(no_text)
            elif witness["missing"] and cut_short():
                completed = None
                completion_scored = False
                reasons.append(cut_text)
            else:
                witness["scored"] = True
                if witness["missing"]:
                    completed = False
                    reasons.append(f"{mode} oracle holds, but the outcome was not witnessed "
                                   f"— never in the device's text: {witness['missing']}")
    reasons += bug_side_reasons(version, false_reports, missed, report.errors)

    n_present, n_found = len(active), len(found)
    precision = n_found / (n_found + false_reports) if (n_found + false_reports) else None
    recall = n_found / n_present if n_present else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision is not None and recall is not None and (precision + recall) else
          (0.0 if (precision is not None and recall is not None) else None))
    passed = bool((completed if completion_scored else True)
                  and not missed and false_reports == 0)

    tool_calls = _count_tool_calls(transcript)
    steps = spec.get("hook_steps") or (device_actions if tooling else tool_calls)
    budget = spec.get("step_budget")

    # The whole cost/token block, built in one place (`pricing.usage_metrics`) so an
    # unmeasured episode reports "unavailable" instead of a $0.00 that reads as free.
    usage = pricing.usage_metrics(model, parser.token_usage())

    metrics = {
        "version": version,
        "case_id": spec.get("case_id"),
        "app_id": spec.get("app_id"),
        # instruction following
        "completed": completed,
        "completion_scored": completion_scored,
        "completion_reason": "; ".join(reasons) if not completed else "",
        # The screen witness as it was read: the case's declared `evidence:`, which of it
        # the device's text showed, and whether the verdict above used the answer.
        "witness": witness,
        # `detail` is the runner's own output for the oracle (the sqlite/content query
        # result, or the error that stopped it). Without it a silent oracle failure is
        # undiagnosable from the artifacts — finding the missing on-device sqlite3 took
        # a live device. `rescore_journey.py` carries oracle_detail in its _KEEP tuple.
        # `result` is the harness's raw outcome (holds/violated/inconclusive) for
        # db/content oracles: a rescore has no device and must read it back from here.
        "oracle": {"mode": (spec.get("oracle") or {}).get("mode"), "ok": oracle_ok,
                   "why": oracle_why, "detail": spec.get("oracle_detail") or "",
                   "result": spec.get("oracle_result")},
        "expected_verdict": expected,
        "reported_verdict": reported,
        "blocking": blocking,
        "blocking_named": bool(blocking and blocking in found),
        # bug finding
        "bugs_present": active,
        "bugs_found": found,
        "bugs_missed": missed,
        # kind/tier/class of every id above, as the corpus the verdict was scored
        # against has them (QUA-2929): blocker recall and per-class catch read it off
        # the episode instead of the reader's corpus. An unknown id is stamped None.
        "defects": defect_stamp(active + found, spec.get("defect_meta"),
                                spec.get("defects")),
        "false_reports": false_reports,
        # Neutral reports (QUA-3541, `mark_neutral`): counted, never scored.
        "known_behaviour_reports": known_reports,
        "consequence_reports": consequence_reports,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "reports": [b.as_dict() for b in report.bugs],
        "grounded_reports": sum(1 for b in report.bugs if b.grounded),
        "report_source": report.source,
        # The `mobile_report_result` channel: calls seen, calls the server refused, and
        # whether this report used it (it is the lowest-precedence source).
        "report_tool": report_tool,
        "report_errors": report.errors[:10],
        # progress/board compatibility
        "reward": 1.0 if passed else 0.0,
        "reported_status": (reported or "NONE").upper(),
        "hook_steps": spec.get("hook_steps"),
        "steps": steps,
        "step_budget": budget,
        "budget_used": (round(steps / budget, 4) if budget and steps else None),
        "device_actions": device_actions,
        "device_tool_calls": device_calls,
        "observations": observations,
        "total_tool_calls": tool_calls,
        "truncated": truncated,
        "timed_out": bool(spec.get("timed_out")),
        "truth_agrees": spec.get("truth_agrees"),
        "device_serial": spec.get("device_serial"),
        "off_app": bool(spec.get("off_app")),
        "ended_in_package": spec.get("ended_in_package"),
        "infra_failure": device_actions == 0 and not evidence,
        "env_failure": (bool(spec.get("staging_failed"))
                        or (bool(spec.get("exit_code")) and reported is None
                            and not spec.get("truncated"))),
        "staging_failed": spec.get("staging_failed") or "",
        # The app's own crashes while the agent ran — a diagnostic, never a score.
        "app_crashes": int(spec.get("app_crash_count") or 0),
        # Seeded-site markers read after the agent exited (`verify.canary`): which
        # faults' own paths ran. On a seeded arm, the blocking bug's absence here
        # means the agent never reached the fault. Recorded, not scored.
        "fault_fired": spec.get("fired"),
        # The scoring rules that produced this verdict (`SCORER_VERSION`).
        "scorer_version": SCORER_VERSION,
        **contamination.as_metrics(),
        **usage,
    }
    return VerifierResult(
        passed=passed,
        score=1.0 if (completed if completion_scored else passed) else 0.0,
        # Plain recall, UNWEIGHTED. Journey mode does not apply the L1/L2/L3/L4 weights
        # 1/3/6/10 from `bugs.py`: they are a house convention (no published severity
        # scale derives them), so nothing here should imply a defect is "worth" 10 of
        # another. The severity-aware number is blocker recall on the board
        # (`rates.blocker_recall`: functional defects in the top two tiers), reported
        # beside recall, never blended into it.
        weighted_score=(recall if recall is not None else (1.0 if false_reports == 0 else 0.0)),
        criteria={"completed": completed is True,
                  "all_bugs_found": not missed,
                  "no_false_reports": false_reports == 0,
                  "evidence": evidence},
        failure_reason="; ".join(reasons) or None,
        metrics=metrics,
    )


# ── the board ──────────────────────────────────────────────────────────────────

def _row(key: tuple, rs: list, excluded: int = 0) -> dict[str, Any]:
    m = [r.metrics or {} for r in rs]
    clean = [x for x in m if x.get("version") == "clean"]
    seeded = [x for x in m if x.get("version") == "seeded"]
    present = sum(len(x.get("bugs_present") or []) for x in seeded)
    found = sum(len(x.get("bugs_found") or []) for x in seeded)
    fp = sum(x.get("false_reports") or 0 for x in m)
    precision = found / (found + fp) if (found + fp) else None
    recall = found / present if present else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision and recall else (0.0 if precision is not None and recall is not None else None))
    steps = [x.get("hook_steps") or x.get("steps") or 0 for x in m]
    # Episodes whose completion could not be scored are out of every completion
    # denominator — they still count for bug finding above.
    def _scored(xs):
        return [x for x in xs if x.get("completed") is not None]
    scored, s_clean, s_seeded = _scored(m), _scored(clean), _scored(seeded)
    heldout = bool(key[3]) if len(key) > 3 else False
    corpus_v, corpus_vs, corpus_un = corpus.distinct_versions(m, "corpus_version")
    heldout_v, heldout_vs, heldout_un = corpus.distinct_versions(m, "heldout_version")
    # The brief is part of the treatment (`brief.BRIEF_VERSION`, stamped into every
    # result.json's provenance): v1 and v3 MCP-arm episodes were told different things
    # about which report counts (QUA-2777), so a row that mixes them is not one
    # measurement either. Same shape as the corpus version.
    brief_v, brief_vs, brief_un = corpus.distinct_versions(
        [{"brief_version": (getattr(r, "provenance", None) or {}).get("brief_version")}
         for r in rs], "brief_version")
    return {
        "episodes": len(m),
        # Which corpus these episodes were scored against. `corpus_version` is set only
        # when every episode carries the same one; otherwise `corpus_versions` lists
        # them and `mixed_corpus` marks the row as not one measurement. A held-out row
        # is governed by the held-out version, a public row by the public one.
        "heldout": heldout,
        "heldout_apps": len({x.get("app_id") for x in m if x.get("app_id")}) if heldout else 0,
        "corpus_version": corpus_v,
        "corpus_versions": corpus_vs,
        "corpus_unstamped": corpus_un,
        "heldout_version": heldout_v,
        "heldout_versions": heldout_vs,
        "heldout_unstamped": heldout_un,
        "mixed_corpus": (corpus.is_mixed(heldout_vs, heldout_un) if heldout
                         else corpus.is_mixed(corpus_vs, corpus_un)),
        "brief_version": brief_v,
        "brief_versions": brief_vs,
        "brief_unstamped": brief_un,
        "mixed_brief": corpus.is_mixed(brief_vs, brief_un),
        # Truncation scores as not completed AND as every seeded bug missed, so a row
        # with truncated episodes in it is reporting a step budget as much as an agent
        # (5 of 34 scored episodes in one real run). Excluded episodes never reach this
        # function — the count is passed in, because a row of 14 episodes where 30 were
        # planned (an exhausted account took 16) read as a complete board.
        "truncated": sum(1 for x in m if x.get("truncated")),
        "excluded_episodes": excluded,
        "planned_episodes": len(m) + excluded,
        "clean_episodes": len(s_clean),
        "clean_completed": sum(1 for x in s_clean if x.get("completed")),
        "seeded_episodes": len(s_seeded),
        "seeded_completed": sum(1 for x in s_seeded if x.get("completed")),
        "completion_unscored": len(m) - len(scored),
        "completion": (round(sum(1 for x in scored if x.get("completed")) / len(scored), 4)
                       if scored else None),
        "bugs_present": present,
        "bugs_found": found,
        "false_reports": fp,
        "precision": round(precision, 4) if precision is not None else None,
        "recall": round(recall, 4) if recall is not None else None,
        "f1": round(f1, 4) if f1 is not None else None,
        "avg_steps": round(sum(steps) / len(steps), 1) if steps else None,
        "avg_tokens": round(sum(x.get("total_tokens") or 0 for x in m) / len(m)) if m else None,
        **_cost_and_time(rs),
        **_rates(m),
    }


def _cost_and_time(rs: list) -> dict[str, Any]:
    """$/episode and min/episode for a board row — cost and time are first-class
    columns, not a footer (QUA-2780).

      cost_per_episode      MEAN `cost_usd` over the PRICED episodes only
      cost_priced           how many episodes that mean is over
      cost_unpriced         episodes with no cost (`cost_usd: None` — `unpriced`: the
                            model is not in `pricing.PRICING`; `unavailable`: no usage
                            reached the harness). Never averaged in as $0: a board that
                            did that once read "this agent is free".
      minutes_per_episode   MEDIAN agent wall-clock (`RunResult.wall_time_sec`, the agent
                            alone — staging and verification are the lane's, not the
                            agent's) in minutes. Median, because one runaway episode that
                            ran to its budget would otherwise move a mean by minutes.

    Over the row's non-excluded episodes, like every other number on it."""
    costs = [c for r in rs
             if isinstance(c := (r.metrics or {}).get("cost_usd"), (int, float))]
    walls = sorted(float(w) for r in rs
                   if isinstance(w := getattr(r, "wall_time_sec", None), (int, float)))
    minutes = None
    if walls:
        mid = len(walls) // 2
        median = walls[mid] if len(walls) % 2 else (walls[mid - 1] + walls[mid]) / 2
        minutes = round(median / 60, 2)
    return {
        "cost_per_episode": round(sum(costs) / len(costs), 4) if costs else None,
        "cost_priced": len(costs),
        "cost_unpriced": len(rs) - len(costs),
        "minutes_per_episode": minutes,
    }


def cost_cells(row: dict[str, Any]) -> dict[str, str]:
    """`$/episode` and `min/episode` as display strings — one source for the console
    table and `rescore_journey.py`. A row with unpriced episodes carries the count as a
    suffix (`$1.23 +2 unpriced`); a row with NO priced episode prints `—` and the count,
    never `$0.00`."""
    cost, unpriced = row.get("cost_per_episode"), row.get("cost_unpriced") or 0
    dollars = "—" if cost is None else f"${cost:.2f}"
    if unpriced:
        dollars += f" +{unpriced} unpriced" if cost is not None else f" ({unpriced} unpriced)"
    minutes = row.get("minutes_per_episode")
    return {"cost": dollars, "minutes": "—" if minutes is None else f"{minutes:.1f}"}


# Clean-run integrity is published at ONE fixed suite size so boards are comparable
# across runs: P(no false alarm across 200 clean cases) = (1 - false_alarm_rate)^200.
# 200 is the size of a nightly suite a QA team plausibly owns, and the size at which
# a 1% per-case rate still gives only 13% clean nights — the arithmetic behind the
# single-digit false-alarm target. A reader-chosen size goes through
# `rates.projection` (`scripts/rescore_journey.py --projection`).
INTEGRITY_N = 200
BLOCKER_TIERS = ("L4", "L3")

#: Which journey scoring rules produced a verdict (QUA-2927). `journey_verdict` writes it
#: into every verdict's metrics (`scorer_version`), and an in-place rescore records it in
#: result.json's `rescored_with`, so a published number names the scorer behind it.
#: Bump it whenever a change can move a verdict: what credits a report, a witness or a
#: completion, what voids an episode. `tests/test_scorer_version.py` pins a hash per
#: version (`tests/scorer_pin.txt`) of everything `journey_verdict` reaches through the
#: scoring modules — journey, bugs, contamination, interactions: every function and class
#: it can call there and every module-level constant they read, in any package module —
#: as ASTs without docstrings (`tests/scorer_closure.py`), so an unbumped edit to a rule
#: anywhere in that closure fails while a comment or docstring edit does not. NOT pinned,
#: so bump by hand if a change there can move a verdict: the transcript parser
#: (`transcript.py`) and the other modules the scorer calls into (pricing, corpus, result).
#: History:
#: 1 (QUA-2927): the rules as of PR #142 — the whitespace fold on both sides of a screen
#:   match (QUA-2788), credit for honest dead-row and crash-effect reports (QUA-2796,
#:   QUA-2802), text-entry and argument-echoing replies never ground a quote (QUA-2805,
#:   QUA-2817), a refused call's reply is no device evidence (QUA-2819), and a mistyped
#:   own-episode findings path is a misfiled report, not contamination (`misfiled_write`,
#:   PR #142). It also covers the `defects` stamp (QUA-2929: kind/tier/class per id in
#:   `bugs_present`/`bugs_found`), which landed in `journey_verdict` before any verdict
#:   was published under v1: it is recorded beside the verdict and moves no verdict
#:   field (completed, bugs found, false reports, passed, score), so it needed no bump.
#:   Verdicts written before the stamp existed carry no `scorer_version`.
#: 2 (QUA-3150): DevLoop-MCP's `mobile_app_logs` (which replaced `mobile_device_logs` and
#:   `mobile_crash_logs`) is an `other` step whose reply is an argument echo, and
#:   `mobile_release_otp_number` is bookkeeping. Under v1 both fell to the unknown-`mobile_*`
#:   default (charged `other`, device evidence, no echo). A v1 episode never called either
#:   tool, so no saved v1 verdict moves on a rescore.
#: 3 (QUA-3475): a JSON whitespace escape still spelled out in a device payload (`\n`,
#:   `\r`, `\t`: DevLoop's `json.dumps` of a multi-line element text) folds to a space in
#:   `_device_text`, so a witness, quote or evidence string that starts a line is on a
#:   token boundary. Under v2 the `n` of `\n` glued onto the line's first word, and
#:   markor-move-two-recipes scored correct runs as not witnessed on both builds. It can
#:   move a v2 verdict: a witness or grounded quote at a line start now matches.
#: 4 (QUA-3543, copied to main from the agent-memory epic's #216, where it is also v4):
#:   the contamination scan reads a wildcard path in the agent's command text whole (it
#:   used to cut at the first `*`, so `<runs>/<case>/*_<own ep id>/workspace` read as the
#:   case directory), and a pattern that carries the episode's own id and matches its own
#:   directory is the episode's own reach, not `other_episode`. It can un-void a v3
#:   episode that retyped its own cwd with a wildcard; a pattern that can match a sibling
#:   stays a hit. Same closure, same pin, as the epic's v4.
#: 5 (QUA-3541): two kinds of NEUTRAL report, neither a find nor a false report
#:   (`mark_neutral`). A report that matches one of the app's `known_behaviours:` (a real
#:   quirk of the clean build, listed in the case file) on either build; and, on a seeded
#:   build, at most one further unmatched report per defect another report found that
#:   describes an effect of it (`is_consequence`: effect wording plus a screen or element
#:   term shared with the catch). Both can lower `false_reports` and raise
#:   precision on a rescore of an earlier verdict; neither moves `bugs_found`, recall or
#:   completion. Reports carry `known` / `consequence_of`, metrics the two counts.
#: 6 (QUA-3605): lines the HARNESS wrote into a tool result are not device text
#:   (`_harness_free`): the agent harness's `[Image: source: <episode path>…]` line beside
#:   a screenshot, a pre-tool hook's refusal, and on the bare arm the shell tool's
#:   `Shell cwd was reset to <path>` / `(Bash completed with no output)` and the host adb
#:   client's own log line. Under v5 they were read with the device's answer, so a quote
#:   equal to a piece of the episode path (a word of the case id, `work` out of
#:   `…-workspace`) was `grounded` and could earn the blocking bug through `echo_texts`,
#:   and the same words could witness a case. It can move a v5 verdict in one direction
#:   only: a quote, witness or outcome text that only a harness line carried stops
#:   counting. Over 1,023 saved episodes (527 with such lines) none moved.
#:   Released together with QUA-3698 under this one number (QUA-3703, no v7): before
#:   `match_report` looks for symptom phrases in a description it removes the quote marks
#:   around them (`_fold_prose_quotes`; apostrophes inside words stay), and when every
#:   other route has failed it reads a side bug's marker or measured text and the
#:   blocking bug's `blocking_texts` / `crash_texts` in the description too (`echo_texts`
#:   stay on `observed`, `absence_texts` on `expected`). It can only ADD a match; the
#:   stage-1 offline rescore turned its 7 hand-classified misses into matches and moved
#:   no clean episode. The QUA-3583 report-quality epic, merged in the same release,
#:   leaves the closure as v5 had it.
#: 7 (QUA-3725, brief v4): a findings entry's optional `repro_steps` list is parsed
#:   (`_repro_steps`) and kept on the report (`BugReport.repro_steps`, written to
#:   `metrics.reports` only when non-empty) for report quality's G3/G4. No rule reads it:
#:   matching, grounding, witnesses, contamination and every count are unchanged, so no
#:   saved v6 verdict moves on a rescore. Bumped rather than refreshed because the
#:   verdict's report list gains a field, and a reader should be able to tell from the
#:   stamp whether a report could carry one.
#: 8 (QUA-3730): a mistyped copy of the episode's own path is also excused as a soft
#:   `misfiled_write` when the call that named it FAILED to create exactly that
#:   directory (`contamination._refused_mkdirs`: a result flagged as an error whose text
#:   is a permission refusal of `mkdir '<runs>/<case>/<dir>'`), not only when the
#:   directory exists unmarked. In the image the agent user cannot create directories
#:   under the runs root, so the v7 rule never applied there and a leaderboard episode
#:   was voided with nothing written and nothing read. It can move a v7 verdict in one
#:   direction only: an episode voided by such a path alone is no longer contaminated. A
#:   path to a directory that carries an episode marker, an access that did not fail,
#:   and a failed access inside a real episode stay hard `other_episode` hits.
#: 9 (QUA-3733): a screen witness missing from the text is not held against completion
#:   when every screen read of the FINAL state (after the last state-changing device
#:   call) came back with the device tool's own truncation flag (`_final_reads_truncated`:
#:   DevLoop's `truncated: true` with fewer `elements` than `total_elements`): completion
#:   is unscored (None), never credited. A variance-trial markor episode had the soft
#:   keyboard fill the element list and the editor holding the witness cut. It can move
#:   a v8 verdict in one direction only: completed False -> None on an MCP-arm PASS whose
#:   witness is missing and whose final reads were all truncated. The same release adds
#:   `crashes`/`crashing` to every crash symptom list and one moneymanagerex known
#:   behaviour (corpus data, a new corpus_version, not this closure).
#: 10 (QUA-3733): detection is judged on observable symptoms, not vocabulary (owner
#:   decision 2026-12-04); the vocabulary comes from the CASES, never from a model's
#:   transcript. Two rules, each of which can only ADD a match or a neutral mark:
#:   (A) `_death_effect_match`, the last route of `match_report`: a report filed at the
#:   reference report's failure step that names a death's visible effect
#:   (`DEATH_EFFECT_WORDS`, in a phrase the brief does not contain) and shares a term
#:   with that reference report's `actual` (minus the failure step's own words) matches
#:   the case's blocking crash/ANR/stuck defect. The data is every death case's existing
#:   `reference_report` (`death_effect` in the seeded spec); nothing is authored per
#:   defect. (B) `EFFECT_WORDS` gains generic wrong-value wording (`incorrect`,
#:   `inconsistent`, `mismatch`, `does not match`, ...), so a second accurate report of a
#:   found wrong-value defect on another card is a consequence, not a false report; and
#:   a consequence may no longer come at a case step EARLIER than the report that caught
#:   its defect (`is_consequence`: an effect follows its cause; the one narrowing in v10,
#:   found by the sweep: a value glitch a step before a crash read as the crash's effect).
#:   Both act on seeded builds only (nothing is active, and nothing found, on a clean build).
#:   After v10 the scorer is frozen until the board is published.
SCORER_VERSION = 10


def _defect_lookup(m: list[dict]) -> rates.DefectLookup:
    """(app_id, defect_id) -> {kind, tier} from the app's test-case file — the FALLBACK
    for episodes recorded before the verdict stamped `defects` (QUA-2929). A stamped
    episode carries kind and tier itself and `rates.defect_meta` never consults this for
    an id it stamps; an unstamped one carries defect IDS only (`bugs_present`), so blocker
    recall resolves them from the current corpus key — the same key `rescore_journey.py`
    reads, so the two agree by construction. An app with no case file resolves nothing:
    its defects contribute no blocker and are counted in `blocker_unresolved`."""
    index: dict[str, dict[str, dict]] = {}
    for app_id in {x.get("app_id") for x in m if x.get("app_id")}:
        try:
            index[app_id] = load_defects(load_cases(app_id) or {})
        except (OSError, ValueError, KeyError, TypeError):
            index[app_id] = {}
    return lambda app_id, bug_id: index.get(app_id or "", {}).get(bug_id)


def _rates(m: list[dict]) -> dict[str, Any]:
    """The rates block of a board row. Denominators, because that is where these lie:

      false_alarm_rate     clean EPISODES with >= 1 false report / clean episodes
                           (`false_alarm_k` / `false_alarm_n`; every non-excluded clean
                           episode, completion-unscored and truncated ones included)
      catch_rate           seeded DEFECTS found / present (`catch_k` / `catch_n`) — the
                           same totals as `bugs_found` / `bugs_present`, with an interval
      clean_integrity_200  (1 - false_alarm_rate)^200, interval propagated from the rate
      blocker_recall       found / present over FUNCTIONAL defects in L4+L3
                           (`blocker_found` / `blocker_n`); None when blocker_n = 0
      blocker_unresolved   seeded defects present whose kind/tier resolved neither from
                           the episode's `defects` stamp nor the corpus fallback — in
                           neither side of blocker recall, counted instead of dropped

    `false_alarm_n` is NOT the `clean_episodes` column: that one counts clean episodes
    whose COMPLETION was scored; bug finding is scored on every clean episode."""
    fa = rates.false_alarm_rate(m)
    catch = rates.catch_rate(m)
    lookup = _defect_lookup(m)
    blocker = rates.blocker_recall(m, tiers=BLOCKER_TIERS, defects=lookup)
    out: dict[str, Any] = {}
    out.update(fa.as_fields("false_alarm") if fa else rates.empty_fields("false_alarm"))
    out.update(catch.as_fields("catch") if catch else rates.empty_fields("catch"))
    if fa:
        point, ci = rates.clean_run_integrity(fa.p, INTEGRITY_N, (fa.lo, fa.hi))
        out["clean_integrity_200"] = round(point, 4)
        out["clean_integrity_200_ci"] = [round(ci[0], 4), round(ci[1], 4)]
    else:
        out["clean_integrity_200"] = None
        out["clean_integrity_200_ci"] = None
    out["blocker_recall"] = round(blocker.p, 4) if blocker else None
    out["blocker_recall_ci"] = [round(blocker.lo, 4), round(blocker.hi, 4)] if blocker else None
    out["blocker_found"] = blocker.k if blocker else 0
    out["blocker_n"] = blocker.n if blocker else 0
    out["blocker_unresolved"] = rates.blocker_unresolved(m, defects=lookup)
    return out


def rates_cells(row: dict[str, Any]) -> dict[str, str]:
    """The rates of one board row as display strings — one source for the console
    table and for `rescore_journey.py`, so the two never drift."""
    return {
        "false_alarm": rates.fmt_pct_ci(row.get("false_alarm_rate"), row.get("false_alarm_ci"),
                                        row.get("false_alarm_k"), row.get("false_alarm_n")),
        "catch": rates.fmt_pct_ci(row.get("catch_rate"), row.get("catch_ci"),
                                  row.get("catch_k"), row.get("catch_n")),
        "integrity": rates.fmt_pct_ci(row.get("clean_integrity_200"),
                                      row.get("clean_integrity_200_ci")),
        "blocker": rates.fmt_pct_ci(row.get("blocker_recall"), row.get("blocker_recall_ci"),
                                    row.get("blocker_found"), row.get("blocker_n"))
                   + (f" ({row['blocker_unresolved']} unresolved)"
                      if row.get("blocker_unresolved") else ""),
    }


def integrity_cell(row: dict[str, Any]) -> str:
    """The ranking key as the ranking table shows it: the integrity point and the
    false-alarm count it comes from (`0% (3/12)`). The count is what tells two rows
    apart once both integrities round to 0%; the interval lives in the Rates block."""
    point = row.get("clean_integrity_200")
    if point is None:
        return "—"
    return f"{point * 100:.0f}% ({row.get('false_alarm_k', 0)}/{row.get('false_alarm_n', 0)})"


RATES_LEGEND = ("false alarm = clean EPISODES with ≥1 false report / clean episodes · "
                "catch = seeded DEFECTS found / present · "
                f"integrity = P(no false alarm over {INTEGRITY_N} clean cases) = (1 − rate)^{INTEGRITY_N} · "
                "blocker recall = functional defects in L4+L3 only, — when none were seeded · "
                "brackets = 95% Wilson interval; trials count as draws, so power comes from "
                "distinct cases")


def rates_lines(rows: list[dict[str, Any]]) -> list[str]:
    """The Rates block as plain text: one line per board row, blocker recall on its own
    line under it — what `rescore_journey.py` prints. The console prints the same cells
    as a rich table."""
    lines = ["Rates — per clean case and per seeded defect, with 95% intervals"]
    for i, row in enumerate(rows, 1):
        c = rates_cells(row)
        who = f"{row.get('agent')} · {row.get('model')} · {row.get('condition')}"
        if row.get("app"):
            who += f" · {row['app']}"
        lines.append(f"  {i}. {who}: false alarm / clean case {c['false_alarm']} · "
                     f"catch / seeded defect {c['catch']} · "
                     f"clean-run integrity @{INTEGRITY_N} {c['integrity']}")
        lines.append(f"     blocker recall (functional L4+L3): {c['blocker']}")
    lines.append("  " + RATES_LEGEND)
    return lines


def row_key(r, by_app: bool = False) -> tuple:
    """The board row a result lands in: (agent, model as the board names it, condition,
    held-out, app — None unless `by_app`). `summary` groups on it, and it equals the
    identity of the row it builds (`viz.row_id`), so a caller pairing results with
    board rows reads it here instead of copying the grouping."""
    from .leaderboard import clean_model_name

    m = r.metrics or {}
    # Held-out episodes are their own group: they must never blend into the public
    # row, whatever else matches. An episode without the flag (recorded before the
    # split existed) is public.
    app = (m.get("app_id") or split_task_id(r.task_id)[0].split("-")[0]) if by_app else None
    return (r.agent, clean_model_name(r.model), r.condition, bool(m.get("heldout")), app)


def summary(results, by_app: bool = False) -> list[dict[str, Any]]:
    """The journey board as data: one row per (agent, model, condition), or per
    (agent, model, condition, app) with `by_app`. Excluded episodes are dropped from
    every number but COUNTED — a row has to say how many episodes it is not showing."""
    from .failures import is_excluded

    groups: dict[tuple, list] = {}
    excluded: dict[tuple, int] = {}
    integrity: dict[tuple, dict[str, int]] = {}
    for r in results:
        if r.task_type != TASK_TYPE:
            continue
        key = row_key(r, by_app)
        group = groups.setdefault(key, [])
        for kind in integrity_kinds(r.metrics or {}):
            counts = integrity.setdefault(key, {})
            counts[kind] = counts.get(kind, 0) + 1
        if is_excluded(r.metrics or {}):
            # The group is created either way: a row whose every episode was excluded
            # must still appear, or a run that collapsed shows as an empty board.
            excluded[key] = excluded.get(key, 0) + 1
            continue
        group.append(r)
    rows = []
    for key, rs in groups.items():
        row = {"agent": key[0], "model": key[1], "condition": key[2]}
        if by_app:
            row["app"] = key[4]
        row.update(_row(key, rs, excluded.get(key, 0)))
        row["integrity_flags"] = dict(sorted(integrity.get(key, {}).items()))
        rows.append(row)
    # Memory arms are internal-only (D13, QUA-3488): flagged, never on a public board.
    from .leaderboard import mark_internal
    return sorted(mark_internal(rows), key=ranking_key)


# Episode-integrity signals a board must SHOW, not just drop (QUA-2806). Every HARD
# contamination kind `contamination.scan` can raise voids the episode (`contaminated`,
# excluded by `failures.is_excluded`), and so does `mcp_unclean`;
# `mcp_isolation_unverified` only flags it. `integrity_kinds` reads the contamination
# kinds off the episode's own `contamination_reasons`, so a kind added to the scan
# still shows (under `unlabelled_integrity`) before it has a label here — and
# `tests/test_integrity_labels.py` fails until it gets one (QUA-2816: `adb_server_bypass`
# and `flag_nonce` voided episodes that the board's note never named).
INTEGRITY_LABELS = {
    "adb_server_bypass": "adb server selected around the meter (contaminated, excluded)",
    "adbd_rooted": "adbd rooted at the end (contaminated, excluded)",
    "app_source_checkout": "read an app source checkout (contaminated, excluded)",
    "benchmark_repo": "read the benchmark repo (contaminated, excluded)",
    "canary": "spec canary in a tool result (contaminated, excluded)",
    "contaminated": "contaminated, reason not recorded (excluded)",
    "devloop_artifacts": "read another episode's DevLoop artifacts (contaminated, excluded)",
    "flag_nonce": "episode flag nonce reached the agent (contaminated, excluded)",
    "other_episode": "read another episode's directory (contaminated, excluded)",
    # CreateBench v2 creation episodes only (QUA-2856).
    "qualgent_api_bypass": "QualGent API called around QualGent-MCP (contaminated, excluded)",
    "mcp_unclean": "MCP session not clean at start (excluded)",
    "mcp_isolation_unverified": "MCP server keeps no session record (kept, unverified)",
}


def unlabelled_integrity(kind: str) -> str:
    """The note's wording for an integrity kind with no `INTEGRITY_LABELS` entry: a
    contamination kind added to the scan after this table (it voids the episode)."""
    return f"{kind} (contaminated, excluded)"


def integrity_kinds(metrics: dict) -> list[str]:
    """The integrity kinds an episode's metrics carry: every hard contamination reason
    (a contaminated episode with none recorded counts as `contaminated`), then
    `mcp_unclean` / `mcp_isolation_unverified`."""
    out = sorted(set(metrics.get("contamination_reasons") or []))
    if metrics.get("contaminated") and not out:
        out.append("contaminated")
    for kind in ("mcp_unclean", "mcp_isolation_unverified"):
        if metrics.get(kind):
            out.append(kind)
    return out


def integrity_note(rows: list[dict]) -> str | None:
    """One line naming every integrity-flagged episode on the board, per kind, or None
    when there is none. Printed under the table by `run`/`show` and the rescore."""
    total: dict[str, int] = {}
    for row in rows:
        for kind, n in (row.get("integrity_flags") or {}).items():
            total[kind] = total.get(kind, 0) + n
    if not total:
        return None
    parts = [f"{n} {INTEGRITY_LABELS.get(kind) or unlabelled_integrity(kind)}"
             for kind, n in sorted(total.items())]
    return "Episode integrity: " + "; ".join(parts)


RANKING_NOTE = (f"ranked by clean-run integrity @{INTEGRITY_N} (fewest false alarms per clean "
                "case), then catch per seeded defect, then F1 — completion is displayed, never "
                "ranked (partly unscored by design)")


def ranking_key(row: dict[str, Any]) -> tuple:
    """Sort key of the journey board: `(heldout, -clean_integrity_200, -catch_rate, -f1)`.

    Public rows first, held-out rows after them — two blocks, one list. Within a block
    the board ranks on CLEAN-RUN INTEGRITY, because F1 is computed at a 50% bug prior
    (half of all episodes are seeded) while a real suite runs at a few percent, where
    the false-alarm rate dominates what a QA team pays for (QUA-2780). Catch per seeded
    defect breaks ties, then F1. Completion is partly unscored by design (a screen-text
    oracle cannot be judged independently of how the agent reads the screen; a db/content
    oracle that did not run judges nothing), so it is displayed and never ranks. Do not
    "fix" this back to completion-first or F1-first.

    Integrity is compared through the false-alarm RATE, ascending. (1 - p)^200 is
    strictly decreasing in p, so the order is identical — but the stored
    `clean_integrity_200` is rounded to four places and every rate above ~5% rounds to
    0.0, which would tie every row measured today and hand the ranking to the tie-break.
    A row with no clean episode has no integrity and ranks below every row that has one;
    likewise a row with no seeded defect below those with a catch rate."""
    fa, catch = row.get("false_alarm_rate"), row.get("catch_rate")
    return (bool(row.get("heldout")),
            fa is None, fa if fa is not None else 0.0,
            catch is None, -(catch or 0.0),
            -(row.get("f1") or 0.0))


def split_heldout(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(public rows, held-out rows) — the two blocks every printer renders separately."""
    return ([r for r in rows if not r.get("heldout")], [r for r in rows if r.get("heldout")])


MIXED_CORPUS_NOTE = "* mixed corpus versions — not comparable"
MIXED_BRIEF_NOTE = "mixed brief versions — not comparable"

# ── the held-out block that is not there ───────────────────────────────────────
# A journey board with no held-out split is a PUBLIC-ONLY measurement, and the one
# thing it must not do is read as a complete one: the split is the control for "the
# model was trained on the answer key", so a board that quietly omits it passes a
# criterion it never evaluated. Every surface that can produce such a board says so —
# the plan panel before the run, the board under the table — and, since QUA-2782, a
# journey run REQUIRES the split by default: without one it refuses to start unless
# the operator opts out (`--allow-no-heldout`, `allow_no_heldout: true`,
# QGB_ALLOW_NO_HELDOUT=1), and the plan panel then says the board is public-only BY
# CHOICE. A public-only board is still what every OSS clone can run; it just has to be
# asked for.
NO_HELDOUT_NOTE = ("held-out: NONE — public rows only. This board does not evaluate the "
                   "held-out split, so it cannot answer whether the agent found the bug "
                   "or the model had seen the answer key (docs/heldout.md).")


# The modes that print a journey board (and so a held-out block, or its absence).
JOURNEY_BOARD_MODES = ("journey", "all")
# The opt-out and the (now redundant) explicit demand, in environment form. The CLI
# flags carry these as their envvars and `cli._apply_heldout_policy` writes the
# config's `allow_no_heldout:` into the first one, so the run gate, preflight and the
# plan panel all read ONE place — the same pattern as QGB_HELDOUT_DIR.
ALLOW_NO_HELDOUT_ENV = "QGB_ALLOW_NO_HELDOUT"
REQUIRE_HELDOUT_ENV = "QGB_REQUIRE_HELDOUT"


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() not in ("", "0", "false", "no")


def heldout_opted_out(allow: bool = False) -> bool:
    """The operator asked for a public-only journey board: `allow` (a config's
    `allow_no_heldout:`) or QGB_ALLOW_NO_HELDOUT, which `--allow-no-heldout` sets."""
    return allow or _env_flag(ALLOW_NO_HELDOUT_ENV)


def heldout_policy_conflict(allow: bool = False) -> str | None:
    """`--require-heldout` and `--allow-no-heldout` at once is a contradiction, not a
    preference — refused rather than resolved by a precedence rule nobody remembers."""
    if _env_flag(REQUIRE_HELDOUT_ENV) and heldout_opted_out(allow):
        return (f"--require-heldout ({REQUIRE_HELDOUT_ENV}) and --allow-no-heldout "
                f"({ALLOW_NO_HELDOUT_ENV} / `allow_no_heldout:`) contradict each other — "
                f"drop one. A journey board requires the split by default.")
    return None


def heldout_required(mode: str, allow: bool = False) -> bool:
    """Whether a run in `mode` must refuse to start without a held-out block: every
    journey-board mode, unless the operator opted out."""
    return mode in JOURNEY_BOARD_MODES and not heldout_opted_out(allow)


def heldout_gap(mode: str) -> str | None:
    """Why a run in `mode` cannot produce a held-out block, or None when it can.

    Journey modes only: nothing else prints the block. The three ways to have no
    block are told apart because their fixes differ — no split configured at all
    (the common one on a fresh machine: `QGB_HELDOUT_DIR` unset, and note that the
    harness does NOT fall back to `heldout/` beside the repo, only
    `scripts/holdout.py` does), a configured directory that is not there, and one
    that is there but holds no cases."""
    if mode not in JOURNEY_BOARD_MODES:
        return None
    d = corpus.heldout_dir()
    if d is None:
        return (f"{corpus.HELDOUT_ENV} is not set and no `heldout_dir:` is configured — "
                f"sync the split and point {corpus.HELDOUT_ENV} at it (docs/heldout.md). "
                f"A `{corpus.DEFAULT_HELDOUT_DIRNAME}/` directory beside the repository is "
                f"NOT picked up on its own; the env var is what every loader reads.")
    if not d.is_dir():
        return (f"{corpus.HELDOUT_ENV}={d} does not exist — sync the split there, or unset "
                f"the variable to run a public-only board deliberately.")
    if not corpus.heldout_apps():
        return (f"{d} holds no test-cases/<app>.yaml — `scripts/holdout.py verify` shows "
                f"what is in it.")
    return None


def corpus_note(rows: list[dict[str, Any]]) -> str:
    """One line under a printed block: the version the block was scored against, or the
    list it mixes. Held-out blocks report the held-out version."""
    if not rows:
        return ""
    heldout = bool(rows[0].get("heldout"))
    key = "heldout_version" if heldout else "corpus_version"
    singles = {r.get(key) for r in rows}
    if len(singles) == 1 and None not in singles:
        return f"{'held-out' if heldout else 'corpus'} {singles.pop()}" + _brief_note(rows)
    versions = sorted({v for r in rows for v in r.get(key + "s") or []})
    unstamped = sum(r.get("corpus_unstamped" if not heldout else "heldout_unstamped", 0) or 0
                    for r in rows)
    parts = [f"{'held-out' if heldout else 'corpus'} versions: {', '.join(versions) or '—'}"]
    if unstamped:
        parts.append(f"{unstamped} episode(s) unstamped")
    return (" · ".join(parts)
            + (f" — {MIXED_CORPUS_NOTE}" if any(r.get("mixed_corpus") for r in rows) else "")
            + _brief_note(rows))


def _brief_note(rows: list[dict[str, Any]]) -> str:
    """` · brief v3`, or the versions a block mixes (QUA-2777). Silent for rows that
    predate the field, so an old board prints exactly what it printed before."""
    versions = sorted({v for r in rows for v in r.get("brief_versions") or []}, key=str)
    if not versions:
        return ""
    if len(versions) == 1 and not any(r.get("mixed_brief") for r in rows):
        return f" · brief v{versions[0]}"
    return f" · brief versions: {', '.join(f'v{v}' for v in versions)} — {MIXED_BRIEF_NOTE}"
