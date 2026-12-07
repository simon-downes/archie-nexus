---
name: implement
description: >
  Carry out a Plan step by step, verifying each step, or resolve the findings of a review
  round or a failing check, and write a Journal of what happened to a temp file for the
  caller. Takes a Plan and the place to work (and optionally earlier Journal entries and the
  findings to resolve). Use when asked to "implement this plan" or "fix these review
  findings". Not for work with no Plan (use refine,
  then plan), ad-hoc edits with nothing to plan (just make them), or reviewing changes (use
  review).
---

# Purpose

implement does the work a Plan describes: code in a checkout, a research document, plugin
writes, or a draft set of tracker issues. It marks a step done only when its Verify passed,
and writes short Journal entries, including dead ends, so a later session or a person can pick
up where it stopped. Given findings, it resolves each one. It knows nothing about what happens
next: its output is the Journal, and its side effects are the work itself.

# When to Use

- A Plan is ready to build.
- A review round's findings, or a failing check such as CI, need resolving.

# When Not to Use

- No Plan yet: refine, then plan.
- A one-off change with nothing to decide: just make it.
- Checking finished work: review.

---

# Inputs and output

- **Inputs:** a Plan (a path); the place to work: a checkout or worktree path, else the
  current repo, and whether it was just recreated. Optionally: the Brief, earlier Journal
  entries to continue from, and findings to resolve (a Review round, or a problem such as a
  failing CI check), with the user's decision on any of them.
- **Output:** the Journal entries this run wrote, plus the draft issue set for a decomposition
  or the decision record for a decision, in the format below, written to a new temp file
  (`mktemp /tmp/journal-XXXXXX.md`). Your reply ends with `Output: <path>`. The caller decides
  what to do with the file.
- **Side effects:** commits in the place you were given, and the writes the Plan calls for
  (a research document, ops writes). Never commit to the repo's default branch: if the place
  you were given is on it, create a branch named `<type>/<two-to-four-word-slug>` first. Never
  push; publishing is the caller's job. Any other external write the Plan doesn't call for is
  a hard stop.

---

# Rules

- **Decide; don't ask.** Each uncertainty is a decision: take the conventional, reversible
  option that follows the existing patterns, and record it as a `decision` entry.
- **Done means verified.** A step is done when you saw its Verify pass.
- **Never invent a fact** such as a path, flag or API: check it, or record the open question.
- **Hard stops:** an action that is destructive, irreversible or visible to others that the
  Plan doesn't call for; three meaningfully different approaches to one problem failed; or a
  discovery that invalidates the work. Stop and return `Outcome: blocked: <why>`.

---

# Workflow

## 1. Read and reconcile

Read the Plan, the Brief if given, and the earlier Journal entries if given. A step is done if a
commit on the branch carries the trailer `Step: M<n>` for it and the step's Verify passes now;
after a re-plan, only commits made since the re-plan count. Keep uncommitted work you find,
verify it and commit it, or record why you discarded it.

## 2. Set up (code and infra)

Work only in the place you were given: use it as the working directory for every command, and
absolute paths inside it for file tools. If the earlier Journal has no setup entry, or the
place was just recreated:

1. Run the project's setup there, copying untracked config the checks need (such as `.env`)
   from the repo's main checkout if they're missing.
2. Run the checks and note what already fails: from now on, "checks pass" means no new
   failures.
3. Write a `decision` entry for the setup: where you worked, the branch, the check commands,
   the checks already failing, and the setup leftovers: the untracked files `git status
   --short` shows after the baseline run. Name a directory only when setup or the checks made
   all of it (a cache, a virtualenv). Add leftovers that later checks create to the `done`
   entry of the step that made them.

## 3. Build

For each step not done, in order:

1. **Detail it.** For M2 onwards, settle the Approach and test seam now, following the patterns
   the Plan names, and record any choice between real alternatives as a `decision`.
2. **Do it, with tests that would catch a realistic regression** at the step's test seam. A bug
   fix starts with a test that reproduces the bug; see it fail before fixing. Use the `python`
   or `terraform` skill for that code, and `research` for research. For a decomposition, write
   the draft issues to the output's `# Issues` section and create nothing in the tracker. For
   a decision, write the record to the output's `# Decision` section and post nothing.
