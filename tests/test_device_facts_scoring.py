"""QUA-3828: a harness that declares `observations: none` or `partial` is scored with the
bench's own device measurements where its record cannot carry device text, and a board
row whose grounding was not checked is shown and never ranked (plan section 3.4,
decision 11). Under `observations: full` nothing changes."""

from __future__ import annotations

import pytest

from qualgentbench import journey
from qualgentbench.episode_record import EpisodeRecord

from test_journey import _board_arm, _spec, _task

DIALOG = ["App keeps stopping", "keeps stopping"]


def _death_spec(version: str = "seeded") -> dict:
    """A death case: a functional blocking bug whose oracle carries a `crash:` gate, so
    its quotable evidence is the signature (`crash_texts`) and the platform's dialog
    (`echo_texts`, which needs grounding)."""
    spec = _spec(version, ["delete-bug"])
    spec["oracle"] = {"mode": "db", "expect": {"db": "select 1", "crash": "IllegalState"},
                      "evidence": [], "gate": {"crash": "IllegalStateException"}}
    spec["blocking_texts"] = []
    spec["crash_texts"] = ["IllegalStateException"]
    spec["echo_texts"] = list(DIALOG)
    spec["absence_texts"] = []
    return spec


def _record(level: str, *, events=None, facts=None, verdict="fail", bugs=None,
            build="seeded", active=("delete-bug",), steps=None) -> EpisodeRecord:
    episode = {"build": build, "active_defects": list(active) if build == "seeded" else [],
               "stop": {"exit_code": 0, "truncated": False, "timed_out": False},
               "gates": {"contamination": "clean", "budget": "within"}}
    usage = ({"steps": steps, "steps_source": "bench_meter"} if steps is not None
             else {"steps": None, "steps_source": "none"})
    return EpisodeRecord(
        episode=episode,
        device_facts={"staging": {"status": "ok"}, "agent_launched": True,
                      "oracle": {"result": "holds", "detail": ""}, "fired": [],
                      "app_crash_count": 0, "ended_in_package": "com.example", "off_app": False,
                      **(facts or {})},
        report={"verdict": verdict, "source": "findings_file", "bugs": bugs or []},
        events=list(events if events is not None else [{"type": "observation", "source": "screenshot"}]),
        usage=usage,
        capabilities={"observations": level, "actions": "full", "isolation": "enforced",
                      "budget": "enforced"})


DIALOG_REPORT = [{"observed": "App keeps stopping", "expected": "the item is removed",
                  "description": "a dialog came up when I tapped the button"}]
MEASURED = {"fired": ["delete-bug"], "app_crash_count": 1}


# ── crash credit ───────────────────────────────────────────────────────────────

def test_full_record_needs_the_dialog_in_the_device_text_as_before():
    v = journey.score_record(_record("full", facts=MEASURED, bugs=DIALOG_REPORT),
                             _task(_death_spec()))
    assert v.metrics["bugs_found"] == [] and v.metrics["false_reports"] == 1
    assert "observation_level" not in v.metrics and "device_facts_used" not in v.metrics


@pytest.mark.parametrize("level", ["none", "partial"])
def test_measured_death_stands_in_for_a_grounded_dialog_quote(level):
    v = journey.score_record(_record(level, facts=MEASURED, bugs=DIALOG_REPORT),
                             _task(_death_spec()))
    m = v.metrics
    assert m["bugs_found"] == ["delete-bug"] and m["false_reports"] == 0
    assert m["completed"] is True             # expected FAIL: fail + blocking bug named
    assert m["grounded_reports"] == 0         # grounding is never inferred
    assert m["device_facts_used"] == {"crash_credit": 1}
    assert m["observation_level"] == level
    assert m["grounding"] == {"none": "not_checkable", "partial": "partial"}[level]


