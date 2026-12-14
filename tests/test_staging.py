"""`qualgent-bench stage` / `stage-check` (QUA-3844). No device: the adb seam is a fake
whose `run-as` commands run under `sh` in a temp dir standing in for the app's data."""

from __future__ import annotations

import asyncio
import hashlib
import json

import pytest
from click.testing import CliRunner
from fake_flag_device import FakeFlagDevice

from qualgentbench import cli, staging
from qualgentbench import episode_runner as er
from qualgentbench.session import DeviceSession

PKG = "org.fossify.contacts"


class FakeStageDevice(FakeFlagDevice):
    """FakeFlagDevice plus the package-manager reads staging makes."""

    def __init__(self, data_dir, apk_bytes: bytes):
        super().__init__(data_dir)
        self.installed = True
        self.apk_sha = hashlib.sha256(apk_bytes).hexdigest()
        self.update_time = "2026-12-10 10:00:00"

    async def __call__(self, *args):
        cmd = args[-1]
        if cmd.startswith("pm path "):
            self.calls.append(cmd)
            return (0, f"package:/data/app/x/{PKG}/base.apk\n") if self.installed else (1, "")
        if cmd.startswith("sha256sum "):
            self.calls.append(cmd)
            return 0, f"{self.apk_sha}  /data/app/x/{PKG}/base.apk\n"
        if cmd.startswith("dumpsys package "):
            self.calls.append(cmd)
            return 0, (f"    firstInstallTime=2026-12-10 09:00:00\n"
                       f"    lastUpdateTime={self.update_time}\n")
        return await super().__call__(*args)


