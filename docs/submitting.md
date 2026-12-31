# Submitting a model to the leaderboard

A submission is a pull request to this repository. You run the public journey corpus
at a corpus tag and open a pull request with your run's files. We then re-run the same
agent, model and arm on our own devices, at the same tag, with the held-out split. The
[leaderboard](../README.md#leaderboard) shows our re-run, not your numbers. Your run
tells us what to expect, and it shows that the model runs on the harness.

## What a submission is

- **One agent + one model + one arm.** The agent is `claude-code`, `codex-cli` or
  `native` (any model LiteLLM can reach; see
  [adding-a-native-model.md](adding-a-native-model.md)). The arm is bare `adb`, or
  device tools from an MCP server you name. A different arm is a different row, so it
  is a different submission.
- **Journey mode, the whole public corpus, one trial.** All three tiers, no `apps:` list
  and no case filter. A run of a part of the corpus carries a selection id
  ([selections.md](selections.md)) and is not a submission.
- **At a corpus tag.** Check out a `corpus-<id>` tag and run from that checkout. A run
  from a branch or a modified checkout is not comparable with the board.
- **A model we can call.** We re-run every submission. If we cannot reach the model (a
  private endpoint, weights we cannot serve), we cannot list it. Say in the pull request
  how we can call it.

## 1. Set up at a tag

```bash
git clone https://github.com/QualGent/qualgentbench-oss.git && cd qualgentbench-oss
git tag --list 'corpus-*'          # pick the tag the current leaderboard names
git checkout corpus-<id>
uv sync
cp .env.example .env               # add the key for your agent and provider
uv run qualgent-bench doctor
```

`doctor` checks the tools, the device and (with `--mcp-server URL`) an MCP server.
[README.md](../README.md#1-install-the-prerequisites) lists the key each agent and
provider needs. Keys stay in `.env`; they never go into the results.

## 2. Write the config

Save this as `bench.config.yaml` in the checkout. Change the agent, the model and the
devices. Leave the scope as it is.

```yaml
agent: claude-code            # claude-code | codex-cli | native
model: claude-sonnet-5-5      # the exact model id you want listed
# provider: bedrock           # only if the model needs it (README: Install the prerequisites)
scope:
  tiers: [easy, medium, hard]   # every app; journey mode plans the apps that have test cases
  mode: journey
  trials: 1
devices:
  serials: [emulator-5554, emulator-5556]   # booted emulators, one lane each
allow_no_heldout: true        # the held-out split is not public
env_file: .env
# mcp_server: http://127.0.0.1:51821   # the MCP arm; omit this line for the bare arm
```

Use an Android 35 (API level 35) Google APIs emulator image. The corpus truth was
derived on that image, and a seeded defect can behave differently on another API level.

## 3. Check the plan, then run

```bash
uv run qualgent-bench preflight bench.config.yaml --plan   # checks every value, prints plan + ETA
uv run qualgent-bench run --config bench.config.yaml       # prints the plan again and asks to start
```

`preflight` boots nothing and spends nothing. It prints every problem at once, each with
its fix. The plan must cover every app that has a file in
`src/qualgentbench/data/test-cases/`, with a clean and a seeded episode per case (a few
cases have no seeded defect and run clean only).

The run costs model tokens on your account. To price it before you commit, run a few
cases first with `--case` (see [README.md](../README.md#journey-mode-in-detail)); the
board prints `$/ep` per row. Expect 10 to 30 minutes per episode; more emulators make it
faster.

If a run stops partway (a rate limit, a credit limit, a closed laptop), finish it with
`uv run qualgent-bench run --resume <run_id>`. It keeps the same run id, so both parts
score as one run. [checkpointing.md](checkpointing.md) has the details.

## 4. Collect the files

`run` prints the run id. Then:

```bash
RUN=<run_id>
uv run qualgent-bench show --agent claude-code --mode journey --run "$RUN" > board.txt
cp ~/.qualgentbench/runs/_runs/"$RUN"/board.json ~/.qualgentbench/runs/_runs/"$RUN"/plan.json .
uv run qualgent-bench checkpoint export "$RUN" -o .
```

Use the `--agent` value from your config in `show`, and your `--runs-dir` if you set one.
You now have four files:

| File | What it is |
|---|---|
| `board.txt` | the printed board, with the corpus version |
| `board.json` | the same board as data |
| `plan.json` | the plan you approved: scope, harness version, app and APK hashes |
| `qgb-checkpoint-<run_id>-seg<N>.tar.gz` | every completed episode's scoring files |

The checkpoint bundle never carries an agent config home, a transcript, screenshots or
an `.env`. Its export aborts if any byte looks like a credential. Check it yourself
with `tar -tzvf`.

## 5. Open the pull request

Copy [submission-template.yaml](submission-template.yaml) to
`submissions/<run_id>.yaml`, fill it in, and open a pull request with that one file.
Title it `Submission: <agent> · <model> · <arm>`. Attach the four files from step 4 to
the pull request description (drag them into the text box). Do not commit them.

## What happens next

1. We check the files: the tag, the scope, the corpus and scorer versions, and that
   your board matches your episodes.
2. We re-run the same agent, model, provider and arm at the same tag, on our devices,
   with the held-out split.
3. We comment on the pull request with our board, public and held-out blocks, beside
   yours. A large gap between the two is a question for both of us before anything is
   published.
4. The leaderboard lists our re-run's row and links your pull request. We then merge
   the submission file.

We do not publish a row from a submitter's own numbers.

## Questions

Open an issue. If you found a way to game the scoring, report it privately to the
maintainers instead (see [CONTRIBUTING.md](../CONTRIBUTING.md)).
