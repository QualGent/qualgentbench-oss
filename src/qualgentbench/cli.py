"""qualgent-bench CLI — entry point for all benchmark commands."""

from __future__ import annotations

import asyncio
import time
import json
import logging
import os
import socket
import subprocess
import sys
from functools import partial
from pathlib import Path

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import checkpoint as _checkpoint
from . import credit as _credit
from . import leaderboard as _lb
from .adapters import REGISTRY as ADAPTER_REGISTRY
from .config import (
    ALLOW_RUNS_IN_REPO_ENV,
    DEFAULT_RUNS_DIR_DISPLAY,
    Checkpoint,
    default_runs_dir,
    resolve_runs_dir,
    runs_dir_problems,
)
from . import segment_hook as _segment_hook
from .doctor import run_doctor
from .dotenv import load_dotenv
from .result import RunResult, resolve_artifact_dir
from .schemas import Condition
from .session import DEVLOOP_SERVER_NAME, NO_SOURCE, is_bench_device

console = Console()
logger = logging.getLogger(__name__)
# "No MCP identity was passed" — distinct from None, which is the bare arm's identity.
_NO_IDENTITY = object()
# The environment as the operator's shell handed it over, before any `.env` was loaded:
# what the segment-end hook runs with, so a token read from a file never reaches it.
_SHELL_ENV: dict[str, str] | None = None
# Set once a segment has really started (confirmed, run id and segment known), so the
# segment-end hook runs for segments only — not for a refused or declined `run`.
_SEGMENT_STARTED: dict = {}


AGENT_CLI: dict[str, str | None] = {
    "claude-code": "claude",
    "codex-cli": "codex",
    "antigravity-cli": "agy",
    "native": None,
}

# How many remaining units `checkpoint show` prints before it summarises the rest;
# a full sweep plan is hundreds of lines and `--json` is there for all of them.
_CHECKPOINT_SHOW_LIMIT = 40

# Wall-clock cap on replaying one episode's reproductions. Replay cost scales with
# steps x areas, and hitting the cap excludes an otherwise valid episode.
_REPLAY_TIMEOUT_SEC = 3600

AGENT_MODELS: dict[str, list[str]] = {
    "claude-code": ["claude-opus-4-8"],
    "codex-cli": ["gpt-5.5"],
    "antigravity-cli": ["gemini-4-hydrogen-medium"],
    "native": [
        "gpt-4o",
        "llama-3.3-70b",
        "qwen2.5-72b",
        "deepseek-v3",
    ],
}


# ── Logging ────────────────────────────────────────────────────────────────────

# Libraries that log per HTTP request — hundreds of lines per episode at INFO,
# burying the output that matters. Silenced unless --verbose.
_NOISY_LOGGERS = ("httpx", "httpcore", "mcp", "mcp.client", "urllib3",
                  "huggingface_hub", "filelock", "asyncio")


def _setup_logging(verbose: bool) -> None:
    """Quiet by default — the spinner and result lines already report progress;
    --verbose restores the full stream."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    )
    if not verbose:
        for name in _NOISY_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)
        # Warnings go to a log file instead of interleaving with the results;
        # nothing is dropped — --verbose puts the stream back on the console.
        root = logging.getLogger()
        for h in list(root.handlers):
            h.setLevel(logging.ERROR)
        log_path = Path(os.environ.get("QGB_LOG") or default_runs_dir()) / "qualgent-bench.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(log_path)
            fh.setLevel(logging.WARNING)
            fh.setFormatter(logging.Formatter(
                "%(asctime)s  %(levelname)-7s  %(name)s  %(message)s", "%H:%M:%S"))
            root.addHandler(fh)
        except OSError:
            pass


# ── Root group ─────────────────────────────────────────────────────────────────

# The loader lives in qualgentbench.dotenv so all entry points share it.
# Kept as a module-level name because it is referenced as `cli._load_dotenv`.
_load_dotenv = load_dotenv


def _run_async(coro):
    """`asyncio.run`, except subprocess transports are finalised while the loop is
    still alive. Their `__del__` needs a running loop; leaving them to interpreter
    shutdown prints `RuntimeError: Event loop is closed` under every run's board."""
    import gc

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
            gc.collect()                                   # transport __del__ now
            for obj in _open_subprocess_transports():
                try:
                    obj.close()
                except Exception:
                    pass
            loop.run_until_complete(asyncio.sleep(0.05))   # let close() callbacks run
        finally:
            # Whatever is still open now can no longer be closed through the loop.
            # Mark it closed so its finaliser is a no-op instead of a traceback at
            # interpreter shutdown (`RuntimeError: Event loop is closed`).
            for obj in _open_subprocess_transports():
                _silence_transport(obj)
            asyncio.set_event_loop(None)
            loop.close()


def _open_subprocess_transports():
    import gc
    from asyncio.base_subprocess import BaseSubprocessTransport
    return [obj for obj in gc.get_objects()
            if isinstance(obj, BaseSubprocessTransport) and not getattr(obj, "_closed", True)]


def _silence_transport(transport) -> None:
    """Make a subprocess transport's __del__ a no-op: it checks `_closed`, and its
    pipes' close() checks `_closing`. Only used after the loop can no longer run."""
    transport._closed = True
    for proto in list(getattr(transport, "_pipes", {}).values()):
        pipe = getattr(proto, "pipe", None)
        if pipe is not None:
            pipe._closing = True


@click.group()
@click.version_option(package_name="qualgentbench")
def main() -> None:
    """QualGentBench — evaluate coding agents on mobile QA tasks."""
    global _SHELL_ENV
    _SHELL_ENV = dict(os.environ)
    _load_dotenv()


# ── qualgent-bench doctor ─────────────────────────────────────────────────────

@main.command("doctor")
@click.option("--agent", default=None,
              type=click.Choice(list(ADAPTER_REGISTRY)),
              help="Also check that the agent CLI is installed")
@click.option("--mcp-server", default=None, envvar="QGB_MCP_SERVER",
              help="Also check this MCP server. Omit to check only the bare-agent path.")
@click.option("--lean", is_flag=True,
              help="Skip the Apps/HuggingFace checks (manifest, HF token, per-app "
                   "install) — the benchmark installs its own app (hunt) or fetches a "
                   "customer app live (regression). Keeps bridge/MCP/device/agent/key.")
@click.option("--device", default=None,
              help="The device the db-oracle probe reads (an adb serial). Default: the "
                   "first ready emulator; a physical device is read only when named here.")
def doctor_cmd(agent: str | None, mcp_server: str | None, lean: bool,
               device: str | None) -> None:
    """Check that all prerequisites are met before running tasks."""
    results = _run_async(run_doctor(
        url=mcp_server,
        agent=agent,
        lean=lean,
        device=device,
    ))
    failures = _print_checks(results)
    sys.exit(0 if failures == 0 else 1)


def _print_checks(results) -> int:
    """Doctor-style check list; returns the number of hard failures."""
    failures = 0
    for r in results:
        if r.passed and not r.warning:
            icon = "[green]✓[/]"
        elif r.warning:
            icon = "[yellow]⚠[/]"
        else:
            icon = "[red]✗[/]"
            failures += 1
        console.print(f"  {icon}  {r.name:<28} {r.detail}", soft_wrap=True)
        if not r.passed and r.fix:
            console.print(f"     [dim]→ {r.fix}[/]", soft_wrap=True)

    console.print()
    if failures == 0:
        console.print("[green]All checks passed.[/]" if not any(r.warning for r in results)
                      else "[yellow]Ready with warnings.[/]")
    else:
        console.print(f"[red]{failures} issue{'s' if failures != 1 else ''} found.[/] "
                      "Fix them before running.")
    return failures


# ── qualgent-bench preflight ──────────────────────────────────────────────────

@main.command("preflight")
@click.argument("config_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--plan", is_flag=True, help="Also print the episode plan and ETA.")
@click.option("--devices", default=None,
              help="Plan for these adb serials (comma-separated) instead of the config's.")
@click.option("--json", "as_json", is_flag=True,
              help="Machine-readable: the normalised config, every check and the plan "
                   "as one JSON object (what scripts/launch.py reads).")
@click.option("--mcp-server", default=None,
              help="Probe this URL instead of the config's mcp_server — the launcher "
                   "passes the address the CONTAINER reaches the host's server at "
                   "(host.docker.internal), same as it does for `run`.")
@click.option("--runs-dir", default=None,
              help="Judge this runs dir instead of the config's — the launcher passes "
                   "the container's mount, same as it does for `run`.")
@click.option("--allow-no-heldout", is_flag=True, envvar="QGB_ALLOW_NO_HELDOUT",
              help="Accept a journey config with no held-out split (public rows only), "
                   "same as `allow_no_heldout: true` in the config. Without it such a "
                   "config fails preflight — see docs/heldout.md.")
@click.option("--allow-codex-login", is_flag=True,
              help="codex-cli with no API key: accept the operator's `codex login` "
                   "(a ChatGPT workspace's credits). Same as `allow_codex_login: true` "
                   "in the config or QGB_ALLOW_CODEX_LOGIN=1; refused without it.")
@click.option("--provider", default=None,
              type=click.Choice(["openai", "anthropic", "fireworks", "bedrock", "google"]),
              help="Override the config's `provider:` (see `run --provider`).")
def preflight_cmd(config_path: Path, plan: bool, devices: str | None, as_json: bool,
                  mcp_server: str | None, runs_dir: str | None = None,
                  allow_no_heldout: bool = False, allow_codex_login: bool = False,
                  provider: str | None = None) -> None:
    """Check that CONFIG_PATH is runnable — agent, auth, tiers, apps, APKs, MCP,
    devices — and optionally print the plan, before anything boots."""
    from dataclasses import asdict

    from .config import ConfigError, load_config
    from .preflight import failed, run_preflight, scope_cases

    if as_json:
        try:
            cfg = load_config(config_path)
        except ConfigError as exc:
            click.echo(json.dumps({"ok": False, "config": None,
                                   "problems": exc.problems}, indent=2))
            sys.exit(1)
    else:
        cfg = _load_config_or_exit(config_path)
    if mcp_server:
        cfg.mcp_server = mcp_server
    if runs_dir:
        cfg.runs_dir = runs_dir
    _load_env_file(cfg, config_path.parent)
    _apply_heldout_dir(cfg, config_path.parent)
    cfg.allow_no_heldout = _apply_heldout_optout(cfg.allow_no_heldout or allow_no_heldout)
    cfg.allow_codex_login = _apply_codex_login_optin(cfg.allow_codex_login
                                                     or allow_codex_login)
    cfg.provider = provider or cfg.provider
    _apply_unverified_optin(cfg.allow_unverified_model)
    try:
        _apply_provider(cfg.provider)
    except click.ClickException:
        pass  # preflight reports the bad name as a failed check instead
    results, selected = _run_async(run_preflight(cfg, config_dir=config_path.parent))
    failures = len(failed(results))
    serials = [d.strip() for d in (devices or "").split(",") if d.strip()] \
        or cfg.devices.serials or cfg.devices.avds
    lanes = max(1, min(len(serials) or 1, cfg.devices.max_lanes or len(serials) or 1))
    summary = None
    if (plan or as_json) and selected and not failures:
        summary = _plan_summary(cfg.agent, cfg.model, cfg.scope.mode, cfg.scope.trials,
                                selected, lanes, resolve_runs_dir(cfg.runs_dir),
                                cases=scope_cases(cfg, config_path.parent))
    if as_json:
        click.echo(json.dumps({
            "ok": failures == 0,
            "config": cfg.model_dump(),
            "checks": [asdict(r) for r in results],
            "plan": summary,
        }, indent=2, default=str))
        sys.exit(1 if failures else 0)
    _print_checks(results)
    if summary is not None:
        console.print(_plan_panel(cfg.agent, cfg.model, cfg.scope.mode, cfg.scope.trials,
                                  selected, serials[:lanes], summary))
    sys.exit(1 if failures else 0)


def _load_config_or_exit(path: Path):
    from .config import ConfigError, load_config
    try:
        return load_config(path)
    except ConfigError as exc:
        raise click.ClickException(
            f"{path} is not a valid config:\n" + "\n".join(f"  • {p}" for p in exc.problems))


def _apply_heldout_dir(cfg, base: Path) -> None:
    """`heldout_dir:` from the config → QGB_HELDOUT_DIR, the one place every loader
    reads (corpus.py). An env var already set wins — the launcher points the container
    at its own mount that way."""
    from .corpus import HELDOUT_ENV
    if cfg.heldout_dir and not os.environ.get(HELDOUT_ENV):
        os.environ[HELDOUT_ENV] = str((base / cfg.heldout_dir).expanduser())


def _apply_heldout_optout(allow: bool) -> bool:
    """`--allow-no-heldout` / `allow_no_heldout:` → QGB_ALLOW_NO_HELDOUT, so the run
    gate, preflight's check and the plan panel read the opt-out from one place (the
    same pattern as `_apply_heldout_dir`). Returns whether the run is opted out, env
    included — a `.env` line counts as much as the flag."""
    from . import journey as _journey
    if allow:
        os.environ[_journey.ALLOW_NO_HELDOUT_ENV] = "1"
    return _journey.heldout_opted_out()


def _apply_codex_login_optin(allow: bool) -> bool:
    """`--allow-codex-login` / `allow_codex_login:` → QGB_ALLOW_CODEX_LOGIN, the one
    switch the codex adapter, `doctor` and the run gate read (QUA-2868). Returns
    whether the run is opted in, env included — a `.env` line counts as the flag."""
    from .adapters.codex_cli import allow_login, login_allowed
    if allow:
        allow_login()
    return login_allowed()


def _apply_provider(provider: str | None) -> str | None:
    """`--provider` / `provider:` → QGB_PROVIDER, the one place the adapters, the
    episode runner and preflight read the run's provider choice (QUA-3502; the same
    pattern as `_apply_codex_login_optin`). None leaves an env value from `.env` alone.
    Returns the provider in force, or None (inferred per model)."""
    from . import providers as _providers
    try:
        if provider:
            os.environ[_providers.PROVIDER_ENV] = _providers.normalize(provider) or ""
        return _providers.normalize(os.environ.get(_providers.PROVIDER_ENV))
    except _providers.ProviderError as exc:
        raise click.ClickException(str(exc)) from exc


def _apply_unverified_optin(allow: bool, resume_plan=None) -> None:
    """`--allow-unverified-model` / `allow_unverified_model:` → QGB_ALLOW_UNVERIFIED_MODEL,
    which `providers.pair_refusal` reads. A resume keeps its plan's opt-in."""
    from . import providers as _providers
    if allow or (resume_plan is not None and resume_plan.raw.get("unverified_model")):
        os.environ[_providers.ALLOW_UNVERIFIED_ENV] = "1"


def _gate_price(agent: str, models: str | None, price: str | None, resume_plan=None) -> None:
    """`--price` / `price:` → the run's price (`pricing.set_run_price`), refused unless
    the run has exactly one model and that model has no row. A resume prices at its
    plan's rates; another price asked for now is a contradiction."""
    from . import pricing as _pricing
    try:
        rates = _pricing.parse_price(price) if price else None
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    named = [m.strip() for m in (models or "").split(",") if m.strip()]
    if resume_plan is not None:
        planned = resume_plan.raw.get("price")
        if rates is not None and rates != planned:
            raise click.ClickException(
                f"--price {price} contradicts the run's plan (price {planned}); drop it "
                "to resume, or start a new run.")
        rates = planned
    elif rates is not None:
        if len(named) != 1:
            raise click.ClickException(
                f"--price needs exactly one model in --models, got {len(named)}")
        if refusal := _pricing.price_refusal(named[0], _resolve_provider(agent, named[0])):
            raise click.ClickException(refusal)
    _pricing.set_run_price(named[0] if named else None, rates)


def _model_optins(agent: str, model: str | None) -> dict:
    """What plan.json records of `--allow-unverified-model` and `--price`: empty for a
    run that used neither, so every other plan keeps its shape."""
    from . import pricing as _pricing
    from . import providers as _providers
    out: dict = {}
    if (_providers.unverified_allowed()
            and _providers.is_unverified(agent, _resolve_provider(agent, model), model)):
        out["unverified_model"] = True
    if raw := os.environ.get(_pricing.PRICE_ENV):
        out["price"] = json.loads(raw)["price"]
    return out


def _resolve_provider(agent: str, model: str | None) -> str | None:
    """The provider plan.json records for the run (`providers.resolve`)."""
    from . import providers as _providers
    return _providers.resolve(agent, model)


def _gate_agent_auth(agent: str, allow_codex_login: bool = False,
                     models: str | None = None) -> None:
    """Refuse, before any device or model is probed, an agent that would run on
    credentials the run did not opt in to: codex-cli with no API key runs on the
    operator's own `codex login` and bills that ChatGPT workspace (QUA-2868; a hunt or
    journey board on the login ran without a word before). The episode runner refuses
    the same thing per episode; this makes it a one-second refusal, not N excluded
    episodes."""
    from .adapters import auth_refusal
    from .adapters.codex_cli import AUTH_ACCOUNT_LOGIN, CodexCliAdapter

    _apply_codex_login_optin(allow_codex_login)
    # Off the agent's own provider (a Bedrock model), the login question does not
    # arise: the episode authenticates with the provider's credential instead.
    first = next((m.strip() for m in (models or "").split(",") if m.strip()), None)
    provider = _resolve_provider(agent, first)
    if refusal := auth_refusal(agent, provider):
        raise click.ClickException(refusal)
    if (agent == "codex-cli" and provider == "openai"
            and CodexCliAdapter.configured_auth_mode() == AUTH_ACCOUNT_LOGIN):
        console.print("[yellow]codex-cli auth: account login (opted in with "
                      "--allow-codex-login / QGB_ALLOW_CODEX_LOGIN)[/] — the episodes bill "
                      "that ChatGPT workspace, recorded as provenance.agent_auth="
                      "account_login.")


def _load_env_file(cfg, base: Path) -> None:
    if cfg.env_file:
        path = (base / cfg.env_file).expanduser()
        if path.is_file():
            load_dotenv(path)


def _plan_summary(agent: str, model: str, mode: str, trials: int, apps: list[dict],
                  lanes: int, runs_dir: Path, cases: set[str] | None = None) -> dict:
    """The same plan the lanes will execute, summarised (see scheduler.plan_summary)."""
    from .lanes import build_plan
    from .preflight import resolve_apk_offline
    from .scheduler import Estimator

    return build_plan(apps, mode=mode, trials=trials, lanes=max(1, lanes),
                      estimator=Estimator(runs_dir, agent, model),
                      resolve_apk=resolve_apk_offline, require_apk=False, cases=cases).summary


def _plan_panel(agent: str, model: str, mode: str, trials: int, apps: list[dict],
                devices: list[str], summary: dict, run_id: str | None = None):
    """The plan and its ETA — printed by `preflight --plan` and again by `run`
    before it asks to continue."""
    from .scheduler import fmt_duration

    lanes = max(1, len(devices))
    s = summary
    tiers: dict[str, int] = {}
    for spec in apps:
        t = spec["app"].get("difficulty", "?")
        tiers[t] = tiers.get(t, 0) + 1
    kinds = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in sorted(s["by_kind"].items()))
    basis = ", ".join(f"{v} {k}" for k, v in sorted(s["basis"].items()))
    body = (
        f"[bold]Apps:[/] {len(apps)}  "
        f"[dim]({', '.join(f'{k}:{v}' for k, v in sorted(tiers.items()))})[/]\n"
        f"[bold]Agent:[/] {agent}  [bold]Model:[/] {model}  [bold]Mode:[/] {mode}  "
        f"[bold]Trials:[/] {trials}\n"
        f"[bold]Episodes:[/] {s['episodes']}  [dim]({kinds})[/]\n"
        f"[bold]Devices:[/] {lanes}  [dim]{', '.join(devices) or '(first available)'}[/]\n"
        f"[bold]Estimated:[/] ~{fmt_duration(s['eta_sec'])}"
        + (f"  [dim](one device: ~{fmt_duration(s['eta_one_lane_sec'])})[/]" if lanes > 1 else "")
        + f"\n[dim]basis: {basis}"
        + (" — budget/default estimates are ±50%" if s["basis"].get("history", 0) < s["episodes"]
           else "") + "[/]"
    )
    if mode in ("journey", "all"):
        # Which corpus this board will be scored against — the same stamp every
        # result.json, summary row and plan.json carries. Held-out apps in scope are
        # counted and named here (the console is the operator's, not the repo's).
        from . import corpus as _corpus
        from . import journey as _journey
        held = [s["app"]["id"] for s in apps if _corpus.is_heldout(str(s["app"].get("id", "")))]
        body += f"\n[bold]Corpus:[/] {_corpus.corpus_version()}"
        if held:
            body += (f"  [bold]held-out:[/] {_corpus.heldout_version()} "
                     f"[dim]({len(held)} app{'s' if len(held) != 1 else ''}: {', '.join(held)})[/]")
        # The board this run will print has no held-out block. Said HERE, right above
        # the Continue? prompt, because afterwards it is a property of a finished board
        # that reads complete — see journey.NO_HELDOUT_NOTE.
        elif gap := _journey.heldout_gap(mode):
            if _journey.heldout_opted_out():
                # Only reachable on purpose: without the opt-out a journey run with no
                # split is refused before this panel is drawn (QUA-2782).
                body += ("  [bold yellow]held-out: NONE — opted out[/] "
                         "[dim](--allow-no-heldout / allow_no_heldout: public rows only)[/]"
                         f"\n[yellow]{gap}[/]")
            else:
                body += ("  [bold yellow]held-out: NONE[/] [dim](public rows only)[/]"
                         f"\n[yellow]{gap}[/]"
                         "\n[dim]A journey run refuses to start without the split; "
                         "--allow-no-heldout opts out.[/]")
        else:
            # A split IS configured; this scope just does not name any of its apps.
            body += ("  [bold yellow]held-out: none in scope[/]"
                     f"\n[dim]the split at {_corpus.heldout_dir()} holds "
                     f"{', '.join(_corpus.heldout_apps())} — none selected, so this board "
                     f"will print public rows only[/]")
    # Which brief the agents will be given. Printed because it is part of the
    # treatment: a board built under one version does not compare to one built under
    # another, and `plan.json`'s environment fingerprint refuses a resume across it.
    from .brief import BRIEF_VERSION
    body += f"\n[bold]Brief:[/] v{BRIEF_VERSION}"
    if run_id:
        body += f"\n[bold]Run id:[/] {run_id}"
    return Panel.fit(body, title="QualGentBench plan")


# ── qualgent-bench eval ────────────────────────────────────────────────────────



# ── qualgent-bench eval regression (Story 2: N-DL vs DL vs DL-R) ──────────────

# Setup name → (tooling, condition, recorded label).
# n-dl = raw agent over adb; dl = same agent + MCP.
_REGRESSION_SETUPS: dict[str, tuple[str, "Condition", str]] = {
    "n-dl": ("raw", Condition.no_routines, "n-dl"),
    "dl": ("mcp", Condition.no_routines, "dl"),
}


# ── qualgent-bench leaderboard (model-focused, bare models over our MCP) ───────




# ── Seeded-bug apps ───────────────────────────────────────────────────────────


def _resolve_app_apk(app: dict, spec: dict | None = None, mode: str = "hunt") -> Path:
    """Locate an app's prebuilt buggy APK:
    $QUALGENTBENCH_APK_<ID> → dist/<id>/buggy.apk → HuggingFace → apk_local.
    dist/ is gitignored, so the HuggingFace fetch is what makes a fresh clone runnable.
    Journey mode fetches the JOURNEY build (the test-case file's `apk:` block, published
    under journey/), which carries the journey-only defects; the spec's hunt build is
    the fallback only when no journey build is published. Every other mode — `all`
    included — resolves the hunt build, which is why `_gate_mode_all_builds` refuses an
    `all` run over an app whose journey build is a different one."""
    app_id = str(app.get("id", ""))
    env = os.environ.get("QUALGENTBENCH_APK_" + app_id.upper().replace("-", "_"))
    if env:
        return Path(env).expanduser()
    repo_root = Path(__file__).resolve().parents[2]
    dist = repo_root / "dist" / app_id / "buggy.apk"
    if dist.exists():
        return dist

    # A creation episode (QUA-2856) is staged as its case's CLEAN journey episode, on
    # the journey build its authored case will later be run against.
    if mode in ("journey", "create"):
        from . import journey as _journey
        jmeta = _journey.apk_meta(app_id)
        if jmeta:
            from .apps import fetch_seeded_apk
            try:
                return fetch_seeded_apk(app_id, jmeta, kind="journey")
            except Exception as exc:  # noqa: BLE001 - surface the fix, not a traceback
                raise click.ClickException(_apk_download_help(app_id, jmeta, exc)) from exc
        logger.warning("%s: no journey `apk:` block in its test-case file — using the hunt "
                       "build, which may lack journey-only defects", app_id)

    apk_meta = (spec or {}).get("apk")
    if apk_meta:
        from .apps import fetch_seeded_apk
        try:
            return fetch_seeded_apk(app_id, apk_meta)
        except Exception as exc:  # noqa: BLE001 - surface the fix, not a traceback
            raise click.ClickException(_apk_download_help(app_id, apk_meta, exc)) from exc

    if app.get("apk_local"):
        return (repo_root / app["apk_local"]).resolve()
    return dist  # non-existent → caller reports + skips


def _apk_download_help(app_id: str, apk_meta: dict, exc: Exception) -> str:
    """Turn an APK download failure into instructions, distinguished by cause —
    a token fix for a checksum problem sends someone the wrong way entirely."""
    detail = str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
    if apk_meta.get("path"):
        return (f"Could not load the held-out {app_id} APK.\n  {detail}\n\n"
                "Held-out builds are never downloaded from a public source. Sync the "
                "held-out split and set QGB_HELDOUT_DIR (docs/heldout.md).")
    repo = apk_meta.get("repo", "?")
    low = f"{type(exc).__name__} {exc}".lower()
    lines = [
        f"Could not fetch the {app_id} APK from HuggingFace ({repo}).",
        f"  {detail}",
        "",
    ]
    from . import apk_pins
    mark = apk_pins.unpublished_mark(str(apk_meta.get("sha256") or ""))
    if mark and ("sha256" in low or "integrity" in low or "not found" in low
                 or "404" in low):
        # The one sha256 failure whose cause is KNOWN: the manifest says no owner has
        # uploaded these bytes yet, so no token, retry or hash edit can fix it.
        lines += [
            "This build is marked NOT YET PUBLISHED in data/apk-pins.json: the committed",
            f"block names bytes an owner has not uploaded ({mark.get('filename', '?')}).",
            "Build it locally (dist/ wins over any download), or wait for the owner's",
            "`publish_apk.py --upload`, which pins the upload and clears the mark.",
        ]
    elif "sha256" in low or "integrity" in low:
        lines += [
            "The file downloaded but did not match the checksum in the spec. Either the",
            "published APK was replaced without updating the spec, or the download was",
            "truncated. Re-run once; if it persists, the spec's `apk.sha256` needs",
            "updating by whoever republished the APK.",
        ]
    elif "401" in low or "403" in low or "unauthorized" in low or "gated" in low:
        lines += [
            "That looks like an access problem. The dataset is normally public, so either",
            "it has been made private, or an invalid HF_TOKEN in your environment is",
            "overriding anonymous access — HF_TOKEN takes precedence over no token at all.",
            "  * unset a stale token:   unset HF_TOKEN   (and remove it from .env)",
            "  * or get read access to the qualgent org and set a fresh one",
        ]
    else:
        lines += [
            "Most likely no network access to huggingface.co, or the file has moved.",
        ]
    lines += [
        "",
        "Alternatives:",
        f"  * Build it locally:  uv run python scripts/build_app.py {app_id}",
        "    ",
        f"  * Point at an existing file:  export "
        f"QUALGENTBENCH_APK_{app_id.upper().replace('-', '_')}=/path/to.apk",
    ]
    return "\n".join(lines)


