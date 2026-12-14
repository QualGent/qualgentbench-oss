"""The QA Agent (QualGent/qa-harness) on the exploration track: its manifest and translator
(QUA-3848, plan X7).

The QA Agent is not a journey adapter. Like the Crawler (`adapters/crawler.py`) it is not in
`adapters.REGISTRY`: it explores one staged app build for a fixed time and leaves a run
folder, its notebook. This module turns that folder into the adapter's half of an episode
record (docs/episode-record.md, docs/exploration-track.md section 5). The bench's half
(`episode.json`, `device_facts.json`, the flags check) is written by the same helpers the
Crawler uses (`episode_doc`, `device_facts_doc`, `write_bench_files`, re-exported here).
The launcher is not here: it needs the QA Agent's benchmark switch (QUA-3842).

The translator starts from qa-harness's own reader, `qa_eval/adapters.py` `from_harness`:
the same files, the same rule that a reproduced bug's own test (`known_bug`) is scored with
the bug and not with the suite.

**Every assumption about the run folder is in one place**, `read_run_folder` and the
constants above it (section RUN FOLDER FORMAT), each with the qa-harness file it comes
from. The rest of the module reads only the normalised `Run` it returns. The format is
not documented yet (QUA-3847), so this is the part to check when it is.

**Capability levels, and why.** They depend on whether the run folder keeps the
recorder's device calls (`calls.jsonl`, an assumption: qa-harness keeps them in memory only
today, `notebook/recorder.py`):

* without it (every run folder made today): `observations: none` (the record holds the
  replay runner's screenshots and no device text) and `actions: none`;
* with it: `observations: partial` (the workers' DevLoop reads, through the recorder, which
  keeps a reply's structured content or its first text block and drops images; the replay
  runner calls DevLoop directly and is not recorded) and `actions: none`, because the
  replay runner's taps are not recorded, so "every device action is an action event" would
  be false. Worker actions are kept as `note` events for people, and `tests.json` has no
  `recorded_actions`.

`isolation: declared` and `budget: wall_clock_only` either way.

**Model.** `usage.json` `model` is `none` (the QA Agent calls several models: a lead, its
workers, a judge); `models` lists the agents' models from the run folder's `usage.json`,
priced from the bench's table. The replay runner's decision model (`notebook/decide.py`)
is not in that file and so not in the record.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import interactions, pricing
from .crawler import FLAGS_CHECK_FILE, device_facts_doc, episode_doc, write_bench_files

__all__ = ["HARNESS", "Translation", "capabilities", "translate", "read_run_folder", "Run",
           "episode_doc", "device_facts_doc", "write_bench_files", "FLAGS_CHECK_FILE"]

HARNESS = "qa-agent"


def capabilities(has_calls: bool) -> dict[str, str]:
    """The manifest's levels for a run folder with (or without) recorded device calls."""
    return {"observations": "partial" if has_calls else "none", "actions": "none",
            "isolation": "declared", "budget": "wall_clock_only"}


