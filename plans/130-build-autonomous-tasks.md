# 130 — Autonomous tasks

Status: done
Branch: build-it/130-autonomous-tasks (base: main @ d30d3d2)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/130-autonomous-tasks

## Objective

Implement the autonomous task model described in the brain entry `projects/archie/roadmap/tasks.md` (the repository entry is `projects/archie/nexus-roadmap/tasks.md`). An interactive session will refine a request into a durable Brief and submit one task or a chain; the orchestrator will schedule isolated task sessions, own their lifecycle, and expose their records; each task session will pull its task, perform one turn with the task-mode rules, review its work, and finish with a Result or block with a question.

The completed feature will work for code, documents, actions, tracker issues and decision records, with no approval gate or automatic retry. Users can inspect tasks in the web/TUI, and can resume or cancel them through the authenticated operator API or tasks plugin; web/TUI detail actions provide the same operations.

## Context

The source design is the brain entry `projects/archie/nexus-roadmap/tasks.md`, read from `/home/archie/.nexus/brain` on 2026-12-10. It defines Brief, Plan, Journal, Review and Result text artefacts stored on task rows; statuses `pending`, `in_progress`, `blocked`, `done` and `cancelled`; one predecessor through `after_id`; scheduler capacity and Docker free-memory checks; task sessions marked by `sessions.task_id`; a first-party `tasks` exec namespace; task-mode input and question gates; schedules; slash-command expansion; and task views.

The repository currently has no task work-item implementation. It has session startup and tracking in `orchestrator/src/archie_orchestrator/lifecycle.py` and `tracker.py`, canonical SQLite migrations in `orchestrator/src/archie_orchestrator/store.py` (version 9), agent stream dispatch in `agent/src/archie_agent/app.py`, the native harness in `agent/src/archie_agent/harness.py`, Kiro harness support, and first-party integrations under `plugins/`. The earlier native delegation tool was renamed from `task` to `subagent` in plan 129, so `task` is available for this domain concept.

The work-skills branch `work-skills-rework` exists and contains the earlier refine, plan, review, implement and raise-pr material. The build will take the reusable content described by the source design, but the orchestrator task record—not brain artefacts—will own the live artefacts.

## Baseline