@pytest.mark.parametrize("facts", [
    {"fired": [], "app_crash_count": 3},                    # the defect's code never ran
    {"fired": ["delete-bug"], "app_crash_count": 0},        # no crash in the device logs
    {"fired": ["other-bug"], "app_crash_count": 1},         # another defect's canary
    {"fired": None, "app_crash_count": None},               # not measured
])
def test_crash_credit_needs_both_the_canary_and_a_counted_crash(facts):
    v = journey.score_record(_record("none", facts=facts, bugs=DIALOG_REPORT),
                             _task(_death_spec()))
    assert v.metrics["bugs_found"] == [] and v.metrics["false_reports"] == 1
    assert v.metrics["device_facts_used"] == {}


def test_crash_credit_is_only_for_a_death_case():
    """On a case that names no death, `echo_texts` are brief nouns the agent could write
    blind: device facts never ground them."""
    spec = _spec("seeded", ["delete-bug"])
    spec["echo_texts"] = ["Lunch"]
    rec = _record("none", facts=MEASURED, bugs=[{"observed": "Lunch", "expected": "",
                                                "description": "the row is there"}])
    v = journey.score_record(rec, _task(spec))
    assert v.metrics["bugs_found"] == []


def test_crash_credit_never_applies_on_a_clean_build():
    rec = _record("none", facts=MEASURED, bugs=DIALOG_REPORT, build="clean", verdict="pass")
    v = journey.score_record(rec, _task(_death_spec("clean")))
    assert v.metrics["bugs_found"] == [] and v.metrics["false_reports"] == 1


# ── completion ─────────────────────────────────────────────────────────────────

def _witness_db_spec() -> dict:
    spec = _spec("clean")
    spec["oracle"] = {"mode": "db", "expect": {"db": "select 1"}, "evidence": [],
                      "witness": ["Total: 4 items"]}
    return spec


def test_db_oracle_decides_alone_when_the_record_cannot_carry_the_witness():
    rec = _record("none", build="clean", verdict="pass")
    v = journey.score_record(rec, _task(_witness_db_spec()))
    assert v.metrics["completed"] is True and v.metrics["completion_scored"] is True
    assert v.metrics["witness"]["scored"] is False
    assert v.metrics["device_facts_used"] == {"completion": "db oracle"}
    # The same episode from a `full` harness that sent only screenshots stays unscored.
    full = journey.score_record(_record("full", build="clean", verdict="pass"),
                                _task(_witness_db_spec()))
    assert full.metrics["completed"] is None


def test_a_violated_oracle_still_fails_completion():
    rec = _record("none", build="clean", verdict="pass",
                  facts={"oracle": {"result": "violated", "detail": "0 rows"}})
    v = journey.score_record(rec, _task(_witness_db_spec()))
    assert v.metrics["completed"] is False


def test_partial_text_missing_witness_is_unscored_not_failed():
    """A screen-text case: the harness returned SOME screen text, not the witness. Under
    `full` that is a scored miss; under `partial` it proves nothing and there is no device
    oracle to fall back on."""
    events = [{"type": "observation", "source": "screen", "text": "Home"}]
    spec = _spec("clean")
    spec["oracle"] = {"mode": "present", "expect": {"present": "Total: 4 items"},
                      "evidence": ["Total: 4 items"], "witness": ["Total: 4 items"]}
    full = journey.score_record(_record("full", events=events, build="clean", verdict="pass"),
                                _task(spec))
    assert full.metrics["completed"] is False
    part = journey.score_record(_record("partial", events=events, build="clean", verdict="pass"),
                                _task(spec))
    assert part.metrics["completed"] is None and part.metrics["completion_scored"] is False
    seen = [{"type": "observation", "source": "screen", "text": "Total: 4 items"}]
    ok = journey.score_record(_record("partial", events=seen, build="clean", verdict="pass"),
                              _task(spec))
    assert ok.metrics["completed"] is True and ok.metrics["witness"]["scored"] is True


# ── evidence ───────────────────────────────────────────────────────────────────

