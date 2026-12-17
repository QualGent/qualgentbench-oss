"""The launcher's auto-resume loop: what `scripts/launch.py` does with exit 75.

Nothing here boots an emulator, pulls an image or spends a rate limit. The stub for
`docker run` leaves behind exactly what the real container leaves behind — the file
named by `--run-id-file`, and `_runs/<run_id>/stop.json` when the credit guard stopped
it — so the launcher is driven by the same files in the same places a real sweep would
put them, and only the host effects (boot, kill, sleep) are recorded instead of done.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

# scripts/ is not a package and launch.py is deliberately stdlib-only (it runs on a
# host with no harness installed), so it is loaded by path rather than imported.
_LAUNCH_PY = Path(__file__).resolve().parents[1] / "scripts" / "launch.py"
_spec = importlib.util.spec_from_file_location("qgb_launch", _LAUNCH_PY)
launch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launch)

RUN_ID = "20260909-120000-a1b2"


def _flag(cmd: list[str], name: str) -> str | None:
    """The value following `name` in an argv list, or None if it is not there."""
    return cmd[cmd.index(name) + 1] if name in cmd else None


def _five_hour(resume_after: float | None, *, waiting: bool = True) -> dict:
    """stop.json as `CreditGuard.write_stop` writes it for a five-hour block."""
    return {"schema_version": 1, "reason": "five_hour_limit",
            "stopped_at": "2026-09-09T12:00:00+00:00",
            "wait_for_five_hour_reset": waiting,
            "resume_after": resume_after, "rate_limit_type": "five_hour",
            "done": 4, "remaining": 6,
            "resume": f"qualgent-bench run --resume {RUN_ID}"}


def _seven_day(window: str = "seven_day", *, used: float = 0.86) -> dict:
    """...and for a weekly budget stop, which is a hand-off, not a wait.

    `window` is which weekly window tripped: the generic one, or a model-scoped cap
    (`seven_day_opus`, …) that can be spent while the generic one still reads low.
    """
    return {"schema_version": 1, "reason": "seven_day_threshold",
            "stopped_at": "2026-09-09T12:00:00+00:00",
            # Present on every stop file; the launcher must not read it as consent to
            # wait out a window that does not reopen for days.
            "wait_for_five_hour_reset": True,
            "window": window,
            "utilization": used, "utilization_pct": used * 100, "threshold_pct": 85,
            "resets_at": 1_800_000_000, "rejected": False,
            "done": 4, "remaining": 6,
            "resume": f"qualgent-bench run --resume {RUN_ID}"}


class FakeDocker:
    """`docker run … qualgent-bench run …`, scripted.

    `script` is one (exit code, stop.json body or None) per segment. The run id comes
    off `--resume` when the launcher passed one, so a segment that resumes the wrong
    id would be visible in the files it writes, not just in the argv.
    """

    def __init__(self, runs_dir: Path, script: list[tuple[int, dict | None]],
                 started: bool = True) -> None:
        self.runs_dir, self.script, self.calls = runs_dir, list(script), []
        # Whether each segment gets past `run`'s start (the run-id file's second line).
        self.started = started

    def __call__(self, cmd: list[str]) -> int:
        self.calls.append(list(cmd))
        rc, stop = self.script.pop(0) if self.script else (0, None)
        run_id = _flag(cmd, "--resume") or RUN_ID
        marker = ""
        if self.started:
            plan = self.runs_dir / "_runs" / run_id / "plan.json"
            segment = json.loads(plan.read_text()).get("segment", 0) if plan.is_file() else 0
            marker = f"started {segment}\n"
        (self.runs_dir / launch.RUN_ID_FILE).write_text(run_id + "\n" + marker)
        if stop is not None:
            meta = self.runs_dir / "_runs" / run_id
            meta.mkdir(parents=True, exist_ok=True)
            (meta / "stop.json").write_text(json.dumps({"run_id": run_id, **stop}))
        return rc


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Every host-side effect `main()` has, replaced by a recorder.

    Preflight, the image and the config are answered rather than performed; boots,
    kills and waits are recorded so the tests can assert the ORDER of the teardown /
    wait / reboot cycle, which is the whole point of the loop.
    """
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    config = tmp_path / "bench.config.yaml"
    config.write_text("image: qualgentbench:test\n")

    state = SimpleNamespace(runs_dir=runs_dir, config=config,
                            boots=[], killed=[], waits=[], docker=None, handbacks=[])

    monkeypatch.setattr(launch, "docker_ready", lambda: None)
    monkeypatch.setattr(launch, "image_ready", lambda image, pull: "sha256:test")
    monkeypatch.setattr(launch, "container_preflight", lambda *a, **kw: {
        "config": {"devices": {"avds": ["avd-a"], "max_lanes": 1}}, "checks": []})
    monkeypatch.setattr(launch, "host_checks", lambda cfg, path: ([], {
        "tools": {"adb": "/usr/bin/adb", "emulator": "/usr/bin/emulator"},
        "runs_dir": runs_dir, "env_file": None}))

    def boot(emulator, adb, avds):
        state.boots.append(list(avds))
        return [(avd, f"emulator-{5554 + 2 * i}", object()) for i, avd in enumerate(avds)]

    monkeypatch.setattr(launch, "boot_avds", boot)
    monkeypatch.setattr(launch, "wait_for_boot", lambda adb, booted: None)
    monkeypatch.setattr(launch, "kill_emulators",
                        lambda adb, booted: state.killed.append([s for _, s, _ in booted]))
    monkeypatch.setattr(launch, "start_adb_keepalive", lambda adb: (lambda: None))
    monkeypatch.setattr(launch, "countdown", lambda seconds: state.waits.append(seconds))
    # Linux's chown container: recorded, never a real `docker run` (CI hosts are Linux).
    monkeypatch.setattr(launch, "hand_view_to_host",
                        lambda image, runs, run_id: state.handbacks.append(run_id))
    return state


