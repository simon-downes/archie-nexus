---
name: work
description: >
  Take a piece of work from request to delivered result by running the independent stage
  skills (refine, plan, implement, review, then raise-pr for code) and keeping their outputs
  in the brain: the pipeline that ties them together, and the trial replacement for
  build-it. Use when asked to "work on <request>", "work on FOO-123", "work on the next issue
  in this epic", "use the work skills", "continue <slug>", "resolve <slug>", "cancel <slug>"
  or "what work is in flight". Not for "build it" or "build this end to end" (build-it is
  still the primary workflow), running one stage on its own (use that skill), trivial
  changes (just make them), or questions with a quick answer.
---

# Purpose

work is the pipeline. The stage skills each take inputs and write one temp file, and know
nothing about each other. work decides which stage runs, gives it its inputs from the brain,
stores its output, sets the status, enforces the fix-round limit, delivers approved work, and
writes the Result. Until roadmap item 2's orchestrator exists, the user stands in for it in
staged runs by saying `continue <slug>` in a new session.

# When to Use

- The user hands over work to finish: a prompt, a tracker issue or an epic.
- Work in the brain is to be continued, resolved, cancelled or listed.

# When Not to Use

- "Build it": build-it stays the primary workflow while the work skills are on trial.
- One stage on its own ("write a brief", "plan this brief", "review this PR", "raise a PR"):
  use that skill directly.
- A trivial, fully specified change, or a question: just do it, or answer it.

---

# Workflow

Read `references/ARTEFACTS.md` first: the brain layout, `item.md`, statuses, how to store each
output, run mode, fix rounds, kinds of work and the Result.

## 1. Start new work

1. **Trivial?** One obvious change with nothing to decide: do it, with no artefacts.
2. **Source.** A prompt has none. For an issue, the source is `jira:FOO-123` or
   `github:org/repo#12`. For an epic, search its issues for ones the tracker says aren't done,
   blocked or assigned to someone else, pick the one that fits best, and confirm it with the
   user.
3. **Existing work.** If an active `item.md` has the same source, or a matching title, continue
   that instead (step 3).
4. **Create** the work directory with `item.md` (`status: refine`, the request verbatim as the
   body, `source` and `workspace` when they apply), then run the stages (step 2).

## 2. Run the stages

Run the stage that `status` names, then the next, until the work is done, blocked, pending, or
ends a staged session. Every stage is run the same way:

1. **Prepare and invoke** the stage skill with the inputs in the table.
2. **Store** its output when it ends with `Output: <path>` (ARTEFACTS, Storing stage outputs),
   then delete the temp file.
3. **Set the status.** If the output says `Outcome: blocked: ...needs a session that can spawn
   subagents`, keep the status and set `status_reason: <stage> pending: ...`. If it says
   `Outcome: blocked: <why>`, set `status: blocked` with that reason and tell the user to say
   `resolve <slug>`. Otherwise set the next status from the table.
4. **Go on or stop.** With `run: staged`, stop after each stage and tell the user to say
   `continue <slug>` in a new session. With `run: combined` (or before `run` is set), go on.

