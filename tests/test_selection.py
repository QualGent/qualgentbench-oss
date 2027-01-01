"""Named selections, the case filters, and the selection id on results (QUA-3952)."""

from __future__ import annotations

import importlib.util
import json
from fractions import Fraction
from pathlib import Path

import click
import pytest
import test_view as tv
import yaml
from click.testing import CliRunner
from test_agent_dump import _episode, device  # noqa: F401
from test_checkpoint import _FakeSession, _no_device_gate
from test_lanes import FakeEngine, _cfg, _plan, _unit

from qualgentbench import checkpoint, cli, config, corpus, difficulty, journey, lanes
from qualgentbench import episode_runner as er
from qualgentbench import leaderboard, preflight, selection, view, viz
from qualgentbench.selection import CaseScope, Filters, SelectionError

_PATH = Path(__file__).parents[1] / "scripts" / "build_selection.py"
_spec = importlib.util.spec_from_file_location("build_selection", _PATH)
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)

APPS = "ankidroid,fossify-calendar"
A, B, C = "anki-browse-cards", "cal-switch-back-to-list", "cal-create-event"


@pytest.fixture(autouse=True)
def _no_split(monkeypatch):
    monkeypatch.delenv(corpus.HELDOUT_ENV, raising=False)
    monkeypatch.delenv(selection.SELECTION_ID_ENV, raising=False)


@pytest.fixture
def named(monkeypatch, tmp_path):
    """A selection `mini-v1` of cases A and B, for the corpus of this checkout."""
    def write(**change) -> str:
        doc = {"format": 1, "name": "mini-v1", "selection_id": selection.make_id("mini-v1", [A, B]),
               "corpus_version": corpus.corpus_version(), "seed": "s", "quotas": {"D1": 2},
               "heldout": {"count": 0, "sha256": None}, "public_cases": [A, B], **change}
        (tmp_path / "mini-v1.yaml").write_text(yaml.safe_dump(doc))
        return doc["selection_id"]
    monkeypatch.setattr(selection, "path_of",
                        lambda name, root=None: (root or tmp_path) / f"{name}.yaml")
    write.id = write()
    return write


def _scope(tier=None, app=None, case=(), **filters) -> CaseScope:
    return cli._case_scope(tier, app, case, Filters.of(**filters))


# ── ids and files ──────────────────────────────────────────────────────────────

def test_the_id_is_a_hash_of_the_sorted_ids():
    assert selection.make_id("x", ["b", "a", "a"]) == selection.make_id("x", ["a", "b"])
    assert selection.make_id("x", ["a", "b"]) != selection.make_id("x", ["a", "c"])
    assert selection.is_selection_id(selection.make_id("journey-hard-v1", ["a"]))
    assert not selection.is_selection_id("journey-hard-v1")


def test_every_committed_selection_is_valid_for_the_corpus_it_names():
    """A selection stays in the repository after the corpus moves on. It must load on its
    own corpus and be refused, with both versions named, on another."""
    assert "journey-smoke-v1" in selection.names()
    for name in selection.names():
        doc = yaml.safe_load(selection.path_of(name).read_text())
        if doc["corpus_version"] == corpus.corpus_version():
            assert len(selection.load(name).public_cases) + doc["heldout"]["count"] \
                == sum(doc["quotas"].values())
        else:
            with pytest.raises(SelectionError, match=doc["corpus_version"]):
                selection.load(name)


@pytest.mark.parametrize("change,message", [
    ({"corpus_version": "000000000000"}, "was built for corpus 000000000000"),
    ({"public_cases": [A, C]}, "does not match its case list"),
    ({"public_cases": [A, "ghost"], "selection_id": selection.make_id("mini-v1", [A, "ghost"])},
     "does not have: ghost"),
    ({"name": "other"}, "must match the file name"),
])
def test_a_wrong_selection_file_is_refused(named, change, message):
    named(**change)
    with pytest.raises(SelectionError, match=message):
        selection.load("mini-v1")


