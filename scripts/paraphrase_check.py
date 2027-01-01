#!/usr/bin/env python3
"""Paraphrase check: does the journey matcher credit a correct report in any fair wording?

A reference report proves that ONE wording of a defect is credited. In the first paid run
of the long pilot cases a correct report ("the changes were not persisted ... shows the
old values") matched no symptom phrase of its defect and was scored as a miss (QUA-3954).
This gate holds each seeded defect of the covered cases to three correct reports in
different words, written by hand:

  value      quotes the wrong text that the screen shows
  behaviour  describes what the app does wrong
  terse      a few words

    uv run python scripts/paraphrase_check.py                 # the gate; exit 1 on a failure
    uv run python scripts/paraphrase_check.py --app catima    # one app (comma-separated)
    uv run python scripts/paraphrase_check.py --file F        # another file of paraphrases

Every report goes through the scorer's own code, with no device and no model:
`journey.parse_report` reads it as a `findings.yaml` entry, and `match_report_route`
decides on the case's seeded task spec, with all of the case's defects switched on. It
must be credited to its own defect, and not to another defect of the case. A report counts
as grounded when the seeded screens in the truth row show its `observed` text, which is
the rule `score_record` applies to the device's answers.

The gate file is `data/paraphrases/journey.yaml`:

    cases:
      <case id>:
        <defect id>:
          - {kind: value, step: 3, observed: "...", expected: "...", description: "..."}

It must hold all three kinds for every defect of every case that carries the hand tag
`unpointed` in `data/difficulty/journey.yaml`, so a new case of that design cannot join
the corpus without them. `expect_fail: "<reason>"` on a report marks a known gap of the
matcher: the gate prints it on every run and does not fail on it, and fails when the report
is credited after all, so the mark cannot outlive the gap. An `unpointed` case may carry
none. A failure means: add a symptom phrase that a tester would use to
the defect (never the brief's outcome negated), or give the case's `bugs:` entry a marker
that every wrong string carries. Do not reword the paraphrase to fit the list.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from qualgentbench import corpus, difficulty, journey
from qualgentbench.bugs import load_suite

DATA = Path(journey.__file__).parent / "data" / "paraphrases" / "journey.yaml"
KINDS = ("value", "behaviour", "terse")
TAG = "unpointed"
EXPECT_FAIL = "expect_fail"


def seeded_spec(app_id: str, case_id: str) -> dict:
    """The seeded version's `bug_spec`, as an episode of this case is scored with."""
    for task in journey.journey_tasks(load_suite(corpus.spec_path(app_id))):
        spec = task.bug_spec
        if spec["case_id"] == case_id and spec["version"] == "seeded":
            return spec
    raise KeyError(case_id)


def seeded_screen_text(row: dict | None) -> str:
    screens = ((row or {}).get("screens") or {}).get("seeded") or []
    return journey._norm(" \n ".join(str(t) for screen in screens for t in screen))


def credit(entry: dict, spec: dict, screen_text: str) -> tuple[str | None, str | None]:
    """(defect, route) the scorer gives one findings entry."""
    fields = {k: v for k, v in entry.items() if k not in ("kind", EXPECT_FAIL)}
    report = journey.parse_report(yaml.safe_dump({"verdict": "fail", "bugs": [fields]}))
    if report.errors or len(report.bugs) != 1:
        raise ValueError(f"not a valid findings entry: {report.errors}")
    bug = report.bugs[0]
    quote = journey._evidence(bug.observed)
    bug.grounded = bool(quote) and quote in screen_text
    return journey.match_report_route(bug, spec)


