"""Report quality for saved journey episodes: a block BESIDE the ranking score (QUA-3584).

The journey scorer (`journey.journey_verdict`) decides whether a report is a catch. It
says nothing about whether a developer could act on the report. This module scores that,
one yes/no gate at a time, and writes the answer to `quality.json` next to the episode's
`result.json`.

Three rules keep it apart from the ranking:

* It only READS `result.json` and the other saved artifacts (and, for gate G2, the
  corpus's case and truth files). It never writes `result.json` and never changes a
  verdict, a rate or a ranking key.
* The scoring modules never import it, so it is not in the pinned scorer closure
  (`tests/scorer_closure.py`) and `journey.SCORER_VERSION` does not move when it changes.
  It imports nothing from the package either: what it knows about a report is what the
  scorer already saved. (The one exception is on request only: `--quality-judge` attaches
  the G5 side column from saved judge results, through `quality_judge`.)
* It has its own version, `QUALITY_VERSION`, stamped into every `quality.json`.

A rescore is a pure function of the saved episode: no clock, no host name, no random
order. Scoring the same episode twice writes the same bytes.

    python -m qualgentbench.report_quality <run dir>

walks every episode under `<run dir>` and writes one `quality.json` per episode.
See docs/report-quality.md for the file format and the version rule.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The version of the quality rules, stamped into every `quality.json`. Bump it when a
#: change can alter the `quality.json` of an episode that a published board already
#: scored: a gate's rule, a gate added or removed, a change to who is counted. A change
#: that cannot alter any output (a refactor, a comment) keeps the version.
#:
#:   1  the frame, with gate G1 (valid); the customer-shaped report of every report.
QUALITY_VERSION = 1

RESULT_FILE = "result.json"
QUALITY_FILE = "quality.json"
#: The saved agent transcript, relative to the episode directory.
TRANSCRIPT_FILE = "agent/transcript.txt"
#: Saved replay-from-report results for an episode's reports, beside its `result.json`.
#: Written by `quality_replay`; gate G4 only reads it.
REPLAY_FILE = "quality_replay.json"
#: The default directory of replay episodes inside a run directory. Its episodes are not
#: journey episodes, so `episode_dirs` does not search it.
REPLAY_DIR = "quality-replay"

#: The gates a report must ALL pass to be customer-ready. A gate named here that is not
#: registered in `GATES` yet (or that did not run for a report) leaves `customer_ready`
#: unknown (null) for a report that failed nothing, never true.
HEADLINE_GATES = ("G1", "G2", "G3", "G4")


class QualityError(ValueError):
    """This directory is not an episode this module can score. The message says why."""


@dataclass(frozen=True)
class GateResult:
    """One gate's answer for one report. `passed` None means the gate did not run for
    this report (for example a gate that only runs on valid reports); `reason` then says
    why. A gate that did not run is in no pass rate."""
    passed: bool | None
    reason: str
    #: The gate ran and could not decide (`passed` is then None). Counted on its own in
    #: the totals of a gate that declares `reports_unknown`; never a pass.
    unknown: bool = False

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"pass": self.passed, "reason": self.reason}
        if self.unknown:
            out["unknown"] = True
        return out


@dataclass(frozen=True)
class Episode:
    """What a gate may read: the episode directory and its saved `result.json`."""
    dir: Path
    result: dict[str, Any]
    #: Per-episode memo (the customer-shaped reports), so a gate that asks for them once
    #: per report does not read the transcript once per report.
    _cache: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def metrics(self) -> dict[str, Any]:
        return self.result.get("metrics") or {}


#: A gate: (episode, the report as `result.json` saved it, its index) -> GateResult.
GateFn = Callable[[Episode, dict[str, Any], int], GateResult]


@dataclass(frozen=True)
class Gate:
    id: str            # "G1", "G2", ... the key in a report's `gates` map
    name: str          # one word, for tables: "valid", "located", ...
    fn: GateFn
    #: The gate can answer "unknown"; its totals then carry an `unknown` count.
    reports_unknown: bool = False


def is_neutral(report: dict[str, Any]) -> bool:
    """A neutral report is neither a find nor a false report: it matched no seeded defect
    and the scorer marked it a known clean-build behaviour or a downstream effect of a
    found defect. Neutral reports are listed in `quality.json` but pass through no gate
    and are in no total, the same way the scorer leaves them out of every rate."""
    return report.get("matched") is None and (
        report.get("known") is not None or report.get("consequence_of") is not None)


# ── The customer-shaped report ─────────────────────────────────────────────────
#
# Quality is scored on the report as a customer would read it, not on the findings file.
# The product files a bug from one accepted `mobile_report_result` call. Its mapping,
# mirrored here field for field:
#
#   call argument                       bug field
#   summary                             summary (the title)
#   code_investigation, else summary    steps
#   expected, actual                    expected / actual, kept only as a pair, each cut
#                                       to RESULT_FIELD_MAX characters
#   failure_step                        failure_step
#   steps (the agent's step list)       repro_steps: the text of each entry, at most
#                                       REPRO_STEPS_MAX entries of REPRO_STEP_MAX
#                                       characters (the raw list is `agent_steps`)
#
# Only a FAIL call files a bug; PASS and BLOCKED file none. The same fixture file,
# tests/fixtures/report-mapping-fixture.json, is tested against this code and against
# the product's own mapping, so the two cannot drift silently.

REPORT_TOOL = "mobile_report_result"
#: The longest `expected` / `actual` the product stores, in characters (code points).
RESULT_FIELD_MAX = 250
#: The title the product gives a FAIL report that has no usable `summary`.
DEFAULT_SUMMARY = "Agent reported an app issue"
#: The most reproduction steps the product keeps from one call, and the longest one, in
#: characters (code points).
REPRO_STEPS_MAX = 50
REPRO_STEP_MAX = 500
#: The text keys of a step sent as a mapping, in the order they are tried.
_STEP_TEXT_KEYS = ("description", "action", "text", "instruction", "title", "name", "step")
REDACTED = "[REDACTED]"

#: Where a customer-shaped report came from.
SOURCE_REPORT_TOOL = "report_tool"      # the last accepted FAIL `mobile_report_result` call
SOURCE_FINDINGS = "findings"            # a findings entry, rendered into the same fields
#: The scorer read its one report from a `mobile_report_result` call that files no bug in
#: the product (BLOCKED). The saved report is rendered like a findings entry.
SOURCE_SCORER_REPORT = "scorer_report"

# What JavaScript's `String.prototype.trim` removes; Python's `str.strip()` differs at the
# edges (it keeps U+FEFF and removes U+001C..U+001F).
_JS_SPACE = ("\t\n\v\f\r           "
             "       　﻿")

# The two redactions of the product's text sanitiser that a tester's sentence can
# plausibly trigger, in the product's order. The product has more (signed and local URLs,
# local file paths, image data, key-shaped tokens, values of sensitive arguments); a
# report containing such text can differ from the product's stored bug. See
# docs/report-quality.md, "Sanitising".
_AUTH_SCHEME_RE = re.compile(
    r"(?<![A-Za-z0-9_])(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(api[_-]?key|access[_-]?token|authorization|client[_-]?secret"
    r"|cookie|id[_-]?token|refresh[_-]?token|session[_-]?token|oob[_-]?code"
    r"|[A-Za-z0-9_]+_token|token|password|passcode|pin|credential(?:[_-]?(?:id|uuid))?"
    r"|secret)\s*[:=]\s*(?:\[REDACTED\]|\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_NUMBER_RE = re.compile(r"\d+")


def sanitize_text(value: str) -> str:
    """The product's sanitiser, as far as this module mirrors it: an `Authorization`
    scheme's credential and the value of a `password: ...`-style assignment become
    `[REDACTED]`."""
    value = _AUTH_SCHEME_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", value)
    return _SECRET_ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}={REDACTED}", value)


def _pick(args: dict[str, Any], key: str) -> str | None:
    """A string argument, trimmed; None when it is absent, not a string, or blank."""
    value = args.get(key)
    if not isinstance(value, str):
        return None
    return value.strip(_JS_SPACE) or None


def _result_pair(expected: str | None, actual: str | None) -> tuple[str | None, str | None]:
    """`expected` / `actual` as the bug stores them: both or neither, each cut to
    RESULT_FIELD_MAX code points with trailing space removed."""
    expected = (expected or "").strip(_JS_SPACE)
    actual = (actual or "").strip(_JS_SPACE)
    if not expected or not actual:
        return None, None
    return (expected[:RESULT_FIELD_MAX].rstrip(_JS_SPACE),
            actual[:RESULT_FIELD_MAX].rstrip(_JS_SPACE))


def repro_steps_from_tool(args: dict[str, Any]) -> tuple[str, ...]:
    """The reproduction steps the product stores on the bug from the call's `steps`
    list: each entry's text (a string, or a mapping's first text field), trimmed,
    sanitised and cut to REPRO_STEP_MAX characters; blank and non-text entries dropped;
    at most REPRO_STEPS_MAX entries. The words and any pass/fail mark are the agent's.
    A `steps` that is not a list gives none."""
    steps = args.get("steps")
    if not isinstance(steps, list):
        return ()
    out: list[str] = []
    for item in steps:
        if isinstance(item, dict):
            item = next((_pick(item, key) for key in _STEP_TEXT_KEYS if _pick(item, key)), "")
        if not isinstance(item, str):
            continue
        text = sanitize_text(item.strip(_JS_SPACE))[:REPRO_STEP_MAX].strip(_JS_SPACE)
        if not text:
            continue
        out.append(text)
        if len(out) >= REPRO_STEPS_MAX:
            break
    return tuple(out)


@dataclass(frozen=True)
class CustomerReport:
    """One report as the product would store it as a bug, plus where it came from."""
    index: int                    # position in result.json's `metrics.reports`
    summary: str                  # the bug's title
    steps: str                    # the bug's "steps" text; "" when the source has none
    expected: str | None          # both or neither, each at most RESULT_FIELD_MAX
    actual: str | None
    failure_step: str | None
    #: The agent's own `steps` argument (or a findings entry's `repro_steps`, brief v4),
    #: unchanged (a list). Not sanitised and not part of the bug; `repro_steps` is the
    #: stored form.
    agent_steps: tuple[Any, ...] = ()
    #: The reproduction steps the product stores beside the bug's `steps` text and shows
    #: as the bug's reproduction steps: the text of `agent_steps`, sanitised and bounded
    #: (`repro_steps_from_tool`). Empty for a findings entry that wrote none.
    repro_steps: tuple[str, ...] = ()
    report_source: str = SOURCE_FINDINGS
    #: How the tool call was matched to this report when there were several:
    #: "only_report", "step", "text" or "first". None for a rendered entry.
    paired_by: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "steps": self.steps, "expected": self.expected,
                "actual": self.actual, "failure_step": self.failure_step,
                "agent_steps": list(self.agent_steps),
                "repro_steps": list(self.repro_steps),
                "report_source": self.report_source, "paired_by": self.paired_by}


#: Where the steps G3 judges and G4 replays came from (`complete.steps_source`).
STEPS_FROM_REPRO = "repro_steps"   # the agent's step list, as the bug stores it
STEPS_FROM_TEXT = "steps"          # the bug's `steps` text


def customer_steps(report: CustomerReport | dict[str, Any]) -> tuple[Any, str]:
    """The reproduction steps the customer sees on the bug, and where they came from.

    The bug's `repro_steps` (the agent's own step list, as the product stores it and
    shows it as the bug's reproduction steps) when the report has any non-blank entry;
    otherwise the bug's `steps` text, which for a report-tool bug with no code
    investigation is the summary repeated. G3 judges these steps and G4 replays them
    (`quality_replay.replay_fields`), so the two gates cannot read different steps.
    Takes a `CustomerReport` or its `as_dict()` form."""
    if isinstance(report, CustomerReport):
        repro, text = report.repro_steps, report.steps
    else:
        repro, text = report.get("repro_steps"), report.get("steps")
    shown = [str(s) for s in repro or () if str(s).strip()]
    if shown:
        return shown, STEPS_FROM_REPRO
    return text, STEPS_FROM_TEXT


def customer_report_from_tool(args: dict[str, Any], index: int = 0,
                              paired_by: str | None = None) -> CustomerReport | None:
    """The bug the product files from one accepted `mobile_report_result` call, or None
    when it files none (any status but FAIL). Pure: the arguments in, the fields out."""
    status = args.get("status")
    if not isinstance(status, str) or status.upper() != "FAIL":
        return None
    summary = sanitize_text(_pick(args, "summary") or DEFAULT_SUMMARY)
    steps = sanitize_text(_pick(args, "code_investigation") or summary)
    failure_step = sanitize_text(_pick(args, "failure_step") or "") or None
    expected, actual = (sanitize_text(v) if v else None
                        for v in (_pick(args, "expected"), _pick(args, "actual")))
    expected, actual = _result_pair(expected, actual)
    agent_steps = args.get("steps")
    return CustomerReport(
        index=index, summary=summary, steps=steps, expected=expected, actual=actual,
        failure_step=failure_step,
        agent_steps=tuple(agent_steps) if isinstance(agent_steps, list) else (),
        repro_steps=repro_steps_from_tool(args),
        report_source=SOURCE_REPORT_TOOL, paired_by=paired_by)


def customer_report_from_finding(report: dict[str, Any], index: int,
                                 source: str = SOURCE_FINDINGS) -> CustomerReport:
    """One saved report (a findings entry, as `result.json` lists it) rendered into the
    bug's fields under the same rules: `description` is the summary, `observed` is
    `actual`, `screen` and `step` give `failure_step`. A findings entry carries no
    investigation, so `steps` is empty. Since brief v4 (QUA-3725) it may carry the
    agent's own `repro_steps` list: kept unchanged as `agent_steps` and stored as
    `repro_steps` under the result tool's rules (`repro_steps_from_tool`: each entry's
    text trimmed, sanitised and bounded). An entry without the list (every report
    before v4) renders exactly as before."""
    step, screen = report.get("step"), _pick(report, "screen")
    if isinstance(step, int) and not isinstance(step, bool):
        where = f"Step {step}: {screen}" if screen else f"Step {step}"
    else:
        where = screen or ""
    expected, actual = (sanitize_text(v) if v else None
                        for v in (_pick(report, "expected"), _pick(report, "observed")))
    expected, actual = _result_pair(expected, actual)
    agent_steps = report.get("repro_steps")
    agent_steps = tuple(agent_steps) if isinstance(agent_steps, list) else ()
    return CustomerReport(
        index=index, summary=sanitize_text(_pick(report, "description") or DEFAULT_SUMMARY),
        steps="", expected=expected, actual=actual,
        failure_step=sanitize_text(where) or None,
        agent_steps=agent_steps,
        repro_steps=repro_steps_from_tool({"steps": list(agent_steps)}),
        report_source=source)


def _base_tool_name(name: Any) -> str:
    name = name if isinstance(name, str) else ""
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3 and parts[2]:
            return parts[2]
    return name


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def report_tool_calls(transcript: str) -> list[tuple[dict[str, Any], bool]]:
    """Every `mobile_report_result` call in a saved transcript, in order, as
    `(arguments, refused)`. Reads the two formats the harness records: claude-code
    stream-json (`tool_use` / `tool_result`, refused = `is_error`) and codex
    `exec --json` (`mcp_tool_call` items, refused = an `error` or status failed/error).
    The same calls, and the same refusal rule, as the scorer's own transcript parser;
    a test compares the two."""
    calls: dict[str, list[Any]] = {}      # call id -> [arguments, refused]
    anonymous = 0
    for line in transcript.splitlines():
        if REPORT_TOOL not in line and not any(cid in line for cid in calls):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if event.get("type") == "assistant" and isinstance(blocks, list):
            for block in blocks:
                if (isinstance(block, dict) and block.get("type") == "tool_use"
                        and isinstance(block.get("id"), str)
                        and _base_tool_name(block.get("name")) == REPORT_TOOL):
                    calls[block["id"]] = [_json_dict(block.get("input")), False]
        elif event.get("type") == "user" and isinstance(blocks, list):
            for block in blocks:
                if (isinstance(block, dict) and block.get("type") == "tool_result"
                        and block.get("tool_use_id") in calls):
                    calls[block["tool_use_id"]][1] = bool(block.get("is_error"))
        else:
            item = event.get("item")
            if not (isinstance(item, dict) and item.get("type") == "mcp_tool_call"
                    and _base_tool_name(item.get("tool")) == REPORT_TOOL):
                continue
            cid = item.get("id")
            if not isinstance(cid, str):
                cid = f"anonymous-{anonymous}"
                anonymous += 1
            call = calls.setdefault(cid, [_json_dict(item.get("arguments")), False])
            status = item.get("status")
            status = status.lower() if isinstance(status, str) else ""
            if status != "in_progress" and ("result" in item or item.get("error")):
                call[1] = bool(item.get("error")) or status in {"failed", "error"}
    return [(args, refused) for args, refused in calls.values()]


def last_accepted_report_call(episode: Episode) -> dict[str, Any] | None:
    """The arguments of the last `mobile_report_result` call the server accepted in the
    episode's saved transcript, or None (no such call, or no transcript)."""
    try:
        transcript = (episode.dir / TRANSCRIPT_FILE).read_text(encoding="utf-8",
                                                               errors="replace")
    except OSError:
        return None
    accepted = [args for args, refused in report_tool_calls(transcript) if not refused]
    return accepted[-1] if accepted else None