async def _run_episodes(
    models: list[str],
    agent: str,
    session,
    mcp_server: str,
    runs_dir: Path,
    trials: int,
    app_filter: str | None = None,
    mode: str = "guided",
    device: str | None = None,
    tier_filter: str | None = None,
    devices: list[str] | None = None,
    lanes: int | None = None,
    plain: bool | None = None,
    yes: bool = False,
    resume: "_checkpoint.ResumePlan | None" = None,
    force_resume: bool = False,
    credit_policy: Checkpoint | None = None,
    run_id_file: Path | None = None,
    case_filter: tuple[str, ...] | str | None = None,
    filters=None,
    mcp_identity=_NO_IDENTITY,
    creation=None,
    memory=None,
    drift: tuple[str, ...] = (),
    system_addendum: str | None = None,
) -> list[RunResult]:
    """Run the selected apps over one or more devices. Every (app, kind, trial) is
    one unit in a longest-first queue; each device is a lane pulling from it
    (see lanes.py). Tooling is "mcp" or "raw"; neither arm gets the app's source.

    With `resume`, the units come from that run's plan.json minus what it already
    finished, and the episodes continue under the same run id as the next segment.

    Raises `credit.RunStopped` when the provider budget ran out mid-sweep: the board
    and stop.json are written first, so the caller only has to report it and exit 75.
    """
    from . import bugs as bugmod
    from .lanes import Hooks, LaneRun, build_plan, restore_plan, run_lanes
    from .scheduler import Estimator, ScheduleLog, Unit, new_run_id

    if resume is not None:
        # Scope is the plan's, not the corpus's: a resume runs the apps its frozen
        # unit list names, whatever has been added or renamed since.
        apps = bugmod.load_apps()
        known = {s["app"]["id"] for s in apps}
        if unknown := [a for a in resume.app_ids if a not in known]:
            raise click.ClickException(
                f"Run {resume.run_id} planned app(s) this checkout does not have: "
                f"{', '.join(sorted(unknown))}\n"
                f"  A resume finishes the run that was planned, so the corpus has to "
                f"still contain it.")
        wanted_apps = set(resume.app_ids)
        apps = [s for s in apps if s["app"]["id"] in wanted_apps]
    else:
        apps = _select_apps(tier_filter, app_filter)
    if not apps:
        console.print("[yellow]No benchmark apps matched.[/]")
        return []

    # Validated against the apps that survived --app/--tier, and before the device is
    # resolved: an unknown id has to cost a second, not a booted emulator.
    selection_id, selection_fields = None, {}
    if resume is not None:
        # The plan's units are the scope; the id it was given comes back with them.
        cases, selection_id = None, resume.raw.get("selection_id")
    elif mode == "journey":
        scope = _case_scope(tier_filter, app_filter, case_filter, filters)
        cases, selection_id = scope.cases, scope.selection_id
        selection_fields = scope.plan_fields()
        if cases is not None:
            # An app with no selected case needs no APK and no place in the plan.
            from . import journey as _journey
            apps = [s for s in apps if cases & set(_journey.known_case_ids([s]))]
    else:
        cases = parse_cases(case_filter, apps, mode=mode)

    # Unready tiers may run, but never silently — their numbers are not comparable.
    if mode in ("hunt", "all"):
        unready = sorted({s["app"].get("difficulty") for s in apps} - READY_TIERS)
        if unready:
            console.print(
                f"[yellow]Warning: {'/'.join(t for t in unready if t)} tier apps are not "
                f"hunt-ready.[/] Their briefs leak, budgets are underived and probes are "
                f"missing, so their scores are not comparable.\n"
                f"  For a clean board use: --tier easy or --tier medium\n"
                f"  Check with: uv run python scripts/check_tier_ready.py --tier <tier>")

    # One model per run: the board, the estimate and the lanes all assume it.
    if len(models) != 1:
        raise click.ClickException(
            f"`run` takes exactly one model (got {len(models)}: {', '.join(models)}). "
            f"Run once per model; `show` blends the boards.")
    model = _resolve_model(agent, models[0])

    devices = await _resolve_devices(session, device, devices, lanes)
    if not devices:
        console.print("[red]No device available.[/]")
        return []
    # Before a run id, a plan or a prompt exists: a device on which the agent cannot
    # read the screen costs the whole board, and it takes seconds to find out. Android
    # only, the same gate `run_episode` puts on `stop_u2_server`: `uiautomator` is an
    # Android tool, and an iOS board would be refused on its first simulator.
    if any(_app_platform(s) == "android" for s in apps):
        await _gate_agent_dump(devices)

    run_id = resume.run_id if resume is not None else new_run_id()
    # Published before anything can fail: the launcher loop needs the id to build
    # `--resume` even for a segment that stopped early.
    _write_run_id_file(run_id_file, run_id)
    resolve = partial(_resolve_app_apk, mode=mode)
    state, remaining = None, []
    if resume is not None:
        state = _checkpoint.state(runs_dir, run_id)
        names = {str(s["app"]["id"]): str(s["app"].get("name") or s["app"]["id"]) for s in apps}
        units = [Unit.from_dict(u, names.get(str(u.get("app") or ""), ""))
                 for u in resume.units]
        # An excluded attempt (rate limited, infra failure) measured nothing, so its
        # unit is still owed and comes back here as remaining work.
        remaining = [u for u in units if not state.is_done(u.app_id, u.task_id, u.trial)]
        plan = restore_plan(remaining, apps, lanes=len(devices),
                            resolve_apk=resolve, on_skip=_print_apk_skip)
        _check_resume_environment(resume, apps, plan, mode, force_resume, mcp_identity,
                                  create_stamp=(creation.stamp() if creation else None))
    else:
        plan = build_plan(apps, mode=mode, trials=trials, lanes=len(devices),
                          estimator=Estimator(runs_dir, agent, model),
                          resolve_apk=resolve, on_skip=_print_apk_skip, cases=cases)
    if not plan.units:
        if resume is not None:
            if remaining:
                # Work left, but none of it can run here — not the same thing as a
                # finished run, and saying "complete" would be a lie.
                raise click.ClickException(
                    f"Run {run_id} has {len(remaining)} unit(s) left, but none of their "
                    f"apps have an APK on this machine.\n"
                    f"  Fetch or build the APK(s) named above, then resume again.")
            # A finished run is a success, not "nothing matched": say so, sweep up any
            # interrupted episode it left, and exit 0.
            moved = _checkpoint.discard_orphans(runs_dir, run_id, state.orphans)
            console.print(f"[green]Run {run_id} is already complete[/] — "
                          f"{len(state.done_keys)} unit(s) done, nothing left to run."
                          + (f" {len(moved)} interrupted episode(s) discarded." if moved else ""))
            sys.exit(0)
        if cases:
            # The ids were validated against the corpus, so the only way to get here is
            # that every selected app was skipped for a missing APK. "Nothing to run"
            # plus exit 0 is the one outcome a board runner must never get from a
            # narrowed scope: it reads exactly like a finished board.
            raise click.ClickException(
                f"{'--case' if not filters else 'The case filters'} selected "
                f"{len(cases)} case(s) but the plan is empty: "
                f"{', '.join(sorted(cases))}\n"
                f"  Their app(s) were skipped above — fetch or build the journey APK(s), "
                f"then run again.")
        console.print("[yellow]Nothing to run.[/]")
        return []

    planned = [s for s in apps if s["app"]["id"] in plan.apks]
    _gate_memory_apps(memory, plan.apks)
    if resume is not None:
        console.print(_resume_line(run_id, resume, state, plan))
    console.print(_plan_panel(agent, model, mode, trials, planned, devices, plan.summary,
                              run_id=run_id))
    if selection_id:
        console.print(f"[bold]Selection:[/] {selection_id}  [dim]a subset of the corpus; its "
                      f"results never share a board row with a full run[/]")
    # Before plan.json: a declined or refused run started nothing, so it leaves no
    # plan for `--resume` or `checkpoint` to mistake for a run.
    _confirm_start(yes)
    if resume is None:
        _write_plan(runs_dir, run_id, plan.summary, apps=planned, mode=mode,
                    mcp_identity=mcp_identity, agent=agent, model=model, devices=devices,
                    provider=_resolve_provider(agent, model), **selection_fields,
                    **_model_optins(agent, model),
                    create_stamp=(creation.stamp() if creation else None),
                    **({"create_arm_spec": creation.spec} if creation else {}),
                    # Only for a memory run, so every other plan.json keeps its shape.
                    **({"memory_arm": memory.as_dict()} if memory is not None else {}),
                    # Likewise drift (QUA-3492): only on a drift run; a resume reads it.
                    **({"drift": list(drift)} if drift else {}),
                    # Likewise the system-prompt addendum: the text itself, so a
                    # resume runs the same treatment, and its sha256.
                    **({"system_addendum": {"text": system_addendum,
                                            "sha256": _addendum_sha256(system_addendum)}}
                       if system_addendum else {}))

    segment, log = 0, None
    if resume is not None:
        # Only now, past the last chance to abort: an interrupted episode is evidence
        # and moving it is a side effect the user did not ask for until they said yes.
        moved = _checkpoint.discard_orphans(runs_dir, run_id, state.orphans)
        try:
            segment = _checkpoint.next_segment(runs_dir, run_id)
        except _checkpoint.CheckpointError as exc:
            # It refuses rather than replace a plan it could not read or could not
            # write. That is a stop, not a traceback: the run is intact on disk.
            raise click.ClickException(str(exc)) from exc
        log = ScheduleLog(_checkpoint.run_meta_dir(runs_dir, run_id) / "schedule.jsonl")
        log.write("resume", run_id=run_id, segment=segment, host=socket.gethostname(),
                  devices=devices, done=len(state.done_keys), remaining=len(plan.units),
                  discarded=len(moved), excluded=len(state.excluded))
    _SEGMENT_STARTED.update(run_id=run_id, segment=segment)
    # The launcher's copy of the same rule: it runs the hook on the host only for a
    # segment this line says started (QUA-2847).
    _write_run_id_file(run_id_file, run_id, started_segment=segment)

    out: list[RunResult] = []
    policy = credit_policy or Checkpoint()
    # Only events observed from here on count: a run id can span sittings, and the
    # rejection that stopped the previous one is still in rate_limit.json.
    guard = _credit.CreditGuard(
        runs_dir=runs_dir, run_id=run_id,
        stop_at_seven_day_pct=policy.stop_at_seven_day_pct,
        wait_for_five_hour_reset=policy.wait_for_five_hour_reset)
    cfg = LaneRun(agent=agent, model=model, mcp_server=mcp_server, runs_dir=runs_dir,
                  mcp_identity=(None if mcp_identity is _NO_IDENTITY else mcp_identity),
                  trials=trials, run_id=run_id, devices=devices, session=session,
                  console=console, plain=plain, guard=guard,
                  # The verifier reads each episode dir off result.json, which now
                  # stores it relative — it needs the runs dir to resolve against.
                  hooks=Hooks(verify=partial(_verify_episode, runs_dir=runs_dir)),
                  results=out, segment=segment, log=log, creation=creation,
                  memory=memory, drift=tuple(drift), system_addendum=system_addendum,
                  selection_id=selection_id)
    # Ctrl+C still leaves a usable result: finished episodes are already scored
    # on disk, so print the board over whatever completed.
    finished = False
    try:
        await run_lanes(plan, cfg)
        finished = True
    finally:
        if out:
            _print_run_footer(out, runs_dir)
        # The board is the run id's audit trail, not this sitting's: a resume rewrites
        # it over every segment's results (all already on disk) so it still shows the
        # whole run, exactly as `show --run` reads it.
        rows = out if resume is None else _lb.load_results(runs_dir, run_id=run_id)
        if rows:
            _write_board(runs_dir, run_id, rows)
        # The board is written on a credit stop too: a stopped sweep is a partial one,
        # and its completed episodes are as quotable as any other.
        if guard.decision is not None:
            done, left = _run_progress(runs_dir, run_id)
            guard.write_stop(done=done, remaining=left)
        # The episode view beside board.json (QUA-2823) at every segment end — a sitting
        # that ran to the end or a credit stop (after stop.json, so the view badges the
        # run "in progress · stopped: <reason>", QUA-2840); not on Ctrl+C. Best effort.
        if rows and (finished or guard.decision is not None):
            _write_run_view(runs_dir, run_id)
        console.print(f"\n[dim]run id {run_id} · board: "
                      f"qualgent-bench show --agent {agent} --mode {mode} --run {run_id}[/]")
    if guard.decision is not None:
        raise _credit.RunStopped(guard, out)
    return out


def _stdin_is_a_terminal() -> bool:
    try:
        return bool(sys.stdin is not None and sys.stdin.isatty())
    except ValueError:      # stdin closed out from under us
        return False


def _confirm_start(yes: bool) -> None:
    """The last gate before a fresh run or a resume spends money: `--yes`, or a
    person answering `Continue?` at a terminal. Nothing else is consent.

    Without a terminal (a pipe, CI, a coding agent's shell, `< /dev/null`) this used
    to skip the question and START — so `echo n | qualgent-bench run ...`, meant as a
    plan preview, launched a paid board (QUA-2798). There is nobody to ask, and bytes
    on a pipe are not an answer, so it refuses whatever stdin holds. The plan panel
    has already printed, which makes the refused run the dry preview.
    """
    if yes:
        return
    if not _stdin_is_a_terminal():
        raise click.ClickException(
            "Not started: no terminal to answer `Continue?` on (stdin is not a tty), and "
            "a piped answer is not consent. Nothing was launched; the plan above is a "
            "preview only.\n"
            "  Re-run with --yes to start it. To preview a config's plan without "
            "booting anything: qualgent-bench preflight CONFIG --plan")
    # EOF or Ctrl+C at the prompt raises click.Abort too: declined, never a start.
    if not click.confirm("Continue?", default=True):
        raise click.Abort()


#: The run-id file's second line once the segment has started (`started <segment>`).
RUN_ID_FILE_STARTED = "started"


def _write_run_id_file(path: Path | None, run_id: str,
                       started_segment: int | None = None) -> None:
    """Publish the run id for whoever launched this process — the launcher loop.

    One bare line, because the reader is `scripts/launch.py`, which is stdlib-only and
    parses nothing. Written the moment the id exists rather than at the end: the whole
    point is to know it for a run that stops early, and a run that stops early is the
    only kind that gets resumed.

    Written again with `started_segment` once the segment has started (past the
    `Continue?` and the empty-plan exits, where `run` would run its own hook): a second
    line `started <segment>`. The launcher runs the segment-end hook only when it is
    there, so it skips the same never-started segments `run` does (QUA-2847).

    Best effort. The id is also printed and stored in plan.json, so a launcher-side
    path that turns out to be unwritable is worth a warning, never a dead sweep.
    """
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(run_id + "\n" + (f"{RUN_ID_FILE_STARTED} {started_segment}\n"
                                         if started_segment is not None else ""))
    except OSError as exc:
        logger.warning("run id not written to %s: %s", path, exc)


def _run_progress(runs_dir: Path, run_id: str) -> tuple[int | None, int | None]:
    """(units finished, units still owed) for a run id, straight off disk.

    Read from the plan and the results rather than from this sitting's counters,
    because that is the number the launcher and the person picking the checkpoint up
    care about: how much of the RUN is left, not how much of this sitting ran.
    """
    try:
        planned = len(_checkpoint.load_plan(runs_dir, run_id).units)
    except _checkpoint.CheckpointError:
        return None, None
    done = len(_checkpoint.state(runs_dir, run_id).done_keys)
    return done, max(0, planned - done)


#: The config `scripts/launch.py` is invoked with in the README, the Makefile and
#: every doc — the name to put in a banner somebody will paste.
LAUNCHER_CONFIG = "bench.config.yaml"


def _resume_lines(run_id: str, *, runs_dir: Path | None = None,
                  suffix: str = "") -> list[str]:
    """How to finish `run_id`, launcher first.

    `scripts/launch.py` is what boots the AVDs and runs the image, so it is the only
    resume command somebody who was handed a bundle can use as-is. The bare harness
    form below it assumes emulators already booted and wired to adb — true for
    whoever ran the first segment, false for whoever receives it, which is exactly
    the reader these banners are written for.
    """
    bare = f"qualgent-bench run --resume {run_id}"
    if runs_dir is not None and not _is_default_runs_dir(runs_dir):
        bare += f" --runs-dir {runs_dir}"
    return [f"  python3 scripts/launch.py {LAUNCHER_CONFIG} --resume {run_id}{suffix}",
            f"[dim]  or, with emulators you booted yourself: {bare}[/]"]


def _is_default_runs_dir(runs_dir: Path | str) -> bool:
    try:
        return Path(runs_dir).expanduser().resolve() == default_runs_dir().resolve()
    except OSError:
        return False


def _gate_runs_dir(runs_dir: Path, allowed: bool) -> None:
    """Refuse a runs dir whose episodes would hand the agent this repo's CLAUDE.md
    (or any other instruction file) as start-up context (QUA-2778). Checked before a
    device or an agent is probed; episode_runner re-checks every workspace."""
    problems = runs_dir_problems(runs_dir)
    if not problems:
        return
    if allowed:
        # Visible to the per-episode check in episode_runner without threading a
        # flag through the lanes.
        os.environ[ALLOW_RUNS_IN_REPO_ENV] = "1"
        console.print("[yellow]--allow-runs-in-repo: the agent will read instruction "
                      "files as context — this board is contaminated.[/]\n"
                      + "\n".join(f"  • {p}" for p in problems))
        return
    legacy = ""
    if Path(runs_dir).expanduser().resolve().name == "runs":
        legacy = (f"\n  To finish a run that started under ./runs, move the tree first "
                  f"(artifact paths are relative to it):\n"
                  f"    mkdir -p {default_runs_dir().parent} && mv {runs_dir} "
                  f"{DEFAULT_RUNS_DIR_DISPLAY}")
    raise click.ClickException(
        f"refusing --runs-dir {runs_dir}: every agent's cwd is "
        f"<runs_dir>/<task>/<run>/workspace, and claude-code / codex-cli load "
        f"instruction files from that directory's ancestors as context:\n"
        + "\n".join(f"  • {p}" for p in problems)
        + f"\n  Use the default ({DEFAULT_RUNS_DIR_DISPLAY}) or a --runs-dir with no "
          f"CLAUDE.md / AGENTS.md above it. --allow-runs-in-repo runs anyway, "
          f"contaminated.{legacy}")


def _stop_panel(decision: "_credit.StopDecision", runs_dir: Path, run_id: str):
    """What to do next, printed under the board when the credit guard stopped a run.

    A five-hour stop is a wait; a seven-day stop is a hand-off. Saying so here is the
    difference between a user re-running in ten minutes and one exporting a bundle.
    """
    from .scheduler import fmt_duration

    lines = [f"[bold]Stopped: {decision.message}[/]"]
    if decision.reason == _credit.REASON_FIVE_HOUR:
        resume_after = decision.payload.get("resume_after")
        wait = max(0.0, float(resume_after) - time.time()) if resume_after else 0.0
        lines += [
            f"The five-hour window reopens in about {fmt_duration(wait)}."
            if wait else "The five-hour window reopens shortly.",
            "",
            *_resume_lines(run_id, suffix="   (after the reset)"),
        ]
    else:
        lines += [
            "The seven-day window does not reopen for days — export the checkpoint and",
            "let someone running on their own account finish it.",
            "",
            f"  qualgent-bench checkpoint export {run_id}",
            "",
            "[dim]then, on the machine that will finish it:[/]",
            "  qualgent-bench checkpoint import <bundle> --runs-dir <its runs_dir>",
            *_resume_lines(run_id),
        ]
    lines += ["", f"[dim]{_credit.stop_path(runs_dir, run_id)} · exit {_credit.EXIT_STOPPED}[/]"]
    return Panel("\n".join(lines), title="run stopped — resumable", border_style="yellow")


def _check_resume_environment(resume: "_checkpoint.ResumePlan", apps: list[dict],
                              plan, mode: str, force: bool,
                              mcp_identity=_NO_IDENTITY,
                              create_stamp: dict | None = None) -> None:
    """Refuse a resume whose environment moved under it — a different harness build,
    image, spec or APK measures a different thing, and blending the two under one run
    id makes the board unreadable. Only the apps with work left are compared: the ones
    already finished are not going to be re-run, whatever their specs say now.

    The MCP server is part of it (QUA-2806): a resume against a server whose name,
    version, app-source mode, instructions or tools changed — or with the arm switched,
    since `--mcp-server` is not taken from the plan — is refused like any other change.
    A plan written before the server was stamped cannot be compared and says so.
    """
    current = _environment_now([s for s in apps if s["app"]["id"] in plan.apks], mode,
                               mcp_identity, create_stamp)
    if "mcp_server" not in resume.environment and "mcp_server" in current:
        console.print("[yellow]This run's plan predates MCP server stamping (QUA-2806): "
                      "the server cannot be compared with the one it was planned "
                      "against.[/]")
    diffs = _checkpoint.compatibility(resume.environment, current)
    if not diffs:
        return
    listed = "\n".join(f"    • {d}" for d in diffs)
    if not force:
        raise click.ClickException(
            f"Run {resume.run_id} was planned against a different environment:\n{listed}\n\n"
            f"  Resuming would put two different benchmarks under one run id. Restore\n"
            f"  the environment it was planned in, or pass --force-resume to accept it.")
    console.print(f"[yellow]--force-resume: continuing across an environment change[/]\n{listed}")


def _resume_line(run_id: str, resume: "_checkpoint.ResumePlan",
                 state: "_checkpoint.CheckpointState", plan) -> str:
    """One line of what the resume found, before the plan panel repeats the ETA."""
    parts = [f"{len(state.done_keys)} of {len(resume.units)} units already complete",
             f"{len(plan.units)} to run"]
    if state.orphans:
        parts.append(f"{len(state.orphans)} interrupted episode(s) to discard")
    if state.excluded:
        parts.append(f"{len(state.excluded)} excluded attempt(s) to re-run")
    return (f"[bold]Resuming {run_id}[/] · segment {resume.segment + 1} · "
            + " · ".join(parts))


async def _resolve_devices(session, device: str | None, devices: list[str] | None,
                           lanes: int | None) -> list[str]:
    """--devices a,b,c | --devices auto (every ready emulator) | --device x | nothing
    (the first ready emulator). --lanes caps the count. Only a NAMED serial can be a
    physical device: `auto` and the default pick emulators/simulators alone
    (`DeviceSession.bench_devices`)."""
    available = await session.available_devices()
    if devices:
        if devices == ["auto"]:
            chosen = [d for d in available if is_bench_device(d)]
        else:
            chosen = list(dict.fromkeys(devices))
            if missing := [d for d in chosen if available and d not in available]:
                raise click.ClickException(
                    f"Device(s) not connected: {', '.join(missing)}. "
                    f"Available: {', '.join(available) or '(none)'}")
    elif device:
        chosen = [device]
    else:
        chosen = [d for d in available if is_bench_device(d)][:1]
    if lanes:
        chosen = chosen[:max(1, lanes)]
    return chosen


def _app_platform(spec: dict) -> str:
    """The platform an app's tasks run on — the value `bugs` stamps on every
    `BenchmarkTask.platform`, which is what `run_episode` branches on."""
    return str(spec["app"].get("platform") or "android")


async def _gate_agent_dump(devices: list[str]) -> None:
    """Refuse the board if an agent's own `uiautomator dump` does not return a view
    hierarchy on any of its devices (`preflight.check_agent_dump`, QUA-2741). QUA-2731's
    board paid for 83 episodes on a device where every agent dump was killed; the
    agent tested from screenshots, 14 completions went unscored and 41 of 46 reports
    were ungrounded, and nobody knew until the post-mortem."""
    from .preflight import check_agent_dump

    bad = []
    for serial in devices:
        result = await check_agent_dump(serial)
        if result.passed:
            console.print(f"[dim]agent dump on {serial}: {result.detail}[/]")
        else:
            bad.append(result)
    if bad:
        raise click.ClickException(
            "Cannot start the board: an agent's own `uiautomator dump` returns no view "
            "hierarchy here, so it would test from screenshots and its screen-text "
            "completions and reports could not be scored.\n\n"
            + "\n\n".join(f"  {r.name}: {r.detail}\n    {r.fix}" for r in bad))


def _print_apk_skip(app: dict) -> None:
    env_var = "QUALGENTBENCH_APK_" + str(app["id"]).upper().replace("-", "_")
    console.print(
        f"[yellow]Skipping {app.get('name', app['id'])}: no APK available.[/]\n"
        f"  This app has no published `apk:` block in its spec, so it cannot be\n"
        f"  downloaded. Either:\n"
        f"    build it:  uv run python scripts/build_app.py {app['id']}\n"
        f"    or point at one:  export {env_var}=/path/to.apk\n"
        f"  See scripts/build_app.py.")