def check_case(case_id: str, given: dict[str, list[dict]], spec: dict,
               screen_text: str) -> tuple[int, list[str]]:
    """(reports checked, problems) for one case."""
    problems: list[str] = []
    checked = 0
    active = list(spec["active_bugs"])
    for extra in sorted(set(given) - set(active)):
        problems.append(f"{case_id}: {extra} is not a defect of this case")
    for defect in active:
        entries = given.get(defect) or []
        kinds = [e.get("kind") for e in entries]
        for kind in KINDS:
            if kind not in kinds:
                problems.append(f"{case_id}: {defect} has no `{kind}` report")
        for e in entries:
            checked += 1
            if e.get("kind") not in KINDS:
                problems.append(f"{case_id}: {defect}: kind {e.get('kind')!r} is not one of {KINDS}")
            try:
                got, route = credit(e, spec, screen_text)
            except ValueError as exc:
                problems.append(f"{case_id}: {defect} [{e.get('kind')}]: {exc}")
                continue
            if EXPECT_FAIL in e:
                if not str(e[EXPECT_FAIL] or "").strip():
                    problems.append(f"{case_id}: {defect} [{e.get('kind')}]: `{EXPECT_FAIL}` needs a reason")
                if got == defect:
                    problems.append(f"{case_id}: {defect} [{e.get('kind')}] is marked "
                                    f"`{EXPECT_FAIL}` and is credited; remove the mark")
            elif got != defect:
                problems.append(f"{case_id}: {defect} [{e.get('kind')}] is credited to "
                                f"{got or 'nothing'}{f' by {route}' if route else ''}: "
                                f"{e.get('description')!r} (observed {e.get('observed')!r})")
    return checked, problems


def known_gaps(given: dict[str, dict]) -> list[tuple[str, str]]:
    """(case id, line) for every report marked `expect_fail`."""
    return [(c, f"{c}: {d} [{e.get('kind')}]: {e[EXPECT_FAIL]}")
            for c, by_defect in given.items() for d, entries in (by_defect or {}).items()
            for e in entries if EXPECT_FAIL in e]


def required_cases(app_of: dict[str, str]) -> list[str]:
    doc = difficulty.load(corpus.PACKAGED) or {}
    return [c for c, e in (doc.get("cases") or {}).items()
            if TAG in (e.get("tags") or []) and c in app_of]


def run(given: dict[str, dict], app_of: dict[str, str],
        required: list[str] = ()) -> tuple[int, int, list[str]]:
    """(cases, reports, problems) over a paraphrase document's `cases:` block."""
    problems = [f"{c}: tagged `{TAG}`, and has no paraphrases" for c in required if c not in given]
    problems += [f"{line} (not allowed on a case tagged `{TAG}`)"
                 for c, line in known_gaps(given) if c in required]
    reports = 0
    for case_id, by_defect in given.items():
        if case_id not in app_of:
            problems.append(f"{case_id}: unknown case")
            continue
        app_id = app_of[case_id]
        row = journey.load_truth(app_id).get(case_id)
        if not row:
            problems.append(f"{case_id}: no truth row; derive the case first")
            continue
        n, found = check_case(case_id, by_defect or {}, seeded_spec(app_id, case_id),
                              seeded_screen_text(row))
        reports += n
        problems += found
    return len(given), reports, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--app", help="comma-separated app ids (default: every public app)")
    ap.add_argument("--file", type=Path, default=DATA,
                    help="the paraphrase file (default: the gate's own)")
    args = ap.parse_args(argv)
    apps = [a.strip() for a in args.app.split(",")] if args.app else sorted(corpus.public_apps())
    app_of = {c: a for a in apps for c in journey.case_ids(a)}
    given = (yaml.safe_load(args.file.read_text()) or {}).get("cases") or {}
    if args.app:
        given = {c: v for c, v in given.items() if c in app_of}
    is_gate = args.file.resolve() == DATA.resolve()
    cases, reports, problems = run(given, app_of, required_cases(app_of) if is_gate else [])
    gaps = known_gaps(given)
    if gaps:
        print(f"known gaps, {len(gaps)} correct report(s) the matcher misses:")
        for _, line in gaps:
            print(f"  {line}")
    for p in problems:
        print(f"  {p}")
    print(f"{cases} case(s), {reports} report(s): {len(problems)} problem(s)")
    print("FAIL: a correct report is not credited to its defect, or is missing" if problems
          else f"PASS: every correct report is credited to its own defect, but for {len(gaps)} known gap(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
