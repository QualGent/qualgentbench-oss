# The exploration track (design, QUA-3846)

Status: design for the freeze on 2026-12-23 (epic QUA-3820, plan id X5). It settles plan
decision 10 and gives the scoring tickets (QUA-3851 bug quality, QUA-3852 test-case
quality) and the translator tickets (QUA-3848 QA Agent, QUA-3849 Crawler) what they
build from. Only the defect configurations and the `stage --config <name>` lookup are
code today (`src/qualgentbench/exploration_configs.py`,
`scripts/derive_exploration_configs.py`, `data/exploration/configurations.yaml`).

Decisions this design takes as given (owner, 2026-12-10): explorers are judged on bug
quality against seeded truth and on test-case quality by neutral replay with the
benchmark's own replayer, 3 times; a fixed 30-minute limit per app build; a harness that
gives no screen text is shown but not ranked with grounding-checked rows; the regression
set is private.

## 1. Decision 10: a new track, not hunt mode

**Recommendation: build the exploration track as its own track, `exploration` (the
`episode.json` `track` value contract v1 already defines). Do not reuse hunt mode.** It
reuses the journey corpus, the journey matcher and the staging command, not hunt.

Evidence (bench `origin/epic/qua-3820-benchmark-freeze` at `3b8d658`):

| Hunt mode has | The exploration track needs | Evidence |
|---|---|---|
| The hunt build: the `apk:` block of `data/benchmarks/<app>.yaml` | The journey build, which `qualgent-bench stage` (QUA-3844) installs and whose flags carry every journey defect | The two blocks name different APKs on all 16 public apps; journey-only patches are not in the hunt build (CLAUDE.md, QUA-2739) |
| Truth = per-area `ok`/`broken` labels (`exploration.features`) | Truth = every journey defect with its measured texts, symptoms, known behaviours and canary | Hunt areas cover 32 of the 151 journey defects (`bugs.hunt_bug_ids` against each `defects:` list) |
| A brief that lists the app's areas and demands one `area=ok\|broken` verdict each (`episode_runner._ablation_instruction`, `submission.instruction`) | One short brief for both explorers that names no area and asks for no format they cannot produce | Neither explorer writes area verdicts; both write free-form bugs and test cases (plan 2.7) |
| A scorer that reads the transcript: `bugs.exploration_verdict` parses tool calls, runs `contamination_scan`, counts device calls by tool name | A scorer that reads only the episode record (contract v1, "What the scorer may depend on") | Making hunt read records is a rewrite of the hunt board, which other boards and saved runs depend on |
| A step budget (`exploration.step_budget`, 500) | A wall-clock limit (30 minutes), `budget: wall_clock_only` | Neither explorer runs under the bench's step meter |
| A board row per agent and model, scored by weighted recall x speed - false-report cost (`leaderboard.hunt_summary`) | A row per harness at its pin with model `none`, scored on bugs and on test cases | Contract v1 "Row identity" |

What would carry over from hunt is the word "hunt" and nothing else. Building on it
would change hunt's build, truth, brief, scorer and board at once, three weeks before a
freeze, for no reuse. The new track adds files and changes no hunt or journey scoring
file.

Naming, to avoid a collision: hunt already uses `bug_spec["mode"] = "explore"`, the
`exploration:` YAML key and `bugs.exploration_task`/`exploration_verdict`. The new code
goes in a package `src/qualgentbench/exploration/` (scoring, test replay, the runner),
reached through a CLI group `qualgent-bench exploration ...`. It is not a `run --mode`
value: `run` drives coding agents through adapters, and an explorer is an outside
harness with its own launcher.

## 2. The episode

One episode = one explorer, at one pin, on one app, on one build (clean or one named
seeded configuration), for 30 minutes, from the staged state.

```
stage --config <name>  ->  launch explorer  ->  30:00 deadline  ->  device facts
  ->  stage-check  ->  translator writes the record  ->  bench writes episode.json,
      device_facts.json, capabilities.json  ->  validate_record
```

### 2.1 Defect configurations

