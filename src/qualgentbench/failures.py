"""Why an episode died, when it was not the agent's fault.

The CLIs retry transient 429s themselves; the harness only sees exhausted retries
as a dead episode. Without this, a rate-limited episode would score as a bad
agent — `infra_failure` means "zero device calls", which a mid-episode limit is not.
"""

from __future__ import annotations

import re

RATE_LIMITED = "rate_limited"

# Provider limit signals as they appear in claude-code stream-json and codex
# output. Matched case-insensitively. Amazon Bedrock throttles with a
# `ThrottlingException` (codex's amazon-bedrock-runtime provider prints the
# exception name) or, behind claude-code, an HTTP 429 "Too many tokens, please
# wait before trying again."; claude-code prints API failures as
# "API Error: 429 {...}"; Fireworks answers 429; Vertex AI (antigravity-cli) answers
# 429 with gRPC status RESOURCE_EXHAUSTED, "Resource has been exhausted".
_RATE_LIMIT_RE = re.compile(
    r"rate_limit_error|overloaded_error|rate limit (?:reached|exceeded)|"
    r"rate_limit_exceeded|too many requests|usage_limit_reached|"
    r"ThrottlingException|too many tokens,? please wait|"
    r"RESOURCE_EXHAUSTED|resource has been exhausted|"
    r"\bAPI Error:?\s*(?:429|529)\b|"
    r"\b(?:status|code)\W{0,3}(?:429|529)\b|\bHTTP/?\S* (?:429|529)\b|"
    r"\b(?:429|529) (?:Too Many Requests|Overloaded)",
    re.IGNORECASE,
)
# How long the provider asked us to wait: a Retry-After header or field as the
# CLIs echo it ("retry-after: 20", "retry_after_ms": 1500, "retryAfter": 3) or
# prose ("try again in 12s", "please retry after 30 seconds").
_RETRY_AFTER_RE = re.compile(
    r"retry[-_ ]?after(?P<ms>[-_ ]?ms)?[\"']?\W{0,4}(?P<n>\d+(?:\.\d+)?)\s*(?P<unit>ms|s|sec|secs|seconds?|m|min|minutes?)?\b"
    r"|(?:try again|retry) in (?P<n2>\d+(?:\.\d+)?)\s*(?P<unit2>ms|s|sec|secs|seconds?|m|min|minutes?)\b",
    re.IGNORECASE,
)
# A signal in the last few KB is how the episode ENDED, not a retried blip.
_TAIL_BYTES = 4096


def classify(transcript: str, exit_code: int, metrics: dict | None = None, *,
             rejected: bool = False) -> str | None:
    """`rate_limited` when the provider limit is what stopped the episode; None
    for everything else (a real QA result, or a failure already named by the
    scorer — env_failure, infra_failure, contaminated).

    `rejected=True` is the adapter saying it watched the provider refuse the request
    on the stream (see `credit.RateLimitWatcher`). That is first-hand and outranks the
    regex, which only catches limits the CLI happened to print in prose — claude-code
    reports a refusal as a structured `rate_limit_event` that matches none of these
    patterns, so without this an episode killed by the credit guard would score as a
    zero.
    """
    metrics = metrics or {}
    if rejected:
        return RATE_LIMITED
    if not transcript:
        return None
    tail_hit = bool(_RATE_LIMIT_RE.search(transcript[-_TAIL_BYTES:]))
    if tail_hit:
        return RATE_LIMITED
    died = exit_code != 0 or bool(metrics.get("env_failure")) or bool(metrics.get("infra_failure"))
    if died and _RATE_LIMIT_RE.search(transcript):
        return RATE_LIMITED
    return None


def retry_after_seconds(transcript: str) -> float | None:
    """The provider's Retry-After, in seconds, from the last one the transcript
    mentions (the limit that stopped the episode is at the end); None when it
    names none. The lab's controller holds the unit at least this long before it
    retries it (metrics `retry_after_s`)."""
    if not transcript:
        return None
    last = None
    for last in _RETRY_AFTER_RE.finditer(transcript):
        pass
    if last is None:
        return None
    n = float(last.group("n") or last.group("n2"))
    unit = (last.group("unit") or last.group("unit2") or "").lower()
    if last.group("ms") or unit == "ms":
        return n / 1000
    if unit.startswith("m"):
        return n * 60
    return n


# ── MCP session integrity (QUA-2806) ─────────────────────────────────────────
#
# `provenance.mcp_isolation` (QUA-2800) is the server's own record of every MCP client
# session that touched this episode's device while the agent ran, and whether each
# began with no state from an earlier one. `clean: false` on a server that keeps that
# record means the agent could have read another episode's action log, baselines or
# traces — the environment was not the one every other episode got, so the episode is
# EXCLUDED like an env_failure (never averaged in as a result). A DevLoop server that
# failed to answer is the same: `run` refuses one without the record, so a missing one
# mid-run is unverifiable. Another MCP server keeps no such record at all (`isolation:
# unavailable`); its episodes are FLAGGED (`mcp_isolation_unverified`), not excluded,
# or no board could ever run on one.
MCP_UNCLEAN = "mcp_unclean"
MCP_UNVERIFIED = "mcp_isolation_unverified"
_ISOLATED = "per_mcp_session"


