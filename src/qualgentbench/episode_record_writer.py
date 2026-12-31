"""Write one journey episode's record folder (QUA-3825; docs/episode-record.md).

The bench half (`episode.json`, `device_facts.json`) is built here from the episode's
`bug_spec`, the dict the episode runner fills while it stages, runs and reads back the
device. The adapter half comes from the adapter's translator
(`adapters.translate`) and its manifest (`capabilities.json`). The folder is then
checked with `episode_record.validate_record`.

Two callers, one builder: `episode_runner.run_episode` after the agent exits and before
the verdict, and `record_saved_episode` for an episode already on disk (its spec rebuilt
the way `rescore.rescore` rebuilds it), which is how the regression set is translated.
The gates in `episode.json` are the adapter-side gates' results (QUA-3827, `gates.py`):
`spec["gates"]` when the caller ran them (the episode runner, `rescore.saved_spec`),
else run here at the adapter manifest's levels and stored back into `spec`.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .adapters.translate import CONTRACT_VERSION, translator_for
from .gates import record_gates

logger = logging.getLogger(__name__)

#: The record folder inside an episode directory. Its own folder, because the episode
#: directory already holds the bench's start-of-episode marker as `episode.json`.
RECORD_DIR = "record"

_ORACLE_RESULTS = ("holds", "violated", "inconclusive")
_CRASH_KINDS = ("java", "native", "anr")
_CRASH_CLASSES = ("app", "app-native", "foreign")


def episode_doc(spec: dict, *, episode_id: str, condition: str, package: str,
                brief_version: int, corpus_version: str, time_limit_s: float | None,
                agent_launched: bool) -> dict:
    """`episode.json`: what the bench asked for and how the run stopped."""
    build = "seeded" if str(spec.get("version") or "seeded") == "seeded" else "clean"
    active = spec.get("active_bugs_written")
    if active is None:
        active = spec.get("active_bugs")
    active = [] if build == "clean" else sorted({str(a) for a in (active or []) if a})
    step_cap = spec.get("step_cap") or spec.get("step_budget")
    stop: dict[str, Any] = {
        "exit_code": (int(spec["exit_code"]) if agent_launched
                      and isinstance(spec.get("exit_code"), int) else None),
        "truncated": bool(spec.get("truncated")),
        "timed_out": bool(spec.get("timed_out")),
    }
    if spec.get("call_cap"):
        stop["call_capped"] = bool(spec.get("call_capped"))
    return {
        "contract_version": CONTRACT_VERSION,
        "episode_id": episode_id,
        "track": "journey",
        "condition": condition,
        "app": {"id": str(spec.get("app_id") or ""), "package": package},
        "case_id": str(spec.get("case_id") or ""),
        "build": build,
        "active_defects": active,
        "brief_version": int(brief_version),
        "corpus_version": corpus_version,
        "limits": {"step_cap": int(step_cap) if isinstance(step_cap, int) and step_cap > 0 else None,
                   "time_limit_s": time_limit_s if time_limit_s and time_limit_s > 0 else None},
        "stop": stop,
        "gates": record_gates(spec.get("gates")),
    }


def _oracle(spec: dict, agent_launched: bool) -> dict:
    from .journey import DEVICE_ORACLE_MODES
    mode = (spec.get("oracle") or {}).get("mode")
    if not agent_launched:
        return {"result": "not_read"}
    if mode not in DEVICE_ORACLE_MODES:
        return {"result": "not_applicable"}
    got = spec.get("oracle_result")
    detail = str(spec.get("oracle_detail") or "")
    if got in _ORACLE_RESULTS:
        return {"result": got, "detail": detail}
    # A blocked version is never read (`episode_runner.BLOCKED_ORACLE_SKIP`), and an
    # oracle that produced no answer was not read either.
    return {"result": "not_read", "detail": str(got or detail or "")}


def _crash_rows(rows: object) -> list[dict]:
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or r.get("kind") not in _CRASH_KINDS \
                or r.get("classification") not in _CRASH_CLASSES:
            continue
        msg = r.get("message")
        out.append({
            "process": str(r.get("process") or ""),
            "kind": r["kind"],
            "exception": r.get("exception") if isinstance(r.get("exception"), str) else None,
            "message": msg[:200] if isinstance(msg, str) else None,
            "signature": r.get("signature") if isinstance(r.get("signature"), str) else None,
            "classification": r["classification"],
            "timestamp": r.get("timestamp") if isinstance(r.get("timestamp"), str) else None,
        })
    return out[:40]


def device_facts_doc(spec: dict, *, agent_launched: bool) -> dict:
    """`device_facts.json`: what the bench measured over its own adb. Null when not
    measured, never a default."""
    failed = spec.get("staging_failed")
    doc: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "staging": ({"status": "failed", "detail": str(failed)} if failed
                    else {"status": "ok"}),
        "agent_launched": bool(agent_launched),
        "oracle": _oracle(spec, agent_launched),
        "fired": None, "app_crash_count": None, "ended_in_package": None,
    }
    if agent_launched:
        fired = spec.get("fired")
        if isinstance(fired, list):
            doc["fired"] = sorted({str(f) for f in fired})
        count = spec.get("app_crash_count")
        if isinstance(count, int) and count >= 0:
            doc["app_crash_count"] = count
        rows = _crash_rows(spec.get("app_crashes"))
        if rows:
            doc["app_crashes"] = rows
        ended = spec.get("ended_in_package")
        if isinstance(ended, str):
            doc["ended_in_package"] = ended
            doc["off_app"] = bool(spec.get("off_app")) if ended else None
        adbd = spec.get("adbd_at_end")
        if isinstance(adbd, dict):
            doc["adbd_at_end"] = {k: adbd[k] for k in ("uid", "rooted", "root_primed", "unprimed")
                                  if k in adbd}
    return doc


def build_record(transcript: str, spec: dict, *, model: str, record_format: str | None = None,
                 adapter_name: str | None = None, provider: str | None = None,
                 wall_time_s: float = 0.0, steps: int | None = None,
                 agent_launched: bool = True, episode_id: str = "in-memory",
                 condition: str | None = None, package: str = "",
                 time_limit_s: float | None = None, brief_version: int | None = None,
                 corpus_version: str | None = None):
    """The record of one journey episode, in memory, from its transcript and its
    `bug_spec`: what `journey.journey_verdict` scores (QUA-3826). The same builders as
    `write_record`, with no folder: images are not written, every event is kept.

    The translator is the named adapter's (`adapter_name`), else the one for
    `record_format`, else the one the transcript's own shape calls for
    (`translate.sniff_record_format`). `steps` defaults to the budget hook's count
    (`hook_steps`), the number the scorer has always used for the step count."""
    from . import corpus
    from .adapters import REGISTRY
    from .adapters.translate import HarnessManifest, TRANSLATORS, sniff_record_format
    from .brief import BRIEF_VERSION
    from .episode_record import EpisodeRecord

    manifest = getattr(REGISTRY.get(adapter_name or ""), "manifest", None)
    fmt = (manifest.record_format if manifest is not None
           else record_format or sniff_record_format(transcript))
    if manifest is None:
        manifest = HarnessManifest(name=adapter_name or "unknown", record_format=fmt)
    tooling = str(spec.get("tooling") or "mcp")
    if steps is None and isinstance(spec.get("hook_steps"), int):
        steps = spec["hook_steps"]
    events, report, usage = TRANSLATORS[fmt]().build(
        transcript, tooling=tooling, findings_text=str(spec.get("findings_file") or ""),
        model=model, provider=provider, wall_time_s=wall_time_s, steps=steps,
        launched=agent_launched)
    episode = episode_doc(
        spec, episode_id=episode_id, condition=condition or tooling, package=package,
        brief_version=brief_version if brief_version is not None else BRIEF_VERSION,
        corpus_version=corpus_version or corpus.corpus_version(),
        time_limit_s=time_limit_s, agent_launched=agent_launched)
    return EpisodeRecord(episode, device_facts_doc(spec, agent_launched=agent_launched),
                         report, events, usage, manifest.capabilities(None))


def write_record(folder: Path, *, transcript: str, spec: dict, adapter_name: str,
                 agent_cli_version: str | None, episode_id: str, condition: str,
                 package: str, model: str, provider: str | None, wall_time_s: float,
                 steps: int | None, agent_launched: bool, time_limit_s: float | None,
                 brief_version: int | None = None, corpus_version: str | None = None,
                 commit: str | None = None) -> list[str]:
    """Write the whole record into `folder` and return `validate_record`'s problems
    (empty = valid). Raises only on a bad adapter name or an unwritable folder."""
    from . import corpus
    from .adapters import REGISTRY
    from .brief import BRIEF_VERSION
    from .episode_record import validate_record

    cls = REGISTRY.get(adapter_name)
    manifest = getattr(cls, "manifest", None)
    if manifest is None:
        raise ValueError(f"adapter {adapter_name!r} declares no harness manifest")
    folder = Path(folder)
    from .adapters.external import external_manifest
    if (external := external_manifest(cls)) is not None:
        # An outside harness (QUA-3829): its command left the adapter half in its
        # working folder; the bench adds its own half and validates.
        from .adapters import external as _external
        return _external.write_record(
            folder, manifest=external, spec=spec, transcript=transcript,
            episode_id=episode_id, condition=condition, package=package, model=model,
            wall_time_s=wall_time_s, steps=steps, agent_launched=agent_launched,
            time_limit_s=time_limit_s, brief_version=brief_version,
            corpus_version=corpus_version)
    folder.mkdir(parents=True, exist_ok=True)
    version = agent_cli_version
    if not manifest.package:
        # This repository's own harness: its version is the bench's.
        from .checkpoint import package_version
        version = version or package_version()
    if not isinstance(spec.get("gates"), dict):
        from .gates import run_gates
        spec["gates"] = run_gates(transcript, spec, {"isolation": manifest.isolation,
                                                     "budget": manifest.budget})
    tooling = str(spec.get("tooling") or "mcp")
    translator_for(manifest).write(
        folder, transcript, tooling=tooling, findings_text=str(spec.get("findings_file") or ""),
        model=model, provider=provider, wall_time_s=wall_time_s, steps=steps,
        launched=agent_launched)
    _write(folder / "capabilities.json", manifest.capabilities(version, commit=commit))
    _write(folder / "episode.json", episode_doc(
        spec, episode_id=episode_id, condition=condition, package=package,
        brief_version=brief_version if brief_version is not None else BRIEF_VERSION,
        corpus_version=corpus_version or corpus.corpus_version(),
        time_limit_s=time_limit_s, agent_launched=agent_launched))
    _write(folder / "device_facts.json", device_facts_doc(spec, agent_launched=agent_launched))
    return validate_record(folder)


def _write(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def _package(task, spec: dict) -> str:
    """The Android package of a saved episode's app: the task's, else the app spec's."""
    if getattr(task, "bundle_id", None):
        return str(task.bundle_id)
    from . import bugs
    app_id = str(spec.get("app_id") or "")
    for suite in bugs.load_apps():
        if suite["app"]["id"] == app_id:
            app = suite["app"]
            return str(app.get("bundle_id") or app.get("package") or app_id)
    return app_id or "unknown"


