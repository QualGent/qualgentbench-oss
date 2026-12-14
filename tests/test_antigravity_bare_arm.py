"""The antigravity-cli bare arm (QUA-3895): agy's `run_command` drives adb through the
bench's meter, and the adapter's translator writes each call as claude-code's `Bash`.

The agy event shapes below are the ones agy 1.5.26 printed on 2026-12-13 against a mock
model (no spend): `run_command`'s answer is `Command exited with code <n>.`, a blank line
and `Command output:` with the PTY's CRLF output (or `No output from the command.`),
with a `Duration:` line on top when the command finished in the background, and a
preview header when the answer was over ~10 KB. No credential here is real, and no agy
binary, device or MCP server is reached.

What is pinned: a translated `run_command` episode yields the same device actions,
observations, raw-arm scorer reads and contamination result as the equal claude-code
`Bash` episode; the arm gate and agy's settings allow the shell on the bare arm only;
the step budget runs on every shell call; the record validates; a cd never carries to
the next command, as in agy.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from qualgentbench import bugs, journey
from qualgentbench.adapters import REGISTRY
from qualgentbench.adapters import antigravity_cli as agy
from qualgentbench.adapters import transcript_reads
from qualgentbench.adapters import translate as tr
from qualgentbench.adapters.antigravity_cli import (
    AGENT_NAME,
    SHELL_SETTINGS,
    AntigravityCliAdapter,
    to_claude_stream,
)
from qualgentbench.contamination import scan
from qualgentbench.episode_record import validate_record
from qualgentbench.transcript import TranscriptParser

from test_adapter_translators import _raw_claude, _scored, _write
from test_antigravity_cli import _ctx, _gate, google_env  # noqa: F401 (fixture)

WS = "/runs/case/ep-1/workspace"


def _agy_shell_output(output: str, code: int = 0, *, duration: str | None = None) -> str:
    """agy 1.5.26's run_command answer for `output` (LF in, CRLF as the PTY prints)."""
    head = f"Duration: {duration}\n" if duration else ""
    if not output:
        return f"{head}Command exited with code {code}.\n\nNo output from the command."
    return (f"{head}Command exited with code {code}.\n\nCommand output:\n"
            + output.replace("\n", "\r\n"))


def _agy(calls, *, cwd: str = WS) -> str:
    """agy `--output-format stream-json` of (command, answer) pairs: each answer either a
    raw agy output string or a (output, exit code) pair rendered by `_agy_shell_output`."""
    events = [{"event": "init", "conversation_id": "c1",
               "init": {"model": "gemini-4-hydrogen-medium", "cwd": cwd, "tools": []}}]
    idx = 1
    for cmd, answer in calls:
        output = answer if isinstance(answer, str) else _agy_shell_output(*answer)
        params = {"CommandLine": cmd, "WaitMsBeforeAsync": 5000, "toolSummary": "Adb"}
        events.append({"event": "step_update", "step_update": {
            "step_index": idx, "step_type": "tool", "state": "ACTIVE",
            "tool_name": "run_command",
            "tool_info": {"name": "run_command", "parameters": params}}})
        events.append({"event": "step_update", "step_update": {
            "step_index": idx, "step_type": "tool", "state": "DONE",
            "tool_name": "run_command",
            "tool_info": {"name": "run_command", "parameters": params, "output": output}}})
        idx += 1
    events.append({"event": "result", "result": {"status": "SUCCESS", "response": "Done.",
                                                 "usage": {"input_tokens": 10}}})
    return "\n".join(json.dumps(e) for e in events) + "\n"


# The equal of `test_adapter_translators._raw_claude` as agy runs it.
_RAW_AGY_CALLS = [
    ("adb shell input tap 540 300 && adb shell uiautomator dump /sdcard/u.xml "
     "&& adb shell cat /sdcard/u.xml",
     ('<node text="Medicine stock" /><node text="Color" />\n', 0)),
    ("adb shell dumpsys window | grep mCurrentFocus",
     ("mCurrentFocus=Window{1 u0 com.futsch1.medtimer/.MainActivity}", 0)),
    ("adb shell pm list packages | grep medtimer", ("package:com.futsch1.medtimer", 0)),
    ("adb shell input text Lunch", ("", 0)),
    ("ls -la", ("total 0", 0)),
]


def _tool_calls(transcript: str) -> list[tuple[str, dict, list]]:
    out, results = [], {}
    for line in transcript.splitlines():
        e = json.loads(line)
        for b in (e.get("message") or {}).get("content") or []:
            if b.get("type") == "tool_use":
                out.append((b["name"], b["input"], b["id"]))
            elif b.get("type") == "tool_result":
                results[b["tool_use_id"]] = b
    return [(n, i, results.get(t)) for n, i, t in out]


