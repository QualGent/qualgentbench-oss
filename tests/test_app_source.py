"""An app whose source is in this repository (`build.source`, QUA-3959).

Its defects are written in that source and not as patches in the benchmark spec, so the
rules that tests/test_seed_gating.py and tests/test_journey_canaries.py read off a patch
are read off the source here: every defect has an off switch and reports itself, no flag
is undeclared, and the generated flag shim is never committed.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

from qualgentbench import journey

ROOT = Path(__file__).parents[1]
_CALL = re.compile(r'QgbFlags\.(on|fired)\("([^"]+)"\)')


def _build_app():
    spec = importlib.util.spec_from_file_location("build_app", ROOT / "scripts" / "build_app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _apps() -> list[tuple[str, dict]]:
    specs = [(p.stem, yaml.safe_load(p.read_text()))
             for p in sorted((ROOT / "src/qualgentbench/data/benchmarks").glob("*.yaml"))]
    return [(a, s) for a, s in specs if (s.get("build") or {}).get("source")]


def _sources(spec: dict) -> dict[Path, str]:
    root = ROOT / spec["build"]["source"]
    return {p: p.read_text() for p in root.rglob("*.kt") if "build" not in p.relative_to(root).parts}


def test_there_is_an_app_with_its_own_source():
    assert [a for a, _ in _apps()] == ["cratewise"]


@pytest.mark.parametrize("app_id,spec", _apps(), ids=lambda v: v if isinstance(v, str) else "")
def test_the_source_and_the_spec_name_the_same_defects(app_id, spec):
    declared = {str(b["id"]) for b in spec["bugs"]}
    calls = [c for text in _sources(spec).values() for c in _CALL.findall(text)]
    assert {i for kind, i in calls if kind == "on"} == declared
    assert {i for kind, i in calls if kind == "fired"} == declared
    # The graders read the canaries of an app off its spec.
    assert {b["canary"] for b in spec["bugs"]} == {f'QgbFlags.fired("{i}")' for i in declared}


@pytest.mark.parametrize("app_id,spec", _apps(), ids=lambda v: v if isinstance(v, str) else "")
def test_every_marker_is_written_inside_its_own_gate(app_id, spec):
    """A `fired` outside the gate writes a marker on the clean version, which the harness
    reads as a broken flag gate. The nearest gate above each call must be its own."""
    for path, text in _sources(spec).items():
        gate = None
        for kind, bug_id in _CALL.findall(text):
            if kind == "on":
                gate = bug_id
            else:
                assert bug_id == gate, f"{path.name}: {bug_id} fires under the gate of {gate}"


@pytest.mark.parametrize("app_id,spec", _apps(), ids=lambda v: v if isinstance(v, str) else "")
def test_journey_defects_are_declared_in_the_spec(app_id, spec):
    doc = journey.load_cases(app_id)
    if doc is None:
        pytest.skip("no journey cases yet")
    assert set(journey.load_defects(doc)) <= {str(b["id"]) for b in spec["bugs"]}


@pytest.mark.parametrize("app_id,spec", _apps(), ids=lambda v: v if isinstance(v, str) else "")
def test_the_generated_shim_is_not_committed(app_id, spec):
    ignored = (ROOT / spec["build"]["source"] / ".gitignore").read_text().split()
    assert spec["flags"]["file"] in ignored


def test_build_app_reads_the_defects_of_the_source(tmp_path, monkeypatch):
    build_app = _build_app()
    monkeypatch.setattr(build_app, "QGB", tmp_path)
    (tmp_path / "apps/x").mkdir(parents=True)
    spec = {"build": {"source": "apps/x"}, "bugs": [{"id": "a"}, {"id": "b", "patch": {}}, {"id": "c", "patch": {"file": "f"}}]}
    source = tmp_path / "apps/x/A.kt"
    source.write_text('if (QgbFlags.on("a")) QgbFlags.fired("a"); QgbFlags.on("b")')
    with pytest.raises(SystemExit, match="'b' has no patch"):
        build_app._in_source_bugs(spec)
    source.write_text(source.read_text() + 'QgbFlags.fired("b")')
    assert build_app._in_source_bugs(spec) == ["a", "b"]
    assert build_app._source_dir(spec["build"]) == tmp_path / "apps/x"


def test_an_upstream_app_has_no_source_dir():
    build_app = _build_app()
    assert build_app._source_dir({"dir": "Birday"}) is None
    assert build_app._in_source_bugs({"build": {"dir": "Birday"}, "bugs": [{"id": "a"}]}) == []


def test_every_defect_but_the_hang_has_a_host_route():
    for app_id, spec in _apps():
        routes = json.loads((ROOT / spec["build"]["source"] / "app/src/test/resources/defects.json").read_text())
        assert {str(b["id"]) for b in spec["bugs"]} - set(routes) == {"show-more-hangs-on-last-page"}
        assert set(routes) <= {str(b["id"]) for b in spec["bugs"]}