def mcp_integrity(mcp_isolation: dict | None, server_name: str | None = None) -> dict:
    """The metrics an episode's `mcp_isolation` record adds: `{mcp_unclean: True}` to
    exclude it, `{mcp_isolation_unverified: True}` to flag it, `{}` when it is clean or
    there is no MCP server (None). `server_name` is the stamped `mcp_server.name`; for
    an episode recorded before the stamp, a record that reports `per_mcp_session` is
    the proof the server keeps one."""
    if not isinstance(mcp_isolation, dict) or mcp_isolation.get("clean") is not False:
        return {}
    keeps_record = (mcp_isolation.get("isolation") == _ISOLATED
                    or server_name == "devloop-mcp")
    return {MCP_UNCLEAN: True} if keeps_record else {MCP_UNVERIFIED: True}


def apply_mcp_integrity(metrics: dict, provenance: dict | None) -> dict:
    """Write `mcp_integrity` of `provenance` into `metrics` (in place, and returned).
    One reading for the live episode and for a rescore of a saved one."""
    prov = provenance or {}
    server = (prov.get("mcp_server") or {}).get("name") if isinstance(
        prov.get("mcp_server"), dict) else None
    metrics.update(mcp_integrity(prov.get("mcp_isolation"), server))
    return metrics


# The flags file did not hold (QUA-3827, from the QUA-3823 truth review): a seeded-site
# canary (`verify.canary`, `metrics.fault_fired`, `device_facts.json` `fired`) reported a
# defect that was NOT switched on for the episode (`bugs_present`, `episode.json`
# `active_defects`) — on a clean build, any canary at all. The app the agent tested was
# then not the build the corpus truth describes (with no flags file the shim turns every
# fault on), so a correct report of that defect would be scored a false report and the
# run's verdicts describe the wrong build. EXCLUDED like an env_failure. It is a bench
# fact, not a harness one, so it is not an adapter-side gate: both inputs are already in
# the episode record, and a record-only scorer derives it from them. Over the 2,811
# episodes of the 2026-12-10 regression set it fires on exactly two clean simpletimetracker
# episodes (ep-ef8bbb507634, ep-e21bf2cba421), both charged for reporting the crash.
FLAGS_BROKEN = "flags_broken"


def flag_integrity(metrics: dict) -> dict:
    """`{flags_broken: True, inactive_fired: [...]}` when a canary fired for a defect the
    episode did not switch on, else `{}`. Reads the verdict's own `fault_fired` and
    `bugs_present`; an episode whose canaries were never read (`fault_fired` None) is
    not judged."""
    fired = metrics.get("fault_fired")
    if not isinstance(fired, list):
        return {}
    active = {str(a) for a in metrics.get("bugs_present") or []}
    extra = sorted({str(f) for f in fired if f} - active)
    return {FLAGS_BROKEN: True, "inactive_fired": extra} if extra else {}


def apply_flag_integrity(metrics: dict) -> dict:
    """Write `flag_integrity` into `metrics` (in place, and returned). One reading for the
    live episode and for a rescore of a saved one."""
    metrics.update(flag_integrity(metrics))
    return metrics


def is_excluded(metrics: dict) -> bool:
    """The one predicate every board, summary and `show` shares: non-results leave
    the board; weak results stay on it."""
    return bool(metrics.get("env_failure") or metrics.get("infra_failure")
                or metrics.get("contaminated") or metrics.get(MCP_UNCLEAN)
                or metrics.get(FLAGS_BROKEN)
                or metrics.get("failure_class") == RATE_LIMITED)


def exclusion_reason(metrics: dict) -> str:
    if metrics.get("env_failure"):
        return "env_failure — killed before reporting"
    if metrics.get("infra_failure"):
        return "infra_failure — never reached the device"
    if metrics.get("contaminated"):
        reasons = metrics.get("contamination_reasons") or []
        # Name the mechanism, because they are not the same failure: most void kinds
        # mean the agent READ the answer key, but a rooted adbd or a server bypass mean
        # it went AROUND the meter — the episode ran unmetered, whether or not it then
        # read anything (QUA-2814).
        if "adbd_rooted" in reasons:
            return "contaminated — adbd ended the episode rooted (a privilege change got past the meter)"
        if "adb_server_bypass" in reasons:
            return "contaminated — adb was pointed at a server around the meter (the episode ran unmetered)"
        if "qualgent_api_bypass" in reasons:
            return ("contaminated — the QualGent API was called around QualGent-MCP "
                    "(the case skipped the creation surface)")
        return "contaminated — reached the answer key"
    if metrics.get(MCP_UNCLEAN):
        return "mcp_unclean — an MCP server session did not start from clean state"
    if metrics.get(FLAGS_BROKEN):
        return ("flags_broken — a defect that was not switched on fired "
                f"({', '.join(metrics.get('inactive_fired') or [])}); the build was not the one scored")
    if metrics.get("failure_class") == RATE_LIMITED:
        return "rate_limited — provider limit stopped the episode"
    return ""