# ── the filters ────────────────────────────────────────────────────────────────

def test_no_filter_gives_no_id_and_no_case_list():
    assert _scope() == CaseScope(None, None, None)
    assert _scope().plan_fields() == {}


def test_a_filter_that_keeps_the_whole_corpus_gives_no_id():
    everything = ",".join(corpus.public_apps())
    got = _scope(app=everything)
    assert got.cases is None and got.selection_id is None
    # The scope a leaderboard submission uses (docs/submitting.md).
    assert _scope(tier="easy,medium,hard") == CaseScope(None, None, None)


def test_a_named_selection_keeps_its_id_and_a_part_of_it_does_not(named):
    got = _scope(selection="mini-v1")
    assert got.cases == {A, B} and got.selection_id == named.id
    part = _scope(app="ankidroid", selection="mini-v1")
    assert part.cases == {A} and part.selection_id == selection.make_id("adhoc", [A])
    assert part.expression == "app=ankidroid; selection=mini-v1"


def test_an_app_subset_is_a_subset():
    got = _scope(app="ankidroid")
    assert got.cases is None                       # the plan is the one it always was
    assert got.selection_id == selection.make_id("adhoc", journey.case_ids("ankidroid"))


def test_filters_intersect(tmp_path):
    f = tmp_path / "mine.txt"
    f.write_text(f"# my cases\n{A}   # comment\n\n{B}\n{C}\n")
    assert _scope(cases_file=f).cases == {A, B, C}
    assert _scope(app="fossify-calendar", cases_file=f).cases == {B, C}
    assert _scope(case=(B, A), cases_file=f).cases == {A, B}
    labels = difficulty.labels()
    level = labels[A]["case_difficulty"]
    assert _scope(cases_file=f, case_difficulty=level.lower()).cases == {
        c for c in (A, B, C) if labels[c]["case_difficulty"] == level}
    both = _scope(tags=("persistence,data-entry",)).cases
    assert both == {c for c, e in labels.items() if {"persistence", "data-entry"} & set(e["tags"])}


@pytest.mark.parametrize("filters,message", [
    ({"selection": "nope"}, "Available: .*journey-smoke-v1"),
    ({"selection": "../x"}, "Unknown selection"),
    ({"case_difficulty": "D9"}, "Valid: D1, D2, D3, D4"),
    ({"tags": "nope"}, "Valid: .*data-entry"),
    ({"defect_type": "nope"}, "Valid: wrong-value, .*side-effect"),
])
def test_an_unknown_name_is_refused_with_the_valid_ones(filters, message):
    with pytest.raises(click.ClickException, match=message):
        _scope(**filters)


def test_the_cases_file_is_checked(tmp_path):
    f = tmp_path / "mine.txt"
    f.write_text("ghost\n")
    with pytest.raises(click.ClickException, match="(?s)ghost.*" + A):
        _scope(cases_file=f)
    f.write_text("# nothing\n")
    with pytest.raises(click.ClickException, match="names no case"):
        _scope(cases_file=f)
    with pytest.raises(click.ClickException, match="cannot read"):
        _scope(cases_file=tmp_path / "absent.txt")


def test_filters_that_leave_nothing_are_refused(named):
    with pytest.raises(click.ClickException, match="No case matches all the filters"):
        _scope(app="markor", selection="mini-v1")


def test_a_case_without_a_label_is_never_dropped_in_silence(monkeypatch):
    labels = difficulty.labels()
    labels.pop(A)
    monkeypatch.setattr(difficulty, "labels", lambda: labels)
    with pytest.raises(click.ClickException, match=f"no difficulty label: {A}"):
        _scope(case_difficulty="D1")
    assert _scope(app="markor", case_difficulty="D2").cases


@pytest.mark.parametrize("mode", ["hunt", "guided", "all", "create"])
def test_the_filters_are_for_journey_mode(mode):
    with pytest.raises(click.ClickException, match="--mode journey"):
        cli._gate_filters(Filters.of(tags="long"), mode)
    cli._gate_filters(Filters(), mode)


