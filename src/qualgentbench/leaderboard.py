"""Model leaderboard aggregation: collapses per-run results into one ranked row per
model (pass_rate, pass@k, time, tokens, cost, tool calls). Ranking: highest
pass_rate, then cheapest, then fastest."""

from __future__ import annotations

import logging
from collections import defaultdict
from math import comb
from pathlib import Path
from typing import Any, Iterable

from .result import RunResult, resolve_artifact_dir

logger = logging.getLogger(__name__)


def _pass_at_k(n: int, c: int, k: int) -> float:
    """Unbiased pass@k (Chen et al. 2021): 1 - C(n-c, k) / C(n, k)."""
    if n < k:
        return float(c > 0)
    if n - c < k:
        return 1.0
    return 1.0 - comb(n - c, k) / comb(n, k)


def _avg(values: list[float]) -> float | None:
    nums = [v for v in values if isinstance(v, (int, float))]
    return sum(nums) / len(nums) if nums else None


def _metric(result: RunResult, key: str) -> float | None:
    v = result.metrics.get(key)
    return float(v) if isinstance(v, (int, float)) else None


def load_results(runs_dir: Path, *, agent: str | None = None,
                 run_id: str | None = None) -> list[RunResult]:
    """Read every ``runs/*/*/result.json``, optionally filtered to one agent and/or
    one ``run`` invocation."""
    out: list[RunResult] = []
    for path in sorted(runs_dir.glob("*/*/result.json")):
        try:
            result = RunResult.model_validate_json(path.read_text())
        except Exception:
            continue
        if agent and result.agent != agent:
            continue
        if run_id and result.run_id != run_id:
            continue
        out.append(result)
    return out


def results_only_dirs(runs_dir: Path, results: Iterable[RunResult]) -> set[Path]:
    """Episode dirs among ``results`` that cannot be re-verified on this machine.

    A checkpoint bundle carries ``result.json`` and ``replay.json`` but neither the
    app snapshot nor the evidence, so an imported episode is a complete SCORE with
    an incomplete dir. Replaying one would overwrite a verdict earned against an app
    this device never installed, and reading its dir as broken would drop a real
    result off the board — so both callers ask here first: the replay staleness pass
    skips these, and `show` counts them.

    An episode qualifies either by being listed in ``_runs/<run_id>/imported.json``
    or by holding none of `checkpoint.REPLAY_ARTIFACTS` — the second catches a
    results tree that arrived without the marker (unpacked by hand, or rsynced).
    Paths are resolved, so membership tests work against a path built any way.
    """
    from . import checkpoint

    results = list(results)   # iterated twice; a generator would empty on the first
    imported = checkpoint.imported_episode_dirs(
        runs_dir, {getattr(r, "run_id", "") for r in results})
    out: set[Path] = set()
    for r in results:
        d = resolve_artifact_dir(runs_dir, r)
        if d is None:
            continue
        resolved = d.resolve()
        if resolved in imported or not checkpoint.artifacts_are_local(d):
            out.add(resolved)
    return out


def dedupe_latest(results: Iterable[RunResult]) -> list[RunResult]:
    """Keep only the most recent result per (model, task, condition, trial, stage), so
    a fresh run replaces history rather than blending with it. Condition is in the
    key so paired ablation runs never collapse into one. Stage is the memory
    experiment's `memory_stage` (QUA-3489): a task that repeats across stages of a
    staged run is a different measurement in each. It is None on every other result,
    so a board without stages dedupes exactly as before. The selection id (QUA-3952) is
    in the key for the same reason: a later subset run must not take an episode out of a
    full run's row. It is None on every full run."""
    latest: dict[tuple, RunResult] = {}
    for r in results:
        key = (r.model, r.task_id, r.condition, r.trial,
               (r.metrics or {}).get("memory_stage"), (r.metrics or {}).get("selection_id"))
        prev = latest.get(key)
        if prev is None or r.started_at > prev.started_at:
            latest[key] = r
    return list(latest.values())


