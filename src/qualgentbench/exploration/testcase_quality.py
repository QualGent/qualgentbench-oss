"""Test-case quality by neutral replay (QUA-3852; docs/exploration-track.md section 4).

An explorer writes test cases (`tests.json` of its episode record). Test cases have no
planted truth, so their quality comes from execution: the benchmark's own pinned
replayer (`data/quality-replay.json`, the G4 pin, decision 9) runs each test as written
and says whether its check held.

What happens to one clean-build suite
    1. Free triage (`triage`): a test with no check, a trivial test (fewer than 2 acting
       steps), a duplicate of an earlier test, and every test past the first 25 that
       remain are not replayed.
    2. Each remaining test is replayed `REPEATS` (3) times on the CLEAN build, each replay
       staged fresh (same staging as `qualgent-bench stage --config clean`).
    3. Each test that passed 3 of 3 ("usable as written") is replayed once on every
       seeded configuration of the app (`data/exploration/configurations.yaml`). A
       replay that does not pass there is a kill; the canary (`fired`) and the app's
       crash record attribute it to a defect.

Setup steps (QUA-3881, test replay version 2): steps with role `setup` state what must
be true before the test starts ("Alice Example is a contact"). A fresh build has none of
the explorer's data, so the replayer makes each setup line true itself, by any means the
app allows, then runs the other steps. Only those other steps are numbered and scored;
a replay whose setup could not be made true ends `setup_failed step=<n>` and counts as
not passed (on a seeded build it is neither a pass nor a kill). Each row also reports
the share of its tests that need setup.

Wording differences (QUA-3889, test replay version 3): the pass rule stays lenient. A
replay whose intended outcome holds while the screen words the check differently
(formatting, label or casing of the SAME value; a different value is a fail) ends
`passed wording_differs step=<n>` with one `WORDING: expected "<x>" seen "<y>"` line per
difference. It is a pass everywhere a pass counts; each row also reports the tests with
such a pass and the pass rates with and without them (the strict rates).

The replay verdict is the replayer's own RESULT line (`passed`, `passed wording_differs
step=<n>`, `failed step=<n>`, `not_followed step=<n>`, `setup_failed step=<n>`), taken only when the replay ended on its own: a truncated,
call-capped or timed-out replay, or one with no RESULT line, is `no_verdict`, retried
once, then counted as not passed. Unlike G4 this verdict is a model's judgement: a test
has no planted truth. The seeded replays are anchored on the canary.

What the G4 replayer is, and is not, reused for (plan section 12's open item)
    `quality_replay` replays a BUG REPORT on a JOURNEY CASE: `build_task` stages a
    journey case's seeded task (its precondition included), the brief asks the agent to
    reproduce a bug, and the verdict is the defect's canary plus a truth text. None of
    that fits a written test, which has no case, no defect and no truth text. What is
    reused unchanged: the pin (agent, model, provider, tooling), the budget rule
    (`quality_replay.step_budget` / `call_cap`, device actions, 3 x the steps, floor 10;
    call cap 4 x, floor 60), `episode_runner.run_episode` with its staging, budget hook,
    meter, contamination scan and cost accounting, and the executor shape. New here: the
    brief, the RESULT parsing, the task (staged from a configuration, not a case), and
    the scoring. The first real check (2026-12-11, version 1) ended `not_followed step=1`
    on all 3 replays: the test's first step was a setup line naming data the explorer
    had made. Version 2 is the owner's answer to that (QUA-3881).

Saved state
    `<replay dir>/<opaque id>/<episode>/result.json`, task type `test_replay`; the saved
    episodes are the state (`collect`), so a stopped run continues and episodes from
    several machines fold together. `score` writes `<replay dir>/testcase_quality.json`.

    python -m qualgentbench.exploration.testcase_quality plan  RECORDS... --replay-dir D
    python -m qualgentbench.exploration.testcase_quality score RECORDS... --replay-dir D
    python -m qualgentbench.exploration.testcase_quality run   RECORDS... --replay-dir D \\
        --device S --mcp-server URL [--clean-only] [--max-tests N] [--max-episodes N] --yes

`plan` and `score` touch no device and start no agent. `run` starts paid replays.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import exploration_configs, failures, pricing, rates
from .. import quality_replay as qr
from ..result import VerifierResult
from ..task import BenchmarkTask
from ..transcript import TranscriptParser

TEST_REPLAY_VERSION = qr.TEST_REPLAY_VERSION
#: `result.json`'s `task_type` for a test-replay episode. No board, rescore or rate that
#: filters on another task type reads it.
TASK_TYPE = "test_replay"
#: The key of the replay block in the task's spec and in its saved metrics.
KEY = "test_replay"
RESULT_FILE = "result.json"
SCORE_FILE = "testcase_quality.json"

#: Clean replays per test (owner decision, 2026-12-10).
REPEATS = 3
#: Tests replayed per suite after the free buckets; the rest are "not replayed (cap)".
CAP = 25
#: A test with fewer acting steps than this is trivial.
MIN_ACTS = 2

CLEAN = "clean"

# The free buckets (section 4.1) and the replayed ones (4.3).
NO_CHECK, TRIVIAL, DUPLICATE, OVER_CAP, REPLAY = (
    "no_check", "trivial", "duplicate", "over_cap", "replay")
USABLE, NEEDS_REPAIR, DOES_NOT_WORK = "usable", "needs_repair", "does_not_work"
PENDING, UNAVAILABLE = "pending", "unavailable"
STATUSES = (USABLE, NEEDS_REPAIR, DOES_NOT_WORK, NO_CHECK, TRIVIAL, DUPLICATE, OVER_CAP,
            PENDING, UNAVAILABLE)

# Replay verdicts.
PASSED, FAILED, NOT_FOLLOWED, NO_VERDICT = "passed", "failed", "not_followed", "no_verdict"
#: Version 2: a setup line could not be made true. Never a pass; on a seeded build
#: neither a pass nor a kill (only the action steps are scored).
SETUP_FAILED = "setup_failed"
#: A seeded replay's status when its setup could not be established.
SEEDED_SETUP_FAILED = "setup_failed"

#: The setup role in tests.json (contract v1). Only an explicit role makes a setup line:
#: an untagged "Launch the app" stays a step (the brief says it is already done).
SETUP_ROLE = "setup"
#: Budget weight of one setup line: a stated fact ("X is a contact") can take several
#: actions to make true, where a written step is about one.
SETUP_BUDGET_WEIGHT = 3

#: Version 3 (QUA-3889, owner decision 2026-12-11): the qualifier on a pass whose
#: intended outcome holds while the screen words it differently from the test
#: (formatting, label or casing of the same value). Still `PASSED` everywhere a pass
#: counts; the episode block carries `wording_differs` and the quoted differences.
WORDING_DIFFERS = "wording_differs"
#: The most `WORDING:` lines kept per replay, and characters kept per quoted text.
WORDING_MAX_LINES = 5
WORDING_MAX_CHARS = 200

#: The replayer's last RESULT line. The brief spells every form; a setup line's number
#: may be written `S<n>`, as the brief labels it. Only `passed` takes the qualifier.
_RESULT_RE = re.compile(
    r"RESULT:\s*(passed|failed|not_followed|setup_failed)"
    r"(?:\s+(wording_differs))?(?:\s+step\s*=\s*S?(\d+))?",
    re.IGNORECASE)
#: One quoted difference: `WORDING: expected "<test's text>" seen "<screen's text>"`.
_WORDING_RE = re.compile(
    r"^[\s>*-]*WORDING:\s*expected\s*\"([^\"\n]*)\"\s*,?\s*seen\s*\"([^\"\n]*)\"",
    re.IGNORECASE | re.MULTILINE)
#: An untagged step that only gets the app to where the test starts: launch, open or
#: start the app, sign or log in (the doc's "launch, open, sign in"). "Open the Groups
#: tab" acts on the app and counts.
_SETUP_STEP_RE = re.compile(
    r"^\s*(?:(?:re)?launch\b|(?:open|start)\s+(?:the\s+)?(?:app|application)\b"
    r"|sign\s*(?:in|into)\b|log\s*(?:in|into)\b)", re.IGNORECASE)
_NORM_RE = re.compile(r"[^\w\s]+")


class TestQualityError(ValueError):
    """The suites cannot be loaded, planned or scored as asked. The message says why."""


# ── suites ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Suite:
    """The tests.json of one exploration episode record."""
    record: str                       # the record folder, absolute
    harness: str                      # capabilities.json harness.name
    model: str                        # usage.json model
    condition: str                    # episode.json condition
    app_id: str
    episode_id: str
    build: str                        # clean | seeded
    configuration: str | None
    tests: tuple[dict[str, Any], ...] = field(compare=False, hash=False)
    #: What the loader had to assume (no episode.json: build taken as clean).
    notes: tuple[str, ...] = ()
    #: `bug_quality.load_episode`'s verdict on the record: scored, excluded or void
    #: (flags file lost or rewritten). Only `scored` suites are replayed or counted.
    status: str = "scored"
    reason: str = ""

    @property
    def row(self) -> str:
        """The board row: the harness at its pin (contract v1 "Row identity")."""
        return f"{self.harness} · {self.model} · {self.condition}"

    @property
    def key(self) -> str:
        return f"{self.app_id}/{self.episode_id}"


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise TestQualityError(f"unreadable {path}: {exc}") from None


def load_suite(folder: str | Path, *, app_id: str | None = None) -> Suite:
    """One record folder as a suite. A folder written by `crawler-translate` or
    `qa-agent-translate` alone has no `episode.json` (the bench writes it): then
    `app_id` must be given and the build is taken as clean, which the suite notes."""
    folder = Path(folder).resolve()
    episode = _read(folder / "episode.json")
    caps = _read(folder / "capabilities.json") or {}
    usage = _read(folder / "usage.json") or {}
    tests_doc = _read(folder / "tests.json")
    notes: list[str] = []
    if episode is None:
        if not app_id:
            raise TestQualityError(f"{folder} has no episode.json: pass --app to name the "
                                   "app (the build is then taken as clean)")
        notes.append("no episode.json: build taken as clean")
        episode = {"app": {"id": app_id}, "build": CLEAN, "condition": "unknown",
                   "episode_id": "rec-" + hashlib.sha256(str(folder).encode()).hexdigest()[:12],
                   "track": "exploration"}
    if episode.get("track") != "exploration":
        raise TestQualityError(f"{folder} is not an exploration episode "
                               f"(track {episode.get('track')!r})")
    if app_id and (episode.get("app") or {}).get("id") != app_id:
        raise TestQualityError(f"{folder} is an episode of "
                               f"{(episode.get('app') or {}).get('id')!r}, not {app_id!r}")
    status, reason = "scored", ""
    if (folder / "episode.json").exists():
        # The same reader, exclusions and flags_check.json void rule as the bug scorer,
        # so the two scorers drop the same episodes (docs/exploration-track.md 2.3).
        from . import bug_quality
        ep = bug_quality.load_episode(folder)
        status, reason = ep.status, ep.reason
    if tests_doc is None:
        notes.append("no tests.json: the explorer wrote no test")
    tests = tuple(t for t in (tests_doc or {}).get("tests") or [] if isinstance(t, dict))
    return Suite(record=str(folder), harness=str((caps.get("harness") or {}).get("name")
                                                 or "unknown"),
                 model=str(usage.get("model") or "none"),
                 condition=str(episode.get("condition") or "unknown"),
                 app_id=str((episode.get("app") or {}).get("id") or ""),
                 episode_id=str(episode.get("episode_id") or ""),
                 build=str(episode.get("build") or CLEAN),
                 configuration=episode.get("configuration"), tests=tests,
                 notes=tuple(notes), status=status, reason=reason)


def find_suites(paths: Iterable[str | Path], *, app_id: str | None = None,
                harness: str | None = None, skip: Iterable[str | Path] = ()) -> list[Suite]:
    """Every exploration record under `paths`. A path that is itself a record (it holds
    episode.json or tests.json) is one suite; any other directory is searched for
    `episode.json` files of the exploration track. `skip` (the replay directory) is
    never searched. Sorted by app, row and episode id."""
    skipped = [Path(s).resolve() for s in skip]
    out: dict[str, Suite] = {}
    for p in paths:
        p = Path(p).resolve()
        if not p.is_dir():
            raise TestQualityError(f"{p} is not a directory")
        if (p / "episode.json").exists() or (p / "tests.json").exists():
            folders = [p]
        else:
            folders = [e.parent for e in sorted(p.rglob("episode.json"))
                       if not any(e.is_relative_to(s) for s in skipped)]
        for f in folders:
            if (f / "episode.json").exists():
                doc = _read(f / "episode.json") or {}
                if doc.get("track") != "exploration":
                    continue
                if app_id and (doc.get("app") or {}).get("id") != app_id:
                    continue
            suite = load_suite(f, app_id=app_id)
            if harness and suite.harness != harness:
                continue
            out[suite.record] = suite
    return sorted(out.values(), key=lambda s: (s.app_id, s.row, s.episode_id))


# ── free triage (section 4.1) ──────────────────────────────────────────────────

def _norm(text: Any) -> str:
    return " ".join(_NORM_RE.sub(" ", str(text or "").lower()).split())


def acting_steps(test: dict[str, Any]) -> int:
    """Steps that act on the feature: role `act`, or an untagged step that is not
    launching, opening or signing in to the app. `setup` and `verify` never count."""
    n = 0
    for step in test.get("steps") or []:
        role = step.get("role")
        if role == "act" or (role is None and not _SETUP_STEP_RE.match(str(step.get("text")))):
            n += 1
    return n


def needs_setup(test: dict[str, Any]) -> bool:
    """The test has at least one step with role `setup` (the side number per row)."""
    return any(s.get("role") == SETUP_ROLE for s in test.get("steps") or [])


@dataclass(frozen=True)
class Triage:
    test_id: str
    bucket: str                     # NO_CHECK | TRIVIAL | DUPLICATE | OVER_CAP | REPLAY
    acting_steps: int
    duplicate_of: str | None = None
    needs_setup: bool = False


def triage(tests: Iterable[dict[str, Any]], *, cap: int = CAP) -> list[Triage]:
    """Section 4.1, in suite order: no check, trivial, duplicate (same normalised step
    texts and check as ANY earlier test), then the replay cap over what remains."""
    out: list[Triage] = []
    seen: dict[tuple, str] = {}
    kept = 0
    for t in tests:
        tid = str(t.get("id"))
        acts = acting_steps(t)
        setup = needs_setup(t)
        sig = (tuple(_norm(s.get("text")) for s in t.get("steps") or []), _norm(t.get("check")))
        first = seen.setdefault(sig, tid)
        if not str(t.get("check") or "").strip():
            out.append(Triage(tid, NO_CHECK, acts, needs_setup=setup))
        elif acts < MIN_ACTS:
            out.append(Triage(tid, TRIVIAL, acts, needs_setup=setup))
        elif first != tid:
            out.append(Triage(tid, DUPLICATE, acts, duplicate_of=first, needs_setup=setup))
        elif kept >= cap:
            out.append(Triage(tid, OVER_CAP, acts, needs_setup=setup))
        else:
            kept += 1
            out.append(Triage(tid, REPLAY, acts, needs_setup=setup))
    return out


# ── units, the brief and the verdict ───────────────────────────────────────────

def written_test(test: dict[str, Any]) -> dict[str, Any]:
    """What the replayer is given: the title, the setup lines (steps with role
    `setup`), the other step texts in order and the check. Never the id, the area, the
    explorer's verdict, its finding or any extension. `setup` is present only when the
    test has a setup line."""
    steps = test.get("steps") or []
    setup = [str(s.get("text") or "") for s in steps if s.get("role") == SETUP_ROLE]
    out: dict[str, Any] = {"title": str(test.get("title") or "")}
    if setup:
        out["setup"] = setup
    out["steps"] = [str(s.get("text") or "") for s in steps if s.get("role") != SETUP_ROLE]
    out["check"] = str(test.get("check") or "")
    return out


@dataclass(frozen=True)
class TestUnit:
    """One replay episode to run: one test, on one build, one attempt."""
    suite: str                       # Suite.key
    row: str
    app_id: str
    test_id: str
    configuration: str               # CLEAN or a configuration name
    active: tuple[str, ...]
    attempt: int                     # 1-based among this target's episodes
    test: dict[str, Any] = field(compare=False, hash=False, default_factory=dict)

    @property
    def build(self) -> str:
        return CLEAN if self.configuration == CLEAN else "seeded"

    @property
    def target(self) -> str:
        return f"{self.suite}#{self.test_id}@{self.configuration}"

    @property
    def key(self) -> str:
        return f"{self.target}#{self.attempt}"

    @property
    def task_id(self) -> str:
        """Opaque: it names the replayer's working directory, so it must say nothing
        about the explorer, the test or the build."""
        return "test-replay-" + hashlib.sha256(self.target.encode()).hexdigest()[:12]

    def identity(self) -> dict[str, Any]:
        return {"key": self.key, "target": self.target, "suite": self.suite, "row": self.row,
                "app_id": self.app_id, "test_id": self.test_id,
                "configuration": self.configuration, "build": self.build,
                "active": list(self.active), "attempt": self.attempt}


def fingerprint(config: qr.ReplayConfig) -> dict[str, Any]:
    """What a test-replay episode was run under. Episodes are counted together only
    when this is equal."""
    return {"test_replay_version": TEST_REPLAY_VERSION, "agent": config.agent,
            "model": config.model, "provider": config.provider, "tooling": config.tooling,
            "budget_unit": "actions", "budget_factor": config.budget_factor,
            "budget_floor": config.budget_floor, "call_cap_factor": config.call_cap_factor,
            "call_cap_floor": config.call_cap_floor, "repeats": REPEATS,
            "setup_budget_weight": SETUP_BUDGET_WEIGHT}


def render_test(test: dict[str, Any]) -> str:
    steps = test.get("steps") or []
    setup = test.get("setup") or []
    body = "\n".join(f"  {i}. {s}" for i, s in enumerate(steps, 1))
    pre = ("Setup (make each line true before step 1):\n"
           + "\n".join(f"  S{i}. {s}" for i, s in enumerate(setup, 1)) + "\n") if setup else ""
    return (f"Title: {test.get('title') or '(none)'}\n"
            f"{pre}"
            f"Steps:\n{body or '  (none)'}\n"
            f"Check: {test.get('check') or '(none)'}")


def budget_steps(test: dict[str, Any]) -> int:
    """The step count the action budget is computed from: the steps, plus
    `SETUP_BUDGET_WEIGHT` per setup line."""
    return len(test.get("steps") or []) + SETUP_BUDGET_WEIGHT * len(test.get("setup") or [])


def brief(task: BenchmarkTask, device_serial: str, tooling: str) -> str:
    """The replayer's assignment: one written test case, run as written. The same text
    for every explorer's tests and every build; it names neither."""
    from .. import brief as _brief
    block = (task.bug_spec or {}).get(KEY) or {}
    test = block.get("test") or {}
    note = _brief.tooling_note(tooling, device_serial)
    if test.get("setup"):
        setup_rule = """
The test case starts with Setup lines. They say what must already be true when step 1
starts; they are not what is being tested. Before step 1, make each Setup line true in
the app, in whatever way the app itself allows (for example, create the item a line
names). When a Setup line is already true, go on. Then carry out the steps.
"""
        setup_result = """  RESULT: setup_failed step=<n>       (Setup line S<n> could not be made true; the
                                        steps were not run)
"""
    else:
        setup_rule = setup_result = ""
    return f"""You are a QA engineer running a written test case on the Android app `{task.app_name}`.

## Device & App
The app (`{task.bundle_id}`) is installed and running on Android device `{device_serial}`, in a fresh starting state.
{note}

## Important
You do NOT have the app's source code. Run the test case below ONLY by interacting with
the running app on the device. Carry out the steps in order, as written. When a step
says to launch or open the app and it is already open, go on. Then decide whether the
check holds on the screen. Do not fix, extend or rewrite the test.
{setup_rule}
## Test case
{render_test(test)}

## Wording differences
A step or the check may name a text that the screen shows in a different wording. A
wording difference is the SAME value shown with different formatting, a different label
or different casing: for example a number shown as "1,234" where the test says "1234",
a date under the label "Due" where the test says "Due date", or "SETTINGS" where the
test says "Settings". A different value is NOT a wording difference, it is a failure:
other digits or characters, another name, a missing item, a different count or state.

## When you are done
Finish your FINAL message with exactly one of these RESULT lines (a `passed
wording_differs` line is followed only by its WORDING lines, below):
  RESULT: passed                       (every step was carried out and the check holds,
                                        worded as the test words it)
  RESULT: passed wording_differs step=<n>
                                       (every step was carried out and the check holds,
                                        but step <n> or the check is worded differently on
                                        the screen; n is the step, or the number after the
                                        last step for the check)
  RESULT: failed step=<n>              (the steps were carried out but the app did not do
                                        what step <n> or the check expects; n is the step,
                                        or the number after the last step for the check)
  RESULT: not_followed step=<n>        (step <n> could not be carried out as written)
{setup_result}
After `RESULT: passed wording_differs step=<n>`, write one line per difference:
  WORDING: expected "<the text the test names>" seen "<the text the screen shows>"
"""


