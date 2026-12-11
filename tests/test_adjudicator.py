"""The adjudicator: a pinned model as a second pass on reports the rules left undecided
(QUA-3831). No test calls a model: the client is the word-overlap stand-in or a recorded
Bedrock reply through an httpx mock transport."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import httpx
import pytest

from qualgentbench import adjudicator as adj
from qualgentbench import journey
from qualgentbench.rescore import journey_tasks_by_id

#: The SHA-256 of each prompt version's fixed text (`pin_sha256` over the CURRENT pin).
#: Editing the prompt or the pin without a bump (and a new line here) fails.
PIN_SHA = {1: "f05c8d945f176b52ff33b40aefc213f671abd3737a86531d50bcb0ee7fe0573d",
           2: "06593ae56dd8723c0797b030e86d8dca4d41294be6f943d9172b1e41cd94f753",
           # v3 with the Qwen3 235B pin (QUA-3832); v3 never shipped with gpt-oss-120b.
           3: "7286f2ccb157306b9b5f81822672b50ff25dae3d29fbc030027d46de4c4ec3a5"}

SEEDED = "birday-search-full-name~seeded"
CLEAN = "birday-search-full-name~clean"
CRASH = "search-two-words-crash"
FAKE_PIN = {**adj.PIN, "provider": "fake", "model": adj.FakeClient.model}


@pytest.fixture(scope="module")
def tasks():
    return journey_tasks_by_id(app="birday")


def _report(**kw) -> dict:
    return {"step": None, "screen": "", "observed": "", "expected": "", "description": "",
            "matched": None, "grounded": False, "known": None, "consequence_of": None, **kw}


def _metrics(version: str, reports: list[dict], **kw) -> dict:
    seeded = version == "seeded"
    base = {"version": version, "app_id": "birday", "case_id": "birday-search-full-name",
            "bugs_present": [CRASH] if seeded else [], "bugs_found": [],
            "false_reports": sum(1 for r in reports if r["matched"] is None
                                 and r["known"] is None and r["consequence_of"] is None),
            "blocking": CRASH if seeded else None, "completed": False,
            "completion_scored": True, "reports": reports,
            "completion_reason": (f"reported fail without naming the blocking bug ({CRASH})"
                                  if seeded else "")}
    base.update(kw)
    return base


CRASH_REPORT = _report(screen="Event list", observed="Birday closed",
                       description="Typing a first and last name into search makes the app "
                                   "crash and the event list disappeared")
UNRELATED = _report(screen="Settings", observed="Dark theme",
                    description="The settings toggle label is grey")


# ── the pin and the prompt ───────────────────────────────────────────────────────

def test_the_pin_names_an_open_weights_model_and_three_runs():
    assert adj.PIN["runs"] == adj.RUNS == 3
    assert adj.PIN["prompt_version"] == adj.PROMPT_VERSION
    assert adj.PIN["provider"] == "bedrock" and adj.PIN["model"] == "qwen.qwen3-235b-a22b-2507-v1:0"


def test_the_prompt_and_pin_hash_is_pinned_per_version():
    assert PIN_SHA.get(adj.PROMPT_VERSION) == adj.pin_sha256(), (
        "the adjudicator prompt or pin changed: bump PROMPT_VERSION and add its hash")


def test_the_question_shows_no_model_harness_or_defect_id(tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    [(i, q)] = adj.journey_questions(_metrics("seeded", [CRASH_REPORT]), spec)
    shown = json.dumps(q.inputs()) + adj.user_prompt(q)
    assert CRASH not in shown
    for word in ("claude", "codex", "harness", "model", "mcp", "adb"):
        assert word not in json.dumps(q.inputs()).lower()
    assert set(q.inputs()["report"]) == set(adj.REPORT_FIELDS)
    # The defect's own description and measured text reach the model.
    assert "IndexOutOfBoundsException" in shown or "crash" in shown.lower()
    # The seeded defect, then every birday known behaviour (counted from the corpus, so a
    # truth-review entry does not break this test; QUA-3837 added the third).
    n_known = len(spec.get("known_behaviours") or [])
    assert n_known >= 3
    assert [c.kind for c in q.candidates] == [adj.DEFECT] + [adj.KNOWN] * n_known


_KNOWN = adj.known_candidate({"id": "k1", "description": "The list scrolls to the top",
                              "texts": ["Today"]})
_BASE = {"screen": "Event list", "observed": "Birday closed", "expected": "Results",
         "description": "The app crashes on search"}
#: The user prompt of `_BASE` exactly as prompt version 1 wrote it.
_V1_TEXT = ("REPORT\nscreen: Event list\nobserved: Birday closed\nexpected: Results\n"
            "description: The app crashes on search\n\nPROBLEMS\nA. KNOWN BEHAVIOUR\n"
            "   description: The list scrolls to the top\n   screen texts: \"Today\"\n\n"
            "Answer with one of: A, none.\n")


def test_a_report_without_symptom_or_location_asks_the_v1_question():
    q = adj.question(_BASE, [_KNOWN])
    assert adj.user_prompt(q) == _V1_TEXT
    assert set(q.inputs()["report"]) == set(adj.REPORT_FIELDS)
    # A location without a symptom, or a symptom outside the six classes, is not shown
    # (journey's reader drops both the same way).
    for extra in ({"location": "Search bar"}, {"symptom": "weird", "location": "Search"}):
        q2 = adj.question({**_BASE, **extra}, [_KNOWN])
        assert adj.user_prompt(q2) == _V1_TEXT and q2.inputs() == q.inputs()


def test_a_report_with_symptom_and_location_shows_them():
    q = adj.question({**_BASE, "symptom": "Wrong value", "location": "Search results"},
                     [_KNOWN])
    text = adj.user_prompt(q)
    assert ("description: The app crashes on search\nsymptom: wrong value\n"
            "location: Search results\n\nPROBLEMS\n") in text
    assert text.replace("symptom: wrong value\nlocation: Search results\n", "") == _V1_TEXT
    assert q.inputs()["report"]["symptom"] == "wrong_value"
    assert q.inputs()["report"]["location"] == "Search results"
    # The key moves with the fields, so a v2 answer is never served to the other report.
    assert q.key() != adj.question(_BASE, [_KNOWN]).key()
    only = adj.question({**_BASE, "symptom": "crash"}, [_KNOWN])
    assert "symptom: crash\n\nPROBLEMS" in adj.user_prompt(only)
    assert "location" not in only.inputs()["report"]


def test_the_candidate_side_never_shows_the_defect_symptom_class(tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    report = {**CRASH_REPORT, "symptom": "crash", "location": "Event list"}
    [(_, q)] = adj.journey_questions(_metrics("seeded", [report]), spec)
    shown = adj.user_prompt(q)
    assert shown.count("symptom") == 1 and "symptom: crash" in shown
    for c in q.inputs()["candidates"]:
        assert "symptom" not in json.dumps(c) and "symptom_class" not in c


# ── prompt v3: what the corpus knows about a defect's downstream effects ─────────

def test_a_blocking_crash_shows_that_it_stops_the_app_and_what_it_prevents(tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    eff = adj.defect_effects(spec, CRASH)
    assert eff["stops"] == adj.CRASH
    assert eff["prevents"] and eff["prevents"] in str(spec.get("expected_outcome"))
    assert "home screen" in eff["wordings"]
    [(_, q)] = adj.journey_questions(_metrics("seeded", [CRASH_REPORT]), spec)
    text = adj.user_prompt(q)
    assert "stops the app: yes, it crashes" in text
    assert f"result of the tester's action it prevents: {eff['prevents']}" in text
    assert "words testers have used for it:" in text
    # Still blind: no defect id, and the candidate side shows no symptom class.
    assert CRASH not in text and CRASH not in json.dumps(q.inputs())


def test_effects_come_from_the_gate_then_the_fault_class_never_the_symptom_class():
    spec = {"blocking": "d1", "expected_outcome": "Note saved.",
            "oracle": {"gate": {"anr": True}},
            "defect_meta": {"d1": {"class": "ordering"}, "d2": {"class": "crash"},
                            "d3": {"class": "persistence"}},
            "defects": {"d1": {"symptoms": ["froze"], "symptom_classes": ["crash"]},
                        "d3": {"symptoms": ["not saved"], "symptom_classes": ["crash"]}}}
    assert adj.defect_effects(spec, "d1") == {"stops": adj.FREEZE, "prevents": "Note saved.",
                                              "wordings": ["froze"]}
    # Not blocking: no case result; stops from the fault class only.
    assert adj.defect_effects(spec, "d2") == {"stops": adj.CRASH, "prevents": "",
                                              "wordings": []}
    # A symptom class of crash does not make a persistence fault stop the app.
    assert adj.defect_effects(spec, "d3")["stops"] == ""
    assert adj.defect_effects(spec, "d1", with_outcome=False)["prevents"] == ""


def test_a_side_or_known_candidate_shows_no_effect_lines():
    c = adj.defect_candidate("d", {"summary": "Wrong age"}, ["41"])
    q = adj.question(_BASE, [c, _KNOWN])
    text = adj.user_prompt(q)
    for line in ("stops the app", "prevents", "words testers"):
        assert line not in text
    assert "stops" not in q.inputs()["candidates"][1]


def test_the_consequence_rule_is_bounded_in_the_system_prompt():
    p = adj.SYSTEM_PROMPT
    assert "visible consequence of a planted problem" in p
    assert "only for that action and that result" in p
    assert "a later problem the fault would not cause" in p
    assert "guide to wording only" in p


def test_a_version_1_cache_is_not_read_under_the_current_pin(tmp_path):
    v1 = {**adj.PIN, "prompt_version": 1}
    assert adj.pin_sha256(v1) != adj.pin_sha256()
    q = adj.question(_BASE, [_KNOWN])
    cache = adj.Cache(path=tmp_path / "c.json", pin=v1)
    run = {"answer": "none", "reason": "", "raw": "{}", "usage": {}}
    cache.entries[q.key(v1)] = {"inputs": q.inputs(), "user_prompt_sha256": "x",
                                "runs": [run] * 3, "answer": "none", "split": False}
    cache.save()
    assert len(adj.Cache.load(tmp_path / "c.json", v1).entries) == 1
    assert adj.Cache.load(tmp_path / "c.json", adj.pin()).entries == {}
    # The same file's own pin is still how a rescore re-applies it, and says so.
    assert adj.Cache.load(tmp_path / "c.json").pin["prompt_version"] == 1


def test_a_clean_build_asks_only_about_known_behaviours(tasks):
    spec = dict(tasks[CLEAN].bug_spec)
    [(_, q)] = adj.journey_questions(_metrics("clean", [UNRELATED]), spec)
    assert {c.kind for c in q.candidates} == {adj.KNOWN}
    no_known = dict(spec, known_behaviours=[])
    assert adj.journey_questions(_metrics("clean", [UNRELATED]), no_known) == []


def test_only_reports_the_rules_left_false_are_asked(tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    reports = [dict(CRASH_REPORT, matched=CRASH), dict(UNRELATED, known="x"),
               dict(UNRELATED, consequence_of=CRASH), UNRELATED]
    qs = adj.journey_questions(_metrics("seeded", reports, bugs_found=[CRASH]), spec)
    assert [i for i, _ in qs] == [3]


# ── answers ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,want", [
    ('{"answer": "A", "reason": "same crash"}', "A"),
    ('thinking... {"answer": "b"}', "B"),
    ('{"answer": "None"}', "none"),
])
def test_parse_answer(text, want):
    assert adj.parse_answer(text, ["A", "B"])["answer"] == want


@pytest.mark.parametrize("text", ["no json", '{"answer": "C"}', '{"answer": 1}', "{bad"])
def test_parse_answer_refuses_what_does_not_fit(text):
    with pytest.raises(adj.AdjudicatorError):
        adj.parse_answer(text, ["A", "B"])


def test_majority_and_split():
    assert adj.majority(["A", "A", "A"]) == ("A", False)
    assert adj.majority(["A", "A", "none"]) == ("A", True)
    assert adj.majority(["A", "B", "none"]) == (None, True)
    assert adj.majority(["A", adj.INVALID, adj.INVALID]) == (None, True)
    assert adj.majority(["none", "none", adj.INVALID]) == ("none", True)


# ── the adjudicated block: one-directional ───────────────────────────────────────

def _entry(q: adj.Question, answers: list[str]) -> dict:
    winner, split = adj.majority(answers)
    return {"inputs": q.inputs(), "runs": [{"answer": a} for a in answers],
            "answer": winner, "split": split}


def test_an_adjudicated_find_credits_the_defect_and_the_blocked_completion(tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    m = _metrics("seeded", [CRASH_REPORT], reported_verdict="fail")
    [(i, q)] = adj.journey_questions(m, spec)
    block = adj.adjudicated_block(m, [(i, q, _entry(q, ["A", "A", "none"]))])
    assert block["bugs_found"] == [CRASH] and block["bugs_missed"] == []
    assert block["false_reports"] == 0 and block["recall"] == 1.0
    assert block["completed"] is True and block["blocking_named"] and block["passed"]
    assert block["split"] == 1 and block["credited_defect"] == 1
    # The rules verdict is untouched.
    assert m["bugs_found"] == [] and m["false_reports"] == 1 and m["completed"] is False


def test_none_split_and_unanswered_change_nothing(tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    m = _metrics("seeded", [UNRELATED])
    [(i, q)] = adj.journey_questions(m, spec)
    for entry in (_entry(q, ["none"] * 3), _entry(q, ["A", "B", "none"]), None):
        block = adj.adjudicated_block(m, [(i, q, entry)])
        assert block["bugs_found"] == [] and block["false_reports"] == 1
        assert block["completed"] is False
    assert adj.adjudicated_block(m, [(i, q, None)])["not_decided"] == 1


def test_it_never_removes_rules_credit():
    m = _metrics("seeded", [dict(CRASH_REPORT, matched=CRASH)], bugs_found=[CRASH],
                 false_reports=0, completed=True, completion_reason="")
    block = adj.adjudicated_block(m, [])
    assert block["bugs_found"] == [CRASH] and block["false_reports"] == 0
    assert block["completed"] is True and block["passed"]


def test_a_known_behaviour_clears_a_clean_false_report(tasks):
    spec = dict(tasks[CLEAN].bug_spec)
    m = _metrics("clean", [UNRELATED], completed=True)
    [(i, q)] = adj.journey_questions(m, spec)
    block = adj.adjudicated_block(m, [(i, q, _entry(q, ["B", "B", "B"]))])
    assert block["false_reports"] == 0 and block["credited_known"] == 1
    assert block["bugs_found"] == []


def test_the_blocking_reason_is_the_scorers_own_text():
    src = inspect.getsource(journey.score_record)
    assert ('f"reported fail without naming the blocking bug ({blocking})"' in src)
    assert adj.BLOCKING_UNNAMED.format("X") == "reported fail without naming the blocking bug (X)"


# ── the cache and the commands ───────────────────────────────────────────────────

def _episode(root: Path, name: str, task_id: str, metrics: dict) -> Path:
    d = root / "birday-search-full-name" / name
    d.mkdir(parents=True)
    (d / "result.json").write_text(json.dumps({
        "task_id": task_id, "task_type": journey.TASK_TYPE, "agent": "claude-code",
        "model": "m", "condition": "mcp", "metrics": metrics}))
    return d


def test_ask_saves_every_run_and_a_second_pass_calls_nothing(tmp_path):
    seeded = _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT, UNRELATED]))
    _episode(tmp_path, "ep2", CLEAN, _metrics("clean", [UNRELATED], completed=True))
    client = adj.FakeClient()
    tot = adj.run([tmp_path], client=client, p=FAKE_PIN)
    assert tot["episodes"] == 2 and tot["questions"] == 3
    assert client.calls == 3 * tot["asked"] == 9
    doc = json.loads((seeded / adj.CACHE_FILE).read_text())
    assert doc["pin"] == FAKE_PIN and doc["system_prompt"] == adj.SYSTEM_PROMPT
    for entry in doc["entries"].values():
        assert len(entry["runs"]) == 3 and all("raw" in r for r in entry["runs"])
        assert entry["inputs"]["report"] and entry["user_prompt_sha256"]
    result = json.loads((seeded / "result.json").read_text())
    block = result["metrics"]["adjudicated"]
    assert block["model"] == adj.FakeClient.model and block["questions"] == 2
    # Recorded answers replay with no model: same block, nothing rewritten.
    before = (seeded / "result.json").read_text()
    again = adj.run([tmp_path], client=None, p=FAKE_PIN)
    assert again["called"] == 0 and again["cached"] == 3 and again["results_written"] == 0
    assert (seeded / "result.json").read_text() == before


def test_cache_only_with_no_answers_leaves_questions_undecided(tmp_path):
    d = _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT]))
    tot = adj.run([tmp_path], client=None)
    assert tot["missing"] == 1 and tot["called"] == 0
    block = json.loads((d / "result.json").read_text())["metrics"]["adjudicated"]
    assert block["not_decided"] == 1 and block["false_reports"] == 1
    assert not (d / adj.CACHE_FILE).exists()


def test_a_shared_cache_serves_a_read_only_set(tmp_path):
    d = _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT]))
    before = (d / "result.json").read_text()
    shared = adj.Cache(path=tmp_path / "shared.json", pin=FAKE_PIN)
    adj.run([tmp_path], client=adj.FakeClient(), shared=shared, write=False, p=FAKE_PIN)
    shared.save()
    assert (d / "result.json").read_text() == before and not (d / adj.CACHE_FILE).exists()
    loaded = adj.Cache.load(tmp_path / "shared.json")
    assert loaded.pin == FAKE_PIN and len(loaded.entries) == 1
    assert adj.run([tmp_path], shared=loaded, write=False, p=FAKE_PIN)["cached"] == 1


def test_a_hand_edited_or_other_pin_entry_is_not_read(tmp_path):
    d = _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT]))
    adj.run([tmp_path], client=adj.FakeClient(), p=FAKE_PIN)
    path = d / adj.CACHE_FILE
    assert len(adj.Cache.load(path, FAKE_PIN).entries) == 1
    assert adj.Cache.load(path, adj.pin()).entries == {}          # another pin
    doc = json.loads(path.read_text())
    for e in doc["entries"].values():
        e["answer"] = "A" if e["answer"] != "A" else "none"         # not its runs' majority
    path.write_text(json.dumps(doc))
    assert adj.Cache.load(path, FAKE_PIN).entries == {}


def test_the_budget_stops_before_a_partial_question(tmp_path):
    _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT, UNRELATED]))
    client = adj.FakeClient()
    tot = adj.run([tmp_path], client=client, max_calls=4, p=FAKE_PIN)
    assert client.calls == 3 and tot["asked"] == 1 and tot["missing"] == 1


def test_reapply_follows_the_rules_verdict_and_drops_a_stale_block(tmp_path, tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    d = _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT]))
    adj.run([tmp_path], client=adj.FakeClient(), p=FAKE_PIN)
    m = json.loads((d / "result.json").read_text())["metrics"]
    kept = m.pop("adjudicated")
    adj.reapply(m, d, spec)
    assert m["adjudicated"] == kept
    # The rules now match the report themselves: nothing is asked, the block follows.
    ruled = _metrics("seeded", [dict(CRASH_REPORT, matched=CRASH)], bugs_found=[CRASH],
                     false_reports=0, adjudicated=kept)
    adj.reapply(ruled, d, spec)
    assert ruled["adjudicated"]["questions"] == 0
    (d / adj.CACHE_FILE).unlink()
    adj.reapply(ruled, d, spec)
    assert "adjudicated" not in ruled


def test_the_rescore_call_site_reapplies():
    from qualgentbench import rescore
    src = inspect.getsource(rescore.rescore)
    assert "reapply(v.metrics, run_dir, spec)" in src


# ── the Bedrock client, against a recorded reply ─────────────────────────────────

def test_bedrock_client_sends_the_pinned_request(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "test-token")
    monkeypatch.setenv("AWS_REGION", "us-east-2")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "output": {"message": {"content": [
                {"reasoningContent": {"reasoningText": {"text": "the crash matches A"}}},
                {"text": '{"answer": "A", "reason": "same crash"}'}]}},
            "usage": {"inputTokens": 900, "outputTokens": 40}})

    client = adj.client_for(transport=httpx.MockTransport(handler))
    reply = client.complete("sys", "user")
    assert seen["url"] == ("https://bedrock-runtime.us-east-2.amazonaws.com/model/"
                           "qwen.qwen3-235b-a22b-2507-v1%3A0/converse")
    assert seen["auth"] == "Bearer test-token"
    assert seen["body"]["inferenceConfig"] == {"maxTokens": adj.PIN["max_tokens"], "temperature": 0}
    assert adj.parse_answer(reply.text, ["A"])["answer"] == "A"
    assert reply.usage == {"input_tokens": 900, "output_tokens": 40}


def test_a_failed_call_saves_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "t")
    monkeypatch.setenv("AWS_REGION", "us-east-2")
    client = adj.client_for(transport=httpx.MockTransport(
        lambda r: httpx.Response(403, json={"message": "denied"})))
    d = _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT]))
    tot = adj.run([tmp_path], client=client)
    assert tot["failed_runs"] == 1 and tot["asked"] == 0
    assert not (d / adj.CACHE_FILE).exists()


_OK = {"output": {"message": {"content": [{"text": '{"answer": "none", "reason": "x"}'}]}},
       "usage": {"inputTokens": 10, "outputTokens": 2}}


def _bedrock(monkeypatch, handler, **retry):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "t")
    monkeypatch.setenv("AWS_REGION", "us-east-2")
    slept: list[float] = []
    client = adj.client_for(transport=httpx.MockTransport(handler), sleep=slept.append,
                            **retry)
    return client, slept


def test_a_read_timeout_is_retried_with_backoff(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, json=_OK)

    client, slept = _bedrock(monkeypatch, handler)
    assert adj.parse_answer(client.complete("s", "u").text, ["A"])["answer"] == "none"
    assert len(calls) == 3 and client.retries == 2
    assert slept == [adj.RETRY_BASE_S, adj.RETRY_BASE_S * 2]


def test_retries_stop_at_the_limit_and_raise_an_adjudicator_error(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("timed out", request=request)

    client, slept = _bedrock(monkeypatch, handler)
    with pytest.raises(adj.AdjudicatorError, match="ReadTimeout.*after 4 attempts"):
        client.complete("s", "u")
    assert len(calls) == adj.MAX_ATTEMPTS == 4 and len(slept) == 3


@pytest.mark.parametrize(("status", "attempts"), [(429, 4), (503, 4), (403, 1), (400, 1)])
def test_only_transient_http_errors_are_retried(monkeypatch, status, attempts):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, json={"message": "no"})

    client, _ = _bedrock(monkeypatch, handler)
    with pytest.raises(adj.AdjudicatorError, match=f"HTTP {status}"):
        client.complete("s", "u")
    assert len(calls) == attempts


def test_a_run_that_keeps_timing_out_is_recorded_failed_and_the_run_goes_on(
        monkeypatch, tmp_path):
    client, _ = _bedrock(monkeypatch, lambda r: (_ for _ in ()).throw(
        httpx.ReadTimeout("timed out", request=r)), max_attempts=2)
    _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT, UNRELATED]))
    tot = adj.run([tmp_path], client=client)
    assert tot["questions"] == 2 and tot["failed_runs"] == 2 and tot["missing"] == 2


class _DiesAfter:
    """The stand-in until its Nth call, which raises what a crash would."""
    model = adj.FakeClient.model

    def __init__(self, n: int) -> None:
        self.inner, self.n, self.calls = adj.FakeClient(), n, 0

    def complete(self, system, user):
        self.calls += 1
        if self.calls > self.n:
            raise KeyboardInterrupt
        return self.inner.complete(system, user)


def test_a_run_stopped_midway_keeps_every_answer_given_before_the_stop(tmp_path):
    d = _episode(tmp_path, "ep1", SEEDED, _metrics("seeded", [CRASH_REPORT, UNRELATED]))
    shared = adj.Cache(path=tmp_path / "shared.json", pin=FAKE_PIN)
    with pytest.raises(KeyboardInterrupt):           # dies on the second question's 2nd run
        adj.run([tmp_path], client=_DiesAfter(4), shared=shared, p=FAKE_PIN)
    for path in (d / adj.CACHE_FILE, tmp_path / "shared.json"):
        assert len(adj.Cache.load(path, FAKE_PIN).entries) == 1, path
    assert not list(tmp_path.rglob("*.tmp"))
    # The resumed run asks only the question that was cut off.
    client = adj.FakeClient()
    tot = adj.run([tmp_path], client=client, p=FAKE_PIN)
    assert tot["cached"] == 1 and tot["asked"] == 1 and client.calls == 3


# ── the board ────────────────────────────────────────────────────────────────────

class _R:
    def __init__(self, metrics, provenance=None):
        self.metrics, self.provenance = metrics, provenance or {}
        self.task_type, self.agent, self.model, self.condition = journey.TASK_TYPE, "a", "m", "mcp"
        self.task_id = "birday-search-full-name~" + metrics["version"]
        self.cost_usd, self.wall_time_sec = None, None


def test_the_board_shows_rules_only_beside_the_adjudicated_numbers(tasks):
    spec = dict(tasks[SEEDED].bug_spec)
    m = _metrics("seeded", [CRASH_REPORT], reported_verdict="fail")
    [(i, q)] = adj.journey_questions(m, spec)
    with_block = dict(m, adjudicated=adj.adjudicated_block(m, [(i, q, _entry(q, ["A"] * 3))]))
    clean = _metrics("clean", [UNRELATED], completed=True)
    [plain] = journey.summary([_R(m), _R(clean)])
    assert "adjudicated" not in plain
    [row] = journey.summary([_R(with_block), _R(clean)])
    assert (row["catch_k"], row["catch_n"]) == (0, 1)                    # rules only
    a = row["adjudicated"]
    assert (a["catch_k"], a["catch_n"]) == (1, 1) and a["episodes_without"] == 1
    assert (a["false_alarm_k"], a["false_alarm_n"]) == (1, 1)
    cells = journey.adjudicated_cells(row)
    assert cells["note"] == "1 episodes not adjudicated"
    lines = "\n".join(journey.rates_lines([row]))
    assert "rules + adjudicator" in lines and "rules only" in lines
    from qualgentbench import view
    html = view._with_adjudicator(journey.rates_cells(row), cells, "catch")
    assert html.startswith("rules only ") and "with adjudicator" in html
    assert view._with_adjudicator(journey.rates_cells(plain), None, "catch") == \
        journey.rates_cells(plain)["catch"]
