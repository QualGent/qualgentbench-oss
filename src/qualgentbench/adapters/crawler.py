"""The Crawler (Qualock's explorer) on the exploration track: its launcher, manifest and
translator (QUA-3849, plan X8).

The Crawler is not a journey adapter. It is not in `adapters.REGISTRY` and it never sees a
brief or a test case: it explores one staged app build for a fixed time and leaves a run
folder. This module turns that folder into an episode record (docs/episode-record.md).

**Launcher.** `crawler_command` builds the only command the bench runs:

    qualock run <package> --serial S --minutes M --hunt-minutes H --out DIR \\
        --no-publish --no-store-reviews

Never `--fresh` and never an install source (`--store-url`, `--apk-file-id`): either would
remove the app's private data, and with it the defect flags file that `qualgent-bench stage`
wrote. No `--org`: with `--no-publish` and no org the Crawler reads no app memory or shared
context from QualGent and files nothing. `crawler_env` also blanks Qualock's QualGent keys,
so the run cannot reach QualGent even when the Qualock checkout's .env holds them.
`--no-store-reviews` keeps the bug hunt off the Play Store reviews of the package's real
listing, which are not about the benchmark build.

**What the run folder holds** (Qualock `sweep/pipeline.py` STAGES and `sweep/filing.py`
RunFolderFiling):

| File | Content | In the record |
|---|---|---|
| `graph.json` | screens (nodes: title, texts, shot) and the actions taken between them (edges) | `screen` and `screenshot` observations; edges as notes |
| `cases_out.json` | the test cases that held their confirming replay | `tests.json`, verdict `passed` |
| `bugs.json` | issues seen while exploring, and behaviours whose result was missing twice | `report.json` bugs `R1`, `R2`, ... |
| `hunt/bugs.json` | the persona bug hunt's confirmed (and unverified) bugs | `report.json` bugs `H1`, `H2`, ... with screenshot and device-log observations |

**Capability levels, and why.** `observations: partial`: a screen's text is the text the UI
tree gave when the screen was first seen, but Qualock keeps only short texts outside list
rows (`sweep/screen.py`), so every screen observation is `truncated`. `actions: none`: the
graph keeps one edge per control (the first time it was taken), not every action the
Crawler sent; behaviours, replays and hunt probes are not logged action by action. The edges
are kept as `note` events for people. `isolation: declared` and `budget: wall_clock_only`:
nothing the bench controls checks what the Crawler reads, and only the time limit stops it.

**One episode** (`run_episode`, `qualgent-bench crawler-run`): stage-check before the run
(a build whose flags file is not intact is never explored), the command above under a
wall-clock limit (SIGINT, then SIGKILL), stage-check again, the bench's device facts (crash
rows, fired canaries, the package in front), then the translation, `episode.json`,
`device_facts.json` and `flags_check.json` (stage-check's result after the run; the bench
files' schemas have no field for it yet) in `<runs>/_crawler/<episode id>/record/`.

A hunt finding's `screen_text` (Qualock QUA-3850: every line on the screen when its shot was
taken) becomes a `screen` observation in the bug's `evidence_refs`; a run from a Qualock
without it has the map's first-seen screen text only.

**Not in the run folder** (so not in the record): token counts and cost (the CLI run keeps no usage
file), so `usage.json` has `cost_source` `unavailable`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HARNESS = "crawler"

#: The adapter's manifest (plan section 5.1): identity and capability levels.
CAPABILITIES: dict[str, str] = {
    "observations": "partial",
    "actions": "none",
    "isolation": "declared",
    "budget": "wall_clock_only",
}

#: Flags that must never reach `qualock run` on a staged build: each one reinstalls the app
#: or clears its data (the flags file goes with it), or reads or files through QualGent.
FORBIDDEN_FLAGS = ("--fresh", "--store-url", "--apk-file-id", "--ipa-file-id", "--org")

#: Qualock settings blanked for a bench run, so it has no QualGent access (pydantic
#: settings read the environment before the Qualock checkout's .env).
NO_QUALGENT_ENV = {"QUALOCK_SUPABASE_URL": "", "QUALOCK_SUPABASE_SERVICE_KEY": ""}

#: Longest device log kept as one observation; a longer one is cut and marked truncated.
LOG_CHARS = 20_000

#: Qualock's own caps on a finding's `screen_text` (sweep/hunt.py SCREEN_TEXT_MAX,
#: SCREEN_LINE_MAX): text that reaches either may have been cut.
SCREEN_TEXT_MAX_LINES = 400
SCREEN_TEXT_LINE_CHARS = 1000

_ID_BAD = re.compile(r"[^A-Za-z0-9_.:-]")
_TAG = re.compile(r"^\[(setup|act|verify)\]\s*", re.IGNORECASE)
_CONFIRMED_TEXT = re.compile(r"^(failed in|kept in)\b|^[1-9]\d*/", re.IGNORECASE)


class CrawlerCommandError(ValueError):
    """A Crawler command that would break the staged build or reach QualGent."""


def qualock_prefix() -> list[str]:
    """How to start Qualock's CLI. `QGB_QUALOCK_DIR` names a Qualock checkout, run with uv
    from there; without it, `qualock` must be on PATH."""
    where = os.environ.get("QGB_QUALOCK_DIR")
    if where:
        return ["uv", "run", "--directory", where, "qualock"]
    return ["qualock"]


def crawler_command(package: str, *, serial: str, minutes: float, hunt_minutes: float,
                    out: Path, prefix: list[str] | None = None) -> list[str]:
    """The `qualock run` command for one exploration episode on a staged build."""
    if not package or package.startswith("-"):
        raise CrawlerCommandError(f"not a package name: {package!r}")
    cmd = [*(prefix if prefix is not None else qualock_prefix()), "run", package,
           "--serial", serial, "--minutes", _num(minutes), "--hunt-minutes", _num(hunt_minutes),
           "--out", str(out), "--no-publish", "--no-store-reviews"]
    check_command(cmd)
    return cmd


def check_command(cmd: Iterable[str]) -> None:
    """Raise CrawlerCommandError when `cmd` carries a flag that reinstalls the app, clears
    its data or reaches QualGent, or when it does not keep the run in its folder."""
    args = list(cmd)
    bad = [a for a in args if a.split("=", 1)[0] in FORBIDDEN_FLAGS]
    if bad:
        raise CrawlerCommandError(
            f"{', '.join(bad)} must not be passed to the Crawler on a staged build: it would "
            "reinstall the app or clear its data (removing the defect flags file), or reach "
            "QualGent")
    for need in ("--no-publish", "--no-store-reviews"):
        if need not in args:
            raise CrawlerCommandError(f"the Crawler command must carry {need}")


def crawler_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for `qualock run`: the caller's, with QualGent access removed and no
    virtualenv of the bench's leaking into uv."""
    env = dict(os.environ if base is None else base)
    env.pop("VIRTUAL_ENV", None)
    env.update(NO_QUALGENT_ENV)
    return env


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)


