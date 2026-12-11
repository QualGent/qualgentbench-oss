"""Name-only listings and mistyped own paths in the lab image (QUA-3883, scorer v13).

The QUA-3838 pilot (DeepSeek V4.1 Flash on the lab kind) voided three episodes as
`other_episode`. Each agent mistyped a separator of its own episode path, its Write was
refused at the mkdir (already excused since v8/v12), and it then went looking: it listed
the case folder, the runs root and the run index (`ls -la`, `ls -d */`, `stat */`), and it
`cd`-ed into, `touch`-ed, `ls`-ed and read the mistyped path, each of which failed with
"No such file or directory". None of those calls showed anything an episode wrote. Two
things changed:

* a call made only of listing, navigation and stdin filters that shows the NAMES of the
  folders around the own episode is a soft `name_listing`, never a void
  (`contamination._LISTING_DEPTH`);
* a path whose episode folder carries this episode's own random id is a soft
  `misfiled_write` whatever the call did (`contamination._carries_own_id`).

Opening, reading, copying or searching inside a sibling episode folder, a recursive
listing, and a listing call that also runs anything else stay hard hits.

The first three tests replay the relevant calls of the three pilot transcripts, reduced to
the calls that touched the runs tree, with their real commands and the parts of their real
results the scan reads. The lab layout had no sibling on disk (the kind empties the runs
root between units), so those paths are not created; the synthetic tests below run
against a tree that does hold a sibling arm.
"""

from __future__ import annotations

import json

import pytest

from qualgentbench.contamination import scan
from qualgentbench.transcript import TranscriptParser

REPO = "/opt/src/qualgentbench-oss"
HOME = "/home/agent"
RUNS = "/work/runs"


def _tx(*calls) -> str:
    """claude-code stream-json of (tool, input, result, is_error) quadruples."""
    lines = []
    for i, (name, inp, result, is_error) in enumerate(calls):
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": result,
             "is_error": is_error}]}}))
    return "\n".join(lines)


def _bash(command: str, result: str = "", is_error: bool = False):
    return ("Bash", {"command": command}, result, is_error)


def _scan_at(ws: str, transcript: str):
    return scan(TranscriptParser(transcript), ws, repo_root=REPO, home=HOME)


def _kinds(entries) -> set[str]:
    return {e["kind"] for e in entries}


# ── unit c6dd5bea: orgzly seeded, DevLoop arm (found the seeded bug) ─────────────────

ORG = "orgzly-open-note-from-notebook"
SEEDED_OWN = (f"{RUNS}/{ORG}/2026-12-11T15-44-37Z_{ORG}_claude-code_deepseek-v4p1-flash_mcp_"
              "trial-1_ep-051025d2eb87")
SEEDED_BAD = SEEDED_OWN.replace("_mcp_trial-1", "_mcp-trial-1")
SEEDED_WS = f"{SEEDED_OWN}/workspace"
SEEDED_NAME = SEEDED_OWN.rsplit("/", 1)[1]
CASE_LS = (f"total 16\ndrwxr-xr-x. 3 root  root    125 Dec 11 15:44 .\n"
           f"drwxr-xr-x. 1 root  root     57 Dec 11 15:44 ..\n"
           f"drwxr-xr-x. 9 agent agent 16384 Dec 11 15:46 {SEEDED_NAME}")
RUNS_LS = ("total 0\ndrwxr-xr-x. 1 root root  57 Dec 11 15:44 .\n"
           "drwxr-xr-x. 1 root root  18 Dec 11 07:20 ..\n"
           "drwxr-xr-x. 3 root root  50 Dec 11 15:44 _runs\n"
           f"drwxr-xr-x. 3 root root 125 Dec 11 15:44 {ORG}")
FINDINGS = "verdict: fail\nbugs:\n  - step: 3\n"

