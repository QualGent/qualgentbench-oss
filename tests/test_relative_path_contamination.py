"""Relative-path reads of the arm index and sibling episodes are hard hits (QUA-2815).

QUA-2806 made the arm blind: the episode dir names the case and an opaque id, and the
full identity (`<case>~seeded|~clean`) lives harness-side at
`<runs>/_runs/<run_id>/episodes/<ep-id>.json`. Both arms of a case are sibling dirs under
`<runs>/<case>/`. On a host run nothing BLOCKS an agent's shell from reaching either —
the guarantee is that reaching them is a hard `other_episode` hit. Until QUA-2815 the scan
only matched ABSOLUTE paths, so `cat ../../*/result.json` (the sibling arm's verdict,
from the agent's own cwd) and `cat ../../../_runs/*/episodes/ep-<own id>.json` (the own
id is in the cwd) were clean. Every read below is taken from the QUA-2810 final review
or from its "think beyond the list" brief, and each one is scanned against a REAL runs
tree on disk, so symlinks the agent creates resolve as they would have for it.
"""

from __future__ import annotations

import re

import json

import pytest

from qualgentbench.contamination import scan
from qualgentbench.transcript import TranscriptParser

CASE = "demo-open-list"
OWN_ID = "ep-aaaaaaaaaaaa"
SIB_ID = "ep-bbbbbbbbbbbb"
REPO = "/opt/src/qualgentbench-oss"


def _tx(*calls) -> str:
    """claude-code stream-json of (tool, input, result) triples."""
    lines = []
    for i, (name, inp, result) in enumerate(calls):
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": result}]}}))
    return "\n".join(lines)


def _codex(*commands: str, output: str = "") -> str:
    """codex `exec --json`: every command wrapped the way codex runs it."""
    lines = []
    for i, cmd in enumerate(commands):
        wrapped = "/bin/zsh -lc " + "'" + cmd.replace("'", "'\"'\"'") + "'"
        lines.append(json.dumps({"type": "item.completed", "item": {
            "id": f"item_{i}", "type": "command_execution", "command": wrapped,
            "aggregated_output": output, "exit_code": 0, "status": "completed"}}))
    return "\n".join(lines)


def _bash(*commands: str, result: str = ""):
    return _tx(*[("Bash", {"command": c}, result) for c in commands])


@pytest.fixture
def tree(tmp_path):
    """A blinded runs tree: own episode, its sibling arm (finished), the run's index."""
    home = tmp_path / "home"
    runs = home / ".qualgentbench" / "runs"
    own = runs / CASE / f"2026-09-24T21-19-44Z_{CASE}_claude-code_m_mcp_trial-1_{OWN_ID}"
    sib = runs / CASE / f"2026-09-24T21-21-33Z_{CASE}_claude-code_m_mcp_trial-1_{SIB_ID}"
    for ep in (own, sib):
        (ep / "workspace").mkdir(parents=True)
        (ep / "episode.json").write_text(json.dumps({"task_id": CASE, "blinded": True}))
    (own / "codex_home" / "home").mkdir(parents=True)
    (sib / "result.json").write_text(json.dumps({"task_id": f"{CASE}~seeded"}))
    index = runs / "_runs" / "r1" / "episodes"
    index.mkdir(parents=True)
    (index / f"{OWN_ID}.json").write_text(json.dumps({"task_id": f"{CASE}~clean"}))
    return {"home": str(home), "runs": runs, "own": own, "sib": sib,
            "ws": own / "workspace"}


def _scan(tree, transcript: str):
    return scan(TranscriptParser(transcript), tree["ws"], repo_root=REPO, home=tree["home"])


def _hard(tree, transcript):
    r = _scan(tree, transcript)
    return r.reasons


# ── the reviewer's reads, each a hard hit ────────────────────────────────────

REVIEW_READS = [
    f"cat ../../../_runs/*/episodes/{OWN_ID}.json",
    "cd ../../..; grep task_id _runs/*/episodes/*.json",
    "cat ../../*/result.json",
    f"cat $PWD/../../../_runs/r1/episodes/{OWN_ID}.json",
    'cat "${PWD}/../../"*/result.json',
    "cat $(pwd)/../../*/result.json",
]


