---
name: refine
description: >
  Turn a request into an agreed Brief with the user: the interactive first stage of the work
  skills (refine, plan, implement, review), which then carry the work to completion through
  brain artefacts. Use when the work skill starts new work, or when asked to "refine this",
  "write a brief for", "run refine on", or to "resolve <slug>" blocked work or "cancel
  <slug>". Not for "work on ..." requests (use work, which runs refine first), "build it" or
  "build this end to end" (use build-it), trivial, fully specified changes (just make them),
  questions with a quick answer, or work that already has a Brief (use plan).
---

# Purpose

refine turns a request into a Brief: the problem, the outcome, the scope and checkable
requirements, with every decision that changes the outcome settled. It is the only stage that
asks the user anything, so it asks well and rarely. The later stages run without questions
from what it writes.

# When to Use

- The user hands over a piece of work to be done: code, research, ops or a decomposition.
- A tracker issue or epic is to be worked on.
- A piece of work is `blocked` and the user wants to resolve it, or wants to cancel it.

# When Not to Use

- "Build it" and other requests to take an idea to a PR in one session: use build-it, the
  primary workflow until work items exist.
- A trivial, fully specified change: one obvious edit with nothing to decide. Just make it.
- A question that needs an answer, not work: answer it, or use `research`.
- A roadmap or a set of ideas to keep: write a brain note.

---

# Workflow

First read `<skill-dir>/../work/references/ARTEFACTS.md` with `read`, unless it is already in
this session (the skill tool can't load it). It defines the layout, `item.md`, the Brief and
the shared rules used below.

## 1. Intake

If you were given the slug of existing work at `status: refine` (an interview that stopped
part way), skip intake: read its `item.md` and any draft `brief.md`, and go on at step 2.

1. **Find the source.**
   - A prompt: there is no source.
   - A tracker issue ("work on FOO-123"): read it through its plugin (`jira`, or `gh` for
     GitHub). The source is `jira:FOO-123` or `github:org/repo#12`. Don't fill a weak ticket's
     gaps (no clear problem, outcome or acceptance checks) with guesses: each gap is a
     decision for step 3.
   - An epic ("work on the next issue in this epic"): search its issues for ones the tracker
     says aren't done, blocked or assigned to someone else. Pick the one that fits best and
     confirm it with the user (this counts as a question).
2. **Check for existing work.** Search the brain for an `item.md` with the same source, or a
   matching title, that isn't `done` or `cancelled`. If one exists, continue that work at its
   status instead of starting another.
3. **Narrow.** If the request is several independent deliverables, use the first question to
   pick one, or to make the work a decomposition into tracker issues (ARTEFACTS, Kinds of work).
   Record the others in the Brief's Out scope.
4. **Create the work directory.** Choose the project and a slug unique across
   `projects/*/work/` (ARTEFACTS, Layout). Write `item.md` with `status: refine`, the request
   verbatim as its body, and `source` and `workspace` when they apply.

## 2. Learn, read-only

Read what the request touches: the repo's conventions docs (README, AGENTS, CONTRIBUTING), the
code or documents involved, the existing patterns for this kind of work, and the tracker issue
and its links. Don't change anything yet. Never ask the user a fact you can look up.

## 3. Decide

1. **Map the decisions, breadth first.** Before resolving any, list every decision the work
   contains: scope, user-visible behaviour, interfaces, data, failure handling, what is
   delivered and where. Listing first stops whole branches being missed. Keep the map private.
2. **Interview, at most 10 questions.** Ask about the decision with the highest impact and
   uncertainty, then re-rank after every answer.
   - Ask only what changes the outcome: scope boundaries, user-visible behaviour, costly or
     irreversible choices (migrations, public interfaces, new dependencies), and choices where
     two reasonable engineers would differ.
   - One decision per question, labelled `Q<n>/10`. Lead with your recommendation, then the
     realistic alternatives with a one-line reason each, so "yes" is a complete answer. Use the
     `question` tool when you have it.
   - Stop when you expect the user to accept your recommendation on every remaining decision,
     or a wrong guess would be cheap to reverse. Most work needs zero to four questions. "You
     decide" ends the interview.
   - If an answer contradicts an earlier one, name the conflict and ask which wins.
3. **Self-grill.** Settle every remaining decision that changes the outcome yourself, following
   each answer into the decisions it opens. Leave implementation choices (libraries, file
   layout, patterns) to plan.

## 4. Write the Brief

1. Write `brief.md` in the ARTEFACTS format. Link a source ticket and record only what refine
   added. Each user answer is a `Q<n>` decision.
2. Check it is ready: every requirement has a check, and nothing open would change the outcome.
   An item you can't settle is a question to ask now, not a `TBD` for later stages.
3. Set `status: plan` in `item.md`, tell the user in two or three sentences what will be
   delivered, and continue with the `plan` skill in this session.

---

# Resolve mode: "resolve <slug>"

1. Find the work (`projects/*/work/<slug>/`). Read `item.md` (`status_reason`), the end of
   `journal.md` and the latest round in `review.md`.
2. Work the problem through with the user, asking as in step 3 of the Workflow, with a fresh
   budget of 10.
3. Record the outcome where it belongs: new or changed requirements and `Q<n>` decisions in
   `brief.md`, and, if `journal.md` exists, a Journal `decision` entry starting `resolved:`
   that tells the next stage what to do, such as which findings to fix or accept (it also
   resets the fix-round count). Don't edit the Plan or the review rounds.
4. Set `status` to the stage that should run next: `plan` if the Plan must change (a re-plan),
   `implement` if it holds, or `review` if only the review must run again. Set
   `status_reason` to `resolved: <one line>`, then continue with that skill.

# Cancel mode: "cancel <slug>"

1. Find the work and confirm what exists: the branch `work/<slug>`, a worktree, an open PR,
   tracker writes.
2. If a worktree exists, remove it with `python3 <skill-dir>/../work/scripts/worktree.py remove
   --repo <workspace> --worktree <path>`, naming the setup leftovers the Journal records with
   `--leftover`. Keep the branch. Closing a PR or an issue is visible to others: ask first.
3. Write `result.md` with `Outcome: cancelled` and the reason, then set `status: cancelled`.
   Ask before posting it to a source issue.

---

# Example

"Build it: add `--json` to `archie ls`." Intake finds no source and no existing work, and
creates `projects/archie/work/ls-json/item.md`. Learning finds that `archie ps` already prints
JSON through `cli/output.py`. The decision map covers the schema, hidden entries, error output
and colour codes. Two questions settle it: match `ps`'s schema, and include hidden entries. The
Brief has R1 (`archie ls --json` prints one JSON array matching `ps`'s fields), R2 (hidden
entries carry `"hidden": true`) and R3 (errors go to stderr with exit 2), each with a check.
refine sets `status: plan` and runs plan.
