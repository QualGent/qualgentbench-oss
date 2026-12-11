# The episode record (contract v1)

The episode record is the boundary between a harness and the scorer. Every harness,
through its adapter, writes one record folder per episode. The scorer reads the record,
the corpus and the brief. It reads nothing else that a harness produced.

This page is the contract. The JSON schemas in
`src/qualgentbench/episode_record/schemas/` are its machine-checkable half; where this
page and a schema disagree, that is a bug in one of them. Two hand-written records are in
`docs/examples/episode-record/`: a journey episode on a seeded build
(`journey-seeded/`) and an exploration episode by a multi-model explorer
(`exploration-seeded/`). Both validate.

Validate a record:

```bash
uv run python -m qualgentbench.episode_record <record folder> [<record folder> ...]
```

It prints `OK <folder>` or one line per problem, and exits 0 only when every folder is
valid. In Python, `qualgentbench.episode_record.validate_record(folder)` returns the same
problems as a list (empty means valid). The module imports nothing else from the package.

Contract version: **1** (`CONTRACT_VERSION`). Every JSON file carries a
`contract_version` field set to 1. A change to any rule on this page is a new contract version and
a new scoring release.

## The folder

| File | Written by | Required | Content |
|---|---|---|---|
| `episode.json` | bench | yes | What was asked: track, app, case, build, active defects, condition, brief and corpus versions, limits; how the run stopped; the adapter-side gates. |
| `device_facts.json` | bench | yes | What the bench measured on the device over its own adb: staging, the completion oracle, canaries, crashes, the package in front at the end. |
| `report.json` | adapter (translator) | yes | The findings: verdict and bugs. |
| `events.jsonl` | adapter (translator) | yes, may be short | Typed events in time order: observations, actions, notes. |
| `usage.json` | adapter (translator) | yes | Model of record, tokens, cost, wall time, steps. |
| `capabilities.json` | adapter (from its manifest) | yes | Harness identity and pin, and the capability levels the adapter guarantees. |
| `tests.json` | adapter (translator) | no (explorers) | Test cases the harness wrote. |
| `files/` | adapter (translator) | no | Images that observation events point at. |

No harness process writes `episode.json`, `device_facts.json` or `capabilities.json`.
For an outside harness run through the generic external adapter (QUA-3829), the command
may leave `report.json`, `events.jsonl`, `usage.json`, `tests.json` and `files/` in the
folder; the bench writes the other three itself, and replaces any copy the command left.
It also sets `usage.json` `model`, `wall_time_s` and (when its meter counted any) `steps`.
A harness half that does not validate is moved to `harness/` inside the folder and
replaced by an empty report (`source` `none`), so the folder always validates and the
episode scores as "no report" (`src/qualgentbench/adapters/external.py`,
docs/adding-a-coding-agent.md).

A journey episode run by the bench gets its record in `<episode dir>/record/`, written
after the agent exits and before the verdict (QUA-3825); `provenance.episode_record` in
`result.json` says whether it validated. The four built-in adapters share two
translators in `qualgentbench.adapters.translate`: one for Claude Code stream-json
(claude-code, antigravity-cli, native) and one for `codex exec --json` (codex-cli). Each
adapter's `manifest` gives `capabilities.json`. `scripts/translate_episodes.py` writes
records for episodes already on disk.

Other files in the folder are allowed (a translator may keep the raw output beside the
record) and are never read by the scorer. Every object in every file may carry an
`extensions` object for harness-private data (a raw tool name, a request id); the scorer
never reads `extensions`. Any other unknown field is a validation error.

Ids (bug ids, event ids, test ids, the episode id) match `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$`.

## Row identity

A board row is **harness, model (or none), condition**. Each part is written in exactly
one place, so the three cannot drift apart:

| Part | Field |
|---|---|
| harness | `capabilities.json` `harness.name` |
| model | `usage.json` `model`; the string `none` when no single model is the row's model |
| condition | `episode.json` `condition` |

