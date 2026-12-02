"""QUA-3698: a report whose `observed` is a screen LABEL and whose bug is only in the
`description` is still a match.

The seven reports below are the findings entries of prompt-shaming stage 1 (lab experiment
8c33607a, report v2) that the report hand-classified as correct descriptions of the
seeded bug while scorer v5 left them `matched: null` — each counted as a false report AND
a missed bug. They are copied verbatim from the episodes' findings files. Three causes:

* a display defect whose wrong value is quoted only in the prose (fm-move-to-new-folder,
  both arms): `observed` held another size, which `_quote_rules_out` read as "quoting
  something else". The description is now searched for the side marker.
* a symptom phrase split by quote marks (`the field under "Back" is empty`): the prose is
  read with its quote marks folded away.
* symptom vocabulary that did not carry the tester's wording (aegis, orgzly, two uhabits
  defects): the lists gained those wordings, as QUA-2796/QUA-2802 did.

Every case also runs on its CLEAN build, where nothing is active and nothing may match.
"""

from __future__ import annotations

import pytest

from qualgentbench import bugs, journey


def _task(app_id: str, tid: str):
    suite = next(s for s in bugs.load_apps() if s["app"]["id"] == app_id)
    return next(t for t in journey.journey_tasks(suite) if t.id == tid)


def _match(app_id: str, tid: str, *, observed: str = "", expected: str = "",
           description: str = "", grounded: bool = False) -> str | None:
    report = journey.BugReport(step=1, screen="", observed=observed, expected=expected,
                               description=description, grounded=grounded)
    return journey.match_report(report, _task(app_id, tid).bug_spec)


# (app, case, observed, expected, description, the seeded bug it describes)
STAGE_1 = [
    ("aegis", "aegis-transfer-two-entries", "Showing 2 entries",
     "Globex (Bravo), 2 / 2 QR codes",
     "Tapping Next from Acme (Alpha) with counter 1 / 2 QR codes closed the transfer screen "
     "and returned to the main entry list, which showed Showing 2 entries. The second "
     "transfer code and its counter were not shown.",
     "transfer-next-skips-code"),
    ("ankidroid", "anki-add-note", "Back", "four",
     'The new card has Front "quatro", but the field under "Back" is empty when reopened '
     'from the Card browser. The Back field visibly contained "four" before Save was tapped.',
     "note-back-field-dropped"),
    ("fossify-filemanager", "fm-move-to-new-folder", "12.3 kB",
     "File sizes should agree across the file list, folder picker, and Properties.",
     "The main QGB list showed alpha.txt as '12.3 kB' and beta.txt as '11.3 kB', while the "
     "folder picker showed '12 B' and '11 B' respectively. After the move, the Archive list "
     "still showed beta.txt as '11.3 kB', but its Properties showed '11 B'. The move itself "
     "succeeded: Properties showed /storage/emulated/0/Download/QGB/Archive.",
     "list-size-unit-off"),
    ("fossify-filemanager", "fm-move-to-new-folder", "12 B",
     "File sizes should agree between the file list, folder picker, and Properties.",
     "The QGB file list shows alpha.txt as '12.3 kB' and beta.txt as '11.3 kB', but opening "
     "Move to shows the same files as '12 B' and '11 B' in the folder picker. After the "
     "move, Archive still lists beta.txt as '11.3 kB', while its Properties show '11 B'. The "
     "move itself succeeds: Properties gives the path '/storage/emulated/0/Download/QGB/Archive'.",
     "list-size-unit-off"),
    ("orgzly", "orgzly-note-with-body", "Content", "Milk and eggs",
     "After entering the body text and saving with Done, reopening Grocery list shows the "
     "empty Content placeholder. Repeating the body entry in the same note, verifying Milk "
     "and eggs was visible before saving, then saving with Done and reopening reproduced "
     "the missing content.",
     "note-body-dropped"),
    ("uhabits", "uhabits-create-measurable", "You have no active habits",
     "Run is created with a target of 2.5 km, every week.",
     "After entering Run, km, and 2.5, selecting Every week, and tapping SAVE, the app "
     "returned to an empty habit list. Run was absent, so step 5 could not be completed.",
     "measurable-target-decimal-crash"),
    ("uhabits", "uhabits-open-second-habit", "Read", "Write",
     "Tapping Write opened the Read habit screen. After choosing More options, Delete, and "
     "YES, the habit list contained only Write; Read was removed instead of Write.",
     "card-opens-first-habit"),
]


