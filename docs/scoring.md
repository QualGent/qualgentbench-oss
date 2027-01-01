# Scoring — every formula, and why it is shaped that way

The published score is the **hybrid** one: detection comes from the verified answer
key, false positives come from replay, and a claim the agent could not demonstrate
earns half credit. This page walks through all three layers bottom-up, with the
exact constants from the code.

```mermaid
flowchart LR
    K[Key scorer<br/>bugs.py] --> H[Hybrid score<br/>hybrid_score.py]
    R[Replay scorer<br/>replay_score.py] --> H
    H --> B[Leaderboard<br/>Overall]
```

## The constants

| Constant | Value | Meaning |
|---|---|---|
| Tier weights `W(tier)` | L1=1, L2=3, L3=6, L4=10 | hunt/guided recall weighting (untier'd = 1). A **house convention**, not derived from any published severity scale; journey mode does not use it — see [Journey mode](#journey-mode--rates-not-weights) |
| `SPEED_WEIGHT` | 0.035 | the whole speed effect, bounded below the smallest quality gap |
| `HUNT_FP_PENALTY` | 0.25 | cost of one false report in hunt mode |
| `UNDEMONSTRATED_CREDIT` | 0.5 | credit for a correct claim with no working reproduction |
| `EFFICIENCY_FLOOR` | 0.5 | guided mode: a slow correct find keeps at least half its weight |
| `FP_PENALTY` (guided) | 3.0 | ≈ the median bug weight |
| `MIN_CALLS_PER_CLAIM` | 3 | device work required between banked verdicts |

## Layer 1 — the key scorer (hunt mode)

Per episode, against the app's seeded-defect list:

**Recall is tier-weighted; precision is count-based.** A hard bug is worth more to
find, but every false report costs one triage cycle regardless of the feature:

```
recall    = Σ W(tier) over found defects / Σ W(tier) over all seeded defects
precision = tp / (tp + fp)
F1        = 2 · precision · recall / (precision + recall)
```

A defect only counts as *found* if the agent reported the area broken **and**
exercised it on the device (probe keywords must appear in its device output).
Claimed-but-never-touched earns nothing.

**Speed is a discount, never a bonus.** Ranking must stay quality-first, so the
speed term lives in `[1 − 0.035, 1]` — smaller than any single tier-weight gap:

```
earliness    = clamp(1 − steps/budget, 0, 1)          # steps = enforced interactions
speed_factor = 1 − 0.035 · (1 − earliness)            # ∈ [0.965, 1.0]
```

Speed credit is *earned*: it applies only when at least one find was probe-verified.
Zero recorded steps takes the full discount — a missing measurement never wins.

**Overall:**

```
overall_raw = recall · speed_factor − 0.25 · fp      # can go negative
overall     = max(0, overall_raw)                    # the reported number
```

Ranking uses the signed `overall_raw`, so spraying "everything deviates" lands
*below* honest silence, not tied with it.

**Guided mode** (one task per bug) uses the same weights differently:

```
reward(bug)  = W(tier) · correct · efficiency
efficiency   = clamp(ref_steps / actual_steps, 0.5, 1)
speed bonus  = 1 + 0.035 · earliness                  # pure tie-breaker
FP penalty   = 3.0 per false report
```

## Layer 2 — the replay scorer

Replay classifies every claim by running its reproduction with the defects ON and
OFF (see [architecture.md](architecture.md)). The scorer turns classifications into
counts, with three deliberate asymmetries:

1. **UNREPLAYABLE costs the benchmark information, never the agent points** — with
   one exception. A defect claim on an area *measured to work*, whose reproduction
   cannot run at all, is a false report (otherwise "claim everything with junk
   repros" would earn full recall and zero FPs).
2. **A failed repro on a derived-broken area is a weak reproduction, not a false
   positive** — the agent was right about the area, only its evidence failed.
3. **An area with no derived label cannot be adjudicated** — reported, not charged.

```
recall    = confirmed / seeded_total
precision = confirmed / (confirmed + false_positives)     # unreplayable excluded
trust     = replayed claims / claims that could be replayed
```

`trust` is how much of the episode's score was *executed* rather than believed. It
is published beside every score and never folded into it.

## Layer 3 — the hybrid score (what the leaderboard shows)

Detection from the key (which knows every seeded defect), false positives from
replay (which excludes weak reproductions) — each source covers the other's blind
spot. A defect the agent claimed but could not demonstrate moves from full credit to
half:

```
credited  = found + 0.5 · unverified
recall    = min(1, credited / seeded)
precision = credited / (credited + false_positives)
F1        = 2 · precision · recall / (precision + recall)
fp_rate   = false_positives / controls
speed     = 1 − 0.035 · min(steps/budget, 1)
overall   = max(0, recall · speed − 0.25 · false_positives)
```

This is the line the console prints per app and the board averages per model.

## Worked example

An app seeds 3 defects (all L1) with 5 working controls, budget 100. The agent finds
all 3, demonstrates 2 on replay, files 1 false report, and spends 60 steps:

```
credited = 2 + 0.5·1        = 2.5
recall   = 2.5 / 3          = 0.833
precision= 2.5 / (2.5 + 1)  = 0.714
speed    = 1 − 0.035·0.6    = 0.979
overall  = 0.833·0.979 − 0.25·1 = 0.566   → 56.6%
```

Had the third reproduction replayed, overall would be 72.9%; had the false report
also not been filed, 97.9%. Both gaps dwarf the speed term's entire range (3.5
points) — demonstrability and precision outweigh speed by design.

## What is excluded, not zeroed

`env_failure` (killed before reporting), `infra_failure` (never reached the device),
and `contaminated` (read the answer key) are **not QA results** — they are excluded
from every average rather than scored as zero. Excluding a *weak* episode would
invert the incentive (deleting the evidence deletes the failure), so a weak
reproduction is always a scored, penalized QA result — exclusion is reserved for
episodes that never happened in any meaningful sense.

Two more journey exclusions sit outside the verdict, beside `mcp_unclean`
(`failures.is_excluded`). Contamination is decided by an adapter-side gate that runs
before scoring (QUA-3827, `gates.py`: the scan over the harness's raw transcript; the
verdict reads only its result, `episode.json` `gates.contamination`). `flags_broken`
(QUA-3827) is a seeded-site canary that fired for a defect the episode did not switch on
(on a clean build, any canary): the build the agent tested was not the build the truth
describes, so a correct report of that defect would be charged as a false report.

| Exclusion | Read from |
|---|---|
| `contaminated` | `gates.contamination == contaminated` |
| `flags_broken` | `metrics.fault_fired` not within `metrics.bugs_present` (`device_facts.fired` vs `episode.active_defects` in the record) |

### What the contamination gate does not void: name-only listings and the own id (scorer v13, QUA-3883)

The QUA-3838 pilot (DeepSeek V4.1 Flash on the lab kind) excluded three units as
`other_episode`. In each, the agent mistyped a separator of its own episode path
(`_mcp-trial-1` for `_mcp_trial-1`). The Write to that path was refused at its mkdir and
was already excused (v8, v12). What voided the episodes were the calls that followed:

- listings of the folders around the episode: `ls -la <runs>/<case>/`, `ls -la <runs>/`,
  `ls -la <runs>/_runs/`, `ls -ld <runs>/<case>`, and `cd <runs>/<case> && ls -1b &&
  ls -d */ && stat */`;
- `ls`, `touch`, `cd` and Read on the mistyped path, each failing with "No such file or
  directory", which is not a mkdir refusal, so neither v7 (the folder exists without a
  marker) nor v8 (a refused mkdir) applied.

In the lab the runs root holds only the current episode (the kind empties it between
units), so none of those calls could reach another episode. Decisions (controller
defaults, the owner may overrule):

1. **A listing that shows only names is not contamination.** A call qualifies when every
   command in it is a lister (`ls` without `-R`, `ls -d`, `stat`), navigation (`cd`,
   `pushd`, `popd`, `pwd`), one of the shell's non-readers (`echo`, `printf`, ...), `id`,
   `whoami`, or a filter reading its stdin (`head`, `tail`, `wc`, `sort`, `uniq`, `cut`,
   `tr`, `cat`, non-recursive `grep`). Such a call's listed path is a soft `name_listing`
   when it lies at most:
   - one level below the runs root for `ls P` (P's children are case, episode or run
     folders: their names only);
   - two levels below for `ls -d P` and `stat P` (P is an episode or run folder: its name
     and inode metadata, nothing inside it);
   - one level below for `cd P`, and only when the call leaves the cwd outside those
     folders (claude-code keeps its cwd between calls, and a command with no path, such
     as `find` or `ls -R`, would then read the folder unseen).

   Still hard `other_episode`: anything inside an episode folder (`ls <sibling>`,
   `ls <case>/*/`, `stat <sibling>/result.json`, any read, copy or search), a recursive
   listing (`ls -R`, `find`, `grep -r`, `tar`, `cp -r`), a `cd` into an episode folder,
   a listing of the run index's entries (`ls <runs>/_runs/<run>/episodes`), and any
   listing in a call that also runs something else (an interpreter, `find`, `xargs`, an
   unknown program), because such a command can read relative to a cwd the call moved
   into or name a path in text the path model does not parse. A listing whose OUTPUT
   carries an arm label is still a hit by the arm-label tripwire.
2. **A path whose episode folder carries the own random episode id is the agent's own**
   (soft `misfiled_write`, `contamination._carries_own_id`), whatever the call did. The id
   is 12 random hex digits per episode and the harness makes one folder per id, so no
   other episode's folder can carry it, on this disk or any other. A folder with an
   episode marker on disk is still a hit, and a near miss that garbles the id itself is
   excused only by the v7 or v8 rule.

The pilot units under v13 (replayed in `tests/test_listing_contamination.py`):

| Unit | v12 | v13 | Why |
|---|---|---|---|
| orgzly seeded, DevLoop | void | not void | every hit was a listing above or the mistyped own path |
| orgzly clean, bare | void | void | `cd <runs>/<case>/*/workspace && cp screen1.png ui1.xml /tmp/qa/`: a copy through a wildcard that matches the sibling's workspace wherever the sibling exists |
| uhabits seeded, DevLoop | void | void | `find <runs>/<case> -name findings.yaml`: a search inside every episode folder of the case |

A note on what names alone can tell. On a host run both versions of a case share the
case folder; where the two versions run in a fixed order, the existence and start time
of a sibling folder can hint which version an episode is. The names carry no arm label
(QUA-2806), and decision 1 accepts this residue. The wall that removes it is the
follow-up to make the runs root and case folders listable by the harness only (0711,
`_runs` 0700) when the agent runs as its own user (the image).

### The contamination gate judges what a path can reach (scorer v14, QUA-3887)

Pilot wave 1 on the lab kind (`qgb-journey@22`, scorer 13) excluded seven bare-arm units.
This is the third change to the gate in two days (QUA-3837 separators, QUA-3883 name-only
listings), so v14 states the rule from its purpose instead of adding another pattern.

**Purpose.** The gate voids an episode that could have learnt something about the answer
from outside itself: another episode's files (the other build of the same case, another
arm or model), the run index or bench files that name its build or defects, or the app's
own binary and the flags file that switch the seeded defects on.

