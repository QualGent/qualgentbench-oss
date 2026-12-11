"""Base class for agent adapters and RunContext shared by all adapters."""

from __future__ import annotations

import asyncio
import os
import signal
from abc import ABC, abstractmethod
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..schemas import Condition, TaskConfig
from .translate import HarnessManifest

# The MCP server name every harness MCP config gives the device surface (the metered
# DevLoop server): claude-code prefixes it (`mcp__device__…`), codex keys its
# `[mcp_servers.device]` table by it, and `QGB_DISALLOWED_TOOLS` applies to it alone.
DEVICE_SERVER_NAME = "device"

_READ_CHUNK_BYTES = 65536
# Grace between SIGTERM and SIGKILL so the agent can close its MCP transport
# and free the device lock; a hard kill leaves a hold the next episode trips over.
_TERM_GRACE_SEC = 10.0
_DRAIN_SEC = 5.0
# After stdout EOF, how long the agent gets to finish exiting on its own before the
# shutdown below signals it (QUA-3464; see `run`).
_EXIT_AFTER_EOF_SEC = 5.0
# How often the out-of-band watchdog looks for a reason to stop the agent.
_WATCH_POLL_SEC = 0.25
# How long a stream may be silent, after a watcher asked to stop, before the process
# group is swept again. Only reached when the first sweep did not take — a provider
# limit can leave the CLI blocked rather than exiting, and nothing else would end it.
_STALE_STREAM_SEC = 300.0


async def _poll_exit(proc: asyncio.subprocess.Process) -> None:
    """Return once the process has EXITED. Process.wait() cannot be used for this:
    its future resolves only after every pipe also disconnects, so a child the
    agent backgrounded (adb root, logcat) stalls it by holding stdout — long after
    returncode is set. returncode itself is set the moment the child is reaped."""
    while proc.returncode is None:
        await asyncio.sleep(0.25)


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM, then SIGKILL after the grace period. Safe to call more than once."""
    if proc.returncode is not None:
        return
    with suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(_poll_exit(proc), timeout=_TERM_GRACE_SEC)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        with suppress(TimeoutError):
            await asyncio.wait_for(_poll_exit(proc), timeout=_TERM_GRACE_SEC)


def _agent_user() -> str | None:
    """The unprivileged user agent subprocesses run as (`QGB_AGENT_USER`, set in
    the image, where /app is root-only so the agent cannot read harness code or
    specs). Active only when the drop is actually possible — POSIX, running as
    root, and the user exists; on a developer's own machine it is inert."""
    name = os.environ.get("QGB_AGENT_USER")
    if not name or os.name != "posix" or os.geteuid() != 0:
        return None
    import pwd
    try:
        pwd.getpwnam(name)
    except KeyError:
        return None
    return name


def _hand_over(path: Path, user: str) -> None:
    """chown an episode-owned tree to the agent user: it must write its
    workspace, config home and hook counter there, while owning nothing else."""
    import pwd
    rec = pwd.getpwnam(user)
    top = Path(path)
    if not top.exists():
        return
    for p in [top, *top.rglob("*")]:
        with suppress(OSError):
            os.lchown(p, rec.pw_uid, rec.pw_gid)


def _kill_orphans(proc: asyncio.subprocess.Process) -> None:
    """The agent runs as its own session leader; SIGKILL its whole process group
    once it is gone. A child it backgrounded (adb root, logcat) otherwise survives,
    keeps the device busy, and holds the stdout pipe open."""
    if os.name != "posix":
        return
    with suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)