def _launch(state, monkeypatch, script, *argv, yes: bool = True, started: bool = True) -> int:
    state.docker = FakeDocker(state.runs_dir, script, started=started)
    monkeypatch.setattr(launch.subprocess, "call", state.docker)
    monkeypatch.setattr(sys, "argv",
                        ["launch.py", str(state.config), *(["--yes"] if yes else []), *argv])
    return launch.main()


def _import_a_run(runs_dir: Path, run_id: str = RUN_ID) -> Path:
    """What `checkpoint import` leaves behind that the launcher looks for.

    Only `plan.json` matters here: it is the file whose presence says "this run id is
    real in this tree", and the launcher reads nothing out of it — the scope is the
    harness's to replay.
    """
    meta = runs_dir / "_runs" / run_id
    meta.mkdir(parents=True, exist_ok=True)
    plan = meta / "plan.json"
    plan.write_text(json.dumps({"run_id": run_id, "segment": 0,
                                "units": [{"app": "birday", "kind": "bug", "trial": 1}]}))
    return plan


# ── the loop ──────────────────────────────────────────────────────────────────


def test_a_five_hour_stop_waits_reboots_and_resumes_the_same_run(host, monkeypatch):
    """The headline: stop, sleep out the block, boot the AVDs again, carry on under
    the same run id."""
    rc = _launch(host, monkeypatch,
                 [(75, _five_hour(time.time() + 3600)), (0, None)])

    assert rc == 0
    assert len(host.docker.calls) == 2
    first, second = host.docker.calls
    # The first segment starts a run; the second continues it.
    assert "--resume" not in first
    assert _flag(second, "--resume") == RUN_ID
    # The id was known on the very first iteration because the container published it
    # inside the runs mount, where the host can read it back.
    assert _flag(first, "--run-id-file") == "/work/runs/.launch-run-id"
    assert launch.read_run_id(host.runs_dir / launch.RUN_ID_FILE) == RUN_ID
    # Waited about the hour that was left, plus the margin, and no longer.
    assert 3600 <= host.waits[0] <= 3600 + launch.RESET_MARGIN_SEC + 5
    # The emulators went down for the wait and came back for the resume — which is
    # the reason this wait belongs to the launcher rather than to the harness.
    assert host.boots == [["avd-a"], ["avd-a"]]
    assert host.killed == [["emulator-5554"], ["emulator-5554"]]


def test_a_seven_day_stop_prints_the_export_command_and_does_not_rerun(
        host, monkeypatch, capsys):
    """A seven-day window is days from reopening: waiting is wrong, handing the
    checkpoint to another account is right."""
    rc = _launch(host, monkeypatch, [(75, _seven_day()), (0, None)])
    out = capsys.readouterr().out

    assert rc == 75
    assert len(host.docker.calls) == 1
    assert host.waits == []
    assert f"qualgent-bench checkpoint export {RUN_ID}" in out


def test_ctrl_c_during_the_wait_tears_down_and_stops(host, monkeypatch, capsys):
    """Interrupting a five-hour wait must not leave emulators behind or kill them
    twice: they are already down by the time the sleep starts."""
    def interrupt(seconds):
        host.waits.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(launch, "countdown", interrupt)
    rc = _launch(host, monkeypatch, [(75, _five_hour(time.time() + 600)), (0, None)])

    assert rc == 130
    assert len(host.docker.calls) == 1          # never resumed
    assert len(host.waits) == 1                 # died in the wait, not before it
    assert host.killed == [["emulator-5554"]]   # torn down once, for the wait
    assert "interrupted" in capsys.readouterr().out


def test_no_auto_resume_runs_once_and_returns_the_stop_code(host, monkeypatch):
    """The off switch: the pre-loop behaviour, exit code and all."""
    rc = _launch(host, monkeypatch,
                 [(75, _five_hour(time.time() + 600)), (0, None)], "--no-auto-resume")

    assert (rc, len(host.docker.calls), host.waits) == (75, 1, [])


def test_five_hour_stop_with_waiting_turned_off_hands_back_instead(
        host, monkeypatch, capsys):
    """`checkpoint.wait_for_five_hour_reset: false` is the config's answer and the
    launcher's to obey — the harness stops either way."""
    rc = _launch(host, monkeypatch,
                 [(75, _five_hour(time.time() + 600, waiting=False)), (0, None)])
    out = capsys.readouterr().out

    assert (rc, len(host.docker.calls), host.waits) == (75, 1, [])
    assert f"qualgent-bench run --resume {RUN_ID}" in out
    # It is a wait, not a hand-off: nothing to export.
    assert "checkpoint export" not in out


def test_exit_75_without_a_stop_file_stops_instead_of_resuming_blind(
        host, monkeypatch, capsys):
    rc = _launch(host, monkeypatch, [(75, None), (0, None)])

    assert rc == 75
    assert len(host.docker.calls) == 1
    assert "no stop.json" in capsys.readouterr().out


def test_a_stale_stop_file_cannot_spin_the_loop(host, monkeypatch, capsys):
    """The hazard the guard's own freshness check exists for, one level up.

    Segment 2 exits 75 without managing to write a stop file. Segment 1's is still on
    disk, and its `resume_after` is by then in the past — reading it would mean a
    zero-length wait and an instant re-run, forever. The launcher clears the previous
    segment's file before starting the next one, so "no stop.json" stays honest.
    """
    rc = _launch(host, monkeypatch,
                 [(75, _five_hour(time.time() + 600)), (75, None), (0, None)])

    assert rc == 75
    assert len(host.docker.calls) == 2      # stopped; did not go round again
    assert len(host.waits) == 1
    assert "no stop.json" in capsys.readouterr().out


