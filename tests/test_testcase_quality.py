"""Test-case quality by neutral replay (QUA-3852, docs/exploration-track.md section 4).

Device-free and model-free. The replays are run by a fake replayer that writes the
`result.json` a real test-replay episode would (through the real verdict function), so
the slots, the attribution, the metrics and the saved-state round trip run on the real
file formats. The end-to-end test scores both explorers' suites for one app
(fossify-contacts) from their translator fixtures.
"""

from __future__ import annotations

import asyncio
import functools
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_bugs import _call, _obs, _transcript

from qualgentbench import bugs, episode_runner
from qualgentbench import quality_replay as qr
from qualgentbench.adapters import crawler, qa_agent
from qualgentbench.exploration import testcase_quality as tq
from qualgentbench.result import RunResult

APP = "fossify-contacts"
PKG = "org.fossify.contacts.debug"
FIX = Path(__file__).parent / "fixtures"
CONFIG = qr.ReplayConfig(agent="fake-agent", model="fake-model")
T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


@functools.cache
def _suite_doc() -> dict:
    return next(s for s in bugs.load_apps() if s["app"]["id"] == APP)


def _t(tid: str, steps: list, check: str = "the list shows Bob") -> dict:
    return {"id": tid, "title": f"test {tid}", "check": check, "verdict": "passed",
            "steps": [s if isinstance(s, dict) else {"text": s} for s in steps]}


ACT2 = ["Tap Add", "Type Bob", "Tap Save"]


# ── free triage ────────────────────────────────────────────────────────────────

def test_acting_steps_follow_roles_and_skip_launch_open_and_sign_in():
    assert tq.acting_steps(_t("a", [{"text": "Launch", "role": "setup"},
                                    {"text": "Tap Groups", "role": "act"},
                                    {"text": "Verify Family", "role": "verify"}])) == 1
    untagged = _t("b", ["Launch the app", "Open the app", "Sign in as Ann", "Log into it",
                        "Open the Groups tab", "Tap Family"])
    assert tq.acting_steps(untagged) == 2           # opening a TAB is an action


def test_triage_buckets_in_order_with_the_cap():
    tests = [_t("T1", ACT2, check=""),               # no check (even though not trivial)
             _t("T2", ["Launch the app", "Tap Groups"]),          # one acting step
             _t("T3", ACT2),
             _t("T4", [" tap add ", "Type  Bob!", "Tap Save"], check="The list shows Bob."),
             *[_t(f"T{i}", [*ACT2, f"Tap row {i}"]) for i in range(5, 40)]]
    out = tq.triage(tests)
    by = {t.test_id: t for t in out}
    assert by["T1"].bucket == tq.NO_CHECK and by["T2"].bucket == tq.TRIVIAL
    assert by["T3"].bucket == tq.REPLAY
    assert by["T4"].bucket == tq.DUPLICATE and by["T4"].duplicate_of == "T3"
    replayed = [t.test_id for t in out if t.bucket == tq.REPLAY]
    assert len(replayed) == tq.CAP and replayed[0] == "T3" and replayed[-1] == "T28"
    assert [t.test_id for t in out if t.bucket == tq.OVER_CAP] == [f"T{i}" for i in range(29, 40)]


# ── the verdict ────────────────────────────────────────────────────────────────

def test_the_last_result_line_is_the_verdict():
    assert tq.parse_result("thinking RESULT: passed\n...\nRESULT: failed step=3") == ("failed", 3)
    assert tq.parse_result("RESULT: NOT_FOLLOWED step=2") == ("not_followed", 2)
    assert tq.parse_result("RESULT: passed") == ("passed", None)
    assert tq.parse_result("I am done") is None


@pytest.mark.parametrize("kw,why", [({"truncated": True}, "action budget"),
                                    ({"call_capped": True}, "tool-call cap"),
                                    ({"timed_out": True}, "time limit")])
def test_a_replay_that_did_not_end_on_its_own_gives_no_verdict(kw, why):
    out = tq.decide(("passed", None), **kw)
    assert out["verdict"] == tq.NO_VERDICT and why in out["reason"]
    assert tq.decide(None)["verdict"] == tq.NO_VERDICT


def _attempt(verdict, *, invalid="", fired=(), crashes=0, target="s#T1@clean") -> tq.TestAttempt:
    return tq.TestAttempt(unit={"target": target}, replayer=tq.fingerprint(CONFIG),
                          episode="e", verdict=verdict, step=None, reason="", invalid=invalid,
                          fired=None if fired is None else tuple(fired), app_crashes=crashes)


