"""The adjudicator's accuracy check (QUA-3832): extracting the labelled questions from a
regression set and measuring answers against labels. No test calls a model: the client is
the word-overlap stand-in, or answers are written into the cache by hand."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qualgentbench import adjudicator as adj
from qualgentbench import adjudicator_check as chk
from qualgentbench.rescore import journey_tasks_by_id

SEEDED = "birday-search-full-name~seeded"
CLEAN = "birday-search-full-name~clean"
CRASH = "search-two-words-crash"
MINUS = "favorites-countdown-minus-sign"
AEGIS_CLEAN = "aegis-transfer-two-entries~clean"
FAKE_PIN = {**adj.PIN, "provider": "fake", "model": adj.FakeClient.model}


@pytest.fixture(scope="module")
def tasks():
    return {**journey_tasks_by_id(app="birday"), **journey_tasks_by_id(app="aegis")}


def _report(matched=None, known=None, consequence_of=None, **kw) -> dict:
    return {"step": None, "screen": "", "observed": "", "expected": "", "description": "",
            "grounded": False, "matched": matched, "known": known,
            "consequence_of": consequence_of, **kw}


CRASH_TEXT = {"screen": "Event list", "observed": "Birday closed",
              "description": "Typing a first and last name into search makes the app "
                             "crash and the event list disappeared"}
MINUS_TEXT = {"screen": "Favorites", "observed": "-256",
              "description": "The favorites countdown shows a minus sign before 256 days"}
UNRELATED_TEXT = {"screen": "Settings", "observed": "Dark theme",
                  "description": "The settings toggle label is grey"}


def _label(label_id, task_id, report, answer, *, app="birday", bugs=()):
    build = task_id.rsplit("~", 1)[1]
    return {"label_id": label_id, "episode_id": label_id.split("#")[0], "task_id": task_id,
            "app": app, "build": build, "bugs_present": list(bugs),
            "report": {k: report.get(k, "") for k in adj.REPORT_FIELDS}, "answer": answer}


def _labels():
    return [
        _label("ep-a#0", SEEDED, CRASH_TEXT, CRASH, bugs=[CRASH]),
        _label("ep-a#1", SEEDED, UNRELATED_TEXT, "none", bugs=[CRASH]),
        _label("ep-b#0", CLEAN, MINUS_TEXT, MINUS),
        _label("ep-b#1", CLEAN, UNRELATED_TEXT, "none"),
        _label("ep-c#0", AEGIS_CLEAN, UNRELATED_TEXT, "none", app="aegis"),
    ]


def _answer(q: adj.Question, cache: adj.Cache, answers: list[str]) -> None:
    """Write a valid cache entry for `q` whose runs gave `answers` (letters or none)."""
    winner, split = adj.majority(answers, int(cache.pin["runs"]))
    cache.entries[q.key(cache.pin)] = {
        "inputs": q.inputs(), "user_prompt_sha256": "x",
        "runs": [{"answer": a, "reason": "", "raw": "", "usage":
                  {"input_tokens": 1000, "output_tokens": 500}} for a in answers],
        "answer": winner, "split": split}


def _letter(q: adj.Question, cid: str) -> str:
    return next(lab for lab, c in zip(q.labels, q.candidates, strict=True) if c.id == cid)


# ── building questions from labels ──────────────────────────────────────────────

def test_a_label_is_asked_with_the_adjudicators_own_question(tasks):
    lab = _labels()[0]
    q, cands, problem = chk.label_question(lab, tasks)
    assert problem is None
    metrics = {"version": "seeded", "app_id": "birday", "bugs_present": [CRASH],
               "reports": [_report(**CRASH_TEXT)]}
    [(_i, want)] = adj.journey_questions(metrics, dict(tasks[SEEDED].bug_spec))
    assert q.key() == want.key() and cands[0].id == CRASH


def test_a_label_does_not_depend_on_the_rule_outcome(tasks):
    """The rules may credit the report today (a normaliser change): the label is still
    asked, because it is built from the report, not from `journey_questions`."""
    lab = _labels()[0]
    q, _c, _p = chk.label_question(lab, tasks)
    metrics = {"version": "seeded", "app_id": "birday", "bugs_present": [CRASH],
               "reports": [_report(matched=CRASH, **CRASH_TEXT)]}
    assert adj.journey_questions(metrics, dict(tasks[SEEDED].bug_spec)) == []
    assert q is not None


def test_a_clean_build_with_no_known_behaviours_is_not_asked(tasks):
    q, cands, problem = chk.label_question(_labels()[4], tasks)
    assert q is None and cands == [] and problem is None


def test_a_stale_label_is_reported_not_scored(tasks):
    lab = _label("ep-z#0", SEEDED, CRASH_TEXT, "no-such-defect", bugs=[CRASH])
    _q, _c, problem = chk.label_question(lab, tasks)
    assert "not a candidate" in problem
    out, _ = chk.check([lab], adj.Cache(pin=FAKE_PIN), tasks)
    s = chk.summarise(out, adj.Cache(pin=FAKE_PIN))
    assert s["label_problems"] and not s["passed"] and not s["complete"]


# ── measuring ───────────────────────────────────────────────────────────────────

def _cache_with(tasks, answers: dict[str, list[str]]) -> tuple[adj.Cache, set[str]]:
    """A cache answering each label id with runs given as candidate ids or none."""
    cache = adj.Cache(pin=dict(adj.PIN))
    keys = set()
    for lab in _labels():
        q, _c, _p = chk.label_question(lab, tasks)
        if q is None or lab["label_id"] not in answers:
            continue
        runs = [a if a in (adj.NONE, adj.INVALID) else _letter(q, a)
                for a in answers[lab["label_id"]]]
        _answer(q, cache, runs)
        keys.add(q.key(cache.pin))
    return cache, keys


def test_all_right_passes_every_bar(tasks):
    cache, keys = _cache_with(tasks, {"ep-a#0": [CRASH] * 3, "ep-a#1": ["none"] * 3,
                                      "ep-b#0": [MINUS] * 3, "ep-b#1": ["none"] * 3})
    out, _ = chk.check(_labels(), cache, tasks)
    s = chk.summarise(out, cache, keys)
    assert s["asked"] == 4 and s["not_asked"] == 1 and s["decided"] == 4
    assert s["accuracy"]["rate"] == 1.0 and s["split"]["k"] == 0
    assert s["false_credit"]["k"] == 0 and s["clean_wrongly_excused"] == 0
    assert s["passed"] and s["complete"]
    assert s["confusion"] == {"defect": {"defect (right)": 1}, "known": {"known (right)": 1},
                              "none": {"none": 2}}
    # 4 questions x 3 runs x (1000 in, 500 out) at the pinned model's price.
    assert s["cost"]["runs"] == 12
    pin_in, pin_out = chk.PRICES[adj.PIN["model"]]
    assert s["cost"]["usd"] == pytest.approx((12000 * pin_in + 6000 * pin_out) / 1e6)


def test_a_clean_report_excused_wrongly_fails_the_bar(tasks):
    cache, keys = _cache_with(tasks, {"ep-a#0": [CRASH] * 3, "ep-a#1": ["none"] * 3,
                                      "ep-b#0": [MINUS] * 3, "ep-b#1": [MINUS] * 3})
    out, _ = chk.check(_labels(), cache, tasks)
    s = chk.summarise(out, cache, keys)
    assert s["clean_wrongly_excused"] == 1 and s["false_credit"]["k"] == 1
    assert not s["bars"]["clean_wrongly_excused"] and not s["passed"]
    assert s["confusion"]["none"] == {"known (wrong)": 1, "none": 1}


def test_split_and_no_majority_are_counted(tasks):
    cache, keys = _cache_with(tasks, {"ep-a#0": [CRASH, CRASH, "none"],
                                      "ep-a#1": ["none"] * 3,
                                      "ep-b#0": [MINUS, "none", "invalid"],
                                      "ep-b#1": ["none"] * 3})
    out, _ = chk.check(_labels(), cache, tasks)
    s = chk.summarise(out, cache, keys)
    assert s["split"]["k"] == 2 and s["no_majority"] == 1
    # A 2-1 majority stands and is right; no majority is not a credit and is wrong.
    assert s["accuracy"]["k"] == 3
    assert s["confusion"]["known"] == {"no majority": 1}
    assert not s["bars"]["split_rate"]


def test_unanswered_questions_make_the_check_incomplete(tasks):
    cache, keys = _cache_with(tasks, {"ep-a#0": [CRASH] * 3})
    out, _ = chk.check(_labels(), cache, tasks)
    s = chk.summarise(out, cache, keys)
    assert s["unanswered"] == 3 and not s["complete"] and not s["passed"]
    assert "INCOMPLETE" in chk.render(s)


def test_the_fake_client_runs_end_to_end_and_a_second_pass_calls_nothing(tasks, tmp_path):
    labels = tmp_path / "labels.jsonl"
    labels.write_text("".join(json.dumps(x) + "\n" for x in _labels()))
    cache = tmp_path / "cache.json"
    rc = chk.main(["check", str(labels), "--cache", str(cache), "--ask", "--fake",
                   "--json", str(tmp_path / "s.json")])
    s = json.loads((tmp_path / "s.json").read_text())
    assert rc in (0, 1) and s["decided"] == 4 and s["latency_s"]["calls"] == 12
    doc = json.loads(cache.read_text())
    assert doc["pin"]["model"] == adj.FakeClient.model and len(doc["entries"]) == 4
    rc2 = chk.main(["check", str(labels), "--cache", str(cache), "--fake",
                    "--json", str(tmp_path / "s2.json")])
    s2 = json.loads((tmp_path / "s2.json").read_text())
    assert rc2 == rc and s2["latency_s"]["calls"] == 0 and s2["accuracy"] == s["accuracy"]


def test_a_check_stopped_midway_keeps_every_answer_given_before_the_stop(
        tasks, tmp_path, monkeypatch):
    labels = tmp_path / "labels.jsonl"
    labels.write_text("".join(json.dumps(x) + "\n" for x in _labels()))
    cache = tmp_path / "cache.json"
    real = adj.FakeClient

    class Dies(real):
        def complete(self, system, user):
            if self.calls >= 7:                     # the third question's second run
                raise KeyboardInterrupt
            return super().complete(system, user)

    monkeypatch.setattr(adj, "FakeClient", Dies)
    with pytest.raises(KeyboardInterrupt):
        chk.main(["check", str(labels), "--cache", str(cache), "--ask", "--fake"])
    assert len(adj.Cache.load(cache, FAKE_PIN).entries) == 2
    assert not list(tmp_path.glob(".*.tmp"))


def test_asking_without_bedrock_keys_asks_nothing(tasks, tmp_path, monkeypatch):
    for k in chk.BEDROCK_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)  # no .env here
    labels = tmp_path / "labels.jsonl"
    labels.write_text("".join(json.dumps(x) + "\n" for x in _labels()))
    called = []
    monkeypatch.setattr(adj, "client_for", lambda *a, **k: called.append(1))
    rc = chk.main(["check", str(labels), "--cache", str(tmp_path / "c.json"), "--ask"])
    assert rc == 2 and not called and not (tmp_path / "c.json").exists()


def test_a_model_override_is_stored_under_its_own_pin(tasks):
    p = {**adj.PIN, "model": "openai.gpt-oss-120b-1:0"}
    assert adj.pin_sha256(p) != adj.pin_sha256()
    assert chk.PRICES.get("some.unlisted-model") is None  # reported unpriced, never $0


# ── extract ─────────────────────────────────────────────────────────────────────

def _set(root: Path, tasks) -> tuple[Path, Path]:
    """A two-episode regression set: one seeded episode whose recorded verdict counted
    the crash report false and whose current verdict credits it (a patched report), plus
    an unrelated report still false; one clean aegis episode with a false report."""
    eps = {
        "ep-s": (SEEDED, "birday", "seeded", [CRASH],
                 [_report(**CRASH_TEXT), _report(**UNRELATED_TEXT)],
                 [_report(matched=CRASH, **CRASH_TEXT), _report(**UNRELATED_TEXT)]),
        "ep-c": (AEGIS_CLEAN, "aegis", "clean", [],
                 [_report(**UNRELATED_TEXT)], [_report(**UNRELATED_TEXT)]),
    }
    manifest, verdicts = [], []
    for eid, (tid, app, build, bugs, old, new) in eps.items():
        d = root / "episodes" / eid
        d.mkdir(parents=True)
        (d / "result.json").write_text(json.dumps(
            {"metrics": {"reports": old, "scorer_version": 3}}))
        manifest.append({"episode_id": eid, "path": f"episodes/{eid}", "task_id": tid,
                         "app": app, "case": tid.split("~")[0], "build": build,
                         "heldout": False})
        verdicts.append({"episode_id": eid, "status": "rescored", "verdict": {"metrics": {
            "version": build, "app_id": app, "bugs_present": bugs, "reports": new}}})
    (root / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest))
    v = root / "verdicts.jsonl"
    v.write_text("".join(json.dumps(x) + "\n" for x in verdicts))
    return root, v


def test_extract_selects_false_and_patched_reports(tasks, tmp_path):
    root, v = _set(tmp_path, tasks)
    rows = chk.extract(root, v, tasks)
    by_id = {r["label_id"]: r for r in rows}
    assert set(by_id) == {"ep-s#0", "ep-s#1", "ep-c#0"}
    assert by_id["ep-s#0"]["sources"] == ["patched"]
    assert by_id["ep-s#0"]["rules"] == {"verdicts": f"matched:{CRASH}", "recorded": "false",
                                        "recorded_scorer": 3}
    assert by_id["ep-s#1"]["sources"] == ["rules_false"]
    assert by_id["ep-s#0"]["asked"]
    assert by_id["ep-s#0"]["candidates"][0] == {
        "label": "A", "id": CRASH, "kind": "defect",
        "summary": by_id["ep-s#0"]["candidates"][0]["summary"]}
    # The prompt a labeller reads is the model's prompt: no defect id in it.
    assert CRASH not in by_id["ep-s#0"]["prompt"]
    assert by_id["ep-c#0"]["asked"] is False and by_id["ep-c#0"]["prompt"] is None
    assert all(r["answer"] is None for r in rows)
