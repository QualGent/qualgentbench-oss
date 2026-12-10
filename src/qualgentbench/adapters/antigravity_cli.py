"""Antigravity CLI adapter: invokes Google's `agy` in headless print mode.

`agy -p <brief> --agent <ours> --model <gemini-…-effort> --output-format stream-json` runs
one turn in the episode's workspace. Everything the CLI reads lives in a per-episode HOME:

* `.config/gcloud/application_default_credentials.json` — a COPY of the credential file
  (`credential_source`: `QGB_GOOGLE_CREDENTIALS`, else `GOOGLE_APPLICATION_CREDENTIALS`,
  else gcloud's user ADC), deleted in `cleanup`, used with `AGY_ADC_AUTH=true` +
  `GOOGLE_CLOUD_QUOTA_PROJECT` + `GOOGLE_CLOUD_LOCATION=global`. Any ADC file type agy's
  Go auth library reads works there: a gcloud user login (`authorized_user`), a
  service-account key (`service_account`) or a workload-identity-federation config
  (`external_account`, e.g. an AWS or OIDC-file source) — all three measured against agy
  1.5.26 (2026-12-08: each reached Google's token endpoint). A service-account key ran
  whole episodes end to end (2026-12-08, a key holding only `roles/aiplatform.user`):
  with ADC auth agy skips its Code Assist startup calls (loadCodeAssist,
  fetchAvailableModels) and talks only to Vertex `streamGenerateContent`, so that role
  is enough. No browser login, no keyring, no user `~/.gemini`.
* `.gemini/config/mcp_config.json` — the harness's MCP servers (`serverUrl` for http),
  `EAGER_TOOLS` declared eager, every other tool lazy (reached through `call_mcp_tool`).
* `.gemini/config/agents/<AGENT_NAME>.md` — a custom main agent granting only the file
  tools. Its body is agy's own identity text plus the MCP servers' instructions (below).
* `.gemini/config/hooks.json` — a PreToolUse gate (`_GATE_HOOK`) that denies every tool
  outside the device MCP tools and the file tools, file access outside the workspace
  (reads of agy's own MCP schema files and this conversation's offloaded screenshots
  excepted), and runs the shared budget hook on every allowed call. It fails CLOSED:
  agy 1.5.25+ lets a PreToolUse hook that errors fail OPEN, so the gate catches its own
  errors and answers `deny`.
* `.gemini/antigravity-cli/settings.json` — permission rules, a second layer.

`AGY_CLI_DISABLE_AUTO_UPDATE=true` is in every episode's env: with a fresh HOME agy's
updater had no TTL marker, so EVERY smoke episode on 2026-12-07 spawned a background
update, and the binary moved from 1.5.24 to 1.5.26 mid-run. The version is pinned
(`AGY_VERSION_PIN`, `QGB_AGY_VERSION` adopts another) and re-read before each episode
(`auth_refusal`), so a binary changed under a run refuses the episode instead of
blending two treatments; it is recorded as `provenance.agent_cli_version`.

agy's NDJSON (`init` / `step_update` / `result`) is translated into claude-code
stream-json (`assistant` tool_use + usage, `user` tool_result, `result`), so every
scorer, the contamination scan and `view` read it with the parser they already use. The
raw stream is kept beside it as `agent/agy_events.ndjson`, with `agy_hook_calls.jsonl`
(every call the gate saw), `agy_denied_tools.jsonl` and `agy_tool_surface.json` (what the
model was offered); agy's own transcript and the screenshots it received stay under
`agy_home/.gemini/antigravity-cli/brain/`.

Arms: DevLoop (MCP) arm only. The bare arm (`mcp: none`, adb through a shell), the memory
arm, a system addendum and creation episodes are REFUSED (`arm_refusal`): the journey
board is a DevLoop-arm board, and each of the others would need its own measured design
(a shell tool, a second system channel) before its numbers could sit beside claude-code's
and codex's.

Treatment differences (measured 2026-12-08 against a recording mock of the Gemini API —
no model spend — and the board's saved transcripts), so a board can say what differs:

* Tool surface. agy declares an MCP tool to the model in full only when it is `eager`,
  and fits eager declarations into a size budget: all 75 DevLoop tools eager declared 56
  and silently dropped the 19 largest (≈63 KB of schemas kept); no setting raises it
  (`forceAllToolsEager` declared none; `customizationTokenBudget` is not a user setting).
  So the 31 tools of `EAGER_TOOLS` (≈58 KB) are declared in full, and the other 44 are
  listed BY NAME in the system prompt, schemas readable from agy's app-data dir, callable
  through `call_mcp_tool`. Over the 2,216 DevLoop-arm board episodes on disk
  (gpt-6-astra and claude-opus-5-5) and 141 local ones, every tool any agent called is
  in `EAGER_TOOLS`. For comparison: claude-code 2.1.311 DEFERS every MCP tool (names in
  the prompt, schemas loaded through ToolSearch: all 20 saved Opus board episodes called
  it first), while codex-cli declares all of them in full. agy sits between the two.
* System prompt. A custom agent's body REPLACES only agy's `<identity>` section (three
  lines); the rest of agy's base prompt stays (user information, the MCP server/tool
  list, messaging, artifacts, guidelines, communication style, workspace rules).
  Sections tied to tools the agent does not get (slash commands, subagents, skills,
  conversation transcripts, CLI overrides) are dropped by agy itself. The body is
  therefore agy's identity text verbatim (`AGY_IDENTITY`) — the model reads agy's base
  prompt, minus what belongs to withheld tools.
* MCP server instructions. agy does NOT put a server's `instructions` into the prompt;
  it writes them to `<appDataDir>/mcp/<server>/instructions.md` and mentions the file.
  claude-code (a "# MCP Server Instructions" section) and codex-cli (seen in its
  rollouts) both give DevLoop's instructions to the model, so the adapter reads them
  from each server in `prepare` and appends them to the agent body under the same
  heading claude-code uses.
* agy adds a required `toolSummary` argument to every MCP tool (UI text; dropped from
  the translated transcript), and keeps every earlier screenshot in the request history
  as an inline image, as claude-code does.
* A tool result over ~10 KB of text reaches the model as a preview with the middle cut
  out, the whole text saved under the conversation's brain dir (which the gate lets the
  model read). DevLoop's `qg_start` (12.3 KB) is the one result seen over the line
  (2026-12-08); the largest of the 2026-12-07 smoke's results was 8.2 KB. claude-code's
  limit for an MCP result is far higher (~25k tokens), so a long `qg_start` is read in
  two steps here.
* Effort: the model id carries it (`gemini-4-neon-medium`); agy sends it as Gemini's
  `thinkingLevel`. A bare id runs at agy's default (MEDIUM, measured), so the harness
  refuses a bare id and the effort is always in the model of record.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from .. import providers
from ..interactions import render_budget_hook
from ..transcript import CLI_VERSION
from .base import AgentAdapter, RunContext
from .translate import CLAUDE_STREAM, HarnessManifest

#: `RunContext.auth_mode` (`provenance.agent_auth`) per ADC file type.
AUTH_MODES = {"authorized_user": "google_user_adc",
              "service_account": "google_service_account",
              "external_account": "google_workload_identity",
              "impersonated_service_account": "google_impersonated_service_account"}
#: The credential file the lab hands the harness (a path); beats
#: GOOGLE_APPLICATION_CREDENTIALS, which beats gcloud's user ADC.
CREDENTIALS_ENV = "QGB_GOOGLE_CREDENTIALS"

#: The agy release every number on the board was measured with. Another release is a
#: new treatment: set QGB_AGY_VERSION to adopt it on purpose.
AGY_VERSION_PIN = "1.5.26"
AGY_VERSION_ENV = "QGB_AGY_VERSION"
#: Where a pinned build comes from (the install script reads
#: `<base>/manifests/<platform>.json` → `{version, url, sha512}`; the url carries the
#: version, e.g. …/antigravity-cli/1.5.26-5842117080252416/linux-x64/cli_linux_x64.tar.gz).
AGY_MANIFEST_BASE = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app"

# The custom main agent every episode runs as. Its body takes the place of agy's
# `<identity>` section, so it carries that text verbatim (agy 1.5.26).
AGENT_NAME = "qgb-mobile-qa"
AGY_IDENTITY = (
    "You are Antigravity, a powerful agentic AI assistant designed by the Google "
    "Deepmind team.\n"
    "You are working with a USER to solve their task.\n"
    "The USER will send you requests, which you must always prioritize addressing. "
    "User requests are enclosed within <USER_REQUEST> tags.")
# claude-code's framing of MCP server instructions in its system prompt.
MCP_INSTRUCTIONS_HEADING = (
    "# MCP Server Instructions\n\n"
    "The following MCP servers have provided instructions for how to use their tools "
    "and resources:")

# Tools the agent may call besides MCP device tools. agy reports a file tool under its
# agent-definition name (read_file / write_file / edit_file) or its legacy name
# (view_file / write_to_file / replace_file_content …); both are listed. File tools are
# confined to the workspace by the gate (the findings.yaml contract needs them).
FILE_TOOLS = frozenset({
    "read_file", "write_file", "edit_file",
    "view_file", "write_to_file", "replace_file_content", "multi_replace_file_content",
})
# The read-only ones: also allowed on agy's own MCP schema dir and this conversation's
# brain dir (offloaded screenshots), which agy's prompt points the model at.
READ_FILE_TOOLS = frozenset({"read_file", "view_file"})
# The built-ins the custom agent definition grants (agy's agent-definition names).
AGENT_FILE_TOOLS = ("read_file", "write_file", "edit_file")
# agy's MCP-resource tools; they read only the configured MCP servers.
MCP_RESOURCE_TOOLS = frozenset({"list_resources", "read_resource"})

# The DevLoop tools declared to the model in full (agy `eager`), kept under agy's eager
# size budget (module docstring): every tool a DevLoop-arm board agent has called, plus
# the gestures a journey can need and the server's own workflow/docs tools (`qg_start`
# is called first in 42% of board episodes; its description says MUST CALL FIRST, which
# a lazy tool's name alone would not say). Every other tool stays reachable through
# `call_mcp_tool`.
EAGER_TOOLS = (
    "mobile_observe_screen", "mobile_tap_and_observe", "mobile_tap", "mobile_type_text",
    "mobile_report_result", "mobile_swipe", "mobile_swipe_coordinates",
    "mobile_press_button", "mobile_launch_app", "mobile_terminate_app",
    "mobile_long_press", "mobile_double_tap", "mobile_edit_field", "mobile_paste_text",
    "mobile_find_views", "mobile_native_hierarchy", "mobile_dismiss_dialogs",
    "mobile_await_screen_idle", "mobile_await_element", "mobile_hit_test",
    "mobile_get_screen_size", "mobile_list_apps", "mobile_list_available_devices",
    "mobile_open_url", "mobile_app_logs", "mobile_get_orientation",
    "mobile_set_orientation", "mobile_pinch", "mobile_rotate_gesture",
    "qg_start", "qg_docs",
)
# Measured: agy 1.5.26 kept ≈63.2 KB of eager schemas and dropped the next-largest tool.
# The adapter refuses an eager set above this, rather than let agy drop tools silently.
EAGER_BUDGET_BYTES = 62_000
# agy's generic MCP entry point, and the argument agy adds to MCP calls for its own UI.
CALL_MCP_TOOL = "call_mcp_tool"
_AGY_ONLY_ARGS = ("toolSummary",)

# agy offloads an MCP image result to a file and leaves this marker in the text.
_OFFLOAD = re.compile(r"\n?\[Resource offloaded to (file://[^\]\s]+)\]")

# Every variable that could hand agy (or anything it spawns) a Google identity the
# episode was not given on purpose: gcloud's config family, explicit credentials, API
# keys. The adapter sets exactly the ones it needs in `env()`.
_GOOGLE_ENV = re.compile(
    r"GOOGLE_\w+|GCLOUD_\w+|CLOUDSDK_\w+|GEMINI_\w+|AGY_\w+|ANTIGRAVITY_\w+|GCE_\w+")


class ArmUnsupported(RuntimeError):
    """An arm this adapter does not run (`arm_refusal`)."""


def arm_refusal(*, mcp_server: bool, mode: str | None = None, memory: bool = False,
                system_addendum: bool = False) -> str | None:
    """Why antigravity-cli must not run this arm, or None. The DevLoop (MCP) arm of a
    hunt or journey board is the one measured."""
    if not mcp_server:
        return ("antigravity-cli runs the MCP (DevLoop) arm only: the bare arm drives adb "
                "through a shell, and agy's shell is withheld (pass --mcp-server)")
    if mode == "create":
        return "antigravity-cli does not run creation episodes (--mode create)"
    if memory:
        return "antigravity-cli does not run memory arms"
    if system_addendum:
        return ("antigravity-cli has no measured channel for a system addendum "
                "(--system-addendum-file)")
    return None


def credential_source() -> Path:
    """The Google credential file an episode copies: $QGB_GOOGLE_CREDENTIALS, else
    $GOOGLE_APPLICATION_CREDENTIALS, else gcloud's user ADC."""
    for var in (CREDENTIALS_ENV, "GOOGLE_APPLICATION_CREDENTIALS"):
        if explicit := (os.environ.get(var) or "").strip():
            return Path(explicit).expanduser()
    return Path.home() / ".config" / "gcloud" / "application_default_credentials.json"


