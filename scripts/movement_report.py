#!/usr/bin/env python3
"""The movement report (QUA-3835, plan step V4): old and new board rates and ranks on the
regression set, and every verdict that moved, step by step.

Input is only records files: the regression set's manifest (who ran each episode) and an
ordered list of regression-record files (`regression_set.py baseline` / `diff --out`), one
per scorer step, oldest first. Nothing is rescored and no model is called. The report

* builds the journey board (`journey.summary`, the function `show` and the viewer use) from
  the first and the last file, and prints each row's false-alarm rate, catch rate and rank
  in both, with the Wilson intervals the board prints;
* lists every episode whose board-relevant verdict (`BOARD_FIELDS`) moved, at the step
  where it moved, and every other verdict field that moved (diagnostic only);
* explains every rank change by the moved episodes of the rows involved;
* with `--adjudicator-cache FILE`, adds the rules-plus-adjudicator column for the last
  file from saved answers only (`adjudicator.decide` without a client). Rules only stays
  the ranking key.

Held-out episodes are counted and listed by episode id only: their case and their field
values are printed only with `--show-heldout` (a curator's own terminal; never paste that
output into this repository). Board rows carry no app or case, so they are always shown.

Usage (from the repository root; QGB_HELDOUT_DIR only for --adjudicator-cache):

    VIRTUAL_ENV= uv run python scripts/regression_set.py movement <set> \\
        --step truth=<records> --step normaliser=<records> ... [--adjudicator-cache FILE]

The set's own `baseline.jsonl` is always the first step ("baseline").
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from qualgentbench import journey, rates
from qualgentbench.failures import is_excluded
from qualgentbench.rescore import REGRESSION_IGNORED, regression_diff

#: The verdict fields a board number reads. A change in any of them is a verdict move;
#: a change anywhere else is diagnostic only.
BOARD_FIELDS = ("excluded", "version", "bugs_present", "bugs_found", "false_reports",
                "completed", "known_behaviour_reports", "consequence_reports")
#: Stamps that differ between steps by construction and are never a move.
STAMP_FIELDS = tuple(REGRESSION_IGNORED) + ("metrics.adjudicated",)
HELDOUT_REDACTED = "<held-out>"


# ── loading ────────────────────────────────────────────────────────────────────

def load_jsonl(path: Path) -> dict[str, dict]:
    out = {}
    for line in Path(path).read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            out[r["episode_id"]] = r
    return out


def metrics_of(record: dict | None) -> dict | None:
    """The verdict metrics of a rescored record, or None (no-case, crash, absent)."""
    if not record or record.get("status") != "rescored":
        return None
    return (record.get("verdict") or {}).get("metrics") or {}


def board_state(m: dict | None) -> dict[str, Any] | None:
    """The board-relevant part of one verdict (`BOARD_FIELDS`)."""
    if m is None:
        return None
    return {"excluded": is_excluded(m), "version": m.get("version"),
            "bugs_present": sorted(m.get("bugs_present") or []),
            "bugs_found": sorted(m.get("bugs_found") or []),
            "false_reports": m.get("false_reports") or 0,
            "completed": m.get("completed"),
            "known_behaviour_reports": m.get("known_behaviour_reports") or 0,
            "consequence_reports": m.get("consequence_reports") or 0}


def as_result(row: dict, m: dict) -> SimpleNamespace:
    """A saved episode as the board reads a result: identity from the manifest, verdict
    metrics from the record. No wall time is in a record, so min/ep stays empty."""
    return SimpleNamespace(agent=row.get("harness"), model=row.get("model"),
                           condition=row.get("condition"),
                           task_type=row.get("task_type") or journey.TASK_TYPE,
                           task_id=row.get("task_id"), metrics=m,
                           provenance={"brief_version": row.get("brief_version")},
                           wall_time_sec=None)


# ── the board ──────────────────────────────────────────────────────────────────

def row_id(row: dict) -> tuple:
    return (row.get("agent"), row.get("model"), row.get("condition"), bool(row.get("heldout")))


def board(manifest: dict[str, dict], records: dict[str, dict],
          metrics_override: dict[str, dict] | None = None) -> dict[tuple, dict]:
    """`journey.summary` over the records, keyed by row id, each row with its `rank` in
    its block (public or held-out), 1 = best."""
    results = []
    for eid, row in manifest.items():
        m = (metrics_override or {}).get(eid) or metrics_of(records.get(eid))
        if m is not None:
            results.append(as_result(row, m))
    rows = journey.summary(results)
    out: dict[tuple, dict] = {}
    for block in journey.split_heldout(rows):
        for i, r in enumerate(block, 1):
            out[row_id(r)] = {**r, "rank": i}
        # The order the rules-plus-adjudicator rates would give (shown, never the key):
        # the board's own ranking key over the adjudicated false alarm and catch.
        if any(r.get("adjudicated") for r in block):
            def adj_key(r):
                a = r.get("adjudicated") or {}
                return journey.ranking_key({**r, "false_alarm_rate": a.get("false_alarm_rate",
                                            r.get("false_alarm_rate")),
                                            "catch_rate": a.get("catch_rate", r.get("catch_rate"))})
            for i, r in enumerate(sorted(block, key=adj_key), 1):
                out[row_id(r)]["rank_adjudicated"] = i
    return out


def _rate(row: dict | None, prefix: str) -> dict[str, Any] | None:
    if row is None or row.get(f"{prefix}_rate") is None:
        return None
    return {"k": row[f"{prefix}_k"], "n": row[f"{prefix}_n"], "p": row[f"{prefix}_rate"],
            "ci": row[f"{prefix}_ci"]}


def _outside(old: dict | None, new: dict | None) -> bool:
    """The new point estimate lies outside the old row's 95% interval."""
    if not old or not new:
        return False
    lo, hi = old["ci"]
    return not (lo <= new["p"] <= hi)


