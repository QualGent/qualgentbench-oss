"""RunResult and VerifierResult models — written to result.json after each trial."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_serializer


def relative_artifact_dir(runs_dir: Path | str | None,
                          artifact_dir: Path | str | None) -> str:
    """``artifact_dir`` as it is stored in result.json: relative to the runs dir.

    An absolute path is only true on the machine that produced it, so a runs tree
    copied anywhere else reads as a pile of dead paths. Relative survives the move.
    Falls back to the absolute path when the episode dir is not under ``runs_dir``
    (or ``runs_dir`` is unknown) — ``resolve_artifact_dir`` accepts both.
    """
    if not artifact_dir:
        return ""
    p = Path(artifact_dir)
    if runs_dir is None:
        return str(p)
    try:
        return str(p.resolve().relative_to(Path(runs_dir).resolve()))
    except (ValueError, OSError):
        return str(p)


def resolve_artifact_dir(runs_dir: Path | str,
                         result: "RunResult | str | Path | None") -> Path | None:
    """The episode dir on THIS machine, from a result written anywhere.

    Accepts a RunResult or a raw ``artifact_dir`` value. Relative is the current
    form and is joined onto ``runs_dir``; an absolute path is a legacy result.json
    (written before paths went relative) and is returned as-is. ``None`` when the
    result carries no artifact dir at all.
    """
    raw = result if isinstance(result, (str, Path)) else getattr(result, "artifact_dir", None)
    if not raw:
        return None
    p = Path(raw)
    return p if p.is_absolute() else Path(runs_dir) / p


#: The env var naming the class of device an episode runs on: the emulator image and
#: the host that runs it, as one short name (`<host>-<abi>-api<level>-<image>`).
#: Episodes on different classes are different measurements: the corpus truth was
#: derived on one class, and the ABI, the image and the host's timing all move
#: verdicts. Recorded as `provenance.device_class` on every result.json.
DEVICE_CLASS_ENV = "QGB_DEVICE_CLASS"
#: The class the corpus truth was derived on: an arm64 Android 35 `google_apis`
#: emulator on a Mac. An unset `QGB_DEVICE_CLASS` means this class, and a result.json
#: written before the stamp is read as this class, so the comparable set
#: (`view._set_key`) of every earlier run stays what it was.
LEGACY_DEVICE_CLASS = "mac-arm64-api35-gapis"
#: A class name: lowercase letters, digits, `-` and `_`, at most 64 characters, starting
#: and ending with a letter or digit. It becomes part of the set key, which names
#: pages and folders, so nothing else is accepted.
_DEVICE_CLASS_RE = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?")


def is_device_class(value: object) -> bool:
    """Whether `value` is a well-formed device class name (`_DEVICE_CLASS_RE`)."""
    return isinstance(value, str) and _DEVICE_CLASS_RE.fullmatch(value) is not None


def device_class() -> str:
    """The device class this process's episodes run on: `QGB_DEVICE_CLASS`, or
    `LEGACY_DEVICE_CLASS` when it is unset or empty. Read per call, like the clock
    pin. A malformed value is refused loudly (ValueError) rather than recorded."""
    raw = (os.environ.get(DEVICE_CLASS_ENV) or "").strip()
    if not raw:
        return LEGACY_DEVICE_CLASS
    if not is_device_class(raw):
        raise ValueError(
            f"{DEVICE_CLASS_ENV}={raw!r}: expected a device class name of lowercase "
            f"letters, digits, '-' and '_' (at most 64 characters, starting and ending "
            f"with a letter or digit), like {LEGACY_DEVICE_CLASS!r}")
    return raw


def device_class_of(provenance: Mapping[str, Any] | None) -> str:
    """The class an episode ran on, as its result.json's provenance records it;
    `LEGACY_DEVICE_CLASS` for a result written before the stamp (no `device_class`)."""
    value = (provenance or {}).get("device_class")
    return str(value) if value else LEGACY_DEVICE_CLASS


class VerifierResult(BaseModel):
    passed: bool
    score: float = Field(ge=0.0, le=1.0)           # raw: fraction of criteria passed
    weighted_score: float = Field(default=0.0, ge=0.0, le=1.0)  # oracle-weighted leaderboard score
    criteria: dict[str, bool] = Field(default_factory=dict)
    failure_reason: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)


#: The `RunResult` fields an in-place rescore writes; omitted from the dump while None.
RESCORE_TRACE_KEYS = ("rescored_from", "rescored_with", "rescored_at")
#: Fields omitted from the dump while None, so a result.json written without them
#: (an older run, the native agent) keeps its exact shape.
_OPTIONAL_KEYS = (*RESCORE_TRACE_KEYS, "provider", "restamped_from")


class RunResult(BaseModel):
    task_id: str
    task_version: str
    task_type: str
    agent: str
    model: str
    condition: str
    trial: int
    passed: bool
    # The model provider the episode ran against (QUA-3502): openai | anthropic |
    # fireworks | bedrock, beside `model` (the model of record). None (and then absent
    # from the dump) for the native agent and for results written before it existed.
    provider: str | None = None
    score: float
    weighted_score: float = 0.0
    started_at: str
    ended_at: str
    wall_time_sec: float
    exit_code: int
    criteria: dict[str, bool] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    failure_reason: str | None = None
    # Episode dir RELATIVE to the runs dir (`<task_id>/<episode>`), so a runs tree
    # stays readable after it is copied to another machine. Results written before
    # that change hold an absolute path; read it through `resolve_artifact_dir`,
    # never `Path(...)` directly.
    artifact_dir: str = ""
    # One `run` invocation; lets `show --run` scope a board to a single sweep
    # instead of blending every sweep in runs/.
    run_id: str = ""
    # Where and how the episode ran (device, lane, attempt, image digest...).
    # A parallel board is only auditable with this beside every score.
    provenance: dict[str, Any] = Field(default_factory=dict)
    # The in-place rescore trace (QUA-2927), set only by `rescore.rescore` when it
    # rewrites this result.json: the verdict fields it replaced (`rescored_from`), the
    # scorer and corpus that produced the current ones (`rescored_with`:
    # {scorer_version, corpus_version, heldout_version, scoring_release, rules_release};
    # the releases since QUA-3834) and when (`rescored_at`, UTC).
    # All three None on a verdict written at run time, and then left out of the dump,
    # so a run-time result.json (and every summary that embeds one) is unchanged.
    rescored_from: dict[str, Any] | None = None
    rescored_with: dict[str, Any] | None = None
    rescored_at: str | None = None
    # A re-label (QUA-3553, `relabel.relabel_run`): this episode is a COPY of one that ran
    # in another run and was recorded under another corpus; a scoring-only change let it
    # be rescored and re-stamped with the current corpus and held-out versions. Holds the
    # original run id, its recorded versions and scorer. None (and absent from the dump)
    # on every episode that was not re-labelled.
    restamped_from: dict[str, Any] | None = None

    @model_serializer(mode="wrap")
    def _drop_unset_rescore_trace(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        for k in _OPTIONAL_KEYS:
            if data.get(k) is None:
                data.pop(k, None)
        return data

    @classmethod
    def build(
        cls,
        *,
        task_id: str,
        task_version: str,
        task_type: str,
        agent: str,
        model: str,
        condition: str,
        trial: int,
        started_at: datetime,
        ended_at: datetime,
        exit_code: int,
        verifier: VerifierResult,
        artifact_dir: Path,
        # When given, `artifact_dir` is stored relative to it (see
        # `relative_artifact_dir`). Omitted only by callers with no runs dir —
        # those keep the legacy absolute form.
        runs_dir: Path | str | None = None,
        run_id: str = "",
        provenance: dict[str, Any] | None = None,
        provider: str | None = None,
    ) -> "RunResult":
        return cls(
            run_id=run_id,
            provider=provider,
            provenance=dict(provenance or {}),
            task_id=task_id,
            task_version=task_version,
            task_type=task_type,
            agent=agent,
            model=model,
            condition=condition,
            trial=trial,
            passed=verifier.passed,
            score=verifier.score,
            weighted_score=verifier.weighted_score,
            started_at=started_at.isoformat(),
            ended_at=ended_at.isoformat(),
            wall_time_sec=(ended_at - started_at).total_seconds(),
            exit_code=exit_code,
            criteria=verifier.criteria,
            metrics=verifier.metrics,
            failure_reason=verifier.failure_reason,
            artifact_dir=relative_artifact_dir(runs_dir, artifact_dir),
        )

    def write(self, path: Path) -> None:
        path.write_text(self.model_dump_json(indent=2))

    def ctrf(self) -> dict[str, Any]:
        """CTRF-compatible output for tooling integration."""
        status = "passed" if self.passed else "failed"
        return {
            "results": {
                "tool": {"name": "qualgent-bench", "version": "0.1.0"},
                "summary": {
                    "tests": 1,
                    "passed": 1 if self.passed else 0,
                    "failed": 0 if self.passed else 1,
                    "skipped": 0,
                    "pending": 0,
                    "other": 0,
                    "start": self.started_at,
                    "stop": self.ended_at,
                },
                "tests": [
                    {
                        "name": self.task_id,
                        "status": status,
                        "duration": int(self.wall_time_sec * 1000),
                    }
                ],
            }
        }

    def write_ctrf(self, path: Path) -> None:
        path.write_text(json.dumps(self.ctrf(), indent=2))