adc_source = credential_source   # the PoC's name


def credential_problem(path: Path) -> tuple[str | None, str | None]:
    """(auth mode, problem) for a credential file. The problem names what is wrong;
    the content is never echoed."""
    if not path.is_file():
        return None, (f"antigravity-cli found no Google credential at {path}: set "
                      f"{CREDENTIALS_ENV} (or GOOGLE_APPLICATION_CREDENTIALS) to a "
                      "service-account key or workload-identity config, or run `gcloud "
                      "auth application-default login` once")
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None, f"the Google credential at {path} is not readable JSON"
    kind = data.get("type") if isinstance(data, dict) else None
    if kind not in AUTH_MODES:
        return None, (f"the Google credential at {path} has type {kind!r}; agy reads "
                      f"{', '.join(sorted(AUTH_MODES))}")
    if kind == "external_account":
        src = data.get("credential_source") or {}
        if str(src.get("environment_id") or "").startswith("aws") and not src.get("url"):
            return None, (f"the workload-identity config at {path} takes AWS credentials "
                          "from the environment, and no AWS variable reaches the agent "
                          "(strip_cloud_env); generate it with the instance metadata "
                          "source (`gcloud iam workload-identity-pools create-cred-config "
                          "--aws`, which writes credential_source.url) or use an OIDC "
                          "token file (credential_source.file)")
        if (tok := src.get("file")) and not Path(str(tok)).is_file():
            return None, f"the workload-identity token file {tok} does not exist"
    return AUTH_MODES[kind], None


