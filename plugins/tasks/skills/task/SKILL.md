---
name: task
description: >
  The `/task` process for work that is neither a code change nor research (writing, analysis,
  mail, messages, labels, records): refine it into a Brief recorded as an Archie task, plan,
  do, have it reviewed with a fresh context, fix, deliver and finish. Also the reference for
  the `tasks` functions: look a task up (T-42), list tasks, or start one by id. Use for `/task
  <request | T-id>`, "make this a task", "what are my tasks". Not for a change to a repo (use
  build) or research (use research-task).
---

# Purpose

A task is Archie's record of one piece of work: its title, the original request, the Brief it
is done against and, as the work goes, its Plan, Review and Result. Tasks show as `T-<id>`,
and the operator sees each one on the Tasks page (`/tasks/<id>`). This skill runs the generic
process: plan, do, fresh-context review, fix, deliver.

The `tasks` functions are called from `exec` (`await tasks.get(42)`); Operations below lists
them.

# Working files

`tasks.start` returns `files`: `brief.md`, `plan.md`, `review.md` and `result.md` under
`/tmp/archie-tasks/T-<id>/`. Edit them with the file tools and store each with
`tasks.save(id, "<artefact>")` at the points below; `tasks.finish(id)` stores every one once
more. Never write them into a repo or the brain.

---

# Workflow

## 1. Start the task

- **`T-<id>`**: call `tasks.start(id=<id>)` and read the working files. Re-check
  each source issue as refine does: if it is done, assigned to someone else or no longer
  needed, write `result.md` with `Outcome: No change needed` and the evidence, call
  `tasks.finish(id)`, and stop. Otherwise continue from the first step not done: no Plan
  means step 2; unticked milestones mean step 3; no approved round in `review.md` means step 4.
- **A request**: if it is a change to a repo, load the `build` skill instead and follow it;
  if it is a research question, load `research-task`. Otherwise load the `refine` skill and
  follow it with skill `task`. On `Refined: started T-<id>` continue; on `created T-<id>
  (pending)` stop, since the operator starts it from the Tasks page; on `no change needed`
  or `can't settle` report it and stop.
- **Nothing**: ask "What do you want to do?" and wait.

## 2. Plan

Load the `plan` skill and follow it for this task: it writes `plan.md`, has it reviewed and
saves it. A small task gets a short Plan, never none.

## 3. Do the work

Read the reference for each kind of output the Plan produces:

- `<skill-dir>/references/document.md`: writing and analysis.
- `<skill-dir>/references/actions.md`: mail, messages, labels and records.

Work milestone by milestone. When a milestone's Verify passes, tick it in `plan.md`, fill its
Outcome with the evidence (and, for actions, each write's reference), and run
`tasks.save(id, "plan")`.

## 4. Review and fix

Load the `review` skill and follow it. For a document, review the draft before delivery; for
actions, review the end state after they are applied. It records each round in `review.md`,
saves it, and has you fix what you agree with, within two fix rounds.

## 5. Deliver

For an artefact (a document, a draft), deliver exactly what was reviewed; a change after review
needs another round. For actions, doing the work was the delivery; corrective actions from
review are recorded the same way. If the Brief's Outcome names a source issue to update, post
the Result there once, checking first that it isn't already there.

## 6. Finish

Write `result.md` in the format below, call `tasks.finish(id)`, and tell the operator the
outcome in two to four sentences, with the task id.

---

# Rules

- **Decide; don't ask.** Outside refine, take the conventional, reversible option that fits the
  existing patterns, and record it as a ruling in the Plan.
- **Done means verified.** A step is done when you saw its check pass.
- **External writes.** Before repeating one, check whether it already happened. Record its
  reference in the Plan as soon as it succeeds. If its outcome can't be established, ask the
  operator instead of repeating it. A `tasks.create` or `tasks.start` error that says the
  outcome is unknown may have succeeded: check `tasks.list` or `tasks.get` before calling it
  again.
- **Must-haves.** Preferences may be traded off; record the trade. A must-have is never
  silently relaxed: follow the Brief's Fallback line, or stop and ask the operator.
- **Inconclusive evidence is a result.** When the evidence can't settle a question, say what
  you checked and what is missing, and finish. Don't overclaim.
- **Three failures.** Stop after three meaningfully different approaches to one problem have
  failed (retrying a transient failure is not a new approach). Summarise them and ask.
- **Follow-ups** go in the Result, or in the tracker when the operator asks. Never create a task
  for them.
- **Named, not numbered.** Milestones, rulings, Done when items and findings have short names.
- **Ask first** before anything destructive, irreversible or outside-facing that the Brief's
  Outcome and Scope don't imply.

# The Result

The Result is what the operator reads first, so it stands alone:

```markdown
Outcome: <what exists or changed now, where, and in what state>
Done when: <each Done when item by name, with its evidence>
Actions: <each write, by target and reference, and any corrections; omit if none>
Not verified: <what you couldn't check, or nothing>
Follow-ups: <minor findings and discovered work, or none>
```

A task with nothing to change finishes with `Outcome: No change needed` and the evidence.

---

# Operations

Call these from `exec`. `id` is `42` or `"T-42"`. A rejected call raises `TasksError` with the
orchestrator's reason (a bad field, an unknown task, a task bound to another live session, or
the orchestrator being unreachable): fix the field and retry, or report it; don't retry an
unknown id. A `create` or `start` that got no answer says the outcome is unknown: check
`tasks.list` or `tasks.get` before retrying it.

- `tasks.create(title, request, brief, skill="build", sources=None)`: a new `pending` task with
  this session's workspace, backend and model; it runs only after the operator clicks Start.
- `tasks.start(id=None, title=None, request=None, brief=None, skill="build", sources=None)`: with
  `id`, bind that `pending`, `ready` or stalled task to this session (unchanged if already
  bound here); otherwise create one from the fields, bound here. It renames the session to the
  title, writes each working file that is missing from the record (never replacing one, so it
  is safe to call again) and returns the task with `files`.
- `tasks.get(id)`: one task with its Brief, Plan, Review and Result.
- `tasks.list(status=None, limit=20)`: summaries newest first; `status` is `pending`, `ready`,
  `in_progress`, `done` or a list of them; `stalled` marks an `in_progress` task no live
  session is working on.
- `tasks.save(id, artefact)`: store the `brief`, `plan`, `review` or `result` working file of
  this session's own task.
- `tasks.finish(id)`: store every working file present and not blank, which must include
  `result.md`, and mark this session's task `done`.

`title` is one line of 1-80 characters; `request` is the operator's ask, verbatim; `brief` is
required; `skill` is `build`, `research` or `task`; `sources` lists issue references such as
`github:org/repo#12` or `jira:FOO-12`. Agents can't move a task to `ready`, resume or delete
one: the operator does that on the Tasks page.

---

# Example

`/task label last week's invoices from Acme as Finance`. refine settles that the label is
applied (not proposed) and only to mail from the Acme domain; the operator starts it here as
T-60. The Plan's one milestone lists each message by id; the agent checks none is already
labelled, applies the labels, reads each message back and saves the Plan. The `general` and
`risk` reviewers check the end state and find one message from a forwarding address that isn't
Acme's (⚠️); its label is removed, recorded, and `tasks.finish(60)` stores the Result.
