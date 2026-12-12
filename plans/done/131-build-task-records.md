# 131 — Tasks: records of work, started by the operator

Status: done
Branch: build-it/131-task-records (base: main @ d30d3d2)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/131-task-records

## Objective

Implement tasks as described in the brain entry `projects/archie/nexus-roadmap/tasks.md`
(agreed 2026-12-11), without schedules. A task is a record in `archie.db` holding the Brief,
Plan, Review and Result of one piece of work. Sessions stay ordinary and interactive. A
session creates a task from a Brief and either works on it itself or leaves it `pending` for
the operator to start; the orchestrator starts sessions for `ready` tasks when capacity
allows. The tasks plugin provides the `tasks.*` tools, the `/build`, `/research` and `/task`
commands, and the refine, plan, build, review and raise-pr process skills.

## Context

The design replaces PR #112 (`build-it/130-autonomous-tasks`, unmerged), which ran tasks in
headless sessions with no input. Usage evidence in the design showed that interactive
sessions with build-it already work autonomously and that steering and mid-work questions are
worth keeping. The design keeps the Brief as the contract, stored plans and reviews, and a way
to start work in a fresh session after the operator approves it.

Codebase facts found during discovery:

- `orchestrator/src/archie_orchestrator/store.py` is at migration 9; migrations are appended
  to `MIGRATIONS`, use TEXT ISO timestamps, CHECK enums and no foreign keys. Session names
  are stored as `<source>:<name>` with `NAME_SOURCES = ("id", "llm", "user")`.
- The only agent route is `POST /api/agent/sync` (`agent_api.py`), authenticated by the
  session's bearer token. Plugin subprocesses never see the token; they reach the agent
  through its Unix-socket local API (`agent/src/archie_agent/local_api.py`), which is GET only.
- `SessionTracker.create` takes workspace, backend, name and owner; nothing sends a first
  message to a new session. The tracker follows each session's `/stream` WebSocket, which
  accepts `MessageCommand` and `SwitchModelCommand` from any client, handled in order.
- Only `/compact` is interpreted as a command today. PR #112 added plugin-declared commands
  (`agent/src/archie_agent/commands.py`), a local-API proxy for task calls, a Docker
  free-memory check, web and TUI task views, and the refine and raise-pr skills; this build
  adapts those. Branch `work-skills-rework` has a plan-free `worktree.py` and a newer `pr.py`.
- The persona already has a `research` skill, so the plugin's `/research` command must map
  to a differently named skill.

## Baseline

