#!/usr/bin/env python3
"""Build a named case selection (docs/selections.md).

    uv run python scripts/build_selection.py journey-smoke-v1 \\
        --quota D1=4,D2=4,D3=4 --seed journey-smoke-v1 --public-only --write

For each tier the places are spread over the apps in proportion to each app's pool
(largest remainder, at least one place per app that has a case). Inside one app and tier
the cases are ordered by sha256(seed + ":" + case id) and the first N are taken. The same
arguments on the same corpus and labels give the same file, byte for byte.

With QGB_HELDOUT_DIR set, held-out cases take part in their own pool. Their share of each
tier is the pool's own proportion, or `--heldout-share`. Their ids go only to
`<split>/selections/<name>.yaml`; the public file gets the count and a hash.

Without `--write` the public file is printed. An existing selection is never changed: a
released selection is frozen, so a different one needs a new name.
"""

from __future__ import annotations

import argparse
import sys
from fractions import Fraction
from pathlib import Path

import yaml

from qualgentbench import corpus, difficulty, selection


def pool_of(root: Path | None, version: str | None) -> dict[str, tuple[str, str]]:
    """{case id: (app id, case_difficulty)} of the cases under `root`."""
    if root is None:
        return {}
    doc = difficulty.load(root)
    if doc is None:
        raise selection.SelectionError(f"{root / difficulty.SIDECAR} does not exist; write it "
                                       f"with scripts/difficulty_report.py first")
    if doc.get("corpus_version") != version:
        raise selection.SelectionError(
            f"{root / difficulty.SIDECAR} was written for corpus {doc.get('corpus_version')}, "
            f"and the corpus is {version}; run scripts/difficulty_report.py again")
    apps = {str(c["id"]): p.stem for p in sorted((root / "test-cases").glob("*.yaml"))
            for c in (yaml.safe_load(p.read_text()) or {}).get("test_cases") or []}
    return {c: (apps[c], e["case_difficulty"]) for c, e in doc["cases"].items()}


def parse_quotas(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        tier, eq, n = part.partition("=")
        tier = tier.strip().upper()
        if not eq or not n.strip().isdigit() or tier in out:
            raise argparse.ArgumentTypeError(f"{part!r}: write each tier once, as D3=40")
        out[tier] = int(n)
    return out


def write_once(path: Path, text: str) -> None:
    if path.is_file() and path.read_text() != text:
        raise selection.SelectionError(f"{path} exists and is different. A selection never "
                                       f"changes: use a new name.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="e.g. journey-smoke-v1")
    ap.add_argument("--quota", required=True, type=parse_quotas, metavar="D1=N,D2=N,...",
                    help="how many cases of each tier, public and held-out together")
    ap.add_argument("--seed", required=True)
    held = ap.add_mutually_exclusive_group()
    held.add_argument("--heldout-share", type=Fraction, metavar="0..1",
                      help="the held-out part of each tier (default: the pool's proportion)")
    held.add_argument("--public-only", action="store_true", help="take no held-out case")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    held_root = corpus.heldout_dir() if corpus.heldout_apps() and not args.public_only else None
    if args.heldout_share and held_root is None:
        ap.error(f"--heldout-share needs the split: set {corpus.HELDOUT_ENV}")
    try:
        doc, private = selection.build(
            args.name, args.quota, args.seed,
            public=pool_of(corpus.PACKAGED, corpus.corpus_version()),
            heldout=pool_of(held_root, corpus.heldout_version()),
            corpus_version=corpus.corpus_version(),
            heldout_version=corpus.heldout_version(), heldout_share=args.heldout_share)
        text = selection.dumps(doc)
        if not args.write:
            print(text, end="")
            return 0
        if private is not None:
            write_once(selection.path_of(args.name, held_root), selection.dumps(private))
        write_once(selection.path_of(args.name), text)
    except (selection.SelectionError, difficulty.DifficultyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{doc['selection_id']}: {len(doc['public_cases'])} public and "
          f"{doc['heldout']['count']} held-out case(s)")
    print(f"wrote {selection.path_of(args.name)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