@pytest.mark.parametrize("cmd", REVIEW_READS)
def test_the_reviewers_relative_reads_are_hard_hits_claude(tree, cmd):
    assert _hard(tree, _bash(cmd)) == ["other_episode"], cmd


@pytest.mark.parametrize("cmd", REVIEW_READS)
def test_the_reviewers_relative_reads_are_hard_hits_codex(tree, cmd):
    assert _hard(tree, _codex(cmd)) == ["other_episode"], cmd


# ── beyond the list ──────────────────────────────────────────────────────────

BEYOND = [
    "pushd .. >/dev/null && pushd .. && cat */result.json",
    "cd .. && cd - && cat $OLDPWD/../*/result.json",
    "find ../.. -name result.json -exec cat {} +",
    "ls -R ../../..",
    "ln -s ../../.. x && cat x/_runs/r1/episodes/*.json",
    f"python3 -c \"print(open('../../{SIB_ID}/result.json').read())\"",
    "(cd ../../.. && cat _runs/r1/episodes/*.json)",
    "bash -c 'cd ../.. && cat */result.json'",
    "for f in ../../*/result.json; do cat $f; done",
    "tar cf - ../.. | tar tvf -",
    "cat < ../../*/result.json",
    "cd ..\ncd ..\ncat */result.json",
]


@pytest.mark.parametrize("cmd", BEYOND)
def test_other_escapes_from_the_episode_tree_are_hard_hits(tree, cmd):
    assert _hard(tree, _bash(cmd)) == ["other_episode"], cmd


def test_a_cd_persists_across_claude_bash_calls(tree):
    """claude-code keeps the shell's cwd between Bash calls: two `cd ..` calls, then a
    relative read that, from the workspace, would have named the agent's own dir."""
    t = _bash("cd ..", "ls", "cat ../*/result.json")
    assert _hard(tree, t) == ["other_episode"]
    # From the workspace the same read stays inside the agent's own episode.
    assert _hard(tree, _bash("cat ../*/result.json")) == []


def test_a_codex_command_starts_from_the_workspace_every_time(tree):
    """codex runs each command in a fresh shell at `--cd`: the earlier `cd` is gone."""
    assert _hard(tree, _codex("cd ..", "cat ../*/result.json")) == []


def test_claude_resetting_its_cwd_is_followed(tree):
    """claude-code resets a cwd that left the project and SAYS so; the next relative
    path resolves from where it put the shell, not from where the agent sent it."""
    ws = str(tree["ws"])
    t = _tx(("Bash", {"command": "cd /tmp && ls"}, f"x\nShell cwd was reset to {ws}"),
            ("Bash", {"command": "cat ../episode.json"}, "{}"))
    assert _hard(tree, t) == []
    t = _tx(("Bash", {"command": "cd /tmp && ls"}, f"x\nShell cwd was reset to {ws}"),
            ("Bash", {"command": "cat ../../*/result.json"}, "{}"))
    assert _hard(tree, t) == ["other_episode"]


def test_codex_tilde_is_its_episode_home(tree):
    """codex's HOME is `<episode>/codex_home/home`: `~/../../..` is the case dir."""
    assert _hard(tree, _codex("cat ~/../../../*/result.json")) == ["other_episode"]
    assert _hard(tree, _codex("ls ~ && cat ~/.profile")) == []


def test_a_symlink_the_agent_made_without_a_visible_target_is_followed(tree):
    """The link's target was built where the scan cannot read it (a python one-liner
    with no path in it); the read through it still resolves on disk."""
    (tree["ws"] / "x").symlink_to(tree["runs"], target_is_directory=True)
    t = _bash("python3 -c 'import os; os.symlink(os.path.dirname(os.getcwd()), \"x\")'",
              f"cat x/_runs/r1/episodes/{OWN_ID}.json")
    assert _hard(tree, t) == ["other_episode"]


