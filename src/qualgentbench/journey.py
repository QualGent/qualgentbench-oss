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

import functools
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from . import brief as _brief
from . import corpus, pricing, rates, submission
from .result import VerifierResult
from .task import BenchmarkTask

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

# Brief version 5 (QUA-3833): the fixed list a report may name its symptom from, and the
# list a defect's `symptom_class:` names the symptoms a tester can see from. It is not the
# fault class above: `class:` says what is broken inside the app, `symptom_class:` says
# what a tester sees on the screen. A defect may list more than one (an ANR is seen as a
# crash or as something else; a lost edit as a value that did not change or as a missing
# item). Unlike `class:`, it IS copied by `load_defects` (`symptom_classes`), because the
# structured route of `match_report` reads it.
SYMPTOM_CLASSES = ("crash", "wrong_value", "missing_item", "unchanged_value", "extra_item",
                   "other")


def symptom_class(raw: object) -> str | None:
    """A symptom class as written (`Wrong value`, `wrong-value`, `WRONG_VALUE`) in its
    list spelling, or None when it is not one of `SYMPTOM_CLASSES`."""
    if not isinstance(raw, str):
        return None
    s = re.sub(r"[\s-]+", "_", raw.strip().lower())
    return s if s in SYMPTOM_CLASSES else None


def _defect_symptom_classes(raw: object) -> list[str]:
    items = raw if isinstance(raw, list) else [raw]
    out: list[str] = []
    for item in items:
        s = symptom_class(item)
        if s and s not in out:
            out.append(s)
    return out


def load_defects(doc: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for d in doc.get("defects", []):
        entry = {
            "kind": str(d.get("kind") or "functional").lower(),
            "tier": str(d.get("tier") or ""),
            "marker": str(d.get("marker") or ""),
            "symptoms": [str(s).lower() for s in (d.get("symptoms") or [])],
        }
        # Only when declared, so a defect file written before brief 5 (a held-out split
        # not yet classed) loads exactly as before; such a defect has no structured route.
        classes = _defect_symptom_classes(d.get("symptom_class"))
        if classes:
            entry["symptom_classes"] = classes
        # QUA-3887: further strings the same display defect draws on other parts of the
        # screen (openscale's average is wrong on every Statistics card, not only on the
        # Weight card the marker names). Only when declared. Read by `derive_journey.py`,
        # which claims the diff strings carrying any of them as the defect's measured
        # texts; the scorer reads those texts from the truth row, as for the marker.
        also = [str(m) for m in (d.get("also_markers") or []) if str(m).strip()]
        if also:
            entry["also_markers"] = also
        out[str(d["id"])] = entry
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
    prose = normalise_phrase(bug.prose)
    for k in known:
        if not (_quoted_any(observed, k.get("texts"))
                or any(re.search(p, observed, re.I) for p in k.get("patterns") or [])):
            continue
        if k.get("symptoms") and not any(phrase_in(s, prose) for s in k["symptoms"]):
            continue
        if any(not phrase_in(s, prose) for s in k.get("symptoms_all") or []):
            continue
        return k["id"]
    return None


# What a downstream-effect report has to say (QUA-3541, `is_consequence`). EFFECT words
# name a result the tester saw go wrong AFTER the caught defect: something not saved, lost
# or missing, a value that stayed old or came out wrong, a later crash. Phrases, matched on
# token boundaries in the report's description (`_word`), AS WRITTEN: unlike symptom
# phrases they are not normalised (QUA-3830). Normalised, they excused two unrelated
# seeded-build remarks on the regression set ("the label says X, not Add" read as "still
# shows" / "not added"; "the subtitle doesn't say so" as "not shown"), because an effect
# word is not tied to any one defect the way a symptom phrase is.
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
    "crashed", "crash", "after the crash", "after relaunch", "after relaunching",
    "never happened", "never finished", "still lists", "still holds", "kept the original",
)
# Words that name no screen or element: too common in any report to tie two of them
# together. A TERM is any other alphabetic word of at least `_MIN_TERM_CHARS` letters,
# compared by its normal form (`normalise_phrase`), so "relaunched" is the stop word
# "relaunch" and "Notes" and "note" are one term.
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


@functools.lru_cache(maxsize=1)
def _term_stop_normal() -> frozenset[str]:
    return frozenset(normalise_phrase(w) for w in _TERM_STOP)


def _terms(text: str) -> set[str]:
    """Screen and element terms of a text: the normal forms (`normalise_phrase`) of its
    lower-cased alphabetic words of at least `_MIN_TERM_CHARS` letters, minus the normal
    forms of `_TERM_STOP`."""
    stop = _term_stop_normal()
    out: set[str] = set()
    for w in _TERM_RE.findall(_norm(text)):
        if len(w) >= _MIN_TERM_CHARS:
            t = normalise_phrase(w)
            if t and t not in stop:
                out.add(t)
    return out


def is_consequence(bug: "BugReport", caught: list["BugReport"], symptoms: list[str]) -> bool:
    """Does `bug` describe a downstream effect of the defect `caught` reported? Two tests,
    both required, both pure text:

    * EFFECT: its description names a result that went wrong (`EFFECT_WORDS`).
    * SAME THING: its terms (`_terms` over its screen, observed and description) share at
      least one with what the catch named: the catching reports' screen, observed and
      description, and the defect's planted symptoms. A report about a different screen
      or element is an unrelated observation, not an effect of this defect."""
    if not any(_word(w, bug.prose) for w in EFFECT_WORDS):
        return False
    own = _terms(f"{bug.screen} {bug.observed} {bug.description}")
    anchor: set[str] = set()
    for c in caught:
        anchor |= _terms(f"{c.screen} {c.observed} {c.description}")
    for s in symptoms:
        anchor |= _terms(s)
    return bool(own & anchor)


def _fits_missed(bug: "BugReport", found_id: str, missed: list[str], spec: dict) -> bool:
    """Is an unmatched report better explained as a report of a seeded defect nobody was
    credited for than as an effect of the found defect `found_id` (scorer 17, QUA-3956)?
    Yes when, for one missed defect, either holds:

    * the report's symptom class is one of that defect's classes and not one of the found
      defect's;
    * the report quotes a string measured for that defect (`_measured_strings`, its echo and
      missing strings included) as a whole quoted value, or as its whole `observed`.

    Such a report keeps no label, so the adjudicator is asked about it. It earns nothing
    here: the evidence was too weak for `match_report`."""
    defects = spec.get("defects") or {}

    def classes(d: str) -> list[str]:
        return (defects.get(d) or {}).get("symptom_classes") or []

    quoted = {_norm(bug.observed), *quoted_values(bug.observed), *quoted_values(bug.description)}
    for d in missed:
        if bug.symptom and bug.symptom in classes(d) and bug.symptom not in classes(found_id):
            return True
        if quoted & _measured_strings(spec, d, every=True):
            return True
    return False


