"""A run or `doctor` never touches a physical device it was not told to use.

2026-12-08: `qualgent-bench doctor` with no device flag ran its db-oracle probe — a
`run-as` read of an app database — on a USB-connected Pixel 9a, because adb listed it
before the emulators and every default picked "the first ready device". The default and
`--devices auto` now pick emulators/simulators only; a phone must be named."""

from __future__ import annotations

import pytest

from qualgentbench import cli, doctor, session as sessmod
from qualgentbench.session import DeviceSession, is_bench_device

PHONE = "1A2B3C4D5E6F7G"
SIM = "8A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"


def test_only_emulators_and_simulators_are_bench_devices():
    assert is_bench_device("emulator-5554") and is_bench_device("emulator-5556")
    assert is_bench_device(SIM)
    for other in (PHONE, "192.168.1.7:5555", "00008030-001A35E01E88402E", "",
                  "emulator-5554x", "my-emulator-5554"):
        assert not is_bench_device(other), other


@pytest.fixture
def phone_first(monkeypatch):
    async def _adb():
        return [PHONE, "emulator-5554", "emulator-5556"]
    monkeypatch.setattr(sessmod, "list_adb_devices", _adb)


@pytest.mark.asyncio
async def test_default_device_skips_a_physical_phone_listed_first(phone_first):
    s = DeviceSession(None)
    assert await s.available_devices() == [PHONE, "emulator-5554", "emulator-5556"]
    assert await s.first_available_device() == "emulator-5554"
    assert await s.bench_devices() == ["emulator-5554", "emulator-5556"]
    assert await sessmod._first_adb_device() == "emulator-5554"


@pytest.mark.asyncio
async def test_a_phone_alone_is_no_default_device(monkeypatch):
    async def _adb():
        return [PHONE]
    monkeypatch.setattr(sessmod, "list_adb_devices", _adb)
    assert await DeviceSession(None).first_available_device() is None


@pytest.mark.asyncio
async def test_run_device_resolution_names_a_phone_or_never_uses_it(phone_first):
    s = DeviceSession(None)
    assert await cli._resolve_devices(s, None, None, None) == ["emulator-5554"]
    assert await cli._resolve_devices(s, None, ["auto"], None) == [
        "emulator-5554", "emulator-5556"]
    # Named explicitly, a phone is still allowed.
    assert await cli._resolve_devices(s, PHONE, None, None) == [PHONE]
    assert await cli._resolve_devices(s, None, [PHONE], None) == [PHONE]


@pytest.mark.asyncio
async def test_doctor_db_probe_reads_an_emulator_not_the_phone(phone_first, monkeypatch):
    probed: list[str | None] = []

    async def _probe(serial):
        probed.append(serial)
        return doctor.CheckResult("DB oracle", True, "spied")

    async def _hf():
        return doctor.CheckResult("HuggingFace", True, "skipped in tests")

    monkeypatch.setattr(doctor, "check_db_oracle", _probe)
    monkeypatch.setattr(doctor, "check_hf_reachable", _hf)

    await doctor.run_doctor(url=None)
    await doctor.run_doctor(url=None, device=PHONE)
    assert probed == ["emulator-5554", PHONE]


@pytest.mark.asyncio
async def test_doctor_probes_nothing_when_only_a_phone_is_attached(monkeypatch):
    async def _adb():
        return [PHONE]

    async def _hf():
        return doctor.CheckResult("HuggingFace", True, "skipped in tests")

    touched: list[str] = []

    async def _never(*args, **kwargs):
        touched.append(str(args))
        raise AssertionError("doctor touched a device nobody selected")

    monkeypatch.setattr(sessmod, "list_adb_devices", _adb)
    monkeypatch.setattr(doctor, "check_hf_reachable", _hf)
    monkeypatch.setattr(DeviceSession, "list_installed_apps", _never)
    results = await doctor.run_doctor(url=None)
    by_name = {r.name: r for r in results}
    assert not by_name["Device"].passed
    assert by_name["DB oracle"].warning and "no device" in by_name["DB oracle"].detail
    assert not touched


@pytest.mark.asyncio
async def test_doctor_device_check_over_mcp_does_not_count_a_phone(monkeypatch):
    async def _list(self):
        return [{"id": PHONE, "platform": "android", "state": "ready"},
                {"id": "emulator-5556", "platform": "android", "state": "ready"}]
    monkeypatch.setattr(DeviceSession, "list_devices", _list)
    result = await doctor.check_device_connected("http://127.0.0.1:1")
    assert "1 android emulator(s) used by runs: emulator-5556" in result.detail
    assert f"used only when named with --device/--devices: {PHONE}" in result.detail
