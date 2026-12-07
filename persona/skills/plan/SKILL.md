---
name: plan
description: >
  Turn a Brief into a reviewed Plan (size, rulings and steps that each have an exact Verify)
  without asking the user anything. A fresh-context subagent reviews every Plan before it is
  returned. Takes a Brief (and optionally the repo, or a previous Plan to re-plan) and writes
  the Plan to a temp file for the caller. Use when asked to "plan this brief", "write a plan
  for <brief>", "re-plan this" or "review this plan". Not for requests with no Brief (use
  refine), a roadmap document (write it where the project keeps its roadmap), or reviewing
  code (use review).
---

# Purpose

plan reads a Brief and the code, and writes a Plan an implementor can follow without choosing
between materially different approaches. A reviewer subagent with a clean context checks every
Plan against the Brief and the code before plan returns it, so nothing is built from a plan
that doesn't hold up. plan never asks: a question that changes the outcome makes the Plan
blocked, and the caller takes it back to the user. It knows nothing about what happens to the
Plan next.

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
  (`mktemp /tmp/plan-XXXXXX.md`). Your reply ends with `Output: <path>`. Write nothing else:
  the caller decides what to do with the file.

The reviewer follows `references/PLAN-REVIEW.md`.

---

# Workflow

## 1. Read and learn

Read the Brief and `references/PLAN-FORMAT.md`. Read the code and documents the Brief names, the
conventions docs, and the existing patterns the work should follow, read-only. Research only
what changes a ruling. For a re-plan, read the previous Plan and the reason, and write the new
Plan in full, starting with `Re-planned <date>: <why>`.

## 2. Size

Judge the size from the requirements and the code they touch (PLAN-FORMAT, Size). If large work
splits into deliverables that could each ship alone, and the Brief doesn't already make it a
decomposition, return it blocked (`Outcome: blocked: large: decompose into tracker issues?`)
with the Plan so far: the change of outcome is the user's to agree.

## 3. Rule and step

1. State the kind (PLAN-FORMAT, Kind) and the Approach.
2. Write a ruling for every choice between materially different approaches, as
   `what — why — cost if wrong`.
3. Write the steps by the rules in PLAN-FORMAT: vertical slices, M1 the tracer bullet, each
   step covering requirements and carrying an exact Verify, and only M1 in detail.
4. **Never ask, never guess the outcome.** Sort each open question:
   - It changes the outcome (what is delivered, user-visible behaviour, scope, an irreversible
     action the Brief doesn't authorise): the Plan is blocked. List the questions in the
     `Outcome:` line.
   - It is an implementation choice: make a ruling.

   A decomposition Brief's Open decisions are not questions for this Plan: each becomes a
   decision issue among the steps' deliverables.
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
   `Outcome: blocked: plan review needs a session that can spawn subagents`.
2. **Resolve every finding.** Treat each as a claim: read the Plan, Brief or code it cites.
   - Agree: fix the Plan, whatever the severity.
   - Disagree, because the reviewer is wrong or missed context: reject it with the reason.
   - It needs a decision that changes the outcome, or exposes a gap in the Brief: the Plan is
     blocked, with the finding in the `Outcome:` line. Don't guess.
3. **Record** the pass in the Plan's `## Plan review` section: the counts by severity, what was
   fixed, each rejection with its reason, and any finding that blocks.
4. **Second pass** only if you fixed a ❌, with `Pass: 2`, resolved and recorded the same
   way. Stop after two passes. Move an open ⚠️ or ℹ️ into the Plan's Risks. An open ❌ makes
   the Plan blocked, because nothing should be built from a Plan with a known gap.

## 5. Return

Set the `Outcome:` line, and end your reply with `Output: <path>`.

---

# Review-only mode

For "review this plan" with an existing Plan: spawn the reviewer as in step 4, with the Brief
if there is one (or `Brief: none`), and give the user its findings as they are. Change nothing
and write no output file. The user decides what to do, for example a re-plan.

---

# Example

The `ls-json` Brief has three requirements. plan reads `cli/ls.py`, `cli/output.py` and
`tests/test_cli_ps.py`, and sizes the work small: one command, one existing output helper.
Ruling D1: reuse `output.emit_json` — `ps` already uses it, so the schemas can't drift — a
second JSON path to maintain if wrong. M1 covers R1 to R3: `--json` in `cli/ls.py`, tests in
`tests/test_cli_ls.py` through the CLI runner, Verify `scripts/dev test tests/test_cli_ls.py`
passes. The reviewer finds that R3's error path has no Verify (❌) and that `output.emit_json`
lives in `cli/output.py`, not `cli/format.py` as M1 says (⚠️). plan fixes both, records them,
and runs a second pass for the ❌, which finds nothing. It returns `Outcome: complete` and
`Output: /tmp/plan-Q7v2mw.md`.
