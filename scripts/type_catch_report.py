#!/usr/bin/env python3
"""Catch rate by defect type over saved journey episodes (docs/defect-classes.md).

    uv run python scripts/type_catch_report.py DIR [DIR ...]     # searched for result.json

One block per agent, model and condition: seeded defects found / present for each type,
then the hard types together and all types. The verdicts are read as they were saved
(`scripts/rescore_journey.py` prints the same table for rescored ones). The type is the one
stamped on the episode (`metrics.defect_types`); an older episode gets the current corpus's.
Excluded episodes do not count, and a second copy of an episode counts once. No case id and
no defect id is printed. No device, no network; the episodes are only read.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from qualgentbench import defect_types
from qualgentbench.result import RunResult


def read(dirs: list[Path]) -> list[RunResult]:
    out: dict[tuple, RunResult] = {}
    for path in sorted({p for d in dirs for p in d.rglob("result.json")}):
        try:
            r = RunResult.model_validate_json(path.read_text())
        except (OSError, ValueError):
            print(f"warning: skipped an unreadable result file: {path}", file=sys.stderr)
            continue
        out.setdefault((r.run_id, r.agent, r.model, r.condition, r.task_id, r.trial,
                        str(r.started_at)), r)
    return list(out.values())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="+", type=Path, metavar="DIR")
    args = ap.parse_args(argv)
    if missing := [d for d in args.dirs if not d.is_dir()]:
        ap.error(f"not a directory: {', '.join(map(str, missing))}")
    lines = defect_types.catch_lines(read(args.dirs))
    print("\n".join(lines) or "no seeded journey episode found")
    return 0 if lines else 1


if __name__ == "__main__":
    sys.exit(main())