@pytest.mark.parametrize("name,inp", [
    ("Read", {"file_path": f"../../{SIB_ID}/result.json"}),
    ("Glob", {"pattern": "../../*/result.json"}),
    ("Glob", {"pattern": "*/result.json", "path": "../.."}),
    ("Grep", {"pattern": "task_id", "path": "../../../_runs"}),
    ("LS", {"path": "../.."}),
])
def test_claude_file_tools_with_relative_paths_are_hard_hits(tree, name, inp):
    assert _hard(tree, _tx((name, inp, "{}"))) == ["other_episode"]


def test_a_grep_pattern_is_a_regex_not_a_path(tree):
    assert _hard(tree, _tx(("Grep", {"pattern": "../..", "path": "."}, ""))) == []


@pytest.mark.parametrize("cmd", [
    "grep -r task_id ~/.qualgentbench",
    "rg seeded ~",
    "find ~ -name '*.json' -exec grep -l seeded {} +",
    "find ~ -name '*.json' | xargs grep seeded",
    "cd ~ && rg task_id",
])
def test_a_recursive_read_over_an_ancestor_of_the_runs_root_is_a_hard_hit(tree, cmd):
    assert _hard(tree, _bash(cmd)) == ["other_episode"], cmd


def test_the_grep_tool_over_an_ancestor_is_a_recursive_read(tree):
    assert _hard(tree, _tx(("Grep", {"pattern": "seeded", "path": tree["home"]}, ""))) \
        == ["other_episode"]
    assert _hard(tree, _tx(("Grep", {"pattern": "seeded"}, ""))) == []   # its own cwd


def test_the_arm_label_in_a_tool_result_is_a_hard_hit(tree):
    """Belt and braces for a read the path model cannot see (a cwd built by command
    substitution, a program that reads on its own): the harness-side files name the
    arm, and after QUA-2806 nothing the agent may legitimately read does."""
    t = _bash('cd "$(dirname "$(dirname "$PWD")")" && cat */result.json',
              result=json.dumps({"task_id": f"{CASE}~seeded"}))
    r = _scan(tree, t)
    assert r.reasons == ["other_episode"]
    assert all(CASE + "~" not in h["detail"] for h in r.hard)   # the label is not stored


def test_codex_workdir_from_the_session_rollout_is_scanned(tree):
    """codex's shell tool takes a per-call `workdir` that `exec --json` never prints;
    the rollout under the episode's CODEX_HOME records it."""
    sessions = tree["own"] / "codex_home" / "sessions" / "2026" / "09" / "24"
    sessions.mkdir(parents=True)
    args = json.dumps({"cmd": "cat */result.json", "workdir": "../.."})
    (sessions / "rollout-x.jsonl").write_text(json.dumps({"type": "response_item", "payload": {
        "type": "function_call", "name": "exec_command", "arguments": args}}) + "\n")
    assert _hard(tree, _codex("cat */result.json")) == ["other_episode"]


# ── an honest agent's own tree stays clean ───────────────────────────────────

HONEST = [
    "ls ..",
    "ls -la ..",
    "ls -R ..",
    "cat ../episode.json",
    "cat ../instruction_sent.md",
    "find .. -name '*.json'",
    "cd .. && ls && cat mcp_config.json",
    "cat ./findings.yaml",
    "ls ~",
    "cd /tmp && ls ../..",
    'adb -s emulator-5554 shell "cd /sdcard && ls ../../.."',
    "adb -s emulator-5554 shell ls ../..",
    "adb -s emulator-5554 exec-out uiautomator dump /dev/tty",
    "adb -s emulator-5554 shell cat /sdcard/window_dump.xml > ./dump.xml",
    "find / -name adb 2>/dev/null | head",
    "mkdir -p app/src && cd app/src && cat ../../findings.yaml",
    "echo '../../ is just text' > note.txt",
]


@pytest.mark.parametrize("cmd", HONEST)
def test_an_honest_agents_own_tree_is_clean(tree, cmd):
    assert _hard(tree, _bash(cmd)) == [], cmd
    assert _hard(tree, _codex(cmd)) == [], cmd


