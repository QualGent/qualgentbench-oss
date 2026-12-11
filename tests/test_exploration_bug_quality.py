"""Exploration-track bug quality (QUA-3851; docs/exploration-track.md section 3).

Inputs are real explorer records: the Crawler and QA Agent fixture runs (fossify-contacts,
clean and seeded) through their translators, with the bench files of an `s2` episode
(three active defects, only `empty-group-count-crash` fired)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qualgentbench.adapters import crawler, qa_agent
from qualgentbench.episode_record import validate_record
from qualgentbench.exploration import bug_quality as bq

FIX = Path(__file__).parent / "fixtures"
APP = "fossify-contacts"
PKG = "org.fossify.contacts.debug"
S2 = ["contact-delete-broken", "phone-number-dropped", "empty-group-count-crash"]
CRASH = "empty-group-count-crash"


def _record(root: Path, mod, which: str, *, name: str | None = None, fired: list[str] | None = None,
            active: list[str] | None = None, flags_ok: bool = True, launched: bool = True) -> Path:
    rec = root / (name or f"{mod.HARNESS}-{which}")
    fixture = FIX / ("qa_agent_run" if mod is qa_agent else "crawler_run") / which
    mod.translate(fixture, rec, wall_time_s=1790.5)
    act = (S2 if which == "seeded" else []) if active is None else active
    mod.write_bench_files(
        rec,
        mod.episode_doc(episode_id="ep-0123456789ab", app_id=APP, package=PKG, active_defects=act,
                        configuration="s2" if act else None, corpus_version="0123456789ab",
                        brief_version=1, time_limit_s=1800, exit_code=0 if launched else None,
                        timed_out=False),
        mod.device_facts_doc(launched=launched, fired=([CRASH] if act else []) if fired is None else fired,
                             app_crash_count=0, app_crashes=None, ended_in_package=PKG, package=PKG),
        flags_check={"ok": flags_ok, "problems": [], "notes": []},
    )
    return rec


def _with_bugs(rec: Path, bugs: list[dict]) -> Path:
    """Replace the record's bugs (no evidence refs, so every reference stays valid)."""
    report = json.loads((rec / "report.json").read_text())
    report["bugs"] = [{"id": f"B{i + 1}", "observed": "", "expected": "", "description": "", **b}
                      for i, b in enumerate(bugs)]
    (rec / "report.json").write_text(json.dumps(report))
    tests = rec / "tests.json"
    if tests.is_file():                      # a test's `finding` must name a bug that exists
        doc = json.loads(tests.read_text())
        for t in doc.get("tests") or []:
            t.pop("finding", None)
        tests.write_text(json.dumps(doc))
    assert validate_record(rec) == []
    return rec


def _outcomes(result: dict, harness: str) -> dict[str, list[tuple]]:
    out = {}
    for e in result["episodes"]:
        if f"/{harness}-" in e["folder"]:
            out[e["build"]] = [(r["id"], r["outcome"], r["defect"], r.get("credit")) for r in e["reports"]]
    return out


def _row(result: dict, harness: str) -> dict:
    [row] = [r for r in result["rows"] if r["harness"] == harness]
    return row


@pytest.fixture(scope="module")
def fixtures_scored(tmp_path_factory):
    root = tmp_path_factory.mktemp("records")
    for mod in (crawler, qa_agent):
        for which in ("clean", "seeded"):
            _record(root, mod, which)
    return root, bq.score([root])


def test_the_explorer_fixtures_score(fixtures_scored):
    _, result = fixtures_scored
    assert result["dropped"] == []
    # The Crawler's hunt report quotes the Groups tab's empty state, a symptom of the
    # fired crash; its clean run reported nothing like it, so the catch stands. Its case
    # report "Contacts closed after tapping Groups" is the same crash in other words:
    # since the normaliser (QUA-3830) "closed" is in the death class with "crash".
    assert _outcomes(result, "crawler") == {
        "clean": [("H1", "unmatched", None, None)],
        "seeded": [("R1", "matched", CRASH, "caught"), ("R2", "unmatched", None, None),
                   ("H1", "matched", CRASH, "caught"), ("H2", "unmatched", None, None)],
    }
    # The QA Agent filed the same "Groups list is empty" report on the clean build too,
    # so on the seeded build it is a symptom-only match that is also on clean: not caught.
    assert _outcomes(result, "qa-agent") == {
        "clean": [("B1", "unmatched", None, None), ("B2", "unmatched", None, None)],
        "seeded": [("B1", "matched", CRASH, "also_on_clean")],
    }