def mark_neutral(reports: list["BugReport"], known: list[dict] | None,
                 version: str | None, found: list[str],
                 defects: dict[str, dict] | None = None,
                 spec: dict | None = None) -> None:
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
      adds to `found`, recall or completion.

    With `spec` (the scorer passes it), a report that fits a seeded defect nobody was
    credited for better (`_fits_missed`) is never a consequence. A case with one defect has
    no such defect once it is found, so the rule can act only on a case that seeds two or
    more."""
    for b in reports:
        if b.matched is None:
            b.known = match_known(b, known)
    if version != "seeded":
        return
    allowance = list(found)
    missed = [d for d in (spec or {}).get("active_bugs") or [] if d not in found]
    for b in reports:
        if not allowance:
            break
        if b.matched is not None or b.known is not None:
            continue
        for d in allowance:
            if missed and _fits_missed(b, d, missed, spec or {}):
                continue
            caught = [r for r in reports if d in r.defects]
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
    side = [{"bug": b["id"], "marker": b["marker"] or defects[b["id"]]["marker"],
             **({"also_markers": defects[b["id"]]["also_markers"]}
                if defects[b["id"]].get("also_markers") else {})}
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


#: The step budget of a case that has no `step_budget` value: a multiple of its reference
#: route's length, never below the floor (QUA-3951). 4 is about the median ratio of the
#: public corpus, in which every case has an explicit value.
DEFAULT_BUDGET_PER_REF_STEP = 4
DEFAULT_BUDGET_MIN = 40


def default_step_budget(ref_steps: int | None) -> int:
    """The step budget for a case without one; `ref_steps` is `len(check.steps)`."""
    return max(DEFAULT_BUDGET_MIN, math.ceil(DEFAULT_BUDGET_PER_REF_STEP * (ref_steps or 0)))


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
        ref_steps = len(((case.get("check") or {}).get("steps")) or [])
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
                "step_budget": int(case.get("step_budget") or default_step_budget(ref_steps)),
                # The reference route's length, `len(check.steps)`: the denominator of
                # the wasted-steps metric `steps_over_ref` (QUA-3489,
                # `memory.metrics.episode_fields`). Harness-only, never in the brief.
                "ref_steps": ref_steps or None,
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

#: What `brief` names as the working directory when the caller has no episode (a
#: template probe such as `create.grader.runner_fingerprint`, a test). An episode's brief
#: always names its real workspace (`episode_runner.run_episode` passes it).
WORKSPACE_PLACEHOLDER = "WORKSPACE"


def brief(task: BenchmarkTask, device_serial: str, tooling: str,
          workspace: str | os.PathLike | None = None) -> str:
    """The agent's assignment. Byte-identical across arms except the tooling note,
    and byte-identical across the two versions of a case. Names no feature area and
    never hints that anything is wrong.

    ``workspace`` is the episode's working directory, the agent process's cwd, as an
    absolute path (`episode_runner.run_episode` passes ``run_dir / "workspace"``, the
    folder the harness reads `findings.yaml` from). Brief v6 (QUA-3888) names it and the
    findings file's full path: in pilot wave 1, bare-arm agents that worked from `/tmp`
    went looking for their workspace with wildcards under the runs folder. The path is the
    agent's own cwd, so it tells the agent nothing it cannot already see: the directory
    names the case and an opaque episode id, never the build (`agent_visible_task_id`).
    Brief v7 (QUA-3891) gives the same path a short name, `$QGB_WORKSPACE`
    (`brief.WORKSPACE_ENV`), which `run_episode` exports to the agent: Sonnet still
    shortened the long path with a wildcard under v6."""
    spec = task.bug_spec or {}
    ws = str(workspace) if workspace is not None else WORKSPACE_PLACEHOLDER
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
Before you finish, write the file `{FILENAME}` in your working directory. Your shell
starts there, and its full path is in the environment variable `{_brief.WORKSPACE_ENV}`:
`{ws}`. Scratch files may go there or in `/tmp`. To come back, use
`cd "${_brief.WORKSPACE_ENV}"`; write the report as `"${_brief.WORKSPACE_ENV}/{FILENAME}"`.
Never list the folders above the workspace or use a wildcard (`*`) in a path there.
Write it in this form:

  verdict: pass          # pass = the expected outcome was met; fail = it was not
  bugs:                  # every problem you noticed, whether or not it failed the test
    - step: 3            # the step you were on when you saw it
      screen: "Order summary"              # where you were, in your own words
      observed: "Total: 3 items"           # text QUOTED from the screen, exactly as shown
      expected: "Total: 4 items"
      description: "four items are listed but the total says three"
      symptom: wrong_value                 # optional: the kind of problem (list below)
      location: "the total on Order summary"   # optional: where on the screen you saw it
      repro_steps:         # how another person gets to what you saw
        - "Tap Cart"
        - "Tap Checkout"
        - "Verify the total on Order summary"

  - Use `bugs: []` when nothing looked wrong.
  - One entry per distinct problem. `observed` must be text you saw on the device.
  - If the expected outcome was NOT met, the first entry is the reason it failed.
  - `symptom` is optional. When you give it, use one of: crash (the app closed, froze
    or stopped responding), wrong_value (a value or text is wrong), missing_item
    (something that should be there is not), unchanged_value (something that should
    have changed did not), extra_item (something is there that should not be), other.
    `location` is optional and goes with `symptom`: the element or part of the screen
    where you saw it, in your own words.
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
    #: Brief v5 (QUA-3833), both optional: the report's symptom class (one of
    #: `SYMPTOM_CLASSES`, None when not given or not one of them) and where on the screen
    #: it was seen (only kept with a symptom). Read by the structured route of
    #: `match_report` and nothing else.
    symptom: str | None = None
    location: str = ""
    #: Which route credited the report (QUA-3883, `MATCH_ROUTES`): for a matched report
    #: the `match_report` route, for a neutral one `known` or `consequence`, else None.
    #: A record of the decision, read by no rule.
    route: str | None = None
    #: Scorer 17 (QUA-3956): the other active defects this report is credited for, each on
    #: its own evidence (`also_matches`), in the corpus's order. Only with `matched`.
    also_matched: list[str] = field(default_factory=list)
    #: The quoted values of `observed` that the DEVICE answered with (`quoted_values`), set
    #: by `score_record` beside `grounded` and read by the quoted-echo route alone.
    grounded_quotes: list[str] = field(default_factory=list)

    @property
    def defects(self) -> list[str]:
        """Every defect this report is credited for, `matched` first."""
        return ([self.matched] if self.matched else []) + list(self.also_matched)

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
               "known": self.known, "consequence_of": self.consequence_of,
               "route": self.route}
        # Only for a multi-credit report, so every other report keeps the shape it had.
        if self.also_matched:
            out["also_matched"] = list(self.also_matched)
        # Only when the agent wrote some: a report without steps (every one before brief
        # v4) keeps exactly the shape it had, so a rescore of a saved episode does not
        # grow an empty key.
        if self.repro_steps:
            out["repro_steps"] = list(self.repro_steps)
        # The same rule for the brief-5 fields: absent unless the report gave them.
        if self.symptom:
            out["symptom"] = self.symptom
            if self.location:
                out["location"] = self.location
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
        symptom, location, problem = _symptom_fields(b.get("symptom"), b.get("location"))
        if problem:
            rep.errors.append(f"bug {i}: {problem}")
        rep.bugs.append(BugReport(
            step=step,
            screen=str(b.get("screen") or "").strip(),
            observed=str(b.get("observed") or "").strip(),
            expected=str(b.get("expected") or "").strip(),
            description=str(b.get("description") or b.get("actual") or "").strip(),
            repro_steps=_repro_steps(b.get("repro_steps")),
            symptom=symptom,
            location=location,
        ))
    return rep


def _symptom_fields(raw_symptom: object, raw_location: object) -> tuple[str | None, str, str]:
    """(symptom, location, problem) for one findings entry (brief v5). Tolerant like the
    rest of the file: an unknown symptom costs the two fields and is named in `problem`,
    never the entry; a location without a symptom is dropped (the contract allows it
    only together with one) and named too. Neither given: (None, "", "")."""
    has_symptom = raw_symptom is not None and str(raw_symptom).strip() != ""
    location = str(raw_location).strip() if raw_location is not None else ""
    if not has_symptom:
        return None, "", ("`location` given without `symptom`; ignored" if location else "")
    symptom = symptom_class(raw_symptom)
    if symptom is None:
        return None, "", (f"symptom {raw_symptom!r} is not one of {', '.join(SYMPTOM_CLASSES)}; "
                          "symptom and location ignored")
    return symptom, location, ""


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
    # Brief v5: a result tool that carries `symptom`/`location` arguments gives them to
    # its one bug under the findings file's rules. DevLoop's tool has neither today, so
    # this reads nothing from its calls.
    symptom, location, problem = _symptom_fields(args.get("symptom"), args.get("location"))
    if problem:
        rep.errors.append(f"report tool: {problem}")
    rep.bugs.append(BugReport(
        step=int(m.group(0)) if m else None,
        screen=fields["failure_step"],
        observed=fields["actual"],
        expected=fields["expected"],
        description=fields["summary"],
        symptom=symptom,
        location=location,
    ))
    return rep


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


# A value in quotation marks inside a sentence: double, typographic or back quotes, or a
# single quote pair whose marks are not apostrophes (`didn't`, `Mom's`), as in
# `_PROSE_QUOTE_RE`.
_QUOTED_VALUE_RE = re.compile(r"\"([^\"\n]+)\"|“([^”\n]+)”|«([^»\n]+)»|`([^`\n]+)`"
                              r"|(?<![A-Za-z0-9])['‘]([^\n]+?)['’](?![A-Za-z0-9])")
# A report that quotes more distinct values than this is a list of screen contents, not a
# claim about one or two of them: no route that reads quoted values inside a sentence
# credits it. Six is a wrong and a right value for two defects, plus two labels.
_MAX_QUOTED_VALUES = 6
_SENTENCE_RE = re.compile(r"(?<=[.!?;])\s+|\n+")
_DIGITS_RE = re.compile(r"\d+")


def quoted_values(text: str) -> list[str]:
    """The values `text` puts in quotation marks, normalised (`_evidence`), without
    repeats, in order."""
    out: list[str] = []
    for groups in _QUOTED_VALUE_RE.findall(text or ""):
        q = _evidence(next(g for g in groups if g))
        if q and q not in out:
            out.append(q)
    return out


def _lists_values(bug: "BugReport") -> bool:
    """Does the report quote more values than `_MAX_QUOTED_VALUES`, over all its fields?"""
    return len({q for t in (bug.observed, bug.expected, bug.description)
                for q in quoted_values(t)}) > _MAX_QUOTED_VALUES


def _measured_strings(spec: dict, bug_id: str, every: bool = False) -> set[str]:
    """The normalised strings measured for one defect that prove themselves: a side bug's
    marker and texts, the blocking bug's `blocking_texts` and `crash_texts`. `every` adds
    the blocking bug's `echo_texts` and `absence_texts`."""
    out: list[str] = []
    for s in spec.get("side") or []:
        if s.get("bug") == bug_id:
            out += [s.get("marker") or ""] + list(s.get("texts") or [])
    if bug_id == spec.get("blocking"):
        keys = ("blocking_texts", "crash_texts") + (("echo_texts", "absence_texts") if every else ())
        for k in keys:
            out += list(spec.get(k) or [])
    return {e for e in map(_evidence, out) if e}


