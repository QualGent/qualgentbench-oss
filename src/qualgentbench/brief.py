"""The agent's assignment, in the parts that are shared across modes and arms.

Both briefs — hunt (`episode_runner._ablation_instruction`) and journey
(`journey.brief`) — are byte-identical across arms except for ONE paragraph, the
tooling note. It lived inline in both, in two copies that happened to agree; it lives
here so there is one text to change and one version to stamp.
"""

from __future__ import annotations

from .submission import FILENAME as REPORT_FILE

# Bumped when the text below changes what the brief AFFORDS the agent — i.e. when
# episodes from either side of the change stop being directly comparable. Stamped
# into every result.json (`provenance.brief_version`) and into plan.json's
# environment fingerprint, so a board can tell which regime an episode belongs to and
# a resume across the change is refused rather than silently blended.
#
#   1  "Use the tools available in your environment to operate the device (for
#      example the `adb` command line)." and nothing more. Every journey episode on
#      disk before 2026-09-16 — all 70 codex-cli ones — ran under this.
#
#   2  (QUA-2715) named the hierarchy-inspection path explicitly. WITHDRAWN on
#      2026-09-17 after one run, before any board used it. The text named exactly one
#      invocation — `adb shell uiautomator dump` writing `/sdcard/window_dump.xml`,
#      read back with `cat` — and on run 20260917-004716-9e69 that form was SIGKILLed
#      (`exit=137`) on 8 of 8 attempts across both arms of `cal-switch-back-to-list`
#      on emulator-5556. The agent obeyed the brief literally, never tried another
#      form, paid four metered observations per episode for the failures, and fell
#      back to screenshots anyway.
#
#      The 70 codex episodes on disk say why, and correct the premise v2 was written
#      on. Codex uses the hierarchy path heavily and successfully — 374 invocations
#      with an exit code, 339 of them exit 0 (90.6%) — so there was no
#      "tool-discovery gap" to close. But it uses BOTH forms, and they are not equally
#      reliable: `exec-out uiautomator dump /dev/tty` is 85/86 (98.8%), while the
#      `shell` → file form v2 named is 254/288 (88%) with all 22 of the corpus's
#      exit-137s in it. v2 therefore recommended the weaker of the two invocations and
#      never mentioned the stronger one.
#
#      Reverted to v1's text rather than re-worded, so this trial stays directly
#      comparable with those 70 episodes — worth more than a tidy version number. A
#      future note that names `exec-out … /dev/tty` would be a fresh version and needs
#      its own derivation; do not revive this one.
#
#   3  (QUA-2777) the JOURNEY brief's MCP-arm note gains one sentence: `findings.yaml` is the report
#      of record, and a structured result tool the server offers is optional and does
#      not replace it. The bare arm's note is v1's, byte-for-byte. Why: DevLoop-MCP's
#      own server instructions tell the agent to END every run with its
#      `mobile_report_result` tool (and to file bugs through QualGent's bug tools),
#      while the brief's contract is `findings.yaml` + a `RESULT:` line — two prompt
#      authorities with conflicting completion steps, and a DevLoop agent obeying its
#      server's instructions could leave the scorer with nothing to read. The scorer now
#      also reads that tool as the lowest-precedence report source (`journey.
#      report_from_tool`), so an agent that uses it is not lost; the sentence says which
#      one wins. It names no tool, per the rule below. The hunt brief is out of that
#      ticket's scope and is unchanged on both arms, as is the journey bare arm; the
#      version is the regime of the whole run, so a board still keeps v1 and v3 apart
#      rather than guessing per mode and arm which text an episode actually got.
#
#   4  (QUA-3725) the JOURNEY brief's report section, on BOTH arms, asks for an optional
#      `repro_steps:` list on each bug: the clean path another person follows to see
#      the problem, actions and checks only, every entry opening with its verb, no
#      numbering, retry notes, verdicts or outcome sentences (the reproduction-steps
#      guidance DevLoop's result tool carries, QUA-3609, in the brief's own words and
#      naming no tool). Why: under v3 `findings.yaml` is the report of record and a
#      findings entry had no step list, so every journey report reached report-quality
#      G3 with no steps and failed it, on both arms. The text is in the shared report
#      section, not the tooling note, so the arms still differ by the note alone; the
#      tooling notes are v3's byte-for-byte. The hunt brief is unchanged. The scorer
#      keeps the list on the report (`journey.BugReport.repro_steps`) and reads nothing
#      else from it: a step list never matches, grounds or voids anything.
#
#   5  (QUA-3833, benchmark freeze plan section 4.2, option B as an optional field) the
#      JOURNEY brief's report section, on BOTH arms, asks for an optional `symptom:` per
#      bug from a fixed list (crash, wrong_value, missing_item, unchanged_value,
#      extra_item, other; `journey.SYMPTOM_CLASSES`) and an optional `location:` (where
#      on the screen, given with a symptom). The tooling notes stay v3's and the hunt
#      brief is unchanged. The scorer reads the pair in one route, after the quote
#      routes and before the symptom vocabulary (`journey._structured_match`); a report
#      without them is scored on its text exactly as before, so brief-4 episodes rescore
#      unchanged. Boards key on the version (`view` set key `b5`), so brief-4 and brief-5
#      results are never ranked together.
#
#   6  (QUA-3888) the JOURNEY brief's report section, on BOTH arms, names the absolute
#      working directory and the findings file's full path (`journey.brief`'s
#      `workspace`, the agent process's cwd, which is also the folder the harness reads
#      `findings.yaml` from), and asks the agent to use that exact path and not to list
#      or search the folders above it. Why: v5 said only "in your working directory"; in
#      pilot wave 1 bare-arm agents that had `cd`-ed to `/tmp` looked for their workspace
#      with `cd /work/runs/*/workspace`, `ls` and `find` under the runs folder, and the
#      contamination gate (scorer 14, unchanged) excluded those episodes. The path is the
#      cwd, so it adds no information: it names the case, agent, model, arm, trial and an
#      opaque episode id, never the build (`episode_runner.agent_visible_task_id`). The
#      tooling notes and the hunt brief are unchanged. Set key `b6`.
#
#   7  (QUA-3891) the same sentences name the workspace through an environment variable,
#      `$QGB_WORKSPACE` (`WORKSPACE_ENV`, exported by `run_episode` to every agent process
#      on both arms, value = the cwd), print the full path once, allow scratch files in
#      the workspace or `/tmp`, give the way back (`cd "$QGB_WORKSPACE"`, the report as
#      "$QGB_WORKSPACE/findings.yaml") and forbid listing or wildcards above the
#      workspace. Why: on qgb-journey@23
#      (brief 6) Sonnet 5.5's bare arm still re-entered its workspace with `cd
#      /work/runs/<case>/*/workspace` in most Bash calls, from its first call on (two of
#      its first eleven units voided `other_episode`: the pattern also matches the other
#      build's workspace of the case; 5 of 40 Sonnet bare units globbed, 4 were voided).
#      Sonnet starts almost every Bash call with `cd /tmp;` to keep scratch files out of
#      the workspace, and to get back to write the report it globs the 150-character
#      path (with a Bedrock model id in it) instead of typing it; its Read calls copy the
#      path exactly. A short absolute name and an explicit way back remove the
#      reason; the contamination scan resolves the variable to the own workspace
#      (scorer 15). The tooling notes and the hunt brief are unchanged. Set key `b7`.
BRIEF_VERSION = 7

