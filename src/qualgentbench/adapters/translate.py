"""Per-adapter translators: an agent transcript to the episode record (QUA-3825).

docs/episode-record.md is the contract. A translator writes the adapter's half of a
record folder: `events.jsonl`, `report.json`, `usage.json` and `files/`; the adapter
writes `capabilities.json` from its manifest (`HarnessManifest`). The bench writes
`episode.json` and `device_facts.json` (`qualgentbench.episode_record_writer`).

Two translators, one per transcript format:

* `ClaudeStreamTranslator`: Claude Code stream-json. claude-code writes it, and the
  antigravity-cli and native adapters translate their own output into it.
* `CodexJsonTranslator`: `codex exec --json`.

Both read the transcript into one list of `_Call`s (a tool call, its answer, in the
order the answers arrived) and agent messages; `_events` then turns that list into
typed events with the same rules for both formats, so one MCP call reads the same
whichever CLI made it (the QUA-2776 parity rule, now in the record).

What a translator knows and the scorer must not (plan section 3.3): the tool table
(`interactions.MCP_TOOL_RULES`: which tool acts, which reads, which reply is an echo),
the MCP server's refusal envelope, the lines a CLI writes into a tool result, the
device tool's truncation flag, and the raw arm's adb command shapes. Today the journey
scorer still reads the same facts off the transcript; `_REFUSED_REPLY_RE`,
`_IMAGE_SOURCE_LINE_RE`, `_HOOK_REFUSAL_RE`, `_SHELL_HARNESS_LINE_RE` and
`read_truncated` are copies of `journey`'s, held equal by
`tests/test_adapter_translators.py` until QUA-3826 removes the scorer's copies.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..interactions import (
    ACTION_KINDS,
    OBSERVE,
    OTHER,
    QUERY,
    SCREEN,
    classify_adb_all,
    mcp_effective_rule,
)
from ..transcript import (
    _image_block,
    _parse_jsonish_dict,
    _tool_refused,
    codex_mcp_result,
    decode_unicode_escapes,
    mcp_result_text,
    split_tool_name,
    tool_base_name,
)

CONTRACT_VERSION = 1

#: Transcript formats a translator reads.
CLAUDE_STREAM = "claude-stream"
CODEX_JSONL = "codex-jsonl"

# ── The adapter manifest (plan section 5.1) ──────────────────────────────────


@dataclass(frozen=True)
class HarnessManifest:
    """What an adapter declares about its harness: the row name, which translator reads
    its output, how its code is pinned, and the capability levels it guarantees
    (docs/episode-record.md, `capabilities.json`). `package` names the published package
    the harness ships as, for the pin; empty when the harness is this repository's own
    code (pinned by commit)."""

    name: str
    record_format: str
    package: str = ""
    observations: str = "full"
    actions: str = "full"
    isolation: str = "enforced"
    budget: str = "enforced"

    def capabilities(self, version: str | None, *, commit: str | None = None) -> dict:
        """`capabilities.json` for one episode. `version` is the harness's own version
        string as the adapter read it (`provenance.agent_cli_version`); `commit` is this
        repository's commit, used to pin a harness that is this repository's code."""
        version = (version or "").strip() or "unknown"
        if self.package and version != "unknown":
            pin = {"kind": "package_version", "value": f"{self.package}@{version}"}
        elif not self.package and commit and re.fullmatch(r"[0-9a-f]{40}", commit):
            pin = {"kind": "commit", "value": commit}
        else:
            pin = {"kind": "none", "value": ""}
        return {
            "contract_version": CONTRACT_VERSION,
            "harness": {"name": self.name, "version": version, "pin": pin},
            "observations": self.observations,
            "actions": self.actions,
            "isolation": self.isolation,
            "budget": self.budget,
        }


# ── Reply shapes and harness-written lines (copies of journey's; see module doc) ─────

#: The MCP server's error envelope: a refused call, whatever the tool (QUA-2819).
_REFUSED_REPLY_RE = re.compile(
    r"^\s*(?:error\s+executing\s+tool\b|input\s+validation\s+error\b|unknown\s+tool\b"
    r"|mcp\s+error\b)"
    r"|\b\d+\s+validation\s+errors?\s+for\s+\w+arguments\b",
    re.IGNORECASE)
#: claude-code's line beside every image an MCP tool returns (QUA-3605). journey matches
#: it on the lower-cased payload; here the payload keeps its case, so the flag is added.
_IMAGE_SOURCE_LINE_RE = re.compile(r'(?<!")\[image: source: /[^\[\]\n"]*\](?!")', re.IGNORECASE)
#: The harness's report that a hook (the step budget's) refused the call.
_HOOK_REFUSAL_RE = re.compile(r"^\s*pretooluse:\S+ hook error:", re.IGNORECASE)
#: Lines claude-code's Bash tool and the host adb client write into shell output.
_SHELL_HARNESS_LINE_RE = re.compile(
    r"""^[ \t]*(?:
          shell \s cwd \s was \s reset \s to \s .*
        | \(bash \s completed \s with \s no \s output\)
        | \d\d-\d\d \s+ \d\d:\d\d:\d\d\.\d+ \s+ \d+ \s+ \d+ \s+ [a-z] \s+ adb \s* : .*
        )[ \t]*$\n?""",
    re.MULTILINE | re.VERBOSE | re.IGNORECASE)


def refused_reply(reply: str) -> bool:
    """Is this MCP reply the server's error envelope instead of an answer?"""
    return bool(_REFUSED_REPLY_RE.search(reply or ""))