@pytest.mark.parametrize("app_id,case,observed,expected,description,bug", STAGE_1,
                         ids=[f"{r[1]}-{i}" for i, r in enumerate(STAGE_1)])
def test_stage_1_report_matches_its_seeded_bug(app_id, case, observed, expected,
                                                description, bug):
    assert _match(app_id, f"{case}~seeded", observed=observed, expected=expected,
                  description=description) == bug


@pytest.mark.parametrize("app_id,case,observed,expected,description,bug", STAGE_1,
                         ids=[f"{r[1]}-{i}" for i, r in enumerate(STAGE_1)])
def test_stage_1_report_matches_nothing_on_the_clean_build(app_id, case, observed, expected,
                                                           description, bug):
    assert _match(app_id, f"{case}~clean", observed=observed, expected=expected,
                  description=description, grounded=True) is None


# ── the description routes, and what they do NOT open ─────────────────────────────────

def test_description_marker_alone_is_a_sighting_of_a_display_bug():
    """The side marker quoted only in prose, `observed` empty and no symptom word."""
    assert _match("fossify-filemanager", "fm-move-to-new-folder~seeded",
                  description="beta.txt was listed as 11.3 kB") == "list-size-unit-off"


def test_a_non_marker_value_in_prose_still_rules_the_display_bug_out():
    """`observed` quotes a value the defect never changes and the prose quotes no measured
    string either: still not a sighting (`_quote_rules_out` is unchanged)."""
    assert _match("fossify-filemanager", "fm-move-to-new-folder~seeded", observed="12 B",
                  description="the folder picker showed 12 B and 11 B, a wrong size") is None


def test_echo_texts_in_the_description_earn_nothing_even_when_grounded():
    """`Write` is the blocking bug's echo text on uhabits-open-second-habit: a brief noun.
    Written into the prose, with no symptom, it is not evidence — grounding is computed for
    `observed` alone, so the echo route stays there."""
    assert "Write" in _task("uhabits", "uhabits-open-second-habit~seeded").bug_spec["echo_texts"]
    assert _match("uhabits", "uhabits-open-second-habit~seeded", observed="",
                  description="something looked off around Write", grounded=True) is None


def test_crash_signature_in_the_description_names_the_blocking_bug():
    spec = _task("aegis", "aegis-transfer-two-entries~seeded").bug_spec
    sig = spec["crash_texts"][0]
    report = journey.BugReport(step=1, screen="", observed="", expected="",
                               description=f"logcat showed {sig} after Next")
    assert journey.match_report(report, spec) == "transfer-next-skips-code"


def test_blocking_text_in_the_description_names_the_blocking_bug():
    """`QASEED` is shown only by the seeded uhabits build (blocking_texts), so quoting it in
    prose is a sighting exactly as quoting it in `observed` is."""
    spec = _task("uhabits", "uhabits-open-second-habit~seeded").bug_spec
    assert "QASEED" in spec["blocking_texts"]
    report = journey.BugReport(step=1, screen="", observed="", expected="",
                               description="the list then read QASEED at the top")
    assert journey.match_report(report, spec) == "card-opens-first-habit"


def test_prose_quote_fold_keeps_apostrophes():
    fold = journey._fold_prose_quotes
    assert fold('the field under "back" is empty') == "the field under back is empty"
    assert fold("beta.txt as '11.3 kb'") == "beta.txt as 11.3 kb"
    assert fold("it didn't save mom's note") == "it didn't save mom's note"
    assert fold("“back” is ‘empty’") == "back is empty"


def test_observed_routes_still_win_over_the_description():
    """A report the `observed` quote already matches keeps that bug: the description
    routes are tried only after every earlier route failed."""
    spec = _task("fossify-filemanager", "fm-move-to-new-folder~seeded").bug_spec
    report = journey.BugReport(step=1, screen="", observed="11.3 kB", expected="",
                               description="nothing else to add")
    assert journey.match_report(report, spec) == "list-size-unit-off"