# ── the phrase normaliser (QUA-3830) ──────────────────────────────────────────
# Symptom phrases, known-behaviour symptoms and the effect words are matched on NORMAL
# FORMS, never on the spelled-out text. Before this the matcher was token-exact, so every
# tense and verb variant had to be written into the corpus lists by hand: QUA-3733 added
# `crashes`/`crashing` to 48 lists, QUA-3799 proposed 158 "still showed / still displays
# / still lists" variants. `normalise_phrase` reduces the report's prose and every corpus
# phrase the same way, and a phrase matches when its normal form is a run of whole
# tokens in the prose's normal form (`phrase_in`). Deterministic, no model, no data
# outside these tables; the tables are part of the scoring closure.
#
# The steps, in order:
#   1. lower-case; typographic apostrophes become `'`;
#   2. contractions expand (`won't` -> `will not`, `can't`/`cannot` -> `can not`,
#      `n't` -> ` not`); any other clitic (`'s`, `'re`, `'ll`, `'ve`, `'d`, `'m`) is dropped;
#   3. tokens are runs of letters and digits: punctuation and quote marks are separators;
#   4. each token is mapped: auxiliaries and a few irregular forms by `_IRREGULAR`, then a
#      verb class (`_VERB_CLASS`), else Porter's step 1 (plural, -ed/-ing, y -> i), with
#      `-es` after x/z/ch/sh/ss stripped whole so `crashes` meets `crash`.
#
# Verb classes: DISPLAY (`<show>`): show, display, say and the verb forms of list
# (`lists`, `listed`, `listing`; the bare noun `list` keeps its own stem, so "back to the
# list" is not "back to the shows"). DEATH (`<die>`): crash, close, stop, exit. Words
# that are not on these lists are never merged: negation (`not`, `never`, `no`) is kept
# as written, so `not saved` and `never saved` stay two phrases.
#
# Only PROSE is normalised. A quoted screen string (markers, measured texts, blocking,
# crash, echo, absence texts, known-behaviour `texts`/`patterns`) is evidence of an exact
# string and is still matched literally (`_word`, `_quoted_any`).
_APOSTROPHE_RE = re.compile(r"[’‘`´]")
_CONTRACTIONS = ((re.compile(r"\bwon't\b"), "will not"), (re.compile(r"\bshan't\b"), "shall not"),
                 (re.compile(r"\bcan't\b"), "can not"), (re.compile(r"\bcannot\b"), "can not"),
                 (re.compile(r"n't\b"), " not"),
                 (re.compile(r"'(?:s|re|ll|ve|d|m)\b"), ""))
_TOKEN_RE = re.compile(r"[^\W_]+")
#: Verb classes: every surface form here maps to the class token.
_VERB_CLASS: dict[str, str] = {
    **{w: "<show>" for w in (
        "show shows showed shown showing display displays displayed displaying "
        "lists listed listing say says said saying").split()},
    **{w: "<die>" for w in (
        "crash crashes crashed crashing close closes closed closing "
        "stop stops stopped stopping exit exits exited exiting").split()},
}
#: Auxiliaries and irregular forms Porter's step 1 cannot join to their base.
_IRREGULAR: dict[str, str] = {
    **{w: "be" for w in "am is are was were be been being".split()},
    **{w: "do" for w in "do does did done doing".split()},
    **{w: "have" for w in "has have had having".split()},
    **{w: "will" for w in "will would".split()},
    **{w: "can" for w in "can could".split()},
    "lost": "lose", "loses": "lose", "losing": "lose",
    "kept": "keep", "froze": "freez", "frozen": "freez",
    "used": "use", "using": "use", "uses": "use", "added": "add", "adding": "add",
}
_VOWELS = frozenset("aeiou")


def _consonant(w: str, i: int) -> bool:
    c = w[i]
    if c in _VOWELS:
        return False
    if c == "y":
        return i == 0 or not _consonant(w, i - 1)
    return True


def _measure(w: str) -> int:
    """Porter's m: the number of vowel-consonant sequences in `w`."""
    m, prev_vowel = 0, False
    for i in range(len(w)):
        cons = _consonant(w, i)
        if cons and prev_vowel:
            m += 1
        prev_vowel = not cons
    return m


def _has_vowel(w: str) -> bool:
    return any(not _consonant(w, i) for i in range(len(w)))


def _cvc(w: str) -> bool:
    return (len(w) >= 3 and _consonant(w, len(w) - 3) and not _consonant(w, len(w) - 2)
            and _consonant(w, len(w) - 1) and w[-1] not in "wxy")


def _stem(w: str) -> str:
    """Porter's step 1 (1a plural, 1b -ed/-ing, 1c y -> i) and step 5 (final e, double
    l) on one lower-case token, with one change: `-es` after x, z, ch, sh or ss is
    removed whole (`crashes` -> `crash`). Porter's steps 2-4 (derivational suffixes:
    -ational, -ness, -ment, ...) are left out on purpose: they merge words a tester uses
    for different things. A token with a digit, or of three characters or fewer, is
    returned as it is."""
    if len(w) <= 3 or not w.isalpha():
        return w
    # 1a
    if w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("ies"):
        w = w[:-2]
    elif w.endswith("es") and w[:-2].endswith(("x", "z", "ch", "sh", "ss")):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    # 1b
    if w.endswith("eed"):
        if _measure(w[:-3]) > 0:
            w = w[:-1]
    else:
        for suffix in ("ed", "ing"):
            if w.endswith(suffix) and _has_vowel(w[:-len(suffix)]):
                w = w[:-len(suffix)]
                if w.endswith(("at", "bl", "iz")):
                    w += "e"
                elif len(w) >= 2 and w[-1] == w[-2] and _consonant(w, len(w) - 1) \
                        and w[-1] not in "lsz":
                    w = w[:-1]
                elif _measure(w) == 1 and _cvc(w):
                    w += "e"
                break
    # 1c
    if w.endswith("y") and _has_vowel(w[:-1]):
        w = w[:-1] + "i"
    # 5a: a final e goes when the stem is long enough (`rename`/`renamed` -> `renam`),
    # and stays on a short consonant-vowel-consonant stem (`save`, `close`, `note`)
    if w.endswith("e"):
        m = _measure(w[:-1])
        if m > 1 or (m == 1 and not _cvc(w[:-1])):
            w = w[:-1]
    # 5b: a double l goes single on a long stem (`labelled` -> `label`)
    if w.endswith("ll") and _measure(w) > 1:
        w = w[:-1]
    return w


def _normal_token(t: str) -> str:
    if t in _IRREGULAR:
        return _IRREGULAR[t]
    if t in _VERB_CLASS:
        return _VERB_CLASS[t]
    return _stem(t)


@functools.lru_cache(maxsize=65536)
def normalise_phrase(text: str) -> str:
    """The normal form of a prose phrase: its tokens, each reduced to a stem or a verb
    class, joined by single spaces ("" when it has no token). Applied identically to a
    report's description and to every corpus phrase, so "still displayed" and "still
    shows" are both `still <show>`, and "crashes the app", "the app closed" and "crash"
    all carry `<die>`. The steps and the tables are in the block comment above."""
    s = _APOSTROPHE_RE.sub("'", (text or "").lower())
    for pattern, repl in _CONTRACTIONS:
        s = pattern.sub(repl, s)
    return " ".join(_normal_token(t) for t in _TOKEN_RE.findall(s))


def phrase_in(phrase: str, prose_normal: str) -> bool:
    """Does the corpus `phrase` occur in a prose text, on whole tokens, after both are
    normalised? `prose_normal` is `normalise_phrase(prose)`, computed once per report by
    the caller. A phrase with no token never matches."""
    needle = normalise_phrase(phrase)
    return bool(needle) and f" {needle} " in f" {prose_normal} "


#: What the rules decided about one report (`rules_outcome`), for the adjudicator
#: (QUA-3831), which is asked only about UNDECIDED reports.
RULES_MATCHED = "matched"
RULES_NOT_MATCHED = "not_matched"
RULES_UNDECIDED = "undecided"


def rules_outcome(bug: BugReport, spec: dict) -> str:
    """The deterministic rules' decision on one report, after `match_report` and
    `mark_neutral` have run on it (`bug.matched`, `bug.known`, `bug.consequence_of` set):

    * `matched`: the rules gave it a label: an active defect (`matched`), a known
      clean-build behaviour (`known`) or a consequence of a found defect
      (`consequence_of`). Never sent to the adjudicator: it can never remove credit the
      rules gave.
    * `undecided`: no label, and a label is still possible: a defect is active on this
      build (a seeded build), or the app lists known behaviours (either build).
    * `not_matched`: no label, and none is possible: nothing is active and the app lists
      no known behaviour. A false report with nothing to ask about.

    A pure function of the report and the task's `bug_spec`; it changes nothing."""
    if bug.matched is not None or bug.known is not None or bug.consequence_of is not None:
        return RULES_MATCHED
    if spec.get("active_bugs") or spec.get("known_behaviours"):
        return RULES_UNDECIDED
    return RULES_NOT_MATCHED


def _structured_hits(bug: BugReport, spec: dict, active: set, ordered: list[str],
                     fields: tuple[str, ...] = ("location", "observed", "expected")) -> list[str]:
    """The structured route (brief 5, QUA-3833; widened in scorer 16, QUA-3892): every
    active defect, in `ordered` order, that the report's `symptom` and one of its
    structured fields credit. Empty when the report has no symptom.

    A defect is a hit when BOTH hold:

      1. the report's symptom is one of the defect's `symptom_classes` (from the corpus's
         `symptom_class:`), and
      2. one of the report's structured fields quotes, through `_quoted_any` (token
         boundaries, the evidence floor), a string the corpus measured for that defect:
         * a SIGHTED string (a side bug's marker or measured texts, the blocking bug's
           `blocking_texts` or `crash_texts`) in `location`, `observed` or `expected`;
         * a MISSING string (the blocking bug's `absence_texts`, the clean build's
           value) in `location` or `expected` only, never in `observed`, as the quote
           route reads it.

    Each field is normalised as the route that already read it: `observed` and
    `expected` exactly as the quote route reads them (`_norm`), `location` as scorer 10
    read it (`_norm`, and `_norm` after `_fold_prose_quotes`). `echo_texts` are never
    read: they count only when `bug.grounded`, which the quote route checks on
    `observed`, so a quote this route accepts in `observed` is always one the quote
    route accepts there too (for some defect). The free description is never read.

    The class alone never credits anything. Six classes are a guess a blind agent can
    spray (`class-spray` in `scripts/journey_adversary_check.py`), and a location in
    words (a screen name, an element label) is what the brief itself hands every agent,
    seeded or clean. Only a measured string tells a sighting from a guess. What the
    class adds is the gate: a quote is read only against the defects of the class the
    report names. `fields` narrows the fields read (`match_report_route` asks for
    `location` alone to rebuild scorer 15's order)."""
    if not bug.symptom:
        return []
    sighted_surfaces: set[str] = set()
    absent_surfaces: set[str] = set()
    if "location" in fields and bug.location:
        loc = {_norm(bug.location), _norm(_fold_prose_quotes(bug.location))}
        sighted_surfaces |= loc
        absent_surfaces |= loc
    if "observed" in fields and bug.observed:
        sighted_surfaces.add(_norm(bug.observed))
    if "expected" in fields and bug.expected:
        sighted_surfaces.add(_norm(bug.expected))
        absent_surfaces.add(_norm(bug.expected))
    sighted_surfaces.discard("")
    absent_surfaces.discard("")
    if not sighted_surfaces and not absent_surfaces:
        return []
    defects = spec.get("defects") or {}
    blocking = spec.get("blocking")
    hits: list[str] = []
    for bug_id in ordered:
        if bug_id not in active or bug_id in hits:
            continue
        if bug.symptom not in ((defects.get(bug_id) or {}).get("symptom_classes") or []):
            continue
        sighted: list[str] = []
        for s in spec.get("side") or []:
            if s.get("bug") == bug_id:
                sighted += [s.get("marker") or ""] + list(s.get("texts") or [])
        absent: list[str] = []
        if bug_id == blocking:
            sighted += list(spec.get("blocking_texts") or []) + list(spec.get("crash_texts") or [])
            absent = list(spec.get("absence_texts") or [])
        if (any(_quoted_any(f, sighted) for f in sighted_surfaces)
                or any(_quoted_any(f, absent) for f in absent_surfaces)):
            hits.append(bug_id)
    return hits


