"""Named defect configurations for the exploration track (QUA-3846).

An exploration episode is one explorer on one app build for a fixed 30 minutes
(docs/exploration-track.md). Each app has one clean build and one or more SEEDED
configurations: named sets of the app's journey defects that are switched on together.
`qualgent-bench stage --config <name>` stages one by name.

The configurations are DERIVED, not written by hand, by three rules:

1. **Eligible defects.** A defect is eligible when at least one journey case seeds it
   (its id is in a case's `bugs:`). Such a defect has measured truth: its seeded
   behaviour was derived on a device and its texts are in `truth/journey-<app>.json`.
   A defect on no case has neither, so the matcher has nothing but its symptom words.
   It stays out of every configuration.
2. **At most one death defect per configuration.** A death defect is the blocking defect
   of a case whose `check.expect` asserts a crash, an ANR or a hang
   (`journey.expected_death`). Every death defect shares the same death vocabulary
   ("keeps stopping", "crashed", "isn't responding"), so with two of them on, a report
   that only says the app crashed cannot be attributed by rules. With one on, the
   bench's canary (`device_facts.fired`) and that one candidate decide it.
3. **No known blocking inside a configuration.** Defect A blocks defect B when the
   CreateBench control derive (`create_control_derivation` in the truth file, replayed
   3 times on a device) found that B's own case route no longer holds with A switched
   on. A and B then go in different configurations, so B's route stays reachable.
   `INFERRED_BLOCKS` adds the few blocks that need both defects on at once (one
   defect's effect creates the other's trigger), each with its evidence from the patch
   source.

Death defects are placed first, one per configuration. The other defects are then
placed, most-constrained first, each in the configuration with the fewest members it
does not conflict with; a new configuration opens only when none fits. An app with no
death defect has one seeded configuration.

What the rules cannot see: most defect pairs were never replayed together (the control
derive stops after three eligible candidates per case), so an unmeasured pair may still
block. Every configuration is therefore `checked: false` until the configuration check
in docs/exploration-track.md (each member's case route replayed with the whole
configuration on) passes on a device. `stage` warns when it stages an unchecked one.

The file `data/exploration/configurations.yaml` is the output. It is not a corpus file
(`corpus.CORPUS_GLOBS`), so it does not change `corpus_version`; the exploration track's
scoring release must include it. `scripts/derive_exploration_configs.py` writes it and
`--check` fails when it is stale.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from . import corpus, journey

CONFIG_FILE = corpus.PACKAGED / "exploration" / "configurations.yaml"
#: Bump when a rule above changes. Written into the file.
RULES_VERSION = 1
#: The configuration name that switches nothing on (the staging command's own word).
CLEAN = "clean"

#: Blocks the control derive cannot measure, because they need BOTH defects on: A's
#: effect creates B's trigger, or the reverse, so with both on one masks the other.
#: Each entry is (a, b, app, evidence). Read from the patch source, never guessed.
INFERRED_BLOCKS: tuple[tuple[str, str, str, str], ...] = (
    ("contact-without-number-open-crash", "phone-number-dropped", "fossify-contacts",
     ("phone-number-dropped empties a new contact's numbers; the crash patch fires on "
      "opening any contact whose numbers are empty, so contacts-phone's route dies on "
      "opening Alice before the dropped number can be read "
      "(data/benchmarks/fossify-contacts.yaml, both patches)")),
)


def _cases(doc: dict) -> list[dict]:
    return [c for c in doc.get("test_cases") or [] if c.get("id")]


def seeding_cases(doc: dict) -> dict[str, list[str]]:
    """{defect id: [case ids whose `bugs:` name it]}, in file order."""
    out: dict[str, list[str]] = {}
    for c in _cases(doc):
        for b in journey.case_bugs(c):
            out.setdefault(b["id"], []).append(str(c["id"]))
    return out


def eligible_defects(doc: dict) -> list[str]:
    """Rule 1: defects some case seeds, in `defects:` order."""
    seeded = seeding_cases(doc)
    return [str(d["id"]) for d in doc.get("defects") or [] if str(d.get("id")) in seeded]


def death_defects(doc: dict) -> list[str]:
    """Rule 2's input: the blocking defect of every case that asserts a death."""
    defects = journey.load_defects(doc)
    out: list[str] = []
    for c in _cases(doc):
        design = journey.case_design(c, defects)
        if design["death"] and design["blocking"] and design["blocking"] not in out:
            out.append(design["blocking"])
    return out


