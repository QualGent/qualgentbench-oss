"""Pre-flight health checks: `run_doctor` is the full suite behind
`qualgent-bench doctor`; `run_preflight` is the critical-only subset called
before benchmark execution."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from .session import DeviceSession, is_bench_device


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str
    fix: str | None = None      # actionable command or message for the user
    warning: bool = False       # True = advisory only, does not cause exit(1)


# ── Individual checks ─────────────────────────────────────────────────────────

async def check_mcp_bridge(url: str) -> CheckResult:
    from urllib.parse import urlsplit

    session = DeviceSession(url)
    if await session.is_healthy():
        return CheckResult("MCP server", True, f"running at {url}")
    from .cli import _mcp_server_help
    port = urlsplit(url).port or 51821
    return CheckResult(
        "MCP server", False,
        f"not reachable at {url}",
        fix="The benchmark never starts a server; start yours and leave it running:\n"
            + _mcp_server_help(port),
    )


async def check_mcp_tools(url: str) -> CheckResult:
    """Verify the MCP endpoint is reachable and returns at least one tool."""
    try:
        from mcp.client.session import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(f"{url.rstrip('/')}/mcp") as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in (tools.tools or [])}
                count = len(names)
                # Only the desktop bridge defines the device-lock tools, and running
                # against it fails every episode on its first tap.
                if "qg_acquire_device" in names:
                    from urllib.parse import urlsplit

                    from .cli import _mcp_server_help
                    port = urlsplit(url).port or 51821
                    return CheckResult(
                        "MCP tools", False,
                        f"{count} tools, but this is the MCP DESKTOP APP, not the "
                        "standalone server",
                        fix=f"Quit the MCP desktop app — it holds port {port} — or "
                            "serve the standalone server on another port. The "
                            "benchmark never starts one:\n" + _mcp_server_help(port),
                    )
                if count > 0:
                    return CheckResult("MCP tools", True, f"{count} tools available")
                return CheckResult(
                    "MCP tools", False,
                    "MCP endpoint reachable but returned 0 tools",
                    fix="Check MCP logs — the MCP server may not have started correctly.",
                )
    except Exception as exc:
        return CheckResult(
            "MCP tools", False,
            f"MCP connection failed: {exc}",
            fix=f"Verify MCP is running and MCP is enabled at {url}",
        )


# DevLoop-MCP's no-source mode (QUA-2787, `--app-source none`) opens the server
# instructions it sends at `initialize` with a marker line. The agent here has no app
# source, and DevLoop's default mode requires a `code_investigation` on every FAIL
# and answers it with a fix → rebuild → reinstall → retest loop — steps and money
# spent chasing source the agent does not have (and reading the repo voids the
# episode). Other servers carry no such guidance, so only DevLoop is checked. The
# constants and the reading live in `session` (`server_app_source`), shared with the
# identity `run` stamps into plan.json and every episode (QUA-2806).
from .session import DEVLOOP_NO_SOURCE_MARKER, DEVLOOP_SERVER_NAME  # noqa: E402,F401


async def check_mcp_app_source(url: str) -> CheckResult:
    """FAIL when a DevLoop-MCP server is not in no-source mode (QUA-2806; a warning
    until then). `run` refuses such a server, so `doctor` and `preflight` say so too:
    the board would measure an agent told to read source it does not have. Other MCP
    servers are not judged."""
    from urllib.parse import urlsplit

    from .session import NO_SOURCE, fetch_server_identity

    name = "MCP app source"
    ident = await fetch_server_identity(url)
    if ident.get("error"):
        return CheckResult(name, False,
                           f"could not read the server's identity: {ident['error']}")
    server = ident.get("name")
    if server != DEVLOOP_SERVER_NAME:
        return CheckResult(name, True,
                           f"{server or 'unnamed server'} — not DevLoop-MCP, nothing to check")
    if ident.get("app_source") == NO_SOURCE:
        return CheckResult(name, True, "none — no source-reading or fix-loop guidance")
    from .cli import _mcp_server_help
    return CheckResult(
        name, False,
        f"DevLoop-MCP is not in no-source mode (app source: {ident.get('app_source')}): it "
        "requires code_investigation on FAIL and answers with a fix/rebuild/reinstall/"
        "retest loop",
        fix="Restart it with --app-source none (or DEVLOOP_MCP_APP_SOURCE=none):\n"
            + _mcp_server_help(urlsplit(url).port or 51821),
    )


async def check_mcp_episode_isolation(url: str) -> CheckResult:
    """FAIL when a DevLoop-MCP server does not start each MCP client session from
    clean state (QUA-2800).

    One standalone server serves every episode of a run, one agent session each.
    A DevLoop build without per-session scoping keeps the routine action log,
    visual baselines, traces and recordings per DEVICE, so an episode can read an
    earlier one's route — the other arm of the same case included — or be refused
    ("a trace is already recording"). That moves numbers, so it is not advisory.
    Other MCP servers are not judged; their episodes record `isolation:
    unavailable` in provenance."""
    from urllib.parse import urlsplit

    from .session import ISOLATED, fetch_episode_isolation

    name = "MCP episode isolation"
    try:
        from mcp.client.session import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(f"{url.rstrip('/')}/mcp") as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
    except Exception as exc:  # noqa: BLE001
        return CheckResult(name, False, f"could not identify the server: {exc}")
    server = getattr(getattr(init, "serverInfo", None), "name", None)
    if server != DEVLOOP_SERVER_NAME:
        return CheckResult(name, True,
                           f"{server or 'unnamed server'} — not DevLoop-MCP, not checked "
                           "(episodes record isolation: unavailable)")
    info = await fetch_episode_isolation(url)
    if info["isolation"] == ISOLATED:
        return CheckResult(name, True, "per MCP session — every episode starts from "
                                       "clean server state")
    from .cli import _mcp_server_help
    return CheckResult(
        name, False,
        "DevLoop-MCP does not isolate client sessions "
        f"({info.get('error') or info['isolation']}): one episode's action log, "
        "baselines, traces and recordings reach the next",
        fix="Update DevLoop-MCP to a build with per-session isolation (QUA-2800) and "
            "restart it:\n" + _mcp_server_help(urlsplit(url).port or 51821),
    )


async def check_device_connected(url: str | None) -> CheckResult:
    session = DeviceSession(url)
    if url is None:
        serial = await session.first_available_device()
        return (CheckResult("Device", True, serial) if serial
                else CheckResult("Device", False, "no emulator found",
                                 fix="Start an Android emulator: emulator -avd <name> "
                                     "(a physical device is used only when named)"))
    devices = await session.list_devices()
    # Filter out simulators that are listed but not booted
    ready = [d for d in devices if d.get("state", "ready") != "shutdown"]
    if not ready:
        all_count = len(devices)
        if all_count > 0:
            return CheckResult(
                "Device", False,
                f"{all_count} simulator(s) found but none are booted",
                fix="Boot a simulator from MCP or via: xcrun simctl boot <udid>",
            )
        return CheckResult(
            "Device", False,
            "no devices found",
            fix="Start an Android emulator: emulator -avd <name>  (list: emulator -list-avds)",
        )
    # Lead with the Android emulators runs actually use; list other connected
    # devices separately so they aren't mistaken for booted simulators.
    # A physical Android phone is not one of them: it is used only when named.
    android = [d for d in ready if d.get("platform") == "android"
               and is_bench_device(str(d.get("id") or ""))]
    phones = [d for d in ready if d.get("platform") == "android" and d not in android]
    other = [d for d in ready if d.get("platform") != "android"]
    detail = (f"{len(android)} android emulator(s) used by runs: "
              + (", ".join(d.get("id", "?") for d in android) or "none"))
    if phones:
        detail += (f"  ·  {len(phones)} physical android device(s), used only when named "
                   f"with --device/--devices: " + ", ".join(d.get("id", "?") for d in phones))
    if other:
        detail += (f"  ·  {len(other)} other device(s) connected (not used by the Android "
                   f"benchmark): " + ", ".join(d.get("id", "?")[:12] for d in other))
    return CheckResult("Device", True, detail)


async def check_app_installed(
    url: str,
    bundle_id: str,
    platform: str,
    device: str,
) -> CheckResult:
    name = f"App: {bundle_id}"
    session = DeviceSession(url)
    installed = await session.list_installed_apps(device, platform)
    if bundle_id in installed:
        return CheckResult(name, True, f"installed on {device}")
    return CheckResult(
        name, False,
        f"NOT installed on {device}",
        fix="Install the app through the benchmark command you are running.",
    )


def check_agent_cli(agent_name: str) -> CheckResult:
    cli_map = {
        "claude-code": "claude",
        "codex-cli": "codex",
        "antigravity-cli": "agy",
        "native": None,
    }
    cli = cli_map.get(agent_name)
    if cli is None:
        return CheckResult(f"Agent CLI: {agent_name}", True, "no external CLI required")

    path = shutil.which(cli)
    if path and agent_name == "antigravity-cli":
        # A pinned version: another agy release is another treatment (auto-update is
        # off inside every episode, but the binary on PATH is shared with the host).
        from .adapters.antigravity_cli import AntigravityCliAdapter, pinned_version
        if problem := AntigravityCliAdapter.version_problem():
            return CheckResult(f"Agent CLI: {agent_name}", False, problem,
                               fix=f"Install agy {pinned_version()}, or adopt the installed "
                                   "release with QGB_AGY_VERSION.")
        return CheckResult(f"Agent CLI: {agent_name}", True,
                           f"{cli} {pinned_version()} (pinned) found at {path}")
    if path:
        return CheckResult(f"Agent CLI: {agent_name}", True, f"{cli}  found at {path}")
    return CheckResult(
        f"Agent CLI: {agent_name}", False,
        f"'{cli}' not found in PATH",
        fix="Install the agent CLI. For claude-code: npm install -g @anthropic-ai/claude-code; "
            "for codex-cli: npm install -g @openai/codex",
    )


def check_codex_auth() -> CheckResult:
    from .adapters.codex_cli import (ALLOW_LOGIN_ENV, AUTH_ACCOUNT_LOGIN, AUTH_API_KEY,
                                     CodexCliAdapter, login_allowed)

    mode = CodexCliAdapter.configured_auth_mode()
    if mode == AUTH_API_KEY:
        return CheckResult("Codex auth", True, "API key set (CODEX_API_KEY / OPENAI_API_KEY)")

    source_home = CodexCliAdapter._source_codex_home()
    if mode == AUTH_ACCOUNT_LOGIN and login_allowed():
        # A local run on the operator's own login is legitimate once opted in, but the
        # check says so: the episodes bill that account (provenance.agent_auth).
        return CheckResult(
            "Codex auth",
            True,
            f"account login found in {source_home} — NO API key set: episodes run on "
            f"that login (a ChatGPT workspace's credits; opted in with {ALLOW_LOGIN_ENV}), "
            "recorded as provenance.agent_auth=account_login",
            warning=True,
        )
    if mode == AUTH_ACCOUNT_LOGIN:
        # Refused by default since QUA-2868: every episode would refuse it too.
        return CheckResult(
            "Codex auth",
            False,
            f"account login found in {source_home} but NO API key set — episodes refuse "
            "to run on that login (it bills a ChatGPT workspace) without an explicit "
            "opt-in",
            fix="export CODEX_API_KEY='sk-...' (or add it to .env), or opt in to the login "
                f"with {ALLOW_LOGIN_ENV}=1 / `qualgent-bench run --allow-codex-login` / "
                "`allow_codex_login: true` in the bench config.",
        )

    return CheckResult(
        "Codex auth",
        False,
        f"no account login found in {source_home} and CODEX_API_KEY is not set",
        fix="Run `codex login --device-auth`, or export CODEX_API_KEY='sk-...' "
            "(or add it to .env) for CI/non-interactive runs.",
    )




def check_uiautomator2() -> CheckResult:
    """The replay paths that need it are best-effort, so a broken install silently
    degrades verdicts — this check turns that into a refusal."""
    try:
        import uiautomator2
        version = getattr(uiautomator2, "__version__", "?")
        return CheckResult(
            "uiautomator2", True,
            f"importable (v{version}) — hierarchy fallback and atomic `type` available")
    except ImportError:
        return CheckResult(
            "uiautomator2", False,
            "not importable — replays silently degrade: no hierarchy fallback on "
            "never-idle screens, `type` becomes clear-and-keystrokes",
            fix="uv sync")


def _db_oracle_apps() -> list[tuple[str, str, str]]:
    """(app_id, package, db) for every benchmark app whose corpus declares a `db:`
    oracle, read out of the specs and the journey test-case files rather than
    hardcoded — a retired app must not leave `doctor` checking a ghost."""
    from . import bugs as bugmod
    from . import journey

    def _dbs(node: object, found: list[str]) -> None:
        if isinstance(node, dict):
            # An expectation, not a code snippet: `db` only counts beside a `query`.
            if isinstance(node.get("db"), str) and node.get("query"):
                found.append(node["db"])
            for value in node.values():
                _dbs(value, found)
        elif isinstance(node, list):
            for value in node:
                _dbs(value, found)

    out: list[tuple[str, str, str]] = []
    try:
        specs = bugmod.load_apps()
    except Exception:  # noqa: BLE001 — a spec problem is another check's business
        return out
    for spec in specs:
        app_id = str(spec.get("app", {}).get("id", ""))
        package = str(spec.get("app", {}).get("package", ""))
        if not package:
            continue
        found: list[str] = []
        _dbs(spec, found)
        try:
            _dbs(journey.load_cases(app_id) or {}, found)
        except Exception:  # noqa: BLE001
            pass
        for db in dict.fromkeys(found):
            out.append((app_id, package, db))
    return out


# Neutral SQL, answered identically by every app's database: the question is whether
# this device can have an oracle EVALUATED against it, not what the app contains.
_PROBE_SQL = "select 'ok' from sqlite_master limit 1;"

# How many apps to try before reporting "unverified". One readable database answers the
# question for the device, and every miss pays the oracle's flush-settle and its retry.
_PROBE_LIMIT = 4


async def check_db_oracle(serial: str | None) -> CheckResult:
    """Can a `db:` oracle actually be evaluated on this device? Nothing asked that —
    and a Google Play system image ships no `sqlite3` binary, so on such an image
    every database oracle came back unevaluated, which journey scoring then read as
    success: two full runs scored 19 db-oracle episodes with nothing verified.

    The probe runs the REAL oracle (`replay._check_db`), not a bespoke adb command, so
    it cannot drift away from what a run does. Any verdict at all means the read
    worked; only INCONCLUSIVE means the oracle could not be evaluated — and that is a
    FAILURE, which is the whole point. The one exception is a database that is merely
    not there YET (installed, never staged): nothing is broken, so that is "unverified",
    a warning. A sandbox that REFUSES the read (release build, unknown package) is not
    that case and stays a failure."""
    name = "DB oracle"
    from . import replay as rp
    from .submission import Expectation
    from .verify.device_oracle import db_denied, db_unreadable

    if not serial:
        return CheckResult(name, False, "skipped — no device to read (no emulator; a phone is read only when named)",
                           fix="Boot an emulator and re-run: a database oracle cannot "
                               "be checked without one. A physical device is read only "
                               "when named with --device.",
                           warning=True)

    installed = set(await DeviceSession(None).list_installed_apps(serial, "android"))
    # One database per app, and only the first few: a miss costs the oracle's settle
    # plus its retry, and doctor must stay a few seconds rather than a minute on a
    # device where nothing has been staged yet.
    seen_pkgs: set[str] = set()
    candidates = [c for c in _db_oracle_apps()
                  if c[1] in installed and not (c[1] in seen_pkgs or seen_pkgs.add(c[1]))
                  ][:_PROBE_LIMIT]
    unverified: list[str] = []
    for app_id, package, db in candidates:
        expect = Expectation(mode="db", db=db, equals="ok", query=_PROBE_SQL)
        result = await rp._check_db(serial, package, expect, 0)
        if result.outcome != rp.INCONCLUSIVE:
            return CheckResult(
                name, True,
                f"{app_id}: read {db} on {serial} through the replay oracle "
                f"(pulled with run-as, queried by the host's sqlite3)")
        detail = result.detail.removeprefix("db query failed: ")
        if db_unreadable(detail) and not db_denied(detail):
            # Nothing to read is not a broken device — the app has never been staged.
            unverified.append(f"{app_id} ({db})")
            continue
        return CheckResult(
            name, False,
            f"{app_id}: a `db:` oracle cannot be evaluated on {serial} — {detail[:160]}",
            fix="Every db oracle on this device would score as unverified. Check that "
                "the build is debuggable (`run-as` must work) and that adb can "
                f"`exec-out cat` the file; the harness never needs sqlite3 ON the "
                f"device. Probe used: {_PROBE_SQL}")

    where = f" ({', '.join(unverified)} installed but holding no database yet)" if \
        unverified else ""
    return CheckResult(
        name, False,
        f"UNVERIFIED on {serial} — no benchmark app with a `db:` oracle has a "
        f"database to read{where}",
        fix="Run one episode (or install a db-oracle app and launch it once) and "
            "re-run doctor. Until then nothing proves this device can evaluate a "
            "database oracle, and an oracle that cannot be evaluated is not a score.",
        warning=True)


async def check_hf_reachable() -> CheckResult:
    """Check HuggingFace is reachable. Doctor-only (not in pre-flight)."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get("https://huggingface.co")
            if resp.status_code < 500:
                return CheckResult("HuggingFace", True, "reachable")
            return CheckResult(
                "HuggingFace", False, f"HTTP {resp.status_code}",
                fix="Check your internet connection.",
            )
    except Exception as exc:
        return CheckResult(
            "HuggingFace", False, f"unreachable: {exc}",
            fix="Check your internet connection. HF token downloads will fail.",
            warning=True,
        )