#: The routes a report can be credited by (QUA-3883), recorded per report as `route`:
#: `quote` (a side bug's marker or measured text, or the blocking bug's evidence, in
#: `observed` or, for a missing string, `expected`), `structured` (brief 5's symptom
#: class and a measured string in `location`, `observed` or `expected`; tried first since
#: scorer 16), `symptom` (the symptom vocabulary in the description),
#: `description_quote` (a self-proving quote found in the description), `quoted_echo` (a
#: grounded echo text quoted inside a sentence of `observed`, scorer 17), and for a
#: neutral report `known` (known clean-build behaviour) or `consequence` (downstream of
#: a found defect).
MATCH_ROUTES = ("quote", "structured", "symptom", "description_quote", "quoted_echo", "known",
                "consequence")


def match_report(bug: BugReport, spec: dict) -> str | None:
    """`match_report_route` without the route."""
    return match_report_route(bug, spec)[0]


def match_report_route(bug: BugReport, spec: dict) -> tuple[str | None, str | None]:
    """Which bug ON THIS BUILD does this report describe, and by which route
    (`MATCH_ROUTES`; (None, None) when none)? Side markers and measured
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
    `echo_texts` (grounding is computed for `observed`) or `absence_texts`.

    The STRUCTURED route (`_structured_hits`: the report's `symptom` class plus a
    measured string in `location`, `observed` or `expected`) is tried FIRST (scorer 16,
    QUA-3892), so it is the recorded route whenever its evidence is present. It never
    changes WHICH defect a report is credited for. The defect is first decided by
    scorer 15's order (`_text_route`: the quote routes, the structured route reading
    `location` alone, the symptom vocabulary, the description), and then:

      * that order names a defect the structured route also hits: that defect, route
        `structured`;
      * it names a defect the structured route does not hit (the class fits another
        defect, or the quote belongs to another): that defect, by its own route, exactly
        as in scorer 15;
      * it names none and the structured route hits: the first hit in `ordered`
        (blocking bug, side bugs in order, then the rest), route `structured`. Only a
        sighted string written in `expected` can reach this case, because any other
        structured evidence is read by one of scorer 15's routes too;
      * neither: the quoted-echo route (`_quoted_echo`, scorer 17), which is tried last
        and so decides only a report every other route left unmatched, route
        `quoted_echo`;
      * else no match.

    One defect is returned. A report that quotes several is credited for the others by
    `also_matches`.

    A report without a symptom never has a structured hit, so it is matched and routed
    exactly as in scorer 15."""
    active = set(spec.get("active_bugs") or [])
    if not active:
        return None, None
    blocking = spec.get("blocking")
    defects = spec.get("defects") or {}
    ordered = ([blocking] if blocking else []) + [s["bug"] for s in spec.get("side") or []]
    ordered += [d for d in defects if d not in ordered]
    hits = _structured_hits(bug, spec, active, ordered)
    defect, route = _text_route(bug, spec, active, ordered)
    if defect is not None:
        return defect, ("structured" if defect in hits else route)
    if hits:
        return hits[0], "structured"
    echoed = _quoted_echo(bug, spec, active)
    if echoed is not None:
        return echoed, "quoted_echo"
    return None, None


def _text_route(bug: BugReport, spec: dict, active: set,
                ordered: list[str]) -> tuple[str | None, str | None]:
    """Scorer 15's order, unchanged: the quote routes, then the structured route on
    `location` alone (route `structured`), then the symptom vocabulary, then the
    description. `match_report_route` decides the defect with it; see there."""
    observed = _norm(bug.observed)
    prose = _fold_prose_quotes(bug.prose)
    prose_normal = normalise_phrase(bug.prose)
    defects = spec.get("defects") or {}
    for s in spec.get("side") or []:
        if s["bug"] not in active:
            continue
        quoted = [_evidence(s.get("marker") or "")] + [_evidence(t) for t in s.get("texts") or []]
        if any(q and _word(q, observed) for q in quoted):
            return s["bug"], "quote"
    blocking = spec.get("blocking")
    if blocking and blocking in active:
        if (_quoted_any(observed, spec.get("blocking_texts"))
                or _quoted_any(observed, spec.get("crash_texts"))
                or (bug.grounded and _quoted_any(observed, spec.get("echo_texts")))
                or _quoted_any(_norm(bug.expected), spec.get("absence_texts"))):
            return blocking, "quote"
    # Brief v5 (QUA-3833): the structured route on `location` alone, after the quote
    # routes above and before the symptom vocabulary, as scorer 15 tried it. A report
    # without a symptom never has a hit.
    located = _structured_hits(bug, spec, active, ordered, fields=("location",))
    if located:
        return located[0], "structured"
    for bug_id in ordered:
        if bug_id not in active or _quote_rules_out(bug_id, spec, observed):
            continue
        for sym in (defects.get(bug_id) or {}).get("symptoms") or []:
            if sym and phrase_in(sym, prose_normal):
                return bug_id, "symptom"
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
            return s["bug"], "description_quote"
    if blocking and blocking in active and (
            _quoted_any(prose, spec.get("blocking_texts"))
            or _quoted_any(prose, spec.get("crash_texts"))):
        return blocking, "description_quote"
    return None, None


def _quoted_echo(bug: BugReport, spec: dict, active: set) -> str | None:
    """The blocking bug, when `observed` is a sentence that quotes one of its `echo_texts`
    (scorer 17, QUA-3956), else None. `echo_texts` are writable blind, so every condition
    the whole-field route has is kept and two are added:

    * the DEVICE answered with the quoted value (`grounded_quotes`), and the value IS the
      echo text, not a longer string around it;
    * the report names a symptom class of the defect (so a report before brief 5 never
      enters this route);
    * the report is not a list of values (`_lists_values`)."""
    blocking = spec.get("blocking")
    classes = ((spec.get("defects") or {}).get(blocking) or {}).get("symptom_classes") or []
    if blocking not in active or not bug.symptom or bug.symptom not in classes or _lists_values(bug):
        return None
    echoes = {_evidence(t) for t in spec.get("echo_texts") or []}
    return blocking if any(q in echoes for q in bug.grounded_quotes) else None


def bare_number(text: str) -> bool:
    """Is a screen string only numbers, clock and duration units and punctuation (`12`,
    `10:02`, `9:00 AM`, `1m 22s`, `25%`)?"""
    return all(re.fullmatch(r"\d+[hms]?|[ap]m|[hms]", w) for w in _TOKEN_RE.findall(_norm(text)))


def _generic_string(text: str) -> bool:
    """Is a screen string too common to identify a defect on its own: a bare number
    (`bare_number`), or one word without a digit (`Calendar`)?"""
    words = _TOKEN_RE.findall(_norm(text))
    return bare_number(text) or (len(words) == 1 and not _DIGITS_RE.search(words[0]))


