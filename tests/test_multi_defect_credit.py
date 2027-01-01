"""Scorer 17 (QUA-3956): one report may be credited for several seeded defects, a report of
a missed defect is not closed as a consequence of a found one, and a report that lists
screen values collects nothing extra. The wordings are from the two pilot runs."""

from __future__ import annotations

import pytest
import yaml

from qualgentbench import journey, view
from test_bugs import _obs, _transcript
from test_journey import _task, _write

WRONG = ["wrong_value"]
#: uhabits: two wrong labels on one screen, and a functional defect.
HABIT_DEFECTS = {
    "frequency-label-off-by-one": {"kind": "display", "symptom_classes": WRONG,
                                   "symptoms": ["wrong frequency", "one fewer"]},
    "reminder-label-hour-late": {"kind": "display", "symptom_classes": WRONG,
                                 "symptoms": ["9:00", "an hour late"]},
    "unarchive-offered": {"kind": "display", "symptom_classes": ["extra_item"],
                          "symptoms": ["unarchive", "should not be there"]},
}
HABIT_SIDE = [
    {"bug": "frequency-label-off-by-one", "marker": "2 times per week", "texts": ["2 times per week"]},
    {"bug": "reminder-label-hour-late", "marker": "9:00 AM", "texts": ["9:00 AM"]},
    {"bug": "unarchive-offered", "marker": "Unarchive", "texts": ["Unarchive"]},
]
HABIT_SCREENS = ("Stretch 2 times per week 9:00 AM Did you stretch today?",
                 "Edit habit Stretch 3 times per week 8:00 AM", "Archive Unarchive Delete")
#: The report of unit bd0d9fcf.
TWO_LABELS = {
    "step": 4, "screen": "Stretch", "symptom": "wrong_value",
    "location": "Frequency and reminder labels under the habit title on the Stretch screen",
    "observed": "2 times per week", "expected": "3 times per week",
    "description": "The Stretch habit screen shows '2 times per week' and '9:00 AM' under the "
                   "title, while the Edit habit form for the same habit shows '3 times per week' "
                   "and '8:00 AM' — the values actually set at creation. The detail screen "
                   "disagrees with the habit's stored settings, and the discrepancy persisted "
                   "after saving the question 'Did you stretch today?'."}

#: simpletimetracker: the edit that is not saved (blocking) beside the doubled goal label.
TIMER_DEFECTS = {
    "goal-duration-label-doubled": {"kind": "display", "symptom_classes": WRONG,
                                    "symptoms": ["2h", "doubled"]},
    "activity-rename-not-saved": {"kind": "functional",
                                  "symptom_classes": ["unchanged_value", "missing_item"],
                                  "symptoms": ["not saved", "still shows"]},
}
TIMER_SIDE = [{"bug": "goal-duration-label-doubled", "marker": "2h", "texts": ["2h"]}]
TIMER_SCREENS = ("Change activity Reading Fiction only Default duration 15m", "Goal Session 2h")
#: The reports of unit 4bb457f1.
NOT_SAVED = {
    "step": 3, "screen": "Change activity", "symptom": "unchanged_value",
    "location": "Activity edit dialog save path",
    "observed": 'Note field shows "Fiction only" and Default duration selector shows "15m" after saving',
    "expected": 'Note field shows "Non-fiction only" and Default duration selector shows "1h" after saving',
    "description": "After long-pressing Reading, changing the note and the default duration and "
                   "tapping SAVE, the dialog closed without any error, but the changes were not "
                   "persisted. Reopening the edit dialog shows the old values \"Fiction only\" "
                   "and \"15m\"."}
GOAL = {"step": 1, "screen": "Goal", "symptom": "wrong_value", "location": "Goal field in the activity edit dialog",
        "observed": 'Goal field shows "2h" after saving', "expected": 'Goal field shows "1h"',
        "description": "The goal picker in the edit dialog stores double the displayed duration."}


def _score(defects, side, reports, screens, *, version="seeded", blocking=None, active=None, **texts):
    spec = {"mode": "journey", "app_id": "app", "case_id": "c", "version": version,
            "active_bugs": (list(defects) if active is None else active) if version == "seeded" else [],
            "expected": "FAIL" if blocking and version == "seeded" else "PASS", "blocking": blocking,
            "blocking_texts": [], "side": side, "defects": defects, "known_behaviours": [],
            "oracle": {"mode": "db", "expect": {"db": "x"}, "evidence": []},
            "oracle_result": "holds", "truth_agrees": True, **texts}
    body = "\n" + yaml.safe_dump(reports, sort_keys=False, allow_unicode=True, width=10_000)
    return journey.journey_verdict(
        _transcript(*[_obs(s) for s in screens], _write("fail" if blocking else "pass", body)),
        "m", _task(spec)).metrics