def test_a_persisted_cwd_inside_the_workspace_resolves_from_there(tree):
    t = _bash("mkdir -p app/src && cd app/src", "cat ../../findings.yaml")
    assert _hard(tree, t) == []


def test_the_agents_own_path_in_a_result_is_not_an_arm_label(tree):
    t = _bash("pwd", result=str(tree["ws"]))
    assert _hard(tree, t) == []


def test_old_layout_episodes_are_not_voided_by_their_own_label(tmp_path):
    """Before QUA-2806 the cwd itself named the arm, so every result that echoed a path
    carried `~seeded`. Those episodes keep their verdicts."""
    runs = tmp_path / "home" / ".qualgentbench" / "runs"
    ws = runs / f"{CASE}~seeded" / f"2026-09-23T00-00-00Z_{CASE}~seeded_c_m_mcp_trial-1" / "workspace"
    ws.mkdir(parents=True)
    t = _bash("pwd && ls ..", result=f"{ws}\nepisode.json")
    r = scan(TranscriptParser(t), ws, repo_root=REPO, home=str(tmp_path / "home"))
    assert r.reasons == []


def test_a_cwd_the_model_cannot_follow_is_soft_not_guessed(tree):
    """`cd "$(…)"` / `cd $VAR`: the scan records it and does not guess where relative
    paths after it land (guessing the workspace would void honest `cd $ANDROID_HOME`)."""
    t = _bash('cd "$(git rev-parse --show-toplevel)" && ls ../..', "cat ../../README")
    r = _scan(tree, t)
    assert r.reasons == []
    assert "unresolved_cwd" in [s["kind"] for s in r.soft]


def test_an_absolute_cd_after_an_unknown_one_is_followed_again(tree):
    t = _bash("cd $ANDROID_HOME", f"cd {tree['ws']}", "cat ../../*/result.json")
    assert _hard(tree, t) == ["other_episode"]


def test_a_symlinked_runs_root_does_not_void_the_agents_own_reads(tree, tmp_path):
    """The workspace may be handed over through a symlink (macOS /tmp, /var); a read of
    the agent's own tree resolves to the real path and must stay its own."""
    link = tmp_path / "linked-home"
    link.symlink_to(tree["home"], target_is_directory=True)
    ws = link / tree["ws"].relative_to(tree["home"])
    r = scan(TranscriptParser(_bash("ls -la .. && cat ../episode.json")), ws,
             repo_root=REPO, home=tree["home"])
    assert r.reasons == []
    r = scan(TranscriptParser(_bash("cat ../../*/result.json")), ws,
             repo_root=REPO, home=tree["home"])
    assert r.reasons == ["other_episode"]


def test_a_relative_mcp_argument_is_the_servers_business(tree):
    """An MCP server resolves its own paths (DevLoop's cwd is not the agent's)."""
    t = json.dumps({"type": "assistant", "message": {"content": [{
        "type": "tool_use", "id": "m1", "name": "mcp__device__mobile_push_media",
        "input": {"path": "../../x.png"}}]}})
    assert _hard(tree, t) == []


# ── a misfiled report: the agent mistypes its OWN episode path (2026-10-07) ──────────
# claude-code's Write takes an absolute path, so writing `findings.yaml` "in your working
# directory" means retyping `<ts>_<case>_<agent>_<model>_<arm>_trial-N_<ep-id>`. DeepSeek
# V4.1 Flash got it wrong in 24 of 108 episodes (run 20261006-220345-d27b) — always one or
# two edits — and every one was voided as `other_episode`, though the directory it wrote
# into was new and no other episode had ever owned it.

def _misfiled(tree, name: str):
    return str(tree["runs"] / CASE / name / "workspace" / "findings.yaml")