def _words(*texts: Any) -> set[str]:
    return set(_WORD_RE.findall(" ".join(t for t in texts if isinstance(t, str)).lower()))


def _pair_tool_call(args: dict[str, Any],
                    reports: list[dict[str, Any]]) -> tuple[int, str] | None:
    """Which saved report the one tool call describes: `(index, how)`. One call carries
    one bug, so exactly one report takes its fields. In order: the only report; the
    report whose `step` is the first number in `failure_step`; the report sharing the
    most words with the call; the first report. Ties go to the lower index."""
    if not reports:
        return None
    if len(reports) == 1:
        return 0, "only_report"
    candidates, how = list(range(len(reports))), "first"
    number = _NUMBER_RE.search(_pick(args, "failure_step") or "")
    if number:
        same_step = [i for i in candidates if reports[i].get("step") == int(number.group(0))]
        if same_step:
            candidates, how = same_step, "step"
            if len(same_step) == 1:
                return same_step[0], how
    call_words = _words(*(args.get(k) for k in ("summary", "actual", "expected",
                                                "failure_step")))
    overlap = {i: len(call_words & _words(*(reports[i].get(k) for k in (
        "description", "observed", "expected", "screen")))) for i in candidates}
    best = max(candidates, key=lambda i: (overlap[i], -i))
    if how == "first" and overlap[best] > 0:
        how = "text"
    return best, how


def customer_report(episode: Episode) -> list[CustomerReport]:
    """The customer-shaped report of every report in the episode, in the order of
    `metrics.reports` (entry i belongs to report i).

    Source, in order: the last accepted `mobile_report_result` call in the transcript,
    when it is a FAIL (the only status that files a bug); else each saved report
    rendered into the same fields. One call carries one bug, so when the episode has
    more reports than that, the others use the rendering. Memoised on the episode."""
    cached = episode._cache.get("customer_report")
    if cached is not None:
        return list(cached)
    reports = episode.metrics.get("reports") or []
    fallback = (SOURCE_SCORER_REPORT
                if episode.metrics.get("report_source") == SOURCE_REPORT_TOOL
                else SOURCE_FINDINGS)
    out = [customer_report_from_finding(r, i, fallback) for i, r in enumerate(reports)]
    args = last_accepted_report_call(episode)
    paired = _pair_tool_call(args, reports) if args is not None else None
    if paired is not None:
        from_tool = customer_report_from_tool(args, paired[0], paired[1])
        if from_tool is not None:
            out[paired[0]] = from_tool
    episode._cache["customer_report"] = tuple(out)
    return out


def gate_valid(episode: Episode, report: dict[str, Any], index: int) -> GateResult:
    """G1, valid: the scorer matched this report to a seeded defect. Nothing is decided
    here; the answer is the `matched` field the scorer saved."""
    matched = report.get("matched")
    if matched:
        return GateResult(True, f"matched seeded defect {matched}")
    return GateResult(False, "matched no seeded defect")


def saved_replay(episode: Episode) -> dict[str, Any] | None:
    """The episode's saved replay results (`quality_replay.json`), or None when there
    are none or the file is unreadable. Memoised on the episode."""
    if "replay" not in episode._cache:
        try:
            doc = json.loads((episode.dir / REPLAY_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        episode._cache["replay"] = doc if isinstance(doc, dict) else None
    return episode._cache["replay"]


def gate_reproducible(episode: Episode, report: dict[str, Any], index: int) -> GateResult:
    """G4, reproducible: a second agent given only the customer-shaped report made the
    matched defect happen again. This gate starts nothing: it reads the answer the
    replay runner saved beside the episode.

    "Did not run" (`pass` None): the report is not valid, no answer is saved, the saved
    answer is for another defect, or the replay is still pending. "Unknown" (`pass` None
    and `unknown`): replay was looked at and can give no verdict for this report, because
    its defect is excluded from replay (ceiling, no canary, ...; `control` in files of
    replay version 2) or the replay could not be run or gave no verdict (a canary-only
    pass it could not confirm)."""
    matched = report.get("matched")
    if not matched:
        return GateResult(None, "runs only on a valid report")
    entries = (saved_replay(episode) or {}).get("reports")
    entry = next((e for e in entries if isinstance(e, dict) and e.get("index") == index),
                 None) if isinstance(entries, list) else None
    if entry is None:
        return GateResult(None, "no replay saved for this report")
    if entry.get("defect") != matched:
        return GateResult(None, f"the saved replay is for defect {entry.get('defect')}, "
                                f"not {matched}")
    reason = str(entry.get("reason") or "")
    if entry.get("excluded"):
        return GateResult(None, f"defect excluded from replay ({entry['excluded']}): {reason}",
                          unknown=True)
    reproduced = entry.get("reproduced")
    if not isinstance(reproduced, bool):
        if entry.get("status") == "pending":
            return GateResult(None, reason or "not replayed yet")
        return GateResult(None, reason or "the replay gave no verdict", unknown=True)
    return GateResult(reproduced, ("reproduced from the report: " if reproduced
                                   else "not reproduced from the report: ") + reason)


# ── G2, located (QUA-3586) ─────────────────────────────────────────────────────
#
# A valid report is LOCATED when all three hold:
#
#   1. it names a step of the test case;
#   2. the truth file shows the matched defect's symptom at that step;
#   3. the device shows the symptom on that step, in a result tied to it by what the
#      agent DID on the device (an announced "Step N:" alone ties nothing):
#        * the report's `observed` text holds a text the truth measured for the defect,
#          and a device result on the step holds that text; or
#        * the defect is a crash or a hang, which leaves no text of its own: the device
#          showed the `observed` text on the step, on a screen an action of the agent's
#          left (not the screen the case starts on), and the agent read one of the
#          step's own screens there; or
#        * the defect only REMOVES text: a screen the agent read on the step, left by
#          an action of its own, lacks the text only the clean build shows, and is the
#          screen the truth shows the defect on.
#
#      A quote the device did show on the step, but which is no truth text of the
#      defect, proves nothing either way: unknown. So does a report on missing text
#      with no such screen (QUA-3604).
#
#      "The step's own screens" (QUA-3607): the truth row keeps the texts of the screen
#      after every route step. A screen listing is one of step N's when it holds a text
#      recorded on a screen that is up during step N and not on the screen the case
#      starts on (`step_screen_texts`). An agent's own action, and its saying "Step N:",
#      do not put it on step N; a screen with none of the step's texts can be any
#      screen, and lacks every text there is.
#
# The scorer's `grounded` asks only whether the quote appeared anywhere in the episode.
# This gate adds the "where". It reads the saved transcript, the case file and the truth
# file; it decides nothing about the catch. docs/report-quality.md, "G2, located", has
# the rules in prose; the comments below say why each one is what it is.
#
# Two step numberings meet here. A report names a step of the BRIEF (`steps:` in the case
# file, what the agent was given). The truth file numbers the harness ROUTE
# (`check.steps`, one entry per tap or text entry), and a brief step is usually several
# route steps. `_route_spans` lines the two up.

HELDOUT_ENV = "QGB_HELDOUT_DIR"
_CORPUS_DIR = Path(__file__).resolve().parent / "data"
#: The brief the agent was sent, relative to the episode directory.
BRIEF_FILE = "instruction_sent.md"

# The route keys whose value is text the route types or aims at (the scorer's
# `ECHO_ROUTE_KEYS`; a test compares the two).
_ROUTE_TEXT_KEYS = ("type", "append", "tap", "long_press", "row")
#: The shortest text that counts as a quote or an anchor (the scorer's floor).
MIN_EVIDENCE_CHARS = 2

# MCP tools whose result is NOT device evidence, tools whose reply is the caller's own
# argument handed back, and tools that act on the app (what the meter charges more than
# a screen read for, less the three log reads and `mobile_dismiss_dialogs`, which are no
# step of any test case). Copies of three views of the scorer's one tool table, which
# this module may not import; tests/test_gate_located.py fails when they differ from it.
_MCP_NOT_EVIDENCE = frozenset((
    "mobile_boot_emulator", "mobile_boot_simulator", "mobile_get_action_log",
    "mobile_get_otp", "mobile_get_otp_number", "mobile_list_available_devices",
    "mobile_list_avds", "mobile_list_simulators", "mobile_mark_step",
    "mobile_note_anomaly", "mobile_release_otp_number", "mobile_report_result",
    "mobile_workspace_info"))
_MCP_ECHO = frozenset((
    "mobile_app_logs", "mobile_crash_logs", "mobile_device_logs", "mobile_edit_field",
    "mobile_get_permissions", "mobile_get_screen_recording_capabilities",
    "mobile_insert_credential", "mobile_install_app", "mobile_js_console_logs",
    "mobile_js_evaluate", "mobile_js_profiler_query", "mobile_launch_app",
    "mobile_native_profiler_query", "mobile_native_profiler_start",
    "mobile_native_profiler_stop", "mobile_open_url", "mobile_paste_text",
    "mobile_prepare_app_screen_capture", "mobile_press_button",
    "mobile_profiler_combined_report", "mobile_push_media", "mobile_react_profiler_query",
    "mobile_set_orientation", "mobile_set_permission",
    "mobile_stop_synthetic_screen_recording", "mobile_swipe", "mobile_terminate_app",
    "mobile_type_text", "mobile_uninstall_app", "mobile_visual_baseline",
    "mobile_visual_compare", "mobile_web_eval", "mobile_web_fill"))
_MCP_ACTIONS = frozenset((
    "mobile_double_tap", "mobile_edit_field", "mobile_launch_app", "mobile_long_press",
    "mobile_open_url", "mobile_paste_text", "mobile_pinch", "mobile_press_button",
    "mobile_rotate_gesture", "mobile_set_orientation", "mobile_set_permission",
    "mobile_setup_app", "mobile_swipe", "mobile_swipe_coordinates", "mobile_tap",
    "mobile_tap_and_observe", "mobile_terminate_app", "mobile_type_text",
    "mobile_web_click", "mobile_web_fill"))
# Tools that start or stop the app: a step of the case only where its route restarts it.
_MCP_LIFECYCLE = frozenset(("mobile_launch_app", "mobile_terminate_app"))
# Arguments that name the device or the app, never something on the screen.
_MCP_PLUMBING_ARGS = frozenset(("device", "udid", "serial", "package", "package_id",
                                "app_id", "bundle_id"))

_SPACE_RUN_RE = re.compile(r"[\s  ]+")
_JSON_WS_ESCAPE_RE = re.compile(r"(?<!\\)\\[nrt]")
_UNICODE_ESCAPE_RE = re.compile(
    r"\\\\"
    r"|\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})"
    r"|\\u([0-9a-fA-F]{4})")
# A refused MCP call: the server's error envelope, which repeats the call's arguments.
_REFUSED_REPLY_RE = re.compile(
    r"^\s*(?:error\s+executing\s+tool\b|input\s+validation\s+error\b|unknown\s+tool\b"
    r"|mcp\s+error\b)"
    r"|\b\d+\s+validation\s+errors?\s+for\s+\w+arguments\b",
    re.IGNORECASE)
# The agent saying which step it is starting: "Step 3: open the drawer".
_STEP_SAID_RE = re.compile(r"\bstep\s+(\d+)\s*:", re.IGNORECASE)
# Raw arm: a shell command that acts on the app, and the text it types.
_RAW_ACTION_RE = re.compile(r"\binput\s+\S|\bam\s+(?:start|force-stop)\b|\bmonkey\b")
_RAW_TYPED_RE = re.compile(r"\binput\s+(?:\w+\s+)?text\s+(?:'([^']*)'|\"([^\"]*)\"|(\S+))")
_CRASH_STEP_RE = re.compile(r"^\s*step\s+(\d+)\s*:", re.IGNORECASE)
# What Android puts on screen when an app dies or hangs, and the `check.expect` keys
# that say a case's seeded build does (the scorer's lists; a test compares them).
_CRASH_DIALOG_TEXTS = ("keeps stopping", "has stopped", "stopped working",
                       "closed unexpectedly")
_ANR_DIALOG_TEXTS = ("isn't responding", "is not responding", "not responding")
_LIVENESS_KEYS = ("stuck", "anr", "crash")
# Where a truth text has a date the deriver did not keep; a report quotes the real one.
_DATE_SLOT = "<date>"


def _norm_text(value: Any) -> str:
    """A quote or an anchor as it is matched: trimmed, outer quotes dropped, lower case,
    every whitespace run one space. The scorer's `_norm`."""
    return _SPACE_RUN_RE.sub(" ", str(value or "").strip().strip("\"'").lower())


def _needle(value: Any) -> str:
    """`_norm_text`, or "" when the text is too short to identify anything."""
    text = _norm_text(value)
    return text if len(text) >= MIN_EVIDENCE_CHARS else ""


def _has_word(needle: str, text: str) -> bool:
    """`needle` in `text` on token boundaries (the scorer's `_word`)."""
    return re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])",
                     text) is not None