def test_a_stop_file_naming_another_run_is_refused(host, monkeypatch, capsys):
    """Defence in depth on the same hazard: state that does not name this run is not
    this run's state, whatever directory it was found in."""
    def scribble(cmd):
        host.docker.calls.append(list(cmd))
        (host.runs_dir / launch.RUN_ID_FILE).write_text(RUN_ID + "\n")
        meta = host.runs_dir / "_runs" / RUN_ID
        meta.mkdir(parents=True, exist_ok=True)
        (meta / "stop.json").write_text(
            json.dumps({**_five_hour(time.time() + 600), "run_id": "some-other-run"}))
        return 75

    host.docker = FakeDocker(host.runs_dir, [])
    monkeypatch.setattr(launch.subprocess, "call", scribble)
    monkeypatch.setattr(sys, "argv", ["launch.py", str(host.config), "--yes"])
    rc = launch.main()

    assert rc == 75
    assert len(host.docker.calls) == 1
    assert "mismatched state" in capsys.readouterr().out


def test_the_loop_gives_up_after_ten_segments(host, monkeypatch, capsys):
    """An account that is still blocked after ten sittings is a person's problem, not
    a loop's. Nothing is lost — the run id resumes by hand."""
    rc = _launch(host, monkeypatch,
                 [(75, _five_hour(time.time() + 600))] * (launch.MAX_SEGMENTS + 2))

    assert rc == 75
    assert len(host.docker.calls) == launch.MAX_SEGMENTS
    # The last segment is not followed by a wait nobody will use.
    assert len(host.waits) == launch.MAX_SEGMENTS - 1
    # Picked up "by hand" through the launcher: it is what owns the emulators, so it
    # is the command that finishes the run without wiring them up again.
    assert (f"scripts/launch.py {host.config} --resume {RUN_ID}"
            in capsys.readouterr().out)


def test_a_model_scoped_weekly_stop_hands_off_and_names_the_window(
        host, monkeypatch, capsys):
    """A cap on one model is a week from reopening exactly like the generic window,
    so it is a hand-off — and the banner has to say WHICH window, or a reader watching
    the generic one sit at 6% reads a 95% hand-off as a bug."""
    rc = _launch(host, monkeypatch,
                 [(75, _seven_day("seven_day_opus", used=0.95)), (0, None)])
    out = capsys.readouterr().out

    assert (rc, len(host.docker.calls), host.waits) == (75, 1, [])
    assert "seven_day_opus" in out and "95.0%" in out
    assert f"qualgent-bench checkpoint export {RUN_ID}" in out


def test_a_generic_weekly_stop_still_reads_as_it_always_did(host, monkeypatch, capsys):
    """The regression the QUA-2701 evidence is evidence for: the window name is only
    spelled out when it is not the one the reader already has in mind."""
    rc = _launch(host, monkeypatch,
                 [(75, _seven_day(launch.SEVEN_DAY_WINDOW)), (0, None)])
    out = capsys.readouterr().out

    assert rc == 75
    assert "Seven-day budget reached (86.0% of the window)" in out
    # The generic window is the one the reader already has in mind; spelling its raw
    # name out would be noise, and the QUA-2701 banner did not.
    assert launch.SEVEN_DAY_WINDOW not in out.split("Export the checkpoint")[0]


def test_two_stops_that_name_no_reset_time_end_the_loop(host, monkeypatch, capsys):
    """Waiting out a window nobody can time is a guess. The first one is worth making;
    a second in a row means it is not converging, and the eight remaining segments
    would be five-hour sleeps against a window that may not be five-hourly at all.
    """
    rc = _launch(host, monkeypatch, [(75, _five_hour(None))] * 3 + [(0, None)])
    out = capsys.readouterr().out

    assert rc == 75
    assert len(host.docker.calls) == launch.MAX_UNKNOWN_RESET_STOPS
    # The first was waited out blind; the second was handed back instead.
    assert host.waits == [float(launch.UNKNOWN_RESET_WAIT_SEC)]
    assert "stops in a row named no reset time" in out
    assert f"scripts/launch.py {host.config} --resume {RUN_ID}" in out


def test_a_stop_that_does_name_a_reset_time_clears_the_count(host, monkeypatch, capsys):
    """The budget is for CONSECUTIVE blind waits. An account that names its reset once
    is not the case this gives up on, and must not inherit a count from before it."""
    known = time.time() + 600
    # More blind waits than the budget allows, but never two of them in a row.
    script = [(75, _five_hour(None)), (75, _five_hour(known))] * launch.MAX_UNKNOWN_RESET_STOPS
    rc = _launch(host, monkeypatch, script + [(0, None)])
    out = capsys.readouterr().out

    assert (rc, len(host.docker.calls)) == (0, len(script) + 1)
    assert len(host.waits) == len(script)
    assert "stops in a row named no reset time" not in out


def test_reset_time_reads_the_contract_the_counter_and_the_wait_share():
    """`resume_after` is nullable by contract, and `True` is a malformed file rather
    than a timestamp one second after the epoch."""
    assert launch.reset_time({"resume_after": 1_800_000_000}) == 1_800_000_000.0
    assert launch.reset_time({"resume_after": None}) is None
    assert launch.reset_time({"resume_after": True}) is None
    assert launch.reset_time({}) is None


def test_serials_are_taken_from_the_emulators_this_segment_booted(host, monkeypatch):
    """A reboot may land on different console ports, so the resume has to be told
    about the devices it actually has."""
    ports = iter([5554, 5560])

    def boot(emulator, adb, avds):
        host.boots.append(list(avds))
        port = next(ports)
        return [(avd, f"emulator-{port}", object()) for avd in avds]

    monkeypatch.setattr(launch, "boot_avds", boot)
    _launch(host, monkeypatch, [(75, _five_hour(time.time() + 600)), (0, None)])

    first, second = host.docker.calls
    assert _flag(first, "--devices") == "emulator-5554"
    assert _flag(second, "--devices") == "emulator-5560"


