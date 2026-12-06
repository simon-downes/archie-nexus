---
name: implement
description: >
  Carry out a piece of work's Plan step by step, verifying each step and recording what
  happened in the Journal, or resolve the findings of a review round: the third work-skill
  stage, after plan. Use when plan or review hands over, or when asked to "run implement on
  <slug>" or "fix the review findings on <slug>". Not for work with no Plan (use refine, then
  plan), ad-hoc edits with nothing to plan (just make them), or reviewing changes (use
  review).
---

# Purpose

implement does the work the Plan describes: code in a worktree, a research document, plugin
writes, or a draft issue set. It marks a step done only when its Verify passed, and writes
short Journal entries, including dead ends, so a later fix session or a person can pick up
where it stopped. After a review round it resolves every finding.

# When to Use

- `status: implement` with a Plan and no unresolved review round: build the next steps.
- `status: implement` after a `changes requested` round or a CI failure: a fix round.

# When Not to Use

- No Plan yet: refine, then plan.
- A one-off change with nothing to decide: just make it.
- Checking finished work: review.

---

# Workflow

First read `<skill-dir>/../work/references/ARTEFACTS.md` with `read`, unless it is already in
this session (the skill tool can't load it). It defines the Journal and Review formats, the
kinds of work and the shared rules.

Invoking implement authorises commits on the `work/<slug>` branch. Pushing and PRs belong to
raise-pr. Any other external write must be what the Brief asks for (ops work), or it is a hard
stop.

## 1. Load and reconcile

1. Find the work (`projects/*/work/<slug>/`). Read `item.md`, `brief.md`, `plan.md`,
   `journal.md` and the latest round in `review.md`. If `status` isn't `implement`, stop and
   tell the user which stage it is at.
2. Decide the mode, taking the first that applies:
   - `status_reason` starts `resolved:`: do what the latest `resolved:` Journal entry says (act
     on a `Blocked:` finding, fix a CI failure, or build a re-planned Plan);
   - `status_reason` names a CI failure: fix mode, for that failure only;
   - the latest review round has findings with no resolution: fix mode, for those findings;
   - otherwise: build mode.
3. **Reconcile with what exists.** A step is done only if the Journal has its `done` entry, its
   commit is in `git log`, and its Verify passes now. After a re-plan, only `done` entries newer
   than the Plan's `Re-planned` date count. Keep uncommitted work you find, verify it, and
   commit it, or record why you discarded it.

## 2. Set up (code and infra)

1. If the Journal has no setup entry, run `python3 <skill-dir>/../work/scripts/worktree.py start
   --repo <workspace> --slug <slug>`. Otherwise run `worktree.py resume --repo <workspace>
   --branch work/<slug>`, and redo setup if it returns `"recreated": true`. On exit 1, act on
   `error`; don't redo the script's work by hand.
2. Work only in the returned worktree: use it as the working directory for every command, and
   absolute paths inside it for file tools. The user's checkout is never touched.
3. After `start`: if `uncommitted` lists changes to the files the work is about, block, so
   the user decides whether to commit them first. If `initial_commit` is non-empty, check
   those files for secrets and generated files.
4. Run the project's setup in the worktree, copying untracked config the checks need (such as
   `.env`) from the user's checkout. Run the checks and note what already fails: from now on,
   "checks pass" means no new failures.
5. Write the setup `decision` entry: branch, worktree, base, check commands, checks already
   failing, and setup leftovers: the untracked files `git status --short` shows after the
   baseline run. Name a directory only when setup or the checks made all of it (a cache, a
   virtualenv): `worktree.py remove` deletes everything untracked inside it. Add leftovers the
   later checks create to a `done` entry.

Other kinds need no worktree. Write a setup entry only if there is something to record.

## 3. Build mode

For each step not done, in order:

1. **Detail it.** For M2 onwards, settle the Approach and test seam now, following the
   patterns the Plan names, and record any choice between real alternatives as a `decision`.
2. **Do it, with tests that would catch a realistic regression** at the step's test seam. A
   bug fix starts with a test that reproduces the bug; see it fail before fixing. Use the
   `python` or `terraform` skill for that code, `research` for research. For decompose, write
   the draft set to `issues.md`, and leave the tracker untouched until review approves.
3. **Verify.** Run the step's Verify and the project's checks. Fix new failures.
4. **Record and commit.** Commit the step, staging only the paths you changed, with a
   conventional-commit subject. If a hook fails, fix the cause; never use `--no-verify`. Append
   a `done` entry with the Verify command, its result and the commit.

When reality disagrees with the Plan, change the approach and append a `deviation`. Don't edit
the Plan. If the deviation changes the outcome the Brief describes, block instead. Discovered
work a requirement needs joins the current step; anything else is a follow-up in the Journal.

## 4. Fix mode

For each finding step 1.2 chose, read the cited code or evidence first: a finding is a claim,
not a fact. Then add one resolution under it, which becomes its last resolution:

- `Fixed: <sha>`: the change caused the problem, or made it materially worse, and the trigger
  is realistic. Fix it with a test where behaviour changed, run the checks, and commit.
- `Declined: <evidence>`: the reviewer is wrong, missed context, or the problem is handled
  another way. Quote the code or result that shows it.
- `Answered: <answer>` for a ❓. Fix the code too if the answer shows a problem.
- `Blocked: <reason>`: the fix needs a decision only the user can make.

For a CI failure, reproduce it locally where you can, fix it, and record the cause and the
fix in a `problem` entry.

Every fix round, CI fixes included, ends with one `review round` entry summarising the
resolutions: review and raise-pr count these entries to enforce the two-round limit.

## 5. Hand on

In build mode, run every check on the whole change first; there must be no new failures.
When every step is done (build mode) or every finding is resolved (fix mode), set
`status: review`, with `status_reason: ''` in build mode or the fix summary in fix mode
(`fix round 1: 3 fixed, 1 declined`). If any finding's last resolution is `Blocked`, block the work
instead.
Then follow ARTEFACTS, Status: continue with the `review` skill, or stop and tell the user to
say `run review on <slug>`.

---

# Example

`ls-json` has a one-step Plan. implement starts the worktree at `work/ls-json`, runs
`scripts/dev sync` and the CLI tests (all pass), and writes the setup entry. It adds `--json`
to `cli/ls.py` through `output.emit_json`, adds three tests in `tests/test_cli_ls.py`, runs
the Verify (`scripts/dev test tests/test_cli_ls.py`: 3 passed) and ruff, commits
`feat(cli): add --json to archie ls`, and appends a `done` entry with the sha. It sets
`status: review` and continues. Review round 1 asks for a stderr check on R3; the fix session
adds the test, resolves `R1-1 Fixed: 4e1c2a9`, and hands back to review.
