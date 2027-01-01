"""Difficulty labels and tags of the journey cases (QUA-3952).

The labels live in a file BESIDE the corpus, `data/difficulty/journey.yaml`. The corpus
hash (`corpus.CORPUS_GLOBS`) does not read it, so a label update never changes the corpus
version and never makes an old result incomparable. The labels of held-out cases are in
the same file under the held-out split (`$QGB_HELDOUT_DIR/difficulty/journey.yaml`) and
never in this repository.

The field is `case_difficulty` (D1 easy ... D4 very hard). The name is not `difficulty`,
because `difficulty` already means the app tier (easy | medium | hard).

Two sources give the label:

* structural: computed from the case file alone (`structural`), so every case has one;
* empirical: the catch rate of the models that ran the case (`empirical`), where saved
  results exist.

`case_difficulty` is the empirical label when at least `MIN_MODELS` different models have
results for the case, and the structural label otherwise. `scripts/difficulty_report.py`
writes the file; nothing that scores an episode reads it.

The file also has each defect's type and each case's `defect_types` (`defect_types.py`).
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

import yaml

from . import corpus, defect_types, journey

SIDECAR = "difficulty/journey.yaml"
FORMAT = 1
TIERS = ("D1", "D2", "D3", "D4")

#: How a defect becomes visible, from the easiest to see to the hardest.
#:   loud     the app dies or freezes
#:   screen   the screen that the route is on shows the wrong thing
#:   compare  each screen looks right alone; two screens (or a screen and the action that
#:            was done) must be compared
#:   state    the fault needs a restart or a rotation before it shows
SHOWS = ("loud", "screen", "compare", "state")
_LOUD_CLASSES = ("crash", "anr", "stuck")
_COMPARE_CLASSES = ("persistence", "ordering")
_SCREEN_CLASSES = ("navigation", "content-format", "layout", "widget-inventory")
_GATES = ("crash", "anr", "stuck")

#: Limits of the structural rule (`structural_tier`) and of the derived tags (`derived_tags`).
D1_MAX_DEPTH = 10
D1_MAX_CLEAN_STEPS = 15
MID_STEPS = 16
LONG_STEPS = 40
D4_STEPS = 60
DATA_ENTRY_TYPED = 4

#: Tags computed by rule. Any other tag in the file was written by a person and is kept.
DERIVED_TAGS = ("long", "persistence", "data-entry", "multi-defect")

#: Empirical limits on the catch rate (the Terminal-Bench ones): two thirds and one third.
EASY_MIN = 2 / 3
MEDIUM_MIN = 1 / 3
MIN_MODELS = 3


class DifficultyError(ValueError):
    """The label file is missing, unreadable, or does not cover the cases asked for."""


# ── structural ─────────────────────────────────────────────────────────────────

def _op(step: Any) -> str:
    return str(next(iter(step), "")) if isinstance(step, dict) else str(step)


def _shows(meta: dict, *, gated: bool, restarts: bool, oracle_mode: str) -> str:
    cls, functional = meta.get("class"), meta.get("kind") == "functional"
    if cls in _LOUD_CLASSES or (functional and gated):
        return "loud"
    if cls == "lifecycle" or (functional and restarts):
        return "state"
    if cls in _COMPARE_CLASSES:
        return "compare"
    if cls in _SCREEN_CLASSES:
        return "screen"
    # No known class: a check that reads stored state means the screen did not show it.
    return "compare" if oracle_mode in ("db", "content") else "screen"


def structural(case: dict, defect_meta: dict[str, dict]) -> dict[str, Any]:
    """The structural features of one case and the tier they give.

    `defect_meta` is `journey.load_defect_meta` of the case's app.

      ref_steps      number of steps of the reference route (`check.steps`)
      trigger_depth  steps until the defect is reached: the longest `reference_report`
                     of the case's defects; the whole route when a defect has none;
                     0 for a case with no defect
      shows          the hardest `SHOWS` value over the case's defects; `none` without one
      needs_state    the route restarts the app or rotates the device
      defects        number of seeded defects
      typed          number of `type` and `append` steps
    """
    check = case.get("check") or {}
    ops = [_op(s) for s in check.get("steps") or []]
    expect = check.get("expect") or {}
    gated = any(expect.get(k) for k in _GATES)
    restarts = any(o in ("relaunch", "rotate") for o in ops)
    mode = next((k for k in ("db", "content", "present", "absent") if k in expect), "none")
    ids = [b["id"] for b in journey.case_bugs(case)]
    shows = [_shows(defect_meta.get(i) or {}, gated=gated, restarts=restarts, oracle_mode=mode)
             for i in ids]
    depths = []
    for b in case.get("bugs") or []:
        report = b.get("reference_report") if isinstance(b, dict) else None
        steps = (report or {}).get("steps") or []
        depths.append(len(steps) or len(ops))
    out = {
        "tier": "",
        "ref_steps": len(ops),
        "trigger_depth": max(depths, default=0),
        "shows": max(shows, key=SHOWS.index) if shows else "none",
        "needs_state": restarts,
        "defects": len(ids),
        "typed": sum(o in ("type", "append") for o in ops),
    }
    out["tier"] = structural_tier(out)
    return out


def structural_tier(f: dict[str, Any]) -> str:
    """The rule from features to D1..D4. The first line that is true decides:

      no defect   D1 up to 15 reference steps, else D2 (there is nothing to find)
      D1          loud, and reached within 10 steps, and the only defect
      D4          not loud, 60 or more reference steps, and `shows` is compare or state
      D3          not loud, and one of: 40 or more reference steps; shows is state;
                  two or more defects; shows is compare with 16 or more reference
                  steps or 4 or more typed fields
      D2          everything else
    """
    if not f["defects"]:
        return "D1" if f["ref_steps"] <= D1_MAX_CLEAN_STEPS else "D2"
    loud, compare = f["shows"] == "loud", f["shows"] == "compare"
    if loud:
        return ("D1" if f["trigger_depth"] <= D1_MAX_DEPTH and f["defects"] == 1 else "D2")
    if f["ref_steps"] >= D4_STEPS and f["shows"] in ("compare", "state"):
        return "D4"
    if (f["ref_steps"] >= LONG_STEPS or f["shows"] == "state" or f["defects"] >= 2
            or (compare and (f["ref_steps"] >= MID_STEPS or f["typed"] >= DATA_ENTRY_TYPED))):
        return "D3"
    return "D2"


def derived_tags(f: dict[str, Any]) -> list[str]:
    on = {"long": f["ref_steps"] >= LONG_STEPS, "persistence": f["needs_state"],
          "data-entry": f["typed"] >= DATA_ENTRY_TYPED, "multi-defect": f["defects"] >= 2}
    return [t for t in DERIVED_TAGS if on[t]]


# ── empirical ──────────────────────────────────────────────────────────────────

def empirical_tier(catch_rate: float) -> str:
    """easy | medium | hard, by catch rate. The limits are exact thirds: 2 of 3 is easy
    and 1 of 3 is medium."""
    eps = 1e-9
    return ("easy" if catch_rate >= EASY_MIN - eps
            else "medium" if catch_rate >= MEDIUM_MIN - eps else "hard")


def _empirical(by_model: dict[str, list[tuple[int, int]]]) -> dict[str, Any]:
    """`by_model`: model -> [(found, present)] per episode. The rate is the MEAN of the
    models' own rates, so a model with many episodes does not outvote the others."""
    rates = [sum(f for f, _ in eps) / sum(p for _, p in eps) for eps in by_model.values()]
    raw = sum(rates) / len(rates)
    return {"tier": empirical_tier(raw), "catch_rate": round(raw, 4), "models": len(rates),
            "episodes": sum(len(eps) for eps in by_model.values())}


