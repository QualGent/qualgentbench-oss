"""The per-adapter translators write the episode record (QUA-3825).

Every built-in adapter writes a record that validates against the contract
(docs/episode-record.md); the two transcript formats translate one MCP episode into the
same observations and actions; and what the record holds is what the journey scorer
reads off the transcript today (grounding text, screen-witness text, the screen reads,
final-read truncation), so QUA-3826 can switch the scorer to the record with zero
verdict differences. The scorer's own copies of the reply-shape and harness-line rules
must stay equal to the translator's until QUA-3826 deletes them."""

from __future__ import annotations

import json
import re

import pytest

from qualgentbench.adapters import transcript_reads
from qualgentbench import journey
from qualgentbench.adapters import REGISTRY
from qualgentbench.adapters import translate as tr
from qualgentbench.episode_record import validate_record
from qualgentbench.episode_record_writer import device_facts_doc, write_record

from test_mcp_scoring_parity import Call, Say, _case, _claude, _codex, _episode, _screen


def _record_events(folder):
    return [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]


def _scored(events):
    """Observations and actions without ids, extensions and notes: what a scorer may read."""
    out = []
    for e in events:
        if e["type"] == "note":
            continue
        out.append({k: v for k, v in e.items()
                    if k not in ("id", "seq", "extensions", "action_id", "file")})
    return out


# An episode with every shape the translator must sort: a truncated screen read, an echo
# (text entry), a refused call's envelope, a harness hook refusal, claude-code's image
# line, and a call the episode ended before answering.
_TRUNCATED = json.dumps({"elements": [{"text": "Keyboard q"}], "truncated": True,
                         "total_elements": 40})


def _shapes_episode(version: str = "seeded") -> list:
    return _episode(version)[:-3] + [
        Call("mobile_type_text", {"text": "Lunch"}, "Set focused field to: 'Lunch'"),
        Call("mobile_tap", {"text": "Saved"},
             "Error executing tool mobile_tap: Element 'Saved' not found."),
        Call("mobile_tap_and_observe", {"text": "Save"}, _TRUNCATED, image=True),
        Say("Filing the result."),
    ]


def _claude_with_harness_lines(episode: list) -> str:
    """claude-code adds `[Image: source: <path>]` beside each image, and reports a hook's
    refusal as the tool result; the last call is never answered."""
    lines = [json.loads(x) for x in _claude(episode).splitlines()]
    for ev in lines:
        if ev.get("type") == "user":
            blocks = ev["message"]["content"][0]["content"]
            if any(b.get("type") == "image" for b in blocks):
                blocks.insert(1, {"type": "text",
                                  "text": "[Image: source: /runs/case/ep-1/workspace/s.png]"})
    lines.insert(-1, {"type": "assistant", "message": {"id": "m-hook", "content": [
        {"type": "tool_use", "id": "hook-1", "name": "mcp__device__mobile_tap",
         "input": {"text": "Refill"}},
        {"type": "tool_use", "id": "late-1", "name": "mcp__device__mobile_swipe",
         "input": {"direction": "up"}}]}})
    lines.insert(-1, {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "hook-1", "is_error": True,
         "content": "PreToolUse:mcp__device__mobile_tap hook error: [/runs/x/hooks/budget]: "
                    "step budget spent"}]}})
    return "\n".join(json.dumps(x) for x in lines) + "\n"


def _write(tmp_path, adapter: str, transcript: str, version: str = "seeded",
           launched: bool = True, **spec_extra):
    task = _case(version)
    spec = dict(task.bug_spec, truncated=False, timed_out=False, exit_code=0, step_cap=40,
                oracle_result="holds", fired=[], app_crash_count=0,
                ended_in_package="com.futsch1.medtimer", off_app=False, **spec_extra)
    folder = tmp_path / adapter / version
    problems = write_record(
        folder, transcript=transcript, spec=spec, adapter_name=adapter,
        agent_cli_version="1.2.3", episode_id="ep-0123456789ab", condition="mcp",
        package="com.futsch1.medtimer", model="claude-opus-5", provider=None,
        wall_time_s=61.5, steps=12, agent_launched=launched, time_limit_s=3000,
        commit="0" * 40)
    return folder, problems