def check_seeded_apks(tier: str = "easy") -> CheckResult:
    """Can this machine actually get the benchmark APKs? dist/ is gitignored, so a
    fresh clone depends entirely on the HuggingFace fetch. Reports what is cached
    versus what would be downloaded, without downloading."""
    from .apps import _cache_root
    from . import bugs as bugmod

    try:
        apps = [s for s in bugmod.load_apps()
                if s["app"].get("difficulty") == tier]
    except Exception as exc:  # noqa: BLE001
        return CheckResult(f"{tier}-tier APKs", False, f"could not load specs: {exc}")
    if not apps:
        return CheckResult(f"{tier}-tier APKs", True, "no apps at this tier")

    repo_root = Path(__file__).resolve().parents[2]
    local = cached = fetchable = 0
    missing: list[str] = []
    for spec in apps:
        app_id = spec["app"]["id"]
        if (repo_root / "dist" / app_id / "buggy.apk").exists():
            local += 1
        elif (meta := spec.get("apk")) and meta.get("path"):
            # A held-out build is read in place from the synced split, never cached.
            from .apps import heldout_apk_path
            try:
                held = heldout_apk_path(app_id, meta)
            except RuntimeError:
                held = None
            if held is not None and held.exists():
                local += 1
            else:
                missing.append(f"{app_id} (held-out split not synced)")
        elif (meta := spec.get("apk")):
            name = Path(str(meta.get("filename", ""))).name
            if (_cache_root() / "seeded" / app_id / name).exists():
                cached += 1
            else:
                fetchable += 1
        else:
            missing.append(app_id)

    if missing:
        return CheckResult(
            f"{tier}-tier APKs", False,
            f"{len(missing)} app(s) have no APK and no published source: "
            f"{', '.join(missing)}",
            fix="Build them (uv run python scripts/build_app.py <id>) and publish — "
                "see scripts/build_app.py.")
    parts = [f"{len(apps)} app(s)"]
    if local:
        parts.append(f"{local} built locally")
    if cached:
        parts.append(f"{cached} cached")
    if fetchable:
        parts.append(f"{fetchable} will download on first use")
    return CheckResult(f"{tier}-tier APKs", True, " · ".join(parts))


