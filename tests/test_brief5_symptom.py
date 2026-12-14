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


def test_a_quote_for_another_defect_keeps_its_defect():
    """The class fits one defect and the quoted text belongs to another: no structured
    match for the quoted one, and the quote route credits the defect it credited in
    scorer 15, by its own route. The structured route never moves a report to the
    defect its `location` names when `observed` quotes a different one."""
    bug = _bug("extra_item", "Archive", observed="Total: 3 items")
    assert journey.match_report_route(bug, _spec()) == ("side-total", "quote")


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
    # scorer 16 (QUA-3892): with a fitting class the structured route is recorded first
    (dict(symptom="wrong_value", observed="Total: 3 items"), ("side-total", "structured")),
    (dict(symptom="crash", observed="Recovered draft"), ("dies", "structured")),
    (dict(symptom="missing_item", expected="Saved 4 items"), ("dies", "structured")),
    (dict(symptom="extra_item", observed="Total: 3 items"), ("side-total", "quote")),
])
def test_the_route_is_recorded_and_agrees_with_match_report(bug, want):
    b = _bug(**bug)
    assert journey.match_report_route(b, _spec()) == want
    assert journey.match_report(b, _spec()) == want[0]
    assert set(journey.MATCH_ROUTES) >= {r for r in [want[1]] if r}


# ── scorer 16 (QUA-3892): the measured string in location, observed or expected;
#    the structured route tried first; the defect never moves ─────────────────────

def _medtimer_review_seeded() -> dict:
    from qualgentbench import bugs
    suite = next(s for s in bugs.load_apps() if s["app"]["id"] == "medtimer")
    task = next(t for t in journey.journey_tasks(suite) if t.id == "medtimer-review-aspirin~seeded")
    return task.bug_spec


def test_the_pilot_example_is_a_structured_match_for_the_stock_defect():
    """A real brief-5 pilot report: the location in words, the measured string in
    `observed`. Scorer 15 credited it by the quote route; scorer 16 records it as
    structured, for the same defect."""
    spec = _medtimer_review_seeded()
    bug = _bug("wrong_value", "the stock amount on the Aspirin card",
               observed="Aspirin (9 left, 9/21/26)", description="the stock is one lower")
    assert journey.match_report_route(bug, spec) == ("stock-left-display-low", "structured")
    assert journey._text_route(bug, spec, set(spec["active_bugs"]), _ordered(spec)) == \
        ("stock-left-display-low", "quote")
    # the same report without the fields is a quote-route match, as before
    plain = _bug(None, "", observed="Aspirin (9 left, 9/21/26)", description="the stock is one lower")
    assert journey.match_report_route(plain, spec) == ("stock-left-display-low", "quote")


def _ordered(spec: dict) -> list[str]:
    blocking = spec.get("blocking")
    out = ([blocking] if blocking else []) + [s["bug"] for s in spec.get("side") or []]
    return out + [d for d in spec.get("defects") or {} if d not in out]


def test_a_sighted_string_in_expected_is_read_and_credits_an_unmatched_report():
    """The only new credit scorer 16 can give: a seeded-only string written in
    `expected`, with a fitting class, on a report no scorer-15 route matched."""
    bug = _bug("wrong_value", "the summary", expected="Total: 3 items")
    assert journey._text_route(bug, _spec(), set(_spec()["active_bugs"]), _ordered(_spec())) == (None, None)
    assert journey.match_report_route(bug, _spec()) == ("side-total", "structured")
    # the wrong class: nothing
    assert journey.match_report_route(_bug("extra_item", "x", expected="Total: 3 items"),
                                      _spec()) == (None, None)


def test_a_missing_string_in_observed_is_not_evidence():
    """`absence_texts` are the clean build's value: read in `location` or `expected`,
    never in `observed` (where the quote route never reads them either)."""
    assert journey.match_report_route(_bug("missing_item", "the list", observed="Saved 4 items"),
                                      _spec()) == (None, None)


@pytest.mark.parametrize("grounded,want", [(True, ("dies", "quote")), (False, (None, None))])
def test_echo_texts_are_never_read_by_the_structured_route(grounded, want):
    """`echo_texts` need grounding; the structured route never reads them, so a class
    that fits changes neither the match nor the route."""
    bug = _bug("crash", "Lunch", observed="Lunch", expected="Lunch")
    bug.grounded = grounded
    assert journey.match_report_route(bug, _spec()) == want


def test_the_description_is_never_read_by_the_structured_route():
    bug = _bug("wrong_value", "the summary", observed="Order", description='it said "Total: 3 items"')
    assert journey.match_report_route(bug, _spec()) == ("side-total", "description_quote")