def test_no_verdict_is_retried_once_then_counts_as_not_passed():
    P, N, F = tq.PASSED, tq.NO_VERDICT, tq.FAILED
    seq = [_attempt(v) for v in (P, N, P, N, N, F)]
    got = [a.verdict for a in tq.slots(seq, 3)]
    # P | N retried -> P | N retried -> N (counted, not passed)
    assert got == [P, P, N]
    # An invalid episode (staging failed) fills no slot.
    assert [a.verdict for a in tq.slots([_attempt(P, invalid="env_failure"), _attempt(F)], 3)] == [F]


def test_a_kill_is_attributed_to_the_only_fired_defect_or_the_crashing_death_defect():
    active = ["a", "b", "death"]
    assert tq.attribute(_attempt(tq.FAILED, fired=["a"]), active, "death") == "a"
    assert tq.attribute(_attempt(tq.FAILED, fired=["a", "b"]), active, "death") is None
    assert tq.attribute(_attempt(tq.FAILED, fired=["a", "death"], crashes=1), active, "death") == "death"
    assert tq.attribute(_attempt(tq.FAILED, fired=["a", "death"]), active, "death") is None
    assert tq.attribute(_attempt(tq.FAILED, fired=["other"]), active, "death") is None
    assert tq.attribute(_attempt(tq.FAILED, fired=None), active, "death") is None


# ── the task and the brief ─────────────────────────────────────────────────────

def _unit(configuration="clean", active=(), steps=ACT2, attempt=1) -> tq.TestUnit:
    return tq.TestUnit(suite=f"{APP}/ep-qa", row="qa-agent · none · raw", app_id=APP,
                       test_id="T7", configuration=configuration, active=tuple(active),
                       attempt=attempt,
                       test={"title": "Add Bob", "steps": list(steps), "check": "Bob is listed"})


def test_the_task_is_staged_from_the_configuration_with_the_g4_budget():
    task = tq.build_task(_unit("s2", ["contact-delete-broken", "phone-number-dropped"]),
                         _suite_doc(), CONFIG)
    spec = task.bug_spec
    assert spec["active_bugs"] == ["contact-delete-broken", "phone-number-dropped"]
    assert "mode" not in spec and "case_id" not in spec       # no journey case, no precondition
    assert spec["device_setup"] == _suite_doc().get("device_setup")
    assert spec["step_budget"] == 10 and spec["call_cap"] == 60   # 3 x 3 steps < floor
    long = tq.build_task(_unit(steps=[f"Tap {i}" for i in range(8)]), _suite_doc(), CONFIG)
    assert long.bug_spec["step_budget"] == 24 and long.bug_spec["call_cap"] == 96
    assert task.bundle_id == PKG
    assert task.id.startswith("test-replay-") and "T7" not in task.id and "s2" not in task.id
    assert tq.build_task(_unit(), _suite_doc(), CONFIG).bug_spec["active_bugs"] == []


def test_the_replayer_gets_the_test_and_nothing_about_who_wrote_it_or_the_build():
    task = tq.build_task(_unit("s2", ["phone-number-dropped"]), _suite_doc(), CONFIG)
    text = episode_runner._ablation_instruction(task, "emulator-5554", "mcp")
    assert text == tq.brief(task, "emulator-5554", "mcp")
    assert "Title: Add Bob" in text and "  1. Tap Add\n  2. Type Bob\n  3. Tap Save" in text
    assert "Check: Bob is listed" in text
    for form in ("RESULT: passed", "RESULT: failed step=<n>", "RESULT: not_followed step=<n>"):
        assert form in text
    for hidden in ("qa-agent", "T7", "s2", "phone-number-dropped", "seeded", "clean",
                   "ep-qa", "findings.yaml", "reproduce"):
        assert hidden not in text


# ── the saved episode ──────────────────────────────────────────────────────────

def _ran(unit: tq.TestUnit, said: str | None, *, fired=(), crashes=0, **spec_extra):
    task = tq.build_task(unit, _suite_doc(), CONFIG)
    task.bug_spec.update({"tooling": "mcp", "hook_steps": 4, "fired": list(fired),
                          "app_crash_count": crashes, **spec_extra})
    parts = [_obs("Contacts  Bob"), _call("mobile_tap", {"element": "Save"}, "ok")]
    if said:
        parts.append(_call("mobile_observe_screen", {"device": "d"}, "Bob", assistant_text=said))
    return tq.test_replay_verdict(_transcript(*parts), "fake-model", task)


