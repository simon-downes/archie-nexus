# 114 — Asyncio handle names

Status: done
Branch: build-it/114-asyncio-handle-names (base: main @ 466f597)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/114-asyncio-handle-names

## Objective

"Task" is about to become an Archie domain concept: a unit of work that moves through an
autonomous pipeline (submit, refine, plan, implement, review), plus scheduled tasks. Today the
code uses `task`, `tasks` and `*_task(s)` for `asyncio.Task` handles, so the two meanings would
sit side by side in the orchestrator. When done, no asyncio handle in the code is named after
"task", the convention is documented, and `task` is free for the domain concept.

## Context

The user asked for "the mechanical rename of asyncio task handles including a docs update",
after agreeing a glossary: task = Archie work item, subagent = delegated child (the `task` tool
will later be renamed `subagent`), session = agent conversation and its container lifecycle,
issue = external tracker item.

Archie defines no `Task` class. The clash is variable naming: about 100 `create_task` calls
and 28 `asyncio.Task` annotations, with handles held in names such as `task`, `tasks`,
`self._tasks`, `self._title_tasks`, `metrics_task`. The densest file is
`orchestrator/src/archie_orchestrator/tracker.py`.

Other "task" identifiers are not asyncio handles and stay as they are:

- the `task` tool and its schema (`tasks` items, `create_task_tool`, `_task_description`,
  `_make_task_placeholder`, `tool_rows._task`, `tool_summaries`, `transcript`, `metrics`'
  `_task_agents`); renaming the tool is separate work;
- external protocols: Kiro ACP `agent-subtask`/`agentSubtaskId`, Jira ADF `taskList`/`taskItem`,
  Notion "Tasks" databases;
