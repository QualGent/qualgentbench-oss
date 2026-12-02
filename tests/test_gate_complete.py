"""Gate G3, complete (QUA-3587): the customer-shaped report has an observed result, an
expected result and reproduction steps that are steps. The steps are the ones the
customer sees: the bug's `repro_steps` (the agent's step list) when it has them, else the
bug's `steps` text. Each sub-check is tested alone, then the gate, the
`complete_if_steps_carried` key (now equal to G3) and what `quality.json` records."""

from __future__ import annotations

import json

import pytest
from test_customer_report import _claude, _entry, _fail, _report_call, _saved

from qualgentbench import report_quality as rq

SUMMARY = "Saving a note loses it"
NUMBERED = "1. Open the notes list\n2. Tap the add button\n3. Type Milk\n4. Tap Save"
INVESTIGATION = ("NotesRepository.save() returns before the insert commits, so the list "
                 "reloads from stale rows.")
AGENT_STEPS = [{"step": 1, "description": "Open the notes list", "status": "passed"},
               {"step": 2, "description": "Tap the add button", "status": "passed"},
               {"step": 3, "description": "Save the note", "status": "failed"}]


def _report(**over) -> rq.CustomerReport:
    fields = {"index": 0, "summary": SUMMARY, "steps": NUMBERED,
              "expected": "The note is listed", "actual": "The note is missing",
              "failure_step": "Step 4: Save", **over}
    return rq.CustomerReport(**fields)


def _scored(tmp_path, args: dict | None, name: str = "ep1", **entry) -> dict:
    """quality.json's entry for one saved, matched report; `args` is the report call."""
    report = {**_entry(3, "The note is missing", "The note is listed", "saving loses it"),
              "matched": "save-bug", **entry}
    transcript = _claude([_report_call(args)]) if args is not None else ""
    d = _saved(tmp_path, {"report_source": "findings_file", "reports": [report]},
               transcript, name=name)
    return rq.score_episode(d)


# ── sub-check: observed, expected ──────────────────────────────────────────────

@pytest.mark.parametrize(("actual", "expected", "observed_ok", "expected_ok"), [
    ("The note is missing", "The note is listed", True, True),
    (None, None, False, False),
    ("", "The note is listed", False, True),
    ("The note is missing", "", True, False),
])
def test_observed_and_expected_are_separate_sub_checks(actual, expected, observed_ok,
                                                       expected_ok):
    checks = rq.complete_checks(_report(actual=actual, expected=expected))
    assert (checks["observed"], checks["expected"]) == (observed_ok, expected_ok)
    assert checks["steps"] is True          # the steps check does not depend on them


# ── sub-check: steps that are steps ────────────────────────────────────────────

@pytest.mark.parametrize("steps", [
    NUMBERED,
    "- Open the notes list\n- Long-press the first note\n- Select Delete",
    "Steps to reproduce:\n1) Launch the app\n2) Go back\n3) Verify the list is empty",
    "1. Open the app 2. Swipe left on the note 3. Press Delete",
    "Open the app -> tap Add -> type Milk -> tap Save",
    "Open the app. Tap Add. Observe that the note is missing.",
    "✓ Step 1: Opened the Medicine tab\n✓ Step 2: Tapped Ibuprofen\n✗ Step 3: Scrolled down",
    "On the Cart screen, tap Pay\nThen the user selects Card\nFinally, press Confirm",
    AGENT_STEPS,
    ["✓ Opened the Analysis tab.", "✗ Tapped Tabular view; the charts stayed visible."],
    # Pass/fail marks are stripped for the check, emoji forms and variation selectors too.
    ["✔️ Opened the notes list", "✅ Tapped Add", "❌ Tapped Save", "[✓] Verified the list"],
    ["✖ Opened the app", "☒ Tapped Add", "❎ Pressed Save"],
    # A letter after a step number is numbering.
    ["✓ Step 1: Opened the app", "✓ Step 2a: Tapped Add", "✗ Step 2b: Tapped Save"],
    "1. Open the app\n2a. Tap Add\n2b) Tap Save",
])
def test_an_action_list_is_steps(steps):
    passed, reason = rq.steps_are_steps(steps, SUMMARY)
    assert passed, reason