# ── --resume: the receiving end of a hand-off ─────────────────────────────────


def test_resume_picks_the_run_up_and_never_asks_to_start_it(host, monkeypatch, capsys):
    """The journey the epic exists for: a bundle was imported here, and the person who
    received it uses the launcher — the thing that boots the AVDs — to finish it.

    No `--yes`: the work was approved when the run first started, so re-asking would
    be asking about episodes that already ran on the other machine.
    """
    _import_a_run(host.runs_dir)
    monkeypatch.setattr("builtins.input",
                        lambda *a: pytest.fail("a resume must not ask to continue"))

    rc = _launch(host, monkeypatch, [(0, None)], "--resume", RUN_ID, yes=False)
    out = capsys.readouterr().out

    assert rc == 0
    assert len(host.docker.calls) == 1
    # Segment one already carries --resume, so the harness schedules only the units
    # the run still owes rather than planning a fresh sweep.
    assert _flag(host.docker.calls[0], "--resume") == RUN_ID
    # And the emulators were booted for it, which is the whole reason to use the
    # launcher instead of `qualgent-bench run --resume` by hand.
    assert host.boots == [["avd-a"]]
    assert _flag(host.docker.calls[0], "--devices") == "emulator-5554"
    assert f"Resuming run {RUN_ID}" in out


def test_an_unknown_run_id_boots_nothing(host, monkeypatch, capsys):
    """A typo is a typo, not permission to start a second sweep under a new id. The
    check is on `plan.json` and it happens before the first AVD."""
    rc = _launch(host, monkeypatch, [(0, None)], "--resume", "20260101-000000-typo")
    out = capsys.readouterr().out

    assert rc == 1
    assert host.docker.calls == []
    assert host.boots == []
    assert "Nothing was started" in out
    # Names the path it looked in, so the reader can tell a wrong id from a wrong
    # runs_dir — the two ways this fails.
    assert str(host.runs_dir / "_runs" / "20260101-000000-typo" / "plan.json") in out


@pytest.mark.parametrize("value", ["", "   ", "runs/_runs/" + RUN_ID])
def test_a_resume_value_that_is_not_a_run_id_is_refused(host, monkeypatch, capsys, value):
    """An empty or path-shaped `--resume` must not fall through to the fresh-run
    branch. Starting a second sweep because the id did not parse is the accident the
    flag exists to prevent, and it would only be visible in the bill."""
    _import_a_run(host.runs_dir)

    rc = _launch(host, monkeypatch, [(0, None)], "--resume", value)

    assert (rc, host.docker.calls, host.boots) == (1, [], [])
    assert "needs a run id" in capsys.readouterr().out


def test_a_resume_that_hits_a_five_hour_block_waits_and_carries_on(host, monkeypatch):
    """The loop must not care who seeded `resume_id`. A user-initiated resume that is
    then rate-limited waits, reboots and continues exactly like an auto-resume."""
    _import_a_run(host.runs_dir)

    rc = _launch(host, monkeypatch,
                 [(75, _five_hour(time.time() + 3600)), (0, None)], "--resume", RUN_ID)

    assert rc == 0
    assert [_flag(c, "--resume") for c in host.docker.calls] == [RUN_ID, RUN_ID]
    assert 3600 <= host.waits[0] <= 3600 + launch.RESET_MARGIN_SEC + 5
    assert host.boots == [["avd-a"], ["avd-a"]]
    assert host.killed == [["emulator-5554"], ["emulator-5554"]]


def test_a_hand_off_banner_leads_with_the_launcher_command(host, monkeypatch, capsys):
    """Whoever reads this has no emulators booted — `qualgent-bench run --resume`
    alone is not a command they can use."""
    _launch(host, monkeypatch, [(75, _seven_day()), (0, None)])
    out = capsys.readouterr().out

    assert f"qualgent-bench checkpoint export {RUN_ID}" in out
    assert f"scripts/launch.py {host.config} --resume {RUN_ID}" in out


# ── asking, and not being able to ─────────────────────────────────────────────


