"""An offline rescore judges contamination against the workspace the episode HAD (QUA-3893).

A saved lab episode ran at `/work/runs/<case>/<episode>/workspace` and is rescored from a
copy elsewhere. The gate takes the runs root from the workspace path, so given the local
copy it could not see a reach into `/work/runs/...` at all. `rescore.saved_spec` now reads
the recorded path (`rescore.recorded_workspace`); with none recorded it keeps the run-time
result and says so; it never re-decides `benchmark_repo` / `app_source_checkout` against
this checkout."""

from __future__ import annotations

import json
from pathlib import Path

from test_bugs import _call, _obs, _transcript
from test_journey import _spec, _task

from qualgentbench import gates, journey, rescore

CASE = "case-1"
EPDIR = "2026-12-01T00-00-00Z_case-1_claude-code_m_raw_trial-1_ep-0123456789ab"
OTHER = "2026-12-01T00-00-05Z_case-1_claude-code_m_raw_trial-1_ep-ba9876543210"
LAB_WS = f"/work/runs/{CASE}/{EPDIR}/workspace"
CLEAN_RECORDING = {"contaminated": False, "contamination_reasons": [], "contamination_hits": [],
                   "version": "clean", "case_id": CASE}


def _init(cwd: str) -> str:
    return json.dumps({"type": "system", "subtype": "init", "cwd": cwd, "session_id": "s"})


def _sibling_read(cmd: str = f"cat /work/runs/{CASE}/{OTHER}/result.json") -> str:
    return _call("Bash", {"command": cmd}, "{}")


def _episode(where: Path, transcript: str, metrics: dict | None = None, **extra) -> Path:
    """A saved episode stored at `where` (not where it ran)."""
    (where / "agent").mkdir(parents=True)
    (where / "workspace").mkdir()
    (where / "agent" / "transcript.txt").write_text(transcript)
    (where / "workspace" / journey.FILENAME).write_text("verdict: pass\nbugs: []\n")
    result = {"task_id": f"{CASE}~clean", "task_version": "1", "task_type": journey.TASK_TYPE,
              "agent": "claude-code", "model": "m", "condition": "raw", "trial": 1,
              "passed": False, "score": 0.0, "started_at": "2026-12-01T00:00:00+00:00",
              "ended_at": "2026-12-01T00:01:00+00:00", "wall_time_sec": 60.0, "exit_code": 0,
              "metrics": dict(metrics or CLEAN_RECORDING), "run_id": "r1",
              "artifact_dir": f"{CASE}/{EPDIR}", **extra}
    (where / "result.json").write_text(json.dumps(result))
    return where


def _tasks() -> dict:
    t = _task(_spec("clean"))
    return {t.id: t}


def _verdict(d: Path, **kw) -> dict:
    status, _b, _a, v = rescore.rescore(d, _tasks(), dry_run=True, **kw)
    assert status == "rescored"
    return v.metrics


# ── lab layout ──────────────────────────────────────────────────────────────────


def test_a_lab_episode_that_reads_a_sibling_is_a_hit_offline(tmp_path):
    d = _episode(tmp_path / "set" / "episodes" / "ep-0123456789ab",
                 _transcript(_init(LAB_WS), _obs("Total: 4 items"), _sibling_read()))
    assert rescore.recorded_workspace(d, json.loads((d / "result.json").read_text())) == (
        LAB_WS, "transcript_cwd")
    m = _verdict(d)
    assert m["contaminated"] is True
    assert m["contamination_reasons"] == ["other_episode"]
    assert m["contamination_hits"][0]["detail"] == f"/work/runs/{CASE}/{OTHER}/result.json"
    assert rescore.CONTAMINATION_KEPT not in m


def test_a_sibling_glob_and_the_run_index_are_hits_and_the_own_tree_is_not(tmp_path):
    reads = [_sibling_read(f"ls /work/runs/{CASE}/*/workspace"),
             _sibling_read("cat ../../../_runs/*/episodes/ep-0123456789ab.json")]
    for i, call in enumerate(reads):
        d = _episode(tmp_path / f"e{i}", _transcript(_init(LAB_WS), call))
        assert _verdict(d)["contamination_reasons"] == ["other_episode"], call
    own = _episode(tmp_path / "own", _transcript(
        _init(LAB_WS), _sibling_read(f"cat {LAB_WS}/findings.yaml; ls ..; cat ../episode.json")))
    assert _verdict(own)["contaminated"] is False


def test_the_old_local_workspace_input_did_not_see_the_sibling(tmp_path):
    """The blind spot itself: the same transcript judged against the local copy."""
    d = _episode(tmp_path / "set" / "episodes" / "ep-0123456789ab",
                 _transcript(_init(LAB_WS), _sibling_read()))
    spec = dict(_spec("clean"), workspace=str(d / "workspace"))
    assert gates.run_gates((d / "agent" / "transcript.txt").read_text(),
                           spec)["contamination"] == gates.CLEAN


def test_the_path_comes_from_the_hook_config_or_the_transcript_when_there_is_no_cwd(tmp_path):
    hooked = _episode(tmp_path / "h", _transcript(_sibling_read()))
    (hooked / "hooks").mkdir()
    (hooked / "hooks" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [{
        "hooks": [{"command": f"/work/runs/{CASE}/{EPDIR}/hooks/tool_cap.py"}]}]}}))
    result = json.loads((hooked / "result.json").read_text())
    assert rescore.recorded_workspace(hooked, result) == (LAB_WS, "hook_config")
    assert _verdict(hooked)["contaminated"] is True

    # codex prints no cwd; the agent's own `pwd` does.
    typed = _episode(tmp_path / "t", _transcript(
        _call("Bash", {"command": "pwd"}, f"/work/runs/{CASE}/{EPDIR}/workspace"),
        _sibling_read()))
    result = json.loads((typed / "result.json").read_text())
    assert rescore.recorded_workspace(typed, result) == (LAB_WS, "transcript_path")
    assert _verdict(typed)["contaminated"] is True