def _run_meta_dir(runs_dir: Path, run_id: str) -> Path:
    d = _checkpoint.run_meta_dir(runs_dir, run_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _apk_sha256(app_id: str, suite: dict, mode: str) -> str | None:
    """The published sha256 of the APK this run resolves for `app_id` — the journey
    build in journey mode (journey-only defects live there), the hunt build otherwise.
    `None` when the resolved APK has no published hash (a local `dist/` build or a
    QUALGENTBENCH_APK_* override); a resume then cannot prove both machines ran the
    same bytes, which is exactly what the compatibility check should say."""
    if mode in ("journey", "create"):
        from . import journey as _journey
        jmeta = _journey.apk_meta(app_id) or {}
        if jmeta.get("sha256"):
            return str(jmeta["sha256"])
    sha = ((suite or {}).get("apk") or {}).get("sha256")
    return str(sha) if sha else None


def _environment_now(apps: list[dict], mode: str, mcp_identity=_NO_IDENTITY,
                     create_stamp: dict | None = None) -> dict:
    """What this machine would run `apps` against, right now: harness version, image
    digest, and per app the spec hash and the APK hash — and, when `mcp_identity` is
    given (None = the bare arm), which MCP server (`mcp_server`, QUA-2806).

    One function for both sides of the resume check — the value written into plan.json
    and the value compared against it later. Two readers would be free to drift, and a
    drift here reads as an environment change that never happened.
    """
    suites = [s for s in (apps or []) if (s.get("app") or {}).get("id")]
    ids = [str(s["app"]["id"]) for s in suites]
    spec_extra = None
    if mode in ("journey", "all", "create"):
        from . import journey as _journey
        # Journey units and their oracles come from the test-case and truth files, not
        # from the benchmark spec, so the spec hash alone would call an edited case
        # unchanged.
        spec_extra = {app_id: {"cases": _journey.load_cases(app_id),
                               "truth": _journey.load_truth(app_id)} for app_id in ids}
    fingerprint = _checkpoint.environment_fingerprint(
        suites,
        apk_sha256={app_id: _apk_sha256(app_id, suite, mode)
                    for app_id, suite in zip(ids, suites)},
        spec_extra=spec_extra,
    )
    if mcp_identity is not _NO_IDENTITY:
        fingerprint["mcp_server"] = _checkpoint.server_stamp(mcp_identity)
    if create_stamp is not None:
        # The creation arm and the creation brief version (QUA-2856): both private
        # repos' SHAs, the template's and the guide's sha256, the tool policy, the
        # harness note's hash. A resume across any of them is a different treatment.
        fingerprint["create"] = create_stamp
    return fingerprint


def _write_plan(runs_dir: Path, run_id: str, summary: dict, *,
                apps: list[dict] | None = None, mode: str = "guided",
                mcp_identity=_NO_IDENTITY, create_stamp: dict | None = None,
                **meta) -> None:
    """The run's intent, written before the first episode. Carries an environment
    fingerprint (harness version, image digest, per-app spec + APK hashes) because a
    resume on another machine has to be able to prove it is measuring the same thing,
    and `segment` because a run id can now span more than one sitting.

    Written atomically like every other state file: a kill inside a plain `write_text`
    leaves a truncated plan, and a truncated plan is a run whose scope no longer
    exists while its finished episodes do."""
    from . import corpus as _corpus
    fingerprint = _environment_now(apps or [], mode, mcp_identity, create_stamp)
    _checkpoint.write_json(
        _run_meta_dir(runs_dir, run_id) / "plan.json",
        {"run_id": run_id, "mode": mode, "segment": 0,
         "environment": fingerprint,
         # The journey corpus this run was planned against (corpus.py): the environment
         # fingerprint above hashes parsed documents per app, this hashes the corpus
         # FILES as one — the value the printed board and every result.json carry, so
         # a reader can match them without recomputing.
         **_corpus.stamp(),
         "heldout_apps": sorted(str(s["app"]["id"]) for s in (apps or [])
                                if _corpus.is_heldout(str((s.get("app") or {}).get("id", "")))),
         **meta, **summary})


def _write_board(runs_dir: Path, run_id: str, results: list[RunResult]) -> None:
    """What the run produced, beside its plan: every episode's identity, verified
    numbers, exclusion and provenance — the board's audit trail."""
    from .failures import exclusion_reason
    rows = []
    for r in results:
        h = r.metrics.get("hybrid") or {}
        rows.append({
            "task_id": r.task_id, "task_type": r.task_type, "trial": r.trial,
            "model": r.model, "wall_time_sec": round(r.wall_time_sec),
            "excluded": exclusion_reason(r.metrics) or None,
            "f1": h.get("f1", r.metrics.get("f1")),
            "fp_rate": h.get("fp_rate"),
            "steps": h.get("steps", r.metrics.get("hook_steps")),
            "overall": h.get("overall", r.metrics.get("overall")),
            "total_tokens": r.metrics.get("total_tokens"),
            "provenance": r.provenance,
            # Relative to the runs dir, like result.json — board.json travels with
            # the run dir, so an absolute path here would be dead on arrival.
            "artifact_dir": r.artifact_dir,
        })
    from . import corpus as _corpus
    # The subset this run covered, as its plan names it (QUA-3952). Absent on a full run.
    plan = _checkpoint._read_json(_run_meta_dir(runs_dir, run_id) / "plan.json") or {}
    _checkpoint.write_json(
        _run_meta_dir(runs_dir, run_id) / "board.json",
        {"run_id": run_id,
         **_corpus.stamp(),
         **{k: plan[k] for k in ("selection_id", "selection_filter") if k in plan},
         # The printed Bug-hunt table's numbers as data, one row per
         # (agent, model, condition) — the plotting-ready summary.
         "summary": _lb.hunt_summary(results),
         "journey_summary": __import__("qualgentbench.journey", fromlist=["summary"]).summary(results),
         "create_summary": __import__("qualgentbench.create.runner",
                                      fromlist=["summary"]).summary(results),
         "episodes": rows,
         "actual_wall_sec": round(sum(r.wall_time_sec for r in results))})


def _print_run_footer(results: list[RunResult], runs_dir: Path) -> None:
    """Print run cost and validity — a reader needs to know an episode is not
    quotable before reading the board, not by digging through result.json."""
    if not results:
        return
    wall = sum(r.wall_time_sec or 0 for r in results)
    cost = sum(r.metrics.get("cost_usd") or 0 for r in results)
    # Episodes whose usage never reached the harness have no cost at all. A total that
    # silently drops them reads as the whole bill, which is how a $0.00 board once
    # read as "this agent is free" — name them instead (pricing.COST_UNAVAILABLE).
    unpriced = sum(1 for r in results if r.metrics.get("cost_usd") is None)
    # Journey episodes are scored on their own terms (a truncated one is a
    # non-completion, not an unquotable result); only hunt/guided episodes feed the
    # "incomplete coverage" count below.
    journey = [r for r in results if r.task_type == "journey_case"]
    if journey:
        scored = [r for r in journey if r.metrics.get("completed") is not None]
        done = sum(1 for r in scored if r.metrics.get("completed"))
        cut = sum(1 for r in journey if r.metrics.get("truncated"))
        unscored = len(journey) - len(scored)
        # Completion goes unscored two ways now: a screen-text oracle (provable only
        # from the agent's own device text) and a db/content oracle the harness could
        # not evaluate. The second one is a harness fault, so name it separately —
        # reading it as "the agent was fine" is how verdict-only completion got
        # published once.
        # A blocked version's oracle is skipped on purpose (BLOCKED_ORACLE_SKIP): not
        # a harness fault, so not counted as one.
        dead_oracle = sum(1 for r in journey
                          if r.metrics.get("completed") is None and not r.metrics.get("blocking")
                          and (r.metrics.get("oracle") or {}).get("mode") in ("db", "content"))
        why = (f"{dead_oracle} oracle not evaluated" if dead_oracle == unscored
               else f"{dead_oracle} oracle not evaluated, {unscored - dead_oracle} screen-text oracle")
        console.print(f"[dim]journey: {done}/{len(scored)} completed"
                      f"{f' · {cut} truncated (scored as not completed)' if cut else ''}"
                      f"{f' · {unscored} completion unscored ({why})' if unscored else ''}[/]")
    # Creation episodes (QUA-2856) carry their own validity flags, and `passed` is
    # exactly "a valid case": the footer reads the SAME flags rather than a call-count
    # rule of its own, so the two can never disagree (QUA-2609: an episode once read
    # `passed: true` while this footer called it not quotable).
    creates = [r for r in results if r.task_type == "create_case"]
    if creates:
        valid = sum(1 for r in creates if r.metrics.get("valid_case"))
        flags: dict[str, int] = {}
        for r in creates:
            for f in r.metrics.get("validity_flags") or []:
                flags[f] = flags.get(f, 0) + 1
        console.print(f"[dim]create: {valid}/{len(creates)} valid authored case(s)"
                      + (" · " + ", ".join(f"{n} {f}" for f, n in sorted(flags.items()))
                         if flags else "") + "[/]")
    n_total = len(results)
    results = [r for r in results if r.task_type != "create_case"]
    trunc = sum(1 for r in results
                if r.task_type != "journey_case"
                and r.metrics.get("truncated") and (r.metrics.get("coverage") or 0) < 1.0)
    # Journey truncations are deliberately NOT in `trunc` — a journey episode that ran out
    # of steps is a SCORE (not completed, every seeded bug missed), not an unquotable
    # episode — but the all-clear below must not then claim "no truncation" (QUA-2744).
    journey_cut = sum(1 for r in results
                      if r.task_type == "journey_case" and r.metrics.get("truncated"))
    # Named by whichever branch below prints. With a hunt truncation (or any other
    # unquotable episode) on the same board, the `Not quotable` line used to be all the
    # footer said, and the journey cut went unnamed: a footer never drops a count.
    cut_note = (f"{journey_cut} journey episode(s) ran out of steps, truncated and "
                f"scored as not completed, above")
    # Hunt records `device_actions`, guided records `device_tool_calls` — read
    # whichever exists, or every guided episode looks dead.
    dead = sum(1 for r in results
               if (r.metrics.get("device_actions")
                   if r.metrics.get("device_actions") is not None
                   else r.metrics.get("device_tool_calls") or 0) < 5)
    off = sum(1 for r in results if r.metrics.get("off_app"))
    # Killed before it could report — invisible to every other check here.
    env = sum(1 for r in results if r.metrics.get("env_failure"))
    tainted = sum(1 for r in results if r.metrics.get("contaminated"))

    line = (f"[dim]{n_total} episode(s) · {int(wall // 60)}m{int(wall % 60):02d}s"
            f" · ${cost:.2f}"
            + (f" [yellow](+{unpriced} episode(s) reported no usage — cost unknown, "
               f"not $0)[/]" if unpriced else "") + "[/]")
    console.print()
    console.print(line)
    if not results:
        # A creation-only run: its validity is the `create:` line above, nothing else.
        return
    if trunc or dead or off or env or tainted:
        parts = []
        if trunc:
            parts.append(f"{trunc} truncated with incomplete coverage")
        if dead:
            parts.append(f"{dead} ended with almost no device activity")
        if off:
            parts.append(f"{off} left the app under test")
        if env:
            parts.append(f"{env} killed before reporting (agent/provider failure)")
        if tainted:
            parts.append(f"{tainted} READ THE ANSWER KEY (contaminated)")
        console.print(
            f"[yellow]Not quotable: {'; '.join(parts)}.[/] "
            f"Those episodes are not QA results — see result.json, and "
            f"`scripts/check_tier_ready.py` before publishing any number.")
        if journey_cut:
            # Not one of the unquotable episodes above: a journey truncation is a
            # score, so it is named on its own line and left out of that count.
            console.print(f"[dim]Also: {cut_note} — a score, not counted as "
                          f"unquotable[/]")
    elif journey_cut:
        # The 2026-09-22 board printed "1 truncated (scored as not completed)" and
        # "all episodes valid (no truncation ...)" two lines apart. Both counts were
        # right and the SENTENCE was wrong: `trunc` asks "is any episode unquotable",
        # which a journey truncation is not, and the all-clear then spoke for a kind of
        # truncation it had never counted. A reader skimming for the summary line reads
        # the worst outcome the journey board can produce as an all-clear.
        console.print(f"[dim]every episode is a usable QA result (no dead runs, none left "
                      f"the app) — but {cut_note}[/]")
    else:
        console.print("[dim]all episodes valid (no truncation, no dead runs, "
                      "none left the app)[/]")
    _replay_and_board(results, runs_dir)


def _replay_and_board(results, runs_dir: Path) -> None:
    """Verify each episode's reproductions, then print the hybrid board. Runs now,
    while the device and app snapshot are still fresh. Best-effort throughout —
    a replay failure never invalidates a completed run."""
    import subprocess
    root = Path(__file__).resolve().parents[2]
    dirs = []
    for r in results:
        # Only hunt episodes carry reproductions to replay; journey and guided
        # episodes are scored from their report alone.
        if getattr(r, "task_type", "") != "bug_hunt":
            continue
        d = resolve_artifact_dir(runs_dir, r)
        if d and (d / "result.json").exists():
            dirs.append(str(d))
    if not dirs:
        return

    # Each episode was already replayed as it finished. Re-run only the stale ones —
    # those verified under a different replayer — since a full pass costs real
    # device time and episodes must be comparable under one replayer.
    from .replay import replayer_fingerprint
    current = replayer_fingerprint()
    # An imported episode is a finished score whose heavy artifacts stayed on the
    # machine that ran it, so a stale fingerprint cannot be answered by re-replaying:
    # there is no app snapshot to restore and no evidence to check against, and the
    # replay would overwrite a real verdict with one derived from a device that never
    # saw the app. Its recorded verdict stands, and the board says so.
    results_only = _lb.results_only_dirs(runs_dir, results)
    stale, imported = [], []
    for d in dirs:
        rj = Path(d) / "replay.json"
        try:
            fresh = json.loads(rj.read_text()).get("replayer") == current
        except Exception:  # noqa: BLE001 — missing or unreadable means re-run it
            fresh = False
        if fresh:
            continue
        if Path(d).resolve() in results_only:
            imported.append(d)
        else:
            stale.append(d)

    local_total = len(dirs) - len(imported)
    console.print()
    for d in imported:
        logger.info("skipping re-replay of %s: imported, artifacts are not local", d)
    if imported:
        console.print(f"[dim]{len(imported)} episode(s) imported; artifacts are not "
                      f"local — keeping their recorded replay verdicts[/]")
    if not stale:
        if local_total:
            console.print(f"[dim]{local_total} episode(s) already verified by this "
                          f"replayer — nothing to re-run[/]")
    else:
        console.print(
            f"[dim]verifying {len(stale)} of {local_total} episode(s) by replaying "
            f"their reproductions — no model tokens"
            + (f" ({local_total - len(stale)} already current)" if len(stale) < local_total
               else " (replayer changed mid-run — re-deriving)") + "[/]")
    for d in stale:
        try:
            cmd = [sys.executable, str(root / "scripts" / "replay_findings.py"), d]
            # Replay on the device the episode ran on, not the script's default —
            # which would silently replay a parallel run's episodes elsewhere.
            try:
                serial = (json.loads((Path(d) / "result.json").read_text())
                          .get("metrics", {}).get("device_serial"))
            except Exception:  # noqa: BLE001
                serial = None
            if serial:
                cmd += ["--device", str(serial)]
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=_REPLAY_TIMEOUT_SEC)
            if proc.returncode != 0:
                # A crashed replay must be LOUD: a swallowed traceback once hid a
                # KeyError for two whole runs while episodes scored trust-0.
                tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
                console.print(f"[red]replay failed[/] for {Path(d).name} "
                              f"(exit {proc.returncode}): " + " | ".join(tail))
                logger.error("replay subprocess failed for %s (exit %s): %s",
                             d, proc.returncode, "\n".join(tail))
        except Exception as exc:  # noqa: BLE001 — verification never fails a run
            logger.warning("replay failed for %s: %s", d, exc)

def _run_replay_with_status(root: Path, run_dir: Path, app: str,
                            total: int | None = None,
                            device: str | None = None,
                            progress=None) -> None:
    """Replay one episode's reproductions, showing how many are done by counting
    replay_findings.py's one-line-per-claim output. The spinner ticks on its own,
    so a claim that takes minutes doesn't look like a hang. With `progress`, the
    text goes to that callback (a lane board row) instead of a spinner."""
    import threading
    from contextlib import nullcontext

    cmd = [sys.executable, str(root / "scripts" / "replay_findings.py"), str(run_dir)]
    if device:
        cmd += ["--device", device]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, bufsize=1)
    done = {"n": 0}
    err_tail: list[str] = []

    def _read() -> None:
        for line in proc.stdout or ():
            if "→" in line:            # one per replayed reproduction
                done["n"] += 1

    def _read_err() -> None:
        # Keep the last lines only — enough to name a crash without buffering a log.
        for line in proc.stderr or ():
            err_tail.append(line.rstrip())
            del err_tail[:-5]

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    err_reader = threading.Thread(target=_read_err, daemon=True)
    err_reader.start()

    started = time.monotonic()
    of = f"/{total}" if total else ""
    spinner = console.status("", spinner="dots") if progress is None else nullcontext()
    with spinner as status:
        while proc.poll() is None:
            elapsed = int(time.monotonic() - started)
            text = f"{done['n']}{of} reproductions · {elapsed // 60}m{elapsed % 60:02d}s"
            if progress is not None:
                progress(text)
            else:
                status.update(f"verifying {app} · {text}")
            time.sleep(0.5)
            if elapsed > _REPLAY_TIMEOUT_SEC:
                proc.kill()
                raise TimeoutError(
                    f"replay exceeded {_REPLAY_TIMEOUT_SEC // 60} minutes")
    reader.join(timeout=2)
    err_reader.join(timeout=2)
    if proc.returncode != 0:
        # A crashed replay must be LOUD — a swallowed KeyError once cost two runs
        # their verification while the episodes quietly scored trust-0.
        raise RuntimeError(f"replay subprocess exited {proc.returncode}: "
                           + (" | ".join(err_tail[-3:]) or "no stderr"))


def _verify_episode(result: RunResult, progress=None, *,
                    runs_dir: Path) -> tuple[str, list[str]]:
    """Replay one episode's reproductions while the device state is still fresh and
    write the verified score back. Returns (status text, detail lines) for the
    caller to print. An unverifiable claim only lowers recall — excluding the
    episode would reward deleting the evidence, so exclusion is for non-results only."""

    from .failures import exclusion_reason
    from .hybrid_score import combine
    from .replay_score import score as replay_score

    root = Path(__file__).resolve().parents[2]
    run_dir = resolve_artifact_dir(runs_dir, result)
    if run_dir is None or not (run_dir / "result.json").exists():
        return "", []
    m = result.metrics or {}
    app = m.get("app_id", "?")
    name = f"{app} · {m.get('condition') or '?'}"

    # Same exclusion predicate the board and `show` use, so terminal and board agree.
    # A generic `failure_reason` is NOT an exclusion — a claimed-but-unexercised
    # defect is a QA result. Only non-results leave the board.
    reason = exclusion_reason(m)
    try:
        _run_replay_with_status(root, run_dir, app,
                                len(m.get('repro_claims') or []) or None,
                                device=m.get("device_serial"), progress=progress)
    except Exception as exc:  # noqa: BLE001 — verification never fails a run
        # LOUD but non-fatal: the episode falls back to key-only scoring with
        # trust 0 (visible on the board), never to exclusion — excluding a valid
        # QA result over a replayer crash would reward losing the evidence.
        console.print(f"[red]verification failed[/] for {name}: {exc}")
        logger.error("replay failed for %s: %s", run_dir, exc)

    rj = run_dir / "replay.json"
    rs, unver, detail = None, 0, []
    features, derived = [], {}
    try:
        from .bugs import load_suite
        from . import corpus
        spec = corpus.spec_path(app)
        features = load_suite(spec)["exploration"]["features"]
        truth_seen = False
        for tp in (corpus.stability_truth_path(t, app) for t in ALL_TIERS):
            if tp.exists():
                truth_seen = True
                for a, rows in json.loads(tp.read_text()).items():
                    if a == app:
                        derived.update({r["area"]: r["derived"] for r in rows})
        if rj.exists():
            res = json.loads(rj.read_text()).get("results") or []
            rs = replay_score(features, res,
                              {r.get("area"): r.get("claimed") for r in res}, derived)
            seeded_areas = {f.get("id") for f in features if str(f.get("state")) == "broken"}
            for r in res:
                if (r.get("claimed") == "deviates"
                        and r.get("classification") == "unreplayable"
                        and r.get("area") in seeded_areas
                        and derived.get(r.get("area")) == "broken"):
                    unver += 1
                    detail.append((r.get("area"),
                                   (r.get("seeded_on") or {}).get("detail", "")[:50]))
    except Exception as exc:  # noqa: BLE001
        reason = reason or f"scoring error: {exc}"[:40]

    h = combine(features, {**m, "condition": m.get("condition")}, rs, unver, detail)

    # `excluded` is only for non-results; a weak reproduction stays on the board,
    # already penalised through recall.
    excluded = bool(reason)
    if not excluded:
        if not derived:
            # Without derived truth `unver` is always 0 — a missing key must not
            # read as VERIFIED, so say what is missing instead.
            status = ("[yellow]UNSCORED[/] — no derived truth for this app; run "
                      "`scripts/derive_truth.py --tier <tier>`")
        elif not rj.exists():
            status = "[yellow]PARTIAL[/] — no reproductions could be replayed"
        elif unver:
            status = (f"[yellow]PARTIAL[/] — {unver} claimed defect(s) unverifiable "
                      f"(already deducted from recall)")
        else:
            status = "[green]VERIFIED[/]"
    else:
        status = f"[red]EXCLUDED[/] — {reason} (not a QA result)"

    result.metrics["hybrid"] = h.as_dict()
    result.metrics["hybrid"]["excluded"] = excluded
    try:
        rp = run_dir / "result.json"
        on_disk = json.loads(rp.read_text())
        on_disk.setdefault("metrics", {})["hybrid"] = result.metrics["hybrid"]
        rp.write_text(json.dumps(on_disk, indent=2))
    except Exception as exc:  # noqa: BLE001 — recording must not fail a run
        logger.warning("could not persist verified score for %s: %s", name, exc)

    return status, [f"[red]✗[/] {area}: {why}" for area, why in detail]


def _case_filter_options(fn):
    """The case filters `run` and `list-cases` share (QUA-3952, docs/selections.md)."""
    for option in reversed((
        click.option("--selection", default=None, metavar="NAME",
                     help="Journey mode only: run the cases of a named selection "
                          "(data/selections/NAME.yaml). All case filters combine: a case "
                          "runs when it passes every one that is given."),
        click.option("--case-difficulty", multiple=True, metavar="D1..D4[,...]",
                     help="Journey mode only: run the cases with one of these difficulty "
                          "labels, e.g. `--case-difficulty D3,D4`."),
        click.option("--tag", "tags", multiple=True, metavar="TAG[,TAG...]",
                     help="Journey mode only: run the cases that have at least one of these "
                          "tags, e.g. `--tag long,persistence`."),
        click.option("--defect-type", "defect_type", multiple=True, metavar="TYPE[,TYPE...]",
                     help="Journey mode only: run the cases that seed at least one defect of "
                          "these types, e.g. `--defect-type side-effect,derived-value` "
                          "(docs/defect-classes.md)."),
        click.option("--cases-file", default=None,
                     type=click.Path(dir_okay=False, path_type=Path),
                     help="Journey mode only: run the cases listed in this file, one id per "
                          "line; `#` starts a comment."),
    )):
        fn = option(fn)
    return fn


# `run` is the primary name — this IS the benchmark, not a reporting command.
@main.command("run")
@click.option("--models", default=None,
              help="Comma-separated model ids to rank. Defaults to the agent's list.")
@click.option("--agent", default="native", type=click.Choice(list(ADAPTER_REGISTRY)),
              show_default=True)
@click.option("--app", "app_filter", default=None,
              help="Only run these app id(s), comma-separated (e.g. 'easynotes'). "
                   "Default: all registered apps.")
@click.option("--tier", "tier_filter", default=None,
              help="Run every app in one or more tiers, comma-separated — `--tier easy` "
                   "is the whole easy-tier board, `--tier easy,medium` is both ready "
                   "tiers in one command.")
@click.option("--case", "case_filter", multiple=True, metavar="ID[,ID...]",
              help="Journey mode only: run only these test case id(s) instead of every "
                   "case of every selected app. Repeatable and comma-separated "
                   "(`--case cal-create-event --case anki-create-deck,tasks-complete-parent`). "
                   "Both versions of each case are run, so a case never arrives without its "
                   "seeded arm. An unknown id is refused before anything boots.")
@_case_filter_options
@click.option("--mode", type=click.Choice(["guided", "hunt", "journey", "all", "create"]),
              default="guided", show_default=True,
              help="guided = the per-skill tasks (core leaderboard) on the hunt build; "
                   "hunt = the optional open-ended autonomous-QA showcase; journey = one "
                   "test case per episode, clean and seeded, on the journey build; all = "
                   "hunt, guided and journey in one run (reported separately), refused for "
                   "an app whose journey build is not its hunt build; create = CreateBench "
                   "v2: the agent AUTHORS one test case per case brief on the clean journey "
                   "build, through QualGent-MCP (needs --agent codex-cli or claude-code, --mcp-server and "
                   "a creation arm: --qualgent-mcp/--devloop or `create_arm:` in --config).")
@click.option("--config", "config_path", default=None,
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Take agent/model/scope/devices from this config file "
                   "(see bench.config.example.yaml). --devices/--lanes/--plain still apply.")
@click.option("--yes", "-y", is_flag=True,
              help="Start without asking to confirm the plan and ETA. Required when "
                   "stdin is not a terminal (CI, a pipe, an agent's shell): without it "
                   "such a run prints the plan and exits 1 without starting, whatever "
                   "is piped in.")
@click.option("--devices", default=None,
              help="Run episodes in parallel over these adb serials (comma-separated), "
                   "or `auto` for every ready device. One lane per device.")
@click.option("--lanes", default=None, type=int,
              help="Use at most this many of the devices.")
@click.option("--plain", is_flag=True,
              help="One line per event, no live table — for logs and CI. "
                   "(Automatic when output is not a terminal; QGB_PLAIN_OUTPUT=1 also works.)")
@click.option("--device", default=None,
              help="Pin this run to a specific device serial (e.g. 'emulator-5554' or a "
                   "cloud '127.0.0.1:<port>' tunnel). Default: first available. Used by the "
                   "parallel fan-out to give each worker its own device.")
@click.option("--trials", default=1, show_default=True, type=int)
@click.option("--mcp-server", default=None, envvar="QGB_MCP_SERVER",
              help="MCP server URL giving the agent device tools. Omit to run the agent "
                   "bare, driving the device through adb itself.")
@click.option("--runs-dir", default=None,
              help="Where episodes land. Default: the config's runs_dir, else "
                   f"{DEFAULT_RUNS_DIR_DISPLAY}. Refused inside the repository, or "
                   "under any directory holding an agent instruction file (CLAUDE.md, "
                   "AGENTS.md, ...): the agent would read it as context.")
@click.option("--allow-runs-in-repo", is_flag=True, envvar=ALLOW_RUNS_IN_REPO_ENV,
              help="Run anyway with a --runs-dir that fails that check. The agent then "
                   "starts with the repo's CLAUDE.md (defect ids and mechanisms) in "
                   "context, so the board is contaminated — harness debugging only.")
@click.option("--resume", "resume_run_id", default=None, metavar="RUN_ID",
              help="Continue an interrupted run instead of starting one: takes the "
                   "agent, model, mode, trials and the frozen unit list from that "
                   "run's plan.json, skips the units it already finished, discards "
                   "its interrupted episodes, and runs on under the same run id. "
                   "Cannot be combined with the scope flags; --devices/--lanes/"
                   "--mcp-server/--runs-dir may differ from the original run.")
@click.option("--force-resume", is_flag=True,
              help="Resume even though the environment fingerprint (harness version, "
                   "image digest, spec or APK hashes) no longer matches the plan. The "
                   "run id then covers two different benchmarks — say so when quoting it.")
@click.option("--run-id-file", "run_id_file", default=None,
              type=click.Path(dir_okay=False, path_type=Path),
              help="Write this run's id to this file the moment it is known, one line; "
                   "once the segment starts, a second line `started <segment>`. The "
                   "launcher loop reads it to build `--resume <run_id>` for the next "
                   "segment and to run its segment-end hook only for a started segment, "
                   "so containerised runs must point it inside --runs-dir, where the "
                   "host can see it.")