3. **Verify.** Run the step's Verify and the project's checks. Fix new failures.
4. **Commit** the step, staging only the paths you changed, with a conventional-commit subject
   and the trailer `Step: M<n>`. If a hook fails, fix the cause; never use `--no-verify`. Write
   a `done` entry with the Verify command, its result and the commit.

When reality disagrees with the Plan, change the approach and write a `deviation` entry; don't
edit the Plan. If the deviation changes the outcome the Brief describes, stop with
`Outcome: blocked`. Discovered work a requirement needs joins the current step; anything else
is a follow-up in a `discovery` entry. When every step is done, run every check on the whole
change; there must be no new failures.

## 4. Resolve findings

For each finding you were given, read the cited code or evidence first: a finding is a claim,
not a fact. If the user's decision on it was given, follow it: fix it as decided, or record an
accepted finding as `Declined: accepted by the user: <decision>`. Otherwise decide one
resolution:

- `Fixed: <sha>`: the change caused the problem, or made it materially worse, and the trigger
  is realistic. Fix it with a test where behaviour changed, run the checks, and commit.
- `Declined: <evidence>`: the reviewer is wrong, missed context, or the problem is handled
  another way. Quote the code or result that shows it.
- `Answered: <answer>` for a ❓. Fix the code too if the answer shows a problem.
- `Blocked: <reason>`: the fix needs a decision only the user can make. The output is then
  `Outcome: blocked`.

For a failing check, reproduce it locally where you can, fix it, and record the cause and the
fix in a `problem` entry. End with one `review round` entry listing each finding's id (or the
failing check's name) and its resolution.

## 5. Return

Set the `Outcome:` line, and end your reply with `Output: <path>`.

---

# Journal format

```markdown
Outcome: complete | blocked: <why>

## <YYYY-MM-DD HH:MM> · <tag> · <session id>

<1-5 lines>

# Issues

Epic: <the Brief's epic, or "new: <title>" to create one>

## <title> (decision)

Question: <the decision to make>
Why now: <what it blocks, and why it couldn't be settled earlier>
Known options: <with what's known for and against each>
Decides: <the user | investigation, then the user confirms>
Blocked by: <titles of the issues whose outcome it needs, or none>

## <title> (delivery)

Problem: <what is wrong or missing>
Outcome: <what is true when it's done>
Acceptance: <checks, each verifiable on its own>
Out of scope: <what it must not take on>
Blocked by: <titles of the decision or delivery issues it waits for, or none>

# Decision

Decided by: <the user | recommendation, awaiting the user>
Answer: <the answer>
Reasons: <why>
Options weighed: <each, and why it lost>
Unblocks: <what can go ahead now>
```

- `# Issues` is for a decomposition only: decision issues, then delivery issues, each a `##`
  section. Issues wait days or weeks while the code moves, so describe behaviour,
  interfaces and contracts, never file paths or line numbers. Name blockers by title; the
  tracker links are made when the issues are created.
- `# Decision` is for a decision only. With `Decides: the user (decided)`, record the Brief's
  answer; otherwise give your recommendation, marked `recommendation, awaiting the user`.
- Tags: `done`, `decision`, `problem`, `deviation`, `discovery`, `review round`. The session id
  is `$ARCHIE_SESSION_ID`.
- A `done` entry names the step, the Verify command and its result, and the commit.
- A `review round` entry lists each finding id with its resolution, for example
  `R1-1 Fixed: 4e1c2a9`, then a one-line summary: `round 1: 3 fixed, 1 declined`.

---

# Example

Given the `ls-json` Plan and the worktree `.git/work-worktrees/ls-json`, implement runs
`scripts/dev sync` and the CLI tests (all pass) and writes the setup entry. It adds `--json` to
`cli/ls.py` through `output.emit_json` with three tests in `tests/test_cli_ls.py`, runs the
Verify (`scripts/dev test tests/test_cli_ls.py`: 3 passed) and ruff, commits `feat(cli): add
--json to archie ls` with `Step: M1`, and writes a `done` entry. It returns `Outcome: complete`
and `Output: /tmp/journal-8fLw2c.md`. Later, given round 1's finding R1-1, it adds the missing
stderr test, commits it, and returns a `review round` entry with `R1-1 Fixed: 4e1c2a9`.