def pinned_version() -> str:
    return (os.environ.get(AGY_VERSION_ENV) or "").strip() or AGY_VERSION_PIN


def schema_bytes(tool: dict) -> int:
    """A tool's size as agy stores and budgets it (`<toolName>.json`: name, description,
    parameters, compact JSON)."""
    doc = {"name": tool.get("name"), "description": tool.get("description") or "",
           "parameters": tool.get("inputSchema") or tool.get("parameters") or {}}
    return len(json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode())


async def read_server_surface(url: str, *, timeout: float = 20.0) -> dict:
    """One MCP `initialize` + `tools/list` on `url` (the episode's meter address, which
    passes both through uncharged): `{"instructions", "tools"}`, tools as dicts."""
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _read() -> dict:
        async with streamablehttp_client(url) as (r, w, _), ClientSession(r, w) as session:
            init = await session.initialize()
            listed = await session.list_tools()
        tools = [{"name": t.name, "description": t.description or "",
                  "inputSchema": t.inputSchema or {}}
                 for t in (getattr(listed, "tools", None) or [])]
        return {"instructions": getattr(init, "instructions", None) or "", "tools": tools}

    try:
        return await asyncio.wait_for(_read(), timeout)
    except Exception as exc:
        raise RuntimeError(f"could not read MCP server {url}: "
                           f"{type(exc).__name__}: {exc}") from exc