- Check commands: `scripts/dev test`; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`; shellcheck for changed shell scripts.
- Setup: `scripts/dev sync`.
- Setup leftovers: none in the build worktree.
- Failing before this work: none; `scripts/dev test` passed 7,258 tests in 275.24s, Ruff check passed, and 472 files were formatted.
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, and `plans/070-build-nexus-plugins.md` from the user's checkout.

## Decisions

| # | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Task transport from exec subprocesses | Extend the agent's existing Unix-socket local API as a proxy to authenticated orchestrator task endpoints | Let subprocesses inherit the agent token or mount/read `archie.db` | `host_config` deliberately removes the token from subprocess environments and agent code is guarded from host-file reads; the local API already exists for this trust boundary | self |
| D2 | Task persistence location | Add `tasks` and `sessions.task_id` to the canonical `archie.db` migrations | Brain files, metrics DB, or a separate task database | The design requires task/session joins, atomic lifecycle writes and config-store conventions in the existing canonical store | self |
| D3 | Task API shape | Agent-facing operation routes under `/api/agent/tasks/*` plus operator `/api/tasks/*` read/write routes; agent tokens authorize task-session calls and logged-in users authorize operator calls | Give the plugin direct database access or expose only agent routes | The agent gateway provides the container boundary, while the CLI/TUI and web views need operator routes with the existing user access rules | self |
| D4 | Task-session startup | `ARCHIE_TASK_ID` marks task mode; after startup the agent pulls its task through the local API, constructs the task-mode prompt, and starts exactly one harness turn | Have the orchestrator send a WebSocket message or put the Brief in an environment variable | The orchestrator currently never sends session input, and environment values would duplicate mutable task state | self |
| D5 | Task-mode interaction gate | Native task mode omits `question` but retains `subagent` and task/exec tools; Kiro task mode retains `@archie` MCP tools except `question` and retains `subagent`, while removing `disclose_context` and other Kiro built-ins; every client message, answer, model switch and interrupt is rejected, with cancellation remaining an orchestrator operation | Gate only at the orchestrator proxy or allow steering during a task | The container port is reachable without the proxy; the workflow needs exec/task operations and fresh-context review but no question or Kiro built-in interaction path | self |
| D6 | Task completion authority | The task plugin's `block` and `finish` operations are the only successful task outcomes; a root terminal event or dead container without either operation blocks the task | Infer completion from prose or accept a turn terminal event as done | Lifecycle state must be a durable column, not Journal prose, and a task must deliver a Result explicitly | self |
| D7 | Failure policy | Any crash, turn error, cost limit or killed container sets `blocked` with a status reason; no retries; resuming creates a new task session | Automatic retries or attempts | External writes may have happened before a crash and cannot be safely repeated | self |
| D8 | Chains | Store one nullable `after_id`; submit chains up front; start only when the predecessor is `done`; cancelled predecessor blocks the successor without cascading | Parent/child graphs, fan-in or lazy successor creation | The source design intentionally limits dependency shape and keeps breakdown outside orchestrator scheduling | self |
| D9 | Scheduling | Run a scheduler loop at a fixed 5-second tick plus wakeups on task/session changes; start oldest ready tasks up to `tasks.max_running`, subject to Docker free memory being at least the largest running Archie container's current memory usage | Catch-up scheduling only, a memory setting, or one active task per source | Existing Docker runtime is the only host-wide view available; using its daemon/container figures avoids adding a second memory policy and preserves the specified no-running-container behavior | self |
| D10 | Model/session settings | Pass task backend/model overrides as `ARCHIE_BACKEND` and `ARCHIE_TASK_MODEL`; the agent selects the task model before constructing its harness, otherwise it uses global/backend defaults; name the session with the task title and skip auto-titling | Reuse the interactive session model or switch only after the first task request | `PreparedStart` currently controls backend through environment and the task must not spend a request on model selection | self |
| D11 | Plugin representation and availability | Add a first-party `tasks` plugin with structured dict/JSON operation results, no credential, no external policy gates, and a manifest/config rule that it is always enabled; orchestrator caller authorization is the write boundary | Make tasks native model tools, allow users to disable the plugin, or gate task writes through external-plugin read/write policy | Task sessions must be able to finish or block even when ordinary integrations are disabled, and task operations mutate only Archie control-plane records | self |
| D12 | Brief creation | The task skill owns `/task`: invoke `refine`, write the specified Brief, then submit; `request` stays verbatim and the Brief is the only mutable submission artefact | Let the orchestrator or generic refine skill invent the Brief | This preserves the source request and makes a fresh task session self-contained | self |
| D13 | Slash-command handling | Add a `commands` declaration to `PluginManifest`; at `AgentHarness.handle_message` and Kiro `handle_message`, recognize built-in `/compact` first, otherwise expand a leading declared plugin command; user-defined commands stay out of scope | Rewrite the user message or implement user-defined database commands now | `/compact` is the existing built-in and both backends have one message entry point; the manifest is the authoritative shared contract and expansion can preserve the user's command argument | self |
| D14 | Views | Add a web task list/detail surface and TUI task count/list/detail using task records; pending tasks show the Brief and running tasks open their newest session read-only | Treat tasks as ordinary sessions only | Pending and blocked tasks have lifecycle information with no equivalent session view | self |
| D15 | Schedules | Store each schedule as a config document `schedule:<name>` with cron, timezone, enabled, title, workspace, backend, model and Brief; extend `config_store`, config API and Settings history/page validation for the new document kind; store last run in `meta`; use a 60-second tick and skip overlapping pending/in-progress runs | A schedules table, brain files, or accepting arbitrary config documents | Config documents already provide revisions/history, but new document validation and Settings support must be added explicitly; the source requires one missed run and no overlap | self |
| D16 | Code-task worktrees | Implement the code reference's isolated worktree/branch and stacked-PR rules in the task prompt/reference, while leaving merge tracking to the user | Have the orchestrator merge or track PR state | The design explicitly makes worktrees and PR delivery agent behavior, not orchestrator lifecycle | self |

## Requirements

- MUST persist tasks in `archie.db` with the specified title, status, status reason, predecessor, source, workspace, backend, model, verbatim request, Brief, Plan, Journal, Review, Result, attribution and timestamps.
  - AC: migration tests create a version-10 database, preserve existing sessions, enforce the task status check, and round-trip every task field through the store.
- MUST persist `sessions.task_id` and expose task/session association without changing existing interactive session payload compatibility.
  - AC: session migration tests preserve null for old rows and task-session tests create and read the association.
- MUST expose the task lifecycle `pending → in_progress → done|blocked`, `blocked → pending`, and cancellation from pending/in-progress/blocked, with done and cancelled final.
  - AC: store/service tests cover every valid transition and reject writes to final rows.
- MUST submit one Brief or an ordered chain only from an interactive caller, and reject task sessions attempting submission or writes to another task.
  - AC: authenticated agent API tests cover interactive-only submission, task-session authorization and cross-task rejection; M3 covers chain predecessor assignment.
- MUST start ready tasks only when the predecessor is done, capacity allows, and the memory check passes; ready tasks start oldest first.
  - AC: scheduler tests cover predecessor waiting, max-running 0/limit, memory insufficiency, oldest-first order, and wakeup after a session ends.
- MUST mark a task session with `task_id`, pass it into the container, select task settings, and stop the container after finish or block.
  - AC: lifecycle/tracker tests assert the environment, record, selected backend/model/name and stop behavior.
- MUST block a task after a crash, root turn error, cost limit, dead container, or task-session terminal event without `finish`/`block`, with no retry.
  - AC: tracker/task-service tests assert `blocked` and the recorded reason for each failure path, and restart reconciliation blocks orphaned in-progress tasks.
- MUST make task sessions pull their task and automatically run one turn with the task-mode prompt, without an orchestrator-sent message.
  - AC: native and Kiro agent tests assert one startup turn, a normal persisted `UserMessage`, and task data fetched through the socket proxy.
- MUST reject every task-session input command and omit the native question tool and Kiro built-ins.
  - AC: WebSocket tests assert message, answer, switch and interrupt commands receive no task input path; prompt/tool registry tests assert `question` and Kiro built-ins are absent in task mode.
- MUST provide task operations through the `tasks` exec namespace: interactive submit/list/query/get/resume/cancel, and task-session get/list/read-only plus plan, Journal, review, block and finish operations.
  - AC: plugin tests cover the operation matrix, structured results, invalid payloads and authorization errors.
- MUST implement Brief readiness and the task-mode output rules, including plan/do/fresh-context review/fix/deliver, authority from Outcome and Scope, evidence-based verification, no silent must-have relaxation, no duplicate external writes, and the three-failure stop rule.
  - AC: skill/prompt layout tests inspect required sections and a representative task harness records a plan, review and Result before finish.
- MUST support one predecessor chain and stacked code-task branches without merge tracking or automatic merge.
  - AC: chain integration tests pass the predecessor Result/branch to the successor and verify independent PR targets in the code reference.
- MUST support schedules with overlap skipping, one missed run, blocked-run continuity and read-only prior-run lookup.
  - AC: scheduler tests cover matching ticks, missed startup tick, pending/in-progress overlap, blocked predecessor and next-run creation.
- MUST implement `/task` and plugin skill references without rewriting user messages, while built-in commands take precedence.
  - AC: command expansion tests cover `/task <request>`, `/task` prompt, `/datadog`-style references and collision precedence.
- MUST expose task records in the web client and TUI with the specified ordering, status counts, Brief fallback for pending tasks and read-only newest-session view.
  - AC: web route/template tests and TUI tests assert ordering, filters, counts, pending Brief and session selection.
- MUST add and validate `tasks.max_running` with range 0–25 and default 10, and schedule documents through the existing config/settings validation path.
  - AC: schema/config tests reject out-of-range values, round-trip the default, and validate schedule documents and revisions.
- MUST update architecture and relevant plugin/prompt documentation for the new persisted table, agent routes, environment marker, task mode and views.
  - AC: documentation tests and a focused grep confirm the documented routes, migration and task-mode rules match the implementation.

Out of scope: epic-to-chain decomposition without per-issue refinement; user-defined slash commands; chief of staff and todo list; task size/duration observability; notifications; approval/review gates; task submission from task sessions; automatic retries; one-active-task-per-source; task size limits; configurable memory thresholds; dependency graphs; merge tracking; authority/permissions sections or Kind labels; separate plan/implement/review/work skills; brain-file orchestration; and bare IDs in human-readable artefacts.

## Design

### Overview

The orchestrator owns a new `TaskService` around the canonical `SessionStore` database. It persists tasks, authorizes task operations using the authenticated session's token and `sessions.task_id`, runs a scheduler, and starts task sessions through the existing `SessionTracker`/`Runtime` path. The agent exposes task operations to exec subprocesses through its existing local Unix socket, and the first-party plugin calls that local API. The agent starts task mode from `ARCHIE_TASK_ID`, removes interactive tools/commands, and runs one turn with a task-specific system prompt.

### Stack

No new dependency. Reuse SQLite and the migration conventions in `orchestrator/src/archie_orchestrator/store.py`, Starlette routes and auth in `agent_api.py`, the local Unix socket in `agent/src/archie_agent/local_api.py` (extended with POST/JSON proxy support), the plugin SDK/manifest loader in `agent/src/archie_agent/exec/` and `shared/src/archie_shared/plugins/`, a new Docker memory helper in `orchestrator/src/archie_orchestrator/docker.py`, and cron parsing through a small standard-library matcher for the five cron fields. If the cron parser cannot be implemented without a new dependency, keep the schedule feature blocked in Risks rather than adding an unpinned package.

### Code structure

- `shared/src/archie_shared/tasks.py` (new): task statuses and typed wire payloads shared by the orchestrator and task plugin.
- `orchestrator/src/archie_orchestrator/store.py`: migration 10, task row mapping and atomic task/session helpers.
- `orchestrator/src/archie_orchestrator/tasks.py` (new): task service, transition rules, caller authorization, scheduling and schedules.
- `orchestrator/src/archie_orchestrator/agent_api.py`: authenticated agent task operation routes.
- `orchestrator/src/archie_orchestrator/api.py`: logged-in operator task list/detail/resume/cancel routes for CLI/TUI/web clients.
- `orchestrator/src/archie_orchestrator/tracker.py` and `lifecycle.py`: task session metadata, startup, stop and terminal/failure callbacks.
- `orchestrator/src/archie_orchestrator/app.py`: scheduler lifecycle and task service wiring.
- `orchestrator/src/archie_orchestrator/docker.py` (new helpers): daemon memory and running Archie container stats.
- `shared/src/archie_shared/schemas.py` and settings modules: `tasks.max_running` and schedule validation.
- `shared/src/archie_shared/plugins/manifest.py` and `agent/src/archie_agent/commands.py` (new): declared plugin slash commands and expansion.
- `agent/src/archie_agent/host_config.py` and `local_api.py`: authenticated task-operation proxy for subprocesses; the local client gains POST/JSON support.
- `plugins/tasks/`: manifest, plugin client, task skill and tests; its manifest declares `/task`.
- `tests/test_task_service.py`, `tests/test_task_scheduler.py`, `tests/test_task_prompt.py`, `tests/test_task_views.py` and `plugins/tasks/tests/` (new): behavior coverage.
- `agent/src/archie_agent/app.py`, `harness.py`, `kiro/harness.py` and prompt builders: task-mode startup, command gate, tool omission and one-turn completion.
- `persona/prompts/task.md` and `persona/prompts/task-references/` (new): task-mode rules and code/document/action/issue/decision/review/plan references.
- `persona/skills/refine/` and `persona/skills/raise-pr/` (new in this branch, copied/adapted from `work-skills-rework`), plus the `plugins/tasks` task skill: refinement and `/task` submission.
- `orchestrator/src/archie_orchestrator/schedules.py` (new): cron matching and schedule document handling.
- `orchestrator/src/archie_orchestrator/pages.py`, `orchestrator/src/archie_orchestrator/templates/`, `orchestrator/src/archie_orchestrator/static/` and `cli/src/archie_cli/tui/`: task views.
- `orchestrator/src/archie_orchestrator/config_store.py`, `config_api.py`, `settings_web.py` and `shared/src/archie_shared/schemas.py`: schedule documents and task capacity settings.

### Data model

`tasks` has integer `id` shown as `T-<id>`, `title`, status check, nullable `status_reason`, nullable `after_id`, nullable `source`, nullable `workspace`, nullable `backend`, nullable `model`, required verbatim `request` and `brief`, nullable `plan`, append-only `journal` and `review`, nullable one-write `result`, nullable `created_by`, required `created_at` and `updated_at`. `workspace = NULL` means the configured scratch workspace name and is resolved before `PreparedStart`; the existing lifecycle then creates the session-specific scratch directory during `run_start`. Otherwise it names an existing workspace. `sessions.task_id` is nullable and indexed. There are no foreign keys, matching existing store migrations.

All task timestamps are ISO-8601 UTC TEXT values; `created_at` and `updated_at` are required, and `updated_at` changes on every write. `created_by` is a nullable user-id TEXT. Journal and Review are newline-delimited named Markdown entries appended by the service, not parsed for lifecycle decisions. Status is a SQLite CHECK enum and `result`/`status_reason` are TEXT.

The `tasks` plugin wire shape is JSON-compatible: `submit` takes `{title, request, brief, workspace?, source?, backend?, model?, after_id?}` or an ordered `chain` list of those items; `list`/`query` take optional status/source/text filters and paging; `get` takes `id`; `resume` takes `id` and revised `brief`; `cancel` takes `id`; task-session writes take `id` plus one text field; `block` takes `id, question` and writes the question to `status_reason` while leaving `result` empty; `finish` takes `id, result` and writes the one-time Result. Responses return the full task object, and errors return `{error, code}` without secrets.

`tasks.max_running` is a validated integer 0–25 with default 10 in the core config document and is included in the schema settings-page map. Schedule documents use the existing config store with document names `schedule:<name>` and fields `cron`, `timezone`, `enabled`, `title`, `workspace`, `backend`, `model` and `brief`; `config_store`, config API and Settings validate and edit these documents, while `meta` stores `schedule:<name>:last_run`.

### Data flow

Interactive `/task` expands to the task skill, which refines the request, writes a standalone Brief and calls the authenticated orchestrator task route. The service inserts a pending row or ordered chain.

The scheduler selects oldest ready rows, checks predecessor status, task capacity and Docker memory using daemon `MemTotal` minus current `docker stats` usage for running Archie containers (no running containers passes), creates a prepared session with `ARCHIE_TASK_ID` and optional `ARCHIE_TASK_MODEL`, stores `task_id` before starting it, and marks the task in progress. The agent pulls the task through its local proxy, starts one root turn with `persona/prompts/task.md`, and invokes task plugin operations. `block` or `finish` atomically updates the task and then stops the container; the agent operation response is returned before the stop is attempted. A crash/terminal event without either operation blocks the task. On orchestrator restart, an in-progress task with a live associated session remains in progress; only one with no live session is blocked. Resume writes the revised Brief and returns the task to pending; the next session sees the Brief, Plan, Journal, Review and work branch.

A schedule tick matches the cron in the schedule's timezone against `last_run` and now; after startup, any match in that interval creates exactly one run. Each scheduled task has `source = schedule:<name>`, `request = Scheduled run: <name>`, the schedule's Brief, and no `after_id`, so a blocked run never stalls the next tick. The scheduler updates `meta` only when it creates the run and skips a tick when the most recent task with that source is pending or in progress. The task's own read-only task queries provide prior-run continuity.

### Error handling

- Invalid Brief, operation payload or lifecycle transition returns a structured task-plugin error and leaves the row unchanged.
- Missing/invalid agent token returns 401; a task-session operation for another task or an interactive-only operation returns 403.
- SQLite failures return 500 from agent routes and do not claim an external task outcome; the agent task turn blocks if it cannot establish the result.
- Cancelling an in-progress task transitions it to `cancelled` before stopping its session; later terminal/dead-container events ignore final task rows, so they cannot overwrite cancellation with `blocked`. A stop failure is reported and does not repeat the cancellation write.
- A `finish`/`block` call while the task session is starting or stopping returns a conflict and leaves the task outcome unchanged; once the task transition succeeds, stopping the container is attempted and a stop failure is reported without repeating the operation.
- Session preparation/start failures block the task and retain the error as `status_reason`; no retry occurs.
- A predecessor blocked state leaves successors pending; a cancelled predecessor blocks the successor with `predecessor cancelled`.
- A task's `finish`/`block` write is checked before any repeated external write; uncertain outcomes block instead of repeating.
- Invalid cron/timezone or schedule configuration is rejected by config validation and does not create a run.
- Scheduler memory/Docker errors leave tasks pending and retry on the next wakeup; they do not block work that has not started.

### Non-functional

Task writes are serialized through the existing SQLite lock/short-lived connection pattern. Scheduler starts are idempotent by checking the task status before assigning a session. Agent task routes never expose host paths or credentials. Plugin subprocesses can reach only the local socket; the host-facing task routes require the session bearer token. Human-readable artefacts use named headings and never bare identifiers.

### Config / infra

Migration 10 is applied by normal orchestrator startup and stats/store callers. The scheduler is started and cancelled with the orchestrator lifespan. `ARCHIE_TASK_ID` is added only to task containers. No Docker memory limit is configured; free memory is read from Docker at scheduling time. No new dependency or environment secret is added.

## Milestones

### [x] M1 — Persist and expose one task through the authenticated agent boundary

- **Approach:** Add the shared task payload/status types, migration 10, store CRUD/transition methods and `TaskService` operation authorization. Add `/api/agent/tasks` routes for interactive `submit` (one Brief only), `list`, `get`, and task-session `get`, read-only list, `write_plan`, `append_journal`, `append_review`, `block` and `finish`; `query`, `resume`, `cancel` and ordered chain submission are M3. Then proxy these routes through the agent local API and add the `plugins/tasks` client. Follow `agent_api.py` bearer validation, `store.py` migration conventions and existing plugin tests. Keep scheduling and session startup out of this tracer slice; the service can return pending rows.
- **Test seam:** The local Unix-socket task client calling the Starlette agent API and the orchestrator's authenticated `/api/agent/tasks` routes against a migrated SQLite database.
- **Edge cases:** final task write → 409; unknown task → 404; wrong caller/task → 403; malformed Brief/operation → 400; token not live → 401; store error → 500.
- **Deliverable:** An interactive session can submit/list/get a task through `tasks`, and a task caller can append artefacts or finish/block only its own task.
- **Verify:** `scripts/dev test tests/test_session_migration.py tests/test_session_store.py tests/test_agent_sync_api.py tests/test_local_api.py tests/test_plugin_manifest.py tests/test_task_service.py plugins/tasks/tests` passes; `scripts/dev ruff check .` passes.
- **Outcome:** Added migration 10 with `tasks` and `sessions.task_id`, `TaskStore`/`TaskService` validation and ownership checks, authenticated `/api/agent/tasks`, local-socket forwarding, manifest command metadata, and the always-enabled `tasks` plugin. Added storage, API, plugin transport and migration compatibility tests. Evidence: `scripts/dev test` passed 7,268 tests; `scripts/dev ruff check .`, `scripts/dev ruff format --check .`, and `git diff --check` passed.

### [x] M2 — Start one task session and enforce task mode

- **Approach:** Add `task_id` to the session descriptor/store and `PreparedStart`, pass `ARCHIE_TASK_ID` and `ARCHIE_TASK_MODEL`, name task sessions from the task title, and disable auto-titling for them. Add a `TaskService.start(task_id)` trigger that M3's scheduler will call. Add tracker callbacks for task start/finish/block and live-session failure; startup reconciliation remains M3. Add native and Kiro task-mode startup: pull the task through the local API, build the task prompt, run one turn, apply the exact tool gates from D5, and reject every stream command while preserving orchestrator cancellation. Follow the existing `_backend_lifespan`, `AgentHarness.handle_message`, Kiro harness startup and stream dispatch patterns.
- **Test seam:** `SessionTracker.create`/runtime fake plus agent `lifespan` and WebSocket stream tests.
- **Edge cases:** task fetch failure → blocked; root terminal without task outcome → blocked; dead container → blocked; finish/block → stop once; client commands → rejected without a turn.
- **Deliverable:** `TaskService.start(task_id)` can start a pending task once in an isolated task session, and that session cannot receive user input or ask a question.
- **Verify:** `scripts/dev test tests/test_orchestrator_lifecycle.py tests/test_session_tracker.py tests/test_session_store.py tests/test_harness.py tests/test_kiro_harness.py tests/test_question_tool.py tests/test_ws_integration.py tests/test_task_service.py plugins/tasks/tests` passes; `scripts/dev ruff check .` passes.
- **Outcome:** `SessionDescriptor.task_id` (stored by `insert`, read back by `_from_row`), `PreparedStart.task_id/model` and `ARCHIE_TASK_ID`/`ARCHIE_TASK_MODEL` on task containers only. `TaskService.start` claims a pending task atomically (`TaskStore.transition`), starts a session named after the task, and blocks the task if the start fails. The tracker's `task_hook` reports a task session's root `turn_complete`/`turn_error` and its end; `TaskService.on_session_event` blocks an in-progress task left without an outcome and stops the session. `finish`/`block` work only on an in-progress task; the session stops when its turn ends, with a 60 s fallback. Task sessions are never titled. The agent's `task_mode` module pulls the task through `host_config`, waits up to 30 s for the tracker to attach, then runs one turn with the Brief; an unreadable task is blocked. Both harnesses omit `question` in task mode, and the stream rejects every command with a `task_session` notice. Tests: `tests/test_task_session.py` (24 cases). Evidence: the full suite ran 7,294 passed and 2 failed (two test runtimes with the old `prepare` signature); the tracker now passes task options only for task sessions, and the affected files then passed (216 passed). `ruff check .` and `ruff format --check .` passed.

### [x] M3 — Schedule ready tasks, chains and failures

- **Approach:** Add scheduler wakeups/tick, predecessor readiness, oldest-first capacity, Docker free-memory inspection using the planned `docker info`/`docker stats` formula, task/session reconciliation, cancellation/resume, and operator `/api/tasks/*` routes for authenticated list/get/resume/cancel. Add chain submission/query and predecessor Result propagation. Add `tasks.max_running` to `CoreConfig`/`NexusConfig`, including schema settings-page mapping and validation. Add schedule document validation and API/service support, with `orchestrator/src/archie_orchestrator/schedules.py` matching five-field cron expressions in the declared timezone; each run uses `source = schedule:<name>`, `request = Scheduled run: <name>`, the stored Brief and no `after_id`. Implement overlap skip and one-missed-run startup behavior, then wire scheduler/service lifecycle into `app.py` and tracker events. Use the existing runtime fake and app lifespan fixtures; do not add merge tracking or retries.
- **Test seam:** `TaskService` and scheduler with fake clock/runtime/store, plus app lifespan and tracker event tests.
- **Edge cases:** max-running 0; equal memory; no running sessions; Docker stats unavailable; chain predecessor blocked/cancelled; crash after external write; orchestrator restart with in-progress task; overlapping/missed schedule ticks.
- **Deliverable:** Ready tasks and schedules run automatically with durable lifecycle behavior and no automatic retry.
- **Verify:** `scripts/dev test tests/test_session_tracker.py tests/test_orchestrator_app_lifecycle.py tests/test_config_store.py tests/test_nexus_config.py tests/test_task_service.py tests/test_task_scheduler.py` passes; `scripts/dev ruff check .` passes.
- **Outcome:** `TaskScheduler` (in `tasks.py`) runs every 5 s and on wake (task changes, any session record change): it starts ready tasks oldest first up to `tasks.max_running` (new `TasksConfig` in `CoreConfig`/`NexusConfig`, 0–25, default 10, on Settings › General) while `docker.memory_view()` shows free memory (`MemTotal` minus every container's `docker stats` usage) of at least the largest archie session's usage; an unknown memory view starts nothing. `TaskService` gained `submit` with `after_id`, `submit_chain`, `query`, `resume` (revised Brief; drops a cancelled predecessor), `cancel` (cancels first, stops the session, blocks pending successors with "predecessor cancelled", no cascade) and `reconcile` (startup: in-progress tasks with no live session are blocked). Operator routes `GET /api/tasks`, `GET /api/tasks/{id}`, `POST /api/tasks/{id}/resume|cancel`; agent ops `query`, `resume`, `cancel` and `submit` with `chain` (interactive only). The agent adds the predecessor's Result to a successor's prompt. Schedules: `schedules.py` (cron parser and matcher, `ScheduleConfig`), `schedule:<name>` documents validated and saved by `config_store` with history, `GET/PUT /api/config/schedules/{name}`, history labels; each run has `source = schedule:<name>`, `request = Scheduled run: <name>` and no `after_id`; a pending or in-progress run skips the tick, a run missed while down happens once. Tests: `tests/test_task_scheduler.py` (40 cases). Evidence: `scripts/dev test` 7,336 passed; `ruff check .`, `ruff format --check .` and `git diff --check` passed.

### [x] M4 — Implement Brief refinement, task prompt and workflow references

- **Approach:** Adapt `work-skills-rework`'s refine/raise-pr material into repository persona skills, add the task skill and `persona/prompts/task.md`, and add output references for code, document, actions, issues, decisions, review and plan. Add leading slash expansion with built-in precedence and skill-reference prompt guidance. The task prompt will load the Brief/artefacts, make decisions without asking, use the Brief as authority, run fresh-context review, fix blocking findings, and finish/block explicitly.
- **Test seam:** Prompt/skill loading tests and a native harness test that executes a representative task workflow with a fake tasks plugin.
- **Edge cases:** `/task` with no argument; refinement cannot settle; no-change outcome; evidence cannot settle a question; three failed approaches; must-have impossible; task-session question attempt.
- **Deliverable:** `/task` produces a self-contained Brief and task sessions have the required one-agent plan/do/review/fix/deliver procedure.
- **Verify:** `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py tests/test_prompt.py tests/test_prompt_structured.py tests/test_prompt_subagent.py tests/test_agents.py tests/test_kiro_agent_files.py tests/test_task_prompt.py` passes; `scripts/dev ruff check .` passes.
- **Outcome:** Added `persona/skills/refine` (interview, readiness test, 10-question limit, reading bound; ends with a `Refined:` line, no Brief) and `persona/skills/raise-pr` (from `work-skills-rework`; context comes from `tasks.get` in a task session). The `tasks` plugin's `task` skill now holds the Brief format, the readiness test, submit and chain rules, task management and every operation. `persona/prompts/task.md` holds the task-mode authority, procedure and rules, and is placed after the core rules in the native and Kiro prompts only in task mode; it points at `persona/prompts/task-references/` (code, document, actions, issues, decision, review, plan). `agent/src/archie_agent/commands.py` expands a leading declared plugin command in both harnesses (`/compact` stays built-in and a plugin can't claim it); the skills catalog and `kiro.md` say a `/name` matching a skill means "use that skill". Evidence: the Verify row plus the prompt, Kiro harness, harness and task-session tests passed (224 and 361 tests); `scripts/dev test` passed 7,379 tests; `scripts/dev ruff check .`, `scripts/dev ruff format --check .` and `git diff --check` passed.

### [x] M5 — Add task views and settings

- **Approach:** Add authenticated web task list/detail routes and templates following the session list/detail and settings conventions. The web list shows blocked, then in-progress, then pending in start order, then the newest 20 done/cancelled tasks; older tasks have status/text filters and paging. Add task status counts/list/detail in the TUI, with a colored nonzero dot/count per state and `ctrl+t` opening the same order; pending tasks show their Brief and running tasks open their newest session read-only. Add task detail actions for cancellation and blocked-task resume with a revised Brief, backed by M3's operator routes; interactive plugin operations remain available. Add `tasks.max_running` and schedule editing to the existing Settings UI/config validation.
- **Test seam:** Starlette page tests, config/settings tests and Textual pilot tests using fake task/client records.
- **Edge cases:** pending task with no session; blocked task with question/error; cancelled predecessor; empty states; zero-valued max-running omitted/represented correctly; invalid schedule.
- **Deliverable:** Users can inspect, resume and cancel tasks and configure task capacity/schedules from supported clients.
- **Verify:** `scripts/dev test tests/test_web_*.py tests/test_web_settings.py tests/test_config_store.py tests/test_nexus_config.py tests/test_tui_*.py tests/test_orchestrator_cli.py tests/test_task_views.py` passes; `scripts/dev ruff check .` and `scripts/dev ruff format --check .` pass.
- **Outcome:** One ordering for every client: `TaskService.board()` returns `TaskBoard` (blocked, in progress, pending oldest first, then the last 20 done or cancelled by end time), served at `GET /api/tasks/board`. Web (`tasks_web.py`, `templates/tasks/`, a Tasks nav item): `/tasks` board with "after T-n" and blocked reasons, `/tasks/all` with status and text filters and 50-row paging (htmx `#results` fragment), `/tasks/{id}` with the request, Brief, Plan, Journal, Review and Result (escaped Markdown), sessions newest first, and Resume (optional revised Brief) and Cancel forms. TUI: status-bar dots and counts per active state (zero counts left out; nothing on a failed or missing board), `ctrl+t` task list in board order, selecting a task opens its newest session with input disabled (any record with `task_id` is read-only) or shows a pending task's Brief; the board refreshes every 5 s and on feed changes. Settings: `tasks.max_running` field on General (it was only in the schema map before) and a Schedules tab with per-schedule pages and `/settings/schedules/_new`, revision conflicts and 422 validation. Evidence: tests in `tests/test_task_views.py`, `tests/test_task_web.py`, `tests/test_tui_tasks.py`, `tests/test_settings_schedules.py` and `tests/test_web_settings.py`; `scripts/dev test` passed 7,471 tests; `scripts/dev ruff check .`, `scripts/dev ruff format --check .` and `git diff --check` passed.

### [ ] M6 — Documentation, evaluation and delivery hardening

- **Approach:** Update architecture/config/plugin documentation and add representative evaluation fixtures or tests for code, document, action, no-op, chain, crash/resume, schedule, inconclusive investigation, decision, mixed and known-answer analysis shapes. Reconcile every requirement to code/test, run the full suite and format checks, then perform independent general and risk reviews.
- **Test seam:** Full repository checks and the representative task evaluation harness without real external writes.
- **Edge cases:** duplicate external-write recovery, inherited branch, task review metrics, no question tool, no input acceptance and no relaxed must-have.
- **Deliverable:** The implementation is documented, independently reviewed and ready for a PR.
- **Verify:** `scripts/dev test` passes; `scripts/dev ruff check .` passes; `scripts/dev ruff format --check .` passes; `git diff --check` passes.
- **Outcome:** Documented the feature in `docs/architecture.md` (an Autonomous tasks section, migration 10, the agent, operator, page and config routes, `ARCHIE_TASK_ID`/`ARCHIE_TASK_MODEL`, the local `/tasks` proxy, the TUI), `docs/plugins.md` (`commands`, slash commands, the always-enabled `tasks` plugin), `docs/config.md` (`tasks.max_running`, schedules), `docs/system-prompt.md`, `docs/event-spec.md` (`task_session`), `plugins/README.md` and `plugins/tasks/README.md`. `tests/test_task_evaluation.py` runs the code-chain hand-off, crash-after-external-write and resume, no-change-needed and blocked-question shapes end to end without a model; schedules, cancellation, reconciliation, the gates and the prompt rules are covered by the M2–M5 tests. While documenting, the plugin page turned out to offer Disable… and Tool access for `tasks`, neither of which has any effect; `ALWAYS_ENABLED` in `archie_shared.plugins.config` now drives both, the page says it is always enabled, and Disable answers 409. Evidence: `scripts/dev test` passed 7,476 tests; `scripts/dev ruff check .`, `scripts/dev ruff format --check .` and `git diff --check` passed.

## Deviations

- M2: D5 said Kiro task mode drops `disclose_context`. It is kept: it only loads skills, which the task workflow needs (raise-pr, python and the other domain skills), and it offers no way to ask the user. Kiro task mode removes only the `question` MCP tool. Effect: none on the no-input rule.
- M2: a task's one prompt is a user message holding the task and its artefacts (`task_mode.prompt`); the task-mode rules go into the system prompt in M4. The session still emits a normal `user_message`.

- M4: command expansion changes only the model's copy of the message. The logged `user_message` stays as typed; after an agent restart the native transcript is rebuilt from the log and holds the typed `/task ...`, by then already acted on. Effect: none on the requirement that the user's message is never rewritten.
- Review: the plan's "a `finish`/`block` call while the task session is starting or stopping returns a conflict" isn't implemented as a session-state check. The conditional status transition and the newest-session check already make a second or stale outcome a 409, and a session that is starting can't call the API yet.
- M5: view tests are split by client (`tests/test_task_web.py`, `tests/test_tui_tasks.py`, `tests/test_settings_schedules.py`) with the shared board in `tests/test_task_views.py`. The new-schedule page is `/settings/schedules/_new`, because `new` is a valid schedule name and `_` can't start one. The TUI's task counts sit in the per-session status bar, so they show only while a session is on screen; `ctrl+t` works regardless.
- M4: the "representative task workflow" test drives the `tasks` plugin through the authenticated agent API (submit, plan, journal, review, finish, write-once Result, no submission from a task session) instead of a scripted native harness, because a harness run would only exercise a fake of the same calls.

## Risks

- The source design is broad and crosses host, container, shared protocol, prompt and UI boundaries; milestones are intentionally split so each can be verified before the next.
- Docker free-memory and cron behavior need to be validated against the installed Docker CLI/runtime and may require a narrowly scoped implementation deviation while preserving the observable rules.
- A real external-write evaluation cannot run in the build environment; action-task evaluation will use fakes and read-back assertions.
- A task runs with full tools in whatever workspace its Brief names, under `workspace_root`, started by the orchestrator rather than by a logged-in request; the submitting interactive session is the acceptance.
- No model-in-the-loop evaluation ran: the task-mode prompt, references and `/task` skill are verified by content and lifecycle tests only. The source design keeps build-it and the workflow skills until tasks pass a real evaluation.

## Review

- Plan review: 2 passes. The first pass's findings on milestone ownership, operator routes, per-task model transport, schedule configuration, slash commands, Docker memory calculation, Kiro task tools, and new test paths were resolved in the revised plan; the second pass's findings on block semantics, scheduled-run identity, cancellation ordering, exact views, and schema types were resolved before building.
- Code review: one pass each by independent general and risk reviewers on `d30d3d2...HEAD`.
  - Fixed: an older session of a resumed task could block the new run or write it (only the task's newest session now writes it or counts for the failure policy); a task cancelled while its session started still ran (the agent runs nothing for a task that isn't `in_progress` and exits); a session that couldn't read its task sat idle forever (the agent shuts down so the container exits); `wake` set an `asyncio.Event` from worker threads (`call_soon_threadsafe`); every session record change woke the scheduler and its Docker calls (only an ended session does now); `tasks.list` was unbounded (50 newest); cancelling a running task outlived the agent's 5 s request timeout (stops run in the background); chains could be stored in part (one transaction); a skipped schedule match ran after a restart; `*/n` day fields didn't follow cron; one container without stats stopped every start; `schedule:` sources could be spoofed; a post-turn backstop blocks a task the tracker missed; missing agent-API, Kiro question-tool and plugin operation tests.
  - Declined: none. Left as follow-ups: the TUI fetches the whole board for its counts.
  - Answered: an interactive session may submit a task to any workspace under `workspace_root`; that is the design (the operator in the interactive session accepts the task), recorded under Risks.
- Merge risk: medium. Migration 10 is additive and nothing runs until a task is submitted, but the change spans every package, and once tasks exist the orchestrator starts containers on its own.

## Outcome

Autonomous tasks work end to end in the code: `/task` refines a request into a Brief and submits it (or a chain) through the always-enabled `tasks` plugin; the orchestrator stores tasks in `archie.db`, schedules them by capacity and Docker memory, starts isolated task sessions and owns their lifecycle with no retries; a task session pulls its task, follows the task-mode prompt and references, and ends only with `finish` or `block`; schedules create runs from Settings; the web, TUI and operator API show, resume and cancel tasks. Verified by `scripts/dev test` (7,493 passed), `scripts/dev ruff check .`, `scripts/dev ruff format --check .` and `git diff --check`. Not verified: a real task run with a model, real Docker memory figures, and the pages in a browser.

PR: pending

## Follow-ups

- Close or update the superseded work-skills PR/branch after the task implementation takes the reusable content.
- Merge tracking and post-merge stack collapse remain user-managed.