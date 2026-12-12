---
name: review
description: >
  Review a task's prepared work (a change in a worktree, a document draft, a set of actions)
  against its Brief through fresh-context reviewer subagents, resolve every finding, and record
  each round and its resolutions in the task's `review.md`, with at most two fix rounds before
  asking the operator. Loaded by the build, research-task and task skills; use directly for
  "review T-42". Not for checking a plan (plan reviews its own), or a quick read of one
  function (just read it).
---

# Purpose

review judges the work against what it should achieve, the Brief, not only against the Plan,
because the Plan can be wrong. This session never reviews its own work: fresh-context
reviewers, one per lens, do the reviewing. This session weighs their findings, fixes what it
agrees with, and keeps the record.

# Inputs

- The task id and its working files: `brief.md`, `plan.md` and `review.md` under
  `/tmp/archie-tasks/T-<id>/`.
- The scope: `<base sha>..HEAD` in the worktree for code; the draft and its sources for a
  document; the targets for actions (reviewed after they are applied).

The reviewers follow `<skill-dir>/references/LENSES.md`.

---

# Workflow

## 1. Lenses

`general` always. Add `risk` when the work touches external input, auth, secrets, shell or SQL
construction, a public interface with consumers (CLI flags, output formats, library APIs,
config keys), or code that runs per request or per item in a loop; or when it makes external
writes (sends, posts, deletes or changes shared records). Otherwise record why `risk` was
skipped. In a later round, add `risk` only if it raised findings before or the new work hits
one of its triggers.

## 2. Run the reviewers

Spawn one reviewer per lens, in parallel: the `default` agent on the deep tier
(`archie-worker-deep` on Kiro). The reviewer sees nothing of this session. Prompt, with
absolute paths:

```
You are an independent reviewer. Read <skill-dir>/references/LENSES.md and follow it.
Lens: <general | risk>. Scope: <base sha>..HEAD in <worktree>, and/or <the outputs' paths>.
Brief: /tmp/archie-tasks/T-<id>/brief.md.
Plan: /tmp/archie-tasks/T-<id>/plan.md, or "none" (research-task has no Plan).
Earlier rounds: /tmp/archie-tasks/T-<id>/review.md, or "none".
Report findings only: don't edit, stage, commit, push or send messages. Return only the
reference's output format.
```

If this session can't spawn subagents, don't review the work yourself: tell the operator the
review couldn't run and ask how to go on.

## 3. Resolve the findings

Treat each finding as a claim: read the cited code or output yourself. Agree only when the work
introduced the problem or made it materially worse and, for ❌ and ⚠️, its trigger is realistic
and reachable. Resolve every finding as one of:

- `Fixed: <commit or change>`: fix every finding you agree with, at any severity, when the fix
  stays in scope. ℹ️ counts: duplicated logic that can drift, dead code and stale docs are cheap
  now and costly later.
- `Declined: <evidence>`: the reviewer is wrong, missed context, or it is handled elsewhere.
- `Answered: <answer>`: for a ❓; fix the work if the answer shows a problem.
- `Follow-up`: you agree, but the fix is out of scope. It goes in the Result's Follow-ups.

Re-run the checks after fixing and commit (code), or update the draft (a document). For
actions, fix with corrective actions (remove a wrong label, post a correction) and read the
targets back.

## 4. Record the round

Append the round to `review.md` in the format below and run `tasks.save(id, "review")`.

The round requests changes when it has a ❌ or ⚠️ you didn't decline with evidence. Then run a
focused round on the fixes, with the lens that raised them. Stop after two fix rounds: if the
latest round still requests changes, give the operator the open findings with your
recommendation for each, and ask how to go on.

Rate the merge risk by the worst failure the work can still cause, not by the number of
findings:

- **low:** narrow, no credible failure path that matters, easy to notice and revert;
- **medium:** a reachable failure with limited impact; the default for ordinary code;
- **high:** a credible failure on a critical path, with sensitive data, or affecting many users;
- **severe:** a reachable path to an outage, data loss or a security exposure.

Record what was reviewed: the head sha, and each prepared output's `sha256sum`. Approval holds
only for that version; a change after it needs another round.

---

# Round format

```markdown
## Round <N>: approved | changes requested · <YYYY-MM-DD HH:MM>

Reviewed: <base sha>..<head sha>, and each output's path and sha256 · Lenses: general, risk
Risk: <low | medium | high | severe>: <the worst failure the work can still cause, and what limits it>

- ❌ **<short name>** `path/to/file.py:42`: <finding>
  Trigger: <...> · Impact: <...> · Evidence: <...>
  Resolution: Fixed: <commit> | Declined: <evidence> | Answered: <answer> | Follow-up
- ℹ️ **<short name>** `path/to/file.py:80`: <finding> — <why it matters>
  Resolution: <...>

Summary: <3 fixed, 1 declined, 1 follow-up>
```

Give each finding a short name, unique in the round, merging duplicates across lenses and
keeping each reviewer's evidence. Never number findings: the name is what a fix, a commit or a
PR quotes. With no findings, the round says `No findings.` and what the reviewers checked.

---

# Example

T-42's change touches a CLI flag, so review runs `general` and `risk`. `general` finds that
errors going to stderr have no test (⚠️) and a stale docstring (ℹ️); `risk` finds nothing.
Both are fixed in one commit. Round 1 is recorded as changes requested with `Summary: 2
fixed`, and saved. A focused `general` round on the fix commit finds nothing; round 2 is
approved with `Risk: low: one new flag; existing output is unchanged`, and saved.
