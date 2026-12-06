---
name: plan
description: >
  Turn a piece of work's Brief into a Plan (size, rulings and steps that each have an exact
  Verify) without asking the user anything: the second work-skill stage, after refine. Use
  when refine hands over, or when asked to "run plan on <slug>" or "re-plan <slug>". Not for
  work with no Brief (use refine), roadmaps or project planning (write a brain note), or
  reviewing a plan or code (use review).
---

# Purpose

plan reads the Brief and the code, and writes a Plan an implementor can follow without
choosing between materially different approaches. It sizes the work, which decides how much
process the rest gets, and whether the remaining stages run in one session or one session
each. It never asks: a question that changes the outcome goes back to refine.

# When to Use

- refine has written a Brief and set `status: plan`.
- A resolved piece of work needs a re-plan (`status: plan` with an existing `plan.md`).

# When Not to Use

- There is no Brief: use refine.
- A roadmap or a project overview: write a brain note. Large projects become a decomposition
  into tracker issues, through refine.
- Checking an existing plan or change: use review.

---

# Workflow

First read `<skill-dir>/../work/references/ARTEFACTS.md` with `read`, unless it is already in
this session (the skill tool can't load it). It defines the Plan format and Plan rules, the
kinds of work and the shared rules.

## 1. Load and reconcile

1. Find the work (`projects/*/work/<slug>/`) and read `item.md` and `brief.md`. If `status`
   isn't `plan`, stop and tell the user which stage it is at.
2. If `plan.md` exists and `status_reason` starts `resolved:`, this is a re-plan: read it, the
   Journal and the latest review round to learn why, and write the new Plan in full, starting
   with `Re-planned <date>: <why>`. If it exists otherwise, an earlier plan run stopped before
   handing on: check it against step 5 and continue from there.

## 2. Learn, read-only

Read the code and documents the Brief names, the conventions docs, and the existing patterns
the work should follow. Read from the repo's main checkout; don't change it. Research only what
changes a ruling.

## 3. Size and run mode

Judge the size from the requirements and the code they touch, and record it.

| Size | Looks like | Process |
|---|---|---|
| small | one step in one area, low risk | one-step Plan; review uses the `general` lens unless a `risk` trigger applies; `Run: combined` |
| standard | a few steps, or a public interface | the full flow; `Run: combined`, or `staged` when the work is long or risky |
| large | many steps, or several deliverables | `Run: staged`, or a decomposition |

If large work splits into deliverables that could each ship alone, and the Brief doesn't
already make it a decomposition, block it (`status_reason: large: decompose into tracker
issues?`) so refine can agree the change of outcome with the user.

## 4. Rule and step

1. State the kind (ARTEFACTS, Kinds of work) and the Approach.
2. Write a ruling for every choice between materially different approaches, as
   `what — why — cost if wrong`.
3. Write the steps by the Plan rules: vertical slices, M1 the tracer bullet, each step covering
   requirements and carrying an exact Verify, and only M1 in detail.
4. **Never ask, never guess the outcome.** Sort each open question:
   - It changes the outcome (what is delivered, user-visible behaviour, scope, an irreversible
     action the Brief doesn't authorise): block the work with the question as
     `status_reason`. refine resolves it.
   - It is an implementation choice: make a ruling.

## 5. Self-check

There is no separate plan review, so check before writing. Fix every miss:

- every requirement is covered by a step, and every step covers one;
- every Verify is an exact command or observation with its passing result;
- M1 names its files, the pattern to follow and its test seam;
- every named file, module and dependency exists or is marked new;
- every ruling has a reason tied to this work, not one that fits any project;
- no `TBD` remains that would change the outcome.

## 6. Write and hand on

Write `plan.md`, set `status: implement` and `status_reason: ''` in `item.md`, then follow
ARTEFACTS, Status: with `Run: combined`, continue with the `implement` skill in this session;
with `staged`, stop and tell the user to say `run implement on <slug>`.

---

# Example

The `ls-json` Brief has three requirements. plan reads `cli/ls.py`, `cli/output.py` and
`tests/test_cli_ps.py`, and sizes the work small: one command, one existing output helper.
Ruling D1: reuse `output.emit_json` — `ps` already uses it, so the schemas can't drift — a
second JSON path to maintain if wrong. M1 covers R1 to R3: `--json` in `cli/ls.py`, tests in
`tests/test_cli_ls.py` through the CLI runner, Verify `scripts/dev test tests/test_cli_ls.py`
passes. The self-check finds R3's error path had no test and adds one to M1. plan writes
`Run: combined`, sets `status: implement` and continues.