`qualgentbench.episode_record.row_identity(folder)` reads it. A model-free harness (the
Crawler's hot path) and a system that calls several models (the QA Agent) both have model
`none`; their row is the harness at its pin, and `usage.json` `models` lists what was
called.

## `report.json`

The findings. The fields are the journey findings file's (brief version 4), so a
translator for an existing adapter is a parse and a copy, plus the brief-5 symptom
fields and evidence references.

| Field | Type | Meaning |
|---|---|---|
| `verdict` | `pass`, `fail`, `not_applicable`, null | Journey: pass or fail after the findings parser's normalisation (passed/ok -> pass; failed/broken -> fail). null when the harness gave none or gave an unreadable one; the reason goes in `parse_errors`. Exploration: always `not_applicable`. |
| `source` | enum | Where the translator found the findings, with today's precedence (`journey.py` `report_source`): `findings_file` (the file on disk at the end), `transcript_write` (the file as the agent's own write showed it, when the file on disk was missing), `result_line` (the RESULT line of the last message; a verdict, never bugs), `report_tool` (a result-reporting tool call), `harness_output` (an explorer's own output files), `none` (nothing; verdict null, no bugs). |
| `parse_errors` | list of strings | Problems met while reading the findings. A problem costs the affected part only. |
| `bugs` | list | One entry per distinct problem, in the order written. On a journey `fail`, the first entry is the reason. |

Each bug:

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Unique in the report. `B1`, `B2`, ... when the harness has no ids. |
| `observed` | yes (may be empty) | What the harness saw. The brief asks for text quoted from the screen exactly. |
| `expected` | yes (may be empty) | What should have been there. |
| `description` | yes (may be empty) | The claim in the harness's own words. Symptom wording is read from this field only. |
| `screen` | no | Where the harness was, in its words. |
| `step` | no | Journey: the case step (1-based) it was on; null when not a number. |
| `repro_steps` | no | Clean path to the problem, one action or check per entry. Read by report quality only. |
| `evidence_refs` | no | Event ids in `events.jsonl` that support the report (the observation it quotes, a screenshot, the action that triggered it). Each must exist. |
| `symptom` | no | Brief 5: `crash`, `wrong_value`, `missing_item`, `unchanged_value`, `extra_item` or `other`. Absent when not given; the report is then matched on text only, exactly as before. When given, the scorer's structured route reads it with `location` (docs/scoring.md, "Brief 5"). |
| `location` | no, needs `symptom` | Brief 5: the element or region where the symptom was seen (`the total on Order summary`). Distinct from `screen`, which is the screen. |
| `title` | no | Explorers: a one-line title. |
| `severity` | no | Explorers: the harness's own label, as written. Not scored. |
| `confirmed` | no | Explorers: the harness's own reproduction check passed (true), failed (false), or does not exist (null). Not scored. |
| `source_test` | no | Explorers: the id of the test in `tests.json` that found the bug. Must exist. |

## `events.jsonl`

One JSON object per line, in time order. Every line has `id` (unique), `seq` (0 on the
first line, then +1 per line, with no gaps) and `type`. `t` (seconds since the agent
started) is optional; when present it never decreases.

Three types. **Only observations and actions are evidence. The scorer never reads a
note.**

### `observation`: text or an image the device returned

| Field | Meaning |
|---|---|
| `source` | `screen`: a read of what the device shows now (UI hierarchy, view list, accessibility text). A screen read whose answer did not carry the screen (only a status line such as a dump's `UI hierarchy dumped to:`, or a chained read's focus line) is a `query`. `query`: a narrower read of what the screen shows (find or wait for an element, a hit test, the window in focus). `device_state`: an answer about the device or the app that is not a read of the screen (the app list, orientation, screen size, permissions, a file, database or settings read, profiler or debugger output). `log`: device or app logs. `crash_dialog`: the device tool reported a crash or ANR dialog as such. `action_reply`: the device's own reply to an action, when it is not an echo. `screenshot`: an image only. |
| `text` | The device's text exactly as returned, with transport escapes (JSON `\uXXXX`) decoded once. Not empty, except for a `screenshot`, where it is empty. |
| `truncated` | true when the device tool or the translator cut the text, so a string missing from it may still have been on the device. The translator decides this; the scorer never inspects a reply's shape. |
| `action_id` | Optional: the earlier action event this answers (a tool that acts and then reads; an `action_reply`). |
| `file` | Path of an image under `files/`, relative to the folder. Required for `screenshot`; allowed on any observation that came with an image. |

What is **not** an observation, and goes to a `note` (or nowhere) instead:

- A reply that only repeats or computes the caller's own argument: an **echo** (a
  text-entry tool's `Set focused field to: '<text>'`, `Opened URL: <url>`,
  `Launched <package>`, a JavaScript evaluation result). Typing a string must never
  ground a quote of it. Note origin `device_echo`.
- A **refused** call's error reply (validation errors, `Element 'X' not found`, an
  unknown tool): the whole reply, not only the repeated argument. Note origin
  `device_refusal`.
