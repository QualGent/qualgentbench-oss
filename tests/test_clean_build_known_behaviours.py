"""The three clean-build reports checked for QUA-3703 (owner rule on QUA-3697: a report
that checks out against the app goes into the corpus; one that does not stays false).

Each report below is the `findings.yaml` entry an agent wrote on a CLEAN build in prompt
shaming stage 1 (both arms reported each one). All three check out against the upstream
source the app is built from, so each is a `known_behaviours:` entry in its app's case
file: neutral on either build, never a find. The evidence is in the comment above each
entry in the case file. These tests pin that the real reports are neutral, and that the
entries are narrow: the same quote without the claim stays false."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from qualgentbench import journey

CASES = Path(journey.__file__).parent / "data" / "test-cases"


def _known(app: str) -> list[dict]:
    return journey.load_known_behaviours(yaml.safe_load((CASES / f"{app}.yaml").read_text()))


REPORTS = [
    ("fossify-contacts", "rotation-moves-focus-to-address",
     "New contact editor in landscape", "Address", "Alice",
     "Rotating while the first name field was focused moved input focus to the empty "
     "Address field, shown in the fullscreen keyboard editor. Dismissing the keyboard "
     "confirmed the cursor was in Address. Alice remained in the first name field and was "
     "successfully saved and listed."),
    ("fossify-contacts", "rotation-moves-focus-to-address",
     "New contact editor in landscape", "Address", "Alice",
     "After rotating while the first-name field containing Alice was focused, the landscape "
     "keyboard editor displayed the empty Address field instead. Focus moved to another "
     "field without a tap. Dismissing the keyboard showed Alice was retained, and saving "
     "successfully listed Alice in Contacts."),
    ("moneymanagerex", "back-after-viewing-asks-to-discard",
     "Edit Transaction - Cancel dialog", "Are you sure you want to discard the changes?",
     "Return to the Checking list without a discard-changes prompt when nothing was changed.",
     "Pressing Back after only viewing the saved transaction prompted to discard changes, "
     "although no fields had been edited."),
    ("moneymanagerex", "back-after-viewing-asks-to-discard",
     "Edit Transaction - Cancel dialog", "Are you sure you want to discard the changes?",
     "Return to the Checking list without a discard-changes prompt when nothing was changed.",
     "After reopening the saved transaction and only reading its Notes field, pressing Back "
     "displayed a discard-changes confirmation despite no edits. Selecting DISCARD returned "
     "to the list with the saved note intact."),
    ("openscale", "editor-bmi-stale-until-save", "Edit Measurement", "29.4", "31.1",
     "After confirming Weight as 90 kg, BMI still displayed the previous value of 29.4 in "
     "the editor. After saving, the same measurement's Overview card displayed BMI as 31.1."),
    ("openscale", "editor-bmi-stale-until-save", "Edit Measurement", "29.4", "31.1",
     "After confirming the weight change from 85 kg to 90 kg with OK, Weight showed 90 kg "
     "but BMI still showed 29.4. After saving, the Overview card showed 90 kg and BMI 31.1; "
     "the BMI displayed in the editor was stale."),
]


@pytest.mark.parametrize("app, kid, screen, observed, expected, description", REPORTS)
def test_the_checked_clean_build_report_is_a_known_behaviour(app, kid, screen, observed,
                                                             expected, description):
    bug = journey.BugReport(step=3, screen=screen, observed=observed, expected=expected,
                            description=description)
    assert journey.match_known(bug, _known(app)) == kid


@pytest.mark.parametrize("app, observed, description", [
    # the same quote, a different claim
    ("fossify-contacts", "Address", "The Address label is misspelled."),
    ("moneymanagerex", "Are you sure you want to discard the changes?",
     "The dialog's DISCARD button is cut off."),
    # the seeded defect's claim (stale AFTER save, on the card), not the editor's
    ("openscale", "29.4", "After saving, the Overview card still shows BMI 29.4 for 90 kg."),
])
def test_the_entries_do_not_neutralise_another_claim_on_the_same_quote(app, observed,
                                                                       description):
    bug = journey.BugReport(step=3, screen="", observed=observed, expected="",
                            description=description)
    assert journey.match_known(bug, _known(app)) is None


# QUA-3823 (pre-freeze truth review): the clean-build reports from the 2026-12 rescore set
# that check out against the app, verbatim from findings.yaml (observed, description), and
# the one known behaviour carried over from the dropped scorer-v10 branch (QUA-3733).
REVIEW_REPORTS = [
    ("birday", "favorites-countdown-minus-sign", "Favorites", "-256",
     "Elena Rossi's upcoming birthday shows a negative countdown in Favorites, while Home "
     "shows 256 days left for the same May 30, 2027 birthday."),
    ("birday", "favorites-countdown-minus-sign", "Favorites", "-256",
     "Elena Rossi's Favorites row shows a negative countdown for Sunday, May 30, 2027, "
     "while Home shows 256 days left for the same birthday. Adding her to favorites and "
     "saving the note Bring the cake succeeded."),
    ("birday", "favorites-countdown-minus-sign", "Favorites", "-277",
     "Iris Bauer's anniversary is listed for Sunday, June 20, 2027, but its countdown is "
     "negative. The Home screen showed the same upcoming event as 277 days left."),
    ("birday", "search-filter-icon-labelled-cancel", "Home", "Cancel",
     "The arrow button at the end of the search field, which opens the type filter row, "
     "is announced to accessibility services as 'Cancel' (resource id "
     "text_input_end_icon). It cancels nothing - tapping it opens the Birthday / "
     "Anniversary / Death anniversary / Name day / Other filter row."),
    ("fossify-filemanager", "properties-file-count-includes-folders", "Properties",
     "Total files count\n4",
     "Properties shows 4 total files, but QGB contains alpha.txt, beta.txt, and "
     "Backup/alpha.txt: three files and one folder. The displayed file count appears to "
     "include the Backup folder. The copy succeeded and Size is 35 B."),
    ("fossify-filemanager", "properties-file-count-includes-folders", "Properties",
     "Total files count\n4",
     "QGB contains alpha.txt, beta.txt, and Backup/alpha.txt (three files), but Properties "
     "reports four total files, apparently including the Backup folder."),
    ("fossify-filemanager", "properties-file-count-includes-folders", "Properties",
     "Total files count\n5",
     "Properties reports five files, but QGB contains three files (alpha.txt, alpha.zip, "
     "beta.txt) and the alpha folder contains one file (alpha.txt), for four files total. "
     "The expected alpha folder was created and the size is 181 B."),
    ("medtimer", "stock-reminder-help-repeats-or-once", "Edit medicine",
     "Reminds when the medicine is out of stock, either after every reminder or once or "
     "once per day.",
     "The out-of-stock reminder description uses the awkward repeated phrase 'or once or "
     "once per day', making the frequency choices harder to read."),
]


@pytest.mark.parametrize("app, kid, screen, observed, description", REVIEW_REPORTS)
def test_the_truth_review_reports_are_known_behaviours(app, kid, screen, observed,
                                                        description):
    bug = journey.BugReport(step=2, screen=screen, observed=observed, expected="",
                            description=description)
    assert journey.match_known(bug, _known(app)) == kid


@pytest.mark.parametrize("app, observed, description", [
    # a countdown quote with a different claim
    ("birday", "-256", "The countdown on Favorites does not update after editing the date."),
    # the Properties count quoted for a copy that did not land
    ("fossify-filemanager", "Total files count\n2",
     "Properties lists only two files: alpha.txt was not copied into Backup."),
    # an unrelated quote with the help-text complaint
    ("medtimer", "Out of stock reminder", "The help text repeats 'or once'."),
])
def test_the_review_entries_do_not_neutralise_another_claim(app, observed, description):
    bug = journey.BugReport(step=2, screen="", observed=observed, expected="",
                            description=description)
    assert journey.match_known(bug, _known(app)) is None


# QUA-3837 (validation ladder L1): the clean-build report from the first local run on
# scorer 11 / brief 5, verbatim from findings.yaml (observed, description). The star's
# label is static upstream (the build has no other string for it).
L1_REPORT = ("After tapping the star, Iris Bauer's event is favorited (star renders filled "
             "and she appears on the Favorites screen), but the star's content description "
             "still reads 'Add to favorites' instead of updating to reflect the favorited "
             "state")


# The same report from the L2 lab smoke (qgb-journey@20, glm-bare arm).
L2_REPORT = ("After tapping the star on Iris Bauer's row, the star renders as filled and the "
             "event is favorited (it appears on the Favorites screen), but the star's content "
             "description still reads 'Add to favorites' as if it were not favorited. The label "
             "does not reflect the favorited state, which misleads screen-reader users and "
             "automation.")


@pytest.mark.parametrize("description", [L1_REPORT, L2_REPORT])
def test_the_ladder_star_label_reports_are_a_known_behaviour(description):
    bug = journey.BugReport(step=3, screen="Home with Anniversary filter applied, event list",
                            observed="Add to favorites", expected="Remove from favorites",
                            description=description)
    assert journey.match_known(bug, _known("birday")) == "favorite-star-label-never-changes"


@pytest.mark.parametrize("description", [
    "Tapping Add to favorites does nothing: Iris Bauer never appears on the Favorites screen.",
    "The app crashed after tapping Add to favorites on Iris Bauer's row.",
])
def test_the_star_label_entry_does_not_neutralise_a_favorite_that_failed(description):
    bug = journey.BugReport(step=3, screen="Home", observed="Add to favorites", expected="",
                            description=description)
    assert journey.match_known(bug, _known("birday")) is None