#: The environment variable every agent process gets, holding its own workspace (the cwd
#: it starts in and the folder the harness reads `findings.yaml` from). The contamination
#: scan (`contamination._VAR_REF`) resolves the same name.
WORKSPACE_ENV = "QGB_WORKSPACE"

# The bare arm's note. Agent-neutral by construction: it names adb commands, never an
# agent, and it says nothing about the app under test, the route or what might be
# wrong with either. Keep it that way — anything app-specific here is a hint, and
# anything agent-specific makes the arms measure different things.
#
# This is v1's text, restored byte-for-byte (see BRIEF_VERSION above for why v2 was
# withdrawn). It says nothing about HOW to read a screen: `screencap` and
# `uiautomator dump` both classify as one `observe` (`interactions._ADB_RULES`) and
# neither is on `adb_meter.deny_reason`'s list, so the choice costs the agent nothing
# either way and the benchmark does not steer it.
_RAW_NOTE = (
    "Use the tools available in your environment to operate the device "
    "(for example the `adb` command line)."
)

# The MCP arm's note. Mechanics only, no verification guidance — the raw arm gets
# none, and coaching one arm to check its work breaks the ablation. It names no tools
# on purpose: their schemas reach the agent through the server, so listing them here
# would duplicate the handshake rather than add anything.
# The standalone server has no device-lock tools, so every call carries the device.
# v3 (QUA-2777) adds a second sentence ON THE JOURNEY BRIEF ONLY: which report the
# benchmark reads when the server offers its own result tool. Agent-neutral and
# tool-neutral — "a structured result tool" describes any server's, and naming DevLoop's
# would coach one server's users. `{report_file}` is `submission.FILENAME`, the file the
# journey brief describes below. The hunt brief is out of QUA-2777's scope and keeps the
# v1 note byte-for-byte (`tests/test_submission.py` holds its report text arm-identical).
_MCP_NOTE = (
    "MCP tools are available for device control. Every tool takes the "
    'device as its first argument — always pass device="{device_serial}".'
)
_REPORT_OF_RECORD = (
    " The `{report_file}` file described below is the report of record: a structured "
    "result tool the server may offer is optional and does not replace it."
)


def tooling_note(tooling: str, device_serial: str, *, report_of_record: bool = False) -> str:
    """The one paragraph a brief differs by between arms.

    ``tooling`` is the arm as the specs spell it: ``"raw"`` for the bare agent
    driving adb, anything else for the MCP arm. ``report_of_record`` (the journey
    brief, v3) appends the sentence that names `findings.yaml` as the report the
    benchmark reads over any server-side result tool; the bare arm has no server, so it
    never gets it.
    """
    if tooling == "raw":
        return _RAW_NOTE
    note = _MCP_NOTE.format(device_serial=device_serial)
    if report_of_record:
        note += _REPORT_OF_RECORD.format(report_file=REPORT_FILE)
    return note