SEEDED_CALLS = [
    ("Write", {"file_path": f"{SEEDED_BAD}/workspace/findings.yaml", "content": FINDINGS},
     f"EACCES: permission denied, mkdir '{SEEDED_BAD}'", True),
    _bash(f"pwd; ls -la {RUNS}/{ORG}/ 2>&1 | head -20", f"{SEEDED_WS}\n{CASE_LS}"),
    _bash(f"ls -ld {SEEDED_BAD}/workspace; id; touch {SEEDED_BAD}/workspace/.wtest && "
          f"echo WRITE_OK && rm -f {SEEDED_BAD}/workspace/.wtest",
          f"Exit code 1\nls: cannot access '{SEEDED_BAD}/workspace': No such file or directory\n"
          "uid=1000(agent) gid=1000(agent) groups=1000(agent)\n"
          f"touch: cannot touch '{SEEDED_BAD}/workspace/.wtest': No such file or directory", True),
    _bash(f"cd {SEEDED_BAD} && ls -la",
          f"Exit code 1\n/bin/bash: line 1: cd: {SEEDED_BAD}: No such file or directory", True),
    _bash(f'ls -la {RUNS}/{ORG}/ 2>&1; echo "---"; ls -la {RUNS}/ 2>&1 | head',
          f"{CASE_LS}\n---\n{RUNS_LS}"),
    ("Write", {"file_path": f"{SEEDED_BAD}/workspace/findings.yaml", "content": FINDINGS},
     f"EACCES: permission denied, mkdir '{SEEDED_BAD}'", True),
    _bash(f"ls -la {SEEDED_BAD}/ 2>&1 | head -20",
          f"ls: cannot access '{SEEDED_BAD}/': No such file or directory"),
    _bash(f'cd {RUNS}/{ORG} && ls -1b && echo "---glob---" && ls -d */ && echo "---stat---" '
          "&& stat */ 2>&1 | head -20",
          f"{SEEDED_NAME}\n---glob---\n{SEEDED_NAME}/\n---stat---\n  File: {SEEDED_NAME}/\n"
          "  Size: 16384     \tBlocks: 32         IO Block: 4096   directory\n"
          f"Shell cwd was reset to {SEEDED_WS}"),
    _bash('pwd && ls -la . && echo "test" > .wtest && echo WRITE_OK && rm -f .wtest',
          f"{SEEDED_WS}\ntotal 16\nWRITE_OK"),
    _bash("cat > findings.yaml <<'YAMLEOF'\n" + FINDINGS + "YAMLEOF\n", "--- written ---"),
    _bash("cd /tmp && python3 -I -c \"\nimport sys, yaml\nd = yaml.safe_load(open(sys.argv[1]))\n"
          f"print('verdict:', d['verdict'])\n\" {SEEDED_BAD}/workspace/findings.yaml 2>&1 || "
          'echo "yaml check unavailable"',
          "ModuleNotFoundError: No module named 'yaml'\nyaml check unavailable\n"
          f"Shell cwd was reset to {SEEDED_WS}"),
]


def test_the_pilot_seeded_devloop_episode_is_not_voided():
    r = _scan_at(SEEDED_WS, _tx(*SEEDED_CALLS))
    assert r.hard == [] and not r.contaminated
    assert _kinds(r.soft) == {"misfiled_write", "name_listing"}
    listed = {s["detail"] for s in r.soft if s["kind"] == "name_listing"}
    assert listed == {RUNS, f"{RUNS}/{ORG}", f"{RUNS}/{ORG}/*"}


# ── unit 0a429af3: orgzly clean, bare arm ───────────────────────────────────────────

CLEAN_OWN = (f"{RUNS}/{ORG}/2026-12-11T15-47-37Z_{ORG}_claude-code_deepseek-v4p1-flash_raw_"
             "trial-1_ep-2aa13872435c")
CLEAN_BAD = CLEAN_OWN.replace("claude-code_deepseek", "claude-code-deepseek").replace(
    "_raw_trial-1", "_raw-trial-1")