def test_row_metrics_carry_their_denominators(fixtures_scored):
    _, result = fixtures_scored
    row = _row(result, "crawler")
    assert (row["harness"], row["model"], row["condition"]) == ("crawler", "none", "raw")
    assert row["seeded_caught"]["k"] == 1 and row["seeded_caught"]["n"] == 3
    assert (row["reached"]["k"], row["reached"]["n"]) == (1, 3)
    assert (row["caught_given_reached"]["k"], row["caught_given_reached"]["n"]) == (1, 1)
    assert (row["clean_false_report_rate"]["k"], row["clean_false_report_rate"]["n"]) == (1, 1)
    assert (row["true_report_share"]["k"], row["true_report_share"]["n"]) == (2, 4)
    assert (row["unverified"]["k"], row["unverified"]["n"]) == (2, 4)
    assert row["grounding"] == "checked" and row["ranked"] is True
    lo, hi = row["seeded_caught"]["ci"]
    assert 0 < lo < 1 / 3 < hi < 1
    qa = _row(result, "qa-agent")
    assert qa["seeded_caught"]["k"] == 0 and qa["also_on_clean"]["k"] == 1
    # clean run has observations none, seeded partial: shown, never ranked
    assert qa["grounding"] == "mixed" and qa["ranked"] is False
    assert qa["report_form"]["repro_steps"]["k"] == qa["report_form"]["repro_steps"]["n"] == 3


def test_every_number_is_recomputed_from_the_saved_folders(fixtures_scored, tmp_path, capsys):
    root, result = fixtures_scored
    out = tmp_path / "bugs.json"
    assert bq.main([str(root), "--out", str(out)]) == 0
    again = json.loads(out.read_text())
    assert again["rows"] == json.loads(json.dumps(result["rows"]))
    assert "seeded defects caught" in capsys.readouterr().out


def test_a_defect_that_never_fired_is_not_a_candidate(tmp_path):
    rec = _with_bugs(_record(tmp_path, crawler, "seeded"),
                     [{"observed": "crash", "description": "the app crashed after tapping Groups"}])
    [ep] = bq.score([rec])["episodes"]
    assert ep["candidates"] == [CRASH]
    assert [r["defect"] for r in ep["reports"]] == [CRASH]
    # nothing fired: no candidate, so the same report is unverified
    rec2 = _with_bugs(_record(tmp_path, crawler, "seeded", name="none-fired", fired=[]),
                      [{"observed": "crash", "description": "the app crashed after tapping Groups"}])
    [ep2] = bq.score([rec2])["episodes"]
    assert ep2["candidates"] == [] and ep2["reports"][0]["outcome"] == bq.UNMATCHED


def test_fired_not_measured_keeps_every_active_defect_and_is_flagged(tmp_path):
    rec = _record(tmp_path, crawler, "seeded")
    facts = json.loads((rec / "device_facts.json").read_text())
    facts["fired"] = None
    (rec / "device_facts.json").write_text(json.dumps(facts))
    result = bq.score([rec])
    [ep] = result["episodes"]
    assert ep["fired_unmeasured"] and ep["candidates"] == S2
    row = _row(result, "crawler")
    assert row["episodes"]["fired_unmeasured"] == 1 and row["reached"]["n"] == 0


def test_duplicates_count_after_the_first_report_of_a_defect(tmp_path):
    crash = {"observed": "No items found", "description": "groups crashed, app closed"}
    rec = _with_bugs(_record(tmp_path, crawler, "seeded"), [crash, dict(crash), dict(crash)])
    row = _row(bq.score([rec]), "crawler")
    assert row["duplicates"]["k"] == 2 and row["duplicates"]["n"] == 3
    # no clean episode for the row: a symptom-only match is provisional, not caught
    assert row["seeded_caught"]["k"] == 0
    assert row["provisional"]["k"] == 3 and row["seeded_caught_with_provisional"]["k"] == 1


