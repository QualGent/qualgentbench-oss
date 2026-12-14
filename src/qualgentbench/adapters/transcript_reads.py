"""The journey scorer's transcript readers from before QUA-3826, kept for the readers
that are not scoring.

Until QUA-3826 `journey.journey_verdict` read device text straight off the agent
transcript with the functions below. The scorer now reads the episode record
(`journey.score_record`), and every rule these readers apply (the refusal envelope, the
lines a harness writes into a tool result, a screen read that carries no screen, the
device tool's truncation flag) has ONE definition, in the translators
(`adapters.translate`), which these readers call. What still reads a transcript this way:
report quality's replay grounding (`quality_replay`), the CreateBench runner, and the
tests that hold the translators equal to these readers
(`tests/test_adapter_translators.py`). No scoring module may import this one
(`tests/test_scorer_boundary.py`).
"""

from __future__ import annotations

import re

from ..journey import _device_text
from ..transcript import TranscriptParser
from . import translate as _tr

#: The RESULT line an agent may end on (a verdict only).
_RESULT_RE = re.compile(r"RESULT:\s*verdict\s*=\s*(?P<v>pass|fail)", re.I)


def _report_tool_call(parser: TranscriptParser) -> tuple[dict | None, dict]:
    """The report the server ACCEPTED last, and what the channel saw. A refused call
    (DevLoop refuses FAIL without `code_investigation`, BLOCKED without
    `blocker_investigation`) is not a report — DevLoop's own rule too: "rejected
    reports do not unlock release". The last accepted call wins, as a rewritten
    findings file does."""
    calls = parser.report_tool_calls()
    accepted = [e for e in calls if not e.is_error]
    info = {"calls": len(calls), "refused": len(calls) - len(accepted), "used": False}
    return (accepted[-1].input if accepted else None), info


# A REFUSED MCP call's reply (QUA-2819). The server answered with an error instead of
# doing the work, and the refusals on the scored DevLoop surface repeat the caller's own
# arguments (src/devloop_mcp on the QUA-2810 epic branch, inventoried for QUA-2819):
#
#   * a DevLoop tool error, which FastMCP wraps as `Error executing tool <name>: …` —
#     `Element '<element_text>' not found. Visible: …` (tap_and_observe), `Unknown match
#     '<match>'` / `Unknown condition '<condition>'` (await_element), `Unknown format
#     '<format>'` (native_hierarchy), `Unknown view '<view>'` (react profiler), `Install
#     failed: adb: failed to stat <app_path>…` (setup_app), `adb … failed: adb: device
#     '<device>' not found` (ANY tool given a made-up device);
#   * pydantic's argument validation, which FastMCP runs before the tool and wraps the
#     same way — `1 validation error for mobile_tapArguments … input_value='<x>'`, for a
#     mistyped argument of ANY tool; a missing one prints the whole argument dict;
#   * the low-level server's own `Input validation error: '<x>' is not of type …`
#     (servers that validate against the JSON schema) and `Unknown tool: <name>`, and a
#     client's rendering of a JSON-RPC error (`MCP error -32602: …`).
#
# So an agent could hand a brief noun to a READ tool as an argument and quote the
# refusal as a sighting — `Element 'Alice' not found` earned the blocking bug on
# contacts-delete~seeded with Alice never on screen. A read cannot be marked `echo`
# (its successful answer IS the screen), so the rule sits here, on the reply's shape:
# a refused call's reply is not device evidence at all. The whole reply goes, not just
# the argument: the argument does not come back verbatim — pydantic truncates a long
# `input_value` in the MIDDLE (`'Alice Smith deleted and ...aviour'`), setup_app cuts
# adb's message at 200 characters, a missing field prints the argument dict's repr —
# so no exact-string strip can be complete, and a partial echo still carries a prefix.
# What the envelope costs an honest agent is only DevLoop's `Visible: '<label>', …`
# list in a not-found error, which it also gets from any screen read; over the six
# reference runs (408 episodes, 8 refused replies) no report's grounding and no
# witness moved. A SUCCESSFUL reply is kept whole: DevLoop's success replies name the
# element they MATCHED on the device (`"tapped": "<label from the hierarchy>"`), never
# the query, so the 1,900-odd success replies in those runs that repeat an argument
# repeat it because the screen shows it. The bare arm is untouched: its results are
# shell output, never this envelope. Both transcript formats carry the same text (claude
# `is_error` and codex `status: failed` keep the server's content), so the match is on
# the text alone and the two agents score alike (tests/test_argument_echo.py).
_REFUSED_REPLY_RE = _tr._REFUSED_REPLY_RE