- stdlib names: `asyncio.Task`, `create_task`, `TaskGroup`, `current_task`, `all_tasks`.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none (`git status --short` clean after sync and tests)
- Failing before this work: `ruff format --check .` would reformat
  `persona/skills/python/assets/output.py` (unrelated; not touched). Tests: 6494 passed.
  `ruff check .`: clean.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md`
  (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Scope of the rename | Every Python file in the repo, `tests/` included | Production code only, tests changed only where they reach renamed attributes | One rule for the whole repo; a future domain-`Task` test suite lives in `tests/` | user Q1 |
| D2 | Enforcement | AST guard test `tests/test_naming.py` over every Python file | Docs only | Holds the line once domain `Task` code lands; no new dependency, runs in about 1 s | user Q2 |
| D3 | How handles are named | For the coroutine's role (`relays`, `heartbeat`, `title_jobs`, `runners`); fall back to `job`/`jobs` for one-off background work and `*_loop` for app-lifetime loops | A generic suffix everywhere (`*_handle`, `*_future`) | Role names read better and the tracker already calls title and location work "jobs" (`_title_job`, `_location_job`) | self |
| D4 | What the guard flags | Assignment, walrus and `.add`/`.append` targets whose value contains `create_task`/`ensure_future`; names annotated `asyncio.Task`; `from asyncio import Task`. Name match `(?:^|_)tasks?(?:$|_)`, so `subtask` passes | Flag every identifier containing "task" | The `task` tool, Kiro `agentSubtaskId` and Jira `taskItem` legitimately say "task"; only asyncio handles are in scope | self |
| D5 | Helper names derived from handles (`_background_task`, `_log_metrics_task_done`, `clear_reconnect_task`, `-- tasks --` section comments) | Rename with the handle | Leave them | They are the same concept; leaving them keeps the clash | self |
| D6 | Comments, docstrings and log text | Reword where they describe a renamed handle ("WS relay task error" becomes "WS relay error") | Identifiers only; a full prose sweep of every "task" | Code next to a renamed handle should not still call it a task; prompt text and the `task` tool's prose mean other things | self |
| D7 | Where the convention is documented | A "Naming" section in `CONTRIBUTING.md` (reserved word, the rule, the guard) and the asyncio-sense "task" prose in `docs/session-protocol-walkthrough.md` reworded | A glossary in `docs/architecture.md` | CONTRIBUTING.md holds coding rules; architecture.md describes contracts, and the glossary terms (task, subagent rename) don't exist in code yet | self |
| D8 | `asyncio.Task` annotations | Keep, written in full | Replace with `asyncio.Future` | Makes the guard's annotation rule work and is accurate | self |

## Requirements

- MUST leave no asyncio handle named `task`, `tasks`, `*_task`, `*_tasks` or `task_*` in any
  Python file under the repo (excluding `.venv`, `.venv-archie`, `.git`, `__pycache__`,
  `node_modules`).
  - AC: `scripts/dev test tests/test_naming.py` passes, including
    `test_no_task_named_asyncio_handles`.
  - AC: the guard can't see loop variables, aliases (`handles = (a, b)`) or values read out of
    collections (`.pop()`, `.values()`), so M3 also runs the audit
    `rg -n --type py -w '(\w+_)?tasks?(_\w+)?' cli orchestrator agent shared plugins tests scripts persona`
    and every remaining hit is the `task` tool, an external protocol (Kiro, Jira, Notion), a
    stdlib name, or English prose; the plan's M3 Outcome records the residual hits by category.
- MUST have a guard that fails on the old style and accepts role names and non-asyncio "task"
  identifiers.
  - AC: the parametrised cases in `tests/test_naming.py` pass (11 flagged snippets, 8 allowed).
- MUST rename helpers and reword log text that name a handle as a task (D5, D6).
  - AC: `rg -n '_background_task|_log_metrics_task_done|clear_reconnect_task|-- tasks --|relay task|sender task|Session task for' --type py`
    finds nothing.
- MUST NOT change behaviour, wire formats, persisted data or the `task` tool.
  - AC: the full suite passes (6494 baseline + the new guard tests).
  - AC: `git diff main --stat` lists none of `shared/src/archie_shared/events.py`,
    `shared/src/archie_shared/commands.py`, `shared/src/archie_shared/tool_rows.py`,
    `shared/src/archie_shared/tool_summaries.py`, `agent/src/archie_agent/agents.py`,
    `agent/src/archie_agent/kiro/translate.py`.
- MUST document the convention.
  - AC: `CONTRIBUTING.md` has a "Naming" section naming the reserved word, the rule and
    `tests/test_naming.py`; `rg -n -w 'relay tasks?|sender task|background task' docs` finds
    nothing.

Out of scope: renaming the `task` tool to `subagent`; the login `user_session` rename; any
domain `Task`; asyncio `name=` strings (they don't say "task"); prompt text that uses "task"
in its English sense.

## Design

### Overview

A static guard plus a hand rename, package by package. The guard's scanned roots grow each
milestone so every commit is green; M3 removes the restriction.

### Code structure

- `tests/test_naming.py` (new): `violations(source)` returns `<line>: <name>` per flagged
  handle; unit cases on snippets; one repo-wide test. Follows the repo-scan pattern in
  `tests/test_plugin_layout.py` (`ROOT`, `SKIP_PARTS`).
- Key renames in `orchestrator/src/archie_orchestrator/tracker.py`: `_tasks` → `_runners`
  (each session's start-then-follow coroutine, via `_spawn`), `_flush_tasks` →
  `_activity_flushes`, `_title_tasks` → `_title_jobs`, `_location_tasks` → `_location_jobs`,
  `_background_task()` → `_run_in_background()`. Others are chosen per D3 while renaming.

## Milestones

### [x] M1 — Guard and orchestrator rename

- **Approach:** add `tests/test_naming.py` with `SCANNED = ("orchestrator",)` restricting
  `test_no_task_named_asyncio_handles`. Rename handles in `orchestrator/src/` (`app.py`,
  `proxy.py`, `tracker.py`, `web.py`) per D3, D5 and D6, and update tests that reach renamed
  attributes (`rg -n '_flush_tasks|_title_tasks|_location_tasks|_background_task|\._tasks' tests`).
  Also rename orchestrator-area test locals (`test_session_tracker.py`, `test_sessions_feed.py`,
  `test_login_web.py`, `test_orchestrator_metrics.py`) and add `tests` files for them to
  `SCANNED` as explicit paths.
- **Test seam:** `violations()` on snippets; the repo-wide guard over the scanned roots.
- **Deliverable:** the guard passes over the orchestrator and its tests.
- **Verify:** `scripts/dev test tests/test_naming.py tests/test_session_location.py` and the
  CONTRIBUTING rows for orchestrator pages/API/proxy and metrics/tracker/store pass;
  `scripts/dev ruff check .` clean.
- **Outcome:** `tests/test_naming.py` added (11 flagged, 8 allowed snippets, repo test
  limited by `SCANNED`). Orchestrator: tracker `_runners`, `_activity_flushes`, `_title_jobs`,
  `_location_jobs`, `_background_job()` (renamed `_run_in_background()` in review); app lifespan `metrics_loop`/`refresh_loop`/`purge_loop`
  and `_log_loop_exit` (log text now "Background loop exited unexpectedly", which also fixes it
  saying "Metrics writer" for all three loops); proxy `relay`; web `reading`. M1 Verify: 993
  passed in 15 s; ruff check and format clean.

### [x] M2 — Agent rename

- **Approach:** add `agent` to `SCANNED`. Rename in `agent/src/archie_agent/` (`app.py`,
  `local_api.py`, `loop.py`, `session_bus.py`, `kiro/acp.py`, `kiro/harness.py`,
  `kiro/mcp_server.py`); leave the `task` tool code in `agents.py`, `harness.py`,
  `kiro/translate.py`. Rename locals in, and add to `SCANNED`: `tests/fake_kiro.py`,
  `test_agent_shutdown.py`, `test_exec_tool.py`, `test_exec_tools.py`, `test_harness.py`,
  `test_host_config.py`, `test_kiro_harness.py`, `test_question_tool.py`. Find attribute
  references, including `monkeypatch.setattr(..., "_active_tasks", ...)` strings, with
  `rg -n '_active_tasks|_restart_task|_tasks\b' tests`.
- **Test seam:** as M1.
- **Deliverable:** the guard passes over the agent package and its tests.
- **Verify:** `scripts/dev test tests/test_naming.py`, the native loop, Kiro, agent app and exec
  rows pass; ruff clean.
- **Outcome:** agent `app.py` `_active_turns`/`syncing`/`turn`; `local_api` `serving`;
  `session_bus` `sender`; `loop.py` `runs`/`run_positions`/`run`; Kiro `acp` `_readers`,
  `mcp_server` `_serving`/`uvicorn_serving`, `harness` `_background`/`_restart_job`/`job`/
  `restart`/`closing`. Eight agent-side test files renamed (`turn`, `call`, `asking`,
  `running`, `syncing`, `restart`) and added to `SCANNED`. M2 Verify: 817 passed in 74 s
  (native loop, Kiro, agent app and exec rows plus the guard); ruff check and format clean.

### [x] M3 — CLI, remaining tests, whole-repo guard

- **Approach:** rename in `cli/src/archie_cli/` (`cli.py`, `tui/app.py`, `tui/session.py`) and
  every remaining test file the guard lists. Attribute references: `controller._receive_task`
  in `tests/test_orchestrator_bounce.py` and `tests/test_tui_canonical.py`, found with
  `rg -n '_receive_task|_reconnect_task|_end_task|_start_tasks' tests`. Remove `SCANNED` so the
  guard covers the repo, and run the audit `rg` from the first MUST.
- **Test seam:** as M1.
- **Deliverable:** `test_no_task_named_asyncio_handles` passes repo-wide.
- **Verify:** `scripts/dev test` (full suite) passes; ruff clean.
- **Outcome:** CLI `serve` supervisor `server_runs`/`run`; TUI app `_starts`/`_background`/
  `starting`/`job`; `SessionController` `_receiver`/`_reconnector`/`_ending`/`_background`,
  `clear_reconnector`, `handles`. Last test local in `test_tui_canonical.py`; comments in
  `tests/session_fakes.py` and `tests/test_loop.py`. `SCANNED` removed: the guard covers
  the repo. Full suite: 6514 passed in 241 s (6494 + 20 guard tests); ruff check clean;
  format clean on the 33 changed Python files. D5/D6 `rg` finds nothing; `git diff main
  --stat` lists none of the contract files. Audit `rg` residual hits, by category: the
  `task` tool (agents.py, harness.py placeholder, kiro/translate.py, metrics.py, transcript.py,
  prompt.py, tiers.py, TUI docstrings, and tests' `"task"` calls, `tu-task`/`task-1` scopes,
  `task_spec`, `task_tier`); external protocols (Jira ADF `taskItem`/`taskList` and tests);
  stdlib (`create_task`, `current_task`, `all_tasks`, "leaks no tasks" next to
  `asyncio.all_tasks()`, `exec/plugin.py` "same task/context" for contextvars); English
  prose (compaction prompts, `skills.py`, `titles.py` prompt text).

### [x] M4 — Docs

- **Approach:** add the "Naming" section to `CONTRIBUTING.md` (after "Change guidance");
  reword asyncio-sense "task" prose in `docs/session-protocol-walkthrough.md` (lines about the
  relay, sender and background coroutines). Leave `task` tool references.
- **Deliverable:** the convention is documented.
- **Verify:** `rg -n -w 'relay tasks?|sender task|background task' docs` finds nothing; the
  CONTRIBUTING section names `tests/test_naming.py`.
- **Outcome:** `CONTRIBUTING.md` "Naming" section (reserved word, role names with the
  `job`/`*_loop` fallback, `asyncio.Task` in full, allowed stdlib/tool/protocol names, what
  `tests/test_naming.py` checks and misses). Four asyncio-sense lines in
  `docs/session-protocol-walkthrough.md` now say "coroutine". Verify: the docs `rg` exits 1
  (no match).

## Deviations

## Risks

- The guard misses handles reached through unannotated loop variables, plain aliases
  (`handles = (a, b)`), values read from collections (`.pop()`, `.values()`) and returns. The
  M3 audit `rg` covers them now; the documented rule covers them later.
- A missed reference to a renamed private attribute fails at runtime only on that path; the
  full suite and `rg` for each old name after renaming limit this.

## Review

- Plan review: 1 pass. Fixed the ❌ (the guard can't see loop variables, aliases or popped
  values: added the M3 audit `rg` AC) and every ⚠️/ℹ️: ACs for D5/D6 and named files for
  the no-contract-change AC; `test_session_location.py` added to M1 Verify; M2 names its test
  files and attribute `rg`; exec row added to M2 Verify; M3 names the CLI attribute refs; the
  Risks entry lists the gaps; the `.venv*` wording matches `SKIP_PARTS`. The Context counts
  (about 100 / 28) were left as approximate.
- Code review: `general` and `risk` (risk run because the diff touches per-request proxy
  and turn-loop code), one round, no ❌ or ⚠️. Fixed every ℹ️: dropped the dead `_research`
  entry from `SKIP_PARTS`; flagged guard cases now assert the exact `<line>: <name>`;
  `_background_job()` renamed `_run_in_background()` so it doesn't read like the `_title_job`
  coroutines; the CONTRIBUTING section now lists all four guard rules; the three lifespan loops
  get `name=` (`metrics-sync`, `credential-refresh`, `user-session-purge`) and the exit log
  names the loop. Log text changes ("WS relay error", "Session runner ... failed",
  "Background loop <name> exited") have no consumer in the repo; external log monitors were
  not checked.
- Merge risk: Low: the failure path is a missed rename of a private attribute raising
  `AttributeError` on an untested path; both reviewers and an `rg` for every old name found
  none, and the full suite passes.

## Outcome

Every asyncio handle in the repo is named for its role, `tests/test_naming.py` guards the rule
repo-wide, and `CONTRIBUTING.md` documents it. Evidence: full suite 6514 passed (6494 baseline +
20 guard tests) after the review fixes; `ruff check .` clean; `ruff format --check` clean on every
changed Python file. Not verified: external consumers of the reworded log lines.

PR: https://github.com/simon-downes/archie-nexus/pull/75
CI: passed (run 47457463598: Ruff 11 s, ShellCheck 12 s, Tests 4 m 38 s), after rebasing onto main with the CI workflow (#73)

## Follow-ups

- Rename the `task` tool to `subagent` (tool spec, Kiro mapping, renderers accepting both
  names for old logs, persona).
- Rename the login `user_session` concept to "login".