def hook_refusal(reply: str) -> bool:
    """Did a harness hook refuse the call before it reached the device?"""
    return bool(_HOOK_REFUSAL_RE.match(reply or ""))


def strip_harness_lines(payload: str, tooling: str) -> tuple[str, list[str]]:
    """(device text, harness lines): a tool result without the lines the CLI or the host
    adb client wrote into it, and those lines. The device text is "" when nothing else
    was there. A hook refusal is all harness (`hook_refusal`)."""
    if not payload:
        return "", []
    if hook_refusal(payload):
        return "", [payload]
    removed = [m.group(0).strip() for m in _IMAGE_SOURCE_LINE_RE.finditer(payload)]
    payload = _IMAGE_SOURCE_LINE_RE.sub(" ", payload)
    if tooling == "raw":
        removed += [m.group(0).strip() for m in _SHELL_HARNESS_LINE_RE.finditer(payload)]
        payload = _SHELL_HARNESS_LINE_RE.sub("", payload)
    return (payload if payload.strip() else ""), [r for r in removed if r]


# Device text that is only a STATUS LINE: a shell exit code, a kill notice, a dump's
# "wrote it to this path" confirmation, a tool's own error. None of it is the screen.
# `adb shell uiautomator dump` answers with the confirmation line alone even when it
# succeeds (the content arrives from a separate `cat`), and with `exit=137` or `Killed`
# when the platform kills it (run 20260917-004716-9e69: 8 of 8 dumps killed).
_STATUS_ONLY_RE = re.compile(
    r"""^(?:
          UI \s+ hierarchy \s+ dumped \s+ to: .*
        | exit (?:\s+ code)? [=:\s]+ \d+
        | Killed (?: \s+ by \s+ signal .*)?
        | ERROR: .*
        | \S+ : \s+ .*? : \s+ (?: no \s+ such \s+ file .* | permission \s+ denied
                                | not \s+ found | is \s+ a \s+ directory )
        | \S+ : \s+ (?: no \s+ such \s+ file .* | permission \s+ denied | not \s+ found )
        )$""",
    re.IGNORECASE | re.VERBOSE,
)
# On the raw arm a screen only ever comes back as a uiautomator hierarchy, which is XML:
# every string the app drew travels in a `text=` or `content-desc=` attribute. A chained
# read (`uiautomator dump && dumpsys window`, run 20260917-021029-67f4) can answer with
# a status line, a focus line and a separator and no screen at all.
_HIERARCHY_ATTR_RE = re.compile(r'(?:text|content-desc)\s*=\s*"', re.IGNORECASE)


def carries_screen(text: str, tooling: str) -> bool:
    """Did this answer to a screen read return the screen? Raw arm: a hierarchy dump's
    attribute a drawn string travels in. MCP arm: any line that is not a bare status
    line. A screen read that did not is recorded as a `query` observation (QUA-3826):
    still device text, still read by the screen witness, but not a read that could have
    carried the witness, so it does not cost an agent the screenshot-only exemption.
    This is `journey._witness_capable` as the scorer applied it before QUA-3826."""
    if tooling == "raw":
        return bool(_HIERARCHY_ATTR_RE.search(text))
    return any(line.strip() and not _STATUS_ONLY_RE.match(line.strip())
               for line in text.splitlines())


