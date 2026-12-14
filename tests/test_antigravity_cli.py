"""The antigravity-cli adapter (Google's `agy`): provider matrix, Gemini pricing, agy
stream-json → claude stream-json translation, per-episode isolation, the PreToolUse gate,
the arms it refuses, credential types and the version pin.

The event shapes below are the ones agy 1.5.24 printed live (2026-12-04). No credential
here is real: every credential file is a dummy written in this file, and no MCP server or
agy binary is reached (`_surface` and `installed_version` are stubbed).
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from qualgentbench import pricing, providers
from qualgentbench.adapters import REGISTRY
from qualgentbench.adapters import antigravity_cli as agy
from qualgentbench.adapters.antigravity_cli import (
    AGENT_NAME,
    AGY_IDENTITY,
    AGY_VERSION_PIN,
    EAGER_TOOLS,
    AntigravityCliAdapter,
    ArmUnsupported,
    screenshots_in,
    to_claude_stream,
)
from qualgentbench.adapters.base import RunContext
from qualgentbench.schemas import Condition
from qualgentbench.transcript import TranscriptParser

GEMINI = "gemini-4-hydrogen-low"
_REAL_SURFACE = AntigravityCliAdapter._surface
PROJECT = "dummy-project-123"


@pytest.fixture
def google_env(tmp_path, monkeypatch):
    adc = tmp_path / "adc.json"
    adc.write_text('{"type": "authorized_user", "refresh_token": "dummy"}')
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    monkeypatch.setenv("GOOGLE_CLOUD_QUOTA_PROJECT", PROJECT)
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    monkeypatch.delenv(providers.PROVIDER_ENV, raising=False)
    # What a host might carry that agy must not inherit.
    for var, value in {"AWS_PROFILE": "p", "AWS_SECRET_ACCESS_KEY": "s" * 40,
                       "CLOUDSDK_CORE_PROJECT": "other", "GEMINI_API_KEY": "g" * 20,
                       "GOOGLE_API_KEY": "k" * 20, "OPENAI_API_KEY": "sk-dummy",
                       "ANTHROPIC_API_KEY": "sk-ant-dummy"}.items():
        monkeypatch.setenv(var, value)
    monkeypatch.delenv(agy.CREDENTIALS_ENV, raising=False)
    monkeypatch.delenv(agy.AGY_VERSION_ENV, raising=False)
    monkeypatch.setattr(AntigravityCliAdapter, "installed_version",
                        classmethod(lambda cls: AGY_VERSION_PIN))
    monkeypatch.setattr(AntigravityCliAdapter, "_surface", lambda self, entry: SURFACE)
    return adc


# What the stubbed DevLoop server serves: its instructions, every eager tool and two
# lazy ones, each with a small schema.
INSTRUCTIONS = "APP SOURCE: none. Test the installed build.\nCall qg_start first."
SURFACE = {"instructions": INSTRUCTIONS, "tools": [
    {"name": t, "description": f"{t} does a thing.", "inputSchema": {"type": "object"}}
    for t in (*EAGER_TOOLS, "mobile_get_permissions", "mobile_js_evaluate")]}


def _ctx(tmp_path: Path, *, cap: int | None = None, addendum: str | None = None,
         model: str = GEMINI, no_mcp: bool = False, memory: str | None = None) -> RunContext:
    run_dir = tmp_path / "run"
    ws = run_dir / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    mcp = run_dir / "mcp_config.json"
    mcp.write_text(json.dumps({"mcpServers": {"device": {
        "type": "http", "url": "http://127.0.0.1:9/mcp"}}}))
    return RunContext(  # type: ignore[arg-type]
        task=SimpleNamespace(agent=SimpleNamespace(timeout_sec=60)),
        agent="antigravity-cli", model=model, condition=Condition.no_routines, trial=1,
        run_dir=run_dir, mcp_server="", mcp_config_path=mcp, workspace_dir=ws,
        force_model=model, tool_call_cap=cap, developer_instructions=addendum,
        no_mcp=no_mcp, memory_text=memory)


# ── providers ─────────────────────────────────────────────────────────────────

def test_registered():
    assert REGISTRY["antigravity-cli"] is AntigravityCliAdapter


@pytest.mark.parametrize("agent,model,expected", [
    ("antigravity-cli", GEMINI, "google"),
    ("antigravity-cli", None, "google"),
    ("codex-cli", GEMINI, "google"),      # the id's shape names Google …
])
def test_resolve(agent, model, expected, monkeypatch):
    monkeypatch.delenv(providers.PROVIDER_ENV, raising=False)
    assert providers.resolve(agent, model) == expected


@pytest.mark.parametrize("agent,provider,model,needle", [
    ("codex-cli", "google", GEMINI, "no google route"),          # … and is refused there
    ("claude-code", "google", GEMINI, "no google route"),
    ("antigravity-cli", "google", "gpt-6-astra", "Gemini models only"),
    ("antigravity-cli", "google", None, "Gemini models only"),
    ("antigravity-cli", "bedrock", "us.moonshotai.kimi-k3", "no bedrock route"),
    ("codex-cli", "openai", GEMINI, "pass --provider google"),
    # The effort is part of the treatment: a bare id would run at agy's default and be
    # recorded without it.
    ("antigravity-cli", "google", "gemini-4-neon", "name the reasoning effort"),
])
def test_refusals(agent, provider, model, needle):
    refusal = providers.pair_refusal(agent, provider, model)
    assert refusal is not None and needle in refusal


def test_supported_pair_and_missing_project(monkeypatch):
    for m in (GEMINI, "gemini-4-neon-xhigh", "gemini-4-carbon-medium"):
        assert providers.pair_refusal("antigravity-cli", "google", m) is None
    monkeypatch.delenv("GOOGLE_CLOUD_QUOTA_PROJECT", raising=False)
    (problem,) = providers.problems("antigravity-cli", "google", GEMINI)
    assert "GOOGLE_CLOUD_QUOTA_PROJECT" in problem
    with pytest.raises(providers.ProviderError, match="GOOGLE_CLOUD_QUOTA_PROJECT"):
        providers.google_env()
    monkeypatch.setenv("GOOGLE_CLOUD_QUOTA_PROJECT", PROJECT)
    assert providers.google_env() == {"AGY_ADC_AUTH": "true",
                                      "GOOGLE_CLOUD_QUOTA_PROJECT": PROJECT,
                                      "GOOGLE_CLOUD_LOCATION": "global"}
    # The pricing rows are global prices; a regional endpoint is refused, not mispriced.
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    assert any("global" in p for p in providers.problems("antigravity-cli", "google", GEMINI))
    with pytest.raises(providers.ProviderError, match="global"):
        providers.google_env()


def test_auth_refusal_names_missing_adc(tmp_path, monkeypatch):
    monkeypatch.delenv(agy.CREDENTIALS_ENV, raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "nope.json"))
    refusal = AntigravityCliAdapter().auth_refusal()
    assert refusal and "application-default login" in refusal


def _cred(tmp_path: Path, name: str, doc: dict) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(doc))
    return path


def test_credential_types_the_lab_can_hand_over(tmp_path, monkeypatch):
    token = tmp_path / "oidc.token"
    token.write_text("x")
    wif = {"type": "external_account", "audience": "//iam.googleapis.com/projects/0/x",
           "subject_token_type": "urn:ietf:params:aws:token-type:aws4_request",
           "token_url": "https://sts.googleapis.com/v1/token"}
    ok = {
        "authorized_user": ({"type": "authorized_user"}, "google_user_adc"),
        "sa": ({"type": "service_account", "private_key": "k"}, "google_service_account"),
        "aws_imds": ({**wif, "credential_source": {
            "environment_id": "aws1", "url": "http://169.254.169.254/x"}},
            "google_workload_identity"),
        "oidc_file": ({**wif, "credential_source": {"file": str(token)}},
                      "google_workload_identity"),
    }
    for name, (doc, mode) in ok.items():
        assert agy.credential_problem(_cred(tmp_path, name, doc)) == (mode, None), name
    bad = {
        # AWS keys from the environment never reach the agent (strip_cloud_env).
        "aws_env": ({**wif, "credential_source": {"environment_id": "aws1"}}, "environment"),
        "oidc_missing": ({**wif, "credential_source": {"file": str(tmp_path / "no")}},
                         "does not exist"),
        "api_key": ({"type": "api_key"}, "has type"),
    }
    for name, (doc, needle) in bad.items():
        mode, problem = agy.credential_problem(_cred(tmp_path, name, doc))
        assert mode is None and needle in problem, name
    # The lab's variable beats GOOGLE_APPLICATION_CREDENTIALS.
    sa = tmp_path / "sa"
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "authorized_user"))
    monkeypatch.setenv(agy.CREDENTIALS_ENV, str(sa))
    assert agy.credential_source() == sa


def test_version_pin(monkeypatch, google_env):
    adapter = AntigravityCliAdapter()
    assert adapter.auth_refusal() is None
    monkeypatch.setattr(AntigravityCliAdapter, "installed_version",
                        classmethod(lambda cls: "1.5.27"))
    refusal = adapter.auth_refusal()
    assert refusal and AGY_VERSION_PIN in refusal and agy.AGY_VERSION_ENV in refusal
    monkeypatch.setenv(agy.AGY_VERSION_ENV, "1.5.27")       # adopted on purpose
    assert adapter.auth_refusal() is None


# ── pricing ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model,key,rates", [
    ("gemini-4-hydrogen-low", "gemini-4-hydrogen", (1.50, 0.075, 7.50)),
    ("gemini-4-hydrogen-medium", "gemini-4-hydrogen", (1.50, 0.075, 7.50)),
    ("gemini-4-neon-xhigh", "gemini-4-neon", (3.00, 0.15, 15.00)),
    ("gemini-4-carbon-high", "gemini-4-carbon", (4.00, 0.20, 20.00)),
])
def test_gemini_prices_by_base_model(model, key, rates):
    assert pricing.normalize_model(model) == key
    assert pricing.gemini_effort(model) == model.rsplit("-", 1)[1]
    row = pricing._rates(model)
    assert (row["input"], row["cached_input"], row["output"]) == rates


def test_cache_reads_are_exclusive_of_agy_input_and_thinking_is_output():
    # agy: input 3389 EXCLUDES cache_read 7831 (total 3436 = 3389 + 47); output 47
    # INCLUDES thinking 30. The translation makes input inclusive, as the pricer wants.
    raw = "\n".join(json.dumps(e) for e in [
        {"event": "init", "init": {"model": GEMINI, "cwd": "/w", "tools": []}},
        {"event": "result", "result": {"status": "SUCCESS", "response": "x", "usage": {
            "input_tokens": 3389, "output_tokens": 47, "thinking_tokens": 30,
            "cache_read_tokens": 7831, "total_tokens": 3436}}},
    ])
    usage = TranscriptParser(to_claude_stream(raw, servers=["device"])).token_usage()
    assert usage["input_tokens"] == 3389 + 7831
    assert usage["cached_input_tokens"] == 7831
    assert usage["output_tokens"] == 47
    block = pricing.usage_metrics(GEMINI, usage)
    assert block["cost_source"] == pricing.COST_ESTIMATED
    assert block["cost_usd"] == pytest.approx(
        (3389 * 1.50 + 7831 * 0.075 + 47 * 7.50) / 1e6, abs=1e-6)


# ── the event translation ─────────────────────────────────────────────────────

def _agy_stream(png: Path) -> str:
    step = lambda **k: {"event": "step_update", "step_update": {
        "conversation_id": "c", **k}}
    events = [
        {"event": "init", "conversation_id": "c",
         "init": {"model": GEMINI, "cwd": "/w", "tools": ["run_command"]}},
        step(step_index=0, state="DONE", step_type="user_input"),
        step(step_index=1, state="ACTIVE", step_type="agent_response", text_delta="Look"),
        step(step_index=1, state="DONE", step_type="agent_response", text_delta="ing.",
             usage={"input_tokens": 9888, "output_tokens": 108, "thinking_tokens": 82,
                    "cache_read_tokens": 0, "total_tokens": 9996}),
        step(step_index=2, state="ACTIVE", step_type="tool",
             tool_name="mcp_device_mobile_observe_screen",
             tool_info={"name": "mcp_device_mobile_observe_screen",
                        "parameters": {"device": "emulator-5554",
                                       "toolSummary": "Observe"}}),
        step(step_index=2, state="DONE", step_type="tool",
             tool_name="mcp_device_mobile_observe_screen",
             tool_info={"name": "mcp_device_mobile_observe_screen",
                        "parameters": {"device": "emulator-5554"},
                        "output": 'Contacts\n[Resource offloaded to file://' + str(png) + ']'}),
        step(step_index=3, state="ACTIVE", step_type="tool", tool_name="call_mcp_tool",
             tool_info={"name": "call_mcp_tool", "parameters": {
                 "ServerName": "device", "ToolName": "mobile_get_permissions",
                 "Arguments": {"device": "emulator-5554", "package_id": "a.b"}}}),
        step(step_index=3, state="DONE", step_type="tool", tool_name="call_mcp_tool",
             tool_info={"name": "call_mcp_tool", "output": "granted: none"}),
        step(step_index=4, state="ACTIVE", step_type="tool", tool_name="run_command",
             tool_info={"name": "run_command", "parameters": {"CommandLine": "ls"}}),
        step(step_index=4, state="ERROR", step_type="tool", tool_name="run_command",
             tool_info={"name": "run_command", "error": {
                 "type": "TOOL_ERROR", "message": "tool call denied by pre-tool hook"}}),
        step(step_index=5, state="DONE", step_type="agent_response",
             text_delta="RESULT: verdict=pass",
             usage={"input_tokens": 3389, "output_tokens": 47, "thinking_tokens": 30,
                    "cache_read_tokens": 7831, "total_tokens": 3436}),
        {"event": "result", "result": {"status": "SUCCESS",
                                       "response": "Looking.RESULT: verdict=pass",
                                       "num_turns": 1, "usage": {
            "input_tokens": 13277, "output_tokens": 155, "thinking_tokens": 112,
            "cache_read_tokens": 7831, "total_tokens": 13432}}},
    ]
    return "agy: some stderr line\n" + "\n".join(json.dumps(e) for e in events) + "\n"


def test_translation_reads_like_claude_code(tmp_path):
    png = tmp_path / "media_0.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    out = to_claude_stream(_agy_stream(png), servers=["device"], cli_version="1.5.24")
    parser = TranscriptParser(out)
    events = parser.events()
    assert [(e.server, e.name) for e in events] == [
        ("device", "mobile_observe_screen"), ("device", "mobile_get_permissions"),
        ("", "run_command")]
    observe, perms, shell = events
    assert observe.input == {"device": "emulator-5554"}         # toolSummary dropped
    assert observe.result_text.strip() == "Contacts" and not observe.is_error
    assert perms.input == {"device": "emulator-5554", "package_id": "a.b"}
    assert shell.is_error and "denied" in shell.result_text
    assert parser.model() == GEMINI
    assert parser.token_usage()["usage_source"] == "result"
    assert screenshots_in(out) == 1
    timeline = parser.timeline()
    assert any(entry.images for entry in timeline)


def test_a_killed_run_falls_back_to_per_step_usage(tmp_path):
    raw = "\n".join(line for line in _agy_stream(tmp_path / "gone.png").splitlines()
                    if '"event": "result"' not in line)
    usage = TranscriptParser(to_claude_stream(raw, servers=["device"])).token_usage()
    assert usage["usage_source"] == "stream"
    assert usage["input_tokens"] == 9888 + 3389 + 7831
    assert usage["output_tokens"] == 108 + 47


# ── isolation ─────────────────────────────────────────────────────────────────

def test_prepare_isolates_home_config_and_credentials(tmp_path, google_env):
    adapter, ctx = AntigravityCliAdapter(), _ctx(tmp_path, cap=40)
    adapter.prepare(ctx)
    home = ctx.run_dir / "agy_home"
    mcp = json.loads((home / ".gemini/config/mcp_config.json").read_text())["mcpServers"]
    assert mcp["device"]["serverUrl"] == "http://127.0.0.1:9/mcp"
    assert set(mcp["device"]["tools"]) == set(EAGER_TOOLS)
    assert "enabledTools" not in mcp["device"]       # it would remove call_mcp_tool
    agent_md = (home / f".gemini/config/agents/{AGENT_NAME}.md").read_text()
    assert "tools:\n  - read_file\n  - write_file\n  - edit_file\n" in agent_md
    # agy's own identity text, then the server's instructions as claude-code frames them.
    body = agent_md.split("---\n", 2)[2]
    assert body.startswith(AGY_IDENTITY + "\n\n# MCP Server Instructions\n")
    assert f"\n## device\n{INSTRUCTIONS}\n" in body
    surface = json.loads((ctx.run_dir / "agent/agy_tool_surface.json").read_text())
    dev = surface["servers"]["device"]
    assert dev["eager"] == list(EAGER_TOOLS)
    assert dev["lazy"] == ["mobile_get_permissions", "mobile_js_evaluate"]
    assert dev["instructions_inlined"] and 0 < dev["eager_bytes"] < agy.EAGER_BUDGET_BYTES
    settings = json.loads((home / ".gemini/antigravity-cli/settings.json").read_text())
    assert settings["permissions"]["allow"] == ["mcp(device/*)"]
    assert "command(*)" in settings["permissions"]["deny"]
    assert not (ctx.workspace_dir / "AGENTS.md").exists()
    adc = home / ".config/gcloud/application_default_credentials.json"
    assert adc.read_text() == google_env.read_text() and not adc.is_symlink()
    assert ctx.auth_mode == "google_user_adc" and ctx.agent_cli_version == AGY_VERSION_PIN
    # Hooks run by their shebang (the image's agent user cannot reach /app's python).
    hooks = json.loads((home / ".gemini/config/hooks.json").read_text())
    (entry,) = hooks["qgb-gate"]["PreToolUse"][0]["hooks"]
    assert entry["command"] == str(home / "hooks/gate.py")
    assert (home / "hooks/gate.py").read_text().startswith("#!/usr/bin/env python3\n")
    assert sys.executable not in (home / "hooks/gate.py").read_text()
    # The budget is the shared hook over the shared interaction log.
    budget = home / "hooks/tool_cap.py"
    assert str(ctx.run_dir / "interactions.json") in budget.read_text()
    adapter.cleanup(ctx)
    assert not adc.exists()

    env = {**adapter.inherited_env(ctx), **adapter.env(ctx)}
    assert env["HOME"] == str(home)
    assert env["AGY_ADC_AUTH"] == "true" and env["GOOGLE_CLOUD_QUOTA_PROJECT"] == PROJECT
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
    for leaked in ("AWS_PROFILE", "AWS_SECRET_ACCESS_KEY", "CLOUDSDK_CORE_PROJECT",
                   "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
                   "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        assert leaked not in env, leaked

    cmd = adapter.command("brief", ctx)
    assert cmd[:3] == ["agy", "--print", "brief"]
    assert cmd[cmd.index("--agent") + 1] == AGENT_NAME
    assert cmd[cmd.index("--model") + 1] == GEMINI
    assert "--dangerously-skip-permissions" not in cmd


def test_eager_tools_over_agys_budget_are_refused(tmp_path, google_env, monkeypatch):
    big = {"instructions": "", "tools": [
        {"name": t, "description": "x" * 4000, "inputSchema": {}} for t in EAGER_TOOLS]}
    monkeypatch.setattr(AntigravityCliAdapter, "_surface", lambda self, entry: big)
    with pytest.raises(RuntimeError, match="budget"):
        AntigravityCliAdapter().prepare(_ctx(tmp_path))


@pytest.mark.parametrize("kwargs,needle", [
    ({"memory": "remembered"}, "memory"),
    ({"memory": "remembered", "no_mcp": True}, "memory"),
    ({"addendum": "Be terse.", "no_mcp": True}, "system addendum"),
    ({"addendum": "Be terse."}, "system addendum"),
])
def test_unsupported_arms_are_refused(tmp_path, google_env, kwargs, needle):
    with pytest.raises(ArmUnsupported, match=re.escape(needle)):
        AntigravityCliAdapter().prepare(_ctx(tmp_path, **kwargs))
    assert not (tmp_path / "run/agy_home/.config").exists()     # nothing staged


def test_arm_refusal_for_the_cli():
    # Both tool arms run (the bare arm since QUA-3895); the other three stay refused.
    assert agy.arm_refusal(mcp_server=True, mode="journey") is None
    assert agy.arm_refusal(mcp_server=False, mode="journey") is None
    for mcp in (True, False):
        assert "creation" in agy.arm_refusal(mcp_server=mcp, mode="create")
        assert "memory" in agy.arm_refusal(mcp_server=mcp, memory=True)
        assert "system addendum" in agy.arm_refusal(mcp_server=mcp, system_addendum=True)


def test_prepare_refuses_a_non_gemini_model(tmp_path, google_env):
    with pytest.raises(providers.ProviderError, match="Gemini models only"):
        AntigravityCliAdapter().prepare(_ctx(tmp_path, model="gpt-6-astra"))


def _gate(ctx: RunContext, payload: dict) -> dict:
    gate = ctx.run_dir / "agy_home/hooks/gate.py"
    proc = subprocess.run([sys.executable, str(gate)], input=json.dumps(payload),
                          text=True, capture_output=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_gate_allows_only_device_tools_and_workspace_files(tmp_path, google_env):
    adapter, ctx = AntigravityCliAdapter(), _ctx(tmp_path, cap=2)
    adapter.prepare(ctx)
    (ctx.run_dir / "interactions.json").write_text('{"interactions": 0}')
    ws = ctx.workspace_dir
    allow = [
        {"name": "mcp_device_mobile_tap", "args": {"device": "e", "x": 1, "y": 2}},
        {"name": "call_mcp_tool", "args": {"ServerName": "device",
                                           "ToolName": "mobile_get_permissions"}},
        {"name": "write_file", "args": {"Path": str(ws / "findings.yaml")}},
        {"name": "read_file", "args": {"Path": "findings.yaml"}},
        # agy's prompt points the model at its own schema files (lazy tools) and its
        # offloaded screenshots; reading them is allowed, writing is not.
        {"name": "read_file", "args": {"Path": str(
            ctx.run_dir / "agy_home/.gemini/antigravity-cli/mcp/device/qg_docs.json")}},
        {"name": "view_file", "args": {"AbsolutePath": "file://" + str(
            ctx.run_dir / "agy_home/.gemini/antigravity-cli/brain/c/.system_generated/"
            "steps/3/media_0.jpg")}},
    ]
    deny = [
        {"name": "run_command", "args": {"CommandLine": "adb devices"}},
        {"name": "search_web", "args": {"query": "x"}},
        {"name": "read_url_content", "args": {"Url": "https://example.com"}},
        {"name": "invoke_subagent", "args": {}},
        {"name": "call_mcp_tool", "args": {"ServerName": "other", "ToolName": "x"}},
        {"name": "read_file", "args": {"Path": "../agy_home/hooks/gate.py"}},
        {"name": "read_file", "args": {"Path": "/etc/hosts"}},
        {"name": "write_file", "args": {"Path": str(ws.parent / "result.json")}},
        {"name": "write_file", "args": {"Path": str(
            ctx.run_dir / "agy_home/.gemini/antigravity-cli/mcp/device/qg_docs.json")}},
        {"name": "read_file", "args": {"Path": str(
            ctx.run_dir / "agy_home/.config/gcloud/application_default_credentials.json")}},
    ]
    for call in allow:
        assert _gate(ctx, {"toolCall": call})["decision"] == "allow", call
    for call in deny:
        assert _gate(ctx, {"toolCall": call})["decision"] == "deny", call
    # Over budget: device calls are denied by the shared hook, and the sentinel drops.
    (ctx.run_dir / "interactions.json").write_text('{"interactions": 3}')
    assert _gate(ctx, {"toolCall": allow[0]})["decision"] == "deny"
    assert (ctx.run_dir / "truncated").exists()
    logged = (ctx.run_dir / "agent/agy_denied_tools.jsonl").read_text().splitlines()
    assert len(logged) == len(deny)


def test_gate_fails_closed(tmp_path, google_env):
    # agy 1.5.25+ runs the tool when a PreToolUse hook errors, so the gate must answer
    # `deny` itself: here the budget hook is broken.
    adapter, ctx = AntigravityCliAdapter(), _ctx(tmp_path, cap=5)
    adapter.prepare(ctx)
    (ctx.run_dir / "interactions.json").write_text('{"interactions": 0}')
    (ctx.run_dir / "agy_home/hooks/tool_cap.py").write_text("raise SystemExit(7)\n")
    tap = {"name": "mcp_device_mobile_tap", "args": {"device": "e", "x": 1, "y": 2}}
    assert _gate(ctx, {"toolCall": tap})["decision"] == "deny"
    # A payload that breaks the gate itself (not an object) is denied too.
    gate = ctx.run_dir / "agy_home/hooks/gate.py"
    proc = subprocess.run([sys.executable, str(gate)], input="[1, 2]", text=True,
                          capture_output=True, timeout=30, check=False)
    assert proc.returncode == 0 and json.loads(proc.stdout)["decision"] == "deny"


def test_run_reads_the_server_surface_on_the_runners_loop(tmp_path, google_env, monkeypatch):
    # In an episode the MCP meter runs on the runner's own event loop, so `prepare`
    # (synchronous) must not read through it: `run` reads first, `prepare` reuses it.
    seen = []

    async def _read(url, *, timeout=20.0):
        seen.append(url)
        return SURFACE

    monkeypatch.setattr(agy, "read_server_surface", _read)
    monkeypatch.setattr(agy, "fetch_server_surface",
                        lambda url, **k: pytest.fail("prepare read the server again"))
    monkeypatch.setattr(AntigravityCliAdapter, "_surface", _REAL_SURFACE)
    adapter = AntigravityCliAdapter()

    async def _base_run(self, instruction, context):
        self.prepare(context)
        return "", 0

    monkeypatch.setattr(agy.AgentAdapter, "run", _base_run)
    ctx = _ctx(tmp_path)
    asyncio.run(adapter.run("brief", ctx))
    assert seen == ["http://127.0.0.1:9/mcp"]
    assert INSTRUCTIONS in (ctx.run_dir / f"agy_home/.gemini/config/agents/{AGENT_NAME}.md"
                            ).read_text()


def test_cli_gate_refuses_unsupported_arms():
    import click

    from qualgentbench.cli import _gate_agent_arm
    _gate_agent_arm("antigravity-cli", "journey", "http://127.0.0.1:51871", None)
    _gate_agent_arm("antigravity-cli", "journey", None, None)    # the bare arm (QUA-3895)
    _gate_agent_arm("codex-cli", "journey", None, None)          # other agents untouched
    for args in (("create", "http://x", None), ("create", None, None),
                 ("journey", "http://x", Path("addendum.md")),
                 ("journey", None, Path("addendum.md"))):
        with pytest.raises(click.ClickException):
            _gate_agent_arm("antigravity-cli", *args)


def test_preflight_auth_check(google_env):
    from qualgentbench.preflight import _check_auth
    cfg = SimpleNamespace(agent="antigravity-cli", model="gemini-4-neon-medium",
                          provider=None, mcp_server="http://127.0.0.1:51871")
    ok = _check_auth(cfg)
    assert ok.passed and "google_user_adc" in ok.detail and AGY_VERSION_PIN in ok.detail
    bare = _check_auth(SimpleNamespace(**{**vars(cfg), "mcp_server": None}))
    assert bare.passed and "google_user_adc" in bare.detail    # the bare arm (QUA-3895)


def test_a_vertex_quota_error_reads_as_rate_limited():
    from qualgentbench.failures import RATE_LIMITED, classify
    raw = "\n".join(json.dumps(e) for e in [
        {"event": "init", "init": {"model": GEMINI, "cwd": "/w", "tools": []}},
        {"event": "result", "result": {"status": "ERROR", "response": "", "error": (
            "Error 429, Message: Resource has been exhausted (e.g. check quota)., "
            "Status: RESOURCE_EXHAUSTED"), "usage": {}}},
    ])
    out = to_claude_stream(raw, servers=["device"])
    assert json.loads(out.splitlines()[-1])["error"].endswith("RESOURCE_EXHAUSTED")
    assert classify(out, 1) == RATE_LIMITED