def fetch_server_surface(url: str, *, timeout: float = 20.0) -> dict:
    """`read_server_surface` from synchronous code with NO running event loop of its
    own concern (a bare `prepare` call). Inside an episode the adapter reads the surface
    in `run`, on the runner's loop: the meter in front of the server is served by that
    same loop, so blocking it here would deadlock."""
    box: dict[str, Any] = {}

    def _thread() -> None:
        try:
            box["out"] = asyncio.run(read_server_surface(url, timeout=timeout))
        except BaseException as exc:  # noqa: BLE001 — re-raised below
            box["err"] = exc

    t = threading.Thread(target=_thread, daemon=True)
    t.start()
    t.join(timeout + 5)
    if "out" in box:
        return box["out"]
    raise box.get("err") or RuntimeError(f"could not read MCP server {url}: timed out")


class AntigravityCliAdapter(AgentAdapter):
    name = "antigravity-cli"
    # Its own stream is translated into Claude stream-json by `run` (`to_claude_stream`).
    manifest = HarnessManifest(name="antigravity-cli", record_format=CLAUDE_STREAM,
                               package="agy")
    BINARY = "agy"

    def __init__(self) -> None:
        # MCP surfaces read in `run` (async) for `prepare` (sync), by server URL.
        self._read_surfaces: dict[str, dict] = {}

    # ── paths ────────────────────────────────────────────────────────────────
    @staticmethod
    def _home(context: RunContext) -> Path:
        return context.run_dir / "agy_home"

    @classmethod
    def _app_data(cls, context: RunContext) -> Path:
        return cls._home(context) / ".gemini" / "antigravity-cli"

    @classmethod
    def _gemini_config(cls, context: RunContext) -> Path:
        return cls._home(context) / ".gemini" / "config"

    @classmethod
    def _adc_copy(cls, context: RunContext) -> Path:
        return (cls._home(context) / ".config" / "gcloud"
                / "application_default_credentials.json")

    @classmethod
    def _hooks_dir(cls, context: RunContext) -> Path:
        return cls._home(context) / "hooks"

    @staticmethod
    def raw_events_path(context: RunContext) -> Path:
        return context.run_dir / "agent" / "agy_events.ndjson"

    # ── provider / auth / version ────────────────────────────────────────────
    @classmethod
    def provider_for(cls, model: str | None, provider: str | None = None) -> str:
        return providers.resolve(cls.name, model, provider) or providers.GOOGLE

    @classmethod
    def installed_version(cls) -> str | None:
        """`agy --version` now (never cached: a binary replaced under a run must show)."""
        try:
            proc = subprocess.run([cls.BINARY, "--version"], capture_output=True,
                                  text=True, timeout=30, check=False)
            token = proc.stdout.strip().split()[-1] if proc.stdout.strip() else ""
            return token if CLI_VERSION.fullmatch(token) else None
        except (OSError, subprocess.SubprocessError, IndexError):
            return None

    @classmethod
    def version_problem(cls) -> str | None:
        found, want = cls.installed_version(), pinned_version()
        if found == want:
            return None
        return (f"agy {found or 'not found'} is installed but the bench pins {want}: "
                f"install {want} (release manifest {AGY_MANIFEST_BASE}/manifests/"
                f"<platform>.json) or set {AGY_VERSION_ENV}={found} to adopt it as a new "
                "treatment")

    def auth_refusal(self, provider: str | None = None) -> str | None:
        route = self.provider_for(None, provider)
        if route != providers.GOOGLE:
            return None          # `providers.pair_refusal` names the bad pair
        _, problem = credential_problem(credential_source())
        return problem or self.version_problem()

    # ── prepare ──────────────────────────────────────────────────────────────
    def prepare(self, context: RunContext) -> None:
        model = context.force_model or context.model
        route = self.provider_for(model, context.provider)
        if refusal := providers.pair_refusal(self.name, route, model):
            raise providers.ProviderError(refusal)
        if refusal := arm_refusal(mcp_server=not context.no_mcp,
                                  memory=bool(context.memory_text or context.memory_file),
                                  system_addendum=bool(context.developer_instructions)):
            raise ArmUnsupported(refusal)
        mode, problem = credential_problem(credential_source())
        if problem:
            raise providers.ProviderError(problem)
        cfg = self._gemini_config(context)
        (cfg / "agents").mkdir(parents=True, exist_ok=True)
        self._app_data(context).mkdir(parents=True, exist_ok=True)
        (context.run_dir / "agent").mkdir(parents=True, exist_ok=True)
        self._adc_copy(context).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(credential_source(), self._adc_copy(context))
        self._adc_copy(context).chmod(0o600)
        context.auth_mode = mode

        servers = self._mcp_servers(context)
        surfaces = {name: self._surface(entry) for name, entry in servers.items()}
        record = self._tool_surface_record(context, servers, surfaces)
        (context.run_dir / "agent" / "agy_tool_surface.json").write_text(
            json.dumps(record, indent=2) + "\n")
        for name, rec in record["servers"].items():
            if rec["eager_bytes"] > EAGER_BUDGET_BYTES:
                raise RuntimeError(
                    f"MCP server {name!r}: the eager tools' schemas are "
                    f"{rec['eager_bytes']} bytes, over agy's measured budget "
                    f"({EAGER_BUDGET_BYTES}); agy would drop some silently. Trim "
                    "EAGER_TOOLS or re-measure the budget.")
        (cfg / "mcp_config.json").write_text(
            json.dumps({"mcpServers": self._agy_mcp_servers(context, servers, surfaces)},
                       indent=2) + "\n")
        (cfg / "agents" / f"{AGENT_NAME}.md").write_text(self._agent_md(
            {n: s.get("instructions") or "" for n, s in surfaces.items()}))
        (cfg / "hooks.json").write_text(json.dumps(self._hooks_json(context), indent=2) + "\n")
        (self._app_data(context) / "settings.json").write_text(
            json.dumps(self._settings(servers), indent=2) + "\n")
        context.agent_cli_version = self.installed_version()

    def _surface(self, entry: dict) -> dict:
        """The server's instructions and tools: as `run` read them, else read now
        (`fetch_server_surface`); a stdio server is not read (agy launches it itself)
        and gets no inlined instructions."""
        url = entry.get("url")
        if not url:
            return {"instructions": "", "tools": []}
        return self._read_surfaces.get(url) or fetch_server_surface(url)

    @staticmethod
    def _eager_for(entry: dict, served: set[str]) -> list[str]:
        wanted = list(entry.get("enabled_tools") or EAGER_TOOLS)
        return [t for t in wanted if not served or t in served]

    def _tool_surface_record(self, context: RunContext, servers: dict[str, dict],
                             surfaces: dict[str, dict]) -> dict:
        out: dict[str, Any] = {"agy_version_pinned": pinned_version(),
                               "eager_budget_bytes": EAGER_BUDGET_BYTES, "servers": {}}
        disabled = set(context.disabled_tools or [])
        for name, entry in servers.items():
            tools = {t["name"]: t for t in surfaces[name].get("tools") or []}
            withheld = disabled | set(entry.get("withheld_tools") or [])
            eager = [t for t in self._eager_for(entry, set(tools)) if t not in withheld]
            instructions = surfaces[name].get("instructions") or ""
            out["servers"][name] = {
                "eager": eager,
                "lazy": sorted(t for t in tools if t not in eager and t not in withheld),
                "withheld": sorted(withheld & set(tools)),
                "eager_bytes": sum(schema_bytes(tools[t]) for t in eager if t in tools),
                "eager_not_served": [t for t in self._eager_for(entry, set())
                                     if tools and t not in tools],
                "instructions_inlined": bool(instructions),
                "instructions_sha256": hashlib.sha256(instructions.encode()).hexdigest(),
            }
        return out

    def _mcp_servers(self, context: RunContext) -> dict[str, dict]:
        if context.no_mcp or not context.mcp_config_path.exists():
            return {}
        raw = json.loads(context.mcp_config_path.read_text())
        servers = raw.get("mcpServers") or raw.get("mcp_servers") or {}
        return {str(n): e for n, e in servers.items() if isinstance(e, dict)}

    def _agy_mcp_servers(self, context: RunContext, servers: dict[str, dict],
                         surfaces: dict[str, dict] | None = None) -> dict[str, dict]:
        """The harness's MCP config in agy's shape: `EAGER_TOOLS` (or a server entry's
        own `enabled_tools`) eager, the rest through `call_mcp_tool`. Never
        `enabledTools`: it removes `call_mcp_tool`, and with it every non-eager tool."""
        disabled = list(dict.fromkeys(context.disabled_tools or []))
        out: dict[str, dict] = {}
        for name, entry in servers.items():
            agy: dict[str, Any] = {}
            if url := entry.get("url"):
                agy["serverUrl"] = url
                if headers := entry.get("headers"):
                    agy["headers"] = headers
            else:
                agy["command"] = entry.get("command")
                if args := entry.get("args"):
                    agy["args"] = args
                if env := entry.get("env"):
                    agy["env"] = env
            served = {t["name"] for t in ((surfaces or {}).get(name) or {}).get("tools") or []}
            agy["tools"] = {t: {"eager": True} for t in self._eager_for(entry, served)}
            if entry.get("apply_disallowed_tools", True) and disabled:
                agy["disabledTools"] = disabled
            if withheld := entry.get("withheld_tools"):
                agy["disabledTools"] = list(dict.fromkeys(agy.get("disabledTools", [])
                                                          + list(withheld)))
            out[name] = agy
        return out

    @staticmethod
    def _agent_md(instructions: dict[str, str] | None = None) -> str:
        body = AGY_IDENTITY
        served = {n: t.strip() for n, t in (instructions or {}).items() if t.strip()}
        if served:
            body += "\n\n" + MCP_INSTRUCTIONS_HEADING + "".join(
                f"\n\n## {name}\n{text}" for name, text in served.items())
        return ("---\n"
                f"name: {AGENT_NAME}\n"
                "description: Mobile QA tester that drives the device through its MCP tools.\n"
                "tools:\n"
                + "".join(f"  - {t}\n" for t in AGENT_FILE_TOOLS) +
                "mainAgent: true\n"
                "subagent: false\n"
                "---\n"
                f"{body}\n")

    @staticmethod
    def _settings(servers: dict[str, dict]) -> dict:
        return {
            "permissions": {
                "allow": [f"mcp({name}/*)" for name in servers],
                "deny": ["command(*)", "unsandboxed(*)", "execute_url(*)",
                         "download_url(*)", "read_url(*)"],
            },
            "agentMode": "",
            "toolPermission": "request-review",
            "enableTerminalSandbox": "on",
            "allowNonWorkspaceAccess": "off",
            "artifactReviewPolicy": "always-proceed",
        }

    def _hooks_json(self, context: RunContext) -> dict:
        hooks_dir = self._hooks_dir(context)
        hooks_dir.mkdir(parents=True, exist_ok=True)
        budget = None
        if context.tool_call_cap:
            count_file = hooks_dir / "count"
            count_file.write_text("0")
            (hooks_dir / "calls").unlink(missing_ok=True)
            budget = hooks_dir / "tool_cap.py"
            budget.write_text(render_budget_hook(
                count_file=count_file,
                meter_file=context.run_dir / "interactions.json",
                cap=int(context.tool_call_cap),
                sentinel=context.run_dir / "truncated",
                unit=context.budget_unit,
                call_cap=context.call_cap,
                calls_file=hooks_dir / "calls",
                call_marker=context.run_dir / "call_capped",
            ))
            budget.chmod(0o755)
        (context.run_dir / "agent").mkdir(parents=True, exist_ok=True)
        app_data = self._app_data(context).resolve()
        gate = hooks_dir / "gate.py"
        gate.write_text(_GATE_HOOK.format(
            workspace=str(context.workspace_dir.resolve()),
            read_roots=json.dumps([str(app_data / "mcp"), str(app_data / "brain")]),
            budget=str(budget or ""),
            denied_log=str(context.run_dir / "agent" / "agy_denied_tools.jsonl"),
            call_log=str(context.run_dir / "agent" / "agy_hook_calls.jsonl"),
            servers=json.dumps(sorted(self._mcp_servers(context))),
            file_tools=json.dumps(sorted(FILE_TOOLS)),
            read_tools=json.dumps(sorted(READ_FILE_TOOLS)),
            resource_tools=json.dumps(sorted(MCP_RESOURCE_TOOLS)),
        ))
        gate.chmod(0o755)
        return {"qgb-gate": {"PreToolUse": [{
            "matcher": "*",
            # Run by its `#!/usr/bin/env python3` line, as claude-code runs its hooks:
            # in the image the agent user cannot reach the harness's own interpreter
            # (/app is root-only), and a hook agy cannot start FAILS OPEN.
            "hooks": [{"type": "command", "command": str(gate), "timeout": 30}],
        }]}}

    # ── command / env ────────────────────────────────────────────────────────
    def command(self, instruction: str, context: RunContext) -> list[str]:
        model = context.force_model or context.model
        return [self.BINARY, "--print", instruction,
                "--agent", AGENT_NAME,
                # accept-edits: file edits inside the workspace (findings.yaml) are
                # approved; anything else that would ask is refused headless.
                "--mode", "accept-edits",
                "--model", model,
                "--output-format", "stream-json",
                "--disable-slash-commands"]

    def env(self, context: RunContext) -> dict[str, str]:
        home = self._home(context)
        return {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            # The pin holds only if agy cannot replace itself (module docstring).
            "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
            **providers.google_env(),
        }

    def inherited_env(self, context: RunContext) -> dict[str, str]:
        """This process's environment less every cloud-account variable
        (`providers.strip_cloud_env`) and every Google/gcloud/Gemini one; `env()` adds
        back exactly the ones agy needs. Provider API keys of other vendors are not
        agy's: dropped too."""
        env = providers.strip_cloud_env(super().inherited_env(context))
        drop = re.compile(r"(?:OPENAI|CODEX|ANTHROPIC|CLAUDE_CODE|FIREWORKS)\w*")
        return {k: v for k, v in env.items()
                if not _GOOGLE_ENV.fullmatch(k) and not drop.fullmatch(k)}

    # ── run ──────────────────────────────────────────────────────────────────
    async def run(self, instruction: str, context: RunContext) -> tuple[str, int]:
        for entry in self._mcp_servers(context).values():
            if (url := entry.get("url")) and url not in self._read_surfaces:
                self._read_surfaces[url] = await read_server_surface(url)
        try:
            raw, exit_code = await super().run(instruction, context)
        finally:
            self.cleanup(context)
        raw_path = self.raw_events_path(context)
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text(raw)
        transcript = to_claude_stream(raw, servers=list(self._mcp_servers(context)),
                                      cli_version=context.agent_cli_version)
        (context.run_dir / "agent" / "transcript.txt").write_text(transcript)
        return transcript, exit_code

    def cleanup(self, context: RunContext) -> None:
        self._adc_copy(context).unlink(missing_ok=True)

    @classmethod
    def cli_version(cls, context: RunContext) -> str | None:
        return cls.installed_version()


