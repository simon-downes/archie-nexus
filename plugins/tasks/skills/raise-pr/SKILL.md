---
name: raise-pr
description: >
  Raise a pull request for a change in any repo: put it on a branch if needed, push it, and
  open or update the PR with a title and body a reviewer can act on after one read, following
  the repo's own PR obligations. Loaded by the build skill for each task branch; works in any
  session. Use when asked to "raise a PR", "open a PR", "make this a PR", "put this up for
  review" or "update the PR". Not for reviewing a PR (use review) or merging.
---

# Purpose

raise-pr does one job: it turns a change into a PR. It writes a conventional-commit title of
the outcome, and a body with the why, the what, the testing CI won't show, the risk, and at
most three choices worth a second look. It follows the repo's own PR conventions. It doesn't
wait for CI unless asked, clean up worktrees or record anything about the work: it reports the
result and the caller decides what to do with it.

---

# Workflow

Read `<skill-dir>/references/PR-BODY.md` before writing the title and body. Running raise-pr
authorises creating a branch for the change, committing the change to it, pushing that branch
and opening or updating its PR. Never push to the base branch, and never force-push.

## 1. Find the change

Work in the checkout or worktree that holds the change: the one the operator or the calling
skill names, else the current repo. Run `git status --short`, `git branch --show-current` and
`git log --oneline <base>..HEAD` to see what is uncommitted, which branch it is on, and what is
committed. The base is the branch the PR targets: the one the operator names, else the base
recorded for the branch in git config (`git config branch.<branch>.taskbase`, written by the
build skill's `worktree.py`), else the repo's default branch.

## 2. Put it on a branch

1. Create a branch from HEAD named `<type>/<two-to-four-word-slug>`, using the commit types
   (`fix/ls-json-errors`), unless the current branch is this change's own: a task branch
   (`task/<id>-<slug>`), one made for it in this session, or one the operator names. Never put
   the change on a shared branch such as `develop` or `release/*`, even when it isn't the PR's
   base.
2. Commit uncommitted changes that belong to the change, staging only those paths, with a
   conventional-commit subject. If some changed files look unrelated, or you can't tell, ask
   the operator which to include; when another skill invoked you, leave them out and say so.
   If the caller says the commits are final (they were reviewed), commit nothing and leave
   every uncommitted change out. Never commit secrets (`.env`, credentials, tokens) or
   generated files.
3. If a hook fails, fix the cause; never use `--no-verify`.

## 3. Know what is verified

If you haven't seen the project's checks pass on this HEAD, in this session or in a record the
caller gives you (a Plan's milestone Outcomes), run them: the commands in the repo's
CONTRIBUTING, README or AGENTS. If they fail, stop and tell the operator, unless they asked for
the PR anyway; then say so in Testing.

## 4. Gather the content

Read the final diff (`git diff <base>...HEAD`) and the commit log. Take the why from the
request or conversation, and the what from the diff. When the caller gives you a task's working
files, use them read-only: the why from the Brief, the testing from the Plan's milestone
Outcomes, the risk from the last approved round in the Review, and the choices worth a second
look from the Plan's rulings and Deviations. Never link or quote their paths in the PR.

The repo's AGENTS.md and CONTRIBUTING.md hold its PR obligations (draft PRs, required
reviewers, extra sections, required markers). Follow them.

## 5. Evidence

If the change has a result a user sees in a browser, collect evidence as PR-BODY's Browser
evidence section says.

## 6. Open the PR

1. Write the title and body per PR-BODY, and save the body to a temp file outside every repo.
2. Run `python3 <skill-dir>/scripts/pr.py open --worktree <path> --title "<title>"
   --body-file <file> [--base <branch>] [--draft] [--attach '<path>#<alt>' ...]`. A branch
   whose base is recorded in git config needs no `--base`; pass it only when the base is
   neither recorded nor the repo's default branch. An existing PR is updated.
   - On exit 1, report the `error` and stop; don't redo the script's work another way.
   - If `warnings` says the PR includes commits from before this change, add that to the
     body's Risk section and run `open` again.
   - `no remote` or `no change`: there is no PR. Say why.
   - Report any `mismatches` under Not verified.
3. Delete the body file and any evidence directory.

## 7. Report

End your reply with the result, for the caller or the operator:

```markdown
Status: created | updated | no remote | no change | error: <error>
PR: <url, or none>
Branch: <branch> → <base>
Left out: <uncommitted files not included, or none>
Not verified: <mismatches, checks not run, or nothing>
```

To wait for CI when asked, run `python3 <skill-dir>/scripts/pr.py ci --worktree <path> --url
<url>` with a shell timeout over 21 minutes; it returns `passed`, `none`, `timeout` or `failed`
with the failing checks. Push later commits with `python3 <skill-dir>/scripts/pr.py push
--worktree <path>`; it refuses the base and default branches.

---

# Example

The build skill finishes T-42 on `task/42-ls-json`, recorded base `main`, and loads raise-pr
with the commits final and the task's working files. raise-pr reads the diff, takes the why
from the Brief and `Risk: low: one new flag` from the approved review round, and writes
`feat(cli): add --json to archie ls` with `Closes #123`. The repo's CONTRIBUTING.md asks for
draft PRs, so it passes `--draft`. `pr.py open` pushes the branch and creates the PR against
`main`, and raise-pr ends with `Status: created` and the URL.
