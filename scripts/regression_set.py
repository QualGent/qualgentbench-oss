#!/usr/bin/env python3
"""The scorer regression set (QUA-3822): saved lab episodes plus a baseline verdict.

Every scorer change is checked against this set. `build` gathers saved episodes from
lab downloads into one directory with a manifest, `baseline` rescores every episode
with the scorer in this checkout and saves the verdicts, and `diff` rescores the set
again and prints every verdict field that differs from the baseline. `diff` exits 1
on any difference, so it can gate a scorer change.

The set holds real transcripts, findings files and held-out episodes. It must never be
committed to this repository. It lives in the private bucket
`s3://qualgent-benchmark-regression-production/qualgentbench/regression/<set-id>/`
(qualgent-research-infra, terraform/modules/benchmark-regression-bucket).

Held-out episodes are scored only when QGB_HELDOUT_DIR points at the held-out split; the
corpus stamp (`corpus_version`, `heldout_version`) of every baseline and diff run is
recorded, and a stamp that differs from the baseline's is reported as a difference.

A set directory looks like this:

    <set>/manifest.json        what the set is: sources, counts, when it was built
    <set>/manifest.jsonl       one line per episode: id, app, case, build, harness,
                               model, condition, experiment, unit, recorded corpus stamp
    <set>/episodes/<id>/       the saved episode directory, as the lab stored it
    <set>/baseline.json        the scorer version, corpus stamp and commit that made it
    <set>/baseline.jsonl       one regression record per episode (`rescore.regression_record`)

Usage (from the repository root):

    VIRTUAL_ENV= uv run python scripts/regression_set.py build --out <set> <lab-download-dir>...
    QGB_HELDOUT_DIR=<split> VIRTUAL_ENV= uv run python scripts/regression_set.py baseline <set>
    QGB_HELDOUT_DIR=<split> VIRTUAL_ENV= uv run python scripts/regression_set.py diff <set>
    VIRTUAL_ENV= uv run python scripts/regression_set.py movement <set> --step NAME=RECORDS...

`movement` (QUA-3835, `scripts/movement_report.py`) reads only records files: the old and
new board rates and ranks, and every verdict that moved, step by step. It rescores nothing.

A source is either a lab download directory, what the lab read API gives for one
experiment (`<dir>/units.json`, the unit rows with `fields=full`, and
`<dir>/<unit-id>/qgb/runs/<case>/<episode>/`), or a local runs directory
(`<runs>/<case>/<episode>/`). An episode found twice with identical files is kept once.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from qualgentbench import corpus, journey, scoring_release
from qualgentbench.rescore import (
    OFFLINE_CARRIED_CONTAMINATION,
    OFFLINE_NOT_FAITHFUL,
    PATH_CONTAMINATION,
    PRESERVED_CONTAMINATION,
    REGRESSION_IGNORED,
    journey_tasks_by_id,
    regression_diff,
    regression_record,
)

MANIFEST = "manifest.json"
MANIFEST_ROWS = "manifest.jsonl"
BASELINE = "baseline.json"
BASELINE_ROWS = "baseline.jsonl"
EPISODES = "episodes"


# ── build ──────────────────────────────────────────────────────────────────────

def _episode_dirs(unit_dir: Path) -> list[Path]:
    runs = unit_dir / "qgb" / "runs"
    return sorted(p.parent for p in runs.glob("*/*/result.json")
                  if not p.parent.parent.name.startswith("_"))


def _episode_dirs_in_runs(runs: Path) -> list[Path]:
    """The episode directories of a local runs dir (`<runs>/<case>/<episode>/result.json`),
    `_runs/` (the harness's own index) left out."""
    return sorted(p.parent for p in runs.glob("*/*/result.json")
                  if p.parent.parent.name != "_runs" and not p.parent.parent.name.startswith("_"))


def _tree_digest(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(x for x in d.rglob("*") if x.is_file()):
        h.update(str(p.relative_to(d)).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def manifest_row(episode_id: str, ep: Path, unit: dict) -> dict:
    """The manifest line of one episode, from its result.json and its lab unit row."""
    r = json.loads((ep / "result.json").read_text())
    m = r.get("metrics") or {}
    prov = unit.get("provenance") or {}
    case, _, build = str(r.get("task_id") or "").partition("~")
    return {
        "episode_id": episode_id,
        "path": f"{EPISODES}/{episode_id}",
        "experiment_id": unit.get("experiment_id"),
        "unit_id": unit.get("id"),
        "unit_key": unit.get("unit_key"),
        "arm": unit.get("arm"),
        "task_type": r.get("task_type"),
        "task_id": r.get("task_id"),
        "app": m.get("app_id") or prov.get("app_id"),
        "case": m.get("case_id") or case,
        "build": m.get("version") or build or None,
        "harness": r.get("agent"),
        "harness_version": prov.get("harness_version"),
        "model": r.get("model"),
        "condition": r.get("condition"),
        "trial": r.get("trial"),
        "run_id": r.get("run_id"),
        "heldout": m.get("heldout", prov.get("heldout")),
        "recorded_scorer_version": m.get("scorer_version"),
        "recorded_scoring_release": m.get("scoring_release"),
        "corpus_version": m.get("corpus_version") or prov.get("corpus_version"),
        "heldout_version": m.get("heldout_version") or prov.get("heldout_version"),
        "brief_version": prov.get("brief_version"),
        "started_at": r.get("started_at"),
    }


def cmd_build(args) -> int:
    out: Path = args.out
    eps_root = out / EPISODES
    if (out / MANIFEST).exists() and not args.force:
        sys.exit(f"{out / MANIFEST} exists; pass --force to rebuild")
    eps_root.mkdir(parents=True, exist_ok=True)
    rows: dict[str, dict] = {}
    digests: dict[str, str] = {}
    sources, skipped = [], {"not_done": 0, "no_episode": 0, "duplicate": 0}
    for src in args.sources:
        units_file = src / "units.json"
        if units_file.is_file():                 # a lab download: one experiment
            units = json.loads(units_file.read_text())
            groups = []
            for u in sorted(units, key=lambda u: (u.get("unit_key") or "", u["id"])):
                if u.get("status") not in args.statuses:
                    skipped["not_done"] += 1
                    continue
                eps = _episode_dirs(src / u["id"])
                if not eps:
                    skipped["no_episode"] += 1
                    continue
                groups.append((u, eps))
        else:                                    # a local runs dir: <runs>/<case>/<episode>/
            units = []
            groups = [({}, _episode_dirs_in_runs(src))]
        n_before = len(rows)
        for u, eps in groups:
            for ep in eps:
                eid = ep.name.rsplit("_", 1)[-1] if "_ep-" in ep.name else ep.name
                digest = _tree_digest(ep)
                if eid in rows:
                    if digests[eid] == digest:          # the same episode downloaded twice
                        skipped["duplicate"] += 1
                        continue
                    eid = f"{eid}-{(u.get('id') or digest)[:8]}"
                    if eid in rows:
                        sys.exit(f"episode id collision that the unit id does not resolve: {ep}")
                dst = eps_root / eid
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(ep, dst, symlinks=True)
                rows[eid] = manifest_row(eid, dst, u)
                digests[eid] = digest
        sources.append({"dir": str(src), "kind": "lab" if units_file.is_file() else "runs",
                        "experiment_id": units[0].get("experiment_id") if units else None,
                        "units": len(units), "episodes": len(rows) - n_before})
    with (out / MANIFEST_ROWS).open("w") as f:
        for eid in sorted(rows):
            f.write(json.dumps(rows[eid], sort_keys=True) + "\n")
    summary = {
        "set_id": out.name,
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "episodes": len(rows),
        "heldout_episodes": sum(1 for r in rows.values() if r.get("heldout")),
        "by_task_type": _count(rows.values(), "task_type"),
        "by_harness": _count(rows.values(), "harness"),
        "by_model": _count(rows.values(), "model"),
        "by_recorded_scorer": _count(rows.values(), "recorded_scorer_version"),
        "skipped_units": skipped,
        "unit_statuses": list(args.statuses),
        "sources": sources,
    }
    (out / MANIFEST).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: summary[k] for k in ("episodes", "heldout_episodes", "skipped_units")}))
    return 0