def parse_result(text: str) -> tuple[str, int | None] | None:
    """(verdict, step) from the replayer's LAST RESULT line, or None when it wrote none.
    `passed wording_differs` reads as `passed` here; `wording_differs` says which."""
    found = _RESULT_RE.findall(text or "")
    if not found:
        return None
    verdict, _qualifier, step = found[-1]
    return verdict.lower(), (int(step) if step else None)


def wording_differs(text: str) -> bool:
    """The replayer's LAST RESULT line is `passed wording_differs` (version 3)."""
    found = _RESULT_RE.findall(text or "")
    return bool(found) and found[-1][0].lower() == PASSED and bool(found[-1][1])


def wording_lines(text: str) -> list[dict[str, str]]:
    """The `WORDING: expected "<x>" seen "<y>"` lines of `text`, in order, at most
    `WORDING_MAX_LINES`, each text cut to `WORDING_MAX_CHARS`. Read from the agent's own
    text (`final_text`), where the quotes are not JSON-escaped."""
    return [{"expected": e.strip()[:WORDING_MAX_CHARS], "seen": s.strip()[:WORDING_MAX_CHARS]}
            for e, s in _WORDING_RE.findall(text or "")[:WORDING_MAX_LINES]]


def final_text(transcript: str) -> str:
    """The replayer's last own text that holds a RESULT line (the CLI's final summary or
    an assistant message, either transcript format), else the transcript as given (a
    plain-text transcript, as tests write)."""
    from ..transcript import timeline
    texts = [e.text for e in timeline(transcript or "")
             if e.kind in ("message", "final") and "RESULT:" in e.text]
    return texts[-1] if texts else (transcript or "")