def empirical(results: Iterable[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """(per case id, per `<app>/<defect id>`) catch numbers from result.json documents.

    Only seeded journey episodes count. Dropped: excluded episodes
    (`failures.is_excluded`), internal arms (memory, `leaderboard.is_internal_condition`),
    and a second copy of the same episode in another directory. Model identity is the name
    the board uses, so one model behind two agents or two arms is one model."""
    from .failures import is_excluded
    from .leaderboard import clean_model_name, is_internal_condition

    cases: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    defects: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    seen: set[tuple] = set()
    for r in results:
        m = r.get("metrics") or {}
        present = [str(b) for b in m.get("bugs_present") or []]
        if (r.get("task_type") != journey.TASK_TYPE or m.get("version") != "seeded"
                or not present or not m.get("case_id") or is_excluded(m)
                or is_internal_condition(r.get("condition"))):
            continue
        key = tuple(r.get(k) for k in ("run_id", "agent", "model", "condition", "task_id",
                                       "trial", "started_at"))
        if key in seen:
            continue
        seen.add(key)
        model = clean_model_name(r.get("model"))
        found = {str(b) for b in m.get("bugs_found") or []}
        cases[str(m["case_id"])][model].append((len(found & set(present)), len(present)))
        for b in present:
            defects[f"{m.get('app_id')}/{b}"][model].append((int(b in found), 1))
    return ({k: _empirical(v) for k, v in cases.items()},
            {k: _empirical(v) for k, v in defects.items()})


def case_difficulty(struct: dict[str, Any], emp: dict[str, Any] | None) -> str:
    """The label a selection uses. Empirical easy, medium and hard are D1, D2 and D3; a
    hard case whose structure is D4 stays D4."""
    if emp and emp["models"] >= MIN_MODELS:
        if emp["tier"] == "hard":
            return "D4" if struct["tier"] == "D4" else "D3"
        return {"easy": "D1", "medium": "D2"}[emp["tier"]]
    return struct["tier"]


# ── the file ───────────────────────────────────────────────────────────────────

def build(root: Path, results: Iterable[dict] | None = None,
          previous: dict | None = None) -> dict[str, Any]:
    """The label document of the case files under `root`.

    With `results`, the empirical numbers are computed again from them. With None, the
    numbers of `previous` are kept, so a new case file can get its structural label
    without the saved episodes. Hand-written tags of `previous` are always kept."""
    old_cases = (previous or {}).get("cases") or {}
    old_defects = (previous or {}).get("defects") or {}
    if results is None:
        by_case = {c: e["empirical"] for c, e in old_cases.items() if e.get("empirical")}
        by_defect = {d: e["empirical"] for d, e in old_defects.items() if e.get("empirical")}
    else:
        by_case, by_defect = empirical(results)
    cases: dict[str, dict] = {}
    types: dict[str, dict] = {}
    mapped = defect_types.load_map(root)
    for path in sorted((root / "test-cases").glob("*.yaml")):
        doc = yaml.safe_load(path.read_text()) or {}
        meta = journey.load_defect_meta(doc)
        typed = defect_types.of_doc(path.stem, doc, mapped)
        for d in meta:
            kind, source = typed.get(d, (None, None))
            types[f"{path.stem}/{d}"] = (
                {"defect_type": kind, "defect_type_source": source} if kind else {})
        for case in doc.get("test_cases") or []:
            cid = str(case["id"])
            struct, emp = structural(case, meta), by_case.get(cid)
            kinds = [typed[b["id"]][0] for b in journey.case_bugs(case) if b["id"] in typed]
            kept = [str(t) for t in (old_cases.get(cid) or {}).get("tags") or []
                    if t not in DERIVED_TAGS]
            cases[cid] = {
                "case_difficulty": case_difficulty(struct, emp),
                "structural": struct,
                **({"empirical": emp} if emp else {}),
                "tags": derived_tags(struct) + sorted(set(kept)),
                # The types of the case's defects, and how many of those defects are hard.
                "defect_types": sorted(set(kinds)),
                "hard_types": sum(k in defect_types.HARD_TYPES for k in kinds),
            }
    return {
        "format": FORMAT,
        "corpus_version": corpus.version_of(root),
        "cases": {c: cases[c] for c in sorted(cases)},
        "defects": {d: {**t, **({"empirical": by_defect[d]} if d in by_defect else {})}
                    for d, t in sorted(types.items()) if t or d in by_defect},
    }


def dumps(doc: dict[str, Any], header: str = "") -> str:
    lines = "".join(f"# {line}".rstrip() + "\n" for line in header.splitlines())
    return lines + yaml.safe_dump(doc, sort_keys=False, default_flow_style=None, width=110)


def load(root: Path | None) -> dict[str, Any] | None:
    """The label document under `root`, or None when there is no file."""
    path = root / SIDECAR if root else None
    if path is None or not path.is_file():
        return None
    doc = yaml.safe_load(path.read_text())
    if not isinstance(doc, dict) or not isinstance(doc.get("cases"), dict):
        raise DifficultyError(f"{path} is not a difficulty file (no `cases:` mapping)")
    return doc


def labels() -> dict[str, dict]:
    """{case id: entry} for the public cases, plus the held-out ones when the split has a
    label file."""
    out: dict[str, dict] = {}
    for root in (corpus.PACKAGED, corpus.heldout_dir()):
        out.update((load(root) or {}).get("cases") or {})
    return out
