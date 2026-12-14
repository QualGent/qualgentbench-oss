"""QUA-3887: openscale's `stats-average-drops-latest` is wrong on every Statistics card.

The seeding patch drops the newest entry inside the Statistics screen's shared average,
so the BMI, BMR and TDEE cards show a wrong Avg as well as the Weight card the marker
names. The truth row's own clean/seeded diff shows all four. A pilot unit (Sonnet 5.5,
DevLoop arm) reported the BMI card's "Avg: 26.3" against an expected 27.3 and it was
counted as a false report, because only the Weight string was claimed. The defect now
declares `also_markers`, and `derive_journey.py` claims the diff strings carrying any of
them as the defect's measured texts.
"""

from __future__ import annotations

import json

import yaml

from qualgentbench import bugs, corpus, journey

APP, CASE, BUG = "openscale", "openscale-statistics-range", "stats-average-drops-latest"


def _task(tid: str):
    suite = next(s for s in bugs.load_apps() if s["app"]["id"] == APP)
    return next(t for t in journey.journey_tasks(suite) if t.id == tid)


def _match(tid: str, observed: str, expected: str, description: str):
    report = journey.BugReport(step=3, screen="Statistics screen, BMI card",
                               observed=observed, expected=expected,
                               description=description)
    return journey.match_report(report, _task(tid).bug_spec)


# The pilot report, verbatim (unit 3a308a3b, experiment a235fe43).
BMI = ("Avg: 26.3", "Avg: 27.3",
       "The Overview shows BMI values 25.6, 27 and 29.4, which average 27.3, but the BMI "
       "card shows 26.3. This looks like the same averaging problem as on the Weight card.")


def test_the_bmi_card_report_is_the_averaging_defect():
    assert _match(f"{CASE}~seeded", *BMI) == BUG


def test_the_clean_builds_value_earns_nothing():
    assert _match(f"{CASE}~seeded", "Avg: 27.3", "Avg: 26.3", "the BMI average looks off") is None
    assert _match(f"{CASE}~clean", *BMI) is None


def test_every_also_marker_is_a_seeded_string_of_the_truth_diff():
    doc = yaml.safe_load(corpus.resolve("test-cases/openscale.yaml", app_id=APP).read_text())
    defects = journey.load_defects(doc)
    also = ["Avg: 26.3", "Avg: 1764 kcal", "Avg: 2116 kcal"]
    assert defects[BUG]["also_markers"] == also
    case = next(c for c in doc["test_cases"] if c["id"] == CASE)
    side = journey.case_design(case, defects)["side"]
    assert side == [{"bug": BUG, "marker": "Avg: 76 kg", "also_markers": also}]
    truth = json.loads(corpus.resolve("truth/journey-openscale.json", app_id=APP).read_text())
    row = truth[CASE]
    added = {t for d in row["diff"] for t in d["added"]}
    removed = {t for d in row["diff"] for t in d["removed"]}
    texts = next(s for s in row["side"] if s["bug"] == BUG)["texts"]
    # derive_journey's rule, applied to the stored diff: the strings carrying a marker.
    assert sorted(texts) == sorted(["Avg: 76 kg", *also])
    for m in also:
        assert m in added and m not in removed
