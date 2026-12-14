"""The QA Agent's translator (QUA-3848).

The fixtures in tests/fixtures/qa_agent_run/ were written by qa-harness's own writers
(`make_fixture.py`: notebook.store.Notebook with a notebook.recorder.Recorder), one clean
and one seeded run of fossify-contacts. The seeded folder also carries the two files the
notebook does not write itself: `calls.jsonl` (the recorder's calls; an assumption until
QUA-3847) and `usage.json` (hosted/session.py). Every record the translator writes must
validate."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from qualgentbench.adapters import qa_agent
from qualgentbench.episode_record import row_identity, validate_record

FIX = Path(__file__).parent / "fixtures" / "qa_agent_run"
PKG = "org.fossify.contacts.debug"
DEFECT = "empty-group-count-crash"


def _record(tmp_path: Path, which: str, defects: list[str], *, run: Path | None = None,
            limit: float | None = 1800) -> tuple[Path, qa_agent.Translation]:
    rec = tmp_path / which / "record"
    tr = qa_agent.translate(run or FIX / which, rec, wall_time_s=1790.5, time_limit_s=limit)
    qa_agent.write_bench_files(
        rec,
        qa_agent.episode_doc(episode_id="ep-0123456789ab", app_id="fossify-contacts",
                             package=PKG, active_defects=defects,
                             configuration="s1" if defects else None,
                             corpus_version="0123456789ab", brief_version=1,
                             time_limit_s=1800, exit_code=0, timed_out=False, condition="mcp"),
        qa_agent.device_facts_doc(launched=True, fired=list(defects), app_crash_count=0,
                                  app_crashes=None, ended_in_package=PKG, package=PKG),
        flags_check={"ok": True, "problems": [], "notes": []},
    )
    return rec, tr


def _events(rec: Path) -> list[dict]:
    return [json.loads(x) for x in (rec / "events.jsonl").read_text().splitlines()]


def _json(rec: Path, name: str) -> dict:
    return json.loads((rec / name).read_text())


@pytest.mark.parametrize("which,defects", [("clean", []), ("seeded", [DEFECT])])
def test_a_clean_and_a_seeded_run_translate_and_validate(tmp_path, which, defects):
    rec, tr = _record(tmp_path, which, defects)
    assert validate_record(rec) == []
    assert tr.missing == [] and tr.problems == []
    assert row_identity(rec) == ("qa-agent", "none", "mcp")


def test_levels_follow_whether_the_device_calls_were_kept(tmp_path):
    clean, _ = _record(tmp_path, "clean", [])
    seeded, _ = _record(tmp_path, "seeded", [DEFECT])
    assert {k: _json(clean, "capabilities.json")[k] for k in ("observations", "actions")} == \
        {"observations": "none", "actions": "none"}
    assert {k: _json(seeded, "capabilities.json")[k] for k in ("observations", "actions")} == \
        {"observations": "partial", "actions": "none"}
    # with no calls kept, the only observations are screenshots
    assert {e["source"] for e in _events(clean) if e["type"] == "observation"} == {"screenshot"}
    for rec in (clean, seeded):
        assert not [e for e in _events(rec) if e["type"] == "action"]
        caps = _json(rec, "capabilities.json")
        assert caps["isolation"] == "declared" and caps["budget"] == "wall_clock_only"


def test_only_the_final_filed_bugs_are_kept(tmp_path):
    rec, _ = _record(tmp_path, "seeded", [DEFECT])
    report = _json(rec, "report.json")
    [bug] = report["bugs"]                       # F2 was rejected by the QA Agent's own check
    assert report["extensions"]["left_out_by_own_check"] == 1
    assert bug["id"] == "B1" and bug["confirmed"] is True
    assert bug["title"] == "Groups list is empty"
    assert bug["observed"] == 'The Groups tab shows "No items found"'
    assert bug["expected"] == "The group Family is listed"
    assert bug["description"] == 'Groups list is empty: The Groups tab shows "No items found"'
    assert bug["repro_steps"] == ['Tap "Groups"']
    assert bug["screen"] == "Groups" and bug["severity"] == "blocks_core"
    assert "symptom" not in bug                  # the QA Agent gives none; never invented


def test_an_unchecked_bug_has_no_confirmation(tmp_path):
    rec, _ = _record(tmp_path, "clean", [])
    bugs = _json(rec, "report.json")["bugs"]
    assert [b["confirmed"] for b in bugs] == [None, None]     # seen once, never checked


def test_a_bug_points_at_the_screen_it_quotes_and_its_screenshot(tmp_path):
    rec, _ = _record(tmp_path, "seeded", [DEFECT])
    by_id = {e["id"]: e for e in _events(rec)}
    [bug] = _json(rec, "report.json")["bugs"]
    seen, shot = (by_id[r] for r in bug["evidence_refs"])
    assert seen["type"] == "observation" and seen["source"] == "screen"
    assert "No items found" in seen["text"]
    assert shot["source"] == "screenshot" and (rec / shot["file"]).is_file()
    assert seen["t"] <= bug["extensions"]["saved_s"]


def test_device_calls_split_into_observations_echoes_and_refusals(tmp_path):
    rec, _ = _record(tmp_path, "seeded", [DEFECT])
    events = _events(rec)
    assert [e["seq"] for e in events] == list(range(len(events)))
    ts = [e["t"] for e in events if "t" in e]
    assert ts == sorted(ts)
    calls = {e["extensions"]["n"]: e for e in events if "n" in e.get("extensions", {})}
    assert calls[0]["type"] == "note" and calls[0]["origin"] == "device_echo"     # Launched <pkg>
    assert calls[5]["origin"] == "device_echo" and "555 0199" in calls[5]["text"]  # typed text
    assert calls[9]["origin"] == "device_refusal"                                 # not found
    assert calls[10]["type"] == "observation" and calls[10]["source"] == "log"
    assert calls[2]["type"] == "observation" and calls[2]["source"] == "screen"
    # typing a string never grounds it: no observation carries the typed value before Save
    typed_at = calls[5]["seq"]
    assert not [e for e in events if e["type"] == "observation" and e["seq"] <= typed_at
                and "555 0199" in e["text"]]


def test_tests_keep_the_suite_without_the_bugs_own_tests(tmp_path):
    rec, _ = _record(tmp_path, "seeded", [DEFECT])
    tests = _json(rec, "tests.json")["tests"]
    [t] = tests                     # T2 is F1's own test; T3 was saved after the deadline
    assert t["id"] == "T1" and t["verdict"] == "passed" and t["area"] == "Contacts"
    assert t["check"] == 'the contact shows "555 0199" under "Phone"'
    assert t["steps"][0] == {"text": "Alice Example is a contact", "role": "setup"}
    assert t["steps"][1:] == [{"text": 'Tap "Alice Example"', "role": "act"},
                              {"text": 'Tap "Edit"', "role": "act"},
                              {"text": 'Tap "Phone"', "role": "act"},
                              {"text": 'Type "555 0199"', "role": "act"},
                              {"text": 'Tap "Save"', "role": "act"}]
    assert "recorded_actions" not in t           # actions: none
    assert _json(rec, "report.json")["extensions"]["bug_tests_left_out"] == 1


def test_the_deadline_drops_late_work_and_says_so(tmp_path):
    rec, tr = _record(tmp_path, "seeded", [DEFECT])
    assert tr.cut == {"events": 5, "bugs": 0, "tests": 1}
    events = _events(rec)
    assert all(e.get("t", 0) <= 1800 for e in events)
    assert events[-1]["text"] == "5 events after the 1800 s deadline were dropped"
    assert not (rec / "files" / "evidence" / "F1-2.jpg").exists()
    # with no deadline, nothing is cut
    rec2, tr2 = _record(tmp_path / "nolimit", "seeded", [DEFECT], limit=None)
    assert tr2.cut == {"events": 0, "bugs": 0, "tests": 0}
    assert [t["title"] for t in _json(rec2, "tests.json")["tests"]] == [
        "Add a phone number to a contact", "Open Favorites"]
    assert validate_record(rec2) == []


def test_platform_tags_and_the_run_tag_are_resolved(tmp_path):
    run = tmp_path / "run"
    shutil.copytree(FIX / "clean", run)
    tests = json.loads((run / "tests.json").read_text())
    tests[0]["steps"] = ['Tap "Alice Example"', '[iOS only] Tap "Allow"',
                         '[Android only] Tap "Edit"', 'Type "{tag} note"', 'Tap "Save"']
    tests[0]["actions"] = None                   # an imported suite: sentences only
    tests[0]["check"] = 'the note "{tag} note" is shown'
    (run / "tests.json").write_text(json.dumps(tests))
    rec, _ = _record(tmp_path, "x", [], run=run)
    t = _json(rec, "tests.json")["tests"][0]
    assert [s["text"] for s in t["steps"][1:]] == [
        'Tap "Alice Example"', 'Tap "Edit"', f'Type "{qa_agent.TAG_WORD} note"', 'Tap "Save"']
    assert all("role" not in s for s in t["steps"][1:])
    assert t["check"] == f'the note "{qa_agent.TAG_WORD} note" is shown'
    assert t["extensions"]["other_platform_steps"] == 1
    assert validate_record(rec) == []


def test_usage_lists_every_model_with_cache_reads_counted_as_input(tmp_path):
    rec, _ = _record(tmp_path, "seeded", [DEFECT])
    usage = _json(rec, "usage.json")
    assert usage["model"] == "none" and usage["steps_source"] == "none"
    assert usage["input_tokens"] == 700_000 and usage["cached_input_tokens"] == 280_000
    assert usage["output_tokens"] == 30_000
    assert [m["id"] for m in usage["models"]] == [
        "fireworks/accounts/fireworks/models/deepseek-v4p1-flash",
        "fireworks/accounts/fireworks/models/glm-5p3-flash"]
    assert usage["cost_source"] == "estimated"
    assert usage["cost_usd"] == pytest.approx(sum(m["cost_usd"] for m in usage["models"]))
    assert usage["wall_time_s"] == 1790.5


def test_no_usage_file_means_cost_unavailable(tmp_path):
    rec, _ = _record(tmp_path, "clean", [])
    usage = _json(rec, "usage.json")
    assert usage["cost_usd"] is None and usage["cost_source"] == "unavailable"


def test_an_unpriced_model_leaves_the_cost_unmeasured(tmp_path):
    run = tmp_path / "run"
    shutil.copytree(FIX / "seeded", run)
    doc = json.loads((run / "usage.json").read_text())
    doc["models"]["fireworks/accounts/fireworks/models/not-a-priced-model"] = {
        "sessions": 1, "input_tokens": 10, "cache_read_tokens": 0, "output_tokens": 1}
    (run / "usage.json").write_text(json.dumps(doc))
    rec, _ = _record(tmp_path, "x", [DEFECT], run=run)
    usage = _json(rec, "usage.json")
    assert usage["cost_source"] == "unpriced" and usage["cost_usd"] is None
    assert validate_record(rec) == []


def test_a_run_cut_short_translates_what_it_has(tmp_path):
    run = tmp_path / "run"
    shutil.copytree(FIX / "seeded", run)
    for f in ("tests.json", "findings.json", "calls.jsonl", "usage.json"):
        (run / f).unlink()
    rec, tr = _record(tmp_path, "x", [], run=run)
    assert validate_record(rec) == []
    assert tr.missing == ["tests.json", "findings.json"]
    assert _json(rec, "report.json")["bugs"] == [] and _json(rec, "tests.json")["tests"] == []


def test_an_unreadable_file_is_a_parse_error_not_a_crash(tmp_path):
    run = tmp_path / "run"
    shutil.copytree(FIX / "clean", run)
    (run / "findings.json").write_text("{not json")
    rec, tr = _record(tmp_path, "x", [], run=run)
    assert tr.problems and "findings.json" in tr.problems[0]
    assert _json(rec, "report.json")["parse_errors"] == tr.problems
    assert validate_record(rec) == []


def test_the_qa_agent_is_not_a_journey_adapter():
    from qualgentbench import adapters

    assert "qa-agent" not in adapters.REGISTRY and "qa_agent" not in adapters.REGISTRY