def _has_name(needle: str, text: str) -> bool:
    """`_has_word`, with `_` counted as part of a word: the word `event` is not in the
    resource id `event_all_day`."""
    return re.search(r"(?<![a-z0-9_])" + re.escape(needle) + r"(?![a-z0-9_])",
                     text) is not None


_ARTICLE_RE = re.compile(r"(?<![a-z0-9_])(?:the|an|a)\s+(?=[a-z0-9\"'])")


@functools.lru_cache(maxsize=4096)
def _text_re(text: str) -> re.Pattern[str] | None:
    """A truth text as it is looked for, in a report's field and in a device result
    alike: normalised, on token boundaries (the scorer's `_word`), the deriver's
    `<date>` slot matching whatever stands there. None when the text is too short to
    identify anything."""
    needle = _needle(text)
    if len(needle.replace(_DATE_SLOT, "").strip()) < MIN_EVIDENCE_CHARS:
        return None
    parts = [re.escape(part) for part in needle.split(_DATE_SLOT)]
    return re.compile(r"(?<![a-z0-9])" + r".+?".join(parts) + r"(?![a-z0-9])")


def _plain(text: str) -> str:
    """Normalised text without its articles, so the route's `Create reminder` is found
    in the brief's "Create the reminder". Only for lining steps up, never for a quote."""
    return _ARTICLE_RE.sub("", text)


def _device_text(payload: str) -> str:
    """A device result as it is searched: lower case, a spelled-out `\\n` read as the
    space it stands for, whitespace folded. The scorer's `_device_text`."""
    return _SPACE_RUN_RE.sub(" ", _JSON_WS_ESCAPE_RE.sub(" ", (payload or "").lower()))


def _decode_unicode_escapes(text: str) -> str:
    """JSON `\\uXXXX` escapes decoded (codex keeps them, claude-code keeps the
    character); an escaped backslash stays as it is. The scorer's normaliser."""
    if not text or "\\u" not in text:
        return text

    def decode(m: re.Match) -> str:
        if m.group(1):
            hi, lo = int(m.group(1), 16), int(m.group(2), 16)
            return chr(0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00))
        if m.group(3):
            cp = int(m.group(3), 16)
            return m.group(0) if 0xD800 <= cp <= 0xDFFF else chr(cp)
        return m.group(0)
    return _UNICODE_ESCAPE_RE.sub(decode, text)


def _result_text(result: Any) -> str:
    """The text a tool call returned: text blocks joined, images dropped."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        return " ".join(str(b.get("text", "")) for b in result
                        if isinstance(b, dict) and b.get("type") == "text")
    if isinstance(result, dict):
        blocks = result.get("content")
        if isinstance(blocks, (list, str)):
            return _result_text(blocks)
        return json.dumps({k: v for k, v in result.items() if k != "content"})
    return str(result)


def _mcp_is_evidence(name: str) -> bool:
    return "mobile_" in name and name not in _MCP_NOT_EVIDENCE


@dataclass
class _Event:
    """One thing the agent did, in transcript order: something it said, or a tool call
    with the text that came back."""
    said: str = ""                    # the agent's own text (no call)
    name: str = ""                    # the tool's base name, or "shell" on the raw arm
    targets: tuple[str, ...] = ()     # normalised text the call typed or aimed at
    device: bool = False              # a call to the device
    acts: bool = False                # it changes the screen (a tap), not only reads it
    grounds: bool = False             # its result may ground a quote (echo rules applied)
    result: str | None = None         # `_device_text` of the result; None = no answer
    lifecycle: bool = False           # it starts or stops the app
    point: tuple[int, int] | None = None    # a tap on coordinates, with no text target
    refused: bool = False             # the server refused the call: nothing was done
    reply: str = ""                   # the result as sent, to look a tapped point up in


def _mcp_event(name: str, args: Any, raw: bool) -> _Event:
    """A tool call that is not a shell command. On the raw arm nothing is filtered as an
    echo, as in the scorer."""
    device = _mcp_is_evidence(name)
    args = args if isinstance(args, dict) else {}
    targets = tuple(t for t in (_needle(v) for k, v in sorted(args.items())
                                if k not in _MCP_PLUMBING_ARGS and isinstance(v, str)) if t)
    x, y = args.get("x"), args.get("y")
    point = (x, y) if all(isinstance(v, int) and not isinstance(v, bool)
                          for v in (x, y)) else None
    return _Event(name=name, targets=targets if device else (), device=device,
                  acts=device and name in _MCP_ACTIONS,
                  grounds=device and (raw or name not in _MCP_ECHO),
                  lifecycle=name in _MCP_LIFECYCLE, point=point if not targets else None)


def _shell_event(command: str, raw: bool, *, mentions_adb: bool | None = None) -> _Event:
    """A shell command. It is a device call only on the raw arm, when it runs adb
    (`mentions_adb`: the scorer's own test, when the caller has already made it)."""
    device = raw and ("adb" in command.lower() if mentions_adb is None else mentions_adb)
    typed = [a or b or c for a, b, c in _RAW_TYPED_RE.findall(command)] if device else []
    return _Event(name="shell", device=device, grounds=device,
                  acts=device and _RAW_ACTION_RE.search(command) is not None,
                  targets=tuple(t for t in (_needle(v.replace("%s", " ")) for v in typed)
                                if t))


def _answer(event: _Event, text: str, *, mcp: bool, raw: bool) -> None:
    """Attach a call's result. A refused MCP call's reply repeats its arguments, so it
    grounds nothing (not applied on the raw arm, as in the scorer)."""
    if mcp:
        text = _decode_unicode_escapes(text)
    if not raw and _REFUSED_REPLY_RE.search(text or ""):
        event.grounds = False
        event.refused = True
    event.result = _device_text(text)
    event.reply = text or ""


def agent_events(transcript: str, raw: bool) -> list[_Event]:
    """The episode in order: what the agent said and each tool call with its result.
    Reads the two formats the harness records (claude-code stream-json, codex
    `exec --json`). `raw` is the bare-adb arm. Which results count as device output,
    and which of those may ground a quote, follow the scorer's rules; a test compares
    the grounding text with the scorer's own."""
    events: list[_Event] = []
    open_calls: dict[str, tuple[_Event, bool]] = {}      # claude: call id -> (event, mcp)
    for line in transcript.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        message = ev.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if ev.get("type") == "assistant" and isinstance(blocks, list):
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and isinstance(b.get("text"), str):
                    events.append(_Event(said=b["text"]))
                elif b.get("type") == "tool_use":
                    name = b.get("name") if isinstance(b.get("name"), str) else ""
                    mcp = name.startswith("mcp__") and _base_tool_name(name) != name
                    args = b.get("input")
                    if raw:
                        # The scorer's raw-arm rule: any call that mentions adb.
                        command = args.get("command") if isinstance(args, dict) else None
                        event = _shell_event(
                            command if isinstance(command, str) else "", raw,
                            mentions_adb="adb" in f"{name} {json.dumps(args or {})}".lower())
                    else:
                        event = _mcp_event(_base_tool_name(name), args, raw)
                    events.append(event)
                    if isinstance(b.get("id"), str):
                        open_calls[b["id"]] = (event, mcp)
        elif ev.get("type") == "user" and isinstance(blocks, list):
            for b in blocks:
                if (isinstance(b, dict) and b.get("type") == "tool_result"
                        and b.get("tool_use_id") in open_calls):
                    event, mcp = open_calls[b["tool_use_id"]]
                    _answer(event, _result_text(b.get("content", "")), mcp=mcp, raw=raw)
        elif ev.get("type") == "item.completed" and isinstance(ev.get("item"), dict):
            item = ev["item"]
            kind = item.get("type")
            if kind == "agent_message" and isinstance(item.get("text"), str):
                events.append(_Event(said=item["text"]))
            elif kind == "mcp_tool_call":
                event = _mcp_event(_base_tool_name(str(item.get("tool") or "")),
                                   item.get("arguments"), raw)
                status = str(item.get("status") or "").lower()
                error = item.get("error")
                text = ""
                if status != "in_progress" and ("result" in item or error):
                    text = _result_text(item.get("result"))
                    if not text and error:
                        text = (str(error.get("message") or "")
                                if isinstance(error, dict) else str(error))
                _answer(event, text, mcp=True, raw=raw)
                events.append(event)
            elif kind == "command_execution":
                event = _shell_event(str(item.get("command") or ""), raw)
                event.result = _device_text(str(item.get("aggregated_output") or ""))
                events.append(event)
    return events


def grounding_texts(events: list[_Event]) -> list[str]:
    """Every device result that may ground a quote, in order."""
    return [e.result for e in events if e.grounds and e.result is not None]


# ── the case and its truth ─────────────────────────────────────────────────────

def _corpus_file(rel: str) -> tuple[Path, str] | None:
    """Where a corpus file is read from, as `(path, "heldout" | "packaged")`: the
    held-out directory when the file is there, else the packaged data. None when
    neither has it."""
    roots = [(Path(os.environ[HELDOUT_ENV]).expanduser(), "heldout")] if os.environ.get(
        HELDOUT_ENV, "").strip() else []
    for root, source in (*roots, (_CORPUS_DIR, "packaged")):
        path = root / rel
        if path.is_file():
            return path, source
    return None


def _corpus_json(rel: str) -> Any:
    """A corpus file parsed (`_corpus_file` says which one). None when there is none."""
    found = _corpus_file(rel)
    if found is None:
        return None
    stat = found[0].stat()
    return _parsed_file(str(found[0]), stat.st_mtime_ns, stat.st_size)


@functools.lru_cache(maxsize=128)
def _file_sha256(path: str, mtime_ns: int, size: int) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]
    except OSError:
        return None


