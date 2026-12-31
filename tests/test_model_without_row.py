"""A run on a model id the tables do not know (QUA-3953): `--allow-unverified-model`
lifts codex-cli x Bedrock's vendor check, `--price` prices one model that has no row, and
an offline rescore keeps that price."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner
from test_bugs import _obs, _transcript
from test_rescore_trace import _RECORDED, _episode, _tasks

from qualgentbench import cli, pricing, providers, rescore
from qualgentbench.config import BenchConfig

NEW_BEDROCK = "us.zai.glm-6"
NEW_FIREWORKS = "accounts/fireworks/models/foo"
RATES = {"input": 2.0, "cached_input": 0.2, "output": 8.0}
USAGE = {"usage_source": "result", "input_tokens": 1_000_000, "cached_input_tokens": 500_000,
         "output_tokens": 100_000, "total_tokens": 1_100_000, "reported_cost_usd": 9.99}
COST = 1.0 + 0.1 + 0.8


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    # The gates write these; setting them first makes monkeypatch remove them afterwards.
    for var in (providers.ALLOW_UNVERIFIED_ENV, pricing.PRICE_ENV, providers.PROVIDER_ENV):
        monkeypatch.setenv(var, "")


def _plan(**raw):
    return SimpleNamespace(raw=raw)


# ── --allow-unverified-model ──────────────────────────────────────────────────

def test_codex_unknown_bedrock_vendor_needs_the_flag():
    refusal = providers.pair_refusal("codex-cli", "bedrock", NEW_BEDROCK)
    assert "verified for openai, moonshotai" in refusal
    assert "--allow-unverified-model" in refusal
    cli._apply_unverified_optin(True)
    assert providers.pair_refusal("codex-cli", "bedrock", NEW_BEDROCK) is None
    assert cli._model_optins("codex-cli", NEW_BEDROCK) == {"unverified_model": True}
    # A verified vendor is not marked, flag or no flag.
    assert cli._model_optins("codex-cli", "us.moonshotai.kimi-k3") == {}


@pytest.mark.parametrize("agent,model", [
    ("claude-code", NEW_BEDROCK),                            # a real CLI failure
    ("codex-cli", "us.anthropic.claude-sonnet-5-5"),         # the route returns 404
    ("codex-cli", "glm-6"),                                  # not an inference profile
])
def test_the_flag_does_not_lift_a_measured_failure(agent, model):
    before = providers.pair_refusal(agent, "bedrock", model)
    cli._apply_unverified_optin(True)
    assert before and providers.pair_refusal(agent, "bedrock", model) == before
    assert "--allow-unverified-model" not in before


def test_a_resume_keeps_the_plans_opt_in():
    cli._apply_unverified_optin(False, _plan())
    assert not providers.unverified_allowed()
    cli._apply_unverified_optin(False, _plan(unverified_model=True))
    assert providers.unverified_allowed()


async def test_provenance_stamps_only_an_unverified_episode(monkeypatch):
    from qualgentbench import episode_runner as er

    async def no_avd(_serial):
        return None
    monkeypatch.setattr(er, "_avd_name", no_avd)
    opts = SimpleNamespace(lane=0, lanes=1, attempt=1, segment=0, mcp_server=None,
                           no_mcp=True, agent="codex-cli")
    assert (await er._provenance(opts, "s", unverified_model=True))["unverified_model"] is True
    assert "unverified_model" not in await er._provenance(opts, "s")


# ── --price ───────────────────────────────────────────────────────────────────

def test_claude_code_unknown_fireworks_id_is_priced_by_the_flag():
    assert providers.pair_refusal("claude-code", "fireworks", NEW_FIREWORKS) is None
    m = pricing.usage_metrics(NEW_FIREWORKS, USAGE)
    assert m["cost_usd"] is None and m["cost_source"] == "unpriced"
    assert "price_source" not in m

    cli._gate_price("claude-code", NEW_FIREWORKS, "2,0.2,8")
    m = pricing.usage_metrics(NEW_FIREWORKS, USAGE)
    assert m["cost_usd"] == pytest.approx(COST) and m["cost_source"] == "estimated"
    assert m["price_source"] == "cli" and m["price"] == RATES
    assert cli._model_optins("claude-code", NEW_FIREWORKS) == {"price": RATES}
    # Another model in the same process (a judge, a curator) is not priced by it.
    assert pricing.usage_metrics(NEW_BEDROCK, USAGE)["cost_usd"] is None


def test_the_cache_write_rate_is_optional():
    assert pricing.parse_price("1, 0.1, 5, 1.25")["cache_write"] == 1.25
    for bad in ("", "1,2", "1,2,3,4,5", "a,b,c", "1,-1,2", "nan,1,1"):
        with pytest.raises(ValueError, match="USD per million"):
            pricing.parse_price(bad)


@pytest.mark.parametrize("agent,model", [
    ("claude-code", "accounts/fireworks/models/kimi-k3"),
    ("codex-cli", "us.moonshotai.kimi-k3"),
    ("codex-cli", "gpt-6-astra"),
    ("native", "bedrock/us.anthropic.claude-opus-5-5"),
])
def test_a_price_never_replaces_a_row(agent, model):
    with pytest.raises(click.ClickException, match="already has a price row"):
        cli._gate_price(agent, model, "2,0.2,8")
    pricing.set_run_price(model, RATES)          # and not when forced into the process
    assert "price_source" not in pricing.usage_metrics(model, USAGE)


@pytest.mark.parametrize("models", [None, "", f"{NEW_BEDROCK},{NEW_FIREWORKS}"])
def test_a_price_needs_exactly_one_model(models):
    with pytest.raises(click.ClickException, match="exactly one model"):
        cli._gate_price("claude-code", models, "2,0.2,8")


def test_a_resume_prices_at_the_plans_rates():
    cli._gate_price("claude-code", NEW_FIREWORKS, None, _plan(price=RATES))
    assert pricing.usage_metrics(NEW_FIREWORKS, USAGE)["price"] == RATES
    for plan in (_plan(price=RATES), _plan()):
        with pytest.raises(click.ClickException, match="contradicts the run's plan"):
            cli._gate_price("claude-code", NEW_FIREWORKS, "3,0.2,8", plan)
    # A run without a price clears one left in the environment.
    cli._gate_price("claude-code", NEW_FIREWORKS, None)
    assert pricing.PRICE_ENV not in os.environ


def test_run_accepts_both_flags_and_refuses_a_priced_model(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_leaderboard_bugs", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "_run_async", lambda coro: None)

    def run(model, *extra):
        return CliRunner().invoke(cli.main, [
            "run", "--agent", "codex-cli", "--models", model, "--mode", "hunt", "--app",
            "birday", "--runs-dir", str(tmp_path / "runs"), "--price", "2,0.2,8", *extra])

    ok = run(NEW_BEDROCK, "--allow-unverified-model")
    assert ok.exit_code == 0, ok.output
    assert providers.unverified_allowed()
    assert json.loads(os.environ[pricing.PRICE_ENV]) == {"model": NEW_BEDROCK, "price": RATES}
    refused = run("us.moonshotai.kimi-k3")
    assert refused.exit_code != 0 and "already has a price row" in refused.output


def test_config_keys():
    from qualgentbench import preflight

    base = dict(agent="claude-code", scope={"apps": ["birday"]})
    cfg = BenchConfig(**base, model=NEW_FIREWORKS)
    assert cfg.price is None and cfg.allow_unverified_model is False
    with pytest.raises(ValueError, match="USD per million"):
        BenchConfig(**base, model=NEW_FIREWORKS, price="1,2")
    priced = BenchConfig(**base, model="accounts/fireworks/models/kimi-k3", price="1,2,3")
    check = preflight.check_model(priced)
    assert not check.passed and "already has a price row" in check.detail


def test_an_external_record_without_a_cost_is_priced_and_marked():
    usage = {"model": "house-model-1", "cost_source": "unpriced", "input_tokens": 1_000_000,
             "output_tokens": 100_000, "cached_input_tokens": 500_000}
    assert pricing.record_usage_metrics(usage)["cost_usd"] is None
    pricing.set_run_price("house-model-1", RATES)
    m = pricing.record_usage_metrics(usage)
    assert m["cost_usd"] == pytest.approx(COST) and m["price_source"] == "cli"


# ── rescore ───────────────────────────────────────────────────────────────────

def _priced_episode(tmp_path, model=NEW_FIREWORKS, metrics=None):
    d = _episode(tmp_path, {**_RECORDED, "cost_usd": COST, "cost_source": "estimated",
                            "price_source": "cli", "price": RATES, **(metrics or {})},
                 model=model)
    result_event = {"type": "result", "total_cost_usd": 9.99, "usage": {
        "input_tokens": 500_000, "cache_read_input_tokens": 500_000,
        "output_tokens": 100_000}}
    (d / "agent" / "transcript.txt").write_text(
        _transcript(_obs("Total: 4 items")).rstrip("\n") + "\n" + json.dumps(result_event) + "\n")
    return d


def test_a_rescore_keeps_the_command_line_price(tmp_path):
    d = _priced_episode(tmp_path)
    # A price of the rescoring process is not the episode's.
    pricing.set_run_price(NEW_FIREWORKS, {"input": 99, "cached_input": 99, "output": 99})
    for dry_run in (True, False, False):           # the view's path, a write, a second write
        v = rescore.rescore(d, _tasks(), dry_run)[3]
        assert v.metrics["cost_usd"] == pytest.approx(COST)
        assert v.metrics["cost_source"] == "estimated"
        assert v.metrics["price_source"] == "cli" and v.metrics["price"] == RATES
    assert json.loads((d / "result.json").read_text())["metrics"]["price"] == RATES


def test_a_rescore_of_an_unpriced_episode_stays_unpriced(tmp_path):
    d = _priced_episode(tmp_path, metrics={"cost_usd": None, "cost_source": "unpriced",
                                           "price_source": None, "price": None})
    pricing.set_run_price(NEW_FIREWORKS, RATES)
    assert rescore.rescore(d, _tasks(), True)[3].metrics["cost_source"] == "unpriced"


def test_a_row_added_later_wins_on_rescore(tmp_path, monkeypatch):
    d = _priced_episode(tmp_path)
    monkeypatch.setitem(pricing.PRICING, NEW_FIREWORKS,
                        {"input": 4.0, "cached_input": 0.4, "output": 16.0})
    m = rescore.rescore(d, _tasks(), True)[3].metrics
    assert m["cost_usd"] == pytest.approx(2 * COST)
    assert "price" not in m and "price_source" not in m


# ── the native adapter's LiteLLM ids ──────────────────────────────────────────

@pytest.mark.parametrize("model,row", [
    ("bedrock/us.anthropic.claude-opus-5-5",
     pricing.BEDROCK_PRICING["claude-opus-5-5"]["regional"]),
    ("bedrock/us-east-2/global.anthropic.claude-opus-5-5",
     pricing.BEDROCK_PRICING["claude-opus-5-5"]["global"]),
    ("fireworks_ai/accounts/fireworks/models/kimi-k3",
     pricing.PRICING["accounts/fireworks/models/kimi-k3"]),
    ("bedrock/us.zai.glm-6", None),
    ("openai/gpt-6-astra", pricing.PRICING["gpt-6-astra"]),
])
def test_a_litellm_id_finds_its_providers_row(model, row):
    assert pricing._rates(model) == row


def test_a_cost_litellm_reported_still_stands():
    m = pricing.usage_metrics("bedrock/us.anthropic.claude-opus-5-5", USAGE)
    assert m["cost_usd"] == 9.99 and m["cost_source"] == "reported"
