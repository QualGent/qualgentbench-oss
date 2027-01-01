"""Exploration-track defect configurations (QUA-3846). No device."""

from __future__ import annotations

import asyncio
import json

from click.testing import CliRunner
from test_staging import device  # noqa: F401  (fixture)

from qualgentbench import cli, corpus, journey, staging
from qualgentbench import exploration_configs as ec


def _doc(app):
    import yaml
    return yaml.safe_load((corpus.PACKAGED / "test-cases" / f"{app}.yaml").read_text())


def _truth(app):
    return json.loads((corpus.PACKAGED / "truth" / f"journey-{app}.json").read_text())


def test_committed_file_is_the_derivation():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "derive_exploration_configs.py"
    spec = importlib.util.spec_from_file_location("derive_exploration_configs", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert script.main(["--check"]) == 0


def test_every_rule_holds_on_every_public_app():
    data = ec.load_file()
    assert data["rules_version"] == ec.RULES_VERSION
    assert sorted(data["apps"]) == ec.public_apps()
    for app, row in data["apps"].items():
        doc, truth = _doc(app), _truth(app)
        eligible = ec.eligible_defects(doc)
        deaths = set(ec.death_defects(doc))
        blocks, _ = ec.measured_blocks(doc, truth)
        placed = [d for c in row["configurations"] for d in c["defects"]]
        # Rule 1: every eligible defect in exactly one configuration; nothing else.
        assert sorted(placed) == sorted(eligible), app
        assert sorted(row["excluded"] + eligible) == sorted(
            d["id"] for d in doc["defects"]), app
        for c in row["configurations"]:
            ds = c["defects"]
            # Rule 2: at most one death defect, and `death` names it.
            assert len(deaths & set(ds)) <= 1, (app, c["name"])
            assert c["death"] == next(iter(deaths & set(ds)), None)
            # Rule 3: no known block inside a configuration.
            assert not any((a, b) in blocks for a in ds for b in ds), (app, c["name"])
            assert c["name"].startswith("s")


def test_death_defects_are_the_blocking_defects_of_death_cases():
    doc = _doc("fossify-contacts")
    assert ec.death_defects(doc) == ["contact-without-number-open-crash",
                                     "empty-group-count-crash"]
    for c in doc["test_cases"]:
        design = journey.case_design(c, journey.load_defects(doc))
        if design["blocking"] in ec.death_defects(doc):
            assert journey.expected_death(c)


def test_a_measured_block_separates_two_defects():
    doc, truth = _doc("fossify-contacts"), _truth("fossify-contacts")
    blocks, unmeasured = ec.measured_blocks(doc, truth)
    # contacts-delete's route opens a contact with no number: the crash defect breaks it.
    assert ("contact-without-number-open-crash", "contact-delete-broken") in blocks
    # The inferred block: phone-number-dropped makes every contact one with no number.
    assert ("contact-without-number-open-crash", "phone-number-dropped") in blocks
    assert unmeasured == 0
    row = ec.derive(doc, truth)
    where = {d: c["name"] for c in row["configurations"] for d in c["defects"]}
    assert where["contact-delete-broken"] != where["contact-without-number-open-crash"]
    assert where["phone-number-dropped"] != where["contact-without-number-open-crash"]


def test_an_app_with_no_death_defect_has_one_seeded_configuration():
    row = ec.derive(_doc("openscale"), _truth("openscale"))
    assert len(row["configurations"]) == 1
    assert row["configurations"][0]["death"] is None
    assert row["excluded"] == []          # every declared defect is seeded by a case


def test_parse_configuration_resolves_a_name():
    named = {"s1": ["b", "a"]}
    assert staging.parse_configuration("s1", ["a", "b"], named) == ["b", "a"]
    assert staging.parse_configuration("a", ["a", "b"], named) == ["a"]


def test_cli_stages_a_named_configuration(device, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "_resolve_app_apk", lambda app, spec, mode="hunt": device.apk)
    want = ec.named("fossify-contacts")["s2"]["defects"]
    record = tmp_path / "rec.json"
    out = CliRunner().invoke(cli.main, ["stage", "--app", "fossify-contacts", "--device",
                                        "emulator-1", "--config", "s2", "--record",
                                        str(record)])
    assert out.exit_code == 0, out.output
    assert "has not passed its configuration check" in out.output
    rec = staging.StagingRecord.load(record)
    assert rec.configuration == "s2" and rec.active_defects == want
    assert asyncio.run(staging.check_staging(rec)).ok


def test_list_defects_prints_the_configurations():
    out = CliRunner().invoke(cli.main, ["stage", "--app", "fossify-contacts",
                                        "--list-defects"])
    assert out.exit_code == 0 and "configuration s1 (not checked)" in out.output
