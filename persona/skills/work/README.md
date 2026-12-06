# work

Shared support for the work skills: `refine`, `plan`, `implement`, `review` and `raise-pr`.
This directory has no `SKILL.md`, so it isn't a skill and skill discovery skips it. Roadmap
item 2 adds the `work` skill here as the front door.

- `references/ARTEFACTS.md`: the brain layout, `item.md`, statuses, the artefact formats
  (Brief, Plan, Journal, Review, Result), the kinds of work and the shared rules.
- `scripts/worktree.py`: create, resume and remove the `work/<slug>` worktree (implement,
  raise-pr, refine's cancel).
- `scripts/pr.py`: push the work branch, open or update its PR, and wait for CI (raise-pr).

The skill tool loads only files inside a skill's own directory, so the skills read these with
`read` or run them with `shell` at `<skill-dir>/../work/...`.
