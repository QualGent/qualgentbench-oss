"""The defect type: how the symptom of a seeded defect shows (QUA-3952).

The paid pilots showed that a defect's TYPE, and not the length of its case, decides how
often it is found. The types and the rules for choosing one are in docs/defect-classes.md
("Defect type"). Every defect has exactly one.

Where a type comes from:

* `authored`: the defect's entry in the case file has `defect_type:`. This wins.
* `classified`: a person reviewed the defect and wrote the type in the map file,
  `data/difficulty/defect-types.yaml`. The defects from before the field have this.

The map file is beside the corpus, so the corpus hash does not read it. The types of
held-out defects are in the same file under the split, and never in this repository.
Nothing that scores an episode reads a type.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from . import corpus

MAP_FILE = "difficulty/defect-types.yaml"

#: Found almost always, by weak models too.
EASY_TYPES = ("wrong-value", "not-saved", "loud")
#: What new defects are written for. `hard_types` counts these.
HARD_TYPES = ("side-effect", "derived-value", "cross-screen", "absence", "state-dependent",
              "lifecycle-side-effect", "permission", "visual")
#: Often missed, but weak on fairness: not used for new defects and not counted as hard.
WEAK_TYPES = ("extra-control", "outside-knowledge")
TYPES = EASY_TYPES + HARD_TYPES + WEAK_TYPES

AUTHORED, CLASSIFIED = "authored", "classified"
UNTYPED = "untyped"


class DefectTypeError(ValueError):
    """A type outside the list, or a map file that cannot be read."""


def _checked(value: Any, where: str) -> str:
    if value not in TYPES:
        raise DefectTypeError(f"{where}: unknown defect type {value!r}\n"
                              f"  Valid: {', '.join(TYPES)}")
    return str(value)


def load_map(root: Path | None) -> dict[str, str]:
    """{`<app>/<defect id>`: type} of the reviewed map under `root`; empty without a file."""
    path = root / MAP_FILE if root else None
    if path is None or not path.is_file():
        return {}
    doc = yaml.safe_load(path.read_text())
    apps = doc.get("defects") if isinstance(doc, dict) else None
    if not isinstance(apps, dict) or not all(isinstance(d, dict) for d in apps.values()):
        raise DefectTypeError(f"{path} is not a defect type map (`defects: {{app: {{id: type}}}}`)")
    return {f"{app}/{did}": _checked(t, f"{path.name}: {app}/{did}")
            for app, ids in apps.items() for did, t in ids.items()}


def entries(doc: dict | None) -> dict[str, dict]:
    """{defect id: its entry} of one case document."""
    return {str(d["id"]): d for d in (doc or {}).get("defects") or []
            if isinstance(d, dict) and d.get("id") is not None}


def of_doc(app_id: str, doc: dict | None, mapped: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """{defect id: (type, source)} for one app. A defect with no type is left out."""
    out: dict[str, tuple[str, str]] = {}
    for did, entry in entries(doc).items():
        key = f"{app_id}/{did}"
        if entry.get("defect_type") is not None:
            out[did] = (_checked(entry["defect_type"], key), AUTHORED)
        elif key in mapped:
            out[did] = (mapped[key], CLASSIFIED)
    return out


def for_app(app_id: str) -> dict[str, str]:
    """{defect id: type} of one app, public or held-out. Reads the case file and the map,
    not the label file, so a new case needs no regenerated labels."""
    root = corpus.heldout_dir() if corpus.is_heldout(app_id) else corpus.PACKAGED
    path = root / "test-cases" / f"{app_id}.yaml"
    if not path.is_file():
        return {}
    got = of_doc(app_id, yaml.safe_load(path.read_text()), load_map(root))
    return {did: t for did, (t, _) in got.items()}


def stamp(metrics: Mapping[str, Any], app_id: str) -> dict[str, str | None]:
    """`metrics.defect_types` of one episode: {defect id: type} for the defects present and
    found. None is a defect whose type is not known. A bad type in a file is the lint's
    problem, so it gives None here and never stops a finished episode."""
    ids = [str(b) for k in ("bugs_present", "bugs_found") for b in metrics.get(k) or []]
    try:
        types = for_app(app_id) if ids else {}
    except DefectTypeError:
        types = {}
    return {i: types.get(i) for i in dict.fromkeys(ids)}


# ── a first guess for a person to review ───────────────────────────────────────

_LOUD = ("crash", "anr", "stuck")
_ARITHMETIC = re.compile(r"\b(averages?|totals?|counts?|sum|difference|share|ages?|sort(?:ed|s)?|"
                         r"computed|percentage)\b", re.I)
_RESTART = re.compile(r"\b(restarts?|restarted|relaunch(?:ed)?|reopened)\b", re.I)


def propose(entry: Mapping[str, Any], title: str = "") -> str:
    """The type that the entry's own fields suggest. A draft only: the fields do not say
    what the case states, and that decides between `wrong-value` and the harder types."""
    cls = str(entry.get("class") or "")
    shown = entry.get("symptom_class") or []
    shown = [shown] if isinstance(shown, str) else list(shown)
    words = " ".join([title, *map(str, entry.get("symptoms") or [])])
    if cls in _LOUD or shown == ["crash"]:
        return "loud"
    if cls == "lifecycle":
        return "lifecycle-side-effect" if _RESTART.search(title) else "not-saved"
    if cls == "widget-inventory":
        return "extra-control" if "extra_item" in shown else "absence"
    if cls == "persistence":
        return "not-saved"
    if cls == "content-format" and _ARITHMETIC.search(words):
        return "derived-value"
    return "wrong-value"


# ── catch rate by type ─────────────────────────────────────────────────────────

def catch_by_type(results: Iterable[Any]) -> dict[tuple[str, str, str], dict[str, Counter]]:
    """{(agent, model, condition): {type: Counter(found, present)}} over seeded journey
    results (`RunResult` objects). Excluded episodes do not count. The type is the one
    stamped on the episode, and the current corpus's for an episode from before the stamp."""
    from . import journey
    from .failures import is_excluded
    from .leaderboard import clean_model_name

    now: dict[str, dict[str, str]] = {}
    out: dict[tuple[str, str, str], dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    for r in results:
        m = r.metrics or {}
        if r.task_type != journey.TASK_TYPE or is_excluded(m):
            continue
        present = [str(b) for b in m.get("bugs_present") or []]
        found = {str(b) for b in m.get("bugs_found") or []}
        app, stamped = str(m.get("app_id") or ""), m.get("defect_types") or {}
        for bug in present:
            kind = stamped.get(bug)
            if kind is None:
                if app not in now:
                    now[app] = for_app(app)
                kind = now[app].get(bug, UNTYPED)
            cell = out[(r.agent, clean_model_name(r.model), str(r.condition))][kind]
            cell["present"] += 1
            cell["found"] += bug in found
    return {k: dict(v) for k, v in out.items()}


def catch_lines(results: Iterable[Any]) -> list[str]:
    """The table `catch rate by defect type`, one block per agent, model and condition.
    Empty when no result has a seeded defect."""
    groups = catch_by_type(results)
    if not groups:
        return []
    lines = ["Catch rate by defect type (found / present; docs/defect-classes.md)"]
    for (agent, model, condition), cells in sorted(groups.items()):
        lines.append(f"  {agent} · {model} · {condition}")
        rows = [(t, cells[t]) for t in (*TYPES, UNTYPED) if t in cells]
        hard: Counter = sum((cells[t] for t in HARD_TYPES if t in cells), Counter())
        rows += [("hard types", hard), ("all", sum(cells.values(), Counter()))]
        for name, c in rows:
            if c["present"]:
                lines.append(f"    {name:22s} {c['found']:4d} / {c['present']:<4d} "
                             f"{100 * c['found'] / c['present']:4.0f}%")
    return lines