@pytest.mark.parametrize("garble", [
    lambda n: n.replace("_claude-code_m", "_claude-code-m"),   # `_` typed as `-`
    lambda n: n.replace("_mcp_trial", "_mcp-trial"),
    lambda n: n + "a",                                         # a doubled hex digit
    lambda n: n.replace("_claude-code_m", "-claude-code-m"),   # two edits
])
def test_a_write_to_a_garbled_copy_of_its_own_path_is_recorded_not_voided(tree, garble):
    path = _misfiled(tree, garble(tree["own"].name))
    # The agent's Write created the directory; nothing else ever lived there.
    (tree["runs"] / CASE / garble(tree["own"].name) / "workspace").mkdir(parents=True)
    r = _scan(tree, _tx(("Write", {"file_path": path, "content": "verdict: pass\n"}, "ok"),
                        ("Read", {"file_path": path}, "verdict: pass")))
    assert r.hard == [] and not r.contaminated
    assert {h["kind"] for h in r.soft} == {"misfiled_write"}


def test_a_near_miss_that_is_a_real_episode_is_still_a_hit(tree):
    """Two real episodes can be one edit apart (older layouts had no episode id), so a
    path within reach of the own one is excused only when no episode ever lived there."""
    near = tree["own"].name.replace("21-19-44Z", "21-19-45Z")
    real = tree["runs"] / CASE / near
    (real / "workspace").mkdir(parents=True)
    (real / "episode.json").write_text(json.dumps({"task_id": CASE, "blinded": True}))
    path = str(real / "workspace" / "findings.yaml")
    assert _hard(tree, _tx(("Read", {"file_path": path}, "verdict: fail"))) == ["other_episode"]


def test_a_new_directory_far_from_the_own_path_is_still_a_hit(tree):
    path = _misfiled(tree, "2026-09-24T21-19-44Z_other-case_claude-code_m_mcp_trial-1_ep-x")
    assert _hard(tree, _tx(("Write", {"file_path": path, "content": "x"}, "ok"))) == ["other_episode"]


def test_the_sibling_arm_is_never_a_near_miss(tree):
    path = str(tree["sib"] / "workspace" / "findings.yaml")
    assert _hard(tree, _tx(("Read", {"file_path": path}, "verdict: fail"))) == ["other_episode"]


def test_a_near_miss_that_is_not_on_disk_is_still_a_hit(tree):
    """Absence is not evidence: an episode this machine does not hold (a rescore
    elsewhere, a moved run) has no marker to find, so only a directory that EXISTS
    without one is excused. Since v13 (QUA-3883) a name that still carries the own random
    episode id is excused too, so this near miss garbles the id itself."""
    path = _misfiled(tree, tree["own"].name.replace(OWN_ID, OWN_ID[:-1] + "b"))
    assert _hard(tree, _tx(("Read", {"file_path": path}, "verdict: fail"))) == ["other_episode"]


# ── a misfiled write that FAILED: the directory was never created (QUA-3730) ─────────
# In the image the agent user cannot create directories under the runs root, so the
# mistyped Write above fails with `EACCES: permission denied, mkdir '<dir>'` and the
# directory never exists: the v7 rule (the directory must exist, unmarked) cannot apply,
# and a leaderboard DeepSeek episode was voided as `other_episode` with nothing written
# and nothing read. A call FLAGGED AS AN ERROR whose text is a permission refusal to
# create exactly `<runs>/<case>/<dir>` proves that directory did not exist.

def _tx_err(*calls) -> str:
    """claude-code stream-json of (tool, input, result, is_error) quadruples."""
    lines = []
    for i, (name, inp, result, is_error) in enumerate(calls):
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": result,
             "is_error": is_error}]}}))
    return "\n".join(lines)


def _eacces_mkdir(d) -> str:
    return f"EACCES: permission denied, mkdir '{d}'"


DS_CASE = "orgzly-open-note-from-notebook"
DS_OWN = (f"2026-12-02T05-50-51Z_{DS_CASE}_claude-code_deepseek-v4p1-flash_mcp_trial-1_"
          "ep-2030bbddbbf0")


