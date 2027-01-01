"""The proof of a defect that only the picture shows (QUA-3959, scripts/visual_proof.py)."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import sys
from pathlib import Path

import pytest
from PIL import Image

from qualgentbench import journey

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


vp = _load("visual_proof")
dj = _load("derive_journey")
lint = _load("lint_journey_cases")
rp = dj.rp

REGION = [0.0, 0.5, 1.0, 1.0]
WANT = {"total-hidden": {"step": 2, "region": REGION}}


def _png(box=None, color=(0, 0, 0), size=vp.DISPLAY[:2]) -> bytes:
    im = Image.new("RGB", size, (255, 255, 255))
    if box:
        im.paste(color, box)
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


PLAIN, WRONG = _png(), _png((0, 1428, 1280, 1600))


def _judge(clean=None, seeded=None, diffs=None, fired=None, density=480, want=WANT):
    clean = clean or [{2: PLAIN}] * 3
    seeded = seeded or [{2: WRONG}] * 3
    return vp.judge(want, clean, seeded, diffs or [[]] * 3, fired or [["total-hidden"]] * 3, density)


def test_a_picture_difference_in_the_region_proves_the_defect():
    measured, problems = _judge()
    assert problems == []
    rec = measured["total-hidden"]
    assert rec["changed"] == [pytest.approx(172 / 1428, abs=1e-4)] * 3 and rec["noise"] == [0, 0]
    assert rec["display"] == list(vp.DISPLAY)
    assert rec["thresholds"] == {"level": 40, "min_changed": 0.02, "max_noise": 0.001}


@pytest.mark.parametrize("kwargs,words", [
    ({"seeded": [{2: WRONG}, {2: PLAIN}, {2: WRONG}]}, "changed share"),
    ({"seeded": [{2: _png((0, 0, 1280, 900))}] * 3}, "changed share"),             # outside the region
    ({"seeded": [{2: _png((0, 1428, 1280, 1600), (230, 230, 230))}] * 3}, "changed share"),
    ({"clean": [{2: PLAIN}, {2: _png((0, 1428, 1280, 1440))}, {2: PLAIN}]}, "clean trials differ"),
    ({"clean": [{2: PLAIN}], "seeded": [{2: WRONG}]}, "one clean trial"),
    ({"fired": [["total-hidden"], [], ["total-hidden"]]}, "no fired marker in seeded trial 2"),
    ({"diffs": [[], [], [{"step": 2, "added": ["x"], "removed": []}]]}, "texts of step 2 differ in trial 3"),
    ({"seeded": [{2: b""}] * 3}, "no screenshot"),
    ({"density": 420}, "corpus display"),
])
def test_each_condition_is_needed(kwargs, words):
    _, problems = _judge(**kwargs)
    assert any(words in p for p in problems), problems


def test_a_text_difference_at_another_step_is_allowed():
    assert _judge(diffs=[[{"step": 5, "added": ["x"], "removed": []}]] * 3)[1] == []


def test_two_defects_may_not_share_pixels():
    want = {**WANT, "other": {"step": 2, "region": [0.0, 0.4, 1.0, 0.6]}}
    _, problems = _judge(fired=[["total-hidden", "other"]] * 3, want=want)
    assert any("overlap" in p for p in problems)


def test_the_proof_replaces_the_missing_marker_and_nothing_else():
    row = {"problems": ["display bug total-hidden has no marker", "display bug late has no marker"],
           "side": [{"bug": "total-hidden", "marker": "", "visible_steps": [], "texts": []}], "agrees": False}
    vp.apply(row, WANT, {"total-hidden": {}}, [])
    assert row["problems"] == ["display bug late has no marker"] and row["agrees"] is False
    assert row["side"][0]["visible_steps"] == [2]


# ── the derive: unchanged for every case without a visual defect ───────────────

def _walk(monkeypatch, **kwargs):
    calls: list[str] = []

    async def note(name, result=None):
        calls.append(name)
        return result

    monkeypatch.setattr(rp, "dump_vh", lambda *a, **k: note("dump", '<hierarchy><node text="A"/></hierarchy>'))
    monkeypatch.setattr(rp, "crash_window", lambda *a: note("window", ""))
    monkeypatch.setattr(rp, "_press", lambda *a: note("press"))
    monkeypatch.setattr(rp, "crash_verdict", lambda serial, bundle, since, res: note("verdict", res))
    monkeypatch.setattr(rp, "_SETTLE_S", 0)
    monkeypatch.setattr(dj, "wait_stable", lambda *a: note("stable"))
    monkeypatch.setattr(dj, "_screencap", lambda *a: note("screencap", b"png"))
    steps = [dj.truth.Step("press", "back"), dj.truth.Step("wait", "")]
    _, dumps = asyncio.run(dj.run_with_dumps("s", "b", steps, **kwargs))
    return calls, dumps


def test_a_case_without_a_visual_defect_makes_the_same_device_calls(monkeypatch):
    calls, dumps = _walk(monkeypatch)
    assert calls == ["window", "press", "dump", "stable", "stable", "dump", "verdict"]
    assert dumps == [["A"], ["A"]]


def test_the_picture_is_taken_after_its_step(monkeypatch):
    shots = {1: b""}
    calls, dumps = _walk(monkeypatch, shots=shots)
    assert calls[:4] == ["window", "press", "stable", "screencap"] and shots == {1: b"png"}
    assert dumps == [["A"], ["A"]]


# ── lint and credit ────────────────────────────────────────────────────────────

def _doc(**defect):
    return {"defects": [{"id": "total-hidden", "kind": "display", "class": "layout",
                         "symptom_class": "other", "visual_element": ["total"],
                         "symptoms": ["total overlaps", "total is unreadable"], **defect}],
            "test_cases": [{"id": "c", "check": {"steps": ["launch", "wait"]},
                            "bugs": [{"id": "total-hidden", "visual": dict(WANT["total-hidden"])}]}]}


def test_a_sound_visual_defect_passes_the_lint():
    assert lint.rule_visual(_doc()) == []
    doc = _doc()
    assert lint.rule_quotable(doc["test_cases"][0], journey.load_defects(doc)) == []


@pytest.mark.parametrize("defect", [
    {"symptoms": ["overlapping text"]}, {"symptoms": ["total"]}, {"marker": "Total: $5"},
    {"kind": "functional"}, {"visual_element": []},
])
def test_an_unsound_visual_defect_is_refused(defect):
    assert lint.rule_visual(_doc(**defect))


@pytest.mark.parametrize("visual", [
    {"step": 3, "region": REGION}, {"step": 1, "region": [0, 0, 2, 1]},
    {"step": 1, "region": [0.5, 0, 0.5, 1]}, {"step": 1}, None,
])
def test_an_unusable_declaration_is_refused(visual):
    doc = _doc()
    doc["test_cases"][0]["bugs"][0]["visual"] = visual
    assert lint.rule_visual(doc)


def test_visual_goes_with_a_visual_element():
    doc = _doc()
    del doc["test_cases"][0]["bugs"][0]["visual"]
    assert lint.rule_visual(doc)


def _credit(description: str, observed: str = ""):
    doc = _doc()
    design = journey.case_design(doc["test_cases"][0], journey.load_defects(doc))
    spec = {"active_bugs": design["bugs"], "blocking": None, "defects": journey.load_defects(doc),
            "side": [{**s, "texts": []} for s in design["side"]]}
    bug = journey.BugReport(step=1, screen="", observed=observed, expected="", description=description)
    return journey.match_report_route(bug, spec)


def test_a_report_is_credited_by_its_words_and_never_by_a_general_phrase():
    assert _credit("The total overlaps the tax line.") == ("total-hidden", "symptom")
    assert _credit("The total is unreadable.", observed="Total: $5.00") == ("total-hidden", "symptom")
    for spray in ("Overlapping text on the screen.", "The layout is broken.", "Total", "A wrong icon."):
        assert _credit(spray) == (None, None)
