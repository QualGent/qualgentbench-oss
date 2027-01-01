# Difficulty labels, selections and subset runs

This page is about journey mode. It says how to run a part of the corpus, what the
selection id on a result means, and how the difficulty labels and the named selections are
made.

## Run a part of the corpus

```bash
uv run qualgent-bench list-cases --tag persistence           # what would run
uv run qualgent-bench run --mode journey --tag persistence \
  --agent codex-cli --models gpt-5.5 --device emulator-5554
```

| flag of `run` and `list-cases` | key in the config's `scope:` | a case passes when |
|---|---|---|
| `--selection NAME` | `selection: NAME` | the named selection contains it |
| `--case-difficulty D3,D4` | `case_difficulty: [D3, D4]` | it has one of these labels |
| `--tag long,persistence` | `tags: [long, persistence]` | it has at least one of these tags |
| `--defect-type side-effect,absence` | `defect_type: [side-effect, absence]` | it seeds at least one defect of these types ([defect-classes.md](defect-classes.md)) |
| `--cases-file PATH` | `cases_file: PATH` | the file lists it (one id per line, `#` starts a comment) |
| `--case ID[,ID]` | `cases: [ID, ...]` | it is one of these |
| `--app`, `--tier` | `apps:`, `tiers:` | its app is selected |

The filters combine: a case runs when it passes **every** filter that is given. Both
versions of a case (clean and seeded) always run. An unknown name or id is refused before
a device is touched, and the message lists the valid ones. Filters that leave no case are
refused too. A relative `cases_file` is taken from the config file's directory.

With `--config`, `--app` and `--tier` come from the file. Each other filter also comes from
the file, unless its flag is given.

`--resume` takes no filter. It reads the cases and the selection id from the run's
`plan.json`.

`list-cases --ids` prints ids only, so you can save a list, edit it, and pass it to
`--cases-file`. `list-cases --json` prints one JSON object per case version.

## The selection id

A run of less than the whole corpus carries a selection id:

- `journey-smoke-v1@c07300dc3886`: the run covers exactly that named selection.
- `adhoc@3323e49af730`: the run covers some other set of cases.

The 12 hex digits are the start of the sha256 over the sorted case ids, so the same cases
always give the same digits. A part of a named selection is `adhoc`.

The id is on `plan.json` and `board.json` (`selection_id`, and `selection_filter` with the
filters as given), on every result (`metrics.selection_id`), and in the view's set key
(`-n<selection id>`). A subset run therefore never shares a board row or a comparable set
with a full run, and a later subset run does not replace a full run's episodes in `show`.

**A run of the whole corpus has no selection id**, and its files and set key are what they
were before selections existed. This is decided by the cases and not by the flags:
`--tier easy,medium,hard` selects every case, so it gives no id. "The whole corpus" includes
the held-out split when `QGB_HELDOUT_DIR` is set.

The selection id does not enter the score, the corpus version or the scoring release.

### A driver that starts one process per case

Such a driver runs one planned scope as many small runs, each with one `--case`. Without
help each run would get its own `adhoc` id. Set `QGB_SELECTION_ID` for all of them:

- `full` when the driver covers the whole corpus (no id is written);
- the selection id when it covers a named selection. The id is checked, and every case must
  belong to the selection;
- `adhoc@<hash>` for another set of cases.

## Difficulty labels and tags

`src/qualgentbench/data/difficulty/journey.yaml` has one entry per public case:

```yaml
cases:
  markor-edit-survives-rotation:
    case_difficulty: D1          # the label that the filters and selections use
    structural: {tier: D3, ref_steps: 17, trigger_depth: 11, shows: state, needs_state: true, defects: 1, typed: 1}
    empirical: {tier: easy, catch_rate: 0.7857, models: 7, episodes: 16}   # absent without results
    tags: [persistence]
    defect_types: [not-saved]    # the types of its seeded defects
    hard_types: 0                # how many of those defects have a hard type
defects:
  markor/rotation-drops-unsaved-edit:
    defect_type: not-saved
    defect_type_source: classified   # or authored: `defect_type:` in the case file
    empirical: {tier: easy, catch_rate: 0.7857, models: 7, episodes: 16}
```

