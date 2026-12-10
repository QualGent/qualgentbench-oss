#!/usr/bin/env python3
"""Translate saved journey episodes into episode records and validate each (QUA-3825).

Every journey episode under the given runs dirs (any folder holding a `result.json`
whose task type is journey) is translated by its adapter's translator, with the bench
files rebuilt from the saved result the way `rescore_journey.py` rebuilds a spec
(`rescore.saved_spec`). No agent, no device, no model call.

By default nothing is written into the saved episodes: the records go under `--out`
(one folder per episode, named by its path relative to the runs dir). `--in-place`
writes `<episode>/record/` instead, as a live run does.

    uv run python scripts/translate_episodes.py ~/.qualgentbench/runs --out /tmp/records
    uv run python scripts/translate_episodes.py RUNS --run <run_id> --out DIR
    uv run python scripts/translate_episodes.py RUNS --in-place

Exits 0 only when every journey episode found was translated and validates; it prints
one line per episode that did not, and the counts."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from qualgentbench import journey                                 # noqa: E402
from qualgentbench.episode_record_writer import RECORD_DIR, record_saved_episode  # noqa: E402
from qualgentbench.rescore import journey_tasks_by_id             # noqa: E402


def episodes(root: Path, run_ids: set[str]):
    for result in sorted(root.rglob("result.json")):
        if RECORD_DIR in result.parts or "_runs" in result.parts:
            continue
        try:
            doc = json.loads(result.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if doc.get("task_type") != journey.TASK_TYPE:
            continue
        if run_ids and doc.get("run_id") not in run_ids:
            continue
        yield result.parent


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs_dirs", nargs="+", type=Path)
    ap.add_argument("--run", action="append", default=[], help="only this run id (repeatable)")
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--out", type=Path, help="write records under this folder")
    where.add_argument("--in-place", action="store_true",
                       help="write <episode>/record/ inside each saved episode")
    ap.add_argument("--show", type=int, default=3, help="problems shown per episode")
    args = ap.parse_args(argv)

    tasks = journey_tasks_by_id()
    counts: Counter = Counter()
    failed = 0
    for n, root in enumerate(args.runs_dirs):
        root = root.expanduser().resolve()
        for ep in episodes(root, set(args.run)):
            out = None if args.in_place else args.out / str(n) / ep.relative_to(root)
            try:
                status, problems = record_saved_episode(ep, tasks, out)
            except Exception as exc:  # noqa: BLE001 - report every episode, then fail
                status, problems = "error", [f"{type(exc).__name__}: {exc}"]
            counts[status] += 1
            if status in ("invalid", "error"):
                failed += 1
                print(f"{status.upper()} {ep}")
                for p in problems[:args.show]:
                    print(f"    {p}")
    total = sum(counts.values())
    print(f"{total} journey episodes: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    return 1 if failed or not total else 0


if __name__ == "__main__":
    sys.exit(main())