def measured_blocks(doc: dict, truth: dict) -> tuple[set[tuple[str, str]], int]:
    """Rule 3's input. ({(a, b): a switched on alone broke b's case route}, the number of
    ordered eligible pairs no derive measured). A pair inside one case is not a pair
    here: those defects are already on together in that case's seeded build."""
    eligible = eligible_defects(doc)
    cases = {str(c["id"]): c for c in _cases(doc)}
    blocks: set[tuple[str, str]] = set()
    unmeasured = 0
    for b, case_ids in seeding_cases(doc).items():
        if b not in eligible:
            continue
        same_case = {d for cid in case_ids for d in
                     (x["id"] for x in journey.case_bugs(cases[cid]))}
        for a in eligible:
            if a == b or a in same_case:
                continue
            seen = False
            for cid in case_ids:
                cands = ((truth.get(cid) or {}).get(journey.CONTROL_DERIVATION_KEY)
                         or {}).get("candidates") or {}
                if a in cands:
                    seen = True
                    if not cands[a].get("eligible"):
                        blocks.add((a, b))
            if not seen:
                unmeasured += 1
    app_id = str(doc.get("app") or "")
    for a, b, app, _why in INFERRED_BLOCKS:
        if app == app_id and a in eligible and b in eligible:
            blocks.add((a, b))
    return blocks, unmeasured


def derive(doc: dict, truth: dict) -> dict[str, Any]:
    """The configurations of one app, by the module's rules. Deterministic."""
    eligible = eligible_defects(doc)
    deaths = [d for d in death_defects(doc) if d in eligible]
    blocks, unmeasured = measured_blocks(doc, truth)

    def conflict(x: str, y: str) -> bool:
        return ((x, y) in blocks or (y, x) in blocks
                or (x in deaths and y in deaths))

    groups: list[list[str]] = [[d] for d in deaths]
    rest = [d for d in eligible if d not in deaths]
    order = {d: i for i, d in enumerate(eligible)}
    rest.sort(key=lambda d: (-sum(1 for e in eligible if e != d and conflict(d, e)),
                             order[d]))
    for d in rest:
        fits = [g for g in groups if not any(conflict(d, e) for e in g)]
        if fits:
            min(fits, key=lambda g: (len(g), groups.index(g))).append(d)
        else:
            groups.append([d])
    configs = []
    for i, g in enumerate(groups, start=1):
        members = sorted(g, key=order.__getitem__)
        configs.append({
            "name": f"s{i}",
            "defects": members,
            "death": next((d for d in members if d in deaths), None),
            "checked": False,
        })
    excluded = [str(d["id"]) for d in doc.get("defects") or []
                if str(d.get("id")) not in eligible]
    return {
        "configurations": configs,
        "excluded": excluded,
        "blocks": sorted([list(p) for p in blocks]),
        "unmeasured_pairs": unmeasured,
    }


def public_apps() -> list[str]:
    """Apps with a journey test-case file in the PACKAGED (public) corpus. Held-out apps
    never get a row in the public file."""
    return sorted(p.stem for p in (corpus.PACKAGED / "test-cases").glob("*.yaml"))


def derive_all() -> dict[str, Any]:
    apps: dict[str, Any] = {}
    for app_id in public_apps():
        doc = yaml.safe_load((corpus.PACKAGED / "test-cases" / f"{app_id}.yaml").read_text())
        tpath = corpus.PACKAGED / "truth" / f"journey-{app_id}.json"
        truth = json.loads(tpath.read_text()) if tpath.exists() else {}
        apps[app_id] = derive(doc, truth)
    return {"rules_version": RULES_VERSION, "apps": apps}


def load_file(path: Path | None = None) -> dict[str, Any]:
    p = path or CONFIG_FILE
    return yaml.safe_load(p.read_text()) if p.exists() else {"apps": {}}


def named(app_id: str, path: Path | None = None) -> dict[str, dict[str, Any]]:
    """{name: configuration} for one app; empty when the app has none."""
    row = (load_file(path).get("apps") or {}).get(app_id) or {}
    return {str(c["name"]): c for c in row.get("configurations") or []}