@click.option("--stop-at-seven-day-pct", "stop_at_seven_day_pct", default=None,
              # 1-100, not 0-100: 0 reads as "off" and means "stop at 0% used", which
              # stops a healthy sweep immediately. 100 is how you say "off".
              type=click.IntRange(1, 100), envvar="QGB_STOP_AT_7D_PCT",
              help="Stop the sweep once the agent's highest WEEKLY subscription "
                   "window reaches this percentage (1-100; 100 = only when the window "
                   "is spent, which is the default) — the generic seven-day window and "
                   "any model-scoped weekly cap beside it — instead of running it to "
                   "the wall: "
                   "in-flight episodes finish, the board is written, and the run exits "
                   "75 with _runs/<run_id>/stop.json so `--resume` can finish it later "
                   "— on another machine and another account if you like. Overrides "
                   "`checkpoint.stop_at_seven_day_pct` in --config. Only claude-code on "
                   "subscription auth reports these windows; everything else ignores it.")
@click.option("--require-heldout", is_flag=True, envvar="QGB_REQUIRE_HELDOUT",
              help="Refuse to start a journey board that cannot produce a held-out "
                   "block (no split configured, or the configured directory is missing "
                   "or empty). The DEFAULT for --mode journey/all since QUA-2782; kept "
                   "so scripts that pass it keep working. Contradicts --allow-no-heldout.")
@click.option("--allow-no-heldout", is_flag=True, envvar="QGB_ALLOW_NO_HELDOUT",
              help="Run a journey board with no held-out split — public rows only, "
                   "labelled so in the plan panel and under the board. Same as "
                   "`allow_no_heldout: true` in --config. See docs/heldout.md.")
@click.option("--on-segment-end", "on_segment_end", default=None, metavar="CMD",
              help="Run CMD (through the shell, on this host) after every segment — "
                   "finished, credit-stopped or failed — once board.json and the view "
                   "are written. It gets QGB_HOOK_RUN_ID, QGB_HOOK_SEGMENT, "
                   "QGB_HOOK_RUNS_DIR, QGB_HOOK_OUTCOME (complete | stopped:<reason> | "
                   "failed:<exit>) and QGB_HOOK_STOP_JSON. Its failure or timeout is "
                   "logged and never changes this run's exit code. Overrides "
                   "`on_segment_end:` in --config; \"\" turns it off. See "
                   "docs/checkpointing.md.")
@click.option("--on-segment-end-timeout", "on_segment_end_timeout", default=None,
              type=click.IntRange(min=1), metavar="SECONDS",
              help="Kill the segment-end hook after this long (default "
                   f"{_segment_hook.DEFAULT_TIMEOUT_SEC}s). Overrides "
                   "`on_segment_end_timeout_sec:` in --config.")
@click.option("--allow-codex-login", is_flag=True,
              help="codex-cli with no CODEX_API_KEY / OPENAI_API_KEY: run on the "
                   "operator's own `codex login` (bills that ChatGPT workspace). Refused "
                   "without it since QUA-2868. Same as `allow_codex_login: true` in "
                   "--config or QGB_ALLOW_CODEX_LOGIN=1; recorded as "
                   "provenance.agent_auth=account_login.")
@click.option("--provider", default=None,
              type=click.Choice(["openai", "anthropic", "fireworks", "bedrock", "google"]),
              help="Which provider serves the model (QUA-3502): codex-cli runs on openai "
                   "or bedrock, claude-code on anthropic, fireworks or bedrock. Default: "
                   "inferred from the model id (a Fireworks slug is fireworks, a "
                   "`us.<vendor>.<model>` inference profile is bedrock), else the agent's "
                   "own. Same as `provider:` in --config or QGB_PROVIDER; recorded on "
                   "every result. An unsupported agent x provider x model is refused.")
@click.option("--allow-unverified-model", is_flag=True,
              help="codex-cli on Bedrock: run an inference profile of a vendor that has "
                   "not been verified with it (QUA-3953). Same as "
                   "`allow_unverified_model: true` in --config or "
                   "QGB_ALLOW_UNVERIFIED_MODEL=1; recorded as "
                   "provenance.unverified_model.")
@click.option("--price", default=None, metavar="IN,CACHED,OUT[,CACHE_WRITE]",
              help="USD per million tokens for the one model in --models, when it has no "
                   "row in pricing.py (a model with a row is refused). Same as `price:` "
                   "in --config; recorded as metrics.price with price_source=cli.")
@click.option("--qualgent-mcp", "create_qualgent_mcp", default=None, metavar="SRC@REF",
              help="--mode create: the QualGent-MCP checkout path or git URL, '@', and a "
                   "ref (the PRIVATE creation server; only its committed tree is used).")
@click.option("--devloop", "create_devloop", default=None, metavar="SRC@REF",
              help="--mode create: the DevLoop-MCP checkout path or git URL, '@', and a "
                   "ref (where the PRIVATE creator template is read).")
@click.option("--qualgent-tools", "create_qualgent_tools", default=None,
              help="--mode create: `template` (default), `all`, or a comma-separated "
                   "QualGent-MCP tool list the author is offered.")
@click.option("--arm-name", "create_arm_name", default=None,
              help="--mode create: the creation arm's name (manifest and board label).")
@click.option("--memory-mode", "memory_mode", default="none", show_default=True,
              type=click.Choice(["none", "static", "dynamic"]),
              help="Cross-run memory arm (QUA-3488; internal-only results): none = no "
                   "memory, the episode exactly as before; static / dynamic = render the "
                   "app's org + app memory and give it to the agent as system text "
                   "(codex-cli developer_instructions, claude-code "
                   "--append-system-prompt-file). dynamic needs --memory-snapshot.")
@click.option("--memory-budget", "memory_budget", default="small", show_default=True,
              type=click.Choice(["small", "large", "index"]),
              help="Memory budget: small ~2k tokens, large ~8k, index = a ~1k index in "
                   "the prompt plus the full files at <workspace>/memory/.")
@click.option("--memory-diff", "memory_diff", default="none", show_default=True,
              type=click.Choice(["none", "diff", "hunt"]),
              help="Add the app's `<app>.changes.md` (\"what changed since the last "
                   "build\") from the snapshot: diff = structure only, hunt = diff plus "
                   "automated-exploration findings (the snapshot carries the text).")
@click.option("--memory-snapshot", "memory_snapshot", default=None,
              type=click.Path(file_okay=False, path_type=Path),
              help="Memory root (org/<org>.md, app/<org>/<app>.md, …). Default for "
                   "static: the packaged data/memory/.")
@click.option("--memory-org", "memory_org", default=None,
              help="Org key; default: the one org whose app/<org>/<app>.md exists.")