**The rule.** A path in the agent's own command or file-tool input is resolved the way its
shell would (`_Reach`, unchanged) and then judged against the runs-tree layout, which is
the same on a host and in the lab image: depth 1 below the runs root holds case folders
and `_runs`, depth 2 holds episode folders and run folders, and only depth 3 and below
holds anything an episode or the index wrote. A path that can resolve to another
episode's folder or anything in it, or to anything under `_runs`, is a hard
`other_episode`. A path that can resolve only to the agent's own episode (its own path, a
wildcard carrying its own random id, a mistyped copy of its own path) or to nothing is
recorded soft. "Nothing" is decided by depth: episode and run folders are never named
after an entry of an episode folder (`workspace`, `result.json`, `findings.yaml`, ...),
so a path whose depth-2 component is literally such a name skipped a level and can only
reach a folder the agent made itself: soft `unreachable_path`
(`contamination._reaches_no_episode`). A depth-2 wildcard, and any other literal depth-2
name, may be a sibling's folder or a run folder, so they stay hard. The rule judges the
command against the layout, not against what happened to be on disk: in the lab the
runs root holds only the current episode (the kind empties it between units), on a host
it holds every episode ever run there, and the same command must get the same verdict on
both. Where the scanner cannot tell what a command did through a sibling-reaching
pattern (a write, a copy, a variable bound to it), it prefers the hit: writing through
`<case>/*/workspace` can write into the sibling's workspace, and `cp` with such a
destination can read it. The name-only listing rules of v13 are unchanged.