def compare_boards(old: dict[tuple, dict], new: dict[tuple, dict]) -> list[dict]:
    """One line per board row present on either side, in the new board's order."""
    def order(k):
        r = new.get(k) or old.get(k)
        return (bool(r.get("heldout")), (new.get(k) or {}).get("rank") or 10**6,
                (old.get(k) or {}).get("rank") or 10**6)
    out = []
    for k in sorted(set(old) | set(new), key=order):
        o, n = old.get(k), new.get(k)
        line = {"row": k, "heldout": k[3],
                "episodes_old": (o or {}).get("episodes", 0),
                "episodes_new": (n or {}).get("episodes", 0),
                "excluded_old": (o or {}).get("excluded_episodes", 0),
                "excluded_new": (n or {}).get("excluded_episodes", 0),
                "rank_old": (o or {}).get("rank"), "rank_new": (n or {}).get("rank")}
        for prefix in ("false_alarm", "catch"):
            ro, rn = _rate(o, prefix), _rate(n, prefix)
            line[f"{prefix}_old"], line[f"{prefix}_new"] = ro, rn
            line[f"{prefix}_outside_ci"] = _outside(ro, rn)
        adj = (n or {}).get("adjudicated")
        if adj:
            line["adjudicated"] = {
                "false_alarm": _rate(adj, "false_alarm"), "catch": _rate(adj, "catch"),
                "questions": adj.get("questions", 0), "undecided": adj.get("undecided", 0),
                "split": adj.get("split", 0), "episodes_without": adj.get("episodes_without", 0),
                "rank": (n or {}).get("rank_adjudicated")}
        out.append(line)
    return out


# ── verdict moves ──────────────────────────────────────────────────────────────

@dataclass
class Move:
    episode_id: str
    step: str                     # the step whose file first shows the new value
    row: tuple
    case: str
    heldout: bool
    fields: dict[str, tuple] = field(default_factory=dict)       # board fields
    diagnostic: list[tuple] = field(default_factory=list)        # (path, old, new)


def _flat_diff(a: dict | None, b: dict | None) -> list[tuple]:
    if a is None or b is None:
        return [] if a is b else [("status", "<absent>" if a is None else "rescored",
                                   "<absent>" if b is None else "rescored")]
    return regression_diff(a, b, STAMP_FIELDS)


def _is_board_path(path: str) -> bool:
    leaf = path.split(".", 2)[-1] if path.startswith("verdict.metrics.") else ""
    leaf = leaf.split("[", 1)[0].split(".", 1)[0]
    return leaf in BOARD_FIELDS or leaf in ("env_failure", "infra_failure", "contaminated",
                                            "mcp_unclean", "flags_broken", "failure_class")