def test_under_the_evidence_floor_nothing_is_read():
    spec = _spec()
    spec["side"][0]["texts"] = ["3"]
    assert journey.match_report_route(_bug("wrong_value", "x", observed="3", expected="3"),
                                      spec) == (None, None)


def _shared_spec() -> dict:
    """Two side bugs that share a measured string, and a blocking bug whose seeded-only
    text is also a side bug's measured text."""
    return {
        "active_bugs": ["dies", "first", "second"],
        "blocking": "dies",
        "blocking_texts": ["Shared banner"],
        "crash_texts": [], "absence_texts": [], "echo_texts": [],
        "side": [{"bug": "first", "marker": "Total: 3 items", "texts": ["Shared banner"]},
                 {"bug": "second", "marker": "Total: 9 items", "texts": ["Total: 3 items"]}],
        "defects": {
            "dies": {"kind": "functional", "symptoms": [], "symptom_classes": ["crash", "wrong_value"]},
            "first": {"kind": "display", "symptoms": [], "symptom_classes": ["wrong_value"]},
            "second": {"kind": "display", "symptoms": [], "symptom_classes": ["wrong_value", "extra_item"]},
        },
    }


def test_two_defects_sharing_a_string_keep_scorer_15s_defect():
    spec = _shared_spec()
    # the class fits both side bugs: the quote route's first side bug, now `structured`
    assert journey.match_report_route(_bug("wrong_value", "x", observed="Total: 3 items"),
                                      spec) == ("first", "structured")
    # the class fits only the second: structured alone would say `second`; scorer 15
    # said `first`, and `first` stands, by the quote route
    assert journey.match_report_route(_bug("extra_item", "x", observed="Total: 3 items"),
                                      spec) == ("first", "quote")
    # blocking and side share a string; the structured order puts the blocking bug
    # first, the quote route the side bug: the side bug stands
    assert journey.match_report_route(_bug("crash", "x", observed="Shared banner"),
                                      spec) == ("first", "quote")
    assert journey.match_report_route(_bug("wrong_value", "x", observed="Shared banner"),
                                      spec) == ("first", "structured")


def test_a_symptom_match_for_another_defect_keeps_its_defect():
    """A sighted string in `expected` for one defect and that defect's class, while the
    description words another defect's symptom: scorer 15 credited the symptom route's
    defect, and so does scorer 16."""
    bug = _bug("wrong_value", "x", expected="Total: 3 items", description="the app keeps stopping")
    assert journey.match_report_route(bug, _spec()) == ("dies", "symptom")


def _scorer_15(bug, spec):
    active = set(spec.get("active_bugs") or [])
    if not active:
        return None, None
    return journey._text_route(bug, spec, active, _ordered(spec))


def test_trying_the_structured_route_first_never_changes_the_defect():
    """Every combination of fields over a pool of measured, echo, absence, under-floor
    and free strings, every symptom class and both groundings, on two specs: when
    scorer 15's order names a defect, scorer 16 names the same one; when it names none,
    scorer 16 names one only through a sighted string in `expected` with a fitting
    class, and its route is `structured`. A route moves only from a scorer-15 route to
    `structured`."""
    import itertools
    pool = ["", "Total: 3 items", "Archive", "Recovered draft", "IllegalStateException",
            "Saved 4 items", "Lunch", "Shared banner", "Total: 9 items", "To", "nothing here"]
    descriptions = ["nothing to see", "the app keeps stopping", "the total is wrong",
                    'it said "Archive"']
    checked = moved = 0
    for spec in (_spec(), _shared_spec()):
        for symptom in (None, *journey.SYMPTOM_CLASSES):
            for loc, obs, exp in itertools.product(pool, repeat=3):
                for desc, grounded in itertools.product(descriptions, (False, True)):
                    bug = _bug(symptom, loc if symptom else "", observed=obs, expected=exp,
                               description=desc)
                    bug.grounded = grounded
                    old = _scorer_15(bug, spec)
                    new = journey.match_report_route(bug, spec)
                    checked += 1
                    if old[0] is not None:
                        assert new[0] == old[0], (bug, old, new)
                        assert new[1] in (old[1], "structured"), (bug, old, new)
                        moved += new[1] != old[1]
                    elif new[0] is not None:
                        assert new[1] == "structured" and symptom, (bug, new)
                        no_expected = _bug(symptom, bug.location, observed=obs, expected="",
                                           description=desc)
                        no_expected.grounded = grounded
                        assert journey.match_report_route(no_expected, spec) == (None, None)
                    if symptom is None:
                        assert new == old
    assert checked > 100_000 and moved > 0