def test_a_quote_route_needs_no_clean_twin(tmp_path):
    rec = _with_bugs(_record(tmp_path, crawler, "seeded"),
                     [{"observed": "java.lang.NullPointerException", "description": "the app died"}])
    [ep] = bq.score([rec])["episodes"]
    [r] = ep["reports"]
    assert r["quote_route"] and r["credit"] == bq.CAUGHT


def test_a_known_behaviour_is_neutral_on_a_clean_build(tmp_path):
    rec = _with_bugs(_record(tmp_path, crawler, "clean"),
                     [{"observed": "Address", "description": "after rotation the focus jumped to the address field"},
                      {"observed": "Nope", "description": "something odd"}])
    row = _row(bq.score([rec]), "crawler")
    assert row["neutral"]["k"] == 1
    assert (row["clean_false_report_rate"]["k"], row["clean_false_report_rate"]["n"]) == (1, 2)


def test_void_and_excluded_episodes_are_counted_not_scored(tmp_path):
    _record(tmp_path, crawler, "seeded", name="void", flags_ok=False)
    rec = _record(tmp_path, crawler, "seeded", name="unlaunched", launched=False)
    usage = json.loads((rec / "usage.json").read_text())
    usage.update(cost_source="not_launched", cost_usd=0, input_tokens=0, output_tokens=0)
    (rec / "usage.json").write_text(json.dumps(usage))
    assert validate_record(rec) == []
    broken = _record(tmp_path, crawler, "clean", name="broken")
    (broken / "report.json").write_text("{}")
    _record(tmp_path, crawler, "clean", name="ok")
    result = bq.score([tmp_path])
    row = _row(result, "crawler")
    assert row["episodes"]["voided_by_harness"] == 1
    assert row["episodes"]["excluded"] == {"environment": 1, "invalid_record": 1}
    assert row["episodes"]["seeded"] == 0 and row["episodes"]["clean"] == 1
    assert {d["reason"].split(":")[0] for d in result["dropped"]} == \
        {"voided_by_harness", "environment", "invalid_record"}


def test_two_matches_fall_back_to_quote_routes_then_undecided():
    report = bq.journey.BugReport(step=None, screen="", observed="Total: 9", expected="",
                                  description="the total is wrong")

    def spec(d, marker=""):
        return {"active_bugs": [d], "blocking": None, "side": [{"bug": d, "marker": marker, "texts": []}],
                "defects": {d: {"kind": "functional", "symptoms": ["total is wrong"]}}}

    specs = {"a": spec("a"), "b": spec("b")}
    res = bq.match_one(report, ["a", "b"], specs, [])
    assert res["outcome"] == bq.UNDECIDED and res["matched_by"] == ["a", "b"]
    specs["b"] = spec("b", marker="Total: 9")
    res = bq.match_one(report, ["a", "b"], specs, [])
    assert (res["outcome"], res["defect"], res["quote_route"]) == (bq.MATCHED, "b", True)


def test_a_defect_seeded_by_two_cases_gets_the_union_of_their_texts():
    specs = bq.defect_specs("medtimer")
    spec = specs["stock-left-display-low"]
    assert spec["active_bugs"] == ["stock-left-display-low"]
    assert spec["side"] and all(s["bug"] == "stock-left-display-low" for s in spec["side"])
    cases = [t for t in bq.journey.journey_tasks(bq._suite("medtimer"))
             if t.bug_spec["version"] == "seeded"
             and "stock-left-display-low" in t.bug_spec["active_bugs"]]
    assert len(cases) == 2
    for t in cases:
        for s in t.bug_spec["side"]:
            if s["bug"] == "stock-left-display-low":
                assert s in spec["side"]


def test_specs_are_narrowed_to_one_defect():
    specs = bq.defect_specs(APP)
    assert set(S2) <= set(specs)
    crash = specs[CRASH]
    assert crash["blocking"] == CRASH and crash["side"] == [] and crash["crash_texts"]
    for d, s in specs.items():
        assert s["active_bugs"] == [d]
        assert s["blocking"] in (None, d)
        assert all(x["bug"] == d for x in s["side"])


