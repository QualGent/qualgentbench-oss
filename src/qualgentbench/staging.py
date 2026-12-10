"""Stage a benchmark app on an Android device without running an agent (QUA-3844).

`qualgent-bench stage` installs an app's journey build, clears its data, applies the
same staging `run_episode` applies before a journey episode (permissions, rotation,
shared storage, `device_setup:`, the pinned clock), writes `files/qgb_flags.txt` for a
named defect configuration, and stops. No agent is started. An outside explorer (the
QA Agent, the Crawler) then runs against that state.

`qualgent-bench stage-check` reads the flags file back after such a run and confirms
it is still the file staging wrote. This matters because the flags file lives in the
app's private data: any install, reinstall or data clear removes it, and an app whose
flags file is missing turns EVERY seeded defect on (`build_app._FLAG_SHIM`). A run
whose flags file was removed is therefore not a run on the staged configuration.

Staging writes a record (JSON) on the host with the nonce, the ids written and the
install times. The check compares the device against that record. The record and the
command output name the active defects, so neither may be shown to the agent under
test.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shlex
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import episode_runner as er

logger = logging.getLogger(__name__)

CLEAN = "clean"
RECORD_VERSION = 1


class StagingError(RuntimeError):
    """The app could not be left in the requested state; the message says why."""


def default_record_dir() -> Path:
    """Host-side staging records. Outside every run directory, so an agent whose
    workspace is a run directory cannot read the nonce or the active ids."""
    return Path.home() / ".qualgentbench" / "staging"


def record_path(serial: str, app_id: str, record_dir: Path | None = None) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"{serial}__{app_id}")
    return (record_dir or default_record_dir()) / f"{safe}.json"


def parse_configuration(text: str, known: list[str],
                        named: dict[str, list[str]] | None = None) -> list[str]:
    """`clean` → []; `id1,id2` → those ids in the order given, deduplicated. Every id
    must be one of `known` (the app's `defects:` list). A name in `named` (the app's
    exploration configurations, `exploration_configs.named`, QUA-3846) → its ids.
    Raises StagingError."""
    raw = (text or "").strip()
    if not raw:
        raise StagingError("no configuration given: pass `clean`, a configuration name "
                           "or a comma-separated list of defect ids")
    if raw.lower() == CLEAN:
        return []
    if named and raw in named:
        return parse_configuration(",".join(named[raw]), known)
    ids: list[str] = []
    for part in raw.split(","):
        p = part.strip()
        if p and p not in ids:
            ids.append(p)
    if not ids:
        raise StagingError(f"configuration {text!r} names no defect id")
    if CLEAN in (i.lower() for i in ids):
        raise StagingError("`clean` cannot be combined with defect ids")
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise StagingError(f"unknown defect id(s) for this app: {', '.join(unknown)}. "
                           f"Known: {', '.join(known) or '(none)'}")
    return ids


@dataclass
class StagingRecord:
    """What `stage` left on the device; what `stage-check` compares against."""
    serial: str
    app_id: str
    package: str
    configuration: str                       # "clean" or the ids, comma-separated
    active_defects: list[str]
    flag_nonce: str
    apk_path: str
    apk_sha256: str
    installed_apk_sha256: str | None         # read back from the device; None if unreadable
    first_install_time: str | None
    last_update_time: str | None
    staged_at: str
    version: int = RECORD_VERSION
    warnings: list[str] = field(default_factory=list)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2) + "\n")
        tmp.chmod(0o600)
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> StagingRecord:
        data = json.loads(path.read_text())
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


async def _shell(serial: str, cmd: str) -> tuple[int, str]:
    return await er._adb("-s", serial, "shell", cmd)


async def device_online(serial: str) -> bool:
    rc, out = await er._adb("-s", serial, "get-state")
    return rc == 0 and out.strip() == "device"


async def package_installed(serial: str, package: str) -> bool:
    rc, out = await _shell(serial, f"pm path {shlex.quote(package)}")
    return rc == 0 and "package:" in out


_TIME_RE = {
    "first": re.compile(r"firstInstallTime=(\S+(?: \S+)?)"),
    "last": re.compile(r"lastUpdateTime=(\S+(?: \S+)?)"),
}


async def install_times(serial: str, package: str) -> tuple[str | None, str | None]:
    """(firstInstallTime, lastUpdateTime) from `dumpsys package`. Either changes when
    the app is installed again, so the check can name a reinstall as the cause."""
    rc, out = await _shell(serial, f"dumpsys package {shlex.quote(package)}")
    if rc != 0:
        return None, None
    first = _TIME_RE["first"].search(out)
    last = _TIME_RE["last"].search(out)
    return (first.group(1).strip() if first else None,
            last.group(1).strip() if last else None)


async def installed_apk_sha256(serial: str, package: str) -> str | None:
    """sha256 of the installed base.apk, or None when it cannot be read."""
    rc, out = await _shell(serial, f"pm path {shlex.quote(package)}")
    paths = [ln.strip().removeprefix("package:") for ln in out.splitlines()
             if ln.strip().startswith("package:")]
    base = next((p for p in paths if p.endswith("/base.apk")), paths[0] if paths else None)
    if rc != 0 or not base:
        return None
    rc, out = await _shell(serial, f"sha256sum {shlex.quote(base)}")
    m = re.match(r"\s*([0-9a-f]{64})\b", out)
    return m.group(1) if rc == 0 and m else None


async def stage_app(*, serial: str, app_id: str, package: str, apk_path: Path,
                    active: list[str], device_setup: dict | None = None,
                    shared_storage: list | None = None,
                    configuration_name: str | None = None) -> StagingRecord:
    """Install `apk_path`, clear the app's data, apply journey-episode staging, write
    the flags file for `active` (empty = clean), force-stop the app and send HOME.
    Does not launch the app. Raises StagingError on anything that would leave the
    device in a state other than the one requested."""
    from .session import DeviceSession

    if not apk_path.exists():
        raise StagingError(f"APK not found: {apk_path}")
    if not await device_online(serial):
        raise StagingError(f"device {serial} is not online (adb get-state). Boot it, or "
                           "check the serial with `adb devices`.")
    apk_sha = _sha256_file(apk_path)
    session = DeviceSession(None)            # adb only; no MCP bridge is needed
    warnings: list[str] = []

    # 1. Install. `adb install -r -g`; a version downgrade uninstalls and retries.
    try:
        await session.setup_app(serial, apk_path, bundle_id=package)
    except (RuntimeError, OSError) as exc:
        raise StagingError(f"install of {apk_path.name} failed: {exc}") from exc
    if not await package_installed(serial, package):
        raise StagingError(f"{package} is not installed after the install step "
                           "(is the APK the right app?)")
    on_device = await installed_apk_sha256(serial, package)
    if on_device is None:
        warnings.append("could not read the installed APK back to confirm its sha256")
    elif on_device != apk_sha:
        raise StagingError(f"the installed APK is not the staged build (device "
                           f"{on_device[:12]}…, local {apk_sha[:12]}…)")

    # 2. Clean data, then the same staging order as `run_episode`.
    try:
        await session.reset_app(serial, package, "android")
    except RuntimeError as exc:
        raise StagingError(str(exc)) from exc
    try:
        await er.normalize_app_env(serial, package)
        await er.wipe_shared_storage(serial, shared_storage)
        await er.run_device_setup(serial, device_setup)
    except er.DeviceSetupError as exc:
        raise StagingError(f"device_setup failed: {exc}") from exc

    # 3. Flags, confirmed by read-back (write_bug_flags retries and verifies).
    spec: dict = {"active_bugs": list(active)}
    await er.write_bug_flags(serial, package, spec)
    if spec.get("staging_failed"):
        raise StagingError(spec["staging_failed"])
    if spec.get("active_bugs_written") != list(active):
        raise StagingError("the flags write was not confirmed")

    # 4. A device_setup fixture may have started the app before the flags existed, and
    # the flag shim caches what it read on first use. Stop it so the next start reads
    # the file just written; then leave the launcher in front (HOME last).
    await _shell(serial, f"am force-stop {shlex.quote(package)}")
    await er.isolate_app_under_test(serial, package)

    first, last = await install_times(serial, package)
    return StagingRecord(
        serial=serial, app_id=app_id, package=package,
        configuration=(configuration_name or ",".join(active)) if active else CLEAN,
        active_defects=list(active), flag_nonce=str(spec["flag_nonce"]),
        apk_path=str(apk_path), apk_sha256=apk_sha, installed_apk_sha256=on_device,
        first_install_time=first, last_update_time=last,
        staged_at=datetime.now(UTC).isoformat(timespec="seconds"),
        warnings=warnings,
    )


@dataclass
class CheckResult:
    ok: bool
    problems: list[str]
    notes: list[str]


async def check_staging(record: StagingRecord) -> CheckResult:
    """Is the device still in the state `record` describes? `ok` is False when the
    flags file is missing or not the one staging wrote, or the app is gone. A changed
    install time is reported as a problem too: the app was installed again."""
    problems: list[str] = []
    notes: list[str] = []
    serial, package = record.serial, record.package
    if not await device_online(serial):
        return CheckResult(False, [f"device {serial} is not online; nothing was checked"], [])
    if not await package_installed(serial, package):
        return CheckResult(False, [f"{package} is no longer installed on {serial}"], [])

    rc, out = await _shell(serial, f"run-as {shlex.quote(package)} cat {er.FLAGS_FILE}")
    if rc != 0 or "No such file" in out:
        problems.append("the flags file is missing (the app's data was cleared or the app "
                        "was reinstalled); the app now runs with EVERY seeded defect on")
    else:
        why = er.flag_file_problem(out, record.flag_nonce, record.active_defects)
        if why:
            problems.append(why)

    first, last = await install_times(serial, package)
    if record.first_install_time and first and first != record.first_install_time:
        problems.append(f"the app was installed again after staging (firstInstallTime "
                        f"{record.first_install_time} → {first})")
    elif record.last_update_time and last and last != record.last_update_time:
        problems.append(f"the app was reinstalled or updated after staging "
                        f"(lastUpdateTime {record.last_update_time} → {last})")
    if record.installed_apk_sha256:
        now = await installed_apk_sha256(serial, package)
        if now and now != record.installed_apk_sha256:
            problems.append("the installed APK is not the staged build any more")
        elif now is None:
            notes.append("could not read the installed APK to compare its sha256")
    return CheckResult(not problems, problems, notes)