def corpus_stamp(episode: Episode) -> dict[str, Any]:
    """Which corpus stands behind an episode's quality block (QUA-3607).

    `episode` is what the run recorded in `result.json`: the corpus versions the episode
    ran on. `scored_with` is what G2 read when it scored: for the episode's app, where
    the test-case file and the truth file came from (`heldout` or `packaged`) and the
    first 12 hex digits of each file's SHA-256. G2 reads the corpus of the checkout
    that scores, so the two can differ; a reader that needs them equal compares a run's
    stamps. No path, no clock: the same episode and corpus give the same stamp."""
    metrics = episode.metrics
    app_id = str(metrics.get("app_id") or "")
    scored: dict[str, Any] = {"source": None, "test_cases_sha256": None,
                              "truth_sha256": None}
    for key, rel in (("test_cases_sha256", f"test-cases/{app_id}.yaml"),
                     ("truth_sha256", f"truth/journey-{app_id}.json")):
        found = _corpus_file(rel) if app_id else None
        if found is not None:
            stat = found[0].stat()
            scored[key] = _file_sha256(str(found[0]), stat.st_mtime_ns, stat.st_size)
            scored["source"] = scored["source"] or found[1]
    return {"episode": {"corpus_version": metrics.get("corpus_version"),
                        "heldout_version": metrics.get("heldout_version")},
            "scored_with": scored}


@functools.lru_cache(maxsize=64)
def _parsed_file(path: str, mtime_ns: int, size: int) -> Any:
    """One corpus file parsed, kept while the file does not change (a board has many
    episodes per app). Callers only read the result."""
    import yaml  # the case files are YAML; the one import here that is not stdlib
    try:
        text = Path(path).read_text(encoding="utf-8")
        return json.loads(text) if path.endswith(".json") else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError):
        return {"_unreadable": Path(path).name}


@dataclass(frozen=True)
class CaseTruth:
    """What G2 needs to know about one test case: the brief's steps, the route's steps
    and the truth row derived for it."""
    brief: tuple[str, ...]
    route: tuple[Any, ...]
    row: dict[str, Any]
    #: The case's `check.expect`: it names how a seeded build dies (`crash:`, `anr:`).
    expect: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def load_case_truth(app_id: str, case_id: str) -> CaseTruth | str:
    """The case and its truth row, or a sentence saying why they cannot be used."""
    if not app_id or not case_id:
        return "the saved result names no app or case"
    cases = _corpus_json(f"test-cases/{app_id}.yaml")
    truth = _corpus_json(f"truth/journey-{app_id}.json")
    for doc, what in ((cases, "test-case file"), (truth, "truth file")):
        if not isinstance(doc, dict):
            return f"no {what} for this app in the corpus"
        if "_unreadable" in doc:
            return f"unreadable {what}"
    case = next((c for c in cases.get("test_cases") or []
                 if isinstance(c, dict) and str(c.get("id")) == case_id), None)
    row = truth.get(case_id)
    if case is None or not isinstance(row, dict):
        return "the corpus has no such case, or no truth row for it"
    route = (case.get("check") or {}).get("steps") if isinstance(case.get("check"),
                                                                 dict) else None
    brief = case.get("steps")
    if not isinstance(route, list) or not route or not isinstance(brief, list) or not brief:
        return "the case has no steps or no route"
    expect = case["check"].get("expect")
    return CaseTruth(tuple(str(s) for s in brief), tuple(route), row,
                     dict(expect) if isinstance(expect, dict) else {})


def _route_values(step: Any) -> list[str]:
    """The text one route step types or aims at, normalised."""
    if not isinstance(step, dict):
        return []
    return [t for t in (_needle(step[k]) for k in _ROUTE_TEXT_KEYS if k in step) if t]


def _route_spans(brief: tuple[str, ...], route: tuple[Any, ...]) -> list[tuple[int, int]]:
    """For each route step, the brief steps it can belong to, as `(first, last)`
    (1-based, inclusive).

    A route step that types or taps a text "fits" a brief step whose sentence contains
    that text. Route steps are done in brief order, so the assignment never goes
    backwards. Among all such assignments, the ones with the most fits are kept, and a
    route step's span is every brief step it takes in any of them. A route step with
    no text (`launch`, `wait`, a tap on a resource id) floats between its neighbours."""
    n_brief, n_route = len(brief), len(route)
    sentences = [_plain(_norm_text(s)) for s in brief]
    fits = [[any(_has_name(_plain(v), sentences[j]) for v in _route_values(route[i]))
             for j in range(n_brief)] for i in range(n_route)]
    worst = -1
    before = [[worst] * n_brief for _ in range(n_route)]   # best fits of route[..i], i at j
    after = [[worst] * n_brief for _ in range(n_route)]    # best fits of route[i..], i at j
    for i in range(n_route):
        best = worst
        for j in range(n_brief):
            best = 0 if i == 0 else max(best, before[i - 1][j])
            before[i][j] = best + fits[i][j]
    for i in reversed(range(n_route)):
        best = worst
        for j in reversed(range(n_brief)):
            best = 0 if i == n_route - 1 else max(best, after[i + 1][j])
            after[i][j] = best + fits[i][j]
    most = max(before[-1])
    spans = []
    for i in range(n_route):
        at = [j for j in range(n_brief) if before[i][j] + after[i][j] - fits[i][j] == most]
        spans.append((at[0] + 1, at[-1] + 1))
    return spans


def symptom_route_steps(row: dict[str, Any], defect: str) -> tuple[str, list[int]]:
    """Where the truth row shows one defect, as `(kind, route steps)`:

      side      a side bug: its `visible_steps`
      crash     the blocking bug of a case whose seeded build dies: the step at which
                the death was recorded and the step before it. The route finds the app
                dead when its NEXT step runs, so the action that killed it is one of
                the two
      blocking  any other blocking bug: every step whose clean/seeded screen diff
                carries a text
      ""        the row does not know this defect

    An empty step list means the truth recorded no screen for the defect (a defect
    seen only in stored data)."""
    for side in row.get("side") or []:
        if isinstance(side, dict) and side.get("bug") == defect:
            return "side", sorted({s for s in side.get("visible_steps") or []
                                   if isinstance(s, int) and not isinstance(s, bool)})
    if row.get("blocking") != defect:
        return "", []
    seeded = (row.get("passes") or {}).get("seeded") or {}
    if seeded.get("outcome") == "crashed":
        said = _CRASH_STEP_RE.match(str(seeded.get("detail") or ""))
        step = int(said.group(1)) if said else seeded.get("steps_run")
        if not isinstance(step, int) or isinstance(step, bool):
            return "crash", []
        return "crash", [s for s in (step - 1, step) if s >= 1]
    steps = {d.get("step") for d in row.get("unclaimed_diff") or []
             if isinstance(d, dict) and any(
                 _needle(t) for t in [*(d.get("added") or []), *(d.get("removed") or [])])}
    return "blocking", sorted(s for s in steps if isinstance(s, int)
                              and not isinstance(s, bool))


def _acts(route_step: Any) -> bool:
    """Does this route step act on the app? `launch` and `wait` do not."""
    name = route_step if isinstance(route_step, str) else next(iter(route_step), "") \
        if isinstance(route_step, dict) else ""
    return name not in ("launch", "wait", "")


@dataclass(frozen=True)
class StepMap:
    """How one case's brief steps and route steps line up."""
    steps: int                              # how many brief steps
    spans: tuple[tuple[int, int], ...]      # per route step: the brief steps it can be
    sentences: tuple[str, ...]              # the brief steps, normalised
    own_values: dict[int, tuple[str, ...]]  # route text only this brief step can own
    reads_only: frozenset[int]              # brief steps no acting route step can be
    restarts: tuple[int, ...] = ()          # brief steps a `relaunch` route step can be

    def through(self, step: int) -> int:
        """The last brief step on which the screen left by `step`'s action is still
        up: the next brief step that may act, or the case's last step. A step that only
        reads ("Read what the list shows") has no action of its own, so the screen it
        reads is the one an earlier step left."""
        nxt = step + 1
        while nxt < self.steps and nxt in self.reads_only:
            nxt += 1
        return min(nxt, self.steps)

    def fitting(self, target: str) -> list[int]:
        """The brief steps an action aimed at `target` can be: the text is in the
        step's sentence, or it contains route text that belongs to that step alone."""
        target = _plain(target)
        return [j + 1 for j, sentence in enumerate(self.sentences)
                if _has_name(target, sentence)
                or any(_has_name(v, target) for v in self.own_values.get(j + 1, ()))]

    def acting(self, first: int, last: int) -> list[int]:
        """The brief steps in `first..last` that an action can belong to."""
        return [j for j in range(first, last + 1) if j not in self.reads_only]


def step_map(case: CaseTruth) -> StepMap:
    spans = _route_spans(case.brief, case.route)
    own: dict[int, list[str]] = {}
    may_act: set[int] = set()
    restarts: set[int] = set()
    sentences = tuple(_plain(_norm_text(s)) for s in case.brief)
    for (first, last), step in zip(spans, case.route):
        for value in map(_plain, _route_values(step)):
            # The one brief step in the route step's span whose sentence has the text.
            named = [j for j in range(first, last + 1) if _has_name(value, sentences[j - 1])]
            if len(named) == 1 or first == last:
                own.setdefault(named[0] if named else first, []).append(value)
        if _acts(step):
            may_act.update(range(first, last + 1))
        if step == "relaunch":
            restarts.update(range(first, last + 1))
    n = len(case.brief)
    return StepMap(n, tuple(spans), sentences, {k: tuple(v) for k, v in own.items()},
                   frozenset(set(range(1, n + 1)) - may_act), tuple(sorted(restarts)))


def _label_at(reply: str, point: tuple[int, int]) -> str:
    """The text of the element a screen listing puts at `point`, or "". A screen read
    answers with `{"elements": [{"text" | "label", "x", "y"}, ...]}`; an agent that taps
    coordinates copies them from there."""
    try:
        # claude-code puts a line naming the screenshot's file before the listing.
        screen, _ = json.JSONDecoder().raw_decode(reply, reply.index("{"))
    except ValueError:
        return ""
    elements = screen.get("elements") if isinstance(screen, dict) else None
    for el in elements if isinstance(elements, list) else []:
        if isinstance(el, dict) and (el.get("x"), el.get("y")) == point:
            label = _needle(el.get("text")) or _needle(el.get("label"))
            if label:
                return label
    return ""


def symptom_brief_steps(case: CaseTruth, route_steps: list[int]) -> list[int]:
    """The brief steps on which a symptom recorded at these route steps is on screen.

    The truth records the screen AFTER a route step. That screen stays up until the
    next action, so it can be seen from the first brief step the route step can belong
    to through `StepMap.through` of the last one."""
    steps = step_map(case)
    shown: set[int] = set()
    for r in route_steps:
        if 1 <= r <= len(steps.spans):
            first, last = steps.spans[r - 1]
            shown.update(range(first, steps.through(last) + 1))
    return sorted(shown)


@dataclass(frozen=True)
class SymptomTexts:
    """The texts the truth measured for one defect.

    `shown`  what the seeded build shows: a side bug's marker and measured texts, the
             strings a blocking bug ADDS to the screen, or for a crash or a hang the
             exception the case names and Android's own dialog wording. A report quotes
             one in `observed`.
    `lost`   what only the clean build shows: the strings a blocking bug REMOVES.
             A report cannot quote them from the device; it names them in `expected`."""
    shown: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()