def _count(rows, key) -> dict:
    out: dict = {}
    for r in rows:
        k = str(r.get(key))
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))


# ── rescoring ──────────────────────────────────────────────────────────────────

_TASKS: dict | None = None


def _record(job: tuple[str, str | None]) -> dict:
    global _TASKS
    if _TASKS is None:
        _TASKS = journey_tasks_by_id()
    path, runs_root = job
    return regression_record(Path(path), _TASKS, runs_root=runs_root)


def rescore_set(set_dir: Path, jobs: int, runs_root: str | None = None) -> list[dict]:
    """One regression record per manifest episode, in manifest order. Each line carries
    the episode id. Parallel across processes; the records do not depend on the order.
    `runs_root` is the hint for episodes that record no workspace path
    (`rescore.recorded_workspace`)."""
    ids = [json.loads(line)["episode_id"]
           for line in (set_dir / MANIFEST_ROWS).read_text().splitlines() if line.strip()]
    paths = [(str((set_dir / EPISODES / i).resolve()), runs_root) for i in ids]
    if jobs > 1:
        with ProcessPoolExecutor(jobs) as ex:
            recs = list(ex.map(_record, paths, chunksize=16))
    else:
        recs = [_record(p) for p in paths]
    return [{"episode_id": i, **r} for i, r in zip(ids, recs, strict=True)]


