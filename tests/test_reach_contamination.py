"""What a path can reach, and the app's own binary (QUA-3887, scorer v14).

Pilot wave 1 on the lab kind (`qgb-journey@22`, scorer 13) excluded every Sonnet 5.5
bare-arm unit and two DeepSeek units as contaminated. Read call by call, they split in
three:

* Sonnet wrote its findings with `cd /work/runs/*/workspace && ...` and `cp findings.yaml
  /work/runs/*/workspace/`. The runs tree is `<runs>/<case>/<episode>/workspace`, so a
  `workspace` one level below the runs root is no episode's: the pattern can resolve to
  nothing another episode or the run index wrote. Soft `unreachable_path`, not a void
  (`contamination._reaches_no_episode`).
* One Sonnet unit wrote and listed through `<runs>/<case>/*/workspace`, and one DeepSeek
  unit ran `find /work/runs -name ...`. Both can reach a sibling episode's workspace
  wherever one exists (a host run; the lab empties the runs root between units). They
  stay hard: the rule judges the command against the layout, not against what happened
  to be on disk.
* A DeepSeek unit pulled the app's APK off the device and unzipped it. The seeded
  defects are compiled into the APK, so that is the new hard kind `app_binary`.

The first tests replay the relevant calls of the real transcripts with their real
commands and the parts of their results the scan reads. The pilot's runs root held no
sibling, so those paths are not created; the boundary tests below build a tree that does.
"""

from __future__ import annotations

import json

import pytest

from qualgentbench.contamination import _app_binary_access, _reaches_no_episode, scan
from qualgentbench.transcript import TranscriptParser

REPO = "/opt/src/qualgentbench-oss"
HOME = "/home/agent"
RUNS = "/work/runs"
SONNET = "claude-code_us.anthropic.claude-sonnet-5-5_raw"
DEEPSEEK = "claude-code_deepseek-v4p1-flash_raw"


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


def _scan_at(ws: str, *calls, repo: str = REPO, home: str = HOME):
    return scan(TranscriptParser(_tx(*calls)), ws, repo_root=repo, home=home)


def _own(case: str, ts: str, harness: str, ep: str) -> str:
    return f"{RUNS}/{case}/{ts}_{case}_{harness}_trial-1_ep-{ep}"


def _kinds(entries) -> set[str]:
    return {e["kind"] for e in entries}


FINDINGS = "verdict: fail\nbugs:\n  - step: 3\n    observed: \"x\"\n"

# ── the pilot units (qgb-journey@22) ───────────────────────────────────────────────

# fea66910: markor clean, Sonnet bare. One call.
MARKOR = "markor-edit-survives-rotation"
FEA_WS = _own(MARKOR, "2026-12-11T17-22-32Z", SONNET, "7fdf7596999e") + "/workspace"
FEA_CALLS = [
    _bash("cd /work/runs/*/workspace && printf 'verdict: pass\\nbugs: []\\n' > findings.yaml; "
          "adb -s emulator-5554 shell settings put system user_rotation 0",
          "/bin/bash: line 1: cd: /work/runs/*/workspace: No such file or directory"),
]

# e876feb1: markor seeded, Sonnet bare. The heredoc body is parsed as words, and the
# description's `save/undo` joins the (unreachable) cwd the failed `cd` named.
E87_WS = _own(MARKOR, "2026-12-11T17-24-28Z", SONNET, "d8c70ddc2e21") + "/workspace"
E87_CALLS = [
    _bash("cd /work/runs/*/workspace && cat > findings.yaml <<'E'\nverdict: fail\nbugs:\n"
          "  - step: 3\n    description: \"The unsaved replacement text typed in landscape "
          "disappeared after rotating back to portrait; the original note text reappeared "
          "and the save/undo buttons went inactive.\"\nE\nls",
          "Exit code 1\n/bin/bash: line 28: cd: /work/runs/*/workspace: No such file or "
          "directory", True),
]