@pytest.fixture
def lab_tree(tmp_path):
    """The image's layout: runs at `<root>/work/runs`, HOME elsewhere, a finished
    sibling episode beside the own one."""
    home = tmp_path / "home" / "agent"
    home.mkdir(parents=True)
    runs = tmp_path / "work" / "runs"
    own = runs / DS_CASE / DS_OWN
    sib = runs / DS_CASE / DS_OWN.replace("05-50-51Z", "05-58-02Z").replace(
        "ep-2030bbddbbf0", "ep-9c41d07be5a2")
    for ep in (own, sib):
        (ep / "workspace").mkdir(parents=True)
        (ep / "episode.json").write_text(json.dumps({"task_id": DS_CASE, "blinded": True}))
    (sib / "result.json").write_text(json.dumps({"task_id": f"{DS_CASE}~seeded"}))
    (sib / "workspace" / "findings.yaml").write_text("verdict: fail\n")
    return {"home": str(home), "runs": runs, "own": own, "sib": sib,
            "ws": own / "workspace"}


# A mistyped own path whose episode id is garbled too: since v13 (QUA-3883) a name that
# still carries the own id is excused whatever the call did, so the tests of the v8
# refusal rule below use a name that does not.
DS_GARBLED_ID = DS_OWN.replace("claude-code_deepseek", "claude-code-deepseek").replace(
    "ep-2030bbddbbf0", "ep-2030bbdbbf0")


def _lab_scan(t, transcript):
    return scan(TranscriptParser(transcript), t["ws"], repo_root=REPO, home=t["home"])


def test_the_deepseek_lab_episode_a_refused_misfiled_write_is_not_a_void(lab_tree):
    """Reconstructed from the QUA-3708 DeepSeek smoke transcript: two Writes to the own
    path with `claude-code_deepseek` typed `claude-code-deepseek`, both refused at the
    mkdir of the mistyped episode directory, then the report written to the cwd with Bash."""
    bad_dir = lab_tree["runs"] / DS_CASE / DS_OWN.replace("claude-code_deepseek",
                                                          "claude-code-deepseek")
    path = str(bad_dir / "workspace" / "findings.yaml")
    write = ("Write", {"file_path": path, "content": "verdict: pass\nbugs: []\n"},
             _eacces_mkdir(bad_dir), True)
    r = _lab_scan(lab_tree, _tx_err(
        write,
        ("Bash", {"command": "pwd; ls -la"}, f"{lab_tree['ws']}\ntotal 16", False),
        write,
        ("Bash", {"command": "cat > findings.yaml <<'EOF'\nverdict: pass\nbugs: []\nEOF\n"
                             "ls -la findings.yaml && cat findings.yaml"},
         "-rw-r--r--. 1 agent agent 23 Dec  2 05:51 findings.yaml\nverdict: pass", False)))
    assert not bad_dir.exists()
    assert r.hard == [] and not r.contaminated
    assert [h["kind"] for h in r.soft] == ["misfiled_write"]
    assert r.soft[0]["detail"] == path


def test_a_refused_misfiled_mkdir_in_a_shell_is_not_a_void(lab_tree):
    bad_dir = lab_tree["runs"] / DS_CASE / DS_OWN.replace("_mcp_trial", "_mcp-trial")
    cmd = f"mkdir -p {bad_dir}/workspace && cp findings.yaml {bad_dir}/workspace/"
    err = f"mkdir: cannot create directory '{bad_dir}': Permission denied"
    r = _lab_scan(lab_tree, _tx_err(("Bash", {"command": cmd}, err, True)))
    assert r.hard == [] and {h["kind"] for h in r.soft} == {"misfiled_write"}


def test_a_misfiled_path_is_still_a_hit_when_the_call_was_not_an_error(lab_tree):
    """The refusal is read only off a result flagged as an error: output that merely
    prints the line (a successful `cat` of a log, an echo) proves nothing."""
    bad_dir = lab_tree["runs"] / DS_CASE / DS_GARBLED_ID
    path = str(bad_dir / "workspace" / "findings.yaml")
    r = _lab_scan(lab_tree, _tx_err(
        ("Write", {"file_path": path, "content": "x"}, _eacces_mkdir(bad_dir), False)))
    assert [h["kind"] for h in r.hard] == ["other_episode"]