def decide(said: tuple[str, int | None] | None, *, truncated: bool = False,
           call_capped: bool = False, timed_out: bool = False,
           differs: bool = False, wording: list[dict[str, str]] | None = None
           ) -> dict[str, Any]:
    """The replay verdict. Pure. A replay that did not end on its own gives no verdict,
    whatever it said: it may have judged before running the steps. `differs` (the
    RESULT line was `passed wording_differs`) only qualifies a pass: the verdict stays
    `passed`, with `wording_differs` true and the quoted differences in `wording`."""
    if truncated or call_capped or timed_out:
        why = ("the action budget ran out" if truncated
               else "the tool-call cap was hit" if call_capped else "the time limit was hit")
        return {"verdict": NO_VERDICT, "step": None, "reason": f"no verdict: {why}",
                WORDING_DIFFERS: False, "wording": []}
    if said is None:
        return {"verdict": NO_VERDICT, "step": None,
                "reason": "no verdict: the replayer wrote no RESULT line",
                WORDING_DIFFERS: False, "wording": []}
    verdict, step = said
    differs = differs and verdict == PASSED
    reason = {PASSED: "the replayer ran the steps and the check held",
              FAILED: "the replayer ran the steps and the check did not hold",
              NOT_FOLLOWED: "a step could not be carried out as written",
              SETUP_FAILED: "a setup line could not be made true"}[verdict]
    if differs:
        reason += ", worded differently on the screen"
    if step is not None:
        reason += f" (setup line S{step})" if verdict == SETUP_FAILED else f" (step {step})"
    return {"verdict": verdict, "step": step, "reason": reason,
            WORDING_DIFFERS: differs, "wording": list(wording or []) if differs else []}