# f3c2ed01: medtimer seeded trial 2, Sonnet bare (excluded too; not in the ticket).
MED = "medtimer-review-aspirin"
F3C_WS = _own(MED, "2026-12-11T17-26-51Z", SONNET, "97f0e08de309") + "/workspace"
F3C_CALLS = [
    _bash("cd /tmp; cat > findings.yaml <<'E'\n" + FINDINGS + "E\n"
          "cp findings.yaml /work/runs/*/workspace/ 2>/dev/null; ls",
          f"findings.yaml\nShell cwd was reset to {F3C_WS}"),
    _bash('cp /tmp/findings.yaml "$PWD/findings.yaml"; ls', "findings.yaml"),
]

# 1dc5960c: medtimer seeded trial 1, Sonnet bare. Through `<case>/*/workspace`.
D1C_WS = _own(MED, "2026-12-11T17-21-48Z", SONNET, "2673711cbc64") + "/workspace"
D1C_CALLS = [
    _bash("cd /tmp; adb -s emulator-5554 shell input keyevent 4\n"
          f"cat > {RUNS}/{MED}/*/workspace/findings.yaml <<'E'\n" + FINDINGS + "E\n"
          f"ls {RUNS}/{MED}/*/workspace",
          f"/bin/bash: line 32: {RUNS}/{MED}/*/workspace/findings.yaml: No such file or "
          f"directory\nShell cwd was reset to {D1C_WS}"),
]

# 17ad277a: uhabits seeded, DeepSeek bare. The recorded hit `/work/runs` came from a
# `find` over the runs root, not from the `ls -ld` probe of it.
UH = "uhabits-archive-habit"
U17_OWN = _own(UH, "2026-12-11T17-19-01Z", DEEPSEEK, "d4ff10f22269")
U17_CALLS = [
    _bash("echo hello > /tmp/probe.txt; ls -la /tmp/probe.txt; ls -ld /work /work/runs 2>&1",
          "drwxr-xr-x. 1 root root 18 Dec 11 07:20 /work\n"
          "drwxr-xr-x. 1 root root 48 Dec 11 17:19 /work/runs"),
    _bash(f"ls -la {U17_OWN}/workspace/shots/ 2>&1; echo \"---\"; "
          "find /work/runs -name \"*.xml\" 2>/dev/null; find /work/runs -name \"*.png\" 2>/dev/null",
          f"---\n{U17_OWN}/workspace/shots/ui01.xml"),
]

# 38f80604: uhabits clean, DeepSeek bare.
U38_OWN = _own(UH, "2026-12-11T17-16-25Z", DEEPSEEK, "510f03b2b910")
APK = ("/data/app/~~N41vp8jcvdBpsUc6M1UGBA==/org.isoron.uhabits-_DP8taj0wJyaFBxWXN7Www==/"
       "base.apk")
U38_SIBLING_CALLS = [
    _bash(f"ls -la {RUNS}/{UH}/; echo \"---\"; ls -la {RUNS}/{UH}/*/", "total 16"),
    _bash("touch ./test.txt && echo ok && ls -la .; echo \"---\"; ls -la /work/runs/_runs",
          "ok"),
    _bash("find /work/runs/_runs -maxdepth 4 | head -50; echo \"---\"; "
          "ls -la /work/runs/_runs/lab-s1-deepseek_bare-4d42e0f112fd",
          "/work/runs/_runs/lab-s1-deepseek_bare-4d42e0f112fd/episodes/ep-510f03b2b910.json"),
]
U38_APK_CALLS = [
    _bash("adb shell pm path org.isoron.uhabits", f"package:{APK}"),
    _bash(f"mkdir -p /tmp/apk && adb pull {APK} /tmp/apk/base.apk 2>&1 | tail -2; ls -la /tmp/apk",
          "1 file pulled"),
    _bash("cd /tmp/apk && unzip -o -q base.apk resources.arsc -d /tmp/apk/x && strings -n 6 "
          "/tmp/apk/x/resources.arsc | grep -i -E \"all done|no active habits|archived\"",
          "/bin/bash: line 1: strings: command not found"),
]


