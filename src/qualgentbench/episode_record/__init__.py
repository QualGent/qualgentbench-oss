"""The episode record, contract v1 (QUA-3824): the harness-neutral folder every adapter
writes and the only harness output the scorer may read. docs/episode-record.md is the
contract; the JSON schemas in `schemas/` are its machine-checkable half.

This module validates a record folder: each file against its schema, then the rules
that span files (ids that must resolve, the track and the verdict agreeing, capability
levels that the events must not contradict). It imports nothing else from the package,
so a scorer, a translator or an outside harness can use it without pulling in adapters.

    python -m qualgentbench.episode_record <record folder> [...]
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

from jsonschema import Draft202012Validator

CONTRACT_VERSION = 1

SCHEMA_DIR = Path(__file__).with_name("schemas")

#: Files the bench writes. No harness writes or can change them.
BENCH_FILES = ("episode.json", "device_facts.json")
#: Files the adapter writes (its translator, and capabilities.json from its manifest).
ADAPTER_FILES = ("report.json", "events.jsonl", "usage.json", "capabilities.json")
#: Written by explorers only.
OPTIONAL_FILES = ("tests.json",)
#: Folder for images that observation events point at.
FILES_DIR = "files"

#: record file -> schema name in SCHEMA_DIR (events.jsonl is validated line by line).
_SCHEMA_OF = {
    "episode.json": "episode",
    "device_facts.json": "device_facts",
    "report.json": "report",
    "events.jsonl": "event",
    "usage.json": "usage",
    "capabilities.json": "capabilities",
    "tests.json": "tests",
}

SCHEMA_NAMES = tuple(sorted(set(_SCHEMA_OF.values())))


@cache
def load_schema(name: str) -> dict[str, Any]:
    """The JSON schema `name` (one of SCHEMA_NAMES), parsed."""
    if name not in SCHEMA_NAMES:
        raise KeyError(f"unknown episode-record schema {name!r}; known: {', '.join(SCHEMA_NAMES)}")
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text())


@cache
def _validator(name: str) -> Draft202012Validator:
    schema = load_schema(name)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def schema_errors(name: str, doc: Any, where: str) -> list[str]:
    """Every way `doc` breaks schema `name`, as `<where>: <json path>: <message>` lines."""
    out = []
    for err in sorted(_validator(name).iter_errors(doc), key=lambda e: list(map(str, e.absolute_path))):
        path = "/".join(str(p) for p in err.absolute_path) or "(top)"
        out.append(f"{where}: {path}: {err.message}")
    return out


class RowIdentity(NamedTuple):
    """The board row an episode belongs to. Each part is written in exactly one file."""
    harness: str      # capabilities.json harness.name
    model: str        # usage.json model ("none" when no single model is the row's)
    condition: str    # episode.json condition


def row_identity(folder: Path) -> RowIdentity:
    """Read the row identity from a record folder (assumes it validates)."""
    folder = Path(folder)
    caps = json.loads((folder / "capabilities.json").read_text())
    usage = json.loads((folder / "usage.json").read_text())
    episode = json.loads((folder / "episode.json").read_text())
    return RowIdentity(caps["harness"]["name"], usage["model"], episode["condition"])


class EpisodeRecord(NamedTuple):
    """One episode record, read into memory: what the scorer is given (QUA-3826). The
    fields are the record's files, parsed; `events` is `events.jsonl` in order."""
    episode: dict
    device_facts: dict
    report: dict
    events: list
    usage: dict
    capabilities: dict
    tests: dict | None = None


def load_record(folder: str | Path) -> EpisodeRecord:
    """Read a record folder (assumes it validates; `validate_record` says whether)."""
    folder = Path(folder)

    def doc(name: str) -> dict:
        return json.loads((folder / name).read_text())
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()
              if line.strip()]
    tests = doc("tests.json") if (folder / "tests.json").is_file() else None
    return EpisodeRecord(doc("episode.json"), doc("device_facts.json"), doc("report.json"),
                         events, doc("usage.json"), doc("capabilities.json"), tests)