def _habit(*reports, **kw):
    return _score(HABIT_DEFECTS, HABIT_SIDE, list(reports), kw.pop("screens", HABIT_SCREENS), **kw)


def _timer(*reports, **kw):
    kw.setdefault("echo_texts", ["15m", "Fiction only"])
    return _score(TIMER_DEFECTS, TIMER_SIDE, list(reports), kw.pop("screens", TIMER_SCREENS),
                  blocking="activity-rename-not-saved", **kw)


# ── E1: one report, two defects ───────────────────────────────────────────────

def test_a_report_that_quotes_two_wrong_values_is_credited_for_both():
    m = _habit(TWO_LABELS)
    assert m["bugs_found"] == ["frequency-label-off-by-one", "reminder-label-hour-late"]
    assert m["bugs_missed"] == ["unarchive-offered"] and m["false_reports"] == 0
    [r] = m["reports"]
    assert r["matched"] == "frequency-label-off-by-one" and r["route"] == "structured"
    assert r["also_matched"] == ["reminder-label-hour-late"]
    assert view._matched_label(r) == "frequency-label-off-by-one + reminder-label-hour-late"


def test_it_is_one_false_report_on_a_clean_build():
    m = _habit(TWO_LABELS, version="clean")
    assert m["false_reports"] == 1 and m["bugs_found"] == []
    assert "also_matched" not in m["reports"][0]


def test_a_defect_that_is_not_switched_on_is_not_credited():
    m = _habit(TWO_LABELS, active=["frequency-label-off-by-one"])
    assert m["bugs_found"] == ["frequency-label-off-by-one"]
    assert "also_matched" not in m["reports"][0]


@pytest.mark.parametrize("description, why", [
    ("The habit screen shows '2 times per week' and '9:00 AM' under the title.", "no claim about 9:00 AM"),
    ("The header shows '2 times per week', the form '3 times per week', and a reminder is set.",
     "no sighting of 9:00 AM"),
    ("The header shows '2 times per week' beside '9:00 AM', and should show '3 times per week' "
     "beside '10:00 AM'.", "10:00 AM was never on the device"),
    ("The header shows '2 times per week'. The reminder '9:00 AM' is set. The form has '8:00 AM'.",
     "the claim is in another sentence"),
])
def test_a_second_defect_needs_its_own_evidence(description, why):
    m = _habit(dict(TWO_LABELS, description=description))
    assert m["bugs_found"] == ["frequency-label-off-by-one"], why


def test_the_symptom_phrase_is_a_claim_and_the_class_is_a_gate():
    text = ("The header shows '2 times per week', one fewer than entered. "
            "The menu also has 'Unarchive', which should not be there.")
    with_class = _habit(dict(TWO_LABELS, description=text))
    assert with_class["bugs_found"] == ["frequency-label-off-by-one"]
    plain = {k: v for k, v in TWO_LABELS.items() if k not in ("symptom", "location")}
    assert _habit(dict(plain, description=text))["bugs_found"] == \
        ["frequency-label-off-by-one", "unarchive-offered"]


def test_a_blocking_string_needs_the_clean_builds_value():
    """Unit b3f252bc: a report of a wrong list balance quotes correct balances that the
    other defect's screen diff happens to hold."""
    defects = {"list-balance-tenfold": {"kind": "display", "symptom_classes": WRONG, "symptoms": ["ten times"]},
               "search-opens-other": {"kind": "functional", "symptom_classes": WRONG, "symptoms": ["wrong card"]}}
    side = [{"bug": "list-balance-tenfold", "marker": "0 points", "texts": ["450 points"]}]
    report = {"step": 5, "symptom": "wrong_value", "location": "the card list", "observed": "450 points",
              "expected": "45 points",
              "description": "The list multiplies every balance; the dialogs show 'Current balance: 45 "
                             "points' and 'Current balance: 53 points'."}
    kw = dict(blocking="search-opens-other", blocking_texts=["Current balance: 45 points"])
    screens = ("450 points", "Current balance: 45 points", "Current balance: 53 points")
    m = _score(defects, side, [report], screens, absence_texts=["Current balance: 75 points"], **kw)
    assert m["bugs_found"] == ["list-balance-tenfold"]
    m = _score(defects, side, [report], screens, absence_texts=["Current balance: 53 points"], **kw)
    assert m["bugs_found"] == ["list-balance-tenfold", "search-opens-other"]