# The PreToolUse gate (agy hooks.json; stdin `{"toolCall": {"name", "args"}, …}`, stdout
# `{"decision": …}`). Deny wins over every agy permission setting, so this is the layer
# that does not depend on how agy reads its own rules. agy 1.5.25+ treats a hook that
# exits non-zero, times out or prints junk as ALLOW (fail open), so every error path
# here answers `deny` itself.
_GATE_HOOK = '''#!/usr/bin/env python3
import json, os, subprocess, sys

WORKSPACE = os.path.realpath({workspace!r})
READ_ROOTS = [os.path.realpath(p) for p in {read_roots}]
BUDGET = {budget!r}
DENIED_LOG = {denied_log!r}
CALL_LOG = {call_log!r}
SERVERS = {servers}
FILE_TOOLS = set({file_tools})
READ_TOOLS = set({read_tools})
RESOURCE_TOOLS = set({resource_tools})


def decide(decision, reason=""):
    out = {{"decision": decision}}
    if reason:
        out["reason"] = reason
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    os._exit(0)


def deny(name, reason):
    try:
        os.makedirs(os.path.dirname(DENIED_LOG), exist_ok=True)
        with open(DENIED_LOG, "a") as fh:
            fh.write(json.dumps({{"tool": name, "reason": reason}}) + "\\n")
    except OSError:
        pass
    decide("deny", reason)


def inside(path, root):
    return path == root or path.startswith(root + os.sep)


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {{}}
    call = payload.get("toolCall") or {{}}
    name = str(call.get("name") or "")
    args = call.get("args") or {{}}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {{"raw": args}}
    try:
        with open(CALL_LOG, "a") as fh:
            fh.write(json.dumps({{"tool": name, "args": args}}) + "\\n")
    except OSError:
        pass

    server = next((s for s in SERVERS if name.startswith("mcp_%s_" % s)), None)
    tool = name[len("mcp_%s_" % server):] if server is not None else ""
    if name == "call_mcp_tool" and isinstance(args, dict):
        # agy's generic MCP entry point (lazy tools). Allowed for the harness's own
        # servers alone.
        via = str(args.get("ServerName") or args.get("server_name") or args.get("server") or "")
        if via in SERVERS:
            server = via
            tool = str(args.get("ToolName") or args.get("tool_name") or args.get("tool") or "")
    if server is None and name not in FILE_TOOLS and name not in RESOURCE_TOOLS:
        deny(name, "%s is not available in this environment; use the device tools." % name)

    if name in FILE_TOOLS:
        paths = [v for k, v in (args.items() if isinstance(args, dict) else [])
                 if isinstance(v, str) and ("path" in k.lower() or "file" in k.lower())]
        for p in paths:
            p = p[len("file://"):] if p.startswith("file://") else p
            full = os.path.realpath(p if os.path.isabs(p) else os.path.join(WORKSPACE, p))
            if inside(full, WORKSPACE):
                continue
            if name in READ_TOOLS and any(inside(full, r) for r in READ_ROOTS):
                continue      # agy's own tool schemas and this conversation's screenshots
            deny(name, "file access is limited to the working directory")

    if BUDGET:
        # Every allowed call, as claude-code's `*` PreToolUse matcher does: the hook
        # records the meter's running total and denies a device call past the cap.
        budget_name = "mcp__%s__%s" % (server, tool) if server is not None else name
        proc = subprocess.run([BUDGET],
                              input=json.dumps({{"tool_name": budget_name}}),
                              text=True, capture_output=True, timeout=20)
        if proc.returncode == 2:
            decide("deny", proc.stderr.strip() or "budget exhausted")
        if proc.returncode != 0:
            deny(name, "budget check failed")
    decide("allow")


try:
    main()
except Exception as exc:  # fail CLOSED: agy would run the tool on a crashed hook
    deny("?", "gate error: %s" % type(exc).__name__)
'''


