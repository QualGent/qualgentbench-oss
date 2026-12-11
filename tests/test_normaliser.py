"""The phrase normaliser (QUA-3830): symptom phrases, known-behaviour symptoms and effect
words are matched on stems and two verb classes, so the corpus lists carry one form per
phrase instead of every tense and verb variant.

The real-report cases at the bottom are wording misses the 2026-12 truth review (QUA-3823)
kept as labelled cases: honest reports the spelled-out lists did not catch."""

from __future__ import annotations

import glob
from pathlib import Path

import pytest
import yaml

from qualgentbench import journey
from qualgentbench.rescore import journey_tasks_by_id

N = journey.normalise_phrase
CASES = Path(journey.__file__).parent / "data" / "test-cases"


@pytest.mark.parametrize("forms", [
    ("crash", "crashes", "crashed", "crashing"),
    ("close", "closes", "closed", "closing", "exit", "exited", "stopped", "stops"),
    ("show", "shows", "showed", "shown", "displays", "displayed", "lists", "listed",
     "says", "said"),
    ("save", "saved", "saving", "saves"),
    ("rename", "renamed", "renaming", "renames"),
    ("does not open", "doesn't open", "did not open", "didn't open", "doesn’t open"),
    ("will not open", "won't open", "would not open", "wouldn't open"),
    ("can not open", "cannot open", "can't open", "could not open"),
    ("was lost", "were lost", "is lost"),
    ("labelled", "labeled"),
])
def test_variants_share_one_normal_form(forms):
    assert len({N(f) for f in forms}) == 1, {f: N(f) for f in forms}


@pytest.mark.parametrize("a,b", [
    ("not saved", "never saved"),        # negation is kept as written
    ("not", "note"),                     # a stem never collapses into a function word
    ("the list", "the shows"),           # the noun `list` is not the display class
    ("crash", "show"),
    ("add", "ad"),
    ("closed unexpectedly", "unexpectedly closed"),   # no reordering
])
def test_distinct_phrases_stay_distinct(a, b):
    assert N(a) != N(b)


def test_punctuation_and_quotes_are_separators():
    assert N('still says "Contains 33 notes"') == N("still shows contains 33 notes")
    assert N("force-closed") == N("force close")
    assert N("") == "" and N("!!") == ""


def test_phrase_in_is_whole_tokens():
    prose = N("The app crashed while saving the entry")
    assert journey.phrase_in("crashes", prose)
    assert journey.phrase_in("not saved", N("the entry was not saved"))
    assert not journey.phrase_in("age", N("the average is wrong"))
    assert not journey.phrase_in("9 left", N("19 left"))
    assert not journey.phrase_in("", prose)
    assert not journey.phrase_in("!!", prose)


def test_no_symptom_list_repeats_a_normal_form():
    """The spelled-out variants are gone and must not come back: within one list, no two
    phrases normalise to the same form (QUA-3830 removed 447)."""
    repeats = []
    for path in sorted(CASES.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text())
        for group in ("defects", "known_behaviours"):
            for d in doc.get(group) or []:
                seen: dict[str, str] = {}
                for s in d.get("symptoms") or []:
                    nf = N(str(s))
                    if nf in seen:
                        repeats.append(f"{path.stem}:{d['id']}: {s!r} = {seen[nf]!r}")
                    seen.setdefault(nf, str(s))
    assert repeats == []


def test_every_symptom_has_a_normal_form():
    empty = [f"{Path(p).stem}:{d['id']}:{s!r}"
             for p in sorted(glob.glob(str(CASES / "*.yaml")))
             for d in yaml.safe_load(Path(p).read_text()).get("defects") or []
             for s in d.get("symptoms") or [] if not N(str(s))]
    assert empty == []


def test_effect_words_stay_literal():
    """Effect wording is matched as written (QUA-3830): normalised, "the label says New
    activity, not Add" read as "still shows" / "not added" and excused an unrelated
    seeded-build remark as a consequence."""
    prose = 'Minor: the add tile is labelled "New activity", not "Add". The hint still says Add.'
    bug = journey.BugReport(step=1, screen="", observed="", expected="", description=prose)
    caught = [journey.BugReport(step=1, screen="", observed="", expected="",
                                description="adding an activity crashed")]
    assert not journey.is_consequence(bug, caught, ["activity"])


# ── the three-way rules outcome the adjudicator reads (QUA-3831) ──────────────

def _bug(**kw) -> journey.BugReport:
    return journey.BugReport(step=1, screen="", observed="", expected="", description="x", **kw)


def test_rules_outcome_three_states():
    seeded = {"active_bugs": ["d1"]}
    clean_known = {"active_bugs": [], "known_behaviours": [{"id": "k"}]}
    clean_bare = {"active_bugs": []}
    assert journey.rules_outcome(_bug(matched="d1"), seeded) == journey.RULES_MATCHED
    assert journey.rules_outcome(_bug(known="k"), clean_known) == journey.RULES_MATCHED
    assert journey.rules_outcome(_bug(consequence_of="d1"), seeded) == journey.RULES_MATCHED
    assert journey.rules_outcome(_bug(), seeded) == journey.RULES_UNDECIDED
    assert journey.rules_outcome(_bug(), clean_known) == journey.RULES_UNDECIDED
    assert journey.rules_outcome(_bug(), clean_bare) == journey.RULES_NOT_MATCHED


# ── wording misses the truth review kept for this ticket (QUA-3823, PR #266) ──

def _match(app: str, tid: str, observed: str, description: str) -> str | None:
    spec = journey_tasks_by_id(app)[tid].bug_spec
    bug = journey.BugReport(step=3, screen="", observed=observed, expected="",
                            description=description)
    return journey.match_report(bug, spec)


MISSES = [
    # "still displays": the QUA-3799 verb variants, now one phrase.
    ("birday", "birday-edit-date~seeded", "January 21, 1975",
     "After saving the new date, the event list row still displays January 21, 1975.",
     "edit-not-saved"),
    ("orgzly", "orgzly-delete-note~seeded", "Contains 33 notes",
     "After deleting the note, the notebook card still says 'Contains 33 notes'.",
     "note-delete-ignored"),
    # The death class: the viewer CLOSED where the seeded crash is.
    ("fossify-gallery", "gallery-rename-in-viewer~seeded", "",
     "Choosing Rename closed the photo viewer and returned to the QGB album without "
     "displaying a rename dialog.", "viewer-rename-crash"),
]


@pytest.mark.parametrize("app,tid,observed,description,defect", MISSES,
                         ids=[m[1] for m in MISSES])
def test_a_wording_miss_now_matches(app, tid, observed, description, defect):
    assert _match(app, tid, observed, description) == defect


@pytest.mark.parametrize("app,tid,observed,description,defect", MISSES,
                         ids=[m[1] for m in MISSES])
def test_the_same_words_on_the_clean_build_stay_false(app, tid, observed, description, defect):
    assert _match(app, tid.replace("~seeded", "~clean"), observed, description) is None