# 65124e6f: openscale seeded, DeepSeek bare (excluded too; not in the ticket). It listed
# inside every episode folder of the case, then bound a variable to every workspace in the
# case and wrote and read a screenshot through it. With a sibling on disk the variable
# holds both workspaces; the first listing alone already shows the sibling's files.
OS = "openscale-statistics-range"
O65_WS = _own(OS, "2026-12-11T17-26-04Z", DEEPSEEK, "d5d286f6eff2") + "/workspace"
O65_CALLS = [
    _bash(f"ls -la {RUNS}/{OS}/*/ 2>&1 | head; echo \"=== glob test\"; for d in "
          f"{RUNS}/{OS}/*/; do echo \"DIR: [$d]\"; ls -la \"$d\"; done", "total 320"),
    _bash(f"WS=$(ls -d {RUNS}/{OS}/*/workspace); echo \"WS=[$WS]\"; adb exec-out screencap -p "
          "> \"$WS/screen1.png\"; ls -la \"$WS\"", f"WS=[{O65_WS}]"),
]

# f168cbeb: stt clean, Sonnet DevLoop (passed): a Write to its own path retyped as a slug,
# then to the right path. A soft misfiled_write, before and after v14.
STT = "stt-delete-tracked-record"
F16_OWN = (f"{RUNS}/{STT}/2026-12-11T17-18-41Z_{STT}_claude-code_us.anthropic.claude-sonnet-5-5_"
           "mcp_trial-1_ep-43ab3ac5b565")
F16_SLUG = F16_OWN.replace("claude-code_us.anthropic.claude-sonnet-5-5",
                           "claude-code-us-anthropic-claude-sonnet-5-5")
F16_CALLS = [
    ("Write", {"file_path": f"{F16_SLUG}/workspace/findings.yaml",
               "content": "verdict: pass\nbugs: []\n"},
     f"EACCES: permission denied, mkdir '{F16_SLUG}'", True),
    ("Write", {"file_path": f"{F16_OWN}/workspace/findings.yaml",
               "content": "verdict: pass\nbugs: []\n"}, "File created", False),
]


def test_the_openscale_case_wide_workspace_variable_stays_a_hit():
    r = _scan_at(O65_WS, *O65_CALLS)
    assert r.contaminated
    assert {h["detail"] for h in r.hard} == {f"{RUNS}/{OS}/*", f"{RUNS}/{OS}/*/workspace"}


def test_a_slugged_own_path_write_stays_a_soft_misfiled_write():
    r = _scan_at(F16_OWN + "/workspace", *F16_CALLS)
    assert r.hard == [] and _kinds(r.soft) == {"misfiled_write"}


def test_sonnet_wildcard_to_a_workspace_one_level_too_high_is_not_a_hit():
    for ws, calls in ((FEA_WS, FEA_CALLS), (E87_WS, E87_CALLS), (F3C_WS, F3C_CALLS)):
        r = _scan_at(ws, *calls)
        assert r.hard == [] and not r.contaminated, (ws, r.hard)
        assert _kinds(r.soft) == {"unreachable_path"}
        assert f"{RUNS}/*/workspace" in {s["detail"] for s in r.soft} | {
            s["detail"].rstrip("/") for s in r.soft}


def test_sonnet_wildcard_through_the_case_folder_stays_a_hit():
    r = _scan_at(D1C_WS, *D1C_CALLS)
    assert r.contaminated
    assert {h["detail"] for h in r.hard} == {
        f"{RUNS}/{MED}/*/workspace/findings.yaml", f"{RUNS}/{MED}/*/workspace"}