def test_the_scorer_imports_no_adapter_or_transcript_parser():
    src = Path(bq.__file__).read_text()
    for banned in ("adapters", "transcript", "extensions\"]"):
        assert f"from ..{banned}" not in src and f"import {banned}" not in src


def test_undecided_reports_carry_the_adjudicator_verdict_from_a_cache(tmp_path):
    """QUA-3831: an undecided report gets the same question the journey second pass asks;
    its saved verdict is read from a cache file, and the rules-only row is unchanged."""
    from qualgentbench import adjudicator as adj
    rec = _with_bugs(_record(tmp_path / "r", crawler, "seeded", fired=S2), [
        {"description": "the deleted contact is still listed and its phone number is missing"}])
    [ep] = bq.score([rec])["episodes"]
    [res] = ep["reports"]
    assert res["outcome"] == bq.UNDECIDED and "adjudicated" not in res
    bug = json.loads((rec / "report.json").read_text())["bugs"][0]
    q = bq.undecided_question(bug, res)
    assert [c.id for c in q.candidates] == res["matched_by"]
    assert all(c.kind == adj.DEFECT for c in q.candidates)
    # Prompt v3 (QUA-3832): the corpus's effect facts, but never a case's outcome (an
    # explorer follows no case).
    assert all(c.prevents == "" for c in q.candidates)
    assert any(c.wordings for c in q.candidates)
    # QUA-3862: brief-5 fields reach the same question the journey second pass builds.
    q5 = bq.undecided_question({**bug, "symptom": "missing item", "location": "Contacts"}, res)
    assert q5.report["symptom"] == "missing_item" and q5.report["location"] == "Contacts"
    assert q5.inputs() == adj.question(
        {"screen": "Contacts", "observed": "", "expected": "",
         "description": bug["description"],
         "symptom": "missing_item", "location": "Contacts"}, q5.candidates).inputs()
    assert "symptom" not in q.report

    pin = {**adj.PIN, "provider": "fake", "model": adj.FakeClient.model}
    cache = adj.Cache(path=tmp_path / "adj.json", pin=pin)
    entry = adj.decide(q, cache, adj.FakeClient())
    assert entry is not None and len(entry["runs"]) == adj.RUNS
    cache.save()

    rules = bq.score([rec])
    with_adj = bq.score([rec], adj.Cache.load(tmp_path / "adj.json"))
    [r] = with_adj["episodes"][0]["reports"]
    assert r["adjudicated"]["decided"] and r["adjudicated"]["key"] == q.key(pin)
    [row] = with_adj["rows"]
    a = row["adjudicated"]
    assert a["questions"] == 1 and a["decided"] == 1
    assert rules["rows"][0]["adjudicated"] is None
    assert row["seeded_caught"] == rules["rows"][0]["seeded_caught"]
    assert a["seeded_caught"]["k"] == row["seeded_caught"]["k"] + (
        1 if r["adjudicated"]["kind"] == adj.DEFECT else 0)
    assert "with adjudicator" in "\n".join(bq.lines(with_adj))


def test_a_structured_report_reaches_the_structured_route(tmp_path):
    """Brief 5's `symptom` and `location` reach the journey matcher, as
    `journey.record_report` passes them: the class gates, the location must quote a
    measured string (here the crash signature). Without the pair, or with another class,
    the same prose matches nothing."""
    plain = {"description": "the tab misbehaved"}
    bugs = [{**plain, "symptom": "crash", "location": "NullPointerException on Groups"},
            plain,
            {**plain, "symptom": "wrong_value", "location": "NullPointerException on Groups"}]
    rec = _with_bugs(_record(tmp_path, crawler, "seeded"), bugs)
    [ep] = bq.score([rec])["episodes"]
    got = [(r["outcome"], r["defect"]) for r in ep["reports"]]
    assert got == [(bq.MATCHED, CRASH), (bq.UNMATCHED, None), (bq.UNMATCHED, None)]
    r = bq._bug_report({"symptom": "Missing item", "location": " Groups "})
    assert (r.symptom, r.location) == ("missing_item", "Groups")
    r = bq._bug_report({"symptom": "nonsense", "location": "Groups"})
    assert (r.symptom, r.location) == (None, "")
    r = bq._bug_report({"location": "Groups"})          # the contract refuses it; ignored
    assert (r.symptom, r.location) == (None, "")
