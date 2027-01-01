# Adding an app (and its seeded defects) to the benchmark

One YAML in `src/qualgentbench/data/benchmarks/` **is** the registration — there is no
other registry. `bugs.load_apps()` globs that directory, so dropping the file in makes
the app runnable. Everything else in this guide is about making it *scoreable*: built,
seeded, measured, and gate-green.

## What you need before starting

- The app must be **open-source Android** and build a **debuggable** APK
  (`assembleDebug`). This is not a style preference: flag writing, the app-data
  snapshot/restore that makes replay deterministic, and the `db:` oracle all go
  through `adb shell run-as <package>`, which only works on debuggable builds.
  A release-signed app cannot be verified.
- A source checkout location: `build_app.py` clones/expects the app's repo as a
  **sibling of this repo's parent** (`REPOS = parents[2]` of the script — the
  `QualGent-Repos/`-style directory that contains this checkout). `build.dir` in the
  spec names that sibling directory.
- An emulator or device on `adb` for `derive_truth.py` and the gates.
- **A toolchain that matches the app's pinned `build.ref`, not the newest one.**
  See the next section — `build_app.py --check-toolchain <app>` answers it in a
  few seconds and names whatever is missing.

## 0. Check the toolchain first

Every app is pinned to a release tag (`build.ref`), so its toolchain floor is whatever
that release needed. A missing SDK platform surfaces ~90 seconds into Gradle as
`Failed to find Platform SDK with path: platforms;android-NN`, and a too-old JDK
surfaces as an unrelated toolchain-provisioning error — neither names the app, and
both cost a full build cycle to discover. Ask first:

```bash
uv run python scripts/build_app.py medtimer --check-toolchain
#   toolchain ok: JDK 21 (need 21+), platform android-37.0 (need compileSdk 37), SDK …
```

It clones/checks out `build.ref`, then checks two things and exits:

| what | where the requirement comes from |
| --- | --- |
| SDK platform for `compileSdk` | `build.compile_sdk` in the spec, else read out of the checkout's `app/build.gradle[.kts]` (a `libs.versions.*` reference is resolved through `gradle/libs.versions.toml`) |
| JDK major version | `build.jdk` in the spec, else the highest `JavaVersion.VERSION_n` / `JavaLanguageVersion.of(n)` the build asks for, else 17 |

Declaring both in the spec is preferred — a clean machine then learns what it needs
without cloning a 300 MB repo first:

```yaml
build:
  ref: "v1.25.2"
  compile_sdk: 37     # app/build.gradle.kts compileSdk
  jdk: 21             # app/build.gradle.kts JavaVersion.VERSION_21
```

The SDK root is `ANDROID_SDK_ROOT`, then `ANDROID_HOME`, then `~/Library/Android/sdk`
— the same resolution `build_app.py` writes into the app's `local.properties`, so the
check and the build can never disagree about which SDK they mean. A missing platform
is reported with the command that installs it:

```
medtimer needs Android SDK platform 37 (compileSdk 37 at ref v1.25.2); it is not installed.
  SDK root  = /Users/you/Library/Android/sdk   (override with ANDROID_SDK_ROOT)
  installed = android-34, android-36
  install it:
    …/cmdline-tools/latest/bin/sdkmanager 'platforms;android-37.0' 'build-tools;37.0.0'
```

Two things that make this less obvious than it looks:

* **Google ships API 37 as `platforms/android-37.0`**, a dotted directory, while the
  build file asks for `37`. The check accepts a dotted suffix; an exact-name test
  would report an installed platform as missing. Run
  `sdkmanager --list | grep 'platforms;android-37'` before guessing a package name —
  the same API can exist only under `-beta` for a while.
* **Never lower an app's `compileSdk` or Java level to fit the machine.** The APK
  under test has to be the one the pinned release produces.

The two journey apps rebuilt on 2026-09-15 needed: `medtimer` → platform 37 + JDK 21
(`platforms;android-37.0` and `build-tools;37.0.0` were installed for it);
`fossify-calendar` → platform 36 + JDK 17, both already present. JDK 21 came from
Android Studio's bundled JBR, which is what `build_app.py` falls back to when
`JAVA_HOME` is unset.

## 1. Write the spec

Copy the closest existing spec (`birday.yaml` is the smallest complete one;
`markor.yaml` shows `device_setup`/`shared_storage`). Keep the filename equal to
`app.id` — `load_apps()` doesn't care, but `build_app.py <app_id>` and
`derive_truth.py <app_id>` look the file up by name.