# ═══ RUN FOLDER FORMAT ═══════════════════════════════════════════════════════════════
# Everything this module assumes about a QA Agent run folder, from qa-harness main
# b5b45e91f7cb. To confirm with the QA Agent's owner (QUA-3847 documents the folder).
#
#  F1 run.json (notebook/store.py Notebook.run_open / run_close): `started_ts` (epoch s)
#     is the run's own start; `platform` is android|ios; `tag` is the run's tag word.
#  F2 areas.json (store.py areas_set): [{id, name, goals}]; a test's or finding's
#     `area_id` names one.
#  F3 tests.json (store.py test_save, _bug_test, run_open's imported suite): each test has
#     id, title, steps (sentences, notebook/actions.py `sentence`, a platform-only step
#     starting "[Android only] " / "[iOS only] "), actions (the same steps as action
#     objects, or null for an imported suite written as sentences), check, preconditions,
#     verdict (the summary: passed|failed|blocked|pending, store.py `_test_verdict`),
#     saved_at (ISO 8601), evidence [{screenshot: rel path, at} | {recording: path, at}],
#     known_bug (the finding id when the test is a reproduced bug's own test).
#  F4 findings.json (store.py finding_save / finding_verdict): id, title, kind, severity,
#     expected, actual, steps, actions, cause_step, area_id, source_test, status
#     (seen_once|reproduced|not_reproduced|existing_state|blocked, store.py
#     `_finding_status`), saved_at, evidence (as F3, plus the worker's own `evidence`
#     string), bug_test.
#  F5 events.jsonl (store.py Notebook._event): one notebook tool call per line,
#     {t: ISO 8601 to the second, tool, args, result}. Agent bookkeeping, not device output.
#  F6 evidence/<id>-<n>.jpg (store.py screenshot_add): the replay runner's screenshots.
#  F7 usage.json (hosted/session.py Session.save_usage, `usage()`): written beside the run in
#     a container session only: {agent_sessions, models: {"<provider>/<model>":
#     {sessions, input_tokens (fresh input, cache reads NOT included), cache_read_tokens,
#     output_tokens}}, minutes}, or {error, minutes} when the transcripts were not read.
#  F8 calls.jsonl (ASSUMED, not written by qa-harness today): the recorder's device calls,
#     one notebook/recorder.py `Recorder.add` record per line: {n, t (epoch s), tool, args,
#     answer (dict: the reply's structured content, else its first text block parsed as
#     JSON, else {"text": <first 500 characters>}), error}.
#  F9 `{tag}` in a step or a check stands for the word the run (or each replay) types into
#     what it makes (store.py TAG). A neutral replayer needs a fixed word: TAG_WORD.
#  F10 A finding whose status is not_reproduced or existing_state was rejected by the QA
#     Agent's own check (store.py FINDING_VERDICTS); its final filed list is the rest.
#  F11 A test with `known_bug` is a reproduced bug's own test, written to fail on this build
#     (store.py _bug_test); qa_eval/adapters.py from_harness leaves it out of the suite.

RUN_FILES = ("run.json", "areas.json", "tests.json", "findings.json", "events.jsonl")
OPTIONAL_FILES = ("usage.json", "calls.jsonl")
REJECTED_BY_OWN_CHECK = ("not_reproduced", "existing_state")
PLATFORM_TAG = re.compile(r"^\[(Android|iOS) only\]\s*", re.IGNORECASE)
TAG_PLACEHOLDER = "{tag}"
TAG_WORD = "zqbench"
#: recorder.py answer_of keeps at most this many characters of a reply it could not parse
RECORDER_TEXT_CHARS = 500
#: action kinds (notebook/actions.py ALLOWED) that only get the app ready for the test
SETUP_ACTIONS = ("sign_in", "close_if_shown")


@dataclass
class Item:
    """A test or finding as the translator uses it."""
    raw: dict[str, Any]
    saved: float | None                                         # epoch s
    screenshots: list[tuple[str, float | None, str]] = field(default_factory=list)  # rel, at, note


@dataclass
class Run:
    folder: Path
    run: dict[str, Any]
    started: float | None
    platform: str | None
    areas: dict[str, str]
    tests: list[Item]
    findings: list[Item]
    notebook_events: list[tuple[float | None, str, dict[str, Any]]]   # t, tool, args
    calls: list[dict[str, Any]] | None                                # None: no calls.jsonl
    usage: dict[str, Any] | None
    missing: list[str]
    problems: list[str]


def _epoch(iso: Any) -> float | None:
    if isinstance(iso, (int, float)):
        return float(iso)
    if not isinstance(iso, str) or not iso:
        return None
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return None


def _load(path: Path, problems: list[str]) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems.append(f"{path.name}: not readable ({exc})")
        return None


