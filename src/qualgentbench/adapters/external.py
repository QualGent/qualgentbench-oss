"""The generic external adapter: any command that leaves an episode record (QUA-3829, plan F9).

The four built-in adapters launch an LLM command-line agent and translate its transcript.
An outside harness does not have to be one. It plugs in with a **manifest** (plan section
5.1) and a **command**: the bench stages the device exactly as for every journey episode,
runs the command in the episode's working folder, and expects the command to leave the
harness half of an episode record there (docs/episode-record.md). The bench then writes the
other half itself and scores the record with `journey.score_record`, the same scorer every
adapter's record goes through.

**The manifest** is a JSON or YAML file:

    name: my-harness                 # the board row's harness name
    version: "1.4.0"                 # the harness's own version string
    pin: {kind: commit, value: <40 hex>}   # commit | image_digest | package_version | none
    command: ["./run-harness.sh", "--fast"]   # argv; a relative path is read from the
                                     # manifest's folder
    model: none                      # none: no single model of record (model-free or
                                     # multi-model); run: the run's --models value is the
                                     # model of record, handed to the command as QGB_MODEL
    capabilities:
      observations: full             # full | partial | none
      actions: full                  # full | none
      isolation: declared            # declared | none
      budget: wall_clock_only        # wall_clock_only

`isolation: enforced` and `budget: enforced` are refused. Both name mechanisms the bench
controls (the contamination scan over a transcript format it reads, the pre-tool budget
hook), and neither reaches an arbitrary command. So an external harness's episodes are
gated `not_checkable` and `not_enforced` (`gates.py`), and its board row shows it.

**Registration.** `QGB_EXTERNAL_HARNESSES` lists manifest files (separated by the path
separator, `:` on macOS and Linux). Each is loaded when `qualgentbench.adapters` is
imported and registered under its `name`, so `--agent <name>` selects it like a built-in
adapter, and every reader of `adapters.REGISTRY` (the gates, the record writer, the CLI's
choices) sees it. A name that is already registered is refused.

**What the command gets.** The brief on stdin (as every adapter), and in its environment:

| Variable | Value |
|---|---|
| `QGB_RECORD_DIR` | the working folder (also the command's cwd), where the record goes |
| `QGB_BRIEF_FILE` | the brief, as a file in the working folder |
| `QGB_DEVICE_SERIAL`, `ANDROID_SERIAL` | the staged device |
| `QGB_APP_PACKAGE` | the app under test |
| `QGB_TIME_LIMIT_S` | the wall-clock limit; the bench stops the command at it |
| `QGB_STEP_CAP` | the step budget, for a harness that wants to respect it (not enforced) |
| `QGB_TOOLING` | `mcp` or `raw` |
| `QGB_MCP_URL`, `QGB_MCP_CONFIG` | MCP arm only: the metered device server, and an MCP config file naming it |
| `QGB_MODEL` | `model: run` only: the model of record |
| `ANDROID_ADB_SERVER_PORT` | the bench's adb meter, as for every adapter: adb through it is counted |

**What the command leaves** in `QGB_RECORD_DIR`: `report.json`, `events.jsonl`,
`usage.json`, and optionally `tests.json` and `files/`. `collect_record` copies them into
`<episode dir>/record/` and the bench adds `episode.json`, `device_facts.json` and
`capabilities.json` (from the manifest; a copy the command left is never used). In
`usage.json` the bench owns three fields: `model` (from the manifest and the run, the
row identity), `wall_time_s` (its own clock), and `steps` when its meter counted any.

**A record that does not validate** is not scored as written: its harness half is
replaced by an empty report (`source: none`, the validator's problems in
`parse_errors`), so the episode scores as "no report", and the command's files are kept
in `record/harness/` for people. A command that left nothing is scored the same way.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import AgentAdapter, RunContext
from .translate import CONTRACT_VERSION, HarnessManifest

#: Manifest files to register at import (`load_registered`).
EXTERNAL_HARNESSES_ENV = "QGB_EXTERNAL_HARNESSES"
#: The `record_format` of an external harness's `HarnessManifest`: it leaves a record,
#: there is no transcript to translate.
EPISODE_RECORD = "episode-record"
#: The model of record of a harness with no single model (`usage.json` `model`).
MODEL_NONE = "none"
#: `model: run` — the run's own --models value is the model of record.
MODEL_RUN = "run"
#: The brief, as the command finds it in its working folder.
BRIEF_FILE = "brief.md"
#: The record files the command writes, and the folder of images.
HARNESS_FILES = ("report.json", "events.jsonl", "usage.json", "tests.json")
FILES_DIR = "files"
#: Where an invalid harness half is kept inside the record folder, for people.
REJECTED_DIR = "harness"

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_PIN_RULES = {
    "commit": re.compile(r"^[0-9a-f]{40}$"),
    "image_digest": re.compile(r"^sha256:[0-9a-f]{64}$"),
    "package_version": re.compile(r"^.+$"),
    "none": re.compile(r"^$"),
}
_LEVELS = {
    "observations": ("full", "partial", "none"),
    "actions": ("full", "none"),
    "isolation": ("declared", "none"),
    "budget": ("wall_clock_only",),
}
_WHY_NOT = {
    ("isolation", "enforced"): "isolation: enforced needs the bench's contamination scan "
                               "to read the harness's raw output, which it cannot for an "
                               "external command; declare `declared` or `none`",
    ("budget", "enforced"): "budget: enforced needs the bench's pre-tool budget hook, "
                            "which an external command does not run; declare "
                            "`wall_clock_only`",
}
_MANIFEST_KEYS = {"name", "version", "pin", "command", "model", "capabilities", "description"}


class ManifestError(ValueError):
    """A harness manifest that cannot be used, with every reason."""


@dataclass(frozen=True)
class ExternalManifest:
    """An outside harness's manifest (plan section 5.1), read by `load_manifest`."""

    name: str
    version: str
    pin_kind: str
    pin_value: str
    command: tuple[str, ...]
    model: str
    observations: str
    actions: str
    isolation: str
    budget: str
    path: str = ""
    sha256: str = ""

    @property
    def model_free(self) -> bool:
        """No single model of record: the row's model is `none`."""
        return self.model == MODEL_NONE

    def harness_manifest(self) -> HarnessManifest:
        """The manifest every reader of `adapters.REGISTRY` understands (the gates read
        its isolation and budget levels)."""
        return HarnessManifest(name=self.name, record_format=EPISODE_RECORD,
                               observations=self.observations, actions=self.actions,
                               isolation=self.isolation, budget=self.budget)

    def capabilities(self) -> dict:
        """`capabilities.json`: written from the manifest, never by the command."""
        doc: dict[str, Any] = {
            "contract_version": CONTRACT_VERSION,
            "harness": {"name": self.name, "version": self.version,
                        "pin": {"kind": self.pin_kind, "value": self.pin_value}},
            "observations": self.observations,
            "actions": self.actions,
            "isolation": self.isolation,
            "budget": self.budget,
        }
        if self.sha256:
            doc["extensions"] = {"manifest_sha256": self.sha256}
        return doc

    def model_of_record(self, requested: str | None) -> str:
        """The row's model: `none`, or the run's own model id."""
        if self.model_free:
            return MODEL_NONE
        return (requested or "").strip() or "unknown"