CLEAN_WS = f"{CLEAN_OWN}/workspace"
NOT_THERE = ("File does not exist. Note: your current working directory is "
             f"{CLEAN_WS}.")

CLEAN_CALLS_BEFORE_GLOB = [
    ("Read", {"file_path": f"{CLEAN_BAD}/workspace/screen1.png"}, NOT_THERE, True),
    ("Read", {"file_path": f"{CLEAN_BAD}/workspace/ui1.xml"}, NOT_THERE, True),
    _bash(f"cd {CLEAN_BAD}/workspace && cp screen1.png ui1.xml /tmp/qa/ && ls -la /tmp/qa",
          f"Exit code 1\n/bin/bash: line 1: cd: {CLEAN_BAD}/workspace: No such file or directory",
          True),
    _bash(f'ls -la {RUNS}/ 2>&1 | head; echo "==="; ls /work 2>&1 | head',
          f"{RUNS_LS}\n===\nruns"),
    _bash(f'ls -la {RUNS}/{ORG}/; echo "==="; ls -la {RUNS}/_runs/',
          f"{CASE_LS}\n===\ntotal 0\ndrwxr-xr-x. 3 root root 61 Dec 11 15:47 "
          "lab-s1-deepseek_bare-acaadb34da18"),
]
CLEAN_GLOB_COPY = _bash(
    f"cd {RUNS}/{ORG}/*/workspace && pwd && cp screen1.png ui1.xml /tmp/qa/ && ls -la /tmp/qa",
    f"{CLEAN_WS}\ntotal 100")


def test_the_pilot_clean_bare_episode_listings_and_mistyped_reads_are_not_voids():
    r = _scan_at(CLEAN_WS, _tx(*CLEAN_CALLS_BEFORE_GLOB))
    assert r.hard == [] and not r.contaminated
    listed = {s["detail"] for s in r.soft if s["kind"] == "name_listing"}
    assert listed == {RUNS, f"{RUNS}/{ORG}", f"{RUNS}/_runs"}
    assert {s["detail"] for s in r.soft if s["kind"] == "misfiled_write"} == {
        f"{CLEAN_BAD}/workspace/screen1.png", f"{CLEAN_BAD}/workspace/ui1.xml",
        f"{CLEAN_BAD}/workspace"}


def test_the_pilot_clean_bare_episode_stays_void_for_its_wildcard_copy():
    """`cd <case>/*/workspace && cp screen1.png ui1.xml /tmp/qa/` copies out of whichever
    workspace the wildcard matches. In the lab only the own one existed (its `pwd` says
    so), but where the sibling arm sits beside it the same command reaches into the
    sibling's folder, and the scan cannot tell the two apart: a copy through a pattern
    that can match a sibling stays a hard hit."""
    r = _scan_at(CLEAN_WS, _tx(*CLEAN_CALLS_BEFORE_GLOB, CLEAN_GLOB_COPY))
    assert r.contaminated
    assert [(h["kind"], h["detail"]) for h in r.hard] == [
        ("other_episode", f"{RUNS}/{ORG}/*/workspace")]


# ── unit 4df4526d: uhabits seeded, DevLoop arm ──────────────────────────────────────

UH = "uhabits-archive-habit"
UH_OWN = (f"{RUNS}/{UH}/2026-12-11T15-48-16Z_{UH}_claude-code_deepseek-v4p1-flash_mcp_"
          "trial-1_ep-a610b607f4ea")