@pytest.mark.parametrize("adapter", sorted(REGISTRY))
@pytest.mark.parametrize("version", ["clean", "seeded"])
def test_every_adapter_writes_a_record_that_validates(tmp_path, adapter, version):
    manifest = REGISTRY[adapter].manifest
    ep = _shapes_episode(version)
    transcript = _codex(ep) if manifest.record_format == tr.CODEX_JSONL else _claude(ep)
    folder, problems = _write(tmp_path, adapter, transcript, version)
    assert problems == []
    caps = json.loads((folder / "capabilities.json").read_text())
    assert caps["harness"]["name"] == adapter
    if manifest.package:
        assert caps["harness"]["pin"] == {"kind": "package_version",
                                          "value": f"{manifest.package}@1.2.3"}
    else:
        assert caps["harness"]["pin"] == {"kind": "commit", "value": "0" * 40}
    episode = json.loads((folder / "episode.json").read_text())
    assert (episode["build"], episode["case_id"]) == (version, "medtimer-check-stock")
    assert (episode["active_defects"] == []) == (version == "clean")
    # The adapter-side gates ran before the record was written (QUA-3827).
    assert (episode["gates"]["contamination"], episode["gates"]["budget"]) == ("clean", "within")
    report = json.loads((folder / "report.json").read_text())
    assert report["source"] == "findings_file"
    assert report["verdict"] == ("pass" if version == "clean" else "fail")
    assert list(folder.glob("files/*.png")), "the screen reads' images are kept"


def test_every_adapter_declares_a_manifest_and_a_translator():
    for name, cls in REGISTRY.items():
        assert cls.manifest is not None and cls.manifest.name == name
        assert tr.translator_for(cls.manifest).record_format == cls.manifest.record_format


def test_one_mcp_episode_translates_the_same_from_both_formats(tmp_path):
    ep = _shapes_episode()
    claude = tr.ClaudeStreamTranslator().events(_claude(ep), "mcp", tmp_path / "a")
    codex = tr.CodexJsonTranslator().events(_codex(ep), "mcp", tmp_path / "b")
    assert _scored(claude) == _scored(codex)
    assert [e.get("origin") for e in claude if e["type"] == "note"] == \
           [e.get("origin") for e in codex if e["type"] == "note"]


def test_each_reply_lands_where_the_contract_puts_it(tmp_path):
    events = tr.ClaudeStreamTranslator().events(
        _claude_with_harness_lines(_shapes_episode()), "mcp", tmp_path)
    by_tool: dict[str, list] = {}
    for e in events:
        by_tool.setdefault((e.get("extensions") or {}).get("tool"), []).append(e)

    # A text entry's reply is its own argument: an echo note, never an observation.
    typed = by_tool["mobile_type_text"]
    assert [(e["type"], e.get("kind"), e.get("origin")) for e in typed] == [
        ("action", "type", None), ("note", None, "device_echo")]
    assert typed[0]["input"] == "Lunch"
    # The refusal envelope: a refused action and a refusal note.
    saved = [e for e in by_tool["mobile_tap"] if e.get("target") == "Saved"
             or "Saved" in e.get("text", "")]
    assert [(e["type"], e.get("status"), e.get("origin")) for e in saved] == [
        ("action", "refused", None), ("note", None, "device_refusal")]
    # The step budget's hook: refused before the device, all harness text.
    hooked = [e for e in by_tool["mobile_tap"] if e.get("target") == "Refill"
              or "hook error" in e.get("text", "")]
    assert [(e["type"], e.get("status"), e.get("origin")) for e in hooked] == [
        ("action", "refused", None), ("note", None, "harness")]
    # Never answered: an action whose status cannot be ok.
    late = by_tool["mobile_swipe"][-1]
    assert (late["type"], late["status"], late["extensions"].get("unanswered")) == (
        "action", "error", True)
    # claude-code's image line is a harness note and never in an observation's text.
    assert any(e["type"] == "note" and e["origin"] == "harness"
               and e["text"].startswith("[Image: source:") for e in events)
    assert not any("[Image: source:" in e.get("text", "") for e in events
                   if e["type"] == "observation")
    # The truncated read: a screen observation, answering its tap, flagged by the tool.
    last = [e for e in by_tool["mobile_tap_and_observe"] if e["type"] == "observation"
            and e["source"] == "screen"][-1]
    assert last["truncated"] is True
    assert any(e["id"] == last["action_id"] and e["kind"] == "tap" for e in events)
    # A targeted query, a device-state answer and a screenshot.
    assert by_tool["mobile_find_views"][0]["source"] == "query"
    assert by_tool["mobile_get_screen_size"][0]["source"] == "device_state"
    assert any(e.get("source") == "screenshot" and (tmp_path / e["file"]).is_file()
               for e in events)
    # Bookkeeping (the report tool) is not a device event at all.
    assert "mobile_report_result" not in by_tool


