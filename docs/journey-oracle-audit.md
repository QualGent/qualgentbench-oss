# Journey oracle audit (Phase 0, 2026-09-14)

Every journey test case has two halves that must promise the same thing: the **brief**
(`steps` + `expected_outcome`, what the agent is held to) and the **oracle**
(`check.expect`, what the harness verifies after the agent exits, plus `evidence:` strings
the agent's own device output must carry). When they drift, the score measures the drift,
not the agent:

- **oracle weaker than brief** — the query accepts states the brief rules out. An agent
  that holds the app to the brief and reports `fail` is charged a false alarm, because the
  harness says the outcome held.
- **oracle stronger than brief** — the query demands something the brief never asked for.
  An agent that did exactly what it was told is scored not-completed.
- **unscoreable read-only** — the case changes no state, so its only oracle is a
  `present:` string that has to come back through a parsed device-text channel;
  `journey_verdict` leaves such PASS-expected episodes unscored (the stopgap), so the case
  contributes nothing to completion on either arm.
- **leaks defect** — the brief or the witness names the seeded defect's marker or spells
  out the semantics it breaks, so finding the bug takes no testing.

This audit read every SQL query and every `present:` string against the brief's exact
words (dates, counts, names, "today", "only", "instead of"). Fixes prefer tightening the
oracle over weakening the brief. An oracle is trusted only after it has been re-derived on
a device (clean HOLDS, seeded as `bugs:` implies), so every changed `check:` was marked
with a `# TODO(derive): re-run derive_journey.py --case <id>` comment. The checks were
re-derived on 2026-09-18, and PR #50 (QUA-2738) closed those TODOs.

Gate: `uv run python scripts/lint_journey_cases.py` (device-free; registered in CLAUDE.md
next to `adversary_check.py`) fails on the leak class (a `present:`/`absent:`/`evidence:`
string that carries a seeded defect's marker, symptom phrase or measured display text; a
brief that states a marker) and on oracle-less cases. It WARNS when a brief carries a
multi-word symptom phrase of its own bug — the shape of the two semantic leaks below
(the pre-fix orgzly brief tripped it on "marked done" and "next occurrence"; the two
remaining hits, `tasks-change-due-time`'s "9 AM" and "due time", are expected values a
brief has to state) — and when a `db:`/`content:` query names none of the brief's key
nouns (`contacts-favorite` checks `starred=1`, another case checks a fixture id: both
legitimate). None of the three leaks this audit fixed was a marker-level leak;
they were found by reading, and the lint is the regression guard, not the detector.

> **Held-out split (2026-09-15, reversed 2026-11-11).** Two apps' rows were removed from
> this public copy when they moved to the held-out split (docs/heldout.md). Their answers
> were already public in git history (QUA-2722), so QUA-3452 released both
> apps, openScale and Money Manager Ex, back into the public corpus and restored their
> rows here from the split's copy. The counts below are over all 40 cases as audited.

## Verdicts

40 cases, one primary verdict each: **17 matches · 12 oracle weaker than brief · 0 oracle
stronger than brief · 9 unscoreable read-only · 2 leaks defect** (a third leak,
medtimer-review-aspirin, is counted under read-only). Secondary verdicts are kept in the
table: three read-only cases are also weaker than their brief, and one blocked case
already had the witness shape but was still unscored on its clean arm.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| anki-browse-cards | browser lists the three cards uno, dos, tres | `present: uno` | unscoreable read-only; weaker (one of three names) | screen witness `evidence: [uno, dos, tres]` |
| anki-create-deck | the deck list shows French alongside Spanish | `count(decks)` = 3 | weaker (any name passes) | decks `name = 'French'` = 1 · derive |
| cal-create-event | "Standup" saved and shown on **today's** date | title+type only, never the date | weaker (the plan's example) | `date(start_ts,…)=date('now',…)` · derive |
| cal-create-task | "Groceries" saved and shown on **today's** date | title+type only | weaker | same date clause · derive |
| cal-edit-event | calendar shows "Final" **and no longer shows "Draft"** | `count(Final)` = 1 | weaker (a copy passes) | `count(Final),count(Draft)` = `1,0` · derive |
| contacts-create | "Alice" is listed | contacts contains `display_name=Alice` | matches | — |
| contacts-phone | Alice's contact shows 555-1234 | data contains `data1=555-1234` | matches (one contact exists) | — |
| contacts-favorite | Alice listed on the Favorites tab | contacts contains `starred=1` | matches (one contact exists) | — |
| contacts-delete | Alice no longer listed | contains `display_name=Alice`, absent | matches (do-nothing caveat) | — |
| medtimer-add-medicine | "Lisinopril" listed on the Medicine tab | Medicine `medicineName='Lisinopril'` = 1 | matches | — |
| medtimer-review-aspirin | Aspirin's screen: one reminder 8:00 AM, dosage 2; stock 10 | `present: '8:00 AM'` | unscoreable read-only; **leaks defect** (step 2 pointed at both seeded display rows) | step removed; screen witness `evidence: ['8:00 AM']` (Aspirin's own screen, identical on both arms) |
| medtimer-take-dose-then-medicine-list | the dose is recorded as taken, then the Medicine tab lists its medicines | Ibuprofen `amount='4'` TAKEN = 1, gated `anr: true` | matches; the gate says HOW the seeded arm may fail, never that it must (QUA-2711) | — |
| medtimer-analysis-tabular-view | the Tabular view lists today's recorded Ibuprofen events | standalone `stuck: 'Tabular view'` + witness `['Ibuprofen']` | matches; the route writes nothing, so the liveness oracle answers "did the screen stay alive" and the witness answers "was it read" (QUA-2711) | — |
| orgzly-create-priority-note | "Book flights" at the bottom, state TODO | `state` = TODO | matches (priority deliberately not promised: its letter is the side bug) | — |
| orgzly-complete-repeating-task | **not DONE, scheduled date moved to next occurrence** | `state` = '' | **leaks defect** (org-mode repeater semantics spelled out; the L4) | defect → `display`, per-case marker `DONE  Water the plants`; brief "still listed"; oracle `count(title)` = 1 · derive |
| orgzly-create-and-search | search results list "Team meeting" | `present: Team meeting` | unscoreable read-only (writes a note); route stopped before the search was submitted — the measured final dump is the whole notebook and the match was the search box | route `+ {press: enter}`; `db:` note = 1 · derive; witness `[Team meeting]` |
| tasks-create-with-due-date | "Groceries" listed, due date **today** | `dueDate>0` | weaker (any date) | `date(dueDate/1000,…)=date('now',…)` · derive |
| tasks-complete-parent | "Pack for trip" **and** both subtasks completed | Passport+Chargers completed = 2 | weaker (parent unchecked) | three titles completed = 3 · derive |
| tasks-change-due-time | "Water plants" due **today** at 9:00 AM | hour = 09 | weaker (any day) | `+ date(...)=today` · derive |
| tasks-complete-and-rename | "Call dermatologist" **instead of** "Call dentist"; "Library books" completed | dermatologist + Library completed = 2 | weaker (a copy passes) | `1,0,1` over three counts · derive |
| mmex-deposit-paycheck | deposit 40.00 listed; home shows Checking 140.00 | `present: '140.00'` | unscoreable read-only (it is not read-only: a deposit is written) | `db:` Deposit 40 = 1 · derive; witness `evidence: ['140.00']` |
| mmex-withdrawal-summary | 30.00 withdrawal listed; home shows Checking 70.00 | `present: '70.00'` | unscoreable read-only (writes a withdrawal) | `db:` Withdrawal 30 = 1 · derive; witness `['70.00']` |
| mmex-transfer-to-savings | Checking 75.00 and Savings 25.00 | `present: '25.00'` | unscoreable read-only on the clean arm (seeded is blocked → scored); weaker (75.00 unchecked) | witness `['75.00', '25.00']`; `present` kept — the transfer row may be written on the seeded build, so a `db:` count could HOLD where the case must FAIL |
| mmex-void-withdrawal | voided transaction listed; Checking still 100.00 | `absent: '75.00'` + `evidence: ['$ 100.00']` | unscoreable read-only on the clean arm (seeded is blocked → scored); already the witness shape | — (scored once the harness lands the witness rule) |
| mmex-withdrawal-with-note | saved with note "Weekly groceries"; home shows 75.00 | `NOTES='Weekly groceries'` = 1 | weaker (75.00 unchecked) | witness `['75.00']` (needs the db-mode witness rule, below) |
| openscale-add-measurement | Overview shows the new 60 kg measurement | weight 60.0 for user 1 = 1 | matches | — |
| openscale-statistics-range | Weight card: min 74 kg, max 85 kg | `present: 'Max: 85 kg'` | unscoreable read-only | witness `['Max: 85 kg']` (`Min: 74 kg` sits on the same card; `test_journey.py` pins this case's evidence list, so one string) |
| openscale-user-profile | Alice, 170 cm, born January 15, 1990 | `present: '170'` | unscoreable read-only; weaker (birth date unchecked — not in the route's final dump) | witness `['170']` |
| openscale-delete-measurement | the 85 kg Aug 29 measurement no longer shown | Measurement `id=3` = 0 | matches (fixture id = Aug 29) | — |
| openscale-edit-measurement | shows 90 kg **and a BMI of 31.1** | BMI value = 31.1 | **leaks defect** (the brief computed the derived value the defect breaks) | defect → `display`, marker `29.4`; brief "card shows 90 kg"; oracle weight = 90.0 · derive |

The table above keeps the audited cases that are still in the corpus. Epic QUA-2723
pruned 12 of them in 2026-09 (docs/defect-classes.md §8); their rows follow unchanged, as
history, and the 21 cases added after this audit have their own section below.

### Pruned since the audit (12 cases)

Each row is as audited on 2026-09-14. The ticket that pruned the case is in docs/defect-classes.md §8
(ankidroid QUA-2725, fossify-calendar QUA-2726, fossify-contacts QUA-2727, medtimer QUA-2728,
orgzly QUA-2729, tasksorg QUA-2730).

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| anki-add-note | browser shows a card with front `quatro`, back `four` | notes `flds like 'quatro%four'` = 1 | matches | — |
| anki-add-note-to-deck | the new note is in the Spanish deck | cards in deck `Spanish` = 4 | matches | — |
| anki-add-tagged-note | the saved note carries tag `verbs` | notes `tags like '%verbs%'` = 1 | matches | — |
| cal-task-reminder | task "Pharmacy" has a reminder 10 minutes before | `reminder_1_minutes` = 10 | matches | — |
| cal-delete-event | "Lunch" no longer shown | `count(Lunch)` = 0 | matches (do-nothing caveat, below) | — |
| contacts-edit | list shows "Alicia" **and no longer "Alice"** | contacts contains `display_name=Alicia` | weaker (a copy passes) | proposed only: a `content:` expectation is one `contains` or one row count — the "Alice gone" half needs a second expectation (harness) |
| medtimer-edit-reminder-dosage | the 8:00 AM reminder shows dosage 3 | Reminder `amount='3'` = 1 | matches (Aspirin's is the only reminder) | — |
| medtimer-skip-logged-dose | the Ibuprofen **2.5** event is Skipped | any Ibuprofen event SKIPPED | weaker (skipping the "(4)" reminder passes) | `and amount='2.5'` · derive |
| medtimer-rename-medicine | lists "Naproxen" **instead of** "Ibuprofen" | `count(Naproxen)` = 1 | weaker (a new medicine passes) | `count(Naproxen),count(Ibuprofen)` = `1,0` · derive |
| orgzly-complete-deadline-task | "Renew passport" shown as DONE | `state` = DONE | matches | — |
| orgzly-add-tag | "Quarterly report" shows tag `work` | `tags like '%work%'` = 1 | matches | — |
| tasks-delete | "Call dentist" no longer in the list | `count(Call dentist)` = 0 | matches (seeded row, so real) | — |

### Needs `derive_journey.py` (15 cases)

History: every app has since been re-derived whole, and all 41 public truth rows agree
(`agrees: true`). Two of the fifteen, medtimer-skip-logged-dose and medtimer-rename-medicine,
have since been pruned.

anki-create-deck · cal-create-event · cal-create-task · cal-edit-event ·
medtimer-skip-logged-dose · medtimer-rename-medicine · orgzly-complete-repeating-task ·
orgzly-create-and-search · tasks-create-with-due-date · tasks-complete-parent ·
tasks-change-due-time · tasks-complete-and-rename, plus three cases now in the held-out
split. The two reclassified defects must come
back with the marker in the screen diff (`side[].texts` non-empty) and `agrees: true`.
Until then their truth files still record those
two cases as blocked — `journey_tasks` derives `expected` from the YAML, so the stale
truth only leaves `side[].texts` empty (the marker alone carries the match).

### Residual, not fixable in corpus text

- **Do-nothing oracles.** `cal-delete-event` and `contacts-delete` create and then delete
  the same record; a run that never created it satisfies `count = 0`. Fossify keeps no
  tombstone, so only a state-changing precondition (a seeded row) would close this;
  `tasks-delete` is already in that shape.
- **`contacts-edit`**: one `content:` expectation cannot assert both "Alicia present" and
  "Alice absent". A second expectation per case is a harness field.
- **Host timezone.** `verify.device_oracle.query_db` runs the query in the harness process
  with the HOST's zone, while the device is pinned to `QGB_DEVICE_TIMEZONE` and the
  `sql:` fixture step runs under that zone in a child process. Every `'localtime'` in an
  oracle (`tasks-change-due-time`'s hour check predates this audit; the four new date
  checks follow it) therefore assumed host zone = device zone. Fixed 2026-09-14 (`query_db` evaluates under the device's `persist.sys.timezone`): run
  `query_db` under the device zone the way `_apply_script` does.
- **Host clock.** The same gap one level down, opened by QUA-2781's clock pin: the device
  clock is now set to `QGB_DEVICE_CLOCK` on every staging path, so the host's `'now'` is a
  different day from the device's. Fixed with the pin: `apply_sql` and `query_db` replace
  every `'now'` literal with the device's UTC time (`device_oracle.at_device_now`), so the
  `'now'` date checks and the `'now'` fixtures (MedTimer's dose stamp, tasks.org's "today
  18:00") read the day the app showed the agent.
- **`due-date-edit-lost` lists the bare word `lost`** as a symptom; `test_journey.py`
  carries a strict xfail waiting for the corpus fix, so removing the word here would turn
  that xfail into a failure. Left for the owner of that test. *Resolved 2026-09-18:*
  QUA-2730 pruned `due-date-edit-lost` from the journey side and took the word with it.
  The test is now a plain one, and QUA-2739 gave it a positive control.

## Cases added after the audit (21 cases, audited 2026-09-19)

Four cases joined the corpus between this audit and epic QUA-2723: cal-search-event,
cal-switch-back-to-list, cal-repeat-survives-rotation and medtimer-add-medicine-back-to-list.
The epic added 17 more, one per new defect. They were read the same way, against the same
four failure shapes (QUA-2739). The **21 cases, one primary verdict each, are 18 matches, 3
oracle weaker than brief, 0 oracle stronger than brief, 0 unscoreable read-only and 0 leaks
defect.** All six read-only cases carry a screen witness. The three weaker ones share one
shape, described under the table — QUA-2740 fixed one of them
(`orgzly-open-note-from-notebook`), turned the shape into a derive gate, and recorded the
rest in the corpus data; the count above is left as audited.

A death case keeps an ordinary completion oracle with a `crash:` gate riding on it, as
CLAUDE.md prescribes. That oracle checks what the route WRITES before the death. Where the
brief also asks the agent to read a screen afterwards, the row notes the unchecked read-only
tail. The `medtimer-take-dose-then-medicine-list` row above has the same tail: its Medicine
tab read is unchecked too.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| anki-browse-new-deck | the Card browser shows the new French deck and reads `0 cards shown` | deck `French` exists with 0 cards (`1,0`), gated `crash: IndexOutOfBoundsException`; witness `['0 cards shown']` (clean arm only, steps 12-13) | matches | — |
| anki-study-first-card | card `uno` shows answer `one`, is answered Good, and the next question appears | one `revlog` row for the `uno` note with `ease = 3`, gated `crash: NullPointerException` | matches (a Good rating needs the answer shown first); read-only tail (next question) unchecked | — |
| anki-open-card-from-browser | `tres` opens in the note editor, Front `tres`, Back `three` | `present: three`; witness `['three']` (clean arm only, steps 5-6; the browser list does not show it) | matches (screen witness) | — |
| cal-search-event | `Dentist` is saved, and searching `Dent` lists it | `count(Dentist)` = 1, gated `crash: CalledFromWrongThreadException` | matches on the write; read-only tail (the search lists it) unchecked | — |
| cal-switch-back-to-list | after yearly and back, the simple event list is shown and lists `Standup` | `present: Standup`; witness `['Standup']` | **weaker**: the witness is on screen from the typing on (steps 5-6 on BOTH arms: the title field, then the saved list), so a read before the switch satisfies it | QUA-2740: none in corpus text — the returned list is the list the save already showed (see below); recorded in data as `witness_before_action: QUA-2768` |
| cal-repeat-survives-rotation | `Planning` saved as a weekly repeating event after a rotation | `repeat_interval` = 604800 for `Planning` | matches | — |
| cal-complete-task | `Taxes` is marked completed: the list shows it completed, and its screen offers to mark it incomplete | the completion row for `Taxes` exists, gated `crash: IllegalArgumentException` | matches; read-only tail unchecked | QUA-2742: the seeded death was invisible (row written, then a crash in a secondary activity; the list resumed showing it completed), so the fault now fires before the write and the route and brief open `Taxes` again, where the toggle reads `Mark incomplete` only once the completion is recorded |
| cal-create-all-day-event | `Vacation` saved as an all-day event and listed | `Vacation` with `flags & 1` = 1, gated `crash: IllegalFieldValueException` | matches (no date clause on purpose: after 23:00 the default start is tomorrow) | — |
| cal-open-task-from-list | `Laundry` opens on its own screen, with its title and a `Mark completed` button | `present: Mark completed`; witness `['Mark completed']` (clean arm only, step 7) | matches (screen witness; the title itself is not witnessed) | — |
| contacts-view-details | Alice's details screen opens and shows her name | contacts contains `display_name=Alice`, gated `crash: IndexOutOfBoundsException` | matches on the write; read-only tail (the details screen) unchecked | — |
| contacts-create-group | group `Friends` is listed on the Groups tab | groups contains `title=Friends`, gated `crash: NullPointerException` | matches | — |
| contacts-new-contact-survives-rotation | Alice, started before a rotation, is saved and listed | contacts contains `display_name=Alice` | matches | — |
| medtimer-add-medicine-back-to-list | the Medicine tab lists `Lisinopril` with Aspirin and Ibuprofen | Medicine `medicineName='Lisinopril'` = 1, gated `crash: NoSuchElementException` | matches on the write; read-only tail (the list) unchecked | — |
| medtimer-add-reminder | Ibuprofen gets a reminder at 8:00 AM, dosage 1 | Reminder for Ibuprofen with `amount='1'` and `timeInMinutes=480` = 1, gated `crash: DateTimeException` | matches | — |
| medtimer-correct-dose-amount | the logged Ibuprofen dose shows 3 **instead of** 2.5 | Ibuprofen events at `3` and at `2.5` = `1,0`, gated `crash: StringIndexOutOfBoundsException` | matches (both halves) | — (time of day: the case's `TODO(fixture)`) |
| medtimer-check-stock | Ibuprofen's stock screen opens and shows an Amount of 10 | `present: Amount`; witness `['Amount']` (clean arm only, steps 4-5) | matches (screen witness); the value `10` is not witnessed: it is on the medicine list too, so it could not prove the screen | — |
| orgzly-nest-notes-deeper | `Level six` is listed, indented under `Level five` | `Level six` at `level = 6`, gated `crash: NullPointerException` | matches (the sample outline stops at level 4, so level 6 is only reachable under the route's own level-5 note) | — |
| orgzly-open-note-from-notebook | the tapped note opens, showing its title under its notebook path | `present: Click on the note to open it`; witness the title **and** the editor's breadcrumb `Getting Started with Orgzly  •  Notes` (clean steps 3-4, never 1-2) | **fixed** (QUA-2740): was weaker — the witness was the tapped row's own title, on the notebook list at step 2 on BOTH arms, so it was read before the tap | QUA-2740: witness the breadcrumb beside the title, and the brief's last step asks for the path as well as the title · derive |
| orgzly-new-note-survives-rotation | after a rotation the editor still shows the title `Pay the rent` | `present: Pay the rent`; witness the same | **weaker**: the witness is on screen from the typing on, at step 5 on BOTH arms, so a read before the rotation satisfies it | QUA-2740: none in corpus text — the title is the one thing the brief asks to read, and the landscape screens are a subset of the portrait one; recorded in data as `witness_before_action: QUA-2768` |
| tasks-complete-repeating | `Water plants` stays open and is now due **tomorrow** | `Water plants` with `completed=0`, due date = tomorrow (device zone), gated `crash: DateTimeParseException` | matches | — |
| tasks-add-subtask | `Pack for trip` lists `Tickets` as a subtask, with Passport and Chargers | `Tickets` not deleted, parent = `Pack for trip`, gated `crash: FOREIGN KEY constraint failed` | matches (Passport and Chargers are fixture rows the route does not touch) | — |

**A witness read before the action under test** (QUA-2740, resolved 2026-09-22 —
one case fixed, five recorded in data, a gate added). The three weaker rows have one
shape. The witness is a string the route itself put on screen, or tapped, BEFORE the step
the case measures: the typed title, the saved event on the list the switch returns to, or
the row that gets tapped. `derive_journey.py` records the route steps (1-based) at which
each witness is visible (`truth[case]["witness"]`), and for these three it is visible on
the seeded arm too, before the fault. The seeded arm never consults a witness, so bug
finding is unaffected. On the clean arm, though, reading the screen once before the action
and then reporting pass earns completion — `journey._witness` matches each string against
everything the device answered with over the WHOLE episode, in any order, so the ORDER the
agent saw it in is not part of the score.

**The gate.** `derive_journey.witness_credited_early` is that shape as a predicate: every
witness string visible on a CLEAN step before `action_step(route)` — the route's last step
that is not a `wait`, i.e. the interaction the case is about. `judge_witness` refuses such
a case (`agrees: false`), so no new weak witness can enter the corpus, and
`tests/test_witness_before_action.py` runs the same predicate over the committed YAML and
truth, without a device. The predicate is over the SET: one string that only the
destination shows is enough, which is exactly how the fixed case below was repaired.

**The exception list lives in the corpus, not here.** A weakness recorded only in prose is
invisible to every consumer, and completion is one of the two headline numbers. So each
case that keeps a pre-action witness carries `witness_before_action: QUA-2768` in its own
`data/test-cases/<app>.yaml` entry, naming the ticket that removes it; a scorer or a report
can read it off `journey.load_cases(app)` and exclude the case. The key is checked both
ways — a case the derive flags without one is refused, and a key on a case that is no
longer flagged is refused as stale — so the list cannot drift from the measurement.

**Fixed: `orgzly-open-note-from-notebook`.** The opened note's editor draws a breadcrumb,
`Getting Started with Orgzly  •  Notes`, which the derive's own matcher finds on clean
steps 3-4 and on neither step 1 (the Notebooks screen) nor step 2 (the notebook list —
the title is there, the breadcrumb is not). The witness is now the title AND the
breadcrumb, and the brief's last step asks for both, so the pair cannot be collected
before the tap.

**Residual, five cases (`witness_before_action: QUA-2768`).** Completion on these five of
43 is not a sound measurement until QUA-2767 and QUA-2768 land:

* `cal-switch-back-to-list` — the derive's step-10 screen is step 6's verbatim
  (`Search · Change view · Settings · More options · SEPTEMBER · 22 Tuesday · Standup ·
  02:00 PM · New Event`): switching to the yearly view and back RESTORES the screen the
  save already showed, so the route has no post-action string, and no one-step extension
  makes one — every screen reachable from the returned list is reachable from the same
  list before the switch, and a step that taps `Standup` would leave the seeded arm
  (stuck on the yearly view) with an unresolved anchor, i.e. INCONCLUSIVE instead of the
  FAIL this case measures.
* `orgzly-new-note-survives-rotation` — the post-rotation screens (steps 6-7:
  `Done · Insert timestamp · More options · Getting Started with Orgzly · Pay the rent ·
  Tags · State`) are a strict SUBSET of the pre-rotation step-5 screen; landscape draws
  the same editor with fewer fields. Inherent to a lifecycle case: what the clean arm
  proves is that the screen survived the configuration change, i.e. that it is the same
  screen.
* `orgzly-create-and-search` — `Team meeting` is on screen from step 5, where the route
  types it, and again at step 8 in the search box, both before the search is submitted at
  step 9. The `db:` oracle carries the case, so completion is not credited on the witness
  alone.
* `medtimer-review-aspirin` — `8:00 AM` is on clean steps 1-4: the Overview's reminder
  list at launch and the Medicine tab's own row, two screens before Aspirin's own. The
  case expects PASS on both arms, so both can be credited without opening Aspirin.
* `medtimer-analysis-tabular-view` — `Ibuprofen` is on the Overview at launch
  (`Ibuprofen (2.5)`), two steps before the Tabular view. Its oracle is a standalone
  `stuck:` probe, which can only say the screen kept answering touches, so the witness is
  what carries completion here.

**The two tickets, and what each can fix.** QUA-2767 makes completion credit order-aware
(the witness must be seen after the action, not anywhere in the transcript). That would
settle the three cases whose destination screen differs from the pre-action one, but NOT
`cal-switch-back-to-list`: its pre- and post-action screens are textually identical, so no
rule over screen text can tell the two apart. QUA-2768 re-authors the five, or gives them
a completion signal that is not screen text (a `db:` read, a UI-state check) — a new
detection path, which is why it is its own ticket rather than part of this repair.

## fossify-gallery (12 cases, QUA-3454, audited at authoring 2026-11-12)

Authored for epic QUA-3449 to the app's class quota. Oracles read `gallery.db` (`media`,
`favorites`) where the route writes; a screen witness carries the four routes whose state
lives in shared preferences, which journey mode cannot read. Every witness below is first
visible at or after the step the case tests (clean-arm steps from `derive_journey.py`).
The two display side bugs ride on cases whose own `db:` outcome holds on both arms.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| gallery-rename-in-viewer | the album lists `Sunset.png` in place of `QGB-Photo-One.png` | media `filename='Sunset.png'` = 1, gated `crash: StringIndexOutOfBoundsException` | matches on the write (since QUA-3733 the seeded build dies on the Rename entry, before anything is renamed; the first patch died after the file was renamed on disk, so the album showed `Sunset.png` on both builds) | — |
| gallery-group-by-file-type | the photos sit under an `Images` header | `present: Images`; witness `['Images']` (clean steps 8-9, after the OK that regroups) | matches (screen witness); the gate rides on `present:`, so it is diagnostic in a live episode | — |
| gallery-restore-from-bin | `QGB-Photo-Two.png` leaves the bin and is back in QGB | media `deleted_ts != 0` = 0, gated `crash: IllegalStateException` | matches, with the do-nothing caveat (0 is also the fixture's state): the gate and the route's delete carry it | — |
| gallery-extension-sections | grouped under a PNG header; `QGB-Photo-Two.png` a favorite | favorites `filename='QGB-Photo-Two.png'` = 1 | matches (side bug only) | — |
| gallery-rename-from-album | the album lists `Beach.png` | media `filename='Beach.png'` = 1 | matches (side bug only) | — |
| gallery-favorite-in-viewer | `QGB-Photo-One.png` is a favorite; a Favorites folder shows | favorites `filename='QGB-Photo-One.png'` = 1 | matches | — |
| gallery-favorite-from-album | `QGB-Photo-One.png` added to favorites | favorites `filename='QGB-Photo-One.png'` = 1, gated `crash: CalledFromWrongThreadException` | matches on the write (the rows land before the forced-order death) | — |
| gallery-open-second-photo | the viewer shows `QGB-Photo-Two.png`, Properties size 179 B | `present: '179 B'`; witness `['179 B']` (clean steps 6-7, the Properties dialog) | matches (screen witness) | — |
| gallery-excluded-folders | the excluded list shows `/storage/emulated/0/Pictures/QGB` | `present:` that path; witness the path and `Add folder` (path also on the exclude dialog at step 4; `Add folder` only at steps 9-10) | matches (screen witness) | — |
| gallery-bin-survives-restart | `QGB-Photo-Two.png` still in the bin after a restart | media `deleted_ts != 0` for that file = 1 | matches | — |
| gallery-show-hidden-survives-rotation | the menu offers `Stop showing hidden media`; QGB still listed | `present: Stop showing hidden media`; witness the same (clean step 12, the menu opened after the rotation) | matches (screen witness); "QGB still listed" is unchecked: the open menu hides the list | — |
| gallery-delete-two-photos | both photos moved to the recycle bin | media `deleted_ts != 0` = 2, gated `anr: true` | matches | — |

Side-bug references: `gallery-extension-sections` / `extension-header-count-off`, marker
`PNG (3)`, cross-check (the album holds the two photos the brief names; the folders tile
shows 2 at launch). `gallery-rename-from-album` / `restore-action-outside-bin`, marker
`Restore selected files`, stated (step 1 says nothing in the album has been deleted).

## uhabits (12 cases, QUA-3456, audited at authoring 2026-11-12)

Authored for epic QUA-3449 to the app's class quota. Every oracle is a `db:` read of
`uhabits.db` `Habits` by the names the route itself typed, so no case is completed by a
screen witness and a do-nothing agent fails every one (the agent starts on an empty habit
list; the two-habit cases read both names, tens and units). The four display side bugs ride
on cases whose own `db:` outcome holds on both arms.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| uhabits-create-measurable | Run is created with a 2.5 km weekly target | `Run`, type 1, unit km, target 2.5, freq_den 7 = 1, gated `crash: NumberFormatException` | matches (the seeded Save dies before the create runs) | — |
| uhabits-unarchive-habit | Walk is active again | `Walk` archived = 0 = 1, gated `crash: NoSuchElementException` | matches; the route archives it first, so 0 is reached only through Unarchive | — |
| uhabits-change-color | Swim has the picker's fifth color | `Swim` color = 7 = 1 (the picker's `Color 5` swatch is palette index 7), gated `crash: ArrayIndexOutOfBoundsException` | matches (a new habit's default is palette index 11) | — |
| uhabits-weekly-frequency | Stretch saved at 3 times per week | `Stretch` 3/7 = 1 | matches (side bug only) | — |
| uhabits-add-reminder | Meditate has an 8:00 AM reminder | `Meditate` reminder 8:00 = 1 | matches (side bug only) | — |
| uhabits-archive-habit | Journal archived and listed with archived shown | `Journal` archived = 1 | matches on the archive (side bug only); "listed" is unchecked | — |
| uhabits-measurable-target | Cycle saved at most 7.5 mi | `Cycle` type 1, unit mi, 7.5, target_type 1 = 1 | matches (side bug only) | — |
| uhabits-rename-from-list | the list shows Pilates in place of Yoga | `Pilates` = 1 | matches | — |
| uhabits-open-second-habit | Write deleted, Read kept | Read×10 + Write = 10 | matches; the seeded arm deletes the first listed habit instead | — |
| uhabits-edit-from-detail | the list shows Green tea, not Tea | Green tea×10 + Tea = 10 | matches; the seeded arm creates a second habit and keeps Tea | — |
| uhabits-frequency-survives-rotation | Floss saved at 4 times per month | `Floss` 4/30 = 1 | matches (one `rotate` between the pick and Save) | — |
| uhabits-delete-habit | Chess deleted, Piano kept | Piano×10 + Chess = 10, gated `crash: CalledFromWrongThreadException` | matches; the death dominates the seeded arm | — |

Side-bug references: `uhabits-weekly-frequency` / `frequency-label-off-by-one`, marker
`2 times per week`, entered (the route sets 3 times per week). `uhabits-add-reminder` /
`reminder-label-hour-late`, marker `9:00 AM`, entered (8:00 AM accepted in the picker).
`uhabits-archive-habit` / `unarchive-offered-for-active`, marker `Unarchive`, stated (step
1 says Journal has never been archived). `uhabits-measurable-target` /
`target-decimal-dropped`, marker `75 mi`, entered (the route types 7.5 mi).
## fossify-filemanager (12 cases, QUA-3455, audited at authoring 2026-11-12)

Authored for epic QUA-3449 to the app's class quota. The app keeps no database and journey
mode reads neither shared storage nor shared preferences, so every case is completed by a
screen witness. Each witness below is a string only the tested action produces, first
visible at or after the step the case tests (clean-arm steps from `derive_journey.py`).
The two display side bugs ride on cases whose own outcome holds on both arms.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| fm-compress-file | QGB lists `beta.zip` | `present: beta.zip`; witness the same (the archive's row, after OK), gated `crash: IllegalArgumentException` | matches (screen witness); the gate rides on `present:`, diagnostic live | — |
| fm-decompress-archive | archive extracted; QGB's Properties size 181 B | `present: '181 B'` (QGB Properties, last steps), gated `crash: NumberFormatException` | matches (screen witness) | — |
| fm-search-storage | `beta.txt` under header `Internal/Download/QGB` | `present:` that header; witness the same (search results only), gated `crash: PatternSyntaxException` | matches (screen witness) | — |
| fm-grid-view | QGB in a grid; menu offers `Column count` | `present: Column count` (the menu opened after the switch), gated `crash: ArithmeticException` | matches (screen witness) | — |
| fm-copy-to-new-folder | `alpha.txt` copied into QGB/Backup; QGB size 35 B | `present: '35 B'` (QGB Properties after the copy; 23 B without it) | matches (screen witness) | — |
| fm-hide-file | `beta.txt` listed as `.beta.txt` with hidden items shown | `present: .beta.txt`, gated `crash: CalledFromWrongThreadException` | matches on the write (the rename lands before the forced-order death) | — |
| fm-delete-two-files | both files deleted; QGB size 0 B | `present: '0 B'` (QGB Properties), gated `anr: true` | matches (screen witness) | — |
| fm-go-to-favorite | QGB opens; its menu offers `Remove from favorites` | `present: Remove from favorites` (menu opened at the destination) | matches (screen witness) | — |
| fm-search-open-folder | Backup opens; `alpha.txt`'s path `/storage/emulated/0/Download/QGB/Backup` | `present:` that path (Properties at the destination; the seeded parent holds an `alpha.txt` too, so the route runs on both arms) | matches (screen witness) | — |
| fm-favorite-after-restart | Manage favorites lists `/storage/emulated/0/Download/QGB` after a restart | `present:` that path (after the route's one `relaunch`) | matches (screen witness) | — |
| fm-move-to-new-folder | `beta.txt`'s path `/storage/emulated/0/Download/QGB/Archive` | `present:` that path (side bug only) | matches (side bug only) | — |
| fm-select-all-properties | 2 items selected, combined size 23 B | `present: '23 B'`; witness `Items selected` and `23 B` (multi-selection Properties) | matches (side bug only) | — |

Side-bug references: `fm-move-to-new-folder` / `list-size-unit-off`, marker `11.3 kB`,
cross-check (the route's own Properties dialog and the folder picker give beta.txt as
11 B). `fm-select-all-properties` / `decompress-offered-for-text`, marker `Decompress`,
stated (step 1 says the folder holds two text files and no archives).

## catima (12 cases, QUA-3458, audited at authoring 2026-11-12)

Authored for epic QUA-3449 to the app's class quota. Every oracle reads `Catima.db`
(`cards`, `groups`, `cardsGroups`) after the route's last step, by the names the route
itself typed, so a do-nothing agent fails each one (the live app starts with no cards).
The three display side bugs ride on cases whose own `db:` outcome holds on both arms.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| catima-spend-points | Cafe's balance is 15 points after spending 5 of 20 | cards `balance` for Cafe = 15, gated `crash: ArithmeticException` | matches on the write (the seeded Spend dies before the balance is written) | — |
| catima-group-add-card | the Food group holds the Bakery card | cardsGroups for Food = 1, gated `crash: IndexOutOfBoundsException` | matches on the write (the seeded Save dies before the selection is written) | — |
| catima-duplicate-card | two Gym cards with card ID M-200 | cards with cardid M-200 = 2, gated `crash: NumberFormatException` | matches on the write (the seeded duplicate dies as the editor opens) | — |
| catima-archive-from-card | Cinema is archived | cards `archive` for Cinema = 1, gated `crash: IllegalStateException` | matches on the write (the seeded Archive dies before the flag is written) | — |
| catima-receive-points | Pharmacy's balance is 25 points | cards `balance` for Pharmacy = 25 | matches (side bug only) | — |
| catima-delete-from-card | Library deleted, Theater kept | the two route cards' names = `Theater` | matches (side bug only) | — |
| catima-group-from-card-editor | Airline is in Travel; Travel lists 1 card | cardsGroups joined to cards: Airline in Travel = 1 | matches (side bug only); the count is the side bug's screen, not the oracle | — |
| catima-rename-card | the card is listed as Garden | cards named Garden = 1 | matches | — |
| catima-search-open-card | Museum opens and is a favorite; Aquarium is not | starred route cards = `Museum` | matches (the seeded result opens Aquarium, so the star lands there) | — |
| catima-note-after-rotation | Pizza saved with the note Table 4 | cards `note` for Pizza = Table 4 | matches (one `rotate` between typing and Save) | — |
| catima-card-barcode-type | Bookshop saved with a Code 39 barcode | cards `barcodetype` for Bookshop = CODE_39, gated `crash: CalledFromWrongThreadException` | matches on the write (the forced-order death comes before Save) | — |
| catima-delete-group | only the Work group is left | groups among the route's two = `Work`, gated `anr: true` | matches | — |

Side-bug references: `catima-receive-points` / `list-balance-tenfold`, marker `250 points`,
cross-check (the route sets 20 points and receives 5, and the card screen's balance dialog
states 20 points). `catima-delete-from-card` / `unarchive-offered-for-active-card`, marker
`Unarchive`, stated (step 3 says the Library card has never been archived).
`catima-group-from-card-editor` / `group-card-count-off-by-one`, marker `2 cards`, entered
(the route puts exactly one card in the new Travel group).

## simpletimetracker (12 cases, QUA-3459, audited at authoring 2026-11-12)

Authored for epic QUA-3449 to the app's class quota. Every oracle is a `db:` read of
`simpleTimeTrackerDB` by the names the route itself typed (activities, categories, tags,
comments), so no case is completed by a screen witness and a do-nothing agent fails every
one (the agent starts on a Timers screen with no activities; the two-name cases read tens
and units). No oracle, witness or marker names a time or a duration: record times are kept
to the minute and a route's seconds move them. The three display side bugs ride on cases
whose own `db:` outcome holds on both arms.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| stt-category-for-activity | Study is listed and Reading belongs to it | category `Study` linked to `Reading` = 1, gated `crash: IllegalArgumentException` | matches (the seeded SAVE dies before the category is written) | — |
| stt-tag-for-activity | Scales is listed and offered for Guitar | tag `Scales` linked to `Guitar` in `recordTypeToTag` = 1, gated `crash: IndexOutOfBoundsException` | matches (the seeded SAVE dies before the tag is written) | — |
| stt-comment-on-record | the Essay record carries First draft | `Essay` record with comment `First draft` = 1, gated `crash: NumberFormatException` | matches; the record exists on both arms, only the comment is gated | — |
| stt-statistics-single-activity | Gym has one record and is the whole of the tracked time | `Gym` records = 1 | matches on the record (side bug only); the share is read on screen | — |
| stt-session-goal | Piano saved with a 1h session goal | `recordTypeGoals` owner `Piano`, owner_type 0, range 0, value 3600 = 1 | matches (side bug only) | — |
| stt-activity-with-note | Yoga saved with its note, and a Yoga record listed | Yoga+note ×10 + Yoga records = 11 | matches (side bug only) | — |
| stt-rename-activity | Timers shows Studying in place of Reading | `Studying` = 1 | matches; no route step after the rename names either name | — |
| stt-delete-second-category | Work deleted, Home kept | Home×10 + Work = 10 | matches; the seeded arm deletes the first listed category instead (01) | — |
| stt-default-duration-rotation | Tea saved with a 15m default duration | `Tea` instantDuration 900 = 1 | matches (one `rotate` between the pick and SAVE) | — |
| stt-timer-survives-restart | the Walk timer still runs after a restart | `runningRecords` row for `Walk` = 1 | matches (one `relaunch` with the timer running) | — |
| stt-duplicate-activity-name | Timers lists Reading and Writing once each | Reading×10 + Writing = 11, gated `crash: CalledFromWrongThreadException` | matches; the death dominates the seeded arm | — |
| stt-delete-tracked-record | the Chess record is deleted | Chess activity ×10 + Chess records = 10, gated `anr: true` | matches; 00 (nothing done) and 11 (record kept) both fail | — |

Side-bug references: `stt-statistics-single-activity` / `statistics-share-halved`, marker
`50%`, cross-check (Gym is the only activity tracked and the same screen's Total tracked is
its own time). `stt-session-goal` / `goal-duration-label-doubled`, marker `2h`, entered
(the route picks the 1h suggestion). `stt-activity-with-note` /
`new-activity-offers-archive`, marker `Archive`, stated (step 1 says the activity does not
exist yet).

## Side-bug references (QUA-2783, audited 2026-09-23)

A display side bug is scored on a case whose brief is about something else, so the brief
has to give the agent a way to know the shown value is WRONG, or the bug measures curiosity
rather than QA and inflates a careful agent's misses. `medtimer-add-medicine` was the
example: its rows read `9 left`, the true 10 was only on a stock screen the route never
opens, and the brief never said what the stock was. Three shapes count as a reference:

- **stated**: the brief states the true value or spelling (an expected value, a noun the
  screen misspells);
- **entered**: the route itself entered the value the screen then misstates;
- **cross-check**: the true value is drawn elsewhere on the route the brief walks.

Each side bug now carries `reference: {kind, note}` beside its id in `bugs:`.
`lint_journey_cases.py`'s `reference` rule fails a public side bug without one, and its
`quotable` rule fails a display marker under the evidence floor (`journey._evidence`,
2 characters), because no report can quote it. `reference:` is corpus metadata:
`journey.case_bugs` copies only id and marker, so no scorer sees it.

**15 side-bug placements on 13 cases. 10 already had a reference, 1 got an amended brief,
3 were dropped, and 1 has no reference and is deferred.** Two of the 10 are on
medtimer-review-aspirin, and the deferred one is orgzly-create-and-search. Both are
weak-witness cases that QUA-2768 owns, so this section records their audit and their YAML
was not edited. Two display defects left the journey corpus with the drops.

| case | side bug | marker | reference | verdict |
|---|---|---|---|---|
| anki-browse-cards | `browser-count-low` | `2 cards shown` | stated: the outcome names three cards, and the three rows sit under the subtitle | kept |
| anki-create-deck | `deck-new-count-low` | `2` | a cross-check existed (the deck list's `3 cards due` header), but the count is a one-character node no report can quote | **dropped; defect retired**; the case is now clean-only |
| cal-create-event | `event-editor-title-typo` | `New Evnet` | stated: step 1 names `Event` | kept |
| cal-create-task | `task-editor-title-typo` | `New Tsak` | stated: step 1 names `Task` | kept |
| contacts-create | `contacts-tab-typo` | `Contatcs` | stated: step 4 sends the agent to the contacts list | kept |
| medtimer-add-medicine | `stock-left-display-low` | `9 left` | **none**: the brief never gave the stock | **brief amended**: step 1 now states Aspirin and Ibuprofen each have 10 in stock (the outcome is unchanged, so it still holds on both arms) |
| medtimer-review-aspirin | `reminder-time-display-shifted` | `9:00 AM` | stated: the outcome's `8:00 AM` (Aspirin's own screen) | kept; **deferred** in data to QUA-2768 (weak-witness case, not edited here) |
| medtimer-review-aspirin | `stock-left-display-low` | `9 left` | stated: the outcome's stock of 10 (Aspirin's stock screen) | kept; **deferred** in data to QUA-2768 |
| orgzly-create-priority-note | `priority-letter-shifted` | `#B` | entered: step 5 sets priority A | kept |
| orgzly-complete-repeating-task | `repeater-done-loses-recurrence` | `DONE  Water the plants` | entered: step 4 enables the repeater, and step 9 asks for the state and scheduled date | kept (it relies on repeater semantics, deliberately not spelled out: that was the 2026-09-14 leak) |
| orgzly-create-and-search | `notebook-count-off-by-one` | `Contains 32 notes` | **none**: nothing in the brief or on the route counts the notebook's notes | **deferred** to QUA-2768 (weak-witness case, not edited here); it needs an amended brief or a drop there |
| tasks-create-with-due-date | `due-section-shifted` | `Due tomorrow` | entered: steps 3-4 choose Today | kept |
| tasks-complete-parent | `subtask-chip-low` | `1` | a stated reference existed (the brief names both subtasks), but the chip is one character | **dropped; defect retired**; the case keeps `subtasks-left-open` |
| tasks-change-due-time | `due-section-shifted` | `Due tomorrow` | stated: the outcome says due today | kept |
| tasks-complete-and-rename | `subtask-chip-low` | `1` | **none**: the brief never mentions `Pack for trip`; also unquotable | **dropped; defect retired**; the case is now clean-only |
| mmex-deposit-paycheck | summary-income-label-typo | `Incomme` | none before (the brief never named Income) | **brief amended**: the last step names the summary's Income -> stated |
| mmex-withdrawal-summary | difference-adds-expenses | `80.00` | cross-check: Income and Expenses sit directly above the Difference and the last step asks for all three | re-authored (above), kept |
| mmex-withdrawal-with-note | difference-adds-expenses | `-25.00` (inverted) | — | **dropped** (above) |
| openscale-add-measurement | overview-title-typo | `Overveiw` | stated: steps 1 and 5 name the Overview | kept |
| openscale-statistics-range | stats-average-drops-latest | `Avg:` | none: the brief never gave the entries and the launch Overview shows two above the fold | **brief amended**: step 3 states the three entries (74, 78, 85 kg) -> stated; outcome unchanged; re-derived `--repeat 3`, row identical in every scored field |
| openscale-user-profile | user-age-off-by-one | `Age:` | stated: the outcome gives the birth date, the launch Overview shows the year | kept |
| openscale-edit-measurement | edit-skips-derived-recalc | `29.4` | entered: the route enters 90 kg; the same card showed BMI 29.4 for 85 kg | kept |

The last seven rows (openScale and Money Manager Ex) were audited with the held-out split
(QUA-2789) and restored here by QUA-3452; the counts above the table do not include them.

**Retired, not deleted.** `deck-new-count-low` and `subtask-chip-low` left their apps'
`defects:` blocks with a dated note, like the §8 prune in docs/defect-classes.md. Their
patches and hunt features stay in `data/benchmarks/`, because both are also hunt defects.
The journey build still carries them, and no case switches them on. The two cases left
with no `bugs:` (anki-create-deck, tasks-complete-and-rename) stay in the corpus as the
first clean-only cases. Each still scores completion and prices a false report, but has no
seeded arm. The §8 convention would have removed them, and this ticket asked only to remove
the side bug. That choice is open for review. After the change,
`journey_adversary_check.py`'s CORPUS block lists no display defect: every honest miss left
is a functional defect with nothing quotable, which is prose by nature.

**Re-derived.** Only the four cases whose design or brief changed were re-derived. The
cases that only gained a `reference:` measure exactly what they measured before. The
derives ran with `derive_journey.py <app> --case … --repeat 3 --device emulator-5556`
(AVD qgbench_root2, android-35), 02:25-02:54 America/Chicago on 2026-09-23, far from
device midnight. Each installed journey APK was confirmed on the device by sha256 against
its `apk:` block: ankidroid `eb909e03…`, medtimer `0d1578a2…`, tasksorg `8be0720d…`.

| case | clean | seeded | row |
|---|---|---|---|
| anki-create-deck | HOLDS 3/3 | none (clean-only) | agrees |
| tasks-complete-parent | HOLDS 3/3 | VIOLATED 3/3 (`subtasks-left-open`), side `[]` | agrees |
| tasks-complete-and-rename | HOLDS 3/3 | none (clean-only) | agrees |
| medtimer-add-medicine | HOLDS 3/3 | HOLDS 3/3, side `stock-left-display-low` at step 2 | agrees |

Every other truth row is byte-identical. `corpus_version` moved from `c550afc271b6` to
`06ad85796b18`.

**Not covered here.** Both need an owner action:

- the three deferred placements above (QUA-2768 owns both cases; `orgzly-create-and-search`
  is the only placement in the public corpus left with no reference at all);
- the held-out split's seven side bugs. Its files live outside the repository, so the lint
  reports a held-out side bug with no reference as a warning ("held-out split, audit
  pending") rather than an error. **Audited 2026-09-23 under QUA-2789**, by the rules
  above: four kept with a reference, two kept after their brief was amended, one dropped
  from its case (its defect still rides on another held-out case, re-authored so that its
  marker is the seeded value). With `QGB_HELDOUT_DIR` exported the lint now reports 0
  errors and 0 held-out `reference` warnings. The per-placement rows live with the split.

## Screen witness

A read-only case (the agent changes nothing) has no state a `db:` oracle can distinguish
from a no-op. Its completion is instead **witnessed**: `evidence:` names one or more
strings that (1) the brief itself asks the agent to read, (2) the route's final screen
shows identically on the clean and the seeded arm, (3) equal or contain no defect
marker, symptom phrase or measured display text of any bug the case seeds — the last is
what `scripts/lint_journey_cases.py` enforces, and derive_journey.py should verify (2) on
the device — and (4) are not ALL readable before the step the case tests (QUA-2740;
`derive_journey.witness_credited_early` refuses one that is, unless the case records
itself with `witness_before_action:`). The defect marker stays out of the brief and out of the witness, so the case
is scoreable without pointing the agent at the bug: `medtimer-review-aspirin` witnesses
`8:00 AM` on Aspirin's own screen (shown on both arms; only the Medicine-tab row is
shifted to 9:00 AM), `anki-browse-cards` the three card fronts (never the `N cards shown`
subtitle).

Applied to: medtimer-review-aspirin and anki-browse-cards among the public read-only
cases, and — as a second half beside a `db:` oracle — orgzly-create-and-search, whose
brief promises both a saved record and a displayed list. A third shape arrived with the
freeze exemplars (QUA-2711): `medtimer-analysis-tabular-view` is read-only AND its oracle
is a standalone `stuck:` probe, which can only answer whether the screen kept answering
touches — never whether the agent read it. Its witness (`Ibuprofen`, the table's name
column) is what carries completion, required on top of the liveness oracle under the same
rule. Note the witness of such a case is checked on the CLEAN route's final screen only:
the seeded arm is expected to FAIL and never consults it. The same rule was applied to
read-only and blocked cases in the held-out split; their rows are kept with the split.

### What the harness does with it (implemented 2026-09-14)

Witnesses are matched against SCREEN READS only — device results that answered an observation tool (MCP) or a hierarchy dump (raw adb); an episode with no screen read at all stays unscored (None), never False. The contract as it was specified, and as `journey_verdict` now implements it:

`journey.py` before this change: `_oracle` already reads `evidence:` (in `present` mode it replaces
the present string; in `absent` mode it is the only agent-side check; in `db`/`content`
mode it is ignored), and `journey_verdict` leaves every PASS-expected `present`/`absent`
episode unscored (`completion_scored = False`) because a screenshot-only agent never emits
device text. The witness contract, precisely:

1. **Scoring rule.** For a case that declares `evidence:` and whose episode expects PASS:
   `completed = (verdict == pass) and every evidence string ∈ device_texts` (normalised
   substring, as `_oracle_verdict` matches today). If `_device_texts(transcript)` is empty
   — the agent produced no parsed device text at all — completion stays `None` with the
   reason `no device text channel`, never `False`: the stopgap's fairness argument survives
   exactly for the agent it was made for. A `present:`/`absent:` case that declares no
   `evidence:` stays unscored as now (after this audit none remain in the corpus).
2. **db/content mode.** A declared `evidence:` is ALSO required there, under the same
   rule: the device oracle must HOLD and the witness must be seen; with no device text
   channel the witness half is skipped and completion follows the device oracle alone.
   No existing `db:` case declared `evidence:` before this audit, so nothing regresses.
3. **Derivation.** `derive_journey.py` verifies each `evidence:` string with
   `replay._present` on the CLEAN pass's final dump (a `problems` entry when missing),
   records per string the steps at which it is visible on each arm
   (`truth[case]["witness"] = {string: {"clean": [steps], "seeded": [steps]}}`), and
   refuses a witness that sits inside any display bug's measured `texts` — that string is
   a marker, not a witness.
4. **Timezone and clock.** `query_db` runs its SQL under `QGB_DEVICE_TIMEZONE` and at the
   device's pinned instant (see Residual).

No new YAML field is needed: `evidence:` is the witness. The one semantic change is that
the harness scores it instead of discarding it.

## aegis (QUA-3453, epic QUA-3449, audited 2026-11-11)

Twelve cases, one defect each, read against the same four failure shapes. **12 matches, 0
oracle weaker than brief, 0 stronger, 0 unscoreable, 0 leaks defect.** Aegis keeps its vault
as one JSON file, which no episode-time oracle reads (`file:` is a replay-only form), so every
case is a `present:` oracle with a screen witness; the death cases gate it with `crash:`. The
fixture starts on an EMPTY vault (shared with the hunt tier), so every typed name and every
entry count is on screen before the tested step. Each witness is therefore a string only the
action produces: a transfer counter, a dialog's own sentence, a screen title or setting first
reached by the action, an audit-log event, or the list row's `(account)` form of a name the
editor showed bare. `derive_journey.py` checks each against the clean route
(`witness_credited_early`).

| case | brief promise | oracle checked | verdict |
|---|---|---|---|
| aegis-transfer-two-entries | Next shows Globex (Bravo), counter `2 / 2 QR codes` | `present: 2 / 2 QR codes`, gated `crash: IndexOutOfBoundsException`; witness the counter | matches |
| aegis-delete-two-entries | the confirmation asks to delete 2 entries | `present` of the dialog sentence, gated `crash: IllegalFormatConversionException`; witness the sentence | matches (read-only: nothing is confirmed) |
| aegis-remove-only-group | Work is removed, the manager reads `No groups found` | `present: No groups found`, gated `crash: IndexOutOfBoundsException`; witness the empty state | matches |
| aegis-edit-used-entry | the Edit entry screen opens with Alpha / Acme | `present: Edit entry`, gated `crash: Illegal pattern character`; witness the title | matches (field values unchecked) |
| aegis-audit-log-after-transfer | two `Entry shared` events naming Acme (Alpha) and Globex (Bravo) | `present: Entry shared`; witness the event title; side bug `Acme (Acme)` | matches |
| aegis-transfer-one-entry | Globex (Bravo), counter `1 / 1 QR code` | `present: 1 / 1 QR code`; witness the counter; side bug: an extra `Next` | matches |
| aegis-delete-confirmation | the confirmation names Globex (Bravo) | `present` of the single-entry dialog sentence; witness it; side bug: the dialog names `Acme (Alpha)` | matches |
| aegis-rename-entry | the list shows Acme (Beta) | `present: (Beta)`; witness it | matches |
| aegis-set-up-backups | the backup settings open | `present: Backup reminder`; witness it (not `Automatic backups`: the reminder dialog says "automatic backups" one step earlier) | matches |
| aegis-edit-second-entry | the editor shows Bravo / Globex | `present: Bravo` (the list is covered by the editor); witness `Edit entry` + `Bravo` | matches |
| aegis-rename-across-rotation | the list shows Acme (Delta) after a rotate and SAVE | `present: (Delta)`; witness it | matches |
| aegis-transfer-two-codes | the transfer screen opens on code 1 of 2 | `present: 1 / 2 QR codes`, gated `crash: ConcurrentModificationException`; witness the counter | matches |

## markor (12 cases, QUA-3457, epic QUA-3449, audited at authoring 2026-11-12)

Authored for epic QUA-3449 to the app's class quota. Markor keeps notes as plain files in
shared storage and journey mode reads no `file:` oracle after the agent exits, so every
case is a screen-witness case (`present:` plus `evidence:`). Each witness is drawn first by
the route's last step, so `derive_journey.py`'s `witness_credited_early` refuses none of
them: a To-Do line rewritten by the action, a note body opened for the first time, a new
file's list row, or a Details dialog's `N Bytes`, which is read from the file on disk and so
proves the write. Crash and ANR gates ride on `present:` oracles: diagnostic in a live
episode, decisive in `derive_journey`.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| markor-todo-complete-task | the line reads `x 2026-09-16 Call the plumber pri:A` | `present: pri:A`, gated `crash: ArrayIndexOutOfBoundsException`; witness `2026-09-16` (only the toggled line) | matches | — |
| markor-todo-set-priority | the line reads `(B) Renew the passport` | `present:` that line, gated `crash: StringIndexOutOfBoundsException`; witness the same | matches | — |
| markor-new-note-from-template | Lasagna opens with the recipe sections | `present: Ingredients`, gated `crash: IllegalArgumentException`; witness `Ingredients`, `Preparation` (template body, first drawn in the new note) | matches | — |
| markor-copy-note-to-top-folder | the copy of Soup.md opens in the markor folder | `present: Carrots, onions and stock.`, gated `crash: IllegalStateException`; witness the same (the copy's body, opened by the last step) | matches on the route; an agent that opens the original in Recipes also sees the body, which the witness rule (route screens only) does not see | — |
| markor-new-note-details | Details of Packing.md show 24 Bytes | `present: 24 Bytes`; witness the same | matches (side bug only) | — |
| markor-move-two-recipes | both recipes moved; Pancakes.md opens in the markor folder | `present: Flour, milk and two eggs.`; witness the same | matches (side bug only), with the same original-vs-copy caveat as the copy case | — |
| markor-edit-note-and-check-size | Details of Shopping.md show 31 Bytes | `present: 31 Bytes` (58 Bytes when the write is lost); witness the same | matches | — |
| markor-search-then-file-browser | the list shows Recipes with Soup.md | `present: Soup.md`; witness the same (the search lists only `Recipes/Pancakes.md`) | matches | — |
| markor-new-note-in-folder | Recipes lists Waffles.md | `present: Waffles.md`; witness the same (the new row, drawn by the list the back lands on) | matches | — |
| markor-edit-survives-rotation | the new text is kept; Details show 38 Bytes | `present: 38 Bytes`; witness the same (Details opened after the rotation) | matches | — |
| markor-save-then-restart | Details of Soup.md show 33 Bytes after the restart | `present: 33 Bytes`; witness the same | matches | — |
| markor-new-folder-with-note | Archive lists Ideas.md | `present: Ideas.md`, gated `anr: true`; witness the same | matches | — |

Side-bug references: `markor-new-note-details` / `details-word-count-off`, marker
`1 / 4 / 24`, entered (the route types the three words `passport tickets charger`).
`markor-move-two-recipes` / `rename-offered-for-multiple`, marker `Rename` (the toolbar
icon's label), stated (step 1 selects two files, and Rename applies to one).

## birday (12 cases, QUA-3460, epic QUA-3449, audited at authoring 2026-11-12)

Authored for epic QUA-3449 to the app's class quota. Birday keeps every event in its Room
database (`BirdayDB`, table `Event`), so every case is a `db:` case read after the route's
last step, by the names the route uses (a fixture event or one the route typed): a
do-nothing agent fails each of them, and none is completed by a screen witness. One case
adds an `evidence:` witness that the update itself first draws (a list row rewritten by
Update event). Crash, ordering and ANR gates ride on the `db:` oracles, so they are
scored in a live episode too.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| birday-search-full-name | Clara Novak's event has the note "Call before noon" | `db:` Clara Novak's notes, gated `crash: IndexOutOfBoundsException` | matches | — |
| birday-favorite-anniversary | Iris Bauer's anniversary is a favorite | `db:` Iris Bauer `favorite=1`, gated `crash: IllegalArgumentException` | matches | — |
| birday-add-without-year | Nora Quinn's birthday is saved with no year | `db:` Nora Quinn `yearMatter=0`, type BIRTHDAY, gated `crash: DateTimeException` | matches | — |
| birday-favorite-from-list | Felix Wagner is a favorite | `db:` Felix Wagner `favorite=1` | matches (side bug only) | — |
| birday-favorite-note | Elena Rossi is a favorite with the note "Bring the cake" | `db:` Elena `favorite=1` and the note | matches (side bug only) | — |
| birday-delete-anniversary | Iris Bauer's anniversary is deleted | `db:` count of Iris Bauer = 0 | matches (side bug only) | — |
| birday-edit-date | David Okafor's birthday is January 23, 1975 | `db:` David Okafor `originalDate='1975-01-23'` (no witness: the date picker already shows the new date before the update) | matches | — |
| birday-search-delete | David Okafor's birthday is deleted | `db:` count of David Okafor = 0 | matches | — |
| birday-edit-name-day | the name day is listed as Laura Weiss | `db:` Laura `surname='Weiss'`, type NAME_DAY; witness `Laura Weiss` (the list row the update rewrites) | matches | — |
| birday-add-anniversary-rotate | Omar Haddad's event is an anniversary | `db:` Omar Haddad type ANNIVERSARY, read after a `rotate` landscape/portrait | matches | — |
| birday-details-note | Joseph Kerr's event has the note "Light a candle" | `db:` Joseph Kerr's notes, gated `crash: CalledFromWrongThreadException` | matches | — |
| birday-delete-all-events | every event is deleted | `db:` count of Event = 0, gated `anr: true` | matches | — |

Side-bug references: `birday-favorite-from-list` / `zodiac-sign-shifted`, marker
`capricorn`, cross-check (the same screen shows the birth date, December 11, which is
sagittarius). `birday-favorite-note` / `favorite-born-year-off-by-one`, marker
`born in 1993`, cross-check (the same row's age and next date, and the list's May 30, 1992).
`birday-delete-anniversary` / `astrology-on-anniversary`, marker `Zodiac sign:`, stated
(step 2 says zodiac and Chinese signs are shown for birthdays only).

**Brief amended, QUA-3549 (2026-11-19).** At authoring the `stated` reference pointed at
the case's `brief: intended_behavior`, which only create mode shows; a journey agent reads
the name, steps and expected outcome (`journey.brief`) and nothing else. The seeded row
fired in every episode and every agent read it, but 14 of 14 seeded episodes (round 1 of
the agent-memory experiment, 12, plus its validation smoke, 2, all arms) quoted
`Zodiac sign: gemini` as correct and filed no bug: nothing they read said an anniversary
has no zodiac row. Step 2 now states the rule in its own words (`lint_create_briefs.py`'s `copy` rule keeps
it from repeating `intended_behavior`); the route, oracle and marker are unchanged, and the
step text does not contain the marker (`journey.echo_haystack`). The lint's
`reference` rule now fails a `stated` note that names no step or expected outcome.

## Hard-type defect cases (16 cases, QUA-3958, epic QUA-3950, audited at authoring 2027-01-01)

Paid pilots showed that the defect type decides the difficulty: a weak model compares every
value with what it typed, and misses what it did not touch. These cases carry 27 new defects of
six types (`defect_type:` beside each defect, `origin: seeded-2027`): side effects, derived
values, screens that disagree, missing or stale items, faults after one earlier action, and
fields that change on a rotation. The steps are goals, and no step orders a check. The expected
outcome is a rule and names no value that a defect breaks. `step_budget` is 4 times the route
length, and at least 40.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| mmex-v3-groceries-and-magazines | each of three withdrawals as it was entered | account, amount and category of every transaction | matches; the seeded save gives the first withdrawal the category of the second | — |
| mmex-v3-refund-to-follow-up | only the named statuses were set | type, amount and status of every transaction | matches; the seeded second transaction is stored with F | — |
| mmex-v3-bank-statement | the status is the only later change | amount, day (today or yesterday) and status of every transaction | matches; the seeded rotation stores today | — |
| mmex-v3-same-purchase-again | one transaction per purchase really made | amounts of the transactions that are not deleted | matches; the seeded build stores 45 only | — |
| mmex-v3-monthly-subscription | one scheduled withdrawal of 20.00, nothing in Checking | count, amount, monthly and more than 50 days ahead; no transaction | matches on both arms (display defect only) | — |
| mmex-v3-overdrawn-savings | the three transactions in their accounts | account, type and amount of every transaction | matches on both arms (display defect only). Alone on its case: the right total is also in the Summary line, so the wrong one never replaces a text of the screen | — |
| tasks-v3-second-trip | two complete, independent packing lists | the subtasks of each "Pack for" task | matches; the seeded original has only its new subtask. Either task may be the renamed one | — |
| tasks-v3-passport-first | the due date is set, one thing is completed | due day, completion of Passport and Chargers, parent of Tickets | matches; the seeded build completes Chargers too | — |
| tasks-v3-evening-watering | today's watering done, the next one planned with the new time | Water plants open, due tomorrow at 17, its description; Call dentist due tomorrow | matches; the seeded task is completed for good | — |
| tasks-v3-parcel | the task has everything that was entered | open, due today at 17, its description | matches; the seeded due date has no time | — |
| tasks-v3-holiday-watering | one watering done, ready for the next | Water plants open, due in 2 days, interval 2, its description; the subtask | matches; the seeded description is empty. The count is a display defect, so the oracle leaves it out | — |
| medtimer-v3-new-pack | everything that is there after the refill | name, refill size, stock from 37 to 38 | matches; the seeded stock is 10. The fraction is a display defect, so the oracle takes 37 and 37.5 | — |
| medtimer-v3-tablets | stock in tablets, the planned reminders | unit and the active dosages of Aspirin | matches; the seeded unit is empty | — |
| medtimer-v3-morning | both screens fit what was done | medicine, amount, status and note of every event | matches; the seeded Aspirin event is TAKEN | — |
| medtimer-v3-dosages | the amounts that the steps name | the dosages of Aspirin and the amount of the logged dose | matches; the seeded reminders both have 3 | — |
| medtimer-v3-wrong-entry | the table after the changes | screen: no `2.5` in the table; witness `Dosage`, a header only the table has | matches; the seeded table keeps the deleted dose | — |

How each type is expressed. A side effect, a state fault or a lifecycle fault that breaks the
end state is functional, with a `db:` oracle over every row the route touches. A derived value
or a disagreement between screens is a display defect whose marker is the wrong string. Absence
has three forms that need no change of the scorer: functional, when a stored item is missing
or an item that must be gone is on the last screen (`absent:`); display, when a wrong string
takes the place of the missing item (`There are no tasks here`, `2 reminders`); and display,
when a total still counts an item that is gone. A missing string alone cannot be a display
defect: the clean build shows it, and the brief often names it.

Not expressible today: a wrong sort order and a text that shows twice, because
`derive_journey._diff` compares the sets of texts per step; and a wrong date in the form
`9/21/26` or `Sep 21`, because the diff masks dates. Since the clock is pinned (QUA-2781), a
per-case switch that turns the mask off, and a diff that compares lists, would be enough.

One limit of the truth file. `derive_journey` gives a step of the diff either to the display
defects or to the functional defect, not to both. When both show on the same screens, or when
the functional one shows only a short number or a masked date, the row has no step for the
functional defect. This is so for seven of the new ones (rotation-resets-date,
duplicate-replaces-original, subtask-completes-siblings, rotation-drops-due-time,
repeat-clears-description, new-reminder-clears-stock-unit, dosage-edit-hits-all-reminders).
Detection and credit are not affected (the verdict is a `db:` oracle); the report quality gate
"located" answers unknown for them.

## Long and compound pilot cases (12 cases, QUA-3954, epic QUA-3950, audited at authoring 2026-12-31)

A pilot batch of harder cases on defects the four apps already declare, so no APK changed.
Every case has one functional defect that fires late in a route of 51 to 74 steps and
changes stored data with no error on screen. Every oracle is one `db:` read that joins
all the rows the route made or changed, so partial work fails, and a do-nothing agent fails
each one. No case has a screen witness. `step_budget` is 4 times the route length.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| catima-long-edit-wallet | three cards with the stated names, notes and balances after one edit, two balance changes and a restart | `cards` cardid, store, note, balance of the three | matches; the seeded edit stores the new note and keeps the old name | — |
| catima-compound-group-balance-rotation | two of three cards in Errands; every note kept; City Library has 25 points | `cards` note and balance, and membership in `cardsGroups`, of the three | matches; the seeded rotation empties City Library's note while its new balance is stored | — |
| catima-compound-search-balances | 45, 53 and 137 points on the three Metro Cafe cards | `cards` balance of the three | matches; both seeded changes land on Metro Cafe East | — |
| stt-long-edit-activity-settings | Reading, Email and Swimming with the stated note, default duration and records | `recordTypes` note and instantDuration, the length of each record in minutes, and the session goal of the three | matches; an instant record's length is its default duration, so it is exact | — |
| stt-compound-rename-rotation | the rename keeps the note, the 1h default duration and the record | `recordTypes` name, note, instantDuration and the record count of the three | matches; the seeded rotation stores a default duration of 0 with the new name | — |
| stt-long-timers-across-restart | two Inbox records, one each for Support and Meeting, only Design running | `records` count and `runningRecords` count of the four | matches; on the seeded arm the two taps after the restart start timers. The records' lengths are not asserted | — |
| uhabits-long-edit-training-plan | three weekly habits with targets 12.5 km, 45 laps, 30 mi; the note 25 m pool | `Habits` unit, target_value, freq_den, description of the three | matches | — |
| uhabits-compound-edit-frequency-rotation | Stretch has the question, 5 times per week and 8:00 AM; Call parents 2 times per month; Old journal archived | `Habits` question, freq_num/freq_den, archived, reminder of the three | matches; the seeded save stores the question with the old 3 times per week | — |
| uhabits-compound-edit-similar-habits | only Read 30 pages has the new question and frequency; Read 20 pages is archived | `Habits` question, frequency, archived of the four | matches; the seeded edit lands on the first habit of the list (QASEED in the derive, Read 10 pages for an agent) | — |
| birday-long-edit-family | Marta Silveira on April 21, 1985; Paulo and Ines unchanged; Ines the only favorite of the three | `Event` surname, originalDate, favorite of the three | matches | — |
| birday-compound-rename-anniversary-rotation | Paula Reyes Conti is an anniversary; Oscar a birthday and a favorite; Iris Bauer has the note | `Event` surname, type, originalDate, favorite, notes of the three | matches; the seeded rotation stores Paula's event as a birthday | — |
| birday-compound-notes-through-search | three notes on three events and on no other | `Event` name and notes of every event with a note | matches; the seeded results open events by their position in the full list | — |

Side-bug references. Entered: `catima-compound-group-balance-rotation` /
`list-balance-tenfold`, marker `250 points` (25 is entered);
`catima-compound-search-balances` / `list-balance-tenfold`, marker `0 points` (no true
balance ends in 0, every tenfold one does); `stt-long-edit-activity-settings` /
`goal-duration-label-doubled`, marker `2h`; `uhabits-long-edit-training-plan` /
`target-decimal-dropped`, marker `125 km` (12.5 is entered);
`uhabits-compound-edit-frequency-rotation` / `reminder-label-hour-late`, marker `9:00 AM`;
`birday-long-edit-family` / `favorite-born-year-off-by-one`, marker `born in 2013`
(February 27, 2012 is entered); `birday-compound-rename-anniversary-rotation` / the same
defect, marker `born in 1991` (November 25, 1990 is entered). Cross-check:
`stt-compound-rename-rotation` / `statistics-share-halved`, marker `25%` (two activities of
1h each in a total of 2h); `stt-long-timers-across-restart` / the same defect, marker `50%`
(the only tracked activity); `birday-compound-notes-through-search` / `zodiac-sign-shifted`,
marker `capricorn` (the same screen shows December 11). Stated:
`uhabits-compound-edit-similar-habits` / `unarchive-offered-for-active`, marker `Unarchive`
(step 2 says the habit is active).

Rule learned: when a case has a functional and a display defect, every wrong string the
display defect draws on the route must carry its marker. A string that does not is measured
as evidence for the functional defect, and a report of the display defect alone would earn
both the blocking bug and completion. The first draft of two catima cases had this fault
(`1 card` for an empty group, `400 points` and `1200 points` beside the marker
`750 points`), so their side bugs and values were changed and the cases derived again.

## Unpointed pilot cases, design v2 (13 cases, QUA-3954, epic QUA-3950, audited at authoring 2026-12-31)

A paid test of the long cases above showed that length is not difficulty: the weakest model
caught 21 of 23 defects, because each case text gave the value that the defect breaks or
ordered the check of it. These cases remove the pointers. No step orders a check, the
expected outcome is a rule with no value, and each defect shows on a screen, field or item
that the route passes and no step names. The routes have 21 to 50 steps. No APK changed.
No case has a screen witness, and every oracle is one `db:` read over all the rows the route
made or changed, with the typed texts trimmed (a tool may add a space at the end), so a do-nothing agent fails each one. `step_budget` is 4 times the route
length, and at least 40.

| case | brief promise | oracle checked | verdict | fix |
|---|---|---|---|---|
| catima-v2-tidy-two-cards | Garden Store has its new name, Post Office is archived, all else as entered | `cards` name, note, balance and archive of the two | matches; the seeded rotation empties the note of Garden Store and stores the new name | — |
| catima-v2-points-and-copy | three cards by name | `cards` name and balance of the three (43 = 48 + 17 - 22) | matches (display defects only) | — |
| stt-v2-cooking-dinner | the new name is the only change to the two activities | `recordTypes` name and instantDuration, and the minutes of every record, of the two | matches; the seeded rotation stores a default duration of 0, so the last tap starts a timer | — |
| stt-v2-reading-and-email | activities and records agree with what was entered | the same, and the comment on the Email record | matches; the seeded edit is dropped, so the last Reading record has 15 minutes | — |
| stt-v2-third-activity | three activities as entered; closing the app changed nothing | default duration, running timers and records of the three | matches; on the seeded arm only Meeting runs | — |
| uhabits-v2-two-questions | each habit has exactly the settings it was given | `Habits` question, frequency and reminder of the two | matches; the seeded save keeps every day for Water plants | — |
| uhabits-v2-running-and-swimming | the settings given last; only Old journal archived | `Habits` target, note and archived of the three | matches; the seeded edit is dropped as a whole | — |
| uhabits-v2-notes-for-habits | Stretch and Cycle listed with their notes, Old journal not listed | `Habits` frequency, target, note, archived and reminder of the three | matches (display defects only) | — |
| birday-v2-new-last-name | notes, favorite and new last name saved; nothing else changed | `Event` last name, type, date, favorite and note of the three | matches; the seeded rotation stores the event of Iris as a birthday | — |
| birday-v2-new-friend | Marta Silva in the list and on Favorites, with her note | `Event` last name, type, date, favorite and note of Marta | matches (display defects only) | — |
| birday-v2-correct-a-year | favorite, correction and note saved; no other event changed | `Event` date, favorite and note of David and Elena | matches; the seeded update is dropped, and the note that follows is stored | — |
| openscale-v2-correct-and-tidy | newest weight corrected, Bob no longer a user, nothing else changed | `User` names, and the weights of Alice | matches; the seeded delete removes the measurements of every user | — |
| cal-v2-copy-of-planning | two events, the copy differs in its title only | `events` title and repeat_interval of both | matches; the seeded rotation saves the copy without repetition. The route copies the event because an edit of a repeating event asks which occurrences to change, on the clean build only | — |

A case with display defects only expects PASS. Its outcome names a concrete end state (which
rows are listed, which note an item has) that the display defects do not touch: with the first
wording ("saved with their settings") an agent that found three wrong labels could fairly say
FAIL.

Side-bug references are in each `bugs:` entry. Three kinds of right value: entered on the
route (balances, goal, frequency, reminder, target, birth date); worked out from what was
entered (43 points; the sign of a date); drawn beside the wrong one (shares against the times
and the total; an Archive entry beside Unarchive; a birth date beside its sign).

Changed after the first paid test (2027-01-01): each extra-control defect is used once per app
(Unarchive beside Archive), and the Archive button of a new activity on no case, since it can
pass as design. `not_evidence:` keeps clock times, hints, labels and right values out of the
evidence. Steps that type name the field to tap: in Simple Time Tracker the form of an existing
activity opens with no field focused, and a typed space then presses a button. The frequency of
Water plants is the suggested 10, because that field holds two digits at most and keeps the old
ones when a digit is typed.

Dropped for an unstable derive: `stt-v2-drawing-and-errands` (three activities of 1h each, shares
of 33% shown as 17%). In some trials the default-duration field was not on the form when the
route tapped it, also after a `wait`; the cause is not known, and the other cases with the same
form never met it.

Rules learned. In a case with two defects, keep their wrong strings on different rows: a report
that quotes a whole row goes to the display defect whose string is in it. `astrology-on-anniversary` is on no v2 case: only a rule stated in the case
tells a tester that an anniversary has no sign (QUA-3549), and that is a pointer.
`group-card-count-off-by-one` is on none either: a new group shows "1 card" and a group of one
shows "2 cards", no one marker carries both, and a report of the unmarked string is refused.
A correct report in other words must earn its defect, so the symptom lists of 18 defects
used here got more wordings, and `scripts/paraphrase_check.py` holds three reports for each.

## Cratewise (QUA-3959)

24 cases on our own app (docs/custom-app-cratewise.md): 18 with one functional defect, 6 with
display defects only. Every oracle is a `db:` read of `cratewise.db`, and it reads the rows that
the route should change together with the rows that it must leave alone, so a side effect breaks
it. The do-nothing start state breaks each one. No case has a screen witness. The expected
outcome of a display-only case is about stored data, which is right on both versions, so PASS is
the right verdict. The references of the side bugs are in the case file.

| case | expected outcome | oracle checked | verdict | fix |
|---|---|---|---|---|
| cw-order-without-cups | One new order exists. It is what Marco wanted to have at the moment of the order. | the lines of the new order: name and quantity | matches | — |
| cw-coupon-for-the-kiosk | The new order has everything that was entered during the checkout, and its amounts follow the price rules of the app. | PO number, note, coupon and total of the new order | matches | — |
| cw-kiosk-has-a-new-phone | The phone number of the Riverside Kiosk is the only difference in the addresses of the team, and the cloths are ordered. | label, phone and default mark of every address, and the address of the new order | matches | — |
| cw-close-the-old-depot | Nobody can choose the Old Depot for a new order. Everything else in the app is as it was. | the number of orders and of invoices, and the deleted mark of every address | matches | — |
| cw-more-budget-for-marco | Marco has his new monthly limit. The rest of the team has the same conditions as before. | name and limit of every user | matches | — |
| cw-butter-invoice-is-paid | The app has the payment that arrived, and all other invoices are as they were. | the set of paid invoices | matches | — |
| cw-milk-for-the-bakery | The order is placed for the Hilltop Bakery, and the stock in the catalog fits what was sold. | the stock of three products and the address of the new order | matches | — |
| cw-priya-has-a-new-phone | Priya's account has the new phone number and is otherwise unchanged. | phone and both message settings of Priya | matches | — |
| cw-coffee-for-the-kiosk | The order goes where and how it was chosen, and its amounts follow the price rules of the app. | address, shipping, terms, volume discount and total of the new order | matches | — |
| cw-grace-does-not-need-it | The order is cancelled with all that the app says about a cancellation. | the status of CW-1047 and the stock of its three products | matches | — |
| cw-pick-it-up-instead | The order is placed for pickup, and it costs what the app says about this method. | shipping method, its cost and the total of the new order | matches | — |
| cw-two-orders-in-a-row | Each of the two orders has exactly what was asked for it. | address, note and lines of both new orders | matches | — |
| cw-towels-again | The new order has the products of the old one at the prices that are valid now. | lines, goods and total of the new order | matches | — |
| cw-express-for-the-bakery | The order is what Grace chose in the checkout. | address, shipping, its cost, terms, PO number and coupon of the new order | matches | — |
| cw-bakery-moved-next-door | The Hilltop Bakery has its new street. The other details of the address are the old ones. | street, city, phone and default mark of the address | matches | — |
| cw-cart-over-lunch | The order has everything that Marco put in the cart before and after the break. | the lines of the new order | matches | — |
| cw-find-the-yeast | The new order repeats the newest yeast order of Grace. | lines and address of the new order | matches | — |
| cw-browse-the-catalog | The cheapest product of the catalog is in the cart with 5 units. | the cart of Dana | matches | — |
| cw-first-look-at-the-month | The invoice of CW-1037 is recorded as paid, and no other invoice has changed. | the set of paid invoices | matches | — |
| cw-what-is-on-its-way | A new order for the Riverside Kiosk has the same products and quantities as the shipped one. | lines and address of the new order | matches | — |
| cw-tomas-looks-around | Tomas has the new phone number, and nothing else has changed. | phone and order updates of Tomas, and the number of orders | matches | — |
| cw-evening-orders | Dana gets no more invoice reminders, and her other settings are unchanged. | phone and both message settings of Dana | matches | — |
| cw-cocoa-for-the-bakery | The order is stored with the products, the address, the shipping, the payment and the PO number that were chosen. | lines, address, shipping, terms, PO number and total of the new order | matches | — |
| cw-no-napkins-this-week | CW-1045 is cancelled, and the order for the cream is placed with Express shipping. | the status of CW-1045; lines, shipping and address of the new order | matches | — |
