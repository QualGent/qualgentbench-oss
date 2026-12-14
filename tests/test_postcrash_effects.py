"""QUA-3796: a crash whose app comes back on its own screen is credited for the state that
screen shows.

On android-35 a crash does not always leave the app. The process can restart onto the
screen it died on, with no dialog, or the crash can happen on a background thread and
show nothing. A tester who does not read logcat then reports what that screen shows.
Examples: the Groups tab still reads "No items found.", the task's button still says
"Mark completed", the event list is empty, the viewer "unexpectedly closed". QUA-2802
listed the effect wording for crashes that leave the app. These reports matched nothing,
so each was counted as a missed bug AND a false report.

The reports below are copied from saved episodes. In every one the fault marker fired.
The wording added to the lists names what the app draws. It never negates the brief's
outcome ("not listed", "not saved"), because anyone can write that without opening the
app. Each case is checked in both directions: the clean build matches nothing, a report
of another symptom on the seeded build matches nothing, and the brief's negated outcome
is still refused.
"""

from __future__ import annotations

import pytest

from qualgentbench import bugs, journey


def _task(app_id: str, tid: str):
    suite = next(s for s in bugs.load_apps() if s["app"]["id"] == app_id)
    return next(t for t in journey.journey_tasks(suite) if t.id == tid)


def _match(app_id: str, tid: str, *, step: int | None = 5, observed: str = "",
           expected: str = "", description: str = "") -> str | None:
    report = journey.BugReport(step=step, screen="", observed=observed, expected=expected,
                               description=description)
    return journey.match_report(report, _task(app_id, tid).bug_spec)


# (app, case, step, observed, description, the seeded crash it describes)
SEEN = [
    # The process restarted onto the Groups tab, which drew its empty state.
    ("fossify-contacts", "contacts-create-group", 5, "No items found.",
     "After creating a group named Friends under Phone storage, the Groups tab still shows "
     "'No items found.' and does not list the newly created group.",
     "empty-group-count-crash"),
    # task-complete-crash dies on a background thread before the completion is recorded.
    ("fossify-calendar", "cal-complete-task", 5, "Mark completed",
     'Tapping "Mark completed" closed the task screen, but when the task is reopened the '
     'button still says "Mark completed" instead of offering to mark it incomplete.',
     "task-complete-crash"),
    ("fossify-calendar", "cal-complete-task", 5, "Mark completed",
     "After tapping 'Mark completed', the app returned to the event list. But reopening "
     "'Taxes' shows the Edit Task screen with the button still labeled 'Mark completed'.",
     "task-complete-crash"),
    ("fossify-calendar", "cal-complete-task", 5, "Taxes",
     "The event list row for Taxes looks identical to before Mark completed was tapped: "
     "normal text with the task icon and time 11:00 AM, no strikethrough or dimming.",
     "task-complete-crash"),
    # all-day-save-crash: the editor closes and nothing is saved.
    ("fossify-calendar", "cal-create-all-day-event", 5, "No upcoming events.",
     'After entering the title "Vacation", turning on All-day and tapping Save, the editor '
     "closed with no error, but the event is not listed anywhere. The month view shows "
     "nothing on September 16, and the Simple event list is empty.",
     "all-day-save-crash"),
    # The process restarted onto the album.
    ("fossify-gallery", "gallery-rename-in-viewer", 4, "Search in QGB",
     "After tapping OK, the viewer unexpectedly closed and the QGB album appeared before "
     "Back was pressed.",
     "viewer-rename-crash"),
]


@pytest.mark.parametrize("app_id,case,step,observed,description,bug", SEEN,
                         ids=[f"{c}:{i}" for i, (_, c, *_r) in enumerate(SEEN)])
def test_the_post_crash_state_names_the_seeded_crash(app_id, case, step, observed,
                                                       description, bug):
    assert _match(app_id, f"{case}~seeded", step=step, observed=observed,
                  description=description) == bug


@pytest.mark.parametrize("app_id,case,step,observed,description,bug", SEEN,
                         ids=[f"{c}:{i}" for i, (_, c, *_r) in enumerate(SEEN)])
def test_the_same_report_on_the_clean_build_is_still_false(app_id, case, step, observed,
                                                             description, bug):
    assert _match(app_id, f"{case}~clean", step=step, observed=observed,
                  description=description) is None


# The brief's outcome negated. A blind writer can produce these, so they earn nothing.
NEGATED = [
    ("fossify-contacts", "contacts-create-group",
     "The group Friends is not listed on the Groups tab after choosing Phone storage."),
    ("fossify-calendar", "cal-create-all-day-event",
     "The event Vacation is not saved as an all-day event and is not listed."),
    ("fossify-calendar", "cal-complete-task",
     "The task Taxes is not marked completed and its screen does not offer to mark it "
     "incomplete."),
]


@pytest.mark.parametrize("app_id,case,description", NEGATED,
                         ids=[c for _, c, _d in NEGATED])
def test_the_brief_outcome_negated_is_still_refused(app_id, case, description):
    assert _match(app_id, f"{case}~seeded", description=description) is None


# A seeded-build report of a different symptom is not the crash.
UNRELATED = [
    ("fossify-contacts", "contacts-create-group",
     "The Contacts tab label at the bottom is misaligned with its icon."),
    ("fossify-calendar", "cal-complete-task",
     "The time picker in the task editor shows 24-hour format although the device uses "
     "12-hour time."),
    ("fossify-calendar", "cal-create-all-day-event",
     "The All-day switch label is cut off on the right edge of the editor."),
]


@pytest.mark.parametrize("app_id,case,description", UNRELATED,
                         ids=[c for _, c, _d in UNRELATED])
def test_an_unrelated_seeded_report_is_not_the_crash(app_id, case, description):
    assert _match(app_id, f"{case}~seeded", description=description) is None


def test_every_crash_vocabulary_matches_both_word_orders():
    """A list that says `closed unexpectedly` also matches `unexpectedly closed` and
    `unexpectedly closes`: the normaliser joins tenses (QUA-3830) but does not reorder
    words, and testers write both orders (QUA-3796)."""
    missing = []
    for suite in bugs.load_apps():
        doc = journey.load_cases(suite["app"]["id"]) or {}
        for d in doc.get("defects") or []:
            syms = [str(s) for s in d.get("symptoms") or []]
            if "closed unexpectedly" not in {s.lower() for s in syms}:
                continue
            for prose in ("it unexpectedly closed", "it unexpectedly closes"):
                if not any(journey.phrase_in(s, journey.normalise_phrase(prose)) for s in syms):
                    missing.append(f"{suite['app']['id']}:{d['id']}:{prose}")
    assert missing == []