# ── spray reports collect nothing extra ───────────────────────────────────────

def test_a_list_of_screen_values_does_not_collect_defects():
    values = ["Stretch", "2 times per week", "9:00 AM", "Unarchive", "3 times per week", "8:00 AM",
              "Did you stretch today?"]
    listing = "The screens show " + ", ".join(f"'{v}'" for v in values) + "."
    for symptom in (None, *journey.SYMPTOM_CLASSES):
        for observed in ("the screen", listing, ", ".join(values)):
            report = {"step": 1, "observed": observed, "expected": ", ".join(values), "description": listing}
            if symptom:
                report.update(symptom=symptom, location="the screen")
            m = _habit(report)
            assert len(m["bugs_found"]) <= 1, (symptom, observed)


def test_the_list_limit_is_what_stops_it():
    """The same values, short enough not to be a list, state two wrong and two right
    values: that is the honest report."""
    values = ["2 times per week", "9:00 AM", "3 times per week", "8:00 AM"]
    m = _habit({"step": 1, "observed": "the screen",
                "description": "I saw " + ", ".join(f"'{v}'" for v in values) + "."})
    assert len(m["bugs_found"]) == 2


# ── E2: a missed defect is not a consequence of a found one ───────────────────

def test_an_echo_text_quoted_in_a_sentence_counts_when_the_device_showed_it():
    m = _timer(NOT_SAVED, GOAL)
    assert m["bugs_found"] == ["activity-rename-not-saved", "goal-duration-label-doubled"]
    assert m["reports"][0]["route"] == "quoted_echo" and m["completed"] is True
    assert m["consequence_reports"] == 0 and m["false_reports"] == 0


def test_it_does_not_count_when_the_device_did_not():
    m = _timer(NOT_SAVED, GOAL, screens=("Goal Session 2h",))
    assert m["bugs_found"] == ["goal-duration-label-doubled"]


@pytest.mark.parametrize("change", [
    {"symptom": "crash"}, {"symptom": None, "location": ""},
    {"observed": 'The form shows "Fiction only club" after saving'},
    {"observed": 'Shown: "Fiction only", "a1", "b2", "c3", "d4", "e5", "f6"'},
])
def test_the_quoted_echo_route_is_narrow(change):
    m = _timer(dict(NOT_SAVED, description="the dialog looks odd", **change), GOAL)
    assert "activity-rename-not-saved" not in m["bugs_found"]


def test_a_report_of_a_missed_defect_reaches_the_adjudicator():
    """Without echo evidence the same wording matches nothing. It used to be closed as a
    consequence of the goal defect."""
    spec_texts = {"echo_texts": []}
    m = _timer(NOT_SAVED, GOAL, **spec_texts)
    [r, _goal] = m["reports"]
    assert r["matched"] is None and r["consequence_of"] is None
    assert m["false_reports"] == 1 and m["consequence_reports"] == 0
    bug = journey.BugReport(step=1, screen="", observed="", expected="", description="")
    assert journey.rules_outcome(bug, {"active_bugs": list(TIMER_DEFECTS)}) == journey.RULES_UNDECIDED


def test_a_quoted_string_of_the_missed_defect_is_enough_without_a_class():
    plain = {k: v for k, v in NOT_SAVED.items() if k not in ("symptom", "location")}
    m = _timer(plain, GOAL)
    assert m["reports"][0]["consequence_of"] is None and m["false_reports"] == 1


def test_an_effect_of_a_found_defect_is_still_a_consequence():
    """Nothing is missed, or the report fits nothing that is: the old rule stands."""
    effect = {"step": 5, "screen": "Records", "symptom": "wrong_value", "location": "Goal summary",
              "observed": "Goal summary", "description": "the goal duration summary total is unchanged"}
    m = _timer(GOAL, effect)
    assert m["bugs_missed"] == ["activity-rename-not-saved"]
    assert m["reports"][1]["consequence_of"] == "goal-duration-label-doubled"
    both = dict(effect, symptom="missing_item", description="the edit dialog lost its goal duration")
    m = _timer(NOT_SAVED, GOAL, both)
    assert m["bugs_missed"] == [] and m["consequence_reports"] == 1


@pytest.mark.parametrize("text, want", [
    ("shows '2 times per week' and '9:00 AM'", ["2 times per week", "9:00 am"]),
    ("the habit's \"Edit\" form didn't show `8:00 AM` or “3 km”", ["edit", "8:00 am", "3 km"]),
    ("Mom's list isn't here, 'x' is too short", []),
])
def test_quoted_values(text, want):
    assert journey.quoted_values(text) == want