def _refused_reply(reply: str) -> bool:
    """Is this MCP reply a refusal — the server's error envelope instead of an answer?
    Such a reply repeats the call's own arguments and is never device evidence
    (`_REFUSED_REPLY_RE` has the inventory)."""
    return _tr.refused_reply(reply or "")


# ── text the HARNESS wrote into a tool result (QUA-3605) ────────────────────────────
# A tool result reaches the scorer as text, and some of that text never came off the
# device: the agent harness, its hooks and the host's own adb client write lines of their
# own into it. Three of them name the EPISODE DIRECTORY, which holds the case id, the
# agent and the model (`<runs>/<case>/<stamp>_<case>_<agent>_<model>_<arm>_trial-N_ep-…`),
# so a report quote equal to a piece of that path — a word of the case id, or `work` out
# of `…-workspace` — was `grounded`, and where that word is an `echo_texts` string it
# earned the blocking bug with the app never looked at. The same lines reached the screen
# witness and the present-oracle evidence. `_harness_free` removes them before any journey
# matcher reads a device result. The inventory, each shape taken from saved transcripts
# (1,023 of them: both agents, both arms), matched on the lower-cased payload:
#
#   * `[Image: source: <path>]`, also `[Image: source: <path>, original WxH, displayed at
#     WxH. Multiply coordinates by N to map to original image.]` — written by claude-code
#     beside every image an MCP tool returns (a text block of its own, between the image
#     and the tool's text). Every screenshot of every claude-code MCP episode has one.
#     codex records nothing there, so the two agents' grounding text differed by it. Only
#     an ABSOLUTE path is matched, and never one that is a whole JSON string value: a
#     label the app drew (`"text": "[Image: source: …]"`, `click on [image] to add`) stays.
#   * `PreToolUse:<tool> hook error: [<episode>/hooks/…]: …` — the harness's report that
#     a hook (the step budget's) refused the call. The call never reached the device, so
#     the WHOLE reply goes, as a refused MCP call's does (`_refused_reply`).
#   * `Shell cwd was reset to <episode>/workspace` — claude-code's Bash tool, appended to
#     a command's output on the bare arm.
#   * `(Bash completed with no output)` — the same tool's stand-in for empty output. It
#     names no path; it is here because the device said nothing and this says something.
#   * `<date> <time> <pid> <tid> <L> adb : …` — the HOST adb client's own log line (tag
#     exactly `adb`; the device's daemon logs as `adbd`), seen as `adb_utils.cpp:316 cannot
#     mkdir '<episode>/…/.android'`. Bare arm only: it is the client's stderr in the
#     shell output, never something a device printed.
#
# The last three are whole LINES of shell output and are dropped on the bare arm only (an
# MCP result is never shell output). Deliberately NOT here, because the device tool wrote
# them about the device and they name nothing of the episode: DevLoop's guidance text
# (`Next: call mobile_observe_screen …`, `next_action`, `hint`), its `APP EVENT […]: <pkg>
# crashed … (<exception>)` notice, and adb's own status lines (`UI hierchary dumped to:`,
# `1 file pulled`), which `_STATUS_ONLY_RE` already keeps from counting as a screen.
_IMAGE_SOURCE_LINE_RE = _tr._IMAGE_SOURCE_LINE_RE
_HOOK_REFUSAL_RE = _tr._HOOK_REFUSAL_RE
_SHELL_HARNESS_LINE_RE = _tr._SHELL_HARNESS_LINE_RE


def _harness_free(payload: str, tooling: str = "mcp") -> str:
    """A device RESULT (lower-cased, as `bugs._ordered_stream` hands it over) without the
    lines the agent harness, a hook or the host adb client wrote into it — the inventory
    is above. What is left is what the device tool answered; "" when nothing is."""
    return _tr.strip_harness_lines(payload, tooling)[0]


