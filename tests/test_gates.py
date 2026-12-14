"""The adapter-side gates (QUA-3827, `gates.py`): contamination and the step budget run
before scoring, leave one field each in `episode.json` `gates`, and the journey verdict
reads those fields, not the harness's raw output. Also the flags-integrity exclusion
(`failures.flag_integrity`) from the QUA-3823 truth review."""

from __future__ import annotations

import json

import pytest
from test_bugs import _call, _obs, _transcript
from test_journey import _spec, _task, _write

from qualgentbench import failures, gates, journey, rescore
from qualgentbench.adapters import REGISTRY
from qualgentbench.contamination import CANARY


def _clean_run():
    return _transcript(_obs("Total: 4 items"), _write("pass"))


def _canary_run():
    """A run whose tool result carries the spec canary: a hard contamination hit."""
    return _transcript(_obs("Total: 4 items"),
                       _call("Bash", {"command": "cat notes.txt"}, f"# {CANARY}"),
                       _write("pass"))


# ── the gates themselves ────────────────────────────────────────────────────────


def test_a_clean_run_within_its_budget():
    g = gates.run_gates(_clean_run(), _spec("clean"))
    assert (g["contamination"], g["budget"]) == (gates.CLEAN, gates.WITHIN)
    assert g["extensions"]["contamination"]["contaminated"] is False


def test_a_canary_in_a_tool_result_is_contaminated():
    g = gates.run_gates(_canary_run(), _spec("clean"))
    assert g["contamination"] == gates.CONTAMINATED
    assert "canary" in g["extensions"]["contamination"]["contamination_reasons"]


def test_the_budget_is_exceeded_exactly_when_the_bench_truncated_the_run():
    assert gates.budget_gate({"truncated": True}) == gates.EXCEEDED
    assert gates.budget_gate({"truncated": False}) == gates.WITHIN
    assert gates.budget_gate({}) == gates.WITHIN


def test_declared_levels_make_the_gates_not_checkable_and_not_enforced():
    g = gates.run_gates(_canary_run(), dict(_spec("clean"), truncated=True),
                        {"isolation": "declared", "budget": "wall_clock_only"})
    assert (g["contamination"], g["budget"]) == (gates.NOT_CHECKABLE, gates.NOT_ENFORCED)
    # Nothing was scanned, so nothing is reported as a hit either.
    assert gates.contamination_metrics(g)["contaminated"] is False


def test_carried_hits_are_appended_after_the_scan():
    hit = {"kind": "flag_nonce", "tool": "Bash", "detail": "episode flag nonce"}
    g = gates.run_gates(_clean_run(), _spec("clean"), carried_hits=[hit])
    assert g["contamination"] == gates.CONTAMINATED
    assert g["extensions"]["contamination"]["contamination_hits"] == [hit]


def test_every_adapter_has_levels_and_an_unknown_one_gets_the_defaults():
    for name, cls in REGISTRY.items():
        assert gates.levels_for(name) == {"isolation": cls.manifest.isolation,
                                          "budget": cls.manifest.budget}
    assert gates.levels_for("no-such-harness") == gates.DEFAULT_LEVELS
    assert gates.levels_for(None) == gates.DEFAULT_LEVELS


def test_the_record_carries_the_two_results_and_the_extensions():
    g = gates.run_gates(_clean_run(), _spec("clean"))
    assert gates.record_gates(g) == g
    assert gates.record_gates(None) == {"contamination": None, "budget": None}


# ── the verdict reads the gate, not the transcript ──────────────────────────────


def test_the_verdict_reads_the_contamination_gate_not_the_transcript():
    # A canary in the transcript, but the gate (run before scoring) said clean.
    spec = dict(_spec("clean"), gates={"contamination": "clean", "budget": "within"})
    v = journey.journey_verdict(_canary_run(), "m", _task(spec))
    assert v.metrics["contaminated"] is False and v.metrics["contamination_reasons"] == []
    # A clean transcript, but the gate said contaminated.
    hit = {"kind": "other_episode", "tool": "Bash", "detail": "x"}
    spec = dict(_spec("clean"), gates={
        "contamination": "contaminated", "budget": "within",
        "extensions": {"contamination": {"contamination_reasons": ["other_episode"],
                                         "contamination_hits": [hit]}}})
    v = journey.journey_verdict(_clean_run(), "m", _task(spec))
    assert v.metrics["contaminated"] is True
    assert v.metrics["contamination_reasons"] == ["other_episode"]
    assert v.metrics["contamination_hits"] == [hit]
    assert failures.is_excluded(v.metrics)


