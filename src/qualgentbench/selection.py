"""Which journey cases a run covers: named selections, filters, and the selection id
(QUA-3952, docs/selections.md).

A SELECTION is a file, `data/selections/<name>.yaml`: a fixed list of case ids for one
corpus version. `selection_id` is `<name>@<first 12 hex of sha256 over the sorted ids>`.
The file holds only the public ids; of the held-out part it holds the count and a hash.
The held-out ids are in `$QGB_HELDOUT_DIR/selections/<name>.yaml`.

A run that covers less than the whole corpus carries a selection id on plan.json,
board.json, every result (`metrics.selection_id`) and in the view's set key, so a subset
never shares a board row or a comparable set with a full run. A subset that is not a
named selection gets `adhoc@<hash>`. A run of the whole corpus gets no id at all.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from . import corpus, difficulty, journey

FORMAT = 1
DIRNAME = "selections"
ADHOC = "adhoc"
ID_HEX = 12
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]*\Z")
_ID_RE = re.compile(r"([a-z0-9][a-z0-9._-]*)@[0-9a-f]{12}\Z")

#: For a driver that runs ONE planned scope as many processes (the lab starts one process
#: per case). Each process sees one `--case` and would stamp its own ad-hoc id. The driver
#: names the scope of the whole run here: a selection id, or `full` for the whole corpus.
SELECTION_ID_ENV = "QGB_SELECTION_ID"
FULL = "full"


class SelectionError(ValueError):
    """The selection or a filter cannot be used; the message is for the user."""


# ── ids ────────────────────────────────────────────────────────────────────────

def ids_sha256(ids: Iterable[str]) -> str:
    """sha256 over the sorted distinct ids, one per line."""
    return hashlib.sha256("\n".join(sorted(set(ids))).encode()).hexdigest()


def make_id(name: str, ids: Iterable[str]) -> str:
    return f"{name}@{ids_sha256(ids)[:ID_HEX]}"


def is_selection_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


# ── the files ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Selection:
    name: str
    corpus_version: str
    selection_id: str
    public_cases: tuple[str, ...]
    heldout_count: int = 0
    heldout_sha256: str | None = None


def path_of(name: str, root: Path | None = None) -> Path:
    return (root or corpus.PACKAGED) / DIRNAME / f"{name}.yaml"


def names() -> list[str]:
    return sorted(p.stem for p in (corpus.PACKAGED / DIRNAME).glob("*.yaml"))


def load(name: str) -> Selection:
    """The selection called `name`, checked against itself and the current corpus."""
    path = path_of(name)
    if not _NAME_RE.match(name) or not path.is_file():
        raise SelectionError(f"Unknown selection: {name}\n"
                             f"  Available: {', '.join(names()) or '(none)'}")
    doc = yaml.safe_load(path.read_text()) or {}
    try:
        held = doc.get("heldout") or {}
        sel = Selection(name=str(doc["name"]), corpus_version=str(doc["corpus_version"]),
                        selection_id=str(doc["selection_id"]),
                        public_cases=tuple(str(c) for c in doc["public_cases"] or []),
                        heldout_count=int(held.get("count") or 0),
                        heldout_sha256=held.get("sha256"))
    except (KeyError, TypeError, ValueError) as exc:
        raise SelectionError(f"{path} is not a selection file: {exc!r}") from exc
    if sel.name != name or name == ADHOC or not is_selection_id(sel.selection_id) \
            or not sel.selection_id.startswith(f"{name}@"):
        raise SelectionError(f"{path}: `name` and `selection_id` must match the file name")
    if not sel.heldout_count and sel.selection_id != make_id(name, sel.public_cases):
        raise SelectionError(f"{path}: selection_id does not match its case list. A "
                             f"selection file never changes; build a new one with a new name.")
    if sel.corpus_version != (now := corpus.corpus_version()):
        raise SelectionError(
            f"Selection {name} was built for corpus {sel.corpus_version}, and this checkout "
            f"has corpus {now}.\n"
            f"  Use the harness release that has corpus {sel.corpus_version}, or build a new "
            f"selection (scripts/build_selection.py).")
    known = {c for app in corpus.public_apps() for c in _ids_under(corpus.PACKAGED, app)}
    if missing := sorted(set(sel.public_cases) - known):
        raise SelectionError(f"{path} names case(s) that the corpus does not have: "
                             f"{', '.join(missing)}")
    return sel


def _ids_under(root: Path, app_id: str) -> list[str]:
    doc = yaml.safe_load((root / "test-cases" / f"{app_id}.yaml").read_text()) or {}
    return [str(c["id"]) for c in doc.get("test_cases") or [] if c.get("id")]


def heldout_cases(sel: Selection) -> set[str]:
    """The held-out ids of `sel`, from the split. Empty when the selection has none, or
    when no split is configured (the run then has public rows only, as any run without the
    split). A split that does not match the selection is refused."""
    d = corpus.heldout_dir()
    if not sel.heldout_count or not corpus.heldout_apps():
        return set()
    path = path_of(sel.name, d)
    if not path.is_file():
        raise SelectionError(f"Selection {sel.name} has {sel.heldout_count} held-out case(s), "
                             f"but the held-out split has no {DIRNAME}/{sel.name}.yaml.")
    doc = yaml.safe_load(path.read_text()) or {}
    ids = {str(c) for c in doc.get("cases") or []}
    if len(ids) != sel.heldout_count or ids_sha256(ids) != sel.heldout_sha256 \
            or make_id(sel.name, ids | set(sel.public_cases)) != sel.selection_id:
        raise SelectionError(f"{path} does not hold the held-out cases that selection "
                             f"{sel.name} was built with.")
    if doc.get("heldout_version") != (now := corpus.heldout_version()):
        raise SelectionError(f"Selection {sel.name} was built for held-out split "
                             f"{doc.get('heldout_version')}, and this split is {now}.")
    known = {c for app in corpus.heldout_apps() for c in _ids_under(d, app)}
    if ids - known:
        raise SelectionError(f"{path} names {len(ids - known)} case(s) the split does not have.")
    return ids


# ── the filters of one run ─────────────────────────────────────────────────────

def _split(values: Iterable[str] | str | None) -> tuple[str, ...]:
    values = (values,) if isinstance(values, str) else (values or ())
    return tuple(dict.fromkeys(p.strip() for v in values for p in str(v).split(",")
                               if p.strip()))


@dataclass(frozen=True)
class Filters:
    """The case filters beside `--app`, `--tier` and `--case`. A case passes when it is
    in EVERY filter given; inside one filter, any of the listed values is enough."""
    selection: str | None = None
    case_difficulty: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    cases_file: Path | None = None

    @classmethod
    def of(cls, selection=None, case_difficulty=None, tags=None, cases_file=None) -> "Filters":
        return cls(selection or None, tuple(d.upper() for d in _split(case_difficulty)),
                   tuple(t.lower() for t in _split(tags)),
                   Path(cases_file) if cases_file else None)

    def __bool__(self) -> bool:
        return bool(self.selection or self.case_difficulty or self.tags or self.cases_file)


@dataclass(frozen=True)
class CaseScope:
    """What the filters gave. `cases` None = every case of the selected apps."""
    cases: set[str] | None = None
    selection_id: str | None = None
    expression: str | None = None

    def plan_fields(self) -> dict[str, str]:
        """The keys of plan.json; none for a run of the whole corpus."""
        if not self.selection_id:
            return {}
        return {"selection_id": self.selection_id, "selection_filter": self.expression or ""}


def read_cases_file(path: Path) -> list[str]:
    """One case id per line; `#` starts a comment."""
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        raise SelectionError(f"cannot read the cases file {path}: {exc}") from exc
    ids = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        raise SelectionError(f"the cases file {path} names no case")
    return ids


def _labelled(filters: Filters, wanted: set[str]) -> set[str]:
    """`wanted` narrowed by the difficulty and tag filters."""
    if bad := [d for d in filters.case_difficulty if d not in difficulty.TIERS]:
        raise SelectionError(f"Unknown case difficulty: {', '.join(bad)}\n"
                             f"  Valid: {', '.join(difficulty.TIERS)}")
    labels = difficulty.labels()
    if filters.tags:
        valid = sorted({*difficulty.DERIVED_TAGS,
                        *(t for e in labels.values() for t in e.get("tags") or [])})
        if bad := [t for t in filters.tags if t not in valid]:
            raise SelectionError(f"Unknown tag(s): {', '.join(bad)}\n"
                                 f"  Valid: {', '.join(valid) or '(none)'}")
    # A case with no label would drop out without a word. Say so instead.
    if bare := sorted(wanted - set(labels)):
        raise SelectionError(
            f"{len(bare)} case(s) in scope have no difficulty label: {', '.join(bare[:10])}"
            f"{', ...' if len(bare) > 10 else ''}\n"
            f"  Write the labels with scripts/difficulty_report.py (held-out cases: "
            f"--heldout-out), or leave their apps out with --app.")
    return {c for c in wanted
            if (not filters.case_difficulty
                or labels[c].get("case_difficulty") in filters.case_difficulty)
            and (not filters.tags or set(filters.tags) & set(labels[c].get("tags") or []))}


def resolve(apps: list[dict], all_apps: list[dict], *, explicit: set[str] | None = None,
            filters: Filters = Filters(), app_filter: str | None = None,
            tier_filter: str | None = None) -> CaseScope:
    """The scope of a journey run. `apps` are the suites `--app`/`--tier` selected,
    `all_apps` every suite, `explicit` the validated `--case` ids."""
    pool = set(journey.known_case_ids(all_apps))
    in_apps = set(journey.known_case_ids(apps))
    wanted = set(in_apps)
    parts = [f"{k}={v}" for k, v in (("tier", tier_filter), ("app", app_filter)) if v]
    if explicit is not None:
        wanted &= explicit
        parts.append(f"case={','.join(sorted(explicit))}")
    if filters.cases_file:
        ids = read_cases_file(filters.cases_file)
        if unknown := [i for i in ids if i not in pool]:
            raise SelectionError(f"{filters.cases_file} names unknown case id(s): "
                                 f"{', '.join(unknown)}\n  Valid: {', '.join(sorted(pool))}")
        wanted &= set(ids)
        parts.append(f"cases-file={filters.cases_file.name}")
    selected: set[str] = set()
    sel = None
    if filters.selection:
        sel = load(filters.selection)
        selected = set(sel.public_cases) | heldout_cases(sel)
        wanted &= selected
        parts.append(f"selection={sel.name}")
    if filters.case_difficulty or filters.tags:
        wanted = _labelled(filters, wanted)
        parts += [f"{k}={','.join(v)}" for k, v in (("case-difficulty", filters.case_difficulty),
                                                    ("tag", filters.tags)) if v]
    if not wanted and (explicit is not None or filters):
        raise SelectionError(f"No case matches all the filters ({'; '.join(parts)}).\n"
                             f"  Check them with: qualgent-bench list-cases")
    if sel is not None and wanted == selected:
        sid = sel.selection_id
    elif wanted == pool:
        sid = None
    else:
        sid = make_id(ADHOC, wanted) if wanted else None
    if (given := os.environ.get(SELECTION_ID_ENV, "").strip()) and wanted:
        sid = _given_id(given, wanted)
    cases = wanted if (explicit is not None or filters) else None
    return CaseScope(cases, sid, "; ".join(parts) if sid else None)


def _given_id(value: str, wanted: set[str]) -> str | None:
    """The id a driver gave for the whole run (`SELECTION_ID_ENV`), checked."""
    if value == FULL:
        return None
    if not is_selection_id(value):
        raise SelectionError(f"{SELECTION_ID_ENV}={value!r} is not a selection id "
                             f"(<name>@<12 hex>) and not `{FULL}`.")
    name = value.split("@", 1)[0]
    if name == ADHOC:
        return value
    sel = load(name)
    if sel.selection_id != value:
        raise SelectionError(f"{SELECTION_ID_ENV}={value}, but selection {name} is "
                             f"{sel.selection_id}.")
    if extra := sorted(wanted - set(sel.public_cases) - heldout_cases(sel)):
        raise SelectionError(f"{SELECTION_ID_ENV}={value}, but these cases are not in that "
                             f"selection: {', '.join(extra)}")
    return value


# ── building one ───────────────────────────────────────────────────────────────

def _order(seed: str, key: str) -> str:
    return hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()


def allocate(n: int, pools: Mapping[str, int], seed: str) -> dict[str, int]:
    """`n` places over the apps, in proportion to each app's pool, rounded by largest
    remainder, with at least one place per app that has a case. When there are fewer
    places than apps, the apps with the largest pools get one each. Ties go by the hash
    of the seed and the app id."""
    pools = {a: s for a, s in pools.items() if s > 0}
    total = sum(pools.values())
    if n > total:
        raise SelectionError(f"{n} case(s) asked for, but the pool has {total}")
    ranked = sorted(pools, key=lambda a: (-pools[a], _order(seed, a)))
    if n <= len(pools):
        return {a: 1 for a in ranked[:n]}
    share = {a: Fraction(n * pools[a], total) for a in pools}
    got = {a: max(1, int(share[a])) for a in pools}
    while (left := n - sum(got.values())):
        step = 1 if left > 0 else -1
        able = [a for a in ranked if (got[a] < pools[a] if step > 0 else got[a] > 1)]
        # The app furthest below its share gains a place, the one furthest above loses it.
        got[max(able, key=lambda a: step * (share[a] - got[a]))] += step
    return got


def pick(quotas: Mapping[str, int], pool: Mapping[str, tuple[str, str]], seed: str) -> set[str]:
    """`pool`: case id -> (app, tier). The cases that fill `quotas` (tier -> count)."""
    out: set[str] = set()
    for tier, n in quotas.items():
        strata: dict[str, list[str]] = {}
        for cid, (app, t) in pool.items():
            if t == tier:
                strata.setdefault(app, []).append(cid)
        try:
            places = allocate(n, {a: len(c) for a, c in strata.items()}, seed)
        except SelectionError as exc:
            raise SelectionError(f"{tier}: {exc}") from exc
        for app, k in places.items():
            out.update(sorted(strata[app], key=lambda c: _order(seed, c))[:k])
    return out


def heldout_quota(n: int, public: int, held: int, share: Fraction | None) -> int:
    """How many of `n` places go to the held-out pool: `share` of them, or the pool's own
    proportion. Rounded to the nearest whole number (a half goes up), then limited to
    what the two pools can fill."""
    if not held:
        return 0
    share = Fraction(held, public + held) if share is None else share
    return max(n - public, min(held, int(n * share + Fraction(1, 2))))


def build(name: str, quotas: Mapping[str, int], seed: str, *,
          public: Mapping[str, tuple[str, str]], heldout: Mapping[str, tuple[str, str]],
          corpus_version: str, heldout_version: str | None = None,
          heldout_share: Fraction | None = None) -> tuple[dict, dict | None]:
    """(the public document, the private one or None). A function of its arguments only."""
    if not _NAME_RE.match(name) or name == ADHOC:
        raise SelectionError(f"{name!r} is not a selection name (lower case letters, digits, "
                             f"`.`, `_`, `-`; not `{ADHOC}`)")
    if bad := [t for t in quotas if t not in difficulty.TIERS]:
        raise SelectionError(f"unknown tier(s) in the quotas: {', '.join(bad)}")
    quotas = {t: int(quotas[t]) for t in difficulty.TIERS if quotas.get(t)}
    if not quotas or min(quotas.values()) < 0:
        raise SelectionError("the quotas select nothing")
    if heldout_share is not None and not 0 <= heldout_share <= 1:
        raise SelectionError("the held-out share must be between 0 and 1")
    sizes = {t: (sum(v[1] == t for v in public.values()),
                 sum(v[1] == t for v in heldout.values())) for t in quotas}
    for t, n in quotas.items():
        if n > sum(sizes[t]):
            raise SelectionError(f"{t}: {n} case(s) asked for, but the pool has {sum(sizes[t])}")
    held_n = {t: heldout_quota(n, *sizes[t], heldout_share) for t, n in quotas.items()}
    pub = pick({t: n - held_n[t] for t, n in quotas.items()}, public, seed)
    held = pick(held_n, heldout, seed)
    doc = {
        "format": FORMAT,
        "name": name,
        "selection_id": make_id(name, pub | held),
        "corpus_version": corpus_version,
        "seed": seed,
        "quotas": quotas,
        "heldout": {"count": len(held), "sha256": ids_sha256(held) if held else None},
        "public_cases": sorted(pub),
    }
    private = ({"format": FORMAT, "name": name, "selection_id": doc["selection_id"],
                "heldout_version": heldout_version, "cases": sorted(held)} if held else None)
    return doc, private


def dumps(doc: dict) -> str:
    return ("# Written by scripts/build_selection.py. Do not edit: a released selection never\n"
            "# changes, a new one gets a new name (docs/selections.md).\n"
            + yaml.safe_dump(doc, sort_keys=False))
