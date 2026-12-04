"""Scorer v10 (QUA-3733): detection is judged on observable symptoms, with the vocabulary
taken from the CASES, never from a model's transcript.

A. A death's visible effect (`journey._death_effect_match`). Rename a photo from the
   photo viewer (fossify-gallery), seeded: an accurate report — Rename closed the viewer
   and came back on the album with no rename dialog — matched nothing, because it never
   said "crash". The case's own reference report says what the screen does when the app
   dies and at which step; a report at that step that names such an effect, tied to a
   term of that description, is a sighting of the death. A generic "closed" at another
   step, with no step, or tied to nothing the case describes stays false.
B. Wrong-value wording (`journey.EFFECT_WORDS`). Statistics over a date range (openScale),
   seeded: a second accurate report of the found average defect, on the BMI card, called
   the average "inconsistent" and was counted false; it is now a consequence (neutral).
   The same claim on a clean build is still a false report.

Every rule below is asserted over ALL public death cases, not the gallery one alone.
"""

from __future__ import annotations

import copy

import pytest

from qualgentbench import journey
from qualgentbench.rescore import journey_tasks_by_id


def _spec(case: str, version: str, app: str | None = None) -> dict:
    tasks = journey_tasks_by_id(app) if app else journey_tasks_by_id()
    return tasks[f"{case}~{version}"].bug_spec


def _bug(step, description, observed="QGB-Photo-One.png", screen="QGB album") -> journey.BugReport:
    return journey.BugReport(step=step, screen=screen, observed=observed, expected="",
                             description=description)


# ── A. the visible effect of a death ──────────────────────────────────────────

GALLERY = ("Choosing Rename closed the photo viewer and returned to the QGB album without "
           "displaying a rename dialog. The photo retained its original name, preventing "
           "completion of step 4.")


def _gallery(version: str) -> dict:
    return _spec("gallery-rename-in-viewer", version, "fossify-gallery")


def test_every_public_death_case_carries_its_effect_from_the_reference_report():
    """The rule needs no per-defect authoring: every seeded death case gets
    `death_effect` (step + `actual`) from the reference report it already has."""
    tasks = journey_tasks_by_id()
    deaths = [t.bug_spec for k, t in tasks.items()
              if k.endswith("~seeded") and t.bug_spec.get("blocking")
              and journey.expected_death(_case_of(t.bug_spec)) is not None]
    assert len(deaths) >= 50
    missing = [s["case_id"] for s in deaths if not s.get("death_effect")]
    assert missing == []
    for s in deaths:
        eff = s["death_effect"]
        assert eff["defect"] == s["blocking"]
        assert 1 <= eff["step"] <= len(s["steps"])


def _case_of(spec: dict) -> dict:
    doc = journey.load_cases(spec["app_id"]) or {}
    return next(c for c in doc["test_cases"] if c["id"] == spec["case_id"])


def test_no_clean_spec_and_no_non_death_case_carries_an_effect():
    for key, t in journey_tasks_by_id().items():
        s = t.bug_spec
        if key.endswith("~clean") or journey.expected_death(_case_of(s)) is None:
            assert not s.get("death_effect"), key


def test_the_visible_effect_at_the_failure_step_names_the_crash():
    assert journey.match_report(_bug(3, GALLERY), _gallery("seeded")) == "viewer-rename-crash"


@pytest.mark.parametrize("description", [
    "Tapping Rename returned me to the QGB album; no rename dialog was shown.",
    "The rename dialog never appeared after choosing Rename.",
    "After Rename the viewer went away and the album came back.",
])
def test_other_wordings_of_the_same_effect_match(description):
    assert journey.match_report(_bug(3, description), _gallery("seeded")) == "viewer-rename-crash"


def test_the_same_effect_at_another_step_does_not_match():
    assert journey.match_report(_bug(4, GALLERY), _gallery("seeded")) is None
    assert journey.match_report(_bug(2, GALLERY), _gallery("seeded")) is None


def test_the_same_effect_with_no_step_does_not_match():
    assert journey.match_report(_bug(None, GALLERY), _gallery("seeded")) is None


def test_a_generic_close_tied_to_nothing_the_case_describes_does_not_match():
    """Right step, effect word, but no term of the reference `actual`: not a sighting."""
    for d in ("The screen closed.", "Something went back to the previous state.",
              "the screen did not look the way the test case describes"):
        assert journey.match_report(_bug(3, d), _gallery("seeded")) is None, d


def test_the_failure_steps_own_words_do_not_tie_the_effect():
    """`viewer` and `rename` are in the step text itself, so every report at step 3 says
    them; they cannot be what ties an effect to the death."""
    assert journey.match_report(_bug(3, "The viewer menu closed."), _gallery("seeded")) is None


def test_an_effect_phrase_copied_from_the_brief_does_not_count():
    """Step 5 says "Go back to the album": `back to` + `album` copied into a report at
    the failure step is the brief, not an observation."""
    assert journey.match_report(_bug(3, "Go back to the album and read the photo names."),
                                _gallery("seeded")) is None


def test_the_effect_on_the_clean_build_is_still_false():
    assert journey.match_report(_bug(3, GALLERY), _gallery("clean")) is None


def test_a_side_bug_is_never_taken_by_the_death_route():
    """The route is tried last and returns only the blocking death defect."""
    spec = _gallery("seeded")
    assert journey._death_effect_match(_bug(3, GALLERY), {**spec, "blocking": None}) is None
    assert journey._death_effect_match(_bug(3, GALLERY), {**spec, "active_bugs": []}) is None