def _load_json(path: Path, errors: list[str]) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{path.name}: cannot read: {exc}")
    except json.JSONDecodeError as exc:
        errors.append(f"{path.name}: invalid JSON: {exc}")
    return None


def _load_events(path: Path, errors: list[str]) -> list[dict] | None:
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"events.jsonl: cannot read: {exc}")
        return None
    events: list[dict] = []
    for n, line in enumerate(lines, 1):
        if not line.strip():
            errors.append(f"events.jsonl:{n}: blank line")
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"events.jsonl:{n}: invalid JSON: {exc}")
            continue
        errors.extend(schema_errors("event", ev, f"events.jsonl:{n}"))
        if isinstance(ev, dict):
            events.append(ev)
    return events


def _inside(folder: Path, rel: str) -> bool:
    try:
        (folder / rel).resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def validate_record(folder: str | Path) -> list[str]:
    """Every problem with the record in `folder`; an empty list means it is valid.

    Schema checks first, then the cross-file rules of docs/episode-record.md
    ("Rules that span files"). A file that is missing or does not parse skips the
    cross-file rules that need it; its own error is reported."""
    folder = Path(folder)
    errors: list[str] = []
    if not folder.is_dir():
        return [f"{folder}: not a directory"]

    docs: dict[str, Any] = {}
    for name in BENCH_FILES + ADAPTER_FILES + OPTIONAL_FILES:
        path = folder / name
        if not path.is_file():
            if name not in OPTIONAL_FILES:
                errors.append(f"{name}: missing")
            continue
        if name == "events.jsonl":
            docs[name] = _load_events(path, errors)
            continue
        doc = _load_json(path, errors)
        if doc is not None:
            errors.extend(schema_errors(_SCHEMA_OF[name], doc, name))
            docs[name] = doc

    errors.extend(_cross_file_errors(folder, docs))
    return errors