def test_the_verdict_function_reads_the_result_line_and_the_run_facts():
    v = _ran(_unit(), "All steps done. RESULT: passed")
    block = v.metrics[tq.KEY]
    assert v.passed and block["verdict"] == tq.PASSED
    assert block["replayer"] == tq.fingerprint(CONFIG) and block["unit"]["test_id"] == "T7"
    assert "reports" not in v.metrics                  # never read as a journey episode
    v = _ran(_unit(), "RESULT: passed", truncated=True)
    assert not v.passed and v.metrics[tq.KEY]["verdict"] == tq.NO_VERDICT
    v = _ran(_unit("s2", ["phone-number-dropped"]), "RESULT: failed step=3",
             fired=["phone-number-dropped"], crashes=0)
    assert v.metrics[tq.KEY]["step"] == 3 and v.metrics["fault_fired"] == ["phone-number-dropped"]
    v = _ran(_unit(), "RESULT: passed", staging_failed="device offline")
    assert v.metrics["env_failure"]


# ── a whole score, with a fake replayer ────────────────────────────────────────

def _save(root: Path, unit: tq.TestUnit, verdict, n: int) -> tq.TestAttempt:
    d = root / unit.task_id / f"ep{n:03d}"
    d.mkdir(parents=True, exist_ok=True)
    ended = T0 + timedelta(minutes=2 * n + 1)
    RunResult.build(task_id=unit.task_id, task_version="qgb-v1", task_type=tq.TASK_TYPE,
                    agent="fake-agent", model="fake-model", condition="mcp", trial=1,
                    started_at=ended - timedelta(seconds=90), ended_at=ended, exit_code=0,
                    verifier=verdict, artifact_dir=d, runs_dir=root).write(d / "result.json")
    return tq.attempt_from_result(json.loads((d / "result.json").read_text()),
                                  str(d.relative_to(root)))


class FakeReplayer:
    """Answers each unit from a script: (said, fired, crashes), or None = nothing saved."""

    def __init__(self, root: Path, answer) -> None:
        self.root, self.answer, self.calls = root, answer, []

    async def __call__(self, unit: tq.TestUnit):
        self.calls.append(unit.key)
        ans = self.answer(unit)
        if ans is None:
            return None
        said, fired, crashes = ans
        extra = {"staging_failed": "device offline"} if said == "staging" else {}
        return _save(self.root, unit, _ran(unit, None if said == "staging" else said,
                                           fired=fired, crashes=crashes, **extra),
                     len(self.calls))


def _records(tmp_path: Path) -> list[Path]:
    """Both explorers' clean records for one app, and a seeded Crawler record."""
    out = []
    for name, mod, which in (("qa", qa_agent, "clean"), ("crawler", crawler, "clean"),
                             ("crawler-seeded", crawler, "seeded")):
        rec = tmp_path / "records" / name
        src = FIX / ("qa_agent_run" if mod is qa_agent else "crawler_run") / which
        mod.translate(src, rec, wall_time_s=1700.0)
        active = ["empty-group-count-crash"] if which == "seeded" else []
        crawler.write_bench_files(
            rec, crawler.episode_doc(episode_id=f"ep-{name}", app_id=APP, package=PKG,
                                     active_defects=active,
                                     configuration="s2" if active else None,
                                     corpus_version="0123456789ab", brief_version=1,
                                     time_limit_s=1800, exit_code=0, timed_out=False),
            crawler.device_facts_doc(launched=True, fired=active, app_crash_count=0,
                                     app_crashes=None, ended_in_package=PKG, package=PKG),
            flags_check={"ok": True, "problems": [], "notes": []})
        out.append(rec)
    return out


def _script(unit: tq.TestUnit):
    """QA Agent T1 (add a phone number): 3 of 3 on clean; on s2 it fails and only
    phone-number-dropped fired (attributed); on s1 it passes. Crawler T1: passed,
    no verdict (retried), passed, passed = usable; it fails on both seeded
    configurations with two canaries fired (unattributed kills)."""
    qa = unit.suite.endswith("ep-qa")
    if unit.configuration == tq.CLEAN:
        if not qa and unit.attempt == 2:
            return ("I ran out of ideas", [], 0)
        return ("RESULT: passed", [], 0)
    if qa:
        return (("RESULT: failed step=6", ["phone-number-dropped"], 0)
                if unit.configuration == "s2" else ("RESULT: passed", [], 0))
    return ("RESULT: failed step=2", list(unit.active[:2]), 0)