# ── translator ───────────────────────────────────────────────────────────────


@dataclass
class Translation:
    """What `translate` wrote, for the caller's summary."""
    record: Path
    bugs: int = 0
    tests: int = 0
    observations: int = 0
    notes: int = 0
    missing: list[str] = field(default_factory=list)   # run-folder files that were absent
    problems: list[str] = field(default_factory=list)  # parts of the run folder not readable


def _load(path: Path, problems: list[str]) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems.append(f"{path.name}: not readable ({exc})")
        return None


def _safe_id(prefix: str, raw: object) -> str:
    return f"{prefix}{_ID_BAD.sub('_', str(raw))}"[:64]


class _Events:
    def __init__(self, record: Path):
        self.record = record
        self.lines: list[dict[str, Any]] = []
        self.ids: set[str] = set()
        self.last_t = 0.0

    def _id(self, want: str) -> str:
        eid, n = want, 2
        while eid in self.ids:
            eid = f"{want[:60]}.{n}"
            n += 1
        self.ids.add(eid)
        return eid

    def add(self, want_id: str, type_: str, t: float | None = None, **fields: Any) -> str:
        eid = self._id(want_id)
        line: dict[str, Any] = {"id": eid, "seq": len(self.lines)}
        if t is not None:
            # t never decreases (contract rule 1); a found time earlier than the last is
            # clamped, the order of the lines is what the Crawler did
            self.last_t = max(self.last_t, float(t))
            line["t"] = round(self.last_t, 3)
        line["type"] = type_
        line.update({k: v for k, v in fields.items() if v is not None})
        self.lines.append(line)
        return eid

    def copy_file(self, src: Path, rel: str) -> str | None:
        """Copy an image into the record's files/; its path relative to the record."""
        if not src.is_file():
            return None
        dst = self.record / "files" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        return f"files/{rel}"

    def screenshot(self, want_id: str, src: Path, rel: str, **ext: Any) -> str | None:
        f = self.copy_file(src, rel)
        if f is None:
            return None
        return self.add(want_id, "observation", source="screenshot", text="", truncated=False,
                        file=f, extensions=ext or None)

    def count(self, type_: str) -> int:
        return sum(1 for e in self.lines if e["type"] == type_)


