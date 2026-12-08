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
stores its output, sets the status, enforces the fix-round limit, delivers exactly what was
reviewed, and writes the Result. Until roadmap item 2's orchestrator exists, the user stands
in for it in staged runs by saying `continue <slug>` in a new session.

# When to Use

- The user hands over work to finish: a prompt, a tracker issue or an epic.
- Work in the brain is to be continued, resolved, cancelled or listed.

# When Not to Use

- "Build it": build-it stays the primary workflow while the work skills are on trial.
- One stage on its own ("write a brief", "plan this brief", "review this PR", "raise a PR"):
  use that skill directly.
- A question: answer it.

---

# Workflow

Read `references/ARTEFACTS.md` first: the brain layout, `item.md`, statuses, how to store each
output, run mode, fix rounds, deliverables and the Result.

## 1. Start new work

1. **Trivial?** Skip the pipeline only for work that is unambiguous, low risk, reversible and
   straightforward to verify, and say so. When in doubt, run it.
2. **Source.** A prompt has none. For an issue, the source is `jira:FOO-123` or
   `github:org/repo#12`. To break up an epic, the epic itself is the source. To work on the
   next issue in an epic, search its issues for ones that aren't done, aren't in progress,
   aren't assigned to anyone, and aren't blocked (every issue blocking them is done), pick the
   one that fits best, and confirm it with the user. When an issue tracks work that came from
   somewhere else (a Slack thread), the issue is `tracking` and the thread is `source`.
3. **Existing work.** If an active `item.md` has the same source or tracking issue, or a
   matching title, continue that instead (see Continue, resolve or cancel).
