"""`scripts/lint_journey_cases.py`: the device-free gate on the journey corpus text.

A completion witness (`present:`/`absent:`/`evidence:`) that carries a seeded defect's
marker or symptom scores an agent for having been told where the bug is; a brief that
states the marker does the same; a case with no `check.expect` can never be confirmed.
The real corpus must lint clean, and each rule is exercised on its own here."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[1] / "scripts" / "lint_journey_cases.py"
_spec = importlib.util.spec_from_file_location("lint_journey_cases", _PATH)
lint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lint)


DEFECTS = [
    {"id": "avg-bug", "kind": "display", "class": "content-format", "tier": "L2", "marker": "Avg:",
     "symptoms": ["average", "avg"]},
    {"id": "count-bug", "kind": "display", "class": "content-format", "tier": "L2",
     "marker": "2 cards shown", "symptoms": ["cards shown", "count"]},
    {"id": "delete-bug", "kind": "functional", "class": "persistence", "tier": "L1",
     "symptoms": ["still listed", "not deleted"]},
]


def _doc(**case) -> dict:
    base = {
        "id": "case-1", "name": "Read the statistics",
        "steps": ["Open Statistics.", "Read the Weight card."],
        "expected_outcome": "The Weight card shows a maximum of 85 kg.",
        "check": {"steps": ["launch"], "expect": {"present": "Max: 85 kg"}},
        "bugs": ["avg-bug"],
    }
    base.update(case)
    return {"app": "app", "defects": DEFECTS, "test_cases": [base]}


def _levels(findings, rule):
    return [f for f in findings if f.rule == rule]


# ── the real corpus ────────────────────────────────────────────────────────────

def test_the_real_corpus_has_no_errors():
    from qualgentbench import journey
    results = lint.lint_corpus()
    public = sorted(p.stem for p in journey._CASES_DIR.glob("*.yaml"))
    # Every PUBLIC app is linted; two more live in the held-out split, not in the repo.
    assert sorted(results) == public and len(public) >= 6, sorted(results)
    errors = [str(f) for fs in results.values() for f in fs if f.level == "error"]
    assert errors == [], "\n".join(errors)


def test_every_real_case_has_an_oracle_and_the_lint_saw_them_all():
    from qualgentbench import journey
    n = 0
    for path in sorted(journey._CASES_DIR.glob("*.yaml")):
        doc = journey.load_cases(path.stem)
        for case in doc["test_cases"]:
            n += 1
            assert not lint.rule_no_oracle(case), case["id"]
    apps = len(list(journey._CASES_DIR.glob("*.yaml")))
    assert apps >= 6 and n >= 5 * apps, (apps, n)


def test_read_only_cases_carry_a_screen_witness_that_is_not_a_defect_string():
    """Every `present:`/`absent:` case declares `evidence:` (the screen witness), and no
    witness overlaps a display text derive_journey.py measured for that case."""
    from qualgentbench import journey
    for path in sorted(journey._CASES_DIR.glob("*.yaml")):
        doc = journey.load_cases(path.stem)
        truth = journey.load_truth(path.stem)
        defects = journey.load_defects(doc)
        for case in doc["test_cases"]:
            if journey._oracle(case)["mode"] in ("present", "absent"):
                assert case.get("evidence"), f"{case['id']}: screen-text oracle without a witness"
            assert not lint.rule_leak(case, defects, truth), case["id"]


def test_a_content_oracle_s_absent_flag_is_not_a_screen_string():
    """contacts-delete: `{content: ..., contains: display_name=Alice, absent: true}` —
    the `absent` there is a flag, never text to lint against the defect vocabulary."""
    doc = _doc(check={"steps": ["launch"], "expect": {"content": "content://x", "contains": "a=1", "absent": True}},
               evidence=[])
    assert lint._witness_strings(doc["test_cases"][0]) == []
    assert not _levels(lint.lint_doc(doc), "leak")


# ── leak: witness strings against marker + symptoms ────────────────────────────

def test_a_present_string_that_is_the_marker_is_a_leak():
    doc = _doc(check={"steps": ["launch"], "expect": {"present": "Avg: 76 kg"}})
    found = _levels(lint.lint_doc(doc), "leak")
    assert found and found[0].level == "error"
    assert "avg-bug" in found[0].detail and "marker" in found[0].detail


def test_an_evidence_string_containing_a_symptom_phrase_is_a_leak():
    doc = _doc(evidence=["Max: 85 kg", "3 cards shown"], bugs=["count-bug"])
    found = _levels(lint.lint_doc(doc), "leak")
    assert [f for f in found if "symptom 'cards shown'" in f.detail]


def test_leak_matching_is_case_and_whitespace_insensitive():
    doc = _doc(evidence=["AVG:   76"])
    assert _levels(lint.lint_doc(doc), "leak")


def test_a_witness_that_matches_a_measured_display_text_is_a_leak():
    truth = {"case-1": {"side": [{"bug": "avg-bug", "texts": ["Avg: 76 kg", "Avg: 79 kg"]}]}}
    doc = _doc(evidence=["Avg: 79 kg"])
    found = _levels(lint.lint_doc(doc, truth), "leak")
    assert [f for f in found if "measured display text" in f.detail]
    # A measured text that is not the marker is still a leak (the arm-only string is
    # what identifies the defect, whatever the author wrote as `marker:`).
    truth2 = {"case-1": {"side": [{"bug": "avg-bug", "texts": ["79 kilos"]}]}}
    found = _levels(lint.lint_doc(_doc(evidence=["79 kilos"]), truth2), "leak")
    assert len(found) == 1 and "measured display text" in found[0].detail
    # The same witness is fine when the truth measured nothing for it.
    assert not _levels(lint.lint_doc(_doc(evidence=["Min: 74 kg"]), truth), "leak")


def test_only_the_case_s_own_bugs_count_for_a_leak():
    # `count-bug` is in the file but not on this case: its symptom in the witness is fine.
    doc = _doc(evidence=["3 cards shown"], bugs=["avg-bug"])
    assert not _levels(lint.lint_doc(doc), "leak")


def test_a_per_case_marker_override_is_checked():
    doc = _doc(evidence=["Difference $ -30.00"], bugs=[{"id": "avg-bug", "marker": "-30.00"}])
    found = _levels(lint.lint_doc(doc), "leak")
    assert found and "'-30.00'" in found[0].detail


# ── brief: a marker stated in the agent-facing text ────────────────────────────

def test_a_brief_that_states_the_marker_is_flagged():
    doc = _doc(expected_outcome="The browser subtitle reads 2 cards shown.", bugs=["count-bug"])
    found = _levels(lint.lint_doc(doc), "brief")
    assert found and found[0].level == "error" and "expected_outcome" in found[0].detail


def test_a_step_that_states_the_marker_is_flagged_and_a_clean_brief_is_not():
    doc = _doc(steps=["Open the browser.", "Check that it says 2 cards shown."], bugs=["count-bug"])
    assert [f for f in _levels(lint.lint_doc(doc), "brief") if "step 2" in f.detail]
    assert not _levels(lint.lint_doc(_doc(bugs=["count-bug"])), "brief")


def test_brief_markers_match_on_token_boundaries():
    """A one-character marker (`1`) inside `10` is not the marker stated."""
    defects = DEFECTS + [{"id": "chip", "kind": "display", "class": "content-format", "marker": "1",
                          "symptoms": ["chip"]}]
    doc = _doc(expected_outcome="The stock screen shows 10.", bugs=["chip"])
    doc["defects"] = defects
    assert not _levels(lint.lint_doc(doc), "brief")


# ── no oracle ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("check", [None, {}, {"steps": ["launch"]}, {"steps": ["launch"], "expect": {}}])
def test_a_case_without_check_expect_is_an_error(check):
    doc = _doc(check=check)
    found = _levels(lint.lint_doc(doc), "no-oracle")
    assert found and found[0].level == "error"


# ── columns: the heuristic warns, never fails ──────────────────────────────────

def test_a_query_naming_none_of_the_brief_s_nouns_warns():
    doc = _doc(expected_outcome='"Standup" is saved and shown on today\'s date.',
               check={"steps": ["launch"],
                      "expect": {"db": "events.db", "equals": "1", "query": "select count(*) from events;"}})
    found = _levels(lint.lint_doc(doc), "columns")
    assert found and found[0].level == "warning" and "standup" in found[0].detail


def test_a_query_naming_a_brief_noun_does_not_warn():
    doc = _doc(expected_outcome='"Standup" is saved and shown on today\'s date.',
               check={"steps": ["launch"],
                      "expect": {"db": "events.db", "equals": "1",
                                 "query": "select count(*) from events where title='Standup';"}})
    assert not _levels(lint.lint_doc(doc), "columns")


def test_key_nouns_are_quoted_strings_numbers_and_names():
    nouns = lint.brief_key_nouns('The deposit of 40.00 is listed in Checking and shows "Grocer" at 8:00 AM.')
    assert nouns[:4] == ["grocer", "40.00", "40", "8:00"]      # 40.00 in prose is 40 in SQL
    assert "the" not in nouns and "checking" not in nouns


def test_a_present_oracle_is_outside_the_columns_rule():
    assert not _levels(lint.lint_doc(_doc()), "columns")


# ── short witnesses ────────────────────────────────────────────────────────────

def test_a_two_character_witness_warns():
    found = _levels(lint.lint_doc(_doc(evidence=["10", "Max: 85 kg"])), "short")
    assert len(found) == 1 and found[0].level == "warning" and "'10'" in found[0].detail


# ── the CLI ────────────────────────────────────────────────────────────────────

def test_a_brief_spelling_out_a_symptom_phrase_warns():
    """The shape of the two semantic leaks this audit removed (orgzly's repeater brief
    said "next occurrence"): a warning, because an expected value can legitimately be a
    symptom phrase, and single words are never checked."""
    defects = DEFECTS + [{"id": "repeater", "kind": "functional", "class": "persistence",
                          "symptoms": ["repeat", "marked done", "next occurrence"]}]
    doc = _doc(expected_outcome="The note is not marked DONE and moves to the next occurrence.",
               bugs=["repeater"])
    doc["defects"] = defects
    found = [f for f in _levels(lint.lint_doc(doc), "brief") if f.level == "warning"]
    assert len(found) == 2 and all("symptom phrase" in f.detail for f in found)
    clean = _doc(expected_outcome="The note is still listed and can repeat.", bugs=["repeater"])
    clean["defects"] = defects
    assert not _levels(lint.lint_doc(clean), "brief")


def test_main_exits_zero_on_the_real_corpus(capsys):
    assert lint.main([]) == 0
    out = capsys.readouterr().out
    assert "PASS" in out and "0 error(s)" in out


# ── route (QUA-2709) ───────────────────────────────────────────────────────────

def test_a_rotate_route_lints_clean():
    """The lifecycle step a case author needs: `rotate` must pass the device-free gate
    with no further harness change, or the exemplar cannot be written."""
    doc = _doc(check={"steps": ["launch", {"tap": "Note"}, {"type": "draft"},
                               {"rotate": "landscape"}, {"rotate": "portrait"}],
                      "expect": {"present": "Max: 85 kg"}})
    assert _levels(lint.lint_doc(doc), "route") == []


def test_a_misspelled_action_fails_the_route_rule():
    """`truth._steps` parses trusted YAML permissively and `replay.run_steps` answers
    an unknown verb with INCONCLUSIVE — which reads like a flaky case, not a typo. The
    lint is where a typo is supposed to die."""
    doc = _doc(check={"steps": ["launch", {"rotae": "landscape"}],
                      "expect": {"present": "Max: 85 kg"}})
    found = _levels(lint.lint_doc(doc), "route")
    assert len(found) == 1 and found[0].level == "error"
    assert "unknown action 'rotae'" in found[0].detail


def test_a_bad_keyword_value_fails_the_route_rule():
    doc = _doc(check={"steps": ["launch", {"rotate": "sideways"}, {"swipe": "sideways"}],
                      "expect": {"present": "Max: 85 kg"}})
    details = [f.detail for f in _levels(lint.lint_doc(doc), "route")]
    assert any("rotate must be portrait|landscape" in d for d in details)
    assert any("swipe must be up|down|left|right" in d for d in details)


def test_a_two_key_step_fails_the_route_rule():
    """`truth._steps` DROPS a step of this shape — the route then runs short and the
    oracle reads the wrong screen, silently."""
    doc = _doc(check={"steps": ["launch", {"tap": "Note", "rotate": "landscape"}],
                      "expect": {"present": "Max: 85 kg"}})
    found = _levels(lint.lint_doc(doc), "route")
    assert len(found) == 1 and "single-key mapping" in found[0].detail


def test_a_valueless_tap_fails_the_route_rule():
    doc = _doc(check={"steps": ["launch", {"tap": ""}],
                      "expect": {"present": "Max: 85 kg"}})
    found = _levels(lint.lint_doc(doc), "route")
    assert len(found) == 1 and "needs a value" in found[0].detail


# ── route: the `row:` scope (QUA-2735) ─────────────────────────────────────────

def test_a_row_scoped_tap_lints_clean():
    """`row:` beside a tap or a long press is the one two-key shape a route may use —
    the same shape `truth._steps` turns into `Step.row`."""
    doc = _doc(check={"steps": ["launch", {"tap": "Reminded", "row": "Ibuprofen (4)"},
                               {"long_press": "Card", "row": "Row A"}, {"tap": "Taken"}],
                      "expect": {"present": "Max: 85 kg"}})
    assert _levels(lint.lint_doc(doc), "route") == []


def test_a_row_on_a_verb_that_taps_nothing_fails_the_route_rule():
    doc = _doc(check={"steps": ["launch", {"type": "draft", "row": "Row A"},
                               {"rotate": "landscape", "row": "Row A"}],
                      "expect": {"present": "Max: 85 kg"}})
    details = [f.detail for f in _levels(lint.lint_doc(doc), "route")]
    assert len(details) == 2
    assert all("`row:` scopes tap or long_press only" in d for d in details)


def test_an_empty_row_fails_the_route_rule():
    """An empty scope would silently mean "no scope" — the ambiguity it was written to
    remove — so it is an error, not a no-op."""
    doc = _doc(check={"steps": ["launch", {"tap": "Reminded", "row": ""}],
                      "expect": {"present": "Max: 85 kg"}})
    found = _levels(lint.lint_doc(doc), "route")
    assert len(found) == 1 and "`row:` needs the exact label" in found[0].detail


def test_a_row_beside_two_verbs_fails_the_route_rule():
    doc = _doc(check={"steps": ["launch", {"tap": "A", "long_press": "B", "row": "C"}],
                      "expect": {"present": "Max: 85 kg"}})
    found = _levels(lint.lint_doc(doc), "route")
    assert len(found) == 1 and "single-key mapping" in found[0].detail


# ── class (QUA-2724) ───────────────────────────────────────────────────────────

def _with_class(defect: dict, value) -> dict:
    """A copy of `defect` with `class:` set to `value`, or removed when `value` is ...."""
    out = {k: v for k, v in defect.items() if k != "class"}
    if value is not ...:
        out["class"] = value
    return out


def test_the_vocabulary_is_the_closed_ten():
    from qualgentbench import journey
    assert journey.DEFECT_CLASSES == ("crash", "anr", "stuck", "navigation", "lifecycle",
                                      "ordering", "persistence", "layout", "widget-inventory",
                                      "content-format")


def test_a_defect_without_a_class_is_an_error():
    doc = _doc()
    doc["defects"] = [_with_class(DEFECTS[0], ...)] + DEFECTS[1:]
    found = _levels(lint.lint_doc(doc), "class")
    assert len(found) == 1 and found[0].level == "error"
    assert found[0].case == "avg-bug" and "no `class:`" in found[0].detail


@pytest.mark.parametrize("bad", ["", "  ", None, "Crash", "content", "display", "functional",
                                 "persistance", "freeze", ["crash"]])
def test_a_class_outside_the_vocabulary_is_an_error(bad):
    """Exact spelling only: the vocabulary is closed, and a near-miss (`Crash`,
    `persistance`) or a scoring word (`display`, `functional`) must not slip into the mix."""
    doc = _doc()
    doc["defects"] = [_with_class(DEFECTS[0], bad)] + DEFECTS[1:]
    found = _levels(lint.lint_doc(doc), "class")
    assert len(found) == 1 and found[0].level == "error" and found[0].case == "avg-bug"


@pytest.mark.parametrize("cls", ["crash", "anr", "stuck", "navigation", "lifecycle", "ordering",
                                 "persistence", "layout", "widget-inventory", "content-format"])
def test_every_vocabulary_class_lints_clean(cls):
    doc = _doc()
    doc["defects"] = [_with_class(DEFECTS[0], cls)] + DEFECTS[1:]
    assert _levels(lint.lint_doc(doc), "class") == []


def test_a_defect_no_case_seeds_still_needs_a_class():
    """The mix counts every DECLARED defect, so the rule runs per defect, not per case."""
    doc = _doc()
    doc["defects"] = DEFECTS + [{"id": "orphan", "kind": "functional"}]
    assert [f.case for f in _levels(lint.lint_doc(doc), "class")] == ["orphan"]


def test_every_real_defect_carries_a_class_from_the_vocabulary():
    from qualgentbench import journey
    n = 0
    for path in sorted(journey._CASES_DIR.glob("*.yaml")):
        doc = journey.load_cases(path.stem)
        assert lint.rule_class(doc) == [], path.stem
        n += len(doc["defects"])
    # A floor, not a count: it proves the loop read the real corpus, since a glob that
    # matched nothing would pass the class rule vacuously. It sits on the public count
    # epic QUA-2723 landed (40, docs/defect-classes.md §10) less the two unquotable display
    # defects QUA-2783 retired; the exact mix is pinned in tests/test_mix_report.py.
    assert n >= 38, n


def test_the_cli_fails_when_a_real_defect_loses_its_class(monkeypatch, capsys):
    """The gate itself, not only the rule: one real defect with its class removed turns
    the whole run red."""
    from qualgentbench import journey
    real, dropped = journey.load_cases, {}

    def one_class_short(app_id):
        doc = real(app_id)
        if app_id == "medtimer":
            dropped["id"] = doc["defects"][0]["id"]
            doc["defects"][0].pop("class", None)
        return doc

    monkeypatch.setattr(journey, "load_cases", one_class_short)
    assert lint.main(["--app", "medtimer"]) == 1
    out = capsys.readouterr().out
    assert f"class     {dropped['id']}: defect has no `class:`" in out and "FAIL" in out


def test_class_is_invisible_to_scoring():
    """`class:` is corpus metadata. `load_defects` is the only door from a test-case file
    into the matcher, the scorer and the adversary check, and it does not copy the key —
    so no task the scorer receives carries it and a reclassification cannot move a score."""
    from qualgentbench import bugs, journey
    got = journey.load_defects({"defects": [{"id": "x", "kind": "functional", "class": "crash",
                                             "symptoms": ["Gone"]}]})
    assert got == {"x": {"kind": "functional", "tier": "", "marker": "", "symptoms": ["gone"]}}
    tasks = [t for suite in bugs.load_apps() for t in journey.journey_tasks(suite)]
    assert tasks
    for task in tasks:
        for d in (task.bug_spec.get("defects") or {}).values():
            assert "class" not in d, task.id


# ── reference: how the brief lets the agent know a side bug is wrong (QUA-2783) ──

_REF = {"kind": "stated", "note": "Step 3 states the average is 80 kg."}


def test_a_side_bug_without_a_reference_is_an_error():
    found = _levels(lint.lint_doc(_doc(bugs=["avg-bug"])), "reference")
    assert [f.level for f in found] == ["error"] and "avg-bug" in found[0].detail


@pytest.mark.parametrize("kind", lint.REFERENCE_KINDS)
def test_every_reference_kind_lints_clean(kind):
    doc = _doc(bugs=[{"id": "avg-bug", "reference": {"kind": kind, "note": "step 2 says why"}}])
    assert _levels(lint.lint_doc(doc), "reference") == []


@pytest.mark.parametrize("note", [
    "the brief says astrology lines belong to a birthday's details only",
    "the intended behavior names the value",
])
def test_a_stated_note_that_names_no_step_or_outcome_is_an_error(note):
    """QUA-3549: a journey agent reads name, steps and expected outcome only; a note
    resting on `brief: intended_behavior` (create mode's field) names nothing it saw."""
    doc = _doc(bugs=[{"id": "avg-bug", "reference": {"kind": "stated", "note": note}}])
    found = _levels(lint.lint_doc(doc), "reference")
    assert [f.level for f in found] == ["error"] and "step" in found[0].detail


@pytest.mark.parametrize("note", ["Steps 1 and 5 name the Overview",
                                  "The expected outcome states the task is due today"])
def test_a_stated_note_naming_a_step_or_the_outcome_is_clean(note):
    doc = _doc(bugs=[{"id": "avg-bug", "reference": {"kind": "stated", "note": note}}])
    assert _levels(lint.lint_doc(doc), "reference") == []


def test_birday_delete_anniversary_states_its_rule_in_the_journey_brief():
    """QUA-3549: the side bug `astrology-on-anniversary` is `stated`; the statement must
    be in what `journey.brief` shows the agent, and must not hand over the marker."""
    from qualgentbench import bugs, journey
    suite = next(s for s in bugs.load_apps() if s["app"]["id"] == "birday")
    task = next(t for t in journey.journey_tasks(suite)
                if t.id == journey.task_id("birday-delete-anniversary", "seeded"))
    text = journey.brief(task, "emulator-5554", "mcp")
    assert "zodiac and Chinese signs for birthdays only, never for an anniversary" in text
    case = next(c for c in journey.load_cases("birday")["test_cases"]
                if c["id"] == "birday-delete-anniversary")
    assert not journey._echoable("Zodiac sign:", journey.echo_haystack(case))


@pytest.mark.parametrize("ref", [
    {"kind": "guessed", "note": "why"},          # outside the vocabulary
    {"kind": "stated", "note": "  "},            # nothing said
    {"kind": "stated"},                          # no note at all
    "the brief says 80 kg",                      # a bare string, not {kind, note}
])
def test_a_malformed_reference_is_an_error(ref):
    doc = _doc(bugs=[{"id": "avg-bug", "reference": ref}])
    found = _levels(lint.lint_doc(doc), "reference")
    assert found and all(f.level == "error" for f in found), found


def test_a_functional_bug_needs_no_reference():
    """The blocking bug's reference IS the expected outcome it breaks; only side bugs
    can ride a route the brief says nothing about."""
    doc = _doc(bugs=["delete-bug", {"id": "avg-bug", "reference": _REF}])
    assert _levels(lint.lint_doc(doc), "reference") == []


def test_a_per_case_marker_entry_carries_its_reference_beside_it():
    doc = _doc(bugs=[{"id": "count-bug", "marker": "3 cards shown", "reference": _REF}])
    assert _levels(lint.lint_doc(doc), "reference") == []


def test_a_weak_witness_case_defers_its_reference_to_the_ticket_it_names():
    """A `witness_before_action:` case is re-authored under the ticket it names; the lint
    says so rather than asking a second ticket to edit the same case."""
    found = _levels(lint.lint_doc(_doc(bugs=["avg-bug"], witness_before_action="QUA-2768")),
                    "reference")
    assert [f.level for f in found] == ["warning"] and "QUA-2768" in found[0].detail


def test_a_held_out_app_defers_its_reference_to_the_corpus_owner():
    found = _levels(lint.lint_doc(_doc(bugs=["avg-bug"]), heldout=True), "reference")
    assert [f.level for f in found] == ["warning"] and "held-out" in found[0].detail


def test_a_defect_with_no_symptom_class_is_an_error_on_every_app():
    """Brief 5 (QUA-3833): a defect with no `symptom_class:` has no structured route.
    Since QUA-3861 classed the held-out split, that is an error there too, so the two
    splits cannot be scored differently on brief-5 runs."""
    for heldout in (False, True):
        found = _levels(lint.lint_doc(_doc(), heldout=heldout), "symptom")
        assert sorted(f.case for f in found) == ["avg-bug", "count-bug", "delete-bug"]
        assert {f.level for f in found} == {"error"}
    classed = [dict(d, symptom_class=["unchanged_value", "missing_item"]) for d in DEFECTS]
    doc = dict(_doc(), defects=classed)
    assert _levels(lint.lint_doc(doc, heldout=True), "symptom") == []
    doc = dict(_doc(), defects=[dict(classed[0], symptom_class="wrong")])
    assert [f.level for f in _levels(lint.lint_doc(doc, heldout=True), "symptom")] == ["error"]


def test_reference_is_invisible_to_scoring():
    """Like `class:`, `reference:` is corpus metadata: `case_bugs` is the door from a
    `bugs:` entry into the scorer and copies only id and marker."""
    from qualgentbench import journey
    got = journey.case_bugs({"bugs": [{"id": "avg-bug", "marker": "Avg: 79", "reference": _REF}]})
    assert got == [{"id": "avg-bug", "marker": "Avg: 79"}]


def test_every_real_side_bug_has_a_reference_or_a_named_deferral():
    from qualgentbench import journey
    n = 0
    for path in sorted(journey._CASES_DIR.glob("*.yaml")):
        doc = journey.load_cases(path.stem)
        defects = journey.load_defects(doc)
        for case in doc["test_cases"]:
            for bug_id, entry in lint._side_entries(case, defects):
                n += 1
                assert entry.get("reference") or case.get("witness_before_action"), (
                    case["id"], bug_id)
    assert n >= 10, n                     # the loop read the real corpus


# ── quotable: a display marker must clear the evidence floor (QUA-2783) ─────────

def test_a_one_character_display_marker_is_an_error():
    doc = _doc(bugs=[{"id": "count-bug", "marker": "2", "reference": _REF}])
    found = _levels(lint.lint_doc(doc), "quotable")
    assert [f.level for f in found] == ["error"] and "'2'" in found[0].detail


def test_a_marker_at_the_floor_is_quotable():
    doc = _doc(bugs=[{"id": "count-bug", "marker": "#B", "reference": _REF}])
    assert _levels(lint.lint_doc(doc), "quotable") == []


# ── the step budget against the reference route (QUA-3951) ─────────────────────

@pytest.mark.parametrize("budget, warns", [(24, True), (25, False), (40, False), (None, False)])
def test_a_tight_step_budget_is_a_warning(budget, warns):
    doc = _doc(check={"steps": ["launch"] * 10, "expect": {"present": "Max: 85 kg"}},
               **({} if budget is None else {"step_budget": budget}))
    found = _levels(lint.lint_doc(doc), "budget")
    assert [f.level for f in found] == (["warning"] if warns else [])


# ── genericev: evidence that can credit an unrelated report (QUA-3956) ────────

def _evidence_case(cid="c", bugs=("a", "b")):
    defects = {d: {"kind": "display", "symptoms": [], "marker": m}
               for d, m in (("a", "Avg: 76 kg"), ("b", "9:00 AM"))}
    row = {"side": [{"bug": "a", "texts": ["Avg: 76 kg"]}, {"bug": "b", "texts": ["9:00 AM"]}],
           "unclaimed_diff": [], "screens": {"clean": [["Avg: 76 kg today"], ["8:00 AM"]]}}
    return {"id": cid, "bugs": [{"id": b} for b in bugs]}, defects, row


def test_generic_evidence_is_an_error_on_a_new_multi_defect_case():
    found = lint.rule_generic_evidence(*_evidence_case())
    assert [(f.level, f.rule) for f in found] == [("error", "genericev")] * 2
    assert "clean build shows" in found[0].detail and "only a number" in found[1].detail


@pytest.mark.parametrize("kw, cid, bugs", [
    ({}, "c", ("a",)), ({"heldout": True}, "c", ("a", "b")),
    ({}, sorted(lint.EVIDENCE_BEFORE_RULE)[0], ("a", "b")),
])
def test_generic_evidence_is_a_warning_elsewhere(kw, cid, bugs):
    found = lint.rule_generic_evidence(*_evidence_case(cid, bugs), **kw)
    assert found and {f.level for f in found} == {"warning"}


def test_a_bare_marker_passes_only_in_the_place_of_the_right_value():
    case, defects, row = _evidence_case()
    row["screens"] = {"clean": [["8:00 AM"]]}
    swap = {"step": 1, "added": ["9:00 AM"], "removed": ["8:00 AM"]}
    row["diff"] = [swap]
    assert lint.rule_generic_evidence(case, defects, row) == []
    for bad in ({"step": 2, "added": ["9:00 AM"], "removed": ["Off"]},      # a clock, not a swap
                {"step": 2, "added": ["9:00 AM"], "removed": []}):
        row["diff"] = [swap, bad]
        assert [f.rule for f in lint.rule_generic_evidence(case, defects, row)] == ["genericev"]
    row["diff"] = [swap]
    row["side"][1]["texts"].append("10:00 AM")                              # not the marker
    assert "10:00 AM" in lint.rule_generic_evidence(case, defects, row)[0].detail
    row["side"][1]["texts"].pop()
    row["screens"]["clean"].append(["9:00 AM"])                             # right elsewhere
    assert lint.rule_generic_evidence(case, defects, row) != []


def test_generic_evidence_needs_a_truth_row():
    case, defects, _row = _evidence_case()
    assert lint.rule_generic_evidence(case, defects, None) == []