@pytest.mark.parametrize(("steps", "why"), [
    (INVESTIGATION, "1 entry"),                                   # code-investigation prose
    ("The save handler commits late.\nThe list then reloads from stale rows.",
     "entry 1 of 2 is not a UI action"),
    ("Open NotesRepository.kt\nSearch for the save call\nRead the insert",
     "entry 1 of 3 names a source file or function call"),        # names a source file
    ("Open the editor\nCall viewModel.save()", "entry 2 of 2"),   # names a function call
    (SUMMARY, "repeat the summary"),
    (f"  {SUMMARY.upper()}. ", "repeat the summary"),
    ("Tap Save", "1 entry"),
    ("Open the app\nThe total is wrong", "entry 2 of 2 is not a UI action"),
    ("Verify the list\nCheck the total\nObserve the title", "0 of 3 entries are UI actions"),
    ("Open the app\nVerify the total", "1 of 2 entries are UI actions"),
    ("", "no steps"),
    ((), "no steps"),
    ([{"step": 3, "status": "failed"}], "1 entry"),
    ([{"step": 1, "status": "passed"}, {"step": 2, "status": "failed"}],
     "entry 1 of 2 is not a UI action"),
    (None, "no steps"),
])
def test_what_is_not_a_step_list(steps, why):
    passed, reason = rq.steps_are_steps(steps, SUMMARY)
    assert not passed and why in reason, reason


def test_the_verb_lists_are_fixed_and_inflected():
    assert {"tap", "type", "open", "swipe", "press", "select", "launch", "go",
            "scroll"} <= set(rq.ACTION_VERBS)
    assert not set(rq.ACTION_VERBS) & set(rq.OBSERVE_VERBS)
    for entry in ("tap Save", "Taps Save", "Tapped Save", "Tapping Save", "Went back",
                  "Double-tap the row", "Long press the row", "Chose Task", "3. Typed Milk",
                  "Copied the link", "Copies the link", "Copying the link"):
        assert rq.step_kind(entry) == "action", entry
    for entry in ("Waited five seconds", "Verified the total", "Verifies the total"):
        assert rq.step_kind(entry) == "observation", entry
    for entry in ("The list is empty", "Savings are shown", "Opening hours are wrong?",
                  "", "42"):
        # "Opening" is a form of "open": the first word decides, by design.
        expected = "action" if entry.startswith("Opening") else None
        assert rq.step_kind(entry) == expected, entry



# ── a crash trace inside an action step (owner decision, QUA-3587) ──────────────────

@pytest.mark.parametrize("entry", [
    "Tap Save; the app crashed (NewReminderDialog.kt:188)",
    "Tap Save — app crashes with NullPointerException at Foo.bar(Foo.kt:12)",
    "Tapped Save - app crashed (java.lang.IllegalStateException, Editor.kt:40)",
    ("Tapped Anniversary — app crashed with 'keeps stopping'; IllegalArgumentException "
     "at HomeFragment.kt:161"),
    "Typed Milk and the app crashes at ListAdapter.kt:9",
    "Tapped Save → IndexOutOfBoundsException at ActivityKt.viewContact(Activity.kt:127)",
    "On the Cart screen, tap Pay (crash in PayFragment.kt:3)",
    "Verified the total: it throws at TotalView.kt:22",
])
def test_an_action_step_may_carry_a_crash_trace(entry):
    assert rq.step_kind(entry) in ("action", "observation"), entry
    passed, reason = rq.steps_are_steps(["Open the app", entry, "Tap Back"], SUMMARY)
    assert passed, reason


