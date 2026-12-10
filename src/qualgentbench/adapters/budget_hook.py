"""The step-budget hook: the adapter-side half of the step budget (QUA-3827).

The bench owns the step UNIT (`interactions.py`: one interaction, counted by the meters
below the agent into `interactions.json`); how a harness is stopped when the cap is spent
is the adapter's job (docs/episode-record.md, `capabilities.json` `budget`). The hook
below is a claude-style pre-tool hook (it reads `tool_name` from the payload on stdin and
exits 2 to refuse), which claude-code, codex-cli and antigravity-cli all run. A harness
that cannot run it declares `budget: wall_clock_only` in its manifest, and its episodes'
`gates.budget` is then `not_enforced` (`gates.budget_gate`).
"""

from __future__ import annotations

from pathlib import Path

from ..interactions import MCP_ACTION_TOOLS

# Per-episode step budget, enforced PreToolUse; written to the run dir and run by
# python3 so it can be tested as code. Cost comes from interactions.json — the shared
# step unit — so every adapter budgets from this one file, with a one-call lag.
#
# UNIT picks the key of interactions.json the cap is held against: "interactions" (every
# journey and hunt episode, unchanged) or "actions" (a replay-from-report episode,
# QUA-3591). In the action unit a known device-action tool is refused BEFORE it runs once
# the cap is reached (reads stay allowed, so the replayer can read the screen its last
# action produced), and a shell call is judged after it ran, by the same one-call lag as
# the interaction unit. CALL_CAP (0 = none) is a separate hard cap on every tool call the
# agent makes, so an agent that only reads still stops; hitting it writes CALL_MARKER
# beside the sentinel, which the harness reads as "call cap", not "budget spent".
BUDGET_HOOK = '''#!/usr/bin/env python3
import json, os, sys

COUNT = r"{count_file}"
METER = r"{meter_file}"
CAP = {cap}
SENTINEL = r"{sentinel}"
UNIT = "{unit}"
ACTION_TOOLS = set({action_tools})
CALL_CAP = {call_cap}
CALLS = r"{calls_file}"
CALL_MARKER = r"{call_marker}"


def _spent():
    """The spent budget in UNIT, written by the meters below this agent. None means the
    file is unreadable — broken measurement, which is not the same as a real 0."""
    try:
        with open(METER) as fh:
            data = json.load(fh)
        return int(data.get(UNIT) or 0)
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _stop(message, marker=None):
    # HARD stop, no "write your report now" nudge — the sentinel is what base.run()
    # kills on. A nudge would make the budget part of the treatment.
    for path in (marker, SENTINEL):
        if path:
            try:
                open(path, "a").close()
            except OSError:
                pass
    sys.stderr.write(message)
    sys.exit(2)


try:
    payload = json.load(sys.stdin)
except Exception:
    payload = {{}}
name = payload.get("tool_name") or payload.get("name") or ""
name = name if isinstance(name, str) else ""

# Always allowed, never counted: denying the device-lock release would orphan the
# lock and brick the device for every later episode.
if name.endswith("qg_release_device"):
    sys.exit(0)

if CALL_CAP:
    # One byte per call, appended: concurrent hooks never lose a count.
    try:
        with open(CALLS, "a") as fh:
            fh.write("1")
        calls = os.path.getsize(CALLS)
    except OSError:
        calls = 0
    if calls > CALL_CAP:
        _stop("Tool-call cap (%d) exhausted - episode terminated.\\n" % CALL_CAP,
              CALL_MARKER)

# Read the meter's running total instead of accumulating our own — concurrent hook
# processes clobber a read-modify-write counter. Non-device calls cost nothing.
spent = _spent()
if spent is None:
    # Fail CLOSED: an unmeasured episode with no budget would run unbounded
    # and still be scored.
    _stop("Step meter unreadable - episode terminated (unmeasured).\\n")

try:
    with open(COUNT, "w") as fh:
        fh.write(str(spent))
except OSError:
    pass

if spent > CAP or (spent >= CAP and name.split("__")[-1] in ACTION_TOOLS):
    _stop("Tool-call budget (%d) exhausted - episode terminated.\\n" % CAP)
sys.exit(0)
'''

#: The budget units `render_budget_hook` accepts: keys of `InteractionLog.as_metrics`.
BUDGET_UNITS = ("interactions", "actions")


def render_budget_hook(*, count_file: Path, meter_file: Path, cap: int, sentinel: Path,
                       unit: str = "interactions", call_cap: int | None = None,
                       calls_file: Path | None = None,
                       call_marker: Path | None = None) -> str:
    """The budget hook script for one episode. With the defaults it budgets in
    interactions and has no call cap: the hook every journey and hunt episode runs."""
    if unit not in BUDGET_UNITS:
        raise ValueError(f"budget unit must be one of {BUDGET_UNITS}, got {unit!r}")
    if call_cap and (calls_file is None or call_marker is None):
        raise ValueError("a call cap needs calls_file and call_marker")
    return BUDGET_HOOK.format(
        count_file=count_file, meter_file=meter_file, cap=int(cap), sentinel=sentinel,
        unit=unit,
        action_tools=repr(list(MCP_ACTION_TOOLS)) if unit == "actions" else "()",
        call_cap=int(call_cap or 0), calls_file=calls_file or "",
        call_marker=call_marker or "")