def symptom_texts(case: CaseTruth, defect: str) -> SymptomTexts:
    """The truth texts of `defect` on this case, whatever step they were measured at:
    WHERE the device showed one is the transcript's to say, not the truth's (a string
    the diff records at one route step is often on screen before and after it)."""
    kind, _ = symptom_route_steps(case.row, defect)
    if kind == "side":
        entry = next(s for s in case.row.get("side") or []
                     if isinstance(s, dict) and s.get("bug") == defect)
        return SymptomTexts(tuple(sorted({str(t) for t in [entry.get("marker") or "",
                                                           *(entry.get("texts") or [])]
                                          if _text_re(str(t))})))
    if kind == "crash":
        named = [k for k in _LIVENESS_KEYS if case.expect.get(k)]
        texts = {v for v in (case.expect.get(k) for k in ("crash", "anr"))
                 if isinstance(v, str)}
        if "crash" in named or not named:
            texts.update(_CRASH_DIALOG_TEXTS)
        if "anr" in named or "stuck" in named or not named:
            texts.update(_ANR_DIALOG_TEXTS)
        return SymptomTexts(tuple(sorted(t for t in texts if _text_re(t))))
    if kind != "blocking":
        return SymptomTexts()
    shown: set[str] = set()
    lost: set[str] = set()
    for diff in case.row.get("unclaimed_diff") or []:
        if not isinstance(diff, dict):
            continue
        shown.update(str(t) for t in diff.get("added") or [] if _text_re(str(t)))
        lost.update(str(t) for t in diff.get("removed") or [] if _text_re(str(t)))
    return SymptomTexts(tuple(sorted(shown)), tuple(sorted(lost)))


def _truth_screen(row: dict[str, Any], route_step: int,
                  versions: tuple[str, ...]) -> set[str]:
    """The texts the truth recorded on the screen after one route step, on the named
    passes (`clean`, `seeded`). Empty when the pass did not get that far."""
    out: set[str] = set()
    screens = row.get("screens")
    for version in versions:
        passes = screens.get(version) if isinstance(screens, dict) else None
        if isinstance(passes, list) and 1 <= route_step <= len(passes) \
                and isinstance(passes[route_step - 1], list):
            out.update(str(t) for t in passes[route_step - 1])
    return out


def start_screen_texts(case: CaseTruth,
                       versions: tuple[str, ...] = ("clean", "seeded")) -> set[str]:
    """Every text the truth recorded (on the named passes) before the route's first
    action: the screen after its first step and after the steps that follow it without
    acting (`launch`, then `wait`). What an agent can read without doing anything."""
    start: set[str] = set()
    for r, route_step in enumerate(case.route, 1):
        if r > 1 and _acts(route_step):
            break
        start |= _truth_screen(case.row, r, versions)
    return start


def _shown_in(texts: Iterable[str]) -> str:
    """Screen texts as one string a truth text is looked for in."""
    return _norm_text(" \n ".join(sorted(texts)))


#: The shortest text that can tell one screen from another: "14", "+5", "Wed" and "1m"
#: are on a launcher's date as well. A text with no letter in it ("10:00") has to be
#: longer still ("$ 75.00").
MIN_SCREEN_TEXT_CHARS = 4
MIN_SCREEN_NUMBER_CHARS = 6


def _tells_screens_apart(text: str) -> bool:
    plain = _needle(text).replace(_DATE_SLOT, "").strip()
    return len(plain) >= (MIN_SCREEN_TEXT_CHARS if any(c.isalpha() for c in plain)
                          else MIN_SCREEN_NUMBER_CHARS)


def step_screen_texts(case: CaseTruth, step: int,
                      versions: tuple[str, ...] = ("clean", "seeded"),
                      only: Iterable[int] | None = None) -> tuple[re.Pattern[str], ...]:
    """The texts that tell brief step `step`'s screens from the screen the case starts
    on: every text the truth recorded (on the named passes) on a screen that is up
    during the step, less every text it recorded before the route's first action.

    A screen is up during a step when it was left by a route step that can belong to
    it, or by an earlier one whose screen stays up into it (`StepMap.through`): the
    screen a step starts on is one of its screens. The start screen is taken out
    because an agent reads it without doing anything: a text that is also there says
    nothing about how far the agent got (QUA-3607). So are texts too short to tell
    screens apart (`MIN_SCREEN_TEXT_CHARS`), and, when only the clean pass is asked,
    every text that is also on a screen only the seeded pass recorded: for a build that
    dies those are the launcher's screens, which an agent reaches with HOME.

    `only` keeps the screens of those route steps alone: the screens on which the truth
    shows a defect, not every screen that is up during the step (the screen a step
    STARTS on lacks whatever the step is about to put there).

    Empty when the truth's screens for the step hold nothing the start screen lacks; the
    truth then cannot tell them apart."""
    steps = step_map(case)
    start = start_screen_texts(case)
    wanted = None if only is None else set(only)
    texts: set[str] = set()
    for r, (first, last) in enumerate(steps.spans, 1):
        if first <= step <= steps.through(last) and (wanted is None or r in wanted):
            texts |= _truth_screen(case.row, r, versions)
    # Matched as a quote is matched, on token boundaries: a text is on the start screen
    # when a longer text there holds it ("Add" in "Add to favorites").
    elsewhere = set(start)
    if "seeded" not in versions:
        every = range(1, len(case.route) + 1)
        elsewhere |= ({t for r in every for t in _truth_screen(case.row, r, ("seeded",))}
                      - {t for r in every for t in _truth_screen(case.row, r, ("clean",))})
    not_the_step = _shown_in(elsewhere)
    return tuple(p for t, p in ((t, _text_re(t)) for t in sorted(texts - elsewhere))
                 if p is not None and not p.search(not_the_step)
                 and _tells_screens_apart(t))


def _at_step(seen: list[_Seen], step: int, texts: tuple[re.Pattern[str], ...],
             lacking: Iterable[re.Pattern[str]] = ()) -> bool:
    """Did the agent read, on `step` and after an action of its own, a screen listing
    that holds one of `texts` (and, when `lacking` is given, lacks one of those)? This
    is what ties a screen to the truth's step: a listing with none of the step's texts
    can be any screen."""
    lacking = tuple(lacking)
    return any(s.surely(step) and s.acted and s.screen
               and any(p.search(s.text) for p in texts)
               and not (lacking and all(p.search(s.text) for p in lacking)) for s in seen)


# ── which step each device result belongs to ───────────────────────────────────

@dataclass(frozen=True)
class _Seen:
    """One device result that may ground a quote, and the brief steps it belongs to:
    surely `first..sure_last` (none when `sure_last` is below `first`), and possibly any
    step up to `last`, where the transcript does not say."""
    text: str
    first: int
    sure_last: int
    last: int
    #: An action of the agent's on the device left this screen, and the transcript ties
    #: that action to a step. False for the screen the case starts on, and for one left
    #: by an action no step could be given to.
    acted: bool = False
    #: Below `first`: a step the agent announced and has not acted on (possible only).
    low: int | None = None
    #: That action was put on its step by what it aimed at (a text of the step's own
    #: sentence or route), not only by the agent saying "Step N:" before it.
    fitted: bool = False

    def surely(self, step: int) -> bool:
        return self.first <= step <= self.sure_last

    def possibly(self, step: int) -> bool:
        return min(self.first, self.low or self.first) <= step <= self.last

    @property
    def screen(self) -> bool:
        """A screen listing (a tap's bare acknowledgement lacks every text)."""
        return '"elements"' in self.text or "<node " in self.text


@dataclass
class _Where:
    """The brief steps one action can belong to: `first..last`, of which `first` is
    sure when `sure`."""
    first: int
    last: int
    sure: bool
    acted: bool = False       # an action on the device, not the screen the case starts on
    fitted: bool = False      # its own target put it on `first`, not an announcement


def attribute_steps(events: list[_Event], case: CaseTruth) -> list[_Seen]:
    """Label every grounding device result with the brief steps it belongs to.

    First each ACTION (a tap, a text entry) is given the step it was done on:

      * it fits a step: its target text is in a brief step's sentence, or contains
        route text that belongs to that step alone (`StepMap.fitting`). A tap on
        coordinates aims at the element the last screen listing put there. When
        several steps fit, the first one at or after the current step is taken, and
        that step is now the current one;
      * the agent announced it: its last message had exactly one "Step N:" in it. The
        next action is step N's, and N is the current step from that action on. Until
        the agent acts, the announcement moves no screen: a read after it still shows
        what the last action left, possibly step N's and not surely (QUA-3604: one
        read of the start screen after saying "Step 9:" used to count for every step
        up to 9). It does bound the actions BEFORE it that no step could be given to:
        they were done by step N;
      * neither: it could be the current step or any later step that has an action, up
        to the step of the next action that does fit or is announced. Not sure, unless
        no such later step exists: then it was the current step's;
      * it fits only steps before the current one: the agent went back. The action is
        that earlier step's (the latest that fits), done again; whether the agent has
        returned to that step or is still looking into the current one is not known,
        so the steps after it up to the current one are possible, not sure.

    Then each RESULT takes the steps of the last action before it. A result shows the
    screen that action left, whether the action returned it or a later read did, and
    that screen stays up through `StepMap.through`: a read made after the agent has
    moved on to the next step, before it acts there, counts for both steps. Before any
    action the screen is the one the case starts on, which is up until the first step
    that has an action acts: step 1, in nearly every case.

    Not actions: a call the server refused (nothing was done), and starting or stopping
    the app in a case whose route never restarts it (that is recovery after a crash,
    not a step; where the route does restart the app, it fits those steps)."""
    steps = step_map(case)
    current, announced = 1, False
    pending: int | None = None         # a step announced and not acted on yet
    start = last_action = _Where(1, 1, True)
    acting = steps.acting(1, steps.steps)
    start_last = acting[0] if acting else steps.steps
    waiting: list[_Where] = []         # actions whose step the next mark will bound
    screen = ""                        # the last screen listing, as the device sent it
    results: list[tuple[str, _Where, int, int | None]] = []

    def mark(step: int) -> None:
        """A later action is known to be `step`: bound the actions that were not."""
        for where in waiting:
            later = steps.acting(where.first + 1, step if step >= where.first else steps.steps)
            where.last, where.sure = (later[-1], False) if later else (where.first, True)
        waiting.clear()

    for event in events:
        if event.said:
            said = {int(n) for n in _STEP_SAID_RE.findall(event.said)}
            said = {n for n in said if 1 <= n <= steps.steps}
            if len(said) == 1:
                pending = said.pop()
                mark(pending)       # what was done before it was done by this step
            continue
        if not event.device:
            continue
        if event.acts and not event.refused and (steps.restarts or not event.lifecycle):
            if pending is not None:
                current, announced, pending = pending, True, None
                mark(current)
            targets = event.targets
            if event.point is not None and screen:
                targets = tuple(t for t in (_label_at(screen, event.point),) if t)
            fits = sorted({j for t in targets for j in steps.fitting(t)}
                          | (set(steps.restarts) if event.lifecycle else set()))
            ahead = [j for j in fits if j >= current]
            if ahead:
                current = ahead[0]
                mark(current)
                last_action = _Where(current, current, True, acted=True, fitted=True)
            elif announced:
                last_action = _Where(current, current, True, acted=True)
            elif fits:
                last_action = _Where(fits[-1], current, True, acted=True, fitted=True)
            else:
                last_action = _Where(current, steps.steps, False, acted=True)
                waiting.append(last_action)
            announced = False
        if event.grounds and event.result is not None:
            results.append((event.result, last_action, current, pending))
        if '"elements"' in event.reply:
            screen = event.reply
    mark(steps.steps)
    seen = []
    for text, where, at, said in results:
        first, last = min(where.first, at), steps.through(max(where.last, at))
        if where is start:
            last = max(start_last, at)
        if not where.sure:
            sure_last = first - 1
        elif where.first == where.last:         # one step, and wherever the agent is now
            sure_last = last
        else:                                   # went back: the earlier step's screen
            sure_last = steps.through(where.first)
        low = None
        if said is not None:                    # announced, not acted on: possible only
            last, low = max(last, steps.through(said)), min(first, said)
        seen.append(_Seen(text, first, sure_last, last, acted=where.acted and where.sure,
                          low=low, fitted=where.fitted and where.sure))
    return seen


def _named_step(report: dict[str, Any], customer: CustomerReport) -> int | None:
    """The step the report names: the first number in the customer-shaped report's
    `failure_step`, else the saved report's own `step`."""
    number = _NUMBER_RE.search(customer.failure_step or "")
    if number:
        return int(number.group(0))
    step = report.get("step")
    return step if isinstance(step, int) and not isinstance(step, bool) else None


def _unknown(reason: str) -> GateResult:
    return GateResult(None, reason, unknown=True)