def test_actions_or_bench_steps_are_evidence_without_observations():
    actions = [{"type": "action", "kind": "tap"}]
    full = journey.score_record(_record("full", events=actions, build="clean", verdict="pass"),
                                _task(_witness_db_spec()))
    assert full.criteria["evidence"] is False
    none = journey.score_record(_record("none", events=actions, build="clean", verdict="pass"),
                                _task(_witness_db_spec()))
    assert none.criteria["evidence"] is True
    assert none.metrics["device_facts_used"]["evidence"] == "actions"
    metered = journey.score_record(_record("none", events=[], build="clean", verdict="pass",
                                           steps=12), _task(_witness_db_spec()))
    assert metered.criteria["evidence"] is True
    assert metered.metrics["device_facts_used"]["evidence"] == "bench_meter"


def test_a_record_without_a_level_is_full():
    rec = _record("full", facts=MEASURED, bugs=DIALOG_REPORT)._replace(capabilities={})
    v = journey.score_record(rec, _task(_death_spec()))
    assert v.metrics["bugs_found"] == [] and "observation_level" not in v.metrics


# ── the board ──────────────────────────────────────────────────────────────────

def test_a_row_without_screen_text_is_shown_after_the_ranked_rows_never_among_them(monkeypatch):
    # The vision-only harness has the better numbers; it still is not ranked.
    vision = _board_arm("vision", 3, 0, found=("a", "b"), extra={"observation_level": "none", "observations": 7})
    text = _board_arm("text", 1, 2)
    rows = journey.summary(vision + text)
    assert [r["agent"] for r in rows] == ["text", "vision"]
    assert rows[1]["ranked"] is False and rows[1]["grounding"] == "not_checkable"
    assert rows[1]["observation_levels"] == ["none"]
    assert "ranked" not in rows[0] and "grounding" not in rows[0]
    assert journey.grounding_tag(rows[1]) == "not ranked: grounding not_checkable"

    from rich.console import Console
    from qualgentbench import cli
    console = Console(record=True, width=300, force_terminal=False)
    monkeypatch.setattr(cli, "console", console)
    cli._print_journey_table(vision + text)
    out = console.export_text()
    assert "not ranked: grounding not_checkable" in out
    assert "never ranked against them" in out


def test_partial_rows_are_grounding_checked_and_ranked():
    rows = journey.summary(_board_arm("crawler", 1, 0, extra={"observation_level": "partial"}))
    assert rows[0]["grounding"] == "checked" and "ranked" not in rows[0]


def test_a_board_of_full_rows_is_unchanged():
    # `observations` on a real verdict is the adapter side's COUNT of reads, never a level.
    rows = journey.summary(_board_arm("a", 1, 1, extra={"observations": 12})
                           + _board_arm("b", 2, 0, extra={"observations": 0}))
    assert all(not ({"ranked", "grounding", "observation_levels"} & set(r)) for r in rows)


def test_grounding_of_follows_the_exploration_rule():
    from qualgentbench.leaderboard import grounding_of
    assert grounding_of(["none", "none"]) == "not_checkable"
    assert grounding_of(["full", "partial"]) == "checked"
    assert grounding_of(["none", "full"]) == "mixed"



def test_the_external_adapter_keeps_the_level_beside_its_read_count(tmp_path):
    """`observations` on a verdict is the adapter side's count of reads (`journey_verdict`,
    `external.record_verdict`); the level rides under its own key and survives them."""
    import json

    from qualgentbench.adapters.external import record_verdict

    rec = _record("none", facts=MEASURED, bugs=DIALOG_REPORT)
    for name, doc in (("episode.json", rec.episode), ("device_facts.json", rec.device_facts),
                      ("report.json", rec.report), ("usage.json", rec.usage),
                      ("capabilities.json", rec.capabilities)):
        (tmp_path / name).write_text(json.dumps(doc))
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in rec.events))
    m = record_verdict(tmp_path, _task(_death_spec())).metrics
    assert m["observation_level"] == "none" and m["observations"] == 1
    assert m["bugs_found"] == ["delete-bug"]
