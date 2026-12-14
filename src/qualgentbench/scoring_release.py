"""The scoring release: one computed identifier for everything that can change a journey
verdict (QUA-3834; benchmark freeze plan F13, section 4.3; docs/scoring.md, "The scoring
release").

`SCORER_VERSION` is a hand-chosen number over the scorer code alone. A corpus wording
edit, a brief change or a new adjudicator pin moved scores without moving it, and two
different rule sets were once both called v4. The scoring release is a hash, so it
cannot be chosen, and it covers every input:

==================  =====================================================================
input               value hashed
==================  =====================================================================
scorer_closure      `scorer_closure.closure_sha256()`: every function, class and constant
                    the journey verdict reaches through the scoring modules, including
                    the phrase normaliser and its tables (`journey.normalise_phrase`).
corpus_version      the public corpus (`corpus.corpus_version()`: test cases, truth,
                    known behaviours, phrase lists, symptom classes).
brief_version       `brief.BRIEF_VERSION`.
contract            episode-record contract version and the canonical JSON of its schemas.
adjudicator         `adjudicator.pin_sha256()`: provider, model, temperature, max tokens,
                    runs, prompt version and the system prompt.
==================  =====================================================================

Two identifiers come out of it, both 12 hex digits like the corpus version:

* `scoring_release`: all five inputs. The identifier the freeze publishes, and the one
  the board's set key carries (`view._set_key`): two results with different releases
  are never in one comparable set unless one is rescored to the other's release.
* `rules_release`: the same without the adjudicator. Every rules-only number (the
  top-level verdict fields, and the board's ranking key) depends on these four inputs
  only, so two results with the same `rules_release` have comparable rules-only numbers
  even when an adjudicator change gave them different scoring releases. The
  adjudicated block (`metrics.adjudicated`) names its own pin (`pin_sha256`).

Every journey verdict carries both in its metrics (`journey.score_record`), and an
in-place rescore re-stamps them, as it does `scorer_version`.

Not an input, on purpose:

* The held-out split. Its files live outside this repository, so a release that hashed
  them would differ between a machine that has them and one that does not, and an
  outsider could never reproduce a public release. Held-out content is pinned by
  `heldout_version`, which every result carries and the set key already holds. The
  freeze publishes the pair (`python -m qualgentbench.scoring_release` prints both).
* The exploration track's scorers (`exploration.bug_quality`, `testcase_quality`). They
  never move a journey verdict, and section 7.2 of the plan lets explorer work land in
  January without touching frozen code; folding them in would split every journey set
  on each explorer change. They keep their own stamps (`BUG_SCORER_VERSION`,
  `TEST_REPLAY_VERSION`), and bug quality's output also names the scoring release,
  because it matches reports with the journey matcher.
* `SCORER_VERSION` itself: a label over the closure, which is hashed directly.

What the closure does not follow (`scorer_closure.py`: the transcript parser, pricing,
the corpus loader, the result dataclasses) is not covered either; a change there that can
move a verdict still needs a `SCORER_VERSION` bump, which shows here only through the
code it edits.

`tests/scoring_release_pin.txt` pins the current value. Any change to an input fails
`tests/test_scoring_release.py` until the pin is refreshed: run
`VIRTUAL_ENV= uv run python -m qualgentbench.scoring_release --pin-line` and append the
line it prints, with the ticket that changed the input.

`RELEASE_NAMES` gives a release its readable name (`2026.12-r1`) once it is published;
the stamp itself is always the hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from functools import cache
from typing import Any

#: The version of this recipe (which inputs, how they are hashed). Hashed too, so a
#: recipe change is a new release even if no input moved.
RECIPE = 1
RELEASE_HEX = 12

#: Published releases: `scoring_release` hash -> readable name. The freeze (QUA-3840)
#: adds the entry for the release it publishes. Not an input to any hash.
RELEASE_NAMES: dict[str, str] = {
    "406536ceac43": "2026.12-r1",  # frozen 2026-12 (QUA-3840): scorer 16, brief 7
}

#: The metrics keys every journey verdict carries.
STAMP_KEYS = ("scoring_release", "rules_release")


def _contract() -> dict[str, Any]:
    """Contract version and a hash of the canonical JSON of every schema (key order and
    whitespace do not count; any change to a schema does)."""
    from .episode_record import CONTRACT_VERSION, SCHEMA_NAMES, load_schema
    blob = json.dumps({n: load_schema(n) for n in SCHEMA_NAMES}, sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))
    return {"version": CONTRACT_VERSION,
            "schemas_sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest()}


def inputs() -> dict[str, Any]:
    """Every hashed input, computed now from this checkout (never cached)."""
    from . import adjudicator, corpus
    from .brief import BRIEF_VERSION
    from .scorer_closure import closure_sha256
    return {
        "recipe": RECIPE,
        "scorer_closure": closure_sha256(),
        "corpus_version": corpus.corpus_version(),
        "brief_version": BRIEF_VERSION,
        "contract": _contract(),
        "adjudicator": adjudicator.pin_sha256(),
    }


def rules_inputs(full: dict[str, Any]) -> dict[str, Any]:
    """`full` without the adjudicator: what every rules-only number depends on."""
    return {k: v for k, v in full.items() if k != "adjudicator"}


def digest(values: dict[str, Any]) -> str:
    """The identifier of a set of inputs: the first `RELEASE_HEX` hex digits of SHA-256
    over their canonical JSON."""
    blob = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:RELEASE_HEX]


def compute() -> dict[str, str]:
    """`{"scoring_release", "rules_release"}` computed now (never cached)."""
    full = inputs()
    return {"scoring_release": digest(full), "rules_release": digest(rules_inputs(full))}


@cache
def stamp() -> dict[str, str]:
    """The two identifiers for this process, computed once (about a quarter of a second:
    the closure parses the scoring modules). What `journey.score_record` writes into every
    verdict. A copy, so a caller cannot change the cached value."""
    return compute()


def current() -> dict[str, str]:
    return dict(stamp())


def name(release: str | None) -> str | None:
    """The readable name of a published release, else the hash itself (None stays None)."""
    if not release:
        return None
    return RELEASE_NAMES.get(release, release)


def pin_line(ticket: str = "<ticket>") -> str:
    s = compute()
    return f"{s['scoring_release']} {s['rules_release']} # {ticket}"


def describe() -> dict[str, Any]:
    """The release with its inputs, for publishing: what `main` prints."""
    from . import adjudicator, corpus
    from .journey import SCORER_VERSION
    full = inputs()
    rel = digest(full)
    return {
        "scoring_release": rel,
        "name": RELEASE_NAMES.get(rel),
        "rules_release": digest(rules_inputs(full)),
        "inputs": full,
        # Published beside the release, never hashed into it (see the module docstring).
        "not_hashed": {
            "heldout_version": corpus.heldout_version(),
            "scorer_version": SCORER_VERSION,
            "adjudicator_pin": adjudicator.pin(),
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m qualgentbench.scoring_release",
        description="Print the scoring release of this checkout with every input it hashes.")
    ap.add_argument("--pin-line", action="store_true",
                    help="print only the line to append to tests/scoring_release_pin.txt")
    ap.add_argument("--ticket", default="<ticket>", help="the ticket named on the pin line")
    args = ap.parse_args(argv)
    if args.pin_line:
        print(pin_line(args.ticket))
        return 0
    print(json.dumps(describe(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