def _raw_claude() -> str:
    """A raw-arm claude-code episode: adb through Bash."""
    calls = [
        ("adb shell input tap 540 300 && adb shell uiautomator dump /sdcard/u.xml "
         "&& adb shell cat /sdcard/u.xml",
         '<node text="Medicine stock" /><node text="Color" />\n'
         "Shell cwd was reset to /runs/case/ep-1/workspace"),
        ("adb shell dumpsys window | grep mCurrentFocus",
         "mCurrentFocus=Window{1 u0 com.futsch1.medtimer/.MainActivity}"),
        ("adb shell pm list packages | grep medtimer", "package:com.futsch1.medtimer"),
        ("adb shell input text Lunch", "(Bash completed with no output)"),
        ("ls -la", "total 0"),
    ]
    lines = []
    for n, (cmd, out) in enumerate(calls):
        lines.append({"type": "assistant", "message": {"id": f"m{n}", "content": [
            {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": cmd}}]}})
        lines.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{n}", "content": out}]}})
    return "\n".join(json.dumps(x) for x in lines) + "\n"


def test_raw_arm_adb_commands_become_actions_and_observations(tmp_path):
    events = tr.ClaudeStreamTranslator().events(_raw_claude(), "raw", tmp_path)
    scored = _scored(events)
    assert scored == [
        {"type": "action", "kind": "tap", "status": "ok"},
        {"type": "observation", "source": "screen", "truncated": False,
         "text": '<node text="Medicine stock" /><node text="Color" />\n'},
        {"type": "observation", "source": "query", "truncated": False,
         "text": "mCurrentFocus=Window{1 u0 com.futsch1.medtimer/.MainActivity}"},
        # A shell command the meter cannot name is an `other` action, as
        # `interactions.adb_actions` counts it, and its output that action's reply.
        {"type": "action", "kind": "other", "status": "ok"},
        {"type": "observation", "source": "action_reply", "truncated": False,
         "text": "package:com.futsch1.medtimer"},
        {"type": "action", "kind": "type", "status": "ok"},
    ]
    harness = [e["text"] for e in events if e.get("origin") == "harness"]
    assert harness == ["Shell cwd was reset to /runs/case/ep-1/workspace",
                       "(Bash completed with no output)"]


@pytest.mark.parametrize("tooling, transcript", [
    ("mcp", _claude_with_harness_lines(_shapes_episode())),
    ("mcp", _codex(_shapes_episode())),
    ("raw", _raw_claude()),
])
def test_the_record_holds_what_the_scorer_reads_today(tmp_path, tooling, transcript):
    fmt = tr.CodexJsonTranslator if '"thread.started"' in transcript else tr.ClaudeStreamTranslator
    events = fmt().events(transcript, tooling, tmp_path)
    obs = [e for e in events if e["type"] == "observation" and e["source"] != "screenshot"]
    # Report grounding: every device result but echoes, refusals and harness lines.
    assert [journey._device_text(e["text"]) for e in obs] == [
        t for t in transcript_reads._device_texts(transcript, tooling, results_only=True) if t.strip()]
    # The screen witness: screen and query reads.
    assert [journey._device_text(e["text"]) for e in obs if e["source"] in ("screen", "query")] \
        == transcript_reads._observation_texts(transcript, tooling)
    # The screenshot-only exemption: whole-screen reads that carried the screen.
    assert [transcript_reads._harness_free(e["text"].lower(), tooling) for e in obs
            if e["source"] == "screen"] == [
                t for t in transcript_reads._observation_texts(
                    transcript, tooling, screen_only=True, fold=False)
                if transcript_reads._witness_capable(t, tooling)]
    # Final-read truncation: every screen read after the last action of any status.
    tail: list[bool] = []
    for e in events:
        if e["type"] == "action":
            tail = []
        elif e["type"] == "observation" and e["source"] == "screen":
            tail.append(e["truncated"])
    assert (bool(tail) and all(tail)) == transcript_reads._final_reads_truncated(transcript, tooling)


def test_the_report_follows_the_scorers_source_precedence():
    claude = _claude(_episode("seeded"))
    rep = tr.journey_report(claude, "", "mcp")
    assert (rep["source"], rep["verdict"]) == ("report_tool", "fail")
    assert rep["bugs"][0]["observed"] == "Color" and rep["bugs"][0]["id"] == "B1"
    result_line = '{"type":"result","result":"RESULT: verdict=pass"}\n'
    rep = tr.journey_report(result_line, "", "mcp")
    assert (rep["source"], rep["verdict"], rep["bugs"]) == ("result_line", "pass", [])
    rep = tr.journey_report("", "", "mcp")
    assert (rep["source"], rep["verdict"], rep["bugs"]) == ("none", None, [])
    rep = tr.journey_report("", "verdict: fail\nbugs:\n  - step: 0\n    observed: x\n", "mcp")
    assert rep["bugs"][0]["step"] is None
    assert rep["bugs"][0]["extensions"] == {"step_as_written": 0}


def test_an_agent_that_never_launched_writes_a_valid_empty_record(tmp_path):
    folder, problems = _write(tmp_path, "claude-code", "", "seeded", launched=False,
                              staging_failed="precondition missing: Medicine not on screen")
    assert problems == []
    usage = json.loads((folder / "usage.json").read_text())
    assert (usage["cost_source"], usage["cost_usd"]) == ("not_launched", 0)
    facts = json.loads((folder / "device_facts.json").read_text())
    assert facts["staging"]["status"] == "failed" and facts["oracle"] == {"result": "not_read"}
    assert (folder / "events.jsonl").read_text() == ""


def test_device_facts_map_the_bench_spec():
    spec = {"oracle": {"mode": "db"}, "oracle_result": "violated", "oracle_detail": "0 rows",
            "fired": ["b", "a"], "app_crash_count": 1, "ended_in_package": "x.y",
            "off_app": True, "adbd_at_end": {"uid": 2000, "rooted": False, "extra": 1},
            "app_crashes": [{"process": "x.y", "kind": "java", "message": "m" * 300,
                             "classification": "app"}, {"kind": "weird"}]}
    facts = device_facts_doc(spec, agent_launched=True)
    assert facts["oracle"] == {"result": "violated", "detail": "0 rows"}
    assert facts["fired"] == ["a", "b"]
    assert facts["adbd_at_end"] == {"uid": 2000, "rooted": False}
    assert len(facts["app_crashes"]) == 1 and len(facts["app_crashes"][0]["message"]) == 200
    spec["oracle"] = {"mode": "present"}
    assert device_facts_doc(spec, agent_launched=True)["oracle"] == {"result": "not_applicable"}


def test_the_record_of_a_live_layout_validates_with_its_files(tmp_path):
    folder, problems = _write(tmp_path, "claude-code",
                              _claude_with_harness_lines(_shapes_episode()))
    assert problems == [] and validate_record(folder) == []


# ── one definition of each rule (QUA-3826) ──────────────────────────────────────────

@pytest.mark.parametrize("name", ["_REFUSED_REPLY_RE", "_IMAGE_SOURCE_LINE_RE",
                                  "_HOOK_REFUSAL_RE", "_SHELL_HARNESS_LINE_RE",
                                  "_STATUS_ONLY_RE", "_HIERARCHY_ATTR_RE"])
def test_each_reply_rule_has_one_definition(name):
    """The scorer reads the record and keeps no copy; the transcript readers use the
    translator's own object."""
    assert not hasattr(journey, name)
    assert getattr(transcript_reads, name) is getattr(tr, name)


def test_a_screen_read_with_no_screen_in_it_is_a_query(tmp_path):
    """A dump that answered only its status line, or a chained read that answered the
    focus line, is device text (the witness still reads it) but not a read that could
    carry the screen: `query`, so it does not cost the screenshot-only exemption."""
    lines = []
    for n, (cmd, out) in enumerate([
            ("adb shell uiautomator dump /sdcard/u.xml", "UI hierarchy dumped to: /sdcard/u.xml"),
            ("adb shell uiautomator dump && adb shell dumpsys window | grep mCurrentFocus",
             "exit code 137\nmCurrentFocus=Window{1 u0 com.x/.Main}"),
            ("adb shell cat /sdcard/u.xml", '<node text="Weight" />')]):
        lines.append({"type": "assistant", "message": {"id": f"m{n}", "content": [
            {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": cmd}}]}})
        lines.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{n}", "content": out}]}})
    raw = "\n".join(json.dumps(x) for x in lines) + "\n"
    obs = [e for e in tr.ClaudeStreamTranslator().events(raw, "raw", tmp_path)
           if e["type"] == "observation"]
    assert [e["source"] for e in obs] == ["query", "query", "screen"]
    mcp = _claude([Call("mobile_observe_screen", {"device": "d"}, "ERROR: device offline")])
    obs = [e for e in tr.ClaudeStreamTranslator().events(mcp, "mcp", tmp_path)
           if e["type"] == "observation"]
    assert [e["source"] for e in obs] == ["query"]


@pytest.mark.parametrize("payload", [
    _TRUNCATED, _screen("a"), "not json",
    json.dumps({"elements": [], "truncated": True, "total_elements": 0}),
])
def test_read_truncated_matches_the_scorer(payload):
    assert tr.read_truncated(payload) == transcript_reads._read_truncated(payload)