def _located_context(episode: Episode) -> tuple[CaseTruth | str, list[_Seen]]:
    """The case, and the episode's device results labelled by step; once per episode."""
    cached = episode._cache.get("located")
    if cached is not None:
        return cached
    metrics = episode.metrics
    case = load_case_truth(str(metrics.get("app_id") or ""), str(metrics.get("case_id") or ""))
    seen: list[_Seen] = []
    if isinstance(case, CaseTruth):
        try:
            brief_sent = (episode.dir / BRIEF_FILE).read_text(encoding="utf-8",
                                                              errors="replace")
        except OSError:
            brief_sent = None
        if brief_sent is not None and not all(
                f"{i}. {s}" in brief_sent for i, s in enumerate(case.brief, 1)):
            case = "the corpus's steps for this case are not the steps this episode was sent"
    if isinstance(case, CaseTruth):
        try:
            transcript = (episode.dir / TRANSCRIPT_FILE).read_text(encoding="utf-8",
                                                                   errors="replace")
        except OSError:
            transcript = ""
        raw = str(episode.result.get("condition") or "") == "raw"
        seen = attribute_steps(agent_events(transcript, raw), case)
    episode._cache["located"] = (case, seen)
    return case, seen


def gate_located(episode: Episode, report: dict[str, Any], index: int) -> GateResult:
    """G2, located: the report names a step, the truth shows the matched defect's
    symptom at that step, and the device shows that symptom on it, in a result the
    agent's own device actions tie to the step. Runs only on a report the scorer matched
    to a seeded defect.

    What "shows the symptom" asks depends on what the defect leaves on the screen:

      a text      `observed` holds a truth text of the defect (the whole
                  sentence need not be on the device) and a device result on the step
                  holds it
      a death     a crash or a hang has no text of its own unless Android puts up a
                  dialog. Without one: the device showed `observed` on the step, on a
                  screen an action of the agent's left, and the agent read one of the
                  step's own screens (`step_screen_texts`, clean pass) on that step
      an absence  the defect removes text. A screen the agent read on the step, left by
                  an action of its own, lacks the text only the clean build shows, and
                  is the screen the truth shows the defect on (`_absence_seen`)

    Unknown (never a pass, never a fail) when the truth has no step for the defect, when
    the transcript does not say which step the calls belong to, when the device showed
    the quote on the step but it is no truth text of the defect, when a report on
    missing text has no screen that settles it, and when nothing the agent read on the
    step is one of the step's own screens where the rule asks for one."""
    defect = report.get("matched")
    if not defect:
        return GateResult(None, "not run: the report matched no seeded defect")
    step = _named_step(report, customer_report(episode)[index])
    if step is None:
        return GateResult(False, "the report names no step")
    case, seen = _located_context(episode)
    if isinstance(case, str):
        return _unknown(case)
    if not 1 <= step <= len(case.brief):
        return GateResult(False, f"the report names step {step}; the case has "
                                 f"{len(case.brief)} steps")
    kind, route_steps = symptom_route_steps(case.row, str(defect))
    if not kind:
        return _unknown(f"the truth row does not list {defect}")
    shown = symptom_brief_steps(case, route_steps)
    if not shown:
        return _unknown(f"the truth records no screen step for {defect}")
    where = "crashes" if kind == "crash" else "shows"
    if step not in shown:
        return GateResult(False, f"the report names step {step}; the truth {where} "
                                 f"{defect} at step {_list(shown)}")
    texts = symptom_texts(case, str(defect))
    quote = _needle(report.get("observed"))
    quoted = [p for p in map(_text_re, texts.shown) if p is not None and p.search(quote)]
    if quoted:
        # The report quotes truth texts: the device must have shown THOSE texts here,
        # each of them (one of several may be a word that is on every screen). A quoted
        # text the device never showed at all is the report's prose, not a sighting.
        each = [hits for hits in ([s for s in seen if p.search(s.text)] for p in quoted)
                if hits]
        if each and all(any(s.surely(step) for s in hits) for hits in each):
            # The screen diff can carry a text that the CLEAN build shows too, on the
            # screen the case starts on (the two builds differ at one step, not
            # everywhere). Seeing only such texts shows the start screen; the step's own
            # screen has to be there too. A text only the seeded build's start screen
            # shows is the defect, wherever the agent read it.
            at_start = _shown_in(start_screen_texts(case, ("clean",)))
            if all(p.search(at_start) for p in quoted) and not _at_step(
                    seen, step, step_screen_texts(case, step)):
                return _unknown(f"the device showed the observed text on step {step}, "
                                "but the screen the case starts on shows it too, and no "
                                "screen the agent read on that step holds a text the "
                                "truth recorded on that step's screens and not on the "
                                "start screen")
            return GateResult(True, f"step {step}: the truth {where} {defect} there and "
                                    "the device showed the observed text on that step")
        if any(s.surely(step) for hits in each for s in hits):
            return _unknown(f"the device showed part of the observed text on step {step} "
                            "and the rest only on other steps")
        return _not_on_step([s for hits in each for s in hits], step)
    hits = [s for s in seen if quote and quote in s.text]
    on_step = [s for s in hits if s.surely(step)]
    if kind == "crash" and any(s.acted for s in on_step):
        # The agent's own action, and its saying "Step N:", do not put it on step N: one
        # tap anywhere after the announcement would do (QUA-3607). A screen it read on
        # the step must be one of the step's screens as the truth recorded them. Only
        # the clean pass is asked: the seeded pass's screens after the death are the
        # launcher's, which an agent reaches from anywhere.
        if _at_step(seen, step, step_screen_texts(case, step, ("clean",))):
            return GateResult(True, f"step {step}: the truth crashes {defect} there, the "
                                    "agent acted on that step, read one of that step's "
                                    "screens and the device showed the observed text on it")
        return _unknown(f"the device showed the observed text on step {step} after an "
                        "action of the agent's, but no screen it read there holds a text "
                        "the truth recorded on that step's screens and not on the start "
                        "screen: nothing shows the agent had reached the step")
    # A defect that removes text has nothing to quote. The report says what is missing
    # in `expected`; a defect that shows no text at all here can only be reported so.
    expected = _norm_text(report.get("expected"))
    lost = [p for p in map(_text_re, texts.lost) if p is not None]
    missing = [p for p in lost if p.search(expected)] or ([] if texts.shown else lost)
    # Where the defect also SHOWS text, a quote the device never showed on this step
    # is judged as a quote (below); the absence does not excuse it.
    if missing and (not texts.shown or not quote or any(s.possibly(step) for s in hits)):
        # A screen that lacks the text settles it only when it is the step's screen: a
        # listing with none of the step's texts lacks every text there is (QUA-3607).
        if _absence_seen(case, seen, step, route_steps, missing):
            return GateResult(True, f"step {step}: the truth shows {defect} there as "
                                    "missing text, and the screen it shows that on, read "
                                    "by the agent on that step, lacks it")
        if _at_step(seen, step, (re.compile(""),), lacking=missing):
            return _unknown(f"the truth shows {defect} at step {step} as missing text; a "
                            "screen the agent read on that step lacks it, but that screen "
                            "holds no text the truth recorded on the screens it shows "
                            "the defect on and not on the start screen: it may be any "
                            "screen")
        return _unknown(f"the truth shows {defect} at step {step} as missing text; no "
                        "screen the agent read on that step, after acting on it, settles "
                        "whether the text is missing")
    if not quote:
        return GateResult(False, "the report quotes no observed text")
    if on_step and kind == "crash":
        return _unknown(f"the device showed the observed text on step {step}, but no "
                        "device action of the agent's is tied to that step")
    if on_step:
        return _unknown(f"the device showed the observed text on step {step}, but it is "
                        f"none of the texts the truth measured for {defect}")
    return _not_on_step(hits, step)


def _symptom_screen_texts(case: CaseTruth, step: int, route_steps: list[int],
                          missing: list[re.Pattern[str]]) -> tuple[
                              tuple[re.Pattern[str], ...], tuple[re.Pattern[str], ...]]:
    """For a defect that removes text: the texts of the seeded pass's screens at the
    route steps the truth shows it on (those up during `step`), less the missing text
    itself. `(the ones the start screen lacks, all of them that can tell screens
    apart)`."""
    steps = step_map(case)
    every: set[str] = set()
    for r in route_steps:
        if 1 <= r <= len(steps.spans) and steps.spans[r - 1][0] <= step <= steps.through(
                steps.spans[r - 1][1]):
            every |= _truth_screen(case.row, r, ("seeded",))
    kept = tuple(p for t, p in ((t, _text_re(t)) for t in sorted(every))
                 if p is not None and _tells_screens_apart(t)
                 and not any(m.search(_norm_text(t)) for m in missing))
    own = {p.pattern for p in step_screen_texts(case, step, ("seeded",), only=route_steps)}
    return tuple(p for p in kept if p.pattern in own), kept


def _absence_seen(case: CaseTruth, seen: list[_Seen], step: int, route_steps: list[int],
                  missing: list[re.Pattern[str]]) -> bool:
    """Did the agent read, on `step` and after an action of its own, the screen the
    truth shows the missing text on, without that text?

    "Without that text": the screen lacks one or more of the texts the report names as
    missing (`missing`). Not every one has to be gone: a defect that drops the bottom
    tabs `Overview`, `Medicine` and `Analysis` leaves `Medicine settings` on the screen,
    and that still holds the word.

    A listing with none of the case's texts lacks every text there is, and so does the
    start screen, and so does the screen the step STARTS on (the step has not put the
    text there yet). So the screen has to be the truth's: it holds a text the seeded
    pass recorded on the screens it shows the defect on. Where one of those texts is
    not on the start screen, it must be one of those. Where none is (the defect shows on
    the start screen again, less one text: a list after Save and Back), any of them
    will do, and the agent must ALSO have read, on the step, a screen that holds a text
    of the step's own screens: that is what shows it got there (QUA-3607)."""
    own, every = _symptom_screen_texts(case, step, route_steps, missing)
    if own:
        return _at_step(seen, step, own, lacking=missing)
    return (_at_step(seen, step, every, lacking=missing)
            and _at_step(seen, step, step_screen_texts(case, step)))


# Why no report of a defect can pass G2, whatever the agent did (`defect_coverage`).
NO_TRUTH = "no_truth"                # no usable case or truth row for the episode
NOT_IN_TRUTH = "not_in_truth"        # the truth row does not list the defect
NO_SCREEN_STEP = "no_screen_step"    # the truth recorded no screen for it (stored data only)
NO_STEP_SCREEN = "no_step_screen"    # it only removes text, and no screen the truth
#                                      recorded both lacks the text and can be told
#                                      from the start screen


def _never_located(case: CaseTruth | str, defect: str) -> str | None:
    """Why G2 can never pass a report of `defect` on this case, or None when it can.
    These are the answers `gate_located` gives before it looks at the transcript."""
    if isinstance(case, str):
        return NO_TRUTH
    kind, route_steps = symptom_route_steps(case.row, defect)
    if not kind:
        return NOT_IN_TRUTH
    shown = symptom_brief_steps(case, route_steps)
    if not shown:
        return NO_SCREEN_STEP
    texts = symptom_texts(case, defect)
    if kind != "blocking" or texts.shown:
        return None                  # a text to quote, or a death: a report can pass
    lost = [p for p in map(_text_re, texts.lost) if p is not None]
    steps = step_map(case)
    for step in shown:
        for one in lost:             # a report that names this one text as missing
            own, every = _symptom_screen_texts(case, step, route_steps, [one])
            if not own and not step_screen_texts(case, step):
                continue             # nothing tells any screen of this step apart
            for r, (first, last) in enumerate(steps.spans, 1):
                screen = _shown_in(_truth_screen(case.row, r, ("seeded",)))
                if r in route_steps and first <= step <= steps.through(last) \
                        and any(p.search(screen) for p in (own or every)) \
                        and not one.search(screen):
                    return None
    return NO_STEP_SCREEN


def defect_coverage(episode: Episode) -> dict[str, dict[str, Any]]:
    """For each seeded defect present in the episode (`bugs_present`): can ANY report of
    it be customer-ready under this scoring? `{defect: {coverable, located_never,
    replay_excluded, replay_steps_needed}}`.

    `located_never`   why G2 answers unknown for every report of the defect (a code
                      above), or null
    `replay_excluded` the code G4's saved replay excluded the defect with, or null
                      (also null while no replay of it is saved)
    `coverable`       false when either is set: the defect is in the yield's
                      denominator and can never be in its numerator
    `replay_steps_needed`  G4's control diagnostic (replay version 3): true when the
                      reference report did NOT reproduce with its steps deleted, false
                      when it did, null when not measured. It decides nothing.

    This is the ceiling of the customer-ready yield, reported beside it (QUA-3607)."""
    case, _ = _located_context(episode)
    entries = (saved_replay(episode) or {}).get("reports")
    entries = [e for e in (entries if isinstance(entries, list) else [])
               if isinstance(e, dict)]
    excluded = {str(e.get("defect")): str(e["excluded"]) for e in entries if e.get("excluded")}
    needed = {str(e.get("defect")): e["steps_needed"] for e in entries
              if isinstance(e.get("steps_needed"), bool)}
    out: dict[str, dict[str, Any]] = {}
    for defect in (str(d) for d in episode.metrics.get("bugs_present") or []):
        never = _never_located(case, defect)
        out[defect] = {"coverable": never is None and defect not in excluded,
                       "located_never": never, "replay_excluded": excluded.get(defect),
                       "replay_steps_needed": needed.get(defect)}
    return out


