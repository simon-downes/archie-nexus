---
name: review
description: >
  Review a change, or other delivered work, through fresh-context reviewers and write one
  Review round (findings, a verdict and a risk rating) to a temp file for the caller. Takes
  the change and what it should achieve (a Brief, or the request or PR description), and
  optionally the Plan, the Journal and earlier rounds. Use when asked to "review this PR",
  "review this branch", "review this against the brief" or "is this ready to merge". Not for fixing findings (use implement), checking a plan
  (use plan), or a quick read of one function (just read it).
---

# Purpose

review judges work against what it should achieve, not only against a Plan, because the plan
can be wrong. It never reviews in-session: fresh-context reviewers, one per lens, do the
reviewing, and this session writes their findings up as one round with a verdict. It knows
nothing about what happens to the round next.

# When to Use

- A change or other output is ready for review, with or without a Brief and Plan.
- A fix needs re-reviewing in a later round.

# When Not to Use

- Findings need fixing: implement.
- A plan needs checking: plan has every Plan reviewed.

---

# Inputs and output

- **Inputs:** the change: a range `<base>..<head>` in a checkout, a branch, or a PR. For work
  that isn't code, the outputs to review (a document, the writes and their sources, a draft
  issue set). What it should achieve: a Brief (a path), or the request or the PR description
  (`gh pr view`). Optionally the Plan, the Journal, earlier rounds, and the round number.
- **Output:** one Review round in the format below, written to a new temp file
  (`mktemp /tmp/review-XXXXXX.md`). Your reply ends with `Output: <path>`. Write nothing else
  and post nothing to a PR: the caller decides what to do with the file.

The reviewers follow `references/LENSES.md`.

---

# Workflow

## 1. Scope and lenses

1. **Scope.** The range or outputs you were given. For a PR, review the head read-only
   (`gh pr diff`, or a worktree at the PR head that you remove afterwards). In a later round,
   the scope is the commits since the previous round's head, plus the earlier findings and
   their resolutions in the Journal.
2. **Lenses.** `general` always. Add `risk` when the change touches external input, auth,
   secrets, shell or SQL construction, a public interface with consumers (CLI flags, output
   formats, library APIs, config keys), or code that runs per request or per item in a loop.
   In a later round, add `risk` only if it raised findings in the round before or the new
   commits hit one of its triggers.

## 2. Run the reviewers

Spawn one reviewer per lens, in parallel: the `reviewer` agent, or the `default` agent on the
deep tier if the task tool doesn't list it (`archie-worker-deep` on Kiro). Prompt:

```
You are an independent reviewer. Read <absolute path to references/LENSES.md> and follow it.
Lens: <general | risk>. Scope: <base>..<head> in <checkout>, or <the outputs' paths>.
Intended outcome: <Brief path, or the request or PR description>.
Also: <absolute paths to the Plan, Journal and earlier rounds you were given, or "none">.
Report findings only: don't edit, stage, commit, push or send messages. Return only the
reference's output format.
```

If this session can't spawn subagents, don't review the work yourself. Return a round with
`Outcome: blocked: review needs a session that can spawn subagents`.

## 3. Write the round

1. Number the findings `R<N>-1`, `R<N>-2`, ... (N is the round number, 1 if none was given),
   merging duplicates across lenses and keeping each reviewer's evidence. Don't drop or soften
   a finding: weighing it is the fixer's job.
2. Set the verdict: `changes requested` when the round has any ❌, ⚠️ or ℹ️, otherwise
   `approved`. ❓ alone never requests changes.
3. Rate the risk by the worst failure the change can still cause.
4. Write the round to the output file, give the user the verdict and the counts in a sentence,
   and end with `Output: <path>`.

---

# Round format

```markdown
Outcome: complete | blocked: <why>

## Round <N>: approved | changes requested · <YYYY-MM-DD HH:MM>

Scope: <base sha>..<head sha>, or the outputs · Lenses: general, risk
Risk: <low | medium | high | severe>: <the worst failure the change can still cause, and what limits it>

- R1-1 ❌ `path/to/file.py:42`: <finding, quoting the code>
  Trigger: <...> · Impact: <...> · Evidence: <...>
- R1-2 ℹ️ `path/to/file.py:80`: <finding> — <why it matters>
- R1-3 ❓ `Plan M2`: <intent the reviewer couldn't determine>
```

With no findings, the round says `No findings.` and one sentence on what the reviewers checked.

- Severities: ❌ incorrect, unsafe, or violates a requirement; ⚠️ a concrete defect; ℹ️ a smaller
  in-scope improvement (duplicated logic that can drift, dead code, a stale doc); ❓ unclear intent.
- Risk: **low** (narrow, no credible failure path that matters, easy to notice and revert),
  **medium** (a reachable failure with limited impact; the default for ordinary code), **high**
  (a credible failure on a critical path, with sensitive data, or affecting many users),
  **severe** (a reachable path to an outage, data loss or a security exposure).

---

# Example

"Review this branch against the brief." review takes `main..HEAD` and the Brief, and runs only
the `general` lens, since nothing hits a `risk` trigger. The reviewer finds that R3's "errors go
to stderr" has no test (⚠️) and a stale docstring in `cli/ls.py` (ℹ️). review writes
`## Round 1: changes requested` with R1-1 and R1-2 and `Risk: low: one new flag; existing
output is unchanged`, tells the user "changes requested: 1 ⚠️, 1 ℹ️", and ends with
`Output: /tmp/review-Tq3nZ1.md`.
