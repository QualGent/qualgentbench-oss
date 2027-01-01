"""The paraphrase gate (QUA-3954): a correct report in any fair wording is credited to its
own defect, and a new `unpointed` case cannot join the corpus without three of them."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).parents[1] / "scripts" / "paraphrase_check.py"
_spec = importlib.util.spec_from_file_location("paraphrase_check", _PATH)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

SPEC = {"active_bugs": ["label", "lost"], "blocking": "lost",
        "side": [{"bug": "label", "marker": "2h", "texts": ["2h"]}],
        "defects": {"label": {"kind": "display", "symptoms": ["twice"]},
                    "lost": {"kind": "functional", "symptoms": ["not saved"]}},
        "blocking_texts": [], "crash_texts": [], "echo_texts": ["old name"],
        "absence_texts": []}


def _three(**fields) -> list[dict]:
    return [{"kind": k, **fields} for k in check.KINDS]


def test_each_report_is_credited_to_its_own_defect():
    given = {"label": _three(observed="2h", expected="1h", description="Not my goal."),
             "lost": _three(description="The edit was not saved.")}
    assert check.check_case("c", given, SPEC, "") == (6, [])


def test_a_report_that_the_matcher_misses_or_misplaces_is_a_problem():
    given = {"label": _three(observed="", description="The goal is not saved right."),
             "lost": _three(description="The edit was thrown away.")}
    checked, problems = check.check_case("c", given, SPEC, "")
    assert checked == 6 and len(problems) == 6
    assert all("credited to lost" in p for p in problems if ": label [" in p)
    assert all("credited to nothing" in p for p in problems if ": lost [" in p)


def test_an_echoed_quote_needs_the_seeded_screens():
    entry = {"kind": "value", "observed": "Old name", "description": "See the row."}
    assert check.credit(entry, SPEC, "the row old name") == ("lost", "quote")
    assert check.credit(entry, SPEC, "") == (None, None)


def test_a_missing_kind_and_a_foreign_defect_are_problems():
    given = {"label": _three(observed="2h")[:2], "other": []}
    _, problems = check.check_case("c", given, SPEC, "")
    assert any("other is not a defect" in p for p in problems)
    assert any("label has no `terse`" in p for p in problems)
    assert sum("lost has no" in p for p in problems) == 3


def test_a_required_case_without_paraphrases_fails():
    assert check.run({}, {"c": "app"}, ["c"])[2] == ["c: tagged `unpointed`, and has no paraphrases"]


def test_a_known_gap_needs_a_reason_and_must_still_be_a_gap():
    lost = _three(description="The edit was thrown away.", expect_fail="no such phrase")
    given = {"label": _three(observed="2h"), "lost": lost}
    assert check.check_case("c", given, SPEC, "") == (6, [])
    lost[0]["expect_fail"] = ""
    lost[1]["description"] = "The edit was not saved."
    _, problems = check.check_case("c", given, SPEC, "")
    assert len(problems) == 2
    assert "needs a reason" in problems[0] and "remove the mark" in problems[1]
    assert len(check.known_gaps({"c": given})) == 3


def test_the_known_gaps_are_the_ten_of_the_first_pilot():
    given = check.yaml.safe_load(check.DATA.read_text())["cases"]
    gaps = check.known_gaps(given)
    assert len(gaps) == 10 and not any("-v2-" in case for case, _ in gaps)


def test_the_committed_gate_passes(capsys):
    assert check.main([]) == 0, capsys.readouterr().out