def _graph_events(run: Path, graph: dict, ev: _Events) -> dict[str, list[str]]:
    """Screens as observations and edges as notes, in the order the Crawler met them.
    Returns node id -> the ids of the events that show that screen."""
    nodes = {str(n.get("id")): n for n in graph.get("nodes") or [] if isinstance(n, dict)}
    titles = {nid: str(n.get("title") or nid) for nid, n in nodes.items()}
    items: list[tuple[int, int, int, str, dict]] = []
    for i, n in enumerate(nodes.values()):
        items.append((int(n.get("found_step") or 0), 1, i, "node", n))
    for i, e in enumerate(graph.get("edges") or []):
        if isinstance(e, dict):
            items.append((int(e.get("step") or 0), 0, i, "edge", e))
    items.sort(key=lambda x: x[:3])   # an edge before the screen it led to

    shown: dict[str, list[str]] = {}
    for _, _, _, what, item in items:
        if what == "node":
            nid = str(item.get("id"))
            refs: list[str] = []
            t = item.get("found_s")
            t = float(t) if isinstance(t, (int, float)) else None
            texts = [str(x) for x in item.get("texts") or [] if str(x).strip()]
            ext = {"node": nid, "title": titles[nid], "kind": item.get("kind")}
            if texts:
                refs.append(ev.add(_safe_id("scr-", nid), "observation", t=t, source="screen",
                                   text="\n".join(texts), truncated=True, extensions=ext))
            shot = str(item.get("shot") or "")
            if shot:
                sid = ev.screenshot(_safe_id("shot-", nid), run / shot, f"graph/{Path(shot).name}",
                                    **ext)
                if sid:
                    refs.append(sid)
            shown[nid] = refs
        else:
            src, to = str(item.get("src") or ""), item.get("to")
            label = item.get("label") or item.get("key") or ""
            text = (f"explore: {item.get('kind')} {label!r} on {titles.get(src, src)}"
                    f" -> {titles.get(str(to), to) if to else 'nowhere recorded'}"
                    f" ({item.get('type')})")
            ev.add(_safe_id("edge-", f"{item.get('step')}-{len(ev.lines)}"), "note",
                   origin="harness", text=text,
                   extensions={k: item.get(k) for k in ("src", "key", "kind", "label", "type",
                                                         "to", "value", "step", "times")})
    return shown


def _confirmed(b: dict) -> bool | None:
    if "confirmed" in b and isinstance(b.get("confirmed"), bool):   # a hunt finding
        if b.get("unverified"):
            return None
        return bool(b["confirmed"])
    rep = b.get("reproduced")
    if isinstance(rep, bool):
        return rep
    if isinstance(rep, str):
        return bool(_CONFIRMED_TEXT.match(rep))
    return None


def _symptom(kind: object) -> str | None:
    """Only what the Crawler's own oracle measured as a crash is given a symptom class; any
    other kind is left to the text (an absent symptom is matched on text only)."""
    return "crash" if str(kind or "").lower() == "crash" else None


def _text(x: object) -> str:
    return "" if x is None else str(x)