@pytest.mark.parametrize("entry", [
    "Open Activity.kt",
    "Call viewContact()",
    "Inspect MainViewModel.load()",
    "Read NoteDao.kt line 40",
    "Open NotesRepository.kt and the app crashes",        # code is the verb's object
    # a trace with no action before it
    "NullPointerException at Foo.kt:12",
    "App crashed (Foo.kt:12)",
    # a code verb, then a trace
    "Inspect the save flow; it throws NullPointerException at Foo.bar(Foo.kt:12)",
    "Debug the save; crash at Foo.kt:12",
    "Grep for save; Foo.kt:12",
    # the action clause is itself about code
    "Check the code — NoteDao.kt:40",
    "Open the class; NoteDao.kt:40",
    # after the break, the code is the object of a code verb
    "Tap Save; then open Editor.kt",
    "Tap Save — the app crashed; see Editor.kt:12",
    "Tap Save. Read NoteDao.kt line 40",
    # no outcome break before the code reference
    "Tap Save in Editor.kt",
    "Open CrashActivity.kt",
    "Open the crash log in FooActivity.kt",
])
def test_code_as_the_steps_object_still_fails(entry):
    assert rq.step_kind(entry) is None, entry
    passed, reason = rq.steps_are_steps(["Open the app", entry, "Tap Back"], SUMMARY)
    assert not passed and "entry 2 of 3 names a source file or function call" in reason, \
        reason


def test_a_trailing_outcome_or_a_note_still_fails_beside_a_trace_step():
    steps = ["Open the app", "Tap Save; the app crashed (Editor.kt:188)",
             "After relaunch, the list shows no note"]
    passed, reason = rq.steps_are_steps(steps, SUMMARY)
    assert not passed and "entry 3 of 3 is not a UI action" in reason, reason
    steps = ["Open the app", "Tap Save; the app crashed (Editor.kt:188)",
             "Step 3 (retry): Tapped Save again"]
    passed, reason = rq.steps_are_steps(steps, SUMMARY)
    assert not passed and "entry 3 of 3 is not a UI action" in reason, reason

# ── the gate ───────────────────────────────────────────────────────────────────

def test_g3_reads_the_agents_step_list_the_bug_carries(tmp_path):
    """The bug's `steps` text is the code investigation (or the summary repeated), but
    the bug also carries the agent's step list as `repro_steps` and shows it as the
    reproduction steps: G3 judges that list, as G4 replays it."""
    for name, investigation in (("with", INVESTIGATION), ("without", None)):
        q = _scored(tmp_path, _fail(code_investigation=investigation, steps=AGENT_STEPS),
                    name=name)
        (report,) = q["reports"]
        assert report["customer_report"]["report_source"] == "report_tool"
        assert report["customer_report"]["repro_steps"] == [
            "Open the notes list", "Tap the add button", "Save the note"]
        assert report["gates"]["G3"] == {
            "pass": True, "reason": "observed, expected and steps (3 entries, 3 UI actions)"}
        assert report["complete"] == {
            "observed": True, "expected": True, "steps": True,
            "steps_reason": "3 entries, 3 UI actions", "steps_source": "repro_steps",
            "agent_steps": True, "agent_steps_reason": "3 entries, 3 UI actions",
            "complete_if_steps_carried": True}
        assert report["customer_ready"] is not True     # G2 and G4 are not known here
        assert q["totals"]["gates"]["G3"] == {"name": "complete", "evaluated": 1, "passed": 1}
        assert q["totals"]["complete"] == {
            "evaluated": 1, "observed": 1, "expected": 1, "steps": 1, "complete": 1,
            "agent_steps": 1, "complete_if_steps_carried": 1}


def test_a_carried_list_that_is_not_steps_fails_even_over_good_text(tmp_path):
    """`repro_steps` win over the `steps` text whenever they exist, so a carried list
    that breaks the rule fails G3 although the investigation text would pass: the
    customer reads the list."""
    q = _scored(tmp_path, _fail(code_investigation=NUMBERED, steps=[
        "Opened the notes list", "Tapped Save", "The note was not saved"]))
    (report,) = q["reports"]
    assert report["complete"]["steps_source"] == "repro_steps"
    assert report["gates"]["G3"] == {
        "pass": False,
        "reason": "steps: entry 3 of 3 is not a UI action: 'The note was not saved'"}
    assert report["complete"]["complete_if_steps_carried"] is False


