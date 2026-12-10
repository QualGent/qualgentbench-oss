"""Episode-record contract v1 (QUA-3824): the schemas are valid, the two hand-written
example records validate, every cross-file rule rejects what it should, and the doc
names every field the schemas define."""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from qualgentbench import episode_record as er
from qualgentbench.episode_record.__main__ import main as cli_main

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "docs" / "examples" / "episode-record"
DOC = ROOT / "docs" / "episode-record.md"
JOURNEY = EXAMPLES / "journey-seeded"
EXPLORATION = EXAMPLES / "exploration-seeded"


@pytest.mark.parametrize("name", er.SCHEMA_NAMES)
def test_every_schema_is_a_valid_draft_2020_12_schema(name):
    Draft202012Validator.check_schema(er.load_schema(name))


@pytest.mark.parametrize("folder", [JOURNEY, EXPLORATION], ids=lambda p: p.name)
def test_hand_written_examples_validate(folder):
    assert er.validate_record(folder) == []


def test_row_identity_reads_one_field_from_each_of_three_files():
    assert er.row_identity(JOURNEY) == ("claude-code", "claude-sonnet-5-5", "mcp")
    assert er.row_identity(EXPLORATION) == ("qa-agent", "none", "mcp")


def test_the_validator_imports_nothing_else_from_the_package():
    """A scorer, a translator or an outside harness can validate without importing an
    adapter or a transcript parser (plan section 3.2)."""
    for path in (er.SCHEMA_DIR.parent / "__init__.py", er.SCHEMA_DIR.parent / "__main__.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level:
                assert node.level == 1 and node.module is None, f"{path.name} imports {node.module}"
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("qualgentbench"), f"{path.name} imports {node.module}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("qualgentbench"), f"{path.name} imports {alias.name}"


def _schema_property_names(schema: dict) -> set[str]:
    names: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in (node.get("properties") or {}).items():
                names.add(key)
                walk(value)
            for key, value in node.items():
                if key != "properties":
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(schema)
    return names


def test_the_doc_names_every_field_and_every_file():
    """The doc and the schemas are one contract: a field added to a schema without a
    word in the doc fails here."""
    text = DOC.read_text()
    missing = sorted(n for s in er.SCHEMA_NAMES for n in _schema_property_names(er.load_schema(s))
                     if f"`{n}`" not in text)
    assert missing == []
    for name in er.BENCH_FILES + er.ADAPTER_FILES + er.OPTIONAL_FILES:
        assert f"`{name}`" in text


# ── negative cases: copy an example, break one thing, expect the named error ──

@pytest.fixture
def journey(tmp_path) -> Path:
    return Path(shutil.copytree(JOURNEY, tmp_path / "journey"))


@pytest.fixture
def exploration(tmp_path) -> Path:
    return Path(shutil.copytree(EXPLORATION, tmp_path / "exploration"))


def _edit(folder: Path, name: str, fn) -> None:
    path = folder / name
    doc = json.loads(path.read_text())
    fn(doc)
    path.write_text(json.dumps(doc))


def _events(folder: Path) -> list[dict]:
    return [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]


def _write_events(folder: Path, events: list[dict]) -> None:
    (folder / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


def _has(errors: list[str], *needles: str) -> bool:
    return any(all(n in e for n in needles) for e in errors)


def test_a_missing_required_file_is_an_error_and_tests_json_is_optional(journey):
    (journey / "usage.json").unlink()
    assert _has(er.validate_record(journey), "usage.json: missing")
    assert not (journey / "tests.json").exists()


def test_an_unknown_field_is_refused(journey):
    _edit(journey, "report.json", lambda d: d["bugs"][0].update(tool_name="mobile_tap"))
    assert _has(er.validate_record(journey), "report.json", "Additional properties")


def _closed_objects(node, path=""):
    """Every schema object that refuses unknown fields (`additionalProperties: false`)."""
    if isinstance(node, dict):
        if node.get("additionalProperties") is False and isinstance(node.get("properties"), dict):
            yield path or "/", node
        for key, value in node.items():
            yield from _closed_objects(value, f"{path}/{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _closed_objects(value, f"{path}/{i}")


@pytest.mark.parametrize("name", er.SCHEMA_NAMES)
def test_every_closed_object_accepts_extensions(name):
    """The doc says every object in every file may carry `extensions`; the bench files
    (episode.json, device_facts.json) and the nested objects once refused it (found by
    the QUA-3849 translator, fixed in QUA-3825)."""
    refusing = [p for p, obj in _closed_objects(er.load_schema(name))
                if "extensions" not in obj["properties"]]
    assert refusing == []


def test_extensions_validate_in_the_bench_files(journey):
    ext = {"extensions": {"note": "private"}}
    _edit(journey, "episode.json", lambda d: (d.update(ext), d["stop"].update(ext),
                                              d["gates"].update(ext), d["app"].update(ext)))
    _edit(journey, "device_facts.json", lambda d: (d.update(ext), d["staging"].update(ext),
                                                   d["oracle"].update(ext)))
    _edit(journey, "capabilities.json", lambda d: d["harness"]["pin"].update(ext))
    assert er.validate_record(journey) == []
    _edit(journey, "episode.json", lambda d: d["stop"].update(other=1))
    assert _has(er.validate_record(journey), "episode.json", "Additional properties")


def test_location_needs_a_symptom_and_symptom_is_a_closed_list(journey):
    _edit(journey, "report.json", lambda d: d["bugs"][0].pop("symptom"))
    assert _has(er.validate_record(journey), "report.json", "location", "symptom")
    _edit(journey, "report.json", lambda d: d["bugs"][0].update(symptom="slow"))
    assert _has(er.validate_record(journey), "bugs/0/symptom")


def test_evidence_refs_must_resolve(journey):
    _edit(journey, "report.json", lambda d: d["bugs"][0].update(evidence_refs=["e99"]))
    assert _has(er.validate_record(journey), "evidence_refs 'e99'")


def test_verdict_must_agree_with_the_track(journey, exploration):
    _edit(journey, "report.json", lambda d: d.update(verdict="not_applicable"))
    assert _has(er.validate_record(journey), "not_applicable is for exploration")
    _edit(exploration, "report.json", lambda d: d.update(verdict="pass"))
    assert _has(er.validate_record(exploration), "must be not_applicable")


def test_source_none_and_result_line_carry_no_bugs(journey):
    _edit(journey, "report.json", lambda d: d.update(source="result_line"))
    assert _has(er.validate_record(journey), "result_line carries a verdict only")
    _edit(journey, "report.json", lambda d: d.update(source="none"))
    assert _has(er.validate_record(journey), "source none requires")


def test_seq_must_count_lines_and_ids_must_be_unique(journey):
    events = _events(journey)
    events[3]["seq"] = 7
    events[4]["id"] = events[2]["id"]
    _write_events(journey, events)
    errors = er.validate_record(journey)
    assert _has(errors, "events.jsonl:4", "expected 3")
    assert _has(errors, "events.jsonl:5", "duplicate event id")


def test_time_never_goes_backwards(journey):
    events = _events(journey)
    events[5]["t"] = 1.0
    _write_events(journey, events)
    assert _has(er.validate_record(journey), "events.jsonl:6", "earlier than")


def test_observation_rules(journey):
    events = _events(journey)
    events[2]["text"] = ""                      # a text observation must carry text
    events[7].pop("file")                       # a screenshot needs its file
    events[9]["action_id"] = "e2"               # action_id must name an action
    _write_events(journey, events)
    errors = er.validate_record(journey)
    assert _has(errors, "events.jsonl:3")
    assert _has(errors, "events.jsonl:8", "file")
    assert _has(errors, "events.jsonl:10", "not an earlier action event")


def test_a_screenshot_file_must_exist_inside_the_record(journey):
    (journey / "files" / "step-0007.png").unlink()
    assert _has(er.validate_record(journey), "does not exist")
    events = _events(journey)
    events[7]["file"] = "files/../../outside.png"
    _write_events(journey, events)
    assert _has(er.validate_record(journey), "outside the record folder")


def test_a_read_is_never_an_action_kind(journey):
    events = _events(journey)
    events[1]["kind"] = "observe"
    _write_events(journey, events)
    assert _has(er.validate_record(journey), "events.jsonl:2")


def test_capability_levels_the_events_contradict(journey):
    _edit(journey, "capabilities.json", lambda d: d.update(observations="none", actions="none"))
    errors = er.validate_record(journey)
    assert _has(errors, "observations none")
    assert _has(errors, "actions none")


def test_budget_and_contamination_gates_follow_the_capabilities(journey):
    _edit(journey, "capabilities.json", lambda d: d.update(budget="wall_clock_only", isolation="declared"))
    errors = er.validate_record(journey)
    assert _has(errors, "gates/budget must be not_enforced")
    assert _has(errors, "gates/contamination can only be not_checkable")


def test_build_and_active_defects_agree(journey):
    _edit(journey, "episode.json", lambda d: d.update(build="clean"))
    assert _has(er.validate_record(journey), "episode.json: active_defects")
    _edit(journey, "episode.json", lambda d: d.update(active_defects=[]))
    assert er.validate_record(journey) == []


def test_journey_needs_a_case_and_exploration_has_none(journey, exploration):
    _edit(journey, "episode.json", lambda d: d.update(case_id=None))
    assert _has(er.validate_record(journey), "episode.json: case_id")
    _edit(exploration, "episode.json", lambda d: d.update(case_id="shop-checkout-total"))
    assert _has(er.validate_record(exploration), "episode.json: case_id")


def test_an_agent_that_never_launched_has_no_after_run_facts(journey):
    _edit(journey, "device_facts.json", lambda d: d.update(agent_launched=False))
    errors = er.validate_record(journey)
    assert _has(errors, "device_facts.json: oracle/result")
    assert _has(errors, "stop/exit_code must be null")
    assert _has(errors, "cost_source must be not_launched")


def test_staging_failure_needs_a_reason_and_means_no_launch(journey):
    _edit(journey, "device_facts.json", lambda d: d.update(staging={"status": "failed", "detail": ""}))
    errors = er.validate_record(journey)
    assert _has(errors, "device_facts.json: staging/detail")
    assert _has(errors, "staging failed, so the agent cannot have been launched")


def test_unmeasured_cost_is_null_never_zero(journey):
    _edit(journey, "usage.json", lambda d: d.update(cost_source="unavailable"))
    assert _has(er.validate_record(journey), "usage.json: cost_usd")
    _edit(journey, "usage.json", lambda d: d.update(cost_usd=None))
    assert er.validate_record(journey) == []


def test_uncounted_steps_are_null(journey):
    _edit(journey, "usage.json", lambda d: d.update(steps_source="none"))
    assert _has(er.validate_record(journey), "usage.json: steps")


def test_tests_json_references_must_resolve(exploration):
    _edit(exploration, "tests.json", lambda d: d["tests"][1].update(recorded_actions=["a2", "o1"], finding="F9"))
    errors = er.validate_record(exploration)
    assert _has(errors, "recorded_actions 'o1'")
    assert _has(errors, "finding 'F9'")
    _edit(exploration, "report.json", lambda d: d["bugs"][0].update(source_test="T9"))
    assert _has(er.validate_record(exploration), "source_test 'T9'")


def test_pin_value_matches_its_kind(exploration):
    _edit(exploration, "capabilities.json", lambda d: d["harness"]["pin"].update(value="abc123"))
    assert _has(er.validate_record(exploration), "capabilities.json: harness/pin/value")


def test_cli_exit_codes(journey, capsys):
    assert cli_main([str(JOURNEY), str(EXPLORATION)]) == 0
    (journey / "report.json").write_text("{not json")
    assert cli_main([str(journey)]) == 1
    assert "invalid JSON" in capsys.readouterr().out
    assert cli_main([]) == 2
