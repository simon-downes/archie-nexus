# Autonomous tasks plugin

The model's interface to Archie's autonomous tasks: durable units of work the orchestrator runs
later, each in its own session. The plugin submits, lists, resumes and cancels tasks from an
interactive session, and lets a task session record its Plan, Journal, Review and outcome. It
holds no state and no logic about who may do what: every call goes to the orchestrator, which
decides from the calling session. The task lifecycle, scheduler and schedules are described in
[Autonomous tasks](../../docs/architecture.md#autonomous-tasks).

## Namespaces and functions

One namespace, `tasks`. The model learns the functions from `skills/task/SKILL.md`. The plugin
has no tool policy, so there is no read/write split in config; the caller's session decides.

- Interactive sessions only (a task session gets 403): `tasks.submit`, `tasks.submit_chain`,
  `tasks.resume`, `tasks.cancel`.
- Any session: `tasks.list`, `tasks.query` (filter by status, exact source and text; `limit` at
  most 200) and `tasks.get`.
- A task session, on its own task only (another task is 403): `tasks.write_plan` (replaces the
  Plan), `tasks.append_journal`, `tasks.append_review`, `tasks.block` (blocks the task
  with the question the user must answer) and `tasks.finish` (the one-write Result).

Tasks are numbered as `T-42`; the functions take the number (`42`).

## Credential

None. The orchestrator authorizes each call with the session's agent token, so the plugin is
enabled for every session and `plugin:tasks` has no stored settings.

## Configuration

None. The plugin is always enabled: `plugin_enabled` returns true for it whatever a
`plugin:tasks` document says, and the policy snapshot leaves it out. How many task sessions run at
once is `tasks.max_running` in the `core` document (Settings › General); see
[Configuration](../../docs/config.md).

## The `/task` command

`plugin.yaml` declares `commands: [task]`. A message that starts with `/task <request>` reaches
the model as an instruction to load the `task` skill and follow it with the request; `/task` alone
makes the model ask "What do you want to do?" first. The logged message stays as typed. The skill
loads the persona `refine` skill to settle the request, writes a Brief and submits it. See
[Slash commands](../../docs/plugins.md#slash-commands).

## How it works

- `__init__.py`: one `@tool(namespace="tasks")` function per operation. Each calls
  `local_api.request("POST", "/tasks", {"op": ..., ...})`, which goes over the agent's Unix socket
  to the agent, then with the session's agent token to the orchestrator's
  `POST /api/agent/tasks` (`orchestrator/src/archie_orchestrator/agent_api.py`).
- A rejected call raises `LocalApiError` with the HTTP status and the orchestrator's message.
- No cache, no startup hook, no policy gate (`require_read` isn't used).

Tests are in `tests/` and check that each function sends the right operation through the local
proxy. The caller rules live in the orchestrator and are tested in `tests/test_task_agent_api.py`.

See [the plugin reference](../../docs/plugins.md) for the manifest format, the SDK and testing.
