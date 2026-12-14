"""Staging turns off what the on-screen keyboard does to typed text (QUA-3883).

A pilot agent set a field to the brief's two words; a later tap landed on Gboard's
suggestion strip and replaced one word with a similar one, which the agent filed as a bug
on a clean build.
`episode_runner.disable_keyboard_corrections` writes Gboard's own switches off (as root,
through the harness's `su 0`), turns the system spell checker off, and records the
outcome in provenance. Checked live on the android-35 bench AVD (2026-12-11): with the
switches on, tapping `t e h space` on Gboard gave "The " with a suggestion strip; after the
function, `t e h space t e h space` gave "teh teh " with no strip and no capital.
"""

from __future__ import annotations

import asyncio
import shlex

from qualgentbench import episode_runner as er


def _stub(monkeypatch, *, su: bool = True, write_rc: int = 0):
    calls: list[tuple[str, ...]] = []
    rooted: list[bool] = []

    async def fake_adb(*args):
        calls.append(args)
        cmd = " ".join(args)
        if "which su" in cmd:
            return 0, "/system/xbin/su\n" if su else ""
        if er.GBOARD_PREFS in cmd:
            return write_rc, ""
        return 0, ""

    async def fake_root(device, root):
        rooted.append(root)
        return True

    monkeypatch.setattr(er, "_adb", fake_adb)
    monkeypatch.setattr(er, "set_adb_root", fake_root)
    return calls, rooted


def test_the_script_forces_every_switch_off_and_restarts_gboard():
    script = er.keyboard_corrections_script()
    for key in er.GBOARD_OFF:
        assert f"/name=\"{key}\"/d" in script
        assert f'<boolean name="{key}" value="false" />' in script
    assert script.endswith(f"am force-stop {er.GBOARD}")
    assert 'cat "$F.qgb" > "$F"' in script          # rewritten in place: owner and label kept
    assert '[ -f "$F" ] || exit 3' in script


def test_staging_writes_through_su_and_records_off(monkeypatch):
    calls, rooted = _stub(monkeypatch)
    assert asyncio.run(er.disable_keyboard_corrections("emulator-5554")) == "off"
    assert ("-s", "emulator-5554", "shell", "settings", "put", "secure",
            "spell_checker_enabled", "0") in calls
    write = [c for c in calls if er.GBOARD_PREFS in " ".join(c)]
    assert write == [("-s", "emulator-5554", "shell",
                      f"su 0 sh -c {shlex.quote(er.keyboard_corrections_script())}")]
    assert rooted == []                              # adbd untouched on the su path
    assert er._KEYBOARD_STATE["emulator-5554"] == "off"


def test_an_image_without_su_uses_adb_root_and_hands_it_back(monkeypatch):
    calls, rooted = _stub(monkeypatch, su=False)
    assert asyncio.run(er.disable_keyboard_corrections("emulator-5556")) == "off"
    assert rooted == [True, False]


def test_a_device_where_gboard_never_ran_is_left_alone_and_says_so(monkeypatch):
    _stub(monkeypatch, write_rc=3)
    state = asyncio.run(er.disable_keyboard_corrections("emulator-5558"))
    assert state == "unchanged: Gboard has no settings file"
    assert er._KEYBOARD_STATE["emulator-5558"] == state