4. **Claim** the tracked issue (`tracking`, else `source`) before any other work: assign it to
   the current user (or move it to in progress where assigning isn't possible) and re-read it,
   so a parallel session skips it. If it is already assigned to someone else, ask before taking
   it. Assignment isn't an exclusive lock; it only makes a clash unlikely.
5. **Create** the work directory with `item.md` (ARTEFACTS, item.md), then run the stages.

## 2. Run the stages

Run the stage that `status` names, then the next, until the work is done, blocked, pending, or
ends a staged session. Run every stage the same way:

1. **Prepare** what the table says, then **invoke** the stage skill with exactly the inputs in
   the table, and wait for its `Output: <path>`.
2. **Read its Status** and act on it (ARTEFACTS, Storing stage outputs):
   - pending (`...needs a session that can spawn subagents`): store nothing, set
     `status_reason: <stage> pending: needs a session that can spawn subagents`, tell the user
     to say `continue <slug>` in such a session, and stop;
   - `complete: no change needed` (refine): store the Brief, write the Result with the evidence
     as what was delivered, set `status: done`, and report;
   - `blocked: plan not viable: <why>` (implement): store the output and write a Journal
     `problem` entry. If the Journal has no `re-plan` entry since the latest `resolved:` one,
     write a `decision` entry `re-plan: <why>`, set `status: plan` and `status_reason: re-plan:
     <why>`, and go on. Otherwise block it as below;
   - `blocked: <why>`: store the output, write a Journal `problem` entry with the reason, set
     `status: blocked` and `status_reason: <why>`, tell the user to say `resolve <slug>`, and
     stop;
   - otherwise: store the output, then set the next status from the table with
     `status_reason: ''` unless the table or Verdicts give one.
3. **Go on or stop.** With `run: staged`, stop after each stage and tell the user to say
   `continue <slug>` in a new session. With `run: combined`, or before `run` is set, go on.

| Stage | Prepare | Inputs | Next status |
|---|---|---|---|
| refine | | the request, `source`, `workspace` | `plan` |
| plan | | `brief.md`, `workspace`; for a re-plan, `plan.md` and the latest `resolved:` or `re-plan:` entry as the reason | set `run` (ARTEFACTS, Run mode), then `implement` |
| implement | code: `scripts/worktree.py start --repo <workspace> --slug <slug>` the first time, else `resume --repo <workspace> --branch work/<slug>` | `brief.md`; `plan.md`; the worktree (code), saying it was recreated if `resume` returned `"recreated": true`; `prepared/` for other outputs; `journal.md` if it exists; in a fix round, `review.md` naming the round to resolve, or the CI failure; after a resolve, that round and the `resolved:` decision | `review` |
| review | code: `worktree.py resume` for the worktree and `base_sha` | the change (code: round 1 `<base_sha>..HEAD` in the worktree, later rounds the last round's head `..HEAD`, empty when every finding was declined; other outputs: the files in `prepared/`); `brief.md`; `plan.md`; `journal.md`; `review.md` if it exists; the round number (rounds so far plus one) | see Verdicts |

After `worktree.py start`: if `uncommitted` lists changes to the files the work is about, ask
the user whether to commit them first. If `initial_commit` is non-empty, check those files for
secrets and generated files. On exit 1 from either script, act on its `error`; don't redo its
work by hand.

**Verdicts.** Count the fix rounds spent before storing the round (ARTEFACTS, Fix rounds).
`approved`: set `status_reason: delivering` and deliver (step 4). `changes requested`: with
budget left, set `status: implement` and `status_reason: fix round <k>: <n> findings`;
otherwise block the work with `fix rounds spent: <the open findings' names>`.

## 3. Continue, resolve or cancel

- **`continue <slug>`:** find `item.md` and run from its status (step 2). `status_reason:
  delivering...` resumes delivery (see Deliver). A `pending` reason needs a session that can
  spawn subagents: if this one can't, say so and stop. `blocked` goes to resolve. `done` or
  `cancelled`: report the Result.
- **`resolve <slug>`** (blocked work): for `decision awaiting confirmation`, set `status:
  review` and `status_reason: delivering`, and go back to the Decision delivery. Otherwise run
  refine with `brief.md` and the problem (the `status_reason`, the latest round, the end of the
  Journal). If the revised Brief comes back blocked (the work is no longer valid), keep the old
  Brief and ask whether to cancel. If it comes back `complete: no change needed`, end the work
  as step 2 says. Otherwise store it, write a Journal `decision` entry
  `resolved: <the new Resolution, in one line>`, and set the stage it calls for with
  `status_reason: resolved: <one line>`, telling the user which: `plan` when the outcome, Done
  when or scope changed or the Plan is at fault, `implement` when a finding is to be fixed or
  accepted, `review` when only the review must run again. Run the stages (step 2).
- **`cancel <slug>`:** say what exists (the branch, a worktree, an open PR, tracker writes,
  actions already applied). If a worktree exists, remove it with `scripts/worktree.py remove`,
  passing the setup leftovers the Journal records with `--leftover`. Keep the branch. Release
  the claim on the tracked issue (unassign it, or move it back out of in progress). Ask before
  closing a PR or an issue. Write the Result as cancelled and set `status: cancelled`.

## 4. Deliver

Deliver what the Plan's Delivery names, exactly as the approving round reviewed it (ARTEFACTS,
Deliverables).

- **Same version.** Before the first write, check the version against the round's `Reviewed:`
  line: the worktree's HEAD is the reviewed head, and each file in `prepared/` has the reviewed
  sha256. If not, set `status: review` with `status_reason: changed since review` and run
  review. Never regenerate or edit an output while delivering; a change needs a new review.
  The one exception is recording the user's confirmation or answer in `decision.md`, after
  which its version isn't checked again.
- **Safe to re-enter.** Before each write, check whether it already happened (re-read the
  target, and the Journal's `done` entries), and record each write in a `done` entry, with its
  reference, as soon as it succeeds. If a write's outcome can't be established, block the work
  instead of repeating it.
- **Verify delivery.** After delivering each deliverable, run its Delivery Verify from the Plan
  and record the result.

By deliverable:

- **Code or infra changes:**
  1. Run `scripts/worktree.py resume --repo <workspace> --branch work/<slug>` for the worktree
     `<wt>`; it recreates one that is gone.
  2. Run the `raise-pr` skill on `<wt>`, telling it the branch `work/<slug>` is the change's
     own and its commits are final (commit nothing more), and giving it `brief.md`,
     `journal.md` (its record of the checks), `review.md` naming the approving round, and
     `plan.md` as context. Store its result as a Journal `done` entry. On `error`, block the
     work. On `no remote` or `no change`, skip CI.
  3. Wait for CI: `python3 <skill-dir>/../raise-pr/scripts/pr.py ci --worktree <wt> --url
     <url>`, with a shell timeout over 21 minutes. On `failed` because of this change: with
     budget left (ARTEFACTS, Fix rounds), write a Journal `ci` entry naming the check and set
     `status: implement` with `status_reason: CI: <check> failed`; otherwise block the work.
     Either way, keep the worktree and stop delivery here. If the Brief's Outcome needs CI to
     pass (a green or merged PR) and CI is `still running` (`timeout`) or `unknown` (exit 1),
     set `status_reason: delivering: CI <state>` and stop; `continue <slug>` checks again.
     Otherwise record `passed`, `none`, `still running`, a failure outside the change, or
     `unknown`.
  4. Remove the worktree with `scripts/worktree.py remove`, passing every setup leftover the
     Journal records. If it refuses, keep it and say why in the Result.
- **A document:** write the reviewed draft from `prepared/` to the destination the Delivery
  names, unchanged, and re-read it.
- **Proposed actions:** apply each line of `prepared/actions.md` as written, in order, and
  re-read each target.
- **A draft issue set:** create the epic first if `prepared/issues.md` says `new` (ARTEFACTS,
  Epic index), then every issue, then the blocked-by links between them, re-reading each. Then
  write or update the epic's index.
- **A decision record:** if `prepared/decision.md` says `recommendation, awaiting the user`,
  show it to the user and ask them to confirm or change it. If they confirm, set its `Decided
  by:` to the user. If they change it, record their answer and reasons in it, keep the options
  weighed, and set `Decided by:` to the user. With no user to ask, block the work with
  `decision awaiting confirmation`; `resolve <slug>` comes back here. Once decided: with a
  tracked issue, post `decision.md` on it as the Result comment, close it, re-read both, and
  update the epic's index if it has one; with none, copy it to `decision.md` in the work
  directory as the deliverable.

Then write `result.md` (ARTEFACTS, Result), set `status: done` and `status_reason: ''`, and
report.

## 5. Report

```
Delivered: <the PR, document, actions or issues, with links; or the branch and how to publish it>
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
reviewed, large Plan. work stores it, sets `run: staged` and `status: implement`, and tells the
user to say `continue foo-123-export-csv` in a new session. There, work starts the worktree and
runs implement, appends its Journal, and stops at `review`. In the next session, review returns
`changes requested` (1 ⚠️); work sets `fix round 1`. After the fix, round 2 is `approved` for
the new head: work checks the worktree is still at that head, runs raise-pr, waits for CI
(passed), removes the worktree, writes the Result and reports the PR.