def offline_summary(rows: list[dict]) -> list[str]:
    """What the offline rescore could and could not re-decide for these records
    (QUA-3893): where each episode's workspace path came from, which contamination
    kinds were kept from the recording, and the checks that are never faithful offline.
    Printed by `baseline` and `diff`."""
    sources: dict[str, int] = {}
    carried: dict[str, int] = {}
    for r in rows:
        off = r.get("offline") or {}
        if not off:
            continue
        src = off.get("workspace_source") or "?"
        sources[src] = sources.get(src, 0) + 1
        for k in off.get("carried") or []:
            carried[k] = carried.get(k, 0) + 1
    blind = sources.get("none", 0)
    return [
        "contamination offline: workspace path from "
        + (", ".join(f"{k} {v}" for k, v in sorted(sources.items())) or "nothing rescored"),
        f"contamination offline: {blind} episodes record no workspace path: their path rules "
        f"({', '.join(sorted(PATH_CONTAMINATION))}) are kept from the recording, not re-decided"
        + (" (pass --runs-root to re-decide them)" if blind else ""),
        "contamination offline: always kept from the recording, never re-decided: "
        + ", ".join(sorted(PRESERVED_CONTAMINATION | OFFLINE_CARRIED_CONTAMINATION))
        + "; recorded hits carried over: "
        + (", ".join(f"{k} {v}" for k, v in sorted(carried.items())) or "none"),
        *(f"contamination offline: not faithful: {note}" for note in OFFLINE_NOT_FAITHFUL),
    ]


def run_meta() -> dict:
    """The scorer, corpus and checkout a baseline or diff run was made with."""
    root = Path(__file__).parents[1]

    def git(*a):
        try:
            return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True,
                                  check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    return {"scorer_version": journey.SCORER_VERSION, **corpus.stamp(),
            **scoring_release.current(),
            "heldout_dir_set": bool(os.environ.get("QGB_HELDOUT_DIR")),
            "bench_commit": git("rev-parse", "HEAD"),
            "bench_dirty": bool(git("status", "--porcelain", "--", "src")),
            "made_at": datetime.now(UTC).isoformat(timespec="seconds")}


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def _statuses(rows: list[dict]) -> dict:
    return _count(rows, "status")


def cmd_baseline(args) -> int:
    set_dir: Path = args.set
    out = set_dir / BASELINE_ROWS
    if out.exists() and not args.force:
        sys.exit(f"{out} exists; pass --force to replace the baseline")
    if not os.environ.get("QGB_HELDOUT_DIR"):
        print("warning: QGB_HELDOUT_DIR is not set; held-out episodes record status no-case",
              file=sys.stderr)
    rows = rescore_set(set_dir, args.jobs, args.runs_root)
    _write_jsonl(out, rows)
    meta = {**run_meta(), "episodes": len(rows), "statuses": _statuses(rows),
            "ignored_fields": list(REGRESSION_IGNORED)}
    (set_dir / BASELINE).write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: meta[k] for k in ("scorer_version", "scoring_release", "corpus_version",
                                            "heldout_version", "episodes", "statuses")}))
    print("\n".join(offline_summary(rows)))
    return 0