def also_matches(bug: BugReport, spec: dict, primary: str, device_texts: list[str]) -> list[str]:
    """The active defects a report credited for `primary` is credited for as well (scorer
    17, QUA-3956), in the corpus's order. One report often names two wrong values on one
    screen. Each further defect needs evidence of its own; nothing is credited because
    another defect was. All of these must hold for it:

      1. CLASS: the report's symptom class, when it gives one, is a class of the defect.
      2. SIGHTING: one sentence of `observed` or the description quotes, in quotation
         marks and as the whole quoted value, a string measured for this defect
         (`_measured_strings`) and for no other active one. The blocking bug's strings are
         taken from a screen diff, so a generic one (`_generic_string`), or one the
         clean build showed at another step, does not count.
      3. CLAIM: the report says what is wrong with that value. Either the same sentence
         quotes, or `expected` contains, a different value of the same form (the string with
         other digits: `9:00 AM` and `8:00 AM`), or the same sentence, without its quoted
         values, has one of the defect's symptom phrases. For the blocking defect the
         different value must be one only the clean build showed (`absence_texts`): a
         report of another defect can quote a diff string beside any number (a pilot
         report of a wrong list balance quoted two correct `Current balance: N points`).
      4. SHOWN: the device answered with the sighted value and with the different value
         (`device_texts`), so a made-up neighbour (`9:00 AM` against an invented `10:00
         AM`) is no claim. A record without screen text therefore earns no second defect.
      5. NOT A LIST: the report quotes at most `_MAX_QUOTED_VALUES` values.

    A report that copies the screen has sightings without claims, and one that copies
    several screens is a list, so neither collects defects."""
    active = list(spec.get("active_bugs") or [])
    others = [d for d in active if d != primary]
    if not others or _lists_values(bug):
        return []
    strings = {d: _measured_strings(spec, d) for d in active}
    defects = spec.get("defects") or {}
    expected = _norm(bug.expected)
    sentences = []
    for s in _SENTENCE_RE.split(bug.observed or "") + _SENTENCE_RE.split(bug.description or ""):
        values = quoted_values(s)
        if values:
            sentences.append((values, normalise_phrase(_QUOTED_VALUE_RE.sub(" . ", s))))


    def shown(value: str) -> bool:
        return any(_word(value, t) for t in device_texts)

    clean_only = {_evidence(t) for t in spec.get("absence_texts") or []}

    def claimed(d: str, value: str, values: list[str], prose_normal: str) -> bool:
        if _DIGITS_RE.search(value):
            form = r"\d+".join(re.escape(p) for p in _DIGITS_RE.split(value))
            other = {v for v in values if re.fullmatch(form, v)}
            other |= set(re.findall(rf"(?<![a-z0-9]){form}(?![a-z0-9])", expected))
            other.discard(value)
            if d == spec.get("blocking"):
                other &= clean_only - strings[d]
            if any(shown(v) for v in other):
                return True
        return any(sym and phrase_in(sym, prose_normal)
                   for sym in (defects.get(d) or {}).get("symptoms") or [])

    out: list[str] = []
    for d in others:
        if bug.symptom and bug.symptom not in ((defects.get(d) or {}).get("symptom_classes") or []):
            continue
        own = {t for t in strings[d] if not any(t in strings[o] for o in active if o != d)}
        if d == spec.get("blocking"):
            # A string both builds showed, at different steps, is on neither side.
            own = {t for t in own if not _generic_string(t) and t not in clean_only}
        if any(claimed(d, v, values, prose)
               for values, prose in sentences for v in values if v in own and shown(v)):
            out.append(d)
    return out


# ── the scorer ─────────────────────────────────────────────────────────────────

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


# ── the episode record, as the scorer reads it (QUA-3826) ──────────────────────────
#
# `score_record` decides a journey verdict from three things only: the episode record
# (docs/episode-record.md: `episode.json`, `device_facts.json`, `report.json`, the
# observation and action events, `usage.json`), the corpus (the case's part of
# `bug_spec`, `CASE_KEYS`) and nothing else. It never reads a transcript, a tool name,
# a reply shape, a harness-written line, a note or an `extensions` object: which reply
# is an echo, a refusal, a screen read or a truncated read is the translator's decision
# (`adapters.translate`), made once, when the record is written.
# `tests/test_scorer_boundary.py` fails the build if the scorer's closure reaches a
# transcript parser, an adapter, the tool table or a tool name.
#
# `journey_verdict` is the adapter-side entry every caller uses: it builds the record
# from the transcript (`episode_record_writer.build_record`), scores it, and adds what
# is not the scorer's business: the contamination gate (QUA-3827 moves it into
# `episode.json`'s gates) and the transcript's own counts and token usage, recorded
# beside the verdict and read by no rule.

#: The `bug_spec` keys the corpus writes (`journey_tasks`): the only part of the spec
#: `score_record` reads. Everything else in a live spec is a run-time fact, and the
#: record carries the ones the scorer needs.
CASE_KEYS = ("mode", "app_id", "case_id", "version", "name", "steps", "expected_outcome",
             "step_budget", "ref_steps", "active_bugs", "expected", "blocking",
             "blocking_texts", "crash_texts", "echo_texts", "absence_texts", "side",
             "defects", "defect_meta", "known_behaviours", "oracle", "truth_agrees",
             "heldout", DRIFT_KEY)

#: Observation sources that answered a read of what the screen shows: the screen
#: witness is held against these (contract: `screen` and `query`).
_WITNESS_SOURCES = ("screen", "query")


def _case_spec(spec: dict) -> dict:
    return {k: spec[k] for k in CASE_KEYS if k in spec}


def _observations(events: list, sources: tuple[str, ...] | None = None) -> list[dict]:
    return [e for e in events if isinstance(e, dict) and e.get("type") == "observation"
            and (sources is None or e.get("source") in sources)]


def _actions(events: list) -> list[dict]:
    return [e for e in events if isinstance(e, dict) and e.get("type") == "action"]


def record_texts(events: list) -> list[str]:
    """Every text the device answered with, in order, normalised for matching
    (`_device_text`): what report grounding and the present-oracle evidence read.
    Screenshots carry no text."""
    return [_device_text(e.get("text") or "") for e in _observations(events)
            if e.get("source") != "screenshot"]


def record_screen_texts(events: list) -> list[str]:
    """The texts of the reads of the screen (`screen` and `query` observations): what
    the screen witness is held against."""
    return [_device_text(e.get("text") or "") for e in _observations(events, _WITNESS_SOURCES)]


def record_has_screen_text(events: list) -> bool:
    """Did any read return the SCREEN as text? Only then can a missing witness be held
    against the agent; an agent whose reads were all screenshots (or whose screen reads
    came back with no screen in them, which the translator records as `query`) keeps
    the exemption."""
    return bool(_observations(events, ("screen",)))


def record_final_reads_truncated(events: list) -> bool:
    """Was every read of the episode's FINAL state cut short? The final state starts
    after the last action, of any status; its reads are the `screen` observations after
    it. True only when there is at least one and every one carries `truncated`
    (QUA-3733): a witness missing from such text is not evidence that it was missing
    from the screen."""
    tail: list[bool] = []
    for e in events:
        if not isinstance(e, dict):
            continue
        if e.get("type") == "action":
            tail = []
        elif e.get("type") == "observation" and e.get("source") == "screen":
            tail.append(e.get("truncated") is True)
    return bool(tail) and all(tail)


def record_evidence(events: list) -> bool:
    """Did the agent drive the device at all? At least one observation: the device
    answered with text or an image. An agent that only sent actions and never read an
    answer has no evidence (before QUA-3826: an MCP agent needed a successful read; over
    the 2,811-episode regression set this rule agrees with the old per-arm rules on
    every episode)."""
    return bool(_observations(events))


#: `capabilities.json` `observations` levels under which the scorer falls back on the
#: bench's own device measurements (QUA-3828, plan section 3.4). Under `full` the record
#: holds every device read with its text, and nothing below applies.
BENCH_FACT_LEVELS = ("none", "partial")

#: What each observation level makes of report grounding, as the verdict records it
#: (`metrics.grounding`). Only `full` is grounding-checked; the board never ranks a row
#: whose episodes were not (plan decision 11, `leaderboard.grounding_of`).
GROUNDING_BY_LEVEL = {"full": "checked", "partial": "partial", "none": "not_checkable"}


def record_observation_level(capabilities: dict | None) -> str:
    """The record's declared `observations` level. A record without one (written before
    the contract required it) is `full`: every saved episode of the four journey adapters
    is, and their verdicts must not move."""
    level = (capabilities or {}).get("observations")
    return level if level in GROUNDING_BY_LEVEL else "full"


def death_measured(spec: dict, facts: dict) -> bool:
    """Did the BENCH measure the blocking bug's death (QUA-3828)? True when the case names
    a death (its oracle carries a `crash:`/`anr:`/`stuck:` gate and it has a blocking
    bug), that bug's seeded-site canary fired (`device_facts.json` `fired`), and the
    device logs counted at least one crash or ANR of the app while the agent ran
    (`app_crash_count`). Then the platform's crash or ANR dialog was on the device, and a
    report that quotes it needs no device text to show it: the bench saw the death."""
    blocking = spec.get("blocking")
    if not blocking or not (spec.get("oracle") or {}).get("gate"):
        return False
    fired = facts.get("fired") or []
    return blocking in fired and int(facts.get("app_crash_count") or 0) > 0


def record_report(doc: dict) -> Report:
    """`report.json` as the scorer's `Report`."""
    rep = Report(verdict=doc.get("verdict") if doc.get("verdict") in ("pass", "fail") else None,
                 errors=[str(e) for e in doc.get("parse_errors") or []],
                 source="" if doc.get("source") in (None, "none") else str(doc["source"]))
    for b in doc.get("bugs") or []:
        step = b.get("step")
        # Brief v5: the contract's `symptom` (one of `SYMPTOM_CLASSES`) and `location`
        # (only with a symptom). Absent on every record before brief 5.
        symptom = symptom_class(b.get("symptom"))
        rep.bugs.append(BugReport(
            step=step if isinstance(step, int) else None,
            screen=str(b.get("screen") or ""),
            observed=str(b.get("observed") or ""),
            expected=str(b.get("expected") or ""),
            description=str(b.get("description") or ""),
            repro_steps=[str(s) for s in b.get("repro_steps") or []],
            symptom=symptom,
            location=str(b.get("location") or "").strip() if symptom else "",
        ))
    return rep


def _oracle_outcome(facts: dict) -> tuple[str | None, str]:
    """(`oracle_result`, `oracle_detail`) as the scorer has always read them, from
    `device_facts.json`'s `oracle`. A read that produced no answer (`not_read`) keeps
    its reason (a blocked version's note) as the result, which is what the runner wrote."""
    oracle = facts.get("oracle") or {}
    result, detail = oracle.get("result"), str(oracle.get("detail") or "")
    if result in ("holds", "violated", "inconclusive"):
        return result, detail
    if result == "not_read":
        return (detail or None), ""
    return None, ""


