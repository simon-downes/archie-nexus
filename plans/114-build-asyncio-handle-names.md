# 114 — Asyncio handle names

Status: planning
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
