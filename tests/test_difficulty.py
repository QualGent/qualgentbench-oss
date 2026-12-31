"""Difficulty labels and tags beside the corpus (QUA-3952): the structural rule, the
catch-rate label, what a rewrite of the file keeps, and the held-out boundary."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

from qualgentbench import corpus, difficulty, journey

_PATH = Path(__file__).parents[1] / "scripts" / "difficulty_report.py"
_spec = importlib.util.spec_from_file_location("difficulty_report", _PATH)
report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report)

META = {"boom": {"kind": "functional", "tier": "L4", "class": "crash"},
        "typo": {"kind": "display", "tier": "L1", "class": "content-format"},
        "lost": {"kind": "functional", "tier": "L3", "class": "persistence"},
        "reset": {"kind": "functional", "tier": "L3", "class": "lifecycle"}}


def _case(*bugs: str, steps: int = 10, extra: tuple = (), expect: dict | None = None,
          depth: int = 5) -> dict:
    return {"id": "c1", "check": {"steps": ["launch"] * (steps - len(extra)) + list(extra),
                                  "expect": expect or {"present": "x"}},
            "bugs": [{"id": b, "reference_report": {"steps": ["s"] * depth}} for b in bugs]}


@pytest.mark.parametrize("case,tier,shows", [
    (_case(), "D1", "none"),
    (_case(steps=16), "D2", "none"),
    (_case("boom"), "D1", "loud"),
    (_case("boom", depth=11), "D2", "loud"),
    (_case("typo"), "D2", "screen"),
    (_case("typo", steps=40), "D3", "screen"),
    (_case("typo", steps=80), "D3", "screen"),               # long, but on the screen
    (_case("lost"), "D2", "compare"),
    (_case("lost", steps=16), "D3", "compare"),
    (_case("lost", extra=({"type": "a"},) * 4), "D3", "compare"),
    (_case("reset", extra=({"rotate": "landscape"},)), "D3", "state"),
    (_case("lost", steps=60), "D4", "compare"),
    (_case("lost", steps=60, extra=("relaunch",)), "D4", "state"),
    (_case("boom", steps=80, depth=50), "D2", "loud"),        # long, but it cannot be missed
    (_case("boom", "typo"), "D3", "screen"),                  # the hardest defect decides
    (_case("lost", expect={"db": "x", "crash": "E"}), "D1", "loud"),
])
def test_structural_rule(case, tier, shows):
    got = difficulty.structural(case, META)
    assert (got["tier"], got["shows"]) == (tier, shows)


def test_features_and_derived_tags():
    f = difficulty.structural(_case("lost", "typo", steps=45, extra=(
        "relaunch", {"type": "a"}, {"type": "b"}, {"type": "c"}, {"append": "d"})), META)
    assert (f["ref_steps"], f["typed"], f["defects"], f["needs_state"]) == (45, 4, 2, True)
    assert difficulty.derived_tags(f) == ["long", "persistence", "data-entry", "multi-defect"]
    assert difficulty.derived_tags(difficulty.structural(_case("typo", steps=39), META)) == []


@pytest.mark.parametrize("rate,tier", [(1.0, "easy"), (2 / 3, "easy"), (0.66, "medium"),
                                       (1 / 3, "medium"), (0.33, "hard"), (0.0, "hard")])
def test_empirical_limits(rate, tier):
    assert difficulty.empirical_tier(rate) == tier


def _result(model="m1", found=("b1",), present=("b1",), case="c1", trial=1, **metrics) -> dict:
    return {"task_type": journey.TASK_TYPE, "agent": "a", "model": model, "condition": "mcp",
            "task_id": f"{case}~seeded", "trial": trial, "run_id": "r", "started_at": "t",
            "metrics": {"case_id": case, "app_id": "app", "version": "seeded",
                        "bugs_present": list(present), "bugs_found": list(found), **metrics}}


def test_empirical_is_the_mean_of_the_models_and_drops_what_measured_nothing():
    rs = [_result("m1", trial=t) for t in range(1, 5)]                # 4 of 4
    rs += [_result("m2", found=()), _result("m3", found=())]          # 0 of 1, twice
    rs += [_result("m1")]                                             # a copy of trial 1
    rs += [_result("m4", infra_failure=True), _result("m5", version="clean")]
    cases, defects = difficulty.empirical(rs)
    assert cases == {"c1": {"tier": "medium", "catch_rate": 0.3333, "models": 3, "episodes": 6}}
    assert defects == {"app/b1": cases["c1"]}


def test_empirical_counts_each_defect_alone():
    cases, defects = difficulty.empirical([_result(present=("b1", "b2"), found=("b1",))])
    assert cases["c1"]["catch_rate"] == 0.5
    assert {d: e["catch_rate"] for d, e in defects.items()} == {"app/b1": 1.0, "app/b2": 0.0}


def test_the_empirical_label_wins_only_from_three_models():
    d2, d4 = {"tier": "D2"}, {"tier": "D4"}
    assert difficulty.case_difficulty(d2, None) == "D2"
    assert difficulty.case_difficulty(d2, {"tier": "easy", "models": 2}) == "D2"
    assert difficulty.case_difficulty(d2, {"tier": "easy", "models": 3}) == "D1"
    assert difficulty.case_difficulty(d2, {"tier": "hard", "models": 3}) == "D3"
    assert difficulty.case_difficulty(d4, {"tier": "hard", "models": 3}) == "D4"
    assert difficulty.case_difficulty(d4, {"tier": "medium", "models": 3}) == "D2"


def _tree(root: Path, app: str = "demo", ids: tuple = ("c1", "c2")) -> Path:
    (root / "test-cases").mkdir(parents=True)
    (root / "test-cases" / f"{app}.yaml").write_text(yaml.safe_dump({
        "app": app, "defects": [{"id": "lost", "kind": "functional", "class": "persistence"}],
        "test_cases": [{**_case("lost"), "id": i} for i in ids]}))
    return root


def test_a_rewrite_keeps_hand_written_tags_and_saved_numbers(tmp_path):
    root = _tree(tmp_path)
    rs = [_result(m, present=("lost",), found=()) for m in ("m1", "m2", "m3")]
    for r in rs:
        r["metrics"]["app_id"] = "demo"
    doc = difficulty.build(root, rs)
    assert doc["cases"]["c1"]["case_difficulty"] == "D3" and "empirical" not in doc["cases"]["c2"]
    assert set(doc["defects"]) == {"demo/lost"}
    doc["cases"]["c1"]["tags"] = ["money", "long"]          # `long` is by rule, and is wrong
    again = difficulty.build(root, None, doc)
    assert again["cases"]["c1"]["tags"] == ["money"]
    assert again["cases"]["c1"]["empirical"] == doc["cases"]["c1"]["empirical"]
    assert again["defects"] == doc["defects"]
    assert yaml.safe_load(difficulty.dumps(again, "note")) == again


def test_the_committed_file_is_up_to_date():
    """After a change to a case file, run `scripts/difficulty_report.py --write`."""
    doc = difficulty.load(corpus.PACKAGED)
    assert doc == difficulty.build(corpus.PACKAGED, None, doc)
    assert set(doc["cases"]) == {c for a in corpus.public_apps() for c in journey.case_ids(a)}


def test_the_labels_are_outside_the_corpus_hash():
    files = {p.relative_to(corpus.PACKAGED).parts[0] for p in corpus.corpus_files(corpus.PACKAGED)}
    assert files == {"test-cases", "truth"}


# ── the script ─────────────────────────────────────────────────────────────────

@pytest.fixture
def split(tmp_path, monkeypatch):
    public, held = _tree(tmp_path / "public"), _tree(tmp_path / "held", "secretapp", ("s1",))
    monkeypatch.setattr(corpus, "PACKAGED", public)
    monkeypatch.setenv(corpus.HELDOUT_ENV, str(held))
    runs = tmp_path / "runs"
    for i, case in enumerate(("c1", "s1")):
        for m in ("m1", "m2", "m3"):
            p = runs / f"{case}-{m}" / "result.json"
            p.parent.mkdir(parents=True)
            r = _result(m, case=case, present=("lost",), found=("lost",))
            r["metrics"]["app_id"] = ("demo", "secretapp")[i]
            p.write_text(json.dumps(r))
    return public, held, runs


def test_the_public_file_never_names_a_heldout_case(split, tmp_path, capsys):
    public, _, runs = split
    out = tmp_path / "private.yaml"
    assert report.main(["--write", "--results", str(runs), "--heldout-out", str(out)]) == 0
    text = (public / difficulty.SIDECAR).read_text() + capsys.readouterr().out
    assert "s1:" not in text and "secretapp" not in text
    held = yaml.safe_load(out.read_text())
    assert held["cases"]["s1"]["empirical"]["models"] == 3
    assert set(held["defects"]) == {"secretapp/lost"} and "c1" not in held["cases"]


def test_without_the_split_the_other_cases_are_only_counted(split, monkeypatch, capsys):
    _, _, runs = split
    monkeypatch.delenv(corpus.HELDOUT_ENV)
    assert report.main(["--results", str(runs)]) == 0
    out = capsys.readouterr().out
    assert "1 other case(s)" in out and "s1" not in out


def test_heldout_labels_are_refused_inside_the_repository(split):
    with pytest.raises(SystemExit):
        report.main(["--heldout-out", str(corpus.REPO_ROOT / "x.yaml")])


def test_labels_merge_the_split(split):
    public, held, _ = split
    for root in (public, held):
        (root / "difficulty").mkdir()
        (root / difficulty.SIDECAR).write_text(difficulty.dumps(difficulty.build(root)))
    assert set(difficulty.labels()) == {"c1", "c2", "s1"}