@dataclass
class RunContext:
    task: TaskConfig
    agent: str
    model: str
    condition: Condition
    trial: int
    run_dir: Path
    mcp_server: str
    mcp_config_path: Path
    workspace_dir: Path

    # `runs/_runs/<run_id>/` — the run's own directory, shared by every lane. None
    # for a bare `run_episode` call with no run id. Adapters write run-scoped
    # telemetry here (usage windows); nothing per-episode belongs in it.
    run_meta_dir: Path | None = None

    # Extra env for the agent subprocess, merged over the adapter's own env.
    agent_env: dict[str, str] | None = None

    # Tool-gating override (base names, no server prefix). When set, adapters
    # disable exactly these instead of deriving the list from `condition`.
    disabled_tools: list[str] | None = None

    # When False, don't inject our own MCP server — reuse the connection the agent
    # already has and only gate its tools. A second connection would split the
    # device lock and break apply_routine.
    inject_mcp: bool = True

    # ── MCP-ablation experiment knobs (raw vs mcp condition) ──────────
    # Run with NO MCP servers (empty config, --strict-mcp-config, mcp__device*
    # disallowed as a backstop). Overrides inject_mcp.
    no_mcp: bool = False
    # Give the mcp condition ONLY our MCP server and block unrelated built-ins;
    # otherwise it inherits the whole global agent environment and skews the
    # raw-vs-mcp comparison. Ignored when no_mcp is set.
    isolate_mcp: bool = False
    # Pin the CLI agent to a model. None = the CLI's own default; set for
    # ablations so both conditions use the same model.
    force_model: str | None = None
    # The model provider (QUA-3502, `providers.py`): openai | anthropic | fireworks |
    # bedrock. None = `providers.resolve` decides (QGB_PROVIDER, the model id's shape,
    # else the harness's own provider). Recorded as the result's `provider`.
    provider: str | None = None
    # Per-episode tool-call budget, enforced for CLI agents by a PreToolUse hook
    # that denies calls past the cap. None = no cap (timeout_sec still applies).
    tool_call_cap: int | None = None
    # The key of interactions.json the cap is held against
    # (`adapters.budget_hook.BUDGET_UNITS`): "interactions" everywhere but a replay-from-report episode, which budgets device
    # "actions" (QUA-3591).
    budget_unit: str = "interactions"
    # A hard cap on EVERY tool call, beside the budget (None = none). Hitting it ends
    # the episode with `call_capped` set, not `truncated`.
    call_cap: int | None = None
    # Text the agent receives as its developer instructions (CreateBench v2, QUA-2856:
    # the creator template, read at run time from a PRIVATE checkout and never written
    # into this repository). codex-cli renders it as `developer_instructions` in its
    # per-episode config.toml; None = the agent's own default.
    developer_instructions: str | None = None
    # How the agent authenticated, set by the adapter's `prepare` (codex-cli:
    # `api_key` | `account_login` | `none`) and recorded as `provenance.agent_auth`.
    # An account login (a ChatGPT workspace) bills and rate-limits differently from an
    # API key, so an eval episode has to say which it ran on. None = not reported.
    auth_mode: str | None = None
    # Whether the run had opted in to an account login (codex-cli: QGB_ALLOW_CODEX_LOGIN,
    # QUA-2868), recorded as `provenance.allow_codex_login` beside `agent_auth`. None =
    # the adapter does not report it.
    auth_login_allowed: bool | None = None
    # The agent CLI's own version (QUA-2928), recorded as `provenance.agent_cli_version`:
    # claude-code reads it off its stream-json `init` event after the run, codex-cli asks
    # `codex --version` in `prepare`. None = not reported (the runner records
    # `unknown`). A board that spans a CLI release is two treatments, not one.
    agent_cli_version: str | None = None
    # Cross-run memory (QUA-3488, `memory.arm`): the rendered system block, and the same
    # text on disk beside the workspace. Both None = no memory, and then every adapter's
    # argv, env and config are exactly what they were before memory existed. codex-cli
    # appends `memory_text` to its `developer_instructions`; claude-code passes
    # `memory_file` with `--append-system-prompt-file` and turns its own auto-memory off.
    memory_text: str | None = None
    memory_file: Path | None = None
    # The staged device and the app under test (QUA-3829). The CLI adapters read the
    # serial from the brief; the external adapter hands both to its command.
    device_serial: str | None = None
    package: str = ""

    # Filled in by the runner after the agent exits
    tool_calls: int = 0
    device_actions: int = 0