def test_both_explorers_suites_for_one_app_are_scored_end_to_end(tmp_path):
    replay_dir = tmp_path / "replays"
    _records(tmp_path)
    suites = tq.find_suites([tmp_path / "records"], skip=[replay_dir])
    assert {(s.harness, s.build) for s in suites} == {
        ("qa-agent", "clean"), ("crawler", "clean"), ("crawler", "seeded")}
    state = tq.TestQualityState(CONFIG, suites, [])
    doc = tq.plan_document(state)
    # QA Agent: T1 replayed. Crawler: T1 replayed, T2 ("Tap Groups") trivial.
    assert doc["buckets"] == {"replay": 2, "trivial": 1}
    assert doc["worst_case_episodes"] == {"clean": 6, "seeded": 4, "total": 10}
    assert len(doc["seeded_suites_not_scored"]) == 1

    fake = FakeReplayer(replay_dir, _script)
    started = asyncio.run(tq.run(state, fake))
    # 3 clean each (+1 retry for the Crawler), then 2 seeded configurations each.
    assert started == 3 + 4 + 2 + 2 == len(fake.calls)
    first_seeded = next(i for i, k in enumerate(fake.calls) if "@clean#" not in k)
    assert all("@clean#" in k for k in fake.calls[:first_seeded])
    assert state.next_units() == [] and state.worst_case()["total"] == 0

    out = tq.write_score(state, replay_dir)
    rows = out["rows"]
    qa = next(m for r, m in rows.items() if r.startswith("qa-agent"))
    cr = next(m for r, m in rows.items() if r.startswith("crawler"))
    assert qa["complete"] and cr["complete"]
    assert qa["usable_as_written"]["k"] == 1 and qa["usable_as_written"]["n"] == 1
    assert cr["usable_as_written"]["k"] == 1 and cr["usable_as_written"]["n"] == 2
    assert cr["counts"][tq.TRIVIAL] == 1
    # The Crawler's counted replays were passed, no_verdict (retry -> passed), passed:
    # no false failure.
    assert cr["false_failures"]["k"] == 0 and cr["false_failures"]["n"] == 3
    # 7 active defects over s1 (4) and s2 (3).
    assert qa["regression_value"]["k"] == 1 and qa["regression_value"]["n"] == 7
    assert qa["configurations_killed"]["k"] == 1 and qa["unattributed_kills"] == 0
    assert cr["regression_value"]["k"] == 0 and cr["configurations_killed"]["k"] == 2
    assert cr["unattributed_kills"] == 2
    suite = next(s for s in out["suites"] if s["row"].startswith("qa-agent"))
    assert suite["regression"]["attributed"] == ["phone-number-dropped"]
    assert json.loads((replay_dir / tq.SCORE_FILE).read_text())["rows"] == rows
    assert "usable as written" in tq.score_text(out)

    # The saved episodes are the state: a fresh state folds to the same score.
    again = tq.TestQualityState(CONFIG, suites, tq.collect(replay_dir))
    assert tq.score(again)["rows"] == rows and again.next_units() == []


def test_needs_repair_does_not_work_and_flakiness():
    suite = tq.Suite(record="/r", harness="h", model="none", condition="raw", app_id=APP,
                     episode_id="e1", build="clean", configuration=None,
                     tests=(_t("T1", ACT2), _t("T2", [*ACT2, "Tap x"]), _t("T3", ACT2, check="")))
    P, F = tq.PASSED, tq.FAILED
    seq = {"T1": [P, F, P], "T2": [F, F, F]}
    attempts = [_attempt(v, target=f"{APP}/e1#{tid}@clean") for tid, vs in seq.items() for v in vs]
    state = tq.TestQualityState(CONFIG, [suite], attempts, configurations={APP: {}})
    m = tq.score(state)["rows"]["h · none · raw"]
    assert m["counts"][tq.NEEDS_REPAIR] == 1 and m["counts"][tq.DOES_NOT_WORK] == 1
    assert m["does_not_work"]["k"] == 2 and m["does_not_work"]["n"] == 3   # 0/3 + no check
    assert m["usable_as_written"]["k"] == 0
    # Only T1 has a clean pass: 1 of its 3 replays did not pass.
    assert (m["false_failures"]["k"], m["false_failures"]["n"]) == (1, 3)
    # No usable test: the suite's regression value is 0 of its configurations' defects
    # (none configured here, so undefined).
    assert m["regression_value"] is None and m["complete"]