| Stage | Prepare | Inputs | Next status |
|---|---|---|---|
| refine | | the request, `source`, `workspace` | `plan` |
| plan | | `brief.md`, `workspace`; for a re-plan, `plan.md` and the `resolved:` entry | set `run` (ARTEFACTS, Run mode), then `implement` |
| implement | code: `scripts/worktree.py start --repo <workspace> --slug <slug>` the first time, else `resume --branch work/<slug>` | `plan.md`, the worktree, `brief.md`, `journal.md`; in a fix round, the latest round of `review.md` or the CI failure; after a resolve, the `resolved:` entry | `review` |
| review | code: `worktree.py resume` for the worktree and `base_sha` | the change (code, round 1: `<base_sha>..HEAD` in the worktree; later rounds: the last round's head `..HEAD`; other kinds: the outputs the Journal names, or `issues.md`), `brief.md`, `plan.md`, `journal.md`, `review.md`, the round number | see Verdicts |

After `worktree.py start`: if `uncommitted` lists changes to the files the work is about, ask
the user whether to commit them first. If `initial_commit` is non-empty, check those files for
secrets and generated files. On exit 1 from either script, act on its `error`; don't redo its
work by hand.

**Verdicts.** `approved`: set `status_reason: delivering` and deliver (step 4).
`changes requested`: if fewer than two fix rounds are spent (ARTEFACTS, Fix rounds), set
`status: implement` with `status_reason: fix round <k>: <n> findings`; otherwise apply the
limit (ARTEFACTS, Fix rounds).

## 3. Continue, resolve or cancel

- **`continue <slug>`:** find `item.md` and run from its status (step 2). `status_reason:
  delivering` resumes delivery (step 4). A `pending` reason needs a session that can spawn
  subagents: if this one can't, say so and stop. `blocked` goes to resolve. `done` or
  `cancelled`: report the Result.
- **`resolve <slug>`** (blocked work): run refine with `brief.md` and the problem (the
  `status_reason`, the latest round, the end of the Journal). Store the revised Brief and write
  a Journal `decision` entry `resolved: <its Resolution, in one line>`. Then set the stage the
  Resolution calls for, with `status_reason: resolved: <one line>`, and tell the user: `plan`
  when requirements or scope changed or the Plan is at fault, `implement` when a finding is to
  be fixed or accepted, `review` when only the review must run again. Run the stages (step 2).
- **`cancel <slug>`:** say what exists (the branch, a worktree, an open PR, tracker writes). If a
  worktree exists, remove it with `scripts/worktree.py remove`, passing the setup leftovers the
  Journal records with `--leftover`. Keep the branch. Ask before closing a PR or an issue.
  Write the Result as cancelled and set `status: cancelled`.

## 4. Deliver

By the Plan's `Kind` (ARTEFACTS, Kinds of work):

- **Code or infra:**
  1. Run the `raise-pr` skill on the worktree, giving it `brief.md`, `journal.md` (its record
     of the checks), the approving round and `plan.md` as context. Store its output as a
     Journal `done` entry. On `error`, block the work. On `no remote` or `no change`, skip CI.
  2. Wait for CI: `python3 <skill-dir>/../raise-pr/scripts/pr.py ci --worktree <wt> --url
     <url>`, with a shell timeout over 21 minutes. On `failed` because of this change, write a
     Journal `problem` entry starting `CI:`, then set `status: implement` with
     `status_reason: CI: <check> failed` if fewer than two fix rounds are spent, or block the
     work; keep the worktree and stop delivery here. Record `passed`, `none`, `still
     running` (`timeout`), a failure outside the change, or `unknown` (exit 1) for the Result.
  3. Remove the worktree with `scripts/worktree.py remove`, passing the setup leftovers. If it
     refuses, keep it and say why in the Result.
- **Decompose:** create each issue in `issues.md` in the tracker with its links, re-reading
  each.
- **Research or ops:** nothing left to deliver.

Then write `result.md` (ARTEFACTS, Result), set `status: done`, and report (step 5).

## 5. Report

```
Delivered: <the PR, document or issues, with links>
CI: <passed | none | still running | unknown | the failing check>   (code only)
Risk: <level>: <reason, from the approving round>
Not verified: <what and why, or "nothing">
Follow-ups: <items, or "none">
```

---

# List mode: "what work is in flight"

Glob `projects/*/work/*/item.md` in the brain and read each frontmatter. Show the ones that
aren't `done` or `cancelled`, blocked first, one line each: slug, title, status, and
`status_reason` when set. Change nothing.

---

# Example

"Work on FOO-123." work finds no active work for `jira:FOO-123`, creates
`projects/archie/work/foo-123-export-csv/item.md` and runs refine, which reads the issue, asks
two questions and returns a Brief. work stores it as `brief.md` and runs plan, which returns a
reviewed, standard-size Plan. work stores it, sets `run: staged` and `status: implement`, and
tells the user to say `continue foo-123-export-csv` in a new session. There, work starts the
worktree and runs implement, stores its Journal, and stops at `review`. In the next session,
review returns `changes requested` (1 ⚠️); work sets `fix round 1`. After the fix, round 2 is
`approved`: work runs raise-pr, waits for CI (passed), removes the worktree, writes the Result
and reports the PR.