def test_replay_verdict(transcript: str, model: str, task: BenchmarkTask) -> VerifierResult:
    """`EpisodeOptions.verdict_fn` for a test-replay episode. The saved metrics carry no
    `reports` list, so nothing that scores journey reports can read this episode."""
    from ..bugs import _bash_adb_events, _device_actions
    from ..contamination import scan as contamination_scan
    from ..interactions import mcp_actions

    spec = task.bug_spec or {}
    block = spec.get(KEY) or {}
    tooling = str(spec.get("tooling") or "mcp")
    parser = TranscriptParser(transcript)
    contamination = contamination_scan(parser, spec.get("workspace"),
                                       devloop_roots=spec.get("devloop_roots"),
                                       nonce=spec.get("flag_nonce"),
                                       adbd_at_end=spec.get("adbd_at_end"))
    device_actions = _device_actions(parser, tooling)
    if tooling == "raw":
        evidence = len(_bash_adb_events(parser)) >= 1
    else:
        evidence = (len(parser.observation_texts()) >= 1
                    and len(parser.successful_device_events()) >= 1)
    truncated, call_capped = bool(spec.get("truncated")), bool(spec.get("call_capped"))
    said = parse_result(transcript)
    differs = wording_differs(transcript)
    answer = decide(said, truncated=truncated, call_capped=call_capped,
                    timed_out=bool(spec.get("timed_out")), differs=differs,
                    wording=wording_lines(final_text(transcript)) if differs else None)
    actions = spec.get("actions") if isinstance(spec.get("actions"), int) else spec.get("hook_steps")
    if not isinstance(actions, int):
        actions = (sum(mcp_actions(e.name) for e in parser.events() if e.success)
                   if tooling == "mcp" else device_actions)
    budget = spec.get("step_budget")
    fired = spec.get("fired")
    metrics = {
        "app_id": spec.get("app_id"),
        KEY: {"unit": block.get("unit") or {}, "replayer": block.get("replayer") or {},
              **answer, "agent_said": said[0] if said else None},
        "bugs_present": list(spec.get("active_bugs") or []),
        "fault_fired": fired,
        "app_crashes": int(spec.get("app_crash_count") or 0),
        "budget_unit": "actions", "steps": actions, "step_budget": budget,
        "budget_used": round(actions / budget, 4) if budget and actions else None,
        "actions": actions, "interactions": spec.get("interactions"),
        "tool_calls": spec.get("tool_calls"), "call_cap": spec.get("call_cap"),
        "call_capped": call_capped, "truncated": truncated,
        "timed_out": bool(spec.get("timed_out")), "device_actions": device_actions,
        "device_serial": spec.get("device_serial"), "off_app": bool(spec.get("off_app")),
        "infra_failure": device_actions == 0 and not evidence,
        "env_failure": (bool(spec.get("staging_failed"))
                        or (bool(spec.get("exit_code")) and said is None
                            and not truncated and not call_capped)),
        "staging_failed": spec.get("staging_failed") or "",
        **contamination.as_metrics(),
        **pricing.usage_metrics(model, parser.token_usage()),
    }
    ok = answer["verdict"] == PASSED
    return VerifierResult(passed=ok, score=1.0 if ok else 0.0, weighted_score=1.0 if ok else 0.0,
                          criteria={"passed": ok}, failure_reason=None if ok else answer["reason"],
                          metrics=metrics)


def build_task(unit: TestUnit, suite_doc: dict[str, Any], config: qr.ReplayConfig) -> BenchmarkTask:
    """The replay episode for `unit`: the app's journey build staged as `stage --config`
    stages it (data cleared, `device_setup:`, shared storage, the flags file for the
    configuration's defects; no journey case, so no case precondition), with the
    replay brief, the G4 action budget and an opaque task id."""
    app = suite_doc.get("app") or {}
    budget = qr.step_budget(budget_steps(unit.test), None, config)
    spec = {"app_id": unit.app_id, "active_bugs": list(unit.active),
            "device_setup": suite_doc.get("device_setup"),
            "shared_storage": suite_doc.get("shared_storage"),
            "step_budget": budget, "budget_unit": "actions",
            "call_cap": qr.call_cap(budget, config),
            KEY: {"unit": unit.identity(), "test": dict(unit.test),
                  "replayer": fingerprint(config)}}
    return BenchmarkTask(id=unit.task_id, name="test replay", instruction="", app_file_id="",
                         app_name=str(app.get("name") or unit.app_id),
                         platform=str(app.get("platform") or "android"),
                         bundle_id=str(app.get("package") or ""), bug_spec=spec)


# ── saved episodes ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class TestAttempt:
    """One saved test-replay episode, as the scorer reads it."""
    unit: dict[str, Any]
    replayer: dict[str, Any]
    episode: str                      # relative to the replay directory
    verdict: str | None
    step: int | None
    reason: str
    invalid: str                      # why it is not a measurement, or ""
    fired: tuple[str, ...] | None = None
    app_crashes: int = 0
    cost_usd: float | None = None
    wall_time_sec: float | None = None
    ended_at: str = ""
    truncated: bool = False
    call_capped: bool = False
    #: Version 3: a pass whose check is worded differently on the screen (still PASSED).
    wording_differs: bool = False
    wording: tuple[dict[str, str], ...] = ()

    @property
    def exact_pass(self) -> bool:
        """A pass with no wording difference (the strict rate's pass)."""
        return self.verdict == PASSED and not self.wording_differs

    @property
    def valid(self) -> bool:
        return not self.invalid and self.verdict is not None

    @property
    def target(self) -> str:
        return str(self.unit.get("target") or "")

    def as_dict(self) -> dict[str, Any]:
        return {"episode": self.episode, "verdict": self.verdict, "step": self.step,
                "reason": self.invalid or self.reason, "valid": self.valid,
                "fired": list(self.fired) if self.fired is not None else None,
                "app_crashes": self.app_crashes, "cost_usd": self.cost_usd,
                "wall_time_sec": self.wall_time_sec, "truncated": self.truncated,
                "call_capped": self.call_capped, WORDING_DIFFERS: self.wording_differs,
                "wording": list(self.wording)}


def attempt_from_result(result: dict[str, Any], episode: str) -> TestAttempt | None:
    metrics = result.get("metrics") if isinstance(result, dict) else None
    if result.get("task_type") != TASK_TYPE or not isinstance(metrics, dict):
        return None
    block = metrics.get(KEY)
    if not isinstance(block, dict) or not isinstance(block.get("unit"), dict):
        return None
    fired = metrics.get("fault_fired")
    cost, wall = metrics.get("cost_usd"), result.get("wall_time_sec")
    return TestAttempt(
        unit=block["unit"], replayer=block.get("replayer") or {}, episode=episode,
        verdict=block.get("verdict"), step=block.get("step"),
        reason=str(block.get("reason") or ""), invalid=failures.exclusion_reason(metrics),
        fired=tuple(fired) if isinstance(fired, list) else None,
        app_crashes=int(metrics.get("app_crashes") or 0),
        cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
        wall_time_sec=float(wall) if isinstance(wall, (int, float)) else None,
        ended_at=str(result.get("ended_at") or ""),
        truncated=bool(metrics.get("truncated")), call_capped=bool(metrics.get("call_capped")),
        wording_differs=bool(block.get(WORDING_DIFFERS)) and block.get("verdict") == PASSED,
        wording=tuple(w for w in block.get("wording") or [] if isinstance(w, dict)))


