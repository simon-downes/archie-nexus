---
name: task
description: >
  Turn a request into an autonomous task: refine it with the user, write a self-contained
  Brief, and submit it (or an ordered chain) through the `tasks` namespace, then report the
  task id. Also lists, resumes and cancels tasks. Use for `/task <request>`, "make this a
  task", "run this in the background", "what are my tasks", or answering a blocked task's
  question. Not for work the user wants done in this conversation, and never from a task
  session (task sessions can't submit tasks).
---

# Purpose

A task runs later in its own session, with no user to ask. Everything it needs is in its
Brief, so this skill's job is a Brief that a fresh agent can act on without re-reading the
source or repeating the searches. The task session does the planning and the work; this
skill settles what the user wants and submits it.

Task operations are in the `tasks` namespace of `exec` (`await tasks.submit(...)`). Ids show
as `T-42`; pass the number (`42`).

---

# Workflow

## 1. Refine

If `/task` came with no request, reply "What do you want to do?" and wait for the answer.

Load the `refine` skill and follow it on the request. Its last line decides what happens:

- `Refined: ready`: write the Brief.
- `Refined: no change needed`: tell the user, with the evidence, and submit nothing.
- `Refined: can't settle: <what is open>`: tell the user what is open and submit nothing.

## 2. Write the Brief

Use this format. Each section stands alone; leave none out (write "None." when a section is
empty).

```markdown
## Ask

<The source distilled: the need, who it is for, acceptance criteria, constraints, and
comments that changed the ask. Links are provenance, including a tracking reference when the
issue tracking the work isn't the source (a Slack thread tracked by a Jira issue).>

## Outcome

<The end state: what exists or has changed, where, and in what state (merged or open for
review, sent or drafted, recorded or recommended).>
Fallback: <optional: what to do if a must-have turns out to be impossible>

## Done when

- <short name>: <a fact about the end state, assessable, not necessarily binary>

## Scope

- In: <what the work covers>
- Out: <what it must not touch or do>
- Must: <must-haves>
- Prefer: <preferences that may be traded off>

## Decisions

- <each answer the user gave, as a plain bullet>

## Assumptions

- <what was assumed, and why>

## Context

- <precise pointers (`cli/output.py:12-40`, links) and searches that found nothing>
```

- **Settle the irreversible.** Any means that can't be undone or reaches outside (deleting
  records, a migration on a shared database, emailing someone for data) is settled under
  Must or Out. The task acts on the Brief without asking.
- **Name, don't number.** Done when items have short names; no bare ids such as `R1`, which
  mean nothing once quoted in a PR or a chat.
- **Assumptions the user sees.** Show the Brief before submitting. If the user would be
  unhappy to find an assumption only after the work is done, ask it instead.

## 3. Readiness test

Could two competent agents following the Brief make materially different choices about
something the user hasn't settled? Settled means a Decision, an Assumption the user has
seen, or an explicit "you decide", which delegates choices within the task, never the task
itself. If the test fails, ask the open question (it counts towards refine's limit) and
revise the Brief.

## 4. Submit

Show the user the title and the Brief, then submit. Submitting is the user's acceptance; no
separate approval is needed.

- **One task:** `await tasks.submit(title=..., request=..., brief=..., source=...,
  workspace=...)`.
  - `title`: a few words naming the outcome; it becomes the task session's name.
  - `request`: the user's request, verbatim.
  - `source`: the tracker reference when the work comes from an issue (`jira:FOO-123`,
    `github:org/repo#12`); omit it otherwise. `schedule:` is reserved for schedules.
  - `workspace`: the workspace the work needs (omit for the default). `backend` and
    `model` only when the user asked for them.
- **A chain:** `await tasks.submit_chain(chain=[{...}, {...}])`, each item with the same
  fields as `submit`. Each task waits for the one before it to be `done`. Chain only when
  the next task needs the previous one's output (a branch to stack on, a decision, a
  document). Unrelated work is separate tasks; parallel work is separate chains. A design
  choice that the rest depends on is settled now, or made the chain's first task (a
  decision task).
- **Larger work** (an epic, a project) is a breakdown task whose output is tracker issues or
  a brain document. Implementing it is a later request that refines and submits each piece.

Report the task id (`T-42`) and that it runs when capacity allows (and, in a chain, when its
predecessor is done). Don't wait for it.

---

# Managing tasks

- **List:** `await tasks.query(status=["blocked", "in_progress", "pending"])`, or with
  `text=` or `source=`. Show id, title, status and, for a blocked task, its
  `status_reason`.
- **A blocked task's question** is in `status_reason`. Settle the answer with the user
  (refine if it is unclear), add it to the Brief's Decisions, and resume with the revised
  Brief: `await tasks.resume(id=42, brief=...)`. The task goes back to `pending` and a new
  session continues from its Plan and Journal.
- **Cancel:** `await tasks.cancel(id=42)` after the user asks. A running task's session is
  stopped. A task waiting on a cancelled one becomes blocked ("predecessor cancelled");
  resume or cancel it as the user decides.

A rejected operation raises an error naming the HTTP status and reason: 400 (an invalid
payload), 403 (this is a task session, or the task belongs to another), 404 (no such task)
or 409 (the task's state doesn't allow it). Report it; don't retry a different way.

---

# Operations

Interactive sessions only:

- `tasks.submit(title, request, brief, workspace=None, source=None, backend=None, model=None, after_id=None)`: one task.
- `tasks.submit_chain(chain)`: a list of `submit` field dicts, each waiting on the one before.
- `tasks.resume(id, brief=None)`: a blocked task back to pending, with a revised Brief.
- `tasks.cancel(id)`: cancel a task that hasn't ended.

Any session (reads):

- `tasks.list()`: the 50 newest tasks; use `query` to filter or page.
- `tasks.query(status=None, source=None, text=None, limit=50, offset=0)`: filtered, newest first.
- `tasks.get(id)`: one task with its Brief, Plan, Journal, Review and Result.

A task session, for its own task only (the task-mode prompt says when):

- `tasks.write_plan(id, plan)`, `tasks.append_journal(id, journal)`,
  `tasks.append_review(id, review)`: its artefacts.
- `tasks.block(id, question)`: block with the question the user must answer.
- `tasks.finish(id, result)`: finish with the Result.

---

# Example

The user types `/task add --json to archie ls`. refine finds `archie ps` already prints
JSON through `cli/output.py`, asks whether to match `ps`'s schema (yes) and whether hidden
entries are included (yes), and ends `Refined: ready`. The Brief's Outcome is "a PR, ready
to merge, adding `--json` to `archie ls`"; Done when has `json output` and `hidden
entries`; Scope Out excludes changing `ps`. The skill shows the Brief, calls
`tasks.submit` with title "archie ls --json", and reports `T-42`, pending.
