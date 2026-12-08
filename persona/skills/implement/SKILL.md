---
name: implement
description: >
  Carry out a Plan step by step, verifying each step and preparing its outputs for review
  without publishing them, or resolve the findings of a review round or a failing check, and
  write a Journal of what happened to a temp file for the caller. Takes a Brief, a Plan and the
  place to work (and optionally earlier Journal entries and the findings to resolve). Use when
  asked to "implement this plan" or "fix these review findings". Not for work with no Plan (use
  refine, then plan), ad-hoc edits with nothing to plan (just make them), or reviewing changes
  (use review).
---

# Purpose

implement does the work a Plan describes and prepares the result for review: commits on a work
branch, a document draft, a proposed set of actions, a draft issue set or a decision record.
It publishes nothing: delivery happens after review. It marks a step done only when its Verify
passed, and writes short Journal entries, including dead ends, so a later session or a person
can pick up where it stopped. Given findings, it resolves each one. It knows nothing about what
happens next.

# When to Use

- A Plan is ready to build.
- A review round's findings, or a failing check such as CI, need resolving.

# When Not to Use

- No Plan yet: refine, then plan.
- A one-off change with nothing to decide: just make it.
- Checking finished work: review.

---

# Inputs and output

- **Inputs:** the Brief and the Plan (paths); for code, the checkout or worktree to work in,
  and whether it was just recreated; for other outputs, the directory to keep them in.
  Optionally: earlier Journal entries to continue from, and findings to resolve (a Review
  round, or a problem such as a failing CI check), with the user's decision on any of them.
- **Output:** the Journal entries this run wrote, in the format below, written to a new temp
  file (`mktemp /tmp/journal-XXXXXX.md`). Your reply ends with `Output: <path>`.
- **Side effects:** commits in the checkout you were given, and prepared outputs in the
  directory you were given. Never commit to the repo's default branch: if the checkout is on
  it, create a branch named `<type>/<two-to-four-word-slug>` first. Never push, send, post or
  apply: publishing comes after review. Reads, and reversible intermediate writes the Plan
  names, are the only external effects allowed.

---

# Rules

- **Decide; don't ask.** Each uncertainty is a decision: take the conventional, reversible
  option that follows the existing patterns, and record it as a `decision` entry.
- **Done means verified.** A step is done when you saw its Verify pass. A check that already
  failed before you started can't pass a Verify that depends on it: record it, don't count it.
- **Never invent a fact** such as a path, flag or API: check it, or record the open question.
- **When the Brief can't be met as asked:** trade off a preference and record it; for a
  must-have, follow the Brief's fallback line; with no fallback, stop with `Status: blocked`.
  Never silently relax a must-have.
- **External writes.** Before repeating one, inspect the destination to see whether it already
  happened; record its reference in the Journal as soon as it succeeds; if its outcome can't be
  established, stop and record that instead of repeating it.
