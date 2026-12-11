#!/usr/bin/env python3
"""A stub outside harness for the generic external adapter's tests (QUA-3829).

It drives no device and calls no model. It reads the bench's environment, checks the
brief arrived, and writes a hand-made episode record (the harness half) into its working
folder: one launch, one screen read, one report quoting that read. STUB_HARNESS_MODE
selects a broken variant: `nothing` (leaves no file), `invalid` (an event with an unknown
type), `exit3` (writes the record, then exits 3).
"""

import json
import os
import sys
from pathlib import Path

mode = os.environ.get("STUB_HARNESS_MODE", "ok")
out = Path(os.environ["QGB_RECORD_DIR"])
brief = Path(os.environ["QGB_BRIEF_FILE"]).read_text()
stdin = sys.stdin.read()
# What the bench handed over, for the test to read back (not part of the record).
(out / "stub_env.json").write_text(json.dumps({
    "cwd": os.getcwd(), "brief_matches_stdin": brief == stdin and bool(brief),
    **{k: v for k, v in os.environ.items() if k.startswith("QGB_") or k in (
        "ANDROID_SERIAL", "ANDROID_ADB_SERVER_PORT")}}))
print("stub harness: started")
if mode == "nothing":
    sys.exit(0)

screen = "Weights\nAvg: 79 kg\nTotal: 4 items"
events = [
    {"id": "e0", "seq": 0, "t": 0.0, "type": "action", "kind": "launch", "status": "ok",
     "target": os.environ.get("QGB_APP_PACKAGE", "")},
    {"id": "e1", "seq": 1, "t": 1.0, "type": "observation", "source": "screen",
     "text": screen, "truncated": False},
    {"id": "e2", "seq": 2, "t": 1.5, "type": "note", "origin": "agent",
     "text": "The average looks wrong."},
]
if mode == "invalid":
    events.append({"id": "e3", "seq": 3, "type": "thought", "text": "?"})
(out / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
(out / "report.json").write_text(json.dumps({
    "contract_version": 1, "verdict": "pass", "source": "harness_output",
    "parse_errors": [],
    "bugs": [{"id": "B1", "step": 2, "screen": "Weights", "observed": "Avg: 79 kg",
              "expected": "Avg: 76 kg", "description": "the average weight is wrong",
              "evidence_refs": ["e1"]}]}))
(out / "usage.json").write_text(json.dumps({
    "contract_version": 1, "model": "claimed-by-harness", "input_tokens": 0,
    "output_tokens": 0, "cost_usd": 0, "cost_source": "model_free", "wall_time_s": 1.0,
    "steps": 2, "steps_source": "bench_meter"}))
# A capabilities file the bench must replace with the manifest's.
(out / "capabilities.json").write_text(json.dumps({"isolation": "enforced"}))
print("stub harness: record written")
sys.exit(3 if mode == "exit3" else 0)