def test_the_verdict_reads_the_budget_gate_not_the_stop_flag():
    spec = dict(_spec("clean"), truncated=False,
                gates={"contamination": "clean", "budget": "exceeded"})
    v = journey.journey_verdict(_clean_run(), "m", _task(spec))
    assert v.metrics["completed"] is False and v.metrics["truncated"] is True
    assert "step budget" in v.metrics["completion_reason"]
    # A harness the bench cannot hold to a step cap is never "truncated".
    spec = dict(_spec("clean"), truncated=True,
                gates={"contamination": "not_checkable", "budget": "not_enforced"})
    v = journey.journey_verdict(_clean_run(), "m", _task(spec))
    assert v.metrics["truncated"] is False and v.metrics["contaminated"] is False


@pytest.mark.parametrize("version", ["clean", "seeded"])
@pytest.mark.parametrize("run", [_clean_run, _canary_run])
@pytest.mark.parametrize("truncated", [False, True])
def test_gates_run_before_scoring_give_the_verdict_a_bare_call_gives(version, run, truncated):
    """The runner's path (gates first, then the verdict) and a bare call (the verdict runs
    the gates itself) produce the same verdict."""
    bugs = ["avg-bug"] if version == "seeded" else None
    spec = dict(_spec(version, bugs=bugs), truncated=truncated)
    bare = journey.journey_verdict(run(), "m", _task(dict(spec)))
    gated = dict(spec, gates=gates.run_gates(run(), spec))
    first = journey.journey_verdict(run(), "m", _task(gated))
    assert first.model_dump() == bare.model_dump()


# ── saved episodes ──────────────────────────────────────────────────────────────


def test_a_saved_episode_carries_its_flag_nonce_hit_into_the_gate(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "transcript.txt").write_text(_clean_run())
    hit = {"kind": "flag_nonce", "tool": "Bash", "detail": "episode flag nonce"}
    result = {"agent": "claude-code", "metrics": {"contamination_reasons": ["flag_nonce"],
                                                  "contamination_hits": [hit]}}
    g = rescore.saved_gates(tmp_path, result, _spec("clean"))
    assert g["contamination"] == gates.CONTAMINATED
    assert g["extensions"]["contamination"]["contamination_hits"] == [hit]
    # Any other recorded reason is recomputed, not carried.
    result["metrics"] = {"contamination_reasons": ["other_episode"],
                         "contamination_hits": [dict(hit, kind="other_episode")]}
    assert rescore.saved_gates(tmp_path, result, _spec("clean"))["contamination"] == gates.CLEAN


# ── flags integrity (QUA-3823 finding, ep-ef8bbb507634) ─────────────────────────


def test_a_canary_for_a_defect_that_was_not_on_excludes_the_episode():
    m = {"fault_fired": ["category-save-crash"], "bugs_present": [], "false_reports": 1}
    assert failures.flag_integrity(m) == {"flags_broken": True,
                                          "inactive_fired": ["category-save-crash"]}
    failures.apply_flag_integrity(m)
    assert failures.is_excluded(m)
    assert failures.exclusion_reason(m).startswith("flags_broken")
    assert "flags_broken" in journey.integrity_kinds(m)
    assert "flags_broken" in journey.INTEGRITY_LABELS


@pytest.mark.parametrize("metrics", [
    {"fault_fired": ["a"], "bugs_present": ["a", "b"]},      # only active defects fired
    {"fault_fired": [], "bugs_present": []},                   # clean, nothing fired
    {"fault_fired": None, "bugs_present": []},                 # canaries never read
    {"bugs_present": ["a"]},                                   # recorded before canaries
])
def test_canaries_inside_the_active_set_are_fine(metrics):
    assert failures.flag_integrity(metrics) == {}
    assert not failures.is_excluded(dict(metrics))


def test_a_rescore_applies_the_flags_exclusion():
    old = {"fault_fired": ["record-comment-save-crash"], "bugs_present": []}
    fresh = {"fault_fired": ["record-comment-save-crash"], "bugs_present": [],
             "contaminated": False}
    merged = rescore.merge_metrics(old, fresh, {})
    assert merged["flags_broken"] is True and failures.is_excluded(merged)
    # An episode whose flags held gains no key at all, so its record is unchanged.
    merged = rescore.merge_metrics({}, {"fault_fired": [], "bugs_present": []}, {})
    assert "flags_broken" not in merged and "inactive_fired" not in merged
    json.dumps(merged)
