# Tasks plugin

Lets a session queue work for a new session. A task is a first prompt plus the new
session's settings (workspace, backend, tier), stored in the orchestrator's `tasks` table.
A task an agent creates is always pending: an operator approves it on the web or in the
TUI, and the orchestrator's scheduler then starts the session and sends the prompt as its
first user message. No function here approves, edits, starts or deletes a task.

## Namespaces and functions

One namespace, `tasks`. The model learns the functions from `skills/task/SKILL.md`, which
is mostly about writing a first prompt for a session that starts with no context.

- Read (`policy.read`): `tasks.list`, `tasks.get`.
- Write (`policy.write`): `tasks.create`.

## Credential

None. Because the manifest declares no credential, the plugin is enabled without a stored
`enabled` value.

## Configuration

Set on the plugin's page in Settings; the keys below are the `plugin:tasks` config
document (see [docs/config.md](../../docs/config.md#plugins)).

```yaml
enabled: true
policy:
  read: {enabled: true}    # default true
  write: {enabled: false}  # default true; false stops agents creating tasks
```

| Key | Type | Default | Read | Meaning |
| --- | --- | --- | --- | --- |
| `policy.read.enabled` | bool | `true` | every exec call | `tasks.list`, `tasks.get` |
| `policy.write.enabled` | bool | `true` | every exec call | `tasks.create` |

No settings and no scope. `enabled: false` removes the namespace and skill. The task limit
(`tasks.max_running`) is core config, not this plugin's.

## How it works

- `__init__.py` holds the three tools. Each checks its policy block (`TasksPolicyError`
  when it is off), then calls `local_api.request("POST", "/tasks", {"op": ..., ...})`.
- The agent's local socket forwards the body to the orchestrator's
  `POST /api/agent/tasks` with the session's agent token
  (`agent/src/archie_agent/local_api.py`, `host_config.HostConfig.request`). The exec
  subprocess never holds the token; the orchestrator learns the calling session from it.
- The orchestrator (`orchestrator/src/archie_orchestrator/agent_api.py`, `tasks.py`)
  accepts only `create`, `list` and `get`. `create` takes `title`, `prompt`, `workspace`,
  `backend` and `tier`; any other field, `approve` and `model` included, is a 400.
  `workspace` defaults to the caller's and must exist under `global.workspace_root`.
  The task records `created_from` (the caller), `created_by` (the caller's owner) and
  `untrusted`: set when the caller's log holds a `web_fetch` or `web_search` call, a
  `shell` command running `agent-browser`, or an `exec` whose source uses a namespace of
  the google, slack, jira, notion or incident_io plugins.
- `list` leaves out each task's prompt; `get` returns it.
- A failed `create` with no answer (no socket, a timeout, or the agent's 503) says the
  outcome is unknown, so the model checks `tasks.list` instead of creating it twice.
- `TasksError` (a `ToolError`) carries the orchestrator's reason; `TasksPolicyError` is
  its subclass for a disabled policy block.

No settings, no cache and no startup hook.

## Tests

```bash
scripts/dev test plugins/tasks/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py
```

`tests/tasks_fakes.py` replaces `local_api.request` with a recorder and installs a context
with both policy blocks on. The orchestrator side is tested in `tests/test_task_agent_api.py`
and the socket forwarder in `tests/test_local_api.py`.

See [docs/plugins.md](../../docs/plugins.md) for the manifest format, the SDK and testing
conventions.
