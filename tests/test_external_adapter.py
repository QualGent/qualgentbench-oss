"""The generic external adapter (QUA-3829, plan F9): any command that leaves an episode
record.

A stub harness (`tests/fixtures/external_harness/stub_harness.py`, no device, no model)
writes a hand-made record into its working folder. It is run through the real
`run_episode` with the fake device of `test_agent_dump` and scored end to end: the bench
completes the record, the row identity is harness / `none` / condition, the capability
levels come from the manifest, and the journey scorer reads the record alone.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import click
import pytest

from qualgentbench import cli, journey, pricing, providers, rescore
from qualgentbench import episode_runner as er
from qualgentbench.adapters import REGISTRY, external
from qualgentbench.adapters.external import (
    ManifestError,
    load_manifest,
    load_registered,
    parse_manifest,
    record_verdict,
)
from qualgentbench.episode_record import load_record, row_identity, validate_record
from qualgentbench.gates import levels_for
from test_agent_dump import APP, SERIAL, _episode, device  # noqa: F401 — fake device
from test_journey import _spec, _task

_REAL_SLEEP = asyncio.sleep
FIXTURE = Path(__file__).parent / "fixtures" / "external_harness"
MANIFEST = FIXTURE / "manifest.yaml"

GOOD = {"name": "my-harness", "version": "1.0", "pin": {"kind": "none", "value": ""},
        "command": ["/bin/true"], "model": "none",
        "capabilities": {"observations": "full", "actions": "full",
                         "isolation": "declared", "budget": "wall_clock_only"}}


def _with(**kw) -> dict:
    doc = json.loads(json.dumps(GOOD))
    for k, v in kw.items():
        if k in GOOD["capabilities"]:
            doc["capabilities"][k] = v
        else:
            doc[k] = v
    return doc


# ── the manifest ──────────────────────────────────────────────────────────────


def test_the_fixture_manifest_loads_and_resolves_its_command():
    m = load_manifest(MANIFEST)
    assert (m.name, m.model, m.isolation, m.budget) == (
        "stub-harness", "none", "declared", "wall_clock_only")
    assert m.command == (str((FIXTURE / "stub_harness.py").resolve()),)
    assert len(m.sha256) == 64
    caps = m.capabilities()
    assert caps["harness"] == {"name": "stub-harness", "version": "0.1.0",
                               "pin": {"kind": "none", "value": ""}}


@pytest.mark.parametrize("doc, needle", [
    (_with(isolation="enforced"), "contamination scan"),
    (_with(budget="enforced"), "budget hook"),
    (_with(name="My Harness"), "name:"),
    (_with(pin={"kind": "commit", "value": "abc"}), "40-hex"),
    (_with(pin={"kind": "none", "value": "x"}), "empty value"),
    (_with(model="gpt-5.5"), "model:"),
    (_with(command=[]), "command:"),
    (_with(observations="most"), "capabilities.observations"),
    (_with(extra=1), "unknown field 'extra'"),
])
def test_a_bad_manifest_is_refused_with_its_reason(doc, needle):
    with pytest.raises(ManifestError) as exc:
        parse_manifest(doc)
    assert needle in str(exc.value)


def test_registration_reads_the_env_and_never_shadows_a_name(tmp_path):
    registry = {"claude-code": object}
    names = load_registered(registry, {external.EXTERNAL_HARNESSES_ENV: str(MANIFEST)})
    assert names == ["stub-harness"]
    cls = registry["stub-harness"]
    assert cls.name == "stub-harness" and external.external_manifest(cls).model_free
    assert cls.manifest.isolation == "declared"
    with pytest.raises(ManifestError, match="already registered"):
        load_registered(registry, {external.EXTERNAL_HARNESSES_ENV: str(MANIFEST)})
    clash = tmp_path / "clash.json"
    clash.write_text(json.dumps(_with(name="claude-code")))
    with pytest.raises(ManifestError, match="already registered"):
        load_registered(registry, {external.EXTERNAL_HARNESSES_ENV: str(clash)})


# ── providers and pricing accept a harness with no model ──────────────────────


def test_providers_accept_model_none_for_an_external_harness_only():
    assert providers.resolve("stub-harness", "none") is None
    assert providers.problems("stub-harness", None, "none") == []
    assert providers.resolve("claude-code", "none") is None
    assert "runs one model" in providers.problems("claude-code", None, "none")[0]


def test_record_usage_metrics():
    free = pricing.record_usage_metrics({"model": "none", "cost_source": "model_free",
                                         "cost_usd": 0, "input_tokens": 0,
                                         "output_tokens": 0})
    assert (free["cost_usd"], free["cost_source"]) == (0.0, "model_free")
    est = pricing.record_usage_metrics({"model": "gpt-5.5", "cost_source": "unpriced",
                                        "cost_usd": None, "input_tokens": 1_000_000,
                                        "output_tokens": 0})
    assert (est["cost_usd"], est["cost_source"]) == (5.0, "estimated")
    none = pricing.record_usage_metrics({"model": "none", "cost_source": "unavailable",
                                         "cost_usd": None, "input_tokens": 0,
                                         "output_tokens": 0})
    assert none["cost_usd"] is None and none["total_tokens"] is None


# ── one episode, end to end ───────────────────────────────────────────────────


@pytest.fixture
def stub(device, monkeypatch, tmp_path):  # noqa: F811
    """`run_episode` with the fake device, the stub harness registered as an adapter,
    and the seeded `avg-bug` journey case of test_journey."""
    device(u2=False)

    async def sleep(delay=0, *a, **kw):
        await _REAL_SLEEP(min(delay, 0.02))

    monkeypatch.setattr(asyncio, "sleep", sleep)
    cls = external.register(load_manifest(MANIFEST), {})
    monkeypatch.setitem(REGISTRY, cls.name, cls)

    def run(mode: str = "ok", *, bugs=("avg-bug",)):
        monkeypatch.setenv("STUB_HARNESS_MODE", mode)
        task, opts, _probe = _episode(monkeypatch, tmp_path, [])
        monkeypatch.setattr(er, "get_adapter", lambda name: cls())
        task = _task(_spec(bugs=list(bugs)))
        task.bundle_id = APP
        opts.agent, opts.model, opts.task_type = cls.name, "none", journey.TASK_TYPE
        opts.verdict_fn = journey.journey_verdict      # what lanes pass; must be bypassed
        return task, opts, None

    return run


async def _run(stub_run, mode="ok", **kw):
    task, opts, _ = stub_run(mode, **kw)
    result = await er.run_episode(task, opts)
    run_dir = next((opts.runs_dir).rglob("result.json")).parent
    return task, result, run_dir


async def test_a_stub_harness_is_run_and_scored_end_to_end(stub):
    task, result, run_dir = await _run(stub)
    record = run_dir / "record"
    assert validate_record(record) == []
    assert result.provenance["episode_record"]["valid"] is True
    # Row identity: harness, model none, condition.
    assert (result.agent, result.model) == ("stub-harness", "none")
    ident = row_identity(record)
    assert (ident.harness, ident.model) == ("stub-harness", "none")
    # capabilities.json is the manifest's, not the file the command left.
    caps = json.loads((record / "capabilities.json").read_text())
    assert caps["isolation"] == "declared" and caps["budget"] == "wall_clock_only"
    rec = load_record(record)
    assert rec.episode["gates"]["contamination"] == "not_checkable"
    assert rec.episode["gates"]["budget"] == "not_enforced"
    assert rec.usage["model"] == "none"
    # The meter counted nothing here, so the harness's claim of bench_meter is demoted.
    assert rec.usage["steps_source"] == "harness"
    # Scored from the record: the quoted average is the seeded display defect.
    m = result.metrics
    assert m["bugs_found"] == ["avg-bug"] and m["false_reports"] == 0
    assert m["reported_verdict"] == "pass"
    assert m["harness_route"] == "external"
    assert (m["cost_usd"], m["cost_source"]) == (0.0, "model_free")
    assert m["contaminated"] is False
    # What the command was handed.
    env = json.loads((run_dir / "workspace" / "stub_env.json").read_text())
    assert env["brief_matches_stdin"] is True
    assert env["cwd"] == str((run_dir / "workspace").resolve()) or \
        Path(env["cwd"]).resolve() == (run_dir / "workspace").resolve()
    assert env["QGB_DEVICE_SERIAL"] == env["ANDROID_SERIAL"] == SERIAL
    assert env["QGB_APP_PACKAGE"] == APP and env["QGB_TOOLING"] == "raw"
    assert "QGB_MODEL" not in env and env["ANDROID_ADB_SERVER_PORT"]
    assert "stub harness: record written" in (run_dir / "agent" / "transcript.txt").read_text()
    # A rescore reads the saved record again and gets the same verdict.
    again = record_verdict(record, task)
    assert again.metrics["bugs_found"] == m["bugs_found"]


async def test_a_command_that_leaves_nothing_scores_as_no_report(stub):
    _, result, run_dir = await _run(stub, "nothing")
    assert validate_record(run_dir / "record") == []
    assert result.provenance["episode_record"]["valid"] is False
    m = result.metrics
    assert m["reported_verdict"] is None and m["report_source"] in ("", "none")
    assert m["bugs_found"] == [] and m["cost_source"] == "unavailable"


async def test_an_invalid_record_is_kept_aside_and_scored_as_no_report(stub):
    _, result, run_dir = await _run(stub, "invalid")
    record = run_dir / "record"
    assert validate_record(record) == []
    assert (record / "harness" / "report.json").is_file()
    report = json.loads((record / "report.json").read_text())
    assert report["source"] == "none"
    assert any("episode record rejected" in e for e in report["parse_errors"])
    assert result.metrics["bugs_found"] == []


async def test_a_nonzero_exit_with_a_verdict_is_scored(stub):
    _, result, _ = await _run(stub, "exit3")
    assert result.exit_code == 3
    assert result.metrics["bugs_found"] == ["avg-bug"]
    assert result.metrics["env_failure"] is False


async def test_an_external_harness_runs_journey_episodes_only(stub):
    task, opts, _ = stub()
    task.bug_spec["mode"] = "hunt"
    with pytest.raises(RuntimeError, match="journey episodes only"):
        await er.run_episode(task, opts)


def test_rescore_scores_an_external_episode_from_its_record(stub, tmp_path, monkeypatch):
    task, opts, _ = stub()
    result = asyncio.run(er.run_episode(task, opts))
    run_dir = next(opts.runs_dir.rglob("result.json")).parent
    monkeypatch.setattr(rescore, "saved_spec",
                        lambda run_dir, result, tasks, **_kw: (dict(task.bug_spec), None, task))
    status, _b, _a, v = rescore.rescore(run_dir, {}, dry_run=True)
    assert status == "rescored"
    assert v.metrics["bugs_found"] == result.metrics["bugs_found"] == ["avg-bug"]


# ── the CLI ───────────────────────────────────────────────────────────────────


def test_the_cli_boards_model_none_and_refuses_other_modes(monkeypatch):
    cls = external.register(load_manifest(MANIFEST), {})
    monkeypatch.setitem(cli.ADAPTER_REGISTRY, cls.name, cls)
    assert cli._agent_models(cls.name) == ["none"]
    assert levels_for(cls.name) == {"isolation": "declared", "budget": "wall_clock_only"}
    cli._gate_agent_arm(cls.name, "journey", None, None)
    with pytest.raises(click.ClickException, match="--mode journey only"):
        cli._gate_agent_arm(cls.name, "hunt", None, None)
