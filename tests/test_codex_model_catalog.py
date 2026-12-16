"""The codex model catalog the bench supplies for GPT-6.3 Astra on Bedrock (QUA-3897).

codex-cli 0.156.1 (the lab kind's pin) has no built-in metadata for
`us.openai.gpt-6.3-astra` and ran it on fallback metadata: no apply_patch tool, no
reasoning settings. The adapter now writes `model_catalog_json` for the models in
`CodexCliAdapter._MODEL_CATALOGS` only. Every other model's config.toml must stay
byte-identical to what the freeze commit (f16027f, tag v2026.12-r1) wrote; the expected
strings below were generated from f16027f's `_config_toml`.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from qualgentbench import pricing
from qualgentbench.adapters.base import RunContext
from qualgentbench.adapters.codex_cli import CodexCliAdapter
from qualgentbench.schemas import Condition

ASTRA_63 = "us.openai.gpt-6.3-astra"
CATALOG = (Path(__file__).resolve().parent.parent / "src" / "qualgentbench" / "data"
           / "codex-model-catalogs" / "gpt-6.3-astra.json")

_HEAD = 'approval_policy = "never"\nsandbox_mode = "danger-full-access"\n'
_BEDROCK = 'model_provider = "amazon-bedrock-runtime"\n'

# config.toml as f16027f writes it ({run_dir} stands for the episode's run dir).
F16027F_CONFIGS = {
    ("us.openai.gpt-6-astra", 0):
        'model = "us.openai.gpt-6-astra"\n' + _HEAD + _BEDROCK,
    ("us.moonshotai.kimi-k3", 0):
        'model = "us.moonshotai.kimi-k3"\n' + _HEAD + _BEDROCK,
    ("gpt-6-astra", 0): 'model = "gpt-6-astra"\n' + _HEAD,
    ("gpt-5.5", 0): 'model = "gpt-5.5"\n' + _HEAD,
    ("us.openai.gpt-6-astra", 40):
        'model = "us.openai.gpt-6-astra"\n' + _HEAD + _BEDROCK
        + '\n[mcp_servers.devloop]\nurl = "http://127.0.0.1:9/mcp"\nrequired = true\n'
          'tool_timeout_sec = 300\n'
          '\n[[hooks.PreToolUse]]\nmatcher = "*"\n'
          '\n[[hooks.PreToolUse.hooks]]\ntype = "command"\n'
          'command = "{run_dir}/codex_home/hooks/tool_cap.py"\n',
}


def _ctx(tmp_path: Path, model: str, cap: int = 0,
         provider: str | None = None) -> RunContext:
    run, ws = tmp_path / "run", tmp_path / "ws"
    run.mkdir(parents=True, exist_ok=True)
    ws.mkdir(parents=True, exist_ok=True)
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"devloop": {"url": "http://127.0.0.1:9/mcp"}}}))
    return RunContext(  # type: ignore[arg-type]
        task=SimpleNamespace(agent=SimpleNamespace(timeout_sec=60)),
        agent="codex-cli", model=model, condition=Condition.no_routines, trial=1,
        run_dir=run, mcp_server="", mcp_config_path=mcp, workspace_dir=ws,
        no_mcp=not cap, force_model=model, provider=provider,
        tool_call_cap=cap or None)


@pytest.mark.parametrize("model,cap", sorted(F16027F_CONFIGS))
def test_every_other_model_config_is_byte_identical_to_f16027f(tmp_path, model, cap):
    ctx = _ctx(tmp_path, model, cap)
    text = CodexCliAdapter()._config_toml(ctx).replace(str(ctx.run_dir), "{run_dir}")
    assert text == F16027F_CONFIGS[(model, cap)]
    assert not (ctx.run_dir / "codex_home" / "model_catalog.json").exists()


@pytest.mark.parametrize("model", [ASTRA_63, "global.openai.gpt-6.3-astra"])
def test_gpt63_astra_gets_the_packaged_catalog_and_nothing_else(tmp_path, model):
    ctx = _ctx(tmp_path, model)
    text = CodexCliAdapter()._config_toml(ctx)
    written = ctx.run_dir / "codex_home" / "model_catalog.json"
    assert written.read_bytes() == CATALOG.read_bytes()
    # The 6.0 config with the model swapped, plus exactly one line.
    assert text == (f'model = "{model}"\n' + _HEAD + _BEDROCK
                    + f"model_catalog_json = {json.dumps(str(written))}\n")


def test_the_catalog_is_written_only_on_bedrock(tmp_path):
    ctx = _ctx(tmp_path, ASTRA_63, provider="openai")
    assert CodexCliAdapter.model_catalog_source(ctx) is None
    assert "model_catalog_json" not in CodexCliAdapter()._config_toml(ctx)


def test_catalog_entry_carries_the_metadata_the_fallback_lacked():
    models = json.loads(CATALOG.read_text())["models"]
    assert [m["slug"] for m in models] == ["global.openai.gpt-6.3-astra", ASTRA_63]
    m = next(m for m in models if m["slug"] == ASTRA_63)
    # What fallback metadata lacked on unit 897ea2ba: the apply_patch tool and the
    # reasoning settings. These match codex 0.156.1's own us.openai.gpt-6-astra.
    assert m["apply_patch_tool_type"] == "freeform"
    assert m["default_reasoning_level"] == "low"
    assert m["default_reasoning_summary"] == "none"
    assert m["supports_reasoning_summary_parameter"] is True
    assert [lvl["effort"] for lvl in m["supported_reasoning_levels"]] == [
        "low", "medium", "high", "xhigh", "max"]
    assert m["shell_type"] == "shell_command"       # an alias of unified_exec in 0.156.1
    assert (m["context_window"], m["max_context_window"]) == (272_000, 872_000)
    # Bedrock rules (upstream 0.177.4 for 6.3; 0.156.1 as for its own 6.0).
    assert m["input_modalities"] == ["text", "image"]
    assert m["tool_mode"] is None and m["use_responses_lite"] is False
    assert m["multi_agent_version"] == "v1" and m["supports_search_tool"] is False
    assert m["service_tiers"] == [] and m["additional_speed_tiers"] == []
    assert m["model_messages"]["instructions_template"].startswith("You are Codex")
    # Fields codex 0.156.1 does not parse are not carried.
    for key in ("minimal_client_version", "available_in_plans",
                "allow_only_chatgpt_workspace_executor"):
        assert key not in m


def test_gpt63_astra_prices_from_the_lab_bedrock_row():
    usage = {"input_tokens": 1_000_000, "cached_input_tokens": 200_000,
             "cache_write_input_tokens": 300_000, "output_tokens": 100_000}
    assert pricing.compute_cost_usd(ASTRA_63, usage) == pytest.approx(
        (500_000 * 8.80 + 200_000 * 0.44 + 300_000 * 11.00 + 100_000 * 44.00) / 1e6)
    m = pricing.usage_metrics(ASTRA_63, {**usage, "usage_source": "turns"})
    assert m["cost_source"] == pricing.COST_ESTIMATED
    # No global row in the lab table: unpriced, never a derived number.
    assert pricing.compute_cost_usd("global.openai.gpt-6.3-astra", usage) is None
    # GPT-6 Astra's rows are untouched.
    assert pricing.compute_cost_usd("us.openai.gpt-6-astra", usage) == pytest.approx(
        (500_000 * 11.00 + 200_000 * 1.10 + 300_000 * 13.75 + 100_000 * 55.00) / 1e6)