def _jsonl(path: Path, problems: list[str]) -> list[dict[str, Any]] | None:
    if not path.is_file():
        return None
    out = []
    for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except json.JSONDecodeError:
            problems.append(f"{path.name} line {n}: not JSON")
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def _item(raw: dict[str, Any]) -> Item:
    shots = [(str(e["screenshot"]), _epoch(e.get("at")), str(e.get("note") or ""))
             for e in raw.get("evidence") or [] if isinstance(e, dict) and e.get("screenshot")]
    return Item(raw, _epoch(raw.get("saved_at")), shots)


def read_run_folder(run_dir: str | Path) -> Run:
    """The run folder, normalised. The only function that knows the folder's layout."""
    folder = Path(run_dir)
    problems: list[str] = []
    missing = [n for n in RUN_FILES if not (folder / n).is_file()]
    run = _load(folder / "run.json", problems)
    run = run if isinstance(run, dict) else {}
    areas_raw = _load(folder / "areas.json", problems)
    areas = {str(a.get("id")): str(a.get("name") or "") for a in areas_raw or []
             if isinstance(a, dict)} if isinstance(areas_raw, list) else {}
    tests = _load(folder / "tests.json", problems)
    findings = _load(folder / "findings.json", problems)
    for name, doc in (("tests.json", tests), ("findings.json", findings)):
        if doc is not None and not isinstance(doc, list):
            problems.append(f"{name}: not a list")
    events = []
    for e in _jsonl(folder / "events.jsonl", problems) or []:
        args = e.get("args") if isinstance(e.get("args"), dict) else {}
        events.append((_epoch(e.get("t")), str(e.get("tool") or ""), args))
    calls = _jsonl(folder / "calls.jsonl", problems)
    usage = _load(folder / "usage.json", problems)
    platform = str(run.get("platform") or "").lower() or None
    return Run(folder=folder, run=run, started=_epoch(run.get("started_ts")),
               platform=platform if platform in ("android", "ios") else None, areas=areas,
               tests=[_item(t) for t in tests if isinstance(t, dict)] if isinstance(tests, list) else [],
               findings=[_item(f) for f in findings if isinstance(f, dict)]
               if isinstance(findings, list) else [],
               notebook_events=events, calls=calls,
               usage=usage if isinstance(usage, dict) else None,
               missing=missing, problems=problems)


# ═══ translation ═════════════════════════════════════════════════════════════════════


@dataclass
class Translation:
    """What `translate` wrote, for the caller's summary."""
    record: Path
    bugs: int = 0
    tests: int = 0
    observations: int = 0
    notes: int = 0
    cut: dict[str, int] = field(default_factory=dict)    # dropped after the deadline
    missing: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


_ID_BAD = re.compile(r"[^A-Za-z0-9_.:-]")


def _safe_id(prefix: str, raw: object) -> str:
    return f"{prefix}{_ID_BAD.sub('_', str(raw))}"[:64]


def _untag(text: str) -> str:
    return text.replace(TAG_PLACEHOLDER, TAG_WORD)


def _reply_text(answer: Any) -> tuple[str, bool]:
    """A recorded reply as text and whether the recorder cut it."""
    if not isinstance(answer, dict) or not answer:
        return "", False
    if set(answer) == {"text"}:
        text = str(answer["text"] or "")
        return text, len(text) >= RECORDER_TEXT_CHARS
    return json.dumps(answer, ensure_ascii=False), False