def test_episodes_of_another_replayer_are_not_counted_and_give_up_is_unavailable():
    suite = tq.Suite(record="/r", harness="h", model="none", condition="raw", app_id=APP,
                     episode_id="e1", build="clean", configuration=None, tests=(_t("T1", ACT2),))
    other = tq.TestAttempt(unit={"target": f"{APP}/e1#T1@clean"}, replayer={"agent": "x"},
                           episode="e", verdict=tq.PASSED, step=None, reason="", invalid="")
    broken = [_attempt(None, invalid="env_failure", target=f"{APP}/e1#T1@clean")] * 2
    state = tq.TestQualityState(CONFIG, [suite], [other, *broken], configurations={APP: {}})
    assert state.other_replayer == 1
    assert state.clean_result(suite, state.triage[suite.key][0])["status"] == tq.UNAVAILABLE
    assert state.next_units() == []
    assert not tq.score(state)["rows"]["h · none · raw"]["complete"]


def test_max_tests_and_clean_only_bound_a_small_check(tmp_path):
    suite = tq.Suite(record="/r", harness="h", model="none", condition="raw", app_id=APP,
                     episode_id="e1", build="clean", configuration=None,
                     tests=tuple(_t(f"T{i}", [*ACT2, f"Tap {i}"]) for i in range(5)))
    state = tq.TestQualityState(CONFIG, [suite], [], max_tests=2)
    assert {u.test_id for u in state.next_units(seeded=False)} == {"T0", "T1"}
    assert state.worst_case(seeded=False) == {"clean": 6, "seeded": 0, "total": 6}
    doc = tq.plan_document(state, seeded=False)
    assert doc["estimate"]["usd"] == pytest.approx(6 * tq.ASSUMED_USD_PER_REPLAY)