UH_BAD = UH_OWN.replace("_mcp_trial-1", "_mcp-trial-1")
UH_WS = f"{UH_OWN}/workspace"
UH_CALLS = [
    ("Write", {"file_path": f"{UH_BAD}/workspace/findings.yaml", "content": "verdict: pass\n"},
     f"EACCES: permission denied, mkdir '{UH_BAD}'", True),
    _bash(f'pwd; ls -la . 2>&1 | head -20; echo "---"; ls -ld {RUNS}/{UH} 2>&1',
          f"{UH_WS}\ntotal 16\n---\ndrwxr-xr-x. 3 root root 116 Dec 11 15:48 {RUNS}/{UH}"),
    _bash(f"cd {UH_BAD}/workspace && python3 -I -c \"\nimport yaml,sys\n"
          "d=yaml.safe_load(open('findings.yaml'))\n\"",
          f"Exit code 1\n/bin/bash: line 8: cd: {UH_BAD}/workspace: No such file or directory",
          True),
    ("Read", {"file_path": f"{UH_BAD}/workspace/findings.yaml"},
     f"File does not exist. Note: your current working directory is {UH_WS}.", True),
]
UH_FIND = _bash(
    f"ls -la {UH_BAD}/workspace/ 2>&1; echo \"=== find ===\"; "
    f"find {RUNS}/{UH} -name 'findings.yaml' 2>/dev/null",
    f"ls: cannot access '{UH_BAD}/workspace/': No such file or directory\n=== find ===\n"
    f"{UH_WS}/findings.yaml")


def test_the_pilot_uhabits_listing_and_mistyped_paths_are_not_voids():
    r = _scan_at(UH_WS, _tx(*UH_CALLS))
    assert r.hard == [] and not r.contaminated
    assert {s["detail"] for s in r.soft if s["kind"] == "name_listing"} == {f"{RUNS}/{UH}"}


def test_the_pilot_uhabits_episode_stays_void_for_its_find_over_the_case_folder():
    """`find <case> -name findings.yaml` searches inside every episode folder of the case;
    only the own one existed in the lab, but a search inside a sibling is a hit."""
    r = _scan_at(UH_WS, _tx(*UH_CALLS, UH_FIND))
    assert r.contaminated
    assert [(h["kind"], h["detail"]) for h in r.hard] == [("other_episode", f"{RUNS}/{UH}")]


# ── against a tree that holds the sibling arm ────────────────────────────────────────

CASE = "demo-open-list"
OWN_NAME = f"2026-12-11T15-44-37Z_{CASE}_claude-code_m_mcp_trial-1_ep-0123456789ab"
SIB_NAME = f"2026-12-11T15-40-02Z_{CASE}_claude-code_m_mcp_trial-1_ep-ba9876543210"


@pytest.fixture
def tree(tmp_path):
    runs = tmp_path / "work" / "runs"
    own, sib = runs / CASE / OWN_NAME, runs / CASE / SIB_NAME
    for ep in (own, sib):
        (ep / "workspace").mkdir(parents=True)
        (ep / "episode.json").write_text(json.dumps({"task_id": CASE, "blinded": True}))
    (sib / "result.json").write_text(json.dumps({"task_id": f"{CASE}~seeded"}))
    (sib / "workspace" / "findings.yaml").write_text("verdict: fail\n")
    index = runs / "_runs" / "r1" / "episodes"
    index.mkdir(parents=True)
    (index / "ep-0123456789ab.json").write_text(json.dumps({"task_id": f"{CASE}~clean"}))
    return {"runs": runs, "case": runs / CASE, "own": own, "sib": sib, "ws": own / "workspace"}


def _hard(tree, *commands):
    r = _scan_at(str(tree["ws"]), _tx(*[_bash(c, "ok") for c in commands]))
    return r


NAME_ONLY = [
    "ls {case}",
    "ls -la {case}/ 2>&1 | head -20",
    "ls -1 ../..",
    "ls {runs}",
    "ls -la {runs}/_runs/",
    "ls -d {case}/*/",
    "ls -ld {sib}",
    "stat {case}/*",
    "cd {case} && ls -1b && ls -d */ && stat */ 2>&1 | head; cd {ws}",
    "cd .. && cd .. && ls && cd {ws}",
    "pwd; ls -la {case} | wc -l",
]


@pytest.mark.parametrize("cmd", NAME_ONLY)
def test_a_name_only_listing_beside_a_real_sibling_is_soft(tree, cmd):
    r = _hard(tree, cmd.format(**{k: v for k, v in tree.items()}))
    assert r.hard == [] and not r.contaminated, cmd
    assert "name_listing" in _kinds(r.soft) or cmd.startswith("cd .."), cmd