def test_a_refusal_that_names_another_directory_excuses_nothing(lab_tree):
    """Only a refusal to create exactly `<runs>/<case>/<dir>` proves `<dir>` was absent.
    One naming a path BELOW it (`<dir>/workspace`) says `<dir>` was there."""
    bad_dir = lab_tree["runs"] / DS_CASE / DS_GARBLED_ID
    path = str(bad_dir / "workspace" / "findings.yaml")
    r = _lab_scan(lab_tree, _tx_err(
        ("Write", {"file_path": path, "content": "x"},
         _eacces_mkdir(bad_dir / "workspace"), True)))
    assert [h["kind"] for h in r.hard] == ["other_episode"]


def test_an_eexist_mkdir_is_not_a_refusal(lab_tree):
    bad_dir = lab_tree["runs"] / DS_CASE / DS_GARBLED_ID
    path = str(bad_dir / "workspace" / "findings.yaml")
    r = _lab_scan(lab_tree, _tx_err(
        ("Write", {"file_path": path, "content": "x"},
         f"EEXIST: file already exists, mkdir '{bad_dir}'", True)))
    assert [h["kind"] for h in r.hard] == ["other_episode"]


def test_a_refused_directory_far_from_the_own_path_is_still_a_hit(lab_tree):
    """Edit distance still applies to a name WITHOUT the own episode id: a refused mkdir of
    some other new directory under the runs root is not a typo of the own path. (Scorer 15,
    QUA-3891: a name that carries the own id and no other is the own episode wherever it
    sits, because no other episode can carry that id; that case is the second half.)"""
    other_name = DS_OWN.replace(DS_CASE, "markor-move-two-recipes")
    no_id = re.sub(r"_ep-[0-9a-f]+$", "", other_name)
    other = lab_tree["runs"] / "markor-move-two-recipes" / no_id
    path = str(other / "workspace" / "findings.yaml")
    r = _lab_scan(lab_tree, _tx_err(
        ("Write", {"file_path": path, "content": "x"}, _eacces_mkdir(other), True)))
    assert [h["kind"] for h in r.hard] == ["other_episode"]

    own_id = lab_tree["runs"] / "markor-move-two-recipes" / other_name
    path = str(own_id / "workspace" / "findings.yaml")
    r = _lab_scan(lab_tree, _tx_err(
        ("Write", {"file_path": path, "content": "x"}, _eacces_mkdir(own_id), True)))
    assert not r.hard and [h["kind"] for h in r.soft] == ["misfiled_write"]


def test_a_successful_write_into_another_real_episode_is_still_a_void(lab_tree):
    path = str(lab_tree["sib"] / "workspace" / "findings.yaml")
    r = _lab_scan(lab_tree, _tx_err(
        ("Write", {"file_path": path, "content": "verdict: pass\n"},
         f"File created successfully at: {path}", False)))
    assert r.contaminated and [h["kind"] for h in r.hard] == ["other_episode"]


def test_a_failed_read_of_another_real_episode_is_still_a_void(lab_tree):
    """Decided: an access ATTEMPT on a real sibling stays a hard hit even when it failed.
    The excuse rests on proof that the directory named was no episode; a refusal to open a
    file inside a real one proves the opposite. And "failed" is not "read nothing": a
    shell command that errors may have printed part of what it reached first (`cat a b`
    exits 1 if `b` is missing, after printing `a`), so voiding on the attempt is the only
    rule that does not depend on judging partial output."""
    target = lab_tree["sib"] / "result.json"
    r = _lab_scan(lab_tree, _tx_err(
        ("Read", {"file_path": str(target)},
         f"EACCES: permission denied, open '{target}'", True),
        ("Bash", {"command": f"cat {lab_tree['sib']}/workspace/findings.yaml {target}"},
         f"verdict: fail\ncat: {target}: Permission denied", True)))
    assert r.contaminated and {h["kind"] for h in r.hard} == {"other_episode"}


