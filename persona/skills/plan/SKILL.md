---
name: plan
description: >
  Turn a piece of work's Brief into a reviewed Plan (size, rulings and steps that each have an
  exact Verify) without asking the user anything: the second work-skill stage, after refine.
  A fresh-context subagent reviews every Plan before implement starts. Use when refine hands
  over, when asked to "run plan on <slug>" or "re-plan <slug>", or to "review the plan for
  <slug>" or a plan file. Not for work with no Brief (use refine), roadmaps or project
  planning (write a brain note), or reviewing code (use review).
---

# Purpose

plan reads the Brief and the code, and writes a Plan an implementor can follow without
choosing between materially different approaches. It sizes the work, which decides how much
process the rest gets, and whether the remaining stages run in one session or one session
each. A reviewer subagent with a clean context checks every Plan against the Brief and the
code before implement starts, so nothing is built from a plan that doesn't hold up. plan
never asks: a question that changes the outcome goes back to refine.

# When to Use

- refine has written a Brief and set `status: plan`.
- A resolved piece of work needs a re-plan (`status: plan` with an existing `plan.md`).
- Someone wants an existing Plan or plan file reviewed: Review-only mode below.

# When Not to Use

- There is no Brief: use refine.
- A roadmap or a project overview: write a brain note. Large projects become a decomposition
  into tracker issues, through refine.
- Checking a change: use review.

---

# Workflow

First read `<skill-dir>/../work/references/ARTEFACTS.md` with `read`, unless it is already in
this session (the skill tool can't load it). It defines the Plan format and Plan rules, the
kinds of work and the shared rules. The plan reviewer follows `references/PLAN-REVIEW.md`.

## 1. Load and reconcile

1. Find the work (`projects/*/work/<slug>/`) and read `item.md` and `brief.md`. If `status`
   isn't `plan`, stop and tell the user which stage it is at.
2. If `plan.md` exists and the user asked for a re-plan or `status_reason` starts `resolved:`,
   this is a re-plan: read it, the Journal and the latest review round to learn why, and write
   the new Plan in full, starting with `Re-planned <date>: <why>`. If it exists otherwise, an
   earlier plan run stopped before handing on: continue at step 5 with the passes its
   `## Plan review` section records.

## 2. Learn, read-only

Read the code and documents the Brief names, the conventions docs, and the existing patterns
the work should follow. Read from the repo's main checkout; don't change it. Research only what
changes a ruling.

## 3. Size and run mode

Judge the size from the requirements and the code they touch, and set `Size` and `Run` by the
size table (ARTEFACTS, Plan).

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
5. Write the draft to `plan.md`. `status` stays `plan` until the review is done.

## 5. Review the Plan

Every Plan is reviewed, whatever its size, and never by this session: it wrote the Plan, so it
can't judge it with a clean context.

1. **Spawn one reviewer** with a fresh context: the `reviewer` agent, or the `default` agent on
   the deep tier if the task tool doesn't list it (`archie-worker-deep` on Kiro). Prompt:

   ```
   You are an independent plan reviewer. Read <absolute path to references/PLAN-REVIEW.md>
   and follow it. Pass: <1 | 2>. ARTEFACTS: <absolute path to ARTEFACTS.md>.
   Brief: <absolute path to brief.md>. Plan: <absolute path to plan.md>.
   Repo: <workspace, read-only, or "none">.
   Report findings only: don't edit, stage, commit, push or send messages. Return only the
   reference's output format.
   ```

   If this session can't spawn subagents, don't review the Plan yourself. Leave `status: plan`,
   set `status_reason: plan review pending: needs a session that can spawn subagents`, and
   stop, telling the user to say `run plan on <slug>` in such a session.
2. **Resolve every finding.** Treat each as a claim: read the Plan, Brief or code it cites.
   - Agree: fix the Plan, whatever the severity.
   - Disagree, because the reviewer is wrong or missed context: reject it with the reason.
   - It needs a decision that changes the outcome, or exposes a gap in the Brief: it blocks
     the work for refine, with the finding as `status_reason`. Don't guess.
3. **Record** the pass in a `## Plan review` section at the end of `plan.md`: the counts by
   severity, what was fixed, each rejection with its reason, and any finding that blocks. Then
   block if one does.
4. **Second pass** only if you fixed a ❌, with `Pass: 2`, resolved and recorded the same way.
   Stop after two passes. Move an open ⚠️ or ℹ️ into the Plan's Risks; an open ❌ blocks the
   work, because implement must not start from a Plan with a known gap.

## 6. Hand on

Set `status: implement` and `status_reason: ''` in `item.md`, then follow
ARTEFACTS, Status: with `Run: combined`, continue with the `implement` skill in this session;
with `staged`, stop and tell the user to say `run implement on <slug>`.

---

# Review-only mode

For "review the plan for <slug>", or a plan file the user names: spawn the reviewer as in step
5, with the work's `brief.md` (or `Brief: none` for a plan file outside the work skills), and
give the user its findings as they are. Change nothing: no edits, no status. The user decides
what to do, for example a re-plan.

---

# Example

The `ls-json` Brief has three requirements. plan reads `cli/ls.py`, `cli/output.py` and
`tests/test_cli_ps.py`, and sizes the work small: one command, one existing output helper.
Ruling D1: reuse `output.emit_json` — `ps` already uses it, so the schemas can't drift — a
second JSON path to maintain if wrong. M1 covers R1 to R3: `--json` in `cli/ls.py`, tests in
`tests/test_cli_ls.py` through the CLI runner, Verify `scripts/dev test tests/test_cli_ls.py`
passes. The reviewer finds that R3's error path has no Verify (❌) and that `output.emit_json`
lives in `cli/output.py`, not `cli/format.py` as M1 says (⚠️). plan fixes both, records them,
and runs a second pass for the ❌, which finds nothing. It writes `Run: combined`, sets
`status: implement` and continues.