def parse_manifest(doc: object, *, base: Path | None = None, path: str = "",
                   sha256: str = "") -> ExternalManifest:
    """Check a manifest document and return it; raises `ManifestError` naming every
    problem. `base` is the folder a relative command path is read from."""
    problems: list[str] = []
    if not isinstance(doc, dict):
        raise ManifestError("a harness manifest is a mapping (JSON object or YAML map)")
    for key in sorted(set(doc) - _MANIFEST_KEYS):
        problems.append(f"unknown field {key!r}")
    name = doc.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        problems.append("name: lower case letters, digits and dashes, at most 64 characters")
    version = doc.get("version")
    if not isinstance(version, str) or not version.strip():
        problems.append("version: the harness's own version string (or `unknown`)")
    pin = doc.get("pin")
    pin_kind, pin_value = "", ""
    if not isinstance(pin, dict) or pin.get("kind") not in _PIN_RULES:
        problems.append(f"pin: {{kind, value}} with kind one of {', '.join(_PIN_RULES)}")
    else:
        pin_kind, pin_value = pin["kind"], pin.get("value", "")
        if not isinstance(pin_value, str) or not _PIN_RULES[pin_kind].fullmatch(pin_value):
            problems.append({"commit": "pin: a commit pin is a full 40-hex git commit",
                             "image_digest": "pin: an image digest is sha256: and 64 hex",
                             "package_version": "pin: a package version is not empty",
                             "none": "pin: kind none has an empty value"}[pin_kind])
    command = doc.get("command")
    if (not isinstance(command, list) or not command
            or not all(isinstance(a, str) and a for a in command)):
        problems.append("command: a non-empty list of strings (the argv)")
        command = []
    elif base is not None and "/" in command[0] and not Path(command[0]).is_absolute():
        command = [str((base / command[0]).resolve()), *command[1:]]
    model = doc.get("model")
    if model not in (MODEL_NONE, MODEL_RUN):
        problems.append(f"model: `{MODEL_NONE}` (no single model of record) or `{MODEL_RUN}` "
                        "(the run's --models value)")
    caps = doc.get("capabilities")
    levels: dict[str, str] = {}
    if not isinstance(caps, dict):
        problems.append("capabilities: observations, actions, isolation and budget")
        caps = {}
    for key in sorted(set(caps) - set(_LEVELS)):
        problems.append(f"capabilities: unknown level {key!r}")
    for key, allowed in _LEVELS.items():
        value = caps.get(key)
        if value in allowed:
            levels[key] = value
        elif (key, value) in _WHY_NOT:
            problems.append(f"capabilities.{_WHY_NOT[(key, value)]}")
        else:
            problems.append(f"capabilities.{key}: one of {', '.join(allowed)}")
    if problems:
        where = f"{path}: " if path else ""
        raise ManifestError(where + "; ".join(problems))
    return ExternalManifest(name=name, version=version.strip(), pin_kind=pin_kind,
                            pin_value=pin_value, command=tuple(command), model=model,
                            path=path, sha256=sha256, **levels)