@pytest.fixture
def device(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    apk = tmp_path / "buggy.apk"
    apk.write_bytes(b"apk-bytes")
    dev = FakeStageDevice(data, apk.read_bytes())
    dev.apk = apk
    monkeypatch.setattr(er, "_adb", dev)
    monkeypatch.setattr(er, "FLAG_WRITE_RETRY_S", 0.0)
    steps: list[str] = []

    async def setup_app(self, serial, apk_path, bundle_id=""):
        steps.append("install")
        return bundle_id

    async def reset_app(self, serial, bundle_id, platform):
        steps.append("pm clear")
        for f in (data / "files").glob("*") if (data / "files").exists() else []:
            if f.is_file():
                f.unlink()

    async def rec(name, *a, **k):
        steps.append(name)

    monkeypatch.setattr(DeviceSession, "setup_app", setup_app)
    monkeypatch.setattr(DeviceSession, "reset_app", reset_app)
    monkeypatch.setattr(er, "normalize_app_env", lambda *a: rec("normalize"))
    monkeypatch.setattr(er, "wipe_shared_storage", lambda *a: rec("wipe"))
    monkeypatch.setattr(er, "run_device_setup", lambda *a: rec("device_setup"))
    monkeypatch.setattr(er, "isolate_app_under_test", lambda *a: rec("isolate"))
    dev.steps = steps
    return dev


def _stage(dev, active):
    return asyncio.run(staging.stage_app(serial="emulator-1", app_id="fossify-contacts",
                                         package=PKG, apk_path=dev.apk, active=active))


def _ids(dev):
    return sorted(ln.strip() for ln in dev.flags.read_text().splitlines()
                  if ln.strip() and not ln.strip().startswith("#"))


def test_parse_configuration():
    known = ["a", "b", "c"]
    assert staging.parse_configuration("clean", known) == []
    assert staging.parse_configuration(" CLEAN ", known) == []
    assert staging.parse_configuration("b, a,b", known) == ["b", "a"]
    for bad in ("", "x", "a,x", "clean,a", ","):
        with pytest.raises(staging.StagingError):
            staging.parse_configuration(bad, known)


def test_seeded_staging_writes_exactly_the_named_defects(device):
    rec = _stage(device, ["contact-delete-broken", "phone-number-dropped"])
    assert _ids(device) == ["contact-delete-broken", "phone-number-dropped"]
    assert rec.active_defects == ["contact-delete-broken", "phone-number-dropped"]
    assert rec.configuration == "contact-delete-broken,phone-number-dropped"
    assert rec.installed_apk_sha256 == rec.apk_sha256
    # Same order as run_episode: install, clear, env, wipe, setup, flags, stop, isolate.
    assert device.steps == ["install", "pm clear", "normalize", "wipe", "device_setup",
                            "isolate"]
    stop = next(i for i, c in enumerate(device.calls) if "am force-stop " + PKG in c)
    write = next(i for i, c in enumerate(device.calls) if "printf" in c)
    assert write < stop
    assert not any("am start" in c or "monkey" in c for c in device.calls)


def test_clean_staging_writes_a_flags_file_with_no_ids(device):
    rec = _stage(device, [])
    assert device.flags.exists() and _ids(device) == []
    assert rec.configuration == "clean"
    assert asyncio.run(staging.check_staging(rec)).ok


def test_check_passes_on_an_untouched_device_and_detects_a_removed_flags_file(device):
    rec = _stage(device, ["favorite-not-saved"])
    assert asyncio.run(staging.check_staging(rec)).ok
    device.flags.unlink()
    res = asyncio.run(staging.check_staging(rec))
    assert not res.ok and "missing" in res.problems[0]


def test_check_detects_a_rewritten_flags_file(device):
    rec = _stage(device, ["favorite-not-saved"])
    asyncio.run(er.write_bug_flags("emulator-1", PKG, {"active_bugs": ["favorite-not-saved"]}))
    res = asyncio.run(staging.check_staging(rec))
    assert not res.ok and "nonce" in res.problems[0]


def test_check_detects_a_reinstall_and_an_uninstall(device):
    rec = _stage(device, [])
    device.update_time = "2026-12-10 11:00:00"
    res = asyncio.run(staging.check_staging(rec))
    assert not res.ok and "reinstalled" in res.problems[0]
    device.installed = False
    res = asyncio.run(staging.check_staging(rec))
    assert not res.ok and "no longer installed" in res.problems[0]


def test_a_different_installed_apk_fails_staging(device):
    device.apk_sha = "0" * 64
    with pytest.raises(staging.StagingError, match="not the staged build"):
        _stage(device, [])


def test_an_unconfirmed_flags_write_fails_staging(device, monkeypatch):
    async def broken(serial, bundle, spec):
        spec["staging_failed"] = "bug flags not confirmed"
    monkeypatch.setattr(er, "write_bug_flags", broken)
    with pytest.raises(staging.StagingError, match="not confirmed"):
        _stage(device, ["favorite-not-saved"])


def test_record_round_trip_and_location(tmp_path, device):
    rec = _stage(device, ["favorite-not-saved"])
    path = staging.record_path("emulator-1", "fossify-contacts", tmp_path)
    rec.save(path)
    assert path.name == "emulator-1__fossify-contacts.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert staging.StagingRecord.load(path) == rec
    assert ".qualgentbench" in str(staging.default_record_dir())


def test_cli_stage_then_check(device, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_resolve_app_apk", lambda app, spec, mode="hunt": device.apk)
    record = tmp_path / "rec.json"
    runner = CliRunner()
    out = runner.invoke(cli.main, ["stage", "--app", "fossify-contacts", "--device",
                                   "emulator-1", "--config", "contact-delete-broken",
                                   "--record", str(record)])
    assert out.exit_code == 0, out.output
    assert "defects on  1: contact-delete-broken" in out.output
    assert "stage-check" in out.output
    ok = runner.invoke(cli.main, ["stage-check", "--record", str(record), "--json"])
    assert ok.exit_code == 0 and json.loads(ok.output)["ok"] is True
    device.flags.unlink()
    bad = runner.invoke(cli.main, ["stage-check", "--record", str(record)])
    assert bad.exit_code == 1 and "FAILED" in bad.output and "missing" in bad.output


def test_cli_refuses_an_unknown_defect_before_touching_a_device(device):
    out = CliRunner().invoke(cli.main, ["stage", "--app", "fossify-contacts", "--device",
                                        "emulator-1", "--config", "no-such-defect"])
    assert out.exit_code != 0 and "unknown defect" in out.output
    assert device.calls == []


def test_cli_check_without_a_record_exits_2(tmp_path):
    out = CliRunner().invoke(cli.main, ["stage-check", "--record", str(tmp_path / "x.json")])
    assert out.exit_code == 2
