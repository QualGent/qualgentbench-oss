#!/usr/bin/env python3
"""Build a named case selection (docs/selections.md).

    uv run python scripts/build_selection.py journey-smoke-v1 \\
        --quota D1=4,D2=4,D3=4 --seed journey-smoke-v1 --public-only --write

For each tier the places are spread over the apps in proportion to each app's pool
(largest remainder, at least one place per app that has a case). Inside one app and tier
the cases are ordered by sha256(seed + ":" + case id) and the first N are taken. The same
arguments on the same corpus and labels give the same file, byte for byte.

`--type-quota side-effect=20,derived-value=20` also asks for at least that many cases with a
defect of each type (docs/defect-classes.md, "Defect type"). The tier quotas stay exact: a
chosen case is exchanged for another one of the same tier, in the same app when possible.

The file records the realised `mix`: cases per tier and seeded defects per type, public and
held-out together.

With QGB_HELDOUT_DIR set, held-out cases take part in their own pool. Their share of each
tier is the pool's own proportion, or `--heldout-share`. Their ids go only to
`<split>/selections/<name>.yaml`; the public file gets the count and a hash.

Without `--write` the public file is printed. An existing selection is never changed: a
released selection is frozen, so a different one needs a new name.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path

import yaml

from qualgentbench import corpus, defect_types, difficulty, journey, selection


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


def kinds_of(root: Path | None) -> dict[str, dict[str, int]]:
    """{case id: {defect type: how many of its seeded defects}} under `root`."""
    out: dict[str, dict[str, int]] = {}
    mapped = defect_types.load_map(root)
    for p in sorted((root / "test-cases").glob("*.yaml")) if root else []:
        doc = yaml.safe_load(p.read_text()) or {}
        typed = defect_types.of_doc(p.stem, doc, mapped)
        for c in doc.get("test_cases") or []:
            out[str(c["id"])] = dict(Counter(
                typed[b["id"]][0] if b["id"] in typed else defect_types.UNTYPED
                for b in journey.case_bugs(c)))
    return out


def parse_type_quotas(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        kind, eq, n = part.partition("=")
        kind = kind.strip().lower()
        if not eq or not n.strip().isdigit() or kind in out or kind not in defect_types.TYPES:
            raise argparse.ArgumentTypeError(
                f"{part!r}: write each type once, as side-effect=20. "
                f"Valid types: {', '.join(defect_types.TYPES)}")
        out[kind] = int(n)
    return out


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


def same_selection(path: Path, doc: dict) -> bool:
    """`path` already holds this selection, in the form from before `mix` was recorded.
    Such a file is released and stays as it is."""
    if not path.is_file():
        return False
    old = yaml.safe_load(path.read_text())
    return "mix" not in old and old == {k: v for k, v in doc.items() if k != "mix"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="e.g. journey-smoke-v1")
    ap.add_argument("--quota", required=True, type=parse_quotas, metavar="D1=N,D2=N,...",
                    help="how many cases of each tier, public and held-out together")
    ap.add_argument("--type-quota", type=parse_type_quotas, default={}, metavar="TYPE=N,...",
                    help="at least this many cases with a defect of each type")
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
            heldout_version=corpus.heldout_version(), heldout_share=args.heldout_share,
            kinds={**kinds_of(corpus.PACKAGED), **kinds_of(held_root)},
            type_quotas={t: n for t, n in args.type_quota.items() if n})
        text = selection.dumps(doc)
        if not args.write:
            print(text, end="")
            return 0
        if private is not None:
            write_once(selection.path_of(args.name, held_root), selection.dumps(private))
        if not same_selection(selection.path_of(args.name), doc):
            write_once(selection.path_of(args.name), text)
    except (selection.SelectionError, difficulty.DifficultyError,
            defect_types.DefectTypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{doc['selection_id']}: {len(doc['public_cases'])} public and "
          f"{doc['heldout']['count']} held-out case(s)")
    print(f"wrote {selection.path_of(args.name)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