def verdict_moves(manifest: dict[str, dict], steps: list[tuple[str, dict[str, dict]]]
                  ) -> list[Move]:
    """Every (episode, step) where the episode's verdict differs from the previous step's,
    split into board fields and diagnostic-only fields."""
    out: list[Move] = []
    for i in range(1, len(steps)):
        name, cur = steps[i]
        _, prev = steps[i - 1]
        for eid in sorted(set(prev) | set(cur)):
            a, b = prev.get(eid), cur.get(eid)
            diffs = _flat_diff(a, b)
            if not diffs:
                continue
            row = manifest.get(eid, {})
            sa, sb = board_state(metrics_of(a)), board_state(metrics_of(b))
            fields = ({k: (sa.get(k), sb.get(k)) for k in BOARD_FIELDS if sa.get(k) != sb.get(k)}
                      if sa is not None and sb is not None else
                      ({"status": (sa is not None, sb is not None)} if sa != sb else {}))
            diag = [d for d in diffs if not _is_board_path(d[0])]
            if not fields and not diag:
                continue
            out.append(Move(eid, name, (row.get("harness"), _model(row), row.get("condition"),
                                        bool(row.get("heldout"))),
                            str(row.get("task_id") or ""), bool(row.get("heldout")),
                            fields, diag))
    return out


def _model(row: dict) -> str:
    from qualgentbench.leaderboard import clean_model_name
    return clean_model_name(row.get("model"))


def classify(move: Move) -> str:
    """A short, mechanical name for what a board move did (cause comes from the step)."""
    f = move.fields
    if not f:
        return "diagnostic only"
    if "status" in f:
        return "rescore status changed"
    if "excluded" in f:
        return "newly excluded" if f["excluded"][1] else "no longer excluded"
    parts = []
    if "bugs_found" in f:
        o, n = f["bugs_found"]
        parts.append("catch gained" if len(n) > len(o) else "catch lost")
    if "false_reports" in f:
        o, n = f["false_reports"]
        parts.append("false report cleared" if n < o else "false report added")
    if "completed" in f:
        parts.append(f"completion {f['completed'][0]} -> {f['completed'][1]}")
    if "known_behaviour_reports" in f and "false_reports" in f:
        parts.append("now a known behaviour")
    if "consequence_reports" in f and not parts:
        parts.append("consequence becomes a match (no rate effect)" if f["consequence_reports"][1]
                     < f["consequence_reports"][0] else "report becomes a consequence")
    return "; ".join(parts) or "other board field"


def rank_explanations(compare: list[dict], moves: list[Move]) -> list[dict]:
    """For every row whose rank changed: its own moved episodes and, for each row it
    crossed, that row's moved episodes. A rank change with no move on either side would
    be unexplained (`explained` False)."""
    board_moves: dict[tuple, list[Move]] = {}
    for mv in moves:
        if mv.fields:
            board_moves.setdefault(mv.row, []).append(mv)
    by_row = {c["row"]: c for c in compare}
    out = []
    for c in compare:
        ro, rn = c["rank_old"], c["rank_new"]
        if ro is None or rn is None or ro == rn:
            continue
        crossed = [k for k, d in by_row.items()
                   if k != c["row"] and d["heldout"] == c["heldout"]
                   and d["rank_old"] is not None and d["rank_new"] is not None
                   and (d["rank_old"] < ro) != (d["rank_new"] < rn)]
        own = board_moves.get(c["row"], [])
        other = {k: board_moves.get(k, []) for k in crossed}
        out.append({"row": c["row"], "rank_old": ro, "rank_new": rn, "own_moves": own,
                    "crossed": other,
                    "explained": bool(own) or any(bool(v) for v in other.values())})
    return out


# ── the adjudicated column ─────────────────────────────────────────────────────

def adjudicated_metrics(manifest: dict[str, dict], records: dict[str, dict],
                        cache_path: Path) -> tuple[dict[str, dict], dict[str, int]]:
    """Each episode's metrics with `metrics["adjudicated"]` from the saved answers in
    `cache_path` (no model call), and coverage counts."""
    from qualgentbench import adjudicator
    from qualgentbench.rescore import journey_tasks_by_id
    tasks = journey_tasks_by_id()
    cache = adjudicator.Cache.load(cache_path, adjudicator.pin())
    stats = adjudicator.Stats()
    cov = {"episodes_asked": 0, "no_case": 0}
    out: dict[str, dict] = {}
    for eid, row in manifest.items():
        m = metrics_of(records.get(eid))
        if m is None or "reports" not in m:
            continue
        spec = adjudicator.journey_spec(m, row.get("task_id"), tasks)
        if spec is None:
            cov["no_case"] += 1
            continue
        decisions = [(i, q, adjudicator.decide(q, cache, None, stats=stats))
                     for i, q in adjudicator.journey_questions(m, spec)]
        if decisions:
            cov["episodes_asked"] += 1
        out[eid] = {**m, "adjudicated": adjudicator.adjudicated_block(m, decisions, cache.pin)}
    cov.update({"questions": stats.questions, "answered": stats.cached,
                "unanswered": stats.missing, "pin_sha256": adjudicator.pin_sha256()[:12],
                "model": adjudicator.pin()["model"]})
    return out, cov