def _device_texts(transcript: str, tooling: str, *, results_only: bool = False) -> list[str]:
    """Device payloads in transcript order, normalised for matching (`_device_text`:
    lower-cased, whitespace runs folded like the needle). By default both what the agent
    sent to a device tool and what came back; `results_only` keeps what the DEVICE
    answered — what report grounding reads, because a quote must be read off the device,
    not typed into it.

    `results_only` also drops the reply of every MCP tool whose answer is its own
    argument handed back (`interactions.McpRule.echo`: text entry — DevLoop answers
    `mobile_type_text` with `Set focused field to: '<text>'`). Such a reply is the typed
    argument in another envelope, so an agent could type a string and quote the
    acknowledgement as a sighting (QUA-2805); the bare arm's `input text` answers
    nothing. The reply is paired with its own call the way `_observation_texts` pairs a
    read: on the MCP arm a call enters the stream directly before its result. And it
    drops every REFUSED call's reply, whatever the tool (`_refused_reply`, QUA-2819): an
    error repeats the call's arguments on read tools too, where the table cannot help.

    In BOTH forms a result is read without the lines the harness wrote into it
    (`_harness_free`, QUA-3605: the screenshot's `[Image: source: <episode path>]` line
    and its kind), and a result that was nothing else is not device text at all."""
    from ..bugs import _ordered_stream
    from ..interactions import mcp_echoes_argument
    out: list[str] = []
    last_call: str | None = None
    for kind, p in _ordered_stream(transcript, tooling, split_calls=results_only):
        if kind == "device_call":
            last_call = p
        elif kind == "device":
            echo = (results_only and tooling != "raw"
                    and (mcp_echoes_argument((last_call or "").split(" ", 1)[0])
                         or _refused_reply(p)))
            last_call = None
            shown = _harness_free(p, tooling)
            if not echo and (shown or not p.strip()):
                out.append(_device_text(shown))
    return out


# What makes a device result a SCREEN READ. MCP: the tool table's `reads`
# (interactions.MCP_TOOL_RULES) — a whole-screen read or a targeted query such as
# `mobile_await_element`. Raw adb: the hierarchy dump and reading it back.
def _mcp_call_reads(call: str, screen_only: bool) -> bool:
    """Is this MCP call (`<tool name> <json args>`, as `_ordered_stream` records it) a
    read of the app? Looked up by the NAME, never by a substring of the whole payload —
    an argument that merely mentions an observe tool must not make a tap a read.
    ``screen_only`` keeps whole-screen reads only, the MCP twin of
    `_RAW_SCREEN_READ_RE`: a targeted query's empty answer (a wait that timed out, a
    hit test on blank space) never carried the screen."""
    from ..interactions import SCREEN, mcp_reads
    reads = mcp_reads(call.split(" ", 1)[0])
    return reads == SCREEN if screen_only else reads is not None


_RAW_OBSERVE_RE = _tr._RAW_OBSERVE_RE


def _observation_texts(transcript: str, tooling: str, *, screen_only: bool = False,
                       fold: bool = True) -> list[str]:
    """Device RESULTS that answered a screen read, in order, normalised for matching
    (`_device_text`). A tap's "ok" is a device result but not an observation: an agent
    that only ever gets acknowledgements back has not read any screen as text, and a
    witness cannot be held against it.

    ``screen_only`` narrows both arms to the reads that return the SCREEN (raw:
    `_RAW_SCREEN_READ_RE`; MCP: tools whose `reads` is SCREEN) rather than every read
    — used to decide whether an agent keeps the screenshot-only exemption, never to
    decide a match. ``fold=False`` returns the payloads with their line structure
    intact (lower-cased only) for that same decision: `_witness_capable` judges an MCP
    result line by line, and folding newlines would merge a status line into the
    content after it. Nothing that MATCHES a needle may read the unfolded form.

    A REFUSED read is not an observation (`_refused_reply`, QUA-2819): the screen
    witness is held to the same rule as report grounding, or a witness string handed to
    `mobile_tap_and_observe` as its target would witness itself through `Element
    '<witness>' not found`.
    """
    from ..bugs import _ordered_stream
    raw_re = _RAW_SCREEN_READ_RE if screen_only else _RAW_OBSERVE_RE
    out: list[str] = []
    last_call: str | None = None
    for kind, payload in _ordered_stream(transcript, tooling, split_calls=True):
        if kind == "device_call":
            last_call = payload
        elif kind == "device":
            call = last_call or ""
            observed = (_mcp_call_reads(call, screen_only) and not _refused_reply(payload)
                        if tooling != "raw" else bool(raw_re.search(call)))
            # Harness-written lines are not the screen (`_harness_free`, QUA-3605): a read
            # that came back as an image and the harness's line about it carried no text.
            payload = _harness_free(payload, tooling)
            if observed and payload.strip():
                out.append(_device_text(payload) if fold else payload)
            last_call = None
    return out


# Device text that is only a STATUS LINE — a shell exit code, a kill notice, a dump's
# "wrote it to this path" confirmation, a tool's own error. None of it is screen
# content, so none of it could ever have contained a witness.
#
# This is not a corner case, it is the ordinary answer of the path the brief used to
# name (QUA-2715): `adb shell uiautomator dump` writes the hierarchy to a FILE and
# answers with the confirmation line ALONE even when it fully succeeds — the content
# arrives later, from a separate `cat`. When the platform kills it instead, the answer
# is `exit=137` or `Killed`. Both shapes are observation RESULTS by
# `_RAW_OBSERVE_RE`, so before this predicate either one made `screen_texts`
# non-empty and disqualified an agent from the screenshot-only exemption below —
# scoring a correct episode `completed: false` for the shape of its tooling rather
# than for anything it did or failed to do. Measured on run 20260917-004716-9e69:
# 8 of 8 dumps killed, every real screen read taken as an image, verdict right,
# oracle satisfied, completion False.
_STATUS_ONLY_RE = _tr._STATUS_ONLY_RE

