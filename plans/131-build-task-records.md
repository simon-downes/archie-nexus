# 131 — Tasks: records of work, started by the operator

Status: planning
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