def _recorded_bug(n: int, b: dict, run: Path, shown: dict[str, list[str]],
                  by_title: dict[str, str], ev: _Events) -> dict:
    """One entry of the run folder's bugs.json (sweep/record.py, sweep/behaviours.py)."""
    title = _text(b.get("title")).strip()
    evidence = [str(x) for x in b.get("evidence") or [] if str(x).strip()]
    saw = b.get("repro_saw")
    observed = evidence[0] if evidence else (str(saw) if isinstance(saw, str) and saw
                                             and not saw.startswith("error:") else title)
    refs: list[str] = []
    node = by_title.get(_text(b.get("screen")))
    if node:
        refs += shown.get(node, [])
    shot = _text(b.get("shot"))
    if shot and not any(r.startswith("shot-") for r in refs):
        sid = ev.screenshot(f"rshot-{n}", run / shot, f"bugs/R{n}-{Path(shot).name}", bug=f"R{n}")
        if sid:
            refs.append(sid)
    bug: dict[str, Any] = {
        "id": f"R{n}", "title": title or f"recorded bug {n}",
        "observed": observed, "expected": "", "description": title,
        "repro_steps": [str(s.get("do")) for s in b.get("script") or []
                        if isinstance(s, dict) and s.get("do")],
        "confirmed": _confirmed(b),
        "extensions": {k: b.get(k) for k in ("id", "kind", "screen", "seen_at_s", "reproduced",
                                             "repro_saw", "live", "repro", "evidence")
                       if b.get(k) is not None} | {"origin": "bugs.json"},
    }
    if b.get("screen"):
        bug["screen"] = _text(b["screen"])
    if refs:
        bug["evidence_refs"] = refs
    if (s := _symptom(b.get("kind"))):
        bug["symptom"] = s
    return bug


def _hunt_bug(n: int, b: dict, hunt: Path, shown: dict[str, list[str]], ev: _Events) -> dict:
    """One entry of hunt/bugs.json `bugs` (sweep/hunt.py Finding)."""
    bid = f"H{n}"
    title = _text(b.get("title")).strip() or _text(b.get("detail")).strip()
    refs = list(shown.get(_text(b.get("screen")), []))
    shot = _text(b.get("shot"))
    if shot:
        sid = ev.screenshot(f"hshot-{n}", hunt / shot, f"hunt/{bid}-{Path(shot).name}", bug=bid)
        if sid:
            refs.append(sid)
    lines = [str(x) for x in b.get("screen_text") or [] if str(x).strip()]
    if lines:
        # Qualock (QUA-3850) reads the whole screen when it takes the finding's shot, and cuts
        # at SCREEN_TEXT_MAX lines of SCREEN_LINE_MAX characters each
        cut = (len(lines) >= SCREEN_TEXT_MAX_LINES
               or any(len(x) >= SCREEN_TEXT_LINE_CHARS for x in lines))
        refs.append(ev.add(f"htext-{n}", "observation", source="screen", text="\n".join(lines),
                           truncated=cut, extensions={"bug": bid, "shot": shot or None}))
    log = _text(b.get("device_log"))
    if log and (hunt / log).is_file():
        raw = (hunt / log).read_text(errors="replace")
        text, cut = (raw[-LOG_CHARS:], True) if len(raw) > LOG_CHARS else (raw, False)
        if text.strip():
            refs.append(ev.add(f"hlog-{n}", "observation", source="log", text=text,
                               truncated=cut, extensions={"bug": bid, "file": log}))
    bug: dict[str, Any] = {
        "id": bid, "title": title or f"hunt bug {n}",
        "observed": _text(b.get("actual") or b.get("detail")),
        "expected": _text(b.get("expected")),
        "description": _text(b.get("detail") or b.get("title")),
        "repro_steps": [str(s) for s in b.get("steps") or [] if str(s).strip()],
        "confirmed": _confirmed(b),
        "extensions": {k: b.get(k) for k in ("key", "persona", "probe", "screen", "kind", "seen",
                                             "tries", "unverified", "video", "network_summary",
                                             "judged", "review", "also", "severity_source")
                       if b.get(k) not in (None, [], {})} | {"origin": "hunt/bugs.json"},
    }
    if b.get("screen_title"):
        bug["screen"] = _text(b["screen_title"])
    if b.get("severity"):
        bug["severity"] = _text(b["severity"])
    if refs:
        bug["evidence_refs"] = refs
    if (s := _symptom(b.get("kind"))):
        bug["symptom"] = s
    return bug