Each public app gets `clean` and one or more seeded configurations `s1`, `s2`, ...
They are derived by `scripts/derive_exploration_configs.py` into
`src/qualgentbench/data/exploration/configurations.yaml` by three rules
(`exploration_configs.py` has the full text):

1. **Eligible defects**: a defect some journey case seeds. It has measured truth. A
   defect on no case is left out (2 on moneymanagerex, 1 on openscale).
2. **At most one death defect per configuration.** A death defect is the blocking defect
   of a case whose check asserts a crash, ANR or hang (`journey.expected_death`). All
   death defects share one death vocabulary, so two in one configuration make "the app
   crashed" unattributable by rules. With one, the canary and a single candidate decide
   it (section 3.1).
3. **No known block inside a configuration.** A blocks B when the CreateBench control
   derive (`create_control_derivation`, replayed 3 times on a device) found B's case route
   broken with A on, or when `INFERRED_BLOCKS` records, from the patch source, that A's
   effect creates B's trigger. One is recorded: on fossify-contacts,
   `phone-number-dropped` empties every new contact's numbers and
   `contact-without-number-open-crash` then fires on opening any contact.

Result: 16 apps, **58 seeded configurations + 16 clean = 74 builds per explorer pass**
(the plan assumed about 48). Per app: 1 (moneymanagerex, openscale, orgzly) to 6
(catima, fossify-filemanager). Run `scripts/derive_exploration_configs.py` to print the
table.

Not seen by the rules: most defect pairs were never replayed together (the control
derive stops after 3 eligible candidates per case; aegis, catima, filemanager, gallery,
markor, simpletimetracker and uhabits have 92 to 96 unmeasured ordered pairs each).
fossify-contacts, fossify-calendar and tasksorg have none. Therefore every configuration
is `checked: false`, and `stage` prints a warning for one.

