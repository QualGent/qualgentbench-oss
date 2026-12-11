"""The scoring release (QUA-3834, plan F13): one computed identifier over everything that
can change a journey verdict.

* It is pinned (`tests/scoring_release_pin.txt`), so a change to any input fails here
  until the pin is refreshed on purpose.
* Each input moves it: the scorer closure, the public corpus, the brief version, the
  record contract (version and schemas) and the adjudicator pin. The adjudicator moves
  `scoring_release` only; `rules_release`, which every rules-only number depends on,
  stays put. The held-out split moves neither (it is `heldout_version`, a stamp of its
  own), so a public release is the same on a machine without the split.
* Every verdict carries both, a rescore re-stamps them, and the regression diff ignores
  them by default.
* Two results with different releases never share a board set.

To refresh the pin after an intended change to an input:

    VIRTUAL_ENV= uv run python -m qualgentbench.scoring_release --pin-line --ticket QUA-NNNN

and append the printed line to `tests/scoring_release_pin.txt`.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_view as tv

from qualgentbench import adjudicator, brief, corpus, episode_record, journey, rescore
from qualgentbench import scorer_closure, scoring_release, view

PIN = Path(__file__).parent / "scoring_release_pin.txt"
REFRESH = ("an input of the scoring release changed: refresh the pin with "
           "`python -m qualgentbench.scoring_release --pin-line --ticket <ticket>` "
           "(tests/test_scoring_release.py)")


def read_pin(path: Path = PIN) -> tuple[str, str]:
    """(scoring_release, rules_release) of the LAST line; `#` starts a comment."""
    rows = [line.split("#", 1)[0].split() for line in path.read_text().splitlines()]
    rows = [r for r in rows if r]
    assert rows, f"{path} pins nothing"
    rel, rules = rows[-1]
    return rel, rules


def test_the_release_is_pinned():
    rel, rules = read_pin()
    now = scoring_release.compute()
    assert now == {"scoring_release": rel, "rules_release": rules}, REFRESH


def test_the_process_stamp_is_the_computed_release():
    assert scoring_release.current() == scoring_release.compute()
    s = scoring_release.current()
    s["scoring_release"] = "x"                      # a copy: the cache is not changed
    assert scoring_release.current() == scoring_release.compute()


def test_the_inputs_are_what_the_plan_names():
    full = scoring_release.inputs()
    assert set(full) == {"recipe", "scorer_closure", "corpus_version", "brief_version",
                         "contract", "adjudicator"}
    assert full["scorer_closure"] == scorer_closure.closure_sha256()
    assert full["corpus_version"] == corpus.corpus_version()
    assert full["brief_version"] == brief.BRIEF_VERSION
    assert full["contract"]["version"] == episode_record.CONTRACT_VERSION
    assert full["adjudicator"] == adjudicator.pin_sha256()
    assert set(scoring_release.rules_inputs(full)) == set(full) - {"adjudicator"}
    # The normaliser is inside the closure it hashes.
    items = {f"{m}.{n}" for m, n in scorer_closure.Closure().items()}
    assert {"journey.normalise_phrase", "journey.phrase_in"} <= items


def _moved(monkeypatch, attr_owner, name, value) -> tuple[bool, bool]:
    before = scoring_release.compute()
    monkeypatch.setattr(attr_owner, name, value)
    after = scoring_release.compute()
    return (before["scoring_release"] != after["scoring_release"],
            before["rules_release"] != after["rules_release"])


def test_the_scorer_closure_moves_both(monkeypatch):
    assert _moved(monkeypatch, scorer_closure, "closure_sha256", lambda: "0" * 64) == (True, True)


def test_a_scorer_source_edit_moves_both(monkeypatch):
    """Not a stub: one line added to the normaliser in the parsed source."""
    src = (scorer_closure.SRC / "journey.py").read_text(encoding="utf-8")
    sig = "def normalise_phrase(text: str) -> str:\n"
    assert src.count(sig) == 1
    edited = src.replace(sig, sig + "    text = text + ''\n", 1)
    real = scorer_closure.closure_sha256
    assert _moved(monkeypatch, scorer_closure, "closure_sha256",
                  lambda: real(sources={"journey": edited})) == (True, True)


def test_the_corpus_moves_both(monkeypatch):
    assert _moved(monkeypatch, corpus, "corpus_version", lambda: "c" * 12) == (True, True)


def test_the_brief_version_moves_both(monkeypatch):
    assert _moved(monkeypatch, brief, "BRIEF_VERSION", brief.BRIEF_VERSION + 1) == (True, True)


def test_the_contract_version_moves_both(monkeypatch):
    assert _moved(monkeypatch, episode_record, "CONTRACT_VERSION",
                  episode_record.CONTRACT_VERSION + 1) == (True, True)


def test_a_schema_edit_moves_both(monkeypatch):
    real = episode_record.load_schema

    def edited(name):
        doc = real(name)
        return {**doc, "description": "edited"} if name == "report" else doc
    assert _moved(monkeypatch, episode_record, "load_schema", edited) == (True, True)


def test_a_schema_reformat_moves_neither(monkeypatch):
    """Key order and whitespace are not the schema."""
    real = episode_record.load_schema
    assert _moved(monkeypatch, episode_record, "load_schema",
                  lambda n: dict(reversed(list(real(n).items())))) == (False, False)


def test_the_adjudicator_pin_moves_the_scoring_release_only(monkeypatch):
    """A later adjudicator change (QUA-3832 may still change the model) leaves every
    rules-only comparison standing."""
    assert _moved(monkeypatch, adjudicator, "PIN",
                  {**adjudicator.PIN, "model": "another-open-model"}) == (True, False)


def test_the_adjudicator_prompt_moves_the_scoring_release_only(monkeypatch):
    assert _moved(monkeypatch, adjudicator, "SYSTEM_PROMPT",
                  adjudicator.SYSTEM_PROMPT + " ") == (True, False)


def test_the_heldout_split_moves_neither(monkeypatch, tmp_path):
    """Held-out files live outside the repository: a release that hashed them would
    differ between machines. They are pinned by `heldout_version` instead."""
    before = scoring_release.compute()
    (tmp_path / "test-cases").mkdir()
    (tmp_path / "test-cases" / "x.yaml").write_text("app: x\n")
    monkeypatch.setenv(corpus.HELDOUT_ENV, str(tmp_path))
    assert corpus.heldout_version() is not None
    assert scoring_release.compute() == before
    assert scoring_release.describe()["not_hashed"]["heldout_version"] == corpus.heldout_version()


def test_every_verdict_carries_the_release():
    from test_journey import _spec, _task
    v = journey.journey_verdict("", "m", _task(_spec()))
    assert {k: v.metrics[k] for k in scoring_release.STAMP_KEYS} == scoring_release.current()


def test_a_rescore_records_and_restamps_the_release():
    trace = rescore.rescore_trace({"scoring_release": "old", "rules_release": "oldr"})
    assert trace["rescored_from"]["scoring_release"] == "old"
    assert trace["rescored_from"]["rules_release"] == "oldr"
    assert {k: trace["rescored_with"][k] for k in scoring_release.STAMP_KEYS} \
        == scoring_release.current()


def test_the_regression_diff_ignores_the_release_by_default():
    a = {"status": "rescored", "verdict": {"metrics": {"scoring_release": "a", "rules_release": "b",
                                                        "completed": True}}}
    b = {"status": "rescored", "verdict": {"metrics": {"scoring_release": "c", "completed": True}}}
    assert rescore.regression_diff(a, b) == []
    assert rescore.regression_diff(a, b, ignore=()) != []


def test_the_command_prints_the_release_with_its_inputs(capsys):
    assert scoring_release.main([]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["scoring_release"] == scoring_release.compute()["scoring_release"]
    assert doc["rules_release"] == scoring_release.compute()["rules_release"]
    assert doc["inputs"] == scoring_release.inputs()
    assert doc["not_hashed"]["scorer_version"] == journey.SCORER_VERSION
    assert scoring_release.main(["--pin-line", "--ticket", "QUA-1"]) == 0
    rel, rules, *_ = capsys.readouterr().out.split()
    assert (rel, rules) == read_pin() or (rel, rules) == tuple(scoring_release.compute().values())


def test_a_published_release_reads_by_its_name(monkeypatch):
    monkeypatch.setattr(scoring_release, "RELEASE_NAMES", {"abc": "2026.12-r1"})
    assert scoring_release.name("abc") == "2026.12-r1"
    assert scoring_release.name("def") == "def" and scoring_release.name(None) is None


# ── the board ──────────────────────────────────────────────────────────────────

def test_set_key_carries_the_release():
    base = {"mode": "journey", "mixed": False, "corpus": "c0", "heldout": None, "brief": "5"}
    assert view._set_key(base) == "j-c0-none-b5"                 # before the stamp
    assert view._set_key({**base, "scoring_release": "r1"}) == "j-c0-none-b5-sr1"
    assert view._set_key({**base, "scoring_release": "r1", "device_class": "x"}) \
        == "j-c0-none-b5-dx-sr1"
    assert view._set_key({**base, "scoring_release": "r1"}) \
        != view._set_key({**base, "scoring_release": "r2"})


def _release(runs: Path, releases: list[str | None]) -> None:
    """Write `releases` (in sorted result.json order) into the recorded verdicts; None
    leaves a verdict as it was written before the stamp."""
    paths = sorted(runs.rglob("result.json"))
    assert len(paths) == len(releases)
    for path, rel in zip(paths, releases):
        if rel is None:
            continue
        doc = json.loads(path.read_text())
        doc["metrics"]["scoring_release"] = rel
        doc["metrics"]["rules_release"] = "rules-" + rel
        path.write_text(json.dumps(doc))


def test_two_releases_never_share_a_board_set(tmp_path):
    """The acceptance test of QUA-3834: runs scored by different releases file under
    different sets, and one run holding both is mixed and files under none."""
    keys = []
    for rel in ("aaaaaaaaaaaa", "bbbbbbbbbbbb"):
        runs = tv._stamped(tmp_path / rel / "runs")
        _release(runs, [rel] * 3)
        run = tv._run_entry(tv._build(runs, out=runs / "_runs" / "_v"))
        v = run["versions"]
        assert v["scoring_release"] == rel and v["mixed"] is False
        assert v["rules_release"] == "rules-" + rel
        assert run["set_key"] == v["set_key"] and run["set_key"].endswith(f"-s{rel}")
        keys.append(run["set_key"])
    assert keys[0] != keys[1]

    runs = tv._stamped(tmp_path / "mixed" / "runs")
    _release(runs, ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "aaaaaaaaaaaa"])
    res = tv._build(runs, out=runs / "_runs" / "_v")
    run = tv._run_entry(res)
    v = run["versions"]
    assert v["mixed"] is True and run["set_key"] is None
    assert v["scoring_releases"] == ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]
    line = tv._versions_line(res.index.read_text())
    assert "MIXED" in line and "scoring release: aaaaaaaaaaaa, bbbbbbbbbbbb" in line


def test_a_run_recorded_before_the_stamp_keeps_its_set_key(tmp_path):
    runs = tv._stamped(tmp_path / "runs")
    run = tv._run_entry(tv._build(runs))
    assert run["versions"]["scoring_releases"] == []
    assert "-s" not in run["set_key"] and run["versions"]["mixed"] is False


def test_stamped_beside_unstamped_is_mixed(tmp_path):
    runs = tv._stamped(tmp_path / "runs")
    _release(runs, ["aaaaaaaaaaaa", None, None])
    run = tv._run_entry(tv._build(runs))
    assert run["versions"]["mixed"] is True and run["set_key"] is None
    assert run["versions"]["scoring_release_unstamped"] == 2


def _result(rel: str | None, version: str = "clean") -> SimpleNamespace:
    """The fields `journey.summary` reads off a result."""
    m = {"version": version, "completed": True, "bugs_present": [], "bugs_found": [],
         "false_reports": 0}
    if rel:
        m["scoring_release"] = rel
    return SimpleNamespace(task_id="c~clean", task_type=journey.TASK_TYPE, agent="a",
                           model="m", condition="raw", metrics=m, provenance={},
                           wall_time_sec=60.0)


def test_a_board_row_with_two_releases_is_flagged():
    [row] = journey.summary([_result("r1"), _result("r1")])
    assert row["scoring_release"] == "r1" and row["mixed_scoring_release"] is False
    [row] = journey.summary([_result("r1"), _result("r2")])
    assert row["scoring_release"] is None and row["scoring_releases"] == ["r1", "r2"]
    assert row["mixed_scoring_release"] is True


@pytest.mark.parametrize("key", scoring_release.STAMP_KEYS)
def test_the_release_is_not_a_verdict_rule(key):
    """No scoring module reads the stamp back: it is written, never consulted."""
    for mod in scorer_closure.SCORING_MODULES:
        src = (scorer_closure.SRC.joinpath(*mod.split(".")).with_suffix(".py")
               .read_text(encoding="utf-8"))
        assert f'.get("{key}")' not in src and f'["{key}"]' not in src, mod