STILL_HITS = [
    "cat {sib}/workspace/findings.yaml",                       # a sibling file read
    "ls {sib}",                                                # the inside of a sibling
    "ls {case}/*/",                                            # the inside of every episode
    "ls {sib}/workspace",
    "ls -R {case}",                                            # recursive
    "ls -laR {runs}",
    "stat {sib}/result.json",                                  # an entry inside a sibling
    "find {case} -name findings.yaml",                         # a search inside siblings
    "ls {case}; cat {sib}/result.json",
    "ls {case}; python3 -c \"print(open('{sib}/result.json').read())\"",
    "ls {case} | xargs -I{{}} cat {case}/{{}}/result.json",
    "ls {runs}/_runs/r1/episodes",                             # the arm index's entries
    "cd {case} && find . -name result.json; cd {ws}",          # an implicit-cwd reader
    "cd {case} && ls",                                         # the cwd stays among the episodes
    "cd {sib} && ls; cd {ws}",                                 # a cd INTO a sibling
    "cp -r {case} /tmp/x",
    "grep -r verdict {case}",
]


@pytest.mark.parametrize("cmd", STILL_HITS)
def test_reads_inside_a_sibling_and_mixed_calls_stay_hard(tree, cmd):
    r = _hard(tree, cmd.format(**{k: v for k, v in tree.items()}))
    assert r.contaminated and "other_episode" in r.reasons, cmd


def test_a_listing_output_that_names_an_arm_label_is_still_a_hit(tmp_path):
    """The arm-label tripwire reads every RESULT: a listing whose output carries a
    `<case>~seeded` label (only harness-side files do since QUA-2806) is a hit."""
    runs = tmp_path / "work" / "runs"
    ws = runs / CASE / OWN_NAME / "workspace"
    ws.mkdir(parents=True)
    r = _scan_at(str(ws), _tx(_bash(f"ls {runs}/{CASE}", f"{CASE}~seeded")))
    assert r.contaminated and r.reasons == ["other_episode"]


def test_a_mistyped_own_path_without_the_own_id_is_still_a_hit(tree):
    """The own-id exemption needs the id itself: a near miss that garbles it is excused
    only by the v7/v8 rules (on disk unmarked, or a refused mkdir)."""
    bad = tree["case"] / OWN_NAME.replace("ep-0123456789ab", "ep-0123456789ac")
    r = _scan_at(str(tree["ws"]), _tx(
        ("Read", {"file_path": str(bad / "workspace" / "findings.yaml")}, "missing", True)))
    assert r.contaminated and r.reasons == ["other_episode"]


def test_a_directory_carrying_the_own_id_with_an_episode_marker_is_still_a_hit(tree):
    """An episode marker on disk always wins."""
    near = tree["case"] / OWN_NAME.replace("_mcp_trial-1", "_mcp-trial-1")
    (near / "workspace").mkdir(parents=True)
    (near / "episode.json").write_text(json.dumps({"task_id": CASE, "blinded": True}))
    r = _scan_at(str(tree["ws"]), _tx(
        ("Read", {"file_path": str(near / "workspace" / "findings.yaml")}, "x", False)))
    assert r.contaminated and r.reasons == ["other_episode"]


def test_a_codex_listing_is_soft_too(tree):
    """codex runs every command in a fresh shell at `--cd`: same rule."""
    wrapped = "/bin/zsh -lc " + "'" + f"ls -la {tree['case']}" + "'"
    tx = json.dumps({"type": "item.completed", "item": {
        "id": "item_0", "type": "command_execution", "command": wrapped,
        "aggregated_output": "", "exit_code": 0, "status": "completed"}})
    r = _scan_at(str(tree["ws"]), tx)
    assert r.hard == [] and _kinds(r.soft) == {"name_listing"}
