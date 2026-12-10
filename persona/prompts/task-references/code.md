# Code and infrastructure

How a task prepares, verifies, reviews and delivers a change to a repository.
The usual delivery is a PR that is ready to merge; merge only when the Brief's
Outcome says merged.

## Worktree and branch

Each task works in its own worktree on its own branch, so tasks never share a
checkout.

1. Pick the base. It is the repo's default branch, unless the task follows a
   predecessor in the same repo whose PR is still unmerged (its Result names the
   branch and PR; check the PR's state with `gh pr view`). Then fetch the
   predecessor's branch and use it as the base, so this PR stacks on it.
2. Name the branch `<type>/<two-to-four-word-slug>` with a conventional-commit
   type (`fix/ls-json-errors`). If the name is taken, add `-t<task id>`.
3. Create the worktree under the repo's git directory:
   `git worktree add .git/task-worktrees/T-<id> -b <branch> <base>`.
   Record the base with `git config branch.<branch>.workbase <base>` so
   raise-pr targets the PR at it.
4. On a resumed task, reuse the worktree and branch the Journal names. If the
   worktree is gone, recreate it from the pushed branch.
5. Write a Journal `decision` entry: the worktree, the branch, its base, and why
   that base.

Work only in the worktree: use it as the working directory for every command,
and absolute paths inside it for file tools.

## Baseline

1. Run the project's setup in the worktree (CONTRIBUTING, README or AGENTS say
   how). If the checks need untracked config such as `.env`, use the repo's
   example config; never bring production credentials into the worktree.
2. Run the checks and record what already fails. From then on, "checks pass"
   means no new failures, but a baseline failure in the area the change touches
   blocks verifying it: fix it as part of the work if the Brief allows, or say
   so in the Result's Not verified.

## Build

- Follow the Plan's steps. Use the `python` or `terraform` skill for that code.
- Test at a public seam: the CLI, the HTTP route, the module's public
  functions. Mock only true boundaries (network, external services, time,
  randomness). A bug fix starts with a test that reproduces it, seen to fail
  before the fix.
- After each step, run its Verify and the project's checks, fix new failures,
  then commit only the paths you changed, with a conventional-commit subject
  and the trailer `Step: <step name>`. Check staged files for secrets first. If
  a hook fails, fix the cause; never use `--no-verify`.
- A step whose Verify passes and whose commit exists is done; a resumed task
  doesn't redo it.

## Review

Follow `review.md`. The scope is `<base>..HEAD` in the worktree. Code review
checks test quality, contracts and interfaces, security and performance, as
the review reference's lenses describe.

## Deliver

1. Load the `raise-pr` skill and run it on the worktree, saying the commits are
   final (they were reviewed), so it commits nothing new. It pushes the branch
   and opens the PR against the recorded base.
2. Record the PR link in the Journal as soon as it exists. If the task posts to
   a tracker issue, post the link there too, once.
3. Wait for CI with raise-pr's `pr.py ci`. If a check fails, reproduce it
   locally where you can, fix it, commit, have the fix reviewed (a focused
   review of the new commits is enough), and push with `pr.py push`. Repeat
   within the three-failures rule.
4. Remove the worktree with `git worktree remove`. The branch stays on the
   remote; never delete it.

The Result names the branch, its base, the PR, the CI state, and for a stacked
PR the predecessor PR it targets. Merge order is the user's: don't retarget,
rebase or merge a predecessor's PR.
