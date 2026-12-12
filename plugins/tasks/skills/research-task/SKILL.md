---
name: research-task
description: >
  The `/research` process: refine a research question into a Brief, record it as an Archie
  task, do the legwork with the `research` skill, write the cited document as the task's
  Result, have it reviewed with a fresh context, and finish the task. Use for `/research
  <question | T-id>` or "research this as a task". Not for a quick factual answer (just answer
  it), a change to a repo (use build), or a question about this codebase (read the code).
---

# Purpose

Research done as a task leaves a record: the Brief says what question is answered and to what
standard, and the Result is the cited document itself, readable on the Tasks page. The
`research` skill does the finding and verifying; this skill owns the task, its artefacts and
the review.

# Working files

`tasks.start` returns `files` under `/tmp/archie-tasks/T-<id>/`. The document is `result.md`;
review rounds go in `review.md`. Store them with `tasks.save(id, "<artefact>")`;
`tasks.finish(id)` stores every file once more. Never write them into a repo or the brain.

---

# Workflow

## 1. Start the task

- **`T-<id>`**: call `tasks.start(id=<id>)`, which binds it to this session and writes any
  missing working file from the record (it never replaces one). Read them. If the Brief's source issue is done or the
  question is already answered, write `result.md` with `Outcome: No change needed` and the
  evidence, call `tasks.finish(id)`, and stop. Otherwise continue from the first step not done.
- **A question**: load the `refine` skill and follow it with skill `research`. The Brief's
  Outcome names the reader and where the document goes besides the Result (a brain entry, a
  repo file, an issue comment), or only the Result. On `Refined: started T-<id>` continue; on
  `created T-<id> (pending)` stop, since the operator starts it from the Tasks page; on `no
  change needed` or `can't settle` report it and stop.
- **Nothing**: ask "What do you want researched?" and wait.

## 2. Research

Load the persona `research` skill and follow it for the legwork, with the Brief as its scope:
its questions are the Brief's Done when items, its depth fits the Brief. Two changes to that
skill's output step:

- Write the document to `result.md`, not the brain, and run `tasks.save(id, "result")`.
- Start it with the Result block below, then the document.

Every material claim cites a source that says it: a link, a path with line numbers, or the
query that produced a figure. Record searches that found nothing. Separate what you observed
from what you inferred. For data, state each denominator, reconcile totals with the source,
say what is missing, and claim a cause only when the evidence supports one.

## 3. Review

Load the `review` skill and follow it with the scope `result.md` and its sources. The reviewer
checks the claims against the sources, not only the prose. Fix what you agree with in
`result.md`; review records each round in `review.md` and saves it.

## 4. Deliver and finish

If the Brief's Outcome names another destination, write the reviewed document there unchanged
(after checking an earlier session hasn't), read it back, and add its location to the Result.
Then call `tasks.finish(id)` and give the operator the answer in two to four sentences, with
the task id.

---

# Rules

- **External writes.** Before repeating one (a brain entry, an issue comment), check whether it
  already happened. Record its location in the Result as soon as it succeeds. A
  `tasks.create` or `tasks.start` error that says the outcome is unknown may have succeeded:
  check `tasks.list` or `tasks.get` before calling it again.
- **Must-haves.** A must-have in the Brief is never silently relaxed: follow its Fallback line,
  or stop and ask the operator.
- **Inconclusive evidence is a result.** When the sources can't settle the question, say what
  you checked, what is missing and what would settle it, and finish. Don't overclaim.
- **Three failures.** Stop after three meaningfully different approaches to one problem have
  failed. Summarise them and ask.
- **Follow-ups** go in the Result, or in the tracker when the operator asks. Never create a task
  for them.
- **Named, not numbered.** Findings and Done when items have short names.

# The Result

```markdown
Outcome: <the answer in one or two sentences, and where else the document went>
Done when: <each Done when item by name, with where the document answers it>
Not verified: <claims without a confirming source, or nothing>
Follow-ups: <open questions and discovered work, or none>

<the document>
```

---

# Example

`/research how do the major LLM providers do structured output?` refine settles the reader
(the operator), the providers in scope and that only the Result is wanted; the operator starts
it here as T-51. The research skill runs in deep mode and the document goes to `result.md`.
The `general` reviewer finds one claim whose cited page doesn't say it (⚠️); the claim is
re-sourced, the round recorded, and `tasks.finish(51)` stores the document.
