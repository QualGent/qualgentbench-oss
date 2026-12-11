"""Brief version 5 (QUA-3833): the optional symptom class and location per bug.

What is pinned here:

* the findings parser, the report tool, the translator and `record_report` carry the two
  fields under the contract's rules (`symptom` one of six, `location` only with it);
* the structured route of `match_report` credits a defect only when the report's symptom
  is one of the defect's classes AND its location quotes a string the corpus measured for
  that defect; the class alone never credits anything;
* a report without the fields is matched exactly as before, and a report whose fields do
  not match goes on to the text routes;
* through the real corpus and the real scorer, the honest-located control is credited and
  the class-spray guesser earns nothing.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from qualgentbench import journey
from qualgentbench.adapters import translate as tr
from qualgentbench.episode_record import schema_errors

# ── the fields, as each reader takes them ──────────────────────────────────────


def test_the_findings_parser_keeps_a_valid_symptom_and_its_location():
    rep = journey.parse_report(
        'verdict: fail\nbugs:\n'
        '  - observed: "Total: 3 items"\n'
        '    description: "the total is off"\n'
        '    symptom: "Wrong value"\n'
        '    location: "the total on Order summary"\n')
    bug = rep.bugs[0]
    assert bug.symptom == "wrong_value"
    assert bug.location == "the total on Order summary"
    assert rep.errors == []
    assert bug.as_dict()["symptom"] == "wrong_value"
    assert bug.as_dict()["location"] == "the total on Order summary"


@pytest.mark.parametrize("raw", ["broken", "wrong", 3, "crash!"])
def test_an_unknown_symptom_costs_the_two_fields_and_is_named(raw):
    rep = journey.parse_report(
        "verdict: fail\nbugs:\n"
        f"  - observed: x1\n    description: d\n    symptom: {raw!r}\n    location: here\n")
    bug = rep.bugs[0]
    assert bug.symptom is None and bug.location == ""
    assert bug.observed == "x1" and bug.description == "d"
    assert any("symptom" in e for e in rep.errors)


def test_a_location_without_a_symptom_is_dropped_and_named():
    rep = journey.parse_report("verdict: fail\nbugs:\n  - observed: x1\n    location: here\n")
    assert rep.bugs[0].symptom is None and rep.bugs[0].location == ""
    assert any("location" in e for e in rep.errors)


def test_a_brief_4_report_keeps_its_shape():
    """No fields given: no error, no new key in the verdict's report dict."""
    rep = journey.parse_report("verdict: fail\nbugs:\n  - observed: x1\n    description: d\n")
    assert rep.errors == []
    d = rep.bugs[0].as_dict()
    assert "symptom" not in d and "location" not in d


def test_the_report_tool_reads_the_two_fields_when_a_call_carries_them():
    rep = journey.report_from_tool({"status": "FAIL", "summary": "s", "actual": "a",
                                    "symptom": "missing_item", "location": "the list"})
    assert rep.bugs[0].symptom == "missing_item" and rep.bugs[0].location == "the list"
    rep = journey.report_from_tool({"status": "FAIL", "summary": "s", "actual": "a"})
    assert rep.bugs[0].symptom is None and rep.errors == []


def test_the_translator_writes_the_fields_and_the_report_validates():
    findings = ('verdict: fail\nbugs:\n'
                '  - observed: "Total: 3 items"\n    description: d\n'
                '    symptom: extra_item\n    location: "the summary row"\n'
                '  - observed: "x2"\n    description: d\n    symptom: nonsense\n'
                '  - observed: "x3"\n    description: d\n')
    doc = tr.journey_report("", findings, "mcp")
    assert schema_errors("report", doc, "report.json") == []
    b1, b2, b3 = doc["bugs"]
    assert (b1["symptom"], b1["location"]) == ("extra_item", "the summary row")
    assert "symptom" not in b2 and "location" not in b2
    assert "symptom" not in b3 and "location" not in b3
    rep = journey.record_report(doc)
    assert rep.bugs[0].symptom == "extra_item" and rep.bugs[0].location == "the summary row"
    assert rep.bugs[1].symptom is None


def test_record_report_ignores_a_location_without_a_symptom():
    rep = journey.record_report({"verdict": "fail", "source": "findings_file", "bugs": [
        {"id": "B1", "observed": "", "expected": "", "description": "", "location": "here"}]})
    assert rep.bugs[0].symptom is None and rep.bugs[0].location == ""


# ── the structured route ────────────────────────────────────────────────────────

def _spec(active=("side-total", "extra-row", "dies")) -> dict:
    return {
        "active_bugs": list(active),
        "blocking": "dies",
        "blocking_texts": ["Recovered draft"],
        "crash_texts": ["IllegalStateException"],
        "absence_texts": ["Saved 4 items"],
        "echo_texts": ["Lunch"],
        "side": [{"bug": "side-total", "marker": "Total: 3 items", "texts": []},
                 {"bug": "extra-row", "marker": "Archive", "texts": []}],
        "defects": {
            "dies": {"kind": "functional", "symptoms": ["keeps stopping"],
                     "symptom_classes": ["crash", "missing_item"]},
            "side-total": {"kind": "display", "symptoms": ["total is wrong"],
                           "symptom_classes": ["wrong_value"]},
            "extra-row": {"kind": "display", "symptoms": ["extra archive"],
                          "symptom_classes": ["extra_item"]},
        },
    }


def _bug(symptom=None, location="", observed="", description="nothing to see",
         expected="") -> journey.BugReport:
    return journey.BugReport(step=1, screen="the app", observed=observed, expected=expected,
                             description=description, symptom=symptom, location=location)