class AuthRefused(RuntimeError):
    """The agent would run on credentials the run did not opt in to (`auth_refusal`)."""


class AgentAdapter(ABC):
    """One adapter per coding agent. Adapters are stateless."""

    name: str
    #: The harness manifest (plan section 5.1, QUA-3825): the row name, which translator
    #: turns its transcript into the episode record, its pin and its capability levels.
    #: `capabilities.json` is written from it, never by the harness process.
    manifest: HarnessManifest | None = None

    @abstractmethod
    def command(self, instruction: str, context: RunContext) -> list[str]:
        """Return the subprocess command list to launch the agent."""
        ...

    @abstractmethod
    def env(self, context: RunContext) -> dict[str, str]:
        """Return environment variables to set for the agent process."""
        ...

    def inherited_env(self, context: RunContext) -> dict[str, str]:
        """What the agent subprocess inherits from this process, before `env()` and
        `context.agent_env` are applied over it: all of ``os.environ`` by default.

        `env()` can only add or replace a variable; an adapter overrides this to
        REMOVE one — a credential the agent's CLI would otherwise pick up and send to a
        provider it was never meant for."""
        return dict(os.environ)

    def prepare(self, context: RunContext) -> None:
        """Optional setup before the subprocess launches."""

    def auth_refusal(self, provider: str | None = None) -> str | None:
        """Why this adapter must not launch an agent on the credentials it would use
        now (for ``provider``; None = the adapter's own resolution), or None (the
        default). Read without side effects: `run_episode` asks it before the agent
        starts and records a refusal as a staging failure, and the CLIs ask it before
        any device is touched (codex-cli: QUA-2868)."""
        return None

    def stream_watcher(self, context: RunContext) -> Any | None:
        """An observer of this episode's stdout, or None (the default) when the
        adapter has nothing to watch for.

        Handed every chunk as `run` reads it. Must provide:

        * ``feed(chunk: bytes) -> None``
        * ``stop_reason() -> str | None`` — non-None ends the episode NOW: the agent
          is terminated and its process group swept.
        * ``idle_sec() -> float`` — seconds since the last output, used only after a
          stop was asked for, to keep sweeping a process that will not die.

        This is the one way an adapter can end an episode on something it read in the
        stream rather than on an exit code. See `credit.RateLimitWatcher`: a provider
        that rejects a request may print that fact and then block indefinitely, and
        waiting for the process to notice would hold a device for hours.
        """
        return None

    async def run(self, instruction: str, context: RunContext) -> tuple[str, int]:
        """Launch the agent, stream stdout to transcript, enforce timeout.
        Returns (full_transcript, exit_code)."""
        self.prepare(context)
        cmd = self.command(instruction, context)
        overrides = {**self.env(context), **(context.agent_env or {})}
        env = {**self.inherited_env(context), **overrides}

        spawn_user = _agent_user()
        spawn_kwargs: dict = {}
        if spawn_user is not None:
            _hand_over(context.run_dir, spawn_user)
            _hand_over(context.workspace_dir, spawn_user)
            spawn_kwargs = {"user": spawn_user, "group": spawn_user,
                            "extra_groups": []}
            if "HOME" not in overrides:
                # The dropped user cannot read root's HOME; give the CLIs a
                # writable one inside the episode.
                env["HOME"] = str(context.run_dir)

        transcript_path = context.run_dir / "agent" / "transcript.txt"
        transcript_path.parent.mkdir(parents=True, exist_ok=True)

        # The budget hook drops this sentinel when the tool-call cap is hit;
        # watching a file keeps the kill agent-agnostic.
        sentinel = context.run_dir / "truncated"
        sentinel.unlink(missing_ok=True)   # per-episode reset
        (context.run_dir / "call_capped").unlink(missing_ok=True)
        timeout_flag = context.run_dir / "timed_out"
        timeout_flag.unlink(missing_ok=True)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            cwd=str(context.workspace_dir),
            # Own session, so _kill_orphans can sweep everything it spawned.
            start_new_session=(os.name == "posix"),
            **spawn_kwargs,
        )

        # Stream stdout to disk rather than using communicate(): a timeout cancels
        # communicate() and discards its buffer, so a wall-clock kill lost all output.
        # Chunked reads avoid line-length limits and keep partial transcripts on disk.
        chunks: list[bytes] = []
        handle = transcript_path.open("wb")
        watcher = self.stream_watcher(context)

        async def _pump() -> None:
            try:
                while True:
                    chunk = await proc.stdout.read(_READ_CHUNK_BYTES)
                    if not chunk:
                        return
                    chunks.append(chunk)
                    handle.write(chunk)
                    handle.flush()
                    if watcher is not None:
                        # Observe only — the kill lives in the watchdog below, so the
                        # pump never stops draining the pipe to wait on a signal.
                        watcher.feed(chunk)
            except (BrokenPipeError, ConnectionResetError):
                return

        async def _feed_stdin() -> None:
            try:
                proc.stdin.write(instruction.encode())
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass          # agent exited before reading the whole instruction
            finally:
                with suppress(BrokenPipeError, ConnectionResetError):
                    proc.stdin.close()

        async def _stop_out_of_band() -> None:
            """Kill the agent when something other than its own exit says stop: the
            budget hook's sentinel, or the adapter's stream watcher."""
            while True:
                if sentinel.exists():
                    await _terminate(proc)
                    return
                if watcher is not None and watcher.stop_reason():
                    await _terminate(proc)
                    # Not just SIGTERM: the reason to stop is usually that the agent
                    # is BLOCKED (waiting on a provider reset), so it may never reach
                    # its own signal handler. Sweep the group, then keep sweeping
                    # while it is still alive and its stream has gone quiet — the wall
                    # clock is the only other thing that would ever end this episode.
                    _kill_orphans(proc)
                    while proc.returncode is None:
                        await asyncio.sleep(_WATCH_POLL_SEC)
                        if watcher.idle_sec() >= _STALE_STREAM_SEC:
                            _kill_orphans(proc)
                    return
                await asyncio.sleep(_WATCH_POLL_SEC)

        pump = asyncio.create_task(_pump())
        feeder = asyncio.create_task(_feed_stdin())
        watchdog = asyncio.create_task(_stop_out_of_band())
        waiter = asyncio.create_task(_poll_exit(proc))

        try:
            # EOF alone cannot be the finish line: a process the agent backgrounded
            # (adb root, logcat) inherits stdout and holds the pipe open after the
            # agent dies — the lane would then sit idle until the wall clock fired.
            done, _ = await asyncio.wait(
                {pump, waiter}, timeout=context.task.agent.timeout_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                timeout_flag.write_text("wall-clock timeout\n")
                await _terminate(proc)
            elif waiter not in done:
                # EOF first: the agent closed stdout, almost always because it is
                # exiting, but asyncio's child watcher has not reaped it yet. Do not
                # signal it in that window. `terminate()` goes through
                # `Popen.send_signal`, which polls first and so REAPS the exited child
                # itself; the watcher's own waitpid then fails and asyncio reports
                # returncode 255 for an agent that exited 0 (seen once under heavy host
                # load, QUA-3464). An agent that closed stdout and keeps running is
                # terminated below after this wait, as before.
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(waiter), timeout=_EXIT_AFTER_EOF_SEC)
            if pump not in done:
                # Drain whatever the agent emitted; the pipe may never close.
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(pump), timeout=_DRAIN_SEC)
        finally:
            watchdog.cancel()
            # Terminate rather than kill so the agent can close its MCP transport
            # and the device lock is freed; then sweep what it left behind.
            await _terminate(proc)
            _kill_orphans(proc)
            for task in (pump, feeder, watchdog, waiter):
                task.cancel()
            with suppress(Exception):
                await asyncio.gather(pump, feeder, watchdog, waiter,
                                     return_exceptions=True)
            handle.close()

        transcript = b"".join(chunks).decode(errors="replace")
        return transcript, proc.returncode or 0