# ── An episode already on disk ──────────────────────────────────────────────────────


def record_saved_episode(run_dir: Path, tasks_by_id: dict, out: Path | None = None
                         ) -> tuple[str, list[str]]:
    """Translate one saved journey episode into a record at `out` (default
    `<run_dir>/record`). Returns (status, problems): status is `ok`, `invalid` (written,
    problems listed), or why nothing was written (`skip`, `no-case`, `no-transcript`).
    The spec is rebuilt as `rescore.rescore` rebuilds it (`rescore.saved_spec`)."""
    from . import journey, pricing, rescore

    run_dir = Path(run_dir)
    result = json.loads((run_dir / "result.json").read_text())
    if result.get("task_type") != journey.TASK_TYPE:
        return "skip", []
    built = rescore.saved_spec(run_dir, result, tasks_by_id)
    if isinstance(built, str):
        return built, []
    spec, _lost, task = built
    metrics = result.get("metrics") or {}
    provenance = result.get("provenance") or {}
    launched = metrics.get("agent_launched", True) is not False
    transcript = (run_dir / "agent" / "transcript.txt").read_text() if launched else ""
    episode_id = str(provenance.get("episode_id") or run_dir.name.rsplit("_", 1)[-1])
    if not episode_id or not episode_id[0].isalnum():
        episode_id = "saved-" + str(abs(hash(run_dir.name)))[:12]
    corpus_version = metrics.get("corpus_version")
    interactions = metrics.get("interactions")
    with pricing.saved_price(str(result.get("model") or "unknown"), metrics):
        problems = write_record(
            Path(out) if out is not None else run_dir / RECORD_DIR,
            transcript=transcript, spec=spec, adapter_name=str(result.get("agent") or ""),
            agent_cli_version=(provenance.get("agent_cli_version")
                               if provenance.get("agent_cli_version") not in (None, "unknown")
                               else None),
            episode_id=episode_id[:64], condition=str(result.get("condition") or "mcp"),
            package=_package(task, spec),
            model=str(result.get("model") or "unknown"), provider=result.get("provider"),
            wall_time_s=float(result.get("wall_time_sec") or 0.0),
            steps=interactions if isinstance(interactions, int) else None,
            agent_launched=launched, time_limit_s=None,
            brief_version=provenance.get("brief_version"),
            corpus_version=(corpus_version if isinstance(corpus_version, str)
                            and len(corpus_version) == 12 else None),
            commit=((provenance.get("harness") or {}).get("git_sha")
                    if isinstance(provenance.get("harness"), dict) else None))
    return ("invalid" if problems else "ok"), problems
