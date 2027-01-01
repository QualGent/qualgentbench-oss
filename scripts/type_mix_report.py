#!/usr/bin/env python3
"""The mix of defect TYPES in the journey pool (docs/defect-classes.md, "Defect type").

    uv run python scripts/type_mix_report.py                          # the public pool
    uv run python scripts/type_mix_report.py --cases-file my.txt      # some of its cases
    uv run python scripts/type_mix_report.py --root "$QGB_HELDOUT_DIR"
    uv run python scripts/type_mix_report.py --json

Per type: the declared defects, the ones a case seeds, and the cases that seed at least one;
then declared defects per app, and seeded defects per difficulty tier (`case_difficulty`; a
defect that two cases seed counts once in each). With `--cases-file` only the defects that
those cases seed are counted. The share of hard types is over the declared defects.
`scripts/mix_report.py` reports the other axis, the defect class. A pure reader of the files;
exit 1 when a defect has no type.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import yaml

from qualgentbench import corpus, defect_types, difficulty, journey, selection

COLUMNS = (*defect_types.TYPES, defect_types.UNTYPED)


def mix(root: Path, only: set[str] | None = None) -> dict:
    mapped, labels = defect_types.load_map(root), (difficulty.load(root) or {}).get("cases") or {}
    declared, seeded, cases = Counter(), Counter(), Counter()
    apps: dict[str, Counter] = {}
    tiers: dict[str, Counter] = {}
    untyped: list[str] = []
    seen: set[str] = set()
    for path in sorted((root / "test-cases").glob("*.yaml")):
        doc = yaml.safe_load(path.read_text()) or {}
        typed = defect_types.of_doc(path.stem, doc, mapped)
        kind = {d: typed[d][0] if d in typed else defect_types.UNTYPED
                for d in defect_types.entries(doc)}
        on_case: set[str] = set()
        for case in doc.get("test_cases") or []:
            cid = str(case["id"])
            if only is not None and cid not in only:
                continue
            seen.add(cid)
            ids = [b["id"] for b in journey.case_bugs(case) if b["id"] in kind]
            on_case.update(ids)
            tier = (labels.get(cid) or {}).get("case_difficulty") or "-"
            tiers.setdefault(tier, Counter()).update(kind[i] for i in ids)
            cases.update({kind[i] for i in ids})
        listed = [d for d in kind if only is None or d in on_case]
        if listed:
            apps[path.stem] = Counter(kind[d] for d in listed)
        declared.update(kind[d] for d in listed)
        seeded.update(kind[d] for d in on_case)
        untyped += [f"{path.stem}/{d}" for d in listed if kind[d] == defect_types.UNTYPED]
    if only and (unknown := only - seen):
        raise selection.SelectionError(f"unknown case id(s): {', '.join(sorted(unknown))}")
    total = sum(declared.values())
    hard = sum(declared[t] for t in defect_types.HARD_TYPES)
    return {"root": str(root), "cases": len(seen), "defects": total,
            "hard": hard, "hard_share": round(100 * hard / total, 1) if total else 0.0,
            "types": {t: {"defects": declared[t], "on_a_case": seeded[t], "cases": cases[t]}
                      for t in COLUMNS if t != defect_types.UNTYPED or declared[t]},
            "apps": {a: dict(c) for a, c in apps.items()},
            "tiers": {t: dict(tiers[t]) for t in sorted(tiers)},
            "untyped": untyped}


def _grid(title: str, rows: dict[str, dict[str, int]], shown: list[str]) -> list[str]:
    """One line per row, one numbered column per type that occurs."""
    wide = max([len(title), *map(len, rows)])
    lines = [f"  {title:{wide}s} " + " ".join(f"{'#' + str(i):>4s}" for i in range(1, len(shown) + 1))
             + "  total  hard"]
    for name, c in rows.items():
        hard = sum(c.get(t, 0) for t in defect_types.HARD_TYPES)
        lines.append(f"  {name:{wide}s} " + " ".join(f"{c.get(t) or '-':>4}" for t in shown)
                     + f"  {sum(c.values()):5d} {hard:5d}")
    return lines


def render(rep: dict) -> str:
    shown = [t for t in rep["types"] if rep["types"][t]["defects"]]
    lines = [f"Defect types: {rep['defects']} defect(s), {rep['cases']} case(s)", "",
             f"  {'':>3s} {'type':22s} {'defects':>7s} {'share':>6s} {'on a case':>9s} {'cases':>6s}"]
    for t, n in rep["types"].items():
        col = f"#{shown.index(t) + 1}" if t in shown else ""
        share = 100 * n["defects"] / rep["defects"] if rep["defects"] else 0
        lines.append(f"  {col:>3s} {t:22s} {n['defects']:7d} {share:5.1f}% {n['on_a_case']:9d} "
                     f"{n['cases']:6d}")
    lines += ["", f"  hard types: {rep['hard']} of {rep['defects']} ({rep['hard_share']}%)  "
                  f"[{', '.join(defect_types.HARD_TYPES)}]",
              "", "Defects per app", *_grid("app", rep["apps"], shown),
              "", "Seeded defects per difficulty tier", *_grid("tier", rep["tiers"], shown)]
    if rep["untyped"]:
        lines += ["", f"FAIL: {len(rep['untyped'])} defect(s) have no type:",
                  *(f"  {d}" for d in rep["untyped"])]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=corpus.PACKAGED,
                    help="a data root holding test-cases/ (default: the packaged corpus)")
    ap.add_argument("--cases-file", type=Path, help="only these cases, one id per line")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not corpus.apps_in(args.root):
        print(f"FAIL: no test-case files under {args.root / 'test-cases'}")
        return 1
    try:
        only = set(selection.read_cases_file(args.cases_file)) if args.cases_file else None
        rep = mix(args.root, only)
    except (selection.SelectionError, defect_types.DefectTypeError) as exc:
        print(f"FAIL: {exc}")
        return 1
    print(json.dumps(rep, indent=2) if args.json else render(rep))
    return 1 if rep["untyped"] else 0


if __name__ == "__main__":
    sys.exit(main())