def collect(replay_dir: str | Path) -> list[TestAttempt]:
    """Every test-replay episode saved under `replay_dir`, oldest first."""
    replay_dir = Path(replay_dir)
    out: list[TestAttempt] = []
    if not replay_dir.is_dir():
        return out
    for path in sorted(replay_dir.glob(f"*/*/{RESULT_FILE}")):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        a = attempt_from_result(result, str(path.parent.relative_to(replay_dir)))
        if a is not None:
            out.append(a)
    return sorted(out, key=lambda a: (a.ended_at, a.episode))


def slots(attempts: list[TestAttempt], n: int) -> list[TestAttempt]:
    """The `n` replays a target counts, from its valid episodes in order. A
    `no_verdict` replay is retried once: the retry fills the slot, whatever it says.
    A slot filled by a second `no_verdict` counts as not passed."""
    out: list[TestAttempt] = []
    retrying = False
    for a in attempts:
        if len(out) >= n:
            break
        if not a.valid:
            continue
        if a.verdict == NO_VERDICT and not retrying:
            retrying = True
            continue
        out.append(a)
        retrying = False
    return out


def attribute(attempt: TestAttempt, active: Iterable[str], death: str | None) -> str | None:
    """The defect a seeded kill is attributed to, or None (section 4.3): d is the only
    active defect that fired in that replay, or d is the configuration's death defect,
    it fired, and the app crashed or hung in that replay (`app_crashes` counts both).
    A replay whose canary could not be read attributes nothing."""
    if attempt.fired is None:
        return None
    fired = [d for d in active if d in attempt.fired]
    if len(fired) == 1:
        return fired[0]
    if death and death in fired and attempt.app_crashes > 0:
        return death
    return None


# ── the state: what is known, what is next ─────────────────────────────────────

class TestQualityState:
    """The suites to score and the replay episodes saved so far. Pure bookkeeping."""

    def __init__(self, config: qr.ReplayConfig, suites: list[Suite],
                 attempts: list[TestAttempt], *,
                 configurations: dict[str, dict[str, dict[str, Any]]] | None = None,
                 max_tests: int | None = None) -> None:
        self.config = config
        self.suites = list(suites)
        self.max_tests = max_tests
        self.configurations = configurations if configurations is not None else {
            a: exploration_configs.named(a) for a in {s.app_id for s in self.suites}}
        self.triage = {s.key: triage(s.tests) for s in self.suites}
        self.attempts: list[TestAttempt] = []
        self.other_replayer = 0
        for a in attempts:
            self.add(a)

    def add(self, attempt: TestAttempt) -> None:
        if attempt.replayer != fingerprint(self.config):
            self.other_replayer += 1
            return
        self.attempts.append(attempt)

    @property
    def clean_suites(self) -> list[Suite]:
        return [s for s in self.suites if s.build == CLEAN and s.status == "scored"]

    @property
    def seeded_suites(self) -> list[Suite]:
        return [s for s in self.suites if s.build != CLEAN and s.status == "scored"]

    @property
    def dropped_suites(self) -> list[Suite]:
        """Excluded or void records (`bug_quality.load_episode`): never replayed."""
        return [s for s in self.suites if s.status != "scored"]

    def _of(self, target: str) -> list[TestAttempt]:
        return [a for a in self.attempts if a.target == target]

    def _gave_up(self, target: str) -> bool:
        return sum(1 for a in self._of(target) if a.invalid) > self.config.max_retries

    def _replayed(self, suite: Suite) -> list[Triage]:
        """The tests of `suite` that are replayed, `max_tests` honoured (a smaller check
        replays the first N; the rest stay pending)."""
        return [t for t in self.triage[suite.key] if t.bucket == REPLAY]

    def _limited(self, suite: Suite, test_id: str) -> bool:
        if self.max_tests is None:
            return False
        ids = [t.test_id for t in self._replayed(suite)]
        return test_id in ids[self.max_tests:]

    def _target(self, suite: Suite, test_id: str, configuration: str) -> str:
        return f"{suite.key}#{test_id}@{configuration}"

    def clean_result(self, suite: Suite, tri: Triage) -> dict[str, Any]:
        """One test's clean outcome: status, passes, the counted replays."""
        if tri.bucket != REPLAY:
            return {"status": tri.bucket, "passes": None, "exact_passes": None, "replays": []}
        target = self._target(suite, tri.test_id, CLEAN)
        counted = slots(self._of(target), REPEATS)
        # A pass with a wording difference is a pass (owner decision 2026-12-11, QUA-3889);
        # `exact_passes` is the strict count beside it.
        passes = sum(1 for a in counted if a.verdict == PASSED)
        exact = sum(1 for a in counted if a.exact_pass)
        # A replay whose setup could not be established is a replay that did not pass:
        # the owner's rule (2026-12-11) is that such a test does not work as written.
        if len(counted) < REPEATS:
            status = UNAVAILABLE if self._gave_up(target) else PENDING
        else:
            status = USABLE if passes == REPEATS else DOES_NOT_WORK if passes == 0 else NEEDS_REPAIR
        return {"status": status, "passes": passes, "exact_passes": exact, "replays": counted}

    def seeded_result(self, suite: Suite, test_id: str, name: str) -> dict[str, Any]:
        """One usable test on one seeded configuration: pending, unavailable, passed or
        killed (with the defect it is attributed to, or None)."""
        conf = self.configurations.get(suite.app_id, {}).get(name) or {}
        target = self._target(suite, test_id, name)
        counted = slots(self._of(target), 1)
        if not counted:
            return {"status": UNAVAILABLE if self._gave_up(target) else PENDING}
        a = counted[0]
        if a.verdict == PASSED:
            return {"status": "passed", "episode": a.episode,
                    WORDING_DIFFERS: a.wording_differs}
        if a.verdict == SETUP_FAILED:
            # Only the action steps are scored: a setup that could not be established
            # on this build is not a kill (and not a pass).
            return {"status": SEEDED_SETUP_FAILED, "episode": a.episode}
        return {"status": "killed", "episode": a.episode, "verdict": a.verdict,
                "attributed": attribute(a, conf.get("defects") or [], conf.get("death"))}

    def _test_doc(self, suite: Suite, test_id: str) -> dict[str, Any]:
        return next(t for t in suite.tests if str(t.get("id")) == test_id)

    def next_units(self, *, seeded: bool = True) -> list[TestUnit]:
        """The replays that can be run now: every clean replay a test still needs, then
        (with `seeded`) one replay per seeded configuration of each usable test."""
        out: list[TestUnit] = []
        for suite in self.clean_suites:
            for tri in self._replayed(suite):
                if self._limited(suite, tri.test_id):
                    continue
                test = written_test(self._test_doc(suite, tri.test_id))
                res = self.clean_result(suite, tri)
                if res["status"] == PENDING:
                    target = self._target(suite, tri.test_id, CLEAN)
                    out.append(TestUnit(suite.key, suite.row, suite.app_id, tri.test_id,
                                        CLEAN, (), len(self._of(target)) + 1, test))
                elif res["status"] == USABLE and seeded:
                    for name, conf in self.configurations.get(suite.app_id, {}).items():
                        if self.seeded_result(suite, tri.test_id, name)["status"] == PENDING:
                            target = self._target(suite, tri.test_id, name)
                            out.append(TestUnit(
                                suite.key, suite.row, suite.app_id, tri.test_id, name,
                                tuple(conf.get("defects") or []),
                                len(self._of(target)) + 1, test))
        return out

    def worst_case(self, *, seeded: bool = True) -> dict[str, int]:
        """The most replay episodes still to run with no retry: every pending clean
        replay, and (with `seeded`) one per configuration for every test that is or may
        still become usable."""
        clean = seed = 0
        for suite in self.clean_suites:
            n_conf = len(self.configurations.get(suite.app_id, {}))
            for tri in self._replayed(suite):
                if self._limited(suite, tri.test_id):
                    continue
                res = self.clean_result(suite, tri)
                if res["status"] == PENDING:
                    clean += REPEATS - len(res["replays"])
                    if seeded and res["passes"] == len(res["replays"]):
                        seed += n_conf
                elif res["status"] == USABLE and seeded:
                    seed += sum(1 for n in self.configurations.get(suite.app_id, {})
                                if self.seeded_result(suite, tri.test_id, n)["status"] == PENDING)
        return {"clean": clean, "seeded": seed, "total": clean + seed}