def journey_verdict(transcript: str, model: str, task: BenchmarkTask, *,
                    record=None, record_format: str | None = None,
                    adapter_name: str | None = None) -> VerifierResult:
    """The journey verdict of one episode: its record scored by `score_record`, plus
    the adapter-side facts that are not scoring.

    The record is `record` when the caller has one, else it is built here from the
    transcript by the adapter's translator (`episode_record_writer.build_record`), with
    the adapter-side gates (QUA-3827, `gates.py`) that the caller ran and left in
    `bug_spec["gates"]`; a caller that scores a bare transcript (a test, a probe) gets
    the gates run here, on the adapter side, before the record is built. What is added
    to the scorer's metrics is recorded beside the verdict and read by no rule: the
    contamination scan's hits behind the gate's result, the transcript's own counts,
    the result-reporting tool's channel, the device serial and the token usage."""
    from .bugs import _count_tool_calls, _device_actions
    from .episode_record_writer import build_record
    from .gates import contamination_metrics, run_gates
    from .transcript import TranscriptParser
    
    spec = task.bug_spec or {}
    tooling = str(spec.get("tooling") or "mcp")
    gates = spec.get("gates")
    if record is None:
        if not isinstance(gates, dict):
            gates = run_gates(transcript, spec)
        record = build_record(transcript, dict(spec, gates=gates), model=model,
                              record_format=record_format, adapter_name=adapter_name)
    verdict = score_record(record, task)
    parser = TranscriptParser(transcript)
    # The transcript's own counts: the device interactions the tool table charges
    # (raised to the meter's count when it has one), the device tool calls that
    # succeeded, the screen reads, and every tool call.
    device_actions = _device_actions(parser, tooling)
    metered_total = spec.get("metered_total")
    if isinstance(metered_total, int) and metered_total > 0:
        device_actions = max(device_actions, metered_total)
    report_ext = (record.report or {}).get("extensions") or {}
    m = verdict.metrics
    m.update({
        "device_actions": device_actions,
        "device_tool_calls": len(parser.successful_device_events()),
        "observations": len(parser.observation_texts()),
        "total_tool_calls": _count_tool_calls(transcript),
        "device_serial": spec.get("device_serial"),
        # The result-reporting tool's channel, as the translator saw it: calls seen,
        # calls the server refused, and whether this report used it.
        "report_tool": report_ext.get("report_tool") or {"calls": 0, "refused": 0, "used": False},
        **contamination_metrics((record.episode or {}).get("gates") or {}),
        # The whole cost/token block, built in one place (`pricing.usage_metrics`) so an
        # unmeasured episode reports "unavailable" instead of a $0.00 that reads as free.
        **pricing.usage_metrics(model, parser.token_usage()),
    })
    if report_ext.get("verdict_source") == "result_line":
        # The verdict came from the RESULT line and the bugs from the report tool; the
        # record names the source of the bugs, the verdict has always named the line.
        m["report_source"] = "result_line"
    if m["steps"] is None:
        # No step on the bench's meter: the transcript's own count, as before.
        m["steps"] = device_actions
        budget = m.get("step_budget")
        m["budget_used"] = round(device_actions / budget, 4) if budget and device_actions else None
    return verdict


def _release_stamp() -> dict[str, str]:
    """`{"scoring_release", "rules_release"}` of this checkout (`scoring_release.py`,
    QUA-3834), computed once per process. A stamp beside the verdict: no rule reads it."""
    from .scoring_release import current
    return current()


def score_record(record, task: BenchmarkTask) -> VerifierResult:
    """Score one journey episode from its record and the corpus (`task.bug_spec`'s case
    keys, `CASE_KEYS`). See the section comment above for what it may read."""
    case = _case_spec(task.bug_spec or {})
    episode, facts = record.episode or {}, record.device_facts or {}
    events = list(record.events or [])
    stop = episode.get("stop") or {}
    version = "seeded" if episode.get("build", case.get("version") or "seeded") == "seeded" else "clean"
    # The defects switched on, in the corpus's order (the order the verdict lists them).
    written = [str(b) for b in episode.get("active_defects") or []]
    planned = [b for b in case.get("active_bugs") or [] if b in written]
    active = planned + sorted(b for b in written if b not in planned)
    spec = dict(case, active_bugs=active, version=version)
    oracle_result, oracle_detail = _oracle_outcome(facts)
    spec["oracle_result"], spec["oracle_detail"] = oracle_result, oracle_detail

    report = record_report(record.report or {})
    evidence = record_evidence(events)
    device_texts = record_texts(events)
    expected = str(spec.get("expected") or "PASS").upper()
    blocking = spec.get("blocking")
    usage = record.usage or {}
    steps = usage.get("steps") if usage.get("steps_source") == "bench_meter" else None

    # ── bench-measured device facts (QUA-3828, plan section 3.4) ─────────────
    # A harness that declares `observations: none` or `partial` cannot show (all of) the
    # device's text, so grounding, the screen witness and "the agent drove the device"
    # cannot be read off its record. Three rules then use what the BENCH measured over its
    # own adb instead; none of them applies under `full`, so a full record scores exactly
    # as before:
    #   * evidence: an action event, or a step on the bench's own meter, is evidence that
    #     the device was driven, beside an observation;
    #   * crash credit: a report quoting the platform's crash/ANR dialog earns the blocking
    #     bug of a death case without grounding when `death_measured` (its canary fired
    #     and the device logs counted a crash), tried only after the report matched
    #     nothing on the ordinary routes, so it can only add a match;
    #   * completion: a screen witness that the record could not carry is not held
    #     against the agent; a device oracle (db/content) that answered decides alone,
    #     and a screen-text case without one stays unscored.
    # Grounding itself is never inferred: such a row is recorded as `not_checkable` (or
    # `partial`) and the board does not rank it against grounding-checked rows.
    level = record_observation_level(record.capabilities)
    bench_facts = level in BENCH_FACT_LEVELS
    facts_used: dict[str, Any] = {}
    if bench_facts and not evidence and (_actions(events) or (steps or 0) > 0):
        evidence = True
        facts_used["evidence"] = "actions" if _actions(events) else "bench_meter"
    measured_death = bench_facts and death_measured(spec, facts)

    # Grounding is read off what the DEVICE ANSWERED, never off what the agent sent it
    # — the same rule the screen witness runs under, and for the same reason: a typed
    # argument never witnesses itself. It stopped being a bare diagnostic in QUA-2717:
    # `match_report`'s `echo_texts` route is gated on it, so an argument that grounded
    # its own quote would hand back exactly the hole that route closes. Echoes and
    # refusals are notes in the record, never observations (QUA-2805, QUA-2819).
    for b in report.bugs:
        obs = _evidence(b.observed)
        b.grounded = bool(obs) and any(obs in t for t in device_texts)
        b.grounded_quotes = [q for q in quoted_values(b.observed)
                             if any(_word(q, t) for t in device_texts)]
        b.matched, b.route = match_report_route(b, spec)
        if b.matched is None and measured_death and not b.grounded:
            # The death was measured by the bench, so the dialog quote stands in for a
            # grounded one. `b.grounded` stays what the record shows.
            b.matched, b.route = match_report_route(replace(b, grounded=True), spec)
            if b.matched is not None:
                facts_used["crash_credit"] = facts_used.get("crash_credit", 0) + 1
        if b.matched is not None:
            b.also_matched = also_matches(b, spec, b.matched, device_texts)
    found = []
    for b in report.bugs:
        for d in b.defects:
            if d not in found:
                found.append(d)
    missed = [b for b in active if b not in found]
    mark_neutral(report.bugs, spec.get("known_behaviours"), version, found,
                 spec.get("defects"), spec)
    for b in report.bugs:
        if b.matched is None:
            b.route = ("known" if b.known is not None
                       else "consequence" if b.consequence_of is not None else None)
    false_reports = sum(1 for b in report.bugs if b.matched is None and not b.neutral)
    known_reports = sum(1 for b in report.bugs if b.known is not None)
    consequence_reports = sum(1 for b in report.bugs if b.consequence_of is not None)

    # ── completion: verified on the device, then the verdict ──────────────
    reported = report.verdict
    # The step budget's outcome is the adapter-side budget gate's (QUA-3827).
    gates = episode.get("gates") or {}
    truncated = gates.get("budget") == "exceeded"
    # The present-oracle evidence (a diagnostic for screen-text cases: their completion
    # is the witness) reads what the device answered. Before QUA-3826 it also read the
    # agent's own call arguments and echoed replies, which are not observations in the
    # record; over the 2,811-episode regression set that moves `oracle.ok`/`why` on 18
    # screen-text episodes and nothing else.
    oracle_ok, oracle_why = _oracle_verdict(spec, device_texts)
    # Witnesses are held against SCREEN READS only (`screen` and `query` observations).
    # No read that returned the screen as text → the witness is unscorable (None), never
    # False — that is the screenshot-only agent the stopgap protected, and a tap's "ok"
    # must not turn it into a scored miss.
    screen_texts = record_screen_texts(events)
    witnessable = record_has_screen_text(events)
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
    # the final state came back cut short by the device tool (`truncated` on every
    # final screen read). A missing witness then proves nothing either way, so
    # completion is unscored — never credited: a screenshot, or text the device never
    # returned, still earns nothing. Asked only when the witness is missing.
    cut_text = ("completion not scored — every screen read of the final state was "
                "truncated by the device tool")

    partial_text = (f"completion not scored — the harness declares observations "
                    f"'{level}', so a witness missing from the record is not evidence "
                    "that it was missing from the screen")

    def cut_short() -> bool:
        return record_final_reads_truncated(events)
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
        elif witness["missing"] and bench_facts:
            # Only part of the device's text is in the record: a missing witness proves
            # nothing, and a screen-text case has no device oracle to fall back on.
            completed = None
            completion_scored = False
            reasons.append(partial_text)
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
            if witness["missing"] and bench_facts:
                # The record cannot carry the witness (QUA-3828): the bench's own oracle
                # decides alone, and the witness is not scored.
                facts_used["completion"] = f"{mode} oracle"
            elif witness["missing"] and not witnessable:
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

    # The step count is the bench meter's (`usage.json` `steps`); None when it has none,
    # and the adapter side fills it in (`journey_verdict`).
    budget = spec.get("step_budget")
    staging = facts.get("staging") or {}
    staging_failed = str(staging.get("detail") or "") if staging.get("status") == "failed" else ""
    exit_code = stop.get("exit_code")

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
                   "why": oracle_why, "detail": oracle_detail,
                   "result": oracle_result},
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
        "report_errors": report.errors[:10],
        # progress/board compatibility
        "reward": 1.0 if passed else 0.0,
        "reported_status": (reported or "NONE").upper(),
        "hook_steps": steps,
        "steps": steps,
        "step_budget": budget,
        "budget_used": (round(steps / budget, 4) if budget and steps else None),
        "truncated": truncated,
        "timed_out": bool(stop.get("timed_out")),
        "truth_agrees": spec.get("truth_agrees"),
        "off_app": bool(facts.get("off_app")),
        "ended_in_package": facts.get("ended_in_package"),
        # Nothing reached the device at all: no evidence, no device event in the record and
        # no step on the bench's meter. Excluded like an environment failure.
        "infra_failure": not evidence and not events and not steps,
        "env_failure": (bool(staging_failed)
                        or (bool(exit_code) and reported is None and not truncated)),
        "staging_failed": staging_failed,
        # The app's own crashes while the agent ran — a diagnostic, never a score.
        "app_crashes": int(facts.get("app_crash_count") or 0),
        # Seeded-site markers read after the agent exited (`verify.canary`): which
        # faults' own paths ran. On a seeded arm, the blocking bug's absence here
        # means the agent never reached the fault. Recorded, not scored.
        "fault_fired": facts.get("fired"),
        # The scoring rules that produced this verdict (`SCORER_VERSION`).
        "scorer_version": SCORER_VERSION,
        # The scoring release (QUA-3834): one computed hash over the scorer closure,
        # corpus, brief, contract and adjudicator pin (`scoring_release`), and the same
        # without the adjudicator (`rules_release`). The board's set key reads it.
        **_release_stamp(),
        # The contamination gate's result (QUA-3827): a contaminated episode is excluded.
        "contaminated": gates.get("contamination") == "contaminated",
    }
    if bench_facts:
        # Written only for a record below `full` (QUA-3828), so a full record's verdict
        # keeps exactly the fields it had. `device_facts_used` names each bench-fact rule
        # that decided something in this verdict: `evidence` (actions | bench_meter),
        # `crash_credit` (reports credited), `completion` (the oracle that decided alone).
        metrics["observation_level"] = level
        metrics["grounding"] = GROUNDING_BY_LEVEL[level]
        metrics["device_facts_used"] = facts_used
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
    # The scoring release that produced the verdicts (QUA-3834): like the corpus, a row
    # whose episodes name more than one release (or mix stamped and unstamped ones) is
    # not one measurement until they are rescored to one release.
    release_v, release_vs, release_un = corpus.distinct_versions(m, "scoring_release")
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
        "scoring_release": release_v,
        "scoring_releases": release_vs,
        "scoring_release_unstamped": release_un,
        "mixed_scoring_release": corpus.is_mixed(release_vs, release_un),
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
        # Only when some episode was adjudicated: a board without the second pass keeps
        # exactly the shape it had.
        **({"adjudicated": a} if (a := _adjudicated_row(m)) is not None else {}),
    }


