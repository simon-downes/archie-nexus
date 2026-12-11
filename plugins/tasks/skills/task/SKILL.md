---
name: task
description: Record a piece of work as an Archie task, or look tasks up. Use when the user asks to create a task from an agreed Brief, to see a task (T-42), or to list tasks.
---

# Tasks

A task is Archie's record of one piece of work: its title, the original request, the
Brief it is done against and, later, its Plan, Review and Result. Tasks are shown as
`T-<id>`. Call these functions from `exec`.

## Functions

- `tasks.create(title, request, brief, skill="build", sources=None)` creates a `pending`
  task and returns it. The task gets this session's workspace, backend and model. `title`
  is one line of 1-80 characters; `request` is the user's ask, verbatim; `brief` is the
  agreed Brief and is required; `skill` is `build`, `research` or `task`; `sources` lists
  issue references such as `github:org/repo#12`. A `pending` task starts only when the
  operator starts it.
- `tasks.get(id)` returns one task with its text. `id` is `42` or `"T-42"`.
- `tasks.list(status=None, limit=20)` returns task summaries (no text), newest first.
  `status` is one of `pending`, `ready`, `in_progress`, `done`, or a list of them; `limit`
  is 1-100. A summary's `stalled` is true for an `in_progress` task that no live session
  is working on.

## Errors

Each function raises `TasksError` with the orchestrator's reason: a bad field, an unknown
task, or the orchestrator being unreachable. Fix the field and retry; don't retry an
unknown task id.