# ── rendering ──────────────────────────────────────────────────────────────────

def _fmt(r: dict | None) -> str:
    return rates.fmt_pct_ci(r["p"], r["ci"], r["k"], r["n"]) if r else "—"


def _row_name(k: tuple) -> str:
    return f"{k[0]} / {k[1]} / {k[2]}"


def _case(mv: Move, show_heldout: bool) -> str:
    return mv.case if (show_heldout or not mv.heldout) else HELDOUT_REDACTED


def _val(v: Any, heldout: bool, show_heldout: bool, n: int = 90) -> str:
    if heldout and not show_heldout:
        return "…"
    s = json.dumps(v, sort_keys=True) if not isinstance(v, str) else repr(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def render(compare: list[dict], moves: list[Move], ranks: list[dict], steps: list[str],
           totals: dict[str, Any], adj_cov: dict[str, Any] | None = None,
           show_heldout: bool = False) -> str:
    L: list[str] = []
    L.append("# Movement report")
    L.append("")
    L.append(f"Steps, oldest first: {' -> '.join(steps)}. Old = `{steps[0]}`, new = `{steps[-1]}`.")
    L.append(f"Episodes: {totals['episodes']} in the manifest; rescored old {totals['old_rescored']}, "
             f"new {totals['new_rescored']}.")
    board_mv = [m for m in moves if m.fields]
    diag_mv = [m for m in moves if not m.fields]
    L.append(f"Verdict moves (board fields): {len(board_mv)} episode-steps; diagnostic-only: "
             f"{len(diag_mv)} episode-steps.")
    n_rank = sum(1 for c in compare if c["rank_old"] and c["rank_new"] and c["rank_old"] != c["rank_new"])
    n_out = sum(1 for c in compare if c["false_alarm_outside_ci"] or c["catch_outside_ci"])
    L.append(f"Rank changes: {n_rank}. Rows whose new rate lies outside the old 95% interval: {n_out}.")
    L.append("")
    L.append("## Board rows, old and new (rules only; the ranking key)")
    L.append("")
    L.append("Ranks are within a block (public, held-out). `*` = the new rate lies outside "
             "the old row's 95% Wilson interval.")
    for heldout in (False, True):
        lines = [c for c in compare if c["heldout"] == heldout]
        if not lines:
            continue
        L.append("")
        L.append(f"### {'Held-out' if heldout else 'Public'} block")
        L.append("")
        L.append("| Row (harness / model / condition) | Episodes old/new (excl.) | False alarm old | "
                 "False alarm new | Catch old | Catch new | Rank old -> new |")
        L.append("|---|---|---|---|---|---|---|")
        for c in lines:
            fa_star = " *" if c["false_alarm_outside_ci"] else ""
            ca_star = " *" if c["catch_outside_ci"] else ""
            rank = f"{c['rank_old'] or '—'} -> {c['rank_new'] or '—'}"
            if c["rank_old"] and c["rank_new"] and c["rank_old"] != c["rank_new"]:
                rank = f"**{rank}**"
            L.append(f"| {_row_name(c['row'])} | {c['episodes_old']}/{c['episodes_new']} "
                     f"({c['excluded_old']}/{c['excluded_new']}) | {_fmt(c['false_alarm_old'])} | "
                     f"{_fmt(c['false_alarm_new'])}{fa_star} | {_fmt(c['catch_old'])} | "
                     f"{_fmt(c['catch_new'])}{ca_star} | {rank} |")
    if adj_cov is not None:
        L.append("")
        L.append("## Rules only beside rules plus adjudicator (new side)")
        L.append("")
        L.append(f"Adjudicator `{adj_cov['model']}` (pin {adj_cov['pin_sha256']}), saved answers "
                 f"only: {adj_cov['questions']} questions over {adj_cov['episodes_asked']} episodes, "
                 f"{adj_cov['answered']} answered from the cache, {adj_cov['unanswered']} not answered. "
                 "Rules only stays the ranking key.")
        L.append("")
        L.append("| Row | False alarm rules | False alarm + adj. | Catch rules | Catch + adj. | "
                 "Questions (split) | Rank rules / + adj. |")
        L.append("|---|---|---|---|---|---|---|")
        for c in compare:
            a = c.get("adjudicated")
            if not a:
                continue
            L.append(f"| {_row_name(c['row'])}{' (held-out)' if c['heldout'] else ''} | "
                     f"{_fmt(c['false_alarm_new'])} | {_fmt(a['false_alarm'])} | "
                     f"{_fmt(c['catch_new'])} | {_fmt(a['catch'])} | {a['questions']} ({a['split']}) | "
                     f"{c['rank_new']} / {a['rank']}{'' if a['rank'] == c['rank_new'] else ' (differs)'} |")
    L.append("")
    L.append("## Rank changes and what explains them")
    L.append("")
    if not ranks:
        L.append("No row changed rank.")
    for r in ranks:
        L.append(f"- {_row_name(r['row'])}: {r['rank_old']} -> {r['rank_new']}"
                 f"{'' if r['explained'] else ' (NOT explained by a listed move)'}")
        for mv in r["own_moves"]:
            L.append(f"  - own: {mv.episode_id} {_case(mv, show_heldout)} [{mv.step}] {classify(mv)}")
        moved = [k for k, mvs in r["crossed"].items() if mvs]
        still = [k for k, mvs in r["crossed"].items() if not mvs]
        for k in moved:
            L.append(f"  - crossed {_row_name(k)}, which has {len(r['crossed'][k])} move(s) "
                     "listed under its own row or step")
        if still:
            L.append(f"  - crossed {len(still)} row(s) with no move of their own (they shifted "
                     "because a moved row passed them): " + "; ".join(_row_name(k) for k in still))
    L.append("")
    L.append("## Verdict moves by step")
    for step in steps[1:]:
        smv = [m for m in moves if m.step == step]
        b, d = [m for m in smv if m.fields], [m for m in smv if not m.fields]
        L.append("")
        L.append(f"### {step}: {len(b)} board moves, {len(d)} diagnostic-only")
        if b:
            L.append("")
            L.append("| Episode | Case~build | Row | What moved | Fields (old -> new) |")
            L.append("|---|---|---|---|---|")
            for m in b:
                flds = "; ".join(f"{k} {_val(o, m.heldout, show_heldout, 40)} -> "
                                 f"{_val(n, m.heldout, show_heldout, 40)}"
                                 for k, (o, n) in m.fields.items())
                L.append(f"| {m.episode_id} | {_case(m, show_heldout)} | {_row_name(m.row)} | "
                         f"{classify(m)} | {flds} |")
        if d:
            L.append("")
            L.append("Diagnostic-only (no board field moved):")
            L.append("")
            for m in d:
                for path, o, n in m.diagnostic:
                    L.append(f"- {m.episode_id} {_case(m, show_heldout)} `{path}`: "
                             f"{_val(o, m.heldout, show_heldout)} -> {_val(n, m.heldout, show_heldout)}")
    L.append("")
    return "\n".join(L)


def report(set_dir: Path, steps: list[tuple[str, Path]], *, adjudicator_cache: Path | None = None,
           show_heldout: bool = False) -> tuple[str, dict]:
    """(markdown, data) of the movement over `steps` (name, records file), oldest first."""
    manifest = {r["episode_id"]: r for r in
                (json.loads(x) for x in (set_dir / "manifest.jsonl").read_text().splitlines() if x.strip())}
    loaded = [(name, load_jsonl(path)) for name, path in steps]
    old, new = loaded[0][1], loaded[-1][1]
    adj_metrics, adj_cov = (adjudicated_metrics(manifest, new, adjudicator_cache)
                            if adjudicator_cache else (None, None))
    b_old, b_new = board(manifest, old), board(manifest, new, adj_metrics)
    compare = compare_boards(b_old, b_new)
    moves = verdict_moves(manifest, loaded)
    ranks = rank_explanations(compare, moves)
    totals = {"episodes": len(manifest),
              "old_rescored": sum(1 for e in manifest if metrics_of(old.get(e)) is not None),
              "new_rescored": sum(1 for e in manifest if metrics_of(new.get(e)) is not None)}
    md = render(compare, moves, ranks, [n for n, _ in steps], totals, adj_cov, show_heldout)
    data = {"totals": totals, "adjudicator": adj_cov,
            "rows": [{**c, "row": list(c["row"])} for c in compare],
            "rank_changes": [{"row": list(r["row"]), "rank_old": r["rank_old"],
                              "rank_new": r["rank_new"], "explained": r["explained"]} for r in ranks],
            "moves": [{"episode_id": m.episode_id, "step": m.step, "row": list(m.row),
                       "case": _case(m, show_heldout), "heldout": m.heldout, "what": classify(m),
                       "fields": sorted(m.fields), "diagnostic": [p for p, _, _ in m.diagnostic]}
                      for m in moves]}
    return md, data