def load_manifest(path: str | Path) -> ExternalManifest:
    """Read and check a manifest file (`.json`, else YAML)."""
    path = Path(path).expanduser().resolve()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ManifestError(f"{path}: cannot read the harness manifest ({exc})") from exc
    try:
        if path.suffix == ".json":
            doc = json.loads(raw)
        else:
            import yaml
            doc = yaml.safe_load(raw)
    except Exception as exc:  # noqa: BLE001 - any parse failure is a manifest problem
        raise ManifestError(f"{path}: not valid {'JSON' if path.suffix == '.json' else 'YAML'}"
                            f" ({exc})") from exc
    return parse_manifest(doc, base=path.parent, path=str(path),
                          sha256=hashlib.sha256(raw).hexdigest())


# ── The adapter ───────────────────────────────────────────────────────────────────


class ExternalAdapter(AgentAdapter):
    """Runs an external harness's command. One subclass per manifest
    (`adapter_class`); the base `run` streams stdout to the transcript file, enforces
    the wall clock and sweeps the process group, exactly as for a CLI agent."""

    external: ExternalManifest

    def command(self, instruction: str, context: RunContext) -> list[str]:
        return list(self.external.command)

    def env(self, context: RunContext) -> dict[str, str]:
        ws = Path(context.workspace_dir)
        env = {
            "QGB_RECORD_DIR": str(ws),
            "QGB_BRIEF_FILE": str(ws / BRIEF_FILE),
            "QGB_APP_PACKAGE": context.package or "",
            "QGB_TOOLING": "raw" if context.no_mcp else "mcp",
            "QGB_TIME_LIMIT_S": str(int(context.task.agent.timeout_sec)),
        }
        if context.device_serial:
            env["QGB_DEVICE_SERIAL"] = env["ANDROID_SERIAL"] = context.device_serial
        if context.tool_call_cap:
            env["QGB_STEP_CAP"] = str(int(context.tool_call_cap))
        if not context.no_mcp and context.mcp_server:
            env["QGB_MCP_URL"] = context.mcp_server
            env["QGB_MCP_CONFIG"] = str(context.mcp_config_path)
        if not self.external.model_free:
            env["QGB_MODEL"] = self.external.model_of_record(context.force_model
                                                            or context.model)
        return env

    def prepare(self, context: RunContext) -> None:
        """Write the brief beside the record and clear any record file a previous use of
        the folder left, so only this run's files are collected."""
        ws = Path(context.workspace_dir)
        ws.mkdir(parents=True, exist_ok=True)
        for name in HARNESS_FILES:
            (ws / name).unlink(missing_ok=True)
        shutil.rmtree(ws / FILES_DIR, ignore_errors=True)
        brief = context.run_dir / "instruction_sent.md"
        (ws / BRIEF_FILE).write_text(brief.read_text() if brief.is_file() else "")
        context.agent_cli_version = self.external.version