- Check commands: `scripts/dev test`; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`; shellcheck for changed shell scripts.
- Setup: `scripts/dev sync`.
- Setup leftovers: none.
- Failing before this work: none (`scripts/dev test`: 7,258 passed in 278.66s; Ruff check passed; 472 files formatted).
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md` and `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated).

## Decisions

| # | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Scope of this build | Task records, session names, agent and operator APIs, the scheduler for `ready` tasks, plugin commands, the process skills, and web and TUI views | Everything including schedules; only the foundation; only session names | One reviewable PR that makes `/build` usable end to end; schedules build on it next | user Q1 |
| D2 | Starting work later | No `--queue`. Refine always ends by asking "start in this session or a new session?" | `/build --queue`; a separate `/queue` command | `pending` and `ready` exist for tasks that need the operator's approval to start; every task is based on a Brief written by refine, so refine runs before any task exists and `brief` is required (the design created the task first) | user Q2 |
| D3 | State of a task created for a new session | `pending`; the operator clicks Start | `ready` straight away; `ready` after a verified answer | Agents must never cause a session to start; the orchestrator can't tell that the operator answered | user Q3 |
| D4 | `/build` given an idea with no issue | Run without an issue; `sources` stays empty | Offer to create one; always create one | No outside-facing write without an issue the operator chose | user Q4 |
| D5 | How plugin code reaches the orchestrator | The agent's Unix-socket local API gains `POST /tasks`, which forwards the body to `POST /api/agent/tasks` with the session token (PR #112's `HostConfig.request`) | Give the plugin the token; mount `archie.db` | The token is deliberately removed from subprocess environments (`host_config.py:108`); the local socket is the existing boundary for plugin calls | self |
| D6 | Agent API shape | One route, `POST /api/agent/tasks`, with an `op` field | One REST route per operation | The local API forwards one body unchanged; the gateway already allows any `/api/agent/*` path | self |
| D7 | First message for a session the orchestrator starts | The tracker sends it over the `/stream` WebSocket it already opens in `_follow`, once, right after connecting; a `SwitchModelCommand` goes first when the task names a model | An env var that makes the agent start its own turn (PR #112) | The tracker is attached before the turn starts, so it sees every event (PR #112 needed a 30 s attach wait); no agent-side change; commands on one socket are handled in order (`app.py:449-484`) | self |
| D8 | Settings of a session started for a task | Workspace, backend and model are copied from the session that created the task: `record.workspace`, `record.backend`, and `record.model_key` (NULL when the agent hasn't reported one yet, meaning the backend default); the owner comes from a new `SessionStore.owner_id(session_id)` read. A task from a scratch session starts in a fresh scratch directory, so its Brief must carry the context. `workspace` is always set in this build; NULL is reserved for schedules | Global defaults; settings chosen in refine | The new session should work where and how the proposing session did; refine has no settings step | self |
| D9 | Plugin slash commands | Manifest `commands:` maps a command name to a skill of the same plugin (`build: build`, `research: research-task`, `task: task`); `/compact` is matched first; expansion happens at each harness's `handle_message`, and the logged `UserMessage` keeps the typed text | Command name must equal skill name (PR #112); rewriting the user message | The persona already owns `research`, so `/research` must name a different skill; keeping the typed text keeps transcripts honest | self |
| D10 | Where the process skills live | `plugins/tasks/skills/`: `refine`, `plan`, `build`, `review`, `raise-pr`, `research-task`, `task`; build-it, `workflow-*` and `review-plan` stay in persona unchanged | Neutral persona skills | The design ties these skills to `tasks.*` calls; build-it stays until the plugin's build has handled real work | self |
| D11 | Working files for artefacts | `/tmp/archie-tasks/T-<id>/{brief,plan,review,result}.md`, owned by the plugin: `tasks.start` writes them from the record; `tasks.save` and `tasks.finish` read them | A path under `/workspace`; `~/.nexus` | `/tmp` is per container, outside every repo, and rehydration on start covers a container restart; `/workspace` changes with the workspace refactor | self |
| D12 | Who is an operator | Any logged-in user, checked by `AccessMiddleware` like the sessions routes | Admins only | Any logged-in user can already start and stop sessions (`api.py:218-377`); Start only starts a session | self |
| D13 | Which tasks a session may bind with `tasks.start(id)` | `pending`, `ready`, or a stalled `in_progress` task; never one bound to another live session | Only `pending`; anything | `/build T-42` in an open session doesn't start a session, so it needs no operator gate; binding a live session's task would make two sessions work on it | self |
| D14 | A scheduler start that fails before a session exists (bad workspace, missing image) | The task goes back to `pending` and a warning is logged | Stay `ready` and retry every tick; a `blocked` status | Retrying a broken start every 5 s loops forever; the design has no `blocked`; the operator sees it pending again. A failure after the session exists leaves the task stalled, with the session's error on its page | self |
| D15 | Resume | Starts a session at once, not through the capacity check | Back to `ready` | Resume is an explicit operator action, like starting a session by hand | self |
| D16 | Worktree and PR scripts for the plugin's build | Copy `persona/skills/work/scripts/worktree.py` and `persona/skills/raise-pr/scripts/pr.py` from branch `work-skills-rework` (the plan-free pair; base stored in git config) into the plugin's `build` and `raise-pr` skills. Rename `BRANCH_PREFIX` to `task/`, `WORKTREES_DIR` to `task-worktrees` and `BASE_KEY` to `taskbase` in both; `worktree.py start` takes `--task <id>` and names the branch `task/<id>-<slug>`; `resume --task <id>` finds it. build-it's scripts stay as they are | Reuse build-it's scripts | build-it's `pr.py` reads the base from a committed plan file (`pr.py:71-83`), and plans must not be in repos | self |
| D17 | Session names | Add an `agent` name source ranked above `llm` and below `user`; `tasks.start` and orchestrator-started sessions set the task title with it; a user rename wins; `PATCH name: null` resets to `id` as today | A `user` name for task sessions (PR #112) | A user name hides that the agent chose it, and the design ranks it below the user | self |
| D18 | Tasks plugin enablement and policy | Disableable like any plugin; no read/write gates; the orchestrator authorizes each call against the caller | Always enabled (PR #112); write gate | The design says no `/build` when the plugin is off; tasks writes touch only Archie's own records | self |
| D19 | Reviewer subagents in the plugin's skills | The `default` agent on the deep tier (`archie-worker-deep` on Kiro) | A new persona agent | Plugins can't ship agents (`agents.py:91` loads only `persona/agents`) | self |
| D20 | TUI scope | Status-bar counts and the ctrl+t list; choosing a task opens its live session, or a dialog with its Brief and Start (pending) or Resume (stalled); no Delete in the TUI | Full parity with the web | Q3 promised Start in the TUI; Delete needs the confirmation the web page gives | self |
| D21 | Capacity | `tasks.max_running` (0–25, default 10) counts every `in_progress` task whose session is live or starting, including tasks bound in place by `/build`; plus PR #112's Docker free-memory check | Count all sessions; count only orchestrator-started tasks | The setting limits concurrent task work; sessions with no task don't count. Counting in-place builds needs no record of who started a session | self |
| D22 | Columns | The design's schema without `schedule` (no code reads it until schedules land); `skill` limited by CHECK to `build`, `research`, `task` | Keep `schedule` now | The design's rule: a field is a column only if code reads or filters it | self |
| D23 | PR #112's task-mode rules and references | Carry them into the skills that use them: `code.md` into `build/references/`, `document.md` and `actions.md` into `task/references/`, `plan.md` merged into `plan`'s `PLAN-FORMAT.md`, `review.md` merged into `review`'s `LENSES.md`; the rules (check before repeating an external write and record its reference, never silently relax a MUST, an unsettled finding is a valid result, stop after three failed approaches) go in a `Rules` section of `build`, `task` and `research-task`. `issues.md`, `decision.md` and `task.md`'s no-question and block rules are dropped | Drop them | The design takes them; they are the rigour the design keeps. The dropped parts serve chains, decision records and headless sessions | self |
| D24 | Issue handling in refine and build | Refine reads each source issue first and, if it is done, assigned to someone else or no longer needed, says so and creates no task; build re-checks when it picks up a task created earlier and finishes with "no change needed". The issue description is never edited. Several issues make one task with several `sources`: refine settles shared decisions and whether PRs stack or each target the base; the plan has a section per issue; each issue gets its own Brief comment and PR link; the Result lists every PR | Leave these to the model | The design specifies them, and they change what the skills say | self |
| D25 | Guarding the start window | `TaskService` keeps an in-memory set of task ids it is starting; a task in that set is not stalled, so Resume and `tasks.start(id)` get 409 until `session_id` is stored | Create the session first and claim the task after | Claiming first means a failed claim never leaves a running session to clean up; the orchestrator is one process, so an in-memory guard is enough | self |

## Requirements

- MUST store tasks in `archie.db` (migration 10) with id, title, status (`pending`, `ready`, `in_progress`, `done`), skill, sources, session_id, workspace, backend, model, request, brief, plan, review, result, created_by, created_at and updated_at.
  - AC: a store test migrates a version-9 database to 10, keeps its sessions, rejects an unknown status, and round-trips every field.
- MUST let any session create a `pending` task from a Brief, copying its own workspace, backend, model (`model_key`) and owner onto the task.
  - AC: an agent-API test creates a task and reads back status `pending` and the caller's workspace, backend, model and owner.
- MUST let a session start a new task bound to itself (`in_progress`), or bind a `pending`, `ready` or stalled task, and reject binding a task whose session is another live session (409).
  - AC: agent-API tests for each case, including the 409.
- MUST name a session from its task's title with name source `agent` when it binds a task or the orchestrator starts it; a `user` name is never replaced, and the title model never replaces an `agent` name.
  - AC: tracker tests: bind renames an `id` or `llm` name, keeps a `user` name; a title job leaves an `agent` name alone.
- MUST let a session save `brief`, `plan`, `review` or `result` and finish only its own `in_progress` task; `finish` requires a non-empty Result and sets `done`; other callers get 403, a `done` task 409, an artefact over 1 MiB 413.
  - AC: agent-API tests for each response.
- MUST give the `tasks` plugin the tools `create`, `start`, `get`, `list`, `save` and `finish`, with `start` writing the artefacts to `/tmp/archie-tasks/T-<id>/` and `save`/`finish` reading them from there.
  - AC: plugin tests against a fake local API: start writes the files; save sends the file's text; finish sends every present file; errors return the orchestrator's message.
- MUST let only a logged-in operator move `pending` to `ready`, resume a stalled task, and delete a task; deleting an `in_progress` task with a live session stops the session first.
  - AC: operator-API tests: 401 without login; start 409 unless pending; resume 409 unless stalled; delete stops a live session then removes the row; agent API has no such operations.
- MUST start `ready` tasks oldest first while live `in_progress` tasks are fewer than `tasks.max_running` and Docker free memory is at least the largest running session's usage; the started session gets the task title as its name and `/<skill> T-<id>` as its first message, preceded by a model switch when the task has a model.
  - AC: scheduler tests with a fake tracker and memory view cover order, the limit (0 and N), insufficient memory, a failed start returning to `pending`, and the commands the fake agent stream receives.
- MUST expand `/<command> <text>` declared by an enabled plugin into an instruction to load the mapped skill, in both backends, with `/compact` taking precedence and the logged message unchanged.
  - AC: command tests for expansion, no expansion when the plugin is disabled, `/compact`, and an unknown `/name`; harness tests for native and Kiro.
- MUST ship the refine, plan, build, review, raise-pr, research-task and task skills in the plugin, with refine ending in the "this session or a new session" question and calling `tasks.start` or `tasks.create`.
  - AC: skill layout tests pass (`tests/test_skills.py`, `tests/test_plugin_layout.py`); a skill test checks refine's final question and both calls; script tests cover `worktree.py start --task`, `resume` and `remove`, and `pr.py`'s base resolution and base-branch refusal.
- MUST show tasks in the web UI: a board with pending (Brief, Start, Delete), stalled (Resume, Delete), in progress, ready in start order and the last 20 done; a filtered paged list; and a task page rendering the artefacts, linking to the session, and offering Delete for every status plus Start or Resume where they apply. Deleting an `in_progress` task (live or stalled) first shows a confirmation naming what stays behind.
  - AC: web tests for ordering, each action's redirect and effect, the confirmation step, and escaping of task text.
- MUST show task counts in the TUI status bar and a ctrl+t list; choosing a task opens its live session, or shows its Brief with Start (pending) or Resume (stalled).
  - AC: TUI tests for counts, the list, and both dialog actions calling the operator API.
- MUST validate `tasks.max_running` as an integer 0–25 with default 10 and show it on the Settings page.
  - AC: schema tests reject 26 and -1 and default to 10; a settings test saves it.
- MUST document the table, routes, name source, commands key, setting and views.
  - AC: `docs/architecture.md`, `docs/plugins.md`, `docs/config.md` and `docs/web-ui.md` describe them; `tests/test_plugin_layout.py` passes for the plugin README.

Out of scope: schedules and the `schedule` column; `/build --queue`; creating tracker issues for idea-only builds; task deletion by agents; notifications; publishing plans to trackers; removing build-it or the `workflow-*` skills; user-defined commands; command autocomplete; enforcing that task sessions don't create follow-up tasks (the skills say so).

## Design

### Overview

The orchestrator gains a `TaskService` over a new `tasks` table. Sessions call it through
`POST /api/agent/tasks` (via the agent's local socket and the `tasks` plugin); operators call
it through `/api/tasks` and the `/tasks` web pages. A `TaskScheduler` loop starts sessions
for `ready` tasks through `SessionTracker.create`, and the tracker sends the session its
first message (`/build T-42`). Plugin-declared commands turn `/build` into "load the build
skill", and the plugin's skills drive the work, saving artefacts with `tasks.save`.

### Stack

No new dependency. Reused: SQLite migrations (`store.py`), Starlette routes, msgspec
structs, `httpx` over the Unix socket (`local_api.py`), `websockets` (tracker), Textual
(TUI), Jinja templates and the `markdown()` helper (web). PR #112 code is adapted where noted.

### Code structure

- `shared/src/archie_shared/tasks.py` (new): `TaskStatus`, `TaskSkill`, `TaskRecord`, `TaskSummary` (record without artefact text, plus `stalled`).
- `shared/src/archie_shared/session/descriptor.py`: `NameSource` gains `agent`.
- `shared/src/archie_shared/schemas.py`: `TasksConfig.max_running` on `CoreConfig` and `NexusConfig` (PR #112).
- `shared/src/archie_shared/plugins/manifest.py`: `commands: dict[str, str]` validated against the plugin's skills.
- `orchestrator/src/archie_orchestrator/store.py`: migration 10; `TaskStore` (create, get, list, update, transition compare-and-set, delete); `SessionStore.owner_id`; `agent` in `NAME_SOURCES` and the `set_model_name` guard.
- `orchestrator/src/archie_orchestrator/tasks.py` (new): `TaskService` (rules, caller checks, start/resume/delete through the tracker) and `TaskScheduler`.
- `orchestrator/src/archie_orchestrator/agent_api.py`: `POST /agent/tasks`.
- `orchestrator/src/archie_orchestrator/tasks_api.py` (new): operator routes, included in `api.routes`.
- `orchestrator/src/archie_orchestrator/tracker.py`: `create(..., name_source=, first_messages=)`, sending queued commands in `_follow`, `set_agent_name`, `agent` protection in the title path.
- `orchestrator/src/archie_orchestrator/docker.py`: `memory_view` (PR #112).
- `orchestrator/src/archie_orchestrator/app.py`: service and scheduler wiring.
- `orchestrator/src/archie_orchestrator/tasks_web.py` (new), `templates/tasks/*` (new), `static/tasks/tasks.css` (new), `pages.py`, `templates/ui/base.html` nav.
- `orchestrator/src/archie_orchestrator/settings_web.py`: the `tasks.max_running` field.
- `agent/src/archie_agent/host_config.py` and `local_api.py`: authenticated forwarding of `POST /tasks` (PR #112).
- `agent/src/archie_agent/commands.py` (new), `harness.py`, `kiro/harness.py`, `prompt.py`, `persona/prompts/kiro.md`: command expansion and the `/name` prompt line (PR #112, adapted to D9).
- `plugins/tasks/` (new): `plugin.yaml`, `__init__.py` (tools), `files.py` (working files), `README.md`, `skills/*`, `tests/`.
- `cli/src/archie_cli/tui/tasks.py` (new), `client.py`, `status.py`, `app.py`, `dialogs.py`: TUI views (PR #112, adapted).
- Tests (all new): `tests/test_task_store.py`, `tests/test_task_agent_api.py`, `tests/test_task_operator_api.py`, `tests/test_task_scheduler.py`, `tests/test_plugin_commands.py`, `tests/test_task_web.py`, `tests/test_tui_tasks.py`, `plugins/tasks/tests/test_tasks_tools.py`, `plugins/tasks/tests/test_tasks_skills.py`, `plugins/tasks/tests/test_tasks_scripts.py`.
- Docs: `docs/architecture.md`, `docs/plugins.md`, `docs/config.md`, `docs/web-ui.md`, `plugins/README.md`, `CONTRIBUTING.md` test rows.

### Data model

```sql
CREATE TABLE tasks (
  id          INTEGER PRIMARY KEY,          -- shown as T-<id>
  title       TEXT NOT NULL,                -- 1-80 chars, no control characters
  status      TEXT NOT NULL CHECK (status IN ('pending','ready','in_progress','done')),
  skill       TEXT NOT NULL CHECK (skill IN ('build','research','task')),
  sources     TEXT NOT NULL DEFAULT '[]',   -- JSON list of strings, e.g. github:org/repo#12
  session_id  TEXT,                         -- the latest session bound to it
  workspace   TEXT,                         -- NULL = global.scratch_workspace
  backend     TEXT CHECK (backend IS NULL OR backend IN ('native','kiro')),
  model       TEXT,                         -- NULL = backend default
  request     TEXT NOT NULL,                -- the original ask, verbatim
  brief       TEXT NOT NULL,
  plan        TEXT,
  review      TEXT,
  result      TEXT,
  created_by  TEXT,                         -- users.user_id of the creating session's owner
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX idx_tasks_status ON tasks(status);
CREATE INDEX idx_tasks_session_id ON tasks(session_id);
```

Limits, enforced by `TaskService`: title 1–80 characters; request up to 64 KiB; each
artefact up to 1 MiB (413 above); `sources` up to 20 strings of 1–200 characters. A task is
**stalled** when `status = 'in_progress'`, the task is not being started (D25), and
`session_id` is NULL or not in `tracker.live_ids()`; it is computed, never stored, and
reported as `stalled` on every record and summary the agent and operator APIs return.
Lists are newest first (`created_at DESC, id DESC`).

Agent operations (`POST /api/agent/tasks`, body `{"op": ..., ...}`):

| op | Body | Rule | Returns |
|---|---|---|---|
| `create` | `title, request, brief, skill, sources?` | any session | `{task}` (`pending`) |
| `start` | `id` or `title, request, brief, skill, sources?` | new: any session; bind: see D13 | `{task}` (`in_progress`, bound to caller) |
| `get` | `id` | any session | `{task}` |
| `list` | `status?: [..], limit?: 1-100 (20)` | any session | `{tasks: [summary]}` newest first |
| `save` | `id, artefact, text` | caller's own `in_progress` task | `{task}` |
| `finish` | `id, result, brief?, plan?, review?` | caller's own `in_progress` task | `{task}` (`done`) |

Errors are `{"error": message, "code": status}` with 400, 401, 403, 404, 409, 413 or 500.

Operator routes (logged in): `GET /api/tasks?status=&limit=&offset=` (summaries),
`GET /api/tasks/{id}` (`{task}`), `POST /api/tasks/{id}/start`,
`POST /api/tasks/{id}/resume`, `DELETE /api/tasks/{id}`.

Plugin tools: `tasks.create(title, request, brief, skill="build", sources=None)`,
`tasks.start(id=None, title=None, request=None, brief=None, skill="build", sources=None)`,
`tasks.get(id)`, `tasks.list(status=None, limit=20)`, `tasks.save(id, artefact)`,
`tasks.finish(id)`. `id` accepts `42` or `"T-42"`. `start` returns the record plus `files`
(artefact name to path).

### Data flow

- **`/build #123` here.** The command expands to "load the build skill". The build skill
  loads refine, which interviews, drafts the Brief and asks "this session or a new one?".
  *This session*: `tasks.start(title=..., brief=..., sources=[...])` creates an
  `in_progress` task bound to the session, renames the session (`agent`), and writes the
  working files; refine posts the Brief on the issue; build continues with plan, implement,
  review and raise-pr, calling `tasks.save` at the named points and `tasks.finish` at the
  end. *New session*: `tasks.create(...)` makes it `pending`; the agent replies with the
  task's page link and stops.
- **Start.** The operator clicks Start: `pending` to `ready` and the scheduler wakes. Each
  tick (5 s, or on wake) it counts live `in_progress` tasks, reads the memory view, and for
  the oldest `ready` task: add its id to the starting set (D25), compare-and-set `ready`
  to `in_progress`, then
  `tracker.create(workspace, backend, name=title, name_source="agent", owner_id=created_by,
  first_messages=[switch?, "/build T-42"])`, then store `session_id` and drop the id from
  the starting set. If `create` raises, compare-and-set back to `pending` and log. The
  tracker sends the queued commands once, right after the Handshake frame on its first
  successful `/stream` connect. The build skill sees `T-42`, calls
  `tasks.start(id=42)` (already bound: idempotent; files rehydrated) and continues from the
  saved artefacts.
- **Resume.** A stalled task's Resume starts a session the same way at once and replaces
  `session_id`.
- **Delete.** `pending`, `ready` and `done` rows are removed. For `in_progress` the web page
  first shows a confirmation naming the Brief comment, the branch and any PR; then a live
  session is stopped (`tracker.stop`) and the row removed. A stop failure returns 502 and
  keeps the row.

### Error handling

- Invalid body or field → 400 with the field named; unknown task → 404; wrong caller → 403;
  wrong status (bind a task live elsewhere, finish a done task, start a non-pending task)
  → 409; oversized artefact → 413; `sqlite3.Error` → 500 and nothing changed.
- The local API returns 503 when the orchestrator can't be reached; the plugin raises a
  `ToolError` with the orchestrator's message, never the token.
- Scheduler: a Docker or memory error starts nothing this tick and logs a warning; a
  `create` failure returns the task to `pending` (D14); a session that later fails or exits
  leaves the task stalled.
- First message: the commands are sent after the agent's Handshake frame arrives. If the
  stream closes before that, they stay queued for the next connect; once written they are
  dropped, so a reconnect never repeats them. A rejected model switch (`unknown_model`)
  doesn't stop the message: the session runs on the backend default. A `turn_active`
  rejection can't happen on a new session; if it does, the operator can type the command. An orchestrator restart before sending loses them; the task's session
  is then idle and the operator can type the command.
- `tasks.save` with a missing working file → `ToolError` naming the path; `finish` skips
  missing optional files and requires `result.md`.

### Non-functional

- Task ownership is checked against the caller's session id from its bearer token; agents
  can't move tasks to `ready`, resume or delete.
- Artefact text is rendered with the existing `markdown()` Jinja global (`web.py:82`, wrapping `transcript.render_markdown`), which escapes raw HTML;
  request and titles are escaped.
- Working files are created with mode 0600 in a 0700 directory and opened with `O_NOFOLLOW`.
- The agent gateway's 5 s upstream timeout and 10 MiB body cap bound each call; artefacts
  are capped at 1 MiB each.

### Config / infra

- Migration 10, applied at orchestrator start.
- `tasks.max_running` in the `core` config document. A container started by an older
  orchestrator can't decode the new key and keeps its last config (`host_config.py:266-276`).
- No new environment variable or secret.

## Milestones

### [x] M1 — Create and read a task through the tasks plugin

- **Approach:** Add `shared/.../tasks.py` (new), migration 10 and `TaskStore` in `store.py` (PR #112's `TaskStore` reworked to the schema above; keep its compare-and-set `transition`), and `SessionStore.owner_id`. Add `orchestrator/.../tasks.py` (new) with `TaskService.create/get/list` and validation, and `POST /agent/tasks` in `agent_api.py` following `sync`'s pattern. Add `HostConfig.request` and the local `POST /tasks` route plus client `request()` from PR #112. Create `plugins/tasks/` (new) with `plugin.yaml` (no credential, no policy), `__init__.py` with `create`, `get` and `list`, a README and a minimal `task` skill naming the tools (M6 replaces it). Update the tests that hard-code migration version 9 (`tests/test_session_store.py`, `test_users.py`, `test_credential_db.py`, `test_orchestrator_metrics.py`, found by `rg -n 'user_version' tests`).
- **Test seam:** `POST /api/agent/tasks` through Starlette's TestClient with a token-bearing session; the local API's `/tasks` route with a fake host config; the plugin tools with `local_api.request` patched.
- **Edge cases:** no token → 401; unknown op or bad field → 400; unknown id → 404; title over 80 or with a newline → 400.
- **Deliverable:** a session can create a pending task and read it back with `tasks.get` and `tasks.list`.
- **Verify:** `scripts/dev test tests/test_session_store.py tests/test_users.py tests/test_credential_db.py tests/test_orchestrator_metrics.py tests/test_task_store.py tests/test_task_agent_api.py tests/test_local_api.py tests/test_host_config.py plugins/tasks/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py` passes.
- **Outcome:** Migration 10, `TaskStore`, `SessionStore.owner_id`, `TaskService.create/get/list`, `POST /api/agent/tasks`, the local `POST /tasks` forwarder and `HostConfig.request`, and the `tasks` plugin with `create`, `get`, `list`. The Verify command passed (452 tests); a full run showed 5 failures in tests that assumed no credential-free plugin is enabled by default (D18), which were updated and then passed (163 tests in those four files). The agent API requires `skill`; the plugin defaults it to `build`. The service is made on first use in `agent_api.task_service`; M2 wires it in the lifespan.

### [x] M2 — Operator Start leads to a session that receives `/<skill> T-<id>`

- **Approach:** Add `agent` to `NameSource`, `NAME_SOURCES`, the `set_model_name` SQL guard and the tracker's title checks (`tracker.py:1000`, `:1034`); update `cli/.../tui/dialogs.py:283`. Extend `tracker.create` with `name_source` and `first_messages`, sent in `_follow` after the Handshake frame, once. Add `TasksConfig` to `schemas.py` (PR #112). Add `TaskService.ready` (pending → ready), the starting set (D25), and `TaskScheduler` (5 s tick plus `wake()`, PR #112's loop without chains or the memory check) to `tasks.py`; wire both in `app.py`'s lifespan with the loop pattern at `app.py:174-208`. Add `tasks_api.py` (new) with `GET /api/tasks`, `GET /api/tasks/{id}` and `POST /api/tasks/{id}/start`, included in `api.routes`.
- **Test seam:** operator routes via TestClient with a logged-in user; scheduler `start_ready()` with a fake tracker; tracker `_follow` against a fake agent WebSocket server; title tests.
- **Edge cases:** start on a non-pending task → 409; no login → 401; `max_running` 0 → nothing starts; `create` raises → back to `pending`; stream reconnect doesn't resend; a title job leaves an `agent` name alone.
- **Deliverable:** `POST /api/tasks/{id}/start` leads to a new session named after the task (source `agent`) that receives `/<skill> T-<id>`.
- **Verify:** `scripts/dev test tests/test_task_operator_api.py tests/test_task_scheduler.py tests/test_session_tracker.py tests/test_session_titles.py tests/test_session_title_tracking.py tests/test_config_store.py tests/test_orchestrator_app.py` and the TUI dialog tests pass.
- **Outcome:** `agent` name source (store guard, tracker title checks, TUI rename dialog); `tracker.create(name_source=, first_messages=)` sending queued commands once after the Handshake; `TasksConfig.max_running`; `TaskService.ready`, the starting set and `TaskScheduler` wired in the lifespan; `tasks_api.py` with list, get and start. Verify set plus agent-API, store, sessions-API, naming and TUI app tests: 532 passed; run together with M5's tests: 842 passed. Includes an end-to-end scheduler test with a real tracker and a fake agent socket receiving the model switch then `/build T-<id>`. If storing `session_id` fails after the session exists, the task is left stalled (logged).

### [x] M3 — Work a task in the current session

- **Approach:** Add `start` (new and bind, D13, D25), `save` and `finish` to `TaskService` and the agent route, and `SessionTracker.set_agent_name`, which `start` calls. Add `files.py` to the plugin (write on start, read on save/finish) and the `start`, `save`, `finish` tools.
- **Test seam:** the agent route with a tracker holding live records; plugin tools with a temp tasks dir.
- **Edge cases:** bind a task live in another session or being started → 409; save another session's task → 403; finish without a Result → 400; artefact over 1 MiB → 413; finish on `done` → 409; user-named session keeps its name.
- **Deliverable:** a session can start a task, save its artefacts, and finish it, and takes the task title as its name.
- **Verify:** `scripts/dev test tests/test_task_agent_api.py tests/test_task_store.py tests/test_session_tracker.py plugins/tasks/tests` passes.
- **Outcome:** Agent ops `start` (new, or bind a pending, ready or stalled task; idempotent for the caller; 409 when live elsewhere or held), `save` and `finish`; `SessionTracker.set_agent_name` (keeps a `user` name); `plugins/tasks/files.py` (0700 dir, 0600 files, `O_NOFOLLOW`, symlinked or foreign-owned dirs refused, 1 MiB cap before sending) and the `start`, `save`, `finish` tools. Verify plus naming: 210 passed. `start` with `id` plus other fields is 400; a blank `save` is 400; a `done` task is 409 before the ownership check. `tasks.py` and `tracker.py` are committed here with M4's changes in them.

### [x] M4 — Resume, delete and the memory check

- **Approach:** Add `TaskService.resume/delete` and `POST /api/tasks/{id}/resume` and `DELETE /api/tasks/{id}` in `tasks_api.py`. Add `memory_view` to `docker.py` (PR #112) and the memory check to the scheduler. Add the `tasks.max_running` field to the Settings page (`settings_web.py` Limits section).
- **Test seam:** operator routes via TestClient with a fake tracker; scheduler with a fake memory view; `memory_view` with a fake docker runner; the settings form.
- **Edge cases:** resume a live or starting task → 409; delete with a failing stop → 502 and row kept; memory short or Docker error → nothing starts.
- **Deliverable:** the operator can resume a stalled task and delete any task; starts wait for memory.
- **Verify:** `scripts/dev test tests/test_task_operator_api.py tests/test_task_scheduler.py tests/test_orchestrator_docker.py tests/test_web_settings.py` passes.
- **Outcome:** `TaskService.resume` (stalled only; 502 and unchanged when the session can't be created) and `delete` (stops a live session first; 502 keeps the row; 409 while starting or stopping), sharing `launch()` with the scheduler; Delete and Resume hold the id in the starting set while they run. `POST /api/tasks/{id}/resume`, `DELETE /api/tasks/{id}` (200 `{"deleted": id}`). `MemoryView`/`memory_view` from PR #112, `DockerRuntime.memory()`, and the scheduler's memory check. "Task sessions at once" in Settings › Agents › Limits, with `_SETTINGS_PAGES` moved to Agents to match. Verify: 155 passed; wider focused rows: 1,297 passed; M3, M4 and M6 tests together: 720 passed.

### [x] M5 — Plugin slash commands

- **Approach:** Add `commands: dict[str, str]` to `PluginManifest` with name (`[a-z][a-z0-9_]*`) and skill-name checks. Add `agent/.../commands.py` (new) from PR #112, resolving a command to the mapped skill only when that skill comes from the declaring plugin and the plugin is enabled; skip `compact` and duplicates. Hook `expand` into native `handle_message` and Kiro `handle_message` as PR #112 does, keeping the logged `UserMessage` as typed. Add the `/name` prompt line to `prompt.py`'s skills catalog and `persona/prompts/kiro.md`. Map only `task: task` in `plugins/tasks/plugin.yaml`; M6 adds `build` and `research`.
- **Test seam:** `commands.expand` and `plugin_commands` unit tests; `AgentHarness.handle_message` and the Kiro harness's prompt text with a fake backend.
- **Edge cases:** `/compact` never expands; `/tasks` doesn't match `/task`; disabled plugin → no expansion; a command mapping to a skill the plugin doesn't ship → manifest error.
- **Deliverable:** typing `/task do X` makes the model load the `task` skill with the request, in both backends.
- **Verify:** `scripts/dev test tests/test_plugin_commands.py tests/test_plugin_manifest.py tests/test_harness.py tests/test_kiro_harness.py tests/test_prompt.py` passes.
- **Outcome:** `commands: dict[str, str]` in the manifest, validated at load (name pattern, `compact` reserved, the skill must exist in the plugin as a single path segment); `agent/.../commands.py` (`parse`, `plugin_commands`, `expand`); expansion in both harnesses with the typed text logged; the `/name` rule in the skills catalog and `kiro.md`; `task: task` mapped; a `commands` row in `docs/plugins.md`. Verify set plus skills, layout, naming and plugin tests: 399 passed. `RESERVED_COMMANDS` lives in the shared manifest module so the loader and the agent share it.

### [x] M6 — The process skills

- **Approach:** Write `plugins/tasks/skills/` (all new; `task` replaces M1's stub):
  - `refine` from PR #112's `persona/skills/refine` plus its Brief format and readiness test (`plugins/tasks/skills/task/SKILL.md` on that branch): read each source issue first (D24), interview, write the Brief, ask the D2 question, call `tasks.start` or `tasks.create`, and post the Brief comment on each source issue.
  - `plan` from `work-skills-rework`'s `persona/skills/plan` with `references/PLAN-FORMAT.md` (merging PR #112's `task-references/plan.md`) and `PLAN-REVIEW.md`, made a living plan (per-milestone Outcome, Deviations, a section per issue when there are several) at the working-file path, saved with `tasks.save(id, "plan")`.
  - `build` from build-it's `SKILL.md`, restructured to refine → plan → implement → review → raise-pr, with no plan in the repo, resume keyed by task id, the D23 rules, `references/code.md` from PR #112, and `scripts/worktree.py` per D16.
  - `review` from `work-skills-rework`'s `persona/skills/review` and `LENSES.md` (merging PR #112's `task-references/review.md`), rounds kept in `review.md` and saved.
  - `raise-pr` from `work-skills-rework`'s `persona/skills/raise-pr` (`SKILL.md`, `references/PR-BODY.md`, `scripts/pr.py` per D16), with the Journal references removed; build posts the PR link on each source issue.
  - `research-task` (the `/research` command): refine, then the persona `research` skill for legwork, the document in `result.md`, finish.
  - `task` (the `/task` command): refine, plan, do, fresh-context review, fix, deliver, finish; `references/document.md` and `actions.md` from PR #112; the full `tasks.*` operations list.
  Map `build: build` and `research: research-task` in `plugin.yaml`.
- **Test seam:** the skill files (layout and content tests) and the scripts run as subprocesses against a temp git repo.
- **Edge cases:** `worktree.py start` on a dirty base lists `uncommitted`; `remove` refuses a dirty worktree and the main checkout; `pr.py` refuses to push to the base or default branch.
- **Deliverable:** `/build`, `/research` and `/task` load complete process skills that use the `tasks.*` tools.
- **Verify:** `scripts/dev test plugins/tasks/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py tests/test_plugin_commands.py` passes; `scripts/dev ruff check plugins/tasks` passes.
- **Outcome:** Seven skills (`refine` 213 lines, `plan` 123 + references, `build` 231 + `code.md` + `worktree.py`, `review` 127 + `LENSES.md`, `raise-pr` 114 + `PR-BODY.md` + `pr.py`, `research-task` 103, `task` 155 + `document.md`, `actions.md`), the three commands mapped, README updated, and skill and script tests. Verify: 295 passed. `.gitignore`'s `build/` rule ignored the build skill, so an exception was added. Scripts use `os.putenv` because the layout test bans `os.environ` in plugin code. `worktree.py` also takes `--base` (stacked PRs) and `resume --branch` for a task with several branches. Plan asks the operator one question instead of a blocked Plan. Brief comments start `Brief for Archie task T-<id>` and are checked for before posting.

### [x] M7 — Web views

- **Approach:** Add `tasks_web.py`, `templates/tasks/` and `static/tasks/tasks.css` (all new) adapted from PR #112: `/tasks` board (pending with Brief, Start and Delete; stalled with Resume and Delete; in progress; ready in start order; last 20 done), `/tasks/all` (status filter, 50 per page), `/tasks/{id}` (facts, session link, artefacts rendered with `markdown()`, Delete for every status, Start or Resume where they apply), and `POST /tasks/{id}/{start,resume,delete}` with 303 redirects. Delete of an `in_progress` task without `confirm=1` renders a confirmation page. Add the nav entry in `templates/ui/base.html` and the routes in `pages.py`.
- **Test seam:** the pages through TestClient with a logged-in user.
- **Edge cases:** unknown id → 404 page; bad page number → 400; HTML in a title or Brief is escaped.
- **Deliverable:** the operator can review, start, resume and delete tasks in the browser.
- **Verify:** `scripts/dev test tests/test_task_web.py tests/test_web_*.py` passes. Browser evidence: screenshots of the board with a pending and a stalled task, the delete confirmation page, and a task page with a rendered Plan.
- **Outcome:** `tasks_web.py` with the board, `/tasks/all` (status filter including `stalled`, 50 per page, htmx fragment), `/tasks/{id}`, and the start, resume and delete POSTs (Start and Resume redirect to the task page, Delete to the board; 409 and 502 show the task page with an alert); `templates/tasks/*` including `confirm_delete.html`; `static/tasks/tasks.css`; the Tasks nav entry. `TaskStore.list(by_updated=True)` orders the board's last 20 done by finish time. Dropped PR #112's text search and 5 s auto-refresh. Verify: 605 passed; task, access and app rows: 344 passed. Screenshots of the board, the delete confirmation and a task page with a rendered Plan, captured from the real app with a fake tracker.

### [x] M8 — TUI views

- **Approach:** Adapt PR #112's `tui/tasks.py` (new here), `status.py` counts, `client.py` calls and `app.py` (ctrl+t, refresh loop) to the new statuses and D20; add `start` and `resume` client calls; drop the read-only pane change.
- **Test seam:** Textual app tests with a fake client, following `tests/test_tui_window.py`.
- **Edge cases:** orchestrator without `/api/tasks` (404) → no counts and no error; Start failure → notice.
- **Deliverable:** the TUI shows task counts and lets the operator open, start or resume a task.
- **Verify:** `scripts/dev test tests/test_tui_tasks.py tests/test_tui_*.py` passes.
- **Outcome:** `tui/tasks.py` (`TaskListDialog`, `TaskBriefDialog` with Start or Resume), status-bar counts for pending, ready, in progress and stalled, the 5 s coalesced refresh plus refreshes when a session appears or ends, ctrl+t and a "Tasks…" palette entry, client calls `tasks`, `task`, `start_task`, `resume_task`. A 404 from an older orchestrator shows no counts and no notice. Verify: the TUI row passed (2,480 tests); `tests/test_tui_tasks.py`: 26 passed.

### [x] M9 — Documentation

- **Approach:** Update `docs/architecture.md` (datastore, JSON API and pages tables, agent routes, session titles, a Tasks section), `docs/plugins.md` (`commands`), `docs/config.md` (`tasks.max_running`), `docs/web-ui.md` (Tasks page), `plugins/README.md` and `CONTRIBUTING.md` (test rows for tasks).
- **Test seam:** none (docs).
- **Deliverable:** docs match the code.
- **Verify:** each pair matches with `rg`: `docs/architecture.md` has `/api/agent/tasks`, `/api/tasks`, `agent` as a name source and the `tasks` table; `docs/plugins.md` has `commands:` with `research: research-task`; `docs/config.md` has `tasks.max_running`; `docs/web-ui.md` has `/tasks`; `CONTRIBUTING.md` has `plugins/tasks/tests`. `scripts/dev test tests/test_plugin_layout.py` passes.
- **Outcome:** Updated `docs/architecture.md` (Tasks section, datastore, pages and API tables, local forwarder, `agent` name source), `docs/plugins.md` (Commands subsection with the example), `docs/config.md` (`tasks.max_running`), `docs/web-ui.md` (Tasks pages), `docs/system-prompt.md` (the `/name` rule) and `CONTRIBUTING.md` (a Tasks test row, commands tests in the harness rows). Every `rg` pair matched; `tests/test_plugin_layout.py` and the two other tests that mention `docs/`: 126 passed.

## Deviations

## Risks
- Adding `agent` to `NameSource` and `tasks` to the config are contract changes: an older CLI or TUI can't decode an `agent` name source, and an older container ignores the new config. All four packages ship together, so this matters only for mixed versions.
- The process skills are prose: their quality is checked by review and by the design's Evaluation, not by tests.
- Kiro CLI might interpret a leading `/` itself; expansion replaces the text before it reaches Kiro, so only an unexpanded `/name` reaches it, as today.

- Sessions running when the host checkout updates to this change can't parse `plugins/tasks/plugin.yaml` (new `commands` key; `PluginManifest` forbids unknown fields), so plugin settings reads fail in those sessions until they restart. Restart running sessions after merging.
- An older TUI decodes the session feed as one list, so a single session with name source `agent` makes it drop the whole snapshot. Update the CLI with the orchestrator.
- `pr.py open` reported a file-list mismatch (3 test files missing from the PR's list). The PR has 103 files and GitHub's file list API returns at most 100 per page, so this is likely a listing limit, not a missing change (not verified).

## Review

- Plan review: one pass (no ❌, so no second pass). Fixed every finding: moved the operator-Start-to-first-message path into M2 and split the old M3 (resume, delete, memory and Settings are M4); named the browser evidence and the M9 term pairs; marked the new test files and renamed `test_commands.py` to `test_plugin_commands.py`; placed Delete on the task page for every status; counted in-place builds in D21; added D23 (PR #112's rules and references), D24 (issue checks, multi-issue tasks, issue text never edited) and D25 (starting-set guard for the start window); named D16's exact source scripts and renamed constants; recorded why `brief` is required (D2); named the owner read and `model_key` (D8); stated that scratch-session tasks start in a fresh scratch directory; reported `stalled` on every record and newest-first order; named the `markdown()` global; fixed M4/M5 mapping text; stated that M6 replaces M1's stub skill. Checked `tests/test_cli_stats.py`: it sets `user_version` 99, so it needs no change.

- Code review: roles `general` and `risk` (the change adds authenticated routes, SQL, browser forms, working files and public contract changes), one round. Fixed: a task the operator started had no path to create its worktree (build skill); rehydration overwrote unsaved working files (now writes only missing files); `finish` sent blank optional files that the service rejects; the review prompt assumed a Plan for research; Brief-comment links unknown to a later session (found by marker); stale docstrings; a `session_id` write failure ending the scheduler pass; equal 5 s timeouts letting a plugin retry duplicate a task (client now 15 s, unknown-outcome message and rule); summary listings loading every artefact (`TaskStore.summaries`); id parsing that turned `T-²` or a 20-digit id into a 500 (one `parse_task_id` in shared); a burst of up to 25 starts on an idle host (one start per scheduler pass). Answered the timeout question by that fix. Not fixed: the risk reviewer's manifest finding (a session running when the host checkout updates can't parse the new `commands` key, because `plugins/` is mounted live and the manifest forbids unknown fields). Every new manifest key has had this property; the fix belongs in the manifest loader, so it is a follow-up and a Risk. The older-TUI decode of the `agent` name source is recorded as a Risk. No ❌ findings, so no second round. After the fixes: `scripts/dev test` 7,698 passed; Ruff check and format clean.
- Merge risk: Medium: the worst reachable failure is a scheduler or binding bug starting or double-binding a task session, which is limited by Start being an operator action, one start per pass, `max_running`, compare-and-set transitions and the starting set; migration 10 only adds a table, but an older orchestrator refuses a version-10 database, so a rollback needs a forward fix or a database restore.

## Outcome

Delivered task records end to end, without schedules: the `tasks` table (migration 10), the agent API and plugin tools (`create`, `start`, `get`, `list`, `save`, `finish`) with working files under `/tmp/archie-tasks/`, the operator API and web pages (Start, Resume, Delete with confirmation), the scheduler (capacity, memory check, one start per pass) with the tracker sending `/<skill> T-<id>` after the Handshake, the `agent` name source, plugin slash commands (`/build`, `/research`, `/task`), seven process skills with their scripts, TUI counts and dialogs, and docs. Evidence: `scripts/dev test` 7,698 passed; Ruff check and format clean; screenshots of the board, the delete confirmation and a task page from the real app with a fake tracker. Not verified: a real Docker session started by the scheduler, and a real `/build` run through the skills (the design's Evaluation).

PR: https://github.com/simon-downes/archie-nexus/pull/113

## Follow-ups

- Schedules (the `schedule` column, schedule documents, the scheduler tick, stopping the container after `finish`).
- Update the brain design (`projects/archie/nexus-roadmap/tasks.md`) for D2 and D3: no `--queue`; refine asks where to start.
- Remove build-it and the `workflow-*` skills after the Evaluation in the design.
- Make manifest loading tolerate unknown keys from a newer checkout (or skip only the failing manifest), so live-mounted sessions survive manifest changes.
- Run the design's Evaluation: real `/build` runs from an issue, several issues, a task started from the web UI, research, a resumed stalled task.