# ── agy stream-json → claude-code stream-json ─────────────────────────────────

def _claude_tool_name(name: str, servers: list[str]) -> str:
    for server in sorted(servers, key=len, reverse=True):
        prefix = f"mcp_{server}_"
        if name.startswith(prefix):
            return f"mcp__{server}__{name[len(prefix):]}"
    return name


def _claude_call(name: str, params: object, servers: list[str]) -> tuple[str, dict]:
    """(claude tool name, input) of an agy tool call. `call_mcp_tool` on one of the
    harness's servers is that server's tool (`mcp__<server>__<ToolName>`, input =
    `Arguments`), exactly as an eager call to it would read; agy's own `toolSummary`
    argument is dropped from MCP inputs (it is agy UI text, not a tool argument)."""
    p = dict(params) if isinstance(params, dict) else {}
    if name == CALL_MCP_TOOL and str(p.get("ServerName") or "") in servers:
        args = p.get("Arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {"raw": args}
        args = dict(args) if isinstance(args, dict) else {}
        for key in _AGY_ONLY_ARGS:
            args.pop(key, None)
        return f"mcp__{p['ServerName']}__{p.get('ToolName') or ''}", args
    claude = _claude_tool_name(name, servers)
    if claude.startswith("mcp__"):
        for key in _AGY_ONLY_ARGS:
            p.pop(key, None)
    return claude, p


def _claude_usage(u: dict | None) -> dict:
    """agy usage → Anthropic-shaped usage. agy's `input_tokens` EXCLUDES the cache
    reads (`total_tokens` = input + output in every event seen), and its
    `output_tokens` INCLUDES `thinking_tokens` (a step whose visible reply is ~17
    tokens reports output 47, thinking 30), so thinking is billed once, as output.
    `thinking_tokens` is carried along for the record and summed by nothing."""
    u = u or {}
    return {"input_tokens": int(u.get("input_tokens") or 0),
            "cache_read_input_tokens": int(u.get("cache_read_tokens") or 0),
            "cache_creation_input_tokens": 0,
            "output_tokens": int(u.get("output_tokens") or 0),
            "thinking_tokens": int(u.get("thinking_tokens") or 0)}


def _result_content(info: dict) -> tuple[list[dict], bool, int]:
    """(content blocks, is_error, images attached) for a finished agy tool step."""
    error = info.get("error")
    if isinstance(error, dict) and error:
        return [{"type": "text", "text": str(error.get("message") or error)}], True, 0
    output = info.get("output")
    text = output if isinstance(output, str) else ("" if output is None
                                                   else json.dumps(output))
    blocks: list[dict] = []
    images = 0
    for m in _OFFLOAD.finditer(text):
        path = Path(m.group(1)[len("file://"):])
        mime = mimetypes.guess_type(path.name)[0] or ""
        if mime.startswith("image/") and path.is_file():
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": mime,
                "data": base64.b64encode(path.read_bytes()).decode()}})
            images += 1
    clean = _OFFLOAD.sub("", text)
    return [{"type": "text", "text": clean}, *blocks], False, images


