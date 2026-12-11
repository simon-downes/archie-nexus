---
name: raise-pr
description: >
  Raise a pull request for a change in any repo: put it on a branch if needed, push it, and
  open or update the PR with a title and body a reviewer can act on after one read, and write
  the result to a temp file for the caller. Works in any session, on any change. Use when
  asked to "raise a PR", "open a PR", "make this a PR", "put this up for review" or "update
  the PR". Not for reviewing a PR (submit that as a task with /task),
  merging, or a build-it run (build-it opens its own PR).
---

# Purpose

raise-pr does one job: it turns a change into a PR. It writes a conventional-commit title of
the outcome, and a body with the why, the what, the testing CI won't show, the risk, and at most
three choices worth a second look. It follows the repo's own PR conventions. It doesn't wait
for CI unless asked, clean up worktrees or record anything about the work: its output is a
short result file, and the caller decides what to do with it.

# When to Use

- The user wants a PR for changes in this session, a branch, or a worktree.
- An existing PR needs its branch pushed again or its title and body rewritten.
- Another skill or session has a finished change to publish.

# When Not to Use

- Reviewing a PR: that is a task (`/task review PR #12`).
- Merging a PR, or a build-it run (build-it has its own PR step).

---

# Workflow

Read `references/PR-BODY.md` before writing the title and body. Invoking raise-pr authorises
creating a branch for the change, committing the change to it, pushing that branch and opening
or updating its PR. Never push to the base branch, and never force-push.

## 1. Find the change

Work in the checkout or worktree that holds the change: the one the user or the invoking skill
names, else the current repo. Run `git status --short`, `git branch --show-current` and
`git log --oneline <base>..HEAD` to see what is uncommitted, which branch it is on, and what
is committed. The base is the branch the PR targets: the one the user names, else the repo's
default branch.

## 2. Put it on a branch

1. Create a branch from HEAD named `<type>/<two-to-four-word-slug>`, using the commit types
   (`fix/ls-json-errors`), unless the current branch is this change's own: one made for it in
   this session, or one the user or the caller names. Never put the change on a
   shared branch such as `develop` or `release/*`, even when it isn't the PR's base.
2. Commit uncommitted changes that belong to the change, staging only those paths, with a
   conventional-commit subject. If some changed files look unrelated, or you can't tell, ask the
   user which to include. In a session with no user, or when another skill invoked you, leave
   them out and say so in the output. If the caller says the commits are final (they were
   reviewed), commit nothing and leave every uncommitted change out.
   Never commit secrets (`.env`, credentials, tokens) or generated files.
3. If a hook fails, fix the cause; never use `--no-verify`.

## 3. Know what is verified

If you haven't seen the project's checks pass on this HEAD, in this session or in a record the
caller gives you (such as a Journal), run them: the commands in the repo's CONTRIBUTING, README
or AGENTS. If they fail, stop and tell the user, unless they asked for the PR anyway; then say
so in Testing.

## 4. Gather the content

Read the final diff (`git diff <base>...HEAD`) and the commit log. Take the why from the
request or conversation, and the what from the diff. In a task session, use the task's
artefacts (`tasks.get(id)`), read-only: the why from the Brief, the what and testing from the
Journal, the risk from the last review round, and the choices worth a second look from the
Plan's rulings and the Journal's decisions.

## 5. Evidence

If the change has a result a user sees in a browser, collect evidence as PR-BODY's Browser
evidence section says.

## 6. Open the PR

1. Write the title and body per PR-BODY, and save the body to a file outside the repo.
2. Run `python3 <skill-dir>/scripts/pr.py open --worktree <path> --title "<title>" --body-file
   <file> [--base <branch>] [--draft] [--attach '<path>#<alt>' ...]`. Pass `--base` when the
   base isn't the repo's default branch. A branch whose base is recorded in git config
   (`branch.<branch>.workbase`) needs none. An existing PR is updated.
   - On exit 1, record the `error` in the output and stop; don't redo the script's work
     another way.
   - If `warnings` says the PR includes commits from before this change, add that to the body's
     Risk section and run `open` again.
   - `no remote` or `no change`: there is no PR. Say why.
3. Delete the body file and any evidence directory.

## 7. Output

Write the result to a new temp file (`mktemp /tmp/pr-XXXXXX.md`) and end your reply with
`Output: <path>`. The caller decides what to do with it.

```markdown
Status: created | updated | no remote | no change | error: <error>
PR: <url, or none>
Branch: <branch> → <base>
Left out: <uncommitted files not included, or none>
Not verified: <mismatches, checks not run, or nothing>
```

To wait for CI when asked, run `python3 <skill-dir>/scripts/pr.py ci --worktree <path> --url
<url>` with a shell timeout over 21 minutes; it returns `passed`, `none`, `timeout` or `failed`
with the failing checks. Push later commits with `pr.py push`.

---

# Example

In an ordinary session the user fixed an error message in `cli/ls.py` on `main` and says "raise
a PR". raise-pr creates `fix/ls-error-message`, commits the one changed file, and leaves an
unrelated untracked `notes.txt` out after asking. The tests for `cli/` passed earlier in the
session. It writes `fix(cli): name the missing path in archie ls errors`, with a why from the
conversation and `Risk: low: one message string`. `pr.py open` creates the PR, and raise-pr
returns `Status: created` with the URL in `/tmp/pr-Vb81Xe.md`.