def test_run_refuses_an_unknown_selection_before_any_probe(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_leaderboard_bugs", lambda *a, **k: pytest.fail("probed"))
    got = CliRunner().invoke(cli.main, ["run", "--mode", "journey", "--selection", "nope",
                                        "--runs-dir", str(tmp_path)])
    assert got.exit_code == 1 and "Unknown selection: nope" in got.output


def test_run_refuses_a_bad_driver_id_before_any_probe(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_leaderboard_bugs", lambda *a, **k: pytest.fail("probed"))
    monkeypatch.setenv(selection.SELECTION_ID_ENV, "bad")
    got = CliRunner().invoke(cli.main, ["run", "--mode", "journey", "--runs-dir", str(tmp_path)])
    assert got.exit_code == 1 and "is not a selection id" in got.output


@pytest.mark.parametrize("flag,value", [("--selection", "x"), ("--case-difficulty", "D1"),
                                        ("--tag", "long"), ("--defect-type", "loud"),
                                        ("--cases-file", "x.txt")])
def test_resume_refuses_every_new_scope_flag(flag, value, tmp_path):
    got = CliRunner().invoke(cli.main, ["run", "--resume", "r1", flag, value,
                                        "--runs-dir", str(tmp_path)])
    assert got.exit_code == 2 and flag in got.output


# ── a driver that starts one process per case ──────────────────────────────────

def test_a_driver_names_the_scope_of_the_whole_run(named, monkeypatch):
    monkeypatch.setenv(selection.SELECTION_ID_ENV, "full")
    assert _scope(app="ankidroid", case=(A,)) == CaseScope({A}, None, None)
    monkeypatch.setenv(selection.SELECTION_ID_ENV, named.id)
    assert _scope(app="ankidroid", case=(A,)).selection_id == named.id
    with pytest.raises(click.ClickException, match=f"not in that selection: {C}"):
        _scope(case=(C,))
    monkeypatch.setenv(selection.SELECTION_ID_ENV, "mini-v1@000000000000")
    with pytest.raises(click.ClickException, match=named.id):
        _scope(case=(A,))
    monkeypatch.setenv(selection.SELECTION_ID_ENV, "adhoc@0123456789ab")
    assert _scope(case=(A,)).selection_id == "adhoc@0123456789ab"
    monkeypatch.setenv(selection.SELECTION_ID_ENV, "all of it")
    with pytest.raises(click.ClickException, match="is not a selection id"):
        _scope()


# ── the config file ────────────────────────────────────────────────────────────

def _cfg_doc(**scope) -> dict:
    return {"agent": "claude-code", "model": "m", "scope": {"mode": "journey", **scope}}


def test_the_config_takes_the_same_filters(tmp_path):
    (tmp_path / "mine.txt").write_text(f"{A}\n{B}\n")
    cfg = config.BenchConfig.model_validate(_cfg_doc(cases_file="mine.txt"))
    assert preflight.scope_cases(cfg, tmp_path) == {A, B}
    cfg = config.BenchConfig.model_validate(_cfg_doc(cases=[A], apps=["ankidroid"]))
    assert preflight.scope_cases(cfg, tmp_path) == {A}
    selected, checks = preflight.select_apps(cfg)
    apps, check = preflight.narrow_to_cases(cfg, tmp_path, selected)
    assert [s["app"]["id"] for s in apps] == ["ankidroid"] and check.passed
    bad = config.BenchConfig.model_validate(_cfg_doc(tags=["nope"]))
    apps, check = preflight.narrow_to_cases(bad, tmp_path, selected)
    assert apps == [] and not check.passed and "Unknown tag" in check.detail
    plain = config.BenchConfig.model_validate(_cfg_doc(apps=["ankidroid"]))
    assert preflight.narrow_to_cases(plain, tmp_path, selected) == (selected, None)


def test_a_flag_wins_over_the_config(tmp_path):
    scope = config.BenchConfig.model_validate(_cfg_doc(selection="a", tags=["long"])).scope
    got = cli._config_filters(scope, tmp_path, Filters.of(selection="b"))
    assert got.selection == "b" and got.tags == ("long",)


@pytest.mark.parametrize("scope", [{"mode": "hunt", "tags": ["long"]},
                                   {"mode": "guided", "cases": [A]}, {"mode": "journey"}])
def test_a_config_scope_that_makes_no_sense_is_refused(scope):
    with pytest.raises(ValueError):
        config.Scope.model_validate(scope)


def test_the_launcher_mounts_the_cases_file_beside_the_config(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "launch", Path(__file__).parents[1] / "scripts" / "launch.py")
    launch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launch)
    cfg = tmp_path / "bench.config.yaml"
    cfg.write_text("agent: x\nscope:\n  mode: journey\n  cases_file: mine.txt  # mine\n")
    (tmp_path / "mine.txt").write_text(A)
    cmd = launch.docker_base("img", cfg, tmp_path, None, "d", tty=False)
    assert f"{(tmp_path / 'mine.txt').resolve()}:/app/mine.txt:ro" in cmd


# ── the stamps ─────────────────────────────────────────────────────────────────

async def _run(monkeypatch, tmp_path, *, resume=None, **scope):
    """`_run_episodes` with a stand-in for the lanes: (the LaneRun, plan.json, board.json)."""
    seen = {}

    async def fake_lanes(plan, cfg):
        seen["cfg"], seen["units"] = cfg, [u.task_id for u in plan.units]
        cli._write_board(cfg.runs_dir, cfg.run_id, [])

    apk = tmp_path / "x.apk"
    apk.write_bytes(b"apk")
    monkeypatch.setattr(cli, "_resolve_app_apk", lambda app, spec=None, mode="hunt": apk)
    monkeypatch.setattr(lanes, "run_lanes", fake_lanes)
    monkeypatch.setattr(cli, "_gate_agent_dump", _no_device_gate)
    await cli._run_episodes(["m"], "claude-code", _FakeSession(), "", tmp_path / "runs", 1,
                            mode="journey", devices=["emu-1"], plain=True, yes=True,
                            resume=resume, **scope)
    meta = tmp_path / "runs" / "_runs" / seen["cfg"].run_id
    return seen, *(json.loads((meta / f).read_text()) for f in ("plan.json", "board.json"))


async def test_a_full_run_carries_no_selection_key_anywhere(monkeypatch, tmp_path):
    seen, plan, board = await _run(monkeypatch, tmp_path)
    assert seen["cfg"].selection_id is None
    assert len({t.split("~")[0] for t in seen["units"]}) == sum(
        len(journey.case_ids(a)) for a in corpus.public_apps())
    assert not [k for k in (*plan, *board) if k.startswith("selection")]


async def test_a_subset_run_is_stamped_and_a_resume_restores_the_id(named, monkeypatch, tmp_path):
    seen, plan, board = await _run(monkeypatch, tmp_path, filters=Filters.of("mini-v1"))
    assert {t.split("~")[0] for t in seen["units"]} == {A, B}
    assert set(plan["environment"]["apps"]) == set(APPS.split(","))      # no other app staged
    for doc in (plan, board):
        assert doc["selection_id"] == named.id and doc["selection_filter"] == "selection=mini-v1"
    assert seen["cfg"].selection_id == named.id

    monkeypatch.setenv(selection.SELECTION_ID_ENV, "adhoc@0123456789ab")  # the plan decides
    resume = checkpoint.load_plan(tmp_path / "runs", seen["cfg"].run_id)
    again, plan2, _ = await _run(monkeypatch, tmp_path, resume=resume)
    assert again["cfg"].selection_id == named.id and plan2["selection_id"] == named.id


async def test_the_lanes_hand_the_id_to_every_episode(tmp_path):
    seen = []

    class Recording(FakeEngine):
        async def run_episode(self, task, opts):
            seen.append(opts.selection_id)
            return await FakeEngine.run_episode(self, task, opts)

    cfg = _cfg(tmp_path, Recording(), ["emu-1"])
    cfg.selection_id = "mini-v1@0123456789ab"
    await lanes.run_lanes(_plan([_unit("demoapp"), _unit("notes")]), cfg)
    assert seen == ["mini-v1@0123456789ab"] * 2


@pytest.mark.parametrize("sid", [None, "mini-v1@0123456789ab"])
async def test_the_episode_stamps_its_metrics(device, monkeypatch, tmp_path, sid):  # noqa: F811
    device(u2=False)
    task, opts, _ = _episode(monkeypatch, tmp_path, [])
    task.bug_spec.update(mode="journey", app_id="ankidroid")
    opts.selection_id = sid
    result = await er.run_episode(task, opts)
    assert result.metrics["corpus_version"] == corpus.corpus_version()
    assert result.metrics.get("selection_id") == sid and ("selection_id" in result.metrics) == bool(sid)


def _stamp(runs: Path, ids: list[str | None]) -> None:
    for path, sid in zip(sorted(runs.rglob("result.json")), ids, strict=True):
        doc = json.loads(path.read_text())
        if sid:
            doc["metrics"]["selection_id"] = sid
        path.write_text(json.dumps(doc))


def test_the_set_key_separates_a_subset_and_leaves_a_full_run_as_it_was(tmp_path):
    full = "j-aaaaaaaaaaaa-cccccccccccc-b3"
    runs = tv._stamped(tmp_path / "runs")
    run = tv._run_entry(tv._build(runs, out=runs / "_runs" / "_full"))
    assert run["set_key"] == full
    assert not [k for k in run["versions"] if k.startswith("selection")]
    assert not [k for r in run["board"]["recorded"] for k in r if k.startswith("selection")]

    sid = "mini-v1@0123456789ab"
    _stamp(runs, [sid] * 3)
    built = tv._build(runs, out=runs / "_runs" / "_subset")
    run = tv._run_entry(built)
    assert run["set_key"] == f"{full}-n{sid}" and run["versions"]["mixed"] is False
    assert {r["selection_id"] for r in run["board"]["recorded"]} == {sid}
    assert f"selection {sid}" in tv._versions_line(built.index.read_text())
    assert view._set_key({**run["versions"], "scoring_release": "r1", "device_class": "x"}) \
        == f"{full}-n{sid}-dx-sr1"


def test_a_subset_and_a_full_run_together_are_mixed(tmp_path):
    runs = tv._stamped(tmp_path / "runs")
    _stamp(runs, ["mini-v1@0123456789ab", None, None])
    built = tv._build(runs, out=runs / "_runs" / "_mixed")
    run = tv._run_entry(built)
    assert run["versions"]["mixed"] is True and run["set_key"] is None
    assert "selection: " in built.index.read_text()


def test_a_subset_never_shares_a_board_row_with_a_full_run(tmp_path, capsys):
    runs = tv._stamped(tmp_path / "runs")
    old = [r for r in leaderboard.load_results(runs) if r.task_type == journey.TASK_TYPE]
    sid = "mini-v1@0123456789ab"
    new = [r.model_copy(update={"metrics": {**r.metrics, "selection_id": sid}}) for r in old]
    # A later subset run does not take the full run's episodes out of the board either.
    assert len(leaderboard.dedupe_latest(old + new)) == len(old) * 2
    before, both = journey.summary(old), journey.summary(old + new)
    assert [r for r in both if "selection_id" not in r] == before
    assert len(both) == 2 * len(before)
    assert {viz.row_id(r) for r in both} == {journey.row_key(r) for r in old + new}
    assert all(len(journey.row_key(r)) == 5 for r in old)
    cli._print_journey_table(old)
    assert "mini-v1" not in capsys.readouterr().out
    assert sid in viz.row_label(next(r for r in both if r.get("selection_id")))


# ── list-cases ─────────────────────────────────────────────────────────────────

def test_list_cases(named):
    got = CliRunner().invoke(cli.main, ["list-cases", "--selection", "mini-v1"])
    assert got.exit_code == 0, got.output
    assert f"selection id {named.id}" in got.output and A in got.output and C not in got.output
    rows = [json.loads(line) for line in CliRunner().invoke(
        cli.main, ["list-cases", "--selection", "mini-v1", "--json"]).output.splitlines()]
    assert {r["task_id"] for r in rows} == {f"{c}~{v}" for c in (A, B) for v in ("clean", "seeded")}
    # The lab's own lister prints these keys; they keep their names.
    assert set(rows[0]) == {"app_id", "case_id", "version", "task_id", "heldout", "platform",
                            "bugs", "case_difficulty", "tags", "defect_types", "hard_types"}
    ids = CliRunner().invoke(cli.main, ["list-cases", "--selection", "mini-v1", "--ids"]).output
    assert set(ids.split()) == {A, B}


def test_list_cases_needs_no_label_file(monkeypatch):
    monkeypatch.setattr(difficulty, "labels", dict)
    got = CliRunner().invoke(cli.main, ["list-cases", "--app", "ankidroid", "--json"])
    assert got.exit_code == 0 and json.loads(got.output.splitlines()[0])["case_difficulty"] is None


def test_the_defect_type_filter_combines_with_the_others(monkeypatch):
    labels = difficulty.labels()
    want = {c for c, e in labels.items() if {"cross-screen", "derived-value"} & set(e["defect_types"])}
    assert want and _scope(defect_type="cross-screen,Derived-Value").cases == want
    assert _scope(defect_type="derived-value", app="markor").cases == {"markor-new-note-details"}
    assert _scope(defect_type="loud", case_difficulty="D1").cases == {
        c for c, e in labels.items() if e["case_difficulty"] == "D1" and "loud" in e["defect_types"]}
    scope = config.BenchConfig.model_validate(_cfg_doc(defect_type=["Absence"])).scope
    assert cli._config_filters(scope, Path(), Filters()).defect_types == ("absence",)
    assert cli._config_filters(scope, Path(), Filters.of(defect_type="loud")).defect_types == ("loud",)
    # A label from before defect types is refused, not dropped in silence.
    labels[A] = {k: v for k, v in labels[A].items() if k != "defect_types"}
    monkeypatch.setattr(difficulty, "labels", lambda: labels)
    with pytest.raises(click.ClickException, match=f"without defect types: {A}"):
        _scope(defect_type="loud")


# ── the builder ────────────────────────────────────────────────────────────────

def test_allocate_is_proportional_with_a_floor():
    assert selection.allocate(10, {"a": 60, "b": 30, "c": 10}, "s") == {"a": 6, "b": 3, "c": 1}
    assert selection.allocate(10, {"a": 97, "b": 2, "c": 1}, "s") == {"a": 8, "b": 1, "c": 1}
    got = selection.allocate(7, {"a": 10, "b": 10, "c": 10, "d": 0}, "s")
    assert sorted(got.values()) == [2, 2, 3] and set(got) == {"a", "b", "c"}
    assert set(selection.allocate(2, {"a": 9, "b": 1, "c": 5}, "s")) == {"a", "c"}
    assert selection.allocate(4, {"a": 3, "b": 1}, "s") == {"a": 3, "b": 1}
    assert selection.allocate(0, {"a": 3}, "s") == {}
    with pytest.raises(SelectionError, match="the pool has 4"):
        selection.allocate(5, {"a": 3, "b": 1}, "s")


def test_allocate_never_breaks_its_bounds():
    for n in range(1, 24):
        pools = {"a": 12, "b": 7, "c": 3, "d": 1}
        got = selection.allocate(n, pools, "seed")
        assert sum(got.values()) == n and all(1 <= k <= pools[a] for a, k in got.items())
        assert len(got) == min(n, 4)


POOL = {f"{app}-{t}-{i}": (app, t) for app, k in (("a", 9), ("b", 5), ("c", 1))
        for t in ("D1", "D3") for i in range(k)}
HELD = {f"h-{t}-{i}": ("h", t) for t in ("D1", "D3") for i in range(5)}


def _build(**kw):
    return selection.build("t-v1", kw.pop("quotas", {"D1": 8, "D3": 4}), kw.pop("seed", "s"),
                           **{"public": POOL, "heldout": HELD, "corpus_version": "c",
                              "heldout_version": "h", **kw})


def test_the_build_is_the_same_every_time_and_follows_the_seed():
    one, two = _build(), _build(public=dict(reversed(POOL.items())))
    assert [selection.dumps(d) for d in one] == [selection.dumps(d) for d in two]
    assert _build(seed="other")[0]["selection_id"] != one[0]["selection_id"]


def test_inside_a_stratum_the_first_n_by_hash_are_taken():
    import hashlib
    doc, _ = _build(quotas={"D1": 9}, heldout={})
    mine = [c for c in doc["public_cases"] if c.startswith("a-")]
    want = sorted((c for c in POOL if c.startswith("a-D1")),
                  key=lambda c: hashlib.sha256(f"s:{c}".encode()).hexdigest())
    assert mine == sorted(want[:len(mine)])


def test_the_public_file_never_holds_a_heldout_id():
    doc, private = _build()
    held = private["cases"]
    assert doc["heldout"] == {"count": len(held), "sha256": selection.ids_sha256(held)}
    assert len(held) == 3                                  # 5 of 20 per tier: 2 of 8, 1 of 4
    assert "h-" not in selection.dumps(doc)
    assert doc["selection_id"] == selection.make_id("t-v1", doc["public_cases"] + held)
    assert _build(heldout_share=Fraction(0))[1] is None
    assert len(_build(heldout_share=Fraction(1, 2))[1]["cases"]) == 6


@pytest.mark.parametrize("kw,message", [
    ({"quotas": {"D1": 99}}, "D1: 99 .* the pool has 20"), ({"quotas": {"D9": 1}}, "unknown tier"),
    ({"quotas": {}}, "select nothing"), ({"heldout_share": Fraction(2)}, "between 0 and 1")])
def test_a_build_that_cannot_be_filled_is_refused(kw, message):
    with pytest.raises(SelectionError, match=message):
        _build(**kw)


KINDS = {**{c: {"loud": 1} for c in {**POOL, **HELD}}, "a-D1-8": {"side-effect": 2, "loud": 1},
         "b-D3-4": {"side-effect": 1}, "b-D1-2": {"absence": 1}, "c-D1-0": {"absence": 1}}


def test_the_types_do_not_change_a_build_without_a_type_quota():
    plain, private = _build()
    typed, private2 = _build(kinds=KINDS)
    mix = typed.pop("mix")
    assert typed == plain and private2 == private and "type_quotas" not in typed
    assert mix["cases_per_tier"] == {"D1": 8, "D3": 4}
    assert sum(mix["defects_per_type"].values()) >= 12


@pytest.mark.parametrize("seed", ["s", "t", "u", "v"])
def test_a_type_quota_is_met_inside_the_tier_quotas(seed):
    quota = {"side-effect": 2, "absence": 2}
    one, held = _build(seed=seed, kinds=KINDS, type_quotas=quota)
    again, _ = _build(seed=seed, kinds=KINDS, type_quotas=quota,
                      public=dict(reversed(POOL.items())))
    assert selection.dumps(one) == selection.dumps(again)
    cases = [*one["public_cases"], *held["cases"]]
    for t, n in quota.items():
        assert sum(t in KINDS[c] for c in cases) >= n
    assert one["mix"]["cases_per_tier"] == {"D1": 8, "D3": 4}
    assert len(held["cases"]) == len(_build(seed=seed)[1]["cases"])     # the held-out share
    assert one["mix"]["defects_per_type"]["side-effect"] == 3
    assert one["type_quotas"] == quota


def test_a_type_quota_that_is_already_met_changes_nothing():
    plain, _ = _build(kinds=KINDS)
    got, _ = _build(kinds=KINDS, type_quotas={"loud": 1})
    assert got["selection_id"] == plain["selection_id"]


@pytest.mark.parametrize("quotas,message", [
    ({"absence": 3}, "absence: 3 .* have 2"), ({"nope": 1}, "unknown defect type"),
    ({"loud": 12, "absence": 2}, "do not fit in the tier quotas")])
def test_a_type_quota_that_cannot_be_met_is_refused(quotas, message):
    with pytest.raises(SelectionError, match=message):
        _build(kinds=KINDS, type_quotas=quotas)


def test_the_released_selection_did_not_change():
    doc = yaml.safe_load(selection.path_of("journey-smoke-v1").read_text())
    assert doc["selection_id"] == "journey-smoke-v1@c07300dc3886" and "mix" not in doc
    assert selection.make_id("journey-smoke-v1", doc["public_cases"]) == doc["selection_id"]


def _tree(root: Path, app: str, n: int) -> Path:
    (root / "test-cases").mkdir(parents=True)
    (root / "difficulty").mkdir()
    (root / "test-cases" / f"{app}.yaml").write_text(yaml.safe_dump({
        "app": app, "defects": [], "test_cases": [
            {"id": f"{app}-{i}", "check": {"steps": ["launch"], "expect": {"present": "x"}}}
            for i in range(n)]}))
    (root / difficulty.SIDECAR).write_text(difficulty.dumps(difficulty.build(root)))
    return root


def test_build_write_and_load_with_a_split(tmp_path, monkeypatch, capsys):
    public, held = _tree(tmp_path / "p", "pub", 6), _tree(tmp_path / "h", "hid", 3)
    monkeypatch.setattr(corpus, "PACKAGED", public)
    monkeypatch.setenv(corpus.HELDOUT_ENV, str(held))
    args = ["t-v1", "--quota", "D1=6", "--seed", "s", "--write"]
    assert builder.main(args) == 0 and builder.main(args) == 0          # same bytes: allowed
    assert "4 public and 2 held-out" in capsys.readouterr().out
    text = selection.path_of("t-v1").read_text()
    assert "hid" not in text
    sel = selection.load("t-v1")
    private = selection.path_of("t-v1", held)
    assert selection.heldout_cases(sel) == set(yaml.safe_load(private.read_text())["cases"])

    assert builder.main([*args[:4], "other", "--write"]) == 1            # frozen
    assert "never changes" in capsys.readouterr().err
    assert selection.path_of("t-v1").read_text() == text

    # A released file from before `mix` is accepted as the same selection and not rewritten.
    old = {k: v for k, v in yaml.safe_load(text).items() if k != "mix"}
    selection.path_of("t-v1").write_text(yaml.safe_dump(old))
    assert builder.main(args) == 0
    assert yaml.safe_load(selection.path_of("t-v1").read_text()) == old

    # Without the split: the public part, under the same id (the set key says `none`).
    monkeypatch.delenv(corpus.HELDOUT_ENV)
    assert selection.heldout_cases(sel) == set()
    monkeypatch.setenv(corpus.HELDOUT_ENV, str(held))
    doc = yaml.safe_load(private.read_text())
    private.write_text(yaml.safe_dump({**doc, "cases": doc["cases"][:1]}))
    with pytest.raises(SelectionError, match="does not hold the held-out cases"):
        selection.heldout_cases(sel)
    private.unlink()
    with pytest.raises(SelectionError, match="has no selections/t-v1.yaml"):
        selection.heldout_cases(sel)


def test_a_stale_label_file_is_refused(tmp_path, monkeypatch, capsys):
    public = _tree(tmp_path / "p", "pub", 6)
    monkeypatch.setattr(corpus, "PACKAGED", public)
    with (public / "test-cases" / "pub.yaml").open("a") as f:
        f.write("# edited\n")
    assert builder.main(["t-v1", "--quota", "D1=1", "--seed", "s"]) == 1
    assert "run scripts/difficulty_report.py again" in capsys.readouterr().err
