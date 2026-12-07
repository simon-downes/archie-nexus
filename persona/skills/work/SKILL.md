---
name: work
description: >
  Take a piece of work from request to delivered result with the work skills (refine, plan,
  implement, review, then raise-pr for code), keeping every artefact in the brain: the front
  door that ties them together, and the trial replacement for build-it. Use when asked to
  "work on <request>", "work on FOO-123", "work on the next issue in this epic", "use the work
  skills", "continue <slug>", or "what work is in flight". Not for "build it" or "build this
  end to end" (build-it is still the primary workflow), running one named stage ("run plan on
  <slug>": use that skill), trivial changes (just make them), or questions with a quick
  answer.
---

# Purpose

work runs the whole flow: refine agrees a Brief with the user, plan writes a Plan and has it
reviewed, implement builds it, review has it reviewed and delivers it. Each stage skill reads
and writes the brain artefacts and hands on to the next by itself. work adds the front door,
resuming work in a later session, a list of work in flight, and the final report. Until roadmap
item 2's orchestrator exists, the user stands in for it in staged runs by saying `continue
<slug>` in a new session.

# When to Use

- The user hands over work to finish: a prompt, a tracker issue or an epic.
- Work in the brain is to be picked up again: `continue <slug>`.
- The user wants to see what work is in flight.

# When Not to Use

- "Build it": build-it stays the primary workflow while the work skills are on trial.
- One stage on its own: "run plan on <slug>", "resolve <slug>", "cancel <slug>" or "review
  this PR" go straight to plan, refine or review.
- A trivial, fully specified change, or a question: just do it, or answer it.

---

# Workflow

Read `references/ARTEFACTS.md` first. It defines the brain layout, `item.md`, the statuses,
how each stage hands on by the Plan's `Run`, and the shared rules. work doesn't restate them,
and it doesn't chain the stages itself: each stage skill does that.

## 1. Start or continue

- **New work:** run the `refine` skill. It handles intake (prompt, issue or epic), picks up
  existing work for the same source instead of starting again, creates the work directory,
  writes the Brief with the user and continues into plan.
- **`continue <slug>`:** find `projects/*/work/<slug>/item.md` in the
  brain (glob with the brain root, `~/.nexus/brain`, as the search path) and read its
  `status` and `status_reason`. Then run the skill for that status:

  | `status` | Run |
  |---|---|
  | `refine`, `blocked` | `refine`, given the slug (resolve mode for `blocked`) |
  | `plan` | `plan` |
  | `implement` | `implement` |
  | `review` | `review` |
  | `done`, `cancelled` | nothing: report the Result (step 3) |

  A `status_reason` ending `pending: needs a session that can spawn subagents` means this
  session must be able to start subagents; if it can't, say so and stop.

## 2. Follow the stages

Let each stage skill run and hand on. When one stops, re-read `item.md`, because the status is
the only reliable record of where the work is. Take the first case that applies:

- `done` or `cancelled`: go to step 3.
- `blocked`: tell the user the `status_reason` in a sentence or two, and that `resolve <slug>`
  (or `continue <slug>`) picks it up with them.
- `status_reason` ends `pending: needs a session that can spawn subagents`: the stage has
  already given the user the prompt for such a session. Add nothing and stop.
- Another stage, and the Plan says `Run: staged`: the stage ended at its boundary on purpose
  and has given the next prompt. A new session per stage is how a staged run gets a fresh
  context before the orchestrator exists. Stop.
- Another stage in a combined run, or with no `plan.md` yet: the session stopped early. Run
  the skill for that status, as in step 1. If the same stage stops twice without changing the
  status, stop and tell the user what happened.

## 3. Report

Read `result.md` and give the user what was delivered (with links), CI for PR work, what wasn't
verified and the follow-ups. review's delivery step already reports code work in this shape;
don't repeat it in the same session.

---

# List mode: "what work is in flight"

Glob `projects/*/work/*/item.md` in the brain and read each frontmatter. Show the ones that
aren't `done` or `cancelled`, blocked first, one line each: slug, title, status, and
`status_reason` when set. Change nothing.

---

# Support files

- `references/ARTEFACTS.md`: the layout, formats and shared rules every stage skill follows.
  The stage skills read it at `<their skill-dir>/../work/references/ARTEFACTS.md`, because
  the skill tool only loads a skill's own files.
- `scripts/worktree.py`: creates, resumes and removes the `work/<slug>` worktree for code work
  (implement, review, refine's cancel).

PRs go through the generic `raise-pr` skill, which review calls after approval.

---

# Example

"Work on FOO-123." work runs refine, which reads the Jira issue, asks two questions and writes
the Brief for `foo-123-export-csv`. plan sizes it standard with `Run: staged`, gets its Plan
reviewed and fixed, sets `status: implement`, stops and tells the user to say `continue
foo-123-export-csv` in a new session. There, work reads `status: implement` and runs
implement, which builds both steps and stops at `review`; the next `continue` runs review,
which approves, raises the PR, waits for CI, writes the Result and reports it. work adds
nothing.