def read_truncated(payload: str) -> bool:
    """A screen read the device tool cut short: DevLoop's element list says so at the top
    level of its JSON answer (`"truncated": true` and more `total_elements` than it
    listed). Read off the parsed object, never searched for in the text."""
    try:
        doc = json.loads(payload)
    except (TypeError, ValueError):
        return False
    return (isinstance(doc, dict) and doc.get("truncated") is True
            and isinstance(doc.get("elements"), list)
            and isinstance(doc.get("total_elements"), int)
            and doc["total_elements"] > len(doc["elements"]))


# ── The raw arm: adb commands in a shell ────────────────────────────────────────────

#: A shell call is device work on the raw arm when its command runs adb.
_ADB_WORD_RE = re.compile(r"(?<![\w.-])adb(?![\w-])")
#: ... and it acts on the device only through a device-side command.
_ADB_DEVICE_CMD_RE = re.compile(r"(?<![\w.-])adb\b[^|;&\n]*?\b(?:shell|exec-out)\b")
#: Raw-arm reads that return the SCREEN (a hierarchy dump or reading it back), and the
#: wider set the journey scorer counts as observations (the window in focus too).
_RAW_SCREEN_READ_RE = re.compile(r"uiautomator\s+dump|cat\s+\S*\.xml")
_RAW_OBSERVE_RE = re.compile(r"uiautomator\s+dump|cat\s+\S*\.xml|dumpsys\s+window|dumpsys\s+activity")
_LOGCAT_RE = re.compile(r"\blogcat\b")
_SHELL_TOOLS = frozenset({"bash", "shell", "command_execution", "exec_command", "local_shell"})


def _shell_command(name: str, args: dict) -> str | None:
    """The command line of a shell tool call, else None."""
    lname = (name or "").lower()
    if lname not in _SHELL_TOOLS and "bash" not in lname and "shell" not in lname:
        return None
    cmd = args.get("command") if isinstance(args, dict) else None
    if isinstance(cmd, list):
        cmd = " ".join(str(c) for c in cmd)
    return cmd if isinstance(cmd, str) else None


def raw_action_kinds(command: str) -> list[str]:
    """The device actions one raw-arm shell command sends, in the bench's vocabulary
    (`interactions.classify_adb_all` over the command, reads and logcat dropped, as
    `interactions.adb_actions` counts them). A command that never reaches a device-side
    shell (`adb devices`, `adb pull`) acts on nothing."""
    if not _ADB_DEVICE_CMD_RE.search(command):
        return []
    kinds = [k for k in classify_adb_all("shell:" + command) if k in ACTION_KINDS]
    if OTHER in kinds and _LOGCAT_RE.search(command.lower()):
        kinds.remove(OTHER)
    return kinds


def raw_source(command: str, has_action: bool, output: str = "") -> str:
    """The observation source of a raw-arm command's output. A screen read whose output
    carries no hierarchy (`carries_screen`) is a `query`."""
    low = command.lower()
    if _RAW_SCREEN_READ_RE.search(low):
        return "screen" if carries_screen(output, "raw") else "query"
    if _RAW_OBSERVE_RE.search(low):
        return "query"
    if _LOGCAT_RE.search(low):
        return "log"
    return "action_reply" if has_action else "device_state"


# ── One reading of either transcript format ─────────────────────────────────────────


@dataclass
class _Image:
    media_type: str
    data: str


@dataclass
class _Call:
    """One tool call and its answer, in the order the answers arrived."""
    call_id: str
    name: str                  # normalised (no `mcp__<server>__`)
    server: str = ""
    args: dict = field(default_factory=dict)
    text: str = ""             # the answer's text, escape-decoded where the scorer decodes
    images: list[_Image] = field(default_factory=list)
    is_error: bool = False     # the structural error flag (claude is_error, codex failed)
    answered: bool = True
    shell: bool = False        # a shell tool (command in args["command"])


@dataclass
class _Message:
    text: str


def _images(content: object) -> list[_Image]:
    blocks = content.get("content") if isinstance(content, dict) else content
    out: list[_Image] = []
    if isinstance(blocks, list):
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "image":
                img = _image_block(b)
                if img is not None:
                    out.append(_Image(img.media_type, img.data))
    return out


