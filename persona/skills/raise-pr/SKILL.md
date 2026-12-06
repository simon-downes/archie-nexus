---
name: raise-pr
description: >
  Open or update the pull request for a piece of work after an approved review, wait for CI,
  and close the work with its Result: the last work-skill stage for code and infra. Use when
  review approves code work, or when asked to "run raise-pr on <slug>" or "raise the PR for
  <slug>". Not for PRs outside the work skills (use `gh pr create`), work without an approved
  review round (use review), or deliveries that aren't PRs (review delivers those).
---

# Purpose

raise-pr turns approved work into a PR a reviewer can act on after one read: a
conventional-commit title, the why and the what, the testing CI won't show, the risk, and at
most three rulings worth a second look. It follows the repo's own PR conventions, waits for
CI, cleans up the worktree and writes the Result.

# When to Use

- review approved code or infra work and hands over.
- A re-run after a CI fix round, to update the PR.

# When Not to Use

- A PR for a branch that isn't `work/<slug>`: use `gh pr create`.
- No approved round yet: review.
- Research, ops or decompose work: review delivers it.

---

# Workflow

First read `<skill-dir>/../work/references/ARTEFACTS.md` with `read`, unless it is already in
this session (the skill tool can't load it), then `references/PR-BODY.md`. Invoking raise-pr
authorises pushing the `work/<slug>` branch and opening or updating its PR. Nothing else
external except the Result comment on the source issue.

## 1. Load

1. Find the work (`projects/*/work/<slug>/`) and read `item.md`, `brief.md`, `plan.md`,
   `journal.md` and `review.md`. The latest round must be `approved`; otherwise stop and say
   so.
2. Run `python3 <skill-dir>/../work/scripts/worktree.py resume --repo <workspace> --branch
   work/<slug>`, and work only in the returned worktree.

If `git remote` in the worktree prints nothing, there can be no PR: skip to step 5 and record
`no remote` in Result.

## 2. Evidence

If the change has a result a user sees in a browser, collect evidence as PR-BODY's Browser
evidence section says.

## 3. Open the PR

1. Write the title and body per PR-BODY. Take the why from the Brief, the what from the
   Journal, the risk from the approving round, and the rulings from the Plan and the Journal's
   `decision` entries. Save the body to a file outside the worktree.
2. Run `python3 <skill-dir>/../work/scripts/pr.py open --worktree <wt> --title "<title>"
   --body-file <file> [--draft] [--attach '<path>#<alt>' ...]`. An existing PR is updated.
   - On exit 1, record the `error` and block the work; don't retry another way.
   - If `warnings` says the PR includes unreviewed commits, add it to the body's Risk section
     and run `open` again.
   - Record `mismatches` for Result's Not verified.
   - `no remote` or `no change`: there is no PR. Say so in Result and skip CI.
3. Append a Journal `done` entry with the PR URL or the outcome.

## 4. Wait for CI

Run `pr.py ci --worktree <wt> --url <url>` with a shell timeout over 20 minutes.

- `passed`, `none` or `timeout`: continue, recording `passed`, `none` or `still running`.
- `failed` because of this change: append a Journal `problem` naming the check and its cause.
  If fewer than two fix rounds are spent (the Journal's `review round` entries), set
  `status: implement` with `status_reason: CI: <check> failed`; otherwise block the work. Then
  follow ARTEFACTS, Status: continue with `implement`, or stop and tell the user. Don't write
  Result yet.
- `failed` for a reason outside the change: leave it alone and record it in Result.
- Exit 1: record `CI: unknown` and the `error` in Result, and continue.

## 5. Close the work

1. **Clean up.** Run `worktree.py remove --repo <workspace> --worktree <wt>`, with
   `--leftover <path>` for each setup leftover the Journal records. If it refuses, keep the
   worktree and say why in Result.
2. **Result.** Write `result.md` per ARTEFACTS: the PR, CI, what wasn't verified (from the
   Journal and the mismatches), and the follow-ups (the Journal's and the open findings from
   the approving round). Set `item.md`'s `summary`, post the Result to the source issue if
   there is one, and set `status: done`.
3. **Report** to the user:

```
PR: <url, or why there is none>
CI: <passed | none | still running | the failing check and its cause>
Risk: <level>: <reason>
<2-4 sentences: what was built and how it behaves.>
Not verified: <what and why, or "nothing">
Worth a second look: <the 1-3 rulings from the PR body>
```

---

# Example

Round 2 of `ls-json` approved with `Risk: low`. raise-pr resumes the worktree; there is no
browser result. The repo has no PR template and CONTRIBUTING says nothing about drafts. It
writes `feat(cli): add --json to archie ls`, a why from the Brief, a what from the Journal, and
one ruling worth a second look (reusing `output.emit_json`). `pr.py open` creates the PR and
`pr.py ci` returns `passed`. raise-pr removes the worktree, writes `result.md`, sets `status:
done`, and reports the PR link.
