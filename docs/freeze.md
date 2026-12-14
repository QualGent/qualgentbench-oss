# Frozen release 2026.12-r1

Release `2026.12-r1` is the current release: a tagged state of the bench. This page says
what is in it, what may still change, and what happens when a scoring error is found. The
owner approved the freeze on 2026-12-12 (QUA-3839); the freeze step is QUA-3840.

The full model comparison planned for January 2027 (the "Q1 run") is not scheduled on
this release. It waits for a team review of DevLoop's value and cost and for benchmark
changes decided on 2026-12-14. Later releases are expected before that run. The rules
below apply to whichever release the Q1 run uses.

## What is frozen

| Item | Value | How to check |
|---|---|---|
| Release name | `2026.12-r1` | `python -m qualgentbench.scoring_release` prints it as `name` |
| Scoring release | `406536ceac43` | same command, `scoring_release` |
| Rules-only release (the same without the adjudicator) | `f0ca4448867e` | same command, `rules_release` |
| Scorer version | 16 | same command, `not_hashed.scorer_version` |
| Brief version | 7 | same command, `inputs.brief_version` |
| Corpus version (public test cases, truth, known behaviours, phrase lists) | `ef1f248b6fcc` (journey 2026.11a after the truth review) | same command, `inputs.corpus_version` |
| Held-out split version (private, not in this repository) | `ff5f3189d4b9` | every result's `heldout_version` |
| Episode-record contract | version 1, schemas hash `b95ebbd9a419…` | same command, `inputs.contract` |
| Adjudicator | Qwen3 235B A22B 2507 on Bedrock, prompt version 3, 3 runs, temperature 0, max tokens 4000 (pin `7286f2ccb157…`) | same command, `inputs.adjudicator` and `not_hashed.adjudicator_pin` |
| Git tag | `v2026.12-r1`, on the merge of the freeze epic into `main` | `git show v2026.12-r1` |
| Lab kind | `qgb-journey@27`, registered on 2026-12-14 from lab infra commit `b144fd1` (bench pin `f16027f`, the tagged commit) | `get_kind qgb-journey` with version 27 |

Every journey verdict carries `metrics.scoring_release` and `metrics.rules_release`. A
result that does not say `406536ceac43` was not scored by this release.
`tests/scoring_release_pin.txt` pins the release, so a change to any frozen input fails
the test suite.

## Rules during the Q1 run

1. **No change to the frozen items.** Nothing in the table above changes while the Q1
   run is in progress: scorer code and normaliser tables, corpus content and phrase
   lists, the held-out version, the brief, the adjudicator model and prompt, the
   episode-record contract. The Q1 run uses the lab kind version built from the tag, so
   the adapters, their pinned CLI versions and the price table it runs with are fixed
   too. A pull request that changes the scoring release is refused until the run ends.
2. **Errors go on the errata list.** A suspected scoring error is written to
   [`docs/errata/2026.12-r1.md`](errata/2026.12-r1.md) with the episode id, the
   verdict field it concerns and the reason. Nothing is patched during the run. An
   entry about a held-out case gives the episode id only; its details stay in the
   private held-out repository.
3. **One rescore after the run, if any.** After the run the owner decides whether the
   errata justify one new scoring release. If so, **all** results are rescored to that
   release together, never a subset. Rescored results keep their recorded verdicts,
   with the old and new stamps in `rescored_from` and `rescored_with`.

## What may still change without touching the release

These are not inputs to the scoring release, so they can change on `main` after the
tag. A change here never applies to the Q1 run's units unless a new kind version is
registered for it, and that kind must still stamp `406536ceac43`.

- **Adapters** (the harness plug-ins and their translators), for new agents or fixes
  outside the Q1 run.
- **The exploration track** (Crawler and QA Agent translators, bug-quality and
  test-case-quality scoring). It has its own version numbers: exploration brief
  version 1, `BUG_SCORER_VERSION` 2, `TEST_REPLAY_VERSION` 3. Status: **integrated, not
  validated on real runs.** It never moves a journey verdict. See
  [exploration-track.md](exploration-track.md).
- **Tooling**: the offline rescore tool, the viewer and report pages, side columns.
- **Documentation**, this page and the errata list included.

## Documented limits of this release

- **The adjudicated number is a side column.** The adjudicator gives a second pass on
  reports the rules did not credit. Its number is shown beside the ranking; the ranking
  key is the rules-only number (`rules_release`).
- **Bare-arm completion needs device text the agent printed.** The bare arm has no
  screen tool of its own, so a journey's completion is witnessed only by device text
  that the agent printed to its shell output.
- **The bare-arm step budget counts each device input.** One adb command is one step
  however the agent batches them: a shell call that chains several device commands is
  charged for each (see [architecture.md](architecture.md)).
- **Gemini's bare-arm row is not decided.** The antigravity-cli adapter at the tag runs
  the bare arm too (`mcp: none`), but no Gemini bare-arm result has been run on the
  lab yet. Whether Gemini 4 Hydrogen gets a bare-arm row is the owner's decision.
