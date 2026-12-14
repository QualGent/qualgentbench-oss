# Can the benchmark's DevLoop server serve the QA Agent? (QUA-3843, plan id X2)

Date: 2026-12-10. Epic QUA-3820 (benchmark freeze). Plan: `/Users/gyaan/Work/Plans/benchmark-freeze-plan.md`, sections 2.7, 5.6 and 12.

## Answer

**No, not as it is.** The standalone DevLoop-MCP server that the benchmark's DevLoop arm uses
(`uv run devloop-mcp --transport streamable-http --port <port> --app-source none`) does not serve
the three device-lock tools that the QA Agent calls: `qg_list_devices`, `qg_acquire_device` and
`qg_release_device`. Those tools come from the DevLoop Desktop bridge, not from DevLoop-MCP
(DevLoop-MCP `src/devloop_mcp/standalone.py`, module docstring). The QA Agent's notebook calls
`qg_list_devices` when a run opens, so a QA Agent session pointed at the standalone server is
refused before any worker starts.

Every other device tool the QA Agent uses is served, with the same input schema as on the Desktop
bridge. The gap is small and is listed below for the January lab ticket (QUA-3856, X15).

**Consequence for December:** the first QA Agent runs (QUA-3845, X4) use DevLoop Desktop on the
Mac, as the ticket's acceptance says for "no". The command is at the end of this file.

## What was checked

Versions: DevLoop-MCP `origin/main` at `3aae163` (server version 1.27.0); qa-harness `main` at
`b5b45e9`, cloned read-only to `/Users/gyaan/Work/qa-harness`; DevLoop Desktop as running on this
Mac (bridge name `qualgent-bridge`, port 51821).

1. The QA Agent's side was read: `agent/qa-harness.patch.json5` (its `devloop` MCP server and tool
   filter), `notebook/devices.py`, `notebook/recorder.py`, `notebook/replay.py`,
   `notebook/server.py` (`run_open`), `hosted/device_link.py`, `hosted/session.py`, and the
   worker and lead prompts under `agent/`.
2. The benchmark's side was read: `src/qualgentbench/cli.py` (`_mcp_server_help`, `_preflight`),
   `src/qualgentbench/session.py` (`is_desktop_bridge`), `src/qualgentbench/mcp_meter.py`,
   `src/qualgentbench/episode_runner.py` (MCP config and meter).
3. A standalone DevLoop-MCP server was started from an export of `origin/main` on port 51831 with
   `--app-source none`, exactly as `_mcp_server_help` tells a user to. A probe that uses the same
   MCP client as the QA Agent (`mcp.client.streamable_http`, URL `<base>/mcp`) listed the tools,
   compared them with the QA Agent's tool filter, and made free calls. The same probe ran against
   the Desktop bridge at 51821 (no acquire there). No device was acquired, no emulator was booted,
   no model was called.
4. The QA Agent's own `notebook.devices.listed()` was run against both servers.

### Results

| Check | Standalone server (benchmark) | Desktop bridge |
|---|---|---|
| Transport and path | streamable HTTP at `/mcp` | same |
| `initialize` server name | `devloop-mcp` 1.27.0 | `qualgent-bridge` 0.1.0 |
| Tools listed | 75 | 128 |
| Tools in the QA Agent's `devloop` filter (33) that are missing | `qg_list_devices`, `qg_acquire_device`, `qg_release_device` | none |
| Input schemas of the other 30 filtered tools (property names and required lists) | identical to the Desktop bridge | |
| Every filtered `mobile_*` tool takes `device` | yes | yes |
| `qg_list_devices` | `Unknown tool: qg_list_devices` (isError) | `{"devices": [...]}` with `udid`, `name`, `model`, `platform`, `kind`, `cloud` |
| `qg_acquire_device` | `Unknown tool: qg_acquire_device` (isError) | not called |
| `mobile_list_available_devices` | answers; one JSON object per device (`id`, `name`, `platform`, `state`, `os`), not a `devices` list | same |
| `notebook.devices.listed()` (what `run_open` calls) | raises `NotebookError: DevLoop could not list devices: Unknown tool: qg_list_devices`, wrapped in an `ExceptionGroup` | 4 devices |

## What differs

Hard blockers (a QA Agent session cannot run):

1. **No `qg_list_devices`.** `notebook/server.py` `run_open` calls `devices.listed()`, which calls
   `qg_list_devices`. On the standalone server this fails, and because the `NotebookError` arrives
   wrapped in an `ExceptionGroup`, `run_open` reports the wrong cause: "DevLoop is not answering at
   http://127.0.0.1:51821/mcp ... open DevLoop and connect the device". The lead then stops.
2. **No `qg_acquire_device`.** Every device worker must call it first and stops with "Blocked" when
   DevLoop does not give the device (`agent/workspace-device/AGENTS.md`, "Take it"). The worker takes
   the `device` id it passes to every `mobile_*` call from the acquire answer's `acquired` field.
   The replay runner (`notebook/replay.py`) also acquires first; without it, every test goes back
   to a worker.

Smaller differences (they matter once the blockers are bridged):

3. **No `qg_release_device`, and so no recording.** On the Desktop bridge, acquire starts a screen
   recording and release returns `recordingPath`, which the worker attaches to its tests and
   findings. The standalone server has no recording tied to a session; runs would have no video.
   The replay runner's final `qg_release_device` call would return an error result, which it ignores.
4. **No device lock.** The standalone server lets any MCP session drive any device. The QA Agent
   runs one worker at a time, so this does not break it, but nothing stops another client (for
   example a second staging or a bench episode) from using the same emulator during the run.