def _json_lines(transcript: str):
    for line in (transcript or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            yield ev


def read_claude_stream(transcript: str) -> list[_Call | _Message]:
    """Claude Code stream-json: `assistant` tool_use blocks, then `user` tool_result
    blocks. A call enters the list when its answer arrives (`bugs._ordered_stream`'s MCP
    order); calls never answered are appended at the end, unanswered."""
    out: list[_Call | _Message] = []
    pending: dict[str, _Call] = {}
    order: list[str] = []
    for ev in _json_lines(transcript):
        etype = ev.get("type")
        if etype == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    server, name = split_tool_name(str(b.get("name") or ""))
                    cid = str(b.get("id") or f"anon-{len(order)}")
                    args = b.get("input") if isinstance(b.get("input"), dict) else {}
                    pending[cid] = _Call(cid, name, server, args, answered=False,
                                         shell=_shell_command(name, args) is not None)
                    order.append(cid)
                elif b.get("type") == "text" and str(b.get("text") or "").strip():
                    out.append(_Message(str(b["text"])))
        elif etype == "user":
            for b in (ev.get("message") or {}).get("content") or []:
                if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                    continue
                call = pending.pop(str(b.get("tool_use_id") or ""), None)
                if call is None:
                    continue
                content = b.get("content", "")
                text = mcp_result_text(content)
                # The scorer decodes `\uXXXX` in MCP results only (QUA-2801): a server-
                # prefixed call. A shell result is the device's own bytes.
                call.text = decode_unicode_escapes(text) if call.server else text
                call.images = _images(content)
                call.is_error = bool(b.get("is_error"))
                call.answered = True
                out.append(call)
    out.extend(pending[cid] for cid in order if cid in pending)
    return out


def read_codex_jsonl(transcript: str) -> list[_Call | _Message]:
    """`codex exec --json`: one `item.completed` per finished item. `item.started` is the
    same call announced; a call that started and never completed is appended at the end,
    unanswered."""
    out: list[_Call | _Message] = []
    started: dict[str, _Call] = {}
    done: set[str] = set()
    for ev in _json_lines(transcript):
        etype = ev.get("type")
        it = ev.get("item")
        if not isinstance(it, dict):
            continue
        kind = it.get("type")
        cid = str(it.get("id") or "")
        if kind == "agent_message" and etype == "item.completed":
            if str(it.get("text") or "").strip():
                out.append(_Message(str(it["text"])))
            continue
        if kind == "mcp_tool_call":
            call = _Call(cid or f"anon-{len(out)}", tool_base_name(str(it.get("tool") or "")),
                         str(it.get("server") or ""),
                         _parse_jsonish_dict(it.get("arguments")) or {})
        elif kind == "command_execution":
            cmd = it.get("command")
            call = _Call(cid or f"anon-{len(out)}", "command_execution",
                         args={"command": cmd if isinstance(cmd, str) else ""}, shell=True)
        else:
            continue
        if etype == "item.started":
            if cid and cid not in done:
                call.answered = False
                started.setdefault(cid, call)
            continue
        if etype != "item.completed":
            continue
        if kind == "mcp_tool_call":
            got = codex_mcp_result(it)
            call.text = decode_unicode_escapes((got or ("", False))[0])
            call.images = _images(it.get("result"))
            call.is_error = _tool_refused(it)
        else:
            call.text = str(it.get("aggregated_output") or "")
            code = it.get("exit_code")
            call.is_error = (isinstance(code, int) and code != 0) or _tool_refused(it)
        if cid:
            done.add(cid)
            started.pop(cid, None)
        out.append(call)
    out.extend(started.values())
    return out


# ── Calls to events (the same rules for both formats) ───────────────────────────────


class _Events:
    def __init__(self, folder: Path | None) -> None:
        self.lines: list[dict] = []
        self.folder = folder
        self._images = 0

    def add(self, type_: str, **fields: Any) -> str:
        eid = f"e{len(self.lines)}"
        self.lines.append({"id": eid, "seq": len(self.lines), "type": type_, **fields})
        return eid

    def note(self, text: str, origin: str, **extra: Any) -> None:
        if text and text.strip():
            self.add("note", origin=origin, text=text, **extra)

    def screenshot(self, img: _Image, action_id: str | None) -> None:
        """A `screenshot` observation, the image written under files/. Skipped when the
        payload does not decode. With no folder (a record built in memory to be scored,
        QUA-3826) the event is kept and the image is not written, so a record in memory
        holds the same events as the one on disk."""
        try:
            raw = base64.b64decode(img.data, validate=False)
        except (binascii.Error, ValueError):
            return
        ext = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/webp": "webp",
               "image/gif": "gif"}.get(img.media_type.lower(), "png")
        self._images += 1
        rel = f"files/image-{self._images:04d}.{ext}"
        if self.folder is not None:
            path = self.folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        extra = {"action_id": action_id} if action_id else {}
        self.add("observation", source="screenshot", text="", truncated=False, file=rel, **extra)