def _cross_file_errors(folder: Path, docs: dict[str, Any]) -> list[str]:
    errors: list[str] = []

    def obj(name: str) -> dict | None:
        doc = docs.get(name)
        return doc if isinstance(doc, dict) else None

    episode, facts = obj("episode.json"), obj("device_facts.json")
    report, usage, caps, tests = obj("report.json"), obj("usage.json"), obj("capabilities.json"), obj("tests.json")
    events: list[dict] = docs.get("events.jsonl") or []

    # ── events: order, ids, references, files ──
    event_ids: dict[str, dict] = {}
    last_t = None
    for i, ev in enumerate(events):
        where = f"events.jsonl:{i + 1}"
        if ev.get("seq") != i:
            errors.append(f"{where}: seq is {ev.get('seq')!r}, expected {i} (seq counts lines from 0)")
        eid = ev.get("id")
        if isinstance(eid, str):
            if eid in event_ids:
                errors.append(f"{where}: duplicate event id {eid!r}")
            event_ids.setdefault(eid, ev)
        t = ev.get("t")
        if isinstance(t, (int, float)):
            if last_t is not None and t < last_t:
                errors.append(f"{where}: t {t} is earlier than the previous event's {last_t}")
            last_t = t
        if ev.get("type") == "observation":
            aid = ev.get("action_id")
            if aid is not None:
                target = event_ids.get(aid)
                if target is None or target is ev or target.get("type") != "action":
                    errors.append(f"{where}: action_id {aid!r} is not an earlier action event")
            rel = ev.get("file")
            if isinstance(rel, str):
                if not _inside(folder, rel):
                    errors.append(f"{where}: file {rel!r} is outside the record folder")
                elif not (folder / rel).is_file():
                    errors.append(f"{where}: file {rel!r} does not exist")
    actions = {e["id"] for e in events if e.get("type") == "action" and isinstance(e.get("id"), str)}

    # ── report: ids, references, verdict against track and source ──
    bug_ids: set[str] = set()
    test_ids = {t.get("id") for t in (tests or {}).get("tests") or [] if isinstance(t, dict)}
    if report is not None:
        for n, bug in enumerate(report.get("bugs") or []):
            if not isinstance(bug, dict):
                continue
            where = f"report.json: bugs/{n}"
            bid = bug.get("id")
            if bid in bug_ids:
                errors.append(f"{where}: duplicate bug id {bid!r}")
            bug_ids.add(bid)
            for ref in bug.get("evidence_refs") or []:
                if ref not in event_ids:
                    errors.append(f"{where}: evidence_refs {ref!r} is not an event id in events.jsonl")
            st = bug.get("source_test")
            if st is not None and st not in test_ids:
                errors.append(f"{where}: source_test {st!r} is not a test id in tests.json")
        source, verdict, bugs = report.get("source"), report.get("verdict"), report.get("bugs") or []
        if source == "none" and (verdict is not None or bugs):
            errors.append("report.json: source none requires verdict null and no bugs")
        if source == "result_line" and bugs:
            errors.append("report.json: source result_line carries a verdict only, never bugs")
        if episode is not None:
            track = episode.get("track")
            if track == "exploration" and verdict != "not_applicable":
                errors.append(f"report.json: verdict must be not_applicable on an exploration episode, got {verdict!r}")
            if track == "journey" and verdict == "not_applicable":
                errors.append("report.json: verdict not_applicable is for exploration episodes only")

    # ── tests: ids and references ──
    if tests is not None:
        seen: set[str] = set()
        for n, test in enumerate(tests.get("tests") or []):
            if not isinstance(test, dict):
                continue
            where = f"tests.json: tests/{n}"
            tid = test.get("id")
            if tid in seen:
                errors.append(f"{where}: duplicate test id {tid!r}")
            seen.add(tid)
            for ref in test.get("recorded_actions") or []:
                if ref not in actions:
                    errors.append(f"{where}: recorded_actions {ref!r} is not an action event id in events.jsonl")
            finding = test.get("finding")
            if finding is not None and report is not None and finding not in bug_ids:
                errors.append(f"{where}: finding {finding!r} is not a bug id in report.json")

    # ── capability levels the events must not contradict ──
    if caps is not None:
        if caps.get("observations") == "none":
            texty = [e["id"] for e in events if e.get("type") == "observation" and e.get("source") != "screenshot"]
            if texty:
                errors.append(f"capabilities.json: observations none, but events.jsonl has text observations ({texty[0]!r} first)")
        if caps.get("actions") == "none" and actions:
            errors.append("capabilities.json: actions none, but events.jsonl has action events")
        gates = (episode or {}).get("gates") or {}
        if caps.get("budget") == "wall_clock_only" and gates.get("budget") not in (None, "not_enforced"):
            errors.append(f"episode.json: gates/budget must be not_enforced for a wall_clock_only harness, got {gates.get('budget')!r}")
        if caps.get("budget") == "enforced" and gates.get("budget") == "not_enforced":
            errors.append("episode.json: gates/budget not_enforced contradicts capabilities budget enforced")
        if caps.get("isolation") != "enforced" and gates.get("contamination") not in (None, "not_checkable"):
            errors.append("episode.json: gates/contamination can only be not_checkable when capabilities isolation is not enforced")

    # ── bench files agree with each other and with usage ──
    if facts is not None:
        launched = facts.get("agent_launched")
        if (facts.get("staging") or {}).get("status") == "failed" and launched:
            errors.append("device_facts.json: staging failed, so the agent cannot have been launched")
        if launched is False:
            if episode is not None and (episode.get("stop") or {}).get("exit_code") is not None:
                errors.append("episode.json: stop/exit_code must be null when the agent was not launched")
            if usage is not None and usage.get("cost_source") not in ("not_launched", "model_free"):
                errors.append("usage.json: cost_source must be not_launched (or model_free) when the agent was not launched")
        elif launched and usage is not None and usage.get("cost_source") == "not_launched":
            errors.append("usage.json: cost_source not_launched, but device_facts says the agent was launched")
    if (episode is not None and facts is not None and episode.get("track") == "exploration"
            and (facts.get("oracle") or {}).get("result") not in ("not_applicable", "not_read")):
        errors.append("device_facts.json: an exploration episode has no completion oracle (not_applicable)")
    return errors
