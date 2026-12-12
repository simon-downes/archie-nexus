---
name: plan
description: >
  Turn a task's Brief into a reviewed, living Plan in the task's `plan.md` working file:
  rulings, milestones that each have an exact Verify and an Outcome, Delivery, Deviations, and a
  section per issue when the task has several. A fresh-context subagent reviews every Plan
  before work starts. Loaded by the build and task skills once a task is in progress; use
  directly for "plan T-42" or "re-plan this task". Not for a request with no task or Brief
  (use refine), or reviewing finished work (use review).
---

# Purpose

plan reads the Brief and what the work touches, and writes a Plan an implementer can follow
without choosing between materially different approaches. The Plan is the task's memory: it
is written before the work, kept true during it, and describes what was done at the end. A
reviewer with a clean context checks it against the Brief and the code before any work starts.

# Where the Plan lives

The Plan is the task's `plan.md` working file, at the path `tasks.start` returned in `files`
(`/tmp/archie-tasks/T-<id>/plan.md`). Edit it there with the file tools. Never write a plan
into a repo, the brain or a tracker. Store it with `tasks.save(id, "plan")`:

- after writing the draft;
- after the plan review;
- after each milestone (the caller does this when it fills a milestone's Outcome).

The Brief is the `brief.md` working file beside it.

---

# Workflow

## 1. Read and learn

Read the Brief and `<skill-dir>/references/PLAN-FORMAT.md`. The Brief's Ask and Context are
established: don't reopen its sources or repeat its searches. Read the code and documents it
points to, the conventions docs and the existing patterns the work should follow, read-only,
going deeper only where a ruling needs it. For code, the caller has already created the
worktree and run the baseline: put both in the Plan's Work and Baseline sections.

To re-plan, read the current Plan and why it must change, and rewrite it in full starting
with `Re-planned <date>: <why>`. Keep each earlier milestone that still fits, name unchanged,
so work already done on it still counts.

## 2. Size

Judge the size from the Brief and what it touches (PLAN-FORMAT, Size). Large work stays one
Plan with more milestones.

## 3. Rule and sequence

1. State the Approach.
2. Map the decisions breadth first (scope, behaviour, interfaces, data, failure handling,
   tests, where the code lives), then resolve each depth first. Write a ruling for every choice
   between materially different approaches, as `name: what — why — cost if wrong`. A choice
   that needs evidence the work will produce is a decision point in a milestone instead.
3. Write the milestones by the rules in PLAN-FORMAT, each covering Done when items, naming its
   output and carrying an exact Verify, and only the first in detail. Then the Delivery.
4. With several issues, give each its own section, in the order the Brief's Decisions set,
   naming its branch, its PR base (stacked or the base branch) and its milestones.
5. **Never guess the outcome.** Sort each open question:
   - It changes the outcome (what is delivered, behaviour the operator would notice, scope, a
     must-have, an irreversible action the Brief doesn't imply): ask the operator, one
     question with your recommendation first, using the `question` tool. Add the answer to
     the Brief's Decisions in `brief.md` and run `tasks.save(id, "brief")`.
   - It is an implementation choice: make a ruling.
   - A must-have looks unreachable: follow the Brief's Fallback line if it has one; otherwise
     it changes the outcome, so ask.
6. Write the draft to `plan.md` and run `tasks.save(id, "plan")`.

## 4. Review the Plan

Every Plan is reviewed, whatever its size, and never by this session: it wrote the Plan, so it
can't judge it with a clean context.

1. **Spawn one reviewer**: the `default` agent on the deep tier (`archie-worker-deep` on
   Kiro). Prompt:

   ```
   You are an independent plan reviewer. Read <skill-dir>/references/PLAN-REVIEW.md and
   follow it. Pass: <1 | 2>. Format: <skill-dir>/references/PLAN-FORMAT.md.
   Brief: /tmp/archie-tasks/T-<id>/brief.md. Plan: /tmp/archie-tasks/T-<id>/plan.md.
   Repo: <worktree path, read-only, or "none">.
   Report findings only: don't edit, stage, commit, push or send messages. Return only the
   reference's output format.
   ```

   Use absolute paths. If this session can't spawn subagents, don't review the Plan yourself:
   tell the operator the plan review couldn't run and ask whether to go ahead without it.
2. **Resolve every finding.** Treat each as a claim: read the Plan, Brief or code it cites.
   - Agree: fix the Plan, whatever the severity.
   - Disagree, because the reviewer is wrong or missed context: reject it with the reason.
   - It needs a decision that changes the outcome, or exposes a gap in the Brief: ask the
     operator as in step 3, then fix the Brief and the Plan.
3. **Record** the pass in the Plan's Plan review section: counts by severity, what was fixed,
   and each rejection with its reason.
4. **Second pass** only if you fixed a ❌, with `Pass: 2`, resolved and recorded the same way.
   Stop after two passes; move anything still open into Risks.
5. Run `tasks.save(id, "plan")`.

## 5. Keep it living

From here the caller works from the Plan and keeps it true:

- Tick a milestone (`### [x] <name>`) only when its Verify passed, and fill its Outcome with
  the evidence: the commands run and their results, the commit, anything left out.
- When reality disagrees with the Plan, change the Plan, approach included; no approval is
  needed. Add a Deviations entry when the change alters scope, behaviour or a ruling.
- Run `tasks.save(id, "plan")` after each milestone.

---

# Example

T-42's Brief is done when `json output` and `hidden entries` hold, in an open PR. plan reads
`cli/ls.py`, `cli/output.py` and `tests/test_cli_ps.py` in the worktree and sizes the work
small. Ruling `reuse emit_json`: `ps` already uses it, so the schemas can't drift; a second JSON
path to maintain if wrong. The one milestone, "ls --json", covers both items, with Verify
`scripts/dev test tests/test_cli_ls.py` passes. The reviewer finds that errors have no defined
output (❌) and a wrong path for `emit_json` (⚠️). plan rules that errors follow the CLI's
convention, fixes the path, records both, runs a clean second pass and saves the Plan.
