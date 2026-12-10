"""The adapter-side gates (QUA-3827; docs/episode-record.md, `episode.json` `gates`).

Two checks depend on the harness by nature, so they run BEFORE scoring and leave one
field each in the episode record; the scorer reads those fields and never the harness's
raw output (plan section 3.3):

- `contamination`: the contamination scan (`contamination.scan`) over the harness's raw
  transcript. `clean` (no hard hit), `contaminated` (a hard hit: the episode is
  excluded), or `not_checkable` when the adapter does not declare `isolation:
  enforced` (nothing the bench controls stands between that harness and the answer key,
  and its raw output is not one the scan reads).
- `budget`: the step budget. The adapter enforces it (the pre-tool hook in
  `adapters/budget_hook.py` stops the harness at the cap and drops the `truncated`
  sentinel); the gate records the outcome: `exceeded` when the bench stopped the harness
  at the cap, `within` otherwise, `not_enforced` when the adapter declares `budget:
  wall_clock_only`.

The levels come from the adapter's manifest (`capabilities.json`). The gate result is one
dict, the `gates` object of `episode.json`; the scan's hits ride in its `extensions` for
people (the verdict reads only the two enums, and copies the hits into result.json's
metrics unchanged, as it always printed them).

Callers: `episode_runner.run_episode` runs the gates after the agent exited and before
the record and the verdict; `rescore.saved_spec` runs them for a saved episode (carrying
over the hard hits a rescore cannot re-check, `rescore.PRESERVED_CONTAMINATION`). Each
stores the result in `bug_spec["gates"]`, which the record writer and the verdict read.
"""

from __future__ import annotations

from .contamination import Contamination, scan

CLEAN = "clean"
CONTAMINATED = "contaminated"
NOT_CHECKABLE = "not_checkable"

WITHIN = "within"
EXCEEDED = "exceeded"
NOT_ENFORCED = "not_enforced"

#: The capability levels a gate needs, for a harness with no manifest (an adapter added
#: before the manifests, or a test's stub): what every adapter in this repository
#: declares, and how every episode was gated before the levels existed.
DEFAULT_LEVELS = {"isolation": "enforced", "budget": "enforced"}


def levels_for(agent: str | None) -> dict:
    """`isolation` and `budget` as the adapter named `agent` declares them in its
    manifest; `DEFAULT_LEVELS` for an unknown name or an adapter without one."""
    from .adapters import REGISTRY
    manifest = getattr(REGISTRY.get(agent or ""), "manifest", None)
    if manifest is None:
        return dict(DEFAULT_LEVELS)
    return {"isolation": manifest.isolation, "budget": manifest.budget}


def contamination_gate(transcript: str, spec: dict, *, isolation: str = "enforced",
                       carried_hits: list[dict] | tuple = ()
                       ) -> tuple[str, Contamination | None]:
    """The contamination gate's result and the scan behind it (None when not checkable).

    `carried_hits` are hard hits recorded earlier that the scan cannot find again (a
    saved episode's `flag_nonce`: the nonce is never persisted); they are appended after
    the scan's own hits, as `rescore.merge_metrics` appends them."""
    if isolation != "enforced":
        return NOT_CHECKABLE, None
    from .transcript import TranscriptParser
    report = scan(TranscriptParser(transcript or ""), spec.get("workspace"),
                  devloop_roots=spec.get("devloop_roots"),
                  nonce=spec.get("flag_nonce"),
                  adbd_at_end=spec.get("adbd_at_end"))
    for hit in carried_hits:
        if isinstance(hit, dict) and hit not in report.hard:
            report.hard.append(hit)
    report.contaminated = bool(report.hard)
    return (CONTAMINATED if report.contaminated else CLEAN), report


def budget_gate(spec: dict, *, budget: str = "enforced") -> str:
    """The step budget's outcome. Under `enforced` the adapter's hook is what stops the
    harness at the cap, so the bench's `truncated` stop IS the budget being exceeded."""
    if budget != "enforced":
        return NOT_ENFORCED
    return EXCEEDED if spec.get("truncated") else WITHIN


def run_gates(transcript: str, spec: dict, levels: dict | None = None, *,
              carried_hits: list[dict] | tuple = ()) -> dict:
    """Both gates, as the `gates` object of `episode.json` (schema-valid), with the scan's
    metrics under `extensions.contamination`. `levels` is `levels_for(agent)`; None
    means `DEFAULT_LEVELS`."""
    levels = {**DEFAULT_LEVELS, **(levels or {})}
    contamination, report = contamination_gate(
        transcript, spec, isolation=levels["isolation"], carried_hits=carried_hits)
    return {
        "contamination": contamination,
        "budget": budget_gate(spec, budget=levels["budget"]),
        "extensions": {"contamination": (report or Contamination()).as_metrics()},
    }


def record_gates(gates: dict | None) -> dict:
    """The `gates` object exactly as `episode.json` carries it: the two results, null
    when a gate did not run, and the extensions when there are any."""
    gates = gates if isinstance(gates, dict) else {}
    out: dict = {"contamination": gates.get("contamination"), "budget": gates.get("budget")}
    if isinstance(gates.get("extensions"), dict):
        out["extensions"] = gates["extensions"]
    return out


def contamination_metrics(gates: dict) -> dict:
    """The contamination fields of a verdict's metrics, from a gate result: the four keys
    `Contamination.as_metrics` writes, with `contaminated` decided by the gate's own
    result alone (a `not_checkable` episode is not contaminated; it is checked by
    nothing, which `capabilities.json` says)."""
    detail = (gates.get("extensions") or {}).get("contamination") or {}
    contaminated = gates.get("contamination") == CONTAMINATED
    return {
        "contaminated": contaminated,
        "contamination_reasons": list(detail.get("contamination_reasons") or [])
        if contaminated else [],
        "contamination_hits": list(detail.get("contamination_hits") or [])
        if contaminated else [],
        "out_of_workspace": list(detail.get("out_of_workspace") or []),
    }