- Any line the harness or its CLI wrote (`[Image: source: ...]`, `Shell cwd was reset`).
  Note origin `harness`.
- Text a model derived from pixels. A vision harness records the image as a
  `screenshot` observation and its reading of it, if kept, as an `agent` note.

Which replies of which tools are echoes, refusals or reads is the translator's
knowledge (today `interactions.MCP_TOOL_RULES` and `journey._refused_reply`). After the
layer split it lives only in translators.

### `action`: one device action the harness sent

| Field | Meaning |
|---|---|
| `kind` | `tap`, `swipe`, `type`, `press`, `launch`, `terminate` or `other` (the bench's interaction vocabulary, `interactions.ACTION_KINDS`). A read is never an action. One tool that acts and reads is one action plus one observation with `action_id`. |
| `status` | `ok` (carried out), `refused` (rejected before it reached the device, by the tool, the server or a harness hook such as the step budget's), `error` (reached the device and failed, or no answer came back before the episode ended). |
| `target` | Optional: what it aimed at, in the harness's terms (a label, a key, a package, `x,y`). Not evidence. |
| `input` | Optional: the text a `type` action sent. Not evidence. |

### `note`: everything else

`text`, and optionally `origin`: `agent`, `harness`, `device_echo` or `device_refusal`.
Kept for people reading the episode.

## `usage.json`

| Field | Meaning |
|---|---|
| `model` | The model of record (row identity), or `none`. |
| `models` | Optional list, one entry per model called: `id`, `role` (lead, worker, judge, ...), `input_tokens`, `output_tokens`, `cached_input_tokens`, `cost_usd`. |
| `input_tokens`, `output_tokens` | Totals over every model call. 0 for a model-free harness. |
| `cached_input_tokens` | Optional: the part of the input read from a prompt cache. |
| `cache_write_input_tokens` | Optional: input written to a prompt cache, where it is billed separately. |
| `cost_usd` | US dollars, or null when not measured. Never 0 for an unmeasured episode. |
| `cost_source` | `reported`, `estimated`, `unpriced`, `unavailable`, `not_launched` (same meaning as `pricing.usage_metrics`), or `model_free` (the harness called no model). `unpriced` and `unavailable` have `cost_usd` null; `not_launched` and `model_free` have cost and tokens 0. |
| `wall_time_s` | Seconds from the agent's start to its exit, as the bench measured them. |
| `steps` | Device interactions in the bench's unit (one tap, swipe, type, press, launch, terminate or observe each). null when not counted. |
| `steps_source` | `bench_meter` (the bench's own meter below the harness), `harness` (the harness's own count, unchecked), `none` (steps is null). |

## `capabilities.json`

Written by the bench-side adapter from its manifest. The harness identity and four
levels:

| Field | Values | Meaning |
|---|---|---|
| `harness` | object | `name` (the row name: lower case, digits, dashes), `version` (the harness's own version string, or `unknown`), and `pin`: `kind` and `value`. `kind` is `commit` (a 40-hex git commit), `image_digest` (`sha256:` and 64 hex), `package_version` (any non-empty string) or `none` (empty value). |
| `observations` | `full` | Every device read is an observation carrying the device's text. |
| | `partial` | Some reads are recorded with text, or only some sources are. |
| | `none` | No device text is recorded (screenshots only, or nothing). The record must then hold no text observation. |
| `actions` | `full` | Every device action is an action event. |
| | `none` | Actions are not recorded. The record must then hold no action event. |
| `isolation` | `enforced` | A mechanism the bench controls keeps the harness from the answer key and other episodes, and the contamination gate reads the harness's raw output. |
| | `declared` | The harness says it reads nothing it should not; nothing checks it. `gates.contamination` is then `not_checkable`. |
| | `none` | No claim. `gates.contamination` is then `not_checkable`. |
| `budget` | `enforced` | The harness stops at the bench's step cap, counted by the bench's meter. |
| | `wall_clock_only` | Only the time limit stops it. `gates.budget` is then `not_enforced`. |

A row's levels are shown on the board. A row with `observations` `none` is scored with
grounding "not checkable" and is never ranked against rows whose grounding was checked
(plan decision 11). Under `none` or `partial` the journey scorer uses the bench's device
facts for evidence, crash credit and completion (QUA-3828, docs/scoring.md "Harnesses
that cannot return screen text").

## `tests.json` (optional; explorers)

Journey scoring ignores this file. The exploration track reads it.

`tests` is a list; each test has:

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Unique in the file. `T1`, `T2`, ... when the harness has no ids. |
| `title` | yes | Not empty. |
| `steps` | yes | In order, from the app's staged state. Each step is `text` and an optional `role`: `setup` (launch, sign in), `act` (acts on the feature), `verify` (a check). A tag in the text (`[act] Tap Save`) is removed and put in `role`. |
| `check` | yes (may be empty) | What must be true at the end. An empty check makes the test "does not work" on the exploration track. |
| `verdict` | yes | The harness's own result on this build: `passed`, `failed` or `pending`. Not trusted; the neutral replay decides. |
| `area` | no | The part of the app, in the harness's words. |
| `recorded_actions` | no | Ids of action events recorded while the harness ran this test, in order. Absent when the steps were written from memory. |
| `finding` | no | The bug id in `report.json` this test found. Must exist. |

## `episode.json` (bench only)

| Field | Meaning |
|---|---|
| `episode_id` | The bench's random episode id. |
| `track` | `journey` (one scripted case on one build) or `exploration` (one explorer, one app build, a fixed time). |
| `condition` | The board condition: `mcp`, `raw`, or another the bench defines (`mcp+mem-...`). Lower case, digits and `+._-`. Decided by the bench. |
| `app` | `id` (the corpus app id) and `package` (the Android package). |
| `case_id` | The journey case id; null on the exploration track. |
| `build` | `clean` or `seeded`. |
| `active_defects` | Defect ids the flags file switched on: empty on `clean`, at least one on `seeded`. |
| `configuration` | Exploration, seeded only: the defect configuration's name. |
| `brief_version` | `brief.BRIEF_VERSION` of the brief the harness got. |
| `corpus_version` | `corpus.corpus_version()` the episode was staged from. |
| `limits` | `step_cap` (null when none) and `time_limit_s` (null when none). |
| `stop` | `exit_code` (null when never launched), `truncated` (the step budget ran out), `timed_out` (the time limit stopped it with steps left), optional `call_capped` (a replay episode's call cap). |
| `gates` | Results of the adapter-side gates that run before scoring (QUA-3827, `src/qualgentbench/gates.py`). `contamination`: `clean`, `contaminated` (excluded), `not_checkable` (the adapter does not declare `isolation: enforced`), or null (not run). `budget`: `within`, `exceeded` (the adapter's hook stopped the harness at `limits.step_cap`; equal to `stop.truncated` under `budget: enforced`), `not_enforced` (`budget: wall_clock_only`), or null. The scan's hits are in `extensions.contamination` for people; the verdict reads only the two results. |

## `device_facts.json` (bench only)

Measured over the bench's own adb, never visible to the harness. A fact the bench did not
measure is null, never a default.

| Field | Meaning |
|---|---|
| `staging` | `status` `ok` or `failed`, and `detail` (the reason; required when failed). A failed staging is an environment failure: the agent is not launched and the episode is excluded. |
| `agent_launched` | false when the harness never started. Then `oracle.result` is `not_read` and `fired`, `app_crash_count` and `ended_in_package` are null. |
| `oracle` | `result`: `holds`, `violated`, `inconclusive`, `not_read` (not launched, or a blocked version judged on its verdict), `not_applicable` (no device oracle: a screen-witness case, or the exploration track); and `detail`. |
| `fired` | Seeded-site canaries that reported themselves after the run (defect ids whose code ran). Empty when none fired. |
| `app_crash_count` | Crashes and ANRs of the app's own processes while the agent ran, from the device logs. |
| `app_crashes` | Up to 40 parsed rows: `process`, `kind` (`java`, `native`, `anr`), `exception`, `message` (at most 200 characters), `signature`, `classification` (`app`, `app-native`, `foreign`), `timestamp`. |
| `ended_in_package` | The package in front when the agent exited (empty string when unknown). |
| `off_app` | true when that package is not the app under test. |
| `adbd_at_end` | adbd's privilege after the agent: `uid`, `rooted`, `root_primed`, `unprimed`. Input to the contamination gate, not to scoring. |

These are today's `bug_spec` keys from `episode_runner.py` (`staging_failed`,
`oracle_result`/`oracle_detail`, `fired`, `app_crash_count`/`app_crashes`,
`ended_in_package`/`off_app`, `adbd_at_end`). The canaries and crash count were recorded
and not scored before; QUA-3828 uses them when a harness declares `observations` `none` or
`partial` (`journey.death_measured`: the blocking bug's canary fired and the crash count is
at least 1).

## Rules that span files

`validate_record` checks these beyond the schemas:

1. `seq` counts lines from 0; event ids are unique; `t` never decreases.
2. Every `evidence_refs`, `action_id`, `recorded_actions`, `finding` and `source_test`
   names an id that exists, of the right type (`action_id` and `recorded_actions` name
   action events; `action_id` an earlier one).
3. Every `file` exists and lies inside the record folder.
4. `verdict` is `not_applicable` on the exploration track and never on the journey track.
   `source` `none` has a null verdict and no bugs; `result_line` has no bugs.
5. `observations` `none` means no text observation; `actions` `none` means no action.
6. `budget` `wall_clock_only` means `gates.budget` is `not_enforced` (or not run);
   `isolation` other than `enforced` means `gates.contamination` is `not_checkable` (or not run).
7. A failed staging means the agent was not launched. An agent that was not launched has
   a null `exit_code` and `cost_source` `not_launched` (or `model_free`).
8. The exploration track has no completion oracle.

## What the scorer may depend on

Allowed:

- The episode record and `device_facts.json`, through the fields on this page.
- The corpus (test cases, truth, known behaviours) and the brief.
- The declared capability levels.

Not allowed (`tests/test_scorer_boundary.py` fails the build on these, QUA-3826):

- Importing any adapter or transcript parser.
- Any tool name, CLI name, model name, server name or reply shape. A tool name may sit
  in `extensions` for people; the scorer never reads `extensions`.
- Any file path layout outside the record folder, and any file in it not named here.
- Any per-app, per-case or per-harness branch in code. The harness is known only through
  its capability levels.
- Notes. A note is never evidence, never a report and never a verdict.

## Mapping from today's scorer inputs

For the translators (QUA-3825) and the zero-difference check (plan V1). Since QUA-3826
the journey verdict is `journey.score_record(record, task)`: it reads the record through
the fields on this page and the case's corpus keys, nothing else
(`tests/test_scorer_boundary.py`). `journey.journey_verdict` builds the record in memory
from the transcript with the adapter's translator and adds what is not scoring: the
contamination scan's hits behind the gate, the transcript's own tool-call counts and
token usage.

| Today | In the record |
|---|---|
| `findings.yaml`, parsed by `journey.parse_report` | `report.json` `verdict`, `bugs`, `parse_errors`; `source` from `report_source` |
| Device evidence: one read and one action, by DevLoop tool name or `adb` shell | Any `observation` (any source, `screenshot` included). Over the 2,811-episode regression set this agrees with the old per-arm rules on every episode (QUA-3826) |
| Grounding: the quote appears in device results, echoes and refusals dropped | `observation` `text`, every source but `screenshot` |
| Screen witness | `observation` with source `screen` or `query` (today's `_observation_texts`: MCP tools whose rule `reads` is set; raw `uiautomator dump`, `cat *.xml`, `dumpsys window`/`activity`) |
| The screenshot-only exemption, final-read truncation | `observation` with source `screen` (MCP whole-screen reads; raw `uiautomator dump`, `cat *.xml`), and its `truncated`; the final state starts after the last `action` of any status. A screen read whose answer carried no screen (`journey._witness_capable` before QUA-3826: a raw answer with no `text=`/`content-desc=` attribute, an MCP answer of status lines only) is recorded as `query` (`translate.carries_screen`) |
| Present-oracle evidence (`metrics.oracle.ok`/`why` on `present:`/`absent:` cases; a diagnostic, since their completion is the witness) | `observation` `text`, every source but `screenshot`. Before QUA-3826 it also read the agent's call arguments and echoed replies, which the record holds only as notes or `extensions`; this moves the diagnostic on 18 regression-set episodes and no verdict (docs/scoring.md) |
| `interactions.json`, `hook_steps` | `usage.json` `steps` with `steps_source` `bench_meter` |
| `truncated`, `timed_out`, `call_capped`, `exit_code` sentinels | `episode.json` `stop` |
| `step_cap` | `episode.json` `limits.step_cap` |
| `active_bugs`, case id, arm (`tooling`) | `episode.json` `active_defects`, `case_id`, `condition` |
| Contamination scan, budget hook | `episode.json` `gates` (written by the adapter-side gates, QUA-3827) |
| A canary for a defect that was not switched on (`flags_broken`, excluded) | `device_facts.json` `fired` not a subset of `episode.json` `active_defects`; derived, no field of its own |
| `oracle_result`, `fired`, `app_crash_count`, `ended_in_package`, `staging_failed` | `device_facts.json` |
| Token usage and `pricing.usage_metrics` | `usage.json` |