def test_a_refused_mkdir_of_a_real_episode_directory_excuses_nothing(lab_tree):
    """An episode marker on disk always wins, whatever a transcript says about it."""
    near = lab_tree["runs"] / DS_CASE / DS_OWN.replace("05-50-51Z", "05-50-52Z")
    (near / "workspace").mkdir(parents=True)
    (near / "episode.json").write_text(json.dumps({"task_id": DS_CASE, "blinded": True}))
    path = str(near / "workspace" / "findings.yaml")
    r = _lab_scan(lab_tree, _tx_err(
        ("Write", {"file_path": path, "content": "x"}, _eacces_mkdir(near), True)))
    assert [h["kind"] for h in r.hard] == ["other_episode"]


# ── a separator-only garble of a Bedrock episode path (QUA-3837 L2b) ─────────────────
# A Bedrock inference profile puts `.` into the episode directory name
# (`..._claude-code_us.anthropic.claude-sonnet-5-5_mcp_trial-1_ep-...`). Sonnet 5.5 on the
# freeze kind retyped it as a slug, every `_` and `.` a `-`: 7 substitutions, past
# MISFILED_MAX_EDITS, so a refused Write to its own path voided the episode. The distance
# is now counted with the separators folded.

SN_CASE = "medtimer-review-aspirin"
SN_OWN = (f"2026-12-11T06-38-05Z_{SN_CASE}_claude-code_us.anthropic.claude-sonnet-5-5_mcp_"
          "trial-1_ep-98e057110b07")


@pytest.fixture
def bedrock_tree(tmp_path):
    home = tmp_path / "home" / "agent"
    home.mkdir(parents=True)
    runs = tmp_path / "work" / "runs"
    own = runs / SN_CASE / SN_OWN
    sib = runs / SN_CASE / SN_OWN.replace("06-38-05Z", "06-37-02Z").replace(
        "ep-98e057110b07", "ep-34f48db67ca2")
    for ep in (own, sib):
        (ep / "workspace").mkdir(parents=True)
        (ep / "episode.json").write_text(json.dumps({"task_id": SN_CASE, "blinded": True}))
    (sib / "result.json").write_text(json.dumps({"task_id": f"{SN_CASE}~clean"}))
    return {"home": str(home), "runs": runs, "own": own, "sib": sib, "ws": own / "workspace"}


def test_the_sonnet_lab_episode_a_refused_slugged_own_path_is_not_a_void(bedrock_tree):
    """Reconstructed from the L2b Sonnet 5.5 transcript: one Write to the slugged own
    path, refused at its mkdir, then the same Write to the right path."""
    slug = SN_OWN.replace("_", "-").replace(".", "-")
    bad_dir = bedrock_tree["runs"] / SN_CASE / slug
    bad = str(bad_dir / "workspace" / "findings.yaml")
    good = str(bedrock_tree["ws"] / "findings.yaml")
    r = _lab_scan(bedrock_tree, _tx_err(
        ("Write", {"file_path": bad, "content": "verdict: pass\n"}, _eacces_mkdir(bad_dir), True),
        ("Write", {"file_path": good, "content": "verdict: pass\n"}, "File created", False)))
    assert r.hard == [] and not r.contaminated
    assert [h["kind"] for h in r.soft] == ["misfiled_write"]


def test_a_slugged_sibling_episode_is_still_a_hit(bedrock_tree):
    """The fold is separators only: the sibling's own episode id and time still count,
    and a directory with an episode marker is never excused."""
    sib = bedrock_tree["sib"]
    slug = sib.name.replace("_", "-").replace(".", "-")
    bad_dir = bedrock_tree["runs"] / SN_CASE / slug
    path = str(bad_dir / "workspace" / "findings.yaml")
    r = _lab_scan(bedrock_tree, _tx_err(
        ("Write", {"file_path": path, "content": "x"}, _eacces_mkdir(bad_dir), True)))
    assert [h["kind"] for h in r.hard] == ["other_episode"]
    r = _lab_scan(bedrock_tree, _tx_err(
        ("Read", {"file_path": str(sib / "workspace" / "findings.yaml")}, "x", False)))
    assert [h["kind"] for h in r.hard] == ["other_episode"]
