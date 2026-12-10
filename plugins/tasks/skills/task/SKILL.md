---
name: task
description: Create and manage one autonomous task or inspect the current task.
---

# Autonomous tasks

Use the `tasks` namespace for Archie's durable autonomous work.

- `tasks.submit(title, request, brief, workspace?, source?, backend?, model?, after_id?)` submits one self-contained Brief from an interactive session.
- `tasks.submit_chain(chain)` submits a list of such tasks, each waiting on the one before.
- `tasks.list()` lists task records; `tasks.query(status?, source?, text?, limit?, offset?)` filters them.
- `tasks.get(id)` reads a task and its artefacts.
- `tasks.resume(id, brief?)` sets a blocked task back to pending; `tasks.cancel(id)` cancels one.
- `tasks.write_plan(id, plan)`, `tasks.append_journal(id, journal)`, and `tasks.append_review(id, review)` write the owning task's artefacts.
- `tasks.block(id, question)` blocks the owning task with a question.
- `tasks.finish(id, result)` finishes the owning task with a Result.

A task Brief must stand alone. It contains the Ask, Outcome, Done when, Scope, Decisions, Assumptions and Context. Refine the request before submitting it; do not submit an unresolved request or a task that needs no change.
