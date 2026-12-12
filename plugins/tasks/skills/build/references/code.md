# Code and infrastructure

How a build task prepares, verifies and delivers a change to a repository. The usual delivery
is a PR that is ready to merge; merge only when the Brief's Outcome says merged.

## Worktree and branch

Each task works in its own worktree on its own branch, so tasks never share a checkout and the
operator's checkout is never touched.

- Create it with `worktree.py start --repo <repo> --task <id> --slug <slug>`: the branch is
  `task/<id>-<slug>`, the worktree `<git dir>/task-worktrees/T-<id>`, and the base (the repo's
  current branch and commit) is recorded in git config as `branch.<branch>.taskbase`, where
  raise-pr's `pr.py` reads it to target the PR.
- The slug is two to four hyphenated words naming the outcome (`ls-json`).
- A task with several issues has one branch per issue (one slug each). For PRs that stack,
  start each later branch with `--base <the previous issue's branch>`; otherwise each starts
  from the base branch.
- On a resumed task, `worktree.py resume --repo <repo> --task <id>` (or `--branch` when the
  task has several) finds the branch and recreates a deleted worktree.
- Record the worktree, branch and base on the Plan's Work line.

Work only in the worktree: use it as the working directory for every command, and absolute
paths inside it for file tools.

## Baseline

1. Run the project's setup in the worktree (CONTRIBUTING, README or AGENTS say how). If the
   checks need untracked config such as `.env`, copy it from the operator's checkout or use the
   repo's example config; never bring production credentials into the worktree. Note the
   untracked files setup created or copied (`git status --short`): they are the Setup
   leftovers.
2. Run the checks and record what already fails. From then on, "checks pass" means no new
   failures, but a baseline failure in the area the change touches blocks verifying it: fix it
   as part of the work if the Brief allows, or say so in the Result's Not verified.

## Build

- Follow the Plan's milestones. Use the `python` or `terraform` skill for that code.
- Test at a public seam: the CLI, the HTTP route, the module's public functions. Mock only
  true boundaries (network, external services, time, randomness). A bug fix starts with a test
  that reproduces it, seen to fail before the fix.
- After each milestone, run its Verify and the project's checks and fix new failures, then
  commit only the paths you changed, with a conventional-commit subject that ends with the
  milestone's name. Check staged files for secrets and generated files first. If a hook fails,
  fix the cause; never use `--no-verify`.
- A milestone whose Verify passes and whose commit exists is done; a resumed task doesn't redo
  it.

## Review

Load the `review` skill. The scope is `<base sha>..HEAD` in the worktree. Code review checks
the Brief's Done when items, test quality, contracts and interfaces, security and performance,
as its lenses describe.

## Deliver

1. Load the `raise-pr` skill and run it on the worktree, saying the commits are final (they
   were reviewed), so it commits nothing new. It pushes the branch and opens the PR against the
   recorded base.
2. Record the PR link in the Plan's Delivery as soon as it exists, then post it on each source
   issue, once.
3. Wait for CI with raise-pr's `pr.py ci`. If a check fails because of this change, reproduce
   it locally where you can, fix it, commit, have the fix reviewed (a focused round on the new
   commits is enough), and push with `pr.py push`. Leave failures outside the change alone.
4. Remove the worktree with `worktree.py remove`, naming each Setup leftover. The branch stays;
   never delete it.

The Result names the branch, its base, the PR, the CI state and, for a stacked PR, the PR it
targets. Merge order is the operator's: don't retarget, rebase or merge another PR.
