"""The movement report (QUA-3835): board rates and ranks old and new from records files,
every moved verdict at the step that moved it, rank changes explained, held-out cases
never named by default, and the adjudicated column from saved answers only."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod               # a dataclass needs its module registered
    spec.loader.exec_module(mod)
    return mod


mr = _load("movement_report")

HELDOUT_CASE = "secret-app-case"


def _metrics(version, found=(), present=(), false_reports=0, heldout=False, **extra):
    return {"version": version, "bugs_present": list(present), "bugs_found": list(found),
            "false_reports": false_reports, "completed": True, "heldout": heldout,
            "app_id": "app", "defects": {b: None for b in present},
            "known_behaviour_reports": 0, "consequence_reports": 0, **extra}


def _rec(eid, m):
    return {"episode_id": eid, "status": "rescored", "verdict": {"passed": True, "metrics": m}}


def _write(path: Path, rows):
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))


def _set(tmp_path):
    """Two public rows (model a ahead of model b on false alarms) and one held-out
    episode. In the new step model a gains a false alarm and falls behind b."""
    man, old, new = [], [], []

    def ep(eid, model, version, m_old, m_new, heldout=False, case="case-one"):
        man.append({"episode_id": eid, "harness": "h", "model": model, "condition": "mcp",
                    "task_type": "journey_case", "task_id": f"{case}~{version}",
                    "heldout": heldout, "brief_version": 4})
        old.append(_rec(eid, m_old))
        new.append(_rec(eid, m_new))

    for i in range(4):
        ep(f"ep-a-clean-{i}", "model-a", "clean", _metrics("clean"),
           _metrics("clean", false_reports=1) if i < 2 else _metrics("clean"))
        ep(f"ep-b-clean-{i}", "model-b", "clean",
           _metrics("clean", false_reports=1) if i == 0 else _metrics("clean"),
           _metrics("clean", false_reports=1) if i == 0 else _metrics("clean"))
        ep(f"ep-a-seeded-{i}", "model-a", "seeded", _metrics("seeded", ["d"], ["d"]),
           _metrics("seeded", ["d"], ["d"]))
        ep(f"ep-b-seeded-{i}", "model-b", "seeded", _metrics("seeded", ["d"], ["d"]),
           _metrics("seeded", ["d"], ["d"]))
    # A diagnostic-only change and a held-out move.
    old[-1]["verdict"]["metrics"]["oracle"] = {"ok": True}
    new[-1]["verdict"]["metrics"]["oracle"] = {"ok": False}
    ep("ep-held", "model-a", "seeded", _metrics("seeded", [], ["x"], 1, heldout=True),
       _metrics("seeded", ["x"], ["x"], 0, heldout=True), heldout=True, case=HELDOUT_CASE)
    d = tmp_path / "set"
    d.mkdir()
    _write(d / "manifest.jsonl", man)
    _write(d / "baseline.jsonl", old)
    _write(tmp_path / "new.jsonl", new)
    return d, tmp_path / "new.jsonl"


def test_board_rates_and_ranks_old_and_new(tmp_path):
    d, new = _set(tmp_path)
    _, data = mr.report(d, [("baseline", d / "baseline.jsonl"), ("step", new)])
    rows = {tuple(r["row"][:2]): r for r in data["rows"] if not r["heldout"]}
    a, b = rows[("h", "model-a")], rows[("h", "model-b")]
    assert (a["rank_old"], a["rank_new"]) == (1, 2)
    assert (b["rank_old"], b["rank_new"]) == (2, 1)
    assert a["false_alarm_old"]["k"] == 0 and a["false_alarm_new"]["k"] == 2
    assert a["false_alarm_new"]["n"] == 4 and a["catch_new"] == {"k": 4, "n": 4, "p": 1.0,
                                                                 "ci": a["catch_new"]["ci"]}
    # 2/4 lies above the old 0/4 interval [0, 49%]; b did not move at all.
    assert a["false_alarm_outside_ci"] is True
    assert b["false_alarm_outside_ci"] is False and b["catch_outside_ci"] is False
    assert data["totals"] == {"episodes": 17, "old_rescored": 17, "new_rescored": 17}


def test_every_rank_change_is_explained_by_a_listed_move(tmp_path):
    d, new = _set(tmp_path)
    _, data = mr.report(d, [("baseline", d / "baseline.jsonl"), ("step", new)])
    assert len(data["rank_changes"]) == 2
    assert all(r["explained"] for r in data["rank_changes"])
    moved = {m["episode_id"]: m for m in data["moves"]}
    assert moved["ep-a-clean-0"]["what"] == "false report added"
    assert moved["ep-a-clean-0"]["step"] == "step"


def test_a_diagnostic_only_change_is_listed_apart(tmp_path):
    d, new = _set(tmp_path)
    md, data = mr.report(d, [("baseline", d / "baseline.jsonl"), ("step", new)])
    diag = [m for m in data["moves"] if not m["fields"]]
    assert [m["episode_id"] for m in diag] == ["ep-b-seeded-3"]
    assert diag[0]["diagnostic"] == ["verdict.metrics.oracle.ok"]
    assert "1 diagnostic-only" in md


def test_a_move_is_attributed_to_the_step_that_made_it(tmp_path):
    d, new = _set(tmp_path)
    # The middle step equals the new file, so the last step moves nothing.
    _, data = mr.report(d, [("baseline", d / "baseline.jsonl"), ("first", new), ("second", new)])
    assert {m["step"] for m in data["moves"]} == {"first"}


def test_heldout_cases_and_values_are_not_named_by_default(tmp_path):
    d, new = _set(tmp_path)
    md, data = mr.report(d, [("baseline", d / "baseline.jsonl"), ("step", new)])
    assert HELDOUT_CASE not in md and HELDOUT_CASE not in json.dumps(data)
    assert "ep-held" in md and mr.HELDOUT_REDACTED in md
    md2, _ = mr.report(d, [("baseline", d / "baseline.jsonl"), ("step", new)], show_heldout=True)
    assert HELDOUT_CASE in md2


def test_the_adjudicated_column_reads_saved_answers_only(tmp_path, monkeypatch):
    d, new = _set(tmp_path)
    calls = []

    def fake_adjudicated(manifest, records, cache_path):
        calls.append(cache_path)
        m = dict(mr.metrics_of(records["ep-a-clean-0"]))
        m["adjudicated"] = {"bugs_found": [], "false_reports": 0, "completed": True,
                            "questions": 1, "not_decided": 0, "split": 0, "model": "m",
                            "pin_sha256": "0" * 64}
        return {"ep-a-clean-0": m}, {"questions": 1, "answered": 1, "unanswered": 0,
                                     "episodes_asked": 1, "pin_sha256": "0" * 12, "model": "m"}

    monkeypatch.setattr(mr, "adjudicated_metrics", fake_adjudicated)
    md, data = mr.report(d, [("baseline", d / "baseline.jsonl"), ("step", new)],
                         adjudicator_cache=tmp_path / "cache.json")
    a = next(r for r in data["rows"] if r["row"][1] == "model-a" and not r["heldout"])
    assert a["false_alarm_new"]["k"] == 2                    # rules only: still the key
    assert a["adjudicated"]["false_alarm"]["k"] == 1
    assert a["rank_new"] == 2
    assert a["adjudicated"]["rank"] in (1, 2)                # shown beside, never the key
    assert "Rules only beside rules plus adjudicator" in md and calls


def test_the_regression_set_command_writes_the_report(tmp_path):
    d, new = _set(tmp_path)
    rs = _load("regression_set")
    out, js = tmp_path / "report.md", tmp_path / "report.json"
    assert rs.main(["movement", str(d), "--step", f"step={new}", "--out", str(out),
                    "--json", str(js)]) == 0
    assert out.read_text().startswith("# Movement report")
    assert json.loads(js.read_text())["rank_changes"]
