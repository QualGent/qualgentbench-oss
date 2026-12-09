"""A symptom of the form "still shows ..." is listed with every display verb and tense.

`match_report` matches a symptom phrase word for word (`journey._word`), so a list that
says "still shows" does not match a report that says "still displays". A lab episode on
birday-edit-date~seeded reported "the event list row ... still displays January 21,
1975" after the date edit. The fault had fired and the verdict was FAIL, but the report
matched nothing: the bug was counted as missed and the report as false.

The fix is corpus wording, not a scorer change. Every symptom list that has a phrase
"still <display verb> <rest>" also lists the same phrase with each other display verb
form (`ACTIVE`). A bare phrase ("still shows", "still listed") also gets the passive and
list forms (`FORMS`), because "X is still shown / still listed" says the same thing.
Each new phrase names what the app draws: an old value that stays on the screen. None
negates the brief's outcome.

Each case is checked in both directions: the clean build matches nothing, and a report
of another symptom on the seeded build matches nothing.
"""

from __future__ import annotations

import re

import pytest

from qualgentbench import bugs, journey

# Display verbs that take an object: "the row still displays January 21".
ACTIVE = ("shows", "showed", "showing", "displays", "displayed", "displaying",
          "reads", "read", "reading", "says", "said", "saying")
# A bare phrase also takes the passive and list forms: "David is still shown / listed".
FORMS = ACTIVE + ("shown", "lists", "listed", "listing")

_FAMILY_RE = re.compile(r"^still (" + "|".join(FORMS) + r")(?: (.+))?$")


def _family_rest(phrase: str) -> str | None:
    """The words after the verb of a "still <verb> ..." phrase ("" for a bare phrase), or
    None when the phrase is not one. A phrase with words after a passive or list form
    ("still listed as alpha") is not in the family: "still says as alpha" is not English."""
    m = _FAMILY_RE.match(phrase)
    if not m:
        return None
    if m.group(2) and m.group(1) not in ACTIVE:
        return None
    return m.group(2) or ""


def test_every_still_shows_phrase_lists_every_display_verb():
    """A list that has "still <verb> <rest>" has it with every verb form. The token
    matcher does not stem or swap verbs, and testers write all of them."""
    missing = []
    for suite in bugs.load_apps():
        doc = journey.load_cases(suite["app"]["id"]) or {}
        for d in doc.get("defects") or []:
            syms = {str(s).lower() for s in d.get("symptoms") or []}
            for rest in {r for r in (_family_rest(s) for s in syms) if r is not None}:
                for verb in (ACTIVE if rest else FORMS):
                    phrase = f"still {verb} {rest}".strip()
                    if phrase not in syms:
                        missing.append(f"{suite['app']['id']}:{d['id']}: {phrase}")
    assert missing == []


def _task(app_id: str, tid: str):
    suite = next(s for s in bugs.load_apps() if s["app"]["id"] == app_id)
    return next(t for t in journey.journey_tasks(suite) if t.id == tid)


def _match(app_id: str, tid: str, *, step: int | None, observed: str = "",
           expected: str = "", description: str = "") -> str | None:
    report = journey.BugReport(step=step, screen="", observed=observed, expected=expected,
                               description=description)
    report.grounded = True
    return journey.match_report(report, _task(app_id, tid).bug_spec)


# (app, case, step, observed, expected, description, the seeded bug it describes)
SEEN = [
    # Lab unit birday/birday-edit-date~seeded (fault fired, verdict FAIL): unmatched before.
    ("birday", "birday-edit-date", 4, "January 21, 1975 - 51▶52 years",
     "January 23, 1975 - 51▶52 years",
     "After changing David Okafor's birth date to Jan 23, 1975 and tapping Update event, "
     "the event list row (and upcoming card) still displays January 21, 1975.",
     "edit-not-saved"),
    # A saved orgzly episode: before, a consequence of another report's catch only.
    ("orgzly", "orgzly-delete-note", None, "Contains 33 notes", "",
     "After the confirmed delete, the notebook card still says 'Contains 33 notes' and "
     "'Not modified', so the delete never took effect.",
     "note-delete-ignored"),
]


@pytest.mark.parametrize("app_id,case,step,observed,expected,description,bug", SEEN,
                         ids=[c for _, c, *_r in SEEN])
def test_a_still_displays_report_names_the_seeded_bug(app_id, case, step, observed,
                                                      expected, description, bug):
    assert _match(app_id, f"{case}~seeded", step=step, observed=observed,
                  expected=expected, description=description) == bug


@pytest.mark.parametrize("app_id,case,step,observed,expected,description,bug", SEEN,
                         ids=[c for _, c, *_r in SEEN])
def test_the_same_report_on_the_clean_build_is_still_false(app_id, case, step, observed,
                                                             expected, description, bug):
    assert _match(app_id, f"{case}~clean", step=step, observed=observed,
                  expected=expected, description=description) is None


# A seeded-build report of a different symptom is not the bug.
UNRELATED = [
    ("birday", "birday-edit-date",
     "The zodiac sign on David Okafor's details screen is drawn with a cut-off icon."),
    ("orgzly", "orgzly-delete-note",
     "The notebook toolbar title overlaps the overflow menu icon."),
]


@pytest.mark.parametrize("app_id,case,description", UNRELATED,
                         ids=[c for _, c, _d in UNRELATED])
def test_an_unrelated_seeded_report_is_not_the_bug(app_id, case, description):
    assert _match(app_id, f"{case}~seeded", step=4, description=description) is None