# ── Composite runners ──────────────────────────────────────────────────────────

async def run_doctor(
    *,
    url: str = "http://localhost:51821",
    agent: str | None = None,
    lean: bool = False,
    device: str | None = None,
) -> list[CheckResult]:
    """Full check suite for `qualgent-bench doctor`. lean=True skips the Apps/HF
    checks — irrelevant when the benchmark installs its own app. `device` is the one
    the db-oracle probe reads; without it, the first ready emulator (never a physical
    phone — `DeviceSession.bench_devices`)."""
    results: list[CheckResult] = []

    return await _infrastructure_and_rest(url, agent, lean, results, device)


async def _infrastructure_and_rest(
    url: str,
    agent: str | None,
    lean: bool,
    results: list[CheckResult],
    device: str | None = None,
) -> list[CheckResult]:
    # No --mcp-server means the bare-agent path: no server to check, ask adb.
    if url is None:
        device_check = await check_device_connected(None)
        results.append(device_check)
    else:
        bridge = await check_mcp_bridge(url)
        results.append(bridge)
        if bridge.passed:
            results.append(await check_mcp_tools(url))
            results.append(await check_mcp_app_source(url))
            results.append(await check_mcp_episode_isolation(url))
            device_check = await check_device_connected(url)
            results.append(device_check)
        else:
            results.append(CheckResult("MCP tools", False, "skipped — MCP server is down"))
            results.append(CheckResult("MCP app source", False,
                                       "skipped — MCP server is down"))
            results.append(CheckResult("MCP episode isolation", False,
                                       "skipped — MCP server is down"))
            results.append(CheckResult("Device", False, "skipped — MCP server is down"))
            device_check = None

    # APK delivery: a public HuggingFace dataset, sha256-verified and cached.
    # No account or token needed.
    results.append(await check_hf_reachable())
    results.append(check_seeded_apks())
    results.append(check_uiautomator2())
    # Can the corpus's own oracles be read here? A device that cannot answer a `db:`
    # query scores every database episode as unverified, silently — so this is asked
    # before a run, not discovered after two of them.
    serial = None
    if device_check is not None and device_check.passed:
        serial = device or await DeviceSession(url).first_available_device()
    results.append(await check_db_oracle(serial))

    if agent:
        results.append(check_agent_cli(agent))
        if agent == "codex-cli":
            results.append(check_codex_auth())


    return results


async def run_preflight(
    *,
    task_bundle_id: str,
    task_platform: str,
    agent: str,
    url: str,
    device: str,
) -> list[CheckResult]:
    """Critical-only checks before benchmark execution. Raises RuntimeError on
    failure; warnings are returned but do not raise."""
    results: list[CheckResult] = [
        await check_mcp_bridge(url),
        await check_device_connected(url),
        await check_app_installed(url, task_bundle_id, task_platform, device),
        check_agent_cli(agent),
        check_uiautomator2(),
    ]

    failures = [r for r in results if not r.passed and not r.warning]
    if failures:
        lines = [f"  ✗  {r.name}: {r.detail}" for r in failures]
        fixes = [f"     → {r.fix}" for r in failures if r.fix]
        raise RuntimeError(
            "Pre-flight checks failed:\n"
            + "\n".join(lines)
            + ("\n" + "\n".join(fixes) if fixes else "")
        )

    return results