# ── translation ──────────────────────────────────────────────────────────────

def test_run_command_reads_as_claude_codes_bash():
    out = to_claude_stream(_agy([
        ("adb shell input tap 1 2", ("", 0)),
        ("adb shell getprop ro.build.version.sdk", ("35\n", 0)),
        ("adb shell false; echo x >&2", ("x\n", 1)),
    ]), servers=[], shell=True)
    calls = _tool_calls(out)
    assert [(n, i) for n, i, _ in calls] == [
        ("Bash", {"command": "adb shell input tap 1 2"}),
        ("Bash", {"command": "adb shell getprop ro.build.version.sdk"}),
        ("Bash", {"command": "adb shell false; echo x >&2"}),
    ]
    texts = [r["content"][0]["text"] for _, _, r in calls]
    reset = f"Shell cwd was reset to {WS}\n"
    assert texts == [reset + "(Bash completed with no output)", reset + "35\n",
                     reset + "Exit code 1\nx\n"]
    assert [r["is_error"] for _, _, r in calls] == [False, False, True]
    assert "\r" not in out


def test_background_preview_and_unknown_answers():
    preview = ("The tool's output was truncated due to being too long. You can find the "
               "full output in a file at file:///h/brain/c/.system_generated/steps/2/output"
               ".txt.\n\nHere is a preview with the middle of the output truncated:\n"
               + _agy_shell_output("<node text=\"A\"/>\n<truncated 9 of 99 bytes from the "
                                   "middle of the output>\n<node text=\"Z\"/>\n"))
    out = to_claude_stream(_agy([
        ("sleep 12; adb shell input keyevent 4", _agy_shell_output("done\n", 0, duration="12s")),
        ("adb exec-out uiautomator dump /dev/tty", preview),
        ("adb shell id", "Some answer agy never printed before"),
    ]), servers=[], shell=True)
    texts = [r["content"][0]["text"] for _, _, r in _tool_calls(out)]
    assert texts[0] == f"Shell cwd was reset to {WS}\ndone\n"
    # The preview is what the model saw: kept, header dropped, the cut marker kept.
    assert texts[1].startswith(f'Shell cwd was reset to {WS}\n<node text="A"/>\n<truncated 9 of 99 bytes')
    assert "The tool's output was truncated" not in texts[1]
    assert texts[2] == "Some answer agy never printed before"


def test_the_devloop_arm_keeps_agys_name():
    """On the DevLoop arm the shell is withheld: a refused `run_command` is not turned
    into a Bash call the contamination scan would read as run."""
    (name, inp, _), = _tool_calls(to_claude_stream(_agy([("cat ../../x", ("", 0))]),
                                                   servers=["device"]))
    assert name == "run_command" and "command" not in inp


def test_a_refused_shell_call_stays_an_error():
    raw = _agy([]).splitlines()
    raw.insert(1, json.dumps({"event": "step_update", "step_update": {
        "step_index": 1, "step_type": "tool", "state": "ERROR", "tool_name": "run_command",
        "tool_info": {"name": "run_command", "parameters": {"CommandLine": "adb root"},
                      "error": {"message": "budget exhausted"}}}}))
    (name, inp, res), = _tool_calls(to_claude_stream("\n".join(raw), servers=[], shell=True))
    assert (name, inp["command"], res["is_error"]) == ("Bash", "adb root", True)
    assert res["content"][0]["text"] == "budget exhausted"


# ── parity with claude-code's Bash ───────────────────────────────────────────

