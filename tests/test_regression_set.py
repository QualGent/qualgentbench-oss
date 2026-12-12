"""The scorer regression set (QUA-3822): a regression record is the dry-run rescore of a
saved episode, it is the same every time and wherever the set lives, and the diff
command exits non-zero on any verdict field that moved."""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest
from test_rescore_trace import _episode, _tasks

from qualgentbench import journey, rescore

_SCRIPT = Path(__file__).parents[1] / "scripts" / "regression_set.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("regression_set", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_record_is_a_dry_run_and_repeats(tmp_path):
    d = _episode(tmp_path)
    before = (d / "result.json").read_bytes()
    a = rescore.regression_record(d, _tasks())
    b = rescore.regression_record(d, _tasks())
    assert a == b
    assert a["status"] == "rescored"
    assert a["verdict"]["metrics"]["scorer_version"] == journey.SCORER_VERSION
    assert set(rescore.VERDICT_FIELDS) | {"metrics"} == set(a["verdict"])
    assert (d / "result.json").read_bytes() == before          # never written


def test_a_record_does_not_depend_on_where_the_set_lives(tmp_path):
    d = _episode(tmp_path / "one")
    moved = tmp_path / "two" / "elsewhere" / "ep"
    shutil.copytree(d, moved)
    a, b = rescore.regression_record(d, _tasks()), rescore.regression_record(moved, _tasks())
    assert a == b
    assert str(tmp_path) not in json.dumps(a)


def test_an_unknown_case_and_a_crash_are_records_not_errors(tmp_path):
    d = _episode(tmp_path)
    assert rescore.regression_record(d, {}) == {"status": "no-case"}
    (d / "result.json").write_text("{not json")
    rec = rescore.regression_record(d, _tasks())
    assert rec["status"] == "crash" and rec["error"].startswith("JSONDecodeError")


def test_the_diff_names_every_moved_field_and_ignores_the_scorer_stamp():
    base = {"status": "rescored", "verdict": {"passed": True, "metrics": {
        "bugs_found": ["a"], "false_reports": 0, "scorer_version": 9, "reports": []}}}
    same_but_newer_scorer = json.loads(json.dumps(base))
    same_but_newer_scorer["verdict"]["metrics"]["scorer_version"] = 10
    assert rescore.regression_diff(base, same_but_newer_scorer) == []
    assert rescore.regression_diff(base, same_but_newer_scorer, ignore=()) == [
        ("verdict.metrics.scorer_version", 9, 10)]

    moved = json.loads(json.dumps(base))
    moved["verdict"]["passed"] = False
    moved["verdict"]["metrics"]["bugs_found"] = []
    moved["verdict"]["metrics"]["false_reports"] = 0.0         # a type change is a change
    moved["verdict"]["metrics"]["new_field"] = 1
    assert rescore.regression_diff(base, moved) == [         # sorted by path
        ("verdict.metrics.bugs_found", "<absent>", []),
        ("verdict.metrics.bugs_found[0]", "a", "<absent>"),
        ("verdict.metrics.false_reports", 0, 0.0),
        ("verdict.metrics.new_field", "<absent>", 1),
        ("verdict.passed", True, False),
    ]


def _lab_download(root: Path) -> Path:
    """One experiment as the lab read API gives it: units.json + the unit's qgb tree."""
    src = root / "exp"
    unit = "11111111-2222-3333-4444-555555555555"
    ep = _episode(src / unit / "qgb" / "runs")
    ep.rename(ep.parent / "2026-12-01T00-00-00Z_case-1_a_m_mcp_trial-1_ep-0123456789ab")
    (src / "units.json").write_text(json.dumps([
        {"id": unit, "experiment_id": "exp-1", "unit_key": "app/case-1~clean/arm/t1",
         "arm": "arm", "status": "done", "provenance": {"harness_version": "1.0"}},
        {"id": "99999999-2222-3333-4444-555555555555", "experiment_id": "exp-1",
         "unit_key": "app/case-1~seeded/arm/t1", "status": "infra_failure"},
    ]))
    return src


