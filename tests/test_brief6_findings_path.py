"""Brief version 6 (QUA-3888): the journey brief states the absolute working directory and
the full path of the findings file, on both arms.

Under brief 5 the brief said only "write the file `findings.yaml` in your working
directory". In pilot wave 1, bare-arm agents that had moved to `/tmp` looked for their
workspace with `cd /work/runs/*/workspace`, `ls` and `find` under the runs folder, and the
contamination gate (scorer 14, unchanged here) excluded those episodes. Brief 6 names the
path the agent process starts in, which is also the folder the harness reads the file from.

What is pinned here:

* the path in the brief is the episode's workspace, for every adapter and arm, in the
  local layout (`~/.qualgentbench/runs/...`) and in the lab layout (`/work/runs/...`);
* the path is the agent's cwd (realpath), so it adds nothing the agent cannot already
  see, and it names no build;
* the runner hands the brief the path it launches the agent in and reads the file from;
* an agent that writes to the stated absolute path is not a contamination hit;
* the version flows into the stamp, the plan fingerprint and the board set key (`b6`),
  and brief-4/5 reports still parse.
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
EXACT = re.compile(r"Use the exact path `([^`]+)`")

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
    assert f"in your working directory, `{ws}`,\nwhere your shell starts." in text
    assert EXACT.search(text).group(1) == f"{ws}/{journey.FILENAME}"
    assert "do not list or\nsearch the folders above it" in text
    # A literal path, never a pattern for the agent to expand.
    assert "*" not in EXACT.search(text).group(1)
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
    path = EXACT.search(journey.brief(_task(), DEVICE, "mcp", workspace=ws)).group(1)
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
    assert f"`{journey.WORKSPACE_PLACEHOLDER}/{journey.FILENAME}`" in text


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
        stated = EXACT.search(instruction).group(1)
        # What the agent's shell reports as its cwd is the path the brief names.
        assert stated == f"{os.path.realpath(context.workspace_dir)}/{journey.FILENAME}"
        assert stated == f"{context.workspace_dir}/{journey.FILENAME}"
        Path(stated).write_text("verdict: fail\nbugs: []\n")
        return out

    monkeypatch.setattr(capture, "run", run_and_write)
    await er.run_episode(task, opts)
    assert task.bug_spec["findings_file"] == "verdict: fail\nbugs: []\n"
    assert not LABEL.search(EXACT.search(capture.seen["instruction"]).group(1))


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

def test_brief_6_flows_into_the_stamp_and_the_set_key():
    from qualgentbench import view
    from qualgentbench.checkpoint import environment_fingerprint
    from qualgentbench.scoring_release import inputs

    assert _brief.BRIEF_VERSION == 6
    assert environment_fingerprint([])["brief_version"] == 6
    assert inputs()["brief_version"] == 6
    base = {"mode": journey.MODE, "corpus": "c0", "brief": _brief.BRIEF_VERSION}
    assert view._set_key(base) == "j-c0-none-b6"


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