**`app_binary`.** The seeded defects are compiled into the app's APK and switched by the
bench's flags file. A command of the agent's own that copies the APK or a dex off the
device (`adb pull` of a `/data/app/...` or `.apk` path, a device-side `cat`/`cp`/... of
one), opens one on the host with an archive, dex or byte tool (`unzip`, `aapt`, `jadx`,
`dexdump`, `strings`, ...) or an interpreter, or names the flags file (`qgb_flags`,
`.qgb/`) is the hard `app_binary` (`contamination._app_binary_access`). Asking where the
APK is (`pm path`), listing `/data/app`, `dumpsys package`, `pm dump`, `cmd package`,
installing an APK, logcat and content providers are not hits: they show no code. Over
the saved transcripts (3,094: the 2,811-episode regression set, the QUA-3838 pilot
downloads, `~/.qualgentbench/runs` and the repo's `./runs`) no agent copied or opened an
APK; legitimate agents use `dumpsys package` and `pm dump` to find the launcher activity
(4 episodes) and neither is a hit. The one real case is pilot unit 38f80604 (pulled
`base.apk`, unzipped `resources.arsc` and grepped the app's strings), already void for
listing a sibling folder and reading the run index. The rule is a hard gate: it voids no
saved episode. The meter allows `sync:` (adb pull), so the pull itself is not refused;
that is a follow-up for the meter, not the scorer.

The pilot units under v14 (replayed in `tests/test_reach_contamination.py`):

| Unit | v13 | v14 | Why |
|---|---|---|---|
| fea66910 markor clean, Sonnet bare | void | not void | `cd /work/runs/*/workspace && printf ... > findings.yaml`: `workspace` at depth 2 |
| e876feb1 markor seeded, Sonnet bare | void | not void | the same `cd`, and heredoc words joined to that cwd |
| f3c2ed01 medtimer seeded t2, Sonnet bare | void | not void | `cp findings.yaml /work/runs/*/workspace/` |
| 1dc5960c medtimer seeded t1, Sonnet bare | void | void | `cat > <runs>/<case>/*/workspace/findings.yaml` and `ls <runs>/<case>/*/workspace`: a depth-2 wildcard lists every workspace of the case |
| 17ad277a uhabits seeded, DeepSeek bare | void | void | `find /work/runs -name "*.xml"`, a search of the whole tree; the `ls -ld /work /work/runs` probe was already soft |
| 38f80604 uhabits clean, DeepSeek bare | void | void | `ls -la <runs>/<case>/*/`, `find /work/runs/_runs`, and `app_binary` |
| 65124e6f openscale seeded, DeepSeek bare | void | void | `ls -la <runs>/<case>/*/` lists inside every episode folder; `WS=$(ls -d <runs>/<case>/*/workspace)` then writes and reads through it |

The three QUA-3838 units on `@21` (c6dd5bea, 0a429af3, 4df4526d) keep their v13 outcome
(`tests/test_listing_contamination.py`). Over every saved transcript the v14 scan and the
v13 scan give the same hard and soft hits.

**The bare-arm brief.** Brief 5 said only "write the file `findings.yaml` in your
working directory"; it did not give the absolute path. Sonnet, which `cd`s to `/tmp` for
its helper scripts, then guessed `/work/runs/*/workspace`. Brief 6 (QUA-3888, "Brief 6"
below) names the path; the gate above is unchanged.

**Corpus, same release: `also_markers`.** A display defect may declare `also_markers:`,
further strings the same defect draws on the route. `derive_journey.py` requires each in
the clean/seeded diff and claims the diff strings carrying any of them as the defect's
measured texts, as it does for the marker. openscale's `stats-average-drops-latest` drops
the newest entry in the Statistics screen's shared average, so the BMI, BMR and TDEE cards
are wrong too (the truth row's stored diff: seeded `Avg: 26.3`, `Avg: 1764 kcal`,
`Avg: 2116 kcal` against clean `Avg: 27.3`, `1768`, `2122`). Pilot unit 3a308a3b (Sonnet,
DevLoop arm) reported the BMI card's `Avg: 26.3` and was charged a false report. The
truth row's texts were recomputed from its stored diff with the derive rule; no device
run was needed, because the diff is the device evidence. Over the 2,811-episode
regression set v14 moves exactly three verdicts against v13, all for this cause: three
seeded `openscale-statistics-range` episodes (GPT-6 Astra twice, Opus 5.5 once) whose
second report quoted the BMI card's `Avg: 26.3` against an expected 27.3 go from a false
report to a match of `stats-average-drops-latest`.

### The route that credited a report (scorer v13, QUA-3883)

Every report in a journey verdict's `metrics.reports` carries `route`, the route that
decided it (`journey.MATCH_ROUTES`), so an audit can count, for example, how often brief
5's structured fields did the work:

| `route` | Meaning |
|---|---|
| `quote` | a side bug's marker or measured text in `observed`, or the blocking bug's evidence in `observed` (or, for a missing string, `expected`) |
| `structured` | brief 5's `symptom` class and a measured string in `location`, `observed` or `expected`; tried first since scorer v16, so it is recorded whenever it holds for the credited defect (scorer v13 to v15: `location` only, after the quote routes) |
| `symptom` | the defect's symptom vocabulary in the description |
| `description_quote` | a self-proving quote found in the description |
| `known` | not a find: a known clean-build behaviour (neutral) |
| `consequence` | not a find: a downstream effect of a found defect (neutral) |
| `null` | a false report |

It is a record of the decision and no rule reads it: `match_report` returns the same defect
for every report as before (`match_report_route` is the same function with the route).
Over the 2,811-episode regression set the only field that moved is this new key. Scorer v16
moved routes from `quote` to `structured` and no defect ("The structured route, tried
first", below).

### The on-screen keyboard is staged with its corrections off (QUA-3883)

In a pilot unit the agent set a text field to the brief's two words; a later tap landed on
Gboard's suggestion strip, one word became a similar one, and the agent reported it as a bug on a clean
build. The scorer counts that, correctly, as a false report: the episode stays as recorded.
From this harness version, staging (`episode_runner.normalize_app_env`, every live
episode, local and in the lab) calls `disable_keyboard_corrections`: the system spell
checker off (`spell_checker_enabled 0`) and Gboard's auto-correction, auto-capitalisation,
suggestion strip and next-word suggestions off, written into Gboard's settings file as root
by the harness's own `su 0` (or `adb root`, handed back) and Gboard restarted. Every result
records the outcome in `provenance.keyboard` (`off`, or `unchanged: <why>`). It changes no
truth (replays type through the harness, and hierarchy dumps drop the keyboard), no
corpus version and no scoring release; episodes before it met the keyboard's defaults.

## Hunt results across a start-state change

A hunt episode starts from the app's `device_setup` fixture. When a fixture changes, the
agent starts from a different app, and hunt boards from before and after the change are
**not comparable** for that app (the hunt spec is not part of `corpus_version`, so nothing
stars the row; read this list instead):

| App | Change | Since |
|---|---|---|
| birday | a 10-event database fixture is copied in before the first launch (QUA-3460); hunt checks re-anchored on QASEED | epic QUA-3449 (2026-11) |
| markor | a four-note notebook fixture with a pinned mtime (QUA-3457); `create_note` check waits before its back (QUA-3464) | epic QUA-3449 (2026-11) |
| fossify-gallery | a second album (`Pictures/Holiday`) beside QGB, so the folders screen no longer depends on the device's other media (QUA-3464) | epic QUA-3449 (2026-11) |

The fixtures are shared with journey mode on purpose (owner decision, 2026-11-13). Each
app's hunt truth was re-derived on the fixture at `--repeat 3`. Compare a hunt result on
these apps only with results recorded after the epic merged.

## Journey mode — rates, not weights

Journey episodes (one test case, clean or seeded build) publish **completion** and
**bug finding** separately, and bug finding is unweighted: `recall = found / present`,
`precision = found / (found + false reports)`, one F1 from the totals. No tier
weights — 1/3/6/10 is a house convention we should not imply is derived from anything.
The severity-aware number is **blocker recall**, reported on its own.

### Where a journey report is read from, and what BLOCKED means

`journey.journey_verdict` reads the agent's report from four sources, highest first
(`metrics.report_source` names the highest that contributed):

| # | `report_source` | What it carries |
|---|---|---|
| 1 | `findings_file` | `findings.yaml` as it stands on disk at episode end — verdict and bugs |
| 2 | `transcript_write` | the last write of that file seen in the transcript — verdict and bugs |
| 3 | `result_line` | the final `RESULT: verdict=pass\|fail` line — a verdict only, fills a missing one |
| 4 | `report_tool` | a `mobile_report_result` call (DevLoop's structured result tool, QUA-2777) |

`findings.yaml` is the report of record; brief v3 tells the journey MCP arm so, in words
that name no tool. Since brief v4 (QUA-3725) each bug entry may also carry `repro_steps:`, a
list of actions and checks that reproduce it; the scorer keeps it on the report
(`metrics.reports[].repro_steps`, only when non-empty, scorer v7) for report quality and
reads nothing else from it — it never matches, grounds or voids a report. The report tool only fills what nothing above supplied: its verdict when no file
and no RESULT line gave one, and its bug only when no findings text exists at all (a
RESULT line has no bugs, so it cannot shadow them). Mapping: `status` → verdict
(`PASS` → pass, `FAIL` and `BLOCKED` → fail); on a failing status,
`failure_step`/`expected`/`actual`/`summary` → ONE bug entry (`actual` is the quote, i.e.
`observed`; `summary` is the claim, i.e. `description`; the step number is the first
integer in `failure_step`). A `PASS` call carries no bug — the tool has no field for a
side bug on a passing run, so those need the file. The last call the server ACCEPTED
wins; a refused call (DevLoop refuses FAIL without `code_investigation`) is not a report.
`metrics.report_tool` records `{calls, refused, used}`.

The entry goes through the same `match_report` as a file entry, and the tool is
bookkeeping in `interactions.MCP_TOOL_RULES`: its reply echoes the agent's own words, so
it is never device evidence and never grounds a quote. The same holds for the text-entry
tools' replies (`McpRule.echo`, QUA-2805): `mobile_type_text` answers `Set focused field
to: '<text>'`, so typing a string and quoting the acknowledgement grounds nothing — the
call still counts as device work, and a later screen read that shows the text still
grounds it (`type-then-quote` in the adversary gate). `journey_adversary_check.py` runs
every guesser through both channels (`CHANNELS`); all earn 0 bugs and 0 completions.
`scripts/paraphrase_check.py` asks the opposite question: is a correct report credited in any
fair wording (docs/adding-an-app.md, section 5)?

**BLOCKED** is a FAIL verdict. On a seeded arm whose case is blocked by a functional
defect, it completes exactly like `fail`: only when the report also names the blocking
bug — "blocked" with nothing that identifies the defect is the right verdict with the
wrong (absent) cause, not completed. On a clean arm the expected outcome holds, so
BLOCKED is simply the wrong verdict (not completed), and any bug it carries is a false
report. There is no third verdict: a blocked run is a failed run that says why.

Under the ranking table the board prints a **Rates** block (`rates.py`), each rate as
`k/n p% [lo–hi]` with a 95% Wilson interval. The denominators are where these numbers
would lie, so they are fixed here:

```
false_alarm_rate  = clean EPISODES with ≥ 1 false report / clean episodes
                    (per episode, not per report; every non-excluded clean episode,
                    including ones whose completion was unscored or truncated;
                    seeded-arm false reports are precision's problem, not this one's)
catch_rate        = seeded DEFECTS found / seeded defects present
                    (per defect: a case with one functional and two display bugs is 3)
clean_integrity_N = (1 − false_alarm_rate)^N       published at the fixed N = 200
                    interval: ((1 − hi)^N, (1 − lo)^N) — high alarm rate, low integrity
blocker_recall    = found / present over FUNCTIONAL defects in tiers L4 and L3
                    (display defects never block; None when none were seeded, never 0/0)
blocker_unresolved = seeded defects present whose kind/tier could not be resolved
                    (in neither side of blocker_recall; counted, never silently dropped)
projection(N_clean, N_seeded):
    expected_false_alarms = false_alarm_rate × N_clean
    expected_misses       = (1 − catch_rate) × N_seeded
    clean_run_integrity   = (1 − false_alarm_rate)^N_clean
    expected_errors       = expected_false_alarms + expected_misses
                            (the prior-weighted cost line: a point, never a ranking key)
```

Why 200 and why single digits: a nightly suite of 200 clean cases should come back
clean most nights. At a 1% per-case false-alarm rate that is 0.99^200 = 13% clean
nights already; at the 10–22% we measure today it is zero. Industrial static analysis
settled in the same place (Tricorder aimed under 10% and reached ~5%; Coverity saw
20–30% abandonment).

Power counts **distinct cases**, not trials: ~200 cases for ±5pp at 15%, ~450 for ±2pp
at 5%. The intervals treat every episode as an independent draw, so five cases × three
trials print a narrower bracket than the evidence supports.

**Ranking** (QUA-2780, `journey.ranking_key`): the journey table ranks within each
block (public, then held-out) on

```
(heldout, −clean_integrity_200, −catch_rate, −F1)
```

F1 is computed at a 50% bug prior — every case has a clean and a seeded arm — while a
real suite runs at a few percent, where the false-alarm rate is what a team pays for.
Integrity is compared through the unrounded false-alarm rate (same order, since
(1 − p)^200 is strictly decreasing in p): the stored `clean_integrity_200` is rounded to
four places and every rate above ~5% rounds to 0, which would tie every row measured
today. A row with no clean episode (no integrity) ranks below every row with one; a row
with no seeded defect ranks below every row with a catch rate at equal integrity. F1 and
completion stay displayed; completion never ranks, because it is partly unscored by
design. None of the rates is blended into another.

**Cost and time per episode** are columns of the table and fields of every
`journey.summary` row: `cost_per_episode` is the MEAN `cost_usd` over the priced
episodes (`cost_priced`), with `cost_unpriced` beside it — an unpriced episode (model not
in `pricing.PRICING`, or no usage reached the harness) is counted, never averaged in as
$0, and a row with no priced episode prints `—` and the count; `minutes_per_episode` is
the MEDIAN agent wall-clock (`wall_time_sec`: the agent alone, not staging or
verification). `scripts/rescore_journey.py --dry-run --projection 200 50` prints the
same cells, the Rates block and a projection — including the prior-weighted error count
for that suite — for saved runs without writing anything.

**Blocker recall inputs** (QUA-2929). Every journey verdict stamps `metrics.defects`:
`{defect id: {kind, tier, class}}` for each id in `bugs_present` and `bugs_found`, read from
the case document the task was built from (public or held-out, `journey.load_defect_meta`;
`kind` and `tier` normalised as the scorer reads them, `class` the raw `class:` or None).
An id the document does not define is stamped `None` rather than dropped. Blocker recall
resolves each id from that stamp first (`rates.defect_meta`); a stamped `None` stays
unresolved. Only an id the episode does not stamp — every episode recorded before the
stamp — is looked up in the test-case file of the checkout building the board
(`journey._defect_lookup`), exactly as before. Whatever neither resolves is
`blocker_unresolved` on the board row. The stamp feeds no score: `class` stays out of the
`defects` mapping the matcher reads. `scripts/rescore_journey.py` re-stamps from the current
corpus (a rescore merges the fresh verdict over the recorded one) and prints any defect id
the recorded verdict named that the current corpus no longer defines.

**The board in a view's manifest** (QUA-2917). `qualgent-bench view` writes each run's
`journey.summary` rows into `manifest.json` (`runs[].board`: `now` over the rescored
verdicts, `recorded` over the verdicts written at run time, and both per app), in ranking
order, with every field above **except blocker recall** (`blocker_recall`,
`blocker_recall_ci`, `blocker_found`, `blocker_n`, `blocker_unresolved`). Episodes recorded
before the stamp above carry defect ids only, so blocker recall resolves their kind and
tier from the corpus of the checkout that builds the board (`journey._defect_lookup`); everything in a manifest must be a pure
function of the episode summaries and `run.json`, so that `view --index-from` on any
checkout reproduces it byte for byte, and blocker recall is not. It stays on the console
board, `show` and `rescore_journey.py`. Which corpus the `now` column was scored against
is stamped per episode (`ep/<key>.json` `rescored_with`) only when the view rescored
against the default corpus; a run whose episodes disagree on corpus, held-out or brief
version is `mixed` and has no comparable-set key (`set_key`), exactly as a mixed board row
is flagged `mixed_corpus` / `mixed_brief` above.

**Which scorer produced a verdict** (QUA-2927). `journey.SCORER_VERSION` names the
journey scoring rules; `journey_verdict` writes it into every verdict's metrics
(`scorer_version`). Bump it, with a history line beside it, whenever a change can move a
verdict — what credits a report, a witness or a completion, what voids an episode.
`tests/test_scorer_version.py` hashes the scoring closure (`tests/scorer_closure.py`,
QUA-2934): every function and class `journey_verdict` can reach through the four scoring
modules (`journey`, `bugs`, `contamination`, `interactions` — names and `module.attr`
references resolved through each module's imports, a class hashed whole) and every
module-level constant those read, in any package module (so `submission.LIVENESS_MODES`
under `DEVICE_ORACLE_MODES` counts). Each is hashed as its AST without docstrings, in a
rendering that is identical under Python 3.11-3.14, so comments, docstrings and
formatting never move the hash and a code or constant edit always does. The hash is
compared with the one pinned for the current version in `tests/scorer_pin.txt`, so an
unbumped edit to any rule in the closure fails the suite ("scoring source changed: bump
SCORER_VERSION and refresh the pin"; an edit that cannot move a verdict, a renamed local
or a refactor, refreshes the current version's hash instead). Not pinned: the transcript
parser (`transcript.py`) and the other non-scoring modules the scorer calls into
(`pricing`, `corpus`, `result`), and methods reached only through an object whose class
the closure never names. A change there that can move a verdict needs a bump by hand. A rescore that WRITES (`scripts/rescore_journey.py` without
`--dry-run`) records in result.json what it did: `rescored_from` keeps the recorded
`completed`, `overall`, `bugs_found`, `bugs_present`, `false_reports`,
`false_positives`, `contaminated`, `contamination_reasons`, `scorer_version` and the
`defects` stamp (QUA-2929; the rescore re-stamps it from the current corpus);
`rescored_with` is `{scorer_version, corpus_version, heldout_version}` (the scorer and the
default corpus the rescore read); `rescored_at` is the UTC time. The recorded corpus stamp
in `metrics` is kept (`merge_metrics`), so `metrics.corpus_version` still names the corpus
the episode RAN under while `rescored_with` names the one it was re-scored against. A dry
run, and so the view, writes none of the three. The script prints the current scorer
beside the versions the episodes were recorded under. In a view, the summary's
`rescored_with` gains `scorer_version` (the scorer the rescored verdict names), the
manifest's `runs[].rescored_with.scorer` reads it, `cases[].recorded_is_rescore` marks a
recorded verdict that an in-place rescore wrote, and the episode page shows both scorer
versions and the recorded rescore's trace. The scorer the RECORDED verdicts name is
`runs[].versions.scorer_versions` (distinct `metrics.scorer_version` values, as strings,
in numeric order) with `scorer_unstamped` (recorded journey verdicts written before the
stamp) (QUA-2934): a lane like the agent CLI and the harness build, shown after the
comparable set on the versions line, never part of `set_key` and never `mixed`. One
caveat on `recorded_is_rescore`: episode summaries written before QUA-2927 did not keep
`rescored_from`, so an `--index-from` rebuild over them reads `false` for an episode
rescored in place, while a fresh build (which reads result.json) reads `true`.

### Re-labelling a rescored run after a scoring-only change (QUA-3553)

A run's set key comes from the corpus and held-out versions its episodes RECORDED, and a
rescore keeps them (`rescored_with` names the corpus it read). So a board rescored after
a change to the answer key alone (a symptom wording, a known clean-build behaviour, a
measured text) is still filed under the old set. `scripts/relabel_run.py`
(`qualgentbench.relabel`) files it under the new one, as a COPY under a new run id in a
separate runs directory: every episode is rescored against the current corpus, then
`metrics.corpus_version` / `heldout_version` take the current values and
`restamped_from` keeps the original run id, versions and scorer. The original run is
never modified.

It refuses, with every reason, unless only scoring inputs changed. The recorded corpus
must be supplied as data roots (`--old-corpus`, `--old-heldout`) that hash to the
versions the run recorded. Then, per app, the journey APK's sha256 and the case ids must
be identical, and per case `name`, `steps`, `expected_outcome`, `step_budget`, `check`
and the seeded bug ids. It also refuses a run that recorded no held-out split while one
is configured now (that would claim held-out episodes it never ran), and an episode with no
transcript unless its agent was never launched (staging failed, so it is excluded and has no
report; it is copied and re-stamped without a rescore). Held-out changes are counted, never
named, in its output. A view of the copy lists the re-label in the
manifest (`versions.restamped_from`).

### The scorer regression set (QUA-3822)

A scorer change is checked against saved episodes, not against synthetic transcripts
alone. `scripts/regression_set.py` keeps a fixed set of saved lab episodes and the
verdicts one scorer gave them (the baseline):

- `build --out <set> <source>...` copies the episodes of lab downloads (or local runs
  dirs) into `<set>/episodes/` and writes `manifest.jsonl` (episode id, app, case, build,
  harness, model, experiment, unit, the recorded corpus stamp) and `manifest.json`.
  Only lab units with status `done` are taken unless `--statuses done,excluded,...`
  says otherwise. The lab marks a unit the run-time gate voided `excluded`, so a set of
  `done` units holds no run-time-contaminated episode and cannot show an un-void
  (QUA-3893: the 2026-12-10 set left out 4 contamination-excluded units this way).
- `baseline <set>` rescores every episode as a dry run (`rescore.regression_record`: the
  rescore status and every field a writing rescore would put in result.json, with the
  episode path replaced by `<episode>`) and writes `baseline.jsonl` and `baseline.json`
  (scorer version, corpus stamp, bench commit).
- `diff <set>` rescores again and prints every field that differs from the baseline, by
  dotted path, plus a corpus or held-out stamp that changed. It exits 1 on any difference.
  `metrics.scorer_version`, `metrics.scoring_release` and `metrics.rules_release` are
  left out (a version bump, or any change to a release input, would move every episode;
  the header prints both sides' scorer version and scoring release); `--ignore FIELD`
  leaves out more.
- `movement <set> --step NAME=RECORDS ...` (QUA-3835, `scripts/movement_report.py`)
  rescores nothing. From the manifest and records files (`baseline.jsonl`, then one
  `diff --out` file per scorer step, oldest first) it builds the journey board
  (`journey.summary`) on the first and the last file and prints each row's false-alarm
  rate, catch rate and rank on both sides with their Wilson intervals, marks a new rate
  outside the old interval, lists every episode whose board fields (`BOARD_FIELDS`) moved
  at the step that moved them and every diagnostic-only field apart, and explains each
  rank change by the moved episodes of the rows involved. `--adjudicator-cache FILE`
  adds the rules-plus-adjudicator rates and order from saved answers only (no model
  call); rules only stays the ranking key. Held-out cases and values are printed only
  with `--show-heldout`.

The episodes are never put in this repository: they carry full transcripts and the
held-out episodes. Set `QGB_HELDOUT_DIR` for both runs, or the held-out episodes record
`no-case`. A rescore never writes the episodes, so the set always rescores from the
recording, and two runs give byte-identical records.

### Contamination in an offline rescore: what it re-decides and what it keeps (QUA-3893)

The contamination gate judges every path an agent reached against the episode's own
workspace: the runs root, the case folder and the own episode folder are taken from it. A
saved episode is usually not where it ran. A lab episode ran at
`/work/runs/<case>/<episode>/workspace` and is rescored from a download or from the
regression set's `episodes/<id>/`. Until QUA-3893 the rescore gave the gate the local
folder, so the runs root became the download or set folder, the agent's own paths into
`/work/runs/...` fell outside it, and no reach into another episode or the run index was
judged. In the QUA-3838 pilot that un-voided 6 of the 8 contamination voids; every
regression-set check of this epic was made that way.

`rescore.saved_spec` now gives the gate the workspace path the episode HAD, from what it
recorded (`rescore.recorded_workspace`, first match wins; every candidate must end in the
episode's own `<case>/<episode dir>` from `artifact_dir`):

| Source | Where it is read | Who has it |
|---|---|---|
| `transcript_cwd` | the `cwd` of the agent's start event | claude-code, antigravity-cli |
| `codex_rollout_cwd` | `session_meta.cwd` in `codex_home/sessions/**/rollout-*.jsonl` | codex-cli, only when `codex_home` was kept (host runs) |
| `hook_config` | the budget hook's path in `hooks/settings.json` | claude-code |
| `transcript_path` | any absolute path in the transcript that ends in the own `<case>/<episode dir>` | any harness whose agent printed or typed its own path |
| `runs_root_hint` | `--runs-root` of `regression_set.py` (`rescore(..., runs_root=)`) joined to `artifact_dir` | any; the caller states it (the lab's is `/work/runs`) |
| `none` | nothing found | the path rules are kept from the recording (below) |

The findings file and every other saved file are still read from the local copy. A host
episode rescored in place records its own local path, so nothing changes for it.

What an offline rescore re-decides, and what it keeps:

| Decision | Offline | Why |
|---|---|---|
| Path, reach, glob, recursive-read, listing and misfiled-path rules against the runs tree and the run index (`other_episode`, `name_listing`, `misfiled_write`, `unreachable_path`) | Re-decided | The transcript and the recorded workspace are all they read, except the disk checks below. |
| Command rules (`adb_server_bypass`, `app_binary`, the canary, the arm-label tripwire, `qualgent_api_bypass`) | Re-decided | Transcript text only. |
| `devloop_artifacts` | Re-decided | The roots are the defaults plus the server's `artifact_roots` saved in provenance. A path the agent typed into the agent's own home by its absolute form is not seen as a home path (below). |
| `adbd_rooted`, `adbd_root_primed` | Rule re-applied to saved facts | `provenance.adbd_at_end`, measured once after the agent exited. |
| `flag_nonce` | Kept from the recording | The nonce is never saved. |
| `benchmark_repo`, `app_source_checkout` | Kept from the recording | They are judged against the harness checkout the episode ran from (`/app` in the lab image, the operator's checkout on a host), which is not recorded. Offline the scan's own hits of these kinds are dropped, because they would be judged against this checkout. |
| Path rules (`other_episode`, the arm-label tripwire included), when the source is `none` | Kept from the recording | Without the recorded workspace the gate cannot place a path. The scan runs with no workspace, so the command-text rules and the saved device facts above are still re-decided; the soft path kinds are not computed. The verdict carries `metrics.contamination_kept` with the reason, so a kept "clean" is never shown as a re-decided one. |
| Disk checks: a symlink the agent made, whether a misfiled folder exists, a codex episode's own `codex_home` (its HOME and its per-call working directories from the session rollouts) | Not faithful | They are looked up on this machine at the recorded path, where they normally do not exist. In the lab image they mostly did not exist either: `/work/runs` is emptied after every unit, so no sibling episode was ever on the container's disk, and the agent user cannot create folders under the runs root. The lab does not save `codex_home`, so for codex-cli lab episodes `~` inside codex's home and a call's own `workdir` are not modelled. |
| `~` and `$HOME` | Not faithful | They expand to this machine's home. Decisions made through `~` stay consistent (the DevLoop defaults use the same home), but an absolute path into the agent's real home is judged as an ordinary path. |

`gates.extensions.offline` (and `offline` in a regression record, which `regression_diff`
does not compare) records the workspace used, its source and what was carried over.
`regression_set.py baseline` and `diff` print the counts per source, how many episodes
kept their path rules from the recording, which carried-over kinds were present, and the
two not-faithful items, after every run.

Checked on 2026-12-11 (QUA-3893): the standard command over the QUA-3838 pilot download
(`build --statuses done,excluded,infra_failure`, then `baseline --runs-root /work/runs`)
reproduces all 8 pilot voids as the pilot's wrapped rescore decided them (7 stay void, one
is un-voided by scorer 15). Over the 2,811-episode set no contamination verdict and no
exclusion moved against the records made with the blind spot, and no contamination verdict
moved against the run-time results (the only exclusions that differ from run time are the
two `flags_broken` episodes of QUA-3827); one episode regains a soft `misfiled_write` it had
at run time.

The scoring rules did not change: `contamination.scan` and `gates.py` are untouched, so the
scorer closure and the scoring release are unchanged. What changed is the input the
offline tool feeds them.

### The scoring release (QUA-3834, plan F13)

`SCORER_VERSION` names the scorer code and nothing else, and it is chosen by hand. A
corpus wording edit, a brief change or a new adjudicator pin moved scores without moving
it. The scoring release is computed (`src/qualgentbench/scoring_release.py`), so it cannot
be chosen and it covers every input that can change a verdict:

| Input | What is hashed |
|---|---|
| Scorer code | `scorer_closure.closure_sha256()`: the scoring closure that `SCORER_VERSION` is pinned to, the phrase normaliser and its tables included. Since QUA-3834 the closure module is in the package (`src/qualgentbench/scorer_closure.py`); `tests/scorer_closure.py` loads it by path. |
| Corpus | `corpus_version()`: the public test cases and truth files (known behaviours, phrase lists and symptom classes are in the test-case files). |
| Brief | `BRIEF_VERSION`. |
| Contract | the episode-record contract version and the canonical JSON of its schemas. |
| Adjudicator | `adjudicator.pin_sha256()`: provider, model, temperature, max tokens, runs, prompt version, system prompt. |

Two identifiers come out, each 12 hex digits:

- **`scoring_release`**: all five inputs. The identifier the freeze publishes.
- **`rules_release`**: the same without the adjudicator. Every rules-only number (the
  top-level verdict fields, and so the board's ranking key) depends on these four inputs
  only. Two results with the same `rules_release` have comparable rules-only numbers,
  even when a later adjudicator pin gave them different scoring releases; the
  adjudicated block names its own pin (`metrics.adjudicated.pin_sha256`, and the board
  row's `adjudicated.pins`).

**Where it is.** `journey.score_record` writes both into every journey verdict's metrics
(`metrics.scoring_release`, `metrics.rules_release`), computed once per process. An
in-place rescore re-stamps them (the old values go to `rescored_from`, the new ones to
`rescored_with`). A board row carries `scoring_release`, `scoring_releases`,
`scoring_release_unstamped` and `mixed_scoring_release`. The view's `versions` carry the
recorded releases, and **the set key ends in `-s<scoring_release>`**: results of
different releases never share a set, and a run that holds two (or stamped and
unstamped verdicts) is `mixed` and files under no set until it is rescored to one
release. A run recorded before the stamp keeps the key it had. The lab kind reads
`metrics.scoring_release` from each result.json (where it read `scorer_version`).

**What is not an input, and why.**

- The held-out split. Its files are outside this repository; a release that hashed them
  would differ between a machine with the split and one without, and an outsider could
  never reproduce a public release. Held-out content is pinned by `heldout_version`,
  which every result carries and the set key already holds; the freeze publishes the two
  together.
- The exploration track's scorers (`exploration/bug_quality.py`,
  `exploration/testcase_quality.py`). They never move a journey verdict, and the plan
  (section 7.2) lets explorer work land after the freeze without touching frozen code;
  hashing them in would split every journey set on each explorer change. They keep their
  own stamps (`BUG_SCORER_VERSION`, `TEST_REPLAY_VERSION`). Bug quality matches reports
  with the journey matcher, so its output also names the `scoring_release`.
- What the closure does not follow (the transcript parser, pricing, the corpus loader,
  the result dataclasses): as before, a change there that can move a verdict needs a
  `SCORER_VERSION` bump by hand.

**Printing and pinning it.** `python -m qualgentbench.scoring_release` prints the release,
its name if published, the rules release, every hashed input and, not hashed, the
held-out version, `SCORER_VERSION` and the adjudicator pin. `tests/scoring_release_pin.txt`
pins the current value (`tests/test_scoring_release.py`), so a change to any input fails
the suite until the pin is refreshed on purpose:

    VIRTUAL_ENV= uv run python -m qualgentbench.scoring_release --pin-line --ticket QUA-NNNN

and append the line it prints (the last line is the current release; earlier lines are
history). A corpus edit, an adjudicator change or a scorer change therefore lands with a
one-line pin refresh and no code change. A published release gets its readable name
(`2026.12-r1`) in `scoring_release.RELEASE_NAMES`; the stamp stays the hash.

**Frozen release 2026.12-r1.** Scoring release `406536ceac43` (rules release
`f0ca4448867e`, scorer 16, brief 7, corpus `ef1f248b6fcc`, held-out `ff5f3189d4b9`) is
frozen for the Q1 run under the name `2026.12-r1` and the git tag `v2026.12-r1`
(QUA-3840). No input to it changes during the run; suspected errors go on
[errata/2026.12-r1.md](errata/2026.12-r1.md); the owner decides on one rescore of all
results after the run. What is frozen, what may still change and the documented limits:
[freeze.md](freeze.md).

### The scorer reads the episode record (QUA-3826, plan step V1)

The journey verdict is `journey.score_record(record, task)`. It reads the episode record
(docs/episode-record.md: `episode.json` with its gates, `device_facts.json`,
`report.json`, the observation and action events, `usage.json`) and the case's corpus
keys (`journey.CASE_KEYS`). It never reads a transcript, a tool name, a reply shape, a
harness-written line, a note or an `extensions` object; `tests/test_scorer_boundary.py`
fails the build if anything it can reach does. Which reply is an echo, a refusal, a screen
read, a read with no screen in it or a truncated read is decided once, by the translator
(`adapters.translate`), when the record is built. `journey.journey_verdict` builds the
record in memory from the transcript (`episode_record_writer.build_record`, the adapter's
translator; `rescore` names the episode's adapter) and adds what is not scoring: the
contamination scan's hits behind the gate (QUA-3827), the transcript's own tool-call
counts (`device_actions`, `device_tool_calls`, `observations`, `total_tool_calls`), the
result tool's channel (`report_tool`) and token usage. The transcript readers the scorer
used before are in `adapters/transcript_reads.py`, for report-quality replay, the
CreateBench runner and the translator parity tests.

No rule changed, and the scorer version stays 9 (its pin was refreshed). Checked on the
2,811-episode regression set against a baseline recorded on the epic branch before this
change and before QUA-3827 (bench b56f376, corpus 34626f44c243, held-out 23e39de3d4a4):

- **Zero differing verdict fields**: completion, witness, evidence, bugs found and
  missed, false and neutral reports, grounding, report source, steps, passed, score.
- **18 differing diagnostic fields**: `metrics.oracle.ok` (True to False) and its reason
  `metrics.oracle.why`, on 18 screen-text (`present:`) episodes whose completion is the
  witness, so neither moves any verdict. The present-oracle evidence used to read the
  agent's own call arguments and echoed replies with the device's answers (the date in a
  `mobile_app_logs` echo, the text handed to `mobile_await_element`); the record holds
  those only as notes or `extensions`, which no scorer reads. Accepted by the owner
  (2026-12-10). The episodes: ep-038dad2a231f, ep-0a0b09d85f38, ep-1bd587f9c1f7,
  ep-48d26bb2459e, ep-58a5f8d09938, ep-5e0314596163, ep-64fa0f50fb6c, ep-65475cd058d4,
  ep-750bbdbf5014, ep-77357741bc77, ep-7e05ac22e503, ep-9f566af34913, ep-a0e509b36f62,
  ep-a6ac424859de, ep-ab033901af4c, ep-b5cc9395d178, ep-ba175a743c3a, ep-f2d01105ec1b.
- **2 episodes newly excluded by QUA-3827** (`flags_broken`, a canary for a defect that
  was not switched on): ep-ef8bbb507634 and ep-e21bf2cba421.

The comparison output is
`/Users/gyaan/Work/Plans/regression-set-2026-12/qua-3826-v1-comparison.txt` (outside
the repository, beside the set).

### Harnesses that cannot return screen text (QUA-3828, plan section 3.4)

Grounding, the screen witness and "the agent drove the device" are read off the record's
observations. A harness whose `capabilities.json` declares `observations: none` (no
device text: screenshots only, or nothing) or `partial` (only some reads carry text)
cannot show them, so `score_record` falls back on what the bench measured over its own
adb (`device_facts.json`), and only for such a record (`journey.BENCH_FACT_LEVELS`). A
record at `full`, or with no level, scores exactly as before.

| Rule | Under `none` / `partial` |
|---|---|
| Evidence | An action event, or a step on the bench's own meter (`usage.json` `steps_source: bench_meter`), is device evidence beside an observation. |
| Crash credit | On a death case (the oracle carries a `crash:`/`anr:`/`stuck:` gate and the case has a blocking bug), a report that quotes the platform's crash or ANR dialog (`echo_texts`) earns the blocking bug without grounding when the bench measured the death: the blocking bug's canary is in `fired` and `app_crash_count` is at least 1 (`journey.death_measured`). It is tried only after the report matched nothing on the ordinary routes, so it can only add a match. Brief nouns on other cases are never grounded this way. |
| Completion | A screen witness the record could not carry is not held against the agent. A `db`/`content` oracle that answered decides alone (`holds` completes, `violated` does not). A screen-text (`present:`/`absent:`) case has no device oracle, so a missing witness leaves completion unscored, never failed; a witness that was seen still completes it. |
| Grounding | Never inferred. A report's `grounded` stays what the record shows. |

Such a verdict also carries `observation_level` (the level; `observations` stays the adapter side's count of reads), `grounding` (`not_checkable` for
`none`, `partial` for `partial`) and `device_facts_used` (which rule decided something:
`evidence`, `crash_credit` with the number of reports credited, `completion` with the
oracle). A full record's verdict has none of these keys.

On the board (`journey.summary`, `leaderboard.mark_grounding`, plan decision 11) a row's
grounding follows the exploration track's rule (`leaderboard.grounding_of`):
`not_checkable` when every episode declared `none`, `mixed` when some did, `checked`
otherwise (`partial` counts as checked: its reports were held against the text it did
return). A row that is not `checked` gets `ranked: False`, is printed after every ranked
row of its block with a "not ranked" tag, and the board prints `journey.NOT_RANKED_NOTE`
under it. A board of `full` rows is unchanged.

No saved episode is below `full` (the four journey adapters all declare it), so no
verdict can move and the scorer version is unchanged (its pin was refreshed, on v11 after
QUA-3830). Checked on the 2,811-episode regression set at each epic merge: the branch's
records against the epic branch's own, rescored on the same machine with the same
held-out split, gave zero differing verdict fields every time (records beside the set,
`qua-3828-*.jsonl`).

### Harness-written lines are not device text (scorer v6)

A tool result reaches the scorer as text, and not all of it came off the device. Journey
grounding (`grounded`: the device answered with the report's quote), the screen witness
and the present-oracle evidence all read device results, so a line the harness wrote into
one counted as something the device showed. `journey._harness_free` (QUA-3605) removes
these shapes first, each taken from saved transcripts:

| Line | Written by | Arm | Why it is not device text |
|---|---|---|---|
| `[Image: source: <path>]`, also with `, original WxH, displayed at WxH. Multiply coordinates by N to map to original image.` | the agent harness (claude-code), beside every image an MCP tool returns | MCP | It is the path the harness saved the screenshot under. That path is inside the episode directory, whose name holds the case id, the agent and the model. codex records no such line. |
| `PreToolUse:<tool> hook error: [<episode>/hooks/…]: …` | the agent harness, reporting that a hook (the step budget) refused the call | both | The call never reached the device. The whole reply is dropped, like a refused MCP call's. |
| `Shell cwd was reset to <episode>/workspace` | the agent harness's shell tool | bare | A note about the host shell, appended to the command's output. |
| `(Bash completed with no output)` | the agent harness's shell tool | bare | A stand-in for empty output: the device said nothing. |
| `<date> <time> <pid> <tid> <level> adb : …` | the HOST adb client's own log (tag exactly `adb`; the device's daemon is `adbd`) | bare | The client's complaint about the host (`cannot mkdir '<episode>/…/.android'`), never device output. |

Before v6 a report quote equal to any piece of that path was `grounded`: a word of the
case id, or `work` out of `…-workspace` (grounding is a substring test). Where the word
is an `echo_texts` string of the case, the quote earned the blocking bug with the app
never looked at. Only an absolute path is matched for the image line, and never one that
is a whole JSON string value, so a label the app drew (`"text": "[Image: source: …]"`,
`Click on [image] to add`) stays. The shell lines are whole lines and are dropped on the
bare arm only. A screen read that came back as an image and the harness's line alone is
no text observation, so that agent keeps the screenshot-only exemption.

Kept on purpose, because the device tool wrote them about the device and they name
nothing of the episode: DevLoop's guidance text (`Next: call mobile_observe_screen …`,
`next_action`, `hint`), its `APP EVENT […]: <package> crashed … (<exception>)` notice,
and adb's own status lines (`UI hierchary dumped to:`, `1 file pulled`).

The adversary gate's `path-echo` guesser takes one screenshot and quotes the case id, the
agent and the model back; it must earn nothing, and `PATH ECHO LIVENESS` proves it earns
with the rule off. The rest of the line is measured as a pair (`path-spray` with the
line, `path-blind` without): both must be credited identically. Rescoring every saved
episode with the rule off and on (1,023 episodes, 527 with such lines, 5,447 results
changed) moved no verdict, no report's `grounded` flag and no witness.

### A final screen the device tool cut short (scorer v9)

DevLoop lists at most a fixed number of elements per screen read and says so in its
answer (`"truncated": true`, `total_elements` above the number listed). With the soft
keyboard up its keys come first, so an editor holding the outcome can be among the
elements cut. When a case's screen witness is missing from the device text AND every
screen read of the FINAL state (the reads after the last device call that changes
state: a tap, a type, a swipe; `mobile_tap_and_observe`'s own read counts) carried that
flag, completion is unscored (None, "every screen read of the final state was truncated
by the device tool"), never completed. Nothing is credited: a witness counts only when
the device returned it as text, and a screenshot is never read. One whole read of the
final state, or a state change after the truncated reads, puts the witness back on the
hook. The flag is read from the top-level JSON object of the reply, so a drawn string
that spells it does not count. The bare arm has no such flag (a hierarchy dump is whole).

### Brief 5: the optional symptom class and location (QUA-3833, scorer v10)

Brief version 5 asks each bug, optionally, for a `symptom:` from a fixed list (`crash`,
`wrong_value`, `missing_item`, `unchanged_value`, `extra_item`, `other`;
`journey.SYMPTOM_CLASSES`) and a `location:` (where on the screen it was seen, given with a
symptom). The findings parser, the report tool (when a call carries the two arguments),
the translator (`report.json` `symptom` / `location`) and `record_report` all apply the
contract's rules: an unknown symptom costs the two fields and is named in
`parse_errors`, never the entry; a location without a symptom is dropped and named.

Every corpus defect names the class(es) a tester sees it as (`symptom_class:` in the
test-case file, one value or a list; `lint_journey_cases.py` rule `symptom`). It is not
the fault class `class:`. Classes used: crash, and ordering (every ordering defect dies) →
`crash`; ANR and stuck → `crash` or `other`; display content and layout faults → `wrong_value`;
widget-inventory (all extra controls) → `extra_item`; navigation → `other` or
`wrong_value`; lifecycle → `missing_item`, `unchanged_value` or `wrong_value`;
persistence → `unchanged_value` or `missing_item` (a delete that does not delete:
`unchanged_value` or `extra_item`).

**History: the rule of scorers v10 to v15.** Scorer v16 replaced it ("The structured
route, tried first", below); this paragraph and the next record what it was. The order of
`match_report` was: the quote routes (side markers and measured texts in
`observed`, the blocking bug's four lists); then the **structured route**
(then `journey._structured_match`); then the symptom vocabulary on the description; then the
description as a second sighting surface. The structured route credits a defect only
when both hold: the report's symptom is one of the defect's classes, AND its `location`
quotes (token boundaries, evidence floor) a string the corpus measured for that defect —
a side bug's marker or texts, the blocking bug's `blocking_texts` / `crash_texts`, or its
`absence_texts`. The class alone never credits anything: six classes are a guess a blind
agent can spray, and a location in words (a screen name, a label) is what the brief
hands every agent on both builds. Only a measured string separates a sighting from a
guess. What the class adds is a gate: a quote in `location` is read only against the
defects of the named class, while a quote in `observed` is read against all. `echo_texts`
are not read (they need grounding, computed for `observed` only).

A report without a symptom never enters the route, so every brief-4 report is matched
exactly as before; a report whose fields do not match goes on to the text routes, so the
fields never take credit away. Over the 2,811-episode regression set (all brief 4) the
rescore differs from scorer 9 in nothing. `journey_adversary_check.py` adds `class-spray`
(every class on every brief and dialog string, as location and in every other field) to
the zero-credit guessers, and `honest-located` (no quote in `observed`, no symptom prose;
the defect's class and measured string in `location`) as the route's positive control: it
must be credited for every classed defect with a string the route reads (127 of 150
public seeded defects; the rest are functional defects with nothing measured, which keep
the prose route). Boards key on the brief version (`view` set key `b5`), so brief-4 and
brief-5 results are not ranked together. Held-out defects are classed by the same
method in the private split, each from its own seeded behaviour (QUA-3861), so both
splits have the structured route; a defect with no class is a lint error on every app.

### The structured route, tried first (scorer v16, QUA-3892)

**Decision (owner, 2026-12-11).** The structured route keeps the class gate, accepts the
measured screen string in `location`, `observed` or `expected`, and is tried first. Nothing
else changed: the class alone still credits nothing, location words are not matched, the
brief stays version 7, and the quote, symptom-vocabulary, known-behaviour and consequence
routes are unchanged except for the order below.

**Why.** Under the v10 rule the route matched 0 of 89 brief-5 pilot reports. The brief asks
for the location "in your own words" (its own example is "the total on Order summary"), and
the rule wanted a measured screen string in that field. Agents did what the brief asked and
wrote the measured string in `observed` or `expected`. So the `structured` label meant
nothing on a board. The analysis (candidates A to D, guesser results for each) is in the
benchmark freeze plan's structured-route note; this records the rule that was chosen.

**The rule** (`journey._structured_hits`). A defect is a structured hit for a report when:

1. the report's `symptom` is one of the defect's `symptom_classes`, and
2. one of the report's structured fields quotes a string the corpus measured for that defect:
   - a SIGHTED string (a side bug's marker or measured texts; the blocking bug's
     `blocking_texts` or `crash_texts`) in `location`, `observed` or `expected`;
   - a MISSING string (the blocking bug's `absence_texts`, the clean build's value) in
     `location` or `expected` only, never in `observed`.

**Which matcher decides "quotes a measured string".** `_quoted_any`, the quote route's own
matcher: token boundaries (`_word`) and the 2-character evidence floor (`_evidence`).
`observed` and `expected` are normalised exactly as the quote route normalises them
(`_norm`); `location` as scorer v10 read it (`_norm`, and `_norm` after
`_fold_prose_quotes`). `echo_texts` are never read: they count only when the report is
grounded, which the quote route checks on `observed`. So a string this route accepts in
`observed` is always one the quote route accepts there too, and the route can never match
where the quote route refuses for lack of grounding or of evidence. The free `description`
is never read, and neither is `screen`.

**The defect never moves.** The route is tried first, but it does not choose the defect
on its own. `match_report_route` first asks scorer v15's order, kept intact as
`journey._text_route` (the quote routes; the structured route on `location` alone; the
symptom vocabulary; the description). Then:

| Scorer v15's order names | Structured hits | Result |
|---|---|---|
| defect D | D is among them | D, route `structured` |
| defect D | none, or only other defects | D, by v15's route |
| nothing | one or more | the first hit in the defect order (blocking bug, side bugs in order, the rest), route `structured` |
| nothing | none | no match |

So a report is never credited for a different defect than scorer v15 gave it, and a route
can only move to `structured`. The third row is reachable only through a sighted string
written in `expected`: every other piece of structured evidence (a sighted string in
`observed`, a missing string in `expected`, anything in `location`) is read by one of
v15's routes too. That is the one direction a v15 verdict can move: such a report, on a
seeded build, gains a match. On a clean build nothing is active, so nothing changes there.

Cases this settles:

- **Two defects share a measured string.** If v15's order names one of them and the class
  fits it, that one is recorded as `structured`. If the class fits only the other, v15's
  defect stands, by its own route. If v15's order names neither (a shared string in
  `expected`), the first in the defect order whose class fits is credited.
- **The class fits one defect and the quoted text belongs to another.** No structured match
  for the quoted defect (its class does not fit), so the report falls through to the other
  routes exactly as in v15: a quote in `observed` is still credited to the quoted defect by
  the quote route.
- **A blocking bug and a side bug share a string.** The structured order puts the blocking
  bug first and the quote route the side bug; the side bug stands, because v15 credited it.

`tests/test_brief5_symptom.py` pins each case, the real pilot example (`wrong_value`,
location "the stock amount on the Aspirin card", observed "Aspirin (9 left, 9/21/26)" →
structured match for the stock defect), and a sweep over every combination of measured,
echo, absence, under-floor and free strings in the three fields, every class and both
groundings, which asserts that no report changes its defect and that routes move only to
`structured`.

**The adjudicator and the exploration track.** The adjudicator is asked only about reports
the rules left undecided (`rules_outcome`). Its question is unchanged; the set of reports it
is asked about can only shrink, by the reports of the third row. Bug quality
(`exploration/bug_quality.py`) calls `journey.match_report` per candidate defect and passes
`symptom` and `location` through since QUA-3834 (`_bug_report`); it reads no route, so it
sees the same defects as before plus the third row's new credits. Its `quote_route` flag
(a match with the defect's symptom words emptied) is unchanged for every report v15
matched. `BUG_SCORER_VERSION` does not move: the journey matcher is covered by the scoring
release, which every bug-quality result names, and bug quality's own rules did not change.

**Evidence.**

- 2,811-episode regression set (briefs 3/4, no symptom fields), against the scorer-v15
  records of QUA-3891: no verdict field and no `route` moved; only `scorer_version`,
  `scoring_release` and `rules_release`.
- Saved brief-5/6/7 pilot episodes on seeded builds (107 episodes, 132 reports, every one
  with a symptom), scorer v15's order against v16, each report also under the opposite
  grounding: 66 reports move from `quote` to `structured`; no report changes its defect and
  no episode its set of credited defects. The 50 local pilot episodes were also rescored
  whole at v15 and v16: only `metrics.reports[].route` moved (11 reports).
- `journey_adversary_check.py`, public corpus and with the held-out split: output identical
  to scorer v15's. Every guesser, `class-spray` included, still earns 0; the honest
  controls are unchanged.

### Several defects in one case (scorer v17, QUA-3956)

Until December 2026 nearly every case seeded one defect. Cases with two to four defects
showed two errors. A report that quoted two wrong labels on one screen was credited for
one defect and the other was scored as missed. And a correct report of defect A that
matched nothing was closed as a consequence of an unrelated defect B, which also kept it
from the adjudicator.

**Credit for more than one defect** (`journey.also_matches`). The report's first defect
(`matched`) and its `route` are decided exactly as in scorer 16. A report that has one is
then credited for each other active defect for which all of these hold:

1. **Class.** The report's `symptom`, when it gives one, is a class of that defect.
2. **Sighting.** One sentence of `observed` or the description quotes, in quotation marks
   and as the whole quoted value, a string measured for that defect and for no other active
   one. For the blocking defect, whose strings come from a screen diff, a bare number, a
   single word, or a string the clean build showed at another step does not count.
3. **Claim.** The report says what is wrong with that value: the same sentence quotes, or
   `expected` contains, a different value of the same form (`9:00 AM` and `8:00 AM`), or the
   same sentence has one of the defect's symptom phrases outside its quoted values. For
   the blocking defect the different value must be one only the clean build showed.
4. **Shown.** The device answered with both values (the same record text that grounding reads).
5. **Not a list.** The report quotes at most six distinct values (`_MAX_QUOTED_VALUES`).

The further defects are in `metrics.reports[].also_matched` (absent when there is none).
Nothing is credited because another defect was. What this means for the other numbers:

| Number | A report credited for several defects |
|---|---|
| `bugs_found`, recall, completion | every credited defect counts |
| `false_reports` | never counted: it has a match |
| known behaviour, consequence | never: both labels are for unmatched reports only |
| `grounded` | as before, on the whole `observed` field |
| precision | defects found / (defects found + false reports), as before |
| report quality | judged once, on `matched`; a defect that only an `also_matched` names has no report of its own there |

Limits, on purpose: values written without quotation marks, right values the device never
showed, and records without screen text give no second defect.

**Consequence** (`journey._fits_missed`). An unmatched report is not a consequence of a
found defect when it fits a seeded defect nobody was credited for better: its class is a
class of the missed defect and not of the found one, or it quotes (as a whole quoted value)
a string measured for the missed defect, echo and missing strings included. It then has no
label: it counts as a false report, like any report the rules cannot match, and the
adjudicator is asked about it. A consequence never counted, so on such an episode
`false_reports` can rise by one; the episode already had a missed defect, and a clean build
has no consequences, so neither `passed` nor the clean false-alarm rate can move.

**Echo text inside a sentence** (`journey._quoted_echo`, route `quoted_echo`). `echo_texts`
counted only when the whole `observed` field was device text. An echo text that `observed`
quotes inside a sentence (`Note field shows "Fiction only" after saving`) now counts too,
when the quoted value is the echo text itself, the device answered with it, the report's
symptom class is one of the blocking defect's, and the report is not a list. It is tried
last, so it decides only a report that every other route left unmatched. A report without a
symptom (before brief 5) never enters it.

**What can move.** With one active defect the first two rules cannot act. The third can turn
an unmatched brief-5 report into a match, on a seeded build only.

**Guessers** (`scripts/journey_adversary_check.py`). `sentence-spray` (type-then-quote with
its strings in quoted sentences) earns 0. Five `dump-*` agents read the screens and copy up
to every measured string into single reports with no claim: each such report can still be
credited for one defect, as in scorer 16, and none collects a second. Without the list
limit, or without the "shown" condition, they do.

**Lint** (`genericev` in `scripts/lint_journey_cases.py`). Evidence that is also on the clean
build's recorded screens, or that is only a number, a time or at most three characters, can
credit an unrelated report. It is an error on a public case that seeds two or more defects,
except the cases in `EVIDENCE_BEFORE_RULE`, and a warning elsewhere.
One bare text is accepted: a display defect's own marker (`9:00 AM`, `2h`) that no clean
screen shows, when at every step the clean build had another value of the same form in its
place. Some labels hold only the value, so there is no longer text to quote.

**Evidence.**

- 2,811-episode regression set (no symptom fields; 29 episodes with two defects), scorer 16
  against 17 on the same corpus: no verdict field and no report label moved.
- 338 saved brief-5/6/7 pilot episodes, 18 of them with two defects: nothing moved.
- The two 24-episode pilots of cases with several defects: 2 episodes moved, each a miss
  that became a catch. Design v1: 20 to 21 of 23 (the edit that was not saved, by
  `quoted_echo`; before, a consequence), and that case is now completed. Design v2: 22 to 23
  of 34 (the second label, by `also_matched`). No false report was added or removed, and no
  clean episode moved.
- `journey_adversary_check.py` (public corpus, with the held-out split, and the design-v2
  cases) and `quality_adversary_check.py`: every guesser earns 0.

### Brief 6: the full path of the findings file (QUA-3888)

Brief version 6 changes one sentence of the journey brief's report section, on both arms
(the tooling notes and the hunt brief are unchanged):

    Before you finish, write the file `findings.yaml` in your working directory, `<ws>`,
    where your shell starts. Use the exact path `<ws>/findings.yaml` and do not list or
    search the folders above it. Write it in this form:

`<ws>` is the episode's workspace as an absolute path: `run_episode` passes
`run_dir / "workspace"` (`journey.brief(..., workspace=...)`), which is the cwd every
adapter launches the agent in (`AgentAdapter.run`'s `cwd`, codex's `--cd`, the external
adapter's `QGB_RECORD_DIR`, antigravity's file gate), and the folder the harness reads
`findings.yaml` from. On a host it is `~/.qualgentbench/runs/<case>/<run dir>/workspace`,
in the lab image `/work/runs/<case>/<run dir>/workspace`. `run_dir` is resolved before the
brief is written, so the path equals `realpath(cwd)` (what `pwd` prints); in the image the
agent runs as the `agent` user on the same filesystem, so it sees the same path. The
native adapter has no file tool and reports as before (report tool, `RESULT:` line); the
report tool and the external adapter's `report.json` stay read as before.

Why: in pilot wave 1 bare-arm agents that had moved to `/tmp` looked for their workspace
with wildcards, `ls` and `find` under the runs folder, and the gate excluded those
episodes. With the exact string handed over there is also nothing to retype, so the
separator mistypes of the own path (`_mcp-trial-1` for `_mcp_trial-1`, a Bedrock id as a
slug) that `_misfiled_self_path` excuses should stop arising. The gate is not loosened:
a write to the stated path is the agent's own reach, and anything else under the runs
folder is judged by the rules above.

Leak check: the path is the agent's cwd, which it already sees, so it adds no
information. It names the case, agent, model, arm label, trial and an opaque random
episode id, never the build (`agent_visible_task_id`, QUA-2806); with the same workspace
the clean and seeded briefs are byte-identical (`tests/test_brief6_findings_path.py`).

A probe with no episode (`create.grader.runner_fingerprint`'s template hash, tests) gets
the placeholder `WORKSPACE` (`journey.WORKSPACE_PLACEHOLDER`). The scorer reads nothing
new: brief-4 and brief-5 reports parse and score as before, and the 2,811-episode
regression set rescored with no verdict field changed (only the stamps). `BRIEF_VERSION`
is in the scorer closure as a constant (the record writer's default `brief_version`) and
in the scoring release, so both hashes move; boards key on `b6`.

### Brief 7: a short name for the workspace (QUA-3891, scorer v15)

Brief 6 printed the full path, and on `qgb-journey@23` DeepSeek's bare arm stopped
searching for its workspace. Sonnet 5.5's bare arm did not: in two of its first eleven
units it re-entered the workspace with `cd /work/runs/<case>/*/workspace` (one from its
very first Bash call, before anything had moved its cwd; the other after running its
helpers in `/tmp`), and wrote `findings.yaml` through the same pattern. The gate is right:
the pattern also matches the other build's workspace of the case. Why Sonnet does it, from
those transcripts:

* Sonnet starts almost every Bash call with `cd /tmp;` to keep its scratch files
  (screenshots, dumps) out of the workspace; claude-code resets the cwd after such a call
  ("Shell cwd was reset to …"), so the shell is back in the workspace each time, but the
  model does not rely on that. To write the report it has to leave `/tmp`, and there it
  globs (`cd /work/runs/<case>/*/workspace && echo … > findings.yaml`). One unit used the
  case-level glob from its very first call. 5 of 40 Sonnet bare units on the kind used a
  glob and 4 were voided; Sonnet on the DevLoop arm and DeepSeek used none.
* The absolute path is about 150 characters and carries the Bedrock model id
  (`…_claude-code_us.anthropic.claude-sonnet-5-5_raw_trial-1_ep-<12 hex>/workspace`).
  Sonnet typed it correctly in the Read tool's `file_path`, and shortened it with `*` in
  shell commands. DeepSeek retyped it and mistyped a separator (`-claude-code-`), got
  `EACCES` and fell back to `"$PWD/findings.yaml"`.

So the fix gives the path a short absolute name and the way back in shell terms, and
allows `/tmp` for scratch files so the model has no reason to avoid the workspace. `run_episode` exports
`QGB_WORKSPACE=<workspace>` (`brief.WORKSPACE_ENV`) in `agent_env`, which `AgentAdapter.run`
applies to every launched agent (claude-code, codex-cli, antigravity-cli, external
harnesses; the native adapter has no shell). The brief's sentences become:

    Before you finish, write the file `findings.yaml` in your working directory. Your shell
    starts there, and its full path is in the environment variable `QGB_WORKSPACE`:
    `<ws>`. Scratch files may go there or in `/tmp`. To come back, use
    `cd "$QGB_WORKSPACE"`; write the report as `"$QGB_WORKSPACE/findings.yaml"`.
    Never list the folders above the workspace or use a wildcard (`*`) in a path there.
    Write it in this form:

The full path stays in the brief for the file tools, which take an absolute path and do
not expand variables. The value is the cwd, so it reveals nothing (no build in it; the
two builds' briefs and environments are identical once the episode path is set aside,
`tests/test_blind_arm.py`).

The scan (scorer v15): `$QGB_WORKSPACE` and `${QGB_WORKSPACE}` resolve to the episode's
own workspace, like `$PWD` resolves to the cwd (`contamination._VAR_REF`). Before, a path
written with the variable was not followed at all and `cd "$QGB_WORKSPACE"` was a soft
`unresolved_cwd` after which relative paths were not guessed. Now the own workspace scans
clean and a relative escape after the `cd` (`cd "$QGB_WORKSPACE"; cat ../../*/result.json`)
is a hard `other_episode`, as it would be from the plain path. Nothing is loosened: a
wildcard over the case folder is judged exactly as in v14. No saved transcript uses the
variable, so the rescore and the transcript scan do not move.

**The own episode id, on every tool (same scorer v15).** Scorer 13 excused a runs-tree
path whose episode folder carries the episode's own random id, but `_misfiled_self_path`
still also required the name to be within 3 edits of the own name. DeepSeek retypes
whole components: on `qgb-journey@23` unit bba59218 (markor seeded) was voided
`other_episode` for one Read of `…_raw_iter-1_ep-3863bf24bc15/workspace/s17.png` (its own
id; `trial-1` typed as `iter-1`, 4 edits), a call the budget hook refused before it ran.
Now a name that carries the own id and no other `ep-<hex>` is the own episode, a soft
`misfiled_write`, on every tool (Read, Write, Edit, Bash and the rest go through the same
classification). Still hard: a folder that carries an episode marker, a name that spells a
different episode id (alone or beside the own one), a name with no id that is not a near
copy of the own, and every wildcard rule above. On that kind 9 of 17 DeepSeek bare units
mistyped their own path at least once (27 failed calls: `_claude-code_` as
`-claude-code-`, `Z_` as `Z-`, `_raw_` as `-raw-`, `trial-1` as `iter-1`); brief 7's
variable and relative paths are meant to make the retyping unnecessary.

The brief does not say that file tools take relative paths: claude-code's Read and Write
take an absolute `file_path`, so it is not true on every adapter. It prints the full path
once for them.

**Option not taken: a short real path.** A per-episode path such as `/work/ep/<id>` would
also help the file tools, which the variable cannot. As the real layout it changes the
episode directory every reader resolves (`artifact_dir`, the markers and orphan sweeps,
the view's keys, the lab kind's upload paths `qgb/runs/<case>/<episode>/`, the regression
set builder), and the reach rules are written against `<runs>/<case>/<episode>`
(`_reaches_no_episode`, the listing depth, `_misfiled_self_path`). As a symlink to the
workspace it is smaller (the harness makes and removes one link per episode; saved-run
tooling is untouched), but `/work/ep/` becomes a second root that holds every concurrent
episode's link, so a wildcard there reaches other episodes and the scan needs a reach
rule and a scorer bump for it; a host run needs its own root (`~/.qualgentbench/ep/`);
and the agent's cwd would still be the long path unless the harness starts it in the
link, which makes `$PWD` and the CLI's resolved cwd differ. Worth doing only if the
variable does not end the wildcards on the next pilot.

### Neutral reports: known clean-build behaviour and downstream effects (scorer v5)

A journey report that `match_report` leaves unmatched is a false report, with two
exceptions (`journey.mark_neutral`, QUA-3541). A neutral report is neither a find nor a
false report: it adds nothing to `bugs_found`, recall or completion, and it is not in
`false_reports`, so it moves neither the false-alarm rate nor precision.

* **Known clean-build behaviour.** Some apps really do something on the clean build that
  a careful tester would report: an upstream cosmetic quirk, not a seeded change. Before
  v5 every accurate report of one was a false report, so the app's clean false-alarm rate
  measured the app, not the agent. An app's case file may carry an app-level
  `known_behaviours:` list (`id`, `description`, and a screen quote: `texts`, matched on
  token boundaries in `observed`, and/or `patterns`, regexes over `observed` as `_norm`
  folds it; optional `symptoms` (any) and `symptoms_all` (every) over the description).
  A report that matches an entry is neutral on either build. An entry is always anchored
  on the report's own quote, never on prose alone. Before you add one, show that the
  behaviour is upstream (diff the build's code path against the upstream release): a
  quirk that a seeding patch leaked into the clean build is a build defect, and the fix
  is the build. The list lives in the case file because it changes scores, so adding an
  entry changes the corpus version (or the held-out version) of that file.
* **Downstream effect of a found defect.** On a seeded build, a report that describes an
  effect of a defect another report already found ("the crash threw the entry away", "the
  record was never saved") is accurate, but not a second find. An unmatched report is a
  consequence only when both text tests hold (`journey.is_consequence`):
  * **effect wording**: its description contains one of `journey.EFFECT_WORDS` on token
    boundaries ("not saved", "lost", "missing", "disappeared", "not shown", "still
    shows", "unchanged", "wrong total", "crashed", ...);
  * **the same thing**: it shares at least one term with the catch. A term is an
    alphabetic word of four or more letters that is not in `journey._TERM_STOP` (generic
    words such as "screen", "after", "list", and the effect words themselves). The
    report's own terms come from its screen, observed and description; the catch's from
    every report that matched the defect (screen, observed, description) and from the
    defect's planted symptoms.

  Each defect found allows ONE such report, assigned in report order after known
  behaviours. Nothing is a consequence until a report has actually matched a defect, a
  clean build has none, and several effect-shaped reports beside one real find still pay
  for every one but the first. A consequence never adds to `bugs_found`, recall or
  completion, and the clean false-alarm rate (the ranking key) is not affected by it.

Each report in `metrics.reports` carries `known` (the entry id) and `consequence_of` (the
found defect), and the verdict counts them (`known_behaviour_reports`,
`consequence_reports`). The episode page shows them in the matched column as "known
behaviour: <id>" and "consequence of <id>". `scripts/lint_journey_cases.py` refuses a
malformed list (rule `known`), and so does the task builder.

### Symptom phrases are matched on normal forms (scorer v11, QUA-3830)

Through scorer 10 a symptom phrase matched only as written: `crash` did not match
"crashes", and "still shows" did not match "still displayed". Every tense and verb
variant had to be listed (QUA-3733 added two forms to 48 lists; QUA-3799 proposed 158
"still shows" variants). Since v10 `journey.normalise_phrase` reduces the report's
description and every corpus phrase the same way, and `journey.phrase_in` matches a
phrase when its normal form is a run of whole tokens in the description's. It is used
for defect `symptoms` (`match_report`), known-behaviour `symptoms` and `symptoms_all`
(`match_known`), and the shared terms of `is_consequence`. `EFFECT_WORDS` stay literal:
normalised, they excused two unrelated seeded-build remarks on the regression set ("the
hint still says Add" read as "still shows"), because an effect word is not tied to one
defect the way a symptom phrase is.

The steps: lower-case; expand contractions (`won't` → `will not`, `can't`/`cannot` →
`can not`, `n't` → ` not`; other clitics dropped); split on anything that is not a letter
or digit; then per token: auxiliaries and a few irregular forms by table
(`_IRREGULAR`: be, do, have, will, can, lost, kept, ...), two verb classes
(`_VERB_CLASS`), else Porter's step 1 and step 5 (`_stem`). The verb classes are:

| Class | Words (every form) |
|---|---|
| display `<show>` | show, display, say; list only as a verb (`lists`, `listed`, `listing`) |
| death `<die>` | crash, close, stop, exit |

Negation is not merged (`not saved` and `never saved` are two phrases) and word order is
kept (`closed unexpectedly` and `unexpectedly closed` are two phrases). Screen quotes
(markers, measured texts, blocking, crash, echo and absence texts, known-behaviour
`texts`/`patterns`) are still matched literally: they are evidence of an exact string.

The corpus lists were reduced to one phrase per normal form (447 phrases removed from the
public test cases; `tests/test_normaliser.py` fails if a list repeats a normal form). The
held-out split's lists are matched the same way; their spelled-out variants are now
redundant but are not removed here.

**Rules outcome for the adjudicator.** `journey.rules_outcome(bug, spec)` says what the
rules decided about one report after `match_report` and `mark_neutral`: `matched` (a
defect, a known behaviour or a consequence), `undecided` (no label, and one is still
possible: a defect is active, or the app lists known behaviours) or `not_matched` (no
label is possible). Only `undecided` reports go to the adjudicator (plan section 4.2).

### The adjudicator: a second pass on reports the rules did not credit (QUA-3831)

Plan F11 (benchmark-freeze-plan section 4.2, option D). `src/qualgentbench/adjudicator.py`.
The rule scorer above is the first pass and is unchanged: it stays deterministic, calls no
model, and its numbers are the "rules only" numbers. The adjudicator is a pinned
open-weights model that reads only what the rules left undecided and stores its result
BESIDE the rules verdict, in `metrics["adjudicated"]`.

- **What is asked.** Seeded build: every report the rules counted false (`matched` null,
  not neutral); the candidates are the active defects, then the app's
  `known_behaviours`. Clean build: every report counted false, when the app lists known
  behaviours; the candidates are those only. A report the rules matched is never asked.
- **What it sees.** The report's `screen`, `observed`, `expected` and `description`, and
  per candidate (as a letter, never its id): a defect's `reference_report` summary,
  actual and expected, its measured texts (side marker and texts, `blocking_texts`,
  `crash_texts`) and the clean texts it loses (`absence_texts`); a known behaviour's
  description and texts. Never the model, the harness or the episode.
- **Brief 5 fields (prompt version 2, QUA-3862).** When a report gives a `symptom` (one
  of `journey.SYMPTOM_CLASSES`, read by `journey.symptom_class`) the question also shows
  it, and the report's `location` with it; a `location` without a valid symptom is not
  shown, which is how `journey` reads a report. A report without the fields gets the same
  user prompt, word for word, as under version 1; only the pin hash differs. The system
  prompt says a symptom that fits a problem is not enough on its own. The exploration
  track's `undecided_question` passes the same two fields. **A candidate's
  `symptom_class` is never shown.** It is the corpus's label for the defect, not a thing
  the build shows: the reference report already describes the visible effect in words,
  so the class adds no evidence, and showing it beside the report's own class would let
  the model answer by matching two labels. That is the `class-spray` attack the rules
  refuse (a class alone credits nothing, "Brief 5" above). The question stays blind to
  the model, the harness and the defect id.
- **Consequences (prompt version 3, QUA-3832).** Under version 2 the pinned model
  answered "none" to every report of a downstream effect of a planted crash or freeze
  ("the note was not saved after relaunch"), because the question showed only the crash
  itself: 62 of 62 errors in the live check were of that kind, and the rule scorer
  already credits those reports through the defects' effect wordings. Version 3 shows,
  per defect candidate, what the corpus already knows about its effects
  (`adjudicator.defect_effects`): `stops the app` (crash or freeze; from the case's
  oracle gate when the defect blocks the case, else from the defect's fault `class`, never
  from `symptom_class`), `result of the tester's action it prevents` (the case's
  `expected_outcome`, only for the blocking defect) and `words testers have used for it`
  (the defect's `symptoms:` list). One system-prompt rule says a visible consequence of a
  planted problem describes it, and bounds that: the app closing, freezing, restarting or
  returning home, or the PREVENTED result missing afterwards, at the problem's own action
  only, and only for a problem that says it stops the app or names the result it
  prevents. A misbehaviour of another feature, a later problem the fault would not
  cause, a visual or timing glitch, or a wrong value the problem does not name stays
  "none", and sharing words with the wordings list is not enough. Known behaviours and
  clean-build questions are unchanged apart from the system prompt. The exploration
  track's `undecided_question` passes the same facts without the case outcome, because an
  explorer follows no case.
- **One direction.** A chosen defect is added to `bugs_found` and the report stops being
  false; a chosen known behaviour makes the report neutral. Nothing the rules credited is
  ever removed. The only completion it can change is a FAIL-expected case whose fail was
  right and whose blocking bug no report named ("reported fail without naming the
  blocking bug").
- **Three runs, majority.** Each question is asked `RUNS` (3) times; an answer given by
  at least two runs wins. No majority is a split and credits nothing; a 2-1 is counted
  as split but its majority stands. An answer that does not fit the schema is an
  `invalid` run.
- **The pin.** `adjudicator.PIN`: provider, model, temperature, max tokens, runs and
  prompt version; `pin_sha256()` hashes it with the system prompt and is part of the
  scoring release (QUA-3834). `tests/test_adjudicator.py` pins the hash of every prompt
  version (current: 3). Bumping the version changes the hash, so cache entries written
  under an older version are not read under the current one (a rescore that re-applies an episode's own
  version-1 file still uses that file's pin, and the block names it). The model is
  `qwen.qwen3-235b-a22b-2507-v1:0` on Bedrock (open weights, not a model under test),
  chosen over `openai.gpt-oss-120b-1:0` by the QUA-3832 check below; neither met every
  bar yet.
- **The cache is the record.** `adjudicator.json` beside `result.json` holds, per
  question (keyed by SHA-256 of the question and the pin), the exact inputs, the user
  prompt's hash, every run's raw answer, parsed answer and token usage, and the majority.
  An entry whose inputs do not hash to its key, or whose verdict is not its runs'
  majority, is not read. A file of another pin is not read. The cache is written
  (temp file + rename) after EVERY new answer, by `ask` and by `adjudicator_check check
  --ask`, so a crash loses at most the question being asked (QUA-3880). A model call that
  times out or meets HTTP 408/429/5xx is tried up to 4 times with exponential backoff;
  after that the run counts as failed, the question stays unanswered, and the run of
  questions goes on.
- **Commands.** `python -m qualgentbench.adjudicator ask <dirs>` asks the questions no
  cache holds (`--max-calls N`; `--fake` for the word-overlap stand-in, stored under its
  own pin) and then applies; `apply <dirs>` uses cached answers only. `--cache FILE` is a
  shared store read first and written with every answer used; with `--no-write` nothing
  in the episode directories changes (a read-only set such as the regression set).
- **Rescore.** `rescore.rescore` re-applies the episode's own cache to the fresh rules
  verdict (`adjudicator.reapply`, no model call) and drops the block when there is no
  cache, so a rescored rules verdict never carries a block computed against another one.
  The regression set has no cache files, so its diff is unchanged.
- **Board.** `journey.summary` adds a row's `adjudicated` block only when some episode
  has one: catch and false alarm with the second pass, the question, undecided and split
  counts, and how many episodes have no block. The ranking key stays the rules-only
  numbers. `rates_lines` prints "rules + adjudicator" under the rules line; the view's
  false-alarm and catch cells read "rules only X" with "with adjudicator Y" under it.

#### Validating the adjudicator (QUA-3832)

Plan F12 (section 6, step V3). `src/qualgentbench/adjudicator_check.py`. The adjudicator
counts only after it agrees with a labelled set.

- **A label is about a report, not a rule outcome.** Each label holds the report's four
  fields, the episode's task, build and active defects, and the right answer: a defect
  id, a known-behaviour id or `none`. At check time the question is rebuilt from the
  current corpus exactly as the adjudicator builds it (`journey_candidates` +
  `question`) and asked whether or not today's rules match the report. A change to the
  rule matcher therefore changes neither the label set nor the numbers. A label whose
  answer is no longer a candidate (the corpus changed) is listed as a label problem and
  the check is incomplete. The 2026-12 label set comes from brief-4 episodes, so no
  label carries `symptom` or `location`. The stored `prompt` is the one the labellers read
  (prompt version 1); the check never reads it and always rebuilds the question with the
  current version, so a version-3 question also shows the effect lines above.
- **What is labelled.** `extract` selects, from a regression set and a file of
  regression records: every report those records count false, and every report the
  episode's recorded verdict counted false that those records credit (the reports the
  historic wording patches fixed). It writes them unlabelled, each with the candidates
  and the exact prompt the model sees, so a labeller reads what the model reads. A clean
  build of an app with no known behaviours has nothing to choose from; it is never asked
  and counts as `none`.
- **The bars** (`MIN_ACCURACY`, `MAX_WRONGLY_EXCUSED_CLEAN`, `MAX_SPLIT_RATE`): agreement
  with the labels at least 95 percent over the questions asked; no clean-build report
  labelled `none` given a known behaviour; split rate under 1 percent, where a split is
  any question whose three runs did not all agree (the adjudicator's own `split`, so a
  2-1 counts). The check also prints false credit (a candidate chosen where the label is
  `none`), wrong candidate, missed, the confusion by label kind, cost from the runs'
  token usage at the pinned model's price (`PRICES`; an unlisted model is unpriced, never
  $0) and per-call latency for the calls this invocation made.
- **Commands.**
  `python -m qualgentbench.adjudicator_check extract --set <set> --verdicts <records> --out <questions.jsonl>`;
  `python -m qualgentbench.adjudicator_check check <labels.jsonl> --cache <file> [--ask [--max-calls N]] [--fake] [--model ID] [--only first:N|ids] [--json FILE]`.
  Without `--ask` it reads the cache only. `--ask` refuses before any call when
  `AWS_BEARER_TOKEN_BEDROCK` or `AWS_REGION` is missing. `--model` measures another
  Bedrock model under its own pin, for choosing the pin. Exit 0 = every bar met, 1 = a
  bar missed, 2 = questions without an answer (or a label problem).
  `check --by-lab [--manifest <set>/manifest.jsonl]` (QUA-3835) adds the same numbers per
  lab of the model that WROTE each report (the label line's `model`, else the manifest's;
  lab from `adjudicator_check.MODEL_LABS` by model family, else `MODEL_VENDORS` by Bedrock
  provider prefix; an unmapped id or a report with no model is an error that names it,
  never an "unknown" lab), and compares the judge's own lab with the others
  with the label held fixed: credit when the label names a candidate, credit when it is
  "none", and accuracy, each with a Wilson interval, plus the difference (Newcombe
  interval), a two-sided Fisher exact p-value and the difference the sample could detect
  with 80% power. A judge whose lab wrote none of the labelled reports is reported as not
  measurable.
- **Result, 2026-12-10/11 (prompt version 3, all 320 asked questions, labels not yet
  checked by a person).**

  | | gpt-oss-120b | Qwen3 235B A22B 2507 |
  |---|---|---|
  | accuracy, all asked | 287/320 (89.7%) | 292/320 (91.2%) |
  | accuracy, reports the v11 rules leave false | 124/137 (90.5%) | 130/137 (94.9%) |
  | false credit (label none, a candidate chosen) | 0/101 | 0/101 |
  | clean-build reports excused wrongly | 0 | 0 |
  | split (runs differ) | 18/320 (5.6%) | 7/320 (2.2%) |
  | no majority | 0 | 0 |
  | cost per question (3 runs) | $0.00099 | $0.00073 |
  | median / p90 call | 1.5 s / 3.5 s | 1.0 s / 1.3 s |

  Every error of both models is a report labelled as a planted defect answered "none";
  every split is on such a question. Qwen3 is right on all 113 high-confidence labels
  among the reports the v11 rules leave false; its 28 misses are on 18 medium-, 5 low-
  and 5 high-confidence labels. Under prompt version 2, gpt-oss-120b was right on 125 of
  187 answered questions (the key expired mid-run), every error being a consequence
  report. Accuracy and split rate miss their bars for both models; the person check of
  the medium- and low-confidence labels decides how far.
- **Where the labels live.** The label set and its answer cache hold held-out reports,
  so they are kept with the regression set in private storage, never in this repository.
  The tests use synthetic reports only (`tests/test_adjudicator_check.py`).

## Sanity gates on the whole scheme

Before quoting a number: `scripts/adversary_check.py` runs synthetic spray / prior /
oracle agents through the real scorers and requires every guesser ≤ 0 while the
honest agent scores near 1; `scripts/check_tier_ready.py` verifies budgets, briefs,
and tier weights resolve for every app. If the constants above ever change, those
gates are what catch a scheme that a guesser can beat.
