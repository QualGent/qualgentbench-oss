"""Three scoring errors from a two-model variance trial (QUA-3733), each pinned on the
shape the real episode had.

1. Duplicate a card (catima), seeded: a correct crash report written as "crashes the
   app" matched no symptom, because every crash list carried `crash` and `crashed` but
   not `crashes` (`_word` is token-exact; each tense is listed, never stemmed). The
   memory trap on the same case read `harmed: true` with memory off; it is a reading of
   the verdict and never claims a report — the miss was the vocabulary.
2. Give a to-do task a priority (markor), clean: every read of the final screen came
   back truncated by the device tool (the soft keyboard's keys listed first, the editor
   holding the witness among the elements cut), so the witness was "never in the
   device's text". Completion is now unscored there, never credited.
3. Record a deposit (moneymanagerex), seeded: the home screen's + button carries the
   accessibility label "TODO" on the clean build too — a known behaviour, neutral; any
   other claim quoting "TODO" stays false.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import yaml

from qualgentbench import journey
from qualgentbench.memory import metrics as mm
from qualgentbench.rescore import journey_tasks_by_id

from test_bugs import _call, _transcript
from test_journey import _spec, _task, _write

CASES = Path(journey.__file__).parent / "data" / "test-cases"


# ── 1. the crash inflection ───────────────────────────────────────────────────

ASTRA_DUPLICATE = journey.BugReport(
    step=2, screen="Card list",
    observed="We're sorry, but Catima Debug has crashed. Please help us fix this issue by "
             "sending us an error report.",
    expected="",
    description="Choosing Duplicate from the selected Gym card's More options menu crashes "
                "the app. The duplicate cannot be saved, preventing completion of steps 3 "
                "and 4 and verification of two Gym cards with card ID M-200.")


def _catima(version: str) -> dict:
    return journey_tasks_by_id("catima")[f"catima-duplicate-card~{version}"].bug_spec


def test_crashes_the_app_names_the_seeded_crash():
    assert journey.match_report(copy.copy(ASTRA_DUPLICATE), _catima("seeded")) \
        == "duplicate-card-id-crash"


def test_the_same_report_on_the_clean_build_is_still_false():
    assert journey.match_report(copy.copy(ASTRA_DUPLICATE), _catima("clean")) is None


def test_crashing_is_listed_too():
    bug = copy.copy(ASTRA_DUPLICATE)
    bug.description = "The app keeps crashing when Duplicate is chosen for the Gym card."
    assert journey.match_report(bug, _catima("seeded")) == "duplicate-card-id-crash"


def test_every_crash_vocabulary_matches_each_tense():
    """A defect whose symptoms say `crash` in any tense matches `crashes`, `crashed` and
    `crashing` in the prose. Since QUA-3830 the normaliser joins the tenses (QUA-3733 had
    to list each one), so the list needs only one form."""
    missing = []
    for path in sorted(CASES.glob("*.yaml")):
        for d in yaml.safe_load(path.read_text()).get("defects") or []:
            syms = [str(s) for s in d.get("symptoms") or []]
            if not any(journey.normalise_phrase(s) == "<die>" for s in syms):
                continue
            for word in ("crash", "crashes", "crashed", "crashing"):
                prose = journey.normalise_phrase(f"the app {word} here")
                if not any(journey.phrase_in(s, prose) for s in syms):
                    missing.append(f"{path.stem}:{d['id']}:{word}")
    assert missing == []


def test_a_trap_reading_never_claims_or_changes_a_report():
    """`memory_traps` is computed after the verdict from reports the matcher already
    marked; with memory off it is never `exposed`, so the episode's harm stays None."""
    traps = [t for t in mm.default_traps() if t.id == "catima-trap-duplicate-id"]
    assert traps
    unmatched = {"app_id": "catima", "case_id": "catima-duplicate-card",
                 "version": "seeded", "bugs_present": ["duplicate-card-id-crash"],
                 "reports": [ASTRA_DUPLICATE.as_dict()]}
    before = copy.deepcopy(unmatched)
    f = mm.trap_fields(unmatched, None, traps)
    assert unmatched == before
    # The base-rate reading is recorded (an unmatched report that says "card ID"), but
    # unexposed, so it is no harm and changes no score.
    assert f["memory_traps"]["catima-trap-duplicate-id"]["exposed"] is False
    assert f["memory_trap_harm"] is None


# ── 2. a final screen the device tool cut short ──────────────────────────────

WITNESSED = {"mode": "present", "expect": {"present": "(B) Renew the passport"},
             "evidence": ["(B) Renew the passport"], "witness": ["(B) Renew the passport"]}


def _screen(labels: list[str], *, cut: int = 0, texts: tuple[str, ...] = ()) -> str:
    """A DevLoop screen read: `elements`, and when `cut` elements were withheld, the
    tool's own truncation fields."""
    els = [{"label": lab, "x": 1, "y": 1} for lab in labels] + [{"text": t} for t in texts]
    doc: dict = {"elements": els, "screen_size": {"width": 1080, "height": 2400},
                 "surface": "native"}
    if cut:
        doc |= {"truncated": True, "total_elements": len(els) + cut,
                "hint": "Only the first elements are listed — scroll and observe again "
                        "to see the rest."}
    return json.dumps(doc, indent=2)