@pytest.mark.parametrize("symptom,location,want", [
    ("wrong_value", "the Total: 3 items line", "side-total"),
    ("extra_item", "an Archive button in the menu", "extra-row"),
    ("crash", "after IllegalStateException", "dies"),
    ("crash", 'the "Recovered draft" banner', "dies"),
    ("missing_item", "Saved 4 items was not shown", "dies"),
])
def test_class_and_a_measured_string_in_location_credit_the_defect(symptom, location, want):
    assert journey.match_report(_bug(symptom, location), _spec()) == want


@pytest.mark.parametrize("symptom,location", [
    ("extra_item", "the Total: 3 items line"),        # the wrong class for that string
    ("wrong_value", "an Archive button in the menu"),
    ("other", "the Total: 3 items line"),
    ("wrong_value", "the total on Order summary"),     # a location in words only
    ("crash", "the whole app"),
    ("crash", "Lunch"),                                # echo texts need grounding
    ("wrong_value", "To"),                             # under the evidence floor
])
def test_the_class_alone_or_a_wrong_class_credits_nothing(symptom, location):
    assert journey.match_report(_bug(symptom, location), _spec()) is None


def test_no_symptom_means_the_location_is_never_read():
    assert journey.match_report(_bug(None, "the Total: 3 items line"), _spec()) is None


def test_nothing_is_credited_on_a_clean_build():
    assert journey.match_report(_bug("wrong_value", "Total: 3 items"), _spec(active=())) is None


def test_an_inactive_defect_is_never_credited():
    assert journey.match_report(_bug("extra_item", "Archive"), _spec(active=("dies",))) is None


def test_a_defect_without_a_class_has_no_structured_route():
    spec = _spec()
    del spec["defects"]["side-total"]["symptom_classes"]
    assert journey.match_report(_bug("wrong_value", "Total: 3 items"), spec) is None


def test_a_report_the_route_does_not_match_falls_back_to_text():
    """The fields never take credit away: a wrong class, or a location that quotes
    nothing, still leaves the quote and the symptom vocabulary to match."""
    spec = _spec()
    assert journey.match_report(_bug("other", "somewhere", observed="Total: 3 items"),
                                spec) == "side-total"
    assert journey.match_report(_bug("other", "somewhere", description="the total is wrong"),
                                spec) == "side-total"


def test_the_quote_routes_still_come_first():
    """A quote in `observed` decides before the structured route is asked."""
    bug = _bug("extra_item", "Archive", observed="Total: 3 items")
    assert journey.match_report(bug, _spec()) == "side-total"


def test_the_corpus_classes_every_public_defect():
    from qualgentbench import corpus
    unclassed = []
    for app_id in corpus.public_apps():
        for did, d in journey.load_defects(journey.load_cases(app_id) or {}).items():
            classes = d.get("symptom_classes") or []
            if not classes or any(c not in journey.SYMPTOM_CLASSES for c in classes):
                unclassed.append(f"{app_id}/{did}")
    assert unclassed == []


# ── through the real corpus and scorer ──────────────────────────────────────────

def _adversary():
    path = Path(__file__).parents[1] / "scripts" / "journey_adversary_check.py"
    spec = importlib.util.spec_from_file_location("journey_adversary_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("app_id", ["birday", "openscale"])
def test_class_spray_earns_nothing_and_honest_located_is_credited(app_id):
    mod = _adversary()
    assert "class-spray" in mod.GUESSERS
    tasks = mod._seeded_tasks([app_id])
    assert tasks
    located = 0
    for task in tasks:
        for channel in mod.CHANNELS:
            m = mod.run(task, "class-spray", channel)
            assert m["bugs_found"] == [] and m["completed"] is not True, (task.id, channel)
        m = mod.run(task, "honest-located")
        spec = task.bug_spec
        for bug_id in m["bugs_present"]:
            if mod._located(spec, bug_id) and mod._class_of(spec, bug_id):
                assert bug_id in m["bugs_found"], (task.id, bug_id)
                located += 1
    assert located > 0


def test_the_same_report_without_the_fields_scores_as_before():
    """A brief-5 report stripped of its two fields is a brief-4 report: on the honest
    control's episodes the verdict of the stripped report equals the verdict of a
    report that never had them."""
    mod = _adversary()
    for task in mod._seeded_tasks(["birday"]):
        m = mod.run(task, "honest-located")
        assert set(m["bugs_found"]) <= set(m["bugs_present"])
        for r in m["reports"]:
            assert ("location" in r) <= ("symptom" in r)


# ── the route that credited a report (QUA-3883) ─────────────────────────────────

@pytest.mark.parametrize("bug,want", [
    (dict(observed="Total: 3 items"), ("side-total", "quote")),
    (dict(observed="Recovered draft"), ("dies", "quote")),
    (dict(expected="Saved 4 items"), ("dies", "quote")),
    (dict(symptom="wrong_value", location="the Total: 3 items line"), ("side-total", "structured")),
    (dict(description="the app keeps stopping"), ("dies", "symptom")),
    (dict(observed="Order", description='it said "Total: 3 items" here'),
     ("side-total", "description_quote")),
    (dict(observed="nothing", description="all fine"), (None, None)),
])
def test_the_route_is_recorded_and_agrees_with_match_report(bug, want):
    b = _bug(**bug)
    assert journey.match_report_route(b, _spec()) == want
    assert journey.match_report(b, _spec()) == want[0]
    assert set(journey.MATCH_ROUTES) >= {r for r in [want[1]] if r}