The corpus version does not cover this file, so a new label does not change the corpus.
The name is `case_difficulty` because `difficulty` already means the app tier.

**Structural label.** It comes from the case file. `shows` says how the defect becomes
visible: `loud` (a crash or a freeze), `screen` (wrong on the screen that the route is on),
`compare` (two screens, or a screen and the action done, must be compared) or `state` (it
needs a restart or a rotation). For a case with several defects the hardest one counts. The
first rule that is true decides:

| label | rule |
|---|---|
| D1 or D2 | no seeded defect: D1 up to 15 reference steps, else D2 |
| D1 | `loud`, reached within 10 steps, and the only defect |
| D4 | `compare` or `state`, with 60 or more reference steps |
| D3 | not `loud`, and one of: 40 or more reference steps; `state`; two or more defects; `compare` with 16 or more reference steps or 4 or more typed fields |
| D2 | everything else |

**Empirical label.** The catch rate is the share of seeded defects found, averaged over the
models (each model counts once, however many episodes it has). Easy is two thirds or more,
medium is one third or more, hard is below. Excluded episodes do not count.

`case_difficulty` is the empirical label when at least 3 models have results for the case:
easy is D1, medium is D2, hard is D3, or D4 when the structural label is D4. Otherwise it is
the structural label.

**Tags.** The script writes `long` (40 or more reference steps), `persistence` (the route
restarts the app or rotates the device), `data-entry` (4 or more typed fields) and
`multi-defect`. You may add other names to a case's `tags`; the script keeps them.

```bash
uv run python scripts/difficulty_report.py --write                       # after a case file changed
uv run python scripts/difficulty_report.py --write --results DIR ...     # with saved episodes
```

`--results` replaces all the empirical numbers, so give every directory that must count.

## Named selections

`src/qualgentbench/data/selections/<name>.yaml` is a fixed list of cases for one corpus
version. On another corpus version it is refused. A released selection never changes: a new
list gets a new name (`-v2`). `journey-smoke-v1` is a small example with 12 public cases.

```bash
uv run python scripts/build_selection.py journey-smoke-v1 \
  --quota D1=4,D2=4,D3=4 --seed journey-smoke-v1 --public-only          # prints; --write saves
```

For each difficulty the places are spread over the apps in proportion to the number of
cases each app has (largest remainder), with at least one per app that has a case. When
there are fewer places than apps, the apps with the most cases get one each. Inside one app
and difficulty the cases are ordered by `sha256(seed + ":" + case id)` and the first ones
are taken. The same input gives the same file, byte for byte.

`--type-quota side-effect=20,derived-value=20` asks for at least that many cases with a defect
of each type. The tier quotas and the held-out share stay exact: chosen cases are exchanged for
others of the same tier, in the same app when possible, until every minimum is met. Quotas
that do not fit are refused. Without the option the chosen cases do not depend on the types.

The file records the realised `mix`: `cases_per_tier`, and `defects_per_type` (a defect that two
cases seed counts twice), public and held-out together. `journey-smoke-v1` is from before `mix`
and stays as it was released.

## The held-out split

Held-out labels and lists stay in the split ([heldout.md](heldout.md)):

- `$QGB_HELDOUT_DIR/difficulty/journey.yaml`, written with
  `difficulty_report.py --heldout-out FILE`;
- `$QGB_HELDOUT_DIR/selections/<name>.yaml`, written by `build_selection.py --write`.

The public selection file has only the count and a hash of the held-out ids. With the split
present, the two files must match or the run is refused. Without the split (a public-only
run, `--allow-no-heldout`) the public part runs under the same selection id, and the set key
says `none` for the held-out version. With the split present, `--case-difficulty`,
`--tag` and `--defect-type` need labels for the held-out cases too; a case without a label is refused and not
silently left out.