class _Timeline:
    """Every timed thing in the run folder, as events in time order."""

    def __init__(self, t0: float, limit: float | None):
        self.t0, self.limit = t0, limit
        self.pending: list[tuple[float, int, dict[str, Any]]] = []
        self.ids: set[str] = set()
        self.dropped = 0

    def rel(self, epoch: float | None) -> float | None:
        return None if epoch is None else round(max(0.0, epoch - self.t0), 3)

    def after_deadline(self, epoch: float | None) -> bool:
        t = self.rel(epoch)
        return self.limit is not None and t is not None and t > self.limit

    def add(self, want: str, epoch: float | None, type_: str, **fields: Any) -> str | None:
        """Queue one event; None when it falls after the deadline (it is dropped)."""
        if self.after_deadline(epoch):
            self.dropped += 1
            return None
        eid, n = want, 2
        while eid in self.ids:
            eid = f"{want[:60]}.{n}"
            n += 1
        self.ids.add(eid)
        line = {"id": eid, "type": type_, **{k: v for k, v in fields.items() if v is not None}}
        t = self.rel(epoch)
        # an event with no time sorts at the start
        self.pending.append((t if t is not None else -1.0, len(self.pending), line | (
            {"t": t} if t is not None else {})))
        return eid

    def lines(self) -> list[dict[str, Any]]:
        out = []
        for seq, (_, _, line) in enumerate(sorted(self.pending, key=lambda x: x[:2])):
            out.append({"id": line.pop("id"), "seq": seq, **line})
        return out


def _call_events(calls: list[dict[str, Any]], tl: _Timeline) -> list[tuple[str, float | None, str]]:
    """The recorder's device calls. Returns (event id, epoch, text) of every observation."""
    seen: list[tuple[str, float | None, str]] = []
    for c in calls:
        tool = interactions.mcp_base_name(str(c.get("tool") or ""))
        args = c.get("args") if isinstance(c.get("args"), dict) else {}
        when = c.get("t") if isinstance(c.get("t"), (int, float)) else None
        text, cut = _reply_text(c.get("answer"))
        rule = interactions.mcp_effective_rule(tool)
        ext = {"tool": tool, "args": args, "n": c.get("n")}
        base = _safe_id("c", c.get("n", len(tl.pending)))
        if rule is None or not rule.device:
            tl.add(base, when, "note", origin="harness",
                   text=f"{tool} {json.dumps(args, ensure_ascii=False)}", extensions=ext)
            continue
        if c.get("error"):
            tl.add(base, when, "note", origin="device_refusal", text=text or f"{tool} failed",
                   extensions=ext)
            continue
        source = ("log" if tool in interactions.MCP_LOG_READ_TOOLS else rule.reads)
        if source and text.strip():
            eid = tl.add(base, when, "observation", source=source, text=text, truncated=cut,
                         extensions=ext)
            if eid:
                seen.append((eid, when, text))
            continue
        if rule.echo:
            tl.add(base, when, "note", origin="device_echo", text=text or tool, extensions=ext)
        else:   # a device action: actions are `none`, so it is kept for people only
            tl.add(base, when, "note", origin="harness",
                   text=f"device action {tool} {json.dumps(args, ensure_ascii=False)}"
                   + (f" -> {text}" if text else ""), extensions=ext)
    return seen


def _quotes(text: str) -> list[str]:
    q = [m for m in re.findall(r'"([^"]+)"', text) if m.strip()]
    return q or ([text.strip()] if text.strip() else [])


def _finding_window(run: Run, f: Item) -> tuple[float | None, float | None]:
    """From the last record_start before the finding was saved, to its save."""
    if f.saved is None:
        return None, None
    starts = [t for t, tool, _ in run.notebook_events
              if tool == "record_start" and t is not None and t <= f.saved]
    return (max(starts) if starts else None), f.saved


def _steps(item: dict[str, Any], platform: str | None) -> tuple[list[dict[str, Any]], int]:
    """The steps a run on `platform` does (untagged and its own; F3), with a role from the
    item's action objects when there is one per step. Returns (steps, other-platform steps)."""
    sentences = [str(s) for s in item.get("steps") or []]
    actions = item.get("actions") if isinstance(item.get("actions"), list) else None
    if actions is not None and len(actions) != len(sentences):
        actions = None
    out, other = [], 0
    for i, s in enumerate(sentences):
        m = PLATFORM_TAG.match(s)
        if m and platform and m.group(1).lower() != platform:
            other += 1
            continue
        text = _untag(s[m.end():] if m else s).strip()
        if not text:
            continue
        step: dict[str, Any] = {"text": text}
        if actions is not None and isinstance(actions[i], dict):
            step["role"] = "setup" if actions[i].get("do") in SETUP_ACTIONS else "act"
        out.append(step)
    return out, other