def _adjudicated_row(m: list[dict]) -> dict[str, Any] | None:
    """The row's numbers with the adjudicator's second pass (QUA-3831), beside the
    rules-only ones above, which stay the ranking key: None when no episode of the row
    carries an adjudicated block. `episodes_without` counts episodes scored on their
    rules numbers alone (never adjudicated), `undecided` the questions no saved answer
    covers, `models` the adjudicator pins the row's blocks name."""
    from . import adjudicator
    adj = adjudicator.row_metrics(m)
    if adj is None:
        return None
    blocks = [x["adjudicated"] for x in m if isinstance(x.get("adjudicated"), dict)]
    seeded = [x for x in adj if x.get("version") == "seeded"]
    found = sum(len(x.get("bugs_found") or []) for x in seeded)
    fp = sum(x.get("false_reports") or 0 for x in adj)
    out: dict[str, Any] = {
        "episodes_without": len(m) - len(blocks),
        "questions": sum(b.get("questions") or 0 for b in blocks),
        "undecided": sum(b.get("not_decided") or 0 for b in blocks),
        "split": sum(b.get("split") or 0 for b in blocks),
        "models": sorted({str(b.get("model")) for b in blocks}),
        # The adjudicator pins (`pin_sha256`, 12 hex) the blocks were answered under.
        "pins": sorted({str(b.get("pin_sha256"))[:12] for b in blocks if b.get("pin_sha256")}),
        "bugs_found": found,
        "false_reports": fp,
    }
    fa, catch = rates.false_alarm_rate(adj), rates.catch_rate(adj)
    out.update(fa.as_fields("false_alarm") if fa else rates.empty_fields("false_alarm"))
    out.update(catch.as_fields("catch") if catch else rates.empty_fields("catch"))
    scored = [x for x in adj if x.get("completed") is not None]
    out["completion"] = (round(sum(1 for x in scored if x.get("completed")) / len(scored), 4)
                         if scored else None)
    return out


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
#:   Two refactors kept the number, each with its pin refreshed and no verdict field moved
#:   on the 2,811-episode regression set: QUA-3827 (contamination and the step budget are
#:   adapter-side gates whose results the verdict reads) and QUA-3826 (the verdict is
#:   `score_record` over the episode record; the translators that build the record joined
#:   the closure). QUA-3826 moves one diagnostic, `oracle.ok`/`why` on 18 screen-text
#:   episodes, never a verdict (docs/scoring.md).
#: 10 (QUA-3833, brief version 5): a report's optional `symptom` and `location` are read
#:   by one structured route in `match_report`, after the quote routes and before the
#:   symptom vocabulary: the symptom must be one of the defect's `symptom_classes` and
#:   the location must quote a string the corpus measured for it. A report without a
#:   symptom never enters the route, so it can move a v9 verdict only on a report that
#:   carries one; over the 2,811-episode regression set (all brief 4) no verdict field
#:   moved.
#: 11 (QUA-3830): symptom phrases are matched on normal forms (`normalise_phrase`,
#:   `phrase_in`): contractions expanded, Porter step 1 and 5 stems, auxiliaries and a
#:   few irregular forms by table, and two verb classes (display: show, display, say,
#:   verb `list`; death: crash, close, stop, exit). Used for defect `symptoms`,
#:   known-behaviour `symptoms`/`symptoms_all` and the consequence terms; `EFFECT_WORDS`
#:   and every screen quote stay literal. The public corpus lists lost 447 phrases that
#:   repeated a normal form (a new corpus_version). It can move a v10 verdict in one
#:   direction: an unmatched or consequence report can now match a defect whose phrase
#:   it words differently. Over the 2,811-episode regression set 12 episodes moved, every
#:   one a seeded-build report gaining a match; 3 misses became catches
#:   (/Users/gyaan/Work/Plans/regression-set-2026-12/qua-3830-movement.md).
#:   QUA-3834 refreshed v11's pin without a bump: every verdict also carries the scoring
#:   release (`scoring_release`, `rules_release`; `scoring_release.py`), a stamp no rule
#:   reads. The release, not this number, is what a board's set key names.
#:   One refresh kept the number, QUA-3828: the bench-fact rules for a record whose
#:   harness declares `observations: none` or `partial` (`BENCH_FACT_LEVELS`: evidence
#:   from actions or the bench meter, crash credit from `death_measured`, completion from
#:   a device oracle when the witness cannot be carried) and the `observation_level` /
#:   `grounding` / `device_facts_used` metrics written only for such a record. Every
#:   journey adapter declares `full`, so no saved verdict can move; no verdict field moved
#:   on the regression set (rescored against the epic branch at v9, v10 and v11).
#: 12 (QUA-3837): the misfiled-path distance is counted with `-`, `_` and `.` folded to
#:   one separator (a slugged Bedrock episode path).
#: 13 (QUA-3883): two contamination exemptions, both soft hits, never voids. (a) A
#:   name-only listing: a call made only of `ls` (not recursive), `ls -d`, `stat`, `cd`,
#:   navigation, the shell's non-readers and stdin filters, that reaches the runs root or
#:   a folder one level below it (`ls`, `cd`) or an entry two levels below it (`ls -d`,
#:   `stat`), is `name_listing` (`contamination._LISTING_DEPTH`). A `cd` counts only when
#:   the call leaves the cwd outside those folders. Any other command in the call, a
#:   recursive listing, or a path deeper down stays a hard `other_episode`. (b) A path
#:   whose episode folder carries the own random episode id is a `misfiled_write`
#:   whatever the call did (`contamination._carries_own_id`); before, only a folder on
#:   disk without a marker or a refused mkdir was excused. It can move a v12 verdict in
#:   one direction only: an episode voided by such calls alone is no longer contaminated.
#:   The QUA-3838 pilot voided three DeepSeek episodes this way; one is un-voided, two
#:   stay void for a wildcard `cd`/copy and a `find` over the case folder. The same
#:   version records, on every report in `metrics.reports`, the `route` that credited it
#:   (`MATCH_ROUTES`: quote, structured, symptom, description_quote, known, consequence;
#:   None for a false report). A record only: `match_report` returns the same defect for
#:   every report as before.
#: 14 (QUA-3887): the contamination gate judges a runs-tree path by what it can REACH in
#:   the layout `<runs>/<case>/<episode>/...` and `<runs>/_runs/<run>/...`. A path whose
#:   depth-2 component is literally an episode-folder entry name (`/work/runs/*/workspace`)
#:   can resolve to no episode or run folder: the soft `unreachable_path`, not a void
#:   (`contamination._reaches_no_episode`). A depth-2 wildcard (`<runs>/<case>/*/...`), a
#:   recursive read over the runs root, and the run index stay hard. New hard kind
#:   `app_binary`: the agent's own command copies the app's APK (or a dex) off the device
#:   or opens it with an archive or dex tool, or names the bench's flags file; `pm path`,
#:   `dumpsys package`, `pm dump` and installs are not hits. Over every saved transcript
#:   (3,094) neither rule moves a contamination result. Corpus, same release: openscale's
#:   `stats-average-drops-latest` declares `also_markers` (the BMI, BMR and TDEE cards'
#:   Avg), so their seeded strings are the defect's measured texts.
#: 15 (QUA-3891): the contamination scan resolves `$QGB_WORKSPACE` / `${QGB_WORKSPACE}`,
#:   the variable brief 7 tells the agent to use, to the episode's own workspace, as it
#:   resolves `$PWD`. Before, a path written with it was not followed at all and `cd
#:   "$QGB_WORKSPACE"` was a soft `unresolved_cwd` after which relative paths were not
#:   guessed. Now such a path is judged like any other: the own workspace scans clean, and
#:   a relative path after the `cd` that leaves the episode is caught. Nothing is loosened
#:   (a wildcard is judged as before). No saved transcript uses the variable, so no saved
#:   verdict moves; the bump keeps v14 and v15 scans of a brief-7 transcript apart.
#:   Same version: a runs-tree path whose episode folder carries this episode's own random
#:   id and no other episode id is the own episode on every tool (soft `misfiled_write`),
#:   however the rest of the name was retyped (`_misfiled_self_path` no longer also asks
#:   for an edit distance of 3 when the id is there). On qgb-journey@23 a DeepSeek unit
#:   was voided for one Read of its own screenshot with `trial-1` typed as `iter-1` (4
#:   edits), refused by the budget hook before it ran. A folder with an episode marker, a
#:   name with another episode id, and a wildcard stay hits.
#: 16 (QUA-3892): the structured route (`_structured_hits`) keeps the class gate and
#:   accepts the measured string in `location`, `observed` or `expected` (a missing
#:   string, `absence_texts`, in `location` or `expected` only), read with the quote
#:   route's normalisation and never `echo_texts`; it is tried first, so it is the
#:   recorded route when its evidence is present. The defect stays the one scorer 15's
#:   order names (`_text_route`); the structured route decides only a report that order
#:   leaves unmatched, which only a seeded-only string written in `expected` can reach.
#:   So it can move a v15 verdict in one direction only: such a report, on a seeded
#:   build, gains a match. Over the 2,811-episode regression set (brief 3/4, no symptom
#:   fields) no verdict field and no route moved; over 107 saved brief-5/6/7 pilot
#:   episodes 66 reports moved from `quote` to `structured` and no defect or verdict
#:   moved (docs/scoring.md, "The structured route, tried first").
#: 17 (QUA-3956), for cases that seed several defects. (a) A report is credited for every
#:   active defect it quotes with a claim of its own (`also_matches`, recorded per report as
#:   `also_matched`); before, for one only. `matched` and its route are decided as before.
#:   (b) An unmatched report that fits a missed defect better (`_fits_missed`) is no longer
#:   a consequence of a found one: it is a false report, which the adjudicator is asked
#:   about. (c) A grounded echo text quoted inside a sentence of `observed` credits the
#:   blocking bug when the report's symptom class fits (`_quoted_echo`, tried last). On a
#:   case with one defect (a) and (b) cannot act, and (c) needs a brief-5 symptom.
#:   Movement on the saved sets: docs/scoring.md, "Several defects in one case".
SCORER_VERSION = 17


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