- **Hard stops:** an action that is destructive, irreversible or visible to others that the
  Brief's outcome and scope don't imply, whatever the Plan says; three meaningfully different
  approaches to one problem failed (retrying a transient failure, such as a timeout, is not a
  new approach); or a discovery that invalidates the work. Stop and return `Status: blocked:
  <why>`. When the Brief still holds but the Plan's approach can't work (an API it relies on
  doesn't exist, two rulings conflict), return `Status: blocked: plan not viable: <why>`.

---

# Workflow

## 1. Read and reconcile

Read the Brief, the Plan and the earlier Journal entries if given. A step is done if its Verify
passes now and its evidence exists: for code, a commit on the branch with the trailer `Step:
<step name>`; otherwise its output in the directory you were given and a `done` entry naming
it. After a re-plan, evidence counts only for steps the new Plan kept by name. Keep
uncommitted work you find, verify it and commit it, or record why you discarded it. Write
entries only for what this run did; never repeat one the earlier Journal already has.

## 2. Set up (code and infra)

Work only in the checkout you were given: use it as the working directory for every command,
and absolute paths inside it for file tools. If the earlier Journal has no setup entry, or the
checkout was just recreated:

1. Run the project's setup there. If the checks need untracked config such as `.env`, use the
   repo's example or development config (`.env.example`), and copy from the main checkout only
   when the repo's docs say to. Never bring production credentials into the checkout.
2. Run the checks and note what already fails: from now on, "checks pass" means no new
   failures.
3. Write a `decision` entry for the setup: where you worked, the branch, the check commands,
   the checks already failing, and the setup leftovers: the untracked files `git status
   --short` shows after the baseline run. Name a directory only when setup or the checks made
   all of it (a cache, a virtualenv). Add leftovers that later checks create to the `done`
   entry of the step that made them.

## 3. Build

For each step not done, in order:

1. **Detail it.** For each step after the first, settle the Approach and test seam now,
   following the patterns the Plan names, and record any choice between real alternatives as a
   `decision`. At a decision point, decide on the evidence the Plan names, within its limits.
2. **Do it.** For code, write tests that would catch a realistic regression at the step's test
   seam; a bug fix starts with a test that reproduces the bug, seen to fail before the fix. Use
   the `python` or `terraform` skill for that code, and `research` for research. Other outputs
   go in the directory you were given, in the formats below: a document draft, `actions.md`,
   `issues.md` or `decision.md`.
3. **Verify.** Run the step's Verify and, for code, the project's checks. Fix new failures.
4. **Record.** For code, commit the step, staging only the paths you changed, with a
   conventional-commit subject and the trailer `Step: <step name>`, and check the staged files
   for secrets first. If a hook fails, fix the cause; never use `--no-verify`. Write a `done`
   entry.

When reality disagrees with the Plan, change the approach and write a `deviation` entry; don't
edit the Plan. If the deviation changes the outcome the Brief describes, stop with `Status:
blocked`. Discovered work a Done when item needs joins the current step; anything else is a
follow-up in a `discovery` entry. When every step is done, run every check on the whole change
and the Plan's whole-outcome Verify, if it has one; there must be no new failures.

## 4. Resolve findings

For each finding you were given, read the cited code or evidence first: a finding is a claim,
not a fact. If the user's decision on it was given, follow it: fix it as decided, or record an
accepted finding as `Declined: accepted by the user: <decision>`. Otherwise decide one
resolution:

- `Fixed: <sha or output>`: the change caused the problem, or made it materially worse, and the
  trigger is realistic. Fix it with a test where behaviour changed, run the checks, and commit.
- `Declined: <evidence>`: the reviewer is wrong, missed context, or the problem is handled
  another way. Quote the code or result that shows it.
- `Answered: <answer>` for a ❓. Fix the work too if the answer shows a problem.
- `Blocked: <reason>`: the fix needs a decision only the user can make. The output is then
  `Status: blocked`.

For a failing check, reproduce it locally where you can, fix it, and record the cause and the
fix in a `problem` entry. End with one `review round` entry listing each finding by its name
(or the failing check's name) with its resolution.

## 5. Return

Set the `Status:` line, and end your reply with `Output: <path>`.

---

# Journal format

```markdown
Status: complete | blocked: <why> | blocked: plan not viable: <why>

## <YYYY-MM-DD HH:MM> · <tag> · <session id>

<1-5 lines>
```

- Tags: `done`, `decision`, `problem`, `deviation`, `discovery`, `review round`. The session id
  is `$ARCHIE_SESSION_ID`.
- A `done` entry names the step, the Verify command and its result, the evidence (the commit,
  or the output's path), and `External effects:` none, or each write with its reference.
- A `review round` entry lists each finding with its resolution, for example `errors untested:
  Fixed: 4e1c2a9`, then a one-line summary: `round 1: 3 fixed, 1 declined`.

# Prepared output formats

`actions.md`, one line per action, concrete enough to apply exactly as reviewed:

```markdown
- <action> <target, by its stable reference> — <content, or the path of the prepared draft> — <why, from its source>
```

`issues.md` (a decomposition), decision issues first, each a `##` section:

```markdown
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
```

Issues wait days or weeks while the code moves, so describe behaviour, interfaces and
contracts, never file paths or line numbers. Name blockers by title; the tracker links are made
when the issues are created.

`decision.md` (a decision). With `Decides: the user (decided)`, record the Brief's answer;
otherwise give your recommendation, marked `recommendation, awaiting the user`:

```markdown
Decided by: <the user | recommendation, awaiting the user>
Answer: <the answer>
Reasons: <why>
Options weighed: <each, and why it lost>
Unblocks: <what can go ahead now>
```

---

# Example

Given the `ls-json` Brief and Plan and the worktree `.git/work-worktrees/ls-json`, implement
runs `scripts/dev sync` and the CLI tests (all pass) and writes the setup entry. It adds
`--json` to `cli/ls.py` through `output.emit_json` with three tests in `tests/test_cli_ls.py`,
runs the Verify (`scripts/dev test tests/test_cli_ls.py`: 3 passed) and ruff, commits `feat(cli):
add --json to archie ls` with `Step: ls --json`, and writes a `done` entry with `External
effects: none`. It returns `Status: complete` and `Output: /tmp/journal-8fLw2c.md`. Later,
given the finding "errors untested", it adds the missing stderr test, commits it, and returns a
`review round` entry with `errors untested: Fixed: 4e1c2a9`.