@click.option("--memory-config", "memory_config", default=None,
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Read the memory arm from this JSON/YAML file (keys mode, budget, "
                   "diff, snapshot, org, stage) instead of the --memory-* flags — the lab writes "
                   "it root-only, so the snapshot path is not in the agent-visible argv.")
@click.option("--drift", "drift", default=None, metavar="ID[,ID...]",
              help="Journey only: drift flag ids (QUA-3490) to switch on in every episode "
                   "of an app that declares them, both versions of each case. Used by "
                   "`memory sequence` for a stage's drift. Default: no drift.")
@click.option("--system-addendum-file", "system_addendum_file", default=None,
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Append this file's text to the agent's system prompt in every "
                   "episode (codex-cli developer_instructions, claude-code "
                   "--append-system-prompt-file); never the brief. A prompt-wording "
                   "treatment: its sha256 is in plan.json and every result.json. Not "
                   "with --mode create.")
@click.option("--quality-replay", "quality_replay", default=None, metavar="RUN_DIR",
              type=click.Path(exists=True, file_okay=False, path_type=Path),
              help="Journey only: replay the valid bug reports saved under RUN_DIR from "
                   "the report alone (report quality gate G4). --agent/--models name the "
                   "replayer; no journey episode is run. Writes quality_replay.json "
                   "beside each episode. See docs/report-quality.md.")
@click.option("--quality-replay-dir", "quality_replay_dir", default=None,
              type=click.Path(file_okay=False, path_type=Path),
              help="Where replay episodes are saved. Default: RUN_DIR/quality-replay.")
@click.option("--quality-replay-plan", "quality_replay_plan", is_flag=True,
              help="Print what --quality-replay would run and the most episodes it can "
                   "take, then exit. No device, no agent.")
@click.option("--quality-replay-unit", "quality_replay_units", multiple=True, metavar="KEY",
              help="Run only this replay unit (a `key` from --quality-replay-plan "
                   "--quality-replay-json). Repeatable.")
@click.option("--quality-replay-max", "quality_replay_max", default=None,
              type=click.IntRange(min=1), metavar="N",
              help="Start at most N replay episodes, then stop.")
@click.option("--quality-replay-config", "quality_replay_config", default=None,
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Replay config JSON. Default: the packaged pin.")
@click.option("--quality-replay-json", "quality_replay_json", is_flag=True,
              help="With --quality-replay-plan: print the plan as JSON.")
@click.option("--push-sheet", is_flag=True)
@click.option("--webhook-url", default=None, envvar="QUALGENT_SHEET_WEBHOOK_URL")
@click.option("--token", default=None, envvar="QUALGENT_SHEET_TOKEN")
@click.option("--verbose", is_flag=True)
def run_benchmark(
    models: str | None,
    agent: str,
    app_filter: str | None,
    tier_filter: str | None,
    case_filter: tuple[str, ...],
    selection: str | None,
    case_difficulty: tuple[str, ...],
    tags: tuple[str, ...],
    defect_type: tuple[str, ...],
    cases_file: Path | None,
    mode: str,
    config_path: Path | None,
    yes: bool,
    devices: str | None,
    lanes: int | None,
    plain: bool,
    device: str | None,
    trials: int,
    mcp_server: str | None,
    runs_dir: str,
    allow_runs_in_repo: bool,
    resume_run_id: str | None,
    force_resume: bool,
    run_id_file: Path | None,
    stop_at_seven_day_pct: int | None,
    require_heldout: bool,
    allow_no_heldout: bool,
    on_segment_end: str | None,
    on_segment_end_timeout: int | None,
    allow_codex_login: bool,
    provider: str | None,
    allow_unverified_model: bool,
    price: str | None,
    create_qualgent_mcp: str | None,
    create_devloop: str | None,
    create_qualgent_tools: str | None,
    create_arm_name: str | None,
    memory_mode: str,
    memory_budget: str,
    memory_diff: str,
    memory_snapshot: Path | None,
    memory_org: str | None,
    memory_config: Path | None,
    drift: str | None,
    system_addendum_file: Path | None,
    quality_replay: Path | None,
    quality_replay_dir: Path | None,
    quality_replay_plan: bool,
    quality_replay_units: tuple[str, ...],
    quality_replay_max: int | None,
    quality_replay_config: Path | None,
    quality_replay_json: bool,
    push_sheet: bool,
    webhook_url: str | None,
    token: str | None,
    verbose: bool,
) -> None:
    """Run the seeded-bug benchmark.

    Runs every registered app, or a subset via --tier / --app. Needs a booted
    device and each app's prebuilt buggy APK. Pass --device to pin one serial, or
    --devices a,b,c (or `auto`) to run episodes in parallel, one lane per device.

    With --mcp-server the agent gets device tools from that server; without it the
    agent runs bare and drives the device through adb itself.
    """
    _setup_logging(verbose)
    if quality_replay is None and (quality_replay_dir or quality_replay_plan
                                   or quality_replay_units or quality_replay_max
                                   or quality_replay_config or quality_replay_json):
        raise click.UsageError("the --quality-replay-* options need --quality-replay RUN_DIR")
    if quality_replay is not None:
        if price:
            raise click.UsageError("--price does not apply to --quality-replay")
        _apply_unverified_optin(allow_unverified_model)
        _quality_replay_cmd(
            quality_replay, mode=mode, agent=agent, models=models, provider=provider,
            mcp_server=mcp_server, device=device, yes=yes, config_path=config_path,
            allow_codex_login=allow_codex_login, allow_runs_in_repo=allow_runs_in_repo,
            resume=bool(resume_run_id), replay_dir=quality_replay_dir,
            plan_only=quality_replay_plan, units=quality_replay_units,
            max_episodes=quality_replay_max, replay_config=quality_replay_config,
            as_json=quality_replay_json)
        return
    if resume_run_id:
        _reject_scope_flags_on_resume(click.get_current_context())
    from .selection import SELECTION_ID_ENV, Filters
    filters = Filters.of(selection, case_difficulty, tags, cases_file, defect_type)
    device_list = [d.strip() for d in (devices or "").split(",") if d.strip()] or None
    # The credit policy survives a resume, unlike the scope: it is about the account
    # running the sweep now, not about what the sweep is measuring.
    credit_policy = Checkpoint()
    hook_cmd, hook_timeout = on_segment_end, on_segment_end_timeout
    if config_path is not None:
        cfg = _load_config_or_exit(config_path)
        if hook_cmd is None:
            hook_cmd = cfg.on_segment_end
        hook_timeout = hook_timeout or cfg.on_segment_end_timeout_sec
        _load_env_file(cfg, config_path.parent)
        _apply_heldout_dir(cfg, config_path.parent)
        allow_no_heldout = allow_no_heldout or cfg.allow_no_heldout
        allow_codex_login = allow_codex_login or cfg.allow_codex_login
        provider = provider or cfg.provider
        allow_unverified_model = allow_unverified_model or cfg.allow_unverified_model
        price = price or cfg.price
        if not resume_run_id:
            # On a resume the scope is the plan's, so the file's scope is ignored —
            # the launcher passes the same --config on every iteration of its loop.
            agent, models, mode, trials = cfg.agent, cfg.model, cfg.scope.mode, cfg.scope.trials
            tier_filter = ",".join(cfg.scope.tiers) or None
            app_filter = ",".join(cfg.scope.apps) or None
            case_filter = case_filter or tuple(cfg.scope.cases)
            filters = _config_filters(cfg.scope, config_path.parent, filters)
            if agent not in ADAPTER_REGISTRY:
                raise click.ClickException(
                    f"unknown agent {agent!r} in {config_path}; one of "
                    f"{', '.join(sorted(ADAPTER_REGISTRY))}")
        # Explicit flags win over the file — the launcher uses them to point the
        # container at its own mounts and at the host's MCP server.
        mcp_server = mcp_server or cfg.mcp_server
        runs_dir = runs_dir or cfg.runs_dir
        device_list = device_list or cfg.devices.serials or None
        lanes = lanes or cfg.devices.max_lanes
        credit_policy = cfg.checkpoint
    runs_path = resolve_runs_dir(runs_dir)
    _gate_runs_dir(runs_path, allow_runs_in_repo)
    hook_cmd = _gate_segment_hook(hook_cmd, runs_path)
    resume_plan = None
    if resume_run_id:
        # Read the plan here, not deep in the run: a bad run id or a runs dir pointing
        # somewhere else should fail in a second, and everything downstream (preflight
        # included) has to see the agent and model the run actually used.
        try:
            resume_plan = _checkpoint.load_plan(runs_path, resume_run_id)
        except _checkpoint.CheckpointError as exc:
            raise click.ClickException(str(exc)) from exc
        agent, mode, trials = resume_plan.agent or agent, resume_plan.mode, resume_plan.trials
        models = resume_plan.model
        # The provider is part of what the run measures, like the model: a resume runs
        # on the plan's, and a different one asked for now is a contradiction.
        planned_provider = resume_plan.raw.get("provider")
        if provider and planned_provider and provider != planned_provider:
            raise click.ClickException(
                f"--provider {provider} contradicts the run's plan (provider "
                f"{planned_provider}); drop it to resume, or start a new run.")
        provider = planned_provider or provider
        if agent not in ADAPTER_REGISTRY:
            raise click.ClickException(
                f"{resume_plan.path} names agent {agent!r}, which this harness does not "
                f"have; one of {', '.join(sorted(ADAPTER_REGISTRY))}")
    if stop_at_seven_day_pct is not None:
        # Flag and env beat the file: the launcher passes the same --config on every
        # iteration of its loop and needs a way to tighten the budget without editing it.
        credit_policy = credit_policy.model_copy(
            update={"stop_at_seven_day_pct": stop_at_seven_day_pct})
    _gate_unready_tiers(tier_filter, app_filter, mode)
    _gate_case_filter(case_filter, mode)
    _gate_filters(filters, mode)
    named_scope = mode == "journey" and os.environ.get(SELECTION_ID_ENV)
    if (case_filter or filters or named_scope) and not resume_run_id:
        # Validated HERE, before the agent and the device are probed: a typo'd case id
        # should cost a second, and on a machine with no emulator attached it would
        # otherwise surface as "No device found" — the wrong problem.
        if mode == "journey":
            _case_scope(tier_filter, app_filter, case_filter, filters)
        else:
            parse_cases(case_filter, _select_apps(tier_filter, app_filter))
    if mode == "all":
        # Also before any probe, and on a resume too: a frozen `all` plan re-runs its
        # journey units on the same one-per-app APK.
        if resume_plan is not None:
            from . import bugs as bugmod
            planned = set(resume_plan.app_ids)
            scope = [s for s in bugmod.load_apps() if s["app"]["id"] in planned]
        else:
            scope = _select_apps(tier_filter, app_filter)
        _gate_mode_all_builds(mode, scope)
    _gate_heldout(mode, require_heldout, allow_no_heldout)
    _apply_provider(provider)
    _apply_unverified_optin(allow_unverified_model, resume_plan)
    _gate_price(agent, models, price, resume_plan)
    _gate_agent_auth(agent, allow_codex_login, models)
    _gate_agent_arm(agent, mode, mcp_server, system_addendum_file)
    _gate_clock_tolerance()
    _gate_device_class()
    create_arm = None
    if mode == "create":
        create_arm = _gate_create(
            agent, mcp_server, resume_plan,
            cfg_arm=(cfg.create_arm if config_path is not None else None),
            base=(config_path.parent if config_path is not None else None),
            qualgent_mcp=create_qualgent_mcp, devloop=create_devloop,
            qualgent_tools=create_qualgent_tools, name=create_arm_name)
    elif any((create_qualgent_mcp, create_devloop, create_qualgent_tools, create_arm_name)):
        raise click.UsageError("--qualgent-mcp/--devloop/--qualgent-tools/--arm-name "
                               "configure a creation arm; they need --mode create")
    memory_arm = _gate_memory(
        agent, mode, resume_plan, memory_config=memory_config,
        values={"mode": memory_mode, "budget": memory_budget, "diff": memory_diff,
                "snapshot": memory_snapshot, "org": memory_org})
    drift_ids = _gate_drift(drift, mode, resume_plan, tier_filter, app_filter)
    system_addendum = _gate_system_addendum(system_addendum_file, mode, resume_plan)
    model_list = [m.strip() for m in (models or "").split(",") if m.strip()] or None
    _SEGMENT_STARTED.clear()
    # The segment-end hook runs once the whole segment is on disk — board.json and the
    # view are written inside `_run_episodes`, stop.json before RunStopped reaches
    # `_run_bugs` — and with the exit code this process is about to leave with.
    rc, interrupted = 1, False
    try:
        _run_async(_leaderboard_bugs(
            model_list, agent, trials, mcp_server, runs_path,
            push_sheet, webhook_url, token, app_filter, mode, device, tier_filter,
            devices=device_list, lanes=lanes, plain=plain or None, yes=yes,
            resume=resume_plan, force_resume=force_resume, credit_policy=credit_policy,
            run_id_file=run_id_file, case_filter=case_filter, filters=filters,
            create_arm=create_arm, memory=memory_arm, drift=drift_ids, system_addendum=system_addendum,
        ))
        rc = 0
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        raise
    except click.ClickException as exc:
        rc = exc.exit_code
        raise
    except KeyboardInterrupt:
        interrupted = True
        raise
    finally:
        if hook_cmd and _SEGMENT_STARTED and not interrupted:
            _run_segment_hook(hook_cmd, hook_timeout or _segment_hook.DEFAULT_TIMEOUT_SEC,
                              runs_path, rc)


def _quality_replay_cmd(run_dir: Path, *, mode: str, agent: str, models: str | None,
                        provider: str | None, mcp_server: str | None, device: str | None,
                        yes: bool, config_path: Path | None, allow_codex_login: bool,
                        allow_runs_in_repo: bool, resume: bool, replay_dir: Path | None,
                        plan_only: bool, units: tuple[str, ...], max_episodes: int | None,
                        replay_config: Path | None, as_json: bool) -> None:
    """`run --mode journey --quality-replay RUN_DIR`: replay saved reports from the
    report alone (QUA-3591). Planning and folding need no device; only this command,
    confirmed like any other run, starts a replayer."""
    from . import quality_replay as qr

    if mode != "journey":
        raise click.UsageError("--quality-replay needs --mode journey")
    if resume:
        raise click.UsageError("--quality-replay does not take --resume: run it again "
                               "and it continues from the replay episodes already saved")
    if config_path is not None:
        cfg = _load_config_or_exit(config_path)
        _load_env_file(cfg, config_path.parent)
        _apply_heldout_dir(cfg, config_path.parent)
        mcp_server = mcp_server or cfg.mcp_server
        provider = provider or cfg.provider
        allow_codex_login = allow_codex_login or cfg.allow_codex_login
    model_list = [m.strip() for m in (models or "").split(",") if m.strip()]
    if len(model_list) > 1:
        raise click.UsageError("--quality-replay takes one replayer model, got "
                               f"{len(model_list)}: every arm is replayed by the same one")
    ctx = click.get_current_context()
    agent_given = ctx.get_parameter_source("agent") == click.core.ParameterSource.COMMANDLINE
    replay_dir = replay_dir or run_dir / qr.REPLAY_DIR
    try:
        config = qr.with_replayer(
            qr.load_config(replay_config), agent=agent if agent_given else None,
            model=model_list[0] if model_list else None, provider=provider,
            tooling=("mcp" if mcp_server else "raw") if not plan_only else None)
        state = qr.ReplayState(config, qr.valid_reports(run_dir), qr.collect(replay_dir))
    except qr.ReplayError as exc:
        raise click.ClickException(str(exc)) from exc
    doc = qr.plan_document(state)
    if plan_only and as_json:
        click.echo(json.dumps(doc, indent=2, sort_keys=True))
        return
    console.print(qr.plan_text(doc), markup=False, highlight=False)
    if plan_only:
        return
    if not config.pinned:
        raise click.ClickException(
            "no replayer: pass --agent and --models (this replay config pins "
            "none), or a --quality-replay-config that names one")
    if not doc["runnable_now"]:
        summary = qr.fold(run_dir, config, replay_dir=replay_dir, state=state,
                          allow_other_replayer=True)
        console.print(f"Nothing to replay. Folded {summary['episodes']} episode(s).",
                      markup=False)
        return
    _gate_runs_dir(replay_dir, allow_runs_in_repo)
    _apply_provider(config.provider)
    _gate_agent_auth(str(config.agent), allow_codex_login, config.model)
    _gate_clock_tolerance()
    _gate_device_class()
    _confirm_start(yes)

    async def _go() -> int:
        from .scheduler import new_run_id
        from .session import DeviceSession

        session = DeviceSession(mcp_server or "")
        identity = await _preflight(session, mcp_server or "", str(config.agent), device,
                                    [str(config.model)])
        serial = device or await session.first_available_device()
        if not serial:
            raise click.ClickException("No device found. Boot an Android emulator first.")
        replay_dir.mkdir(parents=True, exist_ok=True)
        execute = qr.DeviceExecutor(config, replay_dir, mcp_server=mcp_server,
                                    device=serial, run_id=new_run_id(),
                                    mcp_identity=identity)

        def _line(unit, attempt) -> None:
            answer = "not saved" if attempt is None else (
                attempt.invalid or f"reproduced={attempt.reproduced} ({attempt.reason})")
            console.print(f"replay {unit.key}: {answer}", markup=False, highlight=False)
            # Fold after every episode, so a stopped run leaves files that are current.
            qr.fold(run_dir, config, replay_dir=replay_dir, state=state, rescore=False,
                    allow_other_replayer=True)

        return await qr.run(state, execute, only=units or None,
                            max_episodes=max_episodes, on_attempt=_line)

    started = _run_async(_go())
    summary = qr.fold(run_dir, config, replay_dir=replay_dir, state=state,
                          allow_other_replayer=True)
    console.print(f"Started {started} replay episode(s). Reports: {summary['reports']}. "
                  f"Excluded defects: {len(summary['excluded'])}. Still to run, at most: "
                  f"{summary['remaining']['total']}.", markup=False, highlight=False)
    for e in summary["excluded"]:
        console.print(f"  excluded {e['defect']}  [{e['excluded']}] {e['reason']}",
                      markup=False, highlight=False)


def _gate_segment_hook(command: str | None, runs_dir: Path) -> str | None:
    """The hook to run at segment end, or None. Refused before anything starts when
    it would run out of the runs tree, where agents write (QUA-2842).

    Inside the image the launcher owns the hook — it runs it on the host, where the
    operator's credentials are — so a config that names one is not run twice.
    """
    if not command or not command.strip():
        return None
    if os.environ.get(_segment_hook.ON_HOST_ENV) == "1":
        console.print("[dim]segment-end hook: left to the launcher on the host.[/]")
        return None
    if problems := _segment_hook.problems(command, runs_dir):
        raise click.ClickException(
            "Not started: the segment-end hook would run from the runs tree, where "
            "agents write:\n  " + "\n  ".join(problems))
    return command


def _run_segment_hook(command: str, timeout_sec: int, runs_dir: Path, rc: int) -> None:
    """Run the hook for the segment that just ended. Never raises: a hook failure is
    logged and changes nothing about the run's exit code."""
    try:
        run_id, segment = _SEGMENT_STARTED["run_id"], _SEGMENT_STARTED.get("segment")
        stop = _credit.read_stop(runs_dir, run_id) if rc == _credit.EXIT_STOPPED else None
        outcome = _segment_hook.outcome(rc, stop)
        stop_json = (_credit.stop_path(runs_dir, run_id)
                     if outcome.startswith("stopped:") else None)
        env = _segment_hook.hook_env(
            _SHELL_ENV if _SHELL_ENV is not None else os.environ, run_id=run_id,
            segment=segment, runs_dir=runs_dir, outcome=outcome, stop_json=stop_json)

        def _log(msg: str) -> None:
            logger.info("%s", msg)
            console.print(msg, markup=False, highlight=False, style="dim")

        _segment_hook.run(command, env=env, runs_dir=runs_dir, timeout_sec=timeout_sec,
                          log=_log)
    except Exception as exc:  # noqa: BLE001 - a hook must never change the exit code
        logger.warning("segment-end hook failed: %s", exc, exc_info=True)
        console.print(f"[yellow]segment-end hook failed ({type(exc).__name__}: {exc}).[/]")


def _gate_create(agent: str, mcp_server: str | None, resume_plan, *, cfg_arm, base,
                 qualgent_mcp: str | None, devloop: str | None,
                 qualgent_tools: str | None, name: str | None):
    """`--mode create` needs a CLI author that can take the creator template (codex-cli:
    Codex `developer_instructions`, the way the desktop app installs it; claude-code:
    the appended system prompt, QUA-3507) on any provider its adapter supports, the
    MCP arm (the author explores through the device server) and a creation arm.
    Returns `(CreateArm, base_dir)`, refused before anything is probed.

    The arm comes from --qualgent-mcp/--devloop, else --config's `create_arm:`, else —
    on a resume — the plan's own `create_arm_spec`, pinned to the SHAs it resolved to."""
    from . import providers
    from .config import CreateArm
    from .create.arm import ArmError, parse_pin

    if agent not in providers.NATIVE_PROVIDER:
        raise click.ClickException(
            f"--mode create runs a CLI author ({', '.join(providers.NATIVE_PROVIDER)}; got "
            f"{agent}): the creator template reaches the author as codex-cli developer "
            "instructions or claude-code's appended system prompt.")
    if not mcp_server:
        raise click.ClickException(
            "--mode create needs --mcp-server: the author explores the app through the "
            "device server, and QualGent-MCP is added beside it per episode.")
    tools = None
    if qualgent_tools:
        tools = (qualgent_tools if qualgent_tools in ("template", "all")
                 else [t.strip() for t in qualgent_tools.split(",") if t.strip()])
    try:
        if qualgent_mcp or devloop:
            if not (qualgent_mcp and devloop):
                raise click.UsageError("--mode create needs both --qualgent-mcp and --devloop")
            data = {"qualgent_mcp": parse_pin(qualgent_mcp).model_dump(exclude_none=True),
                    "devloop": parse_pin(devloop).model_dump(exclude_none=True)}
            if cfg_arm is not None:
                data = {**cfg_arm.model_dump(exclude_none=True), **data}
            base = None                     # flag paths are relative to the cwd
        elif cfg_arm is not None:
            data = cfg_arm.model_dump(exclude_none=True)
        elif resume_plan is not None and resume_plan.raw.get("create_arm_spec"):
            data, base = dict(resume_plan.raw["create_arm_spec"]), None
        else:
            raise click.ClickException(
                "--mode create needs a creation arm: --qualgent-mcp SRC@REF and --devloop "
                "SRC@REF, or a `create_arm:` block in --config (see "
                "`qualgent-bench create-arm resolve --help`).")
        if tools is not None:
            data["qualgent_tools"] = tools
        if name:
            data["name"] = name
        return CreateArm.model_validate(data), base
    except ArmError as exc:
        raise click.ClickException(str(exc)) from exc
    except ValueError as exc:  # pydantic's ValidationError is a ValueError
        raise click.ClickException(f"creation arm: {exc}") from exc


# The flags that say WHAT to run. A resume takes all of them from plan.json, so
# passing one is a contradiction, not a preference: silently ignoring it would run a
# different benchmark than the one asked for.
_SCOPE_FLAGS = {"models": "--models", "app_filter": "--app", "tier_filter": "--tier",
                "case_filter": "--case", "mode": "--mode", "trials": "--trials",
                "selection": "--selection", "case_difficulty": "--case-difficulty",
                "tags": "--tag", "defect_type": "--defect-type", "cases_file": "--cases-file",
                # The memory arm is part of what the run measures: a resume takes it
                # from plan.json's `memory_arm` (QUA-3488).
                "memory_mode": "--memory-mode", "memory_budget": "--memory-budget",
                "memory_diff": "--memory-diff", "memory_snapshot": "--memory-snapshot",
                "memory_org": "--memory-org", "memory_config": "--memory-config",
                "drift": "--drift", "system_addendum_file": "--system-addendum-file"}


def _gate_memory(agent: str, mode: str, resume_plan, *, memory_config: Path | None,
                 values: dict):
    """The run's memory arm (`memory.arm.MemoryArm`), or None for no memory. From
    --memory-config, else the --memory-* flags, else — on a resume — plan.json's
    `memory_arm`. Refused before any device or model is probed when the arm cannot run:
    an unknown value, `dynamic` with no snapshot, a missing memory root, an agent with
    no memory channel, or a creation run."""
    from .memory.arm import MemoryArm, MemoryArmError

    try:
        if memory_config is not None:
            arm = MemoryArm.load(memory_config)
        elif resume_plan is not None and resume_plan.raw.get("memory_arm"):
            arm = MemoryArm.from_dict(resume_plan.raw["memory_arm"])
        else:
            arm = MemoryArm.from_dict({k: v for k, v in values.items() if v is not None})
        if not arm.recorded:
            return None
        if not arm.enabled:
            # A stage label on the no-memory arm (QUA-3489): recorded as
            # `memory_stage`, nothing rendered or checked.
            return arm
        arm.check_agent(agent)
    except (MemoryArmError, OSError) as exc:
        raise click.ClickException(f"memory arm: {exc}") from exc
    if mode == "create":
        raise click.ClickException("memory arms do not apply to --mode create")
    if not arm.root().is_dir():
        raise click.ClickException(f"memory arm: memory root missing: {arm.root()}")
    return arm


#: The longest system-prompt addendum `run` accepts, in characters.
SYSTEM_ADDENDUM_MAX_CHARS = 8000


def _addendum_sha256(text: str) -> str:
    from .episode_runner import addendum_sha256
    return addendum_sha256(text)


def _gate_agent_arm(agent: str, mode: str, mcp_server: str | None,
                    system_addendum_file: Path | None) -> None:
    """Refuse, before any probe, an arm the agent's adapter does not run
    (antigravity-cli: the DevLoop arm of a hunt/journey board only; an external
    harness, QUA-3829: journey mode only, with no system addendum)."""
    from .adapters.external import external_manifest
    if (external := external_manifest(ADAPTER_REGISTRY.get(agent))) is not None:
        if mode != "journey":
            raise click.ClickException(
                f"--agent {agent} is an external harness ({external.path}): it leaves a "
                f"journey episode record, so it runs --mode journey only (got {mode})")
        if system_addendum_file is not None:
            raise click.ClickException(
                f"--agent {agent} is an external harness: the bench cannot hand its "
                "command a system addendum")
        return
    if agent != "antigravity-cli":
        return
    from .adapters.antigravity_cli import arm_refusal
    if refusal := arm_refusal(mcp_server=bool(mcp_server), mode=mode,
                              system_addendum=bool(system_addendum_file)):
        raise click.ClickException(refusal)


def _gate_system_addendum(path: Path | None, mode: str, resume_plan) -> str | None:
    """The run's system-prompt addendum text: --system-addendum-file, or on a resume
    plan.json's `system_addendum.text`. Refused before any probe when it is empty, too
    long, or given to a creation run (whose system channel is the creator template)."""
    if resume_plan is not None:
        rec = resume_plan.raw.get("system_addendum") or {}
        return str(rec.get("text") or "") or None
    if path is None:
        return None
    if mode == "create":
        raise click.UsageError("--system-addendum-file does not apply to --mode create")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise click.ClickException(f"--system-addendum-file: {path} is empty")
    if len(text) > SYSTEM_ADDENDUM_MAX_CHARS:
        raise click.ClickException(
            f"--system-addendum-file: {len(text)} characters, more than "
            f"{SYSTEM_ADDENDUM_MAX_CHARS}")
    return text


def _gate_drift(drift: str | None, mode: str, resume_plan, tier_filter: str | None,
                app_filter: str | None) -> tuple[str, ...]:
    """The run's drift flag ids: --drift, or on a resume plan.json's `drift`. Journey
    only, and every id must be declared by a selected app — refused before any device
    is probed (a typo would run the stage with drift silently off)."""
    from . import journey

    if resume_plan is not None:
        return tuple(str(d) for d in resume_plan.raw.get("drift") or ())
    ids = tuple(dict.fromkeys(d.strip() for d in (drift or "").split(",") if d.strip()))
    if not ids:
        return ()
    if mode != "journey":
        raise click.UsageError("--drift switches journey drift flags; it needs --mode journey")
    declared: set[str] = set()
    for suite in _select_apps(tier_filter, app_filter):
        declared |= set(journey.load_drift(journey.load_cases(str(suite["app"]["id"]))))
    unknown = [d for d in ids if d not in declared]
    if unknown:
        raise click.ClickException(
            f"--drift: no selected app declares {', '.join(unknown)}"
            + (f"; declared: {', '.join(sorted(declared))}" if declared else ""))
    return ids


def _gate_memory_apps(arm, app_ids) -> None:
    """Every planned app has the memory files the arm reads — checked once the plan
    exists, before plan.json and before any episode."""
    if arm is None or not arm.enabled:
        return
    problems = []
    for app_id in sorted(set(app_ids)):
        try:
            arm.check_app(app_id)
        except FileNotFoundError as exc:
            problems.append(f"{app_id}: {exc}")
    if problems:
        raise click.ClickException("memory arm: not every planned app has memory:\n  "
                                   + "\n  ".join(problems))


def _gate_clock_tolerance() -> None:
    """A malformed QGB_CLOCK_TOLERANCE_S fails the run before anything starts, rather
    than inside the first episode's staging (QUA-2806)."""
    from .episode_runner import clock_tolerance_s

    try:
        clock_tolerance_s()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def _gate_device_class() -> None:
    """A malformed QGB_DEVICE_CLASS fails the run before anything starts, rather than
    refusing every episode in turn: the class becomes part of the set key."""
    from .result import device_class

    try:
        device_class()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def _reject_scope_flags_on_resume(ctx: click.Context) -> None:
    from click.core import ParameterSource

    named = [flag for param, flag in _SCOPE_FLAGS.items()
             if ctx.get_parameter_source(param) not in (None, ParameterSource.DEFAULT)]
    if named:
        raise click.UsageError(
            f"--resume takes the scope from the run's plan.json, so it cannot be "
            f"combined with {', '.join(sorted(named))}.\n"
            f"  Drop {'those flags' if len(named) > 1 else 'that flag'} to finish the "
            f"run as planned, or omit --resume to start a new one.\n"
            f"  (--devices, --lanes, --mcp-server and --runs-dir may be changed on a "
            f"resume.)", ctx=ctx)


# Tiers hardened for hunt mode. Everything else still carries leaky briefs and
# underived budgets, so its scores mean nothing.
# hard joined 2026-08-31: 12 apps ×3-derived, gates green, APKs published; its
# budgets are still the corpus-wide default — re-derive before quoting speed.
READY_TIERS = {"easy", "medium", "hard"}

ALL_TIERS = ("easy", "medium", "hard")


def parse_tiers(tier_filter: str | None) -> set[str]:
    """`--tier easy,medium` -> {"easy", "medium"}. Validated here because
    click.Choice can't express a comma list — a typo would silently run nothing."""
    tiers = {t.strip().lower() for t in (tier_filter or "").split(",") if t.strip()}
    if unknown := tiers - set(ALL_TIERS):
        raise click.ClickException(
            f"Unknown tier(s): {', '.join(sorted(unknown))}\n"
            f"  Valid: {', '.join(ALL_TIERS)}  (comma-separated, e.g. --tier easy,medium)")
    return tiers


def _select_apps(tier_filter: str | None, app_filter: str | None) -> list[dict]:
    """The app suites `--tier` / `--app` name, with an unknown id refused. Device-free
    and side-effect-free, so it can be asked the same question twice: once before the
    run to validate `--case` against the apps it will actually have (no device, no
    agent probe), and once inside the run to build the plan."""
    from . import bugs as bugmod

    apps = bugmod.load_apps()
    if tier_filter:
        wanted_tiers = parse_tiers(tier_filter)
        apps = [s for s in apps if s["app"].get("difficulty") in wanted_tiers]
    if app_filter:
        wanted = {a.strip() for a in app_filter.split(",") if a.strip()}
        known = {s["app"]["id"] for s in apps}
        if unknown := wanted - known:
            raise click.ClickException(
                f"Unknown app id(s): {', '.join(sorted(unknown))}\n"
                f"  Available{f' in tier {tier_filter}' if tier_filter else ''}: "
                f"{', '.join(sorted(known))}")
        apps = [s for s in apps if s["app"]["id"] in wanted]
    return apps


def split_cases(case_filter: tuple[str, ...] | str | None) -> list[str]:
    """`--case` as the user typed it → the ids, in order, deduplicated. Repeatable
    AND comma-separated: `derive_journey.py --case` is repeatable and every other
    scope flag here is a comma list, so both spellings work and mix."""
    values = (case_filter,) if isinstance(case_filter, str) else (case_filter or ())
    out: list[str] = []
    for value in values:
        for cid in str(value).split(","):
            cid = cid.strip()
            if cid and cid not in out:
                out.append(cid)
    return out


def parse_cases(case_filter: tuple[str, ...] | str | None,
                apps: list[dict], mode: str = "journey") -> set[str] | None:
    """The `--case` ids, validated against the SELECTED apps. None when the flag is
    absent, which is the no-op every caller had before it existed.

    An unknown id is refused here, before a device is touched: the alternative is a
    plan with zero journey units that exits 0, which reads exactly like a finished
    board. An id that exists but belongs to an app `--app`/`--tier` did not select is
    unknown too — it would silently plan nothing for the same reason."""
    wanted = split_cases(case_filter)
    if not wanted:
        return None
    from . import journey as _journey

    if mode == "create":
        # Creation units are case BRIEFS (QUA-2856): only a case with a `brief:` block.
        from .create.runner import known_brief_ids
        known = known_brief_ids(apps)
    else:
        known = _journey.known_case_ids(apps)
    if unknown := [c for c in wanted if c not in known]:
        by_app: dict[str, list[str]] = {}
        for cid, app_id in known.items():
            by_app.setdefault(app_id, []).append(cid)
        listing = "\n".join(f"    {app_id}: {', '.join(cids)}"
                            for app_id, cids in sorted(by_app.items()))
        raise click.ClickException(
            f"Unknown test case id(s): {', '.join(unknown)}\n"
            f"  Cases of the selected app(s):\n{listing or '    (none — these apps have no test cases)'}\n"
            f"  (an id of an app this run did not select counts as unknown — widen "
            f"--app/--tier first)")
    return set(wanted)


def _gate_case_filter(case_filter: tuple[str, ...] | str | None, mode: str) -> None:
    """`--case` names journey test cases, so it means nothing in the other modes.
    Refused rather than ignored: ignoring it runs the whole board the flag was there
    to narrow, which is the expensive direction of the mistake."""
    if not split_cases(case_filter) or mode in ("journey", "create"):
        return
    raise click.ClickException(
        f"--case selects journey test cases (or their creation briefs), and --mode is {mode}.\n"
        f"  Use --mode journey to run the named case(s)"
        + (", or drop --case to run every unit of the selected apps."
           if mode == "all" else ".")
        + ("\n  (--mode all would run the hunt and guided units of those apps in full, "
           "which is not what a narrowed case list asks for.)" if mode == "all" else ""))


def _gate_filters(filters, mode: str) -> None:
    """The label and selection filters exist for journey cases only. Refused in another
    mode, for the reason `_gate_case_filter` gives."""
    if filters and mode != "journey":
        raise click.ClickException(
            f"--selection, --case-difficulty, --tag, --defect-type and --cases-file select "
            f"journey test cases, and --mode is {mode}.\n  Use --mode journey, or drop them.")


def _case_scope(tier_filter: str | None, app_filter: str | None,
                case_filter: tuple[str, ...] | str | None, filters):
    """The cases a journey run covers and its selection id (`selection.resolve`), with
    every unknown name refused. Device-free, so it is asked before anything is probed and
    again when the plan is built, like `_select_apps`."""
    from . import bugs as bugmod
    from . import selection as _selection
    from .difficulty import DifficultyError

    filters = filters or _selection.Filters()
    given = os.environ.get(_selection.SELECTION_ID_ENV, "").strip()
    if not (tier_filter or app_filter or split_cases(case_filter) or filters or given):
        return _selection.CaseScope()
    apps = _select_apps(tier_filter, app_filter)
    try:
        return _selection.resolve(apps, bugmod.load_apps(),
                                  explicit=parse_cases(case_filter, apps), filters=filters,
                                  app_filter=app_filter, tier_filter=tier_filter)
    except (_selection.SelectionError, DifficultyError) as exc:
        raise click.ClickException(str(exc)) from exc


def _config_filters(scope, base: Path, flags):
    """The case filters of a config's `scope`, each replaced by its flag when one is
    given. A relative `cases_file` is taken from the config file's directory."""
    from .selection import Filters
    return Filters(
        selection=flags.selection or scope.selection,
        case_difficulty=flags.case_difficulty or Filters.of(None, scope.case_difficulty)
        .case_difficulty,
        tags=flags.tags or Filters.of(None, None, scope.tags).tags,
        cases_file=flags.cases_file or ((base / scope.cases_file).expanduser()
                                        if scope.cases_file else None),
        defect_types=flags.defect_types or Filters.of(defect_type=scope.defect_type)
        .defect_types)


def _gate_mode_all_builds(mode: str, apps: list[dict]) -> None:
    """Refuse `--mode all` for an app whose journey build is not its hunt build.

    `--mode all` stages ONE APK per app, the one hunt and guided install, and runs the
    app's journey units on it too. Where the test-case file's `apk:` block names a
    different build — the one carrying the journey-only defects — those units would be
    scored against a build without their defect: a case's seeded arm HOLDS, and an
    honest agent is charged with missing a bug that is not there (QUA-2739).

    Refused rather than fixed by installing the journey build per unit: `--mode all`
    measures nothing of its own (the board prints hunt, guided and journey as separate
    tables), while a second APK per app would have to run through the lanes' staging,
    the per-trial reinstall, plan.json's one-APK-per-app fingerprint and `--resume`, and
    would swap two builds of one package on a device mid-run. The refusal lifts by itself
    for any app whose two `apk:` blocks name the same bytes, or that a local build serves
    in every mode (`preflight.journey_build_differs`)."""
    if mode != "all":
        return
    from .preflight import journey_build_differs

    split = [s for s in apps if journey_build_differs(s["app"], s)]
    if not split:
        return
    from . import journey as _journey

    def _build(meta: dict | None) -> str:
        meta = meta or {}
        where = meta.get("filename") or meta.get("path") or "?"
        return f"{where} ({str(meta.get('sha256') or '?')[:8]})"

    listing = "\n".join(
        f"    {s['app']['id']:18s} hunt {_build(s.get('apk'))} · journey "
        f"{_build(_journey.apk_meta(str(s['app']['id'])))}" for s in split)
    raise click.ClickException(
        f"--mode all installs one build per app — the hunt build — and would run these "
        f"apps' journey cases on it, but their journey build is a different APK, the one "
        f"that carries their journey-only defects:\n{listing}\n"
        f"  Run the kinds separately (the board prints each kind separately anyway):\n"
        f"    --mode journey   and   --mode hunt (or --mode guided)\n"
        f"  or narrow --app to apps whose journey build is their hunt build.")


def _gate_heldout(mode: str, require_heldout: bool = False,
                  allow_no_heldout: bool = False) -> None:
    """Refuse a journey board that cannot produce a held-out block, before a device is
    touched — the DEFAULT for every journey-board mode since QUA-2782.

    A public-only board is still a legitimate thing to want (it is what every OSS
    clone can run), so `--allow-no-heldout` / `allow_no_heldout:` /
    QGB_ALLOW_NO_HELDOUT opts out; the plan panel and the printed board then say the
    block is missing. What changed is the default: a comparison board whose question
    is "found the bug or saw the answer key" used to start without the split and read
    complete, and producing that silently is the worst outcome. `--require-heldout` is
    now the default spelled out; passing it with the opt-out is refused as a
    contradiction."""
    from . import journey as _journey

    if require_heldout and _journey.heldout_opted_out(allow_no_heldout):
        raise click.UsageError(
            "--require-heldout and --allow-no-heldout (or QGB_ALLOW_NO_HELDOUT / "
            "`allow_no_heldout:`) contradict each other — drop one. A journey board "
            "requires the held-out split by default.")
    from . import corpus as _corpus

    allowed = _apply_heldout_optout(allow_no_heldout)
    gap = _journey.heldout_gap(mode)
    # The opt-out covers "no split configured". A split that IS configured and is
    # missing or empty is a broken setup, not a choice, and refuses either way.
    if gap and (require_heldout or not allowed or _corpus.heldout_dir() is not None):
        optout = ("" if _corpus.heldout_dir() is not None else
                  "\n  To run a public-only board on purpose: --allow-no-heldout "
                  "(or `allow_no_heldout: true` in --config, or QGB_ALLOW_NO_HELDOUT=1).")
        raise click.ClickException(
            f"this journey run cannot produce a held-out block, and a journey board "
            f"requires one.\n"
            f"  {gap}\n"
            f"  A board without it measures the PUBLIC corpus only, so it cannot tell "
            f"'the agent found the bug' from 'the model was trained on the answer key'."
            + optout)


def _gate_unready_tiers(tier_filter: str | None, app_filter: str | None,
                        mode: str | None = None) -> None:
    """Refuse a `--tier` run that names an unready tier — fail in a second, not after
    real device time produces incomparable numbers. Guided mode is exempt: it is the
    authoring harness that produces the very budgets this gate demands. An unready
    app named with `--app` is NOT refused, only warned about (`_run`): a new app
    cannot go tier-ready without at least one device episode."""
    from . import bugs as bugmod

    if mode in ("guided", "journey", "create") or not tier_filter:
        return

    blocked = sorted(parse_tiers(tier_filter) - READY_TIERS)
    if not blocked:
        return

    raise click.ClickException(
        f"🚧 I am working on it — the {'/'.join(blocked)} "
        f"tier{'s are' if len(blocked) > 1 else ' is'} not ready yet.\n"
        f"\n"
        f"  Those apps are seeded but not hardened for hunt mode: their briefs still\n"
        f"  leak the answer, budgets are underived and probes are missing, so any score\n"
        f"  they produce is not comparable to anything.\n"
        f"\n"
        f"  Ready today:  --tier easy   "
        f"({', '.join(sorted(s['app']['id'] for s in bugmod.load_apps() if s['app'].get('difficulty') in READY_TIERS))})\n"
        f"  Track progress:  uv run python scripts/check_tier_ready.py --tier <tier>")


def _mcp_server_help(port: int) -> str:
    # The harness never starts a server (CLAUDE.md, README), so every hint names the
    # user's own launch step. DevLoop-MCP is the documented standalone server.
    return (f"    Start your MCP server yourself and pass its URL. For DevLoop-MCP, run\n"
            f"    this from its checkout and leave it running:\n"
            f"      uv run devloop-mcp --transport streamable-http --port {port} "
            f"--app-source none\n"
            f"      qualgent-bench run --mcp-server http://127.0.0.1:{port} ...")

async def _check_isolation(mcp_server: str):
    from .doctor import check_mcp_episode_isolation

    return await check_mcp_episode_isolation(mcp_server)


async def _server_identity(mcp_server: str) -> dict:
    from .session import fetch_server_identity

    return await fetch_server_identity(mcp_server)


async def _preflight(session, mcp_server: str, agent: str,
                     device: str | None,
                     models: list[str] | None = None, *,
                     credit_policy: Checkpoint | None = None) -> dict | None:
    """Check everything an episode needs before spending money on one; each failure
    names the one thing to do. The raw condition uses no bridge at all, so the
    bridge checks are skipped for it.

    Returns the MCP server's identity (`session.fetch_server_identity`; None on the
    bare arm), which `run` stamps into plan.json and every episode and a resume
    compares (QUA-2806)."""
    from urllib.parse import urlsplit

    import shutil as _shutil
    problems: list[str] = []

    # 1. Bridge reachable? A plain GET returns 406 (it wants the MCP handshake) —
    #    that IS the healthy response.
    port = urlsplit(mcp_server).port or 51821
    raw_arm = not mcp_server
    bridge_up = False
    if not raw_arm:
        try:
            import httpx
            with httpx.Client(timeout=5.0) as c:
                bridge_up = c.get(f"{mcp_server.rstrip('/')}/mcp").status_code < 500
        except Exception:  # noqa: BLE001
            bridge_up = False
    if raw_arm:
        # No bridge to check. Device availability is asked of adb instead.
        if not await session.first_available_device():
            problems.append(
                "No Android device is available.\n"
                "    Boot an emulator and wait for it to finish starting:\n"
                "      emulator -list-avds\n"
                "      emulator -avd <name> -no-snapshot-load &\n"
                "      adb wait-for-device shell getprop sys.boot_completed")
    elif not bridge_up:
        # The harness never starts a server: --mcp-server names one the user runs.
        problems.append(
            f"MCP server is not reachable at {mcp_server}.\n"
            f"    The benchmark does not start one; it is not running, has exited, or\n"
            f"    is on a different port.\n"
            f"{_mcp_server_help(port)}")

    # 1b. Reachable — but is it the RIGHT server? The desktop app serves the same
    #     tools but refuses every tap until qg_acquire_device, with the error
    #     buried in the transcript.
    elif await session.is_desktop_bridge():
        problems.append(
            f"The MCP DESKTOP APP is serving {mcp_server}; this benchmark needs\n"
            f"    the standalone server.\n"
            f"    The desktop bridge requires every agent session to call\n"
            f"    qg_acquire_device before it will allow any device tool, and it holds\n"
            f"    that lock against the session — so a stopped episode strands the\n"
            f"    device and the next app fails device-busy.\n"
            f"\n"
            f"    Quit the MCP desktop app — it is holding port {port} — or serve the\n"
            f"    standalone server on another port, then run this command again.\n"
            f"{_mcp_server_help(port)}")

    # 1c. A DevLoop server that keeps per-device state across client sessions lets
    #     one episode read another's action log, baselines and traces (QUA-2800).
    elif not (isolation := await _check_isolation(mcp_server)).passed:
        problems.append(f"{isolation.detail}.\n    {isolation.fix}")

    # 1d. Which server, exactly, and — for DevLoop — in no-source mode (QUA-2806)? A
    #     default-mode DevLoop tells the agent to read the app's source and answers a
    #     FAIL with a fix/rebuild/retest loop; `doctor` only warned about it, and `run`
    #     never looked, so a board could mix the two modes unseen.
    elif (identity := await _server_identity(mcp_server)).get("error") or (
            identity.get("name") == DEVLOOP_SERVER_NAME
            and identity.get("app_source") != NO_SOURCE):
        if identity.get("error"):
            problems.append(f"Could not read the MCP server's identity at {mcp_server}: "
                            f"{identity['error']}")
        else:
            problems.append(
                f"DevLoop-MCP at {mcp_server} is not in no-source mode (app source: "
                f"{identity.get('app_source')}).\n"
                f"    Its default mode requires code_investigation on FAIL and answers\n"
                f"    with a fix/rebuild/reinstall/retest loop; the agent here has no\n"
                f"    source. Restart it with --app-source none:\n{_mcp_server_help(port)}")

    # 2. A device — only meaningful once the bridge can be asked.
    elif not await session.first_available_device():
        problems.append(
            "No Android device is available.\n"
            "    Boot an emulator and wait for it to finish starting:\n"
            "      emulator -list-avds\n"
            "      emulator -avd <name> -no-snapshot-load &\n"
            "      adb wait-for-device shell getprop sys.boot_completed")
    elif device:
        serials = {d.get("id") or d.get("udid") for d in (await session.list_devices() or [])}
        if serials and device not in serials:
            problems.append(
                f"--device {device} is not connected. Available: "
                f"{', '.join(sorted(s for s in serials if s)) or '(none)'}")

    # 3. The agent CLI itself.
    cli = {"codex-cli": "codex", "claude-code": "claude", "antigravity-cli": "agy"}.get(agent)
    if cli and not _shutil.which(cli):
        problems.append(
            f"`{cli}` is not on PATH, but --agent {agent} needs it.\n"
            f"    Install it, or run with the other agent.")
    from .adapters.external import external_manifest as _external_manifest
    if (ext := _external_manifest(ADAPTER_REGISTRY.get(agent))) is not None:
        exe = ext.command[0]
        if not (_shutil.which(exe) or (Path(exe).is_file() and os.access(exe, os.X_OK))):
            problems.append(
                f"--agent {agent}'s command `{exe}` is not an executable file or on PATH\n"
                f"    (manifest {ext.path}).")

    # 4. Provider credentials — otherwise the failure is a 401 inside every
    #    episode, with the cost already incurred.
    #    A Fireworks model needs only its Fireworks key (checked below): the adapter
    #    authenticates the CLI with it and hands it no Anthropic credential.
    #    The provider (QUA-3502) decides which credential that is: a Fireworks model
    #    needs its Fireworks key, a Bedrock one AWS_BEARER_TOKEN_BEDROCK + AWS_REGION,
    #    and an unsupported agent x provider x model pair is refused here by name.
    from . import pricing as _pricing
    from . import providers as _providers
    from .adapters.claude_code import ClaudeCodeAdapter
    if (agent == "claude-code" and ClaudeCodeAdapter.needs_anthropic_auth(models)
            and not ClaudeCodeAdapter.auth_source()):
        problems.append(ClaudeCodeAdapter.auth_fix())
    from .adapters.external import external_manifest
    external = external_manifest(ADAPTER_REGISTRY.get(agent))
    if external is not None:
        # An external harness owns its providers and credentials (QUA-3829); the only
        # thing checked here is that its model column fits its manifest.
        for m in models or []:
            if external.model_free and not _pricing.is_model_free(m):
                problems.append(f"--agent {agent} has no single model (manifest model: "
                                f"none); drop --models or pass --models none, got {m}")
            elif not external.model_free and _pricing.is_model_free(m):
                problems.append(f"--agent {agent} takes its model from the run; "
                                "--models none is for a harness with no single model")
        models = []
    seen: set[str] = set()
    for m in models or ([] if external is not None else [None]):
        route = _providers.resolve(agent, m)
        if route is None and _pricing.is_fireworks_model(m):
            problems.append(
                f"Model {m} is a Fireworks model, which is only wired for\n"
                f"    --agent claude-code (you passed --agent {agent}).")
            continue
        for problem in _providers.problems(agent, route, m):
            if problem in seen:
                continue
            seen.add(problem)
            if route == _providers.FIREWORKS and "FIREWORKS_API_KEY" in problem:
                problem = (f"Model {m} runs on Fireworks, but no API key is set.\n"
                           f"    Add to .env:  FIREWORKS_API_KEY=fw_...\n"
                           f"    Key from https://fireworks.ai/account/api-keys")
            problems.append(problem)

    if problems:
        raise click.ClickException(
            "Cannot start the benchmark:\n\n"
            + "\n\n".join(f"  {i}. {p}" for i, p in enumerate(problems, 1))
            + "\n\nRun `uv run qualgent-bench doctor` for a fuller check.")

    _print_credit_guard_status(agent, models, credit_policy)
    return None if raw_arm else identity


def _print_credit_guard_status(agent: str, models: list[str] | None,
                               credit_policy: Checkpoint | None) -> None:
    """Say whether the sweep's budget is actually being watched.

    A user who set a seven-day stop threshold and is quietly running on an
    ANTHROPIC_API_KEY would otherwise believe the run will stop itself — the events
    the guard reads exist only on subscription auth, and their absence looks exactly
    like a healthy account. Silence here would be the wrong default.
    """
    from .adapters.claude_code import ClaudeCodeAdapter

    threshold = (credit_policy or Checkpoint()).stop_at_seven_day_pct
    if agent != "claude-code":
        # Other adapters report no windows at all; only say so when a threshold was
        # asked for, or it is noise on every run.
        if threshold < _credit.DEFAULT_STOP_AT_SEVEN_DAY_PCT:
            console.print(f"[yellow]--stop-at-seven-day-pct is ignored for --agent "
                          f"{agent}[/]: it reports no usage windows.")
        return
    if note := ClaudeCodeAdapter.credit_guard_note((models or [None])[0]):
        console.print(f"[dim]{note}.[/]")
        return
    console.print(f"[dim]credit guard active — stopping at {threshold}% of the "
                  f"highest weekly window; a five-hour limit stops and resumes.[/]")


async def _leaderboard_bugs(
    models: list[str] | None,
    agent: str,
    trials: int,
    mcp_server: str,
    runs_dir: Path,
    push_sheet: bool,
    webhook_url: str | None,
    token: str | None,
    app_filter: str | None = None,
    mode: str = "guided",
    device: str | None = None,
    tier_filter: str | None = None,
    devices: list[str] | None = None,
    lanes: int | None = None,
    plain: bool | None = None,
    yes: bool = False,
    resume: "_checkpoint.ResumePlan | None" = None,
    force_resume: bool = False,
    credit_policy: Checkpoint | None = None,
    run_id_file: Path | None = None,
    case_filter: tuple[str, ...] | str | None = None,
    filters=None,
    create_arm=None,
    memory=None,
    drift: tuple[str, ...] = (),
    system_addendum: str | None = None,
) -> None:
    """Run the benchmark. The MCP server, if any, is the caller's to run."""
    await _run_bugs(models, agent, trials, mcp_server, runs_dir, push_sheet,
                    webhook_url, token, app_filter, mode, device, tier_filter,
                    devices=devices, lanes=lanes, plain=plain, yes=yes,
                    resume=resume, force_resume=force_resume, credit_policy=credit_policy,
                    run_id_file=run_id_file, case_filter=case_filter, filters=filters,
                    create_arm=create_arm, memory=memory, drift=drift, system_addendum=system_addendum)


async def _run_bugs(
    models: list[str] | None,
    agent: str,
    trials: int,
    mcp_server: str,
    runs_dir: Path,
    push_sheet: bool,
    webhook_url: str | None,
    token: str | None,
    app_filter: str | None = None,
    mode: str = "guided",
    device: str | None = None,
    tier_filter: str | None = None,
    devices: list[str] | None = None,
    lanes: int | None = None,
    plain: bool | None = None,
    yes: bool = False,
    resume: "_checkpoint.ResumePlan | None" = None,
    force_resume: bool = False,
    credit_policy: Checkpoint | None = None,
    run_id_file: Path | None = None,
    case_filter: tuple[str, ...] | str | None = None,
    filters=None,
    create_arm=None,
    memory=None,
    drift: tuple[str, ...] = (),
    system_addendum: str | None = None,
) -> None:
    from . import leaderboard as lb
    from .session import DeviceSession

    creation = None
    if create_arm is not None:
        # Before any device or model is probed: resolve both private pins, install
        # QualGent-MCP at its SHA and smoke it against a fake API (QUA-2856).
        creation = await _prepare_creation(create_arm, runs_dir)

    # Raw needs no bridge, so its session must be adb-only too — otherwise preflight
    # reports no device while the emulator sits right there.
    session = DeviceSession(mcp_server)
    # Fail in seconds with instructions, not deep into the run with a traceback.
    mcp_identity = await _preflight(session, mcp_server, agent, device, models,
                                    credit_policy=credit_policy)
    if mcp_server and not await session.is_healthy():
        console.print(f"[red]MCP server not reachable at {mcp_server}.[/] Start MCP.")
        sys.exit(1)
    if not await session.first_available_device():
        console.print("[red]No device found.[/] Boot an Android emulator/simulator first.")
        sys.exit(1)

    models = models or _agent_models(agent)
    try:
        collected = await _run_episodes(
            models, agent, session, mcp_server, runs_dir, trials, app_filter, mode, device,
            tier_filter=tier_filter, devices=devices, lanes=lanes, plain=plain, yes=yes,
            resume=resume, force_resume=force_resume, credit_policy=credit_policy,
            run_id_file=run_id_file, case_filter=case_filter, filters=filters,
            mcp_identity=mcp_identity,
            creation=creation, memory=memory, drift=drift,
            system_addendum=system_addendum,
        )
    except _credit.RunStopped as stopped:
        # Out of provider budget with work left. Everything is already on disk — the
        # episodes, the board and stop.json — so this only has to be legible and exit
        # 75, the one code that tells the launcher "resume me, do not retry me".
        if stopped.results:
            _print_bug_summary(stopped.results)
        console.print(_stop_panel(stopped.decision, runs_dir, stopped.run_id))
        sys.exit(_credit.EXIT_STOPPED)
    if not collected:
        console.print("[red]No bug runs completed.[/]")
        sys.exit(1)

    # Everything, not just guided: _print_bug_summary splits hunt from guided itself.
    _print_bug_summary(collected)
    if push_sheet:
        k_values = (1, trials) if trials > 1 else (1,)
        rows = lb.aggregate_by_model(collected, k_values=k_values)
        _push_leaderboard(rows, _result_paths(runs_dir, collected), webhook_url, token)
    if mode == "create":
        from .create.runner import valid_count
        # QUA-2609's second lesson: a creation run that produced no usable artifact is a
        # failed run, whatever else it printed.
        if not valid_count(collected):
            console.print(f"[red]No valid authored case in {len(collected)} creation "
                          f"episode(s)[/] — see each result.json's failure_reason.")
            sys.exit(1)


async def _prepare_creation(create_arm, runs_dir: Path):
    """`(CreateArm, base_dir)` → the run's `CreationSurface`, or a clean error."""
    from .create.arm import ArmError
    from .create.runner import prepare_surface

    spec, base = create_arm
    try:
        return await prepare_surface(spec, base_dir=base, runs_dir=runs_dir, console=console)
    except ArmError as exc:
        raise click.ClickException(f"creation arm {spec.name!r} cannot run: {exc}") from exc


@main.command("show")
@click.option("--runs-dir", default=None,
              help=f"Directory containing prior result.json artifacts. Default: "
                   f"{DEFAULT_RUNS_DIR_DISPLAY}; runs made before 2026-09-23 are in "
                   f"./runs (pass --runs-dir runs).")
@click.option("--models", default=None,
              help="Comma-separated model ids or short names to include.")
@click.option("--agent", default="native", type=click.Choice(list(ADAPTER_REGISTRY)),
              show_default=True,
              help="Only include runs from this agent.")
@click.option("--mode", type=click.Choice(["guided", "hunt", "journey", "all", "create"]),
              default="guided", show_default=True,
              help="Which benchmark results to display.")
@click.option("--trials", default=1, show_default=True, type=int,
              help="Used to choose pass@k columns when exporting.")
@click.option("--history", is_flag=True,
              help="Include all historical attempts instead of the latest run per model/task/trial.")
@click.option("--run", "run_id", default=None,
              help="Only episodes from this run id (printed by `run`; also in result.json). "
                   "Without it, every run in --runs-dir is blended.")
@click.option("--push-sheet", is_flag=True)
@click.option("--webhook-url", default=None, envvar="QUALGENT_SHEET_WEBHOOK_URL")
@click.option("--token", default=None, envvar="QUALGENT_SHEET_TOKEN")
@click.option("--experiment", default=None,
              help="--mode create: only this A/B experiment's cells (scripts/run_create_ab.py) "
                   "plus the reference baseline of its runner.")
@click.option("--include-smoke", is_flag=True,
              help="--mode create: also show smoke/diagnostic cells (off the canonical board).")
@click.option("--ungated", is_flag=True,
              help="--mode create: print although the create readiness gate is not READY "
                   "(under a NOT QUOTABLE banner).")
@click.option("--json", "as_json", is_flag=True, help="--mode create: the board as JSON.")
@click.option("--verbose", is_flag=True)
def leaderboard_show(
    runs_dir: str | None,
    models: str | None,
    agent: str,
    mode: str,
    trials: int,
    history: bool,
    run_id: str | None,
    push_sheet: bool,
    webhook_url: str | None,
    token: str | None,
    experiment: str | None,
    include_smoke: bool,
    ungated: bool,
    as_json: bool,
    verbose: bool,
) -> None:
    """Show the current seeded-bug model leaderboard from saved run artifacts."""
    _setup_logging(verbose)
    runs_dir = resolve_runs_dir(runs_dir)
    if mode == "create":
        sys.exit(_show_create_board(runs_dir, run_id=run_id, experiment=experiment,
                                    include_smoke=include_smoke, ungated=ungated,
                                    as_json=as_json))

    results = _lb.load_results(runs_dir, agent=agent, run_id=run_id)
    wanted_types = {
        "guided": {"bug_task", "clean_task"},
        "hunt": {"bug_hunt"},
        "journey": {"journey_case"},
        "all": {"bug_task", "clean_task", "bug_hunt", "journey_case"},
    }[mode]
    results = [r for r in results if r.task_type in wanted_types]

    if models:
        wanted_models = {m.strip() for m in models.split(",") if m.strip()}
        results = [
            r for r in results
            if r.model in wanted_models or _lb.clean_model_name(r.model) in wanted_models
        ]
    if not history:
        results = _lb.dedupe_latest(results)

    if not results:
        console.print(f"[red]No matching seeded-bug runs found[/] under {runs_dir}.")
        if _is_default_runs_dir(runs_dir) and Path("runs").is_dir():
            console.print("[dim]  Runs made before QUA-2778 moved the default out of the "
                          "repo are in ./runs: pass --runs-dir runs.[/]")
        sys.exit(1)

    _print_bug_summary(results)
    _print_imported_note(runs_dir, results)
    _print_report_quality(runs_dir, results)
    if push_sheet:
        k_values = (1, trials) if trials > 1 else (1,)
        rows = _lb.aggregate_by_model(results, k_values=k_values)
        _push_leaderboard(rows, _result_paths(runs_dir, results), webhook_url, token)


def _show_create_board(runs_dir: Path, *, run_id: str | None, experiment: str | None,
                       include_smoke: bool, ungated: bool, as_json: bool) -> int:
    """`show --mode create` (QUA-2858): the CreateBench v2 board, validity-gated —
    refused while the create readiness gate is not READY (`create/board.py`)."""
    from .create import board as _cboard

    gate = _cboard.read_gate(runs_dir)
    if not gate.ready and not ungated:
        console.print(f"[red]Create board refused:[/] the create readiness gate is "
                      f"{gate.state} — {gate.detail}", highlight=False)
        for name in gate.failing:
            console.print(f"  failing: {name}", markup=False, highlight=False)
        console.print("[dim]  Run the gate (check_tier_ready --tier create), or pass "
                      "--ungated for a NOT QUOTABLE diagnostic print.[/]")
        return 1
    title = "CreateBench board" + (f" — experiment {experiment}" if experiment else "") + (
        f" — run {run_id}" if run_id else "")
    b = _cboard.board_for(runs_dir, run_ids=[run_id] if run_id else None,
                          experiment=experiment, include_smoke=include_smoke, title=title)
    if not b["rows"]:
        console.print(f"[red]No CreateBench grades found[/] under {runs_dir}.")
        return 1
    if as_json:
        click.echo(json.dumps(b, indent=2, default=str))
    else:
        for line in _cboard.render_text(b):
            console.print(line, markup=False, highlight=False)
    return 0


# ── qualgent-bench view ───────────────────────────────────────────────────────

@main.command("view")
@click.option("--run", "run_ids", multiple=True,
              help="Run id to view (repeatable). Without it, every run in --runs-dir.")
@click.option("--experiment", default=None, metavar="NAME",
              help="View one CreateBench A/B experiment instead of runs: its creation and "
                   "grade episodes, the A/B report and its create board, from one index "
                   "(QUA-2869).")
@click.option("--runs-dir", default=None,
              help=f"Episode tree to read (never written). Default: {DEFAULT_RUNS_DIR_DISPLAY}; "
                   f"runs made before 2026-09-23 are in ./runs.")
@click.option("--out", default=None, type=click.Path(path_type=Path),
              help="Output directory. Default: <runs>/_runs/<run id>/view/ for one run, "
                   "<runs>/_runs/_view/ otherwise, <runs>/_runs/_create/ab/<name>/view/ for "
                   "--experiment. Must be inside the runs root.")
@click.option("--allow-outside-runs", is_flag=True,
              help="Allow an --out outside the runs root. The view holds the answer key; "
                   "there, an agent that reads it is not caught by the contamination scan.")
@click.option("--no-rescore", is_flag=True,
              help="Show only the recorded verdicts (skip the dry-run rescore).")
@click.option("--portable", is_flag=True,
              help="Copy each episode's raw transcript, result.json and harness evidence "
                   "beside its page and drop links into the runs tree, so the folder works "
                   "on its own (a zip, a static host). It still holds the answer key and "
                   "any held-out episodes. Credential-gated: a text file matching a "
                   "checkpoint scrub marker is withheld, listed under `withheld` in "
                   "manifest.json, and the command exits 65. An episode's private/ "
                   "folder is never copied, and a file carrying a run of its text is "
                   "withheld and fails the build (no manifest.json).")
@click.option("--index-from", "index_from", default=None,
              type=click.Path(path_type=Path, file_okay=False),
              help="Rebuild index.html and manifest.json in this view folder from its "
                   "ep/*.json summaries and run.json alone, with no runs tree — e.g. a "
                   "folder merged from several machines' views of one run.")
@click.option("--help-base", "help_base", default=None, envvar="QGB_VIEW_HELP_BASE",
              metavar="PATH",
              help="A path (relative to the index, or absolute; never a URL) to a "
                   "documentation page: every defined term on the index then gets a small "
                   "'?' link to PATH#<anchor>. Default off. Recorded in run.json, so "
                   "--index-from rebuilds the same links; given with --index-from it "
                   "replaces the recorded one for that rebuild ('' = no links). Env: "
                   "QGB_VIEW_HELP_BASE.")
@click.option("--home-base", "home_base", default=None, envvar="QGB_VIEW_HOME_BASE",
              metavar="PATH",
              help="A path (relative to the index, or absolute; never a URL) to the page "
                   "listing every run: the index then opens with a '← all runs' link to it "
                   "(and 'About', to the --help-base page, when one is set). Default off. "
                   "Recorded in run.json like --help-base; given with --index-from it "
                   "replaces the recorded one for that rebuild ('' = no link). Env: "
                   "QGB_VIEW_HOME_BASE.")
@click.option("--verbose", is_flag=True)
def view_cmd(run_ids: tuple[str, ...], experiment: str | None, runs_dir: str | None,
             out: Path | None, allow_outside_runs: bool, no_rescore: bool, portable: bool,
             index_from: Path | None, help_base: str | None, home_base: str | None,
             verbose: bool) -> None:
    """Write a static, local site of saved episodes: an index plus one page per episode
    with the recorded-vs-rescored verdict, the reports, the brief, the findings file and
    the full transcript with every image the agent received (QUA-2823).

    Reads the runs tree only. Shows everything, held-out episodes included, with a
    do-not-share badge on each — keep the output local."""
    from .view import ViewError, build_experiment_view, build_view

    _setup_logging(verbose)
    if index_from is not None:
        _view_index_from(index_from, bool(run_ids or experiment or runs_dir or out
                                          or allow_outside_runs or no_rescore or portable),
                         help_base, home_base)
        return
    runs_path = resolve_runs_dir(runs_dir)
    ids = [r.strip() for spec in run_ids for r in spec.split(",") if r.strip()]
    if experiment and ids:
        raise click.UsageError("--experiment and --run are exclusive: an experiment view "
                               "already holds every run of the experiment")
    progress = (lambda line: console.print(f"[dim]{line}[/]")) if verbose else None
    try:
        if experiment:
            # Grade runs are runs of authored cases: never rescored (`--no-rescore` moot).
            res = build_experiment_view(runs_path, experiment, out,
                                        allow_outside_runs=allow_outside_runs,
                                        portable=portable, progress=progress,
                                        help_base=help_base, home_base=home_base)
        else:
            res = build_view(runs_path, ids, out, rescore=not no_rescore,
                             allow_outside_runs=allow_outside_runs, portable=portable,
                             progress=progress, help_base=help_base,
                             home_base=home_base)
    except ViewError as exc:
        raise click.ClickException(str(exc)) from exc
    if experiment:
        console.print(f"[green]Experiment view written:[/] {res.index}\n"
                      f"  {res.episodes} episode(s) · {res.images} image(s) · A/B report "
                      f"{res.report.name}" + (" · create board create.html"
                                              if res.create_board else ""))
        if res.missing:
            console.print(f"  [yellow]{len(res.missing)} episode(s) named by the state "
                          f"are not on disk; not in the view.[/]")
    else:
        skipped = sum(res.not_rescored.values())
        console.print(f"[green]View written:[/] {res.index}\n"
                      f"  {res.episodes} episode(s) · {res.images} image(s) · "
                      f"{res.rescored} rescored" + (f" · {skipped} not rescored" if skipped
                                                    else ""))
        for why, n in sorted(res.not_rescored.items()):
            console.print(f"  [dim]{n} × {why}[/]")
    if portable:
        console.print("  [yellow]Portable: the folder stands alone. It shows the answer key and "
                      "any held-out episodes — share it only with people who may see the "
                      "held-out split.[/]")
    else:
        console.print("  [yellow]Local only: it shows the answer key and any held-out "
                      "episodes.[/]")
    _exit_if_withheld(res)


def _exit_if_withheld(res) -> None:
    """The credential gate (QUA-2841): name each withheld file and its marker (never the
    matched text) and exit `view.EXIT_WITHHELD`, so a publisher refuses the folder."""
    from .view import EXIT_WITHHELD, is_private_hit

    if not res.withheld:
        return
    console.print(f"[red]Credential gate: {len(res.withheld)} file(s) withheld — do not "
                  f"publish this view.[/]")
    for h in res.withheld:
        what = h["marker"] if is_private_hit(h) else f"credential marker {h['marker']!r}"
        console.print(f"  withheld: {what} in {h['file']}", markup=False, highlight=False)
    console.print(f"[dim]listed under `withheld` in {res.out_dir / 'manifest.json'} · "
                  f"exit {EXIT_WITHHELD}[/]")
    sys.exit(EXIT_WITHHELD)


def _view_index_from(view_dir: Path, other_options: bool, help_base: str | None = None,
                     home_base: str | None = None) -> None:
    """`view --index-from DIR` (QUA-2840): the index from the summaries alone."""
    from .view import ViewError, build_index

    if other_options:
        raise click.UsageError("--index-from rebuilds an existing view's index and takes "
                               "no other view option (--run, --experiment, --runs-dir, "
                               "--out, --portable, --no-rescore, --allow-outside-runs)")
    try:
        res = build_index(view_dir, help_base, home_base)
    except ViewError as exc:
        raise click.ClickException(str(exc)) from exc
    console.print(f"[green]Index rebuilt:[/] {res.index}\n"
                  f"  {res.episodes} episode(s) · {res.rescored} rescored")
    _exit_if_withheld(res)


def _write_run_view(runs_dir: Path, run_id: str) -> None:
    """The run's view next to its board.json, at the end of every `run` / `run
    --resume` sitting that finished or stopped on credit. Best effort: logged, never raised — a view is a reading aid, and a
    finished board must not fail over one."""
    try:
        from .view import build_view
        res = build_view(runs_dir, [run_id])
        console.print(f"[dim]episode view: {res.index}[/]")
    except Exception as exc:  # noqa: BLE001 - best effort by contract
        logger.warning("run %s: episode view not written: %s", run_id, exc, exc_info=True)
        console.print(f"[yellow]Episode view not written ({type(exc).__name__}: {exc}).[/] "
                      f"[dim]Retry: qualgent-bench view --run {run_id}[/]")


# Leaderboard columns rendered in the Sheet tab — (row key, header, lower-is-better).
_LEADERBOARD_METRICS = [
    ("pass_rate", "Pass rate (%)", False),
    ("avg_wall_time_sec", "Avg time (s)", True),
    ("avg_device_tool_calls", "Avg tool calls", True),
    # Cost + tokens intentionally excluded from the sheet.
]


def _print_report_quality(runs_dir: Path, results: list[RunResult]) -> None:
    """The Report quality block (QUA-3588), under the journey board and its Rates block:
    printed only when an episode on the board has a saved `quality.json`
    (`python -m qualgentbench.report_quality <runs dir>` writes them), so a board
    without one prints what it always did. Never a ranking key: it is added after the
    tables and changes nothing above it."""
    from . import quality_rates

    journeys = [r for r in results if r.task_type == "journey_case"]
    records = quality_rates.saved_records(runs_dir, journeys)
    if not quality_rates.has_quality(records):
        return
    console.print()
    for line in quality_rates.lines(quality_rates.block(records)):
        console.print(line, markup=False, highlight=False, soft_wrap=True)


def _print_imported_note(runs_dir: Path, results: list[RunResult]) -> None:
    """Footer count of episodes on this board that came from a checkpoint bundle.

    Their numbers are as recorded on the machine that ran them; the artifacts that
    would let this machine re-derive them are not here. A board reader has to be
    able to tell those rows apart from ones this machine can re-verify.
    """
    imported = _lb.results_only_dirs(runs_dir, results)
    if not imported:
        return
    console.print(
        f"[dim]{len(imported)} of {len(results)} episode(s) imported from a checkpoint "
        f"bundle — scored on the machine that ran them; their artifacts are not local, "
        f"so they cannot be re-verified here.[/]")


def _avg_metric(rs: list[RunResult], key: str) -> float:
    vals = [r.metrics.get(key) for r in rs if isinstance(r.metrics.get(key), (int, float))]
    return sum(vals) / len(vals) if vals else 0.0


def _print_bug_summary(results: list[RunResult]) -> None:
    """Print the seeded-bug leaderboard, split by episode kind so guided rows
    aren't mis-counted as hunts."""
    hunts = [r for r in results if r.task_type == "bug_hunt"]
    bug_tasks = [r for r in results if r.task_type == "bug_task"]
    clean_tasks = [r for r in results if r.task_type == "clean_task"]
    journeys = [r for r in results if r.task_type == "journey_case"]
    creates = [r for r in results if r.task_type == "create_case"]
    if hunts:
        _print_hunt_table(hunts)
    if journeys:
        _print_journey_table(journeys)
    if creates:
        _print_create_table(creates)
    if bug_tasks or clean_tasks:
        _print_guided_table(bug_tasks, clean_tasks)


def _print_create_table(results: list[RunResult]) -> None:
    """CreateBench v2 stage A (QUA-2856): one row per (agent, model, arm) — how many
    episodes produced a VALID authored case, and why the others did not. Nothing is
    graded here; the grade of the authored cases is QUA-2857's."""
    from .create.runner import summary

    table = Table(title="CreateBench — authored cases (stage A)")
    for col in ("agent", "model", "arm", "briefs", "valid", "created", "flags",
                "no case", "excluded", "$/ep", "min/ep"):
        table.add_column(col)
    for row in summary(results):
        n = row["episodes"]
        cost = row["cost_per_episode"]
        table.add_row(
            row["agent"], row["model"], row["arm"], str(row["briefs"]),
            f"{row['valid']}/{n}", f"{row['created']}/{n}",
            ", ".join(f"{k} {v}" for k, v in sorted(row["flags"].items())) or "—",
            ", ".join(f"{k} {v}" for k, v in sorted(row["no_case_reasons"].items())) or "—",
            str(row["excluded"]),
            ("—" if cost is None else f"${cost:.2f}")
            + (f" +{row['cost_unpriced']} unpriced" if row["cost_unpriced"] else ""),
            "—" if row["minutes_per_episode"] is None else f"{row['minutes_per_episode']:.1f}")
    console.print(table)
    versions = sorted({v for row in summary(results) for v in row["brief_versions"]})
    console.print(f"[dim]creation brief v{', v'.join(str(v) for v in versions) or '?'} · "
                  f"valid = a case was created and none of env_failure/dead/off_app/"
                  f"contaminated holds; `passed` is exactly that[/]")


def _print_journey_table(results: list[RunResult]) -> None:
    """Journey board: two numbers, never blended — completion (instruction
    following, verified on the device) and bug finding (found / present, false
    reports, F1 from the totals)."""
    from . import journey as _journey
    from .failures import is_excluded

    def pct(v):
        return "—" if v is None else f"{v:.0%}"

    rows = _journey.summary(results)
    excluded = sum(1 for r in results if is_excluded(r.metrics or {}))
    public, heldout = _journey.split_heldout(rows)

    def ranking(block: list[dict], title: str, prefix: str) -> None:
        table = Table(title=title)
        # `Episodes` is scored/PLANNED, because an excluded episode is invisible in every
        # other column: one real run scored 14 of 30 planned episodes (an exhausted
        # account ate the rest) and the board said "14 episodes". `Cut` is truncation,
        # which scores as not completed AND as every seeded bug missed, so it belongs
        # beside both numbers. Completion carries its unscored count in the same cell —
        # a percentage over 15 of 34 episodes is not the same claim as one over 34.
        # `Integrity` is the ranking key (clean-run integrity @200, shown with the
        # false-alarm count it is computed from, since the percentage is 0% for every
        # rate above ~3%); `$/ep` and `min/ep` are cost and agent time per episode
        # (QUA-2780) — an unpriced model prints `—` and the count, never $0.00.
        for col, just in (("#", "right"), ("Agent + Model", "left"), ("Arm", "left"),
                          ("Episodes", "right"), ("Cut", "right"),
                          ("Integrity", "right"),
                          ("Done clean", "right"), ("Done seeded", "right"),
                          ("Completion", "right"), ("Bugs found", "right"), ("False rep.", "right"),
                          ("Prec.", "right"), ("Recall", "right"), ("F1", "right"),
                          ("Steps", "right"), ("$/ep", "right"), ("min/ep", "right")):
            table.add_column(col, justify=just)
        for i, row in enumerate(block, 1):
            eps = (f"{row['episodes']}/[yellow]{row['planned_episodes']}[/]"
                   if row["excluded_episodes"] else str(row["episodes"]))
            completion = f"[bold]{pct(row['completion'])}[/]"
            if row["completion_unscored"]:
                completion += f" [dim]({row['completion_unscored']} un)[/]"
            # A row that mixes corpus versions is not one measurement: starred here,
            # explained in the note under the table.
            who = f"{row['agent']} · {row['model']}" + ("[yellow]*[/]" if row.get("mixed_corpus") else "")
            who += _journey.selection_tag(row)
            if tag := _journey.grounding_tag(row):
                # Shown, never ranked against grounding-checked rows (QUA-3828).
                who += f" [yellow]({tag})[/]"
            money = _journey.cost_cells(row)
            table.add_row(f"{prefix}{i}", who, row["condition"], eps,
                          f"[yellow]{row['truncated']}[/]" if row["truncated"] else "0",
                          _journey.integrity_cell(row),
                          f"{row['clean_completed']}/{row['clean_episodes']}",
                          f"{row['seeded_completed']}/{row['seeded_episodes']}",
                          completion,
                          f"{row['bugs_found']}/{row['bugs_present']}", str(row["false_reports"]),
                          pct(row["precision"]), pct(row["recall"]), f"[bold]{pct(row['f1'])}[/]",
                          "—" if row["avg_steps"] is None else f"{row['avg_steps']:.0f}",
                          money["cost"], money["minutes"])
        console.print(table)
        console.print(f"[dim]{_journey.corpus_note(block)}[/]")
        if any(_journey.grounding_tag(r) for r in block):
            console.print(f"[yellow]{_journey.NOT_RANKED_NOTE}[/]")

    def rates(block: list[dict], title: str, prefix: str) -> None:
        # The Rates block: the two numbers a QA team budgets against, each with an
        # interval, kept OUT of the ranking table above (already 17 columns wide; it
        # carries the integrity point that ranks it, this block carries the intervals).
        # Blocker recall is its own line under the table —
        # it is the one severity-aware number, and it is not folded into anything.
        rt = Table(title=title)
        for col, just in (("#", "right"), ("Agent + Model", "left"), ("Arm", "left"),
                          ("False alarm / clean case", "right"),
                          ("Catch / seeded defect", "right"),
                          (f"Clean-run integrity @{_journey.INTEGRITY_N}", "right")):
            rt.add_column(col, justify=just)
        for i, row in enumerate(block, 1):
            c = _journey.rates_cells(row)
            rt.add_row(f"{prefix}{i}", f"{row['agent']} · {row['model']}"
                       f"{_journey.selection_tag(row)}", row["condition"],
                       c["false_alarm"], c["catch"], c["integrity"])
        console.print(rt)
        for i, row in enumerate(block, 1):
            c = _journey.rates_cells(row)
            console.print(f"  {prefix}{i}. blocker recall (functional L4+L3) — "
                          f"{row['agent']} · {row['model']}{_journey.selection_tag(row)} · "
                          f"{row['condition']}: [bold]{c['blocker']}[/]")

    # Public block first; the held-out block UNDER it, its own table with its own
    # numbering (H1, H2…) — the two are never blended into one row, and a reader
    # must not be able to mistake one for the other.
    held_apps = max((r.get("heldout_apps") or 0) for r in heldout) if heldout else 0
    held_title = f"Held-out ({held_apps} app{'s' if held_apps != 1 else ''})"
    if public or not heldout:
        ranking(public, "Test-case runs — bug finding (ranked) and completion", "")
    if heldout:
        ranking(heldout, f"{held_title} — never blended into the public rows", "H")
    else:
        # No held-out block. Printed at the same weight as the table so a public-only
        # board cannot be read, or pasted, as a complete one.
        console.print(f"[yellow]{_journey.NO_HELDOUT_NOTE}[/]")
    console.print("[dim]Episodes = scored/planned · Cut = step budget exhausted (not completed, "
                  "all seeded bugs missed) · (N un) = completion unscored · Integrity = "
                  f"P(no false alarm over {_journey.INTEGRITY_N} clean cases) (false-alarm "
                  "clean episodes / clean episodes) · $/ep = mean over priced episodes · "
                  "min/ep = median agent wall-clock[/]")
    console.print(f"[dim]{_journey.RANKING_NOTE}[/]")
    if any(r.get("mixed_corpus") for r in rows):
        console.print(f"[yellow]{_journey.MIXED_CORPUS_NOTE}[/]")
    if excluded:
        console.print(f"[dim]{excluded} episode(s) excluded from every number above "
                      f"(env/infra failure, contamination, unclean MCP session or rate "
                      f"limit)[/]")
    if note := _journey.integrity_note(rows):
        console.print(f"[yellow]{note}[/]")

    if public or not heldout:
        rates(public, "Rates — per clean case and per seeded defect (95% interval)", "")
    if heldout:
        rates(heldout, f"Rates — {held_title}", "H")
    console.print(f"[dim]{_journey.RATES_LEGEND}[/]")

    apps = _journey.summary(results, by_app=True)
    if len({r["app"] for r in apps}) > 1:
        t2 = Table(title="Per app")
        for col, just in (("App", "left"), ("Excl.", "right"), ("Trunc.", "right"),
                          ("Done clean", "right"), ("Done seeded", "right"),
                          ("Bugs found", "right"), ("False rep.", "right"), ("F1", "right")):
            t2.add_column(col, justify=just)
        for row in sorted(apps, key=lambda r: (bool(r.get("heldout")), r["app"])):
            t2.add_row(row["app"] + (" [dim](held-out)[/]" if row.get("heldout") else ""),
                       str(row["excluded_episodes"]), str(row["truncated"]),
                       f"{row['clean_completed']}/{row['clean_episodes']}",
                       f"{row['seeded_completed']}/{row['seeded_episodes']}",
                       f"{row['bugs_found']}/{row['bugs_present']}", str(row["false_reports"]),
                       pct(row["f1"]))
        console.print(t2)

    per_case: dict[str, list[RunResult]] = {}
    for r in results:
        if not is_excluded(r.metrics or {}):
            per_case.setdefault(r.task_id, []).append(r)
    detail = Table(title="Per episode")
    for col in ("Case", "Version", "Expected", "Reported", "Completed", "Oracle",
                "Bugs", "False rep.", "Steps"):
        detail.add_column(col, justify="left" if col in ("Case", "Version", "Oracle") else "right")
    for tid, rs in sorted(per_case.items()):
        for r in rs:
            m = r.metrics or {}
            case, version = _journey.split_task_id(tid)
            done = m.get("completed")
            oracle = m.get("oracle") or {}
            # An episode whose completion is UNSCORED is neither yes nor no, and the
            # oracle column says which way it was unscored — a null `ok` on a db oracle
            # is a harness fault, not an agent result.
            ok = oracle.get("ok")
            detail.add_row(case, m.get("version") or version, str(m.get("expected_verdict")),
                           str(m.get("reported_verdict")),
                           "[green]yes[/]" if done else ("[dim]—[/]" if done is None else "[red]no[/]"),
                           f"{oracle.get('mode') or '—'}:"
                           f"{'holds' if ok else ('—' if ok is None else 'violated')}",
                           f"{len(m.get('bugs_found') or [])}/{len(m.get('bugs_present') or [])}",
                           str(m.get("false_reports")),
                           # A truncated episode scores as not completed and as every
                           # seeded bug missed — the step count is the reason, so say so
                           # on the step count.
                           (f"[yellow]{m.get('hook_steps') or m.get('steps')} (cut)[/]"
                            if m.get("truncated") else str(m.get("hook_steps") or m.get("steps"))))
    console.print(detail)


def _print_guided_table(bug_tasks: list[RunResult], clean_tasks: list[RunResult]) -> None:
    """Guided leaderboard on three separate axes — Quality (weighted recall),
    Precision (false reports), Efficiency (speed on correct finds only) — since a
    blended number hides a lucky guesser. Ranked by Quality, then Efficiency."""
    from collections import defaultdict

    PRECISION_FLOOR = 0.7

    models = sorted({_lb.clean_model_name(r.model) for r in bug_tasks + clean_tasks})
    by: dict[tuple[str, str], list[RunResult]] = defaultdict(list)
    for r in bug_tasks:
        by[(_lb.clean_model_name(r.model), "bug")].append(r)
    for r in clean_tasks:
        by[(_lb.clean_model_name(r.model), "clean")].append(r)

    def live(rs: list[RunResult]) -> list[RunResult]:
        """Drop non-results — environment noise must not move a leaderboard."""
        from .failures import is_excluded
        return [r for r in rs if not is_excluded(r.metrics)]

    def axes(model: str) -> tuple[float, float, float, int, int, int]:
        bugs, cleans = live(by[(model, "bug")]), live(by[(model, "clean")])
        weights = [float(r.metrics.get("tier_weight") or 1.0) for r in bugs]
        earned = [w for w, r in zip(weights, bugs) if r.metrics.get("correct")]
        quality = (sum(earned) / sum(weights)) if weights else 0.0
        false_pos = sum(1 for r in cleans if r.metrics.get("false_positive"))
        reports = len(earned) + false_pos
        precision = (len(earned) / reports) if reports else 1.0
        effs = [float(r.metrics.get("efficiency") or 0.0) for r in bugs if r.metrics.get("correct")]
        efficiency = (sum(effs) / len(effs)) if effs else 0.0
        return quality, precision, efficiency, len(earned), len(bugs), false_pos

    table = Table(title="Guided tasks — Quality / Precision / Efficiency (never blended)")
    table.add_column("#", justify="right")
    table.add_column("Model")
    table.add_column("Quality", justify="right")
    table.add_column("Bugs correct", justify="right")
    table.add_column("Precision", justify="right")
    table.add_column("FP", justify="right")
    table.add_column("Efficiency", justify="right")
    table.add_column("Clean passed", justify="right")
    table.add_column("Avg calls", justify="right")
    table.add_column("Runs", justify="right")
    table.add_column("Infra", justify="right")

    ranked = sorted(models, key=lambda m: (-axes(m)[0], -axes(m)[2]))
    for i, model in enumerate(ranked, 1):
        quality, precision, efficiency, correct, n_bugs, fps = axes(model)
        cleans = live(by[(model, "clean")])
        allr = live(by[(model, "bug")]) + cleans
        infra = sum(1 for r in by[(model, "bug")] + by[(model, "clean")]
                    if r.metrics.get("infra_failure"))
        clean_pass = sum(1 for r in cleans if r.metrics.get("oracle_passed"))
        gated = "" if precision >= PRECISION_FLOOR else " ⚠"
        table.add_row(
            str(i), model,
            f"{quality:.2f}",
            f"{correct}/{n_bugs}" if n_bugs else "—",
            f"{precision:.2f}{gated}",
            str(fps),
            f"{efficiency:.2f}" if efficiency else "—",
            f"{clean_pass}/{len(cleans)}" if cleans else "—",
            f"{_avg_metric(allr, 'device_tool_calls'):.0f}",
            str(len(allr)),
            str(infra) if infra else "—",
        )
    console.print(table)
    console.print(f"[dim]Quality = Σ W·correct / Σ W (W: L1=1 L2=3 L3=6 L4=10) · "
                  f"⚠ = below the {PRECISION_FLOOR} precision floor · "
                  f"Infra = episodes excluded (no device activity, no report)[/]")


def _print_hunt_table(results: list[RunResult]) -> None:
    """One row per (agent, model) — the same model scores very differently
    through different CLIs. Renders `leaderboard.hunt_summary`, the same rows
    board.json stores, so the printed and stored numbers cannot drift."""
    rows = [row for row in _lb.hunt_summary(results) if row["episodes"]]
    if not rows:
        return

    table = Table(title="Bug hunt — Overall = weighted recall × speed − false-report cost")
    table.add_column("#", justify="right")
    table.add_column("Agent + Model", no_wrap=True)
    for col in ("Trials", "F1", "FP", "Avg/Step", "Avg/Token", "Overall"):
        table.add_column(col, justify="right")

    # One agent+model across two arms (raw vs mcp) is two rows — name the arm,
    # or the board prints twins.
    multi_cond = len({r["condition"] for r in rows}) > 1
    for i, row in enumerate(rows, 1):
        label = f"{row['agent']} · {row['model']}"
        if multi_cond:
            label += f" · {row['condition']}"
        table.add_row(
            str(i), label, str(row["trials"]),
            f"{row['f1']:.2f}", f"{row['fp_rate'] * 100:.0f}%",
            f"{row['avg_steps']:.0f}", f"{row['avg_tokens']:,.0f}",
            f"[bold]{row['overall'] * 100:.1f}%[/]",
        )
    console.print(table)


def _result_paths(runs_dir: Path, results: list[RunResult]) -> list[Path]:
    """On-disk result.json for each result, resolved against the runs dir (results
    store their episode dir relative; pre-relative ones store it absolute)."""
    out = []
    for r in results:
        d = resolve_artifact_dir(runs_dir, r)
        if d is not None:
            out.append(d / "result.json")
    return out


def _push_leaderboard(
    rows: list[dict],
    result_paths: list[Path],
    webhook_url: str | None,
    token: str | None,
) -> None:
    """Upsert these models into the sheet's Leaderboard tab, keyed by model name;
    models not in this push are left untouched."""
    if not webhook_url:
        raise click.ClickException(
            "No webhook URL. Pass --webhook-url or set QUALGENT_SHEET_WEBHOOK_URL."
        )
    # Guard against a value that still carries an inline comment / stray whitespace.
    webhook_url = webhook_url.split("#", 1)[0].strip()
    if token:
        token = token.split("#", 1)[0].strip()

    detail: list[dict] = []
    for path in result_paths:
        row = _flatten_result_for_sheet(path)
        if row is not None:
            detail.append(row)

    detail_columns: list[str] = []
    seen: set[str] = set()
    for r in detail:
        for k in r:
            if k not in seen:
                seen.add(k)
                detail_columns.append(k)

    payload: dict = {
        "mode": "leaderboard",
        "leaderboard": {
            "rows": rows,
            "metrics": [
                {"key": k, "title": t, "lower_is_better": lb}
                for k, t, lb in _LEADERBOARD_METRICS
            ],
            "detail": detail,
            "detail_columns": detail_columns,
        },
    }
    if token:
        payload["token"] = token

    import httpx

    try:
        resp = httpx.post(webhook_url, json=payload, timeout=60.0, follow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise click.ClickException(f"Failed to post to Google Sheet: {exc}")
    if data.get("error"):
        raise click.ClickException(f"Sheet rejected the request: {data['error']}")
    models = ", ".join(r["model"] for r in rows)
    console.print(
        f"[green]Upserted[/] {len(rows)} model(s) into the 'Leaderboard' tab "
        f"[dim]({models})[/] — other models left untouched."
    )


def _agent_models(agent: str) -> list[str]:
    from .adapters.external import MODEL_NONE, external_manifest
    external = external_manifest(ADAPTER_REGISTRY.get(agent))
    if external is not None:
        # A harness with no single model is boarded as `none`; one whose model is the
        # run's needs --models (QUA-3829).
        if external.model_free:
            return [MODEL_NONE]
        raise click.UsageError(f"--agent {agent} takes its model from the run: pass --models")
    return AGENT_MODELS.get(agent, ["default"])


# ── helpers ────────────────────────────────────────────────────────────────────

def _flatten_result_for_sheet(path: Path) -> dict | None:
    """Flatten one run's result.json into a spreadsheet row. run_id is unique and
    the sheet dedupes on it, so re-pushing is safe."""
    try:
        d = json.loads(path.read_text())
    except Exception:
        return None

    row: dict = {
        "run_id": path.parent.name,
        "started_at": d.get("started_at"),
        "ended_at": d.get("ended_at"),
        "wall_time_sec": d.get("wall_time_sec"),
        "task_id": d.get("task_id"),
        "task_type": d.get("task_type"),
        "agent": d.get("agent"),
        "model": _lb.clean_model_name(d.get("model") or ""),
        "condition": d.get("condition"),
        "trial": d.get("trial"),
        "passed": d.get("passed"),
        "score": d.get("score"),
        "weighted_score": d.get("weighted_score"),
        "exit_code": d.get("exit_code"),
        "failure_reason": d.get("failure_reason") or "",
    }
    for k, v in (d.get("criteria") or {}).items():
        row[f"crit_{k}"] = v

    metrics = d.get("metrics") or {}

    # Token usage + cost deliberately not exported — the leaderboard reports
    # correctness/speed, not spend. The values still live in result.json.

    for k in (
        "device_tool_calls", "bench_run_routine_calls",
        "bench_list_routines_calls", "transcript_chars",
    ):
        if k in metrics:
            row[f"metric_{k}"] = metrics[k]
    return row


def _resolve_model(agent: str, model: str) -> str:
    return model




# ── qualgent-bench corpus-report ──────────────────────────────────────────────

@main.command("corpus-report")
@click.option("--json", "as_json", is_flag=True,
              help="Print the report as JSON (the format `--out` writes).")
@click.option("--root", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="A data root holding test-cases/ (default: the packaged corpus) — e.g. "
                   "an older version exported with `git archive <commit> "
                   "src/qualgentbench/data | tar -x -C DIR`, then DIR/src/qualgentbench/data.")
@click.option("--out", "out_path", type=click.Path(dir_okay=False, path_type=Path),
              default=None, help="Write the JSON report to this file.")
@click.option("--quotas", "quotas_path", type=click.Path(dir_okay=False, path_type=Path),
              default=None,
              help="A quota file (YAML/JSON; format in quotas.py): adds per-app and total "
                   "case and defect-bucket deltas against it. A file naming a held-out app "
                   "is refused.")
def corpus_report_cmd(as_json: bool, root: Path | None, out_path: Path | None,
                      quotas_path: Path | None) -> None:
    """Describe the journey corpus at one corpus version: case, seeded-instance and
    defect counts, the defect-class mix against the plan's targets, and each app's
    journey APK sha256. The held-out split, when QGB_HELDOUT_DIR names one, appears as
    totals only. Byte-identical output for identical corpus files."""
    from . import corpus_report, quotas

    try:
        report = corpus_report.build(root, quotas_path)
    except corpus_report.CorpusReportError as exc:
        raise click.ClickException(str(exc)) from exc
    text = corpus_report.dumps(report)
    unclassified = report["mix"]["corpus"]["unclassified"]
    if unclassified:
        click.echo(f"warning: {len(unclassified)} defect(s) have no class from the "
                   f"vocabulary; counted as unclassified in the mix", err=True)
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text)
    if as_json:
        click.echo(text, nl=False)
        return
    if out_path:
        click.echo(f"wrote {out_path}")
        return
    pub = report["public"]
    lines = [f"corpus_version {report['corpus_version']} ({report['generated_from']})",
             f"  public: {pub['cases']} cases over {len(pub['apps'])} apps, "
             f"{pub['seeded_cases']} seeded ({pub['seeded_instances']} instances), "
             f"{pub['clean_only_cases']} clean-only, {pub['defects']} defects"]
    for app_id, a in pub["apps"].items():
        lines.append(f"    {app_id:18s} {a['cases']:3d} cases {a['seeded']:3d} seeded "
                     f"{a['instances']:3d} inst {a['defects']:3d} defects "
                     f"apk {(a['apk_sha256'] or '-')[:12]}")
    held = report["heldout"]
    lines.append("  held-out: " + (f"{held['cases']} cases over {held['apps']} apps, "
                                   f"{held['instances']} instances" if held
                                   else "none configured"))
    lines.append("  mix:")
    for b in report["mix"]["corpus"]["buckets"]:
        lines.append(f"    {b['bucket']:16s} {b['n']:3d} {b['share']:6.1f}% "
                     f"(target {b['target']:.0f}%)")
    if "quotas" in report:
        lines.append("  quotas:")
        lines.extend("  " + line for line in quotas.render(report["quotas"]))
    click.echo("\n".join(lines))


# ── qualgent-bench list-cases ─────────────────────────────────────────────────

@main.command("list-cases")
@click.option("--app", "app_filter", default=None, help="Only these app id(s), comma-separated.")
@click.option("--tier", "tier_filter", default=None, help="Only the apps of these tier(s).")
@click.option("--case", "case_filter", multiple=True, metavar="ID[,ID...]",
              help="Only these case id(s).")
@_case_filter_options
@click.option("--json", "as_json", is_flag=True,
              help="One JSON object per case VERSION (clean, seeded), one per line.")
@click.option("--ids", "ids_only", is_flag=True,
              help="Only the case ids, one per line: the format `--cases-file` reads.")
def list_cases_cmd(app_filter: str | None, tier_filter: str | None,
                   case_filter: tuple[str, ...], selection: str | None,
                   case_difficulty: tuple[str, ...], tags: tuple[str, ...],
                   defect_type: tuple[str, ...], cases_file: Path | None, as_json: bool, ids_only: bool) -> None:
    """List the journey test cases with their difficulty label and tags. Takes the same
    case filters as `run`, so it shows what a run with those filters covers. Held-out
    cases are listed only when QGB_HELDOUT_DIR is set."""
    from . import corpus as _corpus
    from . import difficulty as _difficulty
    from . import journey as _journey
    from .selection import Filters

    if as_json and ids_only:
        raise click.UsageError("--json and --ids are two output formats; give one")
    scope = _case_scope(tier_filter, app_filter, case_filter,
                        Filters.of(selection, case_difficulty, tags, cases_file, defect_type))
    try:
        labels = _difficulty.labels()
    except _difficulty.DifficultyError as exc:
        raise click.ClickException(str(exc)) from exc
    rows: list[dict] = []
    for suite in _select_apps(tier_filter, app_filter):
        app = suite["app"]
        for task in _journey.journey_tasks(suite):
            spec = task.bug_spec or {}
            cid = str(spec.get("case_id") or "")
            if scope.cases is not None and cid not in scope.cases:
                continue
            label = labels.get(cid) or {}
            # The first seven keys are the ones the lab's own lister prints; keep them.
            rows.append({"app_id": str(app["id"]), "case_id": cid,
                         "version": str(spec.get("version") or ""), "task_id": task.id,
                         "heldout": _corpus.is_heldout(str(app["id"])),
                         "platform": str(app.get("platform") or "android"),
                         "bugs": len(spec.get("active_bugs") or []),
                         "case_difficulty": label.get("case_difficulty"),
                         "tags": list(label.get("tags") or []),
                         "defect_types": list(label.get("defect_types") or []),
                         "hard_types": label.get("hard_types")})
    if as_json:
        for row in rows:
            click.echo(json.dumps(row, sort_keys=True))
        return
    cases = {r["case_id"]: r for r in rows}
    if ids_only:
        for cid in cases:
            click.echo(cid)
        return
    wide = max((len(c) for c in cases), default=4)
    apps_wide = max((len(r["app_id"]) for r in rows), default=3)
    click.echo(f"{'case':{wide}s}  {'app':{apps_wide}s}  level  tags")
    for cid, r in cases.items():
        shown = r["tags"] + (["(held-out)"] if r["heldout"] else [])
        click.echo(f"{cid:{wide}s}  {r['app_id']:{apps_wide}s}  "
                   f"{r['case_difficulty'] or '-':5s}  {', '.join(shown) or '-'}")
    click.echo(f"\n{len(cases)} case(s)" + (f"  ·  selection id {scope.selection_id}"
                                            if scope.selection_id else ""))


# ── qualgent-bench checkpoint ─────────────────────────────────────────────────

@main.group("checkpoint")
def checkpoint_group() -> None:
    """Hand a run to another machine: export, import and inspect checkpoints.

    A checkpoint carries RESULTS ONLY — the plan, the schedule and every completed
    episode's small scoring files. Agent config homes, transcripts, evidence and app
    snapshots stay on the machine that produced them, so a bundle can be sent to
    someone who will finish the run on their own credentials.
    """


def _checkpoint_or_exit(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except _checkpoint.CheckpointError as exc:
        raise click.ClickException(str(exc)) from exc


@checkpoint_group.command("export")
@click.argument("run_id")
@click.option("-o", "--output", default=None, type=click.Path(path_type=Path),
              help="Bundle path, or a directory to write the default name into. "
                   "Default: ./qgb-checkpoint-<run_id>-seg<N>.tar.gz")
@click.option("--runs-dir", default=default_runs_dir, show_default=DEFAULT_RUNS_DIR_DISPLAY,
              type=click.Path(path_type=Path),
              help="Directory holding _runs/<run_id> and the episode dirs.")
def checkpoint_export(run_id: str, output: Path | None, runs_dir: Path) -> None:
    """Pack RUN_ID's completed episodes into a portable bundle.

    Interrupted episodes are moved to runs/_discarded/ first, so a partial episode
    can never ship as a result. The export aborts, writing nothing, if any packed
    byte looks like a credential.
    """
    result = _checkpoint_or_exit(_checkpoint.export_bundle, runs_dir, run_id,
                                 output=output)
    m, c = result.manifest, result.counts
    if result.discarded:
        console.print(f"[yellow]Discarded {len(result.discarded)} interrupted "
                      f"episode(s)[/] → {runs_dir / _checkpoint.DISCARDED_DIR / run_id}")
    console.print(f"[green]Exported[/] {result.path}")
    console.print(f"  run {m['run_id']} · segment {m['segment']} · "
                  f"{m['agent']} {m['model']} · {m['mode']}")
    console.print(f"  done {c['done']} · remaining {c['remaining']} · "
                  f"excluded {c['excluded']} · discarded {c['discarded']} · "
                  f"{c['files']} files")
    console.print(f"[dim]  finish it elsewhere: qualgent-bench checkpoint import "
                  f"{result.path.name}[/]")


@checkpoint_group.command("import")
@click.argument("bundle", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--runs-dir", default=default_runs_dir, show_default=DEFAULT_RUNS_DIR_DISPLAY,
              type=click.Path(path_type=Path),
              help="Directory to lay the run into.")
def checkpoint_import(bundle: Path, runs_dir: Path) -> None:
    """Lay BUNDLE's results under --runs-dir and print how to resume the run.

    Every file is checked against the manifest's sha256 and re-scanned before it is
    written. An existing run with different contents is refused, never merged.
    """
    result = _checkpoint_or_exit(_checkpoint.import_bundle, bundle, runs_dir)
    m = result.manifest
    console.print(f"[green]Imported[/] run {result.run_id} (segment {m['segment']}, "
                  f"exported by {m.get('host') or '?'}) → {runs_dir}")
    console.print(f"  {len(result.episodes)} episode(s), {len(result.written)} files, "
                  f"{m['counts']['remaining']} unit(s) still to run")
    # Launcher first: whoever is reading this was handed a bundle, so they have no
    # emulators booted and no adb wired up — which is the half `qualgent-bench run
    # --resume` leaves to the reader and `scripts/launch.py --resume` does for them.
    console.print("\n  Resume with:")
    console.print(f"    [bold]python3 scripts/launch.py {LAUNCHER_CONFIG} "
                  f"--resume {result.run_id}[/]")
    # The launcher's own default is `runs` beside the config (scripts/launch.py), not
    # the harness's.
    if str(runs_dir) != "runs":
        console.print(f"[dim]      needs `runs_dir: {runs_dir}` in {LAUNCHER_CONFIG} — "
                      f"the launcher takes the runs dir from the config, not a flag[/]")
    console.print(f"\n  or, with emulators you booted yourself:\n    {result.resume_command}")


@checkpoint_group.command("show")
@click.argument("target")
@click.option("--runs-dir", default=default_runs_dir, show_default=DEFAULT_RUNS_DIR_DISPLAY,
              type=click.Path(path_type=Path),
              help="Where to look when TARGET is a run id rather than a bundle.")
@click.option("--json", "as_json", is_flag=True, help="Print the manifest as JSON.")
def checkpoint_show(target: str, runs_dir: Path, as_json: bool) -> None:
    """Print the manifest and the remaining units of a bundle or a run id."""
    view = _checkpoint_or_exit(_checkpoint.describe, target, runs_dir=runs_dir)
    if as_json:
        click.echo(json.dumps(view, indent=2))
        return

    counts = view.get("counts") or {}
    scope = view.get("scope") or {}
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(style="dim")
    table.add_column()
    for label, value in (
        ("run", view.get("run_id")),
        ("segment", view.get("segment")),
        ("agent / model", f"{view.get('agent')} {view.get('model')}"),
        ("mode / trials", f"{view.get('mode')} · {view.get('trials')} trial(s)"),
        ("scope", (f"{', '.join(scope.get('apps') or []) or '—'} "
                   f"({scope.get('episodes', '?')} episodes)")),
        ("harness", (f"{view.get('package_version')} · "
                     f"image {view.get('image_digest') or 'none'}")),
        ("exported", f"{view.get('created_at')} on {view.get('host')}"),
        ("counts", " · ".join(f"{k} {v}" for k, v in counts.items())),
    ):
        table.add_row(label, str(value))
    console.print(Panel(table, title="checkpoint", border_style="cyan"))

    remaining = view.get("remaining") or []
    if not remaining:
        console.print("[green]Nothing remaining — the run is complete.[/]")
        return
    units = Table(title=f"Remaining units ({len(remaining)})", show_lines=False)
    for column in ("app", "task", "kind", "trial"):
        units.add_column(column)
    for unit in remaining[:_CHECKPOINT_SHOW_LIMIT]:
        units.add_row(str(unit.get("app") or "—"), str(unit.get("task") or "—"),
                      str(unit.get("kind") or "—"), str(unit.get("trial")))
    console.print(units)
    if len(remaining) > _CHECKPOINT_SHOW_LIMIT:
        console.print(f"[dim]… {len(remaining) - _CHECKPOINT_SHOW_LIMIT} more "
                      f"(use --json for all)[/]")


# ── qualgent-bench create-arm ─────────────────────────────────────────────────

@main.group("create-arm")
def create_arm_group() -> None:
    """CreateBench v2 creation arms: resolve and smoke-test the PRIVATE authoring
    surface an arm pins (QualGent-MCP + the DevLoop creator template).

    An arm is two pins, each a local checkout or git URL plus a ref, given in a
    config's `create_arm:` block or as SRC@REF options. The private text behind them
    is read at run time and written only under the runs/cache dirs, never into this
    repository.
    """


def _create_arm_options(fn):
    for opt in reversed([
        click.option("--config", "config_path", default=None,
                     type=click.Path(exists=True, dir_okay=False, path_type=Path),
                     help="Take the arm from this config's `create_arm:` block."),
        click.option("--qualgent-mcp", "qualgent_mcp", default=None, metavar="SRC@REF",
                     help="QualGent-MCP checkout path or git URL, '@', and a ref."),
        click.option("--devloop", default=None, metavar="SRC@REF",
                     help="DevLoop-MCP checkout path or git URL, '@', and a ref."),
        click.option("--template", default=None,
                     help="The creator template's path inside DevLoop-MCP."),
        click.option("--qualgent-tools", default=None,
                     help="`template` (default), `all`, or a comma-separated tool list."),
        click.option("--name", default=None, help="The arm's name (manifest label)."),
    ]):
        fn = opt(fn)
    return fn


def _create_arm_spec(config_path, qualgent_mcp, devloop, template, qualgent_tools, name):
    """(CreateArm, base dir for relative paths) from a config and/or CLI options."""
    from .config import CreateArm
    from .create.arm import ArmError, parse_pin

    base = Path.cwd()
    data: dict = {}
    if config_path is not None:
        cfg = _load_config_or_exit(config_path)
        if cfg.create_arm is None and not (qualgent_mcp and devloop):
            raise click.ClickException(f"{config_path} has no `create_arm:` block")
        if cfg.create_arm is not None:
            data = cfg.create_arm.model_dump()
        base = config_path.parent.resolve()
    try:
        if qualgent_mcp:
            data["qualgent_mcp"] = parse_pin(qualgent_mcp).model_dump()
        if devloop:
            data["devloop"] = parse_pin(devloop).model_dump()
    except ArmError as exc:
        raise click.ClickException(str(exc)) from exc
    if template:
        data["template"] = template
    if qualgent_tools:
        data["qualgent_tools"] = (qualgent_tools if qualgent_tools in ("template", "all")
                                  else [t.strip() for t in qualgent_tools.split(",")
                                        if t.strip()])
    if name:
        data["name"] = name
    missing = [k for k in ("qualgent_mcp", "devloop") if k not in data]
    if missing:
        raise click.ClickException(
            "an arm needs both pins; missing " + ", ".join(f"--{m.replace('_', '-')}"
                                                           for m in missing))
    try:
        return CreateArm.model_validate(data), base
    except Exception as exc:  # noqa: BLE001 — pydantic's message is the useful part
        raise click.ClickException(f"invalid arm: {exc}") from exc


@create_arm_group.command("resolve")
@_create_arm_options
@click.option("--json", "as_json", is_flag=True, help="Print the arm manifest as JSON.")
def create_arm_resolve(config_path, qualgent_mcp, devloop, template, qualgent_tools, name,
                       as_json: bool) -> None:
    """Resolve both pins to commit SHAs and read the creator template. Fails (exit 1)
    on a ref that does not resolve, a missing template or a template with no QualGent
    tool list. Prints hashes and tool names only, never private text."""
    from .create.arm import ArmError, resolve_arm

    spec, base = _create_arm_spec(config_path, qualgent_mcp, devloop, template,
                                  qualgent_tools, name)
    try:
        arm = resolve_arm(spec, base_dir=base)
    except ArmError as exc:
        raise click.ClickException(str(exc)) from exc
    manifest = arm.manifest()
    if as_json:
        click.echo(json.dumps(manifest, indent=2))
        return
    console.print(f"[green]arm {manifest['name']}[/]")
    for role in ("qualgent_mcp", "devloop"):
        m = manifest[role]
        console.print(f"  {role:<13} {m['sha'][:12]}  ({m['ref']} in {m['source']})")
    console.print(f"  {'template':<13} {manifest['devloop']['template']}  "
                  f"sha256 {manifest['devloop']['template_sha256'][:12]}")
    tools = manifest["qualgent_tools"]
    console.print(f"  {'tools':<13} {manifest['tools_policy']}: "
                  f"{tools if tools == 'all' else ', '.join(tools)}")


@create_arm_group.command("smoke")
@_create_arm_options
@click.option("--runs-dir", default=default_runs_dir, show_default=DEFAULT_RUNS_DIR_DISPLAY,
              type=click.Path(path_type=Path),
              help="The smoke episode lands in <runs-dir>/_create_smoke/<timestamp>/.")
@click.option("--json", "as_json", is_flag=True, help="Print the smoke report as JSON.")
def create_arm_smoke(config_path, qualgent_mcp, devloop, template, qualgent_tools, name,
                     runs_dir: Path, as_json: bool) -> None:
    """Offline, no device: install QualGent-MCP at the pinned ref, run it over stdio
    against the fake QualGent API, and create one case. Passes when the tool list,
    the test-case guide and `create_test_case` all answer and `authored_case.json`
    lands in the smoke episode dir with its serialized steps."""
    from datetime import UTC, datetime

    from .create.arm import ArmError, materialize_qualgent_mcp, probe_arm, resolve_arm

    spec, base = _create_arm_spec(config_path, qualgent_mcp, devloop, template,
                                  qualgent_tools, name)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    episode_dir = Path(runs_dir).expanduser() / "_create_smoke" / f"{stamp}_{spec.name}"
    try:
        arm = resolve_arm(spec, base_dir=base)
        exe = materialize_qualgent_mcp(arm.qualgent_mcp)
        report = _run_async(probe_arm(arm, episode_dir, command=exe))
    except ArmError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report, indent=2))
        return
    console.print(f"[green]smoke passed[/] arm {spec.name} · QualGent-MCP "
                  f"{arm.qualgent_mcp.sha[:12]} ({report['server']['tools']} tools, "
                  f"{len(report['offered_tools'])} offered)")
    console.print(f"  created   {report['created_id']}")
    console.print(f"  artifact  {report['authored_case']}")
    console.print(f"  requests  {report['requests']} "
                  f"({', '.join(c['tool'] for c in report['calls'])})")
    console.print(f"  version   {report['version_number']} (create + one update)")
    console.print(report["serialized_steps"], markup=False, highlight=False)


# ── qualgent-bench stage / stage-check (QUA-3844) ────────────────────────────

_STAGE_AFTER = """\
The app is installed, its data is cleared, and it is NOT running; the launcher is in
front. Start your explorer against this state now. While it runs:
  - do not install, reinstall, update or uninstall the app;
  - do not clear its data (`pm clear`, Settings > Storage > Clear data);
  - do not show this output or the staging record to the agent under test.
Any of the first two removes the defect flags file, and the app then runs with EVERY
seeded defect on, which is not the configuration you staged."""


def _stage_suite(app_id: str) -> tuple[dict, dict]:
    """(suite, test-case doc) for a benchmark app that has a journey test-case file."""
    from . import journey as _journey

    suites = _select_apps(None, app_id)
    doc = _journey.load_cases(app_id)
    if not doc:
        have = sorted(s["app"]["id"] for s in _select_apps(None, None)
                      if _journey.has_cases(s["app"]["id"]))
        raise click.ClickException(
            f"{app_id} has no journey test-case file, so it has no defect list to stage "
            f"from. Apps that can be staged: {', '.join(have)}")
    return suites[0], doc


def _stage_defect_ids(doc: dict) -> list[str]:
    return [str(d["id"]) for d in (doc.get("defects") or []) if d.get("id")]


@main.command("stage")
@click.option("--app", "app_id", required=True,
              help="Benchmark app id, e.g. fossify-contacts. `--app X --list-defects` "
                   "prints the defect ids that app's build carries.")
@click.option("--device", "--serial", "serial", default=None,
              help="adb serial of the Android emulator to stage on (e.g. emulator-5554).")
@click.option("--config", "configuration", default=None,
              help="`clean` (no defect on), an exploration configuration name (s1, s2, "
                   "...; listed by --list-defects) or a comma-separated list of defect "
                   "ids (e.g. contact-delete-broken,phone-number-dropped).")
@click.option("--list-defects", is_flag=True,
              help="Print the app's defect ids (with class and kind) and exit. Touches "
                   "no device.")
@click.option("--record", "record_file", type=click.Path(dir_okay=False, path_type=Path),
              default=None,
              help="Where to write the staging record that `stage-check` reads. Default: "
                   "~/.qualgentbench/staging/<serial>__<app>.json.")
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
@click.option("-v", "--verbose", is_flag=True, help="Log every staging step.")
def stage_cmd(app_id: str, serial: str | None, configuration: str | None,
              list_defects: bool, record_file: Path | None, as_json: bool,
              verbose: bool) -> None:
    """Install a benchmark app on an Android emulator and switch on a chosen set of
    seeded defects. No agent is started.

    \b
    Examples:
      qualgent-bench stage --app fossify-contacts --list-defects
      qualgent-bench stage --app fossify-contacts --device emulator-5554 --config clean
      qualgent-bench stage --app fossify-contacts --device emulator-5554 \\
          --config contact-delete-broken,phone-number-dropped

    \b
    What it does, in order: downloads (or reuses) the app's benchmark build, which is
    the same APK for clean and seeded runs; installs it; clears its data; applies the
    benchmark's usual start state (permissions granted, portrait, animations off, the
    app's fixture data, the device clock pinned to QGB_DEVICE_CLOCK, default
    2026-09-16 10:00); writes the defect
    flags file `files/qgb_flags.txt` in the app's private data and reads it back; stops
    the app and goes to the home screen. Then it prints which defects are on.

    \b
    The device must be one nobody else is using: staging clears the app's data and
    changes device settings (clock, rotation, animation scales).

    \b
    After the explorer run, confirm the flags survived:
      qualgent-bench stage-check --device <serial> --app <app>
    """
    from . import journey as _journey
    from . import staging as _staging

    _setup_logging(verbose)
    suite, doc = _stage_suite(app_id)
    known = _stage_defect_ids(doc)
    if list_defects:
        meta = _journey.load_defect_meta(doc)
        if as_json:
            click.echo(json.dumps({"app": app_id, "defects": [
                {"id": i, **(meta.get(i) or {})} for i in known]}, indent=2))
            return
        click.echo(f"{app_id}: {len(known)} defect(s) in its benchmark build")
        for i in known:
            m = meta.get(i) or {}
            click.echo(f"  {i:<44} {m.get('class') or '':<18} {m.get('kind') or ''}")
        from . import exploration_configs as _ec
        for name, c in _ec.named(app_id).items():
            state = "checked" if c.get("checked") else "not checked"
            click.echo(f"  configuration {name} ({state}): {', '.join(c.get('defects') or [])}")
        return
    if not serial or not configuration:
        raise click.UsageError("--device and --config are required (or use --list-defects)")
    from . import exploration_configs as _ec
    named_rows = _ec.named(app_id)
    named = {n: list(c.get("defects") or []) for n, c in named_rows.items()}
    try:
        active = _staging.parse_configuration(configuration, known, named)
    except _staging.StagingError as exc:
        raise click.ClickException(str(exc)) from exc
    config_name = configuration.strip() if configuration.strip() in named else None
    if config_name and not named_rows[config_name].get("checked"):
        click.echo(f"warning: configuration {config_name} of {app_id} has not passed its "
                   "configuration check on a device (docs/exploration-track.md); a defect "
                   "in it may be masked by another", err=True)

    app = suite["app"]
    package = str(app.get("package") or "")
    if str(app.get("platform") or "android") != "android" or not package:
        raise click.ClickException(f"{app_id} is not an Android app with a package id")
    apk = _resolve_app_apk(app, suite, mode="journey")
    if not apk.exists():
        raise click.ClickException(f"no APK for {app_id} (looked for {apk})")
    if not as_json:
        click.echo(f"Staging {app_id} on {serial} ({'clean' if not active else 'seeded'})…")
    try:
        record = _run_async(_staging.stage_app(
            serial=serial, app_id=app_id, package=package, apk_path=apk, active=active,
            device_setup=suite.get("device_setup"),
            shared_storage=suite.get("shared_storage"),
            configuration_name=config_name))
    except _staging.StagingError as exc:
        raise click.ClickException(f"staging failed: {exc}") from exc
    path = record_file or _staging.record_path(serial, app_id)
    record.save(path)

    if as_json:
        click.echo(json.dumps({
            "ok": True, "app": app_id, "serial": serial, "package": package,
            "configuration": record.configuration, "defects_on": record.active_defects,
            "apk_sha256": record.apk_sha256, "record": str(path),
            "warnings": record.warnings}, indent=2))
        return
    click.echo(f"Staged {app_id} on {serial}")
    click.echo(f"  package     {package}")
    click.echo(f"  build       {apk.name}  sha256 {record.apk_sha256[:16]}…"
               + ("  (confirmed on device)" if record.installed_apk_sha256 else ""))
    if active:
        click.echo(f"  defects on  {len(active)}: {', '.join(active)}")
    else:
        click.echo("  defects on  none (clean)")
    click.echo(f"  record      {path}")
    for w in record.warnings:
        click.echo(f"  warning     {w}")
    click.echo("")
    click.echo(_STAGE_AFTER)
    click.echo("")
    click.echo(f"After the run:  qualgent-bench stage-check --device {serial} --app {app_id}")


@main.command("stage-check")
@click.option("--app", "app_id", default=None, help="The app id given to `stage`.")
@click.option("--device", "--serial", "serial", default=None,
              help="The adb serial given to `stage`.")
@click.option("--record", "record_file", type=click.Path(dir_okay=False, path_type=Path),
              default=None, help="The staging record (default: the one `stage` wrote "
                                 "for --device and --app).")
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def stage_check_cmd(app_id: str | None, serial: str | None, record_file: Path | None,
                    as_json: bool) -> None:
    """Confirm that a staged app still has the defect flags `stage` wrote.

    Run it after the explorer finishes. Exit 0: the flags file is the one staging
    wrote, with the same defect ids, and the app was not reinstalled. Exit 1: it is
    missing or changed, so the run did not happen on the staged configuration (with
    no flags file the app turns every seeded defect on). Exit 2: no staging record.
    """
    from . import staging as _staging

    if record_file is None:
        if not (app_id and serial):
            raise click.UsageError("give --device and --app, or --record")
        record_file = _staging.record_path(serial, app_id)
    if not record_file.exists():
        click.echo(f"no staging record at {record_file}; run `qualgent-bench stage` first",
                   err=True)
        sys.exit(2)
    record = _staging.StagingRecord.load(record_file)
    res = _run_async(_staging.check_staging(record))
    if as_json:
        click.echo(json.dumps({"ok": res.ok, "app": record.app_id, "serial": record.serial,
                               "configuration": record.configuration,
                               "defects_on": record.active_defects,
                               "staged_at": record.staged_at, "problems": res.problems,
                               "notes": res.notes}, indent=2))
    else:
        what = (f"{len(record.active_defects)} defect(s): "
                f"{', '.join(record.active_defects)}" if record.active_defects else "clean")
        if res.ok:
            click.echo(f"OK  {record.app_id} on {record.serial}: the flags file staged at "
                       f"{record.staged_at} is intact ({what}).")
        else:
            click.echo(f"FAILED  {record.app_id} on {record.serial} (staged {what} at "
                       f"{record.staged_at}):")
            for p in res.problems:
                click.echo(f"  - {p}")
        for n in res.notes:
            click.echo(f"  note: {n}")
    sys.exit(0 if res.ok else 1)


# ── qualgent-bench crawler-run / crawler-translate (QUA-3849) ────────────────


@main.command("crawler-run")
@click.option("--app", "app_id", required=True, help="The app id given to `stage`.")
@click.option("--device", "--serial", "serial", required=True,
              help="The adb serial given to `stage`.")
@click.option("--minutes", type=float, default=20.0, show_default=True,
              help="The Crawler's exploring time (`qualock run --minutes`).")
@click.option("--hunt-minutes", type=float, default=10.0, show_default=True,
              help="The Crawler's bug-hunt time (`qualock run --hunt-minutes`).")
@click.option("--time-limit", "time_limit_s", type=float, default=1800.0, show_default=True,
              help="Wall-clock seconds after which the Crawler is stopped.")
@click.option("--runs-dir", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="Where episodes go (default: <runs dir>/_crawler).")
def crawler_run_cmd(app_id: str, serial: str, minutes: float, hunt_minutes: float,
                    time_limit_s: float, runs_dir: Path | None) -> None:
    """Run the Crawler (Qualock) on a build `stage` left, and write an episode record.

    The command is `qualock run <package> --no-publish --no-store-reviews`, never with
    --fresh or --org, with Qualock's QualGent keys blanked. QGB_QUALOCK_DIR names the
    Qualock checkout to run (else `qualock` on PATH). The Crawler calls its own models
    (Fireworks): a run costs money. Exit 0: the record validates and the flags file
    survived. Exit 1: either did not hold. Exit 2: no staging record.
    """
    from . import config as _config
    from . import staging as _staging
    from .adapters import crawler as _crawler

    record_file = _staging.record_path(serial, app_id)
    if not record_file.exists():
        click.echo(f"no staging record at {record_file}; run `qualgent-bench stage` first",
                   err=True)
        sys.exit(2)
    staged = _staging.StagingRecord.load(record_file)
    root = runs_dir or (_config.default_runs_dir() / "_crawler")
    try:
        out = _run_async(_crawler.run_episode(staged, runs_root=root, minutes=minutes,
                                              hunt_minutes=hunt_minutes,
                                              time_limit_s=time_limit_s))
    except _crawler.CrawlerCommandError as exc:
        click.echo(f"refused: {exc}", err=True)
        sys.exit(1)
    tr = out.translation
    click.echo(f"episode {out.episode_id}: exit {out.exit_code}, "
               f"{'timed out, ' if out.timed_out else ''}{out.wall_time_s:.0f} s")
    click.echo(f"  record   {out.record}  ({tr.bugs} bugs, {tr.tests} tests, "
               f"{tr.observations} observations)")
    if tr.missing:
        click.echo(f"  missing in the run folder: {', '.join(tr.missing)}")
    click.echo("  flags    " + ("intact" if out.flags_ok else
                                "NOT intact: " + "; ".join(out.flags_problems)))
    for p in out.validation:
        click.echo(f"  invalid  {p}")
    sys.exit(0 if out.flags_ok and not out.validation else 1)


@main.command("crawler-translate")
@click.argument("run_dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.argument("record_dir", type=click.Path(file_okay=False, path_type=Path))
@click.option("--wall-time", "wall_time_s", type=float, default=0.0,
              help="Seconds the run took, when known.")
def crawler_translate_cmd(run_dir: Path, record_dir: Path, wall_time_s: float) -> None:
    """Translate a saved Crawler run folder into the adapter's half of an episode
    record (report.json, events.jsonl, usage.json, tests.json, capabilities.json).
    episode.json and device_facts.json are the bench's; `crawler-run` writes them."""
    from .adapters import crawler as _crawler

    tr = _crawler.translate(run_dir, record_dir, wall_time_s=wall_time_s)
    click.echo(f"{record_dir}: {tr.bugs} bugs, {tr.tests} tests, {tr.observations} "
               f"observations, {tr.notes} notes")
    if tr.missing:
        click.echo(f"missing in the run folder: {', '.join(tr.missing)}")
    for p in tr.problems:
        click.echo(f"problem: {p}")


# ── qualgent-bench qa-agent-translate (QUA-3848) ─────────────────────────────


@main.command("qa-agent-translate")
@click.argument("run_dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.argument("record_dir", type=click.Path(file_okay=False, path_type=Path))
@click.option("--wall-time", "wall_time_s", type=float, default=0.0,
              help="Seconds the run took, when known.")
@click.option("--time-limit", "time_limit_s", type=float, default=None,
              help="The exploration deadline in seconds (1800): later work is dropped.")
@click.option("--started-epoch", type=float, default=None,
              help="The launcher's start (epoch seconds); default the run's own start.")
def qa_agent_translate_cmd(run_dir: Path, record_dir: Path, wall_time_s: float,
                           time_limit_s: float | None, started_epoch: float | None) -> None:
    """Translate a saved QA Agent (qa-harness) run folder into the adapter's half of an
    episode record (report.json, events.jsonl, usage.json, tests.json, capabilities.json).
    episode.json and device_facts.json are the bench's."""
    from .adapters import qa_agent as _qa_agent

    tr = _qa_agent.translate(run_dir, record_dir, wall_time_s=wall_time_s,
                             started_epoch=started_epoch, time_limit_s=time_limit_s)
    click.echo(f"{record_dir}: {tr.bugs} bugs, {tr.tests} tests, {tr.observations} "
               f"observations, {tr.notes} notes")
    if any(tr.cut.values()):
        click.echo(f"after the deadline, dropped: {tr.cut}")
    if tr.missing:
        click.echo(f"missing in the run folder: {', '.join(tr.missing)}")
    for p in tr.problems:
        click.echo(f"problem: {p}")


# Agent memory (QUA-3483): lint, render and snapshot the memory files.
from .memory.cli import memory as _memory_group

main.add_command(_memory_group)
