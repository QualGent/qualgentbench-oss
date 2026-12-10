"""The Crawler's launcher and translator (QUA-3849).

The fixtures in tests/fixtures/crawler_run/ were written by Qualock's own writers
(`make_fixture.py`: Graph.save, RunFolderFiling.case, hunt Finding), one clean and one
seeded run of fossify-contacts. Every record the translator writes must validate."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from qualgentbench.adapters import crawler
from qualgentbench.episode_record import row_identity, validate_record

FIX = Path(__file__).parent / "fixtures" / "crawler_run"
PKG = "org.fossify.contacts.debug"


def _record(tmp_path: Path, which: str, defects: list[str]) -> tuple[Path, crawler.Translation]:
    rec = tmp_path / which / "record"
    tr = crawler.translate(FIX / which, rec, wall_time_s=1712.4)
    crawler.write_bench_files(
        rec,
        crawler.episode_doc(episode_id="ep-0123456789ab", app_id="fossify-contacts",
                            package=PKG, active_defects=defects,
                            configuration="groups" if defects else None,
                            corpus_version="0123456789ab", brief_version=4,
                            time_limit_s=1800, exit_code=0, timed_out=False),
        crawler.device_facts_doc(launched=True, fired=list(defects), app_crash_count=len(defects),
                                 app_crashes=None, ended_in_package=PKG, package=PKG),
        flags_check={"ok": True, "problems": [], "notes": []},
    )
    return rec, tr


def _events(rec: Path) -> list[dict]:
    return [json.loads(x) for x in (rec / "events.jsonl").read_text().splitlines()]


def _json(rec: Path, name: str) -> dict:
    return json.loads((rec / name).read_text())


@pytest.mark.parametrize("which,defects", [("clean", []), ("seeded", ["empty-group-count-crash"])])
def test_a_clean_and_a_seeded_run_translate_and_validate(tmp_path, which, defects):
    rec, tr = _record(tmp_path, which, defects)
    assert validate_record(rec) == []
    assert tr.missing == [] and tr.problems == []
    assert row_identity(rec) == ("crawler", "none", "raw")


def test_bugs_come_from_both_bug_files_in_order(tmp_path):
    rec, _ = _record(tmp_path, "seeded", ["empty-group-count-crash"])
    bugs = _json(rec, "report.json")["bugs"]
    assert [b["id"] for b in bugs] == ["R1", "R2", "H1", "H2"]
    crash, behaviour, shown, unverified = bugs
    assert crash["symptom"] == "crash" and crash["confirmed"] is True
    assert crash["repro_steps"] == ["Launch the app", "Tap Groups"]
    assert behaviour["confirmed"] is True                     # "failed in 2 of 2 ..."
    assert behaviour["observed"] == "Phone shows +1 555 0100 only"
    assert "symptom" not in behaviour                         # only a measured crash gets one
    assert shown["observed"] == "No items found" and shown["expected"] == "The group Family is listed"
    assert shown["screen"] == "Groups" and shown["severity"] == "medium"
    assert shown["confirmed"] is True
    assert unverified["confirmed"] is None                    # never tried again
    assert _json(rec, "report.json")["extensions"]["hunt_not_confirmed"] == 1


def test_a_hunt_bug_points_at_the_screen_its_shot_and_its_device_log(tmp_path):
    rec, _ = _record(tmp_path, "seeded", ["empty-group-count-crash"])
    by_id = {e["id"]: e for e in _events(rec)}
    shown = _json(rec, "report.json")["bugs"][2]
    kinds = [(by_id[r]["type"], by_id[r]["source"]) for r in shown["evidence_refs"]]
    assert kinds == [("observation", "screen"), ("observation", "screenshot"),
                     ("observation", "screen"), ("observation", "log")]
    screen, shot, seen, log = (by_id[r] for r in shown["evidence_refs"])
    # QUA-3850: the whole screen when the finding's shot was taken, not cut
    assert seen["text"] == "Groups\nNo items found\nContacts\nFavorites"
    assert seen["truncated"] is False
    assert "No items found" in screen["text"] and screen["truncated"] is True
    assert (rec / shot["file"]).is_file()
    assert "ArithmeticException" in log["text"] and log["truncated"] is False


def test_screens_are_observations_and_edges_are_notes_in_the_order_met(tmp_path):
    rec, _ = _record(tmp_path, "clean", [])
    events = _events(rec)
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert not [e for e in events if e["type"] == "action"]    # actions: none
    screens = [e for e in events if e.get("source") == "screen"]
    assert [e["extensions"]["node"] for e in screens] == ["s000", "s001", "s002", "s003"]
    first_note = next(i for i, e in enumerate(events) if e["type"] == "note")
    alice = next(i for i, e in enumerate(events) if e.get("extensions", {}).get("node") == "s001")
    assert first_note < alice                                  # the tap before the screen it led to
    assert all(e["origin"] == "harness" for e in events if e["type"] == "note")
    ts = [e["t"] for e in events if "t" in e]
    assert ts == sorted(ts)


def test_cases_out_become_tests_with_roles(tmp_path):
    rec, _ = _record(tmp_path, "clean", [])
    tests = _json(rec, "tests.json")["tests"]
    assert [t["id"] for t in tests] == ["T1", "T2"]
    t = tests[0]
    assert t["verdict"] == "passed" and t["check"] == "555 0199 is listed under Phone"
    assert t["steps"][0] == {"text": "Start from the app's main view.", "role": "setup"}
    assert t["steps"][-1] == {"text": "Verify that 555 0199 is listed under Phone",
                              "role": "verify"}
    assert t["area"] == "Contacts"


def test_usage_says_model_free_row_with_unmeasured_cost(tmp_path):
    rec, _ = _record(tmp_path, "clean", [])
    usage = _json(rec, "usage.json")
    assert usage["model"] == "none" and usage["cost_usd"] is None
    assert usage["cost_source"] == "unavailable" and usage["wall_time_s"] == 1712.4
    caps = _json(rec, "capabilities.json")
    assert {k: caps[k] for k in crawler.CAPABILITIES} == crawler.CAPABILITIES


def test_a_run_cut_short_translates_what_it_has(tmp_path):
    run = tmp_path / "run"
    shutil.copytree(FIX / "seeded", run)
    for f in ("cases_out.json", "bugs.json"):
        (run / f).unlink()
    shutil.rmtree(run / "hunt")
    rec = tmp_path / "rec"
    tr = crawler.translate(run, rec, wall_time_s=1800)
    crawler.write_bench_files(
        rec,
        crawler.episode_doc(episode_id="ep-1", app_id="a", package=PKG, active_defects=[],
                            configuration=None, corpus_version="0123456789ab", brief_version=4,
                            time_limit_s=1800, exit_code=-2, timed_out=True),
        crawler.device_facts_doc(launched=True, fired=[], app_crash_count=0, app_crashes=None,
                                 ended_in_package="", package=PKG))
    assert validate_record(rec) == []
    assert tr.missing == ["cases_out.json", "bugs.json", "hunt/bugs.json"]
    assert _json(rec, "report.json")["bugs"] == [] and _json(rec, "tests.json")["tests"] == []


def test_an_unreadable_file_is_a_parse_error_not_a_crash(tmp_path):
    run = tmp_path / "run"
    shutil.copytree(FIX / "clean", run)
    (run / "bugs.json").write_text("{not json")
    rec = tmp_path / "rec"
    tr = crawler.translate(run, rec, wall_time_s=1)
    assert tr.problems and "bugs.json" in tr.problems[0]
    assert _json(rec, "report.json")["parse_errors"] == tr.problems


# ── launcher ────────────────────────────────────────────────────────────────


def test_the_command_never_reinstalls_clears_or_reaches_qualgent(tmp_path):
    cmd = crawler.crawler_command(PKG, serial="emulator-5556", minutes=20, hunt_minutes=10,
                                  out=tmp_path / "run", prefix=["qualock"])
    assert cmd == ["qualock", "run", PKG, "--serial", "emulator-5556", "--minutes", "20",
                   "--hunt-minutes", "10", "--out", str(tmp_path / "run"), "--no-publish",
                   "--no-store-reviews"]
    for flag in crawler.FORBIDDEN_FLAGS:
        assert flag not in cmd


@pytest.mark.parametrize("extra", ["--fresh", "--org=abc", "--store-url", "--apk-file-id"])
def test_a_flag_that_would_lose_the_flags_file_is_refused(extra):
    cmd = ["qualock", "run", PKG, "--no-publish", "--no-store-reviews", extra]
    with pytest.raises(crawler.CrawlerCommandError):
        crawler.check_command(cmd)


def test_the_command_must_keep_the_run_local():
    with pytest.raises(crawler.CrawlerCommandError, match="--no-publish"):
        crawler.check_command(["qualock", "run", PKG, "--no-store-reviews"])


def test_the_environment_blanks_qualgent_keys():
    env = crawler.crawler_env({"QUALOCK_SUPABASE_URL": "https://x", "VIRTUAL_ENV": "/v",
                               "FIREWORKS_API_KEY": "k"})
    assert env["QUALOCK_SUPABASE_URL"] == "" and env["QUALOCK_SUPABASE_SERVICE_KEY"] == ""
    assert "VIRTUAL_ENV" not in env and env["FIREWORKS_API_KEY"] == "k"


def test_the_prefix_runs_a_named_checkout(monkeypatch):
    monkeypatch.setenv("QGB_QUALOCK_DIR", "/src/Qualock")
    assert crawler.qualock_prefix() == ["uv", "run", "--directory", "/src/Qualock", "qualock"]
    monkeypatch.delenv("QGB_QUALOCK_DIR")
    assert crawler.qualock_prefix() == ["qualock"]


# ── one episode end to end, with a fake `qualock` and no device ─────────────

FAKE_QUALOCK = """
import shutil, sys
args = sys.argv[1:]
assert args[0] == "run" and "--fresh" not in args and "--org" not in args
out = args[args.index("--out") + 1]
shutil.copytree(sys.argv[0].rsplit("/", 1)[0] + "/src", out, dirs_exist_ok=True)
"""


def _fake_device(monkeypatch, *, before_ok=True, after_ok=True):
    import sys

    from qualgentbench import episode_runner as er
    from qualgentbench import replay, staging
    from qualgentbench.verify import canary

    calls = iter([before_ok, after_ok])

    async def check(_record):
        ok = next(calls)
        return staging.CheckResult(ok, [] if ok else ["the flags file is missing"], [])

    async def window(_serial):
        return "2026-09-16 10:00:00.000"

    async def crashes(_serial, _pkg, _since, spec):
        spec.update(app_crash_count=1, app_crashes=[])

    async def fired(_serial, _pkg):
        return ["empty-group-count-crash"]

    async def front(_serial):
        return PKG

    monkeypatch.setattr(staging, "check_staging", check)
    monkeypatch.setattr(replay, "crash_window", window)
    monkeypatch.setattr(er, "_record_app_crashes", crashes)
    monkeypatch.setattr(canary, "fired_markers", fired)
    monkeypatch.setattr(er, "foreground_package", front)
    return sys.executable


def _staged():
    from qualgentbench.staging import StagingRecord

    return StagingRecord(serial="emulator-5556", app_id="fossify-contacts", package=PKG,
                         configuration="empty-group-count-crash",
                         active_defects=["empty-group-count-crash"], flag_nonce="n",
                         apk_path="x.apk", apk_sha256="0" * 64, installed_apk_sha256=None,
                         first_install_time=None, last_update_time=None,
                         staged_at="2026-12-16T10:00:00+00:00")


def _fake_prefix(tmp_path, python):
    tool = tmp_path / "fake"
    shutil.copytree(FIX / "seeded", tool / "src")
    (tool / "qualock.py").write_text(FAKE_QUALOCK)
    return [python, str(tool / "qualock.py")]


def test_an_episode_runs_translates_and_checks_the_flags(tmp_path, monkeypatch):
    import asyncio

    python = _fake_device(monkeypatch)
    out = asyncio.run(crawler.run_episode(
        _staged(), runs_root=tmp_path / "runs", minutes=1, hunt_minutes=1, time_limit_s=60,
        prefix=_fake_prefix(tmp_path, python)))
    assert out.exit_code == 0 and not out.timed_out
    assert out.validation == [] and out.flags_ok
    episode = _json(out.record, "episode.json")
    assert episode["build"] == "seeded" and episode["track"] == "exploration"
    assert episode["active_defects"] == ["empty-group-count-crash"]
    facts = _json(out.record, "device_facts.json")
    assert facts["fired"] == ["empty-group-count-crash"] and facts["off_app"] is False
    assert _json(out.record, crawler.FLAGS_CHECK_FILE)["ok"] is True
    argv = json.loads((out.episode_dir / "command.json").read_text())["argv"]
    assert "--no-publish" in argv and "--fresh" not in argv


def test_a_lost_flags_file_is_reported(tmp_path, monkeypatch):
    import asyncio

    python = _fake_device(monkeypatch, after_ok=False)
    out = asyncio.run(crawler.run_episode(
        _staged(), runs_root=tmp_path / "runs", minutes=1, hunt_minutes=1, time_limit_s=60,
        prefix=_fake_prefix(tmp_path, python)))
    assert not out.flags_ok and out.flags_problems == ["the flags file is missing"]
    assert _json(out.record, crawler.FLAGS_CHECK_FILE)["ok"] is False


def test_a_build_that_is_not_intact_is_never_explored(tmp_path, monkeypatch):
    import asyncio

    python = _fake_device(monkeypatch, before_ok=False)
    with pytest.raises(crawler.CrawlerCommandError, match="not intact"):
        asyncio.run(crawler.run_episode(
            _staged(), runs_root=tmp_path / "runs", minutes=1, hunt_minutes=1,
            time_limit_s=60, prefix=_fake_prefix(tmp_path, python)))
    assert not (tmp_path / "runs").exists()


def test_the_time_limit_stops_the_crawler(tmp_path, monkeypatch):
    import asyncio
    import sys

    log = tmp_path / "log"
    code, timed_out = asyncio.run(crawler._launch(
        [sys.executable, "-c", "import time; time.sleep(30)"], {}, log, 0.5))
    assert timed_out and code is not None and code != 0
