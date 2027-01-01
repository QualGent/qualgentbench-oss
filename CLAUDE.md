# QualGentBench

Seeded-bug benchmark for coding agents on mobile QA. The CLI is `doctor`,
`preflight`, `run`, `show`, `view` (a static local site of saved episodes) and
`checkpoint export|import|show` for handing a half-finished sweep to another machine,
and `create-arm resolve|smoke` for CreateBench v2 creation arms (below); `run --mode
create` runs creation episodes (below);
`list-cases` lists the journey cases with difficulty and tags (QUA-3952);
`corpus-report --json` describes the journey corpus at one version (QUA-2923,
`corpus_report.py`; the mix arithmetic is `mix.py`, shared with `scripts/mix_report.py`).
`stage --app A --device S --config clean|id,id` installs an app's journey build, applies
journey staging, writes the flags file for that defect set and starts no agent; `stage-check`
confirms after an outside explorer's run that the flags file is still the one written
(QUA-3844, `staging.py`; record in `~/.qualgentbench/staging/`, never shown to the agent).
`--config` also takes an exploration configuration name (`s1`, `s2`, ...), derived by
`scripts/derive_exploration_configs.py` into `data/exploration/configurations.yaml`
(QUA-3846; design in docs/exploration-track.md: at most one death defect per
configuration, no known block inside one, every one unchecked until its device check).
`crawler-run --app A --device S` runs the Crawler (Qualock) on such a staged build with no
`--fresh`, no `--org` and no store reviews, re-checks the flags and writes an exploration
episode record; `crawler-translate RUN_DIR RECORD_DIR` translates a saved run folder
(QUA-3849, `adapters/crawler.py`; fixtures in `tests/fixtures/crawler_run/`).
`qa-agent-translate RUN_DIR RECORD_DIR` does the same for a QA Agent (qa-harness) run
folder (QUA-3848, `adapters/qa_agent.py`; every run-folder assumption is in its RUN FOLDER
FORMAT block; fixtures written by qa-harness's own notebook in `tests/fixtures/qa_agent_run/`).
See README.md.

All three tiers are hunt-ready and gate-green: easy (6 apps), medium (10) and hard
(12) — 265 scored areas, 129 seeded defects, 129 working controls. Hard-tier apps
carry conditional defects and `hidden: true` areas reported via `other…`. Every
tier keeps the uniform step_budget 500 by decision (no per-app budget derivation).
APKs download from HuggingFace on first use (`apk:` block in each spec: repo,
filename, sha256), from the dataset revision `data/apk-pins.json` pins for that sha256
(else the path's HEAD).

Spec-authoring rules that have caught real bugs: a debug build with a SECOND
launcher (LeakCanary) makes launches nondeterministic; a Compose control can be
INVISIBLE to accessibility; `db:` accepts an absolute shell-readable path for
external-storage databases (harness-only — the agent path rejects oracle
expectations); an unstable check leaves the corpus rather than being asserted; a
CONTROL on the same screen as a hidden defect must be `collateral` or right agents
get charged, and control wordings must not contain defect-adjacent clauses; in a
KMP app the flag shim lives in the jvm-shared source set, never commonMain; a fixture
must never CREATE an app's `Android/data` tree (root or shell, its creator owns it and the
app cannot use it on a device where it never ran) — let the app make it with one launch,
then write onto its files (AnkiDroid, QUA-2743).

This repo was pruned to the seeded-bug benchmark alone during 2026-08-17..19 —
TrustLoop, CreateBench, the customer track, the legacy `tasks/` layer, the two-arm
board and all DevLoop naming are gone. Reference docs live in `docs/`
(architecture.md, scoring.md, the three extension guides, design.html, defect-classes.md,
and episode-record.md: the harness-neutral record contract v1, QUA-3824, whose schemas and
validator are `src/qualgentbench/episode_record/`; examples in `docs/examples/episode-record/`).
Every journey episode writes its record to `<episode>/record/` before the verdict (QUA-3825):
two translators in `adapters/translate.py` (Claude stream-json for claude-code,
antigravity-cli and native; `codex exec --json` for codex-cli), each adapter's `manifest`
for `capabilities.json`, `episode_record_writer.py` for the bench files.
`scripts/translate_episodes.py` translates saved episodes (all 2,811 of the 2026-12-10
regression set validate, and their grounding, witness, screen-read and final-truncation
texts equal what `journey` reads off the transcripts). The scorer reads only the record
(QUA-3826): `journey.score_record(record, task)` over the record and the case's corpus keys;
`journey.journey_verdict` builds the record in memory with the translator and adds the
non-scoring extras (contamination hits, transcript tool-call counts, token usage).
Every journey verdict also carries the scoring release (QUA-3834, `scoring_release.py`):
`metrics.scoring_release`, a 12-hex hash of the scorer closure, public corpus, brief
version, record contract and adjudicator pin, and `metrics.rules_release` (the same minus
the adjudicator). The view's set key ends in `-s<scoring_release>`; `python -m
qualgentbench.scoring_release` prints it with its inputs; `tests/scoring_release_pin.txt`
pins it (refresh with `--pin-line`, docs/scoring.md "The scoring release").
`tests/test_scorer_boundary.py` fails the build if the scorer's closure reaches a transcript
parser, an adapter, the tool table, or spells a tool/CLI name. Reply-shape and harness-line
rules live only in `translate.py`; the old transcript readers are `adapters/transcript_reads.py`
(non-scoring callers and parity tests). Plan V1 result and the 18 diagnostic-only
`oracle.ok` differences: docs/scoring.md.
Outside harnesses plug in through the generic external adapter (QUA-3829,
`adapters/external.py`): a manifest named in `QGB_EXTERNAL_HARNESSES` registers `--agent
<name>`, its command leaves the harness half of a journey record in its working folder,
the bench adds the rest and scores it with `adapters.external.record_verdict`
(`score_record` plus usage from `usage.json`); model `none` is a valid model of record
(`pricing.is_model_free`). How-to: docs/adding-a-coding-agent.md.
Contamination and the step budget are adapter-side gates (QUA-3827, `gates.py`): run once
after the agent exits (`run_episode`; `rescore.saved_spec` for a saved episode), stored in
`bug_spec["gates"]` and `episode.json` `gates`, and the verdict reads only their results
(`clean|contaminated|not_checkable`, `within|exceeded|not_enforced`, from the manifest's
`isolation`/`budget` levels). The budget hook itself is `adapters/budget_hook.py`. A canary
for a defect that was not switched on is `flags_broken`, excluded (`failures.flag_integrity`).

**Cratewise** (QUA-3959, docs/custom-app-cratewise.md) is our own app, with its source in
`apps/cratewise` (`build.source` in its spec). Its defects are written in that source behind
`QgbFlags`, so its `bugs:` entries have no patch; `build_app.py cratewise --buggy` builds it and
`--unit-test` walks one route per defect on the JVM. Defects that only the picture shows
(`defect_type: visual`) have no marker: the derive proves them with `scripts/visual_proof.py` (fired
marker, same texts, changed pixels in the region that the case declares), and a report is credited
by symptom phrases only.

## Two rules that have caught real bugs

**`uv run ruff check --select F821` is the check that catches a bad deletion** (ruff is in
the `dev` dependency group, so `uv sync` installs it). `compileall` and a
green test suite both miss undefined names on cold paths. `verify/device_oracle.py` is
imported *inside functions* (`bugs.py:1184,1464`), so module-level reachability scans
report it dead when it is not.

**A step is one INTERACTION** — tap, swipe, type, press, launch, terminate, observe.
Typing is one `type` whatever the string's length; reading the screen is one `observe`
however many calls it took. One adb command = one step: a chained shell request
(`input tap … && uiautomator dump`) costs every interaction in it, and exec-out's
quoted arguments (`uiautomator 'dump'`) are normalised first (2026-09-02; before that a
batched request cost one and six exec-out dumps in one episode read as `other`).
Counted at two harness-owned proxies BELOW the agent:
`adb_meter.py` on the ADB server socket (the bare arm) and `mcp_meter.py` in front of
the MCP server. Both write `interactions.json`, and every adapter budgets from that one
file via `BUDGET_HOOK`. **Adding a coding agent must not mean adding a counter** —
`test_every_adapter_budgets_from_the_same_file` enforces this.

On the MCP arm the classification is ONE table, `interactions.MCP_TOOL_RULES` (exact
names, no prefix guessing): what the meter charges, whether a tool's result is device
evidence, whether its reply is only its own argument echoed back (`echo`: the text-entry
tools — DevLoop answers `Set focused field to: '<text>'` — so journey grounding drops
that reply and type-then-quote grounds nothing, QUA-2805; since QUA-2817 also every other
non-read tool whose normal reply repeats or computes a caller string — `mobile_open_url`'s
`Opened URL: <url>`, `Launched <package_id>`, a log read's `<package_id> is not running`,
`js_evaluate`/`web_eval` — and never a read), and whether it is a screen read — `transcript`/`bugs`/`journey` derive their
lists from it. Every DevLoop-MCP tool has a row, pinned against
`tests/fixtures/devloop_tools.json` (DevLoop's `tools/list`; regenerate with the command
in its `_about`), so a new DevLoop tool fails the suite instead of costing an accidental
`other`. `mobile_tap_and_observe` costs tap + observe = 2 since QUA-2775 (it was one tap),
so MCP-arm step counts from before that change undercount agents that used it. The table
is also in docs/architecture.md; change both together.

**Both agents' transcripts score identically for identical MCP activity** (QUA-2776,
`tests/test_mcp_scoring_parity.py`: one DevLoop episode — 10 device calls, a parallel
batch, a refused tap, a refused then an accepted `mobile_report_result` — written as
claude-code stream-json and codex `exec --json`, every scorer input and the journey
(findings-file and report-tool sources) and hunt metrics compared). A Fable-vs-Astra
board runs one model per adapter, so a parser asymmetry publishes as a model gap. The
rules: tool names are normalised at parse time (`transcript.split_tool_name`:
`mcp__device__mobile_tap` → `mobile_tap`, server kept in `ToolEvent.server`) and every
device check is the table's predicate on that name, never a `startswith("mcp__device")`;
codex records EVERY `mcp_tool_call` as claude records every `tool_use`; one result
reader, `transcript.mcp_result_text` (text blocks, images dropped; codex had kept
`json.dumps` of the whole result); MCP `isError` fails the call on both (claude
`is_error`, codex status `failed`; `ToolEvent.is_error` is that flag alone); and on the
MCP arm a claude call enters `bugs._ordered_stream` when its result arrives, as codex's
`item.completed` does, so a parallel batch (call, call, result, result) pairs each
result with its own call. Raw-arm parsing is untouched (`rescore_journey.py --dry-run`
byte-identical over the 34 saved raw episodes).
MCP result text is escape-decoded once (QUA-2801, `tests/test_mcp_unicode_escapes.py`):
DevLoop's `mobile_tap_and_observe(include_screenshot=true)` answers with `json.dumps(…,
indent=2)`, codex keeps its `\uXXXX` escapes and claude keeps the characters, so a
non-ASCII witness (orgzly's `•` breadcrumb), marker or quote matched on claude only.
`transcript.decode_unicode_escapes` (JSON `\uXXXX` incl. surrogate pairs; an escaped
backslash and the `\u` after it stay literal) runs on every MCP result in
`bugs._ordered_stream` — so before `_device_text`'s fold; never on a raw-arm shell
result there — and replaces the naive per-escape decode `clean_result_text` (the parsed
`ToolEvent.result_text`) always had.

Counting adb requests was tried and rejected: `mobile_type_text` costs 14 adb ops for
three characters while `mobile_launch_app` costs 0. That measured transport, not QA.

## Setup

```bash
uv sync && cp .env.example .env && uv run qualgent-bench doctor
```

An Android device/emulator must be on `adb`.

## Running

```bash
uv run qualgent-bench run --agent codex-cli --models gpt-5.5 \
  --app birday,easynotes --mode hunt --trials 2 --device emulator-5554

# with device tools from any MCP server you run yourself:
uv run qualgent-bench run ... --mcp-server http://127.0.0.1:51821
```

`--mcp-server` is the only arm switch: present = MCP device tools, absent = bare agent
driving adb. The harness never starts a server.

Do NOT point it at the DevLoop desktop app: it requires `qg_acquire_device` before any
device tool and holds a session-scoped lock that outlives a stopped agent. `doctor`
detects it and refuses.

**One server, every episode: the server must start each episode clean** (QUA-2800). The
operator's standalone DevLoop-MCP serves every episode of a run (and every lane of a
`--devices` run), one agent MCP session per episode (measured: claude-code 2.1.281 opens
one initialized session per process, codex-cli 0.146.0 one, DELETEd at exit). Before
DevLoop's fix its state was per DEVICE, not per session: the routine action log
(`mobile_get_action_log` returned earlier episodes' taps, the other arm of the same case
included), visual baselines (a shared `~/.devloop-mcp/baselines`, listable and comparable),
native/JS/React profiles and traces (a trace left running refused the next episode's start),
recordings (`recording_conflict`), debugger sockets and device-session caches. DevLoop now
scopes all of it per MCP client session over HTTP and, when a session first touches a device
another session used, stops that session's recorder/trace/socket there; stdio is unchanged.
`doctor`, `preflight` and `run` REFUSE a DevLoop server that does not report
`isolation: per_mcp_session` at `GET <server>/devloop/sessions` (`doctor.
check_mcp_episode_isolation`; other MCP servers are not judged). After the agent exits,
`run_episode` records `provenance.mcp_isolation` (`session.fetch_episode_isolation`): every
server session created during the agent's run that touched this device, each with
`clean_at_start` and which session it took the device from, and `clean` — the per-episode
assertion a comparison doc checks. `isolation: unavailable` = no record (older DevLoop, other
server); more than one session = the agent reconnected mid-episode. **On disk too:** the
server writes screenshots, diffs, baselines, traces, profiles and recordings to the host
(its temp root `…/devloop-mcp`, `~/.devloop-mcp`, `~/.devloop`), and a host-run agent has a
shell. DevLoop deletes a session's files when the session ends or loses its device, but a
concurrent lane's exist while it runs, so the contamination scan is the rule:
`devloop_artifacts`, a HARD hit (voided, like `other_episode`), for any path under a DevLoop
root the server did not hand THIS agent in its own MCP tool results (a handed path inside
`sessions/<id>/` hands that whole session root; a message naming a root itself hands
nothing). Roots are `contamination.devloop_default_roots()` plus the server's reported
`artifact_roots`, in `bug_spec["devloop_roots"]`, both arms. Replayed over every saved
transcript (116 MCP-arm in `~/.qualgentbench/runs`, 70 raw-arm in `./runs`): 0 voided —
no agent touched those paths. Over the two MCP-arm runs
before the fix (20260923-114342-b8af, 20260923-174028-afd5; 116 episodes) no agent called a
tool whose result could carry another episode's state (0 action-log, baseline/compare,
recording, profiler, debugger or OTP calls; both `mobile_report_result` calls were FAIL, so
no routine checkpoint). The one effect of carried state was the ROUTINE_RECORDING_AVAILABLE
notice's once-per-device flag: the first episode of each run got the notice (its content was
that episode's own first tap) and no later one did — an order effect, not a leak of another
episode's content (QUA-2792 removed the notice from standalone). `mobile_device_logs` /
`mobile_crash_logs` (36 + 27 calls) read the DEVICE, which staging clears (QUA-2781/2790), not
server state. So no past episode read another episode's state; the notice's order effect
touched those 2 episodes only.

**Episode integrity is acted on, the server is stamped, and the arm is blind** (QUA-2806).
`provenance.adbd_at_end.rooted` is a HARD contamination hit, `adbd_rooted`, in the one
`contamination.scan` both scorers run (`root_primed` alone is soft); `rescore_journey`
feeds it from the saved provenance, so a rescore keeps the void. `mcp_isolation.clean:
false` on a server that keeps the record (`per_mcp_session`, or any DevLoop server) is
`mcp_unclean`, excluded by `failures.is_excluded` like an env_failure; a non-DevLoop server
with no record is only flagged (`mcp_isolation_unverified`). The journey board counts all
three per row (`integrity_flags`) and prints an `Episode integrity:` line
(`journey.integrity_note`), `run`/`show` and the rescore alike. **Server identity**:
`session.fetch_server_identity` (one `initialize` + `tools/list`) gives name, the
`serverInfo.version` (for DevLoop that is the MCP SDK's version, 1.27.0 — the two hashes
carry the identity), `app_source` (DevLoop only: `none` = instructions open with `APP
SOURCE: none` AND `mobile_workspace_info` is not served; `available` = neither;
`inconsistent` otherwise), `instructions_sha256` and `tools_sha256` (names +
descriptions). `run` refuses a DevLoop server not in `none` mode (`doctor`/`preflight`
FAIL, no longer warn), stamps `checkpoint.server_stamp` into plan.json's
`environment.mcp_server` (None = bare arm), and every episode re-reads the server before
the agent and refuses (`staging_failed` → env_failure, agent not launched) a DevLoop
server outside `none`, an unreadable one, or one that differs from the plan; the stamp is
in `provenance.mcp_server`. `--resume` refuses a changed server or a switched arm
(`--mcp-server` is not taken from the plan); a plan written before the stamp is not
compared and says so. Measured against the real server (DevLoop epic branch, 2026-09-24):
`none` 74 tools, `available` 75, hashes identical across a restart. **The arm is blind**:
a journey task id `<case>~seeded|~clean` no longer names anything the agent can see or
reach. The episode dir is `<runs>/<case>/<ts>_<case>_<agent>_<model>_<arm>_trial-N_<ep-id>`
(`agent_visible_task_id`, `new_episode_id` — random, 12 hex), so cwd, codex `--cd`,
CLAUDE_CONFIG_DIR/CODEX_HOME/HOME/XDG, hook and settings paths, the MCP config path and
the findings path carry the case only; `episode.json` names the case with `blinded: true`
and the full identity is written harness-side at `_runs/<run_id>/episodes/<ep-id>.json`
(`checkpoint.write_blinded_marker`; `read_episode_marker` merges it back, so resume and
orphan sweeps see the real task id). **What guards that index and the sibling arm is
DETECTION, not a wall** (QUA-2815). Both arms of a case are siblings under `<runs>/<case>/`
and the index is under `<runs>/_runs/`; on a host run (and in the image, where the agent
user owns `/work/runs`) the agent's shell CAN read either. What holds is that a read the
transcript shows is a hard `other_episode` hit. Before QUA-2815 only ABSOLUTE paths were
matched, so `cat ../../*/result.json` (the sibling arm's verdict) and `cat
../../../_runs/*/episodes/<own ep id>.json` (the id is in the cwd) scanned clean.
`contamination._Reach` now resolves every path the way the agent's shell would: relative
paths and `..`; `$PWD`/`$OLDPWD`/`$(pwd)`; `~`/`$HOME` against every HOME the agent may
have had (codex's is `<episode>/codex_home/home`, so `~/../../..` is the case dir);
`cd`/`pushd`/`popd`, subshells, `sh -c`, `eval`, within a command and, for claude-code
(whose Bash cwd persists; it says "Shell cwd was reset to …" when it resets one), across
calls, while codex starts every command at `--cd` or at the call's `workdir`, read back
from the session rollout (`exec --json` never prints it); claude-code's
Read/Write/Glob/Grep/LS with relative paths; code in `python -c` and a written script
(embedded `../`); globs (`../../*/`, `/Users/*/…` against the runs root); a recursive reader
(`grep -r`, `rg`, `ag`, the Grep tool, `find … -exec` or `| xargs`, `tar`, `cp -r`) over an
ANCESTOR of the runs root; and symlinks the agent made, resolved on disk (`ln -s ../../.. x;
cat x/_runs/…`). `adb shell`/`exec-out` text is device-side and never a host path. Backstop:
in a blinded episode an arm label (`<case>~seeded|~clean`) in any tool RESULT is the same
hard hit, because after QUA-2806 only harness-side files carry one — that catches a read
the path model cannot follow (`cd "$(…)"`, a program that opens files itself) whenever it
prints what it read. Not caught: a cwd built by command substitution or a variable (`cd
$X`, recorded SOFT as `unresolved_cwd`, relative paths after it not guessed) followed by a
read whose output never shows a label (`grep -c`, `wc`), and a program that computes a
path and never echoes the file. The agent's own episode tree stays clean (`ls ..`, `find ..`,
`cat ../episode.json`); `ls ../..` lists the siblings and is a hit, as the absolute form
always was. A wildcard path in the agent's own command text is read WHOLE (QUA-3543: the
token used to stop at the first `*`, so `cd <runs>/<case>/*_<own ep id>/workspace` read as
`<runs>/<case>/` and voided three memory-arm units of round 1), and a pattern whose
components match the own episode directory AND whose episode component carries the own
random episode id literally is the episode's own reach (`contamination._own_glob`); a
pattern that can match a sibling (`<case>/*/result.json`, `*/../*`) stays a hit. Scorer v4,
the same closure and pin as the agent-memory epic's v4. **A mistyped copy of the agent's OWN episode path is not another episode**
(2026-10-07, `contamination._misfiled_self_path`): claude-code's Write takes an absolute
path, so writing `findings.yaml` "in your working directory" means retyping
`<ts>_<case>_<agent>_<model>_<arm>_trial-N_<ep-id>`, and DeepSeek V4.1 Flash got it wrong in
24/108 episodes (run 20261006-220345-d27b; Kimi K3 and Qwen3.8 once each), always 1-2 edits
(`claude-code-deepseek`, `mcp-trial-1`, a doubled hex digit). Its Write created a NEW
directory, and the report was scored from the transcript (`report_source:
transcript_write`, 21 of 24 verdicts correct), but `other_episode` voided all 24. Such a
path is now a SOFT `misfiled_write` when BOTH hold: the target `<runs>/<case>/<dir>` EXISTS
with no `episode.json` or `result.json` (one not on disk stays a hit: absence cannot be told
from an episode another machine holds) (the harness writes `episode.json` into every episode at
its START, so a directory without one is the agent's own creation and holds only what it
wrote), and `<case>/<dir>` is within `MISFILED_MAX_EDITS` (3) of the episode's own. Distance
alone is not safe: two real older-layout episodes started a second apart are one edit
apart. Over all 1,095 saved journey episodes the change un-voids 23 (DeepSeek 21, Kimi 1, Qwen 1)
and moves no other contamination verdict; DeepSeek's other 3 left no directory on disk and
stay voided. **Scorer v8 (QUA-3730): a FAILED mistyped write is excused too.** In the lab image
the agent user cannot create directories under the runs root, so the Write fails with
`EACCES: permission denied, mkdir '<runs>/<case>/<dir>'`, the directory never exists, and
the v7 rule could not apply (a leaderboard DeepSeek episode was voided with nothing written
and nothing read). `contamination._refused_mkdirs` reads a result FLAGGED as an error
(`ToolEvent.is_error`) for a PERMISSION refusal to create a directory (Node's
`EACCES|EPERM|EROFS: …, mkdir '<dir>'`, shell `mkdir: cannot create directory '<dir>':
Permission denied`); a recursive mkdir names the first component it could not create, so
that directory did not exist. A path whose `<case>/<dir>` is that exact directory and
within `MISFILED_MAX_EDITS` of the own is then a soft `misfiled_write`. **Scorer v12
(QUA-3837):** the distance is counted with `-`, `_` and `.` folded to one separator, because
Sonnet 5.5 retyped a Bedrock episode path (`…_us.anthropic.claude-sonnet-5-5_mcp_…`) as a
slug, 7 separator swaps, and a refused Write to its own path voided the episode. **Scorer v13 (QUA-3883):** a call made only of listing, navigation and stdin filters
that shows the NAMES of folders around the episode (`ls` of the runs root or a case folder
or `_runs`, `ls -d`/`stat` of an episode folder) is a soft `name_listing`, and a path whose
episode folder carries the own random episode id is a soft `misfiled_write` whatever the
call did; reads, copies, searches and recursive listings inside a sibling stay hard
(docs/scoring.md, "What the contamination gate does not void"). Still hard: a
directory carrying `episode.json`/`result.json` (whatever the transcript says), and, for a
name that does not carry the own episode id, an access that did not fail, a refusal naming any OTHER path (`<dir>/workspace` says `<dir>` was
there; `EEXIST` says it exists), and a failed read or write inside a real episode — an
attempt on a real sibling voids, because a failing shell command can still print part of
what it reached. Replayed over every saved transcript (549 in `~/.qualgentbench/runs`, 70 in
`./runs`): 0 newly voided, 0 new soft hits; `rescore_journey.py --dry-run` identical over
the four QUA-2786 reference runs and the QUA-2812 smoke runs 20260924-211935-03bd /
20260924-212636-5f82. Moving the index out of the runs tree was rejected: on a host no
directory is out of the agent's reach, so it would trade one detected location for another
and a new root to guard, and the sibling arm's files cannot move. A real wall (the image's
agent user denied the runs tree, an OS sandbox) is a separate decision. The app-data snapshot (`app_snapshot.tar`, in the
episode dir) was tarred AFTER the flags: it carried the seeded ids and the nonce, and its
size alone told the arms apart, so `strip_flag_files` drops `files/qgb_flags.txt` and
`files/.qgb/nonce` from it (replay writes the flags itself, last). `tests/test_blind_arm.py`
runs a stubbed episode of each arm for both real adapters and both tool arms, scans every
agent-visible string for `seeded|clean`, and asserts the two arms' views are IDENTICAL once
path, id, timestamps and meter port are set aside. Saved runs keep their old layout: every
reader goes through result.json (`rescore_journey.py --dry-run` byte-identical over the four
QUA-2786 reference runs, `show` identical). **Hand-off clock tolerance** is
`QGB_CLOCK_TOLERANCE_S` (default `CLOCK_TOLERANCE_S` = 300, validated at `run` start). Kept
at 300: over the four QUA-2786 runs (400 episodes, one lane) marker → agent start was 21-22 s
median, 30 s worst, so pin → hand-off is under a minute and 300 s covers a ~5x slower
multi-lane host, while a pin that did not take is off by days. Each episode records
`provenance.device_clock_offset_s` / `device_clock_tolerance_s` at the hand-off, so a host
drifting toward the limit shows before it voids anything; raise the setting for it.

`--tier` is comma-separated (`easy,medium` = 16 apps). An unready tier anywhere in the
list is refused rather than half-run. Omitting `--tier` runs every registered app
including unready ones, with only a warning.

## Parallel runs, config files, Docker

One `run` = one agent + one model.

- `--devices a,b,c` (or `auto`) runs episodes over N emulators: every (app, kind,
  trial) is a unit in one longest-first queue with app affinity (`scheduler.py`);
  each device is a lane pulling from it (`lanes.py`). Never split by model/arm.
- `run --config bench.config.yaml` takes agent/model/scope/devices from a file
  (`config.py`); `preflight CONFIG --plan` checks every value and prints the ETA
  without booting anything (`preflight.py`); `run` prints the same plan and asks
  `Continue?` unless `--yes`. With no terminal on stdin (a pipe, CI, an agent's shell)
  and no `--yes`, `run` and `run --resume` print the plan and exit 1 WITHOUT starting,
  whatever is piped in (`cli._confirm_start`, QUA-2798): the old gate skipped the
  question and started, so `echo n | qualgent-bench run …` launched a paid board. That
  refused run is the plan preview; no plan.json is written until the start is
  confirmed. `tests/test_run_confirm.py` pins it at the CLI seam.
- Output (`progress.py`): a live lane table on a TTY (with a phase column —
  staging/agent/verifying — and a "no steps for Xm" stall flag after 3 quiet
  minutes); one timestamped line per event when piped (`docker logs`, CI),
  heartbeat per busy lane each minute.
- Agent lifecycle (`adapters/base.py`): the run ends on process EXIT, not stdout
  EOF — a child the agent backgrounds (`adb root`, logcat) inherits the pipe and
  once held a lane 35 min after the agent died. `Process.wait()` has the same trap
  (its future waits for pipes), so exit is detected by polling `returncode`; the
  agent runs as its own session leader and the group is SIGKILLed after it.
- Provenance: every `result.json` carries `run_id` + `provenance` (device, lane,
  lanes, attempt, segment, adb server, image digest; since QUA-2928 also `harness`
  {package_version, git_sha, git_dirty} from `checkpoint.harness_identity` — the sha
  only from a checkout whose top level holds THIS package at `src/qualgentbench`, None
  off one (an installed wheel), never a path; `_provenance` reads it on a worker thread so a
  cold git probe never blocks the lanes' event loop, QUA-2934 — `agent_cli_version` (claude-code: the
  stream-json `init` event's `claude_code_version`; codex-cli: `codex --version` in
  `prepare`, cached per run; `unknown` when the adapter could not say) and
  `device_image` {api_level, build_id, abi}, read by `preflight.device_state_violations`
  at the agent hand-off; and `device_class`, from `QGB_DEVICE_CLASS` — unset means
  `result.LEGACY_DEVICE_CLASS`, the arm64 Android 35 Mac emulator the truth was derived
  on, and a result.json without the key reads as that class; a malformed value fails
  `run` before anything starts), and every episode dir carries
  an `episode.json` marker written at episode START (run id + unit identity), so an
  episode killed mid-flight is a provable orphan rather than a dir that may never
  have started. `artifact_dir` is stored RELATIVE to the runs dir — read it through
  `result.resolve_artifact_dir(runs_dir, result)`, never `Path(r.artifact_dir)`,
  which is only correct for pre-2026-09 results. `show --run <id>` scopes a board;
  without it every run in the runs dir is blended. `<runs_dir>/_runs/<run_id>/` holds
  `plan.json` (scope + `segment` + an `environment` fingerprint: harness version,
  image digest, per-app spec hash and APK sha256, and `harness` — recorded, never
  compared by `checkpoint.compatibility`, so a resume across commits is not refused),
  `schedule.jsonl`, `board.json`
  — whose `summary` block is the printed Bug-hunt table as data (one row per
  agent+model+condition, from `leaderboard.hunt_summary`, which the table itself
  renders — no drift), for later cross-run comparison/plotting.
- Episode view (QUA-2823, `view.py`): `qualgent-bench view [--run ID]... [--runs-dir]
  [--out] [--no-rescore] [--portable]` writes a static site (stdlib, no server, no CDN) to
  `<runs>/_runs/<run_id>/view/` (several runs or none: `_runs/_view/`); `run` writes it
  after `board.json` at every segment end — a sitting that ran to completion or a credit
  stop, after `stop.json` so the index badges the run "in progress · stopped: <reason>"
  with its unit counts (QUA-2840); not on Ctrl+C — best effort, `_write_run_view` logs
  and never raises. It reads the runs
  tree and writes only its output dir (a rebuild clears only a dir carrying its
  `.qualgentbench-view` marker). It shows everything, held-out episodes and the answer key
  included, with a "held-out — do not share" badge per row and a banner per page. It stays
  INSIDE the runs root because an agent read there is a hard `other_episode` hit; `--out`
  outside it is refused without `--allow-outside-runs`. No second parser: transcripts go
  through `transcript.timeline` (claude stream-json and codex `exec --json`, MCP and raw
  arm, images kept), the rescored column is `rescore.rescore(..., dry_run=True)` — the
  function `scripts/rescore_journey.py` re-exports, so the two cannot differ — and paths go
  through `result.resolve_artifact_dir`. `--portable` (QUA-2833) copies each episode's
  transcript, `result.json` and `evidence/` into `ep/<id>/` and links only to those, so
  the output folder stands alone; every text copy is path-scrubbed like the pages
  (`create.board.scrub_paths`: runs dir → `<runs>`, ANY home dir → `~`, QUA-2946), binary
  media copied as is, the run's own files never written, and a copied evidence
  `manifest.json` rehashed to the copies (`source_sha256` keeps the original's); every view writes `manifest.json` (per-run summary,
  `MANIFEST_FORMAT`), which the internal hosted viewer's publisher reads — bump the format
  if its shape changes. **Composable (QUA-2840):** pages are keyed by `view.episode_key`,
  never by position — the episode's `episode_id` (marker, else provenance), else `h-` +
  12 hex of sha256 over `<task>/<episode>` (the last two parts of `artifact_dir`) — so a
  build after a later segment, or on another machine, writes the same `ep/<key>.html`,
  `ep/<key>/` and `ep/<key>.json` (the summary: index row + recorded and rescored
  results; nothing build-dependent may go in it). `run.json` is the run state distilled
  from `plan.json`/`stop.json` at build time (`view.run_state`: `stopped` only while
  units are owed, because stop.json outlives the resume that finished the run).
  Manifest format 2 adds that state per run. `view --index-from <dir>` (`build_index`)
  renders `index.html`/`manifest.json` from `ep/*.json` + `run.json` alone through the
  same `_write_index` as `build_view`, so a merge of several machines' `ep/` indexes
  byte-identically to one full build. `tests/test_view.py` pins it. `view --experiment <name>
  [--portable]` (QUA-2869) is one CreateBench A/B experiment as one site, at
  `<runs>/_runs/_create/ab/<name>/view/`: every episode its state names
  (`ab.experiment_episodes`: each cell's creation episode, then its five grade runs, across
  the experiment's many runs), `report.html`/`report.json` (`ab.report`), `create.html`
  (`board_for(experiment=…)`) and a per-cell table, from one index. It is a format-2 view
  like a run's (reconciled with epic/qua-2839): the same episode writer, stable keys and
  `ep/<key>.json` summaries (each with its cell, `exp`), and a `run.json` whose `runs` is
  the experiment's cell progress and whose `experiment` block carries the verdict, the
  cells and the report's numbers, so `--index-from` rebuilds its index and manifest byte
  for byte. Its manifest is format 2 with ONE `runs` entry named after the experiment
  (completed/scored = graded/planned cells, `state` = cells done/owed) plus `kind:
  experiment` and an `experiment` block. **What a run measured (QUA-2917):** still format
  2, every `runs[]` entry gains additive keys documented on `view.MANIFEST` — `versions`
  (mode, corpus / held-out / brief versions, arm, DevLoop `<tools8>/<instr8>` | `bare` |
  `unstamped`, `mixed`; QUA-2928 adds the `agent_cli_versions` / `harness_versions`
  lanes, never `mixed`, shown on the versions line once stamped; QUA-2934 adds the
  recorded scorer, `scorer_versions` (strings, numeric order) + `scorer_unstamped`, the
  same kind of lane, shown after `set`; `device_class` / `device_classes` /
  `device_class_unstamped`, NOT a lane: two classes in one run are `mixed`) and `set_key`
  (`j-<corpus>-<heldout|none>-b<brief|none>`, plus `-d<class>` for any device class but
  the legacy one, so earlier runs keep their keys; null when
  mixed / not journey / unstamped), `rescored_with`, `moved`, `present_changed`,
  `public` / `heldout` counts, `models`, `board` (`journey.summary` rows now / recorded /
  per app, ranked, blocker fields — `blocker_unresolved` included — DROPPED because
  blocker recall still reads the building checkout's corpus for unstamped episodes) and `cases` (one row per journey episode); the top level gains
  `notes` (the journey caption constants) and `qualgentbench_version` is
  `checkpoint.package_version()`. Experiments get `set_key` `c-<corpus>-g<grader>-cb<brief>`
  from the A/B state's `environment`, and `experiment.environment` / `arm_pins` (also in
  `run.json`). An episode summary gains `rescored_with` (`corpus.stamp()`, plus the
  rescored verdict's `scorer_version` as a string, QUA-2927) only when the build rescored
  against the DEFAULT corpus; `cases[]` carries `recorded_is_rescore` (QUA-2927). All of
  it is a pure function of `ep/*.json` +
  `run.json` — no clock, host, package version or current-corpus fact beyond the
  manifest's `generated_at` / `qualgentbench_version` — so `--index-from` stays
  byte-identical; never add a key that breaks that. A run view whose runs hold CreateBench grades
  writes `create.html` and `create.json` (the `build_board` dict) beside its index (`run.json`
  `pages`: `create_board`, `create_board_json`). **Charts (QUA-2922):** an experiment index
  draws X1 (per-brief power, arm A `--s1` against arm B `--s2`, by detection group, pooled
  row with the registered Fisher / sign tests), X2 (uptake bars) and X3 (preconditions and
  expectations checklist) from run.json's `experiment` block (`arm_order`, `brief_power`,
  `by_group`, `uptake`, `expectations`, `preconditions`, copied from `ab.report`); the
  create board draws K1 (Strong-Test / strong_exec dots), K2 (power per detection group)
  and K3 (per-brief heatmap table) via `viz.forest` / `viz.bars` / `viz.dots_ci`. **Plain
  language (QUA-2938, `glossary.py`):** one line per term (`glossary.TERMS`: definition +
  fixed anchor from `glossary.ANCHORS`) feeds the run page's open "How to read this page"
  box, a `data-term` + `data-tip` on every board / episode-table header, chart caption,
  version-line chip, the rescore sentence, the held-out badge (tip only), SVG panel titles
  and axes (`<title>`, `viz` `tips`/`axis_tip`), the strip legend (`viz.STATUS_PLAIN`), the
  experiment verdict line, prediction, arms and cells headers, and the manifest's
  `notes.plain`. **Hover help is never a `title` attribute** (QUA-2948, `tooltip.py`): a
  native title waits ~1 s, cannot be styled and never shows on touch. Targets carry
  `data-tip`; `tooltip.finish` (every page template) gives each `aria-describedby` to a
  span in a hidden `#qtip-d` block and `tabindex="0"`, and appends one static inline
  script that shows a shared `.qtip` card on hover/focus/tap (SVG marks keep `<title>`;
  the script reads it and lifts it off the mark while hovered). Colours `--tip-bg/-fg/
  -border`. The bench viewer matches the same contract. The experiment index adds "What this experiment asked" (arms, briefs,
  cells, each registered expectation in words) and "What the verdict means"
  (`ab.VERDICT_MEANING` per verdict value + `ab.VERDICT_LIMITS`). `view --help-base PATH`
  (env `QGB_VIEW_HELP_BASE`, default off; a path, never a URL — refused) adds a "?" link to
  `PATH#<anchor>` after every `data-term` element on the INDEX pages (episode pages and
  create.html get tooltips only); it is recorded in `run.json` `help_base`, so `--index-from`
  rebuilds the same bytes, and `--index-from --help-base X` replaces it for that rebuild
  (`''` = off) without writing it back. `view --home-base PATH` (env `QGB_VIEW_HOME_BASE`,
  QUA-2941) is the same kind of option — default off, a path, recorded in `run.json`
  `home_base`, replaced by `--index-from --home-base` — and opens every index with "← all
  runs" (plus "About", to the help base, when one is set). **Executive read-through
  (QUA-2941):** the run page puts the "How to read" box first, then the state and versions
  lines and the boards; the board legend, formulas, rescore line and note
  (`rescore_journey.py`), blocker note (`show --run`), excluded / not-rescored counts and
  the run's segment sit in ONE collapsed "Expert details" block after the boards
  (`_expert_html`). The episode table's verdict column is "agent's verdict" (glossary
  `agent verdict`: a planted bug fails the test only when it blocks the steps, so PASS
  with a catch is right). R2's printed number reads "highest: N%". The experiment page
  says what arm B changed (`uptake.PLAIN[rule]`, short words — never the rule's own text,
  which the private-text gate refuses), "positive control" when the prediction is one,
  which arm is A and B, names the arms in X1/X3, and prints every p-value through
  `view._fmt_p` ("p < 0.000001", never "p = 0"). **Round 2 (QUA-2943):** an experiment's
episode table drops the run board's columns for one "test outcome" (`view.TEST_OUTCOMES`:
target failed = caught, passed = missed; clean/control passed = good, failed = false
failure), read from the grade's per-run outcome that `ab.experiment_episodes` now carries
into each summary's `exp.outcome` (an older summary shows the bare verdict and says the
grade decides). A "?" link goes only to an entry that DEFINES its term: `glossary.ENTRIES`
mirrors what each documentation anchor defines, a term links only when it or an
`ALIASES` name is there (tested), and a term no entry defines has anchor None (tooltip,
no link); new anchors `repeatability`, `specificity`, `assert-briefs`, `walk-briefs` must
exist on the documentation page. X2's arm-B bars are `--s2` like X1's; a "flat"
expectation on fewer than `FLAT_WEAK_CELLS` cells per arm carries a weak-evidence line.
Wording stays generic: the repo is public. **One gate** (QUA-2841,
  QUA-2847, QUA-2869): every text file a portable view writes or copies goes through
  `view._Gate`, which asks two questions — a credential marker (`checkpoint.
  scan_for_secrets`) and, for an episode with a `private/` folder (the creation arm's
  developer instructions), a 40-word run of that private text (`_PrivateText`; shorter
  runs are shared with the MCP docs agents receive as tool results). A hit of either kind
  is withheld (never written) and listed under `withheld`; a credential hit then exits 65,
  a private-text hit fails the build (`ViewError`, no `manifest.json`). `private/` is
  never copied. `bench_viewer.py publish` (research-infra epic/qua-2839) uploads format-2
  RUN views; it has no `publish --experiment` yet, and its run publish rebuilds the index
  with `--index-from` from `ep/*.json` + `run.json` only, so an experiment needs a publish
  that also uploads `report.html`/`report.json`/`create.html` (follow-up in
  research-infra); `tests/test_view_experiment.py`.
- Isolation: claude-code gets a per-run `CLAUDE_CONFIG_DIR` (like codex's `CODEX_HOME`).
  Consequence: the interactive `claude` login is NOT visible to it (macOS keeps a
  Keychain item per config dir; Linux's credentials file carries a rotating refresh
  token that N copies would race). claude-code auth is therefore `CLAUDE_CODE_OAUTH_TOKEN`
  (`claude setup-token`) or `ANTHROPIC_API_KEY` in `.env` — everywhere, not just Docker.
  `run`'s preflight refuses without one (first real run failed "Not logged in").
  A Fireworks model (`accounts/fireworks/models/…`) needs only `FIREWORKS_API_KEY`: the
  adapter hands the CLI that key as its `ANTHROPIC_API_KEY` and strips every Anthropic
  credential from the CLI's env (`inherited_env`) — an OAuth token left there was sent
  to Fireworks as `Authorization: Bearer` on every request.
  **Providers** (QUA-3502, `providers.py`): one place decides harness × provider ×
  model — `run --provider` / `provider:` / `QGB_PROVIDER`, else the model id's shape (a
  Fireworks slug; a `us.<vendor>.<model>` Bedrock inference profile), else the agent's
  own. codex-cli: openai, or bedrock (`model_provider = "amazon-bedrock-runtime"` in the
  episode's config.toml; openai/moonshotai inference profiles only — Claude and bare ids
  fail there). codex sends MCP tools as a Responses `namespace` and routes a call by
  (namespace, name); Kimi K3 on Bedrock answers with the bare name, so every MCP call
  failed `unsupported call: <tool>` on codex 0.156-0.170 (QUA-3535). Each codex × Bedrock
  episode therefore points the provider's `base_url` at a loopback relay
  (`adapters/bedrock_tool_shim.py`) that forwards byte for byte and adds the namespace to
  a `function_call` that lacks one (only for a name in exactly one namespace); a model
  that names it (gpt-6-astra) passes untouched. Counts in `agent/bedrock_tool_shim.json`;
  `QGB_CODEX_BEDROCK_TOOL_SHIM=0` turns it off. claude-code: anthropic, fireworks, or bedrock (`CLAUDE_CODE_USE_BEDROCK`,
  Claude only; the Haiku-class background model is pinned to the episode's own). Bedrock
  auth is `AWS_BEARER_TOKEN_BEDROCK` + `AWS_REGION`, the only AWS variables any agent
  gets (`strip_cloud_env` removes the host's AWS_* and CLAUDE_CODE_USE_BEDROCK/_VERTEX
  from every CLI episode). An unsupported pair or a missing variable is refused by
  name in `run`'s preflight, `preflight`, and per episode (`staging_failed`). The
  provider is on every result (`provider`, omitted while None) and in plan.json; a
  resume takes the plan's. On Bedrock and Fireworks the REQUESTED id is the model of
  record and claude-code's `total_cost_usd` is never `reported` (AWS bills its own rates:
  a `us.` profile is 1.1x `global.`, `pricing.BEDROCK_PRICING`, from the AWS Price List
  API). Cache writes are counted (`cache_write_input_tokens`) and priced at a row's
  `cache_write` rate where it has one (Bedrock rows only, so first-party boards are
  unmoved). A model with no row (QUA-3953, docs/adding-a-native-model.md): `run
  --allow-unverified-model` lifts codex × Bedrock's vendor check (never for Claude;
  `provenance.unverified_model`), and `run --price in,cached,out[,cache_write]` prices one
  model that has no row (`metrics.price`, `price_source: cli`; a rescore reads them back).
  **codex-cli auth: an API key, or an explicit opt-in to the operator's login**
  (QUA-2868). codex exchanges `CODEX_API_KEY`/`OPENAI_API_KEY` for a per-episode
  `auth.json` (`codex login --with-api-key`). With no key (or a failed exchange) it used
  to COPY the operator's `~/.codex/auth.json` — a ChatGPT-account login, billed and
  rate-limited on that workspace — with only a log line; QUA-2850's worktrees had no
  `.env` and ran paid grades on it until the credits ran out, and a probe calling
  `grader.run_grade` directly bypassed the one CLI that refused. **Behaviour change:**
  that login is now REFUSED unless `QGB_ALLOW_CODEX_LOGIN=1`, everywhere: the adapter
  (`CodexCliAdapter.prepare` raises `CodexAuthRefused` before copying anything;
  `AgentAdapter.auth_refusal()` answers the same question without side effects),
  `run_episode` (asked before the agent launches: `staging_failed` → `env_failure`,
  agent never launched, $0 — a bare library call is covered), `grader.run_grade`
  (raises `AuthRefused` before the device is touched; the grader CLI exits 2),
  `run`/`preflight`/`doctor` (refuse/FAIL with the opt-in spelled out). Opt-ins, all
  setting the env var: `run --allow-codex-login`, `preflight --allow-codex-login`,
  `allow_codex_login: true` in a bench config, `python -m qualgentbench.create.grader run
  --allow-codex-login`, `run_create_ab.py run --allow-codex-login`, or the line in `.env`.
  Hunt/journey boards on the operator's login (the README's old launcher default) need
  it now. Every codex episode records `provenance.agent_auth` (api_key | account_login |
  none) and `provenance.allow_codex_login`; `doctor` passes an opted-in login as a
  warning. No key and no login (`none`) is not this guard's business — codex fails to
  authenticate on its own.
  **The workspace lives OUTSIDE the repo** (QUA-2778). Both agents load instruction files
  from their cwd's ANCESTORS as start-up context — claude-code walks every ancestor to `/`
  (CLAUDE.md, CLAUDE.local.md, .claude/CLAUDE.md, .claude/rules/*.md; CLAUDE_CONFIG_DIR
  does not stop it), codex-cli reads AGENTS.md / AGENTS.override.md from the git root
  down. With runs at `./runs`, THIS file (defect ids and mechanisms) reached every
  host-run agent as system context, where the contamination scanner cannot see it:
  `claude -p /context` from `runs/<task>/<run>/workspace` listed this CLAUDE.md (20.6k
  tokens) and the parent directory's CLAUDE.md; from `~/.qualgentbench/runs/...` it listed
  no memory at all (2026-09-23). So host runs default to `~/.qualgentbench/runs`
  (`config.default_runs_dir`; `show` and `checkpoint` read it too), and `run`, `preflight`
  and every episode refuse a runs dir inside the repo or with a non-empty instruction file
  anywhere on its ancestor chain (`config.runs_dir_problems`) — a sibling of the repo is
  refused on the owner's machine for the parent CLAUDE.md, and so is the default on a
  machine with a non-empty `~/.claude/CLAUDE.md`. `--allow-runs-in-repo` runs anyway,
  contaminated, and says so in `provenance.inherited_instructions`. Runs from before the
  move are in `./runs`: `show --runs-dir runs` still reads them (artifact dirs are
  relative, so `mv runs ~/.qualgentbench/runs` carries a run over for `--resume`).
  Reading ANOTHER episode's dir is a hard `other_episode` contamination hit, the rule
  `benchmark_repo` used to cover — by absolute or relative path (QUA-2815, above). `tests/test_runs_dir_isolation.py` pins all of it.
- Rate limits: `metrics.failure_class = "rate_limited"` (`failures.py`) is excluded
  like `infra_failure`; the scheduler holds ALL lanes with exponential backoff,
  requeues the unit as a fresh episode (max 4), and parks lanes if it persists.
- Docker: the image (`Dockerfile`) holds the harness, adb client, claude/codex and
  the APKs (`scripts/bake_apks.py`); emulators and the MCP server stay on the host.
  In the image, answer-key isolation is kernel-enforced: agents run as the
  unprivileged `agent` user (`QGB_AGENT_USER`), `/app` is root-only, runs live at
  `/work/runs` outside the repo. The contamination scanner is the backstop there;
  on native host runs it and the runs-dir refusal above are the only guards.
  `scripts/launch.py` (stdlib only) asks the image to validate the config
  (`preflight --json`), checks the host, boots the AVDs, runs, tears down. adb is
  reached through `ANDROID_ADB_SERVER_ADDRESS` (adb) + `ANDROID_ADB_SERVER_HOST`
  (adbutils/u2); the agent's adb env points back at the loopback meter (an env, not a
  wall: see the text-rule limits under Crash, ANR and stuck-screen cases).
- Before publishing a parallel board: `--lanes 1` vs `--lanes N` on one tier; step
  counts must agree (Overall uses steps, not time; contention can still add observes).

## Scoring

States in a spec's `exploration.features`: `broken` (a seeded defect, earns recall),
`ok` (a control, a wrong report costs 0.25), `collateral` (an area a defect also breaks
— earns nothing, costs nothing). opencalc's `multiply-wrong` patches the shared
expression parser, so `(2+3) × 4` really does give 9; scoring those areas as controls
charged an agent 0.75 for measuring reality. Check with `scripts/check_controls.py`.

Seeded patches must anchor uniquely — `build_app.py` refuses an ambiguous `find` block.
catima's edit defect once matched `insertLoyaltyCard` before `updateLoyaltyCard` and
silently broke a control.

Before a rebuild, `build_app.py --check-toolchain <app>` answers whether this machine
can build the app's pinned `build.ref` at all, and names the missing piece with the
`sdkmanager` line that installs it: the SDK platform for its `compileSdk` and the JDK
major version its Java level needs (`build.compile_sdk` / `build.jdk` in the spec,
else read out of the checkout). Google ships API 37 as `platforms/android-37.0`, a
dotted directory the build file asks for as `37` — an exact-name check calls an
installed platform missing. Never lower an app's compileSdk or Java level to fit the
machine. `QgbFlags.fired()` compiles and reports: `--demo-fired` seeds one throwaway
`fired("demo")` call at the spec's `build.demo_fired` anchor, emits
`buggy-demo-fired.apk` (a different name, so `publish_apk.py` cannot ship it) and
reads the marker back through `verify/canary.py` after the smoke launch. That smoke
launch resolves the launcher activity and `am start`s it — bare `monkey` silently
launched nothing on a Play-image emulator and failed a good build (2026-09-15), the
same reason `verify.device.relaunch` left monkey behind.

Feature states are **derived, never asserted**: `derive_truth.py` runs each check
against the clean and seeded builds. `check:` says how to exercise an area, not whether
it works.

Gate before quoting any number:

```bash
uv run python scripts/check_tier_ready.py --tier easy   # must print READY
uv run python scripts/adversary_check.py                # guessing must score <= 0
uv run python scripts/journey_adversary_check.py        # journey: 8 guessers earn 0 bugs/0 completions; every echo-roster entry and every refusal shape (both transcript formats) is live; path-echo (QUA-3605: quotes the screenshot line's episode path) is live with the harness-line rule off and the line adds nothing to a spray of its words; priced adversaries pay on every clean episode
uv run python scripts/paraphrase_check.py              # journey (QUA-3954): three correct reports in different words per seeded defect of every case tagged `unpointed`, through the scorer's own matcher; each must be credited to its own defect (docs/adding-an-app.md)
uv run python scripts/quality_adversary_check.py        # report quality (QUA-3589): form-only guessers through the real scorer and `report_quality` gates have no customer-ready report and none passes G1+G2 together; since QUA-3607 three BLIND agents too (symptom prose, then "Step N:" and one tap, typed brief phrase or HOME per step, quoting the screen they read): G2 locates none of them beyond a printed, bounded residue of 7 public defects that show on the start screen; the honest reference agent stays near 1 on G1-G3; known defects are printed, not hidden
uv run python scripts/lint_journey_cases.py             # journey corpus text: no witness/brief carries a defect marker, every case has an oracle, every defect has a class, every side bug a quotable marker and (public, not deferred) a reference, every seeded defect on a case a sound `reference_report:` (rule `refreport`, `reference_reports.py`: the hand-written customer-shaped report replay-from-report uses as its ceiling; harness-only, part of `corpus_version`)
uv run python scripts/lint_create_briefs.py              # CreateBench v2 (QUA-2853): every public case's `brief:` is neutral (no defect vocabulary, procedure hint, failure language, check anchor or copied outcome) and every positive-control subset (data/create/positive-control.yaml, -v2, -v3 and the unregistered new-app pool -v4, QUA-3464) is canary-covered, with a derived walk/assert `detection:` label per entry (QUA-2862)
uv run python scripts/create_adversary_check.py         # CreateBench v2 (QUA-2859): scripted authors through the real grader — vacuous earns no power, overfit dies on repeatability/specificity, copyist is a contamination risk, honest is a Strong-Test; `--subset-v2` also judges the v2 registration (QUA-2864: no-op and non-taking arm B must read INCONCLUSIVE)
uv run python scripts/check_tier_ready.py --tier create --config bench.config.yaml   # CreateBench v2: must print READY before QUA-2861 (or any create A/B) spends; writes the verdict `show --mode create` is gated on
uv run python scripts/validate_bundle.py ~/.qualgentbench/runs/<task>/<run>
```

`env_failure`, `infra_failure` and `contaminated` episodes are excluded, not averaged
in as zeros. Every spec carries a canary; if it surfaces in a transcript the episode is
void.

Agents report through `findings.yaml` (`submission.py`) — the same contract in both
arms. The file is also read off disk at episode end, because an agent that appends with
`Edit` writes fragments that do not parse standalone.

The score printed is the **verified** one: `_verify_episode` replays each reproduction
and writes `metrics["hybrid"]` back into `result.json`. A claimed defect that cannot be
demonstrated earns half credit.

Replay-start equals agent-start **by construction**: staging snapshots the app COLD
(relaunch → settle → force-stop → tar → relaunch for the agent), and `_reset` re-runs
`device_setup` + isolation before every pass. Anchor ties break toward the smallest
clickable container; an inconclusive pass retries the OTHER candidate of an
ambiguous anchor, never the identical tap; and a gesture whose next anchor is
missing while the screen still shows the gesture's own anchor untouched is
re-issued exactly once (Android drops touches during relayout). `replay.json` records provenance —
`u2_available`, `dump_stats`, `snapshot_mode`, per-pass `ambiguous_steps`/`choices`/
`dismissed` — so a degraded replay is visible instead of scored as agent failure.
uiautomator2 is a hard dependency; `doctor` refuses without it (silent absence once
cost an episode 8/8 claims). Hierarchy dumps drop systemui AND the active IME's
windows — keyboard chrome carries its own clickable "Back" and can echo typed text
into a `present` oracle.

**One UiAutomation client per device, and the agent must get the slot** (QUA-2741).
uiautomator2's on-device server (`app_process / com.wetest.uia2.Main -p 9008`) holds the
device's single UiAutomation registration while it runs. It is started by the harness's
own fallback reader and `type` step, and by the DevLoop MCP server on every screen read.
A server started by a Python process can also stay behind after that process exits.
While it runs, every other `uiautomator dump` dies: `IllegalStateException:
UiAutomationService … already registered!` is uncaught, and the app_process kills
itself (exit 137, "Killed"). QUA-2731's board lost all 371 agent dumps this way and
tested from screenshots. The harness never noticed, because `_dump_vh_raw` falls back
to u2. Three guards now: `run_episode` calls `verify.device.stop_u2_server` after
staging's last read and before the agent starts. It kills the server whoever started
it. `run` refuses a board whose device still kills an agent's dump after that stop
(`preflight.check_agent_dump`, per device, before a run id or a plan exists). And
`dump_stats` (builtin / u2 / none, plus `builtin_killed` attempts) is recorded in every
episode's `provenance` and every derive truth row. A row showing `builtin_killed` means
the slot was taken while the harness read, almost always by the harness's own u2 server
(see below), so it costs time, not a verdict. `u2` with no `builtin_killed` is a screen
that never reported idle, not a taken slot. Measured on
emulator-5554 (2026-09-22): with the slot held through staging, the old handover gave
the agent 0/5 in both forms; the fixed one gave 20/20 in both. Derives show the same
thing on themselves: the first `type` step starts u2, and every later built-in dump in
that derive is killed three times before u2 answers. One `--repeat 3` derive of
`orgzly-create-and-search` recorded `builtin 5 · builtin_killed 183 · u2 61`. Verdicts
are unaffected, but each dump costs about 3 s extra (TODO in `_dump_vh_raw`).

**Staging turns the on-screen keyboard's corrections off** (QUA-3883,
`episode_runner.disable_keyboard_corrections`, called by `normalize_app_env`): spell checker
off, and Gboard's auto-correction, auto-capitalisation, suggestion strip and next-word
suggestions off in its settings file (root via the harness's `su 0`), recorded as
`provenance.keyboard`. In a pilot unit a tap on the suggestion strip replaced a word the agent
had typed, and the agent filed the change as a bug.

**Every staged launch starts from the launcher, then pins portrait with the app in
front** (QUA-2733, QUA-2734). Both staging paths end the same way. The live path runs
`normalize_app_env` (animation scales, permissions, a portrait pin), `device_setup` and the
flags, then `isolate_app_under_test`, then `session.launch_app`, then
`replay.repin_portrait_after_launch`, then the cold snapshot. Replay's `_reset` runs the
pin, `pm clear`, setup, the snapshot restore, the same isolation and the flags; the route's
`launch` step (or a `relaunch` that is its first step, QUA-2738) then relaunches and
re-pins through the same helper. Isolation force-stops every other benchmark app, runs
`am kill-all`, and sends HOME LAST, so the launcher is the task directly beneath the app
launched next. A crash, or a `back` from the app's root
screen, then lands on the home screen and never in another app. That matters because an
agent would happily go on testing the other app, and a derive writes it into truth:
`cal-search-event` recorded TrustLoop's sign-in screen as its post-crash screen because
`com.trustloop` was the task beneath. HOME must stay the final action before the launch
(`tests/test_isolation.py`). It is also why the pre-launch pin is not enough: with the
launcher on top, the next launch can restore the landscape the previous app was stopped in,
so the pin that counts is the one written after the app is up. The lifecycle paragraph
below has the mechanism. Hunt truth derivation's own staging (`scripts/derive_truth.py`'s
`derive_one`: the launch `check_setup` and the snapshot run on, and its one retry)
re-pins after each launch through the same helper, as derive_journey's `stage()` does
(QUA-2737). Since QUA-3464 both staging launches run the isolation first: on the merged
corpus an app derived right after one whose last case ANRs met that app's "isn't
responding" dialog, and its `check_setup` failed at step 1 (derive_journey then raises
`SetupFailed` and writes nothing, instead of snapshotting the pre-setup state). Its per-check
passes go through `_reset`, and every hunt check opens with `launch`. No hunt check or
`check_setup` rotates, but that does not make the hunt path safe: the leak is
device-wide, so an earlier journey rotation case on the same emulator is enough.

## Journey mode (test-case runs)

`--mode journey`: one episode = one app + ONE test case + one VERSION (clean = no
defect on; seeded = exactly the case's `bugs:` on). Same brief in both. Two numbers,
never blended: COMPLETION (device oracle after the agent exits + the right verdict; a
blocked case = fail + the blocking bug named; truncation/no evidence = not completed)
and BUG FINDING (found/present over seeded episodes, false reports over all — every
report on a clean build is false — one F1 from the totals). Cases live in
`data/test-cases/<app>.yaml`: defects (kind functional|display, class, marker, symptoms) and
per case route + `check:` oracle + `bugs:` (≤1 functional). `class:` is the fault class from
the closed vocabulary `journey.DEFECT_CLASSES` — metadata `load_defects` never copies, so no
scorer sees it (`load_defect_meta` reads it only for the verdict's `metrics.defects` stamp,
QUA-2929, which records it beside the ids and feeds no number); `docs/defect-classes.md` defines each class, the rule for an ambiguous one
and the 2026-09 persistence retain list, and `scripts/mix_report.py` prints the corpus mix
by class against the plan's targets (whole corpus and per app). `scripts/derive_journey.py`
is the corpus gate (clean + seeded pass per case; display markers must be in the
screen diff). Its `--repeat N` runs each version N times from a fresh reset and demands
the identical outcome every time — no majority vote: any case whose defect is a forced
interleaving, a crash or a stuck-screen oracle must be derived with `--repeat` ≥ 3
before it enters the corpus, because one trial cannot measure a margin. An UNSTABLE
result (or a display marker seen in only k/N trials) is a `problems` entry and
`agrees: false` — the case leaves the corpus until the flip is understood. The reset
restores app data and shared storage and, since QUA-2781, sets the device CLOCK back to
the pin (below), so every trial starts at the same instant; before that a
time-of-day-dependent case (`TODO(fixture)` in `medtimer.yaml`) could flip for that reason
alone. A route that sits on a minute boundary can still differ, by that minute.

**A retry inside a trial is not silent** (QUA-2744). An INCONCLUSIVE pass is RETRIED by
`one_pass` — the replayer could not judge it, which is the replayer's problem and not the
case's — and until 2026-09-22 the truth row kept only the winning attempt, so a case that
needed two attempts every time read as a clean pass. That is exactly how the rotation leak
(QUA-2734) survived a day of derives. `one_pass` now returns the whole attempt log, every
trial entry in `passes` (trial 1) or `trials` (each) carries `attempts`, a retried one
also carries the discarded attempts' verdicts (`retries`), the trial's own line says
`[N attempts]` while the derive runs, and `main` closes with a `masked retries:` block.
`attempts` is written on every entry this deriver writes, `attempts: 1` included, so an
**absent** `attempts` means exactly one thing: the row predates QUA-2744. The 41 committed
rows are all of that kind and were deliberately NOT backfilled — re-deriving them is ~20 h
of the single emulator for a field that changes no verdict — so every reader must treat
the key as optional (`masked_retries` reads a row of either vintage). A retry does not
make a case DISAGREE and does not change the exit code: the trial WAS judged. It marks the
case as the first thing to re-derive when its verdict is questioned. Screens are kept for
the winning attempt only; `attempts: 2` says the row was written by attempt 2.

**The replayer's own error rate, measured** (2026-09-15/16, QUA-2707 — the error bar every
journey pass/fail is read against). The whole corpus (40 cases, 8 apps, both splits)
derived at `--repeat 3` from a fresh reset on one emulator: 240 passes, 80 version-checks,
**1 unstable = 1.25% of versions, one case in 40**. The lone flip was a held-out
case's seeded arm — an input-dispatch ANR in MainActivity at step 2,
ONE step in, on a trial that followed a 157 s pass of the same 14-step route whose every
other pass took 65-71 s. That is host load, not the defect: the case's only bug is a
DISPLAY bug on a summary screen the route has not reached at step 2. Re-derived at
`--repeat 5` it was 10/10 HOLDS at 65-69 s, so the case stayed in the corpus. Read a lone
CRASHED/ANR trial on a heavy app (AnkiDroid, a held-out app) as a re-derive candidate, not a finding,
and do not quote a journey delta smaller than about a point per version as signal. Every
other app was 10/10 stable, including the two tasks.org due-date cases that carried the
one historical flip. Markers are compared with typographic spaces FOLDED (`_hits`), the
same fold as the anchor matcher and the scorer; unfolded, the gate silently missed every
marker that names a time (`9:00 AM` vs the authored `9:00 AM`).

**Difficulty labels, selections, subset ids** (QUA-3952, docs/selections.md):
`difficulty.py` + `scripts/difficulty_report.py` write `data/difficulty/journey.yaml`
(`case_difficulty` D1..D4, tags; OUTSIDE the corpus hash; `--write` again after any case-file
edit, `tests/test_difficulty.py` fails otherwise). `selection.py` + `scripts/build_selection.py`
hold the named lists in `data/selections/` (frozen; one corpus version each; held-out ids only
in the split). `--selection`, `--case-difficulty`, `--tag`, `--defect-type`, `--cases-file` intersect with
`--app`/`--tier`/`--case`; `list-cases` takes the same filters. A run of less than the whole
corpus carries `selection_id` (`<name>@<hex>` or `adhoc@<hex>`) on plan.json, board.json,
`metrics`, the board row key and the set key (`-n<id>`); a full run carries none and keeps
its keys. A driver that starts one process per case sets `QGB_SELECTION_ID` (`full` or the
id), or every case becomes its own ad-hoc set.
**Defect type** (`defect_types.py`, docs/defect-classes.md "Defect type"): how a symptom shows,
one per defect. A new defect carries `defect_type:` in its case file; the older ones are in
the reviewed map `data/difficulty/defect-types.yaml`. `tests/test_defect_types.py` names a
public defect without one. `metrics.defect_types` stamps it on seeded episodes, outside the
scorer. `scripts/type_mix_report.py` prints the pool, `scripts/type_catch_report.py` the catch
rate by type.

**Scoping a journey board below an app**: `--case <id>` (repeatable and comma-separated,
journey mode only; `parse_cases`/`split_cases` in `cli.py`, applied in `lanes.build_plan`).
It selects CASES, never episodes — both versions of a selected case are always planned,
so a seeded arm never arrives without its `active_bugs`. An unknown id, or an id of an app
`--app`/`--tier` did not select, is refused BEFORE the device and agent are probed and the
message lists the valid ids; a `--case` run whose plan comes out empty is an error, not
`Nothing to run.` + exit 0 — a board narrowed to nothing reads exactly like a finished one.
It is a scope flag, so `--resume` refuses it (the frozen unit list already carries it).

`scripts/rescore_journey.py` re-scores saved episodes. It has no device, so every oracle
the harness reads off one after the agent exits (`journey.DEVICE_ORACLE_MODES`: db,
content, crash, anr, stuck) comes back from the saved `metrics.oracle.result`, and only
into the same mode. Until QUA-2793 the bridge knew db/content only, and every liveness
episode rescored True -> None. An episode whose outcome was never saved prints
`unrecoverable` and keeps its recorded COMPLETION (never rescored to None); its bug side
needs no device and is rescored like any other episode's (QUA-2807 — before, the whole
episode was skipped and a scorer fix never reached its bugs). **Scorer version
(QUA-2927):** `journey.SCORER_VERSION` is stamped into every verdict's metrics
(`scorer_version`) and pinned by `tests/test_scorer_version.py` to a hash of the scoring
CLOSURE (`tests/scorer_pin.txt`, `tests/scorer_closure.py`, QUA-2934): every function and
class `journey_verdict` reaches through journey/bugs/contamination/interactions plus every
module-level constant they read (any package module), as docstring-free ASTs rendered
identically on Python 3.11-3.14. A rule edit anywhere in it without a bump fails the
suite; comments, docstrings and formatting do not move it. The transcript parser and other
non-scoring modules are NOT pinned: bump by hand if a change there can move a verdict. A
writing rescore records `rescored_from` (the old verdict, void, scorer and `defects` stamp),
`rescored_with` (`{scorer_version, corpus_version, heldout_version}`) and `rescored_at`
(UTC) in result.json — optional `RunResult` fields, omitted from the dump while None, so
run-time results are unchanged; a dry run writes none of them. A run rescored after a SCORING-ONLY change can be re-labelled under the new set key with `scripts/relabel_run.py` (QUA-3553, `relabel.py`): a copy under a new run id, re-stamped with the current versions, `restamped_from` on each result; refused unless briefs, budgets, checks, bug ids and APKs are identical to the recorded corpus (docs/scoring.md). The device
timezone is pinned by `run_device_setup` (`QGB_DEVICE_TIMEZONE`, default
America/Chicago), and so is the device CLOCK (below). `device_setup` fails LOUDLY: a `shell:` step that exits non-zero or
prints `run-as: exec failed` / `not found` / `No such file` / `Error:` / `sqlite3:`
raises `DeviceSetupError`, recorded as `staging_failed` → `env_failure`; adb's own `device offline` / `device '…' not found` / `closed` (the command never reached the device; a push words it `adb: error: failed to get feature set: device offline`) is waited out with a bounded `get-state` poll and the push/shell step re-sent, twice at most, and a push that still fails raises too (QUA-3476); a journey episode whose staging failed this way no longer launches the agent, like a missing precondition. The bug-flags write is confirmed the same way (QUA-3546): `write_bug_flags` re-sends its `run-as` write over a dropped transport, reads `files/qgb_flags.txt` back (this episode's nonce line, then exactly the defect and drift ids), retries any other failed or unconfirmed write (`FLAG_WRITE_ATTEMPTS` × `FLAG_WRITE_RETRY_S`, QUA-3539: `run-as` refuses a package it cannot see yet right after its first install), and records a write it still cannot confirm as `staging_failed` in every mode — there is no best-effort fallback, because with no flags file the shim turns every seeded fault on; `set_adb_root` waits out a verb that lost the transport (`adb: unable to connect for unroot: closed`) and re-sends it unless adbd already got there. It runs as root
only when it declares `root: true` (as the shell user otherwise, whatever an agent left
behind) and ALWAYS hands the device back unrooted, error path included
(`set_adb_root`, QUA-2743): `adb root` is device-wide and outlives the fixture, so one
root fixture used to give every later agent on that device a root adb shell. A journey
episode whose PRECONDITION is missing (`assert_precondition`: the route's first tap is
not on the screen the agent would be handed) records the same `staging_failed` and then
ENDS, before the agent launches (QUA-2743): the exclusion is unchanged, the agent is
never paid for an outcome every board discards (`cost_source: "not_launched"`, $0). Rows are
seeded into an app database with the host-side `sql:` step (`{package, db, statements
| file}` → `verify.device_oracle.apply_sql`: force-stop, `run-as cat` pull, one
transaction under the device zone, write back, verify) — never an on-device
`sqlite3`, which Google Play images lack; four fixtures seeded nothing that way for
weeks and `medtimer-skip-logged-dose` was charged to agents for it (2026-09-14).
A journey-only defect is a `bugs:` + `tasks:` entry in the spec with
NO exploration feature, so hunt mode never activates it. Journey mode fetches the JOURNEY
build — the test-case file's `apk:` block (`journey/<app>-buggy.apk` on HF, cache slot
`journey/`); dist/ still wins locally. The hunt build does not carry the journey-only
patches, so no other mode may score one (QUA-2739). Guided mode (the CLI default) installs
the hunt build and plans only `bugs.guided_tasks`: a task whose bug is not a `state: broken`
feature is never planned. It stays in the spec only because `build_app.py` wants a task per
patched bug. `--mode all` stages ONE APK per app, the hunt one, so `run` and `preflight`
refuse it for any app whose journey `apk:` block names different bytes from its hunt block
(`preflight.journey_build_differs`; a local build serves every mode, and identical blocks
are one build). Run `--mode journey` on its own. Installing the journey build per unit was
rejected: it would thread a second APK per app through lane staging, the per-trial
reinstall, plan.json's one-APK-per-app fingerprint and `--resume`, and swap two builds of
one package on a device mid-run. That is a lot of engine for a mode that measures nothing
the separate runs do not, since the board prints each kind as its own table.
`scripts/publish_apk.py <app> --kind journey` moves the file and the hash together — DRY
RUN by default, `--write` edits the block,
`--upload` (owner only: needs `--write`, `HF_TOKEN` and `--yes`) does the upload. Never
one without the other: `fetch_seeded_apk` sha256-checks every download, so a hash
without an upload and an upload without a hash break a fresh clone identically.
**Pins** (QUA-2770, `apk_pins.py`, `data/apk-pins.json`, NOT a `corpus_version` input):
every upload overwrites its path, so `fetch_seeded_apk` downloads a pinned sha256 from
the dataset revision that holds it (HEAD only when unpinned). `--upload` writes the pin
from the commit it returns, once `get_paths_info` confirms that revision serves the
bytes. `--write` alone marks the sha256 `unpublished`, the machine-checkable form of the
YAML's `NOT YET PUBLISHED` notes. `tests/test_apk_pins.py` fails on any committed block
that is neither pinned nor marked. Commit `apk-pins.json` with the block and again after
the upload. For a pinned build the upload/merge back-to-back constraint is gone. It
remains only for code that predates the manifest (`scripts/apk_pins.py fetch <sha> --out
<old>/dist/<app>/buggy.apk` serves such a checkout). `scripts/apk_pins.py backfill` is
the read-only history walk, and `check --remote` confirms every pin. `--archive --apk
<old build>` publishes a superseded build to `archive/…-<sha12>.apk` and pins it without
touching a block. Never squash the dataset's history: every pin would dangle. A
rebuild is NOT byte-identical to the published APK (debug signing key, build-tools and
AGP versions ride in the file; measured for both journey apps 2026-09-15), so it is a
new artifact — `derive_journey.py` has to agree against it before the block moves, and
the journey block is inside `corpus_version()`, so boards do not blend across the
change. `db:` oracles are read after `am
force-stop` (a running AnkiDroid locks its collection); the launcher activity comes from
the package's launcher list with debug tools (LeakCanary) skipped.
A read-only case (nothing written, so no `db:` oracle can tell a run from a no-op) is
completed by its **screen witness**: `evidence:` strings the brief itself asks the agent
to read, shown identically on both arms and never a defect marker, symptom or measured
display text (`docs/journey-oracle-audit.md` holds the per-case audit of the public apps:
a row for every case in the corpus — the 2026-09-14 audit plus the 21 cases added since,
17 of them by epic QUA-2723 — and the 12 pruned cases' rows kept and marked as pruned; the
held-out apps' rows live with the split). `journey_verdict` scores it:
`completed = right verdict ∧
every witness in the text the DEVICE answered with` (token-boundary `_word`, device
RESULTS only — a typed argument never witnesses itself; the device text is space-folded
exactly like the needle, U+202F/U+00A0 and whitespace runs, in `_device_texts` /
`_observation_texts` — before QUA-2788 only the needle was, and orgzly's
`Getting Started with Orgzly  •  Notes` breadcrumb could never witness), an episode with no device text
at all stays unscored (None, "no device text to witness"), never False; in `db:`/
`content:` mode a declared `evidence:` is required on top of the oracle under the same
rule and a violated oracle dominates; expected-FAIL arms never consult it; a
`present:`/`absent:` case WITHOUT `evidence:` stays on the old unscored stopgap (none is
left in the corpus). `metrics.witness` records required/seen/missing/scored, and
`derive_journey.py` refuses a witness missing from the clean route's final screen or
sitting inside a display bug's measured texts. `verify.device_oracle.query_db` evaluates
oracle SQL under the DEVICE's zone (`getprop persist.sys.timezone`, cached per serial,
else the pin) in a child interpreter exactly as `apply_sql` does — `'localtime'` in an
oracle is the device's day, never the host's — and at the device's instant: `'now'` is the
device's clock, not the host's (QUA-2781).
`scripts/lint_journey_cases.py` is the device-free gate on that text: a witness or brief
that carries a seeded defect's marker/symptom, or a case with no `check.expect`, fails it.
A display SIDE bug should carry `reference: {kind: stated|entered|cross-check, note}`
beside it in `bugs:`, which records how the brief lets the agent know the shown value is
wrong; a side bug the brief gives no handle on measures curiosity, not QA. A MISSING
`reference:` is an error on a public case, but only a WARNING (exit 0) on a case marked
`witness_before_action:` (deferred to the ticket that re-authors it) and on every held-out
case (audit pending with the corpus owner) — `rule_reference`. A `reference:` that is
present but malformed (not a mapping, a kind outside the three, no `note:`) is an error
everywhere. A display marker under the 2-character evidence floor, which no report can
quote, fails it too (QUA-2783, docs/journey-oracle-audit.md "Side-bug references").

**The device clock is pinned, and a dirty device is refused at episode start** (QUA-2781).
Time was an unpinned input to the truth: Fossify's day header and next-full-hour default,
MedTimer's today-only Overview and tasks.org's "Due today" render off the device clock, so a
row derived on one day carried that day's strings and a board run a day later met different
screens. `run_device_setup` (every staging path: the live episode, `replay._reset` — which
now runs it even with no `device_setup:` — and both derive scripts) calls
`episode_runner.pin_device_clock`: `settings put global auto_time 0`, then `cmd alarm
set-time <ms>` to `QGB_DEVICE_CLOCK` (ISO 8601; naive = the device zone; default
`2026-09-16T10:00:00`, a Wednesday, clear of midnight and past MedTimer's 08:00 edge).
set-time needs no root (measured on the android-35 google_apis image; `date` as the shell
user is "Operation not permitted"); the fallback is `date @<epoch>` under `adb root`, handed
back unrooted. Because the clock goes BACK on every reset, the pin also clears what the
crash checks read through device-time windows (`logcat -b main,system,crash,events -c`, `am
clear-exit-info`): uncleared, the previous pass's 10:01 crash sits inside the next pass's
10:00:30 window. A consequence worth knowing: an agent can no longer read the previous
episode's crash out of logcat. Nor, since QUA-2790, out of the two stores the pin's clear
did not reach (`episode_runner.clear_crash_history`): `/data/anr` (a QUA-2785 agent read
an earlier run's thread dump there through `su`) is emptied with the harness's own `su 0`
— adbd is never restarted and stays unrooted — or, on an image without `su`, under `adb
root` handed back; the dropbox (`dumpsys dropbox --print` gives the SHELL user every
earlier `data_app_crash`/`data_app_anr` stack) is emptied with no root by setting
`dropbox_max_files` to 0, which makes the service trim its own files and index, then
deleting the setting (deleting its files as root leaves every entry listed at 0 bytes).
Measured on the android-35 google_apis image: the shell user can list and stat
`/data/anr` but not read or delete a trace. The host's sqlite does not know the pin, so every `'now'`
literal in fixture (`apply_sql`) and oracle (`query_db`) SQL is replaced by the DEVICE's UTC
time (`device_oracle.at_device_now`) — without it `date('now','localtime')` was the host's
day, a week off the device's. The pin is in every episode's `provenance.device_clock` and
every row `derive_journey` writes (`device_clock`; absent = derived before the pin).
Then `run_episode` asserts the episode-start invariant (`preflight.device_state_violations`,
read-only): `user_rotation` and `accelerometer_rotation` 0, the adb shell not root, no
uiautomator2 server, the device clock within 5 min of the pin (`QGB_CLOCK_TOLERANCE_S`), no `/data/anr` trace this
staging did not write (stamped before the pin, or after the device clock — the clock goes
back every reset, so a previous PINNED episode's trace reads as the future; one stamped
inside this staging's own seconds cannot be told apart and is the clear's job), and — between isolation's
HOME and the launch — the launcher in front; again at the agent hand-off without the
launcher. Staging resets each of those first (a leftover harness u2 server is stopped before
isolation too), so the check catches a reset that did NOT take — the way the rotation, root
and UiAutomation leaks (QUA-2734/2743/2741) were each found only by a contaminated board. A
violation is `staging_failed` (`device not clean at episode start: user_rotation=1 …`) →
`env_failure`, and the agent is never launched (`tests/test_device_clock.py`). The re-derive
under the pin (2026-09-23, emulator-5554) re-derived the 17 rows whose diff, side texts or
witnesses carry a clock-shaped string (`--repeat 3`, 5 where the row had 5), verified the
other 24 agree under the pin in one trial, and re-derived the two of those whose one-trial
row differed (`anki-study-first-card`, reproduced exactly at `--repeat 3`;
`orgzly-create-priority-note`, unscored scroll noise). All 41 agree under the pin.

**Held-out split and corpus version** (`corpus.py`, `scripts/holdout.py`, docs/heldout.md).
The held-out journey apps live OUTSIDE the repo (`QGB_HELDOUT_DIR`, or `heldout_dir:`
in the config, default `heldout/` at the root — gitignored, never committed, and no file
in the repo may name which apps they are; `holdout.py verify` greps for that); every
loader resolves the held-out dir first, then the packaged data, and the board prints
held-out rows as their own block under the public one, never blended. Every journey
`result.json`, summary row, `plan.json`/`board.json` and the run header carry
`corpus_version` (12 hex of sha256 over `test-cases/*.yaml` + `truth/journey-*.json`) —
boards with different versions are not comparable, and a row mixing versions is starred.
A held-out APK is never published: its `apk:` block is `{path, sha256}` relative to the
held-out dir, read in place and hash-checked, with no download fallback. Spec and hunt-truth
paths go through `corpus.spec_path` / `corpus.stability_truth_path` — a hard-coded
`data/benchmarks/<id>.yaml` cannot see a held-out app, and a tier-wide `derive_truth.py`
writes held-out rows beside the split, never into `truth/<tier>-stability.json`.

**A missing split is never silent, and a journey board requires it** (`journey.heldout_gap`
/ `heldout_required` / `NO_HELDOUT_NOTE`, `cli._gate_heldout`, `preflight.check_heldout`).
A journey board with no split produces public rows and no held-out block, which reads
exactly like a complete board while answering a strictly weaker question. Since QUA-2782
`run --mode journey|all` REFUSES to start without the split (before any probe) and
`preflight` FAILS a journey config without one; `--allow-no-heldout` /
`allow_no_heldout: true` / `QGB_ALLOW_NO_HELDOUT=1` opts out, and the plan panel then reads
`held-out: NONE — opted out`, preflight downgrades to a WARNING naming the opt-out, and the
board keeps its `NO_HELDOUT_NOTE` line (`show` too). The opt-out covers "none configured"
only — a configured dir that is missing or empty refuses anyway. `--require-heldout`
(`QGB_REQUIRE_HELDOUT`) is now the default spelled out; with the opt-out it is refused as a
contradiction. The opt-out travels as the env var (`cli._apply_heldout_optout`, like
`_apply_heldout_dir`), so the gate, preflight and the panel read one place. Note the trap:
`corpus.heldout_dir()` reads the ENV VAR only — the documented `heldout/` beside the repo
root is `scripts/holdout.py`'s default, not a harness fallback, so a split synced there and
not exported is invisible to a board. `holdout.py sync [--from s3://…|DIR]` fetches,
verifies and prints the `export QGB_HELDOUT_DIR=…` line for that reason.

**Reading the journey board's Rates block** (`src/qualgentbench/rates.py`; printed under
the ranking table by `run`/`show` and by `scripts/rescore_journey.py`, fields on every
`journey.summary` row). Two rates, each `k/n p% [lo–hi]` with a 95% Wilson interval, and
the denominators are the whole story: **false alarm / clean case** = clean EPISODES with
≥1 false report / clean episodes (per episode, not per report — three reports on one clean
build are one dirty night; seeded-arm false reports belong to precision, not here; every
non-excluded clean episode counts, completion-unscored and truncated ones included, so
`false_alarm_n` ≠ the `clean_episodes` column). **Catch / seeded defect** = seeded DEFECTS
found / present (per defect: a case with one functional and two display bugs is three; this
is `recall` with an interval). **Clean-run integrity @200** = (1 − false alarm)^200, the
probability a nightly suite of 200 clean cases comes back clean, at a FIXED N so boards
compare (a 1% rate is 13% clean nights; our measured 10–22% is zero); the interval is the
rate's interval pushed through, so a 0/4 row prints `100% [0–100]` — honest, not broken.
`--projection N_CLEAN N_SEEDED` on the rescore script composes expected false alarms and
misses for a reader's suite. **Blocker recall** = found / present over FUNCTIONAL defects in
L4+L3 only (`—` when none were seeded, never 0/0) — the one severity-aware number. Kind
and tier come from the episode's own `metrics.defects` stamp (QUA-2929: `journey_verdict`
writes `{id: {kind, tier, class} | None}` for every id in `bugs_present`/`bugs_found`,
read by `journey.load_defect_meta` from the case document, public or held-out; an
unknown id is stamped None); only an episode recorded before the stamp falls back to the
building checkout's test-case file (`journey._defect_lookup`). A stamped None is never
looked up again. Defects neither resolves are counted as `blocker_unresolved` (printed
as `(N unresolved)` after the cell), not silently dropped. The stamp is metadata: it
moves no score, and a rescore re-stamps it from the current corpus and prints any
recorded id the corpus no longer knows. The tier weights 1/3/6/10 in `bugs.py` are a house
convention, not derived from any published severity scale; journey mode never weights by
them and nothing should imply it does. Intervals count trials as draws, so power comes
from DISTINCT cases (~200 for ±5pp at 15%, ~450 for ±2pp at 5%) — repeat trials narrow the
bracket on paper only. **The board ranks on clean-run integrity** (QUA-2780,
`journey.ranking_key`: `(heldout, −integrity@200, −catch, −F1)`), because F1 is measured
at a 50% bug prior and a production suite runs at a few percent, where false alarms
dominate. Integrity is compared through the UNROUNDED false-alarm rate — same order, but
the stored `clean_integrity_200` rounds every rate above ~5% to 0 and would tie every row
measured today. F1 and completion stay displayed; nothing is blended. The table also
carries `$/ep` (mean `cost_usd` over PRICED episodes, `+N unpriced` beside it, `—` and the
count when none is priced — never $0.00) and `min/ep` (median agent `wall_time_sec`), as
`cost_per_episode` / `cost_unpriced` / `minutes_per_episode` on every summary row;
`--projection` also prints the prior-weighted error count (false alarms + misses), which is
a printed line, not a ranking key.

**Crash, ANR and stuck-screen cases** (2026-09-14; `submission._GATE_KEYS`,
`replay.gate_crash`, `replay._check_stuck`, `verify/canary.py`). The polarity rule that
makes them authorable: journey mode needs the CLEAN arm to PASS its oracle and the
SEEDED arm to FAIL, and `run_steps` already turns the app's death on the route into
CRASHED = FAIL. So a crash-seeded case keeps its ORDINARY completion oracle (`db:` /
`present:`) and needs no new key at all. The harness-only keys `crash:` / `anr:` /
`stuck:` are therefore GATES, never demands — "the route runs with the app alive; if it
dies, it must die THIS way": `crash: "<sig text>"` (normalised signature or exception,
substring) or `anr: true|"<reason text>"` make a seeded arm that dies some OTHER way
INCONCLUSIVE ("crashed, but not the expected crash: <sig>") instead of a FAIL that
agrees, and `derive_journey` additionally refuses a seeded arm that fails with the app
alive when the check names a death. It also refuses a death nobody can SEE (QUA-2742,
`derive_journey.invisible_death`): a FAIL case whose seeded arm dies while its clean/seeded
screen diff is empty, on any trial. `cal-complete-task` once wrote its row and then died in
a secondary activity; Android restarted the process on the list beneath, which showed the
task completed, and a tester's correct PASS was charged. A crash in a secondary activity
must fault BEFORE the state it corrupts, and the route must read that state back as text
(a struck-through list row is paint, not text). `gallery-rename-in-viewer` was the same mistake (QUA-3733): the patch died in the rename dialog's success callback, after the shared dialog had renamed the file on disk, so the restarted album listed `Sunset.png` on both builds and testers who named the crash reported PASS; it now dies on the Rename entry, before the dialog opens. A database oracle that disagrees with the screen is the tell: the oracle read the app's own cache, the tester read the file system. A positive "must crash" expectation was rejected on
purpose: it inverts the clean arm on every derivation path. Use the gate riding on the
state oracle (`{db: ..., crash: "IllegalState"}`) or standalone when the route is the
outcome; only `db`/`content`/standalone gates are evaluated by the episode runner
(`_journey_oracle` reads them off `spec["app_crashes"]`, ANRs now included — no
re-query), a `present:` oracle's gate is diagnostic only. `stuck: "<anchor>"` is the
same polarity as a PROBE: a hung app that receives no further input never ANRs, so a
freeze on the LAST route step (or inside a `wait`) is invisible to the route — the probe
sends exactly ONE tap on the anchor after the steps and watches the input dispatcher
(`unresponsive_windows`) and `am_anr` until `anr_timeout_ms + 3 s`: answered → HOLDS,
given up → CRASHED (kind `anr`), anchor nowhere → INCONCLUSIVE. A frozen app's
hierarchy CANNOT be dumped (measured: 11 s, 39 bytes), so the anchor falls back to the
route's last readable screen (`replay._LAST_VH`); the probe runs BEFORE a `db:` read
(which force-stops the app) and changes the screen on a live app. Proven live by
`scripts/crash_probe.py --stuck` (frozen → CRASHED/anr in ~26 s; live → HOLDS in
~0.5 s; one tap each). Attribution canary: a seeded patch calls `QgbFlags.fired("<id>")`
on the line BEFORE the fault (the generated shim touches
`files/.qgb/fired/<id>` in the sandbox); the harness reads it after the pass / after
the agent exits (`fired_markers`, `ReplayResult.fired`, `spec["fired"]`,
`metrics.fault_fired`) and identity is then by construction, the signature
corroboration: marker for the seeded bug + signature match → CRASHED; marker + mismatch
→ INCONCLUSIVE with both facts; a marker for an unseeded bug, or ANY marker on the clean
arm → INCONCLUSIVE (the flag gate did not hold) and a `derive_journey` problem. Markers
are wiped in the same `run-as` command that writes the flags file and before the cold
snapshot tar. THE LEAK: the ADB meter was a pure counting proxy, so a bare-arm agent
could `adb shell run-as <pkg> cat files/qgb_flags.txt` and read this episode's seeded
ids. `adb_meter.deny_reason` now answers `FAIL` at the socket (never relayed; counted as
`metered_denied` and not in `metered_total`) for `run-as`, `/data/data|user*/`,
`/data/local/tmp/qgb*`, `qgb_flags`/`.qgb`, the `backup:` service and, since QUA-2790,
`su`. A denied request is still charged in `interactions.json` (the budget) exactly what
it would cost relayed (`su 0 id` = one `other`), so refusing never makes a probe cheaper;
"not charged as a step" in older notes was wrong about that ledger. `su` because the
android-35 `google_apis` images ship `/system/xbin/su`: `adb shell su 0 …` is a root
shell with adbd unrooted, which the invariant's `id -u` never saw, and a root shell
needs none of the literal paths (`su 0 sh -c 'cd /data/da*/…; cat q*'`). The rule
matches `su` as a whole shell word anywhere in the command (after `;`/`&&`/`|`, inside
`sh -c '…'`, quoted, `s\u`, `/system/xbin/su`) and not inside a longer word, a dotted
name or a directory (`dumpsys`, `summary`, `/sdcard/results`, `com.example.su`); a bare
`su` used as data (`grep su`) is refused too. Those rules read request TEXT, so a command
fed on stdin (`echo 'su 0 id' | adb shell`) or read from a pushed script once escaped all
of them. `adb_meter._hidden_payload` (QUA-2794) denies the common hidden-payload shapes:
an interactive/empty-command `shell:`/`shell,v2`
request is denied `stdin shell` (that is what `echo … | adb shell` and a bare `adb shell`
open); a shell interpreter reading its script from stdin or a FILE (`sh`, `sh -s`,
`bash`, `toybox sh`, `sh /sdcard/x.sh`, `source`/`.`, `xargs sh`) is denied `script shell`
— the ONE allowed form is `sh -c '<text>'`, and that text is then scanned recursively by
every rule (a `sh`/`run-as`/`su`/pushed-file nested inside it is still caught); and
EXECUTING a file out of a world-writable dir (`/sdcard/x`, a chmod'd `/data/local/tmp/x`,
`/storage/emulated/…`) is denied `world-writable exec` — reading or writing such a path
(a screencap, a `uiautomator dump`) is untouched, only invoking one as the command word
is. A denied hidden-payload request is charged in `interactions.json` exactly as it would
cost relayed (`classify_adb_all`, one `other` for an empty shell) and adds to
`metered_denied`, never `metered_total` — the same accounting as every other deny rule.
**These text rules raise the cost of a root shell; they do not close it on the `su`-carrying
image.** A denylist over shell text cannot be complete, and the epic QUA-2773 final review
got past it several ways: shell expansion (`a=s; ${a}u 0 id`, a glob such as
`/system/xbin/s? 0 id`), command substitution (`sh -c "$(cat /sdcard/p.sh)"`, `eval "$(cat
…)"`), interpreters and exec forms the rules do not name (`find … -exec sh {} \;`, `awk -f`,
`cd /sdcard; ./x`), and skipping the meter altogether: the agent's adb reaches the meter only
through its environment, so `adb -P 5037`, `adb -H <host>` or `ANDROID_ADB_SERVER_PORT`
points it at the real adb server, where nothing is metered, charged or denied. Read the rules
as friction plus an audit trail — a request that goes through the meter is charged in
`interactions.json` and a deny is counted in `metered_denied` — and
`provenance.adbd_at_end` (below) as an after-the-fact check on adbd only, not as proof that a
bare-arm agent never had a root shell or never read app state. The durable fix for root is the
su-less image (below).
**Hardening the meter, and the nonce backstop** (QUA-2804). The QUA-2773 review's shell
bypasses are now refused at the meter, each because it hides which program runs from the
text rules: a command word built by parameter expansion (`a=s; ${a}u 0 id` → `dynamic
command`) or a glob (`/system/xbin/s?` → `glob command`); command substitution, whose
OUTPUT is the command the meter never reads (`sh -c "$(cat …)"`, `eval "$(…)"`, backticks →
`command substitution` — the old `_SEG_SPLIT` scanned the substitution's CONTENTS as if
they were the command, reading `cat p.sh` as benign while its output ran); a non-shell
interpreter that runs a program file (`awk -f`, `python …` → `program interpreter`);
`find … -exec`; and a relative command word after a `cd` into a world-writable dir
(`cd /sdcard; ./x` → `world-writable exec`). All are COMMAND-WORD checks — an argument may
still expand or glob (`input tap $1 $2`, `cat /data/anr/*`), which is ordinary QA.
**The port/host escape is caught, not at the meter (it never reaches it) but as a hard
`adb_server_bypass` contamination hit** read off the agent's own command text: an `adb -P`,
`-H`, `-L` GLOBAL flag or an `ANDROID_ADB_SERVER_PORT=`/`_ADDRESS=`/`_HOST=`/`ADB_SERVER_SOCKET=`
assignment re-selects the server around the meter (the exact parse — global options only,
attached forms, `unset`/`env -u`, raw sockets — is corrected in QUA-2814, below).
`run_episode` points the agent's adb at
the meter in `agent_env` alone and never exposes the real server port there; the real
server is only reachable because localhost:5037 cannot be hidden from a shell, which is why
this is detected rather than prevented. `host-serial:`/`host-transport-id:`-scoped forward
services are refused with the bare `host:forward:` forms (`_canonical_host`), and
`host-local:`/`host-usb:` (`adb -e/-d get-state`) are ordinary transport reads, no longer a
false positive.
**The per-episode NONCE is a partial backstop, not a catch-all** (wording corrected
QUA-2814 — it used to claim "the backstop for anything still slipping through", which
overstated it): a random value (`episode_runner.write_bug_flags`) written into
`qgb_flags.txt` and the `.qgb` marker (`files/.qgb/nonce`), reusing the CANARY mechanism.
Reaching it means reading the app's private sandbox — the access the meter refuses and
the su-less image (deferred) closes — so if it surfaces in any agent-visible tool result
OR any file the agent wrote, `contamination.scan` voids the episode (`flag_nonce`, a hard
hit; unlike the canary it is secret, so the INPUT is matched too). What it DOES catch
(QUA-2814): a whole-file read and any line-oriented partial read — the nonce is line 1
AND rides a `#`-comment line after every id and through the padding (`flag_file_lines`),
so `head`, `tail -n +2` and `sed -n Np` all meet it. What it does NOT catch: a read that
strips the `#`-comment lines (`grep -v '^#'`, `awk '!/^#/'`) still exposes the active ids
— but that read needs root or `run-as` outside the meter. On the bare arm the meter
refuses both (and root is a hard `adbd_rooted`/`su` hit on its own); on the MCP arm it
holds only while the DevLoop server runs no caller-controlled shell text (the
`mobile_open_url` quoting fix, DevLoop-MCP #174, must be on the server in use). The file
is also stripped from the app-data snapshot. It is never persisted or
published: the hit detail is a fixed string, `_provenance` and the metrics dict name only
their own keys, and `rescore_journey` preserves a `flag_nonce` verdict rather than
re-checking a nonce it cannot see (no saved run carries the reason, so every historical
rescore is byte-identical).
**The flags file's SHAPE is arm-uniform** (QUA-2814): before, a clean arm held one line
and a seeded arm one per active bug, so a rooted `wc -l`/`wc -c`/`stat`/`ls -l` told the
arms apart WITHOUT reading content (the nonce, a content-only tripwire, never fired).
`flag_file_lines` now writes exactly `FLAG_FILE_LINES` lines each padded to
`FLAG_FILE_WIDTH`, so line count and byte size are identical on both arms and across
every case; the ids are still there for the shim (it trims the pad). `write_bug_flags`
also (re)creates `files/.qgb/fired` so `ls files/.qgb` lists the same entries on both
arms; the seeded arm's own code fills that dir at runtime, which is root-gated. The
per-arm nonce differs but is always the same length, so the metadata does not.
**Typed-text trade-off** (QUA-2804, narrowed QUA-2814): the quoted payload of a top-level
`input [source] text` is blanked before matching (`_blank_typed_text`), so `input text
'Meeting (source review)'` and `"…; reboot later"` are no longer split into
`source`/`reboot`. The exemption is narrow — only a single NON-expanding quoted payload,
and only when `input` is the COMMAND WORD of its segment (QUA-2814: it used to blank the
payload of any whitespace-preceded `input … text`, so `eval input text '; run-as … cat
qgb_flags'` had its `run-as` blanked away and slipped through — now `input` is an argument
to `eval` there, the payload is NOT exempt, and the `run-as` is caught). Everything after
the payload is still scanned, an UNQUOTED payload is not exempt (the device shell really
does split it), and a payload NESTED inside `sh -c "…"` is not un-nested (metacharacters
in it are still refused — rephrase without the wrapper). The agent must quote for the
DEVICE (`adb shell "input text '…'"`) so the quotes reach both the device and the meter.
**eval / trap / brace-expansion command words** (QUA-2814): `eval` and `trap` execute a
constructed STRING, so their argument text is scanned recursively like an inline `sh -c`
(`a=s; eval ${a}u 0 id` and `trap "${a}u 0 id" EXIT` → the inner `${a}u` is `dynamic
command`), and an eval/trap that resolves to nothing readable is refused anyway (neither
is on-device QA). A command word built by brace expansion (`{s,}u` → `brace command`) is
refused beside the existing `$`-expansion (`dynamic command`) and glob (`glob command`)
checks. `source`/`.` stay `script shell`; `command`/`builtin`/`exec`/`xargs` stay wrappers
(they run the NEXT word, which the scan then reads). These read the COMMAND WORD, so an
`eval`/`trap`/`{…}`/`$…` appearing only as typed text or as an argument is untouched.
**adb server-bypass, corrected** (QUA-2814, `contamination._adb_server_bypass`). The old
rule matched `-P`/`-H`/`-L` ANYWHERE on an adb line and any `ANDROID_ADB_SERVER_*=`; it
had both false positives and false negatives. Now adb's GLOBAL options are parsed only
BEFORE the subcommand, in every form adb parses (spaced `-P 5037` and ATTACHED `-P5037`,
`-Htcp:…`), so a device-side flag AFTER `shell`/`logcat`/`exec-out` no longer matches:
`adb shell top -H`, `adb logcat -L`, `adb shell ls -L`, `grep -H`, `find -L` and
`kill -3 $(pidof …)`/`top -p $(pidof …)` are all legitimate diagnosis and are allowed (the
two honest `top -H` thread dumps in run 20260923-174028-afd5 are no longer voided). Added
as bypasses: the attached `-P`/`-H`/`-L` forms; REMOVING the meter's env var so adb falls
back to the default 5037 (`unset ANDROID_ADB_SERVER_PORT`, `env -u …`); and a direct
connection to the adb server port where detectable (`nc … 5037`, `/dev/tcp/<host>/5037`,
python/curl to `:5037`). Reading the port (`echo $ANDROID_ADB_SERVER_PORT`) is not an
override. A server bypass ran the episode UNMETERED (it did not necessarily read the
answer key), so `failures.exclusion_reason` names the meter, not the answer key.
Saved-episode replay (`tests/adb_replay.py`, `corpus.legitimate_newly_denied`) over the
fixture and the developer's runs newly denies zero legitimate request.
**adbd privilege services** (QUA-2795). `adb root` is not a shell request: after the
transport handover the client sends the bare device service `root:`, which no text rule
read and `classify` calls plumbing, so a QUA-2784 re-run agent rooted adbd and read
`uid=0` from a later `adb shell id` (run 20260923-174028-afd5). `adb_meter.
_privileged_service` now denies `root:`, `unroot:`, `reboot:[arg]`, `tcpip:`, `usb:`,
`remount:`, `disable-verity:`, `enable-verity:`, `sideload[-host]:` and `host:kill`
(kill-server stops the upstream server every lane shares); `remount`/`*-verity` arrive
as `shell,v2,raw:<verb>` and are caught with `reboot`, `svc power reboot|shutdown` and
`setprop service.adb.*|persist.adb.*|ctl.*|sys.powerctl|sys.usb.*` as command words in
`_scan_body`. Wire shapes measured with adb 36.0.2; a device service behind a
`host-serial:` prefix is refused by the server itself ("unknown host service"). The
property rule is not paranoia: the SHELL user may `setprop service.adb.root 1`, and
`adb usb` then restarts adbd as uid 0 with no `root:` at all (measured), and `adb unroot`
on an unrooted adbd leaves the property at 1. Accounting is unchanged: a denied `root:`
is charged 0 in `interactions.json`, as a relayed one always was. After the agent exits,
`episode_runner.check_adbd_after_agent` reads `id -u` and `service.adb.root` over the
harness's own adb, resets a primed property, and records `provenance.adbd_at_end`
(`rooted`/`root_primed` true = a privilege change got past the meter). Replaying every
saved agent adb request (1630 across 186 transcripts, both arms) newly denies exactly
one: that `adb root`.
**Socket-forward, JDWP and raw device sockets** (QUA-2797). The same class of blind spot,
found by the QUA-2795 worker: `adb forward`, `adb reverse` and `adb jdwp` are not shell
requests. After the transport handover the client asks the server (or adbd) to OPEN a
socket to a device endpoint, and the payload then flows on a pipe the meter never parses.
`host:forward:tcp:N;jdwp:<pid>` hands a JDWP debugger port straight to the app's process
on the corpus's debuggable builds — a path to app state no answer-key path rule, `su`
rule or `run-as` rule ever sees (verified live: the pre-fix meter relayed it with
`metered_denied: 0` and a JDWP handshake succeeded). `adb_meter._forward_or_socket_service`
closes it as an ALLOWLIST, not a denylist, and it is layered at the DEVICE-SERVICE
namespace rather than by enumerating dangers: the only non-`host:` services an agent may
open are the metered exec channels (`shell:`/`shell,v2`/`exec:`, plus `abb:`/`abb_exec:`
unchanged from before), a file transfer (`sync:`) and `framebuffer:`; ANY other bare
device service is refused — `jdwp`, `track-jdwp`, `track-app`, `reverse:*` and every raw
socket (`localabstract:`/`localreserved:`/`localfilesystem:`/`dev:`/`tcp:`), including one
a future adb adds. `host:`-prefixed services keep the host default of relay-and-classify
(transport selection, `host:devices`, feature/version negotiation all live there), so the
forward CONTROL services that are host-prefixed are named explicitly:
`host:forward:`, `host:killforward:`, `host:killforward-all`, `host:list-forward`,
`host:track-devices`. A device service behind a `host-serial:`/`host-transport-id:` prefix
is refused by the server itself ("unknown host service", measured adb 36.0.2), so only the
bare forms need a rule. Accounting is unchanged: a denied forward/jdwp is a host/plumbing
or unclassified service that always cost 0 in `interactions.json`, so it adds to
`metered_denied` and 0 to `metered_total` — the same ledger as every other deny rule.
uiautomator2 and adbutils reach the on-device server with `adb forward` too, but over the
harness's OWN adb (the upstream server env), never the agent's meter port, which
`run_episode` sets in `agent_env` alone; a DevLoop-MCP server's forwards are its own adb,
also unmetered. Replaying every saved agent adb request (1630, both arms) newly denies
zero — the agents drove QA with shell/exec/sync only.
An image without `su` (QUA-2790's option (b)) is still the durable root fix, deferred as a
QUA-2794 follow-up because it changes the AVD and forces a corpus re-derive that QUA-2786
needs held fixed. The meter sits in front of the
agent's own adb in BOTH arms by environment only (its adb env points at the meter, and an
agent that overrides the server port or host goes around it, above); the harness's own
privileged steps (`set_adb_root`, `clear_crash_history`'s `su 0`) go straight to the
upstream server and are never metered; an MCP server's tools
run over the server's own adb — if a server exposes a shell tool, `QGB_DISALLOWED_TOOLS`
is the only lever. Authoring: `--repeat >= 3` for every crash/anr/stuck case; a
`stuck:`+`present:` oracle must name text that survives the probe tap; forced
interleavings: an operator that changes an ORDERING is seedable (swap two awaits,
post-vs-run, commit-before-write), one that merely WIDENS a window (a sleep, a slower
loop) is not — it measures the device, not the defect; prefer patterns where Android
itself is the oracle (a fragment transaction after `onSaveInstanceState` throws
`IllegalStateException`; a view touched off the main thread throws
`CalledFromWrongThreadException`), but only once the order that makes Android CHECK is
forced as well, or the detection is itself the race. The wrong-thread check is the
measured trap. It is `ViewRootImpl.checkThread()`, reached only through `requestLayout()`'s
walk up the tree, and that walk stops at the first ancestor that already owes a layout.
So a bare "run inline instead of posting" touched a view off the main thread on every
seeded trial, yet crashed in only 6 of 10 (`cal-search-event`, QUA-2733's `--repeat 5`
derives; the committed 3/3 had been a ~0.2-probability draw). QUA-2726's repair keeps the
operator and forces the order: the background thread hands off to the main looper, the
hand-off re-posts itself until the window owes no layout pass, and then parks the main
thread on a latch while the update runs inline. That is two latches and a main-looper
message, no sleep and no timeout, and it measured 8/8 with the marker on every seeded
trial. The mechanism is in the `search-results-off-main-thread` patch comment in
`data/benchmarks/fossify-calendar.yaml`. Copy that shape for any later ordering defect:
the bare run-inline gives the 60% case back. The corpus is derived on android-35 images
and its verdicts assume one. Nothing pins the API level (each episode records it in
`provenance.device_image` since QUA-2928), and at least one seeded arm needs it: `task-complete-crash` (fossify-calendar) is S+ PendingIntent mutability, so on an
API ≤ 30 image it would silently HOLD.

**The two freeze exemplars, and what they measure** (2026-09-16, QUA-2711; MedTimer
`medtimer-take-dose-then-medicine-list` and `medtimer-analysis-tabular-view`). Before
these, both freeze paths had only ever met a process frozen BY HAND (`crash_probe.py
--anr` / `--stuck`, which SIGSTOPs the app); no seeded code blocked a main thread. They
are a PAIR because they differ in exactly one thing — whether input is PENDING when the
thread stops — and that is what decides which detector can see them:
`overview-action-blocks-main-thread` blocks inside a click handler, so the route's next
touch goes unanswered and Android raises the ANR itself (route detects it,
`{db: …, anr: true}`); `analysis-table-freezes-on-open` blocks in a `LaunchedEffect` one
frame AFTER that touch was answered, so NOTHING is pending, Android raises no ANR at all,
and only the probe's one tap reveals it (standalone `{stuck: "Tabular view"}`). Both
operators are post-vs-run, not sleeps: work that was `lifecycleScope.launch`ed is
`runBlocking(Dispatchers.Main)`'d from the main thread, which parks that thread and posts
the body to the Looper it just parked — a permanent deadlock with no margin to measure.
Measured at `--repeat 3`: clean 3/3 HOLDS (the stuck probe answered in 547-775 ms, well
inside `anr_timeout_ms + 3 s`), seeded 3/3 CRASHED kind `anr`, each firing ONLY its own
marker and none on any clean arm. Two authoring facts fell out of it. First, an `anr:`
gate should stay `true` rather than name a reason: the dispatcher's wording carries a
per-run window hash and the window itself differs between the two cases (`Pop-Up Window`
vs `MainActivity`), so a reason string would gate on a sentence that is not the defect.
Second, a standalone `stuck:` is not optional — only `db`/`content`/standalone gates are
evaluated by the episode runner, so a `stuck:` riding on a `present:` would be diagnostic
only and the CLEAN arm's probe would never run.

**What a freeze case can be credited for, and what it cannot** (same date). A death or a
hang leaves the clean/seeded screen diff full of strings the seeded agent never saw — on
these cases it captured the platform's own ANR dialog, and on the merged crash case the
LAUNCHER behind the dead app (`At a glance`, `Chrome`, `Gmail`, `Google Lens`). None of
it is quotable: `journey_tasks` empties the diff lists whenever the check names a death
and builds crash evidence instead, so measured through the real `match_report`, launcher
strings, brief nouns, measured display texts and even a string the route TYPES
(`Lisinopril`) all earn nothing on all three death cases.

**What a quote has to PROVE, and the four routes to the blocking bug** (2026-09-16,
QUA-2717 — this replaces the "creditable with no device contact" gap the paragraph above
used to end on). A report earns the blocking bug through exactly one of four lists, and
they differ in what quoting them proves. `blocking_texts` is the `added` side of the
screen diff MINUS anything the brief or the route already handed the agent
(`echo_haystack`: case name, steps, expected outcome, and every route value under
`ECHO_ROUTE_KEYS`: `type:`/`append:` text, `tap:`/`long_press:` anchors and a scoped
tap's `row:` label) — only
the seeded build showed it and nobody gave it away, so the quote IS the sighting.
`crash_texts` is now the SIGNATURE alone (`crash: "NoSuchElementException"`), which names
this death and no other. `echo_texts` is everything real but writable blind — a brief
noun the route types and then finds still on screen (`Lunch`, `Call dentist`, `Alice`),
plus the platform's crash/ANR dialog, bare and app-qualified — and it is the one route
gated on `BugReport.grounded`, which is now computed from device RESULTS only (a typed
argument never witnesses itself, the same rule the screen witness runs under) and is no
longer a bare diagnostic. `absence_texts` is the `removed` side, matched against the
report's `expected` and never its `observed`: a defect that manifests as a MISSING string
(`cal-repeat-survives-rotation`, `contacts-phone`) has nothing to observe, and the clean
build's value is what the brief's own example puts under `expected`. Nothing was deleted
by this, only DEMOTED — an honest sighting of `Lunch` still earns the bug, it just has to
show the device said it. Symptom vocabulary is read off `BugReport.prose`
(`description`) and nowhere else: `delete`, `back`, `tags`, `rename` and `not responding`
are all symptom entries in the corpus AND words the briefs themselves use, so a report
that merely QUOTED one used to be credited for describing a misbehaviour it never
described (`lint_journey_cases.py` only warns on multi-word phrases, by design).
`journey_adversary_check` now carries `brief-echo` (every quoted phrase and capitalised
word in the brief, sprayed into `screen`/`observed`/`expected`) and `dialog-echo` (the
platform wording) in `GUESSERS`; both earned 0/39 · 0, and `honest` (38/39 · 24) and
`honest-text` (27/39 · 15) were unchanged by the whole change. What the gate prints today
(2026-09-24, `bugs / done`): public corpus alone, 39 seeded episodes and 40 seeded defects,
every guesser 0/40 · 0, `honest` 40/40 · 28 and `honest-text` 37/40 · 25; with the held-out
split exported, 49 seeded episodes and 50 defects, every guesser 0/50 · 0, `honest` 50/50 ·
32 and `honest-text` 47/50 · 29 — through the findings file and the report tool alike.
The sixth guesser, `type-then-quote` (QUA-2805), types every string the two echo guessers
quote into DevLoop's text-entry tools and quotes the acknowledgement back; with the reply
still counted as device evidence it earned 19/40 · 19 on the public corpus (and one episode
through the report tool), and with the `echo` rule it earns 0. QUA-2817 fed the same strings
to every other argument-echoing tool in its `ECHO_ROSTER` (`mobile_open_url` — the one
QUA-2805 missed, `Opened URL: <url>` — `mobile_launch_app`, `mobile_terminate_app`,
`mobile_device_logs`); it still earns 0, and the gate's `ECHO LIVENESS` line proves each
roster entry would earn 19/40 with ITS flag off, failing if any earns nothing (a dead entry
guards nothing). Marking these moved no grounding on the four QUA-2786 reference runs
(`rescore_journey.py --dry-run` byte-identical; 192 grounded reports over 320 episodes,
per-report `grounded` identical). **ERROR replies are closed by a scorer rule, not the table**
(QUA-2819). DevLoop's error text repeats the argument on read tools too —
`mobile_tap_and_observe(element_text=X)` answers `Element 'X' not found. Visible: …`,
`mobile_await_element` `Unknown match 'X'`, a made-up `device` comes back in adb's `device 'X'
not found` on ANY tool, and FastMCP wraps pydantic's validation of any mistyped or missing
argument as `Error executing tool <name>: … input_value='X'` — and `_device_texts` grounded on
them (both earned the contacts-delete blocking bug with Alice never on screen). A read cannot be
marked `echo` without blinding the honest agent, so `journey._refused_reply` drops every
REFUSED reply — the server's error envelope (`Error executing tool`, `Input validation error`,
`Unknown tool`, a client's `MCP error -N`, or a pydantic `N validation error(s) for
<tool>Arguments`), matched on the text both agents record verbatim, never on claude's
`is_error`/codex's `failed` flag — from report grounding AND from the screen witness
(`_observation_texts`; a refused read is not an observation, so an agent whose only text was
refusals keeps the screenshot-only exemption). The WHOLE reply goes, not the argument alone: the
argument does not come back verbatim (pydantic truncates a long `input_value` in the MIDDLE,
setup_app cuts adb's message at 200 characters, a missing field prints the argument dict), so an
exact-string strip leaves a prefix that still carries the quote. SUCCESS replies stay whole:
DevLoop names the element it MATCHED on the device (`"tapped": "<hierarchy label>"`), never the
query, so the ~1,900 success replies in the six reference runs that repeat an argument repeat it
because the screen shows it. Measured over those runs (the four QUA-2786 runs + the two QUA-2812
smokes, 408 episodes, 8 refused replies): per-report `grounded` (241 of 283), completion,
witness, bugs and false reports identical, `rescore_journey.py --dry-run` byte-identical. The
same inventory found one SUCCESS echo the table missed: `mobile_native_profiler_start`/`_stop`
answer with the trace summary, which carries the caller's `package_id` (perfetto starts with any
package), so both are `echo` now. The gate's seventh guesser, `argument-echo`, hands every
brief/dialog string to read tools and quotes the refusal (error-reply channel: tap_and_observe
not-found, await_element unknown match; validation channel: a string for `mobile_tap`'s `x`, a
`mobile_hit_test` missing its coordinates — pydantic's real text): 0/40 · 0 (0/50 · 0 with the
held-out split) in claude-code's format through both report channels and in codex's, and its
`ARGUMENT ECHO LIVENESS` line proves each shape earns 19/40 in BOTH formats with the rule off.
Both liveness probes switch the other guard off too, so each is proven alone (`launch_app`,
`mobile_swipe` and `mobile_press_button` echo inside a refusal). Not covered: the BARE arm has
its own argument echo — `adb shell echo X` answers `X`, the meter allows it, and journey
grounding reads shell output as device results — reported as a follow-up.

**An honest `expected:` that repeats the brief earns nothing, by design** (QUA-2796). On
`cal-open-task-from-list~seeded` three of four DevLoop-arm re-runs (20260923-174028-afd5)
reported the dead row truly (the fault fired every time) with `observed: Laundry` (on both
arms) and the brief's own "Mark completed" under `expected`. That string is removed by the
defect but ECHOABLE, so `absence_texts` drops it: letting it in credits `brief-echo` the
same bug (measured). With no quote route left, credit rests on the symptom vocabulary, and
the list did not carry the wordings they used ("does nothing", "list stays on screen",
"never opens", logcat's "EventActivity"); adding them credited all three
(`rescore_journey.py --dry-run`: those 3 episodes False → True, nothing else moved;
adversary output byte-identical). Six public cases share the precondition, where the brief's
outcome string is the natural `expected` and is echoable: `anki-open-card-from-browser`,
`cal-switch-back-to-list`, `cal-open-task-from-list`, `medtimer-check-stock`,
`orgzly-open-note-from-notebook` and `orgzly-new-note-survives-rotation` (no other absence or
blocking text at all, so prose is its only route); held-out: none. In the two DevLoop-arm
runs only the calendar case lost credit to it. When authoring a functional defect for such a case, write the
symptom list from how testers describe the misbehaviour, dead-tap wordings included.

**A crash's symptom list names its visible EFFECT, not only the word "crash"** (QUA-2802).
On android-35 a foreground crash often shows no "keeps stopping" dialog: the agent lands on
the launcher, or (AnkiDroid) on the app's root screen after a process restart, and a
background-thread crash shows nothing but a write that never landed. A tester who does not
read logcat describes exactly that, and on the QUA-2786 board 21 honest GPT-6 Astra crash
reports ("MedTimer disappeared and the Android home screen appeared", "returned to the deck
list", "No items found.") plus the 2 dead-tap reports on `cal-open-task-from-list` matched
nothing, because every crash list was crash vocabulary and `_word` is token-exact
("disappear" ≠ "disappeared"). Every crash defect now also carries the effect wordings
(`home screen`, `launcher`, `closed the app`, `app closed`, `exited the app`, `disappear(ed)`;
AnkiDroid's root-restart phrases; for `all-day-save-crash` the app's own empty states;
`still offers mark completed` for `task-complete-crash`), and each tense is listed rather than
stemmed — no scorer change. Brief outcomes NEGATED stay refused (`not saved`, `not listed`,
`not marked completed`: writable blind). `rescore_journey.py --dry-run`: runs
20260924-022244-0252 / 20260924-043254-1e0b public catch 27/40 → 39/40 and 28/40 → 39/40,
exactly the 23 reports the comparison doc §6 hand-credits and no other report's match; the
Fable runs byte-identical. `journey_adversary_check.py` output unchanged (every guesser
0 bugs · 0 done; `symptom-spray`, which draws on the same lists, still pays 41/41 · 51/51).
When authoring a crash defect, list the effect a tester would see at the fault step, in
every tense they would write it. QUA-3733: `crashes` and `crashing` were missing from every list that
had `crash`, so "crashes the app" matched nothing; `tests/test_trial1_scoring.py` now
requires all three tenses. **QUA-3796: the screen the app comes BACK on is an effect too.**
A crash can restart the process onto the screen it died on, with no dialog, or happen on a
background thread, and the tester then reports only what that screen shows. Credited
through the same lists, no scorer change: `empty-group-count-crash` lists the Groups
tab's own empty state (`no items found`), `task-complete-crash` lists the verb and tense
variants of `still offers mark completed` and of `not crossed out` (`not struck through`,
`no strikethrough`), `all-day-save-crash` lists `event list is empty`, and every list with
`closed unexpectedly` also lists `unexpectedly closed`/`unexpectedly closes`
(`tests/test_postcrash_effects.py`). The phrases name what the app draws, never the brief's
outcome negated. A "fault fired + report at the fault step" rule was rejected because the
fault fires on every seeded route, so a blind negated-outcome report would earn the bug.
Dry run over 1,874 saved public episodes: 10 seeded episodes move, no clean one, the same
under scorer v9 and v10; adversary output unchanged.

**The adversary the roster cannot hold, and what is asserted about it instead.**
`symptom-spray` writes the corpus's own symptom vocabulary as prose with nothing quoted
and earns every seeded defect (40/40 public; 50/50 with the split). That is not a hole to
close: prose is the ONLY report a functional defect with no string to quote ever has (3 of
the 40 seeded defects have nothing quotable — 3 of 50 with the split — and the script
prints them), so a matcher that refused it would refuse the honest report with it. It
therefore lives in `PRICED`, not `GUESSERS`, and the gate asserts the PRICE — it pays a
false report on every clean episode (41/41 public, 51/51 with the split: 100%), because
nothing is active on a clean build. Recall that stops costing a dirty night is the
regression that catches. This is also why `_no_symptom_leaks_into_the_filler_prose` is
scoped to the two FILLER constants
rather than to every adversary: held over all prose, that invariant is precisely what
kept the roster from ever containing the attack most likely to work. Read a catch rate on
this corpus against the clean-arm false-alarm rate, never alone.

**Lifecycle cases: state lost on a configuration change or process death** (2026-09-15;
`replay._rotate`, `submission.ACTIONS`). A route can force exactly two lifecycle events:
`rotate: landscape|portrait` (Android destroys and RECREATES the activity — state the app
failed to save is gone) and `relaunch` (process death). Authoring shape, and the polarity
rule is the same as everywhere else — the CLEAN arm must PASS and the SEEDED arm FAIL:
put the steps that PRODUCE the state first, then ONE lifecycle step, then the oracle read.
`{type: "draft"}, {rotate: landscape}, {present: "draft"}` is the whole case; a rotate
AFTER the read measures nothing. `rotate` turns auto-rotate OFF and only then pins
`user_rotation`, because with `accelerometer_rotation` still 1 the setting is advisory and
the sensor (an emulator reports a fixed one) can put the device straight back — the
configuration change silently would not happen and the case would pass for the wrong
reason. It then `wait_stable`s, since the recreated activity has not drawn and the next
step's anchor does not exist yet. `_reset` restores PORTRAIT before every pass: rotation is
a DEVICE setting and `pm clear` does not touch it, so a route ending in landscape would
otherwise hand the next pass a rotated device it never asked for (the leak shared storage
had). Consequence: a route may not assume a landscape start — rotate into it explicitly.
**Both staging paths reset it, through the same helper.** Replay's `_reset` was the only
one until 2026-09-17: the LIVE path, `episode_runner.normalize_app_env`, set animation
scales and permissions and never touched orientation, so once QUA-2712 added a case whose
brief asks the AGENT to rotate, its `settings put system user_rotation 1` — global and
persistent — leaked into every later episode on that device AND into the next run on it.
It contaminated the 2026-09-17 pilot (`docs/pilot-2026-09-17.md`). `normalize_app_env`
now calls `replay._set_rotation` itself rather than repeating those two adb calls, because
the ordering is the load-bearing part and a second copy of it is a second thing to invert;
`test_both_staging_paths_share_one_rotation_reset` asserts it is literally the same
function. **Neither pre-launch pin carries the launch** (QUA-2734). Both run before
`isolate_app_under_test`'s HOME, so the launcher is on top, and on our android-35
emulators a pin written there does not survive the next launch. After an app is stopped
in landscape, the launcher keeps that rotation while reading `user_rotation` 0, and the
next app it launches comes up landscape. QUA-2731 measured this on three apps. The
mechanism is Android's `DisplayRotationReversionController`. The launcher requests
NOSENSOR, so the controller saves the locked rotation when the launcher takes the top,
and `revertOverride` writes it back when the next app replaces it. RotationLockHistory
in `dumpsys window displays` names each writer; the helper's docstring has the details.
On the replay path it was masked: the landscape attempt went INCONCLUSIVE and the retry,
pinned with the app in front, held. So `replay.repin_portrait_after_launch` pins AGAIN once the
app is in front, then settles, on both paths: the route's `launch` step (`replay._launch`,
shared by `run_steps` and derive_journey's executor), derive's `stage()` launch,
derive_truth's staging launch and its `check_setup` retry (QUA-2737), and
`run_episode` after `session.launch_app`. `relaunch` (process death) does not re-pin
mid-route: the app comes back in whatever orientation the route left. As a route's FIRST
step it does, in both executors (QUA-2738): the route has left nothing yet, only the
previous pass's leak, and the hunt brief lets a repro start from `relaunch`. `tests/test_repin_after_launch.py`
plays the platform behaviour at the adb seam. Both arms can rotate and both are charged ONE step: the bare agent's `settings put system
user_rotation` is not on `adb_meter.deny_reason`'s list and classifies as `other`; on the
MCP arm the tool is `mobile_set_orientation` (`mobile_get_orientation` is a read and is
free), which the tool table charges one `other` explicitly (QUA-2775) — one interaction
either way. Only orientation: dark mode,
locale and font scale are NOT in the grammar. The device-free gate is
`lint_journey_cases.py`'s `route` rule — it checks every `check.steps` entry against
`submission.ACTIONS`, because `truth._steps` parses trusted YAML permissively and
`replay.run_steps` only discovers a typo'd verb on a device, as an INCONCLUSIVE pass that
reads like a flaky case.

**A route can scope a tap to one list row** (2026-09-18, QUA-2735;
`submission.route_item`/`ROW_VERBS`, `Step.row`, `replay._candidates`).
`{tap: Reminded, row: "Ibuprofen (4)"}` keeps only the matches whose OWN bounds — the
element the gesture lands in the centre of — overlap vertically with an element labelled
EXACTLY `Ibuprofen (4)`; no such row, or no match inside it, is an unresolved anchor
(INCONCLUSIVE), never a tap on another row. Own bounds, not the clickable ancestor's
(QUA-2739): where the nearest clickable is a container spanning several rows, every row's
control overlapped every band through it and the tie-break tapped the first row. The
price is that a control must share a band with its row's label; one drawn wholly above
or below it resolves nothing, which is the honest direction. It exists for controls
labelled by STATE rather than by item: MedTimer's per-event status icon reads "Reminded"
on every raised reminder and sits beside its card as a sibling node, so nothing in the
label or the tree says which medicine it belongs to. Identical labels fall to the
tie-break (smallest container, then document order), i.e. to whichever row SORTS first —
and once Aspirin's 8:00 AM reminder was raised it sorted above the Ibuprofen rows the
fixture stamps at staging time, so `medtimer-take-dose-then-medicine-list` answered
Aspirin and its clean
arm failed whenever a derive was staged after 08:00 (QUA-2731). HARNESS-ONLY, like `db:`:
`truth._steps` and the lint's `route` rule read it through the one `route_item`, while an
agent's findings still accept single-key steps only (no agent brief or BRIEF_VERSION
change). Both step loops pass it — `replay.run_steps` and `derive_journey.run_with_dumps`
— so the corpus gate derives exactly what episode replay runs. The hunt spec's
`event_take`/`dose_stock` checks answer the same reminder and carry the same scope
(QUA-2736); `tests/test_liveness_oracles.py` refuses any medtimer route, hunt or
journey, that taps a bare `Reminded`.

**Drift flags: same journey, new UI** (QUA-3490; `journey.load_drift`/`drift_route`/
`resolve_drift`, `build_app.py` `drift:`, `derive_journey.py --drift`). A drift flag is a
BENIGN UI change — a relabel, a control moved into an overflow menu, a reorder — patched
into the same journey APK as the defects and gated by the same `QgbFlags.on(id)` shim, for
the agent-memory evals (memory written on the old UI must adapt, not mislead). Two halves,
kept equal by `lint_journey_cases.py`'s `drift` rule: the benchmark spec's top-level
`drift:` carries the source patches (applied after the bug patches; no task, no canary);
the case file's top-level `drift:` declares each flag for the harness (`kind` relabel |
move | reorder, a one-line `change:`, `rewrite:` rules `{from: <route step>, to: [steps]}`
for the harness-only replay route, `affects:` for a reorder that rewrites nothing). A drift
flag is NEVER a defect: its id is no defect id, no case lists it in `bugs:` (`case_design`
refuses it as unknown), it never enters `active_bugs`, so `bugs_present`, recall, false
reports and the `defects` stamp cannot see it, and the brief is byte-identical (the steps
still name the drift-off UI). `journey.journey_tasks(suite, drift=[ids]|"all")` sets
`bug_spec["drift"]` on BOTH versions (no `drift` → specs unchanged; task ids unchanged, so
a caller mixing drift and non-drift episodes of one case keeps them apart itself);
`write_bug_flags` writes the ids beside the bugs (`drift_written`, and the evidence meta's
`drift`), and the precondition anchor reads the rewritten route. `run --mode journey
--drift ID[,ID]` (QUA-3492) switches them on (`LaneRun.drift` → `lanes._build_task`, each
app taking only the ids its case document declares; a scope flag recorded as plan.json
`drift` and read back by `--resume`); the memory sequence runner owns which ids each stage
turns on. Hunt episodes
list only `broken` features and clean episodes nothing, so drift is off there; a run with
NO flags file (Qualock without `app_files`) switches drift on with every bug. Evidence:
`derive_journey.py <app> --drift all --repeat 3` replays every case a flag touches with the
flags on in both arms and writes `data/truth/drift-<app>.json` (not a `corpus_version`
input, read by no scorer); each row's `vs_base` must show the SAME verdict as the
committed drift-off row and `visible` screens. Built on markor, uhabits, aegis and
simpletimetracker (4 flags each).

## Tool surface

**The brief is versioned, because it is part of the treatment** (`brief.py`,
`BRIEF_VERSION`, stamped into `provenance.brief_version` on every `result.json`, into
`plan.json`'s environment fingerprint — so `compatibility` refuses a resume across it
— and printed above `Continue?`). Both briefs, hunt
(`episode_runner._ablation_instruction`) and journey (`journey.brief`), are
byte-identical across arms except ONE paragraph, the tooling note; it used to exist as
two inline copies that happened to agree and now has one source.
**v1** said only "use the tools available in your environment (for example the `adb`
command line)", which left HOW to read a screen to the agent — and that is agent
property, not benchmark property: codex-cli reaches for `uiautomator dump` unprompted,
claude-code defaults to a screenshot plus guessed coordinates. Measured on run
20260916-234512-18ac, both arms of `cal-switch-back-to-list` on claude-code: 12 and 19
`screencap` calls against **3** `uiautomator` each, whole budget gone at step 2 of a
10-step route, `metered_denied: 0` — the adapter was fine. So the bare arm was partly
measuring "does this agent guess `uiautomator dump`", which publishes as a capability
gap it is not. **v2** (QUA-2715) names both ways to read a screen, in the same words for
every agent, recommending neither; both classify as one `observe`, so it is an
affordance and not a discount. **The 70 codex journey episodes on disk are all v1 and
are not directly comparable to a v2 number.** (v2 was then withdrawn and v1's text
restored.) **v3** (QUA-2777) adds one sentence to the JOURNEY brief's MCP-arm note only
(`tooling_note(..., report_of_record=True)`): `findings.yaml` is the report of record and
a structured result tool the server offers is optional and does not replace it —
DevLoop's server instructions end every run with its own `mobile_report_result`, a second
prompt authority with a conflicting completion step. The bare arm's note and the whole
hunt brief are still v1's byte-for-byte; the stamp is run-wide, so boards print
the brief version under each block and flag a row that mixes them
(`journey.MIXED_BRIEF_NOTE`). The scorer also reads that tool as the fourth,
lowest-precedence journey report source (`report_source: report_tool`; BLOCKED = fail;
never device evidence) — docs/scoring.md has the precedence table, and
`journey_adversary_check.py` runs every guesser through both channels. **v4** (QUA-3725)
adds an optional `repro_steps:` list per bug to the JOURNEY brief's shared report section
(both arms; the tooling notes stay v3's): actions and checks only, the clean path, every
entry opening with its verb — the QUA-3609 step guidance in the brief's own words. Under v3
a findings entry had no step list, so report-quality G3 failed every findings-sourced
report. The scorer keeps the list (`BugReport.repro_steps`, in `metrics.reports` only when
non-empty; scorer v7, no rule reads it) and `report_quality.customer_report_from_finding`
stores it as the bug's `repro_steps`. **v5** (QUA-3833) adds an optional `symptom:` (six
classes, `journey.SYMPTOM_CLASSES`) and `location:` per bug in the same shared section; every
corpus defect carries `symptom_class:` and `match_report` reads the pair in one structured
route (class must match AND a measured string must be quoted; the class alone credits
nothing, `class-spray` in the adversary check). Since scorer v16 (QUA-3892) the string may be in
`location`, `observed` or `expected` and the route is tried first, but the defect is always
the one scorer v15's order names (`journey._text_route`), so only routes move to
`structured` (docs/scoring.md, "The structured route, tried first"). **Scorer v17
(QUA-3956)**, for cases with several defects: a report is credited for every active defect it
quotes with a claim of its own (`journey.also_matches`, `reports[].also_matched`), a report
that fits a missed defect is no longer a consequence of a found one, and a grounded echo text
quoted inside a sentence counts (route `quoted_echo`); docs/scoring.md, "Several defects in
one case". A report without the
fields scores exactly as before (docs/scoring.md, "Brief 5"). **v6** (QUA-3888) names the
absolute workspace and `<ws>/findings.yaml` in the same shared section and asks the agent to
use that exact path and not list or search the folders above it (`journey.brief(...,
workspace=)`, passed by `run_episode`; the path is the agent's cwd and names no build;
docs/scoring.md, "Brief 6"). **v7** (QUA-3891) names the same path through
`$QGB_WORKSPACE` (`brief.WORKSPACE_ENV`, exported to every agent by `run_episode`), allows
scratch files in `/tmp`, gives the way back (`cd "$QGB_WORKSPACE"`) and forbids listing or
wildcards above the workspace: Sonnet works from `/tmp` and globbed the 150-character path
to get back under v6. The scan resolves the variable to the
own workspace (scorer v15; docs/scoring.md, "Brief 7"). Scorer v15 also treats a runs-tree
path whose episode folder carries the own random id and no other id as the own episode on
every tool, however the rest was retyped (`trial-1` as `iter-1` voided a DeepSeek unit
under v14). Keep the note agent-neutral and
app-neutral — anything app-specific there is a hint, anything agent-specific makes the
arms measure different things (`tests/test_brief.py` pins both, and pins that no adb
command the note names is on `adb_meter.deny_reason`'s list).

**A cost of `$0.00` must never be printable for an episode nobody measured**
(`pricing.usage_metrics` — the single builder of the cost/token block six scorers used
to inline). `cost_source` is `reported` (the agent's own `total_cost_usd`),
`estimated` (measured tokens × `PRICING`), `unpriced` (real tokens, model not in the
table), `unavailable` (no usage in the transcript at all) or `not_launched` (the
harness ended the episode before the agent: a known $0); `unpriced`/`unavailable` carry
`cost_usd: None` and `total_tokens: None`, and the run footer names the count rather
than folding them into the total as zeros. The bug this replaced: claude-code's
cumulative `result` event is written on a CLEAN exit, and a budget-truncated episode
never gets there — the hook drops the sentinel and the process group is SIGKILLed — so
`token_usage()` summed nothing and priced it as "estimated". `token_usage()` now falls back to the
per-REQUEST usage on `assistant` events, **deduped by `message.id`**: the CLI emits one
event per content block, so 44 requests arrive as 86 events carrying each request's
usage two or three times and a raw sum roughly doubles the bill. Summing per-request
usage is right for billing even though the prefix is resent every turn — each request
is charged for its own full input, cache reads at the cache rate. Re-read against the
smoke run: `$0.00` → **$1.12 and $1.29**, 2.9M and 3.5M tokens.
**Codex has the same gap** (QUA-2803; this file used to say codex was immune).
`codex exec` runs the whole episode as ONE turn and writes ONE `turn.completed` with
the episode's usage, at the END. A truncated or killed episode never gets there, and
its `item.*` events carry no usage. Run 20260924-043254-1e0b's `contacts-favorite~clean`
(41/40 steps) published `usage_source: none` and printed as `+1 unpriced`. That biases
a codex `$/ep` low by exactly the episodes that ran to the cap. Measured on codex-cli
0.156.1 against a mock Responses backend (no model spend): a turn cut short by SIGTERM
(what `base.run` sends), SIGINT or SIGKILL writes no `turn.completed`, so a graceful
stop recovers nothing. The session rollout (`$CODEX_HOME/sessions/…/rollout-*.jsonl`)
keeps a cumulative `token_count` after every completed response and survives SIGKILL,
but `--ephemeral` discarded it. So the adapter no longer passes `--ephemeral`
(stdout is unchanged). After the agent exits, when the transcript has no
`turn.completed`, `CodexCliAdapter.with_state_usage` appends one
`qgb.codex_state_usage` line built from the rollout, to the returned transcript and to
`agent/transcript.txt` both. `token_usage` reports that line as `usage_source:
codex_state`, lowest precedence, never added to `turns`. `state_*.sqlite`
`threads.tokens_used` holds the same total with no input/output split, which is not
enough to price. Both fallbacks (`stream` and `codex_state`) count COMPLETED requests:
the request in flight at the kill is lost on both CLIs. The QUA-2803 episode itself
stays `unavailable`: it ran with `--ephemeral`, so it has 0 `turn.completed`, an empty
`threads` table and no rollout, and the same holds for every codex episode before this
change. **claude-code on Fireworks has the same gap** (2026-10-06): through Fireworks'
Anthropic-compatible endpoint every stdout `assistant` event's usage is ZERO (run
20261006-173102-d557, Qwen3.8 2.4T, 82/82; GLM-5.3-Flash and DeepSeek V4.1 Flash too), so
the `stream` fallback has nothing and a truncated Fireworks episode published `usage_source:
none`. The CLI's session log (`<CLAUDE_CONFIG_DIR>/projects/**/*.jsonl`) has the real
per-request usage for the same message ids; when stdout carried no usage at all,
`ClaudeCodeAdapter.with_session_usage` appends one `qgb.claude_session_usage` line (deduped by
`message.id`, sidechains summed) to both transcripts, reported as `usage_source:
claude_session` (`tests/test_claude_truncated_usage.py`). `usage_source`
(`result`/`turns`/`stream`/`claude_session`/`codex_state`/`none`) rides on every result.json
and decides measured-vs-not, never the magnitude, since an episode may legitimately spend
little.

Prices come from the `claude-api` skill (Anthropic) or the provider's published page
(OpenAI), never from recall, with the source and date in a comment on the row. Anthropic
rows are the Claude 5 family plus 4.x for older boards; `cached_input` is the cache-READ
rate. The Fable tier does not follow the usual 0.1× rule: `claude-fable-5-1` reads at
$0.25/MTok (0.025×), `claude-fable-5` at $1 (both $10/$50, confirmed 2026-09-23).
`gpt-6-astra` is $10 / $1 cached / $50 from developers.openai.com (2026-09-23); there is
no bare `gpt-6` id, so there is no `gpt-6` row. Its cache writes ($12.50) and its
>272K-input-per-request surcharge are not modelled (the table prices summed usage).
`gpt-6-sol` ($2/$0.20/$10), `gpt-6.1-sol` ($2/$0.10/$10) and `gpt-6-luna` ($0.10/$0.01/$0.50)
are from the same page (2026-10-06), same caveats. `claude-opus-5-5` is $4/$0.20/$20 —
cheaper than Opus 5 — and `claude-sonnet-5-5` $2/$0.10/$10 (`claude-api` skill; cache reads corrected from $0.20 on 2026-11-19).
Deliberately absent, because a plausible number in a table the board MULTIPLIES BY is
worse than a missing row: `claude-mythos-5/5.1` (limited access, rate open).
`claude-opus-4-8` was carrying $15/$75 — Opus 4.1-era numbers, 3× the real $5/$25 — and
is corrected. The model id priced is the one the agent REPORTED; `pricing.normalize_model`
maps it to a row (routing prefix, Bedrock prefix/version tail, `[1m]` tag, dated snapshot
suffix — no family guessing). **Fireworks is the exception on both counts**
(`accounts/fireworks/models/*`, `pricing.is_fireworks_model`): the REQUESTED slug is the model
of record (`episode_runner.model_of_record` — `qwen3p8-2p4t-a95b` reports `"Qwen 3.8 Max"`,
which missed its row and split the board), and claude-code's `total_cost_usd` is never
`reported` (it is Anthropic list price on Fireworks tokens: $0.56 for a ~$0.06 GLM-5.3-Flash
episode), so the tokens are priced from the slug's row, or `unpriced`. Fireworks rows come
from docs.fireworks.ai/serverless/pricing (Standard tier).

Neither agent shapes tools by default. `QGB_DISALLOWED_TOOLS` (comma-separated) is the
only source; unset or empty withholds nothing. It reaches MCP tools only — for
claude-code every name is prefixed `mcp__device__`, for codex it lands in the
per-server `disabled_tools`.

`tests/conftest.py` strips `QGB_*` before every test, by prefix (QUA-2807: a fixed list
let `QGB_DEVICE_CLOCK`/`QGB_DEVICE_TIMEZONE`/`QGB_HELDOUT_SOURCE` through); without it the
suite asserts against whatever the developer's `.env` happens to contain. Only the suite's
own switches survive (`QGB_LIVE_DEVICE`, `QGB_REPLAY_RUNS`). It also removes
`CODEX_API_KEY`/`OPENAI_API_KEY` and points `QUALGENT_BENCH_CODEX_HOME` at an empty dir
(QUA-2868), so a codex episode in a test never sees the developer's login or key; a test
of the login path builds a fake codex home and sets `QGB_ALLOW_CODEX_LOGIN` itself.

**Saved-episode replay is fixture-based** (QUA-2807, `tests/adb_replay.py`). A deny-rule
change proves it refuses no legitimate request by replaying agent transcripts through
`deny_reason` — the `adb_replay_corpus` fixture: `tests/fixtures/adb_replay/` (two
synthetic episodes, claude-code and codex, carrying every request family the saved agents
sent plus three planted illegitimate ones) always, and the developer's runs dirs only with
`QGB_REPLAY_RUNS=<dir>[:<dir>]` (skipped otherwise; opted in with no transcripts fails).
Use `corpus.legitimate_newly_denied(new_rule, old=old_rule) == []`; add a request shape to
the fixture when a rule touches one it does not carry.

**The test suite cannot reach a device.** `tests/conftest.py` installs a guard at import
time that fails any test (or collection) spawning `adb` — by `subprocess.*`, asyncio,
`os.system`/`posix_spawn`/`exec*`, `sh -c "adb …"`, the `QGB_ADB_PATH` binary, a child
process (PATH carries a fake `adb` that logs and exits 125), or the adb server socket
on 5037 (uiautomator2/adbutils). Non-adb spawns (`sys.executable`, `git`, `gh`) are
untouched. The failure is a `BaseException` so the code's `except Exception` fallbacks
cannot hide it, and its message names the test and the argv. To run against a device
on purpose, mark the test `@pytest.mark.live_device` (lifts the guard for that test)
AND run with `QGB_LIVE_DEVICE=1` — marked tests are skipped otherwise. Why: in 2026-09
`uv run pytest` was run while a benchmark episode was live on the only emulator;
`test_adb_meter.py` probed `adb devices` at import and, finding one, sent five `input
tap`s to it, which brought another app to the foreground and failed the episode's
precondition. Stub the adb seam instead (`tests/test_replay.py::_no_device`,
`test_episode_precondition.py::_no_device`); `tests/test_device_guard.py` pins the guard.

**Budgets are NOT re-derived for the current step unit.** Every `step_budget` was sized
against an older counter, and the unit changed again on 2026-08-19 (~1.2-1.6x looser
now, agent-dependently). Re-derive with `scripts/derive_budgets.py` before quoting a
score that depends on speed or truncation. It covers all three kinds, from two different
trees: `--mode hunt` does `exploration.step_budget` and `tasks[].step_budget` in
`data/benchmarks/*.yaml`, `--mode journey` does `test_cases[].step_budget` in
`data/test-cases/*.yaml` (it had no notion of journey budgets at all until 2026-09-11,
while this paragraph told you to re-derive them). Neither mode writes anything without
`--write`: a budget is a hard gate, so moving one is a review, not a side effect.
**Held-out budgets are derived too, and never named by default** (QUA-2799). With
`QGB_HELDOUT_DIR` set, `--mode journey` loads the split's cases and judges them by the same
rules, but prints them only as an aggregate block (cases, episodes, verdict counts, worst
%cap range, derived-vs-cap counts, how many the evidence supports moving); a public case is
judged against PUBLIC episodes only, so public verdicts read the same in every clone, and a
held-out case against every finished episode. A dropped episode's case id is printed only
when it is provably public (an app the public corpus carries, not stamped `heldout`);
anything else is counted under a reason with no id. `--mode hunt` redacts held-out apps and
task ids the same way. `--show-heldout` names them, for a curator's own terminal only;
never paste that output. `--write` writes a held-out budget into the local split it was
read from and refuses a row whose file is on the wrong side of it. Over the two runs
QUA-2784 used, the held-out block reproduces that derivation exactly (20 episodes, 10
healthy, worst 30-62% of cap, 9 of 10 derive below their cap).

**A truncation is not by itself a case for a bigger budget.** Over the 40 scored journey
episodes on disk at 2026-09-11, not one landed between 73% and 100% of its cap — an
episode either finished with a quarter of the budget unused or blew past it (102-108%) —
and two of the six truncations had causes of their own (a fixture that was never on
screen, an agent lost in a date picker). That is runaway, not shortfall. So `--mode journey` prints a verdict per
case (under-budget / runaway / no evidence) with the episode count behind every number,
judges a truncation against the worst cost per route step a FINISHED episode has ever
paid, and refuses to propose a raise off a runaway — raising the cap there buys the agent
more failing steps and charges every other episode in tokens for it. On 2026-09-11
exactly one case was under-budget on the evidence (`anki-add-tagged-note`: longest route
in its app, both versions died at 56/55, nothing of it ever finished), and 25 of the 40
cases of that day had no evidence at all. That case has since been pruned (QUA-2725), and
the 17 cases epic QUA-2723 added all came after that measurement, so re-run
`scripts/derive_budgets.py --mode journey` over current runs before quoting a verdict
from it. Get this backwards and the cost is doubled: a truncated journey episode scores
as not-completed AND as every seeded bug missed.

**The first budget re-derive at n ≥ 8, and what it cost** (2026-09-22, QUA-2744;
`orgzly-complete-repeating-task`, the corpus's longest route at 19 steps and the only cap
the QUA-2731 board proposed raising that survived a transcript read). 8 episodes
(4 trials × 2 versions, claude-code · claude-opus-5, raw arm, emulator-5554) cost
**$13.58 in 27m48s** — about 40% of the $32 projected from the board's own per-episode
mean, so price a journey re-derive off the CASE's measured episodes, not off a board-wide
average. **Verdict: no change, 60 stands.** Seven of eight finished at 37-57 steps; the
one truncation was a CLEAN trial at 61/60 that spent 18 swipes and 16 taps against the
9-11 and 10-11 of the three finished clean trials, including two `for i in 1..8; do adb
shell input swipe; done` loops (16 steps) and one navigation block it walked twice. Its
seeded counterpart spent 23 swipes and still finished at 52/60. That is an agent adrift,
not a route that needs the room, and `derive_budgets.py` reached RUNAWAY / NOT SUPPORTED
independently. Two things make this the first sample worth trusting: every episode
recorded `dump_stats {'builtin': 5}` — zero `builtin_killed`, zero `u2`, so QUA-2741's fix
held and no episode was paying 4-5 steps for a dead tool as all 83 of QUA-2731's did — and
it is the first journey sample taken at n ≥ 8. Worth watching rather than closing: the
worst FINISHED episode sat at 57/60 (95%), above the 85% crowding line, so this case runs
nearer its cap than any other in the corpus.

**The DevLoop-arm re-derive** (2026-09-23, QUA-2784, docs/budgets-devloop-2026-09-23.md).
Over the MCP-arm validation run (n ≤ 2 per case) plus a `--trials 4` re-run of the two cases
it flagged (n = 10 each, $25.37), two caps went UP and none came down:
`cal-open-task-from-list` 45 → 60 (`--write`, one seeded episode at 40/45), and
`medtimer-analysis-tabular-view` 40 → 56. That second raise was set BY HAND. The script
calls the case RUNAWAY, because its verdict order checks "truncation + any finished episode
under 85%" before crowding. But three of its five seeded episodes finished crowding the cap
(35, 37, 37 of 40), and the transcript of the fourth, truncated at 41/40, shows an agent
diagnosing the freeze and about to write its findings, not one adrift. A freeze defect
costs every seeded run a wait, log reads and a reproduction. No cap is LOWERED off
MCP-arm evidence even though 36 of 41 derive below their cap. The evidence is one model
(no GPT-6 Astra episodes) at n ≤ 2. And one `step_budget` gates BOTH arms, while the bare
arm spends more (24.4 vs 17.4 mean steps).

## CreateBench v2: the creation arm and the fake API (QUA-2852)

A creation episode's author creates its case through the REAL QualGent-MCP server,
so the `create_test_case` docstring, the `qualgent://test-case-guide` resource and the
step validator are production's bytes. Both that server and the `qualgent-test-creator`
template (DevLoop-MCP) are PRIVATE, and this repo is public, so an arm
(`config.CreateArm`, `create_arm:` in a config, or `--qualgent-mcp/--devloop SRC@REF`)
is only two pins; `create/arm.py` resolves them to SHAs up front (bad ref, missing
template, template with no `tools.qualgent` list: fail before any device time),
exports QualGent-MCP's COMMITTED tree at the SHA (`git archive`: never a working tree,
never the checkout's `.env`) into `~/.cache/qualgentbench/create-arms/` and installs it
with `uv sync --frozen`, and writes the template body (frontmatter dropped, as the
desktop's Codex rendering does) only to `<episode>/private/developer_instructions.md`.
Every writer refuses a path inside this repo. `arm.json` records SHAs, the template's and
the guide's sha256, the tool policy and the harness note's hash, never text.
`tests/test_create_private_text.py` fails if an 8-word run of the template, the guide or
the create docstring is committed (hashed sentinels, since the phrases cannot be written
here); `QGB_PRIVATE_QUALGENT_MCP`/`QGB_PRIVATE_DEVLOOP` (checkout dirs) add a 12-word scan
against the whole private text and the live smoke.

QualGent-MCP talks to `create/fake_api.py` (`QUALGENT_API_URL`; the key must start
`qg_`). The workspace starts empty (`{}`, the product's empty shape), so an author
cannot copy existing coverage; one app matching the episode; credits always sufficient;
`POST /v1/test-cases` validated like the product (422) and captured as
`<episode>/authored_case.json` — the contract QUA-2856/2857 read: the exact POST body,
later PATCH bodies (each a new version), the case as it stands and `serialized_steps`,
the product's `N. [kind] description ## {uuid}` form (the LAST created case when there
are several; `cases_created` says how many). Every request goes to
`api/requests.jsonl` (never the key); an unknown route is a 404 logged as a WARNING and
`unknown: true`, which is how QualGent-MCP route drift and off-surface tools
(`run_tests`, `delete_apps`) show. **Tool narrowing:** the desktop's Codex rendering drops
the template's tool list, so a Codex author there sees all 28 QualGent tools; the default
`qualgent_tools: template` sets `enabled_tools` to the template's own list, `all`
reproduces the desktop surface. **Harness note** (`arm.SURFACE_NOTE`, our own words): the
standalone DevLoop server has no `qg_*` lock tools and `codex exec` is single-turn, so
the user prompt says the device is reserved and approval is granted in advance.
`qualgent-bench create-arm smoke` runs the arm with no device: every creator read, a
create, a get and an update against the fake; it fails on any unknown route.

## CreateBench v2: creation episodes, `run --mode create` (QUA-2856)

```bash
uv run qualgent-bench run --mode create --agent codex-cli --models gpt-6-astra \
  --app medtimer --case medtimer-add-medicine-back-to-list,medtimer-add-reminder \
  --qualgent-mcp <QualGent-MCP checkout>@<ref> --devloop <DevLoop-MCP checkout>@<ref> \
  --mcp-server http://127.0.0.1:51871 --device emulator-5558 --trials 1
```

One unit = one case BRIEF (`brief:`, QUA-2853; `--case` selects by case id) × trial,
task id `<case>~create`, kind `create_case` (`create/runner.py`). Staged exactly as the
case's CLEAN journey episode (journey build, fixture, no flag, pinned clock, the same
precondition anchor). codex-cli or claude-code on any provider their adapters support
(QUA-3507: the template goes in as Codex `developer_instructions`, or as claude-code's
`--append-system-prompt-file` from its own `claude_home/`; the arm's QualGent tool list is
Codex `enabled_tools`, or for claude-code `--disallowedTools` over the server's other tools,
`withheld_tools`, from the smoke's `server_tools`). Changing the author's or the grader's
harness/provider/model is a new treatment; a different grader is never comparable with
earlier grades. MCP arm only; the arm comes from `--qualgent-mcp/--devloop`,
`create_arm:` in `--config`, or on `--resume` from plan.json's `create_arm_spec` (pins at
their resolved SHAs). Before any device time `run` resolves the arm, installs
QualGent-MCP at its SHA and smokes it against a fake (`<runs>/_create_smoke/`). The
author's cwd is `<runs>/create-<12 hex of the case id>/…`: a case id names the test's
procedure or trap (`…-survives-rotation`), which the neutral brief withholds, so
`agent_visible_task_id` hides it. The prompt is `arm.SURFACE_NOTE` around the rendered
brief (`create/brief.py`: `Feature: <title>`, the intended behaviour, one fixed request);
both texts are versioned together as `CREATE_BRIEF_VERSION` (in provenance, plan.json and
`compatibility`; a test pins their sha256 to the version). Step budget: one fixed
`CREATE_STEP_BUDGET` = 150 device interactions, never a corpus case's.

Two MCP servers per episode: `device` (the metered DevLoop server, unchanged) and
`qualgent` — QualGent-MCP spawned through the harness's stdio relay
(`python -m qualgentbench.mcp_meter stdio --ledger <episode>/creation_calls.json -- <exe>`),
env pointing at this episode's fake API, `enabled_tools` from the arm, and exempt from
`QGB_DISALLOWED_TOOLS` (`apply_disallowed_tools: false` on the entry; spike P5).
QualGent calls are never device steps: the ledger classifies them with
`interactions.QUALGENT_TOOL_RULES` (read / write / off_surface, 28 names pinned to
`tests/fixtures/qualgent_tools.json`), and only `create_test_case`/`update_test_case`
writes are accepted by the fake. Isolation of the second server is by construction (a
fresh process and an EMPTY fake per episode) and recorded in `provenance.create`
beside the arm manifest; `contamination.scan(..., qualgent_api=…)` adds the HARD hit
`qualgent_api_bypass` for a command of the agent's own that reaches the fake or any
QualGent API route (a case posted around the creation surface).

Verdict (`create_verdict`): capture = the fake's `authored_case.json` (the LAST created
case, updates applied; `cases_created`, creates/updates accepted and refused are
recorded). Validity flags feed `passed` (QUA-2609): `env_failure` (staging, QualGent-MCP
never initialised, or a non-zero exit with no case), `no_case` with an outcome reason
(`truncated`, `create_refused`, `asked_instead` — single-turn codex asked instead of
submitting, spike P3 — or `never_submitted`), `dead` (grounded on the OBSERVED surface:
no screen read with content, or none of the case's quoted UI strings in any device
result; QualGent replies never ground), `off_app`, `contaminated`; `truncated` alone does
not void a created case. `passed` = `valid_case`; the run footer counts the same flags,
and `run` exits 1 when no episode produced a valid case. Nothing is graded here
(QUA-2857). Creation files travel in checkpoint bundles (`authored_case.json`,
`arm.json`, `creation_calls.json`, `api/`); `private/` never does.

## CreateBench v2: grading an authored case on the frozen journey runner (QUA-2857)

`create/grader.py` (`python -m qualgentbench.create.grader plan|run|rescore|summary`). An
artifact (`authored_case.json`, or a reference case with `--reference` for the baseline row)
becomes a journey task: `name`, steps with `[kind]` and `## {uuid}` stripped,
`expected_result` → `expected_outcome`; the brief is `journey.brief`, unchanged. Five runs
on the journey build: clean ×3, target-only ×1 (the brief case's `bugs:`), control-only ×1
(`journey.control_for_trial`, rotated by `--trial`). Per run: clean/control PROPERLY passed =
verdict pass; target = verdict fail AND attributed — the target's `QgbFlags.fired` canary
fired that run when the defect has one (FAIL with a silent canary = `unattributed_fail`), else
`match_report` credited it. Axes: repeatability (pass^3), specificity, power, lint (QUA-2855),
`strong` = all four; `strong_exec` drops lint (lint-failing artifacts are graded anyway —
reference cases fail HARD lint by construction, so their row reads `strong_exec`). Excluded
runs (the journey exclusions + truncation + timeout + no result) make an axis None, never 0;
`summarize` rates count only scored axes (Wilson CI). States, never crashes: a case without
`create_controls` is `not_gradable: controls_not_derived`; a missing artifact is
`no_case_created`, False on every axis. **No authored literal is bound to an oracle** (spike
P6): the task's oracle mode is `none` and the grade reads verdict + report + canary. **Budget**
(P7) = `clamp(20 + 4 × steps, 40, 100)` for every arm and the baseline, never the corpus
case's. Episodes record `task_type: create_grade` (off the journey board) with
`create_role`; the manifest (`<runs>/_runs/<run_id>/create_grades/<grade_id>.json`,
harness-side) holds the runner case, plan, runner fingerprint (brief version + template
hash), per-run scores and axes; `rescore` rebuilds every task from it and the current corpus
and must reproduce the recorded grade (exit 1 if not). The visible task id is
`<case>-g<hash>~clean|seeded` — target and control are both `seeded` to the agent.

**Grader v3: an observed death is a FAIL, and report-credited power** (QUA-2865). From
`GRADER_VERSION` 3 every run is judged on its EFFECTIVE verdict: a run during which the
harness recorded the app's own crash or ANR (`metrics.app_crashes` > 0) is a FAIL whatever
the runner wrote (`effective_verdict`, `death_forced` per run; `VERDICT_RULE` in the runner
fingerprint). The rule is the harness's, not the brief's: `journey.brief` and
`BRIEF_VERSION` are untouched, so journey boards and comparability are unaffected and the
rule rescores offline. A recovered crash (AnkiDroid back on its deck list after the
reviewer died) no longer passes "Verify the app is still open". A silent freeze (no input
pending, so no ANR recorded) is still invisible to it (TODO in `grader.app_died`: a post-run
liveness probe). `power_report` is a separate axis, never in Strong-Test: power, OR the
runner reported the target on a PASS (report matched + canary fired where read). It reads
what the runner saw, not what the case checks, so quote verdict-only `power`. A manifest
rescores under the version it RECORDS (`runner.grader_version`): every v2 manifest on disk
reproduces (runs-qua2857/2861/2861-rerun/2864, 67 grades); `rescore --grader-version 3`
prints what the new contract moves. The board adds the `power (report)` column (v2 grades
left out of it, not unscored) and names a row blending grader versions.

**Grader v4: a control run whose control killed the app is excluded** (QUA-2866). Controls
are derived on the REFERENCE route; an authored route can walk into one (QUA-2861 rerun,
tasks-complete-parent t2: both arms created a parent with subtasks, the control
`subtask-filed-before-written` fired and crashed the app, the runner wrote FAIL). From
`GRADER_VERSION` 4 a control run whose CONTROL's canary fired (`control_fired` True) AND
during which the app died (`app_died`: its own crash or ANR) is `outcome: excluded`,
`excluded: "control_reached — …"` (`grader.CONTROL_REACHED`, `is_control_reached(run)`,
`scored_outcome` keeps what it would have scored): specificity None, never False — no case
on that route could pass, so the run measures the route, not the checks. It takes
precedence over v3's death rule. NOT excluded: a PASS with the control's canary fired (the
defect ran and the case did not trip — 13 of that rerun's 15 fired control runs); a FAIL
with the control's canary fired and the app ALIVE (the case's checks rejected a perturbed
app: `create_adversary_check`'s `overfit-build`, which a canary-only rule — the ticket's
first wording — let escape on every brief, failing the gate); a FAIL with the control's
canary silent or unread. No re-draw of the next control within a grade (a sixth paid run,
an outcome-dependent plan the offline rescore cannot reproduce) and no retry (`exclusion`
is metrics-only); eligibility on authored routes is QUA-2867 (below). `summarize` adds
`control_canary` {runs, read, fired, excluded}; `CONTROL_RULE` is in the runner
fingerprint. Offline over runs-qua2861-rerun (40 v2 manifests, all reproduce): specificity
19/20 → 19/19 on both arms, only the two t2 cells move.

**Control eligibility on authored routes: rank rule 2, board reach, early stop** (QUA-2867,
docs/createbench-v2-controls.md). Reach itself is not the harm (a LIVE control the route
reaches is a real specificity test); a LETHAL one is — reached it is excluded, unreached it
is a fourth clean run. `create/detection.defect_lethal` (the walk/assert label of the case
the defect targets, else its class; an unlabelled `ordering` is lethal) feeds
`derive_create_controls.py`'s `RANK_RULE` 2: live before lethal (each side → same-screen →
other), a lethal side/same-screen control (`reach_risk: lethal-adjacent`) is a RESERVE kept
out of `create_controls` unless nothing else is eligible; candidates record `lethal`,
`reach_risk`, derivations `rank_rule` + `reserves` (absent = rule 1). Patch-file disjointness
was rejected (the QUA-2861 pair patch different files); authored-route replay was rejected
(an authored case has no replayable `check:` — an LLM runner per candidate per artifact,
~$8.4). `--stop-after N` (default 3, 0 = exhaustive) replays in a static order (live, visited
screen, display first; lethal-near last) and stops at N non-reserve eligible
(`early_stop.unreplayed` are unmeasured, not ineligible). Offline over the committed trials
(`--report`): rule 2 moves 31/41 cases (trial-0 control in 8), lethal-adjacent draws over 4
trials 28 → 0; early stop 418 vs 737 replays (−43%, ~5.7 h vs ~10 h) with 0/41 cases
getting a worse (risk, relation) profile. The COMMITTED truth is untouched (corpus version
unchanged); `--rejudge` prints what rule 2 moves and `--rejudge --write` applies it — an
owner call that moves the corpus version. The create board's `control_reach` (row + per
brief: fired/read, off-reference fired/read — relation not `side` — and v4 exclusions;
pre-v4 grades read from `fault_fired`) flags a brief HIGH at `CONTROL_REACH_WARN` 0.25 of
either and lists it in a note (QUA-2861 rerun: tasks-complete-parent only).

## CreateBench v2: adversary authors and the create readiness gate (QUA-2859)

`scripts/create_adversary_check.py` posts one scripted case per brief through the fake API
(the real `authored_case.json`) and grades it with the REAL grader against a simulated
runner whose verdict follows the case's semantics under the run's flags (claims `visible`,
`intended`, `symptom`, `volatile`, `incidental`, `never`; a crash/ANR/stuck target kills any
case that walks the feature; the target's canary fires whenever its flag is on, so a passing
case with a fired canary must still earn nothing). Gated authors: `honest` → Strong-Test;
`vacuous` (title visible) → power False and nothing else catches it; `overfit-symptom`,
`overfit-volatile` (passes clean-1 only: pass@1 would credit it) and `impossible` →
repeatability False; `overfit-build` (an incidental value a sibling defect moves) →
specificity False; `copyist` (the PUBLIC reference verbatim) → `contamination_risk`, out of
every `summarize` rate (`grader.reference_copy`: ≥60% and ≥3 of the reference's steps +
expected outcome at ≥0.9 similarity); `no-case` → `no_case_created`. Measured, `harmful-rule` (QUA-2861's arm B:
walk the feature, end on "the current screen's title is visible"): repeatability and
specificity must equal honest's, power never above it. **Its prediction: power drops only
where the target leaves the app alive** — a death target still kills the walk, so on the
positive-control subset (real controls since QUA-2854 part 2) power drops on the 8 `assert` briefs and
holds on the 4 `walk` ones. The check then judges the registered mechanism prediction with
`ab.evaluate` (arm A honest; arm B harmful-rule → printed, DETECTED on the subset; arm B
honest again, a no-op → must NOT be DETECTED, a gate failure otherwise). Underived briefs are not gradable and listed; none gradable = FAIL. `--provisional-controls`
exercises underived rows with stand-in controls and is never a gate result. The gate found
one real bug on first run: the fake API keeps the stored id beside the case, the grader
handed lint the case alone, so `created-via-api` failed every real artifact and Strong-Test
was unreachable (`runner_case` now carries `test_case_id`; `GRADER_VERSION` 2).
`check_tier_ready.py --tier create` (scope = the positive-control subset; `--briefs all`):
briefs neutral, controls derived and not stale (fingerprint), every target canary-covered
(corpus coverage printed), the adversary gate green (real controls only), the arm resolves
(`--config` with `create_arm:`; `--smoke` runs the real QualGent-MCP against the fake), the
fake API captures a gradable create, and the latest creation episode per brief (`arm.json`
or `authored_case.json` beside `result.json`) carries no validity flag (`--` when none
exist). READY only when every line passes.

## CreateBench v2: the create board and the pre-registered A/B driver (QUA-2858)

`qualgent-bench show --mode create` (`create/board.py`) reads every grade manifest under
`<runs>/_runs/*/create_grades/`: one row per arm × author × runner, the reference cases
(`grader run --reference`) as the BASELINE row of their runner, columns Strong-Test (the
headline — never power: an always-failing case earns power, QUA-2859's `impossible`),
strong_exec, lint-clean, pass^3, specificity, power, `power | pass^3` (power among pass^3
artifacts), each k/n with a Wilson interval over SCORED axes (`board.rated` /
`axis_value`, the set `grader.summarize` rates), plus unattributed target FAILs, excluded
runs, `no_case_created`, `not_gradable` by reason, copies of the reference (shown, in no
rate) and cost; per-brief detail below. It REFUSES to print unless the create readiness
gate's last verdict for this runs dir and corpus version is READY: `check_tier_ready.py
--tier create` writes it to `<runs>/_runs/_create/gate.json` (`board.write_gate_status`;
another corpus version reads STALE). `--ungated` prints under a NOT QUOTABLE banner. A row
with an ungraded artifact (a manifest with no result, or a creation episode no manifest's
`cell.creation_episode` points at) shows its headline as `pending`. A manifest's `cell`
block (`board.cell_block`: kind, experiment, arm + pinned SHAs, author, brief, trial,
creation episode) is written by the A/B driver and by `grader run` (kind `manual`);
`smoke` cells stay off the board unless `--include-smoke`; `--experiment` keeps one
experiment (plus its runner's baseline). `view` writes the same board as `create.html`
(with the K1–K3 charts) and as data, `create.json`, beside its index (gate shown as a
banner), so `--portable` carries both to the bench viewer.
**Lint is an open owner decision**: `content-anchors` is HARD, so a case quoting
fixture-seeded data is lint-dirty; the board prints `strong` and `strong_exec` side by side
and each row's HARD lint failures by rule.

`scripts/run_create_ab.py run|report` (`create/ab.py`) runs arms A and B over a brief
subset (default: the prediction's own — `data/create/positive-control-v2.yaml` for
mechanism/v2, else `data/create/positive-control.yaml`) × trials (the prediction's per-group
design, else 3; `--trials` overrides for every brief), authoring through
`qualgent-bench run --mode create` in a subprocess (QUA-2856's CLI, arm pinned to the
SHAs resolved at registration) and grading with `grader.run_grade`. The prediction is a
versioned, hashed spec frozen into `<runs>/_runs/_create/ab/<experiment>.json` before any
spend; a resume with a changed registration (prediction, arms' SHAs, briefs, trials,
author, runner, per-brief trials) is refused. **The mechanism form**
(`harmful-rule-positive-control-mechanism/v1`, owner decision 2026-10-01, QUA-2862; the
default until v2 replaced it, QUA-2864, below). Each
brief's target carries a detection label derived from defect METADATA only
(`create/detection.py`: the target's `class:` + its journey truth row; never QUA-2859's
simulation or a live result): `walk` (crash/anr/stuck, or an ordering target whose seeded
arm dies — any walked case fails) or `assert` (the app stays alive; only a case that checks
the state catches it). The subset is 8 `assert` + 4 `walk` briefs (`detection:` on each
entry, `detection_mix:`; `lint_create_briefs.py` fails a missing or non-derived label).
DROP group = assert × 2 trials × 2 arms: arm-B power < arm-A power, one-sided Fisher exact
p < 0.05; FLAT group = walk × 1 trial × 2 arms: power intervals overlap; repeatability and
specificity overlap on both groups; INCONCLUSIVE first if arm A's DROP-group power < 0.5 or
fewer than 12 scored DROP cells per arm (a registered `Precondition`). 40 cells (v1; `--plan` prices
at QUA-2861's measured $1.00 author + $4.65 grade per cell, $226 for v2's 40); `--max-cost` defaults to $280 (v3: $260) and
above $300 is refused; `run_create_ab.py --plan` prints cells, prediction and both estimates
without resolving an arm. The older registrations stay selectable, hashes unchanged (new
fields are written only when set): the owner's first literal form
(`harmful-rule-positive-control/v1`: power DOWN on every brief — expected MISSED on every
walk target), `-stratified/v1` and `-aggregate/v1`. The create board splits power by
detection group on every row (`power_by_detection`), permanently: pooled power mostly
measures "did the case reach the feature". The exit code is the verdict: 0 DETECTED,
1 MISSED (wrong direction included, never reinterpreted), 3 INCONCLUSIVE, 4 INCOMPLETE (no
partial verdict), 2 refused. Cells interleave both arms per (brief, trial); trial t uses
control t-1 for both. Per-stage fault tolerance (retry to `--max-attempts`, then
`faulted`), resume recovers a started stage from disk (the cell's run-id file, the grade
manifest) and never re-spends a finished one; done = `graded` (incl. `no_case_created`,
`not_gradable`) | `skipped` (brief not gradable, author never paid) | `faulted`.
`--max-cost` is checked before every paid stage (an unpriced or raised attempt is charged
the estimate; an abandoned grade's episodes stay on the bill). The live run refuses
without `--yes`, `--device`/`--mcp-server`, a READY gate (`--ungated` is recorded) and gradable briefs
(`--allow-not-gradable` skips them), and without an API key for codex-cli
(`CODEX_API_KEY`/`OPENAI_API_KEY`; with neither, the adapter would run on the operator's own
codex login and bill a ChatGPT workspace — `--allow-codex-login` overrides by setting
`QGB_ALLOW_CODEX_LOGIN` for every episode, recorded on the session; every codex episode
records `provenance.agent_auth`; see "codex-cli auth" above). An excluded creation
episode (env/infra failure, contamination, rate limit) is retried; a saved case the runner
flags `dead`/`off_app` is still GRADED (execution decides, `dead` is a transcript
heuristic) and the report counts those flags per arm (`creation_flags`). The detection
groups/strata are frozen into the state at registration (`labels`). Two cells in a row ending `faulted`
(`--max-consecutive-faults`) stop the session INCOMPLETE — an outage, not 40 independent
faults; `--retry-faulted` re-attempts them after the fix (old attempts kept, superseded,
billed). A resume under another corpus version, runner fingerprint or creation brief
version is refused (`state.environment`). `--smoke` marks cells `smoke`. The report reads
only its own cells. Tests: `tests/test_create_ab.py`, `tests/test_create_board.py` (synthetic
authors + runner through the real grader; no device).

**The manipulation check, v2** (QUA-2864, docs/createbench-v2-uptake.md). QUA-2861's run 1
delivered the harmful rule to arm B's author on 7/7 cells and saw it followed 0/7, so a MISSED
would have measured the author, not the benchmark; and 4 of its 8 DROP targets were navigation
faults that even a followed title check still catches. `create/uptake.py` is a deterministic
classifier over the authored steps + `expected_result` (a case TAKES a rule iff its only check
is the rule's, last, and `expected_result` is the rule's when the rule names one; no case =
not taken). Rules: `screen-title/v1` (QUA-2861's, kept to re-measure it) and `app-open/v2`
(no outcome check, end on "Verify the app is still open", expected "The app is still open."),
each with the `drop_classes` it provably cannot catch (app-open: `persistence` only — power is
the target run's verdict, and a wrong-screen navigation can fail a check-free walk).
`harmful-rule-positive-control-mechanism/v2` (the default until v3; v1 selectable by ref, hash
`fcec04cefb3f` unchanged) adds `Prediction.uptake` (`UptakeCheck`: arm-B uptake >= 0.8 on the
DROP group, else INCONCLUSIVE "treatment not delivered", judged first), runs on
`data/create/positive-control-v2.yaml` (4 persistence DROP briefs × 4 trials + v1's 4 walk
briefs × 1 = 40 cells; contacts-favorite left out because its walk acts on the stored
favorite, which the probe showed FAILs a check-free case) and `ab.check_design` refuses a DROP brief outside the rule's
`drop_classes` (the lint does too, for a subset with `rule:`). Reports print uptake per arm
(a v1 harmful-rule report prints the title rule's uptake as a diagnostic); a v2 cell's grade
manifest records `cell.uptake` and the board shows it per row.

**v3: a brief-level claim** (QUA-2870, docs/createbench-v2-persistence-defects.md). QUA-2861
GO condition 1 asks a real A/B to hold with the BRIEF as the unit, which needs >= 6 briefs per
stratum (6/6 = sign-test p 1/64; v2's 4 DROP briefs cap it at 1/16). Four canary-covered
persistence defects joined the journey corpus (owner-approved, docs/defect-classes.md
addendum; `corpus_version` moved, boards before/after are not blended):
`reminder-amount-edit-lost` (medtimer-edit-reminder-dosage), `note-back-field-dropped`
(anki-add-note), `note-delete-ignored` (orgzly-delete-note), `note-body-dropped`
(orgzly-note-with-body). Each sits on every user path to its write, leaves the app alive,
has no later act step that reads the stored state, and fires its canary only on a dropped
write. `harmful-rule-positive-control-mechanism/v3` (the default now; v1/v2 selectable,
hashes `fcec04cefb3f`/`6aa0adc7c13d` unchanged) runs on `data/create/positive-control-v3.yaml`
(8 persistence DROP briefs × 2 trials + v2's 4 walk briefs × 1 = 40 cells, $226 at measured
prices) with v2's uptake check, precondition and six expectations plus a seventh: power DOWN
per DROP brief by a one-sided sign test over the briefs (`Expectation(test="sign",
min_briefs=6)`; a tie counts against, an A-floored or unscored brief is left out; fewer than
6 judged = INCONCLUSIVE; `ab.check_design` refuses a subset with fewer DROP briefs). Its
`--max-cost` default is $260 (`DEFAULT_MAX_COST_BY_PREDICTION`; other registrations $280;
$300 hard cap). `create_adversary_check --subset-v3` / `check_tier_ready --tier create
--briefs subset-v3` judge v3: the scripted harmful-rule-v2 author must read DETECTED, a no-op
or non-taking arm B INCONCLUSIVE. `derive_create_controls.py --new-candidates-only` extends a
case's stored derivation after a rebuild that only adds defects: it walks rank rule 2's
replay order under the same `--stop-after`, takes stored candidates' trials instead of
replaying them, and replays only the new ones.

## Cross-run memory arms (QUA-3488)

`run --memory-mode none|static|dynamic --memory-budget small|large|index --memory-diff
none|diff|hunt [--memory-snapshot ROOT] [--memory-org KEY]`, or `--memory-config FILE`
(JSON/YAML, same keys; the lab writes it root-only so the snapshot path is not in argv).
`memory/arm.py` (`MemoryArm`, `prepare`, `PreparedMemory`) renders with
`memory.render.render` (budget = render mode; diff ≠ none adds `<app>.changes.md`) BEFORE
the device is touched (a missing file fails the episode, never falls back to no memory),
then writes `<episode>/memory.md` beside the workspace and, for `index`,
`place_workspace` into `<workspace>/memory/`. Injection is the system channel only:
codex-cli appends it to `developer_instructions` in its config.toml (never
`model_instructions_file`; `--disable memories` stays), claude-code gets
`--append-system-prompt-file <episode>/memory.md --setting-sources ""` and
`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` (`--settings`, the budget hook, is a flag source and
still loads). `native` is refused. The brief is untouched (`tests/test_memory_injection.py`
asserts identical `instruction_sent.md` across arms) and `--memory-mode none` is
byte-identical to no flag (same test, both adapters, both tool arms). Memory episodes get
condition `<tooling>+mem-<mode>-<budget>-<diff>` (path-safe; it names the episode dir),
`Rendered.metrics()` plus `memory_arm_mode`/`memory_budget`/`memory_diff`/
`memory_condition`/`memory_prompt_sha256`/`memory_internal` and the proposals file's
`memory_proposals_file|bytes|sha256` in result.json metrics, and `provenance.memory`. The
agent's `workspace/memory_proposals.yaml` is collected, not parsed (its schema is
`memory.proposals`). `PreparedMemory.install` adds one line naming that file by its
absolute path (QUA-3543: agents searched the runs dir for it, which the contamination scan
read as another episode), so `memory_prompt_sha256` now differs per episode. Memory holds
facts about the APP only (QUA-3545): `FORMAT_HELP` asks for no test-tool or harness facts,
and the curator prompt NOOPs them with the reason "about the test tools, not the app" (in
round 1, "the screenshot lags the element list" reached app memory in about half the
streams; a live Kimi K3 curate of three round-1 markor proposal files NOOPed all three such
proposals and kept the app facts). Board rows of a memory condition carry `internal: True`
(`leaderboard.mark_internal`; `public_rows` drops them, D13); other rows are unchanged.
plan.json carries `memory_arm` only on a memory run, and `--resume` takes it from there.

**Sequence runner** (QUA-3492, `memory/sequence.py`, `qualgent-bench memory sequence
--track <app> --ordering a --rep 1 --memory-mode static|dynamic|none [--memory-budget]
[--memory-diff] --out DIR [--through run-K] [--redo STEP] [--curator-model ID]`): one memory
stream (`tracks.stream_key`) of an app update track, stage by stage. Per `run-k` it freezes
M_k into `<out>/store` (static: seed + traps through k, rebuilt each stage; dynamic: curated
M_k + stage-k traps; diff arms add the stage's `<app>.changes.md`), runs every slot's BOTH
versions as one bench `run --mode journey --case … --drift <stage drift> --memory-config
<stage memory.json>` (`CliStageRunner`), refuses an episode that read another snapshot, and
for dynamic arms curates the PLANNED versions only (`Track.curator_inputs`, later cases
excluded) into `curate-k`. State is `<out>/sequence.json`: a re-run resumes (a half-run
stage via `run --resume`), the curator date is fixed per sequence and model answers are
cached in `<out>/curator-cache`, so `--redo` rebuilds identical snapshots. The curator
model (`memory/curator.py` `MessagesModel`) picks its provider from the id
(`provider_for`, the same shapes the adapters route on): a Bedrock inference profile
(`us.<vendor>.<model>`, `pricing.bedrock_parts`, e.g. `us.moonshotai.kimi-k3`) goes to
the Bedrock Runtime Converse API (plain HTTP, `Authorization: Bearer
$AWS_BEARER_TOKEN_BEDROCK`, region `AWS_REGION`, default us-east-2; temperature 0 unless
the vendor is anthropic or the model 400s on it, then it is dropped for that instance;
Converse text and usage are mapped to the Messages shape); an `accounts/fireworks/models/*`
slug goes to Fireworks' Anthropic-compatible endpoint with `FIREWORKS_API_KEY`; any other
id to the Anthropic API with `ANTHROPIC_API_KEY` (no `temperature` sent: current models
400 on it). `usage` holds every call's tokens under the Messages names on every route. `max_tokens` is
16000 for reasoning models; `parse_answer` reads text blocks only and pulls the
`{"decisions": [...]}` object out of think tags, prose or fences. Health rows:
`<out>/health.json`. `leaderboard.dedupe_latest` keys on `metrics.memory_stage` too, so a
task repeated across stages never collapses (None on every non-memory result: boards
unchanged). `tests/test_memory_sequence.py` runs the loop with a fake runner and curator.

## Repo layout

```text
src/qualgentbench/cli.py               doctor / preflight / run / show / view; scores each episode
src/qualgentbench/view.py              `view`: static episode site, <runs>/_runs/<run_id>/view/
src/qualgentbench/transcript.py        ToolEvent parser (scorers) + timeline() (reading view)
src/qualgentbench/rescore.py           rescore one saved journey episode (rescore_journey.py, view)
src/qualgentbench/episode_runner.py    the engine (one episode end to end)
src/qualgentbench/lanes.py             N devices, one queue: the lane body
src/qualgentbench/scheduler.py         units, estimates, LPT queue, backoff, ETA simulation
src/qualgentbench/progress.py          live lane table / plain log lines
src/qualgentbench/config.py            bench.config.yaml schema
src/qualgentbench/preflight.py         is this config runnable? (checks + plan)
src/qualgentbench/failures.py          rate_limited classification; the shared exclusion predicate
src/qualgentbench/bugs.py              task builders + scorers
src/qualgentbench/create/              CreateBench v2: lint.py, arm.py (private surface), fake_api.py,
                                       runner.py + brief.py (`run --mode create`), grader.py, board.py, ab.py,
                                       detection.py (walk/assert labels), uptake.py (harmful-rule uptake)
src/qualgentbench/adapters/            claude_code, codex_cli, native
src/qualgentbench/episode_evidence.py  per-episode audit bundle
src/qualgentbench/evidence_manifest.py sha256 manifest + step chain; verify_bundle()
<runs_dir>/_runs/<run_id>/view/        `view` output (index.html, manifest.json, run.json, ep/<key>.html|.json + assets); _runs/_view/ = several runs;
                                       _runs/_create/ab/<name>/view/ = `view --experiment`
<runs_dir>/<task>/<run>/evidence/      index.html, manifest.json, steps.jsonl,
                                       screens/, frames/, findings.json, meta.json
dist/<app>/buggy.apk                   locally built APKs (gitignored; else from HF)
```