def _short(v, n: int = 160) -> str:
    s = json.dumps(v, sort_keys=True) if not isinstance(v, str) else repr(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def cmd_diff(args) -> int:
    set_dir: Path = args.set
    base_meta = json.loads((set_dir / BASELINE).read_text())
    base = {json.loads(line)["episode_id"]: json.loads(line)
            for line in (set_dir / BASELINE_ROWS).read_text().splitlines() if line.strip()}
    rows = rescore_set(set_dir, args.jobs, args.runs_root)
    if args.out:
        _write_jsonl(args.out, rows)
    meta = run_meta()
    ignore = tuple(REGRESSION_IGNORED) + tuple(args.ignore or ())
    print(f"baseline: scorer {base_meta.get('scorer_version')} "
          f"release {base_meta.get('scoring_release') or '-'} corpus {base_meta.get('corpus_version')} "
          f"heldout {base_meta.get('heldout_version')} commit {str(base_meta.get('bench_commit'))[:12]}")
    print(f"current:  scorer {meta['scorer_version']} "
          f"release {meta['scoring_release']} corpus {meta['corpus_version']} "
          f"heldout {meta['heldout_version']} commit {str(meta['bench_commit'])[:12]}"
          f"{' (dirty src)' if meta['bench_dirty'] else ''}")
    n_fields = 0
    changed: set[str] = set()
    for k in ("corpus_version", "heldout_version"):
        if base_meta.get(k) != meta.get(k):
            print(f"STAMP {k}: {base_meta.get(k)} -> {meta.get(k)}")
            n_fields += 1
    cur = {r["episode_id"]: r for r in rows}
    for eid in sorted(set(base) | set(cur)):
        if eid not in cur:
            print(f"{eid}  <episode missing from the set>")
            changed.add(eid)
            continue
        if eid not in base:
            print(f"{eid}  <episode not in the baseline>")
            changed.add(eid)
            continue
        for path, old, new in regression_diff(base[eid], cur[eid], ignore):
            print(f"{eid}  {path}: {_short(old)} -> {_short(new)}")
            n_fields += 1
            changed.add(eid)
    print("\n".join(offline_summary(rows)))
    print(f"{len(cur)} episodes rescored; {len(changed)} with differences; "
          f"{n_fields} differing fields (ignored: {', '.join(ignore)})")
    return 1 if (changed or n_fields) else 0


def _step(text: str) -> tuple[str, Path]:
    name, sep, path = text.partition("=")
    if not sep or not name or not path:
        raise argparse.ArgumentTypeError(f"expected NAME=RECORDS, got {text!r}")
    return name, Path(path)


def cmd_movement(args) -> int:
    import movement_report
    set_dir: Path = args.set
    steps = [("baseline", set_dir / BASELINE_ROWS), *args.step]
    md, data = movement_report.report(set_dir, steps, adjudicator_cache=args.adjudicator_cache,
                                      show_heldout=args.show_heldout)
    if args.out:
        args.out.write_text(md)
    else:
        print(md)
    if args.json:
        args.json.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")
    return 0


RUNS_ROOT_HELP = ("the runs root the episodes ran under (the lab: /work/runs), used only for "
                  "an episode that records no workspace path of its own; without it such an "
                  "episode keeps its run-time contamination result")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="gather saved episodes from lab downloads into a set")
    b.add_argument("--out", type=Path, required=True, help="the set directory to write")
    b.add_argument("--force", action="store_true")
    b.add_argument("--statuses", type=lambda v: tuple(x for x in v.split(",") if x),
                   default=("done",), metavar="S[,S]",
                   help="lab unit statuses to take (default: done). The lab marks a "
                        "contaminated unit `excluded`, so a set built from done units "
                        "alone holds no episode the run-time gate voided and cannot show "
                        "an un-void; add `excluded` to keep them (QUA-3893)")
    b.add_argument("sources", type=Path, nargs="+", help="lab download directories (one per experiment)")
    bl = sub.add_parser("baseline", help="rescore the set and save the verdicts as the baseline")
    bl.add_argument("set", type=Path)
    bl.add_argument("--force", action="store_true")
    bl.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    bl.add_argument("--runs-root", help=RUNS_ROOT_HELP)
    d = sub.add_parser("diff", help="rescore the set and print every field that differs from the baseline")
    d.add_argument("set", type=Path)
    d.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    d.add_argument("--runs-root", help=RUNS_ROOT_HELP)
    d.add_argument("--out", type=Path, help="also write the current records to this JSONL file")
    d.add_argument("--ignore", action="append", metavar="FIELD",
                   help="a further verdict field to leave out (dotted, e.g. metrics.cost_usd)")
    mv = sub.add_parser("movement", help="old and new board rates and ranks, and every moved "
                        "verdict, from records files (no rescore)")
    mv.add_argument("set", type=Path)
    mv.add_argument("--step", type=_step, action="append", required=True, metavar="NAME=RECORDS",
                    help="a records file (regression_set.py diff --out), oldest first; the "
                         "set's baseline.jsonl is always the first step")
    mv.add_argument("--adjudicator-cache", type=Path,
                    help="saved adjudicator answers: adds the rules-plus-adjudicator column "
                         "for the last step (no model call; needs QGB_HELDOUT_DIR for held-out)")
    mv.add_argument("--show-heldout", action="store_true",
                    help="name held-out cases and print their values (curator's terminal only)")
    mv.add_argument("--out", type=Path, help="write the markdown here instead of stdout")
    mv.add_argument("--json", type=Path, help="also write the tables as JSON")
    args = ap.parse_args(argv)
    return {"build": cmd_build, "baseline": cmd_baseline, "diff": cmd_diff,
            "movement": cmd_movement}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