def test_a_list_with_no_text_falls_back_to_the_steps_text(tmp_path):
    """Step entries with no text give no `repro_steps`; the customer then sees only the
    `steps` text, which is the summary repeated."""
    q = _scored(tmp_path, _fail(code_investigation=None, steps=[{"step": 1, "status": "failed"}]))
    (report,) = q["reports"]
    assert report["customer_report"]["repro_steps"] == []
    assert report["complete"]["steps_source"] == "steps"
    assert report["gates"]["G3"]["pass"] is False
    assert "repeat the summary" in report["gates"]["G3"]["reason"]


def test_g3_and_the_replay_brief_read_the_same_steps():
    """One helper picks the steps for G3 and for G4's brief, so they cannot drift."""
    from qualgentbench import quality_replay as qr
    for repro, text in ((["Open the app", "Tap Save"], "the summary"),
                        ([], NUMBERED), (["  ", ""], NUMBERED)):
        report = _report(steps=text, repro_steps=tuple(repro))
        shown, _ = rq.customer_steps(report)
        assert qr.replay_fields(report.as_dict())["steps"] == shown
        assert rq.customer_steps(report.as_dict()) == rq.customer_steps(report)
    assert rq.customer_steps(_report(repro_steps=("Tap Save",)))[1] == rq.STEPS_FROM_REPRO
    assert rq.customer_steps(_report())[1] == rq.STEPS_FROM_TEXT


def test_a_report_whose_bug_carries_an_action_list_passes(tmp_path):
    q = _scored(tmp_path, _fail(code_investigation=NUMBERED, steps=None))
    (report,) = q["reports"]
    assert report["gates"]["G3"] == {
        "pass": True, "reason": "observed, expected and steps (4 entries, 4 UI actions)"}
    assert report["complete"]["steps_source"] == "steps"
    assert report["complete"]["agent_steps"] is False
    # `complete_if_steps_carried` now equals G3's answer.
    assert report["complete"]["complete_if_steps_carried"] is True
    # G3 passed and G1 passed, but G2 and G4 are not known here: never "ready".
    assert report["customer_ready"] is not True


def test_each_missing_part_is_named_in_the_reason(tmp_path):
    q = _scored(tmp_path, _fail(code_investigation=NUMBERED, expected=None))
    (report,) = q["reports"]          # one side missing: the bug keeps neither
    assert report["gates"]["G3"] == {
        "pass": False, "reason": "no observed result; no expected result"}
    assert (report["complete"]["observed"], report["complete"]["expected"],
            report["complete"]["steps"]) == (False, False, True)
    assert report["complete"]["complete_if_steps_carried"] is False


def test_a_findings_entry_has_no_steps_and_fails(tmp_path):
    """A rendered findings entry has observed and expected but no steps text and no
    agent step list, so G3 and the carried figure are both false, by construction."""
    q = _scored(tmp_path, None)
    (report,) = q["reports"]
    assert report["customer_report"]["report_source"] == "findings"
    assert report["gates"]["G3"] == {"pass": False, "reason": "steps: no steps"}
    assert report["complete"]["observed"] and report["complete"]["expected"]
    assert report["complete"]["agent_steps_reason"] == "no steps"
    assert report["complete"]["complete_if_steps_carried"] is False


def test_a_findings_entry_with_repro_steps_passes(tmp_path):
    """Brief v4 (QUA-3725): a findings entry may carry its own `repro_steps` list. The
    rendering stores it as the bug's `repro_steps` under the report tool's rules, and
    G3 judges it like a call's step list."""
    steps = ["Open the notes list", "Tap the add button", "Type Milk", "Tap Save",
             "Verify the note is listed"]
    q = _scored(tmp_path, None, repro_steps=steps)
    (report,) = q["reports"]
    shown = report["customer_report"]
    assert shown["report_source"] == "findings"
    assert shown["repro_steps"] == steps and shown["agent_steps"] == steps
    assert shown["steps"] == ""
    assert report["gates"]["G3"]["pass"] is True, report["gates"]["G3"]
    assert report["complete"]["steps_source"] == rq.STEPS_FROM_REPRO
    assert report["complete"]["complete_if_steps_carried"] is True