5. **Device list shape.** If a shim builds `qg_list_devices` from `mobile_list_available_devices`, it
   must convert one-object-per-device output with `id` and `state` into `{"devices": [...]}` with
   `udid`, `name`, `platform` and `kind`, which is what `notebook/devices.py` `pin` reads.
6. **Instructions and `qg_docs` text.** In standalone mode the server rewrites its instructions and
   `qg_docs` topics to "no device lock: pass the device id to each tool". The QA Agent's own prompts
   say to acquire. Their rules take precedence for the agent, but the two texts disagree.
7. **Install tools are reachable.** The standalone server serves `mobile_setup_app` and
   `mobile_install_app`; nothing on the server side stops the QA Agent from reinstalling the app and
   deleting the defect flags. The Desktop relay link removes these two tools (qa-harness
   `docs/DECISIONS.md` Q58), but the TCP link used for local runs does not. Protection must come
   from the QA Agent's benchmark switch (QUA-3842, X1).
8. **Port.** Inside the QA Agent, 51821 is fixed (`notebook/devices.py` `DEVLOOP`,
   `notebook/recorder.py` `UPSTREAM`, `hosted/link-agent.mjs`). In Docker this does not matter:
   `DEVICE_LINK=tcp:host.docker.internal:<any port>` forwards to any host port. Outside Docker the
   server would have to listen on 51821, which the Desktop app already holds.

Things that are the same or do not matter:

- All 30 `mobile_*` tools and `qg_docs` in the QA Agent's filter exist with the same schemas.
- `--app-source none` (which the benchmark requires) changes `mobile_report_result` FAIL handling.
  The QA Agent calls `mobile_report_result` only with `BLOCKED`, and only when acquire said it
  created a Test Run, which never happens on the standalone server.
- The benchmark's `McpMeter` is a raw TCP proxy in front of the server, so a QA Agent link could go
  through it and be counted (`DEVICE_LINK=tcp:host.docker.internal:<meter port>`). Not tried: the
  meter binds 127.0.0.1, and Docker Desktop on a Mac reaching host loopback is shown only for port
  51821 (qa-harness `docs/DECISIONS.md` Q57).
- Per-session state: the standalone server scopes its action log and artifacts to each MCP session.
  The QA Agent opens several sessions (notebook, recorder-forwarded workers, replay runner) and keeps
  its own state in the notebook, so this should not matter. Not verified with a run.

## Ways to close the gap (for QUA-3856, not done here)

Either one is enough:

- **A. Standalone mode in the QA Agent** (qa-harness, Tameem): when `qg_list_devices` is not in
  `tools/list`, list devices with `mobile_list_available_devices`; skip acquire and release in the
  replay runner and use the pinned udid as `device`; one prompt line for workers ("when DevLoop has
  no `qg_acquire_device`, use the task's Device as `device`"). Three code sites and one prompt.
- **B. A small shim in front of the standalone server** that serves the three `qg_*` tools (list
  converted as in item 5; acquire answers `{"acquired": "<udid>"}` with no lock; release is a
  no-op) and passes every other request through. It must sit on the QA Agent's side of the link,
  not at the URL given to `qualgent-bench run --mcp-server`: the benchmark's preflight refuses any
  server that lists `qg_acquire_device`, because that is how it detects the Desktop bridge
  (`src/qualgentbench/session.py` `is_desktop_bridge`).

Both leave items 3 (no recording) and 7 (install tools) open. Item 3 needs a recording started
outside the session; item 7 needs X1, or a tool filter on the link that drops the two install tools
as the Desktop relay does.

## Command for the first run (QUA-3845, X4), with DevLoop Desktop

Not run here (it needs Fireworks and Jev model spend). Provisional: the brief's final wording and
any switch variable come from QUA-3842 (X1). Replace `<app>`, `<package>` and `<defects>`.

```
# 1. Stage on a free emulator that DevLoop Desktop lists (benchmark worktree)
VIRTUAL_ENV= uv run qualgent-bench stage --app <app> --list-defects
VIRTUAL_ENV= uv run qualgent-bench stage --app <app> --device emulator-5554 --config <defects>

# 2. Build the session image (qa-harness checkout)
docker build -f hosted/Dockerfile -t qa-harness:local .

# 3. Brief file, e.g. ./brief.md:
#    App: <app>. Build: installed: <package>. Device: emulator-5554. Minutes: 30.
#    Test everything a user can do in this app. It is already installed: do not install,
#    reinstall or uninstall it, and do not clear its data.

# 4. Run, with DevLoop Desktop open on the Mac (keys from your shell, never written to a file)
docker run --rm \
  -e FIREWORKS_API_KEY -e JEV_API_KEY \
  -e SESSION_ID=qgb-<app>-x4-01 -e SESSION_MINUTES=30 \
  -e SESSION_BRIEF_FILE=/work/brief.md \
  -e DEVICE_LINK=tcp:host.docker.internal:51821 \
  -v "$PWD/brief.md:/work/brief.md:ro" \
  -v "$PWD/runs:/work/runs" -v "$PWD/logs:/work/logs" \
  qa-harness:local

# 5. Confirm the defect flags survived (benchmark worktree)
VIRTUAL_ENV= uv run qualgent-bench stage-check --device emulator-5554 --app <app>
```

## Side finding for the plan

Plan section 12 says the step recorder was "not seen in the code on `main`". On 2026-12-10 it is on
`main`: `notebook/recorder.py` exists (commit `a3dd60a`, "One run on both platforms with recorded
steps"), and the agent config sends worker device calls through it (`devloop` server URL
`http://127.0.0.1:51824/mcp`). This affects the scope of QUA-3847 (X6).