**Line 1 must be the contamination canary comment** — copy it verbatim from any spec.
If that token ever appears in an agent's tool results, the episode is voided; it is
how reading the answer key is detected.

The blocks, in the order you'll fill them in:

```yaml
app:
  id: myapp
  name: MyApp
  package: com.example.myapp.debug   # the DEBUG package
  platform: android
  difficulty: medium                 # easy|medium|hard — this IS the tier
build:
  repo: https://github.com/you/myapp
  dir: MyApp                         # sibling checkout dir
  ref: "v1.2.3"                      # a release TAG, never a branch
  gradle_task: ":app:assembleDebug"
  apk_glob: "app/build/outputs/apk/debug/*.apk"
flags:
  file: app/src/main/java/com/example/myapp/QgbFlags.kt   # generated shim
  package: com.example.myapp         # .kt → Kotlin shim, .java → Java shim
```

**`bugs:`** — each defect is a source patch with a unique anchor:

```yaml
bugs:
  - id: save-drops-note
    title: Saving a new note silently discards it
    patch:                    # or patches: [...] for multi-site defects
      file: app/src/main/java/.../NoteRepo.kt
      find: |-
        repo.insert(note)
      replace: |-
        // BUG(save-drops-note): the new note is never inserted.
        if (!com.example.myapp.QgbFlags.on("save-drops-note")) repo.insert(note)
```

Rules `build_app.py` enforces: the `find` block must match **exactly once**
(ambiguous anchors are refused — extend `find` upward until unique; catima once
silently broke a control this way), every bug id must have a matching `tasks[]`
entry, and the `// BUG(...)` comments are stripped from any emitted source. Gate each
patch on `QgbFlags.on("<id>")` so the same APK serves as clean and seeded builds.

**`exploration:`** — the hunt-mode task:

```yaml
exploration:
  id: explore-myapp
  step_budget: 90              # required; derive with scripts/derive_budgets.py
  title: "Release sign-off — MyApp"
  features:
    - id: save_note
      state: broken            # ok | broken | collateral — will be RE-DERIVED
      bug_id: save-drops-note
      probe: [save, note]      # device-evidence keywords — MUST NOT be empty
      check:                   # how to exercise the area, never whether it works
        steps: [launch, {tap: "New"}, {type: "QA probe"}, {tap: "Save"}, relaunch]
        expect: {present: "QA probe"}
  instruction: |
    ...a NEUTRAL release-sign-off brief...
```

Two things bite here:
- The brief and title are scanned for biasing language (`bug`, `broken`, `find as
  many`, `relaunch`, ...). `check_tier_ready` fails on any hit — describe what each
  area *should do*, never hint that something is wrong.
- Empty `probe:` lists make `adversary_check` unpassable: the honest synthetic agent
  is distinguished from a guesser only by probe keywords appearing in device output.