def _test(n: int, c: dict) -> dict:
    """One entry of cases_out.json (sweep/behaviours.py `cases`): a behaviour that held."""
    steps = []
    for raw in c.get("steps") or []:
        text = str(raw).strip()
        m = _TAG.match(text)
        step: dict[str, Any] = {"text": text[m.end():].strip() if m else text}
        if m:
            step["role"] = m.group(1).lower()
        if step["text"]:
            steps.append(step)
    test: dict[str, Any] = {
        "id": f"T{n}", "title": _text(c.get("title")).strip() or f"test {n}",
        "steps": steps, "check": _text(c.get("expected")),
        # cases_out.json holds only behaviours confirmed by a model-free replay
        "verdict": "passed",
        "extensions": {k: c.get(k) for k in ("key", "priority", "provenance", "video",
                                             "step_actions", "covers")
                       if c.get(k) not in (None, [], "")},
    }
    if c.get("area"):
        test["area"] = _text(c["area"])
    return test


def translate(run_dir: str | Path, record_dir: str | Path, *, wall_time_s: float,
              version: str = "unknown", pin: dict[str, str] | None = None) -> Translation:
    """Write the adapter's half of an episode record (report.json, events.jsonl,
    usage.json, tests.json, capabilities.json, files/) for the Crawler run folder
    `run_dir` into `record_dir`. The bench writes episode.json and device_facts.json
    (`write_bench_files`). A missing stage file is not an error: a run cut short by the
    time limit has what it had, and `missing` says what was absent."""
    run, record = Path(run_dir), Path(record_dir)
    record.mkdir(parents=True, exist_ok=True)
    out = Translation(record)
    for name in ("graph.json", "cases_out.json", "bugs.json", "hunt/bugs.json"):
        if not (run / name).is_file():
            out.missing.append(name)

    ev = _Events(record)
    graph = _load(run / "graph.json", out.problems)
    shown = _graph_events(run, graph, ev) if isinstance(graph, dict) else {}
    by_title: dict[str, str] = {}
    nodes = (graph.get("nodes") or []) if isinstance(graph, dict) else []
    for n in nodes:
        if isinstance(n, dict) and n.get("title"):
            by_title.setdefault(str(n["title"]), str(n.get("id")))

    bugs: list[dict] = []
    recorded = _load(run / "bugs.json", out.problems)
    if isinstance(recorded, list):
        for b in recorded:
            if isinstance(b, dict):
                bugs.append(_recorded_bug(len(bugs) + 1, b, run, shown, by_title, ev))
    elif recorded is not None:
        out.problems.append("bugs.json: not a list")
    hunt_doc = _load(run / "hunt" / "bugs.json", out.problems)
    hunt_list = hunt_doc.get("bugs") if isinstance(hunt_doc, dict) else hunt_doc
    if isinstance(hunt_list, list):
        for n, b in enumerate((x for x in hunt_list if isinstance(x, dict)), 1):
            bugs.append(_hunt_bug(n, b, run / "hunt", shown, ev))
    elif hunt_doc is not None:
        out.problems.append("hunt/bugs.json: no bugs list")

    cases = _load(run / "cases_out.json", out.problems)
    tests = [_test(n, c) for n, c in enumerate(
        (c for c in cases if isinstance(c, dict)) if isinstance(cases, list) else [], 1)]

    report: dict[str, Any] = {"contract_version": 1, "verdict": "not_applicable",
                              "source": "harness_output", "bugs": bugs}
    if out.problems:
        report["parse_errors"] = list(out.problems)
    if isinstance(hunt_doc, dict):
        report["extensions"] = {
            "hunt_not_confirmed": len(hunt_doc.get("not_confirmed") or []),
            "hunt_rejected_by_judge": len(hunt_doc.get("rejected_by_judge") or []),
        }
    meta = (graph or {}).get("meta") if isinstance(graph, dict) else None
    usage = {
        "contract_version": 1, "model": "none", "input_tokens": 0, "output_tokens": 0,
        # the CLI run keeps no token or cost record in its folder
        "cost_usd": None, "cost_source": "unavailable",
        "wall_time_s": round(max(0.0, float(wall_time_s)), 3),
        "steps": None, "steps_source": "none",
        "extensions": {"explore_meta": meta} if isinstance(meta, dict) else {},
    }
    caps = {"contract_version": 1,
            "harness": {"name": HARNESS, "version": version or "unknown",
                        "pin": pin or {"kind": "none", "value": ""}},
            **CAPABILITIES}

    _write_json(record / "report.json", report)
    _write_json(record / "usage.json", usage)
    _write_json(record / "capabilities.json", caps)
    _write_json(record / "tests.json", {"contract_version": 1, "tests": tests})
    (record / "events.jsonl").write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in ev.lines))
    out.bugs, out.tests = len(bugs), len(tests)
    out.observations, out.notes = ev.count("observation"), ev.count("note")
    return out


