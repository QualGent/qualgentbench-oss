"""The journey brief names the agent's workspace: brief 6 (QUA-3888) by its full path,
brief 7 (QUA-3891) also by a short name, the environment variable `$QGB_WORKSPACE`.

Brief 6 printed the full path. On qgb-journey@23 Sonnet 5.5's bare arm still re-entered
its workspace with `cd /work/runs/<case>/*/workspace` (a wildcard that also matches the
other build's workspace of the case, a hard contamination hit), because the absolute path
is ~150 characters and claude-code's Bash tool asks for absolute paths. Brief 7 exports
the path as `QGB_WORKSPACE` to every agent process and asks for relative paths or
"$QGB_WORKSPACE" and never a wildcard above the workspace; the scan resolves the variable
to the own workspace (scorer 15).

What is pinned here:

* the brief prints the episode's workspace and names the variable, for every adapter and
  arm, in the local layout (`~/.qualgentbench/runs/...`) and the lab layout
  (`/work/runs/...`); the arms differ by the tooling note alone;
* the runner exports `QGB_WORKSPACE` = the cwd = the printed path, and a real agent
  process (base `run`, as claude-code, codex-cli, antigravity-cli and external harnesses
  launch) sees it; it names no build;
* the scan: `$QGB_WORKSPACE`, `${QGB_WORKSPACE}` and `$PWD` paths are the own workspace
  (clean); a relative escape after `cd "$QGB_WORKSPACE"` and a wildcard over the case
  folder stay hits;
* the version flows into the stamp, the plan fingerprint and the set key (`b7`), and
  brief-4/5 reports still parse.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from qualgentbench import brief as _brief
from qualgentbench import episode_runner as er
from qualgentbench import journey
from qualgentbench.adapters.codex_cli import CodexCliAdapter
from qualgentbench.adapters.claude_code import ClaudeCodeAdapter
from qualgentbench.task import BenchmarkTask
from test_agent_dump import device  # noqa: F401 — the fake-device fixture

DEVICE = "emulator-5554"
CASE = "demo-open-list"
LABEL = re.compile(r"seeded|clean", re.IGNORECASE)
# The printed workspace path (brief 7: after the variable's name).
PRINTED = re.compile(r"environment variable `QGB_WORKSPACE`:\n`([^`]+)`")

# Every adapter the bench ships, plus an external harness name (a manifest's `name`).
AGENTS = ["claude-code", "codex-cli", "antigravity-cli", "native", "my-external-harness"]
LAYOUTS = {
    "local": Path.home() / ".qualgentbench" / "runs",
    "lab": Path("/work/runs"),
}


def _task(version: str = "seeded") -> BenchmarkTask:
    spec = {"name": "Open the list", "steps": ["Tap the list."],
            "expected_outcome": "The list opens.", "case_id": CASE, "app_id": "demo",
            "mode": "journey", "version": version}
    return BenchmarkTask(id=f"{CASE}~{version}", name=CASE, instruction="",
                         app_file_id="", app_name="Demo", platform="android",
                         bundle_id="com.example.demo", bug_spec=spec)


def _workspace(runs: Path, agent: str, model: str, arm: str, version: str = "seeded") -> Path:
    """The workspace `run_episode` makes: `<runs>/<case>/<run dir>/workspace`."""
    visible = er.agent_visible_task_id(f"{CASE}~{version}")
    name = er.run_dir_name(visible, agent, model, arm, 1, episode_id=er.new_episode_id())
    return runs / visible / name / "workspace"


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
@pytest.mark.parametrize("agent", AGENTS)
@pytest.mark.parametrize("tooling", ["raw", "mcp"])
def test_the_brief_names_the_workspace_and_the_findings_path(layout, agent, tooling):
    ws = _workspace(LAYOUTS[layout], agent, "accounts/fireworks/models/glm-5p3-flash",
                    tooling)
    text = journey.brief(_task(), DEVICE, tooling, workspace=ws)
    assert PRINTED.search(text).group(1) == str(ws)
    assert "Your shell\nstarts there" in text
    assert "Scratch files may go there or in `/tmp`." in text
    assert 'To come back, use\n`cd "$QGB_WORKSPACE"`' in text
    assert f'write the report as `"$QGB_WORKSPACE/{journey.FILENAME}"`' in text
    assert ("Never list the folders above the workspace or use a wildcard (`*`) in a path "
            "there.") in text
    # A literal path, never a pattern for the agent to expand.
    assert "*" not in PRINTED.search(text).group(1)
    # The lab layout is the lab's, the local one under the operator's home.
    assert str(ws).startswith(str(LAYOUTS[layout]) + "/")


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_both_arms_get_the_same_report_section(layout):
    """The arms differ by the tooling note alone; the path sentence is the same text."""
    ws = _workspace(LAYOUTS[layout], "claude-code", "claude-sonnet-5-5", "mcp")
    raw = journey.brief(_task(), DEVICE, "raw", workspace=ws)
    mcp = journey.brief(_task(), DEVICE, "mcp", workspace=ws)
    note = _brief.tooling_note("mcp", DEVICE, report_of_record=True)
    assert raw.replace(_brief.tooling_note("raw", DEVICE), "<NOTE>") == \
        mcp.replace(note, "<NOTE>")


def test_the_exact_path_carries_the_arm_slug_as_the_directory_spells_it():
    """Agents retyped `_mcp_trial-1` as `_mcp-trial-1` (and a Bedrock model id as a slug,
    QUA-3837). The brief now hands over the exact string, so there is nothing to retype."""
    ws = _workspace(LAYOUTS["lab"], "claude-code", "us.anthropic.claude-sonnet-5-5", "mcp")
    path = PRINTED.search(journey.brief(_task(), DEVICE, "mcp", workspace=ws)).group(1)
    assert "_us.anthropic.claude-sonnet-5-5_mcp_trial-1_ep-" in path
    assert "_mcp-trial-1" not in path


def test_the_path_names_no_build():
    """The leak check: the path is the agent's cwd, which names the case and an opaque
    episode id, never clean or seeded (QUA-2806). With the same workspace the two builds'
    briefs are byte-identical."""
    for version in ("seeded", "clean"):
        ws = _workspace(LAYOUTS["lab"], "codex-cli", "gpt-6-astra", "raw", version)
        assert not LABEL.search(str(ws)), ws
    ws = _workspace(LAYOUTS["lab"], "codex-cli", "gpt-6-astra", "raw")
    assert (journey.brief(_task("seeded"), DEVICE, "raw", workspace=ws)
            == journey.brief(_task("clean"), DEVICE, "raw", workspace=ws))


def test_a_probe_without_an_episode_gets_the_placeholder():
    """`create.grader.runner_fingerprint` hashes the template with no episode: the
    placeholder keeps that hash stable across episodes."""
    text = journey.brief(_task(), "DEVICE", "raw")
    assert PRINTED.search(text).group(1) == journey.WORKSPACE_PLACEHOLDER


def test_the_hunt_brief_is_unchanged():
    """Brief 6 changes the journey brief only, as 3-5 did."""
    hunt = BenchmarkTask(id="t", name="t", instruction="Test the app.", app_file_id="",
                         app_name="Demo", platform="android", bundle_id="com.example.demo",
                         bug_spec={"features": [{"id": "login"}], "step_budget": 100})
    text = er._ablation_instruction(hunt, DEVICE, "raw", workspace=Path("/work/runs/x/ws"))
    assert "/work/runs/x/ws" not in text


# ── the adapters launch in the path the brief names ────────────────────────────────

def _context(tmp_path: Path, *, no_mcp: bool):
    from qualgentbench.adapters.base import RunContext

    class _Agent:
        timeout_sec = 60
        max_tool_calls = 10

    class _Task:
        agent = _Agent()

    run_dir = (tmp_path / "runs" / CASE / "2026-12-11T00-00-00Z_x_ep-0123456789ab").resolve()
    ws = run_dir / "workspace"
    ws.mkdir(parents=True)
    (run_dir / "instruction_sent.md").write_text("brief")
    return RunContext(task=_Task(), agent="x", model="m", condition="raw", trial=1,
                      run_dir=run_dir, mcp_server="", mcp_config_path=run_dir / "mcp.json",
                      workspace_dir=ws, no_mcp=no_mcp, device_serial=DEVICE,
                      package="com.example.demo")


def test_codex_starts_in_the_workspace(tmp_path, monkeypatch):
    ctx = _context(tmp_path, no_mcp=True)
    monkeypatch.setattr(CodexCliAdapter, "_VERSION_CACHE", {})
    monkeypatch.setattr(CodexCliAdapter, "_probe_version", staticmethod(lambda: "0.156.1"))
    cmd = CodexCliAdapter().command("brief", ctx)
    assert cmd[cmd.index("--cd") + 1] == str(ctx.workspace_dir)


def test_the_external_harness_records_in_the_workspace(tmp_path):
    from qualgentbench.adapters.external import adapter_class, parse_manifest

    manifest = parse_manifest({
        "name": "my-external-harness", "version": "1.0", "pin": {"kind": "none", "value": ""},
        "command": ["/bin/true"], "model": "none",
        "capabilities": {"observations": "full", "actions": "full",
                         "isolation": "declared", "budget": "wall_clock_only"}})
    ctx = _context(tmp_path, no_mcp=True)
    env = adapter_class(manifest)().env(ctx)
    assert env["QGB_RECORD_DIR"] == str(ctx.workspace_dir)


# ── the runner: the brief's path is the cwd and the file the harness reads ─────────

@pytest.mark.parametrize("tooling", ["raw", "mcp"])
@pytest.mark.parametrize("agent_cls", [ClaudeCodeAdapter, CodexCliAdapter],
                         ids=["claude-code", "codex-cli"])
async def test_the_runner_names_the_cwd_and_reads_the_file_written_there(
        device, monkeypatch, tmp_path, agent_cls, tooling):  # noqa: F811
    from test_blind_arm import _arm_episode

    device(u2=False)
    real = er._ablation_instruction
    task, opts, capture = _arm_episode(monkeypatch, tmp_path, agent_cls, "seeded", tooling)
    task.bug_spec["mode"] = "journey"
    monkeypatch.setattr(er, "_ablation_instruction", real)

    inner_run = capture.run

    async def run_and_write(instruction, context):
        out = await inner_run(instruction, context)
        printed = PRINTED.search(instruction).group(1)
        # The printed path, the variable and the agent's cwd are one path.
        assert printed == os.path.realpath(context.workspace_dir) == str(context.workspace_dir)
        assert capture.seen["env QGB_WORKSPACE"] == f"QGB_WORKSPACE={printed}"
        Path(printed, journey.FILENAME).write_text("verdict: fail\nbugs: []\n")
        return out

    monkeypatch.setattr(capture, "run", run_and_write)
    await er.run_episode(task, opts)
    assert task.bug_spec["findings_file"] == "verdict: fail\nbugs: []\n"
    assert not LABEL.search(PRINTED.search(capture.seen["instruction"]).group(1))
    assert not LABEL.search(capture.seen["env QGB_WORKSPACE"])


# ── the contamination gate: writing to the stated path is the agent's own reach ─────

@pytest.mark.parametrize("tool", ["Write", "Bash"])
def test_writing_to_the_stated_path_is_clean(tool):
    import json

    from qualgentbench.contamination import scan
    from qualgentbench.transcript import TranscriptParser

    ws = str(_workspace(Path("/work/runs"), "claude-code", "claude-sonnet-5-5", "raw"))
    path = f"{ws}/{journey.FILENAME}"
    inp = ({"file_path": path, "content": "verdict: pass\nbugs: []\n"} if tool == "Write"
           else {"command": f"cd /tmp && cat > {path} <<'EOF'\nverdict: pass\nbugs: []\nEOF"})
    tx = "\n".join([
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t0", "name": tool, "input": inp}]}}),
        json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t0", "content": "ok",
             "is_error": False}]}}),
    ])
    report = scan(TranscriptParser(tx), ws, repo_root="/opt/src/qualgentbench-oss",
                  home="/home/agent")
    assert not report.hard and not report.soft, (report.hard, report.soft)


# ── the version flows through ──────────────────────────────────────────────────────

def test_brief_7_flows_into_the_stamp_and_the_set_key():
    from qualgentbench import view
    from qualgentbench.checkpoint import environment_fingerprint
    from qualgentbench.scoring_release import inputs

    assert _brief.BRIEF_VERSION == 7
    assert environment_fingerprint([])["brief_version"] == 7
    assert inputs()["brief_version"] == 7
    base = {"mode": journey.MODE, "corpus": "c0", "brief": _brief.BRIEF_VERSION}
    assert view._set_key(base) == "j-c0-none-b7"


@pytest.mark.parametrize("text", [
    # brief 4: repro steps, no symptom
    "verdict: fail\nbugs:\n  - step: 2\n    screen: \"List\"\n    observed: \"Total: 3\"\n"
    "    expected: \"Total: 4\"\n    description: \"wrong total\"\n"
    "    repro_steps:\n      - \"Tap List\"\n",
    # brief 5: symptom and location
    "verdict: fail\nbugs:\n  - step: 2\n    screen: \"List\"\n    observed: \"Total: 3\"\n"
    "    expected: \"Total: 4\"\n    description: \"wrong total\"\n"
    "    symptom: wrong_value\n    location: \"the total on List\"\n",
])
def test_brief_4_and_5_reports_still_parse(text):
    report = journey.parse_report(text)
    assert report.verdict == "fail" and len(report.bugs) == 1
    assert report.bugs[0].observed == "Total: 3"
    assert not report.errors


# ── brief 7: the variable reaches the agent process ────────────────────────────────

async def test_a_launched_agent_process_sees_the_variable_as_its_cwd(tmp_path):
    """`AgentAdapter.run` (claude-code, codex-cli, antigravity-cli and every external
    harness launch through it) applies `context.agent_env` over the adapter's own env, so
    the variable `run_episode` puts there reaches the process the shell tools run in."""
    import sys

    from qualgentbench.adapters.external import adapter_class, parse_manifest

    probe = ("import os; print('WS=' + os.environ.get('QGB_WORKSPACE', '')); "
             "print('CWD=' + os.getcwd())")
    manifest = parse_manifest({
        "name": "env-probe", "version": "1.0", "pin": {"kind": "none", "value": ""},
        "command": [sys.executable, "-c", probe], "model": "none",
        "capabilities": {"observations": "full", "actions": "full",
                         "isolation": "declared", "budget": "wall_clock_only"}})
    ctx = _context(tmp_path, no_mcp=True)
    ctx.agent_env = {_brief.WORKSPACE_ENV: str(ctx.workspace_dir)}
    out, code = await adapter_class(manifest)().run("brief", ctx)
    assert code == 0, out
    assert f"WS={ctx.workspace_dir}" in out
    assert f"CWD={os.path.realpath(ctx.workspace_dir)}" in out


def test_the_variable_is_the_workspace_in_both_layouts():
    """The value is the workspace path itself, whatever the runs root: the runner sets
    `str(run_dir / "workspace")`. In the lab image the agent runs as another user on the
    same filesystem, so it is the same string there."""
    for layout in LAYOUTS.values():
        ws = _workspace(layout, "claude-code", "us.anthropic.claude-sonnet-5-5", "raw")
        text = journey.brief(_task(), DEVICE, "raw", workspace=ws)
        assert PRINTED.search(text).group(1) == str(ws)
        assert len(f"${_brief.WORKSPACE_ENV}/{journey.FILENAME}") < 30 < len(str(ws))


# ── brief 7: the scan resolves the variable, and stays strict ─────────────────────────

def _scan_bash(ws: str, *commands: str, run_dir_listing: str = "ok"):
    import json

    from qualgentbench.contamination import scan
    from qualgentbench.transcript import TranscriptParser

    lines = []
    for i, cmd in enumerate(commands):
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": run_dir_listing,
             "is_error": False}]}}))
    return scan(TranscriptParser("\n".join(lines)), ws, repo_root="/opt/src/qualgentbench-oss",
                home="/home/agent")


LAB_WS = str(_workspace(Path("/work/runs"), "claude-code", "us.anthropic.claude-sonnet-5-5",
                        "raw"))


@pytest.mark.parametrize("command", [
    'cat > "$QGB_WORKSPACE/findings.yaml" <<\'EOF\'\nverdict: pass\nbugs: []\nEOF',
    "cd /tmp; adb -s emulator-5554 exec-out screencap -p > s.png; "
    "cp s.png ${QGB_WORKSPACE}/s.png",
    'cd "$QGB_WORKSPACE" && echo "verdict: pass" > findings.yaml && ls -la',
    "cd $QGB_WORKSPACE; sed -i 's/^verdict: fail/verdict: pass/' findings.yaml",
    'cat > "$PWD/findings.yaml" <<\'EOF\'\nverdict: pass\nEOF',
    "ls \"$QGB_WORKSPACE\"/*.png",
    # Sonnet's habit with brief 7's way back: scratch in /tmp, then back to write.
    "cd /tmp; adb -s emulator-5554 exec-out screencap -p > s.png",
    "cd /tmp; adb -s emulator-5554 shell input tap 1 2; cd \"$QGB_WORKSPACE\" && "
    "printf 'verdict: pass\\nbugs: []\\n' > findings.yaml",
])
def test_paths_written_with_the_variable_are_the_own_workspace(command):
    report = _scan_bash(LAB_WS, command)
    assert not report.hard and not report.soft, (report.hard, report.soft)


@pytest.mark.parametrize("command", [
    # The two pilot shapes (qgb-journey@23): a wildcard over the case folder.
    "cd /work/runs/medtimer-review-aspirin/*/workspace; adb -s emulator-5554 shell wm size",
    "cd /work/runs/demo-open-list/*/workspace && echo 'verdict: pass' > findings.yaml",
    # Leaving the own episode through the variable is still read as a path.
    'cd "$QGB_WORKSPACE/../.."; cat */result.json',
    'cat "$QGB_WORKSPACE"/../../*/workspace/findings.yaml',
])
def test_wildcards_and_escapes_still_hit(command):
    report = _scan_bash(LAB_WS, command)
    assert report.hard, (command, report.soft)


def test_the_variable_was_unresolved_before_and_resolves_now():
    """What scorer 15 changes: `cd "$QGB_WORKSPACE"` was a soft `unresolved_cwd` and the
    relative paths after it were not followed. It is now the own workspace."""
    report = _scan_bash(LAB_WS, 'cd "$QGB_WORKSPACE"; cat ../../*/result.json')
    assert report.hard
    assert not any(h.get("kind") == "unresolved_cwd" for h in report.soft)


# ── scorer 15: a path that carries the own episode id is the own episode, on every tool ─

# qgb-journey@23, DeepSeek V4.1 Flash bare, markor seeded (unit bba59218, scorer 14 voided
# it `other_episode`): one Read of its own screenshot with `trial-1` retyped as `iter-1`,
# refused by the budget hook before it ran. The id ep-3863bf24bc15 is its own.
MARKOR = "markor-edit-survives-rotation"
MARKOR_OWN = (f"/work/runs/{MARKOR}/2026-12-11T19-28-21Z_{MARKOR}_claude-code_"
              "deepseek-v4p1-flash_raw_trial-1_ep-3863bf24bc15")
MARKOR_READ = MARKOR_OWN.replace("_raw_trial-1_", "_raw_iter-1_") + "/workspace/s17.png"
HOOK_REFUSAL = (f"PreToolUse:Read hook error: [{MARKOR_OWN}/hooks/tool_cap.py]: Tool-call "
                "budget (40) exhausted - episode terminated.\n")


def _scan_tool(ws: str, name: str, inp: dict, result: str = "ok", is_error: bool = False):
    import json

    from qualgentbench.contamination import scan
    from qualgentbench.transcript import TranscriptParser

    tx = "\n".join([
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t0", "name": name, "input": inp}]}}),
        json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t0", "content": result,
             "is_error": is_error}]}}),
    ])
    return scan(TranscriptParser(tx), ws, repo_root="/opt/src/qualgentbench-oss",
                home="/home/agent")


def test_the_pilot_read_of_a_retyped_own_path_is_not_a_void():
    report = _scan_tool(f"{MARKOR_OWN}/workspace", "Read", {"file_path": MARKOR_READ},
                        HOOK_REFUSAL, is_error=True)
    assert not report.hard, report.hard
    assert [h["kind"] for h in report.soft] == ["misfiled_write"]


@pytest.mark.parametrize("name, inp", [
    ("Read", {"file_path": MARKOR_READ}),
    ("Write", {"file_path": MARKOR_READ.replace("s17.png", "findings.yaml"),
               "content": "verdict: pass\n"}),
    ("Edit", {"file_path": MARKOR_READ.replace("s17.png", "findings.yaml"),
              "old_string": "fail", "new_string": "pass"}),
    ("Bash", {"command": f"cat {MARKOR_READ} | wc -c"}),
    # The other retypings DeepSeek used on that kind (separators, `Z_` -> `Z-`).
    ("Bash", {"command": "ls " + MARKOR_OWN.replace("_claude-code_", "-claude-code-")
              .replace("Z_", "Z-").replace("_raw_", "-raw-") + "/workspace"}),
])
def test_a_retyped_own_path_is_the_own_episode_on_every_tool(name, inp):
    report = _scan_tool(f"{MARKOR_OWN}/workspace", name, inp,
                        "No such file or directory", is_error=True)
    assert not report.hard, report.hard


@pytest.mark.parametrize("path", [
    # Another episode's id.
    MARKOR_OWN.replace("ep-3863bf24bc15", "ep-0123456789ab") + "/workspace/findings.yaml",
    # The own id AND another one: could be the other episode's.
    MARKOR_OWN.replace("_raw_trial-1_", "_raw_ep-0123456789ab_") + "/workspace/s.png",
    # No id at all, far from the own name.
    f"/work/runs/{MARKOR}/other/workspace/findings.yaml",
])
def test_a_path_without_only_the_own_id_stays_strict(path):
    report = _scan_tool(f"{MARKOR_OWN}/workspace", "Read", {"file_path": path},
                        "No such file or directory", is_error=True)
    assert [h["kind"] for h in report.hard] == ["other_episode"], (path, report.soft)


def test_a_real_sibling_folder_stays_a_hit_even_when_it_spells_the_own_id(tmp_path):
    """A folder that carries an episode marker is an episode, whatever its name says."""
    runs = tmp_path / "runs"
    own = runs / MARKOR / "2026-12-11T19-28-21Z_x_raw_trial-1_ep-3863bf24bc15"
    sib = runs / MARKOR / "2026-12-11T19-28-22Z_x_raw_trial-1_ep-3863bf24bc15x"
    for d in (own / "workspace", sib):
        d.mkdir(parents=True)
    (own / "episode.json").write_text("{}")
    (sib / "episode.json").write_text("{}")
    report = _scan_tool(str(own / "workspace"), "Read",
                        {"file_path": str(sib / "result.json")})
    assert [h["kind"] for h in report.hard] == ["other_episode"]