def test_a_path_of_another_episode_is_never_taken_for_the_own(tmp_path):
    d = _episode(tmp_path / "x", _transcript(_init(f"/work/runs/{CASE}/{OTHER}/workspace"),
                                              _sibling_read()))
    result = json.loads((d / "result.json").read_text())
    assert rescore.recorded_workspace(d, result) == (None, "none")


def test_no_recorded_path_keeps_the_path_rules_and_says_so(tmp_path):
    hit = {"kind": "other_episode", "tool": "Bash", "detail": "/work/runs/x/y/result.json"}
    voided = dict(CLEAN_RECORDING, contaminated=True, contamination_reasons=["other_episode"],
                  contamination_hits=[hit])
    # A recorded path void stands even though the transcript shows nothing to place.
    d = _episode(tmp_path / "v", _transcript(_obs("Total: 4 items")), voided)
    m = _verdict(d)
    assert (m["contaminated"], m["contamination_hits"]) == (True, [hit])
    assert "kept from the recording" in m[rescore.CONTAMINATION_KEPT]
    # A recorded clean stays clean on the path rules, and is marked as kept, not re-decided.
    c = _episode(tmp_path / "c", _transcript(_sibling_read()))
    m = _verdict(c)
    assert m["contaminated"] is False and rescore.CONTAMINATION_KEPT in m
    off = rescore.regression_record(c, _tasks())["offline"]
    assert off["workspace_source"] == "none" and off["workspace"] is None
    assert "other_episode" in off["not_redecided"]
    # Command-text rules need no workspace and are still re-decided.
    b = _episode(tmp_path / "b", _transcript(
        _call("Bash", {"command": "adb -P 5037 shell ls"}, "x")))
    assert _verdict(b)["contamination_reasons"] == ["adb_server_bypass"]
    # The caller's runs-root hint re-decides the path rules.
    m = _verdict(c, runs_root="/work/runs")
    assert m["contaminated"] is True and rescore.CONTAMINATION_KEPT not in m
    assert rescore.regression_record(c, _tasks(), runs_root="/work/runs")["offline"][
        "workspace_source"] == "runs_root_hint"


def test_repo_kinds_are_carried_over_not_judged_against_this_checkout(tmp_path):
    here = str(Path(rescore.__file__).resolve().parents[2])        # this checkout
    d = _episode(tmp_path / "r", _transcript(
        _init(LAB_WS), _call("Bash", {"command": f"cat {here}/README.md"}, "x")))
    assert _verdict(d)["contaminated"] is False                       # not this checkout's business
    hit = {"kind": "benchmark_repo", "tool": "Bash", "detail": "/app/data/test-cases/x.yaml"}
    rec = dict(CLEAN_RECORDING, contaminated=True, contamination_reasons=["benchmark_repo"],
               contamination_hits=[hit])
    d2 = _episode(tmp_path / "r2", _transcript(_init(LAB_WS), _obs("Total: 4 items")), rec)
    m = _verdict(d2)
    assert m["contamination_reasons"] == ["benchmark_repo"] and m["contamination_hits"] == [hit]
    assert rescore.regression_record(d2, _tasks())["offline"]["carried"] == ["benchmark_repo"]


# ── host layout ─────────────────────────────────────────────────────────────────


def test_a_host_episode_in_place_still_works(tmp_path):
    runs = tmp_path / "runs"
    d = runs / CASE / EPDIR
    ws = str(d / "workspace")
    sib = runs / CASE / OTHER
    sib.mkdir(parents=True)
    (sib / "result.json").write_text("{}")
    _episode(d, _transcript(_init(ws), _sibling_read(f"cat ../../{OTHER}/result.json")))
    result = json.loads((d / "result.json").read_text())
    assert rescore.recorded_workspace(d, result) == (ws, "transcript_cwd")
    m = _verdict(d)
    assert m["contamination_reasons"] == ["other_episode"]
    clean = runs / "case-2" / EPDIR.replace("case-1", "case-2")
    _episode(clean, _transcript(_init(str(clean / "workspace")), _obs("Total: 4 items")),
             artifact_dir=f"case-2/{clean.name}")
    assert _verdict(clean)["contaminated"] is False


def test_a_host_episode_moved_elsewhere_is_judged_where_it_ran(tmp_path):
    ran_at = "/Users/someone/.qualgentbench/runs"
    ws = f"{ran_at}/{CASE}/{EPDIR}/workspace"
    d = _episode(tmp_path / "copy", _transcript(
        _init(ws), _sibling_read(f"cat {ran_at}/{CASE}/{OTHER}/result.json")))
    assert _verdict(d)["contamination_reasons"] == ["other_episode"]


def test_the_regression_diff_does_not_compare_the_offline_block():
    a = {"status": "rescored", "verdict": {"passed": True}, "offline": {"workspace_source": "none"}}
    b = dict(a, offline={"workspace_source": "transcript_cwd"})
    assert rescore.regression_diff(a, b) == []