def adapter_class(manifest: ExternalManifest) -> type[ExternalAdapter]:
    """The adapter class registered under the manifest's name."""
    return type(f"External_{manifest.name.replace('-', '_')}", (ExternalAdapter,), {
        "name": manifest.name,
        "external": manifest,
        "manifest": manifest.harness_manifest(),
        "__doc__": f"External harness {manifest.name} ({manifest.path or 'in memory'}).",
    })


def external_manifest(adapter_or_cls: object) -> ExternalManifest | None:
    """The external manifest behind an adapter instance or class, or None for a
    built-in adapter."""
    m = getattr(adapter_or_cls, "external", None)
    return m if isinstance(m, ExternalManifest) else None


def register(manifest: ExternalManifest, registry: dict) -> type[ExternalAdapter]:
    """Add the manifest's adapter to `registry` under its name. A name already there is
    refused: a built-in adapter is never shadowed, and two manifests never share a row."""
    if manifest.name in registry:
        raise ManifestError(f"{manifest.path or manifest.name}: harness name "
                            f"{manifest.name!r} is already registered")
    cls = adapter_class(manifest)
    registry[manifest.name] = cls
    return cls


def load_registered(registry: dict, environ: dict | None = None) -> list[str]:
    """Register every manifest `QGB_EXTERNAL_HARNESSES` names; returns their names.
    Raises `ManifestError` on the first bad one: a run that asked for a harness must
    not start without it."""
    env = os.environ if environ is None else environ
    names = []
    for item in (env.get(EXTERNAL_HARNESSES_ENV) or "").split(os.pathsep):
        if item.strip():
            names.append(register(load_manifest(item.strip()), registry).name)
    return names


# ── The record ────────────────────────────────────────────────────────────────────