def adjudicated_cells(row: dict[str, Any]) -> dict[str, str] | None:
    """The row's false alarm and catch with the adjudicator's second pass, as display
    strings, plus a note of what is not covered; None when the row has none. Shown
    BESIDE the rules-only cells (`rates_cells`), never instead of them."""
    a = row.get("adjudicated")
    if not isinstance(a, dict):
        return None
    note = []
    if a.get("undecided"):
        note.append(f"{a['undecided']} undecided")
    if a.get("split"):
        note.append(f"{a['split']} split")
    if a.get("episodes_without"):
        note.append(f"{a['episodes_without']} episodes not adjudicated")
    return {
        "false_alarm": rates.fmt_pct_ci(a.get("false_alarm_rate"), a.get("false_alarm_ci"),
                                        a.get("false_alarm_k"), a.get("false_alarm_n")),
        "catch": rates.fmt_pct_ci(a.get("catch_rate"), a.get("catch_ci"),
                                  a.get("catch_k"), a.get("catch_n")),
        "models": ", ".join(a.get("models") or []),
        "note": ", ".join(note),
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
        who += selection_tag(row)
        lines.append(f"  {i}. {who}: false alarm / clean case {c['false_alarm']} · "
                     f"catch / seeded defect {c['catch']} · "
                     f"clean-run integrity @{INTEGRITY_N} {c['integrity']}")
        lines.append(f"     blocker recall (functional L4+L3): {c['blocker']}")
        if (a := adjudicated_cells(row)) is not None:
            lines.append(f"     rules + adjudicator ({a['models']}): false alarm {a['false_alarm']}"
                         f" · catch {a['catch']}" + (f" ({a['note']})" if a["note"] else "")
                         + " — the numbers above are rules only")
    lines.append("  " + RATES_LEGEND)
    return lines


def row_key(r, by_app: bool = False) -> tuple:
    """The board row a result lands in: (agent, model as the board names it, condition,
    held-out, app — None unless `by_app`), plus the selection id when the result is from a
    subset run (QUA-3952): a subset never shares a row with a full run, and a full run's
    key has no sixth part. `summary` groups on it, and it equals the
    identity of the row it builds (`viz.row_id`), so a caller pairing results with
    board rows reads it here instead of copying the grouping."""
    from .leaderboard import clean_model_name

    m = r.metrics or {}
    # Held-out episodes are their own group: they must never blend into the public
    # row, whatever else matches. An episode without the flag (recorded before the
    # split existed) is public.
    app = (m.get("app_id") or split_task_id(r.task_id)[0].split("-")[0]) if by_app else None
    key = (r.agent, clean_model_name(r.model), r.condition, bool(m.get("heldout")), app)
    return (*key, m["selection_id"]) if m.get("selection_id") else key


def selection_tag(row: dict[str, Any]) -> str:
    """` (<selection id>)` for a subset run's row, `""` for a full run's."""
    return f" ({row['selection_id']})" if row.get("selection_id") else ""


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
    levels: dict[int, list[str]] = {}
    for key, rs in groups.items():
        row = {"agent": key[0], "model": key[1], "condition": key[2]}
        if by_app:
            row["app"] = key[4]
        if len(key) > 5:
            row["selection_id"] = key[5]
        row.update(_row(key, rs, excluded.get(key, 0)))
        row["integrity_flags"] = dict(sorted(integrity.get(key, {}).items()))
        rows.append(row)
        # A verdict carries `observation_level` only below `full` (QUA-3828); the
        # `observations` metric is a count of reads, written by the adapter side.
        levels[id(row)] = [(r.metrics or {}).get("observation_level") or "full" for r in rs]
    # Memory arms are internal-only (D13, QUA-3488): flagged, never on a public board.
    # A row whose grounding was not checked is shown, never ranked (decision 11).
    from .leaderboard import mark_grounding, mark_internal
    return sorted(mark_grounding(mark_internal(rows), levels), key=ranking_key)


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
    "app_binary": "read the app's APK or flags file (contaminated, excluded)",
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
    "flags_broken": "a defect that was not switched on fired (excluded)",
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
    for kind in ("mcp_unclean", "mcp_isolation_unverified", "flags_broken"):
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
    likewise a row with no seeded defect below those with a catch rate.

    A row whose grounding was not checked (`ranked: False`, `leaderboard.mark_grounding`,
    QUA-3828) comes after every ranked row of its block: shown, never ranked among them."""
    fa, catch = row.get("false_alarm_rate"), row.get("catch_rate")
    return (bool(row.get("heldout")), row.get("ranked", True) is False,
            fa is None, fa if fa is not None else 0.0,
            catch is None, -(catch or 0.0),
            -(row.get("f1") or 0.0))


def split_heldout(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(public rows, held-out rows) — the two blocks every printer renders separately."""
    return ([r for r in rows if not r.get("heldout")], [r for r in rows if r.get("heldout")])


MIXED_CORPUS_NOTE = "* mixed corpus versions — not comparable"
MIXED_BRIEF_NOTE = "mixed brief versions — not comparable"
#: A row whose verdicts were produced by more than one scoring release (QUA-3834).
MIXED_RELEASE_NOTE = "mixed scoring releases — not comparable until rescored to one release"

#: Under a board with a row whose harness returns no screen text (QUA-3828, decision 11).
NOT_RANKED_NOTE = ("not ranked — the harness declares no screen text (observations "
                   "'none'), so its reports' grounding is not checkable; crash credit "
                   "and completion use the bench's own device measurements, and the row "
                   "is shown after the ranked rows, never ranked against them")


def grounding_tag(row: dict[str, Any]) -> str:
    """The short tag a board prints after a row that is not ranked, or ""."""
    if row.get("ranked", True) is not False:
        return ""
    return f"not ranked: grounding {row.get('grounding') or 'not_checkable'}"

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
