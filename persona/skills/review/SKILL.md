---
name: review
description: >
  Review a piece of work, or any change, through fresh-context reviewers and write a Review
  round; on approval, deliver the work. The fourth work-skill stage, after implement. Use
  when implement hands over, when asked to "run review on <slug>", or for an ad-hoc "review
  this PR", "review this branch", "is this ready to merge". Not for fixing findings (use
  implement), checking a plan before any work exists (plan checks itself), or a quick read of
  one function (just read it).
---

# Purpose

review judges the work against the Brief, not only the Plan, because the plan can be wrong. It
never reviews its own work: fresh-context reviewers, one per lens, do the reviewing, and this
session writes their findings up as one round with a verdict. Approved work is then delivered:
a PR through raise-pr, or the issues of a decomposition. Other work is already delivered by
implement.

# When to Use

- `status: review`, after implement's build or fix mode.
- An ad-hoc review of a PR, branch or diff, with or without work artefacts.

# When Not to Use

- Findings need fixing: implement.
- A plan to check before work starts: plan's self-check covers it.

---

# Workflow

First read `<skill-dir>/../work/references/ARTEFACTS.md` with `read`, unless it is already in
this session (the skill tool can't load it). It defines the Review format, the verdict and
fix-round rules, Result and the shared rules. The reviewers follow
`<skill-dir>/references/LENSES.md`.

## 1. Load and reconcile

1. Find the work (`projects/*/work/<slug>/`) and read `item.md`, `plan.md`, `journal.md` and
   `review.md`. If `status` isn't `review`, stop and tell the user which stage it is at.
2. Count the fix rounds so far (ARTEFACTS, Review).
3. **Reconcile.** Rounds are written whole, and `status` changes only after the round is
   appended, so compare the latest round's time with the Journal:
   - there is no round yet, or a `review round` entry or `resolved:` decision is newer than
     the latest round: this is round N, one more than the last;
   - otherwise, if the latest round is `approved`, delivery didn't finish: go to step 5 and
     deliver again (raise-pr updates an existing PR);
   - otherwise the latest round wasn't handed on: go to step 5 with it.

## 2. Scope and lenses

1. **Scope.** For code, run `python3 <skill-dir>/../work/scripts/worktree.py resume --repo
   <workspace> --branch work/<slug>` for the worktree and `base_sha`. Round 1 covers
   `<base_sha>...HEAD`. A later round covers the commits since the last round's head sha, plus
   the earlier findings and their resolutions. For other kinds, the scope is the output (the
   document, the writes, `issues.md`).
2. **Lenses.** `general` always. Add `risk` when the change touches external input, auth,
   secrets, shell or SQL construction, a public interface with consumers (CLI flags, output
   formats, library APIs, config keys), or code that runs per request or per item in a loop.
   Small work (the Plan's `Size`) gets `general` only unless one of these `risk` triggers
   applies. In a later round, add `risk` only if it raised findings in the round before or
   the new commits hit one of its triggers.

## 3. Run the reviewers

Spawn one reviewer per lens, in parallel: the `reviewer` agent, or the `default` agent on the
deep tier if the task tool doesn't list it (`archie-worker-deep` on Kiro). Prompt:

```
You are an independent reviewer. Read <absolute path to references/LENSES.md> and follow it.
Lens: <general | risk>. Scope: <base>..<head> in <worktree>, or <the output's paths>.
Artefacts: <absolute paths to brief.md, plan.md, journal.md, review.md>.
Report findings only: don't edit, stage, commit, push or send messages. Return only the
reference's output format.
```

If this session can't spawn subagents: when it didn't implement the work (a staged review
session), review each lens inline by LENSES.md and mark it in the Scope line, as
`Lenses: general (inline)`. When it did implement the work, block instead: a review of its own
work isn't independent.

## 4. Write the round

1. Head the round with its verdict and the current time, and number the findings `R<N>-1`,
   `R<N>-2`, ... in the ARTEFACTS Review format, merging
   duplicates across lenses and keeping each reviewer's evidence. Don't drop or soften a
   finding: weighing it is implement's job.
2. Set the verdict by the ARTEFACTS rules. When the round approves, add the `Risk:` line,
   rated by the worst failure the change can still cause.
3. Append the round to `review.md`.

## 5. Hand on, or deliver

- **Changes requested:** set `status: implement` and `status_reason: fix round <k>: <n>
  findings`. Then follow ARTEFACTS, Status: continue with `implement`, or stop and tell the
  user to say `run implement on <slug>`.
- **Blocked** (a ❌ remains after two fix rounds): block the work with the open findings as
  the reason.
- **Approved:** deliver now, in this session, whatever the Plan's `Run`:
  - code or infra: run the `raise-pr` skill, which writes Result and sets `done`;
  - decompose: create each issue in `issues.md` in the tracker with its links, re-read each,
    then write Result with the issue links and set `done`;
  - research and ops: write Result (what was delivered, with links, and the approving
    round's open findings as follow-ups) and set `done`.

---

# Ad-hoc mode: no work directory

For "review this PR" or a branch with no work artefacts, the request, or the PR description
(`gh pr view`), stands in for the Brief. Check the change out read-only (`gh pr diff`, or a
worktree at the PR head, removed afterwards), choose lenses as in step 2, run the reviewers,
and give the user the round in the Review format with a verdict. Write no artefacts and change
no status. Post nothing to the PR unless the user asks.

---

# Example

`ls-json` is small, so round 1 runs the `general` lens only on `<base>...HEAD`. The reviewer
finds that R3's "errors go to stderr" has no test (⚠️) and a stale docstring in `cli/ls.py`
(ℹ️). review writes `## Round 1: changes requested` with R1-1 and R1-2, and sets `status:
implement` with `fix round 1: 2 findings`. implement fixes both. Round 2 checks the two fix
commits, raises nothing, and approves with `Risk: low: one new flag; existing output is
unchanged`. review runs raise-pr.
