"""Run a benchmark's episodes over N devices.

One lane per device, all pulling from one longest-first queue. Each lane stages an
app on its device, runs every unit it can for that app, then moves on. A device
failure retires the lane and requeues its unit; a provider rate limit holds every
lane and requeues the unit as a fresh episode. Nothing here scores anything.

A lane also asks the credit guard, between units, whether the run should stop at all
(see credit.py). That check is deliberately between units and never inside one: an
episode already in flight is finished and scored, and only then does the lane find the
queue frozen and return.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from . import bugs as bugmod, checkpoint as _checkpoint, credit, journey
from .episode_runner import EpisodeOptions, _step_budget, prepare_app, run_episode
from .failures import RATE_LIMITED, is_excluded
from .progress import LaneBoard, describe, summarize_result
from .result import RunResult, relative_artifact_dir, resolve_artifact_dir
from .scheduler import (
    APP_SWITCH_SEC,
    Estimator,
    RateLimitBackoff,
    ScheduleLog,
    Unit,
    WorkQueue,
    plan_summary,
    simulate,
)
from .schemas import Condition

logger = logging.getLogger(__name__)

# Consecutive device-level failures (install, device gone) before a lane retires.
MAX_LANE_FAILURES = 2
MAX_UNIT_ATTEMPTS = 4
PARKED_POLL_SEC = 5.0

# (result, progress_cb) -> (status_text, extra_lines). Runs in a worker thread.
VerifyFn = Callable[[RunResult, Callable[[str], None]], tuple[str, list[str]]]


@dataclass
class Hooks:
    """Seams for tests: the real engine by default, fakes in test_lanes."""
    run_episode: Callable[..., Awaitable[RunResult]] = run_episode
    prepare_app: Callable[..., Awaitable[str]] = prepare_app
    verify: VerifyFn | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


@dataclass
class RunPlan:
    units: list[Unit]
    apks: dict[str, Path]
    suites: dict[str, dict[str, Any]]
    summary: dict[str, Any]


def build_plan(apps: list[dict[str, Any]], *, mode: str, trials: int, lanes: int,
               estimator: Estimator, resolve_apk: Callable[[dict, dict], Path],
               on_skip: Callable[[dict], None] | None = None,
               require_apk: bool = True,
               cases: set[str] | None = None) -> RunPlan:
    """Every (app, kind, trial) the run will execute, with a duration estimate each.
    `require_apk=False` plans apps whose APK is not on disk yet (preflight's ETA).

    `cases` narrows journey units to those test-case ids (`--case`); None — the
    default — plans every case, which is what every caller that does not filter gets.
    It selects CASES, not episodes: both versions of a selected case are planned, so
    the seeded arm and its `active_bugs` always arrive with the clean one. Validation
    lives at the CLI (`parse_cases`), where an unknown id can name the valid ones."""
    units: list[Unit] = []
    apks: dict[str, Path] = {}
    suites: dict[str, dict[str, Any]] = {}
    for suite in apps:
        app = suite["app"]
        app_id = str(app["id"])
        apk = resolve_apk(app, suite)
        if require_apk and not apk.exists():
            if on_skip:
                on_skip(app)
            continue
        apks[app_id], suites[app_id] = apk, suite
        name = str(app.get("name") or app_id)
        # An app whose exploration seeds no hunt defect (a journey-only app's stub
        # block, kept because the staging code reads `exploration`) has nothing for a
        # hunt episode to find, and no hunt truth: it is never planned in hunt mode
        # (QUA-3464), so a `--tier` board does not grow controls-only apps.
        if mode in ("all", "hunt") and bugmod.has_hunt_area(suite):
            hunt = bugmod.exploration_task(suite)
            budget = _step_budget(hunt)
            for trial in range(1, trials + 1):
                est, src = estimator.estimate(hunt.id, "bug_hunt", budget)
                units.append(Unit(app_id, name, hunt.id, "bug_hunt", "hunt", trial, est, src))
        if mode in ("all", "journey"):
            for jt in journey.journey_tasks(suite):
                if cases is not None and str((jt.bug_spec or {}).get("case_id", "")) not in cases:
                    continue
                budget = _step_budget(jt)
                for trial in range(1, trials + 1):
                    est, src = estimator.estimate(jt.id, journey.TASK_TYPE, budget)
                    units.append(Unit(app_id, name, jt.id, journey.TASK_TYPE, jt.id, trial, est, src))
        if mode == "create":
            # CreateBench v2 (QUA-2856): one unit per case BRIEF and trial, staged on
            # the case's clean journey build. `cases` selects briefs by case id.
            from .create import runner as create_runner
            for ct in create_runner.create_tasks(suite):
                if cases is not None and str((ct.bug_spec or {}).get("case_id", "")) not in cases:
                    continue
                budget = _step_budget(ct)
                for trial in range(1, trials + 1):
                    est, src = estimator.estimate(ct.id, create_runner.TASK_TYPE, budget)
                    units.append(Unit(app_id, name, ct.id, create_runner.TASK_TYPE, ct.id,
                                      trial, est, src))
        if mode in ("all", "guided"):
            # Only tasks whose defect the installed (hunt) build carries — a
            # journey-only defect's guided task would score a fault that is not there.
            for gt in bugmod.guided_tasks(suite):
                kind = f"{str((gt.bug_spec or {}).get('type', 'bug'))}_task"
                budget = _step_budget(gt)
                for trial in range(1, trials + 1):
                    est, src = estimator.estimate(gt.id, kind, budget)
                    units.append(Unit(app_id, name, gt.id, kind, gt.id, trial, est, src))
    return RunPlan(units, apks, suites, plan_summary(units, lanes))


def restore_plan(units: list[Unit], apps: list[dict[str, Any]], *, lanes: int,
                 resolve_apk: Callable[[dict, dict], Path],
                 on_skip: Callable[[dict], None] | None = None) -> RunPlan:
    """The plan for a resume: `units` is replayed from the run's plan.json instead of
    being enumerated from the specs, so a spec edited between segments cannot quietly
    add or drop episodes. Everything else — APK resolution, the missing-APK skip, the
    ETA — is what `build_plan` does, because the lanes cannot tell the difference.
    """
    by_id = {str(s["app"]["id"]): s for s in apps}
    apks: dict[str, Path] = {}
    suites: dict[str, dict[str, Any]] = {}
    unavailable: set[str] = set()
    kept: list[Unit] = []
    for unit in units:
        suite = by_id.get(unit.app_id)
        if suite is None or unit.app_id in unavailable:
            continue
        if unit.app_id not in apks:
            apk = resolve_apk(suite["app"], suite)
            if not apk.exists():
                unavailable.add(unit.app_id)
                if on_skip:
                    on_skip(suite["app"])
                continue
            apks[unit.app_id], suites[unit.app_id] = apk, suite
        unit.app_name = unit.app_name or str(suite["app"].get("name") or unit.app_id)
        kept.append(unit)
    return RunPlan(kept, apks, suites, plan_summary(kept, lanes))


@dataclass
class LaneRun:
    agent: str
    model: str
    mcp_server: str
    runs_dir: Path
    trials: int
    run_id: str
    devices: list[str]
    session: Any
    console: Any
    source_dir: Path | None = None
    # The MCP server's identity as `run` read it before the plan (QUA-2806); every
    # episode re-reads it and refuses to start on a different server.
    mcp_identity: dict | None = None
    plain: bool | None = None
    hooks: Hooks = field(default_factory=Hooks)
    backoff: RateLimitBackoff | None = None
    log: ScheduleLog | None = None
    # Consulted between units; None (every adapter but claude-code on subscription
    # auth) means the run has no budget to run out of.
    guard: "credit.CreditGuard | None" = None
    # Which sitting of this run id these lanes are: 0 for the original, N for the
    # Nth resume. Recorded on every episode so a blended board stays auditable.
    segment: int = 0
    # Results land here as they finish, so a Ctrl-C still leaves the caller with
    # everything that completed.
    results: list[RunResult] = field(default_factory=list)
    # `run --mode create` (QUA-2856): the run's `create.runner.CreationSurface`, handed
    # to every creation unit's episode. None for every other mode.
    creation: Any = None
    # Cross-run memory (QUA-3488): the run's `memory.arm.MemoryArm`, handed to every
    # episode. None = no memory (today's episodes, byte for byte).
    memory: Any = None
    # Drift flag ids (QUA-3490) switched on in every journey episode of an app that
    # declares them (`run --drift`, the memory sequence runner's stage drift, QUA-3492).
    # Empty = no drift: journey specs byte-identical to before.
    drift: tuple[str, ...] = ()
    # `run --system-addendum-file`: system-prompt text handed to every episode
    # (`EpisodeOptions.system_addendum`). None = no addendum.
    system_addendum: str | None = None
    # The subset of the corpus this run covers (QUA-3952, `selection`), stamped on every
    # result. None = the whole corpus.
    selection_id: str | None = None


async def run_lanes(plan: RunPlan, cfg: LaneRun) -> list[RunResult]:
    """Drive every unit in `plan` to completion over `cfg.devices`. Returns the
    results in completion order; rate-limited attempts are included (excluded on
    the board, replaced by their retry through dedupe_latest)."""
    queue = WorkQueue(plan.units)
    n = len(cfg.devices)
    backoff = cfg.backoff or RateLimitBackoff(lanes=n)
    log = cfg.log or ScheduleLog(cfg.runs_dir / "_runs" / cfg.run_id / "schedule.jsonl")
    results = cfg.results
    inflight: dict[int, tuple[Unit, float]] = {}
    retired: set[int] = set()

    def remaining_sec() -> float:
        active = max(1, n - backoff.parked - len(retired))
        now = time.monotonic()
        longest_inflight = max((max(0.0, u.est_sec - (now - t0))
                                for u, t0 in inflight.values()), default=0.0)
        return max(longest_inflight,
                   simulate(queue.pending(), active, switch_sec=APP_SWITCH_SEC))

    log.write("run_start", run_id=cfg.run_id, agent=cfg.agent, model=cfg.model,
              devices=cfg.devices, episodes=len(plan.units), eta_sec=plan.summary["eta_sec"])
    async with LaneBoard(cfg.console, cfg.devices, len(plan.units), trials=cfg.trials,
                         remaining_sec=remaining_sec, plain=cfg.plain) as board:
        shared = _Shared(plan, cfg, queue, backoff, board, log, results, inflight, retired)
        tasks = [asyncio.create_task(_lane(i, dev, shared), name=f"lane-{i + 1}")
                 for i, dev in enumerate(cfg.devices)]
        try:
            await asyncio.gather(*tasks)
        except (asyncio.CancelledError, KeyboardInterrupt):
            for t in tasks:
                t.cancel()
            raise
    log.write("run_end", run_id=cfg.run_id, completed=len(results),
              excluded=sum(1 for r in results if is_excluded(r.metrics)))
    return results


@dataclass
class _Shared:
    plan: RunPlan
    cfg: LaneRun
    queue: WorkQueue
    backoff: RateLimitBackoff
    board: LaneBoard
    log: ScheduleLog
    results: list[RunResult]
    inflight: dict[int, tuple[Unit, float]]
    retired: set[int]


def suite_drift(suite: dict[str, Any], drift: Iterable[str] = ()) -> list[str]:
    """The ids of `drift` this app's case document declares, in the given order: a
    multi-app run passes one drift list and each app takes its own flags."""
    if not drift:
        return []
    declared = journey.load_drift(journey.load_cases(str(suite["app"]["id"])))
    return [d for d in drift if d in declared]


def _build_task(suite: dict[str, Any], unit: Unit, bundle_id: str, apk_sha256: str | None,
                drift: Iterable[str] = ()):
    if unit.kind == "bug_hunt":
        task = bugmod.exploration_task(suite)
    elif unit.kind == journey.TASK_TYPE:
        task = next(jt for jt in journey.journey_tasks(suite, drift=suite_drift(suite, drift))
                    if jt.id == unit.task_id)
    elif unit.kind == _create_kind():
        from .create import runner as create_runner
        task = next(ct for ct in create_runner.create_tasks(suite) if ct.id == unit.task_id)
    else:
        task = next(gt for gt in bugmod.suite_tasks(suite) if gt.id == unit.task_id)
    task.bundle_id = bundle_id
    if apk_sha256 and isinstance(task.bug_spec, dict):
        task.bug_spec["apk_sha256"] = apk_sha256
    return task


def _create_kind() -> str:
    from .create.runner import TASK_TYPE
    return TASK_TYPE


def _verdict_fn(kind: str):
    if kind == "bug_hunt":
        return bugmod.exploration_verdict
    if kind == journey.TASK_TYPE:
        return journey.journey_verdict
    if kind == _create_kind():
        from .create.runner import create_verdict
        return create_verdict
    return bugmod.guided_verdict


# The adb CLIENT's wording when the SERVER is gone. Inside Docker the client
# cannot restart the host's daemon, so this is never fixable lane-side: it is a
# machine-wide outage, held out globally (see RateLimitBackoff.note_adb_outage)
# while the launcher's keepalive restarts the daemon.
_ADB_SERVER_DOWN_MARKERS = ("cannot connect to daemon", "failed to connect to '")


def _adb_server_down(error_text: str) -> bool:
    text = error_text.lower()
    return any(m in text for m in _ADB_SERVER_DOWN_MARKERS)


def _hold_for_adb_outage(unit: Unit, i: int, device: str, s: _Shared) -> None:
    """Global hold + free requeue: the unit and the lane are both blameless."""
    event = s.backoff.note_adb_outage()
    s.queue.requeue(unit, count_attempt=False)
    s.board.note(f"[yellow]ADB SERVER UNREACHABLE[/] — all lanes hold "
                 f"{event['hold_sec']}s, requeued {describe(unit, s.cfg.trials)}")
    s.log.write("adb_outage", lane=i + 1, device=device, **event, **unit.as_dict())


def _requeue_or_drop(unit: Unit, reason: str, s: _Shared) -> None:
    if unit.attempt < MAX_UNIT_ATTEMPTS:
        s.queue.requeue(unit)
        s.board.note(f"requeued {describe(unit, s.cfg.trials)} — {reason} "
                     f"(attempt {unit.attempt}/{MAX_UNIT_ATTEMPTS})")
        s.log.write("requeue", reason=reason, **unit.as_dict())
    else:
        s.board.note(f"[red]dropped[/] {describe(unit, s.cfg.trials)} after "
                     f"{unit.attempt} attempts — {reason}")
        s.log.write("drop", reason=reason, **unit.as_dict())


def _stop_requested(i: int, device: str, s: _Shared) -> bool:
    """Has the run run out of provider budget? Asked once per unit, by every lane.

    The first lane to see a decision freezes the queue and says so; the rest find the
    same (sticky) decision and return without repeating it. Nothing is cancelled and
    nothing is deleted — what is still pending is owed, and the caller writes
    `stop.json` and exits 75 so a resume can finish it.
    """
    guard = s.cfg.guard
    if guard is None:
        return False
    stop = guard.check()
    if stop is None:
        return False
    if not s.queue.frozen:
        s.queue.freeze()
        s.board.note(f"[yellow]STOPPING[/] — {stop.message}. Letting in-flight episodes "
                     f"finish; {len(s.queue.pending())} unit(s) left for a resume.")
        s.log.write("credit_stop", lane=i + 1, device=device,
                    remaining=len(s.queue.pending()), **stop.as_dict())
    return True


def _discard_if_rejected(result: RunResult, i: int, device: str, s: _Shared) -> None:
    """Quarantine an episode the provider cut off mid-flight.

    The `rate_limited` sentinel is the adapter saying it watched a request be rejected
    and killed the agent for it — so this dir holds a partial episode, not a
    measurement, and an interrupted run must never be scored. It goes to
    `_discarded/<run_id>/` through the same path a resume sweeps orphans with: moved,
    never deleted, because the transcript in it is the record of why the run stopped.

    Only the sentinel triggers this. A rate limit merely recognised in the transcript
    (`failures.classify`) keeps today's behaviour — the CLI's own retries ran out, the
    episode ended on its own terms, and its dir is left where it is.
    """
    episode = resolve_artifact_dir(s.cfg.runs_dir, result)
    if episode is None or not (episode / credit.RATE_LIMITED_SENTINEL).exists():
        return
    moved = _checkpoint.discard_orphans(s.cfg.runs_dir, s.cfg.run_id, [episode])
    if not moved:
        return
    # Follow the evidence: the result stays in the run (excluded, as every
    # rate-limited attempt is) but now points at where its dir actually lives.
    result.artifact_dir = relative_artifact_dir(s.cfg.runs_dir, moved[0].path)
    s.log.write("discarded", lane=i + 1, device=device, reason="rate limit rejected",
                source=moved[0].source, path=result.artifact_dir)


async def _lane(i: int, device: str, s: _Shared) -> None:
    cfg, hooks, n = s.cfg, s.cfg.hooks, len(s.cfg.devices)
    staged: str | None = None
    bundle_id = ""
    apk_sha256: str | None = None
    failures = 0

    while True:
        # Before the backoff wait, not after: a stop decision usually arrives with a
        # rate-limit hold already armed, and sleeping it out first would delay the
        # exit by up to the cap for no gain — the run is stopping either way.
        if _stop_requested(i, device, s):
            return
        if s.backoff.hold_remaining() > 0:
            await s.backoff.wait()
        if not s.backoff.lane_active(i):
            if not len(s.queue):
                return
            s.board.parked(i, True)
            await hooks.sleep(PARKED_POLL_SEC)
            continue
        s.board.parked(i, False)

        unit = s.queue.take(staged)
        if unit is None:
            return

        # ── stage the app once per switch ────────────────────────────────
        if unit.app_id != staged:
            s.board.staging(i, unit.app_id)
            s.log.write("stage", lane=i + 1, device=device, app=unit.app_id)
            try:
                hunt = bugmod.exploration_task(s.plan.suites[unit.app_id])
                await cfg.session.force_release(device)
                bundle_id = await hooks.prepare_app(
                    cfg.session, device, s.plan.apks[unit.app_id], hunt)
                apk_sha256 = (hunt.bug_spec or {}).get("apk_sha256")
                staged, failures = unit.app_id, 0
            except (RuntimeError, OSError) as exc:
                staged = None
                if _adb_server_down(str(exc)):
                    _hold_for_adb_outage(unit, i, device, s)
                    continue
                failures += 1
                s.log.write("stage_failed", lane=i + 1, device=device, app=unit.app_id,
                            error=str(exc))
                s.board.note(f"{s.board.lanes[i].tag} · install {unit.app_id} failed — {exc}")
                _requeue_or_drop(unit, f"install failed on {device}", s)
                if failures >= MAX_LANE_FAILURES:
                    _retire(i, f"{failures} consecutive device failures", s)
                    return
                continue
            s.backoff.note_adb_ok()

        # ── one episode ──────────────────────────────────────────────────
        task = _build_task(s.plan.suites[unit.app_id], unit, bundle_id, apk_sha256,
                           drift=cfg.drift)
        budget = _step_budget(task)
        opts = EpisodeOptions(
            agent=cfg.agent, model=cfg.model, condition=Condition.no_routines,
            trial=unit.trial, mcp_server=cfg.mcp_server, runs_dir=cfg.runs_dir,
            verdict_fn=_verdict_fn(unit.kind),
            task_type=unit.kind, device_serial=device,
            tooling=("mcp" if cfg.mcp_server else "raw"), source_dir=cfg.source_dir,
            apk_path=s.plan.apks[unit.app_id], force_model=cfg.model,
            on_run_dir=lambda d, lane=i: s.board.set_run_dir(lane, d),
            run_id=cfg.run_id, lane=i + 1, lanes=n, attempt=unit.attempt,
            app_id=unit.app_id, segment=cfg.segment,
            mcp_server_identity=cfg.mcp_identity,
            # A creation unit gets the run's creation surface (QUA-2856).
            creation=(cfg.creation if unit.kind == _create_kind() else None),
            memory=cfg.memory,
            system_addendum=cfg.system_addendum,
            selection_id=cfg.selection_id,
        )
        s.board.start(i, unit, budget)
        s.inflight[i] = (unit, time.monotonic())
        s.log.write("start", lane=i + 1, device=device, **unit.as_dict())
        try:
            result = await hooks.run_episode(task, opts)
        except RuntimeError as exc:
            s.inflight.pop(i, None)
            staged = None          # device state is unknown now; re-stage next time
            if _adb_server_down(str(exc)):
                s.board.finish(i, unit, "[yellow]ADB SERVER UNREACHABLE[/]", ok=False)
                _hold_for_adb_outage(unit, i, device, s)
                continue
            failures += 1
            s.board.finish(i, unit, f"[red]ERROR[/] {exc}", ok=False)
            s.log.write("error", lane=i + 1, device=device, error=str(exc), **unit.as_dict())
            _requeue_or_drop(unit, str(exc)[:80], s)
            if failures >= MAX_LANE_FAILURES:
                _retire(i, f"{failures} consecutive failures ({str(exc)[:60]})", s)
                return
            continue
        s.inflight.pop(i, None)
        failures = 0

        if result.metrics.get("failure_class") == RATE_LIMITED:
            event = s.backoff.note_rate_limit(result.metrics.get("retry_after_s"))
            _discard_if_rejected(result, i, device, s)
            s.results.append(result)
            note = f"[yellow]RATE LIMITED[/] — all lanes hold {event['hold_sec']}s"
            if event["parked_now"]:
                note += f", parking a lane ({event['parked_lanes']} parked)"
            s.board.finish(i, unit, note, ok=False)
            s.log.write("rate_limited", lane=i + 1, device=device, **event, **unit.as_dict())
            _requeue_or_drop(unit, "rate limited", s)
            continue

        if (unpark := s.backoff.note_clean()) is not None:
            s.board.note(f"rate limits cleared — lane unparked ({unpark['parked_lanes']} parked)")
            s.log.write("unparked", **unpark)

        status, extra = "", []
        if unit.kind == "bug_hunt" and hooks.verify is not None:
            status, extra = await asyncio.to_thread(
                hooks.verify, result, lambda text, lane=i: s.board.verifying(lane, text))
        # wall_time_sec is the agent alone; the lane also paid for staging and the
        # replay verification (often longer than the agent). The estimator learns
        # from this number, so it covers what the next run will actually wait for.
        lane_wall = time.monotonic() - s.board.lanes[i].started
        result.provenance["lane_wall_sec"] = round(lane_wall)
        _persist_provenance(result, cfg.runs_dir)
        s.results.append(result)
        summary = summarize_result(unit.kind, result.metrics)
        if status:
            summary += f" · {status}"
        s.board.finish(i, unit, summary, extra_lines=extra)
        s.log.write("finish", lane=i + 1, device=device, wall_sec=round(result.wall_time_sec),
                    lane_wall_sec=round(lane_wall), excluded=is_excluded(result.metrics),
                    **unit.as_dict())


def _persist_provenance(result: RunResult, runs_dir: Path) -> None:
    run_dir = resolve_artifact_dir(runs_dir, result)
    if run_dir is None:
        return
    path = run_dir / "result.json"
    try:
        on_disk = json.loads(path.read_text())
        on_disk["provenance"] = result.provenance
        path.write_text(json.dumps(on_disk, indent=2))
    except (OSError, ValueError):
        logger.debug("provenance not persisted for %s", path, exc_info=True)


def _retire(i: int, why: str, s: _Shared) -> None:
    s.retired.add(i)
    s.board.retired(i, why)
    s.log.write("lane_retired", lane=i + 1, device=s.cfg.devices[i], reason=why)
    if len(s.retired) == len(s.cfg.devices):
        s.board.note("[red]every lane retired — stopping with what completed[/]")