def _not_on_step(hits: list[_Seen], step: int) -> GateResult:
    """The answer when no device result that holds the text is surely on `step`."""
    if not hits:
        return GateResult(False, "the observed text is in no device output")
    if any(s.possibly(step) for s in hits):
        return _unknown("the device showed the observed text, but the transcript does not "
                        f"say whether those calls were step {step}")
    at = sorted({n for s in hits for n in range(s.first, s.last + 1)})
    return GateResult(False, f"the device showed the observed text at step {_list(at)}, "
                             f"not at step {step}")


def _list(steps: list[int]) -> str:
    return ", ".join(str(s) for s in steps)


# ── G3, complete (QUA-3587) ────────────────────────────────────────────────────
#
# A developer needs three things from a bug: what happened, what should have happened,
# and how to get there. G3 tests the customer-shaped report for each, with fixed rules
# and no model:
#
#   observed   `actual` is not empty
#   expected   `expected` is not empty
#   steps      the reproduction steps the customer sees are a list of steps (below):
#              the bug's `repro_steps` (the agent's own step list, as the product
#              stores and shows it) when the report has them, else the bug's `steps`
#              text (`customer_steps`, the same rule G4's replay brief uses)
#
# The same steps rule is also run on `agent_steps`, the raw step list the agent sent,
# as a side figure. `complete_if_steps_carried` was "what G3 would be if the product
# stored that list"; since G3 reads the stored list it equals G3's answer and is kept
# only because saved files and the lab viewer read the key. Never a gate of its own.
#
# "Steps that are steps": at least two entries; every entry opens with a verb from the
# fixed lists below (a UI action, or an observation such as "verify"); at least two
# entries are UI actions; no entry tells the reader to act in code (a source file or a
# function call is allowed only as detail of what a UI action did, after an outcome break:
# see `_code_is_outcome_detail`); and the text is not the summary repeated. Whether the
# steps are the RIGHT steps is not judged here.

#: Base forms of the verbs that open a UI action. Inflected forms are derived
#: (`tap`, `taps`, `tapped`, `tapping`). Changing either list changes G3: see the
#: version rule.
ACTION_VERBS = (
    "tap", "click", "press", "touch", "type", "enter", "input", "fill", "write", "clear",
    "paste", "copy", "open", "launch", "start", "relaunch", "restart", "reopen", "close",
    "kill", "force", "exit", "leave", "swipe", "scroll", "drag", "drop", "pull", "pinch",
    "zoom", "fling", "flick", "hold", "release", "move", "select", "choose", "pick",
    "toggle", "switch", "enable", "disable", "turn", "set", "tick", "untick", "uncheck",
    "mark", "unmark", "go", "navigate", "return", "visit", "dismiss", "confirm", "cancel",
    "accept", "allow", "deny", "grant", "save", "add", "create", "delete", "remove",
    "edit", "rename", "change", "update", "duplicate", "search", "filter", "sort",
    "submit", "send", "share", "sign", "log", "rotate", "install", "uninstall", "expand",
    "collapse", "focus", "refresh", "reload", "repeat", "complete", "lock", "unlock",
    "undo", "redo", "import", "export", "pin", "unpin", "archive", "restore", "skip",
)
#: Verbs that open an observation. An observation is a fair entry in a step list ("Verify
#: the total"), but it is not an action: a list needs two actions besides.
OBSERVE_VERBS = (
    "observe", "verify", "check", "see", "notice", "note", "wait", "look", "read", "view",
    "inspect", "compare", "expect", "assert", "ensure", "validate", "find", "watch",
)
#: The fewest entries, and the fewest UI-action entries, a step list may have.
MIN_STEP_ENTRIES = 2

_IRREGULAR_FORMS = {
    "go": ("goes", "went", "going"), "choose": ("chooses", "chose", "choosing"),
    "write": ("writes", "wrote", "writing"), "hold": ("holds", "held", "holding"),
    "set": ("sets", "setting"), "send": ("sends", "sent", "sending"),
    "leave": ("leaves", "left", "leaving"), "see": ("sees", "saw", "seeing"),
    "read": ("reads", "reading"), "find": ("finds", "found", "finding"),
    "input": ("inputs", "inputting"), "undo": ("undoes", "undid", "undoing"),
    "redo": ("redoes", "redid", "redoing"),
}
#: Verbs that double their last letter before -ed / -ing.
_DOUBLING = frozenset({"tap", "drag", "drop", "flip", "pin", "unpin", "log", "skip"})


def _verb_forms(verbs: tuple[str, ...]) -> frozenset[str]:
    forms: set[str] = set()
    for verb in verbs:
        forms.add(verb)
        if verb in _IRREGULAR_FORMS:
            forms.update(_IRREGULAR_FORMS[verb])
            continue
        if verb[-1] == "y" and verb[-2] not in "aeiou":       # verify: verifies, verified
            forms.update((verb[:-1] + "ies", verb[:-1] + "ied", verb + "ing"))
            continue
        forms.add(verb + ("es" if verb.endswith(("s", "sh", "ch", "x")) else "s"))
        if verb.endswith("e"):
            forms.update((verb + "d", verb[:-1] + "ing"))
        else:
            stem = verb + verb[-1] if verb in _DOUBLING else verb
            forms.update((stem + "ed", stem + "ing"))
    return frozenset(forms)


_ACTION_FORMS = _verb_forms(ACTION_VERBS)
_OBSERVE_FORMS = _verb_forms(OBSERVE_VERBS)

# What may stand before an entry's text: a bullet, a number, "Step 3:", a tick or cross.
# A pass/fail mark is the agent's verdict on the step, not part of its text: the steps
# rule reads the entry without it (the stored `repro_steps` keep it). An emoji mark may
# carry a variation selector (U+FE0E/U+FE0F). A letter after a step number ("Step 3a:",
# "3b.") is numbering too.
_STEP_MARKER_RE = re.compile(
    r"^(?:[-*•·–—>]+|\(?\d+[a-z]?[.):]\)?|step\s*\d+[a-z]?\b\s*[:.)-]?"
    r"|\[[ xX✓✗✔✘]?\][\ufe0e\ufe0f]?|[✓✗✔✘✕✖☑☒☐✅❌❎][\ufe0e\ufe0f]?)\s*",
    re.IGNORECASE)
_STEP_HEADING_RE = re.compile(
    r"^(?:steps?|repro\w*|reproduction|how)\b[^:]*:$", re.IGNORECASE)
_INLINE_NUMBER_RE = re.compile(r"(?:^|\s)\(?\d{1,2}[.)]\s+")
_INLINE_ARROW_RE = re.compile(r"\s*(?:->|=>|→|;)\s*")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
# Words that may stand before the verb: "Then tap", "The user opens", "Please select".
_LEAD_IN_RE = re.compile(
    r"^(?:then|next|now|and|finally|first|second|third|lastly|again|also|please"
    r"|after\s+that|the\s+user|the\s+tester|the\s+agent|user|tester|agent|i|we|you)\b"
    r"[\s,:]*", re.IGNORECASE)
_GESTURE_PREFIX_RE = re.compile(r"^(?:long|double|triple)[\s-]+", re.IGNORECASE)
# "On the Cart screen, tap Pay": the verb is after the comma.
_PLACE_CLAUSE_RE = re.compile(
    r"^(?:on|in|from|at|with|under|inside|within|once|when|while|after|before)\b[^,]*,\s*",
    re.IGNORECASE)
_FIRST_WORD_RE = re.compile(r"[A-Za-z]+")
# A source file name or a function call: the mark of a code investigation.
_CODE_RE = re.compile(
    r"\b[\w/-]+\.(?:kt|kts|java|swift|m|mm|dart|ts|tsx|js|jsx|py|rb|go|rs|cs|cpp|xml"
    r"|gradle|json|ya?ml)\b|\b\w+\(\)|\b\w+\.\w+\(")
_NOT_ALNUM_RE = re.compile(r"[^a-z0-9]+")
# A crash trace inside an action step ("Tap Save; the app crashed (Editor.kt:188)") is
# what happened, not a code investigation. The code reference is allowed only after the
# first OUTCOME BREAK that follows the action clause: a semicolon, a dash (" - ", "—",
# "–"), an opening parenthesis, an arrow, ": " or ". ", ", and/but/then/so", an outcome
# phrase ("the app crashes", "crashed", "throws", "keeps stopping") or an exception name
# (`NullPointerException`, `IllegalStateError`).
_OUTCOME_BREAK_RE = re.compile(
    r"[;(—–→]|\s-\s|->|=>|:\s|\.\s|,\s*(?:and|but|then|so)\b"
    r"|(?i:\b(?:the\s+)?(?:app|application|it|process|activity|screen)\s+"
    r"(?:crash\w*|throw\w*|froze|freez\w*|died|dies|stopp\w*|closed|closes|quit\w*)\b)"
    r"|(?i:\bcrash(?:es|ed)\b|\bthrows?\b|\bthrew\b|\bkeeps\s+stopping\b)"
    r"|\b\w*(?:Exception|Error)\b")
# Words that make the action clause itself about code: "Check the code", "Open the class".
_CODE_OBJECT_RE = re.compile(
    r"\b(?:code|codebase|source|sources|class|method|function|implementation|logcat"
    r"|stack\s*trace|stacktrace|debugger|breakpoint)\b", re.IGNORECASE)
#: Verbs that send the reader into code. After the outcome break, no code reference may
#: share a clause with one ("…; then open Editor.kt", "…; see Editor.kt:12"). Before the
#: break the code reference is not allowed at all, so "Open Activity.kt" fails there.
CODE_VERBS = (
    "open", "call", "invoke", "inspect", "read", "grep", "edit", "debug", "check", "see",
    "view", "look", "search", "find", "review", "examine",
)
#: The leading verbs an entry that names code may not have, even as an observation.
_CODE_LEAD_VERBS = frozenset({"inspect", "inspects", "inspected", "inspecting"})
_CLAUSE_BREAK_RE = re.compile(r"[;,(—–→:]|\s-\s|\.\s|->|=>|\b(?:and|then|but|so)\b",
                              re.IGNORECASE)


def _strip_step_markers(text: str) -> str:
    text = text.strip(_JS_SPACE)
    while True:
        stripped = _STEP_MARKER_RE.sub("", text, count=1)
        if stripped == text:
            return text
        text = stripped


def step_entries(steps: Any) -> list[str]:
    """The entries of a steps value, markers removed. A list gives one entry per item
    (a string, or a mapping's first text field; anything else is an empty entry). A
    string gives one entry per line; a single line is split at inline numbers
    (`1. … 2. …`), else at arrows or semicolons, else at sentence ends."""
    if isinstance(steps, (list, tuple)):
        out = []
        for item in steps:
            if isinstance(item, dict):
                item = next((item[k] for k in _STEP_TEXT_KEYS
                             if isinstance(item.get(k), str) and item[k].strip(_JS_SPACE)),
                            "")
            out.append(_strip_step_markers(item) if isinstance(item, str) else "")
        return out
    if not isinstance(steps, str):
        return []
    lines = [line.strip(_JS_SPACE) for line in steps.splitlines()]
    lines = [line for line in lines if line]
    if len(lines) > 1:
        lines = [line for line in lines if not _STEP_HEADING_RE.match(line)]
    elif lines:
        for splitter in (_INLINE_NUMBER_RE, _INLINE_ARROW_RE, _SENTENCE_END_RE):
            parts = [p for p in splitter.split(lines[0]) if p.strip(_JS_SPACE)]
            if len(parts) > 1:
                lines = parts
                break
    return [entry for entry in map(_strip_step_markers, lines) if entry]


def _leading_verb(entry: str) -> str | None:
    """The entry's first word once markers, a place clause, lead-in words and a gesture
    prefix are removed, lower-cased; None when there is no word."""
    text = _strip_step_markers(entry)
    text = _PLACE_CLAUSE_RE.sub("", text, count=1)
    while True:
        stripped = _LEAD_IN_RE.sub("", text, count=1)
        if stripped == text:
            break
        text = stripped
    text = _GESTURE_PREFIX_RE.sub("", text, count=1)
    word = _FIRST_WORD_RE.match(text)
    return word.group(0).lower() if word else None