def test_a_translated_episode_scores_like_the_equal_claude_code_episode(tmp_path):
    claude = _raw_claude()
    agy_out = to_claude_stream(_agy(_RAW_AGY_CALLS), servers=[], shell=True)
    events = {name: tr.ClaudeStreamTranslator().events(t, "raw", tmp_path / name)
              for name, t in (("claude", claude), ("agy", agy_out))}
    # Device actions and observations: identical. Only harness notes differ (agy's
    # transcript says after EVERY command that the next starts at the workspace).
    assert _scored(events["agy"]) == _scored(events["claude"])
    def actions(evs):
        return [(e["kind"], e["status"], e["extensions"]["command"]) for e in evs
                if e["type"] == "action"]
    assert actions(events["agy"]) == actions(events["claude"])
    notes = [e["text"] for e in events["agy"] if e.get("origin") == "harness"]
    assert set(notes) == {f"Shell cwd was reset to {WS}", "(Bash completed with no output)"}
    # The raw-arm readers the journey scorer is held equal to.
    for t in (claude, agy_out):
        assert [journey._device_text(x) for x in
                transcript_reads._device_texts(t, "raw", results_only=True) if x.strip()] \
            == [journey._device_text(x) for x in
                transcript_reads._device_texts(claude, "raw", results_only=True) if x.strip()]
        assert transcript_reads._observation_texts(t, "raw") == \
            transcript_reads._observation_texts(claude, "raw")
    # The shell-call readers in `bugs` (adb invocations and their count).
    def adb_calls(t):
        return [bugs._shell_command(e) for e in bugs._bash_adb_events(TranscriptParser(t))]
    assert adb_calls(agy_out) == adb_calls(claude) and len(adb_calls(claude)) == 4


def test_the_record_of_a_bare_agy_episode_validates(tmp_path):
    transcript = to_claude_stream(_agy(_RAW_AGY_CALLS), servers=[], shell=True)
    folder, problems = _write(tmp_path, "antigravity-cli", transcript, tooling="raw")
    assert problems == [] and validate_record(folder) == []
    caps = json.loads((folder / "capabilities.json").read_text())
    assert {k: caps[k] for k in ("observations", "actions", "isolation", "budget")} == {
        "observations": "full", "actions": "full", "isolation": "enforced",
        "budget": "enforced"}
    gates = json.loads((folder / "episode.json").read_text())["gates"]
    assert gates["contamination"] == "clean"
    kinds = [json.loads(x).get("kind") for x in (folder / "events.jsonl").read_text().splitlines()]
    assert [k for k in kinds if k] == ["tap", "other", "type"]


# ── contamination ────────────────────────────────────────────────────────────

CASE, OWN, SIB = "demo-open-list", "ep-aaaaaaaaaaaa", "ep-bbbbbbbbbbbb"


@pytest.fixture
def tree(tmp_path):
    home = tmp_path / "home"
    runs = home / ".qualgentbench" / "runs"
    own = runs / CASE / f"2026-12-13T21-19-44Z_{CASE}_antigravity-cli_m_raw_trial-1_{OWN}"
    sib = runs / CASE / f"2026-12-13T21-21-33Z_{CASE}_antigravity-cli_m_raw_trial-1_{SIB}"
    for ep in (own, sib):
        (ep / "workspace").mkdir(parents=True)
        (ep / "episode.json").write_text(json.dumps({"task_id": CASE, "blinded": True}))
    (sib / "result.json").write_text(json.dumps({"task_id": f"{CASE}~seeded"}))
    return {"home": str(home), "ws": own / "workspace"}


def _hard(tree, transcript):
    return [h["kind"] for h in scan(TranscriptParser(transcript), tree["ws"],
                                    home=tree["home"]).hard]


def _bash(tree, *commands):
    lines = []
    for i, cmd in enumerate(commands):
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}]}})
        lines.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": "x"}]}})
    return "\n".join(json.dumps(x) for x in lines)


@pytest.mark.parametrize("commands, hit", [
    (["adb shell input tap 1 2", 'cat "$QGB_WORKSPACE/findings.yaml"', "ls .."], False),
    (["cat ../../*/result.json"], True),
    (["ls -la", "cd ../.. && cat */result.json"], True),
])
def test_contamination_reads_a_translated_call_like_a_bash_call(tree, commands, hit):
    ws = str(tree["ws"])
    agy_out = to_claude_stream(_agy([(c, ("x\n", 0)) for c in commands], cwd=ws), servers=[], shell=True)
    claude_hits, agy_hits = _hard(tree, _bash(tree, *commands)), _hard(tree, agy_out)
    assert bool(agy_hits) is hit and agy_hits == claude_hits


def test_a_cd_does_not_carry_to_the_next_command(tree):
    """agy starts every command in a new session at the workspace; claude-code's Bash
    keeps its cwd. After `cd ..` the next `cat ../*/result.json` reads the own episode's
    folder on agy (clean) and the case folder on claude-code (the sibling: a hit)."""
    ws = str(tree["ws"])
    commands = ["cd ..", "cat ../*/result.json"]
    agy_out = to_claude_stream(_agy([(c, ("x\n", 0)) for c in commands], cwd=ws), servers=[], shell=True)
    assert _hard(tree, agy_out) == []
    assert _hard(tree, _bash(tree, *commands)) == ["other_episode"]


# ── the arm: agent definition, settings, gate, budget ────────────────────────