def _write_json(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _empty_half(folder: Path, *, model: str, wall_time_s: float, launched: bool,
                errors: list[str]) -> None:
    """The harness half of a record with no report: what is scored when the command
    left nothing, or left a record that does not validate."""
    _write_json(folder / "report.json", {
        "contract_version": CONTRACT_VERSION, "verdict": None, "source": "none",
        "parse_errors": errors[:20], "bugs": []})
    (folder / "events.jsonl").write_text("")
    usage: dict[str, Any] = {"contract_version": CONTRACT_VERSION, "model": model,
                             "input_tokens": 0, "output_tokens": 0,
                             "wall_time_s": wall_time_s, "steps": None,
                             "steps_source": "none"}
    if launched:
        usage.update(cost_usd=None, cost_source="unavailable")
    else:
        usage.update(cost_usd=0, cost_source="not_launched")
    _write_json(folder / "usage.json", usage)


def _bench_usage(folder: Path, *, model: str, wall_time_s: float, steps: int | None) -> None:
    """Set the three `usage.json` fields the bench owns: the model of record, the wall
    time and, when the bench's meter counted any, the steps."""
    path = folder / "usage.json"
    usage = _read_json(path)
    if not isinstance(usage, dict):
        return                     # left for the validator to report
    usage["model"] = model
    usage["wall_time_s"] = wall_time_s
    if isinstance(steps, int) and steps > 0:
        usage["steps"], usage["steps_source"] = steps, "bench_meter"
    elif usage.get("steps_source") == "bench_meter":
        # Only the bench's meter may claim to be the bench's meter.
        usage["steps_source"] = "harness" if isinstance(usage.get("steps"), int) else "none"
        if usage["steps_source"] == "none":
            usage["steps"] = None
    _write_json(path, usage)


def collect_record(folder: Path, *, workspace: Path, manifest: ExternalManifest,
                   episode: dict, device_facts: dict, model: str, wall_time_s: float,
                   steps: int | None, launched: bool) -> list[str]:
    """Build `folder` from what the command left in `workspace` and the bench's own
    documents, validate it, and return the problems the command's half had (empty =
    the record is the command's own). The folder always ends valid: a half that does
    not validate is moved to `folder/harness/` and replaced by an empty one."""
    from ..episode_record import validate_record

    folder = Path(folder)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    wall_time_s = round(max(0.0, float(wall_time_s or 0.0)), 3)
    left = [n for n in HARNESS_FILES if (Path(workspace) / n).is_file()] if launched else []
    for name in left:
        shutil.copy2(Path(workspace) / name, folder / name)
    if launched and (Path(workspace) / FILES_DIR).is_dir():
        shutil.copytree(Path(workspace) / FILES_DIR, folder / FILES_DIR, symlinks=True)
    _write_json(folder / "capabilities.json", manifest.capabilities())
    _write_json(folder / "episode.json", episode)
    _write_json(folder / "device_facts.json", device_facts)

    if not launched:
        _empty_half(folder, model=model, wall_time_s=wall_time_s, launched=False, errors=[])
        return []
    if "report.json" not in left:
        problems = ["the command left no report.json in its working folder"]
    else:
        _bench_usage(folder, model=model, wall_time_s=wall_time_s, steps=steps)
        problems = validate_record(folder)
    if problems:
        rejected = folder / REJECTED_DIR
        rejected.mkdir()
        for name in [*HARNESS_FILES, FILES_DIR]:
            if (folder / name).exists():
                shutil.move(str(folder / name), str(rejected / name))
        _empty_half(folder, model=model, wall_time_s=wall_time_s, launched=True,
                    errors=[f"episode record rejected: {p}" for p in problems])
        # The bench's own half must validate; anything left is the bench's bug.
        if bench := validate_record(folder):
            raise RuntimeError("the bench's half of an external record does not validate: "
                               + "; ".join(bench[:3]))
    return problems


def write_record(folder: Path, *, manifest: ExternalManifest, spec: dict, transcript: str,
                 episode_id: str, condition: str, package: str, model: str,
                 wall_time_s: float, steps: int | None, agent_launched: bool,
                 time_limit_s: float | None, brief_version: int | None = None,
                 corpus_version: str | None = None) -> list[str]:
    """`episode_record_writer.write_record` for an external harness: the gates at the
    manifest's levels, the bench's two files from `spec`, then `collect_record`. Returns
    the problems of the command's half (empty = valid as written)."""
    from .. import corpus
    from ..brief import BRIEF_VERSION
    from ..episode_record_writer import device_facts_doc, episode_doc
    from ..gates import run_gates

    if not isinstance(spec.get("gates"), dict):
        spec["gates"] = run_gates(transcript, spec, {"isolation": manifest.isolation,
                                                     "budget": manifest.budget})
    episode = episode_doc(
        spec, episode_id=episode_id, condition=condition, package=package,
        brief_version=brief_version if brief_version is not None else BRIEF_VERSION,
        corpus_version=corpus_version or corpus.corpus_version(),
        time_limit_s=time_limit_s, agent_launched=agent_launched)
    return collect_record(
        folder, workspace=Path(str(spec.get("workspace") or "")), manifest=manifest,
        episode=episode, device_facts=device_facts_doc(spec, agent_launched=agent_launched),
        model=model, wall_time_s=wall_time_s, steps=steps, launched=agent_launched)


# ── The verdict ───────────────────────────────────────────────────────────────────


def record_verdict(folder: Path, task) -> Any:
    """The journey verdict of an external episode: its record scored by
    `journey.score_record`, plus what `journey.journey_verdict` adds on the adapter side
    for a transcript harness, read from the record instead: device counts from the
    events, the contamination fields from the gates, and the cost block from
    `usage.json` (`pricing.record_usage_metrics`)."""
    from .. import journey, pricing
    from ..episode_record import load_record
    from ..gates import contamination_metrics

    record = load_record(folder)
    verdict = journey.score_record(record, task)
    events = list(record.events or [])
    actions = [e for e in events if e.get("type") == "action"]
    observations = [e for e in events if e.get("type") == "observation"]
    usage = record.usage or {}
    m = verdict.metrics
    m.update({
        "device_actions": len(actions),
        "device_tool_calls": sum(1 for e in actions if e.get("status") == "ok"),
        "observations": len(observations),
        "total_tool_calls": len(actions) + len(observations),
        "device_serial": (task.bug_spec or {}).get("device_serial"),
        "report_tool": {"calls": 0, "refused": 0, "used": False},
        **contamination_metrics((record.episode or {}).get("gates") or {}),
        **pricing.record_usage_metrics(usage),
        "harness_route": "external",
    })
    if m.get("steps") is None:
        # No step on the bench's meter: the harness's own count, else its action events.
        own = usage.get("steps")
        steps = own if isinstance(own, int) and own >= 0 else len(actions)
        m["steps"] = steps
        budget = m.get("step_budget")
        m["budget_used"] = round(steps / budget, 4) if budget and steps else None
    return verdict
