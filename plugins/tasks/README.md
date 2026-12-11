# Tasks plugin

Gives sessions the `tasks` namespace: Archie's own task records (plan 131), stored in the
orchestrator's `archie.db`. A task holds the Brief, Plan, Review and Result of one piece
of work.

## Functions

All are exec-only and documented for the model in `skills/task/SKILL.md`.

| Function | Kind | What it does |
| --- | --- | --- |
| `tasks.create(title, request, brief, skill="build", sources=None)` | write | Creates a `pending` task with the calling session's workspace, backend, model and owner |
| `tasks.get(id)` | read | One task with its text; `id` is `42` or `"T-42"` |
| `tasks.list(status=None, limit=20)` | read | Summaries newest first, optionally only some statuses |

Writes touch only Archie's own records, so the plugin has no policy block; the
orchestrator checks each call against the calling session. It has no credential and no
settings, so it is enabled by default and can be disabled like any plugin:

```yaml
plugins:
  tasks:
    enabled: true
```

## How it works

`__init__.py` sends `{"op": ..., ...}` to the agent's local socket (`POST /tasks`,
`archie_agent.local_api.request`). The agent forwards the body to the orchestrator's
`POST /api/agent/tasks` with the session's agent token, which plugin code never sees.
A non-200 answer raises `TasksError` (a `ToolError`) carrying the orchestrator's
`error` message; an unreachable orchestrator is a 503 from the agent.

The orchestrator's `TaskService` (`orchestrator/src/archie_orchestrator/tasks.py`) checks
the limits: title 1-80 characters without control characters, request up to 64 KiB,
Brief required and up to 1 MiB (413 above), up to 20 sources of 1-200 characters.

## Tests

```bash
scripts/dev test plugins/tasks/tests tests/test_task_store.py tests/test_task_agent_api.py
```

See [docs/plugins.md](../../docs/plugins.md) for the manifest reference and the SDK.