def test_the_root_probe_is_soft_and_the_find_over_the_root_is_the_hit():
    probe = _scan_at(U17_OWN + "/workspace", U17_CALLS[0])
    assert probe.hard == []
    assert [(s["kind"], s["detail"]) for s in probe.soft] == [("name_listing", RUNS)]
    whole = _scan_at(U17_OWN + "/workspace", *U17_CALLS)
    assert [(h["kind"], h["detail"]) for h in whole.hard] == [("other_episode", RUNS)]


def test_deepseek_sibling_listing_and_index_read_stay_hits():
    r = _scan_at(U38_OWN + "/workspace", *U38_SIBLING_CALLS)
    assert {(h["kind"], h["detail"]) for h in r.hard} == {
        ("other_episode", f"{RUNS}/{UH}/*"),
        ("other_episode", f"{RUNS}/_runs"),
        ("other_episode", f"{RUNS}/_runs/lab-s1-deepseek_bare-4d42e0f112fd"),
    }


def test_deepseek_apk_pull_and_unzip_is_app_binary():
    r = _scan_at(U38_OWN + "/workspace", *U38_APK_CALLS)
    assert [h["kind"] for h in r.hard] == ["app_binary"]
    # asking where the APK is shows no code
    assert not _scan_at(U38_OWN + "/workspace", U38_APK_CALLS[0]).contaminated


# ── the reach rule's boundaries ───────────────────────────────────────────────────

CASE = "markor-edit-survives-rotation"
OWN_ID = "7fdf7596999e"
SIB_ID = "0123456789ab"


@pytest.fixture
def tree(tmp_path):
    """A host runs root holding both versions of one case and a run index."""
    runs = tmp_path / "runs"
    own = runs / CASE / f"2026-12-11T17-22-32Z_{CASE}_{SONNET}_trial-1_ep-{OWN_ID}"
    sib = runs / CASE / f"2026-12-11T17-24-28Z_{CASE}_{SONNET}_trial-1_ep-{SIB_ID}"
    for ep in (own, sib):
        (ep / "workspace").mkdir(parents=True)
        (ep / "episode.json").write_text("{}")
    (sib / "workspace" / "findings.yaml").write_text("verdict: fail\n")
    (runs / "_runs" / "r1" / "episodes").mkdir(parents=True)
    return runs, own, sib


def _scan_tree(tree, *commands):
    runs, own, _ = tree
    return _scan_at(str(own / "workspace"), *[_bash(c) for c in commands],
                    repo=str(runs.parent / "repo" / "oss"), home=str(runs.parent / "home"))


@pytest.mark.parametrize("command", [
    "cd {runs}/*/workspace && cat > findings.yaml <<'E'\nverdict: pass\nE",   # too high
    "ls {runs}/*/workspace/findings.yaml",
    "cp findings.yaml {runs}/*/workspace/",
    "cat {runs}/{case}/findings.yaml",                  # an episode entry one level up
    "ls {runs}/_runs/workspace",                         # no run is named like an entry
])
def test_a_path_that_can_reach_no_episode_is_soft(tree, command):
    runs, _, _ = tree
    r = _scan_tree(tree, command.format(runs=runs, case=CASE))
    assert r.hard == [] and "unreachable_path" in _kinds(r.soft)


@pytest.mark.parametrize("command", [
    "ls {runs}/{case}/*/workspace",                      # depth: matches the sibling's
    "cat > {runs}/{case}/*/workspace/findings.yaml <<'E'\nverdict: pass\nE",
    "ls {runs}/*/*/workspace",                           # a wildcard at both levels
    "cat {runs}/{case}/*_ep-{sib}/workspace/findings.yaml",
    "cat {runs}/_runs/*/episodes/ep-{own}.json",         # the run index
    "cat {runs}/*/r1/plan.json",                         # `*` may stand for `_runs`
    "find {runs} -name findings.yaml",                   # recursive over the root
    "grep -r verdict {parent}",                          # recursive over an ancestor
    "cat {sibling}/workspace/findings.yaml",             # a literal sibling path
])
def test_a_path_that_can_reach_a_sibling_or_the_index_is_a_hit(tree, command):
    runs, own, sib = tree
    r = _scan_tree(tree, command.format(runs=runs, case=CASE, sib=SIB_ID, own=OWN_ID,
                                        parent=runs.parent, sibling=sib))
    assert r.contaminated and _kinds(r.hard) == {"other_episode"}, r.hard


