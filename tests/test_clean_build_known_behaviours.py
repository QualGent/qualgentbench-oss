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