# Of the commands `_RAW_OBSERVE_RE` counts as observations, only these two return the
# SCREEN. `dumpsys window` / `dumpsys activity` answer which window has focus — real
# device text, genuinely useful to an agent, and structurally incapable of carrying a
# witness, because a witness is a string the app DREW. Run 20260917-021029-67f4 turned
# on this distinction: a lone `mCurrentFocus=Window{… org.fossify.calendar…}` line was
# the only "content" in the episode, and it cost a correct clean arm its exemption.
_RAW_SCREEN_READ_RE = _tr._RAW_SCREEN_READ_RE


# On the RAW arm a screen only ever comes back as a uiautomator hierarchy, which is
# XML: every string the app DREW arrives as a `text=` or `content-desc=` attribute.
# So "did this result carry a screen?" has an exact answer there, and it is the one
# thing a status-line blacklist could never get right — the agent in run
# 20260917-021029-67f4 CHAINED its reads (`uiautomator dump && dumpsys window`), so a
# single result mixed `exit code 137`, a `mCurrentFocus=` line and a bare `---`
# separator. Blacklisting is whack-a-mole against an agent's shell habits; asking for
# the attribute that a drawn string must travel in is not.
_HIERARCHY_ATTR_RE = _tr._HIERARCHY_ATTR_RE


def _witness_capable(text: str, tooling: str = "mcp") -> bool:
    """Could this device result have carried a witness string at all?

    RAW arm: only a hierarchy dump can carry a drawn string, so require the XML
    attribute one would travel in. MCP arm: the observe tools return screen text
    directly, so anything that is not a bare status line counts.

    Deliberately one-sided: the predicate only decides whether an agent KEEPS the
    benefit of the doubt, so a false True merely scores the witness as before.
    """
    return _tr.carries_screen(text, tooling)


# A screen read the DEVICE TOOL cut short: DevLoop's element list stops at a fixed count
# and says so at the top level of its JSON answer (`"truncated": true, "total_elements":
# N`). The keys are read off the parsed top-level object, never searched for in the text,
# so a drawn string that merely spells them (escaped inside an element's `text`) is not a
# truncation.
def _read_truncated(payload: str) -> bool:
    return _tr.read_truncated(payload)


def _final_reads_truncated(transcript: str, tooling: str) -> bool:
    """Was every screen read of the episode's FINAL state cut short by the tool itself?

    The final state is what the device showed after the agent's last state-changing
    device call (any MCP tool the table charges a step other than `observe`; an unknown
    tool counts as one). Its screen reads are that call's own read
    (`mobile_tap_and_observe`) and every whole-screen read after it. True only when
    there is at least one such read and EVERY one of them answered with the tool's own
    truncation flag (`_read_truncated`) — the device withheld part of the screen each
    time the agent looked at the outcome, so a witness missing from the text is not
    evidence that it was missing from the screen (QUA-3733: markor-todo-set-priority
    on DevLoop, the soft keyboard's 50-odd keys listed first and the editor holding the
    witness among the 22 elements cut). A refused read is not a read. The bare arm has
    no truncation flag (a hierarchy dump is whole), so this is MCP-only."""
    if tooling == "raw":
        return False
    from ..bugs import _ordered_stream
    from ..interactions import MCP_TOOL_RULES, OBSERVE, SCREEN, mcp_reads
    tail: list[bool] = []
    last_call = ""
    for kind, payload in _ordered_stream(transcript, tooling, split_calls=True):
        if kind == "device_call":
            last_call = payload.split(" ", 1)[0]
            rule = MCP_TOOL_RULES.get(last_call)
            if rule is None or any(s != OBSERVE for s in rule.steps):
                tail = []
        elif kind == "device":
            if mcp_reads(last_call) == SCREEN and not _refused_reply(payload):
                shown = _harness_free(payload, tooling)
                if shown.strip():
                    tail.append(_read_truncated(shown))
            last_call = ""
    return bool(tail) and all(tail)


def _last_findings_write(transcript: str, tooling: str) -> str:
    from ..bugs import _ordered_stream
    body = ""
    for kind, p in _ordered_stream(transcript, tooling):
        if kind == "findings":
            body = p
    return body