def _target(args: dict) -> str | None:
    """What an MCP action aimed at, from its arguments, in the harness's terms."""
    for key in ("element_text", "text", "label", "element", "resource_id", "content_desc",
                "button", "direction", "package_id", "package", "url", "orientation"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val
    x, y = args.get("x"), args.get("y")
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        return f"{x},{y}"
    return None


def _typed(args: dict) -> str | None:
    for key in ("text", "value", "content"):
        val = args.get(key)
        if isinstance(val, str):
            return val
    return None


def _status(call: _Call, refused: bool) -> str:
    if refused:
        return "refused"
    if call.is_error or not call.answered:
        return "error"
    return "ok"


def _mcp_events(ev: _Events, call: _Call) -> None:
    rule = mcp_effective_rule(call.name)
    if rule is None or not rule.device:
        return                              # not a device tool, or bookkeeping
    ext = {"tool": call.name, "call_id": call.call_id}
    if call.server:
        ext["server"] = call.server
    shown, harness = strip_harness_lines(call.text, "mcp")
    refused = hook_refusal(call.text) or refused_reply(call.text)
    action_id = None
    acts = [k for k in rule.steps if k != OBSERVE]
    if acts:
        fields: dict[str, Any] = {"kind": acts[0], "status": _status(call, refused)}
        target = _target(call.args)
        if target is not None:
            fields["target"] = target
        if acts[0] == "type" and _typed(call.args) is not None:
            fields["input"] = _typed(call.args)
        action_ext = dict(ext, arguments=call.args)
        if not call.answered:
            action_ext["unanswered"] = True
        action_id = ev.add("action", **fields, extensions=action_ext)
    for line in harness:
        ev.note(line, "harness", extensions=ext)
    if not call.answered:
        return
    if refused:
        ev.note(shown, "device_refusal", extensions=ext)
        return
    for img in call.images:
        ev.screenshot(img, action_id)
    if not shown:
        return
    if rule.echo:
        ev.note(shown, "device_echo", extensions=ext)
        return
    if rule.reads == SCREEN and carries_screen(shown, "mcp"):
        source, truncated = "screen", read_truncated(shown)
    elif rule.reads == SCREEN:
        source, truncated = "query", False
    elif rule.reads == QUERY:
        source, truncated = "query", False
    elif action_id is not None:
        source, truncated = "action_reply", False
    else:
        source, truncated = "device_state", False
    extra = {"action_id": action_id} if action_id else {}
    ev.add("observation", source=source, text=shown, truncated=truncated, **extra,
           extensions=ext)


def _raw_events(ev: _Events, call: _Call, command: str) -> None:
    ext = {"tool": call.name, "call_id": call.call_id, "command": command}
    shown, harness = strip_harness_lines(call.text, "raw")
    refused = hook_refusal(call.text)
    action_id = None
    kinds = raw_action_kinds(command)
    for kind in kinds:
        action_ext = dict(ext)
        if not call.answered:
            action_ext["unanswered"] = True
        action_id = ev.add("action", kind=kind, status=_status(call, refused),
                           extensions=action_ext)
    for line in harness:
        ev.note(line, "harness", extensions=ext)
    if not call.answered or refused or not shown:
        return
    extra = {"action_id": action_id} if action_id else {}
    ev.add("observation", source=raw_source(command, bool(kinds), shown), text=shown,
           truncated=False, **extra, extensions=ext)


def calls_to_events(items: list[_Call | _Message], tooling: str,
                    folder: Path | None = None) -> list[dict]:
    """The events of one episode. `tooling` is the arm: on the MCP arm the device is
    reached through the MCP tools (`interactions.MCP_TOOL_RULES`); on the raw arm through
    adb in a shell. Agent messages become `agent` notes."""
    ev = _Events(folder)
    for item in items:
        if isinstance(item, _Message):
            ev.note(item.text, "agent")
            continue
        if tooling == "raw":
            command = _shell_command(item.name, item.args)
            if command is not None and _ADB_WORD_RE.search(command):
                _raw_events(ev, item, command)
        else:
            _mcp_events(ev, item)
    return ev.lines


# ── The report (journey) ────────────────────────────────────────────────────────────


def journey_report(transcript: str, findings_text: str, tooling: str) -> dict:
    """`report.json` for a journey episode: the findings file, else the agent's last
    write of it, else the RESULT line (a verdict only), else an accepted
    `mobile_report_result` call, with the precedence the journey scorer applies today
    (`journey.journey_verdict`)."""
    from .. import journey
    from ..transcript import TranscriptParser
    from .transcript_reads import _RESULT_RE, _last_findings_write, _report_tool_call

    text = findings_text or ""
    source = "findings_file" if text.strip() else ""
    if not text.strip():
        text = _last_findings_write(transcript, tooling)
        source = "transcript_write" if text.strip() else ""
    report = (journey.parse_report(text) if text.strip()
              else journey.Report(errors=["no report written"]))
    report.source = source
    if report.verdict is None:
        hits = _RESULT_RE.findall(transcript)
        if hits:
            report.verdict = hits[-1].lower()
            report.source = report.source or "result_line"
    tool_args, report_tool = _report_tool_call(TranscriptParser(transcript))
    if tool_args is not None and (report.verdict is None or not text.strip()):
        via_tool = journey.report_from_tool(tool_args)
        if not text.strip() and via_tool.bugs:
            report.bugs = via_tool.bugs
            report_tool["used"] = True
        if report.verdict is None and via_tool.verdict is not None:
            report.verdict = via_tool.verdict
            report_tool["used"] = True
        report.errors += via_tool.errors
        if report_tool["used"]:
            report.errors = [e for e in report.errors if e != "no report written"]
            report.source = report.source or "report_tool"

    bugs = []
    for i, b in enumerate(report.bugs, 1):
        bug: dict[str, Any] = {"id": f"B{i}", "observed": b.observed, "expected": b.expected,
                               "description": b.description, "screen": b.screen}
        if isinstance(b.step, int) and b.step >= 1:
            bug["step"] = b.step
        elif b.step is not None:
            bug["step"] = None
            bug["extensions"] = {"step_as_written": b.step}
        if b.repro_steps:
            bug["repro_steps"] = list(b.repro_steps)
        # Brief v5 (QUA-3833): the parser keeps a symptom only when it is one of the
        # contract's six, and a location only with a symptom (`dependentRequired`).
        if b.symptom:
            bug["symptom"] = b.symptom
            if b.location:
                bug["location"] = b.location
        bugs.append(bug)
    source = report.source or "none"
    verdict = report.verdict if report.verdict in ("pass", "fail") else None
    extensions: dict[str, Any] = {"report_tool": report_tool}
    if source == "result_line" and bugs:
        # The verdict came from the RESULT line and the bugs from the report tool (the
        # scorer reads both). A RESULT line never carries bugs, so the record names the
        # source that did, and keeps where the verdict came from.
        source = "report_tool"
        extensions["verdict_source"] = "result_line"
    if source == "none":
        verdict, bugs = None, []
    return {
        "contract_version": CONTRACT_VERSION,
        "verdict": verdict,
        "source": source,
        "parse_errors": list(report.errors),
        "bugs": bugs,
        "extensions": extensions,
    }


# ── usage.json ──────────────────────────────────────────────────────────────────────


def usage_record(transcript: str, model: str, *, provider: str | None, wall_time_s: float,
                 steps: int | None, launched: bool = True) -> dict:
    """`usage.json`: the token and cost block `pricing.usage_metrics` builds for the
    result, the model of record, and the bench meter's step count."""
    from .. import pricing
    from ..transcript import TranscriptParser

    doc: dict[str, Any] = {"contract_version": CONTRACT_VERSION, "model": model or "unknown",
                           "wall_time_s": max(0.0, float(wall_time_s or 0.0))}
    if not launched:
        doc.update(input_tokens=0, output_tokens=0, cost_usd=0, cost_source="not_launched")
    else:
        usage = TranscriptParser(transcript).token_usage()
        m = pricing.usage_metrics(model, usage, provider)
        cost = m.get("cost_usd")
        doc.update(input_tokens=int(m.get("input_tokens") or 0),
                   output_tokens=int(m.get("output_tokens") or 0),
                   cached_input_tokens=int(m.get("cached_input_tokens") or 0),
                   cache_write_input_tokens=int(m.get("cache_write_input_tokens") or 0),
                   cost_usd=(float(cost) if isinstance(cost, (int, float)) else None),
                   cost_source=m.get("cost_source"),
                   extensions={"usage_source": m.get("usage_source")})
        if doc["cost_source"] not in ("reported", "estimated"):
            doc["cost_usd"] = None
    doc["steps"] = steps if isinstance(steps, int) and steps >= 0 else None
    doc["steps_source"] = "bench_meter" if doc["steps"] is not None else "none"
    return doc


# ── The translators ─────────────────────────────────────────────────────────────────


class Translator:
    """Reads one transcript format into the adapter's half of an episode record."""

    record_format = ""

    def read(self, transcript: str) -> list[_Call | _Message]:
        raise NotImplementedError

    def events(self, transcript: str, tooling: str, folder: Path | None = None) -> list[dict]:
        return calls_to_events(self.read(transcript), tooling, folder)

    def build(self, transcript: str, *, tooling: str, findings_text: str, model: str,
              provider: str | None, wall_time_s: float, steps: int | None,
              launched: bool = True, folder: Path | None = None
              ) -> tuple[list[dict], dict, dict]:
        """(events, report, usage): the adapter's half of a record, in memory. Images
        are written under `folder/files/` only when a folder is given."""
        events = self.events(transcript, tooling, folder) if launched else []
        report = journey_report(transcript, findings_text, tooling)
        usage = usage_record(transcript, model, provider=provider, wall_time_s=wall_time_s,
                             steps=steps, launched=launched)
        return events, report, usage

    def write(self, folder: Path, transcript: str, *, tooling: str, findings_text: str,
              model: str, provider: str | None, wall_time_s: float, steps: int | None,
              launched: bool = True) -> None:
        """Write `events.jsonl`, `report.json`, `usage.json` (and `files/`) into
        `folder`. `capabilities.json` comes from the adapter's manifest."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        events, report, usage = self.build(
            transcript, tooling=tooling, findings_text=findings_text, model=model,
            provider=provider, wall_time_s=wall_time_s, steps=steps, launched=launched,
            folder=folder)
        with (folder / "events.jsonl").open("w") as fh:
            for e in events:
                fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        _write_json(folder / "report.json", report)
        _write_json(folder / "usage.json", usage)


class ClaudeStreamTranslator(Translator):
    """claude-code, antigravity-cli and native: Claude Code stream-json."""
    record_format = CLAUDE_STREAM

    def read(self, transcript: str) -> list[_Call | _Message]:
        return read_claude_stream(transcript)


class CodexJsonTranslator(Translator):
    """codex-cli: `codex exec --json`."""
    record_format = CODEX_JSONL

    def read(self, transcript: str) -> list[_Call | _Message]:
        return read_codex_jsonl(transcript)


TRANSLATORS: dict[str, type[Translator]] = {
    CLAUDE_STREAM: ClaudeStreamTranslator,
    CODEX_JSONL: CodexJsonTranslator,
}


def translator_for(manifest: HarnessManifest) -> Translator:
    cls = TRANSLATORS.get(manifest.record_format)
    if cls is None:
        raise ValueError(f"no translator for record format {manifest.record_format!r}")
    return cls()


_CODEX_EVENT_TYPES = frozenset({"thread.started", "turn.started", "turn.completed",
                                "item.started", "item.completed", "item.updated"})


def sniff_record_format(transcript: str) -> str:
    """The transcript format of an agent transcript whose adapter is not named: codex's
    `exec --json` when any line is one of its event types, else Claude stream-json (an
    empty or unparsable transcript reads the same either way)."""
    for ev in _json_lines(transcript):
        if ev.get("type") in _CODEX_EVENT_TYPES:
            return CODEX_JSONL
    return CLAUDE_STREAM


def _write_json(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")

