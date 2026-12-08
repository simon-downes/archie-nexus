---
name: plan
description: >
  Turn a Brief into a reviewed Plan (size, rulings, steps that each have an exact Verify, and how
  each deliverable is delivered) without asking the user anything. A fresh-context subagent
  reviews every Plan before it is returned. Takes a Brief (and optionally the repo, or a
  previous Plan to re-plan) and writes the Plan to a temp file for the caller. Use when asked to
  "plan this brief", "write a plan for <brief>", "re-plan this" or "review this plan". Not for
  requests with no Brief (use refine), a roadmap document (write it where the project keeps its
  roadmap), or reviewing code (use review).
---

# Purpose

plan reads a Brief and what the work touches, and writes a Plan an implementor can follow
without choosing between materially different approaches. A reviewer subagent with a clean
context checks every Plan against the Brief and the code before plan returns it, so nothing is
built from a plan that doesn't hold up. plan never asks: a question that changes the outcome
makes the Plan blocked, and the caller takes it back to the user. It knows nothing about what
happens to the Plan next.

# When to Use

- A Brief exists and needs a Plan.
- A Plan needs redoing because of a problem found later (a re-plan).
- Someone wants an existing Plan reviewed: Review-only mode below.

# When Not to Use

- There is no Brief: use refine.
- A roadmap or a project overview as a document: write it where the project keeps its roadmap
  (a brain note, a tracker epic, a Notion page). Breaking a project into issues is a
  decomposition, which does get a Plan.
- Checking a change: use review.

---

# Inputs and output

- **Inputs:** a Brief (a path); optionally the repo to read, read-only; to re-plan, the previous
  Plan and why it must change.
- **Output:** the Plan, in the format in `references/PLAN-FORMAT.md`, written to a new temp file
  (`mktemp /tmp/plan-XXXXXX.md`). Your reply ends with `Output: <path>`; write no other files.

The reviewer follows `references/PLAN-REVIEW.md`.

---

# Workflow

## 1. Read and learn

Read the Brief and `references/PLAN-FORMAT.md`. The Brief's Ask and Context are established:
don't reopen its source or repeat its searches. Read the code and documents the Brief points to,
the conventions docs, and the existing patterns the work should follow, read-only, going deeper
only where a ruling needs it. For a re-plan, read the previous Plan and the reason, and write
the new Plan in full, starting with `Re-planned <date>: <why>`. Keep each earlier step that
still fits the Brief and the new approach, with its name unchanged, so work already done on it
still counts.

## 2. Size

Judge the size from the Brief and what it touches (PLAN-FORMAT, Size). Large work stays one
Plan with more steps; only the Brief makes work a decomposition into tracker issues.

## 3. Rule and step

1. State the Approach.
2. Write a ruling for every choice between materially different approaches, as
   `name: what — why — cost if wrong`. A choice that needs evidence the work will produce is a
   decision point in a step instead (PLAN-FORMAT, Rules).
3. Write the steps by the rules in PLAN-FORMAT, each covering Done when items, naming its
   output and carrying an exact Verify, and only the first in detail. Then the Delivery: where
   each deliverable goes and in what state, from the Brief's Outcome.
4. **Never ask, never guess the outcome.** Sort each open question:
   - It changes the outcome (what is delivered, user-visible behaviour, scope, a must-have, an
     irreversible action the Brief's outcome and scope don't imply): the Plan is blocked. List
     the questions in the `Status:` line.
   - It is an implementation choice: make a ruling.
   - A must-have looks unreachable: follow the Brief's fallback line if it has one; otherwise
     it changes the outcome. A preference may be traded off, with a ruling that says so.

   A decomposition Brief's Open decisions are not questions for this Plan: each becomes a
   decision issue among the deliverables.
5. Write the draft to the output file.

## 4. Review the Plan

Every Plan is reviewed, whatever its size, and never by this session: it wrote the Plan, so it
can't judge it with a clean context.

1. **Spawn one reviewer** with a fresh context: the `reviewer` agent, or the `default` agent on
   the deep tier if the task tool doesn't list it (`archie-worker-deep` on Kiro). Prompt:

   ```
   You are an independent plan reviewer. Read <absolute path to references/PLAN-REVIEW.md>
   and follow it. Pass: <1 | 2>. Format: <absolute path to references/PLAN-FORMAT.md>.
   Brief: <absolute path>. Plan: <absolute path to the draft>.
   Repo: <path, read-only, or "none">.
   Report findings only: don't edit, stage, commit, push or send messages. Return only the
   reference's output format.
   ```

   If this session can't spawn subagents, don't review the Plan yourself. Return it with
   `Status: blocked: plan review needs a session that can spawn subagents`.
2. **Resolve every finding.** Treat each as a claim: read the Plan, Brief or code it cites.
   - Agree: fix the Plan, whatever the severity.
   - Disagree, because the reviewer is wrong or missed context: reject it with the reason.
   - It needs a decision that changes the outcome, or exposes a gap in the Brief: the Plan is
     blocked, with the finding in the `Status:` line. Don't guess.
3. **Record** the pass in the Plan's `## Plan review` section: the counts by severity, what was
   fixed, each rejection with its reason, and any finding that blocks.
4. **Second pass** only if you fixed a ❌, with `Pass: 2`, resolved and recorded the same
   way. Stop after two passes. Move an open ⚠️ or ℹ️ into the Plan's Risks. An open ❌ makes
   the Plan blocked, because nothing should be built from a Plan with a known gap.

## 5. Return

Set the `Status:` line, and end your reply with `Output: <path>`.

---

# Review-only mode

For "review this plan" with an existing Plan: spawn the reviewer as in step 4, with the Brief
if there is one (or `Brief: none`), and give the user its findings as they are. Change nothing
and write no output file. The user decides what to do, for example a re-plan.

---

# Example

The `ls-json` Brief is done when "same fields as ps" and "hidden entries flagged" hold, in an
open PR. plan reads `cli/ls.py`, `cli/output.py` and `tests/test_cli_ps.py`, and sizes the
work small. Ruling "reuse emit_json": `ps` already uses it, so the schemas can't drift; a
second JSON path to maintain if wrong. The one step, "ls --json", covers both items: `--json`
in `cli/ls.py`, tests in `tests/test_cli_ls.py` through the CLI runner, Verify `scripts/dev
test tests/test_cli_ls.py` passes. Delivery: a PR for review. The reviewer finds that errors
have no defined output (❌) and that `emit_json` lives in `cli/output.py`, not `cli/format.py`
as the step says (⚠️). plan rules that errors follow the CLI's convention, fixes the path,
records both, and runs a second pass for the ❌, which finds nothing. It returns `Status:
complete` and `Output: /tmp/plan-Q7v2mw.md`.