# ── scoring (section 4.3) ──────────────────────────────────────────────────────

def _rate(k: int, n: int) -> dict[str, Any] | None:
    r = rates.rate(k, n)
    if r is None:
        return None
    return {"k": r.k, "n": r.n, "rate": round(r.p, 4), "ci": [round(r.lo, 4), round(r.hi, 4)]}


def suite_entry(state: TestQualityState, suite: Suite) -> dict[str, Any]:
    """Every test of one clean suite, and the suite's regression value."""
    tests = []
    kills: list[dict[str, Any]] = []
    attributed: set[str] = set()
    configs = state.configurations.get(suite.app_id, {})
    killed_configs: set[str] = set()
    seeded_pending = seeded_setup_failed = seeded_wording_differs = 0
    for tri in state.triage[suite.key]:
        res = state.clean_result(suite, tri)
        status = res["status"]
        entry: dict[str, Any] = {
            "test_id": tri.test_id, "bucket": tri.bucket, "status": status,
            "acting_steps": tri.acting_steps, "needs_setup": tri.needs_setup,
            "clean_passes": res["passes"],
            "clean_exact_passes": res["exact_passes"],
            "clean_wording_differs": sum(1 for a in res["replays"] if a.wording_differs),
            "clean_setup_failed": sum(1 for a in res["replays"] if a.verdict == SETUP_FAILED),
            "clean_replays": [a.as_dict() for a in res["replays"]]}
        if tri.duplicate_of:
            entry["duplicate_of"] = tri.duplicate_of
        if status == USABLE:
            seeded = {}
            for name in configs:
                s = state.seeded_result(suite, tri.test_id, name)
                seeded[name] = s
                if s["status"] in (PENDING, UNAVAILABLE):
                    seeded_pending += 1
                elif s["status"] == SEEDED_SETUP_FAILED:
                    seeded_setup_failed += 1
                elif s["status"] == "passed" and s.get(WORDING_DIFFERS):
                    seeded_wording_differs += 1
                elif s["status"] == "killed":
                    killed_configs.add(name)
                    kills.append({"test_id": tri.test_id, "configuration": name,
                                  "attributed": s["attributed"]})
                    if s["attributed"]:
                        attributed.add(s["attributed"])
            entry["seeded"] = seeded
        tests.append(entry)
    active = sorted({d for c in configs.values() for d in c.get("defects") or []})
    return {"suite": suite.key, "row": suite.row, "app_id": suite.app_id,
            "record": suite.record, "notes": list(suite.notes), "tests": tests,
            "regression": {"active_defects": len(active), "attributed": sorted(attributed),
                           "configurations": len(configs),
                           "configurations_killed": sorted(killed_configs),
                           "kills": kills,
                           "unattributed_kills": sum(1 for k in kills if not k["attributed"]),
                           "seeded_pending": seeded_pending,
                           "seeded_setup_failed": seeded_setup_failed,
                           # Seeded passes with a wording difference: passes, not kills.
                           "seeded_wording_differs": seeded_wording_differs}}