def _test(n: int, t: Item, run: Run, finding_of: dict[str, str]) -> dict[str, Any]:
    raw = t.raw
    steps, other = _steps(raw, run.platform)
    pre = [{"text": _untag(str(p)).strip(), "role": "setup"} for p in raw.get("preconditions") or []
           if str(p).strip()]
    verdict = raw.get("verdict")
    test: dict[str, Any] = {
        "id": f"T{n}", "title": _untag(str(raw.get("title") or "")).strip() or f"test {n}",
        "steps": pre + steps, "check": _untag(str(raw.get("check") or "")),
        "verdict": verdict if verdict in ("passed", "failed") else "pending",
        "extensions": {k: v for k, v in {
            "notebook_id": raw.get("id"), "goal_id": raw.get("goal_id"),
            "source_id": raw.get("source_id"), "verdict": verdict,
            "verdicts": raw.get("verdicts") or None, "origin": raw.get("origin"),
            "saved_s": round(t.saved - (run.started or t.saved), 3) if t.saved else None,
            "other_platform_steps": other or None,
            "steps_from_recording": raw.get("actions") is not None,
        }.items() if v is not None},
    }
    if raw.get("area_id") and run.areas.get(str(raw["area_id"])):
        test["area"] = run.areas[str(raw["area_id"])]
    if str(raw.get("id")) in finding_of:
        test["finding"] = finding_of[str(raw["id"])]
    return test


def _bug(n: int, f: Item, run: Run, refs: list[str], test_ids: dict[str, str]) -> dict[str, Any]:
    raw = f.raw
    title = _untag(str(raw.get("title") or "")).strip()
    actual = _untag(str(raw.get("actual") or ""))
    steps, _ = _steps(raw, run.platform)
    status = str(raw.get("status") or "")
    bug: dict[str, Any] = {
        "id": f"B{n}", "title": title or f"bug {n}",
        "observed": actual, "expected": _untag(str(raw.get("expected") or "")),
        "description": f"{title}: {actual}" if title and actual else (title or actual),
        "repro_steps": [s["text"] for s in steps],
        # F10: reproduced = its own check held; seen_once (never checked) and blocked
        # (the check could not run) = no result
        "confirmed": True if status == "reproduced" else None,
        "extensions": {k: v for k, v in {
            "notebook_id": raw.get("id"), "kind": raw.get("kind"), "status": status,
            "cause_step": raw.get("cause_step"), "goal_id": raw.get("goal_id"),
            "verdicts": raw.get("verdicts") or None,
            "worker_evidence": [e for e in raw.get("evidence") or [] if isinstance(e, str)] or None,
            "recordings": [e.get("recording") for e in raw.get("evidence") or []
                           if isinstance(e, dict) and e.get("recording")] or None,
            "bug_test": raw.get("bug_test"),
            "saved_s": round(f.saved - (run.started or f.saved), 3) if f.saved else None,
        }.items() if v is not None},
    }
    if raw.get("area_id") and run.areas.get(str(raw["area_id"])):
        bug["screen"] = run.areas[str(raw["area_id"])]
    if raw.get("severity"):
        bug["severity"] = str(raw["severity"])
    if raw.get("source_test") and str(raw["source_test"]) in test_ids:
        bug["source_test"] = test_ids[str(raw["source_test"])]
    if refs:
        bug["evidence_refs"] = refs
    return bug