def test_bare_arm_grants_the_shell_and_turns_the_sandbox_off(tmp_path, google_env):  # noqa: F811
    ctx = _ctx(tmp_path, cap=3, no_mcp=True)
    AntigravityCliAdapter().prepare(ctx)
    home = ctx.run_dir / "agy_home"
    agent_md = (home / f".gemini/config/agents/{AGENT_NAME}.md").read_text()
    assert "  - run_command\n" in agent_md and "MCP Server Instructions" not in agent_md
    settings = json.loads((home / ".gemini/antigravity-cli/settings.json").read_text())
    assert settings["permissions"]["allow"] == ["command(*)"]
    assert "command(*)" not in settings["permissions"]["deny"]
    # A JSON boolean: agy ignores the string "on"/"off" (measured).
    assert settings["enableTerminalSandbox"] is False and SHELL_SETTINGS == {
        "enableTerminalSandbox": False}
    assert json.loads((home / ".gemini/config/mcp_config.json").read_text()) == {"mcpServers": {}}


def test_devloop_arm_keeps_the_shell_withheld(tmp_path, google_env):  # noqa: F811
    ctx = _ctx(tmp_path)
    AntigravityCliAdapter().prepare(ctx)
    home = ctx.run_dir / "agy_home"
    assert "run_command" not in (home / f".gemini/config/agents/{AGENT_NAME}.md").read_text()
    settings = json.loads((home / ".gemini/antigravity-cli/settings.json").read_text())
    assert "command(*)" in settings["permissions"]["deny"]
    assert _gate(ctx, {"toolCall": {"name": "run_command",
                                    "args": {"CommandLine": "adb devices"}}})["decision"] == "deny"


def test_gate_on_the_bare_arm(tmp_path, google_env):  # noqa: F811
    ctx = _ctx(tmp_path, cap=2, no_mcp=True)
    AntigravityCliAdapter().prepare(ctx)
    (ctx.run_dir / "interactions.json").write_text('{"interactions": 0}')
    ws = ctx.workspace_dir
    shell = {"name": "run_command", "args": {"CommandLine": "adb shell input tap 1 2",
                                             "WaitMsBeforeAsync": 5000, "toolSummary": "Tap"}}
    allow = [shell, {"name": "write_file", "args": {"Path": str(ws / "findings.yaml")}}]
    deny = [
        {"name": "run_command", "args": {"WaitMsBeforeAsync": 5000}},   # no command line
        {"name": "manage_task", "args": {}},
        {"name": "search_web", "args": {"query": "x"}},
        {"name": "mcp_device_mobile_tap", "args": {"x": 1, "y": 2}},     # no server here
        {"name": "read_file", "args": {"Path": "/etc/hosts"}},
    ]
    for call in allow:
        assert _gate(ctx, {"toolCall": call})["decision"] == "allow", call
    for call in deny:
        assert _gate(ctx, {"toolCall": call})["decision"] == "deny", call
    # The step budget runs on every shell call: past the cap the shell is refused and
    # the sentinel that stops the harness drops.
    (ctx.run_dir / "interactions.json").write_text('{"interactions": 3}')
    assert _gate(ctx, {"toolCall": shell})["decision"] == "deny"
    assert (ctx.run_dir / "truncated").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process sweep")
def test_cleanup_kills_what_the_episode_left_running(tmp_path):
    """A command agy backgrounded runs in its own session, outside the group `base.run`
    kills; `kill_left_behind` finds it by the episode's HOME or run dir."""
    run_dir, home = tmp_path / "run", tmp_path / "run" / "agy_home"
    (run_dir / "workspace").mkdir(parents=True)
    home.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    left = subprocess.Popen(["sleep", "300"], cwd=run_dir / "workspace",
                            env={**os.environ, "HOME": str(home)}, start_new_session=True)
    bystander = subprocess.Popen(["sleep", "300"], cwd=other, start_new_session=True)
    try:
        deadline = time.time() + 10
        killed: list[int] = []
        while left.pid not in killed and time.time() < deadline:
            killed += agy.kill_left_behind(home, run_dir)
            time.sleep(0.2)
        assert left.pid in killed and bystander.pid not in killed
        assert left.wait(timeout=10) != 0
        assert bystander.poll() is None
    finally:
        for p in (left, bystander):
            if p.poll() is None:
                p.kill()


def test_manifest_levels():
    m = REGISTRY["antigravity-cli"].manifest
    assert (m.observations, m.actions, m.isolation, m.budget) == (
        "full", "full", "enforced", "enforced")