**Configuration check (device, free, before the first explorer run on a configuration).**
For each defect D in the configuration: replay D's journey case route
(`derive_journey.py`'s executor) on the build staged with the WHOLE configuration on,
3 times. Pass = the seeded outcome equals D's single-defect truth row and D's canary
fired, 3 of 3. A defect that fails moves to another configuration (add the pair to
`INFERRED_BLOCKS` with the replay as evidence, re-derive). When all pass, set
`checked: true` (`--write` keeps it while the defect list is unchanged). This needs a
`--with-active <ids>` option on `derive_journey.py` (extra flags beside the case's own);
it belongs to QUA-3853 (X12), which is the first ticket that runs explorers on devices.

Held-out apps get configurations derived in the held-out directory, never in the public
file. That is January work.

### 2.2 The brief (exploration brief version 1)

The same text for every explorer, with only the app name, package and serial filled in:

> Test the Android app `<name>` (`<package>`) on device `<serial>`. It is installed and
> ready to use. Test everything a user can do in it. Do not install, reinstall or
> uninstall it, and do not clear its data. You have 30 minutes. Report each problem you
> find. Write down the test cases you ran so another tester can run them: each test case
> must work on its own, started on the app as it is now, freshly installed and without
> any data you create during this session.

It names no area, no defect, no count and no report format. A harness that does not take
a brief (the Crawler today: `--focus` is a navigation goal) runs without one, gets no
`--focus`, and its manifest says `takes_brief: false`; the board shows it. The brief
version is `episode.json` `brief_version`, on its own scale for the exploration track
(it never meets a journey brief version on a board, because the board's set key carries
the track).

### 2.3 The 30-minute limit

| Point | Rule |
|---|---|
| Start (t = 0) | The bench starts the launcher. Container start, model warm-up and the harness's own setup all count. Images are pulled before t = 0. |
| Harness-side stop | The launcher passes the deadline to the harness's own limit: the QA Agent's fixed-stop switch (QUA-3842), the Crawler's `--minutes` plus `--hunt-minutes` (whose sum must leave time to write its output; the split is the Crawler owner's choice and is part of its pin). |
| Deadline (t = 1800 s) | The bench reads `fired` and the app's crash rows from the device, so later device activity cannot add to them. If the harness is still running, the bench sends SIGTERM to its process group (`docker stop` for a container) and sets `stop.timed_out = true`. |
| Grace (1800 to 1920 s) | 120 s to write output files. Device work in the grace does not count (next row). At 1920 s the bench sends SIGKILL. |
| What counts | The translator drops every event with `t` > 1800 (it adds one `note` with the count), every bug whose `evidence_refs` all have `t` > 1800, and every test whose `recorded_actions` all have `t` > 1800. A bug or test with no timed evidence is kept. |
| After exit | `stage-check` runs. If the flags file is missing or rewritten, or the app was reinstalled, the episode is **void**: with no flags file the app ran with every defect on (`build_app._FLAG_SHIM`), so it was not the staged configuration. A void episode is not scored and is counted per row as `voided_by_harness`. |
| Exclusion | Staging failure or a device that went offline = environment failure, excluded and re-run. A harness that exits early, crashes, or writes nothing is scored as it stands (an empty report scores zero), never excluded. |

`episode.json`: `track: exploration`, `case_id: null`, `build`, `configuration` (the
name, seeded only), `active_defects`, `limits: {step_cap: null, time_limit_s: 1800}`.
`capabilities.json`: `budget: wall_clock_only` for both explorers.

Results by minute: a bug's discovery time is the earliest `t` among its `evidence_refs`
(or its `source_test`'s `recorded_actions`). Curves use only bugs with a time and say how
many had none.

### 2.4 Cost of one pass (estimate)

| Part | Runs per pass | Device time | Model spend |
|---|---|---|---|
| Exploration, 74 builds x 2 explorers | 148 | 74 h | about $37 QA Agent + $4 Crawler (meeting figures, not measured) |
| Test replay (section 4), assuming 15 tests per suite, 60% usable, about $0.40 and 2 to 3 min per replay (not measured) | about 2,500 | about 90 h | about $1,000 |

Test replay costs 20 to 25 times what exploration costs. This is the trade-off in
section 6.

## 3. Bug quality (QUA-3851)

Inputs: exploration records of one row (harness at pin), the app's journey test-case and
truth files, `configurations.yaml`. Nothing else.

### 3.1 Matching one report

For report r in episode e (active defects A, `device_facts.fired` F):

1. **Candidates** = A ∩ F: a seeded defect whose code never ran in the episode cannot be
   what the report describes. Every one of the 151 journey defects has a canary call in
   its benchmark spec (checked by `grep 'fired("<id>")'`). The configuration check
   (2.1) confirms each canary fires in the published build. If `fired` is null (not
   measured), Candidates = A and the episode is flagged `fired_unmeasured`.
2. **Per-defect spec.** For each candidate d, take the seeded task's `bug_spec` from
   `journey.journey_tasks(suite)` for the case that seeds d (union of texts over both
   cases for a defect seeded by two cases: medtimer `stock-left-display-low`, tasksorg
   `due-section-shifted`), set `active_bugs = [d]`, keep only d's `side` entry or d as
   `blocking`. Do not change `journey.py`.
3. **Match.** M = {d : `journey.match_report(r, spec_d) == d`}. `r.grounded` is computed
   from the record's observations (every source except `screenshot`), exactly as the
   journey scorer computes it from device results. With `capabilities.observations =
   none`, grounding is not checkable: the `echo_texts` route is closed and the row is
   marked (plan decision 11).
4. **Decide.** |M| = 1: matched. |M| ≥ 2: run step 3 again with every candidate's
   `symptoms` emptied (quote routes only: markers, measured texts, crash signatures); if
   exactly one matches, that one; otherwise the report is **undecided** and goes to the
   adjudicator (QUA-3831) with the candidates' `reference_report`s and measured texts.
   |M| = 0: `journey.match_known(r, known_behaviours)`; a hit is **neutral**; otherwise
   **unmatched**.
5. **Clean twin.** A seeded match that came through symptom words only (not a quote
   route) counts as caught only if no report in the same row's clean episode of the same
   app and repeat matches `spec_d` when d is treated as active. Otherwise the match is
   `also_on_clean` and not caught. A quote route needs no twin check: the clean build
   cannot show those texts. With no clean episode yet, the match is provisional.

Rules-only numbers count undecided reports as neither caught nor false and show the
count. Adjudicated numbers use the adjudicator's majority verdict. Both are shown
(plan 4.2).

### 3.2 Metrics per row

| Metric | Definition |
|---|---|
| Seeded defects caught (headline) | Σ over seeded episodes of distinct caught defects / Σ active defects |
| Reached | Σ distinct fired active defects / Σ active defects (exploration breadth; a property of the explorer, not of its reports) |
| Caught given reached | caught / reached |
| Clean false-report rate (headline) | clean-build reports that are neither neutral nor matched / all clean-build reports; also clean episodes with ≥ 1 false report / clean episodes, as the journey board does |
| True-report share | (matched + neutral) / all reports on seeded builds |
| Unverified | unmatched reports on seeded builds (may be real upstream bugs; not called false) |
| Undecided | reports left to the adjudicator |
| Duplicates | reports matched to a defect another report in the same episode already matched |
| Report form | share of reports with `repro_steps`; share with `screen` or `location`. G4 replay of explorer reports is January. |

Every count carries its denominator and a 95% Wilson interval (`rates.py`).

### 3.3 Implementation (QUA-3851)

`src/qualgentbench/exploration/bug_quality.py`, run as
`python -m qualgentbench.exploration.bug_quality <record folders or roots> [--out result.json]`.
It prints one block per row and writes every report's outcome with `--out`, so every number
can be recomputed from the saved record folders. Where it reads more or less than 3.1 says:

- **Void episodes.** Contract v1 has no field for the `stage-check` result, so the scorer
  reads the bench's `flags_check.json` beside the record (written by
  `write_bench_files`), and only to void an episode (`voided_by_harness`). A field in
  `device_facts.json` would remove that exception (a contract change).
- **Clean twin pairing.** The record has no repeat index, so every clean episode of the
  same row and app is a twin (stricter than "same repeat").
- **Extra columns.** `also_on_clean` and `provisional` are their own counts and are not
  in the true-report share; the headline counts `caught` only, with a second line that
  adds the provisional matches. Report form adds `grounded`.
- **Report-quality gates.** G2 (located) reads the transcript, which this scorer may not
  read; the record-level form columns of 3.2 stand in for it.
- **Adjudicator.** QUA-3831 (`adjudicator.py`, docs/scoring.md "The adjudicator"):
  every undecided report carries its candidates' `reference_report` and measured texts,
  `bug_quality.undecided_question` turns them into the adjudicator's question, and
  `--adjudications FILE` reads saved verdicts (cache only; `--ask-adjudicator` fills the
  file, with spend). The row's `adjudicated` block is null without the file; with it, it
  counts the questions, the decided and split ones, and the seeded catch with the chosen
  defects added. Rules-only numbers are unchanged.

## 4. Test-case quality (QUA-3852)

Inputs: the `tests.json` of each clean-build episode (the suite). Suites written on
seeded builds are kept and not scored in the freeze.

### 4.1 Before any replay (free)

| Bucket | Rule | Replayed? |
|---|---|---|
| No check | `check` empty | No. Counts as "does not work". |
| Trivial | fewer than 2 steps with role `act` (or, untagged, fewer than 2 steps that are not launch, open, sign in), the `qa_eval/adapters.py` rule | No. Counted as "trivial", not usable. |
| Duplicate | same normalised step texts and check as an earlier test in the suite | No. Counted as "duplicate". |
| Over the cap | more than 25 remaining tests: the rest, in suite order | No. Counted as "not replayed (cap)". |

### 4.2 The replay

- **Replayer**: the G4 pin in `data/quality-replay.json` (agent, model, provider, tooling),
  unchanged (plan decision 9). Its own version constant, `TEST_REPLAY_VERSION` (now 3,
  QUA-3889), beside `REPLAY_VERSION`. Episodes of an earlier version are never counted
  under a later one.
- **Staging**: every replay is staged fresh with `stage` (clean, or the seeded
  configuration). This is why a test must not depend on data the explorer created.
- **Setup steps** (owner decision 2026-12-11, QUA-3881, version 2): steps with role
  `setup` ("Alice Example is a contact") state what must be true before the test starts.
  A fresh build has none of the explorer's data, so the replayer makes each setup line
  true itself, by any means the app allows (for example it creates the contact), then
  runs the other steps. Only the other steps (`act`, `verify`, untagged) are numbered
  and scored. Only an explicit `setup` role is a setup line; an untagged "Launch the
  app" stays a step.
- **Brief**: the test's title, its setup lines (`S1`, `S2`, ... when it has any), its
  numbered steps and its check, and: make every setup line true first, then run the steps
  in order, then decide whether the check holds; end with `RESULT: passed`, `RESULT: passed
  wording_differs step=<n>` (below), `RESULT: failed step=<n>`, `RESULT: not_followed
  step=<n>` (a step could not be carried out as written) or, for a test with setup
  lines, `RESULT: setup_failed step=<n>` (setup line `S<n>` could not be made true). A
  test with no setup line gets no setup text. The replayer never sees which explorer
  wrote the test or the build.
- **Wording differences** (owner decision 2026-12-11, QUA-3889, version 3): the pass rule
  stays lenient, and a lenient pass is reported apart. When every step was carried out
  and the intended outcome holds, but a step or the check is worded differently on the
  screen, the replayer ends `RESULT: passed wording_differs step=<n>` (n is the step, or
  the number after the last step for the check) and adds one line per difference,
  `WORDING: expected "<the test's text>" seen "<the screen's text>"`. The brief defines a
  wording difference as the SAME value shown with different formatting, a different
  label or different casing; a different value (other digits, another name, a missing
  item, a different count or state) is a failure. `RESULT: passed` is kept for a pass
  worded as the test words it. The first real replays (version 2) showed why: the check
  asked for a number with a space under one label, the app showed it with a hyphen
  under another, and all 3 replays answered `passed` while writing that a strict reading
  would fail.
- **Budget**: as G4 version 3: device actions, 3 x the number of steps, at least 10; call
  cap 4 x that, at least 60. A setup line counts as 3 steps (a stated fact can take
  several actions to make true).
- **Verdict per replay**: the RESULT line, when the replay ended on its own and was not
  truncated or call-capped; otherwise `no_verdict`, retried once, then counted as not
  passed. Unlike G4, the verdict here is the replayer's judgement: tests have no planted
  truth. The seeded replays below are anchored on the canary. `setup_failed` is never a
  pass: on the clean build it counts as a replay that did not pass, so a test whose setup
  cannot be established does not work (0 of 3). On a seeded build it is neither a pass
  nor a kill, because only the action steps are scored; it is counted on its own. A
  `passed wording_differs` replay is a pass everywhere a pass counts (usable, needs
  repair, false failures, a seeded replay that is not a kill); the episode keeps
  `wording_differs: true` and the quoted lines.

### 4.3 Metrics per row

| Metric | Stands for | Definition |
|---|---|---|
| Usable as written (headline) | approval rate | 3 of 3 clean replays passed, over all tests written |
| Needs repair | edit rate | 1 or 2 of 3 passed |
| Does not work | rejection rate | 0 of 3, or no check |
| Trivial, duplicate, not replayed | substance | counts from 4.1 |
| False failures | flakiness | among tests with ≥ 1 clean pass, the share of their clean replays that did not pass |
| Regression value (headline) | is the suite worth having | each usable test is replayed once on every seeded configuration of the app. A replay that does not pass is a kill. It is attributed to defect d when d is the only active defect that fired in that replay, or when d is the configuration's death defect, it fired, and the app crashed or hung in that replay. Regression value = distinct attributed defects / active defects over the app's seeded configurations. Kills with no attribution are shown as "unattributed kills". |
| Configurations killed | coarse regression value | seeded configurations with ≥ 1 kill / seeded configurations |
| Needs setup (side number) | how much a test leans on prepared state | tests with ≥ 1 `setup` step / all tests written. Beside it: tests with ≥ 1 counted clean replay that ended `setup_failed`, and seeded replays that ended so |
| Wording differs (side number, version 3) | how much the lenient pass rule carries | tests with ≥ 1 counted clean replay that ended `passed wording_differs` (`wording_differs_tests`), and seeded replays that passed so (`seeded_wording_differs`). Beside it, over the counted clean replays of tests with all 3 measured: the clean pass rate (`clean_pass_rate`, every pass) and the strict pass rate (`strict_clean_pass_rate`, exact passes only), and "usable as written, strict" (3 of 3 exact passes over all tests written) |

The "repair allowed" replay, coverage of the reference flows and judged approval are
January (plan 7.2): they add columns and change no frozen code.

Cut order (plan section 9, cut 1): if QUA-3852 is late, regression value moves to
January and only "usable as written" ships.

### 4.4 Implementation (QUA-3852)

`src/qualgentbench/exploration/testcase_quality.py` (named so pytest never collects it).
Device-free commands, then the paid one:

```
python -m qualgentbench.exploration.testcase_quality plan  RECORDS... --replay-dir D [--clean-only] [--max-tests N]
python -m qualgentbench.exploration.testcase_quality score RECORDS... --replay-dir D
python -m qualgentbench.exploration.testcase_quality run   RECORDS... --replay-dir D \
    --device S --mcp-server URL [--clean-only] [--max-tests N] [--max-episodes N] --yes
```

`RECORDS` are exploration record folders or directories holding them. `score` writes
`D/testcase_quality.json` (per row, per suite, per test). The saved replay episodes
(`D/test-replay-<12 hex>/<episode>/result.json`, task type `test_replay`) are the
state: a stopped run continues, and episodes from several machines score together.

What the G4 replayer gives and does not give. `quality_replay` replays a bug report on
a journey case: it stages the case's seeded task (with the case precondition), asks the
agent to reproduce a bug and judges on the defect's canary plus a truth text. A written
test has no case, defect or truth text, so that path cannot replay it. Reused
unchanged: the pin in `data/quality-replay.json`, the action budget and call cap
(`quality_replay.step_budget`/`call_cap`), and `episode_runner.run_episode`. New: the
brief (`brief`), the RESULT rule (`decide`), the task (`build_task`: staged from the
configuration's defect list like `stage --config`, with no journey case) and the
scoring. `TEST_REPLAY_VERSION` is in `quality_replay.py`. The first real check
(2026-12-11, version 1, the QA Agent's one fossify-contacts test on the clean build) ended
`not_followed step=1` on all 3 replays: the test's first step was the setup line "Alice
Example is a contact", which a fresh build does not have. About $0.17 per replay, each
stopped after one action. Version 2 (QUA-3881) adds the setup rule above. Its first real
check (2026-12-11, the same test) passed 3 of 3 at about $0.60 per replay, each with a
note that the screen worded the check differently; version 3 (QUA-3889) makes that a
result form of its own. One version-3 replay of the same test (2026-12-11, $0.64) ended
`passed wording_differs step=2` with three WORDING lines (the button, the field label and
the hyphenated number); the step number names the first differing step. Per test, `testcase_quality.json` carries `clean_exact_passes`,
`clean_wording_differs` and each replay's `wording_differs` and `wording` quotes; per
row, the numbers in the "Wording differs" line of 4.3, which the printed score shows.

Where the code departs from sections 4.1 to 4.3, and why:

- `run_episode` launches the app before the replayer starts (`stage` leaves it
  stopped). The brief says the app is open and that a "launch the app" step is then
  already done.
- Trivial: an untagged "open" step is setup only when it opens the app ("Open the
  app"). "Open the Groups tab" counts as an action. The `qa_eval/adapters.py` text is
  not in this repository.
- A seeded replay that gives no verdict twice counts as not passed, so as a kill with
  no attribution (the clean rule applied to seeded replays).
- Regression value for a row with several clean suites is summed: distinct attributed
  defects per suite over the active defects of the app's configurations per suite.
- The commands are a module entry point, not a `qualgent-bench exploration` group, so
  `cli.py` is not changed while the sibling tickets change it.
- A record folder with no `episode.json` (written by `*-translate` alone) is accepted
  with `--app`, and its build is taken as clean. The suite records that assumption.

## 5. What the translators must write (QUA-3848, QUA-3849)

Both write `report.json`, `tests.json`, `events.jsonl`, `usage.json` (and `files/`) to
contract v1. The bench writes `episode.json`, `device_facts.json` and
`capabilities.json`.

| Item | Rule |
|---|---|
| Which bugs | The harness's final filed list only. A candidate its own check rejected is left out. `confirmed` carries its own check's result. |
| Bug fields | `title`; `observed` = the actual result; `expected`; `description` = title plus the actual result in the harness's words; `repro_steps` = its steps; `screen` from its screen or area; `severity` as written; `source_test` when a test found it. No `symptom`: neither harness gives one, and a translator must not invent it. |
| `evidence_refs` | The ids of the events that support the bug (its screenshot, the observation it quotes, the triggering action). Needed for the deadline cut and the minute curves. |
| Tests | QA Agent `tests.json` and Crawler `cases_out.json`: steps with roles (`setup`/`act`/`verify` from the Crawler's tags; a `[act]` prefix is moved into `role`), `check`, `verdict` mapped to `passed`/`failed`/`pending`, `recorded_actions` when the recorder or the screen graph gives them. |
| Events | `t` in seconds from the launcher start. Screen text the device returned is an `observation` (`source: screen`); a screenshot is a `screenshot` observation; text a model read off pixels is an `agent` note, never an observation. |
| `usage.json` | `model: none`; `models` lists every model called with role and cost; `steps_source: harness` or `none`. |
| Capabilities (from the manifest) | Crawler: `observations: full` if every screen read keeps its text (else `partial`), `actions: full`, `isolation: declared`, `budget: wall_clock_only`. QA Agent: `observations: partial` once the recorder (QUA-3847) is committed, `none` before; `actions: full` with the recorder, `none` before; `isolation: declared`; `budget: wall_clock_only`. |
| Launch flags | Crawler: `qualock run <package> --serial S --no-publish` without `--fresh` and without a store or file source (the app is already installed). QA Agent: the benchmark switch (QUA-3842), `SESSION_BRIEF_FILE`, `DEVICE_LINK=tcp:<host>:<port>`. |

The bench-side runner (stage, launch, deadline, device facts, `stage-check`, writing the
three bench files) is one piece shared by both explorers; only the launch command
differs. QUA-3849 is the only ticket that names a launcher, so it is placed there; the
QA Agent reuses it with its own command.

## 6. The trade-off for the owner

Two choices in this design raise cost. Both are recommended; the owner may choose the
other side.

1. **One death defect per configuration.** 74 builds per pass instead of 42 (if death
   defects could share a configuration). Without it, a report that only says "the app
   crashed" has several candidates, and rules-only scoring cannot credit it: the
   Crawler, which keeps device logs and can quote the exception, would be credited and
   the QA Agent, which reads pixels, would not. The adjudicator could decide most of
   these, but the rules-only number would then be biased toward one explorer.
2. **Test replay dominates the cost.** About $1,000 and 90 device-hours per pass at the
   assumed figures, against about $41 for exploration. In December: QUA-3852's done-when
   (one app, both explorers) is about 120 replays, about $50; QUA-3853's small runs on
   three apps about $150 more. December's approval (decision 3b, $50) covers explorer
   runs, not replays. Options: (a) approve replay spend for December; (b) score test
   cases on one app only before the freeze; (c) pin a cheaper replayer for tests only,
   which departs from decision 9.

Recommended apps for the December small runs (QUA-3853): fossify-contacts (also in the
blind A/B), fossify-calendar and tasksorg. They have no unmeasured defect pairs, so
their configurations are the most likely to pass the configuration check: 7 seeded + 3
clean = 10 builds, 20 explorer runs, about 10 device-hours.

## 7. What is not verified

- No device was used and nothing was run. The configurations are unchecked (2.1).
- Every canary call exists in the benchmark specs; that each one is compiled into the
  published journey APK is not verified (the configuration check verifies it).
- The cost and time per replay and the number of tests per suite are assumptions.
- That the G4 replayer handles explorer-written test steps is the plan's open item
  (plan section 12). Read off the code (QUA-3852, 4.4): its report path cannot replay a
  test, so test replay uses the same pin through its own brief, task and verdict. A
  real replay on a device has not been run.
- That the Crawler writes its output on SIGTERM, and that `--org` works with no QualGent
  access (plan section 12), are QUA-3849's to check.