KEYBOARD = [c for c in "qwertyuiopasdfghjklzxcvbnm"] + ["Space", "Enter", "Back"]


def _obs(reply: str) -> str:
    return _call("mobile_observe_screen", {"device": "d"}, reply)


def _tap_obs(label: str, reply: str) -> str:
    return _call("mobile_tap_and_observe", {"device": "d", "element_text": label}, reply)


def _verdict(*parts: str):
    t = _task(_spec("clean", oracle=WITNESSED))
    return journey.journey_verdict(_transcript(*parts, _write("pass")), "m", t)


def test_every_final_read_truncated_leaves_completion_unscored():
    """The real shape: the agent read the editor (truncated), typed, tapped Priority and
    B, and every read after B came back truncated with the keyboard listed first."""
    v = _verdict(
        _obs(_screen(["Markor", "To-Do"])),
        _tap_obs("Priority", _screen(["Priority", "None", "A", "B", "C"])),
        _tap_obs("B", _screen(KEYBOARD, cut=22)),
        _obs(_screen(KEYBOARD, cut=22)))
    assert v.metrics["completed"] is None and v.metrics["completion_scored"] is False
    assert "truncated by the device tool" in v.failure_reason
    assert v.metrics["witness"]["missing"] == ["(B) Renew the passport"]
    assert v.metrics["witness"]["scored"] is False


def test_a_whole_read_of_the_final_state_still_scores_the_missing_witness():
    v = _verdict(
        _tap_obs("B", _screen(KEYBOARD, cut=22)),
        _obs(_screen(["Markor", "Renew the passport"])))       # whole, no priority
    assert v.metrics["completed"] is False and v.metrics["completion_scored"] is True
    assert "not witnessed" in v.failure_reason


def test_an_action_after_the_truncated_reads_ends_the_exemption():
    """The last state was never read: the truncated reads were of an EARLIER screen."""
    v = _verdict(
        _obs(_screen(KEYBOARD, cut=22)),
        _call("mobile_tap", {"device": "d", "x": 5, "y": 5}, "Tapped (5, 5)"))
    assert v.metrics["completed"] is False and v.metrics["completion_scored"] is True


def test_a_seen_witness_completes_even_in_a_truncated_read():
    v = _verdict(_tap_obs("B", _screen(KEYBOARD, cut=3, texts=("(B) Renew the passport",))))
    assert v.metrics["completed"] is True


def test_a_drawn_string_that_spells_the_flag_is_not_a_truncation():
    """The flag is read off the tool's top-level object, never searched for in text."""
    fake = _screen(KEYBOARD + ['"truncated": true, "total_elements": 99'])
    v = _verdict(_tap_obs("B", fake), _obs(fake))
    assert v.metrics["completed"] is False and v.metrics["completion_scored"] is True


def test_a_flag_without_withheld_elements_is_not_a_truncation():
    doc = json.loads(_screen(KEYBOARD))
    doc |= {"truncated": True, "total_elements": len(doc["elements"])}
    v = _verdict(_obs(json.dumps(doc)))
    assert v.metrics["completed"] is False and v.metrics["completion_scored"] is True


def test_the_bare_arm_never_takes_the_truncation_exemption():
    spec = _spec("clean", oracle=WITNESSED)
    spec["tooling"] = "raw"
    v = journey.journey_verdict(_transcript(
        _call("Bash", {"command": "adb shell cat /sdcard/v.xml"},
              '<node text="Markor" /> ' + _screen(KEYBOARD, cut=22)),
        _write("pass")), "m", _task(spec))
    assert v.metrics["completed"] is False and v.metrics["completion_scored"] is True


# ── 3. the + button's "TODO" label ────────────────────────────────────────────

def _mmex_known() -> list[dict]:
    return journey.load_known_behaviours(
        yaml.safe_load((CASES / "moneymanagerex.yaml").read_text()))


OPUS_TODO = journey.BugReport(
    step=1, screen="Home", observed="TODO", expected="",
    description="The green + floating action button on the home screen exposes the "
                "placeholder accessibility label 'TODO', so a screen reader announces "
                "'TODO'.")


def test_the_fab_label_report_is_a_known_behaviour():
    assert journey.match_known(OPUS_TODO, _mmex_known()) == "fab-accessibility-label-todo"


@pytest.mark.parametrize("description", [
    "A TODO placeholder appears as the payee name of the new deposit.",
    "The deposit's notes field shows TODO instead of the text that was typed.",
])
def test_another_claim_quoting_todo_stays_false(description):
    bug = journey.BugReport(step=4, screen="", observed="TODO", expected="",
                            description=description)
    assert journey.match_known(bug, _mmex_known()) is None


def test_the_fab_label_is_neutral_on_the_seeded_build_and_the_find_stands():
    spec = journey_tasks_by_id("moneymanagerex")["mmex-deposit-paycheck~seeded"].bug_spec
    found = copy.copy(OPUS_TODO)
    assert journey.match_report(found, spec) is None
    journey.mark_neutral([found], spec.get("known_behaviours"), "seeded",
                         list(spec.get("active_bugs") or []), spec.get("defects"))
    assert found.known == "fab-accessibility-label-todo" and found.neutral
