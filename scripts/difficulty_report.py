#!/usr/bin/env python3
"""Write the difficulty labels and tags of the journey cases (docs/selections.md).

    uv run python scripts/difficulty_report.py                      # print the tables
    uv run python scripts/difficulty_report.py --write              # update the public file
    uv run python scripts/difficulty_report.py --write \\
        --results ~/runs-a --results ~/runs-b                       # with saved episodes
    QGB_HELDOUT_DIR=/path/to/split uv run python scripts/difficulty_report.py \\
        --results ~/runs-a --heldout-out /path/to/split/difficulty/journey.yaml

The structural label comes from the case files. The rule is `difficulty.structural_tier`.
The empirical label comes from the episode `result.json` files under each `--results`
directory. `--results` REPLACES every empirical number in the file, so give all the
directories that must count. Without `--results` the numbers in the file stay.

The public file gets public cases only. An episode of a case that is not public goes to
`--heldout-out` and is never written to, or named by, the public output. `--heldout-out`
must be outside the repository. No device, no network; the saved episodes are only read.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Iterator

from qualgentbench import corpus, difficulty
from qualgentbench.contamination import CANARY

HEADER = f"""{CANARY}  <- contamination canary. An agent must never see this file.
Difficulty labels and tags of the journey cases (docs/selections.md).
Written by scripts/difficulty_report.py. The corpus hash does not cover this file.
You may add your own names to a case's `tags`; the script keeps them. Do not edit the rest."""


def read_results(dirs: list[Path]) -> Iterator[dict]:
    for d in dirs:
        for path in sorted(d.rglob("result.json")):
            try:
                doc = json.loads(path.read_text())
            except (OSError, ValueError):
                print(f"warning: skipped an unreadable result file: {path}", file=sys.stderr)
                continue
            if isinstance(doc, dict) and doc.get("task_type"):
                yield doc


def inside_repo(path: Path) -> bool:
    here = path.expanduser().resolve()
    return corpus.REPO_ROOT.resolve() in here.parents


def table(doc: dict, title: str) -> str:
    cases = doc["cases"].values()
    final = Counter(e["case_difficulty"] for e in cases)
    struct = Counter(e["structural"]["tier"] for e in cases)
    used = Counter(e["case_difficulty"] for e in cases
                   if (e.get("empirical") or {}).get("models", 0) >= difficulty.MIN_MODELS)
    lines = [f"{title}: {len(doc['cases'])} cases (corpus {doc['corpus_version']})",
             f"  {'tier':6s}{'cases':>7s}{'structural':>12s}{'from results':>14s}"]
    lines += [f"  {t:6s}{final[t]:7d}{struct[t]:12d}{used[t]:14d}" for t in difficulty.TIERS]
    tags = Counter(t for e in cases for t in e["tags"])
    lines.append("  tags: " + (", ".join(f"{t} {n}" for t, n in sorted(tags.items())) or "none"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", action="append", type=Path, default=[], metavar="DIR",
                    help="a directory with saved episodes (searched for result.json); repeatable")
    ap.add_argument("--write", action="store_true", help="write the public label file")
    ap.add_argument("--heldout-out", type=Path, metavar="FILE",
                    help="write the held-out labels here (outside the repository)")
    args = ap.parse_args(argv)
    if missing := [d for d in args.results if not d.is_dir()]:
        ap.error(f"not a directory: {', '.join(map(str, missing))}")
    if args.heldout_out and inside_repo(args.heldout_out):
        ap.error("--heldout-out is inside the repository; held-out ids must never be there")
    held_root = corpus.heldout_dir()
    if args.heldout_out and not corpus.heldout_apps():
        ap.error(f"--heldout-out needs the split: set {corpus.HELDOUT_ENV}")

    results = list(read_results(args.results)) if args.results else None
    public_path = corpus.PACKAGED / difficulty.SIDECAR
    public = difficulty.build(corpus.PACKAGED, results, difficulty.load(corpus.PACKAGED))
    print(table(public, "Public"))
    if args.write:
        public_path.parent.mkdir(parents=True, exist_ok=True)
        public_path.write_text(difficulty.dumps(public, HEADER))
        print(f"wrote {public_path}")
    if results is not None:
        used, _ = difficulty.empirical(results)
        other = [e for c, e in used.items() if c not in public["cases"]]
        if other and not corpus.heldout_apps():
            print(f"{len(other)} other case(s) in the results are not public; set "
                  f"{corpus.HELDOUT_ENV} to label them")
    if corpus.heldout_apps():
        held = difficulty.build(held_root, results, difficulty.load(held_root))
        print(table(held, "Held-out"))
        if args.heldout_out:
            args.heldout_out.parent.mkdir(parents=True, exist_ok=True)
            args.heldout_out.write_text(difficulty.dumps(held, HEADER))
            print(f"wrote {args.heldout_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
