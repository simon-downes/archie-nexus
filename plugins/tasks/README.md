# Tasks plugin

Gives sessions the `tasks` namespace: Archie's own task records (plan 131), stored in the
orchestrator's `archie.db`. A task holds the Brief, Plan, Review and Result of one piece
of work. The plugin also ships the `/build`, `/research` and `/task` commands and the process
skills behind them.

## Functions

All are exec-only and documented for the model in `skills/task/SKILL.md` (Operations).

| Function | Kind | What it does |
| --- | --- | --- |
| `tasks.create(title, request, brief, skill="build", sources=None)` | write | Creates a `pending` task with the calling session's workspace, backend, model and owner |
| `tasks.start(id=None, title=None, request=None, brief=None, skill="build", sources=None)` | write | Binds a new task, or a `pending`, `ready` or stalled one by id, to the calling session as `in_progress`; renames the session to the title and writes each missing working file from the record (an existing one is never replaced, so it is safe to call again) |
| `tasks.get(id)` | read | One task with its text; `id` is `42` or `"T-42"` |
| `tasks.list(status=None, limit=20)` | read | Summaries newest first, optionally only some statuses |
| `tasks.save(id, artefact)` | write | Stores the `brief`, `plan`, `review` or `result` working file of the session's own task |
| `tasks.finish(id)` | write | Stores every working file present and not blank (a non-blank `result.md` required) and marks the task `done` |

Working files live at `/tmp/archie-tasks/T-<id>/{brief,plan,review,result}.md`, outside every
repo. Agents can't move a task to `ready`, resume or delete one; the operator does that on the
Tasks page.

Writes touch only Archie's own records, so the plugin has no policy block; the
orchestrator checks each call against the calling session. It has no credential and no
settings, so it is enabled by default and can be disabled like any plugin:

```yaml
plugins:
  tasks:
    enabled: true
```

## Commands and skills

`plugin.yaml` maps each command to a skill (`commands: {build: build, research:
research-task, task: task}`); `/<command> <request>` makes the model load that skill.

| Skill | Command | What it does |
| --- | --- | --- |
| `refine` | | Reads each source issue, interviews the operator, writes the Brief, asks "start in this session or a new session?" and calls `tasks.start` or `tasks.create`, then posts the Brief on each issue |
| `plan` | | Writes the living Plan in `plan.md`, reviewed by a fresh-context subagent |
| `build` | `/build` | Issue, idea or `T-<id>` to a reviewed PR: refine, plan, milestones in a worktree (`scripts/worktree.py`, branch `task/<id>-<slug>`), review, raise-pr, PR link on each issue, Result |
| `review` | | Fresh-context reviewers by lens; rounds and resolutions in `review.md` |
| `raise-pr` | | Pushes a branch and opens or updates its PR (`scripts/pr.py`, base from `branch.<b>.taskbase`) |
| `research-task` | `/research` | Refine, the persona `research` skill for the legwork, the document as the Result, review |
| `task` | `/task` | Refine, plan, do, review, fix, deliver for writing, analysis and actions; the `tasks` reference |

No skill creates a tracker issue or writes a plan into a repo or the brain.

## How it works

`__init__.py` sends `{"op": ..., ...}` to the agent's local socket (`POST /tasks`,
`archie_agent.local_api.request`). The agent forwards the body to the orchestrator's
`POST /api/agent/tasks` with the session's agent token, which plugin code never sees.
A non-200 answer raises `TasksError` (a `ToolError`) carrying the orchestrator's
`error` message; an unreachable orchestrator is a 503 from the agent. The plugin waits 15 s,
longer than the agent's 5 s wait upstream; a `create` or `start` that gets a 503, a timeout or
no socket says the outcome is unknown and to check `tasks.list` or `tasks.get` before retrying.
Task ids are parsed by `archie_shared.tasks.parse_task_id` (1-18 ASCII digits).

The orchestrator's `TaskService` (`orchestrator/src/archie_orchestrator/tasks.py`) checks
the limits: title 1-80 characters without control characters, request up to 64 KiB,
Brief required and up to 1 MiB (413 above), up to 20 sources of 1-200 characters.

## Tests

```bash
scripts/dev test plugins/tasks/tests tests/test_task_store.py tests/test_task_agent_api.py
```

`test_tasks_skills.py` checks the skills and command map; `test_tasks_scripts.py` runs
`worktree.py` and `pr.py` against temp git repos with no network.

See [docs/plugins.md](../../docs/plugins.md) for the manifest reference and the SDK.