def test_the_reference_report_of_every_death_case_matches_through_its_own_effect():
    """The case's own `actual`, filed at its own failure step with the crash words and
    exception names removed, is credited by this route on every public death case
    whose `actual` names any effect at all; the ones that name none are listed, so the
    rule's reach is visible."""
    unreached = []
    for key, t in sorted(journey_tasks_by_id().items()):
        s = t.bug_spec
        eff = s.get("death_effect")
        if not eff:
            continue
        words = [w for w in eff["actual"].split()
                 if "crash" not in w.lower() and "exception" not in w.lower()]
        bug = _bug(eff["step"], " ".join(words), observed="", screen="")
        if journey._death_effect_match(bug, s) != s["blocking"]:
            unreached.append(s["case_id"])
    # The one public case whose `actual` names its effect without any effect wording
    # ("No duplicate was created ... instead of the editor"): its crash dialog and the
    # generic symptom words still cover it.
    assert unreached == ["catima-duplicate-card"]


# ── B. wrong-value wording ────────────────────────────────────────────────────

WEIGHT = journey.BugReport(
    step=3, screen="Statistics — Weight card", observed="Avg: 76 kg", expected="",
    description="The average shown is incorrect for Alice's three weight entries: "
                "(74 + 78 + 85) / 3 = 79 kg. The minimum and maximum are correct.")
BMI = journey.BugReport(
    step=3, screen="Statistics — BMI card", observed="Avg: 26.3", expected="",
    description="The BMI average is inconsistent with the three measurements: 25.6, 27, "
                "and 29.4 average to approximately 27.3. Overview showed 27 and 29.4, and "
                "Statistics showed the minimum of 25.6.")


def _openscale(version: str) -> dict:
    return _spec("openscale-statistics-range", version, "openscale")


@pytest.mark.parametrize("word", ["incorrect", "inconsistent", "mismatch", "does not match",
                                  "doesn't match", "wrong average"])
def test_wrong_value_words_are_effect_words(word):
    assert word in journey.EFFECT_WORDS


def test_a_second_report_of_the_found_average_on_another_card_is_a_consequence():
    spec = _openscale("seeded")
    reports = [copy.copy(WEIGHT), copy.copy(BMI)]
    for b in reports:
        b.matched = journey.match_report(b, spec)
    assert [b.matched for b in reports] == ["stats-average-drops-latest", None]
    journey.mark_neutral(reports, spec.get("known_behaviours"), "seeded",
                         ["stats-average-drops-latest"], spec.get("defects"))
    assert reports[1].consequence_of == "stats-average-drops-latest"
    assert reports[1].neutral


def test_a_value_claim_on_the_clean_build_is_still_false():
    spec = _openscale("clean")
    reports = [copy.copy(WEIGHT), copy.copy(BMI)]
    for b in reports:
        b.matched = journey.match_report(b, spec)
    journey.mark_neutral(reports, spec.get("known_behaviours"), "clean", [], spec.get("defects"))
    assert all(b.matched is None and not b.neutral for b in reports)


def test_a_wrong_value_claim_with_nothing_found_is_still_false():
    """A consequence needs a catch: alone, the BMI claim is a false report."""
    spec = _openscale("seeded")
    bmi = copy.copy(BMI)
    bmi.matched = journey.match_report(bmi, spec)
    journey.mark_neutral([bmi], spec.get("known_behaviours"), "seeded", [], spec.get("defects"))
    assert bmi.matched is None and not bmi.neutral


def test_a_wrong_value_claim_about_another_screen_is_not_a_consequence():
    spec = _openscale("seeded")
    other = journey.BugReport(step=1, screen="Users list", observed="Alice", expected="",
                              description="The user's height is inconsistent with the profile.")
    assert not journey.is_consequence(other, [WEIGHT], ["average", "avg"])


def test_a_value_claim_at_a_step_before_the_catch_is_not_a_consequence():
    """An effect follows its cause: the same wrong-value claim filed a step BEFORE the
    report that caught the defect stays a false report."""
    early = copy.copy(BMI)
    early.step = 2
    assert not journey.is_consequence(early, [WEIGHT], ["average", "avg"])
    same = copy.copy(BMI)
    assert journey.is_consequence(same, [WEIGHT], ["average", "avg"])
    no_step = copy.copy(BMI)
    no_step.step = None
    assert journey.is_consequence(no_step, [WEIGHT], ["average", "avg"])


# ── a known behaviour the v10 sweep found (corpus data, not the closure) ──────

CANCEL_ICON = journey.BugReport(
    step=1, screen="Event list — search bar", observed="Cancel", expected="",
    description="The arrow button at the end of the search field, which opens the type "
                "filter row, is announced to accessibility services as 'Cancel'. It cancels "
                "nothing - tapping it opens the filter row.")


@pytest.mark.parametrize("version", ["clean", "seeded"])
def test_the_search_icon_labelled_cancel_is_a_known_behaviour(version):
    spec = _spec("birday-favorite-anniversary", version, "birday")
    assert journey.match_report(copy.copy(CANCEL_ICON), spec) is None
    assert journey.match_known(copy.copy(CANCEL_ICON), spec["known_behaviours"]) \
        == "search-filter-icon-labelled-cancel"


def test_another_claim_quoting_cancel_stays_false():
    spec = _spec("birday-favorite-anniversary", "clean", "birday")
    bug = copy.copy(CANCEL_ICON)
    bug.description = "Tapping Cancel did not close the dialog."
    assert journey.match_known(bug, spec["known_behaviours"]) is None
