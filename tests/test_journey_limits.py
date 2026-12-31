"""Journey step and time limits scale with the case (QUA-3951)."""

from __future__ import annotations

import pytest
import yaml

from qualgentbench import corpus, journey
from qualgentbench.episode_runner import _step_budget, _TaskShim, _time_limit_sec
from qualgentbench.task import BenchmarkTask


def _task(spec: dict | None) -> BenchmarkTask:
    return BenchmarkTask(id="t", name="t", instruction="", app_file_id="", app_name="App",
                         platform="android", bundle_id="com.example", bug_spec=spec)


@pytest.mark.parametrize("budget, seconds", [
    (25, 3000), (100, 3000), (150, 3000), (151, 3020), (400, 8000), (500, 10000)])
def test_the_journey_time_limit_scales_with_the_step_budget(budget, seconds):
    task = _task({"mode": journey.MODE, "step_budget": budget})
    assert _time_limit_sec(task, budget) == seconds
    # What the adapters enforce and `limits.time_limit_s` records.
    agent = _TaskShim(task).agent
    assert (agent.timeout_sec, agent.max_tool_calls) == (seconds, budget)


@pytest.mark.parametrize("spec", [None, {"step_budget": 500},
                                  {"mode": "create", "step_budget": 500}])
def test_other_modes_keep_the_fixed_time_limit(spec):
    assert _TaskShim(_task(spec)).agent.timeout_sec == 3000


@pytest.mark.parametrize("ref, budget", [(None, 40), (0, 40), (10, 40), (11, 44), (120, 480)])
def test_the_default_step_budget(ref, budget):
    assert journey.default_step_budget(ref) == budget


def _app_cases(app_id: str) -> list[dict]:
    return yaml.safe_load((journey._CASES_DIR / f"{app_id}.yaml").read_text())["test_cases"]


def test_every_public_case_keeps_its_own_budget_and_gets_a_scaled_time_limit():
    # A case with a budget up to 150 steps keeps 3000 s (every case of corpus 2026.12 does);
    # a longer case gets 20 s per step of its budget.
    seen = 0
    for app_id in corpus.public_apps():
        authored = {c["id"]: c.get("step_budget") for c in _app_cases(app_id)}
        assert all(authored.values()), app_id
        for task in journey.journey_tasks({"app": {"id": app_id, "name": app_id}}):
            assert _step_budget(task) == authored[task.bug_spec["case_id"]]
            budget = authored[task.bug_spec["case_id"]]
            assert _TaskShim(task).agent.timeout_sec == max(3000, 20 * budget)
            seen += 1
    assert seen


def test_a_case_without_a_budget_gets_the_default(monkeypatch):
    app_id = corpus.public_apps()[0]
    doc = journey.load_cases(app_id)
    case = {k: v for k, v in doc["test_cases"][0].items() if k != "step_budget"}
    case["check"] = {**case["check"], "steps": ["launch"] * 60}
    monkeypatch.setattr(journey, "load_cases", lambda _app: {**doc, "test_cases": [case]})
    tasks = journey.journey_tasks({"app": {"id": app_id, "name": app_id}})
    assert tasks and all(t.bug_spec["step_budget"] == 240 for t in tasks)
    assert all(t.bug_spec["ref_steps"] == 60 for t in tasks)