def _write_json(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")


# ── the bench's own files ────────────────────────────────────────────────────


def episode_doc(*, episode_id: str, app_id: str, package: str, active_defects: list[str],
                configuration: str | None, corpus_version: str, brief_version: int,
                time_limit_s: float | None, exit_code: int | None, timed_out: bool,
                condition: str = "raw") -> dict[str, Any]:
    """episode.json for a Crawler exploration episode. `condition` raw: the Crawler drives
    adb itself. The gates are the levels the manifest declares."""
    seeded = bool(active_defects)
    doc: dict[str, Any] = {
        "contract_version": 1, "episode_id": episode_id, "track": "exploration",
        "condition": condition, "app": {"id": app_id, "package": package}, "case_id": None,
        "build": "seeded" if seeded else "clean", "active_defects": list(active_defects),
        "brief_version": brief_version, "corpus_version": corpus_version,
        "limits": {"step_cap": None, "time_limit_s": time_limit_s},
        "stop": {"exit_code": exit_code, "truncated": False, "timed_out": timed_out},
        "gates": {"contamination": "not_checkable", "budget": "not_enforced"},
    }
    if seeded:
        doc["configuration"] = configuration or ",".join(active_defects)
    return doc


def device_facts_doc(*, launched: bool, fired: list[str] | None, app_crash_count: int | None,
                     app_crashes: list[dict] | None, ended_in_package: str | None,
                     package: str) -> dict[str, Any]:
    """device_facts.json for an exploration episode (no completion oracle)."""
    doc: dict[str, Any] = {
        "contract_version": 1, "staging": {"status": "ok", "detail": ""},
        "agent_launched": launched,
        "oracle": {"result": "not_applicable" if launched else "not_read", "detail": ""},
        "fired": fired if launched else None,
        "app_crash_count": app_crash_count if launched else None,
        "ended_in_package": ended_in_package if launched else None,
        "off_app": (bool(ended_in_package) and ended_in_package != package) if launched
        and ended_in_package is not None else None,
        "adbd_at_end": None,
    }
    if launched and app_crashes:
        doc["app_crashes"] = app_crashes[:40]
    return doc


#: Beside the record, never read by the scorer: stage-check's result after the run. The
#: bench files' schemas have no field for it yet (and no `extensions`); the exploration
#: track (plan X5) decides how a run whose flags were lost is excluded.
FLAGS_CHECK_FILE = "flags_check.json"


def write_bench_files(record_dir: str | Path, episode: dict, facts: dict,
                      flags_check: dict[str, Any] | None = None) -> None:
    record = Path(record_dir)
    record.mkdir(parents=True, exist_ok=True)
    _write_json(record / "episode.json", episode)
    _write_json(record / "device_facts.json", facts)
    if flags_check is not None:
        _write_json(record / FLAGS_CHECK_FILE, flags_check)


# ── one episode: launch on a staged build, check the flags, translate ────────


@dataclass
class EpisodeOutcome:
    """What `run_episode` did. `flags_ok` False: the run did not happen on the staged
    configuration (the flags file was removed or changed)."""
    episode_id: str
    episode_dir: Path
    record: Path
    run_dir: Path
    exit_code: int | None
    timed_out: bool
    wall_time_s: float
    flags_ok: bool
    flags_problems: list[str]
    translation: Translation
    validation: list[str]


def qualock_pin(prefix: list[str]) -> tuple[str, dict[str, str]]:
    """(version, pin) of the Qualock checkout the prefix runs, when it names one."""
    import subprocess

    if "--directory" not in prefix:
        return "unknown", {"kind": "none", "value": ""}
    where = prefix[prefix.index("--directory") + 1]
    try:
        sha = subprocess.run(["git", "-C", where, "rev-parse", "HEAD"], capture_output=True,
                             text=True, timeout=10, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        sha = ""
    if re.fullmatch(r"[0-9a-f]{40}", sha):
        return "unknown", {"kind": "commit", "value": sha}
    return "unknown", {"kind": "none", "value": ""}


async def _launch(cmd: list[str], env: dict[str, str], log: Path,
                  time_limit_s: float | None) -> tuple[int | None, bool]:
    """Run `cmd` to its exit or the time limit. At the limit the process group gets SIGINT
    (the Crawler saves its map on an interrupt), then SIGKILL after a grace period."""
    import asyncio
    import signal

    with log.open("wb") as fh:
        proc = await asyncio.create_subprocess_exec(*cmd, env=env, stdout=fh,
                                                    stderr=asyncio.subprocess.STDOUT,
                                                    start_new_session=True)
        try:
            await asyncio.wait_for(proc.wait(), timeout=time_limit_s)
            return proc.returncode, False
        except TimeoutError:
            for sig, grace in ((signal.SIGINT, 120.0), (signal.SIGKILL, 30.0)):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    await asyncio.wait_for(proc.wait(), timeout=grace)
                    break
                except TimeoutError:
                    continue
            return proc.returncode, True


async def run_episode(staged: Any, *, runs_root: Path, minutes: float, hunt_minutes: float,
                      time_limit_s: float | None, condition: str = "raw",
                      prefix: list[str] | None = None) -> EpisodeOutcome:
    """One Crawler exploration episode on the build `qualgent-bench stage` left
    (`staged`: its StagingRecord). Refuses to start when the flags file is not intact;
    after the run, checks it again, reads the bench's device facts and writes a full
    episode record into `<runs_root>/<episode id>/record`."""
    import time

    from .. import brief, corpus, staging
    from .. import episode_runner as er
    from ..episode_record import validate_record
    from ..replay import crash_window
    from ..verify.canary import fired_markers

    before = await staging.check_staging(staged)
    if not before.ok:
        raise CrawlerCommandError("the staged build is not intact before the run: "
                                  + "; ".join(before.problems))
    episode_id = er.new_episode_id()
    episode_dir = Path(runs_root) / episode_id
    run_dir, record = episode_dir / "crawler", episode_dir / "record"
    if run_dir.exists() and any(run_dir.iterdir()):
        raise CrawlerCommandError(f"{run_dir} is not empty; the Crawler would resume it")
    run_dir.mkdir(parents=True, exist_ok=True)

    prefix = prefix if prefix is not None else qualock_prefix()
    cmd = crawler_command(staged.package, serial=staged.serial, minutes=minutes,
                          hunt_minutes=hunt_minutes, out=run_dir, prefix=prefix)
    (episode_dir / "command.json").write_text(json.dumps({"argv": cmd}, indent=1) + "\n")
    since = await crash_window(staged.serial)
    began = time.monotonic()
    exit_code, timed_out = await _launch(cmd, crawler_env(), episode_dir / "crawler.log",
                                         time_limit_s)
    wall = time.monotonic() - began

    after = await staging.check_staging(staged)
    spec: dict[str, Any] = {}
    if since:
        await er._record_app_crashes(staged.serial, staged.package, since, spec)
    fired = await fired_markers(staged.serial, staged.package)
    ended = await er.foreground_package(staged.serial)

    version, pin = qualock_pin(prefix)
    tr = translate(run_dir, record, wall_time_s=wall, version=version, pin=pin)
    write_bench_files(
        record,
        episode_doc(episode_id=episode_id, app_id=staged.app_id, package=staged.package,
                    active_defects=list(staged.active_defects),
                    configuration=staged.configuration, corpus_version=corpus.corpus_version(),
                    brief_version=brief.BRIEF_VERSION, time_limit_s=time_limit_s,
                    exit_code=exit_code, timed_out=timed_out, condition=condition),
        device_facts_doc(launched=True, fired=fired,
                         app_crash_count=spec.get("app_crash_count"),
                         app_crashes=spec.get("app_crashes"), ended_in_package=ended,
                         package=staged.package),
        flags_check={"ok": after.ok, "problems": after.problems, "notes": after.notes,
                     "configuration": staged.configuration},
    )
    return EpisodeOutcome(episode_id, episode_dir, record, run_dir, exit_code, timed_out,
                          round(wall, 1), after.ok, after.problems, tr,
                          validate_record(record))
