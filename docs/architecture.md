# archie-nexus architecture

This document describes the implementation currently in the repository. Code and tests are authoritative when this document and the implementation disagree. Update this file when a component boundary, route, mount, event schema, persisted format, or accounting rule changes.

## Contents

- [System shape](#system-shape)
- [Runtime topology and lifecycle](#runtime-topology-and-lifecycle)
- [Host HTTP API](#host-http-api)
- [Turn and data flow](#turn-and-data-flow)
- [Terminal UI](#terminal-ui)
- [Event layers](#event-layers)
- [Event specification](event-spec.md) — canonical event catalog, delivery class, and replay rules
- [Logs, accounting, and metrics](#logs-accounting-and-metrics)
- [Configuration, security, and ownership](#configuration-security-and-ownership)
- [User login](login.md) — users, setup and login, cookies and tokens, the device flow, Host/Origin checks, HTTPS deployment
- [Change impact guide](#change-impact-guide)

## System shape

Nexus has four Python workspace packages:

- **CLI (`cli/`)** — host-side `archie` command, Textual TUI, authentication commands, and clients for the orchestrator.
- **Orchestrator (`orchestrator/`)** — host-side Starlette control plane. It starts/stops Docker containers, keeps a record of every session, proxies session HTTP/WebSocket traffic, serves the session page, log viewer, usage insights and task pages, starts a session for each approved task, and keeps the metrics index in step with the session logs.
- **Agent (`agent/`)** — container-side Starlette application. It owns one session, the agent loop, model client, tools, skills, subagents, and session event log.
- **Shared (`shared/`)** — cross-boundary types and contracts: configuration, model catalog, credentials, client commands, public events, session-log storage, accounting, and the transcript model (`archie_shared.transcript`) that both the TUI and the web viewer render from.

`persona/` is content rather than a package: prompts, agents, and procedure skills are mounted into the container and loaded by the agent.

`plugins/` holds one directory per integration (CircleCI, Datadog, incident.io, Jira, Notion, Slack, Google, AWS, GitHub, Scalr, Cloudflare, Sessions for the session logs, and Tasks for queued first prompts) with its `plugin.yaml`, code, skills, and tests. The host reads manifests through `shared/src/archie_shared/plugins/` for credentials and config validation; inside the container the exec runner imports plugin code as `archie_plugins.<id>` and exposes its tools only inside `exec`, under the plugin's namespaces. Core tools (`exec/tools/`) are flat and native. See [Plugins](plugins.md).

## Runtime topology and lifecycle

```text
archie CLI / TUI
       │ HTTP + WebSocket
       ▼
host orchestrator :7600
       │ Docker API / localhost port mapping
       ▼
agent container :8080
       │ model provider, tools, workspace
       ▼
AWS Bedrock / OpenAI API / Ollama / local workspace
```

1. `archie build` builds `archie:latest` from `Dockerfile`.
2. `archie serve` runs the host orchestrator; the default profile is `127.0.0.1:7600`. It runs two uvicorn servers, the main listener and the agent gateway (see [Agent config and credentials](#agent-config-and-credentials)), and Ctrl+C (SIGINT) or SIGTERM stops both. Both listeners close at once. The main server then sets `app.state.stopping` (`orchestrator/src/archie_orchestrator/stopping.py`), which ends the open `GET /api/sessions/feed` and `GET /sessions/{id}/live` streams with no final event, so the TUI and `live.js` reconnect once the orchestrator is back. Each server waits at most 5 s (`GRACEFUL_SHUTDOWN_SECONDS` in `cli/src/archie_cli/cli.py`) for other open requests before uvicorn cancels them, then the lifespan shutdown runs. A second Ctrl+C aborts every open connection on both listeners and exits; it skips the lifespan shutdown if that hasn't started yet.
3. `archie start <workspace>` asks `POST /api/sessions` for a workspace directory below `global.workspace_root` (default `~/dev`). `archie start --kiro` adds `"backend": "kiro"`, which runs the session on Kiro CLI (see [kiro.md](kiro.md)), and `--native` adds `"backend": "native"`; without either the orchestrator uses `global.backend`. The request returns 202 with a `starting` session record; the CLI then polls `GET /api/sessions/{id}` every 0.5 s, up to 60 s, behind a terminal-aware activity status until the status leaves `starting`. A `failed` start prints the stored `error`, another ended status prints `Session ended during startup (<status>)`, and a timeout leaves the session running; all three exit 1.
4. Before responding, the orchestrator validates the single directory name and the image, creates a session ID and inserts the `starting` record, so bad input (400) and a missing image (500) are still reported synchronously. In the background it runs a container, publishes container port 8080 on an ephemeral localhost port, and waits for the agent's `/status` to succeed (up to 30 seconds; 45 for Kiro sessions, which also get `ARCHIE_BACKEND=kiro`). Every container also gets `ARCHIE_AGENT_CONTAINER=1`, `ARCHIE_ORCHESTRATOR_URL` and a per-session `ARCHIE_AGENT_TOKEN`, and the agent fetches its config from the orchestrator before it reports ready (see [Agent config and credentials](#agent-config-and-credentials)). The session tracker then follows the agent's `/stream`, and the agent's first `session_status` makes the record `idle`. A start that fails or times out makes it `failed`, with the message in `error`.
5. The CLI connects through the orchestrator’s session routes. The orchestrator looks up the session's agent port in the tracker's memory, without calling Docker, and proxies to it.
6. The TUI calls `DELETE /api/sessions/{session_id}` when the user confirms Stop session (ctrl+x or the palette). The record becomes `stopping`, the container is stopped by name, and the response is the `stopped` record. On the stop's SIGTERM the agent interrupts a running turn (its subagents and tool processes too) and waits up to 8 s for it to write its partial text, cancelled tool results and terminal events, so the log ends with a terminal event; a turn still running then is cancelled and writes a fallback `turn_error`. Clients see the `stopping` and `stopped` records on the feed; the TUI stops following a session's stream and stops reconnecting once its record has ended, so the disconnect during teardown is expected transport loss. Containers use `--rm`; stopping/removing a container does not remove the host session JSONL log or the session record, except that a session that never received a prompt leaves neither (unless a task started it; see [Tasks](#tasks)). A container that goes away without a `DELETE` makes the record `exited`. After an orchestrator restart, the tracker reconciles the stored records with the running containers (see [Session records and the tracker](#session-records-and-the-tracker)).

### Session records and the tracker

The orchestrator keeps one record per session in the `sessions` table of `archie.db` (see [Orchestrator datastore](#orchestrator-datastore)). On the wire it is `SessionDescriptor` (`shared/src/archie_shared/session/descriptor.py`), served by every `/api/sessions` route and the feed:

| Field | Meaning |
| --- | --- |
| `session_id`, `workspace` | the ID (`{workspace}-{ulid_prefix}`) and its workspace directory name |
| `backend` | `native` or `kiro` |
| `name`, `name_source` | display name and where it came from: `user` (set with `POST`/`PATCH`; never overwritten), `llm` (a title from the title model, see [Session titles](#session-titles)), `agent` (the title of the task the session was started for, see [Tasks](#tasks); the title model never replaces it, a `user` name does) or `id` (the session ID). Ranked `id`, `llm`, `agent`, `user` |
| `status` | one of the statuses below |
| `error` | the start failure message of a `failed` session |
| `question` | the pending question while `blocked` |
| `unseen` | set when a root turn completes or fails; cleared by a client with `PATCH` |
| `model_key` | the model the agent last reported; null until the first `session_status` |
| `started_at`, `last_activity_at`, `ended_at` | ISO 8601 UTC times; `ended_at` is set with an ended status |
| `location` | where the session works, worked out from its tool calls (see [Session location](#session-location)): `repo` and `worktree` (paths relative to the workspace, `""` for the workspace itself; `worktree` null for a main checkout), `branch` (null when detached), `commit` and `missing` (the worktree's checkout has gone); null until the session touches a repo |
| `container_name` | `archie-{session_id}`, or null once the session has ended; computed, not stored |

`status` merges the orchestrator's lifecycle with the agent's turn state: `starting` (container starting), `idle`, `working`, `blocked` (waiting on a `question`), `error` (the last root turn failed; cleared by the next root message), `stopping`, and the ended statuses `stopped` (by `DELETE`), `exited` (the container went away by itself) and `failed` (the start failed). An ended record changes only through `PATCH` (`name`, `unseen`).

`SessionTracker` (`orchestrator/src/archie_orchestrator/tracker.py`) owns every write to `sessions`. It keeps every record that hasn't ended in memory and is authoritative for them; reads of ended records go to the store. Container operations go through a small `Runtime` interface (`DockerRuntime` in production, a fake in tests). For each running session the tracker holds one read-only WebSocket to the agent's `/stream`, as the live viewer does, and folds the events into the record:

- A root `user_message` sets `working`; `session_status` sets `idle`, `working`, `blocked` or `error` (a Kiro backend that died and can't be restarted reports `error`), the model and the question, and a `kiro/` model sets `backend` to `kiro`.
- A root `turn_complete` or `turn_error` sets `unseen`. After a root `turn_error` the next `idle` is stored as `error`; a root `turn_interrupted` drops that pending error.
- Other events only move `last_activity_at`. A change to `last_activity_at` alone is written and published at most every 10 s per session, with a trailing write at the end of the window; every other change is written and published at once.
- When the stream closes, the tracker asks Docker whether the container still runs: gone makes the record `exited`; running reconnects after 1, 2, then 5 s. A `stopping` record is left to the stop.

A failed write is logged and retried with the next change; a record leaves memory only once its ended state is written (retried every 5 s). On startup the orchestrator migrates `archie.db`, loads the live records and reconciles them with one `docker ps`: a running container makes its record `idle` again (a container with no record is adopted, from its log if there is one), and a record with no container ends as `stopped` (was `stopping`), `failed` (was `starting`, error `orchestrator restarted during startup`) or `exited`, with `ended_at` the log's mtime (or now). If `docker ps` fails, nothing is ended and reconcile is retried every 30 s. Reconcile also starts following each running session; the metrics loop starts after this first attempt. On shutdown the tracker closes its streams and writes pending activity without changing any status, since sessions keep running without the orchestrator.

No read or proxy path calls Docker: the session list and record routes, the session pages, and the port lookups for `/events`, `/stream` and the live viewer all read the tracker. The tracker also publishes every change to the feed's subscribers, each with a 256-record queue; a subscriber that falls behind is dropped and reconnects to a fresh snapshot.

### Session location

The tracker works out each live session's `location` from its tool calls, with no help from the agent (`orchestrator/src/archie_orchestrator/location.py`). A root `tool_call` gives candidate paths: a `shell` call the directories it runs in (its `cwd`, default `/workspace`, then each `cd` target in order, with commands split on `&&`, `;`, `||` and newlines and heredoc bodies ignored; a target with `$`, `~` or a backtick ends the walk) plus `git -C` targets; `edit` and `write` their `path`; `read`, `grep`, `glob` and `code` their `path`. Relative paths are relative to `/workspace`, and paths outside it are dropped. A call counts once its `tool_result` has arrived, since `git worktree add X && cd X` only leads somewhere after it ran. The latest turn with a candidate that resolves wins; within it, shells that run `git` come first, then edits and writes, then the rest, newest first, and earlier turns are tried only when it has none. Subagent calls count only when no root call resolves.

A candidate resolves with `workspaces.locate`: the container path is mapped to the session's mounted directory (the workspace directory, or for `global.scratch_workspace` the session's own `<workspace>/<session_id>`, found by `workspaces.session_directory`) and walked up to the first `.git` at or below it. A `.git` directory is a main checkout; a `.git` file whose git dir has a `commondir` is a linked worktree, with its branch and commit from its own `HEAD` and refs and the repo from the common dir. A path inside a repo's `.git` (`<repo>/.git/build-it-worktrees/<name>/...`) is the worktree recorded in `.git/worktrees` whose checkout holds it, with `missing: true` when that checkout has gone, else the repo. Like `/api/workspaces`, this reads git's files without running git, and every read stays inside the workspace directory after resolving symlinks, so a path or `HEAD` linked outside it gives no location or no branch.

The location is worked out when a root call's `tool_result` arrives (a subagent's only while no root call has placed the session), after a scan of the session log on every stream connect (so history and orchestrator restarts are covered, and events that arrive during the scan are kept), and every 30 s the `HEAD` of each live session with a location is read again, so branch switches and commits show up. Each session has one background job at a time (later requests coalesce into one rerun), and its file reads run in a worker thread. A change is written and published like any other; an unchanged location is not. A workspace that no longer resolves gives null, an unreadable log keeps the previous location, and a failed job is logged without stopping the stream. Ended sessions keep their last location. The workspace root is read from the last valid config on each use. Tool calls are untrusted, so the work is bounded: heredoc bodies are removed from a shell command's first 1 MiB (at most 1024 open heredocs are followed), then the first 16 KiB and 256 segments of what is left are parsed (the segment a cut falls in is dropped), each call keeps its latest 16 paths, paths over 4096 characters or 256 components are dropped, and a session keeps its latest 200 eligible calls, of which a job resolves at most 128 distinct paths (a file is looked up as its directory). A job that a cap stops before it finds a repo keeps the current location rather than clearing it.

### Session titles

Sessions the user hasn't named are titled on their backend's light subagent tier (`agent.subagents.native.light` for native sessions, `agent.subagents.kiro.light` for Kiro sessions; titles are always on), so clients can tell them apart without asking for a name. The tracker requests a title on the root `user_message` of turn 1, at the end of root turns 1, 3, 8 and 15 and every 10th turn after that, and at every root turn end while `name_source` is still `id`. Opening a session that still has only its ID also requests one: `GET /api/sessions/{id}/events` without `after` (how the TUI loads a session) and the web transcript `/sessions/{id}`, for live and ended sessions alike, at most once per 5 minutes after a failed call. Sessions nobody opens are never backfilled. `PATCH name: null` requests a title straight away. A session whose `name_source` is `user` or `agent` is never titled.

A title job reads the session log (root prompts and each turn's last uninterrupted reply only, never tool calls or results) and sends one request with no tools or reasoning (`orchestrator/src/archie_orchestrator/titles.py`). The request carries the workspace, the current model title (when there is one), the first prompt and reply, the last three prompts and the latest reply, each cut to 400–600 characters. The model answers with a title of at most 48 characters or `KEEP`. The reply is cleaned (first line, no quotes or trailing punctuation, no control characters, no refusals, cut on a word boundary) and written as `name` with `name_source: llm` unless the user renamed the session during the call; the change is published on the feed. A failure, a rejected reply or `KEEP` leave the record as it was, so a session keeps its ID until the first title succeeds and its last title after that. One job runs per session at a time (later requests coalesce into one rerun), and at most two calls run at once, each with a 15 s timeout and one retry.

Each call writes one orchestrator log line with the session ID, model, input and output tokens, cost in USD and `ok`, `keep` or the error; no conversation content is logged, and the calls are not counted in insights. For a native session the orchestrator calls the model itself (not through the agent's LLM clients) with the stored `bedrock` credential, or the `openai` key for `openai-*` models. Unlike the agent it never falls back to the default AWS chain, which on the host is the user's own profiles: without a stored `bedrock` credential, Bedrock title calls fail and sessions keep their ID.

For a Kiro session, a title call runs `kiro-cli chat --v3 --no-interactive --output-format stream-json` in a one-shot `docker run --rm -i --pull never archie:latest` container named `archie_title_<hex>` (not `archie-`, so it is never listed as a session), with no mounts. The container writes a tool-less `archie-title` Kiro agent pinned to `agent.subagents.kiro.light` and reads the request on stdin; the Kiro key (stored `kiro.api_key`, else the orchestrator's `KIRO_API_KEY`) and the agent reach it only through the docker CLI's environment (`orchestrator/src/archie_orchestrator/kiro_titles.py`). Kiro gets 20 s inside the container (a call takes about 6-10 s, most of it Kiro starting up), and the host gives up and removes the container after 30 s. The log line's model is `kiro/<id>`, tokens are 0, and it adds `credits=`; the cost prices those credits at `kiro.credits.rate_usd` (the overage rate when nothing is included). Title credits are not in any session log, so Kiro sessions' period totals don't count them.

### Tasks

A task is a first prompt plus session settings (workspace, backend, tier or model), stored in the `tasks` table (see [Orchestrator datastore](#orchestrator-datastore)). An operator, or an agent with the operator's approval, uses one to have a separate session do a piece of work. The rules are in `TaskService` and the scheduler is `TaskScheduler`, both in `orchestrator/src/archie_orchestrator/tasks.py`; the shared types (`TaskRecord`, `TaskView`, `parse_task_id`) are in `shared/src/archie_shared/tasks.py`. A task is shown as `T-<id>`; `42`, `T-42` and `t-42` are all accepted as ids.

**State is derived, never stored.** `pending` is a task with no `approved_at`; `queued` is approved with no `session_id`; with a session it is that session's status (`starting`, `working`, `blocked`, `idle`, `error` or `stopping`, with `unseen` from the record), and `ended` once the session has ended or its row is gone. A view also carries `undelivered`: the session is live, started over 120 s ago and the tracker no longer holds its first messages and its log holds no root `user_message`, so the prompt was probably lost (see Delivery below). `TaskView.last_reply`, the last root assistant message in the session log, is filled only by the web pages.

**Who can do what.** A session creates, lists and gets tasks through `POST /api/agent/tasks`; what it creates is always unapproved. That route enforces the `tasks` plugin's state and tool policy itself, as the plugin does in the session, so a caller that skips the plugin is held to them too: with the plugin disabled every op is 403, `create` needs `policy.write` and `list` and `get` need `policy.read` (403 `{"error": ...}` when the block is off, and when the config or manifests can't be read). Only a logged-in operator approves, edits, deletes or runs a task again (`/api/tasks`, the Tasks pages and, for approval, the TUI). An operator may edit title, prompt and settings only while the task has no session (409 after); any saved change clears the approval unless the same write approves it ("Save & approve"). Every write sets a new `updated_at`. Delete removes the row in any state and leaves a live session running. Run again creates a new approved copy (title, prompt, settings, `untrusted`) of any task. When an agent creates a task the orchestrator sets `untrusted` if the creating session's log, in any scope, holds a `web_fetch` or `web_search` call, a `shell` command that runs `agent-browser`, or an `exec` whose source uses a namespace of the `google`, `slack`, `jira`, `notion` or `incident_io` plugins. It is a heuristic warning on the approval card, not a block.

**The scheduler** runs one pass every 5 s and whenever something wakes it: an approval (approve, create or Save & approve with approval, Run again) or any session ending. A pass starts at most one task, the oldest approved task without a session (`created_at`, then `id`), and only when both checks allow it:

- **Capacity.** The tasks whose session is live (any status short of ended, idle included) plus those being started are fewer than `tasks.max_running` (0 to 25, default 5; 0 starts none). Sessions no task started don't count.
- **Memory.** Docker's free memory (`docker info` `MemTotal` less what `docker stats` shows running containers use) is at least what the largest running archie session uses now (`docker.memory_view`, `DockerRuntime.memory`). If Docker can't be asked, nothing starts that pass. A runtime with no `memory` method skips the check.

An invalid config skips the pass. The model is the task's `model`, else its tier's model on its backend (`shared.schemas.session_model_for_tier`: `agent.subagents.native.<tier>`, or `kiro/` plus `agent.subagents.kiro.<tier>`), else none; the backend is the task's, else `global.backend`. An operator's `model` is checked on create and edit and again at start (a catalogue key for native, a `kiro/` id from `kiro.models` for Kiro).

The start is ordered so that the prompt is sent once, and only for a task that owns the session:

1. `tracker.create` starts the session, named with the task's title and `name_source: agent`, owned by the task's `approved_by`. It holds the first messages in memory: a `SwitchModelCommand` when a model resolved, then a `MessageCommand` with the prompt verbatim.
2. The scheduler claims the task: `UPDATE tasks SET session_id, started_at, last_error = NULL ... WHERE id = ? AND session_id IS NULL AND approved_at IS NOT NULL AND updated_at = ?`, with the `updated_at` read at the start of the pass. An edit, Save & approve, delete or another start in between makes the claim fail.
3. After a claim that succeeds, `tracker.release_first_messages` lets the held commands go. After a claim that fails or raises, the tracker drops them and `cancel_start` stops the session (as soon as its container is up, or at once if it is past that; a no-op if it has ended). The task row is untouched and the next pass looks again.

A failure before a session exists (an unresolvable model, or `tracker.create` raising, for example for a workspace that has gone) clears `approved_at` and `approved_by`, stores the reason in `last_error` and logs it with the task id. The task is then pending again, and the pages show "Failed to start: <reason>". A successful claim clears `last_error`.

**Delivery.** The tracker sends held first messages on its `/stream` connection to the agent once three things hold: they have been released, the connection has delivered its `handshake`, and an `idle` `session_status` has followed on that same connection. Whichever of release and idle comes last triggers the send. The queue is popped before sending, so each command is sent at most once: a failed send is logged and not retried, and a reconnect after delivery sends nothing. A reconnect before delivery waits for its own handshake and idle status. The queue lives in memory, so an orchestrator restart between the claim and the send loses the prompt. The session is reconciled as usual and the task shows `undelivered`, with the advice to run it again or send the prompt in the session; the orchestrator logs that once per task.

**Task sessions keep an empty log.** A stop normally discards a session whose log has no user message (its log and its row). `tracker.stop` asks `TaskStore.has_session` and, for a task's session, passes `keep_empty_log=True` through `Runtime.stop` to `lifecycle.stop_session`, which then neither deletes the log nor reports it removed, so the row stays and the task can still show the session. A store error counts as a task session (keeping is the safe side).

### Container mounts

The complete configuration reference, including additional host bind mounts and wildcard
examples, is in [Configuration](config.md). The lifecycle code mounts the following fixed
paths; configured mounts are appended separately.

| Host content | Container path | Purpose |
| --- | --- | --- |
| `agent/` | `/opt/archie/agent` | live agent source |
| `shared/` | `/opt/archie/shared` | shared source (read-only) |
| `persona/` | `/opt/archie/persona` | prompts, agents, procedure skills |
| `plugins/` | `/opt/archie/plugins` | integration manifests, code, skills (read-only; `ARCHIE_PLUGINS_DIR`) |
| `container/bin/gh` | `/usr/local/bin/gh` | `gh` wrapper (read-only) |
| selected workspace, or `<workspace>/<session_id>/` for `global.scratch_workspace` | `/workspace` | project under development; a scratch session's own directory, created before `docker run` with a copy of the workspace's `AGENTS.md` and removed on stop when unused (see [Configuration](config.md#scratch-workspace)) |
| `ARCHIE_HOME_DIR` (normally `~/.nexus`) | `/home/archie/.nexus` | sessions, cache, brain; `config.yaml` and `archie.db` (with the encrypted credentials) are still in the mount but agent code never reads them |
| `~/.agents` | `/home/archie/.agents` | agent-related user content |

The image contains dependencies and system tools. `gh` on `PATH` is a repository wrapper (`container/bin/gh`, bind-mounted over the copy in the image) around the real binary, `gh-base`; it asks the agent's local socket for a GitHub token on each call, so GitHub tokens are not part of the container environment (see [Authentication and credentials](auth-credentials.md#github-cli-token-selection)). Other mapped credentials and plugin settings are not passed to `docker run` either: the agent adds them to each shell command and exec run from the config and credentials it holds (see [Command environment projection](auth-credentials.md#command-environment-projection)). The runtime user is `archie`, with its UID matched to the host user during `archie build`. The home and persona mounts are read-write: a session can modify shared user data and repository-tracked persona content. Treat those mounts as a deliberate trust boundary, not as isolated per-container state.

### Agent config and credentials

Agent containers don't read `config.yaml`, the config documents in `archie.db` or the credential store. The orchestrator generates a random agent token for each session in `prepare_start`, stores only its SHA-256 in the session row (`sessions.agent_token_hash`, migration 4) and passes the value to the container as `-e ARCHIE_AGENT_TOKEN` with the value in the `docker` CLI's environment, so it never appears in argv or a `DockerError`. The agent (`agent/src/archie_agent/host_config.py`) reads the token and `ARCHIE_ORCHESTRATOR_URL` (`http://host.docker.internal:<default profile port+1>`, the agent gateway) at startup and removes the token from its environment, so shells don't inherit it.

- **Sync:** the agent sends `POST /api/agent/sync` with the versions it holds and gets back only what changed. A version is 16 hex of SHA-256 over sorted-key JSON, so any change to the assembled config counts, whether a saved config document or an edit to the host keys in `config.yaml`. The full validated config comes back as `msgspec.to_builtins(NexusConfig)`; a credential is the provider's stored fields or `null`, the same for every session whether or not it has an owner. While no credentials key is loaded each requested credential comes back in `credential_errors`. An invalid host config comes back as `config_error` and the agent keeps its last valid config.
- **Cache:** `HostConfig` holds the config and every credential it has been asked for, including absent ones, so repeated reads make no request. A miss fetches the one credential. The agent syncs every 300 s, and at once (at least 1 s after its last sync) when the orchestrator sends `POST /sync` to its port 8080; a read of a held OAuth credential within 180 s of its `expires_at` syncs first, at most once per 30 s; Bedrock syncs after an expired-token error. A failed sync keeps the held values and logs a warning.
- **Nudge:** the orchestrator's `agent-notify` loop (`agent_notify.py`) compares a fingerprint every 10 seconds: the config source's signature (the file's stat and each stored document's revision) and each credential row's `(provider, updated_at)`, read without the key. When it changes, the loop sends `POST /sync` with no body to every live session's agent on `127.0.0.1:<published-port>`, concurrently, with a 2 s timeout each. The agent's route wakes its sync loop and answers 202, and the agent then syncs as above; nothing in the nudge or its reply is a config or credential value. A failed nudge (an agent starting, stopping, or older than the route) is logged at debug and not retried, and that agent catches up at its 300 s sync. The first fingerprint after the orchestrator starts is the baseline and nudges nobody.
- **Startup:** the agent exits 1 if `ARCHIE_AGENT_CONTAINER` isn't `1`, the URL or token is missing, the orchestrator can't be asked, or the host config is invalid; a Kiro session writes the reason to its startup-error file.
- **Subprocesses:** the agent serves a local API on a Unix socket, `ARCHIE_AGENT_SOCKET` (default `/tmp/archie-agent/agent.sock`, directory `0700`): `GET /credentials/{provider}` returns `{"value": <entry or null>}` and `GET /plugins/{plugin_id}/settings` returns resolved settings, and `POST /tasks` forwards its body to the orchestrator's `POST /api/agent/tasks` with the session's agent token (`HostConfig.request`), returning the orchestrator's status and body unchanged (503 when it can't be reached). The exec runner's `CredentialSource.get()`, the `gh` wrapper and AWS `credential-process` use the GET routes; the `tasks` plugin uses `POST /tasks`, so plugin code never holds the token and the orchestrator learns the calling session from it. These routes are never on port 8080, which Docker publishes to host loopback.
- **Guard:** with `ARCHIE_AGENT_CONTAINER=1`, `load_nexus_config()` (default path) and `store_path()` in `shared` raise `HostFileAccessError` naming the caller, so a missed call site fails instead of reading the still-mounted files. `tests/test_host_file_guard.py` also scans agent and plugin code and the container scripts for the host-file readers.

The agent token identifies its session only. Any process in the container runs as the same user and could read it from `/proc`, or ask the local socket; the design prevents incidental exposure of config and credentials to the model, not deliberate access. Agent-originated traffic uses the host's agent gateway at `host.docker.internal:<orchestrator-port+1>` on every runtime. The gateway forwards only `GET /health` and any method under `/api/agent/` to the loopback-bound main listener; it rejects the rest of the orchestrator API. On non-Linux runtimes the gateway binds to host loopback; on native Linux it binds to Docker's default bridge gateway. The gateway uses a five-second upstream timeout and preserves the agent bearer token for the existing sync handler.

The orchestrator-to-agent direction is separate: Docker publishes each agent's port 8080 on a host loopback port, and the orchestrator proxies HTTP/WebSocket requests to `127.0.0.1:<published-port>`. New agent-originated capabilities belong under `/api/agent/`; new operator-facing routes remain on the main listener and are not automatically exposed through the gateway.

Upgrading: restart the orchestrator, then restart sessions that were running. The scripts, plugins and exec runner code are mounted from the checkout, so a session started before this change picks up the new `gh` wrapper, `credential-process` and plugin credential reads without the agent socket they need, and those calls fail until the session is restarted.

The system prompt's Environment section is the plain-markdown `persona/prompts/environment.md`, with installed tools and paths written out and a few probed values filled in by `agent/src/archie_agent/environment.py`. See [System prompt](system-prompt.md) for the prompt's structure and how to add a tool.

## Host HTTP API

The orchestrator's route table has two parts. JSON routes (and the session WebSocket relay) live under `/api` (`API_PREFIX` in `archie_shared.protocol`), defined in `orchestrator/src/archie_orchestrator/api.py`; their callers are code: the CLI, the TUI and agents. Pages live at the root, defined in `orchestrator/src/archie_orchestrator/pages.py`, with the Settings pages in `settings_web.py` (their credential checks in `provider_checks.py`) and the plugin pages in `plugins_web.py`; their callers are browsers. API handlers never render templates and page handlers never return JSON. An htmx fragment is served by its page: the page URL returns the fragment when `HX-Request` is set, and a fragment with no page of its own is a sub-path of its page (`/sessions/{id}/live`). The root also serves `/health` and `/static/*`.

Pages:

| Method | Route | Role |
| --- | --- | --- |
| `GET` | `/` | running sessions web page (status, name when set, last activity); lists every user's sessions |
| `GET` | `/sessions?q=<query>` | session log viewer: persisted logs, newest first, with search (`HX-Request` gets the results fragment) |
| `GET` | `/sessions/{id}` | session log viewer: transcript of one log; titles a session that has only its ID ([Session titles](#session-titles)) |
| `GET` | `/sessions/{id}/live?after=<event id>` | server-sent HTML fragments relayed read-only from the agent `/stream` |
| `GET` | `/tasks` | Tasks list (`orchestrator/src/archie_orchestrator/tasks_web.py`): pending, queued, needs attention, running and the 20 most recently started ended tasks; the query reads only those (every task with no session or a live one, and the 20 latest started of the rest) (see [Tasks pages](web-ui.md#tasks-pages)) |
| `GET` | `/tasks/new` | New task form |
| `POST` | `/tasks/new` | create a task, and approve it when the form carries `approve`; 422 with every field's error, else 303 to the task |
| `GET` | `/tasks/{id}` | one task: the approval card while it has no session, then its facts, last reply and session link; `42` or `T-42`; a 404 page for an unknown task |
| `POST` | `/tasks/{id}` | save the approval card; `approve` in the form approves in the same write; 422 with the errors, 409 page once the task has started, else the saved page (htmx) or 303 `?saved=1` |
| `POST` | `/tasks/{id}/approve` | approve as it is; 303 to the task, 409 page once started |
| `POST` | `/tasks/{id}/run-again` | create an approved copy; 303 to the copy |
| `POST` | `/tasks/{id}/delete` | delete; 303 to `/tasks`. A task whose session is live needs `confirm=1`, else the answer is a confirmation page |
| `GET` | `/insights` | usage insights overview (open to every logged-in user, like every `/insights` page); filters `since`, `from`, `until`, `workspace`, `model`, `scope` |
| `GET` | `/insights/sessions?sort=<key>` | insights: sortable session table |
| `GET` | `/insights/sessions/{id}` | insights: one session's turns, requests, tools and subagents |
| `GET` | `/insights/models` | insights: usage, latency and errors per model |
| `GET` | `/insights/tools` | insights: calls, errors, duration and result size per tool |
| `GET` | `/insights/subagents` | insights: subagent types and skill loads |
| `GET` | `/insights/errors` | insights: request, turn and subagent errors |
| `GET` | `/brain?q=<terms>` | brain browser: the brain's file tree beside a landing pane, or `brain_search` results for `q` (`HX-Request` gets the `#brain-main` fragment) |
| `GET` | `/brain/{path}` | brain browser: one file (Markdown rendered, other text highlighted) or directory listing; 404 for dot-names, symlinks, the root `index.yaml` or a missing path |
| `GET` | `/design?scheme=light\|dark` | design system style guide: every foundation and component rendered from the shared macros, with sample data; `scheme` forces a colour scheme (see [web-ui.md](web-ui.md)) |
| `GET` | `/settings` | 303 to `/settings/general` |
| `GET` | `/settings/{tab}` | Settings (`orchestrator/src/archie_orchestrator/settings_web.py`): `general`, `agents`, `providers`, `plugins`, `host` or `history`; any logged-in user, read-only for a member; 404 for another tab. `plugins` is served by `plugins_web.py` (see [Settings pages](web-ui.md#settings-pages)) |
| `POST` | `/settings/{general\|agents\|providers}` | save that tab's fields into the `core` document, and on `providers` the changed credentials; admin, else 403; 422 with the errors, 409 when `core` changed since the page loaded, else the saved page (htmx) or 303 |
| `GET` | `/settings/providers/{provider}/status` | an HTML fragment with one core provider's credential check (`provider_checks.py`; `bedrock`, `kiro` or `openai`), asked for when the Providers tab loads; 404 for another provider |
| `POST` | `/settings/providers/{provider}/remove` | delete a core provider's stored credential; admin; the re-rendered tab (htmx) or 303 |
| `GET` | `/settings/plugins/{plugin}` | one plugin's page (`orchestrator/src/archie_orchestrator/plugins_web.py`): status, credential, settings and tool access; any logged-in user, read-only for a member; the settings 404 page for an unknown plugin (see [Plugin pages](plugins.md#plugin-pages)) |
| `POST` | `/settings/plugins/{plugin}` | save the plugin's credential, `settings` and tool policy; admin, else 403; 422 with the errors, 409 when its document changed since the page loaded, else the saved page (htmx) or 303 `?saved=1` |
| `POST` | `/settings/plugins/{plugin}/enable` | enable the plugin; admin; 409 until its declared credential is stored |
| `POST` | `/settings/plugins/{plugin}/disable` | delete the plugin's stored credential and disable it; admin; 503 with nothing changed when the credentials store is locked |
| `GET` | `/settings/plugins/{plugin}/account` | an HTML fragment: "Connected as …" for an OAuth plugin (`oauth_identity.py`), asked for when the page loads |
| `GET` | `/auth` | 303 to `/settings/plugins` (the old page and its form routes are gone) |
| `GET` | `/auth/callback/{provider}` | complete browser OAuth callback (registered as the provider redirect URI); public |
| `GET` | `/setup?token=<t>` | first-run setup: shows a generated credentials key; public, 403 without the current setup token or once an admin exists |
| `POST` | `/setup/key` | check the pasted credentials key, then show the first-admin form; public |
| `POST` | `/setup` | check the setup token, username and password; shows the TOTP enrolment; public |
| `POST` | `/setup/enrol` | check the first TOTP code; in one transaction write the key check value, create the first admin and import a legacy `credentials.yaml`; set the login cookie, 303 `/`; public |
| `GET` | `/admin/key` | set up the credentials key on an existing install: a generated key and a paste-back form; admin; 409 once a key exists |
| `POST` | `/admin/key` | check the pasted key; write the key check value, encrypt TOTP secrets and import `credentials.yaml`; admin |
| `GET` | `/login?next=<path>` | login form (303 `/setup` while there is no active admin); public |
| `POST` | `/login` | username, password and TOTP code; sets the login cookie and 303 `next`; shows the enrolment when the user has no TOTP secret; public |
| `POST` | `/login/enrol` | check the first TOTP code of a user with no secret, store it and log in; public |
| `POST` | `/logout` | delete the caller's user session, clear the cookie, 303 `/login` |
| `GET` | `/device[?code=<user code>]` | device login: the code form, or the code and client label with Approve and Deny buttons |
| `POST` | `/device` | approve or deny a device login (`user_code`, `action`) |

JSON API:

| Method | Route | Role |
| --- | --- | --- |
| `GET` | `/api/sessions?include=ended` | the session records of every user, newest first; only sessions that haven't ended unless `include=ended` |
| `POST` | `/api/sessions` | start a session; body `{"workspace":"name"}`, optional `"backend": "native" \| "kiro"` (default `global.backend`) and `"name"` (non-blank, at most 80 characters, no control characters, stored trimmed); 202 with the `starting` record |
| `GET` | `/api/sessions/defaults` | `{"backend": "native" \| "kiro"}`, the `global.backend` a session started without one gets; 500 for a config error |
| `GET` | `/api/sessions/feed?include=ended` | server-sent events: a `snapshot` event (`{"sessions": [...]}`, filtered like the list), then one `session` event with the full record per change, whatever the filter; `: ping` after 15 s idle |
| `GET` | `/api/sessions/{id}` | one session record, live or ended |
| `PATCH` | `/api/sessions/{id}` | `name` (a string, validated as for `POST`, sets it with `name_source: user`; `null` resets it to the ID with `name_source: id`) and/or `unseen: false`; allowed on ended sessions; any other body is 400 |
| `DELETE` | `/api/sessions/{id}` | stop a running session and wait; 200 with the `stopped` record, 409 while `starting` or `stopping` or once ended, 500 if the container is still running (previous status restored) |
| `GET` | `/api/sessions/{id}/events?after=<id>` | session history read: proxied to the agent while it runs, read from the session log once the session has ended (an ended session with no log returns an empty body); 503 while `starting`. Without `after`, also titles a session that has only its ID ([Session titles](#session-titles)) |
| `GET` | `/api/sessions/{id}/metrics` | metrics for one session |
| WebSocket | `/api/sessions/{id}/stream` | bidirectional client/session stream |
| `GET` | `/api/metrics` | aggregate metrics; optional `since=<ISO-8601>` |
| `GET` | `/api/workspaces` | every workspace under `global.workspace_root` with its git repos, sorted by name (see [Workspaces](#workspaces)) |
| `GET` | `/api/workspaces/{name}` | one workspace; 404 for a name that is missing, hidden or resolves outside `workspace_root` |
| `GET` | `/api/auth/providers` | typed, secret-free provider definitions |
| `GET` | `/api/auth/status` | redacted status of the stored credentials, for any logged-in user |
| `PUT` | `/api/auth/credential/{provider}` | replace the provider's static credential; admin |
| `DELETE` | `/api/auth/credential/{provider}` | remove the provider's credential; admin |
| `GET` | `/api/auth/clients` | admin-managed OAuth clients as `{provider, client_id, has_secret}`; admin |
| `PUT` | `/api/auth/clients/{provider}` | set an OAuth client `{client_id, client_secret?}`; admin |
| `DELETE` | `/api/auth/clients/{provider}` | remove an OAuth client; admin |
| `POST` | `/api/auth/login/{provider}` | start orchestrator-owned OAuth; admin |
| `GET` | `/api/auth/flow/{flow_id}` | query redacted OAuth flow status; 404 for another user's flow |
| `POST` | `/api/auth/refresh/{provider}` | refresh OAuth credentials; admin |
| `GET` | `/api/config` | `{"documents": [...]}`: the `core` config document, then one `plugin:<id>` document per plugin manifest, saved or not; any logged-in user (see [Config documents](#config-documents)) |
| `GET` | `/api/config/core` | the `core` document `{document, revision, value, effective, updated_at, updated_by}`; revision 0 and `value: {}` when never saved |
| `PUT` | `/api/config/core` | replace the `core` document; body `{"revision", "value"}`; 200 with the saved document, 400 for another body shape, 409 `{error, revision}` when the document changed since it was read, 422 `{error, errors: [{path, message}]}` and nothing saved; admin |
| `GET` | `/api/config/plugins/{plugin_id}` | one plugin's document; 404 for an id with no plugin manifest |
| `PUT` | `/api/config/plugins/{plugin_id}` | replace one plugin's document, answering as `PUT /api/config/core`; admin |
| `GET` | `/api/tasks` | every task as `{"tasks": [...]}`, newest first, each a `TaskView` (the row plus its derived `state`, `unseen`, `session_status`, `session_error` and `undelivered`; `last_reply` is null); `?limit=` 1-200 (default 100) and `?offset=` (default 0) page it in the query, 400 for another value |
| `POST` | `/api/tasks` | create a task, 201 `{"task": ...}`; body `{title, prompt, workspace, backend?, tier?, model?, approve?}`; `approve: true` approves it at once; 400 for a bad or unknown field, a workspace that doesn't exist or a model the backend can't use, 413 for a prompt over 64 KiB |
| `GET` | `/api/tasks/counts` | `{"pending": n, "queued": n}` from the table alone |
| `GET` | `/api/tasks/{id}` | one task; `42` or `T-42`; 404 for an unknown task |
| `PATCH` | `/api/tasks/{id}` | edit title, prompt, workspace, backend, tier or model of a task with no session; a change clears the approval unless the body has `approve: true`; 409 once it has a session |
| `DELETE` | `/api/tasks/{id}` | delete a task in any state; 204; a live session keeps running |
| `POST` | `/api/tasks/{id}/approve` | approve a task with no session (already approved: 200, no change); 409 once it has started |
| `POST` | `/api/tasks/{id}/run-again` | create an approved copy of any task; 201 |
| `POST` | `/api/agent/sync` | agent config and credential sync; bearer `ARCHIE_AGENT_TOKEN` of a live session, else 401 (see [Agent config and credentials](#agent-config-and-credentials)); needs no user login |
| `POST` | `/api/agent/tasks` | one task operation for the calling session, body `{"op": "create" \| "list" \| "get", ...}`; same bearer token as `/api/agent/sync`. `create` (`title`, `prompt`, optional `workspace`, `backend`, `tier`) always stores an unapproved task for the session's workspace by default, and refuses any other field (`approve`, `approved_at`, `model`) with 400; `get` takes `id`; `list` takes `limit` (1-100, default 20, applied in the query) and leaves out each task's prompt. Other ops are 400. 403 when the `tasks` plugin is disabled or the op's policy block is off (`create`: write; `list`, `get`: read). Errors are `{"error": message}`; see [Tasks](#tasks) |
| `POST` | `/api/device/code` | start a device login; body `{"label"}`; returns `device_code`, `user_code`, `verification_uri`, `verification_uri_complete`, `expires_in` (600) and `interval` (5); public |
| `POST` | `/api/device/token` | poll with `{"device_code"}`; 200 `{access_token, token_type: "Bearer", expires_at}` once, else 400 `authorization_pending`, `slow_down`, `access_denied`, `expired_token`, `invalid_grant` or `invalid_request`; public |
| `POST` | `/api/logout` | delete the caller's user session (the bearer token stops working); 204 |

Every route in these tables needs a logged-in user, except those marked public (and `/health` and `/static/*` below). Unauthenticated API calls get 401 `{"error": "login required"}`, or `{"error": "setup required"}` before the first admin exists. See [User login](login.md).

Other root routes:

| Method | Route | Role |
| --- | --- | --- |
| `GET` | `/health` | orchestrator liveness (`{"status":"ok"}`); public |
| `GET` | `/static/*` | static web assets: vendored Nimble CSS, htmx and Chart.js under `/static/vendor/`; shared shell and style-guide assets under `/static/ui/`; page styles under `/static/brain/`, `/static/insights/`, `/static/logs/`, `/static/settings/` and `/static/tasks/`; and live log and Brain assets under `/static/viewer/`. Sent with `Cache-Control: no-cache` so browsers revalidate them (ETag) after an upgrade; public |

The agent service itself listens on port 8080 and provides `/status`, `/events`, `/stream` and `POST /sync` (202; 503 before its sync loop runs); its local API for subprocesses is on a Unix socket instead. The orchestrator’s session routes are the normal client-facing interface; it does not proxy the agent's `/status`, since the session record carries the status, model and pending question. Ended-session history from `/api/sessions/{id}/events` has the agent's format: the same NDJSON lines and the same 409 `{"error": "cursor_not_found", "cursor": ...}` for an unknown cursor.

The session log viewer reads `<ARCHIE_HOME_DIR>/sessions/*.jsonl` directly, so stopped sessions remain browsable. Usage totals come from `llm_request` events. Its list summaries and search query come from `archie_shared.session.index` and `archie_shared.session.search`, which the `sessions` plugin (`plugins/sessions/`) also uses inside the container, so the agent's `sessions.search` takes the viewer's syntax. For an active session, `/sessions/{id}/live` opens the agent `/stream` WebSocket and never sends on it. The insights pages read only `archie.db` (the metrics tables joined to the session records); each request first syncs it without waiting (if another sync holds the lock, the page renders from the current index with an "Index is updating" notice). The brain browser (`brain_web.py`) reads the brain root as the host resolves it (`archie_shared.brain.brain_root`). Its tree and file views only read, never create the root, and leave out dot-names, symlinks and the root `index.yaml`. Its search calls `archie_shared.brain.search(q, 50, refresh_index=False)`, the function behind the agent's `brain_search` tool, so results and order are the tool's. With `refresh_index=False` a stale index is rebuilt in memory only: the host never takes the brain lock or writes `index.yaml`, because its file locks and symlink resolution may differ from the container's. Without `rg` on the host's `PATH`, `search` scans the indexed entries' bodies in Python instead, skipping hidden paths and symlinks as `rg` does; it doesn't apply `.gitignore` rules. Files under the brain's top-level `plans/` (`archie_shared.brain.UNINDEXED_DIRS`) are working plans, not entries: the index and search skip them, and the agent's write and edit tools store them as given, with no `updated` stamp. The browser still lists and shows them. The viewer, insights and brain pages send a restrictive `Content-Security-Policy`; like every other page, they need a logged-in user (see [Login and access control](#login-and-access-control)).

### Workspaces

`/api/workspaces` describes the directories directly under `global.workspace_root`, as `Workspace` (`shared/src/archie_shared/workspaces.py`): `name`, `live_sessions` (from the tracker's memory), `last_session_at` (the newest `started_at` over the stored and in-memory session records) and `repos`. A workspace's repos are the workspace directory itself and its direct children that hold a git repository; hidden directories, symlinked children and deeper directories are not scanned. Each repo has `path` (relative to the workspace, `""` for the workspace itself), `origin`, `branch` (null when detached), `commit` and `worktrees` (`path`, `branch`, `commit`, `missing`). A linked worktree is listed under its repo, never as a repo of its own. At most 100 repos per workspace and 100 worktrees per repo are listed.

Everything is read from the filesystem on each request and nothing is stored; one workspace with four repos takes about 7 ms. The orchestrator never runs `git` here: sessions can write a repo's `.git/config`, and git runs commands named there (`core.fsmonitor`, filters) even for `git status`, so running git on the host would let a session execute host commands. `orchestrator/src/archie_orchestrator/workspaces.py` instead reads `HEAD`, loose refs, the first 8 MiB of `packed-refs`, the `origin` URL from the repo's own config (no includes or `insteadOf`; credentials, query and fragment are removed: all userinfo for HTTP(S), the password otherwise) and the worktree records. Those files are untrusted too: reads are confined to the workspace directory after resolving symlinks, accept only regular files and are size-capped. A file that can't be read or parsed gives null fields, or leaves out the repo or worktree it describes; it never fails the request. Paths git recorded inside a container (`/workspace/...`) are mapped to the host workspace; a worktree outside the workspace keeps its absolute host path. Repositories using the reftable ref format get a null `branch` and `commit`.

### Authentication API security

The orchestrator owns credential storage, static credential updates, OAuth callbacks and refresh. Credentials live in `archie.db`, encrypted with a key supplied at each start (`ARCHIE_CREDENTIALS_KEY` or a prompt) and never stored; there is one credential per provider, every session uses it, and only an admin writes it. Responses and logs are redacted. These routes need a logged-in user like the rest of the orchestrator, apart from the public OAuth callback (see [Login and access control](#login-and-access-control)). `bedrock` and `aws` are separate provider entries. See [Authentication and credentials](auth-credentials.md) for the complete provider, storage, CLI, OAuth, and agent-access contract.

### Login and access control

`AccessMiddleware` (`orchestrator/src/archie_orchestrator/access.py`) is the only middleware. It runs in front of every HTTP and WebSocket route, so a new route needs a logged-in user unless it is added to the public list. In order it rejects a path with a dot segment (400), a `Host` that doesn't name this orchestrator (400), and an `Origin` that isn't the orchestrator's (403); lets the public paths through (`/health`, `/setup`, `/setup/key`, `/setup/enrol`, `/login`, `/login/enrol`, `/api/device/code`, `/api/device/token`, `/static/*`, `/api/agent/*`, `/auth/callback/*`); and otherwise resolves the `ACTIVE` user from the login token, which is the `archie_login_<port>` cookie or an `Authorization: Bearer` header on API and WebSocket requests. A request with no user gets a redirect to `/setup` or `/login` (pages), 401 (API, htmx, `EventSource`) or a close before accept (WebSocket). While no credentials key is loaded, an admin's page requests are redirected to `/admin/key`. Handlers enforce the admin role (`access.require_admin`); session routes have no owner check, so every logged-in user reaches every session (see [Roles and shared access](login.md#roles-and-shared-access)).

Users and logins are rows in `archie.db` (`users`, `user_sessions`; see [Orchestrator datastore](#orchestrator-datastore)). Login is a password plus a TOTP code; the first admin is created on `/setup` with a one-time token printed to the `archie serve` console. The CLI and TUI log in through an RFC 8628 device flow approved on `/device`. `archie serve` refuses a non-loopback bind unless `public_url` is an `https://` URL: the orchestrator never terminates TLS. The agent's own port (8080, published on host loopback) has no user login. The full contract, including cookie attributes, CSRF rules and known limits, is in [User login](login.md).

## Turn and data flow

A user message follows this path:

1. The TUI sends a `message` command over the session WebSocket.
2. The orchestrator relays it to the agent without interpreting the command.
3. The agent publishes canonical events through the session coordinator. The coordinator orders
   them, persists persisted events before delivery, and broadcasts them to connected clients.
4. LLM provider streams become canonical text, request, tool, and terminal events. The catalog
   provider picks the client: `bedrock` (Converse), `bedrock-openai` (Responses on
   bedrock-runtime), `openai` (Responses on `https://api.openai.com/v1`, `openai-*` keys,
   authenticated with the `openai` API key credential; these requests leave AWS), or `ollama`. Tool calls may
   invoke native tools, the exec runner, or child agents through the `subagent` tool.
   Native `read` and `web_fetch` return images (PNG/JPEG/GIF/WebP) as image content, downscaled with
   Pillow to at most 1568px on the long edge and ~1.2MP. Images ride on `ToolResultBlock.images`
   in memory only; provider adapters send them when the model's catalog entry has `can_see`
   (Converse `image` blocks; Responses `input_image` data URLs) and otherwise substitute a fixed
   "image omitted" note. Ollama is always text-only. Inside exec, both tools return the caption text.
5. The orchestrator's metrics sync (every 15 s, plus on each insights page and `archie stats`
   run) tails the session logs into the metrics tables of `archie.db`. It never touches the relay.
6. The TUI's `SessionController` applies live and stored events through one `apply(event)` path. On connection or reconnect it opens the stream, buffers its frames, requests `/events?after=<last-applied-persisted-id>` (the whole log on first load, and again after a 409), then applies the buffered live events, reconciled by event ID and exact assistant request identity. Behind that path, the shared `TranscriptBuilder` (`archie_shared.transcript`), which the web viewer also uses, reduces events into the transcript model; see [How the TUI applies the events](session-protocol-walkthrough.md#10-how-the-tui-applies-the-events).

On a Kiro session (`ARCHIE_BACKEND=kiro`), step 4 runs in `KiroHarness` instead: Kiro CLI calls
the model over ACP, Archie's tools run in an in-process MCP server, and the ACP stream is
translated into the same canonical events. See [kiro.md](kiro.md).

The orchestrator WebSocket proxy is intended to be transparent: it forwards client text to the agent and agent text/binary frames back to the client without inspecting them.

## Terminal UI

The TUI (`cli/src/archie_cli/tui/`) is one window per orchestrator profile. `archie` builds an `HttpOrchestrator` for the default profile's base URL (its `public_url`, else `http://host:port`), sending the stored login token as a bearer header; with no token stored it first runs the device login in the terminal, and a 401 from the orchestrator stops the window and exits with ``Not logged in to <url>: run `archie login` ``. It also builds a `ProfileInfo` (sidebar label, web link, and `local`: true only for the default profile with no `ARCHIE_HOST`), and runs `ArchieApp` without a forced session. `archie start` builds the same client and focuses the newly created session.

- **`OrchestratorClient`** (`client.py`) is the only way the window reaches the orchestrator: the sessions feed (`GET /api/sessions/feed`, parsed from server-sent events), `GET /events` (a 409 raises `CursorNotFound`), the session WebSocket, `GET`/`PATCH`/`DELETE /api/sessions/{id}`, `POST /api/sessions`, `GET /api/sessions/defaults` (the New session dialog's backend when no session is on screen), `GET /api/workspaces`, and for tasks `GET /api/tasks`, `GET /api/tasks/{id}`, `GET /api/tasks/counts` and `POST /api/tasks/{id}/approve` (a 404 means an orchestrator without tasks). `HttpOrchestrator` implements it over HTTP; tests use a fake (`tests/tui_fakes.py`). A feed that sends no byte for 40 s (the server pings after 15 s of silence) counts as dead.
- **`ArchieApp`** (`app.py`) follows the feed, which alone drives the sidebar: workspace bands sorted by name, sessions oldest first, each row with its status glyph, name, age and `location` (repo and branch). Ended sessions are hidden unless on screen. The feed reconnects forever with a 0.5 → 8 s back-off; each snapshot replaces every record and re-syncs the controllers, and an on-screen session missing from it is fetched on its own (a 404 shows it as ended). A `session` event for a session that isn't on screen may post a notice (it ended or failed to start, asks a question, failed a turn, or has a new reply); the on-screen session's `unseen` is cleared with `PATCH`. The app keeps a `SessionController` per visited session, at most five, evicting the least recently shown one that has no `!` command running and no answer being sent. Switches run one at a time under a lock, and a switch overtaken by a newer one does nothing.
- **Tasks** (`tui/tasks.py`, `app.py`, `status.py`): the app reads `GET /api/tasks/counts` at start and every 10 s, and after an approval, and the status bar of the session on screen shows `Tasks: 2 pending · 1 queued`, leaving out a zero count and hiding the field when both are zero. A failed read just hides the counts; only a 401 logs the window out. ctrl+t (listed under f1) opens the task list, newest first (the route's default 100). Choosing a task reads it again; one with a live session opens that session as the sidebar does, any other opens a dialog with its prompt and settings, and Approve for a pending task (queued tasks are already approved). The TUI doesn't edit, delete or create tasks; the web pages do.
- **`SessionController`** (`session.py`) holds one session's client state with no widgets: the stream and its reconnect, the replay cursor and event dedup, the `TranscriptBuilder`, accounting and status-bar values, turn state, the pending question, the `!` shell, client-only timeline entries (turn status, client errors, shell output, each anchored after the node that was last when it was added), and the input's draft and history. It connects once its record is live and has left `starting`; an ended session only loads its log. History and live frames take the same `apply(event)` path, described under [Turn and data flow](#turn-and-data-flow). A lost stream is retried with a 0.5 → 8 s back-off while the feed says the session is live; a 4004 close or an ended record stops it. An outage adds one `Connection lost; reconnecting…` row to the session on screen; background controllers retry silently.
- **`SessionPane`** (`pane.py`) is the view of the on-screen controller, and only that session has one mounted. `attach` renders the controller's current state (the transcript rebuilt from the builder's root nodes with the client entries after their anchors, then status, question and turn) and then follows its changes as its `SessionListener`; `detach` hands the draft and history back. Tool and subagent views open on a per-pane stack in the transcript's place and follow live updates; esc pops them (and does nothing else while one is open), and the activity line is blank while one is open.
- Dialogs (new session, rename, stop, keys, quit) and the command palette act through the client; a failed session action shows as a client row in its pane, a failed app action as a notice. Quitting closes the window and leaves every session running.
- `!command` runs `docker exec` on the client's machine, so a controller runs it only when the profile is `local`; otherwise it adds a client row. ctrl+g runs `$EDITOR` inside Textual's `suspend()`, which stalls the whole event loop, so afterwards the feed is reopened and every following controller replaces its stream at once, without outage rows for it.

## Event layers

The public event union is the only server-to-client event contract for both live delivery and
history reads. The complete catalog, field types, persisted/live-only classification, identity rules,
and migration contract are in [Event specification](event-spec.md).

Public events are flat tagged `msgspec` records defined in
`shared/src/archie_shared/events.py`. Persisted records are newline-delimited JSON in:

```text
<ARCHIE_HOME_DIR>/sessions/<session-id>.jsonl
```

The persisted stream includes `session_started`, `user_message`, `iteration_start`, `llm_request`,
`context_compacted`, `tool_call`, `tool_result`, `assistant_reasoning`, `assistant_message`,
`turn_complete`, `turn_error`, and `turn_interrupted`. The live-only set is exactly `handshake`,
`session_status`, `text_delta`, `reasoning_delta`, and `error_notice`.

Root turns may compact at iteration boundaries before a provider request. Manual `/compact` performs
one dedicated no-tools summary request and replaces the in-memory root transcript with one compacted
user turn; automatic threshold and cold-cache compactions use the same replacement. After the
summary, the replacement turn has a block that names the session log path and explains how to
search it (event types, `turn`, `content`, `input`, `tool_use_id`), so the agent can recover details
the summary dropped. The session log remains append-only: `compaction_start` is persisted before the
compaction `llm_request`, followed by `compaction_complete`. New compactions emit only this pair;
clients still decode and render historical `context_compacted` records. The completion carries the
status, error or summary, token estimates, display cost, duration, and `skills_loaded` (the skills
loaded when compaction started). Compaction failures are reported through the failed completion,
not a separate `error_notice`. Compaction
requests use `purpose=compaction`, run on and are priced at the native light tier's model (`agent.subagents.native.light`), and contribute to
session totals without changing the active conversation context display.

`GET /events` returns ordered persisted NDJSON. Its optional `after` parameter is the client's last
applied persisted event ID; live-only frames never advance that cursor. The TUI applies history
and live frames through `SessionController.apply(event)`; both paths deduplicate by event ID,
and the shared `TranscriptBuilder` reconciles streamed text by request identity.

A connect sends one live-only `handshake` containing protocol and session identity, followed by
one `session_status` frame carrying the current model, Git branch, session state and any pending
question. There is no
`session_snapshot` or `session_info` envelope and no parallel wire event schema.
`PROTOCOL_VERSION` is 5; clients and agents use this final contract together.

The coordinator persists a persisted event before enqueueing it for broadcast. Live-only events are
never appended. `text_delta` and `reasoning_delta` are intentionally excluded from history reads;
assistant content is rebuilt from persisted `assistant_message` events and the model's readable
reasoning from `assistant_reasoning` events, with partial text retained before an interruption or
error. Opaque reasoning data (signatures, encrypted content) stays on the agent's in-memory turns
and is never persisted. `llm_request` contains provider usage and immutable cost, so it is the sole
accounting source for clients and the orchestrator metrics index.

## Logs, accounting, and metrics

### Canonical log rules

- `SessionLog.append()` validates canonical events and rejects conflicting duplicate IDs; identical duplicates are idempotent.
- `SessionLog.read()` preserves append order and skips malformed or unrecognised records with a warning.
- The user message is written before provider streaming; available assistant text is written before the matching terminal event, including partial text on interruption or error.
- Legacy `MessageEntry` structures remain only in `session.migrate` for the one-shot host migration; direct `!` shell output is rendered only by the initiating TUI.

Each `llm_request` contains the model key, status, sent time, duration, token categories (`input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`), context token count, immutable `cost_usd`, and `purpose` (`conversation` or `compaction`). Session totals are recomputed from these events on disk, so a newly attached client does not depend on the agent process’s in-memory state. Model changes are live-only status updates and do not reprice historical requests.

### Subagent scopes

Root events use `scope=None`. A child’s scope is the launching `subagent` tool call’s `tool_use_id`; `subagent_index` identifies the child’s display slot. Logs written before the tool was renamed call it `task`, with the same input; the shared tool rows, summaries and metrics index accept both names, and new events always use `subagent`. The parent of a scope is found through the launching tool call. `scope_direct_costs` sums requests in one scope; `scope_inclusive_costs` adds descendants with cycle protection. Request identity is `(scope, subagent_index, turn, iteration, request_id)`.

### Orchestrator operational logs

The host orchestrator writes coloured terminal output plus two files under `<ARCHIE_HOME_DIR>/logs/`:

- `orchestrator.error.log` contains non-access application and Uvicorn logs.
- `orchestrator.access.log` contains HTTP access logs from `uvicorn.access`.

At startup, an existing file is moved to the matching `.1` path (one backup generation). Log level and service/logger name are colourised in terminal and file output. `LOG_LEVEL` controls the minimum level and defaults to `INFO`.

### Orchestrator datastore

`<ARCHIE_HOME_DIR>/archie.db` (`orchestrator/src/archie_orchestrator/store.py`) is the orchestrator's datastore. It holds canonical tables, which are never rebuilt, and the rebuildable metrics tables described below. The canonical tables are:

- `sessions`: one row per session with the `SessionDescriptor` fields except the computed `container_name` (`unseen` as 0/1, `question` as JSON, and `name` and `name_source` together as one `name` column holding `<source>:<name>`: `id:proj-01kx77jkz8`, `user:Review PR 26`, `llm:Workspaces API`, `agent:Fix flaky login test`; schema version 2 introduced the prefix and dropped `name_fixed`; `location` as JSON, added by schema version 3), indexed on `status` and `started_at`. A row stops changing once its session ends, apart from `PATCH`, so it is also the historical record. Only the session tracker writes it, apart from the `owner_id` backfill when the first admin is created.
- `meta`: key/value rows; `metrics_version` holds the metrics schema version.
- `users` and `user_sessions`, added by migration 5 (see [User login](login.md#data-model)): `users` has one row per person (`username` unique ignoring case, an argon2id `password_hash`, a nullable base32 `totp_secret`, encrypted once a credentials key exists, `role` `ADMIN`/`MEMBER`, `state` `ACTIVE`/`DISABLED`); `user_sessions` has one row per login (`token_hash` is the SHA-256 of the token, `label`, `created_at`, a fixed `expires_at`), indexed on `user_id`. Migration 5 also adds the nullable `sessions.owner_id`. Neither new table has foreign keys, so deleting a user never deletes sessions. `sessions.owner_id` is store-only (not in `SessionDescriptor`) and attribution only: `POST /api/sessions` sets it to the caller, and creating the first admin sets it on rows that have none; the scheduler sets it to a task's `approved_by`, and the only read is `SessionStore.owner_id`, which gives a task an agent creates its `created_by`.
- `credentials` and `oauth_clients`, added by migration 6 (see [Credential storage](auth-credentials.md#credential-storage)): `credentials` has one row per `provider` (the primary key) with the fields as one encrypted JSON object in `secret` (associated data `credential|<provider>`), plus plain `kind`, `expires_at`, `has_refresh`, `updated_at` and `hints` (added by migration 7: a JSON object of each field's masked hint, NULL until computed; see [Field hints](auth-credentials.md#field-hints)); `oauth_clients` has one row per provider with a plain `client_id`, an encrypted, nullable `secret` and a plain `secret_hint` (added by migration 9: the secret's masked hint, NULL for a public client). The `meta` rows `credentials_key_id` and `credentials_key_check` record that a credentials key exists and let a wrong key fail start-up.
- `config` and `config_history`, added by migration 7 (see [Config documents](#config-documents)): `config` has one row per document (`document` is the primary key: `core` or `plugin:<id>`) with the JSON `value`, a `revision` of at least 1, `updated_at` and `updated_by` (a user ID; NULL for the import); `config_history` has one row per saved version (`document`, `revision`, `old_value` (NULL for a new document), `new_value`, `user_id`, `username`, `changed_at`), indexed on `(document, revision)`. It keeps the username so a version stays attributed after the user is deleted.
- `tasks`, added by migration 10 (see [Tasks](#tasks)): one row per task. `id` is `INTEGER PRIMARY KEY AUTOINCREMENT`, so a deleted task's id is never reused and a quoted `T-42` never names another task. The columns are `title`, `prompt`, `workspace`, `backend` (`native`, `kiro` or NULL, with a CHECK; NULL means `global.backend`), `tier` (`light`, `standard`, `deep` or NULL, with a CHECK), `model` (an override of the tier, or NULL), `created_by` and `approved_by` (`users.user_id`), `created_from` (the creating session's ID, NULL for an operator's task), `untrusted` (0/1), `approved_at`, `session_id`, `started_at`, `last_error`, `created_at` and `updated_at`, indexed on `session_id`. There is no status column: a task's state is derived from `approved_at`, `session_id` and the session's record. As elsewhere in this database, no column is a foreign key. `updated_at` changes with every write, which the scheduler's claim relies on. `TaskStore` (`store.py`) is the only code that reads or writes the table.

The canonical schema is versioned by `PRAGMA user_version` and changed only by the ordered migrations in `store.MIGRATIONS`, each in its own transaction under an exclusive `flock` on `archie.db.lock`. A database newer than the code is refused. Migration 1 creates both tables and imports every log already in `<ARCHIE_HOME_DIR>/sessions` once, as a `stopped` row whose `name` is the session ID: `started_at` is the `session_started` time, else the ID's ULID time, else the log's mtime; `last_activity_at` and `ended_at` are the log's mtime; `model_key` is the last root request's model, else the `session_started` model; `backend` is `kiro` for a `kiro/` model. Whichever process opens the database first (the orchestrator, `archie stats` or `archie migrate-sessions`) runs it. After that, a session gets its row from the tracker when it is created or when reconcile adopts its running container. Migration 2 prefixes each `name` with its source and drops `name_fixed`; migration 3 adds the nullable `location` column, leaving existing rows null (they aren't backfilled); migration 4 adds `sessions.agent_token_hash`; migration 5 creates `users` and `user_sessions` and adds `sessions.owner_id`, leaving existing rows with no owner until the first admin is created; migration 6 creates `credentials` and `oauth_clients`; migration 7 creates `config` and `config_history` and adds `credentials.hints`; migration 8 writes `enabled: true` into every manifest plugin's document that has no `enabled`, on a database whose config was already imported (history username "Upgrade"); migration 9 adds `oauth_clients.secret_hint`; migration 10 creates `tasks`. The import of `config.yaml` isn't a migration, because it rewrites the file; the orchestrator runs it at startup. `migrate` keeps `archie.db` at mode `0600`. `archie stats` runs migration 5 too, so it can upgrade a database an older orchestrator can then no longer open.

Access is synchronous `sqlite3` with one short-lived connection per call (WAL, 5 s busy timeout); the orchestrator calls it through `asyncio.to_thread`, and the API reads live records from the tracker's memory, so requests don't wait on the SQLite lock.

The old `<ARCHIE_HOME_DIR>/metrics.db` (with its `-wal`, `-shm`, `.lock` and `.legacy.*` files) is no longer read or written, and can be deleted.

### Orchestrator metrics

The metrics index is the `metrics_*` tables of `archie.db`: a derived, metadata-only index of every log in `<ARCHIE_HOME_DIR>/sessions`. `MetricsIndex` (`orchestrator/src/archie_orchestrator/metrics.py`) reads each log from a byte offset stored in `metrics_ingest_files` and folds the canonical events into tables:

- `metrics_requests`: one row per `llm_request`, including `status`, `stop_reason`, `error`, `subagent_index` and `purpose`, and for Kiro turns `context_pct`, `context_pct_max`, `context_samples` and `kiro_requests` (NULL otherwise). Recorded cost is never repriced. Insights and `archie stats` show a turn's context as the percentage when it has one (Kiro), else as tokens.
- `metrics_turns`: root turns with status (`open`, `completed`, `error`, `interrupted`) and first/last request times.
- `metrics_tool_calls`: name, skill name for `skill` calls, request time and model, error flag, duration (`0` stored as NULL), result size, and the first line of an error result (≤200 characters).
- `metrics_compactions`: reason, status, tokens before and after, saving and duration.
- `metrics_subagents`: one row per `tasks` entry of a `subagent` call (or a `task` call in logs from before the rename) with its agent name, parent scope, and outcome from the child's terminal turn event.
- `metrics_ingest_files`: offset, size, mtime, first-line hash, invalid-line count and last error per log.

The tables join to `sessions` on `session_id` (no foreign key) for workspace, start time, last activity and name; the metrics sync never writes `sessions`. A log whose session has no `sessions` row is skipped and recorded in `metrics_ingest_files` with the error `no session record`; it is checked again on every sync and is not an error in strict mode. Insights and `archie stats` list only sessions whose log was indexed without error, and show a session's name unless it is only the ID (the stored name doesn't start with `id:`).

No other message content, tool input or tool output is stored. Sync is incremental and idempotent: unchanged files are skipped by size and mtime, a trailing partial line waits for the next sync, and a log that shrank or whose first line changed is re-ingested from the start. Rows for deleted logs are kept. Invalid lines are counted and skipped; an unreadable file records its error and the sync moves on.

The orchestrator syncs every 15 seconds; `/insights` pages and `archie stats` sync before they query. Each sync and rebuild first runs any pending canonical migrations, then holds the exclusive `flock` on `archie.db.lock`. The metrics schema version is the `meta` row `metrics_version` (currently 6); when it is missing or different, every `metrics_*` table is dropped and recreated, with the new version row, in one transaction and refilled from the logs, and the canonical tables are left alone. `archie migrate-sessions` rebuilds the metrics tables the same way from the migrated logs in strict mode, so a file or SQLite error fails the command; `--db` chooses the database (default `<ARCHIE_HOME_DIR>/archie.db`). Queries for both surfaces live in `insights.py`. The index is a view of the logs, not a replacement for the session JSONL source of truth.

## Configuration, security, and ownership

`shared/config.py` resolves `ARCHIE_HOME_DIR` (default `~/.nexus`), `ARCHIE_PERSONA_DIR` (host repository `persona`, container `/opt/archie/persona`), and `ARCHIE_PLUGINS_DIR` (host repository `plugins`, container `/opt/archie/plugins`). `ARCHIE_BRAIN_DIR` defaults to `<ARCHIE_HOME_DIR>/brain`; a relative override is resolved beneath the home directory, while an absolute override is used as-is. An absolute brain override must also be available inside the container through the runtime environment/mount configuration. `ARCHIE_HOST` is a CLI-only override for targeting an orchestrator: `host[:port]` (port 7600 when none is given) or an `https://` URL, which becomes a profile with that `public_url`. A non-loopback `host[:port]` can't carry a login token.

`config.yaml` holds only the host keys: `global.workspace_root`, `orchestrator.profiles` and `mounts`. They stay in a file only the host user edits, because a web admin must not be able to bind-mount host paths or move the orchestrator. Every other key is in `archie.db` (see [Config documents](#config-documents)). Defaults come from `shared/schemas.py`:

```yaml
global:
  workspace_root: ~/dev
orchestrator:
  profiles:
    default:
      host: 127.0.0.1
      port: 7600
```

`plugins.<id>` configures each plugin and is validated against its manifest; see [Configuration](config.md#plugins).

### Config documents

The database-owned keys are two kinds of JSON document in the `config` table: `core` (the rest of `global`, `agent`, `orchestrator.user_session_days` and `kiro`) and one `plugin:<id>` per plugin (`enabled`, `policy` and `settings`). Each has a `revision` that every save increases, and every save is recorded in `config_history`. A stored value is sparse: it holds only the keys that were given, so defaults that change in code still apply to keys nobody set. Documents never hold secrets.

- **Import:** the lifespan in `orchestrator/src/archie_orchestrator/app.py` migrates `archie.db`, then calls `config_store.import_config`, which does nothing once a `core` document exists. Otherwise it reads `config.yaml`, converts an old format (the 070 `tools` and `auth` sections, the keys removed in 122, and `plugins.<id>.auth.client_id`, which becomes an OAuth client), validates the result as a whole config, copies the file to `config.yaml.bak-<UTC timestamp>`, stores `core` and one `plugin:<id>` per plugin (every manifest plugin, with `enabled` written out: `true` unless the file said `false`) at revision 1 (history rows with no user) in one transaction, and rewrites `config.yaml` atomically with only the host keys. Comments in the file are lost; the backup keeps them. With no file it stores an empty `core`. An invalid file stops `archie serve` with the validation error and writes nothing. Checks that need the model catalogue (a model key, the compaction token limit) only log warnings at import, so a config that loaded before still upgrades. If the rewrite fails after the commit, the next start reports the leftover keys as stray keys.
- **Stray keys:** once a `core` document exists, a database-owned key in `config.yaml` is a load error that names the key and the Settings page it moved to (`schemas.stray_keys`). Any other unknown key is a validation error.
- **`ConfigSource`** (`config_source.py`) assembles the host keys from the file and the documents from the database into one `NexusConfig`, so a saved document or a file edit applies on the next use without restarting the orchestrator. It caches the result against the file's stat signature and the documents' revisions, so a repeated read costs one `stat` and one small query. `get()` raises `ConfigError` for an invalid config; `latest()` keeps the last valid config and logs one warning per invalid version. Before the import (no database, no `config` table or no `core` document) it reads the whole file as it did before. A document for a plugin that has no manifest any more is ignored with a warning.
- **Saving:** `config_store.save_document` validates a whole document with the config structs and the plugin manifest, then the context rules (catalogue model keys, `kiro.default_model` in `kiro.models`, `agent.compaction.tokens` within the native Light model's context). It checks the expected revision, increases it and writes the history row in one transaction. Errors are `FieldError(path, message)` with dotted paths and plain-sentence messages (`shared/src/archie_shared/config_errors.py`); a stale revision is a conflict that carries the current revision. A value equal to the stored one saves nothing. The admin API (`config_api.py`) wraps this. So do the Settings pages for the `core` document (`settings_web.py`, see [Settings pages](web-ui.md#settings-pages)): a tab saves only its own fields over the stored value, and leaves out a field that still has its code default and wasn't stored before. The plugin pages (`plugins_web.py`, see [Plugin pages](plugins.md#plugin-pages)) do the same for a `plugin:<id>` document, and also save its static credential and run Enable and Disable. A plugin with no stored `enabled` is enabled only when its manifest declares no credential (`plugin_enabled`, `default_enabled` in `shared/src/archie_shared/plugins/config.py`).
- **Clients:** the CLI reads only the host keys, with `schemas.load_host_config()`, and ignores the rest of the file. `archie auth login` reads a plugin's `enabled` and settings from `GET /api/config/plugins/<id>` and saves prompted settings with `PUT` at the revision it read; the TUI's model picker reads `kiro.models` from `GET /api/config/core`. There is no `archie config` command.

Use `profile/value` CLI arguments to select a named orchestrator profile for workspace or session commands. `archie serve` binds to the configured default profile. `archie serve` refuses a non-loopback host unless the profile's `public_url` is an `https://` URL (an HTTPS front end terminates TLS), and a `public_url` with a path; see [User login](login.md#https-deployment). A profile's `public_url`, when set, is also the base URL clients use for that orchestrator. Every client call needs a login: `archie login [PROFILE]` stores a token per base URL in `$XDG_CONFIG_HOME/archie/tokens.json`, and the CLI and TUI send it as a bearer token.

The agent owns the session process, provider requests, tool execution, and canonical log. The orchestrator owns Docker/session lifecycle, the session records and the metrics index. The CLI owns presentation and user commands; it must consume server-provided accounting rather than reconstructing prices. Containers receive read-write access to the selected workspace, the configured home directory, and persona content, so agent code and tools can modify those host-backed locations. That includes `archie.db`: a container can't decrypt the credentials in it, but it can write `user_sessions` rows and act as a user until the home mount is removed (see [User login](login.md#known-limits)). The agent gets config and credentials from the orchestrator rather than from the home directory's files (see [Agent config and credentials](#agent-config-and-credentials)).

## Change impact guide

- **Changing `shared/events.py`** affects persisted logs, replay, agent writes, orchestrator metrics, and clients. Add compatibility tests, update [event-spec.md](event-spec.md), and update this document.
- **Changing `shared/commands.py`** affects client commands, agent WebSocket dispatch, and protocol versioning.
- **Changing mounts, ports, or lifecycle** affects `Dockerfile`, orchestrator lifecycle, readiness checks, security assumptions, and local setup instructions.
- **Changing the `sessions` table or `SessionDescriptor`** affects the API, the feed, the CLI and existing databases: add a migration to `store.MIGRATIONS` (never edit an applied one) and update this document. Changing a `metrics_*` table needs a `METRICS_VERSION` bump, which rebuilds the metrics tables from the logs.
- **Changing tasks** (the `tasks` table, `TaskService`, `TaskScheduler`, the `/api/tasks*` and `/api/agent/tasks` routes, or the tracker's first-message queue) affects the operator API, the Tasks pages, the TUI, the `tasks` plugin and the start order that sends a prompt once: keep the claim before the release, and keep agents unable to approve, edit, start or delete (`tests/test_task_agent_api.py` checks this). Changing `tasks` needs a new migration (never edit an applied one); a new field on `TaskRecord` or `TaskView` also changes what the TUI client decodes. Update the route tables, [Tasks](#tasks), [web-ui.md](web-ui.md#tasks-pages) and `plugins/tasks/README.md`. Cover it with `tests/test_task_*.py`, `tests/test_session_tracker.py`, `tests/test_tui_tasks.py` and `plugins/tasks/tests`.
- **Changing auth (the access middleware, public paths, users, cookies or the device flow)** affects every route and every client. A new page or API route is behind login by default; add it to `access.PUBLIC_PATHS` or `PUBLIC_PREFIXES` only when it must work with no user, and give it its own check. Keep GET handlers free of side effects (`SameSite=Lax` sends the cookie on cross-site navigations), and update the route tables above and [login.md](login.md). Changing `users` or `user_sessions` needs a new migration (never edit an applied one). Cover access changes with tests in `tests/test_access.py`, `tests/test_login_web.py` and `tests/test_device_flow.py`; client changes also touch `cli/src/archie_cli/login.py`.
- **Changing accounting** requires tests for model switches, interruptions/errors, duplicate ingestion, and nested scopes.
- **Changing `persona/`** changes runtime prompts or capabilities without changing package APIs; review the resulting agent behavior and relevant skill/agent metadata.
- **Changing `plugins/<id>/`** changes one integration; `plugin.yaml` changes also affect host-side credential providers and the validation of the `plugin:<id>` config document. Follow [Plugins](plugins.md) and run the contract tests in `tests/test_plugin_layout.py`.