def test_a_fresh_run_still_asks_and_a_no_starts_nothing(host, monkeypatch, capsys):
    """The confirmation is skipped for a resume only. A fresh sweep still spends
    credits and still has to be agreed to."""
    monkeypatch.setattr(launch, "stdin_is_a_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: "n")

    rc = _launch(host, monkeypatch, [(0, None)], yes=False)

    assert (rc, host.docker.calls, host.boots) == (0, [], [])
    assert "aborted" in capsys.readouterr().out


def test_a_bare_enter_is_yes(host, monkeypatch):
    monkeypatch.setattr(launch, "stdin_is_a_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: "")

    assert _launch(host, monkeypatch, [(0, None)], yes=False) == 0
    assert len(host.docker.calls) == 1


def test_no_terminal_and_no_yes_exits_with_a_message_not_a_traceback(
        host, monkeypatch, capsys):
    """Unattended — cron, CI, `make launch < /dev/null` — there is nobody to answer.

    `input()` raised EOFError straight out of main(), so the tool died on a traceback.
    Refusing is the honest answer: nothing was asked, so nothing was agreed to.
    """
    monkeypatch.setattr(launch, "stdin_is_a_terminal", lambda: False)
    monkeypatch.setattr("builtins.input",
                        lambda *a: pytest.fail("must not read a tty that is not there"))

    rc = _launch(host, monkeypatch, [(0, None)], yes=False)
    out = capsys.readouterr().out

    assert rc == 1
    assert (host.docker.calls, host.boots) == ([], [])
    assert "--yes" in out and "not a tty" in out
    assert "Traceback" not in out


def test_confirm_turns_a_closed_stdin_into_a_problem(monkeypatch):
    """Belt and braces for the terminal that says it is one and then goes away."""
    monkeypatch.setattr(launch, "stdin_is_a_terminal", lambda: True)

    def gone(*_a):
        raise EOFError

    monkeypatch.setattr("builtins.input", gone)
    with pytest.raises(launch.Problem, match="--yes"):
        launch.confirm("Continue? ")


# ── the wait itself ───────────────────────────────────────────────────────────


def test_wait_seconds_adds_the_margin_and_caps_the_wait():
    now = 1_000_000.0
    assert launch.wait_seconds({"resume_after": now + 600}, now=now) == (
        600 + launch.RESET_MARGIN_SEC)
    # A reset already in the past is not a negative sleep.
    assert launch.wait_seconds({"resume_after": now - 10_000}, now=now) == 0
    # And a `resume_after` that should not have been trusted cannot park the host for
    # a day: no five-hour window needs more than six hours.
    assert launch.wait_seconds({"resume_after": now + 86_400}, now=now) == launch.MAX_WAIT_SEC


def test_an_unknown_reset_time_waits_out_a_whole_window():
    """`resume_after` is nullable in the contract. Guessing short spends the next
    segment on a second rejection; waiting it out costs time nobody was using."""
    assert launch.wait_seconds({"resume_after": None}, now=0) == launch.UNKNOWN_RESET_WAIT_SEC
    assert launch.wait_seconds({}, now=0) == launch.UNKNOWN_RESET_WAIT_SEC


def test_the_countdown_sleeps_in_chunks_and_always_terminates():
    """Chunked so Ctrl-C lands promptly and a quiet terminal still shows progress;
    driven by what it asked for rather than by the clock, so it cannot hang."""
    slept: list[float] = []
    launch.countdown(150, sleep=slept.append)
    assert slept == [60, 60, 30]
    launch.countdown(0, sleep=slept.append)
    assert len(slept) == 3


def test_reading_a_missing_or_empty_run_id_file_is_not_a_crash(tmp_path):
    assert launch.read_run_id(tmp_path / "nope") is None
    (tmp_path / "blank").write_text("\n")
    assert launch.read_run_id(tmp_path / "blank") is None
    (tmp_path / "id").write_text(f"{RUN_ID}\n")
    assert launch.read_run_id(tmp_path / "id") == RUN_ID


# ── the other half of the contract: who writes the run id ─────────────────────

_SUITE = {
    "app": {"id": "birday", "name": "Birday", "package": "com.birday",
            "platform": "android", "difficulty": "easy"},
    "apk": {"repo": "qualgent/qualgentbench-apps", "filename": "easy/birday.apk",
            "sha256": "a" * 64},
    "exploration": {"id": "explore-birday", "features": [{"id": "a", "state": "broken"}]},
    "tasks": [{"id": "birday-t1", "bug_id": "b1", "type": "bug"}],
}


class _FakeSession:
    async def available_devices(self):
        return ["emu-1"]


async def _no_device_gate(devices):
    """`run`'s agent-dump gate acts on a device (QUA-2741); there is none here."""


async def test_run_publishes_its_run_id_where_the_launcher_looks(tmp_path, monkeypatch):
    """`--run-id-file` exists for the FIRST iteration of the loop, when there is no
    stop.json to read the id out of yet — and the id it publishes has to be the one
    the run keeps its state under, or the resume would address a run that never ran."""
    from qualgentbench import bugs, cli, lanes

    runs = tmp_path / "runs"
    apk = tmp_path / "birday.apk"
    apk.write_bytes(b"apk")
    monkeypatch.setattr(bugs, "load_apps", lambda *a, **kw: [_SUITE])
    monkeypatch.setattr(cli, "_resolve_app_apk", lambda app, spec=None, mode="hunt": apk)

    async def _no_lanes(plan, cfg):
        return cfg.results

    monkeypatch.setattr(lanes, "run_lanes", _no_lanes)
    monkeypatch.setattr(cli, "_gate_agent_dump", _no_device_gate)

    target = tmp_path / "mount" / ".launch-run-id"
    await cli._run_episodes(
        ["anthropic/claude-opus-4-8"], "claude-code", _FakeSession(), "", runs, 1,
        mode="hunt", devices=["emu-1"], plain=True, yes=True, run_id_file=target)

    run_id, started = target.read_text().splitlines()
    assert launch.read_run_id(target) == run_id
    # Same id the run is keeping its plan under — not a second one.
    assert (runs / "_runs" / run_id / "plan.json").is_file()
    # ... and, once the segment started, the line the launcher's hook waits for.
    assert started == "started 0"
    assert launch.read_segment_started(target) == (True, 0)


async def test_a_run_declined_at_continue_never_says_it_started(tmp_path, monkeypatch):
    """The line comes where `run` arms its own hook — past `Continue?` — so a declined
    start leaves the id alone and the launcher runs no hook for it (QUA-2847)."""
    import click as _click

    from qualgentbench import bugs, cli

    apk = tmp_path / "birday.apk"
    apk.write_bytes(b"apk")
    monkeypatch.setattr(bugs, "load_apps", lambda *a, **kw: [_SUITE])
    monkeypatch.setattr(cli, "_resolve_app_apk", lambda app, spec=None, mode="hunt": apk)
    monkeypatch.setattr(cli, "_gate_agent_dump", _no_device_gate)

    def decline(yes):
        raise _click.Abort()

    monkeypatch.setattr(cli, "_confirm_start", decline)
    target = tmp_path / "mount" / ".launch-run-id"
    with pytest.raises(_click.Abort):
        await cli._run_episodes(
            ["anthropic/claude-opus-4-8"], "claude-code", _FakeSession(), "",
            tmp_path / "runs", 1, mode="hunt", devices=["emu-1"], plain=True, yes=False,
            run_id_file=target)
    assert launch.read_run_id(target)
    assert launch.read_segment_started(target) == (False, None)


def test_an_unwritable_run_id_file_does_not_kill_the_sweep(tmp_path):
    """Telemetry for the launcher, not a precondition for the run: the id is printed
    and stored in plan.json besides."""
    from qualgentbench import cli

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    cli._write_run_id_file(blocker / "sub" / "id", "r1")   # must not raise
    cli._write_run_id_file(None, "r1")


# ── the segment-end hook, on the host (QUA-2842) ──────────────────────────────
#
# The hook is real (a python child writing its environment to a file); the docker run
# it follows is the FakeDocker above. `run`'s side of the contract, and the parity of
# the two copies, are in tests/test_segment_hook.py.

_HOOK_SCRIPT = """\
import json, os, sys
env = {k: v for k, v in os.environ.items() if k.startswith("QGB_HOOK_")}
with open(sys.argv[1], "a") as fh:
    fh.write(json.dumps(env) + "\\n")
"""


def _recording_hook(tmp_path: Path) -> tuple[str, Path]:
    import shlex

    script = tmp_path / "hook.py"
    script.write_text(_HOOK_SCRIPT)
    out = tmp_path / "hook-calls.jsonl"
    return " ".join(shlex.quote(str(p)) for p in (sys.executable, script, out)), out


def _hook_calls(out: Path) -> list[dict]:
    return ([json.loads(x) for x in out.read_text().splitlines() if x.strip()]
            if out.exists() else [])


def _order(host, monkeypatch) -> list[str]:
    """Hook runs, waits and hand-offs in the order they happened."""
    events: list[str] = []
    real_hook, real_handoff = launch.run_segment_hook, launch.print_handoff

    def hook(*a, **kw):
        events.append(f"hook:{kw['env']['QGB_HOOK_OUTCOME']}")
        return real_hook(*a, **kw)

    def handoff(*a, **kw):
        events.append("handoff")
        return real_handoff(*a, **kw)

    def wait(seconds):
        events.append("wait")
        host.waits.append(seconds)

    monkeypatch.setattr(launch, "run_segment_hook", hook)
    monkeypatch.setattr(launch, "print_handoff", handoff)
    monkeypatch.setattr(launch, "countdown", wait)
    return events


def test_the_hook_runs_once_per_segment_before_the_wait(host, monkeypatch, tmp_path):
    cmd, out = _recording_hook(tmp_path)
    events = _order(host, monkeypatch)
    rc = _launch(host, monkeypatch, [(75, _five_hour(time.time() + 600)), (0, None)],
                 "--on-segment-end", cmd)

    assert rc == 0
    first, second = _hook_calls(out)
    assert events == ["hook:stopped:five_hour_limit", "wait", "hook:complete"]
    assert {first["QGB_HOOK_RUN_ID"], second["QGB_HOOK_RUN_ID"]} == {RUN_ID}
    assert first["QGB_HOOK_RUNS_DIR"] == str(host.runs_dir.resolve())
    assert first["QGB_HOOK_STOP_JSON"] == str(host.runs_dir / "_runs" / RUN_ID / "stop.json")
    assert second["QGB_HOOK_STOP_JSON"] == ""
    # The container is told the host owns the hook, so it never runs it in the image.
    assert all("QGB_SEGMENT_HOOK_ON_HOST=1" in call for call in host.docker.calls)


def test_a_seven_day_stop_runs_the_hook_before_the_hand_off(host, monkeypatch, tmp_path):
    cmd, out = _recording_hook(tmp_path)
    events = _order(host, monkeypatch)
    rc = _launch(host, monkeypatch, [(75, _seven_day())], "--on-segment-end", cmd)

    assert rc == 75
    [call] = _hook_calls(out)
    assert call["QGB_HOOK_OUTCOME"] == "stopped:seven_day_threshold"
    assert events == ["hook:stopped:seven_day_threshold", "handoff"]


def test_a_failed_segment_runs_the_hook_with_its_exit_code(host, monkeypatch, tmp_path):
    cmd, out = _recording_hook(tmp_path)
    rc = _launch(host, monkeypatch, [(1, None)], "--on-segment-end", cmd)

    assert rc == 1
    [call] = _hook_calls(out)
    assert call["QGB_HOOK_OUTCOME"] == "failed:1"
    assert call["QGB_HOOK_STOP_JSON"] == ""


def test_the_hook_reads_the_segment_from_the_plan_and_comes_from_the_config(
        host, monkeypatch, tmp_path):
    cmd, out = _recording_hook(tmp_path)
    plan = _import_a_run(host.runs_dir)
    plan.write_text(json.dumps({"run_id": RUN_ID, "segment": 3, "units": []}))
    monkeypatch.setattr(launch, "container_preflight", lambda *a, **kw: {
        "config": {"devices": {"avds": ["avd-a"], "max_lanes": 1},
                   "on_segment_end": cmd, "on_segment_end_timeout_sec": 60},
        "checks": []})
    rc = _launch(host, monkeypatch, [(0, None)], "--resume", RUN_ID)

    assert rc == 0
    [call] = _hook_calls(out)
    assert (call["QGB_HOOK_SEGMENT"], call["QGB_HOOK_OUTCOME"]) == ("3", "complete")


def test_a_failing_or_hanging_hook_changes_neither_the_code_nor_the_next_step(
        host, monkeypatch, capsys):
    """A five-hour stop still waits and resumes, and the final code is the run's."""
    hook = f"{sys.executable} -c 'import sys, time; sys.stderr.write(\"nope\\n\"); time.sleep(60)'"
    started = time.monotonic()
    rc = _launch(host, monkeypatch, [(75, _five_hour(time.time() + 600)), (1, None)],
                 "--on-segment-end", hook, "--on-segment-end-timeout", "1")
    out = capsys.readouterr().out

    assert rc == 1
    assert len(host.docker.calls) == 2 and len(host.waits) == 1
    assert out.count("segment-end hook timed out after 1s") == 2
    assert time.monotonic() - started < 30

    rc = _launch(host, monkeypatch, [(0, None)], "--on-segment-end", "exit 9")
    assert rc == 0
    assert "segment-end hook exited 9" in capsys.readouterr().out


def test_a_hook_in_the_runs_tree_boots_nothing(host, monkeypatch, capsys):
    planted = host.runs_dir / "birday" / "push.sh"
    planted.parent.mkdir(parents=True)
    planted.write_text("#!/bin/sh\n")
    rc = _launch(host, monkeypatch, [(0, None)], "--on-segment-end", str(planted))

    assert rc == 1
    assert host.boots == [] and host.docker.calls == []
    assert "runs tree" in capsys.readouterr().out


def test_no_hook_configured_runs_nothing_and_changes_nothing(host, monkeypatch):
    ran = []
    monkeypatch.setattr(launch, "run_segment_hook", lambda *a, **kw: ran.append(1))
    assert _launch(host, monkeypatch, [(0, None)]) == 0
    assert ran == []


# ── QUA-2847: never-started segments, the timeout flag, Ctrl+C, the Linux view ─────

@pytest.mark.parametrize("script,argv", [
    # A fresh container that fails before its segment starts (a refused scope, no
    # device): an id was published, nothing ran.
    ([(1, None)], ()),
    # A resume of a run that was already complete: `run` exits 0 without starting.
    ([(0, None)], ("--resume", RUN_ID)),
])
def test_a_segment_the_container_never_started_runs_no_hook(
        host, monkeypatch, tmp_path, capsys, script, argv):
    cmd, out = _recording_hook(tmp_path)
    if argv:
        _import_a_run(host.runs_dir)
    rc = _launch(host, monkeypatch, script, "--on-segment-end", cmd, *argv, started=False)

    assert rc == script[0][0]
    assert _hook_calls(out) == []
    assert "the container never started a segment" in capsys.readouterr().out
    assert host.handbacks == []


def test_the_hook_falls_back_to_the_plan_for_an_unnumbered_start(host, monkeypatch, tmp_path):
    cmd, out = _recording_hook(tmp_path)
    plan = _import_a_run(host.runs_dir)
    plan.write_text(json.dumps({"run_id": RUN_ID, "segment": 2, "units": []}))

    class Unnumbered(FakeDocker):
        def __call__(self, cmd):
            rc = super().__call__(cmd)
            (self.runs_dir / launch.RUN_ID_FILE).write_text(f"{RUN_ID}\nstarted\n")
            return rc

    host.docker = Unnumbered(host.runs_dir, [(0, None)])
    monkeypatch.setattr(launch.subprocess, "call", host.docker)
    monkeypatch.setattr(sys, "argv", ["launch.py", str(host.config), "--yes",
                                      "--resume", RUN_ID, "--on-segment-end", cmd])
    assert launch.main() == 0
    [call] = _hook_calls(out)
    assert call["QGB_HOOK_SEGMENT"] == "2"


@pytest.mark.parametrize("value", ["0", "-5", "soon"])
def test_the_hook_timeout_must_be_one_second_or_more(host, monkeypatch, capsys, value):
    with pytest.raises(SystemExit) as exc:
        _launch(host, monkeypatch, [(0, None)], "--on-segment-end", "true",
                "--on-segment-end-timeout", value)
    assert exc.value.code == 2
    assert "--on-segment-end-timeout" in capsys.readouterr().err
    assert host.boots == [] and host.docker.calls == []


def test_ctrl_c_during_the_hook_kills_it_and_stops_the_launcher(
        host, monkeypatch, tmp_path, capsys):
    """Not swallowed: a five-hour stop must not go on to tear down and start a
    multi-hour countdown after the operator pressed Ctrl+C."""
    pid_file = tmp_path / "hook.pid"
    script = tmp_path / "slow_hook.py"
    script.write_text("import os, sys, time\n"
                      "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
                      "time.sleep(60)\n")
    hook = " ".join(shlex.quote(str(x)) for x in (sys.executable, script, pid_file))

    def interrupt_once_the_hook_runs():
        deadline = time.monotonic() + 20
        while not (pid_file.is_file() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=interrupt_once_the_hook_runs, daemon=True).start()
    started = time.monotonic()
    rc = _launch(host, monkeypatch, [(75, _five_hour(time.time() + 600)), (0, None)],
                 "--on-segment-end", hook)
    out = capsys.readouterr().out

    assert rc == 130
    assert time.monotonic() - started < 30
    assert "segment-end hook interrupted and killed" in out
    assert host.waits == [] and len(host.docker.calls) == 1        # no wait, no resume
    assert host.killed                                               # emulators torn down
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)                        # the hook is gone


class _InterruptedPopen:
    """A hook process whose wait is cut short by Ctrl+C."""

    pid = 999_999_999
    returncode = -9

    def __init__(self, *a, **kw):
        self.waits = 0

    def communicate(self, timeout=None):
        self.waits += 1
        if self.waits == 1:
            raise KeyboardInterrupt
        return "", ""

    def kill(self):
        pass


@pytest.mark.parametrize("reraise", [True, False])
def test_both_runners_treat_ctrl_c_alike(monkeypatch, tmp_path, reraise):
    """The two copies of the runner: Ctrl+C kills the hook, then re-raises only when
    asked (the launcher asks; `run`, whose last step the hook is, does not)."""
    from qualgentbench import segment_hook

    monkeypatch.setattr(os, "killpg", lambda pid, sig: None)
    monkeypatch.setattr(segment_hook.subprocess, "Popen", _InterruptedPopen)
    env = {"QGB_HOOK_OUTCOME": "complete"}
    runners = [
        lambda: segment_hook.run("true", env=env, runs_dir=tmp_path / "runs",
                                 log=lambda m: None, reraise_interrupt=reraise),
        lambda: launch.run_segment_hook("true", env=env, runs_dir=tmp_path / "runs",
                                        reraise_interrupt=reraise),
    ]
    for runner in runners:
        if reraise:
            with pytest.raises(KeyboardInterrupt):
                runner()
        else:
            runner()


def test_a_started_segment_hands_the_view_back_before_the_hook(host, monkeypatch, tmp_path):
    cmd, _ = _recording_hook(tmp_path)
    events = _order(host, monkeypatch)
    monkeypatch.setattr(launch, "hand_view_to_host",
                        lambda image, runs, run_id: events.append(f"handback:{run_id}"))
    assert _launch(host, monkeypatch, [(0, None)], "--on-segment-end", cmd) == 0
    assert events == [f"handback:{RUN_ID}", "hook:complete"]


def test_the_view_is_handed_back_only_to_a_linux_non_root_user(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(launch, "run", lambda cmd, **kw: calls.append(cmd) or
                        SimpleNamespace(returncode=0, stderr=""))
    monkeypatch.setattr(os, "getuid", lambda: 1001)
    monkeypatch.setattr(os, "getgid", lambda: 1002)

    monkeypatch.setattr(launch.platform, "system", lambda: "Darwin")
    launch.hand_view_to_host("img:1", tmp_path, RUN_ID)
    assert calls == []

    monkeypatch.setattr(launch.platform, "system", lambda: "Linux")
    launch.hand_view_to_host("img:1", tmp_path, "../escape")
    assert calls == []
    launch.hand_view_to_host("img:1", tmp_path, RUN_ID)
    [cmd] = calls
    assert cmd[:2] == ["docker", "run"] and "img:1" in cmd
    assert cmd[cmd.index("--entrypoint") + 1] == "sh"
    assert f"{tmp_path.resolve()}:{launch.CONTAINER_RUNS}" in cmd
    assert cmd[-2:] == [f"{launch.CONTAINER_RUNS}/_runs/{RUN_ID}/view", "1001:1002"]
    # The paths are arguments to a fixed script, never spliced into it.
    assert RUN_ID not in cmd[cmd.index("-c") + 1]

    monkeypatch.setattr(os, "getuid", lambda: 0)
    launch.hand_view_to_host("img:1", tmp_path, RUN_ID)
    assert len(calls) == 1


# ── a root-owned stop.json on Linux (QUA-2849) ────────────────────────────────

def _root_owned_stop(monkeypatch, *, docker_removes: bool):
    """This user cannot unlink stop.json (the container wrote it as root); the
    throwaway container either removes it or fails too."""
    calls = []
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name == "stop.json" and self.exists():
            raise PermissionError(13, "Permission denied", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    def run(cmd, **kw):
        calls.append(cmd)
        if docker_removes:
            real_unlink(Path(cmd[cmd.index("-v") + 1].split(":")[0]) / cmd[-1].split(
                f"{launch.CONTAINER_RUNS}/", 1)[1])
            return SimpleNamespace(returncode=0, stderr="")
        return SimpleNamespace(returncode=1, stderr="permission denied")

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(launch, "run", run)
    monkeypatch.setattr(launch.platform, "system", lambda: "Linux")
    return calls


def test_a_stop_file_this_user_cannot_remove_is_never_read_as_the_next_segments(
        host, monkeypatch, capsys):
    """Segment 2 exits 75 without writing a stop file; segment 1's is root-owned and
    stays on disk. It must not be read as segment 2's (an instant, endless resume),
    and the failed removal is said, not swallowed."""
    calls = _root_owned_stop(monkeypatch, docker_removes=False)
    rc = _launch(host, monkeypatch,
                 [(75, _five_hour(time.time() + 600)), (75, None), (0, None)])
    out = capsys.readouterr().out
    assert rc == 75
    assert len(host.docker.calls) == 2      # stopped; did not go round again
    assert "could not remove" in out and "no stop.json" in out
    [cmd] = calls
    assert cmd[cmd.index("-c") + 1] == 'rm -f "$1"'
    assert cmd[-1] == f"{launch.CONTAINER_RUNS}/_runs/{RUN_ID}/stop.json"
    assert RUN_ID not in cmd[cmd.index("-c") + 1]


def test_a_root_owned_stop_file_is_removed_through_the_container(host, monkeypatch, capsys):
    calls = _root_owned_stop(monkeypatch, docker_removes=True)
    rc = _launch(host, monkeypatch, [(75, _five_hour(time.time() + 600)), (0, None)])
    assert rc == 0 and len(calls) == 1
    assert "could not remove" not in capsys.readouterr().out
    assert not (host.runs_dir / "_runs" / RUN_ID / "stop.json").exists()


def test_a_fresh_stop_file_written_over_a_leftover_one_is_read(host, monkeypatch):
    """The leftover is ignored only while it is unchanged: a segment that stops again
    writes a new file, and that one drives the loop."""
    _root_owned_stop(monkeypatch, docker_removes=False)
    first, second = _five_hour(time.time() + 600), _five_hour(time.time() + 900)
    second["stopped_at"] = "2026-09-09T13:00:00+00:00"
    rc = _launch(host, monkeypatch, [(75, first), (75, second), (0, None)])
    assert rc == 0 and len(host.docker.calls) == 3 and len(host.waits) == 2