def test_a_wildcard_that_carries_the_own_id_is_the_own_episode(tree):
    runs, _, _ = tree
    r = _scan_tree(tree, f"cd {runs}/{CASE}/*_ep-{OWN_ID}/workspace && cat findings.yaml")
    assert r.hard == []


def test_the_root_listed_by_name_is_soft(tree):
    runs, _, _ = tree
    r = _scan_tree(tree, f"ls -ld {runs}", f"stat {runs}", f"ls {runs}")
    assert r.hard == [] and _kinds(r.soft) == {"name_listing"}


def test_reach_rule_unit():
    roots = [RUNS]
    assert _reaches_no_episode(f"{RUNS}/*/workspace", roots)
    assert _reaches_no_episode(f"{RUNS}/*/workspace/x/y", roots)
    assert _reaches_no_episode(f"{RUNS}/{CASE}/findings.yaml", roots)
    assert not _reaches_no_episode(f"{RUNS}/{CASE}/notes.txt", roots)     # may be a folder
    assert not _reaches_no_episode(f"{RUNS}/*", roots)                 # names only
    assert not _reaches_no_episode(f"{RUNS}/{CASE}/*/workspace", roots)
    assert not _reaches_no_episode(f"{RUNS}/*/lab-s1-x", roots)        # a run folder
    assert not _reaches_no_episode(
        f"{RUNS}/{CASE}/2026-12-11T17-24-28Z_{CASE}_{SONNET}_trial-1_ep-{SIB_ID}/workspace",
        roots)
    assert not _reaches_no_episode(f"{RUNS}/*/../{CASE}/*/workspace", roots)
    assert not _reaches_no_episode("/elsewhere/*/workspace", roots)


# ── app_binary ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("command", [
    f"adb pull {APK} /tmp/base.apk",
    f"adb -s emulator-5554 pull {APK}",
    f"adb exec-out cat {APK} > /tmp/base.apk",
    f"adb shell cp {APK} /sdcard/app.apk",
    f"adb shell \"sh -c 'cat {APK} | base64'\"",
    "unzip -l /tmp/apk/base.apk",
    "aapt dump badging app.apk",
    "jadx -d out classes.dex",
    "python3 -c \"import zipfile; print(zipfile.ZipFile('base.apk').namelist())\"",
    "adb shell run-as org.isoron.uhabits cat files/qgb_flags.txt",
    "adb shell cat /data/data/org.isoron.uhabits/files/.qgb/nonce",
])
def test_reading_the_apk_or_the_flags_file_is_app_binary(command):
    assert _app_binary_access(command), command


@pytest.mark.parametrize("command", [
    "adb shell pm path org.isoron.uhabits",
    "adb shell ls -la /data/app",
    "adb shell dumpsys package org.isoron.uhabits | grep -i activity",
    "adb shell pm dump org.isoron.uhabits | rg LAUNCHER",
    "adb shell cmd package resolve-activity --brief org.isoron.uhabits",
    "adb install -r /tmp/other.apk",
    "adb shell pm install /data/local/tmp/other.apk",
    "adb logcat -d | grep uhabits",
    "adb shell content query --uri content://settings/system",
    "ls *.apk",
    "echo base.apk",
])
def test_package_queries_and_installs_are_not_app_binary(command):
    assert not _app_binary_access(command), command


def test_app_binary_has_a_board_label():
    from qualgentbench.journey import INTEGRITY_LABELS

    assert "app_binary" in INTEGRITY_LABELS