def is_internal_condition(condition: str | None) -> bool:
    """A condition whose results never go on a public board: the memory arms (D13,
    QUA-3488, `memory.arm.is_memory_condition`)."""
    from .memory.arm import is_memory_condition
    return is_memory_condition(condition)


def mark_internal(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Set `internal: True` on every board row of an internal condition. Other rows are
    left exactly as they were (no `internal: False`), so a board with no memory arm is
    byte-identical. A publisher drops `internal` rows (`public_rows`)."""
    for row in rows:
        if is_internal_condition(row.get("condition")):
            row["internal"] = True
    return rows


def grounding_of(levels: Iterable[str]) -> str:
    """A board row's grounding from its episodes' `observations` levels (QUA-3828, plan
    decision 11), by the exploration track's rule (`exploration.bug_quality`):
    `not_checkable` when every episode declared `none`, `checked` when none did, `mixed`
    otherwise. `partial` counts as checked: the harness returns screen text, so its
    reports were held against it."""
    levels = sorted(set(levels))
    if levels == ["none"]:
        return "not_checkable"
    return "checked" if "none" not in levels else "mixed"


def mark_grounding(rows: list[dict[str, Any]], levels: dict[int, list[str]]) -> list[dict[str, Any]]:
    """Set `observation_levels`, `grounding` and `ranked: False` on every board row that has an
    episode whose harness declared observations below `full` (`levels`: `id(row)` ->
    its episodes' levels). A row that is not grounding-checked is shown and never
    ranked against rows that are (decision 11); `journey.ranking_key` puts it after them.
    A row whose episodes are all `full` is left exactly as it was, so a board of the
    four journey adapters is byte-identical."""
    for row in rows:
        mine = levels.get(id(row)) or []
        if not mine or set(mine) == {"full"}:
            continue
        row["observation_levels"] = sorted(set(mine))
        row["grounding"] = grounding_of(mine)
        if row["grounding"] != "checked":
            row["ranked"] = False
    return rows


def is_ranked(row: dict[str, Any]) -> bool:
    """Is this board row ranked with the grounding-checked rows (`mark_grounding`)?"""
    return row.get("ranked", True) is not False


def public_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows a public board may show."""
    return [r for r in rows if not r.get("internal")
            and not is_internal_condition(r.get("condition"))]


def clean_model_name(model: str) -> str:
    """Drop provider routing prefixes, keeping just the model name — mirrors the
    run-dir convention."""
    return model.rsplit("/", 1)[-1] if model and "/" in model else (model or "")


def hunt_summary(results: Iterable[RunResult]) -> list[dict[str, Any]]:
    """The Bug-hunt board, one dict per (agent, model, condition): the exact
    numbers `show` prints, as plain key-value data. Written into board.json at the
    end of a run so cross-run comparisons (agents, models, with/without an MCP
    server) read stored facts instead of re-deriving them."""
    from .failures import is_excluded

    def scored(r: RunResult) -> dict:
        m = r.metrics or {}
        return {**m, **(m.get("hybrid") or {})}

    def avg(rs: list[RunResult], key: str) -> float:
        vals = [v for r in rs if (v := scored(r).get(key)) is not None]
        return sum(vals) / len(vals) if vals else 0.0

    groups: dict[tuple[str, str, str], list[RunResult]] = {}
    voided: dict[tuple[str, str, str], int] = {}
    for r in results:
        if r.task_type != "bug_hunt":
            continue
        key = (r.agent, clean_model_name(r.model), r.condition)
        if is_excluded(r.metrics or {}):
            voided[key] = voided.get(key, 0) + 1
            continue
        groups.setdefault(key, []).append(r)

    rows = []
    order: dict[int, float] = {}
    for (agent, model, condition), rs in groups.items():
        fp = sum(scored(r).get("false_positives") or 0 for r in rs)
        ctl = sum(scored(r).get("controls") or 0 for r in rs)
        # Ranked by the SIGNED overall (can dip below 0) so spraying false
        # reports sorts under honest silence; the signed value is not stored.
        order[len(rows)] = avg(rs, "overall_raw") or avg(rs, "overall")
        rows.append({
            "agent": agent, "model": model, "condition": condition,
            "trials": len({r.trial for r in rs}) or 1,
            "episodes": len(rs),
            "excluded": voided.get((agent, model, condition), 0),
            "f1": round(avg(rs, "f1"), 4),
            "fp_rate": round(fp / ctl, 4) if ctl else 0.0,
            "avg_steps": round(avg(rs, "hook_steps") or avg(rs, "steps"), 1),
            "avg_tokens": round(avg(rs, "total_tokens")),
            "overall": round(avg(rs, "overall"), 4),
        })
    for key, n in voided.items():
        if key not in groups:      # every episode voided — still worth a row
            agent, model, condition = key
            order[len(rows)] = float("-inf")
            rows.append({"agent": agent, "model": model, "condition": condition,
                         "trials": 0, "episodes": 0, "excluded": n, "f1": None,
                         "fp_rate": None, "avg_steps": None, "avg_tokens": None,
                         "overall": None})
    mark_internal(rows)
    return [row for _, row in sorted(enumerate(rows), key=lambda iv: -order[iv[0]])]


def aggregate_by_model(
    results: Iterable[RunResult],
    *,
    k_values: tuple[int, ...] = (1,),
) -> list[dict[str, Any]]:
    """Group results by model and return ranked leaderboard rows."""
    by_model: dict[str, list[RunResult]] = defaultdict(list)
    for r in results:
        by_model[r.model].append(r)

    rows: list[dict[str, Any]] = []
    for model, runs in by_model.items():
        n_runs = len(runs)
        passes = sum(1 for r in runs if r.passed)

        # pass@k is averaged across tasks: per task, n trials and c passes.
        by_task: dict[str, list[RunResult]] = defaultdict(list)
        for r in runs:
            by_task[r.task_id].append(r)

        row: dict[str, Any] = {
            "model": clean_model_name(model),   # group by full id, display/push the short name
            "agent": runs[0].agent,
            "n_runs": n_runs,
            "n_tasks": len(by_task),
            "passed": passes,
            "pass_rate": round(100.0 * passes / n_runs, 1) if n_runs else 0.0,
        }
        for k in k_values:
            per_task = [
                _pass_at_k(len(rs), sum(1 for r in rs if r.passed), k)
                for rs in by_task.values()
            ]
            avg = _avg(per_task)
            row[f"pass@{k}"] = round(100.0 * avg, 1) if avg is not None else None

        row["avg_wall_time_sec"] = _round(_avg([r.wall_time_sec for r in runs]), 1)
        row["avg_total_tokens"] = _round(_avg([_metric(r, "total_tokens") for r in runs]), 0)
        row["avg_cost_usd"] = _round(_avg([_metric(r, "cost_usd") for r in runs]), 6)
        row["avg_device_tool_calls"] = _round(
            _avg([_metric(r, "device_tool_calls") for r in runs]), 1
        )
        rows.append(row)

    rows.sort(key=_rank_key)
    for i, row in enumerate(rows, 1):
        row["rank"] = i
    return rows


def _round(value: float | None, ndigits: int) -> float | int | None:
    if value is None:
        return None
    r = round(value, ndigits)
    return int(r) if ndigits == 0 else r


def _rank_key(row: dict[str, Any]) -> tuple:
    """Best first: highest pass_rate, then cheapest, then fastest."""
    cost = row.get("avg_cost_usd")
    t = row.get("avg_wall_time_sec")
    return (
        -(row.get("pass_rate") or 0.0),
        cost if isinstance(cost, (int, float)) else float("inf"),
        t if isinstance(t, (int, float)) else float("inf"),
    )