def translate(run_dir: str | Path, record_dir: str | Path, *, wall_time_s: float,
              version: str = "unknown", pin: dict[str, str] | None = None,
              started_epoch: float | None = None,
              time_limit_s: float | None = None) -> Translation:
    """Write the adapter's half of an episode record (report.json, events.jsonl, usage.json,
    tests.json, capabilities.json, files/) for the QA Agent run folder `run_dir`.

    `started_epoch`: the launcher's start (t = 0 of the episode); default the run's own
    start (run.json `started_ts`). `time_limit_s`: the exploration deadline
    (docs/exploration-track.md 2.3): events after it are dropped with one note saying how
    many, and so are bugs and tests the QA Agent saved after it."""
    run = read_run_folder(run_dir)
    record = Path(record_dir)
    record.mkdir(parents=True, exist_ok=True)
    out = Translation(record, missing=list(run.missing), problems=list(run.problems))
    t0 = started_epoch if started_epoch is not None else (run.started or 0.0)
    tl = _Timeline(t0, time_limit_s)

    for when, tool, args in run.notebook_events:
        if tool == "screenshot_add":   # the screenshot itself is an observation below
            continue
        tl.add(_safe_id("nb-", tool), when, "note", origin="harness",
               text=f"notebook {tool} {json.dumps(args, ensure_ascii=False)}"[:2000],
               extensions={"tool": tool})
    seen = _call_events(run.calls, tl) if run.calls is not None else []

    shot_ids: dict[str, list[str]] = {}
    for item in [*run.tests, *run.findings]:
        nid = str(item.raw.get("id"))
        for rel, at, note in item.screenshots:
            src = run.folder / rel
            if not src.is_file():
                out.problems.append(f"{rel}: listed as evidence of {nid}, not in the run folder")
                continue
            if tl.after_deadline(at):
                tl.dropped += 1
                continue
            dst = record / "files" / "evidence" / Path(rel).name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            eid = tl.add(_safe_id("shot-", Path(rel).stem), at, "observation", source="screenshot",
                         text="", truncated=False, file=f"files/evidence/{dst.name}",
                         extensions={"item": nid, "note": note or None})
            if eid:
                shot_ids.setdefault(nid, []).append(eid)

    cut = {"bugs": 0, "tests": 0}
    # F10: the final filed list; F11: a bug's own test stays with the bug
    filed, rejected = [], 0
    for f in run.findings:
        if str(f.raw.get("status")) in REJECTED_BY_OWN_CHECK:
            rejected += 1
        elif tl.after_deadline(f.saved):
            cut["bugs"] += 1
        else:
            filed.append(f)
    suite, bug_tests = [], 0
    for t in run.tests:
        if t.raw.get("known_bug"):
            bug_tests += 1
        elif tl.after_deadline(t.saved):
            cut["tests"] += 1
        else:
            suite.append(t)

    test_ids = {str(t.raw.get("id")): f"T{n}" for n, t in enumerate(suite, 1)}
    bug_ids = {str(f.raw.get("id")): f"B{n}" for n, f in enumerate(filed, 1)}
    finding_of = {str(f.raw["source_test"]): bug_ids[str(f.raw.get("id"))] for f in filed
                  if f.raw.get("source_test") and str(f.raw["source_test"]) in test_ids}

    bugs = []
    for n, f in enumerate(filed, 1):
        refs: list[str] = []
        lo, hi = _finding_window(run, f)
        if lo is not None and hi is not None:
            window = [(eid, txt) for eid, when, txt in seen if when is not None and lo <= when <= hi]
            quotes = _quotes(str(f.raw.get("actual") or ""))
            quoted = [eid for eid, txt in window if any(q in txt for q in quotes)]
            refs += quoted or [eid for eid, _ in window[-1:]]
        refs += shot_ids.get(str(f.raw.get("id")), [])
        bugs.append(_bug(n, f, run, refs, test_ids))
    tests = [_test(n, t, run, finding_of) for n, t in enumerate(suite, 1)]

    if tl.dropped:
        tl.add("deadline-cut", t0 + (time_limit_s or 0), "note", origin="harness",
               text=f"{tl.dropped} events after the {time_limit_s:g} s deadline were dropped")
    lines = tl.lines()
    out.cut = {"events": tl.dropped, **cut}

    report: dict[str, Any] = {
        "contract_version": 1, "verdict": "not_applicable", "source": "harness_output",
        "bugs": bugs,
        "extensions": {"left_out_by_own_check": rejected, "bug_tests_left_out": bug_tests,
                       "cut_after_deadline": out.cut, "run_id": run.run.get("id"),
                       "summary": run.run.get("summary"), "closed": bool(run.run.get("closed_at"))},
    }
    if out.problems:
        report["parse_errors"] = list(out.problems)

    caps = {"contract_version": 1,
            "harness": {"name": HARNESS, "version": version or "unknown",
                        "pin": pin or {"kind": "none", "value": ""}},
            **capabilities(run.calls is not None)}

    _write_json(record / "report.json", report)
    _write_json(record / "usage.json", _usage(run.usage, wall_time_s))
    _write_json(record / "capabilities.json", caps)
    _write_json(record / "tests.json", {"contract_version": 1, "tests": tests})
    (record / "events.jsonl").write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in lines))
    out.bugs, out.tests = len(bugs), len(tests)
    out.observations = sum(1 for e in lines if e["type"] == "observation")
    out.notes = sum(1 for e in lines if e["type"] == "note")
    return out