def to_claude_stream(raw: str, *, servers: list[str], cli_version: str | None = None) -> str:
    """Translate agy's `--output-format stream-json` into claude-code stream-json.

    One `assistant` event per finished agent_response step (its text, its usage, id
    `agy-step-<n>`), one `assistant` tool_use when a tool step first appears (id
    `agy-tool-<n>`, MCP names as `mcp__<server>__<tool>`), one `user` tool_result when
    it finishes (DONE or ERROR; an error is `is_error`), and a final `result` carrying
    agy's cumulative usage. A step killed mid-flight has no result, as on claude-code.
    Lines that are not JSON (agy's own stderr) are dropped; the raw stream is kept
    separately by the adapter."""
    out: list[dict] = []
    model = None
    texts: dict[int, list[str]] = {}
    announced: set[int] = set()
    finished: set[int] = set()
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = e.get("event")
        if kind == "init":
            init = e.get("init") or {}
            model = init.get("model") or model
            out.append({"type": "system", "subtype": "init", "harness": "antigravity-cli",
                        "model": model, "cwd": init.get("cwd"),
                        "agy_version": cli_version,
                        "session_id": e.get("conversation_id")})
        elif kind == "step_update":
            s = e.get("step_update") or {}
            idx = int(s.get("step_index") or 0)
            stype, state = s.get("step_type"), s.get("state")
            if stype == "agent_response":
                if delta := s.get("text_delta"):
                    texts.setdefault(idx, []).append(delta)
                if state == "DONE" and idx not in finished:
                    finished.add(idx)
                    text = "".join(texts.pop(idx, []))
                    out.append({"type": "assistant", "message": {
                        "id": f"agy-step-{idx}", "model": model, "role": "assistant",
                        "content": [{"type": "text", "text": text}] if text else [],
                        "usage": _claude_usage(s.get("usage"))}})
            elif stype == "tool":
                info = s.get("tool_info") or {}
                name = s.get("tool_name") or info.get("name") or ""
                tid = f"agy-tool-{idx}"
                if idx not in announced:
                    announced.add(idx)
                    tool_name, params = _claude_call(name, info.get("parameters"), servers)
                    out.append({"type": "assistant", "message": {
                        "id": tid, "model": model, "role": "assistant",
                        "content": [{"type": "tool_use", "id": tid, "name": tool_name,
                                     "input": params}]}})
                if state in ("DONE", "ERROR") and idx not in finished:
                    finished.add(idx)
                    content, is_error, _ = _result_content(info)
                    if state == "ERROR":
                        is_error = True
                    out.append({"type": "user", "message": {"role": "user", "content": [{
                        "type": "tool_result", "tool_use_id": tid,
                        "content": content, "is_error": is_error}]}})
        elif kind == "result":
            r = e.get("result") or {}
            ok = r.get("status") == "SUCCESS"
            usage = _claude_usage(r.get("usage"))
            out.append({"type": "result", "subtype": "success" if ok else "error",
                        "is_error": not ok, "result": r.get("response") or "",
                        "num_turns": r.get("num_turns"),
                        "duration_ms": int(float(r.get("duration_seconds") or 0) * 1000),
                        "agy_status": r.get("status"), "usage": usage,
                        # agy's own error text (a Vertex 429 RESOURCE_EXHAUSTED, an
                        # auth failure): `failures.classify` reads the transcript.
                        **({"error": str(r["error"])} if r.get("error") else {})})
    return "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in out)


def screenshots_in(transcript: str) -> int:
    """Image blocks in tool results of a translated transcript: screenshots that
    reached the model."""
    n = 0
    for line in transcript.splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("type") != "user":
            continue
        for b in (e.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                n += sum(1 for c in b.get("content") or []
                         if isinstance(c, dict) and c.get("type") == "image")
    return n