def test_findings_repro_steps_that_are_not_steps_still_fail(tmp_path):
    """The list is judged, not merely present: one entry, or run narration, fails."""
    q = _scored(tmp_path, None, repro_steps=["Tap Save"])
    assert q["reports"][0]["gates"]["G3"]["pass"] is False
    q = _scored(tmp_path, None, name="ep2",
                repro_steps=["Tap Save", "Could not save the dose; the form reset."])
    assert q["reports"][0]["gates"]["G3"]["pass"] is False


def test_findings_repro_steps_are_sanitised_and_bounded(tmp_path):
    long = "Tap " + "x" * (rq.REPRO_STEP_MAX + 50)
    steps = ["Type password: hunter2 in Password", long, "", 7,
             *[f"Tap item {i}" for i in range(rq.REPRO_STEPS_MAX + 5)]]
    report = rq.customer_report_from_finding(
        {**_entry(3, "x", "y", "z"), "repro_steps": steps}, 0)
    assert report.repro_steps[0] == f"Type password={rq.REDACTED} in Password"
    assert len(report.repro_steps[1]) == rq.REPRO_STEP_MAX
    assert len(report.repro_steps) == rq.REPRO_STEPS_MAX
    assert report.agent_steps == tuple(steps)            # the raw list, unchanged


def test_a_findings_entry_without_the_list_renders_as_before():
    """A report saved before brief v4 has no `repro_steps` key; one with a malformed
    value (not a list) gives no steps. Neither raises."""
    for extra in ({}, {"repro_steps": None}, {"repro_steps": "Tap Save"},
                  {"repro_steps": {"a": 1}}):
        report = rq.customer_report_from_finding({**_entry(3, "x", "y", "z"), **extra}, 0)
        assert report.repro_steps == () and report.agent_steps == ()


def test_steps_parsed_from_findings_reach_g3(tmp_path):
    """End to end on the scorer's side: `journey.parse_report` keeps the list, the
    verdict's report dict carries it, and the rendering G3 reads gets it."""
    from qualgentbench import journey
    text = (
        "verdict: fail\n"
        "bugs:\n"
        "  - step: 3\n"
        '    screen: "Notes"\n'
        '    observed: "The note is missing"\n'
        '    expected: "The note is listed"\n'
        '    description: "saving loses it"\n'
        "    repro_steps:\n"
        '      - "Open the notes list"\n'
        '      - "Tap the add button"\n'
        '      - "Tap Save"\n'
    )
    (bug,) = journey.parse_report(text).bugs
    saved = {**bug.as_dict(), "matched": "save-bug"}
    d = _saved(tmp_path, {"report_source": "findings_file", "reports": [saved]})
    (report,) = rq.score_episode(d)["reports"]
    assert report["customer_report"]["repro_steps"] == [
        "Open the notes list", "Tap the add button", "Tap Save"]
    assert report["gates"]["G3"]["pass"] is True


def test_g3_runs_on_invalid_reports_and_not_on_neutral_ones(tmp_path):
    reports = [_entry(1, "Total: 4", "Total: 3", "the total looks wrong"),      # false
               {**_entry(3, "Empty list", "One note", "list is empty"),
                "consequence_of": "save-bug"}]                                  # neutral
    d = _saved(tmp_path, {"report_source": "findings_file", "reports": reports})
    false, neutral = rq.score_episode(d)["reports"]
    assert false["gates"]["G1"]["pass"] is False and false["gates"]["G3"]["pass"] is False
    assert neutral["gates"] == {} and neutral["complete"] is None
    assert rq.score_episode(d)["totals"]["complete"]["evaluated"] == 1


def test_g3_is_registered_as_a_headline_gate_and_is_deterministic(tmp_path):
    assert [(g.id, g.name) for g in rq.GATES if g.id == "G3"] == [("G3", "complete")]
    assert "G3" in rq.HEADLINE_GATES
    d = _saved(tmp_path, {"report_source": "findings_file", "reports": [
        {**_entry(3, "The note is missing", "The note is listed", "lost"),
         "matched": "save-bug"}]}, _claude([_report_call(_fail(steps=AGENT_STEPS))]))
    first = rq.write_quality(d).read_bytes()
    assert rq.write_quality(d).read_bytes() == first
    assert json.loads(first)["totals"]["complete"]["complete_if_steps_carried"] == 1