def _usage(doc: dict[str, Any] | None, wall_time_s: float) -> dict[str, Any]:
    """usage.json from the run folder's usage.json (F7). Cache reads are added to input, as
    the contract counts them."""
    rows = doc.get("models") if isinstance(doc, dict) else None
    base: dict[str, Any] = {
        "contract_version": 1, "model": "none", "wall_time_s": round(max(0.0, float(wall_time_s)), 3),
        "steps": None, "steps_source": "none",
    }
    if not isinstance(rows, dict) or not rows:
        why = (doc or {}).get("error") if isinstance(doc, dict) else None
        return base | {"input_tokens": 0, "output_tokens": 0, "cost_usd": None,
                       "cost_source": "unavailable",
                       "extensions": {"usage_file": "absent" if doc is None else (why or "no models")}}
    models, total, all_priced = [], {"in": 0, "cached": 0, "out": 0, "cost": 0.0}, True
    for mid, row in rows.items():
        row = row if isinstance(row, dict) else {}
        fresh, cached = int(row.get("input_tokens") or 0), int(row.get("cache_read_tokens") or 0)
        output = int(row.get("output_tokens") or 0)
        # OpenClaw names a model "<provider>/<model id>"; the price table keys the model id
        priced_as = mid.split("/", 1)[1] if mid.startswith("fireworks/") else mid
        cost = pricing.compute_cost_usd(priced_as, {"input_tokens": fresh + cached,
                                                    "cached_input_tokens": cached,
                                                    "output_tokens": output})
        all_priced = all_priced and cost is not None
        models.append({"id": mid, "input_tokens": fresh + cached, "cached_input_tokens": cached,
                       "output_tokens": output, "cost_usd": cost})
        total["in"] += fresh + cached
        total["cached"] += cached
        total["out"] += output
        total["cost"] += cost or 0.0
    return base | {
        "models": models, "input_tokens": total["in"], "output_tokens": total["out"],
        "cached_input_tokens": total["cached"],
        "cost_usd": round(total["cost"], 6) if all_priced else None,
        "cost_source": "estimated" if all_priced else "unpriced",
        "extensions": {"agent_sessions": doc.get("agent_sessions"), "minutes": doc.get("minutes"),
                       "sessions_per_model": {m: (r or {}).get("sessions") for m, r in rows.items()
                                              if isinstance(r, dict)},
                       "not_counted": "the replay runner's decision model (notebook/decide.py)"},
    }


def _write_json(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
