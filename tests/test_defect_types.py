"""The defect type (QUA-3952): the map of reviewed types, the label file, the guess by rule,
the stamp on an episode, the two reports and the lint."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import yaml
from test_agent_dump import _episode, device  # noqa: F401

from qualgentbench import corpus, defect_types, difficulty, journey
from qualgentbench import episode_runner as er
from qualgentbench.result import RunResult


def _script(name: str):
    path = Path(__file__).parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


report, mix_report, catch_report, lint = map(_script, (
    "difficulty_report", "type_mix_report", "type_catch_report", "lint_journey_cases"))


# ── the corpus ─────────────────────────────────────────────────────────────────

def _untyped(root: Path) -> list[str]:
    return [f"{a}/{d}" for a, ids in report.untyped(root).items() for d in ids]


def test_every_public_defect_has_a_type():
    missing = _untyped(corpus.PACKAGED)
    assert not missing, ("defects without a type (add `defect_type:` to each `defects:` entry "
                         f"in its case file): {', '.join(missing)}")


def test_every_heldout_defect_has_a_type():
    if not corpus.heldout_apps():
        pytest.skip("no held-out split")
    if not (corpus.heldout_dir() / defect_types.MAP_FILE).is_file():
        pytest.skip("the held-out defects are not classified yet")
    assert len(_untyped(corpus.heldout_dir())) == 0, "held-out defects without a type"


def test_the_map_names_only_defects_of_the_corpus():
    known = {f"{a}/{d}" for a in corpus.public_apps()
             for d in defect_types.entries(journey.load_cases(a))}
    assert not set(defect_types.load_map(corpus.PACKAGED)) - known


def test_every_type_is_in_the_doc():
    doc = (corpus.REPO_ROOT / "docs" / "defect-classes.md").read_text()
    assert not [t for t in defect_types.TYPES if f"| `{t}` |" not in doc]
    assert len(set(defect_types.TYPES)) == 13


# ── one tree ───────────────────────────────────────────────────────────────────

def _bug(did: str) -> dict:
    return {"id": did, "reference_report": {"steps": ["s"]}}


def _tree(root: Path, app: str = "demo", authored: str | None = "side-effect") -> Path:
    (root / "test-cases").mkdir(parents=True)
    (root / "difficulty").mkdir()
    doc = {"app": app, "defects": [
        {"id": "old", "kind": "functional", "class": "persistence"},
        {"id": "new", "kind": "display", "class": "content-format", "origin": "x",
         **({"defect_type": authored} if authored else {})}],
        "test_cases": [{"id": f"{app}-{i}", "check": {"steps": ["launch"], "expect": {"present": "x"}},
                        "bugs": [_bug(b) for b in bugs]}
                       for i, bugs in enumerate((["old"], ["old", "new"], []))]}
    (root / "test-cases" / f"{app}.yaml").write_text(yaml.safe_dump(doc))
    (root / defect_types.MAP_FILE).write_text(yaml.safe_dump({"defects": {app: {"old": "not-saved"}}}))
    return root


def test_the_label_file_gets_types_per_defect_and_per_case(tmp_path):
    doc = difficulty.build(_tree(tmp_path / "d"))
    assert doc["defects"] == {
        "demo/new": {"defect_type": "side-effect", "defect_type_source": "authored"},
        "demo/old": {"defect_type": "not-saved", "defect_type_source": "classified"}}
    got = {c: (e["defect_types"], e["hard_types"]) for c, e in doc["cases"].items()}
    assert got == {"demo-0": (["not-saved"], 0), "demo-1": (["not-saved", "side-effect"], 1),
                   "demo-2": ([], 0)}


def test_the_authored_type_wins_and_a_bad_one_is_refused(tmp_path):
    entry = {"defects": [{"id": "old", "defect_type": "absence"}]}
    assert defect_types.of_doc("demo", entry, {"demo/old": "loud"}) == {"old": ("absence", "authored")}
    with pytest.raises(defect_types.DefectTypeError, match="demo/old.*'nope'(?s:.*)wrong-value"):
        defect_types.of_doc("demo", {"defects": [{"id": "old", "defect_type": "nope"}]}, {})
    root = _tree(tmp_path / "d")
    for text in ("defects: {demo: {old: nope}}", "defects: [old]", "[]"):
        (root / defect_types.MAP_FILE).write_text(text)
        with pytest.raises(defect_types.DefectTypeError):
            defect_types.load_map(root)
    assert defect_types.load_map(tmp_path) == {} == defect_types.load_map(None)


@pytest.mark.parametrize("entry,title,want", [
    ({"class": "ordering", "symptom_class": "crash"}, "", "loud"), ({"class": "anr"}, "", "loud"),
    ({"class": "persistence"}, "", "not-saved"),
    ({"class": "lifecycle"}, "Text is lost on rotation", "not-saved"),
    ({"class": "lifecycle"}, "Favorites are removed when the app restarts", "lifecycle-side-effect"),
    ({"class": "widget-inventory", "symptom_class": "extra_item"}, "", "extra-control"),
    ({"class": "widget-inventory", "symptom_class": ["missing_item"]}, "", "absence"),
    ({"class": "content-format"}, "The average is wrong", "derived-value"),
    ({"class": "content-format", "symptoms": ["typo"]}, "The title is misspelled", "wrong-value"),
    ({"class": "navigation"}, "", "wrong-value")])
def test_the_guess_by_rule(entry, title, want):
    assert defect_types.propose(entry, title) == want


@pytest.fixture
def split(tmp_path, monkeypatch):
    public = _tree(tmp_path / "public", authored=None)
    held = _tree(tmp_path / "held", "secretapp", authored=None)
    monkeypatch.setattr(corpus, "PACKAGED", public)
    monkeypatch.setenv(corpus.HELDOUT_ENV, str(held))
    return public, held


def test_the_report_names_an_untyped_public_defect_and_only_counts_heldout_ones(
        split, tmp_path, capsys):
    public, _ = split
    out, draft = tmp_path / "held.yaml", tmp_path / "draft.yaml"
    assert report.main(["--write", "--heldout-out", str(out), "--propose-types", str(draft)]) == 0
    got = capsys.readouterr()
    assert "demo/new has no defect type (a guess: wrong-value)" in got.err
    assert "1 held-out defect(s) have no type" in got.out
    assert "secretapp" not in got.out + got.err + (public / difficulty.SIDECAR).read_text()
    assert yaml.safe_load(out.read_text())["defects"]["secretapp/old"]["defect_type"] == "not-saved"
    assert yaml.safe_load(draft.read_text()) == {
        "defects": {"demo": {"new": "wrong-value"}, "secretapp": {"new": "wrong-value"}}}
    with pytest.raises(SystemExit):
        report.main(["--propose-types", str(corpus.REPO_ROOT / "x.yaml")])


# ── the stamp and the catch report ─────────────────────────────────────────────

def test_the_stamp_reads_the_right_tree_and_never_raises(split):
    public, held = split
    m = {"bugs_present": ["old", "new"], "bugs_found": ["old"]}
    assert defect_types.stamp(m, "secretapp") == {"old": "not-saved", "new": None}
    assert defect_types.stamp({"bugs_present": []}, "demo") == {}
    assert defect_types.stamp({"bugs_present": ["x"]}, "ghost") == {"x": None}
    (held / defect_types.MAP_FILE).write_text("defects: {secretapp: {old: nope}}")
    assert defect_types.stamp(m, "secretapp") == {"old": None, "new": None}


@pytest.mark.parametrize("bugs", [["browser-count-low"], []])
async def test_the_episode_carries_its_types(device, monkeypatch, tmp_path, bugs):  # noqa: F811
    device(u2=False)
    task, opts, _ = _episode(monkeypatch, tmp_path, [])
    task.bug_spec.update(mode="journey", app_id="ankidroid")
    seen = corpus.episode_stamp
    monkeypatch.setattr(corpus, "episode_stamp",
                        lambda app: {**seen(app), "bugs_present": bugs, "bugs_found": []})
    result = await er.run_episode(task, opts)
    assert result.metrics.get("defect_types") == (
        {"browser-count-low": "wrong-value"} if bugs else None)


def _result(model="m1", found=(), case="c", **metrics) -> dict:
    return {"task_id": f"{case}~seeded", "task_version": "v", "task_type": journey.TASK_TYPE,
            "agent": "a", "model": model, "condition": "mcp", "trial": 1, "passed": False,
            "score": 0.0, "weighted_score": 0.0, "started_at": "2027-01-01T00:00:00+00:00",
            "ended_at": "2027-01-01T00:01:00+00:00", "wall_time_sec": 60.0, "exit_code": 0,
            "run_id": "r", "metrics": {
                "app_id": "demo", "version": "seeded", "bugs_present": ["old", "new"],
                "bugs_found": list(found), **metrics}}


def test_catch_rate_by_type(split, tmp_path, capsys):
    docs = [_result(found=["old"], defect_types={"old": "loud", "new": "side-effect"}),
            _result(case="d", found=["new", "old"]),              # from before the stamp
            _result(case="e", infra_failure=True),
            _result(case="f", bugs_present=[], version="clean")]
    runs = tmp_path / "runs"
    for i, d in enumerate([*docs, docs[0]]):                      # the last one is a copy
        (runs / str(i)).mkdir(parents=True)
        (runs / str(i) / "result.json").write_text(json.dumps(d))
    cells = defect_types.catch_by_type([RunResult.model_validate(d) for d in docs])[("a", "m1", "mcp")]
    assert {t: (c["found"], c["present"]) for t, c in cells.items()} == {
        "loud": (1, 1), "side-effect": (0, 1), "not-saved": (1, 1), "untyped": (1, 1)}
    assert catch_report.main([str(runs)]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "side-effect 0 / 1 0%" in out and "hard types 0 / 1 0%" in out and "all 3 / 4 75%" in out
    (tmp_path / "empty").mkdir()
    assert catch_report.main([str(tmp_path / "empty")]) == 1


# ── the mix report and the lint ────────────────────────────────────────────────

def test_the_mix_report(tmp_path, capsys):
    root = _tree(tmp_path / "d")
    (root / difficulty.SIDECAR).write_text(difficulty.dumps(difficulty.build(root)))
    rep = mix_report.mix(root)
    assert rep["types"]["not-saved"] == {"defects": 1, "on_a_case": 1, "cases": 2}
    assert (rep["hard"], rep["defects"], rep["hard_share"], rep["cases"]) == (1, 2, 50.0, 3)
    assert rep["apps"] == {"demo": {"not-saved": 1, "side-effect": 1}}
    assert sum(sum(t.values()) for t in rep["tiers"].values()) == 3
    only = tmp_path / "ids.txt"
    only.write_text("demo-0\n")
    assert mix_report.main(["--root", str(root), "--cases-file", str(only), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["defects"] == 1
    only.write_text("ghost\n")
    assert mix_report.main(["--root", str(root), "--cases-file", str(only)]) == 1
    bare = _tree(tmp_path / "bare", authored=None)
    assert mix_report.main(["--root", str(bare)]) == 1
    assert "demo/new" in capsys.readouterr().out
    assert mix_report.main([]) == 0


def test_lint_refuses_an_unknown_type_and_warns_on_an_easy_case_tagged_hard(tmp_path):
    def found(kind, tags, ids=("old", "new"), cid="c"):
        doc = {"defects": [{"id": "old"}, {"id": "new", "defect_type": kind}],
               "test_cases": [{"id": cid, "bugs": list(ids)}]}
        return [f.level for f in lint.rule_defect_type(doc, "demo", {"demo/old": "loud"},
                                                       {cid: {"tags": tags}})]
    assert found("nope", []) == ["error"]
    assert found("wrong-value", ["hard"]) == ["warning"]
    assert found("wrong-value", ["long"]) == [] == found("side-effect", ["hard"])
    assert found("wrong-value", ["hard"], ids=("old",)) == []
    assert found("wrong-value", ["hard"], ids=("old",), cid="stt-v2-x") == ["warning"]