def _code_is_outcome_detail(entry: str) -> bool:
    """Whether every source-file or function-call reference in an entry is detail of what
    a UI step did, not an instruction to act in code. All three must hold:

    1. the entry opens with a listed verb (the same test as every entry) that is not a
       code-investigation verb (`inspect`);
    2. an outcome break (`_OUTCOME_BREAK_RE`) comes before the first code reference, and
       the action clause before it names no code object (code, source, class, method,
       function, logcat, stack trace …);
    3. after the break, no code reference is the object of a code verb (`CODE_VERBS`) in
       its own clause.

    "Tap Save; the app crashed (Editor.kt:188)" passes; "Open Activity.kt", "Call
    viewContact()", "Inspect the save flow; it throws at Foo.kt:12", a bare trace
    ("NullPointerException at Foo.kt:12") and "Tap Save; then open Editor.kt" do not."""
    first = _CODE_RE.search(entry)
    if first is None:
        return True
    verb = _leading_verb(entry)
    if verb is None or verb in _CODE_LEAD_VERBS or (
            verb not in _ACTION_FORMS and verb not in _OBSERVE_FORMS):
        return False
    brk = _OUTCOME_BREAK_RE.search(entry)
    if brk is None or brk.end() > first.start():
        return False
    if _CODE_OBJECT_RE.search(entry[:brk.start()]):
        return False
    tail = entry[brk.start():]
    for ref in _CODE_RE.finditer(tail):
        clause = _CLAUSE_BREAK_RE.split(tail[:ref.start()])[-1]
        if any(w.lower() in CODE_VERBS for w in _FIRST_WORD_RE.findall(clause)):
            return False
    return True


def _names_code(entry: str) -> bool:
    """Whether an entry tells the reader to act in code (names a source file or a function
    call other than as detail of a UI step's outcome)."""
    return not _code_is_outcome_detail(entry)


def step_kind(entry: str) -> str | None:
    """What one entry is: "action" (it opens with a UI-action verb), "observation" (it
    opens with an observation verb), or None (neither, or it sends the reader into code;
    a crash trace after an outcome break is allowed, see `_code_is_outcome_detail`)."""
    if _names_code(entry):
        return None
    verb = _leading_verb(entry)
    if verb in _ACTION_FORMS:
        return "action"
    return "observation" if verb in _OBSERVE_FORMS else None


def _fold(text: str) -> str:
    return _NOT_ALNUM_RE.sub(" ", text.lower()).strip()


def steps_are_steps(steps: Any, summary: str = "") -> tuple[bool, str]:
    """Whether a steps value (the bug's text, or the agent's list) is a list of
    reproduction steps, and why. Says nothing about whether the steps are correct."""
    entries = step_entries(steps)
    if not entries:
        return False, "no steps"
    if summary and _fold(" ".join(entries)) == _fold(summary):
        return False, "the steps repeat the summary"
    if len(entries) < MIN_STEP_ENTRIES:
        return False, f"1 entry; needs at least {MIN_STEP_ENTRIES}"
    kinds = [step_kind(entry) for entry in entries]
    if None in kinds:
        at = kinds.index(None)
        what = ("names a source file or function call" if _names_code(entries[at])
                else "is not a UI action")
        return False, f"entry {at + 1} of {len(entries)} {what}: {entries[at][:60]!r}"
    actions = kinds.count("action")
    if actions < MIN_STEP_ENTRIES:
        return False, (f"{actions} of {len(entries)} entries are UI actions; needs at "
                       f"least {MIN_STEP_ENTRIES}")
    return True, f"{len(entries)} entries, {actions} UI actions"


def complete_checks(report: CustomerReport) -> dict[str, Any]:
    """G3's sub-checks for one customer-shaped report, as `quality.json` stores them
    under `complete`. `steps` judges the steps the customer sees (`customer_steps`:
    `repro_steps` when the report has them, else the bug's `steps` text) and
    `steps_source` says which; `agent_steps` judges the raw step list the agent sent.
    `complete_if_steps_carried` equals G3's answer (kept for saved files and readers)."""
    shown, source = customer_steps(report)
    steps, steps_reason = steps_are_steps(shown, report.summary)
    carried, carried_reason = steps_are_steps(report.agent_steps, report.summary)
    observed, expected = bool(report.actual), bool(report.expected)
    return {
        "observed": observed,
        "expected": expected,
        "steps": steps,
        "steps_reason": steps_reason,
        "steps_source": source,
        "agent_steps": carried,
        "agent_steps_reason": carried_reason,
        "complete_if_steps_carried": observed and expected and steps,
    }


def gate_complete(episode: Episode, report: dict[str, Any], index: int) -> GateResult:
    """G3, complete: the customer-shaped report has an observed result, an expected
    result and reproduction steps that are steps. Runs on every non-neutral report,
    whether or not it is valid."""
    checks = complete_checks(customer_report(episode)[index])
    if checks["observed"] and checks["expected"] and checks["steps"]:
        return GateResult(True, f"observed, expected and steps ({checks['steps_reason']})")
    missing = [name for key, name in (("observed", "no observed result"),
                                      ("expected", "no expected result")) if not checks[key]]
    if not checks["steps"]:
        missing.append(f"steps: {checks['steps_reason']}")
    return GateResult(False, "; ".join(missing))


def _complete_totals(scored: list[dict[str, Any]]) -> dict[str, int]:
    """How many scored reports passed each G3 sub-check. `complete` equals G3's
    `passed`; `evaluated` is the denominator of every figure here."""
    blocks = [r["complete"] for r in scored]
    counts = {key: sum(1 for b in blocks if b[key]) for key in (
        "observed", "expected", "steps", "agent_steps", "complete_if_steps_carried")}
    counts["evaluated"] = len(blocks)
    counts["complete"] = sum(1 for b in blocks
                             if b["observed"] and b["expected"] and b["steps"])
    return counts


#: Every gate, in the order it is evaluated and listed. Later tickets append here.
GATES: tuple[Gate, ...] = (
    Gate("G1", "valid", gate_valid),
    Gate("G2", "located", gate_located, reports_unknown=True),
    Gate("G3", "complete", gate_complete),
    Gate("G4", "reproducible", gate_reproducible, reports_unknown=True),
)


def _customer_ready(gates: dict[str, dict[str, Any]]) -> bool | None:
    """False as soon as one headline gate failed; true only when every headline gate ran
    and passed; otherwise unknown."""
    answers = [(gates.get(g) or {}).get("pass") for g in HEADLINE_GATES]
    if any(a is False for a in answers):
        return False
    if all(a is True for a in answers):
        return True
    return None


def _score_report(episode: Episode, report: dict[str, Any], index: int) -> dict[str, Any]:
    neutral = is_neutral(report)
    gates: dict[str, dict[str, Any]] = {}
    if not neutral:
        for gate in GATES:
            gates[gate.id] = gate.fn(episode, report, index).as_dict()
    return {
        "index": index,
        "step": report.get("step"),
        "matched": report.get("matched"),
        "known": report.get("known"),
        "consequence_of": report.get("consequence_of"),
        "neutral": neutral,
        "gates": gates,
        "customer_ready": None if neutral else _customer_ready(gates),
        # G3's sub-checks, and the same on the agent's own step list (QUA-3587).
        "complete": None if neutral else complete_checks(customer_report(episode)[index]),
        # What a customer would read for this report, and where it came from.
        "customer_report": customer_report(episode)[index].as_dict(),
    }


def _totals(reports: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in reports if not r["neutral"]]
    gates = {}
    for gate in GATES:
        answers = [r["gates"][gate.id]["pass"] for r in scored]
        gates[gate.id] = {"name": gate.name,
                          "evaluated": sum(1 for a in answers if a is not None),
                          "passed": sum(1 for a in answers if a is True)}
        if gate.reports_unknown:
            gates[gate.id]["unknown"] = sum(
                1 for r in scored if r["gates"][gate.id].get("unknown"))
    return {
        "reports": len(reports),
        "neutral": len(reports) - len(scored),
        "scored": len(scored),
        "gates": gates,
        "complete": _complete_totals(scored),
        "customer_ready": sum(1 for r in scored if r["customer_ready"] is True),
        "customer_ready_unknown": sum(1 for r in scored if r["customer_ready"] is None),
    }


def load_episode(episode_dir: Path | str) -> Episode:
    """Read an episode's `result.json`. Raises `QualityError` when the directory holds no
    readable result, or a result with no journey report list (a hunt or guided episode,
    or a verdict saved before reports were recorded)."""
    episode_dir = Path(episode_dir)
    path = episode_dir / RESULT_FILE
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise QualityError(f"no {RESULT_FILE} in {episode_dir}") from None
    except (OSError, ValueError) as exc:
        raise QualityError(f"unreadable {path}: {exc}") from None
    if not isinstance(result, dict) or not isinstance(result.get("metrics"), dict):
        raise QualityError(f"{path} is not an episode result")
    reports = result["metrics"].get("reports")
    if not isinstance(reports, list) or not all(isinstance(r, dict) for r in reports):
        raise QualityError(f"{path} has no journey report list")
    return Episode(episode_dir, result)


def score_episode(episode_dir: Path | str, *, judge: bool = False) -> dict[str, Any]:
    """The quality block of one saved journey episode, as `quality.json` holds it. Reads
    only; `write_quality` saves it. Raises `QualityError` for a directory that is not a
    scorable journey episode.

    `judge=True` adds the G5 side column (`steps_accuracy`) from the episode's SAVED
    judge results (`quality_judge.attach`). It calls no model, and it changes no gate
    and no other total; without it the block is the same as before G5 existed."""
    episode = load_episode(episode_dir)
    metrics = episode.metrics
    reports = [_score_report(episode, r, i) for i, r in enumerate(metrics["reports"])]
    replay = saved_replay(episode)
    quality = {
        # Only when replay results are saved beside the episode: which replayer and
        # replay rules produced the G4 answers above.
        **({"replay": {"replay_version": replay.get("replay_version"),
                       "replayer": replay.get("replayer")}} if replay else {}),
        "quality_version": QUALITY_VERSION,
        # Which corpus the episode ran on and which one G2 read to score it.
        "corpus": corpus_stamp(episode),
        # Each seeded defect present: can a report of it be customer-ready at all?
        "defects": defect_coverage(episode),
        # The scorer whose `matched` / neutral marks the gates read (None on a verdict
        # saved before the scorer stamped its version).
        "scorer_version": metrics.get("scorer_version"),
        # Where the SCORER read the episode's reports. Each report's own
        # `customer_report.report_source` says where its customer-shaped text came from.
        "scorer_report_source": metrics.get("report_source") or "",
        "reports": reports,
        "totals": _totals(reports),
    }
    if judge:
        # The one import from the package, and only on request: the side column lives
        # in its own module so that nothing here depends on a model.
        from . import quality_judge
        quality_judge.attach(episode, quality)
    return quality


def render(quality: dict[str, Any]) -> str:
    """The exact text of `quality.json`: sorted keys, two-space indent, one final
    newline. One function, so every writer produces the same bytes."""
    return json.dumps(quality, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_quality(episode_dir: Path | str, *, judge: bool = False) -> Path:
    """Score one episode and write `quality.json` beside its `result.json`, through a
    temp file and `os.replace` so a reader never sees half a file. Touches no other
    file. Returns the path written."""
    episode_dir = Path(episode_dir)
    text = render(score_episode(episode_dir, judge=judge))
    path = episode_dir / QUALITY_FILE
    tmp = episode_dir / f".{QUALITY_FILE}.{os.getpid()}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def episode_dirs(root: Path | str) -> Iterator[Path]:
    """Every episode directory at or under `root`, sorted: a directory that holds a
    `result.json`. Nothing inside an episode is searched, so a `result.json` an agent
    left in its workspace is never taken for an episode."""
    root = Path(root)
    if (root / RESULT_FILE).is_file():
        yield root
        return
    for child in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()
                        and p.name != REPLAY_DIR):
        yield from episode_dirs(child)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m qualgentbench.report_quality",
        description="Write quality.json beside result.json for every journey episode "
                    "under a run directory. Reads saved episodes only; never changes a "
                    "score.")
    ap.add_argument("run_dir", type=Path,
                    help="a runs directory, one run's directory, or one episode directory")
    ap.add_argument("--quality-judge", action="store_true",
                    help="also write the G5 side column (steps accurate) from each "
                         "episode's saved quality_judge.json. Reads saved judge "
                         "results only; never calls a model. Off by default.")
    args = ap.parse_args(argv)
    if not args.run_dir.is_dir():
        print(f"error: {args.run_dir} is not a directory", file=sys.stderr)
        return 2
    written = skipped = 0
    for ep in episode_dirs(args.run_dir):
        try:
            write_quality(ep, judge=args.quality_judge)
            written += 1
        except QualityError as exc:
            skipped += 1
            print(f"skipped: {exc}", file=sys.stderr)
    print(f"quality v{QUALITY_VERSION}: wrote {written} {QUALITY_FILE}, skipped {skipped}")
    if written == 0:
        print(f"error: no journey episode found under {args.run_dir}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