def row_metrics(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """The metrics of one row (one harness at its pin), over its clean suites."""
    counts = dict.fromkeys(STATUSES, 0)
    ff_k = ff_n = 0
    reg_k = reg_n = conf_k = conf_n = unattributed = seeded_pending = 0
    setup_k = setup_failed_tests = seeded_setup_failed = 0
    wording_tests = seeded_wording = pass_k = exact_k = pass_n = usable_strict = 0
    for e in entries:
        for t in e["tests"]:
            counts[t["status"]] += 1
            setup_k += bool(t.get("needs_setup"))
            setup_failed_tests += bool(t.get("clean_setup_failed"))
            wording_tests += bool(t.get("clean_wording_differs"))
            replays = t["clean_replays"]
            if t["status"] in (USABLE, NEEDS_REPAIR, DOES_NOT_WORK):
                pass_n += len(replays)
                pass_k += t["clean_passes"] or 0
                exact_k += t.get("clean_exact_passes") or 0
                usable_strict += t.get("clean_exact_passes") == REPEATS
            if t["status"] in (USABLE, NEEDS_REPAIR, DOES_NOT_WORK) and t["clean_passes"]:
                ff_n += len(replays)
                ff_k += sum(1 for r in replays if r["verdict"] != PASSED)
        reg = e["regression"]
        reg_k += len(reg["attributed"])
        reg_n += reg["active_defects"]
        conf_k += len(reg["configurations_killed"])
        conf_n += reg["configurations"]
        unattributed += reg["unattributed_kills"]
        seeded_pending += reg["seeded_pending"]
        seeded_setup_failed += reg.get("seeded_setup_failed", 0)
        seeded_wording += reg.get("seeded_wording_differs", 0)
    written = sum(counts.values())
    clean_pending = counts[PENDING] + counts[UNAVAILABLE]
    return {
        "suites": len(entries), "tests_written": written, "counts": counts,
        # Headline: approval rate. Over ALL tests written.
        "usable_as_written": _rate(counts[USABLE], written),
        "needs_repair": _rate(counts[NEEDS_REPAIR], written),
        # Rejection rate: 0 of 3, or no check at all.
        "does_not_work": _rate(counts[DOES_NOT_WORK] + counts[NO_CHECK], written),
        # Flakiness: among tests with >= 1 clean pass, their clean replays that did not pass.
        "false_failures": _rate(ff_k, ff_n),
        # Headline: distinct attributed defects / active defects over the app's seeded
        # configurations, summed over the row's clean suites.
        "regression_value": _rate(reg_k, reg_n),
        "configurations_killed": _rate(conf_k, conf_n),
        "unattributed_kills": unattributed,
        # Side number (QUA-3881): tests with at least one setup line, over all written.
        "needs_setup": _rate(setup_k, written),
        # Tests with at least one counted clean replay that ended setup_failed, and
        # seeded replays that ended so (neither a pass nor a kill).
        "setup_failed_tests": setup_failed_tests,
        "seeded_setup_failed": seeded_setup_failed,
        # Version 3 (QUA-3889): passes whose check the screen words differently count as
        # passes above. Beside them: tests with >= 1 such counted clean pass, seeded
        # passes of that kind, and the rates with and without them. The pass rates are
        # over the counted clean replays of tests with all 3 measured; "strict" counts
        # only exact passes, and usable_as_written_strict is 3 of 3 exact over all written.
        "wording_differs_tests": wording_tests,
        "seeded_wording_differs": seeded_wording,
        "clean_pass_rate": _rate(pass_k, pass_n),
        "strict_clean_pass_rate": _rate(exact_k, pass_n),
        "usable_as_written_strict": _rate(usable_strict, written),
        "complete": clean_pending == 0 and seeded_pending == 0,
        "clean_not_measured": clean_pending, "seeded_not_measured": seeded_pending,
    }


def score(state: TestQualityState) -> dict[str, Any]:
    """The `testcase_quality.json` document: per row, per suite, per test."""
    entries = [suite_entry(state, s) for s in state.clean_suites]
    rows: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        rows.setdefault(e["row"], []).append(e)
    dropped: dict[str, dict[str, int]] = {}
    for s in state.dropped_suites:
        rows.setdefault(s.row, [])
        reason = s.reason if s.status == "void" else s.status
        per = dropped.setdefault(s.row, {})
        per[reason] = per.get(reason, 0) + 1
    costs = [a.cost_usd for a in state.attempts if a.cost_usd is not None]
    return {"test_replay_version": TEST_REPLAY_VERSION, "replayer": fingerprint(state.config),
            "rows": {r: {**row_metrics(es), "dropped_episodes": dropped.get(r, {})}
                     for r, es in sorted(rows.items())},
            "suites": entries,
            # Suites written on seeded builds are kept and not scored in the freeze.
            "seeded_suites_not_scored": [s.key for s in state.seeded_suites],
            "replays": {"episodes": len(state.attempts),
                        "not_run": sum(1 for a in state.attempts if a.invalid),
                        "cost_usd": round(sum(costs), 4) if costs else None,
                        "cost_unknown": len(state.attempts) - len(costs),
                        "other_replayer": state.other_replayer}}


def _fmt(r: dict[str, Any] | None) -> str:
    if r is None:
        return "—"
    return f"{r['k']}/{r['n']} {r['rate'] * 100:.0f}% [{r['ci'][0] * 100:.0f}–{r['ci'][1] * 100:.0f}]"


def score_text(doc: dict[str, Any]) -> str:
    who = doc["replayer"]
    lines = [(f"test replay v{doc['test_replay_version']} · replayer "
              f"{who.get('agent') or '(unset)'} / {who.get('model') or '(unset)'}")]
    for row, m in doc["rows"].items():
        c = m["counts"]
        lines += [
            f"{row}: {m['tests_written']} tests in {m['suites']} clean suite(s)"
            + ("" if m["complete"] else
               f" — NOT COMPLETE ({m['clean_not_measured']} tests, "
               f"{m['seeded_not_measured']} seeded replays not measured)"),
            f"  usable as written  {_fmt(m['usable_as_written'])}",
            f"  needs repair       {_fmt(m['needs_repair'])}",
            f"  does not work      {_fmt(m['does_not_work'])}",
            (f"  trivial {c[TRIVIAL]} · duplicate {c[DUPLICATE]} · not replayed (cap) "
             f"{c[OVER_CAP]} · no check {c[NO_CHECK]}"),
            f"  false failures     {_fmt(m['false_failures'])}",
            (f"  wording differs    {m['wording_differs_tests']} test(s)"
             f", {m['seeded_wording_differs']} seeded pass(es)"
             f" · clean pass rate {_fmt(m['clean_pass_rate'])}"
             f" · strict {_fmt(m['strict_clean_pass_rate'])}"
             f" · usable as written, strict {_fmt(m['usable_as_written_strict'])}"),
            (f"  needs setup        {_fmt(m['needs_setup'])}"
             f" · setup not established: {m['setup_failed_tests']} test(s)"
             f", {m['seeded_setup_failed']} seeded replay(s)"),
            (f"  regression value   {_fmt(m['regression_value'])}"
             f" · configurations killed {_fmt(m['configurations_killed'])}"
             f" · unattributed kills {m['unattributed_kills']}")]
        if m.get("dropped_episodes"):
            lines.append("  episodes not scored: " + ", ".join(
                f"{k} {v}" for k, v in sorted(m["dropped_episodes"].items())))
    if doc["seeded_suites_not_scored"]:
        lines.append(f"suites written on seeded builds (kept, not scored): "
                     f"{len(doc['seeded_suites_not_scored'])}")
    rp = doc["replays"]
    cost = "unknown" if rp["cost_usd"] is None else f"${rp['cost_usd']:.2f}"
    lines.append(f"replay episodes: {rp['episodes']} ({rp['not_run']} did not run) · cost {cost}")
    return "\n".join(lines)


def write_score(state: TestQualityState, replay_dir: str | Path) -> dict[str, Any]:
    doc = score(state)
    replay_dir = Path(replay_dir)
    replay_dir.mkdir(parents=True, exist_ok=True)
    path = replay_dir / SCORE_FILE
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    return doc


# ── planning ───────────────────────────────────────────────────────────────────

#: Design assumption (docs/exploration-track.md 2.4), NOT measured: about $0.40 and
#: 2 to 3 minutes per replay. Used only to print an estimate.
ASSUMED_USD_PER_REPLAY = 0.40
ASSUMED_MIN_PER_REPLAY = 2.5


def plan_document(state: TestQualityState, *, seeded: bool = True) -> dict[str, Any]:
    units = state.next_units(seeded=seeded)
    worst = state.worst_case(seeded=seeded)
    buckets: dict[str, int] = {}
    for suite in state.clean_suites:
        for t in state.triage[suite.key]:
            buckets[t.bucket] = buckets.get(t.bucket, 0) + 1
    return {"test_replay_version": TEST_REPLAY_VERSION, "replayer": fingerprint(state.config),
            "clean_suites": [s.key for s in state.clean_suites],
            "seeded_suites_not_scored": [s.key for s in state.seeded_suites],
            "buckets": buckets, "runnable_now": [u.identity() for u in units],
            "worst_case_episodes": worst,
            "estimate": {"usd": round(worst["total"] * ASSUMED_USD_PER_REPLAY, 2),
                         "device_hours": round(worst["total"] * ASSUMED_MIN_PER_REPLAY / 60, 1),
                         "basis": (f"${ASSUMED_USD_PER_REPLAY:.2f} and "
                                   f"{ASSUMED_MIN_PER_REPLAY} min per replay, the design's "
                                   "assumption (not measured); no-verdict retries add more")},
            "other_replayer": state.other_replayer}


def plan_text(doc: dict[str, Any]) -> str:
    w, est, who = doc["worst_case_episodes"], doc["estimate"], doc["replayer"]
    return "\n".join([
        (f"test replay v{doc['test_replay_version']} · replayer "
         f"{who.get('agent') or '(unset)'} / {who.get('model') or '(unset)'} · {who.get('tooling')}"),
        (f"clean suites: {len(doc['clean_suites'])} · seeded suites kept, not scored: "
         f"{len(doc['seeded_suites_not_scored'])}"),
        "tests by bucket: " + (", ".join(f"{k} {v}" for k, v in sorted(doc["buckets"].items()))
                               or "none"),
        f"episodes still to run, at most: {w['total']} (clean {w['clean']}, seeded {w['seeded']})",
        f"estimate: ${est['usd']:.2f}, {est['device_hours']} device-hours ({est['basis']})",
        f"runnable now: {len(doc['runnable_now'])}"])


# ── running ────────────────────────────────────────────────────────────────────

Executor = Callable[[TestUnit], Awaitable[TestAttempt | None]]


async def run(state: TestQualityState, execute: Executor, *, seeded: bool = True,
              max_episodes: int | None = None,
              on_attempt: Callable[[TestUnit, TestAttempt | None], None] | None = None) -> int:
    """Run replays until nothing is left that can be run: clean replays first; a test's
    seeded replays become runnable once its third clean pass is in. Returns how many
    episodes were started."""
    started = 0
    refused: set[str] = set()
    while max_episodes is None or started < max_episodes:
        unit = next((u for u in state.next_units(seeded=seeded) if u.key not in refused), None)
        if unit is None:
            break
        attempt = await execute(unit)
        started += 1
        if attempt is None:
            refused.add(unit.key)        # nothing was saved: never loop on it
        else:
            state.add(attempt)
        if on_attempt is not None:
            on_attempt(unit, attempt)
    return started


class DeviceTestExecutor:
    """The real executor: one device, the app's journey build installed once, one
    replay episode per call through `episode_runner.run_episode`. Mirrors
    `quality_replay.DeviceExecutor`."""

    def __init__(self, config: qr.ReplayConfig, replay_dir: Path, *, mcp_server: str | None,
                 device: str, run_id: str = "", mcp_identity: dict | None = None) -> None:
        if not config.pinned:
            raise TestQualityError("no replayer: the replay config names no agent and model")
        self.config, self.replay_dir = config, Path(replay_dir)
        self.mcp_server, self.device = mcp_server or "", device
        self.run_id, self.identity = run_id, mcp_identity
        self._prepared: dict[str, tuple[dict, Path, str]] = {}
        self._trial = 0

    async def _prepare(self, app_id: str) -> tuple[dict, Path, str]:
        if app_id not in self._prepared:
            from .. import bugs
            from ..cli import _resolve_app_apk
            from ..episode_runner import prepare_app
            from ..session import DeviceSession
            suite = next((s for s in bugs.load_apps() if s["app"]["id"] == app_id), None)
            if suite is None:
                raise TestQualityError(f"unknown app {app_id!r}")
            apk = _resolve_app_apk(suite["app"], suite, mode="journey")
            session = DeviceSession(self.mcp_server)
            await session.force_release(self.device)
            bundle_id = await prepare_app(session, self.device, apk, bugs.exploration_task(suite))
            self._prepared = {app_id: (suite, apk, bundle_id)}
        return self._prepared[app_id]

    async def __call__(self, unit: TestUnit) -> TestAttempt | None:
        from ..episode_runner import EpisodeOptions, run_episode
        from ..result import resolve_artifact_dir
        from ..schemas import Condition
        suite, apk, bundle_id = await self._prepare(unit.app_id)
        task = build_task(unit, suite, self.config)
        task.bundle_id = bundle_id
        self._trial += 1
        cfg = self.config
        opts = EpisodeOptions(
            agent=str(cfg.agent), model=str(cfg.model), condition=Condition.no_routines,
            trial=self._trial, mcp_server=self.mcp_server, runs_dir=self.replay_dir,
            verdict_fn=test_replay_verdict, task_type=TASK_TYPE, device_serial=self.device,
            tooling=cfg.tooling, apk_path=apk, force_model=str(cfg.model),
            provider=cfg.provider, run_id=self.run_id, app_id=unit.app_id,
            mcp_server_identity=self.identity)
        try:
            result = await run_episode(task, opts)
        except RuntimeError as exc:
            print(f"test replay {unit.key}: not run: {exc}", file=sys.stderr)
            return None
        ep = resolve_artifact_dir(self.replay_dir, result)
        if ep is None:
            return None
        return attempt_from_result(json.loads(result.model_dump_json()),
                                   str(Path(ep).resolve().relative_to(self.replay_dir.resolve())))


# ── command line ───────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m qualgentbench.exploration.testcase_quality",
        description="Test-case quality by neutral replay (docs/exploration-track.md "
                    "section 4). `plan` and `score` touch no device and start no agent; "
                    "`run` starts paid replay episodes.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, text in (("plan", "print the free triage and what a replay would run"),
                       ("score", f"score the saved replays; writes <replay dir>/{SCORE_FILE}"),
                       ("run", "run the replays (PAID): clean x3, then seeded for usable tests")):
        p = sub.add_parser(name, help=text)
        p.add_argument("records", nargs="+", type=Path,
                       help="exploration record folders, or directories to search for them")
        p.add_argument("--replay-dir", type=Path, required=True,
                       help="where replay episodes are saved (outside this repository)")
        p.add_argument("--app", default=None, help="only this app (required for a record "
                                                   "folder with no episode.json)")
        p.add_argument("--harness", default=None, help="only this harness (capabilities.json name)")
        p.add_argument("--config", type=Path, default=None,
                       help="replay config JSON (default: the packaged G4 pin)")
        p.add_argument("--clean-only", action="store_true",
                       help="clean replays only; no seeded replay is planned or run")
        p.add_argument("--max-tests", type=int, default=None,
                       help="replay only the first N replayable tests of each suite")
        p.add_argument("--json", action="store_true")
        if name == "run":
            p.add_argument("--device", required=True, help="adb serial")
            p.add_argument("--mcp-server", default=None,
                           help="MCP server URL (the pin's tooling is mcp)")
            p.add_argument("--max-episodes", type=int, default=None,
                           help="hard cap on the replay episodes started")
            p.add_argument("--yes", action="store_true", help="start without asking")
            p.add_argument("--allow-runs-in-repo", action="store_true")
    args = ap.parse_args(argv)
    try:
        config = qr.load_config(args.config)
        suites = find_suites(args.records, app_id=args.app, harness=args.harness,
                             skip=[args.replay_dir])
        if not suites:
            raise TestQualityError("no exploration record found under "
                                   + ", ".join(map(str, args.records)))
        state = TestQualityState(config, suites, collect(args.replay_dir),
                                 max_tests=args.max_tests)
    except (TestQualityError, qr.ReplayError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    seeded = not args.clean_only
    if args.cmd == "plan":
        doc = plan_document(state, seeded=seeded)
        print(json.dumps(doc, indent=2, sort_keys=True) if args.json else plan_text(doc))
        return 0
    if args.cmd == "score":
        doc = write_score(state, args.replay_dir)
        print(json.dumps(doc, indent=2, sort_keys=True) if args.json else score_text(doc))
        return 0
    return _run_cmd(args, config, state, seeded)


def _run_cmd(args: argparse.Namespace, config: qr.ReplayConfig, state: TestQualityState,
             seeded: bool) -> int:
    """The paid path. The same gates as `run --quality-replay`: runs dir, provider,
    agent auth, clock, device class, a confirmed start, the MCP preflight."""
    import click

    from .. import cli
    from .. import providers as _providers
    from ..dotenv import load_dotenv
    # This entry point is not the `qualgent-bench` click group, which is what loads
    # `.env` for every other run: without this the replayer's key in `.env` is unseen.
    load_dotenv()
    print(plan_text(plan_document(state, seeded=seeded)))
    if config.tooling == "mcp" and not args.mcp_server:
        print("error: the replayer's tooling is mcp: pass --mcp-server", file=sys.stderr)
        return 2
    try:
        cli._gate_runs_dir(args.replay_dir, args.allow_runs_in_repo)
        route = _providers.normalize(cli._apply_provider(config.provider))
        # A missing provider credential (the pin's Bedrock key and region) is refused
        # here, before a device is needed; `_preflight` would only say so after it.
        if missing := _providers.problems(str(config.agent), route, config.model):
            raise click.ClickException("; ".join(missing))
        cli._gate_agent_auth(str(config.agent), False, config.model)
        cli._gate_clock_tolerance()
        cli._gate_device_class()
        cli._confirm_start(args.yes)
    except (click.ClickException, click.Abort) as exc:
        print(f"not started: {exc}", file=sys.stderr)
        return 1

    async def _go() -> int:
        from ..scheduler import new_run_id
        from ..session import DeviceSession
        session = DeviceSession(args.mcp_server or "")
        identity = await cli._preflight(session, args.mcp_server or "", str(config.agent),
                                        args.device, [str(config.model)])
        args.replay_dir.mkdir(parents=True, exist_ok=True)
        execute = DeviceTestExecutor(config, args.replay_dir, mcp_server=args.mcp_server,
                                     device=args.device, run_id=new_run_id(),
                                     mcp_identity=identity)

        def _line(unit: TestUnit, attempt: TestAttempt | None) -> None:
            said = "not saved" if attempt is None else (attempt.invalid or
                                                        f"{attempt.verdict} ({attempt.reason})")
            print(f"replay {unit.key}: {said}", flush=True)
            write_score(state, args.replay_dir)     # current after every episode

        return await run(state, execute, seeded=seeded, max_episodes=args.max_episodes,
                         on_attempt=_line)

    started = cli._run_async(_go())
    doc = write_score(state, args.replay_dir)
    print(f"Started {started} replay episode(s).")
    print(score_text(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