def test_build_baseline_and_diff(tmp_path, monkeypatch, capsys):
    mod = _load_script()
    monkeypatch.setattr(mod, "_TASKS", _tasks())
    src = _lab_download(tmp_path)
    s = tmp_path / "set"

    # The same experiment given twice is one episode.
    assert mod.main(["build", "--out", str(s), str(src), str(src)]) == 0
    manifest = json.loads((s / "manifest.json").read_text())
    assert manifest["episodes"] == 1
    assert manifest["skipped_units"] == {"not_done": 2, "no_episode": 0, "duplicate": 1}
    row = json.loads((s / "manifest.jsonl").read_text())
    assert row["episode_id"] == "ep-0123456789ab"
    assert (row["case"], row["build"], row["harness"], row["model"]) == ("case-1", "clean", "a", "m")
    assert row["experiment_id"] == "exp-1" and row["harness_version"] == "1.0"
    assert (s / row["path"] / "agent" / "transcript.txt").is_file()

    assert mod.main(["baseline", str(s), "--jobs", "1"]) == 0
    first = (s / "baseline.jsonl").read_text()
    with pytest.raises(SystemExit):                       # never overwritten by accident
        mod.main(["baseline", str(s), "--jobs", "1"])
    assert mod.main(["baseline", str(s), "--jobs", "1", "--force"]) == 0
    assert (s / "baseline.jsonl").read_text() == first    # rescoring twice: identical

    capsys.readouterr()
    assert mod.main(["diff", str(s), "--jobs", "1"]) == 0
    assert "0 with differences; 0 differing fields" in capsys.readouterr().out

    # Any moved verdict field fails the diff and is printed.
    rec = json.loads(first)
    rec["verdict"]["metrics"]["false_reports"] = 3
    (s / "baseline.jsonl").write_text(json.dumps(rec) + "\n")
    assert mod.main(["diff", str(s), "--jobs", "1"]) == 1
    out = capsys.readouterr().out
    assert "ep-0123456789ab  verdict.metrics.false_reports: 3 -> 0" in out

    # So does a changed corpus stamp.
    (s / "baseline.jsonl").write_text(first)
    meta = json.loads((s / "baseline.json").read_text())
    meta["corpus_version"] = "000000000000"
    (s / "baseline.json").write_text(json.dumps(meta))
    assert mod.main(["diff", str(s), "--jobs", "1"]) == 1
    assert "STAMP corpus_version: 000000000000 ->" in capsys.readouterr().out


def test_build_takes_excluded_units_only_when_asked_and_prints_what_offline_kept(
        tmp_path, monkeypatch, capsys):
    """A contaminated lab unit is `excluded`, so a done-only set can never show an un-void
    (QUA-3893). `--statuses` takes it; `baseline` says where each workspace came from."""
    mod = _load_script()
    monkeypatch.setattr(mod, "_TASKS", _tasks())
    src = _lab_download(tmp_path)
    units = json.loads((src / "units.json").read_text())
    units[0]["status"] = "excluded"
    (src / "units.json").write_text(json.dumps(units))
    (res,) = src.glob("*/qgb/runs/*/*/result.json")
    result = json.loads(res.read_text())
    result["artifact_dir"] = f"{res.parent.parent.name}/{res.parent.name}"
    res.write_text(json.dumps(result))
    assert mod.main(["build", "--out", str(tmp_path / "a"), str(src)]) == 0
    assert json.loads((tmp_path / "a" / "manifest.json").read_text())["episodes"] == 0
    s = tmp_path / "b"
    assert mod.main(["build", "--out", str(s), "--statuses", "done,excluded", str(src)]) == 0
    assert json.loads((s / "manifest.json").read_text())["episodes"] == 1
    capsys.readouterr()
    assert mod.main(["baseline", str(s), "--jobs", "1", "--runs-root", "/work/runs"]) == 0
    out = capsys.readouterr().out
    assert "workspace path from runs_root_hint 1" in out
    assert "not faithful: disk:" in out