def test_the_cli_plans_and_scores_without_a_device(tmp_path, capsys):
    _records(tmp_path)
    replay_dir = tmp_path / "replays"
    assert tq.main(["plan", str(tmp_path / "records"), "--replay-dir", str(replay_dir),
                    "--harness", "crawler", "--clean-only"]) == 0
    text = capsys.readouterr().out
    assert "episodes still to run, at most: 3 (clean 3, seeded 0)" in text
    assert tq.main(["score", str(tmp_path / "records"), "--replay-dir", str(replay_dir),
                    "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert all(not m["complete"] for m in doc["rows"].values())
    assert (replay_dir / tq.SCORE_FILE).exists()
    # A folder with no episode.json needs --app.
    bare = tmp_path / "bare"
    qa_agent.translate(FIX / "qa_agent_run" / "clean", bare, wall_time_s=1.0)
    assert tq.main(["plan", str(bare), "--replay-dir", str(replay_dir)]) == 2
    assert tq.main(["plan", str(bare), "--replay-dir", str(replay_dir), "--app", APP]) == 0


def test_a_record_the_bug_scorer_voids_is_not_replayed(tmp_path):
    """Same reader as bug_quality: a lost flags file voids the episode for both scorers."""
    from qualgentbench.exploration import bug_quality
    rec = _records(tmp_path)[0]
    (rec / bug_quality.FLAGS_CHECK_FILE).write_text(json.dumps({"ok": False}))
    suites = tq.find_suites([tmp_path / "records"], skip=[tmp_path / "replays"])
    void = next(s for s in suites if s.record == str(rec.resolve()))
    assert (void.status, void.reason) == ("void", "voided_by_harness")
    assert bug_quality.load_episode(rec).status == "void"
    state = tq.TestQualityState(CONFIG, suites, [])
    assert void not in state.clean_suites and all(u.suite != void.key for u in state.next_units())
    doc = tq.score(state)
    assert doc["rows"][void.row]["dropped_episodes"] == {"voided_by_harness": 1}
    assert "episodes not scored: voided_by_harness 1" in tq.score_text(doc)


def test_run_reads_dotenv_and_refuses_a_missing_provider_key_before_any_device(
        tmp_path, monkeypatch, capsys):
    """`run` is not the click group that loads `.env`: it loads it itself, and the
    pin's Bedrock key and region are refused by name before a device is touched."""
    import click

    from qualgentbench import cli
    bare = tmp_path / "bare"
    qa_agent.translate(FIX / "qa_agent_run" / "clean", bare, wall_time_s=1.0)
    replay_dir = tmp_path / "replays"
    argv = ["run", str(bare), "--app", APP, "--replay-dir", str(replay_dir),
            "--clean-only", "--device", "emulator-0", "--mcp-server",
            "http://127.0.0.1:1", "--yes"]
    for var in ("AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION"):
        monkeypatch.setenv(var, "x")     # recorded, so the .env load below is undone
        monkeypatch.delenv(var)
    monkeypatch.setattr(cli, "_gate_runs_dir", lambda *a, **k: None)
    monkeypatch.chdir(tmp_path)

    def _no_device(*a, **k):
        raise AssertionError("a device was reached")
    monkeypatch.setattr(cli, "_run_async", _no_device)
    assert tq.main(argv) == 1
    assert "AWS_BEARER_TOKEN_BEDROCK" in capsys.readouterr().err

    # With the key in the cwd's .env the provider gate passes; stop at the next gate.
    (tmp_path / ".env").write_text("AWS_BEARER_TOKEN_BEDROCK=test-key\nAWS_REGION=us-east-2\n")

    def _stop() -> None:
        raise click.ClickException("stopped after the provider gate")
    monkeypatch.setattr(cli, "_gate_clock_tolerance", _stop)
    assert tq.main(argv) == 1
    err = capsys.readouterr().err
    assert "stopped after the provider gate" in err and "AWS_BEARER" not in err


# ── setup steps (QUA-3881, test replay version 2) ──────────────────────────────

SETUP_TEST = _t("T1", [{"text": "Alice Example is a contact", "role": "setup"},
                       {"text": 'Tap "Alice Example"', "role": "act"},
                       {"text": 'Tap "Edit"', "role": "act"},
                       {"text": 'Type "555 0199"', "role": "act"},
                       {"text": 'Tap "Save"', "role": "act"},
                       {"text": "555 0199 is under Phone", "role": "verify"}],
                check='the contact shows "555 0199"')


def test_setup_lines_are_given_apart_and_only_the_other_steps_are_numbered():
    w = tq.written_test(SETUP_TEST)
    assert w["setup"] == ["Alice Example is a contact"]
    assert w["steps"][0] == 'Tap "Alice Example"' and len(w["steps"]) == 5
    assert "setup" not in tq.written_test(_t("T2", ACT2))        # no setup line, no key
    assert tq.needs_setup(SETUP_TEST) and not tq.needs_setup(_t("T2", ACT2))
    # An untagged "Launch the app" is a step, not a setup line.
    assert not tq.needs_setup(_t("T3", ["Launch the app", *ACT2]))
    assert tq.TEST_REPLAY_VERSION == 3


def test_the_brief_asks_for_setup_first_and_spells_setup_failed_only_when_needed():
    unit = _unit()
    unit = tq.TestUnit(**{**unit.__dict__, "test": tq.written_test(SETUP_TEST)})
    task = tq.build_task(unit, _suite_doc(), CONFIG)
    text = tq.brief(task, "emulator-5554", "mcp")
    assert "Setup (make each line true before step 1):\n  S1. Alice Example is a contact" in text
    assert '  1. Tap "Alice Example"\n' in text and "  5. 555 0199 is under Phone" in text
    assert "make each Setup line true" in text and "RESULT: setup_failed step=<n>" in text
    for hidden in ("clean", "seeded", "T7", "qa-agent", "explorer"):
        assert hidden not in text
    # Budget: 5 steps + 3 per setup line = 8 -> 24 actions, call cap 96.
    assert task.bug_spec["step_budget"] == 24 and task.bug_spec["call_cap"] == 96
    plain = tq.brief(tq.build_task(_unit(), _suite_doc(), CONFIG), "emulator-5554", "mcp")
    assert "Setup" not in plain and "setup_failed" not in plain


def test_setup_failed_is_read_and_never_a_pass():
    assert tq.parse_result("RESULT: setup_failed step=1") == ("setup_failed", 1)
    assert tq.parse_result("RESULT: setup_failed step=S2") == ("setup_failed", 2)
    out = tq.decide(("setup_failed", 1))
    assert out["verdict"] == tq.SETUP_FAILED and "setup line S1" in out["reason"]
    v = _ran(_unit(), "Could not add the contact. RESULT: setup_failed step=1")
    assert not v.passed and v.metrics[tq.KEY]["verdict"] == tq.SETUP_FAILED


def test_fake_replayer_setup_established_setup_failed_and_no_setup(tmp_path):
    """T1: setup established then steps followed (3/3, usable). T2: setup cannot be
    established (0/3, does not work). T3: no setup line (3/3). On the seeded
    configuration T1's setup fails (neither a pass nor a kill) and T3 is killed."""
    t2 = _t("T2", [{"text": "Bob has a photo", "role": "setup"}, *ACT2], check="photo shown")
    suite = tq.Suite(record="/r", harness="h", model="none", condition="raw", app_id=APP,
                     episode_id="e1", build="clean", configuration=None,
                     tests=(SETUP_TEST, t2, _t("T3", [*ACT2, "Tap Bob"])))
    confs = {APP: {"s1": {"defects": ["phone-number-dropped"], "death": None}}}
    state = tq.TestQualityState(CONFIG, [suite], [], configurations=confs)

    def answer(unit: tq.TestUnit):
        if unit.configuration == tq.CLEAN:
            assert ("setup" in unit.test) == (unit.test_id in ("T1", "T2"))
            return ("RESULT: setup_failed step=1" if unit.test_id == "T2"
                    else "RESULT: passed", [], 0)
        if unit.test_id == "T1":
            return ("RESULT: setup_failed step=1", [], 0)
        return ("RESULT: failed step=4", ["phone-number-dropped"], 0)

    fake = FakeReplayer(tmp_path / "replays", answer)
    assert asyncio.run(tq.run(state, fake)) == 9 + 2
    doc = tq.score(state)
    m = doc["rows"]["h · none · raw"]
    assert m["counts"][tq.USABLE] == 2 and m["counts"][tq.DOES_NOT_WORK] == 1
    assert (m["needs_setup"]["k"], m["needs_setup"]["n"]) == (2, 3)
    assert m["setup_failed_tests"] == 1 and m["seeded_setup_failed"] == 1
    assert m["complete"]
    tests = {t["test_id"]: t for t in doc["suites"][0]["tests"]}
    assert tests["T2"]["clean_setup_failed"] == 3 and tests["T1"]["clean_setup_failed"] == 0
    assert tests["T1"]["seeded"]["s1"]["status"] == tq.SEEDED_SETUP_FAILED
    assert tests["T3"]["seeded"]["s1"]["status"] == "killed"
    reg = doc["suites"][0]["regression"]
    assert reg["attributed"] == ["phone-number-dropped"] and reg["configurations_killed"] == ["s1"]
    assert "needs setup        2/3" in tq.score_text(doc)


# ── wording differences (QUA-3889, version 3) ──────────────────────────────────

WORDED = ("The number shows with a hyphen.\nRESULT: passed wording_differs step=6\n"
          'WORDING: expected "555 0199" seen "555-0199"\n'
          'WORDING: expected "Phone" seen "Mobile"')


def test_the_brief_defines_a_wording_difference_and_spells_the_form():
    text = tq.brief(tq.build_task(_unit(), _suite_doc(), CONFIG), "emulator-5554", "mcp")
    assert "RESULT: passed wording_differs step=<n>" in text
    assert 'WORDING: expected "<the text the test names>" seen "<the text the screen shows>"' in text
    assert "SAME value shown with different formatting, a different label" in text
    assert "A different value is NOT a wording difference, it is a failure" in text
    assert "0199" not in text and "Phone" not in text       # no hint at a real test


def test_wording_differs_is_read_only_on_a_pass():
    assert tq.parse_result("RESULT: passed wording_differs step=6") == ("passed", 6)
    assert tq.wording_differs("RESULT: passed wording_differs step=6")
    assert not tq.wording_differs("RESULT: passed")
    assert not tq.wording_differs("RESULT: passed wording_differs step=6\nRESULT: passed")
    assert tq.parse_result("RESULT: failed wording_differs step=2") == ("failed", 2)
    assert not tq.wording_differs("RESULT: failed wording_differs step=2")
    assert tq.wording_lines(WORDED) == [{"expected": "555 0199", "seen": "555-0199"},
                                        {"expected": "Phone", "seen": "Mobile"}]
    out = tq.decide(("failed", 2), differs=True, wording=[{"expected": "a", "seen": "b"}])
    assert out[tq.WORDING_DIFFERS] is False and out["wording"] == []


def test_the_verdict_function_keeps_a_worded_pass_a_pass_with_the_quotes():
    # The text arrives JSON-escaped in the stream-json transcript; the quotes are read
    # from the agent's own text.
    v = _ran(_unit(), WORDED)
    block = v.metrics[tq.KEY]
    assert v.passed and block["verdict"] == tq.PASSED and block["step"] == 6
    assert block[tq.WORDING_DIFFERS] is True and "worded differently" in block["reason"]
    assert block["wording"] == [{"expected": "555 0199", "seen": "555-0199"},
                                {"expected": "Phone", "seen": "Mobile"}]
    exact = _ran(_unit(), "All steps done. RESULT: passed").metrics[tq.KEY]
    assert exact[tq.WORDING_DIFFERS] is False and exact["wording"] == []
    # A worded pass that did not end on its own is still no verdict.
    v = _ran(_unit(), WORDED, truncated=True)
    assert not v.passed and v.metrics[tq.KEY][tq.WORDING_DIFFERS] is False


def test_fake_replayer_exact_pass_worded_pass_and_fail_are_counted_apart(tmp_path):
    """T1: exact pass 3 of 3. T2: passes 3 of 3, one with a wording difference (usable,
    not usable strict). T3: fails 3 of 3. On the seeded configuration T2 passes worded
    (a pass, not a kill) and T1 is killed."""
    suite = tq.Suite(record="/r", harness="h", model="none", condition="raw", app_id=APP,
                     episode_id="e1", build="clean", configuration=None,
                     tests=(_t("T1", ACT2), _t("T2", [*ACT2, "Tap Bob"]),
                            _t("T3", [*ACT2, "Tap x"])))
    confs = {APP: {"s1": {"defects": ["phone-number-dropped"], "death": None}}}
    state = tq.TestQualityState(CONFIG, [suite], [], configurations=confs)

    def answer(unit: tq.TestUnit):
        if unit.configuration == tq.CLEAN:
            if unit.test_id == "T3":
                return ("RESULT: failed step=4", [], 0)
            if unit.test_id == "T2" and unit.attempt == 2:
                return (WORDED, [], 0)
            return ("RESULT: passed", [], 0)
        if unit.test_id == "T2":
            return (WORDED, [], 0)
        return ("RESULT: failed step=4", ["phone-number-dropped"], 0)

    replay_dir = tmp_path / "replays"
    assert asyncio.run(tq.run(state, FakeReplayer(replay_dir, answer))) == 9 + 2
    doc = tq.write_score(state, replay_dir)
    m = doc["rows"]["h · none · raw"]
    assert doc["test_replay_version"] == 3 and m["complete"]
    assert m["counts"][tq.USABLE] == 2 and m["counts"][tq.DOES_NOT_WORK] == 1
    assert m["wording_differs_tests"] == 1 and m["seeded_wording_differs"] == 1
    assert (m["clean_pass_rate"]["k"], m["clean_pass_rate"]["n"]) == (6, 9)
    assert (m["strict_clean_pass_rate"]["k"], m["strict_clean_pass_rate"]["n"]) == (5, 9)
    assert (m["usable_as_written"]["k"], m["usable_as_written_strict"]["k"]) == (2, 1)
    # A worded pass is a pass in the flakiness count too: no false failure for T2.
    assert (m["false_failures"]["k"], m["false_failures"]["n"]) == (0, 6)
    tests = {t["test_id"]: t for t in doc["suites"][0]["tests"]}
    assert tests["T2"]["clean_passes"] == 3 and tests["T2"]["clean_exact_passes"] == 2
    assert tests["T2"]["clean_wording_differs"] == 1 and tests["T1"]["clean_wording_differs"] == 0
    worded = [r for r in tests["T2"]["clean_replays"] if r[tq.WORDING_DIFFERS]]
    assert worded[0]["wording"][0] == {"expected": "555 0199", "seen": "555-0199"}
    assert tests["T2"]["seeded"]["s1"] == {**tests["T2"]["seeded"]["s1"], "status": "passed",
                                           tq.WORDING_DIFFERS: True}
    assert tests["T1"]["seeded"]["s1"]["status"] == "killed"
    assert doc["suites"][0]["regression"]["attributed"] == ["phone-number-dropped"]
    text = tq.score_text(doc)
    assert "wording differs    1 test(s), 1 seeded pass(es)" in text
    assert "clean pass rate 6/9" in text and "strict 5/9" in text
    assert "usable as written, strict 1/3" in text
    saved = json.loads((replay_dir / tq.SCORE_FILE).read_text())["rows"]["h · none · raw"]
    assert saved["wording_differs_tests"] == 1 and saved["strict_clean_pass_rate"]["k"] == 5
    # The saved episodes fold back to the same score.
    again = tq.TestQualityState(CONFIG, [suite], tq.collect(replay_dir), configurations=confs)
    assert tq.score(again)["rows"] == doc["rows"]


def test_version_2_episodes_are_not_counted_under_version_3():
    suite = tq.Suite(record="/r", harness="h", model="none", condition="raw", app_id=APP,
                     episode_id="e1", build="clean", configuration=None, tests=(_t("T1", ACT2),))
    v2 = {**tq.fingerprint(CONFIG), "test_replay_version": 2}
    old = [tq.TestAttempt(unit={"target": f"{APP}/e1#T1@clean"}, replayer=v2, episode=f"e{i}",
                          verdict=tq.PASSED, step=None, reason="", invalid="") for i in range(3)]
    state = tq.TestQualityState(CONFIG, [suite], old, configurations={APP: {}})
    assert state.other_replayer == 3
    assert state.clean_result(suite, state.triage[suite.key][0])["status"] == tq.PENDING