`check:` steps use the same grammar agents report in: `launch`, `relaunch`, `wait`,
`tap:`, `long_press:`, `type:` (sets the field), `append:` (keystrokes),
`press: back|home|enter`, `swipe: up|down|left|right`,
`rotate: landscape|portrait` (a configuration change — the activity is recreated,
so state the app did not save is gone) — plus one harness-only qualifier agents
cannot write: `row:` beside a `tap:`/`long_press:` (`{tap: Reminded, row: "Ibuprofen
(4)"}`) keeps only the matches whose own bounds, where the tap lands, share a horizontal
band with an element labelled exactly that, for a control whose own label repeats on
every list row (a per-row status icon); no such row is an unresolved anchor, never a tap
elsewhere.
Without it identical labels are resolved by layout (smallest container, then
document order), which is how a route can start answering a different row when the
list's order changes (QUA-2735); `expect` is
`present:`/`absent:` (whole-token match) or one of the harness-only forms —
enforced: only the spec parser (`truth.py`) may use them, an agent submission
writing one gets a parse error and no replay —
`{db: <file>, query: <sql>, equals: <value>}` and
`{file: <device path>, name: <entry>}` / `{file: <path>, contains: <text>}` (add
`absent: true` to prove a delete). `file` reads shared storage directly and falls
back to `run-as` for sandbox paths such as `shared_prefs/Prefs.xml` — the oracle for
file-backed apps (fossify-gallery's `.nomedia` marker, a renamed photo, a pref key).
`{content: <uri>, contains: <text>}` / `{content: <uri>, equals: <row count>}` (optional
`where:`, `absent: true`) queries a ContentProvider via `content query` — the oracle for
state the app keeps OUTSIDE its sandbox, which `pm clear` does not reset (fossify-contacts
reads `content://com.android.contacts/{contacts,data,groups}` and wipes them in
`device_setup`).

**`tasks:`** — one guided task per bug (`bug_id`, `tier: L1..L4` for recall weight,
`instruction`, `flow_steps`, `step_budget`). Copy a neighbour and adjust; `build_app.py`
refuses a bug without a task. A journey-only bug (no exploration feature) still gets its
task for that check, but guided mode never plans it: guided installs the hunt build,
which does not carry the patch (`bugs.guided_tasks`).

**Hidden areas.** A feature with `hidden: true` is derived, gated and scored like any
other but the brief must NOT name it — it is a defect the agent has to *notice* (a wrong
count, a misspelled label, a miscomputed summary). Give the brief one generic sentence
("also report anything else on screen that looks incorrect, under an area name starting
with `other`"); a finding named `other…` is mapped onto the single hidden feature whose
every `probe:` keyword appears in the finding's own words (`bugs.hidden_resolver`). Keep
hidden probes specific for that reason — and never use a word the defect itself
misspells (a "Mark as Unread" typo was reported as "Mark as Unraed", so a probe of
`unread` could not match; `mark` alone did). Hidden defects must still be flag-gated in
CODE (a resource-only typo would break the clean build too). The harness withholds
hidden ids from every generated part of the brief (the `RESULT:` template once listed
them and an agent simply reported them by id); keep them out of the spec's own
`instruction:` too.

**Optional blocks:** `setup:` (patches applied to BOTH builds — sample-data seeding,
not defects), `device_setup:` (`push:`/`shell:` staging for media apps, re-run at
every replay reset; a `shell:` step that exits non-zero or prints `run-as: exec
failed` / `not found` / `No such file` / `Error:` / `sqlite3:` fails the staging —
the episode is recorded `staging_failed` and excluded as `env_failure`, never scored;
`sql:` seeds rows INTO an app's SQLite database from the HOST, because Google Play
images ship no on-device `sqlite3` and a `run-as … sqlite3` shell step there fails
silently: `[{package: <bundle id>, db: <name>, statements: "<sql>" | [<sql>, …] |
file: <repo-relative .sql>}]`, with `db:` named exactly as a `db:` oracle names it
(a file under the app's `databases/`, or an absolute shell-readable path). The app is
force-stopped, the file and its `-wal` are pulled with `run-as cat`, the statements
run in ONE transaction with `localtime` meaning the device's pinned zone, the
checkpointed file is written back through `run-as … cat >` with the stale `-wal`/`-shm`
removed, and the result is pulled again and must be byte-identical and pass
`integrity_check`. It runs AFTER `shell:`, so a fixture may launch the app once to
create the database it then rewrites (easynotes); `emu:` for emulator-console commands such as `sms send …`, the
only way to deliver an SMS; `root: true` to `adb root` first, needed to purge SYSTEM
providers such as the telephony store — never `pm clear` a system provider; a Google
Play image cannot `adb root`, so such a spec is not runnable there. Only when a step
needs it. A fixture without it runs as the shell user even if something left adbd root,
and the device is unrooted again after EVERY `device_setup`, so a fixture's root never
reaches the agent. Root or not, a fixture must never CREATE an app's `Android/data|obb`
tree (`mkdir`, a `push:` dest there): the tree belongs to whoever makes it and the app
can only use its own, so it fails on a device where the app never ran. Clear it, launch
the app once so it creates its own tree, force-stop it, then write onto the files it
made (AnkiDroid's fixture, QUA-2743; `tests/test_device_setup_root.py` lints and plays
it)), `shared_storage:` (list of `/sdcard/...` dirs the app keeps user
content in — wiped per episode, snapshot/restored per replay pass; set
`restore_shared: false` only if re-extracting retriggers MediaStore indexing),
`apk:` (see step 4).

## 2. Build and smoke-test

```bash
uv run python scripts/build_app.py myapp            # dist/myapp/{clean,buggy}.apk
uv run python scripts/build_app.py myapp --smoke emulator-5554
```

The checkout is restored afterwards — patches never persist in the app's tree.

### An app whose source is in this repository

`build.source: apps/<name>` replaces `repo`, `dir` and `ref` for an app that we wrote
(cratewise, `docs/custom-app-cratewise.md`). Nothing is cloned or checked out. What differs:

- A defect is written in the app's own source, behind `QgbFlags.on("<id>")`, with
  `QgbFlags.fired("<id>")` on the path that faults. Its `bugs:` entry has an id and a title
  and no patch. `build_app.py` refuses an entry whose two calls are not in the source, and
  `tests/test_app_source.py` checks both directions.
- There is no separate clean build, so `--clean` is refused. The clean version is the same
  APK with a flags file that lists no defect.
- `QgbFlags.kt` is still generated for each build and removed again. Do not commit it.
- `build_app.py <app> --unit-test` runs the app's JVM tests. For cratewise they walk one
  route per defect with the flag off and on, with no device.
- A `bugs:` entry may still have a patch. A held-out spec outside the repository uses that to
  add its own defects to the public source.

## 3. Derive the truth — never assert it

```bash
adb -s emulator-5554 install -r -g dist/myapp/buggy.apk
uv run python scripts/derive_truth.py myapp --device emulator-5554 --repeat 3
```

This runs every `check:` against the clean flags and the seeded flags and reports
what actually differs: `broken`, `ok`, `upstream` (broken both ways — not your
defect), `INVERTED` (your seeding *fixes* it — unsafe), `undecidable`, plus UNSTABLE
checks under `--repeat`. Fix every DISAGREE by editing `state:` to match reality —
including `collateral` for areas your patch breaks incidentally (opencalc's parser
patch broke three; scoring them as controls charged agents for measuring reality).
Results also land in `src/qualgentbench/data/truth/<tier>-stability.json` (with
`--tier`), which is version-controlled evidence, not configuration.

### Journey cases: run the pre-derive check before any device time

A journey derive (`derive_journey.py`, minutes per case and more at `--repeat 3`) cannot
fix a text mistake in the test-case file, and three device-free gates catch those in
seconds. Run them together for the app you are authoring before every derive:

```bash
uv run python scripts/pre_derive_check.py --app myapp
```

It runs, in order, `lint_journey_cases.py --app myapp` (a witness or brief that carries a
defect marker, a case with no oracle, an unreplayable route step, a defect with no class,
a side bug with no reference), `lint_create_briefs.py --app myapp` (every `brief:` is
neutral) and `holdout.py verify` (no held-out id in the public tree; exits 0 with no
split configured), and stops at the first failure with that gate's exit code.
`--keep-going` runs all three. It works the same for an app in `QGB_HELDOUT_DIR`.

While a batch of apps is being authored against a plan, `corpus-report --quotas FILE`
(or `scripts/mix_report.py --quotas FILE`) prints each app's cases and declared defects
per class bucket against the quota file, and the totals. The file is a path you pass,
never one the repository ships (format in `src/qualgentbench/quotas.py`). Quotas for the
held-out split live outside the repository and are reported only with
`mix_report.py --root "$QGB_HELDOUT_DIR" --quotas <file>`; `corpus-report` refuses a quota
file that names a held-out app, and `mix_report.py` refuses a held-out quota file inside
the repository.

A case may carry `not_evidence:`, a list of patterns that must match a whole screen string.
`derive_journey.py` leaves matching strings out of the evidence of the row (`side` texts and
`unclaimed_diff`; `diff` keeps them). Use it for text that differs between the two builds and
identifies nothing: a clock time, a running counter, a hint or a label that the clean build
also shows, or the right value of a display defect. Without it, a report of something else
that quotes such a string is credited.

## 4. Serve the APK

Third parties resolve APKs in this order — pick whichever fits:
1. `QUALGENTBENCH_APK_MYAPP=/path/to/buggy.apk` (env var, per app id, uppercased)
2. a local `dist/myapp/buggy.apk` (what `build_app.py` produces; gitignored)
3. the spec's `apk:` block → HuggingFace dataset download, sha256-verified:
   ```yaml
   apk:
     repo: you/your-apps-dataset
     filename: medium/myapp-buggy.apk
     sha256: "..."
   ```
   The download comes from the dataset revision `src/qualgentbench/data/apk-pins.json`
   pins for that sha256 when there is one, else from the path's HEAD (see *Pins* below).

Two `apk:` blocks, not one. Hunt mode reads the **benchmark spec's**
(`src/qualgentbench/data/benchmarks/<app>.yaml`, published under the tier directory);
journey mode reads the **test-case file's**
(`src/qualgentbench/data/test-cases/<app>.yaml`, published under `journey/`). They are
different builds of different bug sets that happen to share a file name, so updating
one leaves the other arm on the old APK. Guided mode installs the hunt build as well, and
`--mode all` stages one build per app, so `run` and `preflight` refuse `--mode all` for an
app whose two blocks name different bytes.

### Publishing a rebuild

`fetch_seeded_apk` sha256-checks every download, so the file on HuggingFace and the
`apk:` block are one fact: uploading without updating the block, or updating the block
without uploading, breaks every fresh clone the same way. `scripts/publish_apk.py`
moves both, and is **dry-run by default**:

```bash
# look — prints local path, sha256, size, the remote path, and the YAML diff
uv run python scripts/publish_apk.py myapp --kind journey

# land the hash locally; review the diff and commit it WITH apk-pins.json, which now
# marks the new sha256 `unpublished`
uv run python scripts/publish_apk.py myapp --kind journey --write

# OWNER ACTION, once the rebuild has been re-derived (see below): uploads, then pins the
# commit the upload returned in apk-pins.json — commit that file straight away
HF_TOKEN=<write token> uv run python scripts/publish_apk.py myapp --kind journey \
    --write --upload --yes
```

`--kind journey` targets the test-case file and `journey/<app>-buggy.apk`; `--kind
hunt` (or the tier name — `--kind hard`, validated against `app.difficulty`) targets
the benchmark spec and `<tier>/<app>-buggy.apk`. `--upload` refuses to run without
`--write`, without `HF_TOKEN` in the environment and without `--yes`; a held-out app
(`apk: path:`) is refused outright, since its build is never published
(`docs/heldout.md`). The edit is a targeted line rewrite, not a YAML round-trip — the
comments in these files are the authoring record.

### Pins: every published build stays retrievable

Every upload OVERWRITES its path (`journey/<app>-buggy.apk`), and a download from the
path's HEAD serves only the newest build. A HuggingFace dataset is a git repository, so
the older builds are still in its history; `src/qualgentbench/data/apk-pins.json` records
which revision holds which sha256 (`src/qualgentbench/apk_pins.py`), and
`fetch_seeded_apk` downloads a pinned build from that revision. So a commit whose `apk:`
blocks are pinned stays reproducible after any later upload, and **an upload and the
merge that names its hash no longer have to land back to back** — for any build that is
pinned. The manifest is NOT a `corpus_version()` input (a pin is an address, not a
measurement), so recording one moves no board.

- `publish_apk.py --upload` writes the pin from the commit the upload returns, after
  `get_paths_info` confirms that revision serves exactly the uploaded sha256. It never
  writes a pin the Hub has not confirmed. Pins are never overwritten.
- `publish_apk.py --write` without `--upload` marks the new sha256 `unpublished` in the
  same file. `tests/test_apk_pins.py` is the guard: every committed `apk:` block must be
  pinned or marked, so a block cannot move silently. It is the machine-checkable form of
  the `NOT YET PUBLISHED` comments in the test-case files.
- `scripts/apk_pins.py check` runs the same guard and lists every block's state (no
  network); `check --remote` also confirms every pin against the Hub (read-only
  metadata calls). `scripts/apk_pins.py backfill [--write]` walks the dataset's history,
  read-only, and pins the oldest revision holding each sha256 of an app this checkout
  carries. It skips any other file, because a held-out app must never be named under
  `data/` (`holdout.py verify` scans the manifest).
- **Archival publish** — a superseded build some board was measured against, which no
  current block names: `publish_apk.py <app> --kind journey --archive --apk <file>
  --upload --yes` uploads it to `archive/<dir>/<app>-buggy-<sha256[:12]>.apk` (its own
  path, so it never displaces the live file) and pins it. It never touches an `apk:`
  block.
- **Reproducing an older commit** whose own code predates the manifest: fetch the exact
  build from a CURRENT checkout, which carries every pin ever recorded, and put it where
  the old checkout looks first:
  `uv run python scripts/apk_pins.py fetch <sha256 or 8+ hex prefix> --out
  <old checkout>/dist/<app>/buggy.apk`.
- **Never squash or rewrite the dataset's history** (`super_squash_history`, a force
  push). Every pin would dangle. `fetch_seeded_apk` then falls back to the path's HEAD,
  which serves only the newest build, and `check --remote` names each dangling pin.

**A rebuild is not byte-identical to the published APK, and that is not a bug.** A
debug APK is signed with the local `~/.android/debug.keystore` and carries build-tools
and AGP versions in its DEX and manifest, so the same source on another machine
produces a different file. Measured 2026-09-15, both apps rebuilt from their pinned
tags with identical patches:

| app | published sha256 / bytes | rebuilt sha256 / bytes |
| --- | --- | --- |
| `medtimer` (journey) | `b4db2348…` / 71 667 222 | `cf6479e7…` / 71 325 805 |
| `fossify-calendar` (journey) | `d97b0f8d…` / 32 753 155 | `d4b69d20…` / 32 714 470 |

**Take the hash from a CLEAN build.** A from-scratch build is reproducible here —
`medtimer` built twice gave `cf6479e7…` both times, and `fossify-calendar` gave
`d4b69d20…` (32 714 470 B) from an empty `app/build`, then `d4b69d20…` again from
another empty one. An *incremental* build of the same source does not: after one
`--demo-fired` build, the next plain `--buggy` build of `fossify-calendar` came out
169 KB larger (`02d51230…`, 32 883 648 B), because Kotlin's incremental compilation
keeps output a clean build never emits. Both APKs work — `fossify-calendar` derives 5/5 on
either — but only the clean build's hash is one a reviewer can reproduce, so
`rm -rf <app>/app/build` before the build whose hash you publish, and derive against
that same artifact.

So a rebuild is a **new corpus artifact**, not a reproduction of the old one, and the
`apk:` block may not move until the rebuild has earned it:

1. `derive_journey.py <app> --device <serial> --repeat 3` agrees on every case against
   the rebuilt APK (and `derive_truth.py` for the hunt build) — and against the SAME
   artifact you are about to upload, not a sibling build of the same source.

   **`derive_journey.py` installs nothing.** It drives whatever build is already on the
   device, so a rebuild you have not installed is derived as the OLD APK and the script
   cannot tell you so. That failure is silent and reads exactly like a defect that does
   not fire: on a newly seeded case both arms simply agree with the clean build, stably,
   for as many `--repeat` trials as you care to pay for (QUA-2710 lost a 6-pass run to
   it). Install first, and install the exact file you are about to hash:

   ```bash
   uv run python scripts/build_app.py <app> --buggy        # from an empty app/build
   # install dist/<app>/buggy.apk on the derive device, then:
   uv run python scripts/derive_journey.py <app> --device <serial> --repeat 3
   ```
   Measured 2026-09-15: `fossify-calendar` agrees 5/5 against its rebuild;
   `medtimer` agreed only 4/5, because `medtimer-review-aspirin`'s display marker
   `9:00 AM` (`reminder-time-display-shifted`) was absent from the screen diff on the
   rebuild while the published APK's derivation has it.

   **That was first written up as a difference between the two builds. It is not**
   (corrected by QUA-2710, which compared the artifacts instead of re-deriving them).
   The published APK `b4db2348…` and the clean rebuild `cf6479e7…` are the SAME CODE:
   26 of their 27 `classes*.dex` are byte-identical — including `classes11.dex`, which
   holds the patched `MedicineStringFormatter` — and the seeded path compiles to the
   same instructions at the same offsets in both (`QgbFlags.on` at `0x0094` →
   `add-int/lit8 +60` at `0x009e` → `ReminderTime.copy$default` → `toTimeString`). The
   only difference in the whole APK is `classes6.dex` (`:core:common`), whose sole
   change is the `QgbFlags.FIRED_DIR` + `fired()` shim QUA-2708 itself added;
   `QgbFlags.on()` and `load()` are byte-identical. A UI-path split cannot explain it
   either: that patch and `stock-left-display-low` are read by ONE call site
   (`MedicinesScreenViewModel.kt:62` and `:64`, building one `MedicineScreenItem`), so
   nothing can fire one and not the other.

   Two things to take from it. First, **`--repeat N` does not distinguish a build
   difference from a session-level condition** — it re-runs within one session, on one
   boot and one app-data snapshot, so "stable in 3/3 trials" only means stably absent
   *there*. Second, when a rebuild and a published APK disagree, **compare the
   artifacts before you theorise about the source**: `unzip '*.dex'` both and hash them
   pairwise; one `dexdump -d` diff settles in minutes what a day of re-deriving will
   not. What is actually open is a case-stability question about
   `medtimer-review-aspirin`, tracked as a `TODO(derive)` beside the patch in
   `data/benchmarks/medtimer.yaml` — not a blocker on MedTimer's `apk:` block, and not
   a reason to distrust a rebuild.
2. The owner uploads the file with `--write --upload --yes` and commits the pin it
   writes to `apk-pins.json`. Until that upload lands, the written hash points at bytes
   that are not on HuggingFace (the manifest says so: the sha256 is marked
   `unpublished`), and every fresh clone fails its sha256 check. Once the pin is
   committed, the build is retrievable from its revision whatever the path serves later,
   so later uploads and merges can land in any order. Only code that predates the
   manifest still reads the path's HEAD; for such a checkout, see *Reproducing an older
   commit* above.
3. The journey `apk:` block is inside `corpus.corpus_version()`, so every board
   measured against the old APK becomes a different measurement. Re-derive before
   quoting a number; do not blend boards across the change.

### Proving the attribution canary fires

`QgbFlags.fired("<bug-id>")` is what makes a crash's identity known by construction
(`src/qualgentbench/verify/canary.py`). Before writing it into a real patch, prove the
whole round trip on the app you are about to seed:

```bash
uv run python scripts/build_app.py fossify-calendar --buggy --demo-fired \
    --smoke emulator-5558
#   injected the throwaway fired("demo") canary at app/.../MainActivity.kt
#   ✓ dist/fossify-calendar/buggy-demo-fired.apk
#   fired markers after launch: ['demo']
#   ✓ verify/canary.fired_markers read the 'demo' marker back
```

`--demo-fired` reads a `build.demo_fired: {file, find}` anchor from the spec — a line
on a path every launch runs — and inserts one fully-qualified `QgbFlags.fired("demo")`
call after it (fully qualified so no import has to be edited in). After the smoke
launch it calls `verify.canary.fired_markers` over `run-as` and fails the build if the
marker is not there. The smoke gate uninstalls before installing, so the sandbox was
empty at launch and a marker found afterwards was written by that run.

The demo APK is emitted as `buggy-demo-fired.apk`, never `buggy.apk`, so
`publish_apk.py` cannot ship a demo marker by accident. The flag is opt-in and nothing
in the corpus sets it.

## 5. Gate before quoting a number

```bash
uv run qualgent-bench run --agent codex-cli --models gpt-5.5 \
  --app myapp --mode hunt --trials 1 --device emulator-5554   # at least one episode
uv run python scripts/check_controls.py --tier medium
uv run python scripts/check_tier_ready.py --tier medium       # must print READY
uv run python scripts/adversary_check.py                      # guessing must score <= 0
```

For journey cases, run the two gates that need no episode. The first one asks if a
report that is NOT a sighting can earn anything, the second one if a correct report can fail
to earn its defect:

```bash
uv run python scripts/journey_adversary_check.py              # every guesser earns 0
uv run python scripts/paraphrase_check.py                     # every correct report is credited
```

`paraphrase_check.py` (QUA-3954) reads `data/paraphrases/journey.yaml`: for each seeded
defect of a case, three correct reports in different words (`value` quotes the wrong text,
`behaviour` describes what the app does, `terse` is a few words). It sends them through
`journey.match_report_route` on the case's seeded task spec and fails when one is credited
to nothing or to another defect. It is required for every case that carries the hand tag
`unpointed` in `data/difficulty/journey.yaml`. Write the reports before you look at the
defect's `symptoms:` list. If one is not credited, add a phrase to `symptoms:`; do not
change the report. A report that the matcher is known to miss stays in the file with
`expect_fail: "<reason>"`: the gate prints it on every run and fails once it is credited. Ten
reports of the long pilot cases are marked so. A quoted value needs the truth row, so run it after the derive.

Note the gates read real episodes from the runs dir (`~/.qualgentbench/runs`, or
`--runs-dir`) — a brand-new app cannot go green
without at least one device run, and editing `step_budget` invalidates prior
episodes as budget evidence. If your app is in a tier the CLI marks unready, it
still runs when named with `--app` (only `--tier` refuses unready tiers).

## Crash, ANR and stuck-screen defects (journey mode)

The route executor already reads the app's death as an outcome: a java/native crash or
an ANR attributed to the app's OWN process (never a foreign one) makes the pass
`crashed`, which scores like `violated`. Three harness-only `expect` keys refine what a
death is allowed to mean — they are **gates, not demands**. Journey mode needs the
clean arm to PASS and the seeded arm to FAIL, so a case that asserted "the app must
crash" would fail its own clean arm; instead every liveness key reads as *"the route
runs with the app alive, and if it dies it must die this way"*:

| key | on the CLEAN arm | on the SEEDED arm |
| --- | --- | --- |
| *(none)* — ordinary `db:`/`present:` oracle | route runs, oracle holds → PASS | app dies on the route → `crashed` → FAIL |
| `crash: true` / `crash: "<signature or exception text>"` | as above | a death whose normalised signature or exception contains the text → FAIL; any *other* death → **inconclusive** ("crashed, but not the expected crash") → the case does not agree |
| `anr: true` / `anr: "<reason text>"` | as above | an ANR (optionally whose reason contains the text) → FAIL; a java/native crash → inconclusive |
| `stuck: "<anchor>"` | ONE probe tap on the anchor after the steps is answered within the ANR deadline → PASS | the input dispatcher gives up on the app's window → `crashed` (kind `anr`) → FAIL; anchor resolvable nowhere → inconclusive |

The keys ride on a state oracle (`{db: ..., query: ..., equals: ..., crash: "IllegalState"}`)
or stand alone when the route itself is the outcome (`{stuck: "Save"}`). Only
`db`/`content`/standalone forms are evaluated by the episode runner after the agent
exits; a gate on a `present:` oracle is recorded, not scored.

**A crash-seeded case**

```yaml
bugs:                       # in the benchmark spec: a journey-only defect (no exploration feature)
  - id: save-throws
    patch:
      file: app/src/main/java/.../NoteRepo.kt
      find: |-
        repo.insert(note)
      replace: |-
        if (com.example.myapp.QgbFlags.on("save-throws")) {
            com.example.myapp.QgbFlags.fired("save-throws")      // the line BEFORE the fault
            throw IllegalStateException("note store closed")
        }
        repo.insert(note)
```

```yaml
defects:                    # in data/test-cases/<app>.yaml
  - id: save-throws
    kind: functional
    class: crash            # required; the vocabulary is in docs/defect-classes.md
    tier: L4
    symptoms: [crashed, "keeps stopping", "stopped working"]

test_cases:
  - id: myapp-save-note
    check:
      steps: [launch, {tap: New}, {type: QA note}, {tap: Save}, wait]
      expect: {db: notes.db, query: "select count(*) from notes where title='QA note'",
               equals: "1", crash: "IllegalStateException"}
    bugs: [save-throws]
```

`QgbFlags.fired(id)` is generated into the same shim as `on(id)`. It touches
`files/.qgb/fired/<id>` inside the app sandbox — the **attribution canary**. After every
pass the harness reads the markers over its own adb (`ReplayResult.fired`,
`spec["fired"]`, `metrics.fault_fired`): a marker for the seeded bug makes the crash's
identity known by construction and the signature is corroboration; a marker that
disagrees with `crash:` text is inconclusive with both facts in the detail; a marker for
a bug that is not seeded — or any marker on the clean arm — means the flag gate did not
hold and `derive_journey` reports it. The agent can never read the marker: the ADB meter
refuses `run-as`, every `/data/data`/`/data/user` path, `qgb_flags`/`.qgb` and the
`backup:` service at the socket.

**An ANR-seeded case** is the same shape with `anr: true` (or `anr: "Input dispatching"`).
Prefer faults where Android itself is the oracle — a view call off the main thread throws
`CalledFromWrongThreadException`, a fragment commit after `onSaveInstanceState` throws
`IllegalStateException` — over a `Thread.sleep` on the main thread, which measures the
device's timing more than the defect.

**A stuck-screen case** needs the probe because a hung app that receives no further
input never ANRs: a freeze mid-route is caught by the next tap, a freeze on the LAST
step (or during a `wait`) is invisible without one more input.

```yaml
    check:
      steps: [launch, {tap: Settings}, {tap: Export}, wait]
      expect: {stuck: Export}          # one tap on Export after the steps; answered → PASS
    bugs: [export-deadlocks-ui]
```

Two facts shape the probe: a frozen app's hierarchy cannot be dumped (measured 11 s and
39 bytes on the emulator), so the anchor falls back to the last screen the route read —
pick an anchor that is on the screen the route ends on; and the probe changes the screen
on a live app, so a `present:` oracle combined with `stuck:` must name text that survives
the tap. `scripts/crash_probe.py --stuck` is the live proof of the mechanism.

**Every crash, ANR or stuck case is derived with `--repeat 3` or more.** One trial cannot
measure a margin; a version whose trials disagree is UNSTABLE and leaves the corpus.

**Forced interleavings.** An operator that changes an *ordering* is seedable — swapping
two awaits, posting to the main thread instead of running inline, committing before the
write lands. An operator that merely *widens a window* (a sleep, a slower loop, a bigger
buffer) is not: whether it fails depends on the device, and the case flips under
`--repeat`.

## Known sharp edges

- No schema validation on specs: a misspelled key (`shared_storge:`) is silently
  ignored. `build_app.py`'s cross-checks and `check_tier_ready` are the only
  structural gates, and both run late.
- The tier list is hardcoded (`easy|medium|hard` in `cli.py`); a new tier name is a
  code change.
- If the app IS a keyboard (an IME), replay cannot verify it: hierarchy dumps drop
  the active IME's windows by design.
