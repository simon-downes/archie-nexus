# Work artefacts

How the work skill keeps a piece of work in the brain: the layout, `item.md`, the statuses, how
each stage's output is stored, the fix-round limit, deliverables, and the Result. The stage
skills (refine, plan, implement, review, raise-pr) know none of this. Each one takes inputs and
writes one temp file, and owns that file's format.

---

## Layout

One brain directory per piece of work:

```text
projects/<project>/work/<slug>/
  item.md      the work's brain entry: status in the frontmatter, the request as the body
  brief.md     refine's Brief
  plan.md      plan's Plan
  journal.md   implement's Journal entries, and work's own entries, append-only
  review.md    review's rounds, append-only
  prepared/    implement's outputs awaiting delivery: document drafts, actions.md,
               issues.md (a decomposition), decision.md (a decision)
  result.md    written by work when the work ends
```

- `<project>`: an existing `projects/<name>/` the work belongs to (`archie` for archie-nexus),
  else the repo name, else `general`.
- `<slug>`: two to four lowercase hyphenated words, unique across projects. Find a piece of
  work by globbing `projects/*/work/<slug>/item.md` with the brain root (`~/.nexus/brain`) as
  the search path. Its git branch is `work/<slug>`.
- Only `item.md` has frontmatter, so only it is indexed by `brain_search`.

Each file becomes a `work_items` column in roadmap item 2: the `item.md` frontmatter fills the
scalar columns, its body fills `request`, and each other file fills the column of its name.
`prepared/` has no column yet; item 2 decides where it goes.

---

## item.md

```markdown
---
name: <title, under 70 characters>
summary: <one line: the outcome wanted; on done, the outcome delivered>
tags: [work, <project>]
status: refine
status_reason: ''
run: ''
source: <jira:FOO-123 | github:org/repo#12 | brain:<path> | a link; omit for a prompt>
tracking: <the issue that tracks the work, when it isn't the source; omit otherwise>
workspace: <repo path, such as /workspace/archie-nexus; omit for work outside a repo>
---

# Request

<the ask, verbatim>
```

- The body is the request. Never edit it.
- Change only frontmatter lines, with `edit`, and re-read the file first: the brain rewrites the
  frontmatter on every write (it sets `updated`, may re-quote values and wraps long ones over
  several lines), so match the value as the file now shows it. Quote a value that contains `: `
  or starts with a YAML special character, or the edit is rejected.
- work writes `name` (a title from the request), the first `summary` (the outcome wanted, in
  one line) and the slug.
- `run` is `combined` or `staged`, set once the Plan's size is known (Run mode below).
- Only one piece of work per `source`, or per `tracking` issue, may be active (not done or
  cancelled). Claims, results and closing go to `tracking` when it is set, else to `source`.

---

## Status

`status` is the stage that runs next; `status_reason` explains it. Only the work skill sets
them.

```text
refine → plan → implement → review → done
                     ↑          │ changes requested (at most two fix rounds)
                     └──────────┘
implement → plan: plan not viable (one automatic re-plan per resolve)
review (delivering) → review: changed since review
refine → done: the outcome already exists
any active status → blocked → the stage the resolution calls for
any status → cancelled
```

| `status_reason` | Means |
|---|---|
| `''` | the stage runs from the start |
| `fix round <k>: <n> findings` | implement resolves the latest review round |
| `CI: <check> failed` | implement fixes the failing check |
| `resolved: <one line>` | the stage acts on the latest `resolved:` Journal entry |
| `re-plan: <why>` | plan redoes the Plan because implement found its approach not viable |
| `changed since review` | the work changed after approval; review runs again |
| `delivering` | review approved; delivery hasn't finished |
| `delivering: CI <state>` | delivery waits for CI the Brief's outcome needs |
| `<stage> pending: needs a session that can spawn subagents` | the stage can't run here |
| anything, with `status: blocked` | why the work needs the user |

---

## Storing stage outputs

Every stage writes one temp file whose first line is a `Status:` line; except for raise-pr,
the second line is blank. Read the Status first:

- `blocked: ...needs a session that can spawn subagents`: store nothing; the stage is pending.
- Anything else: store the output as the table says, then delete the temp file. Store before
  you change `status`: a session that stops between the two leaves the status at the stage,
  which simply runs again. So before appending, skip any entry `journal.md` already has. Before
  running review, if the latest round in `review.md` reviewed the current version and no
  `review round` or `resolved:` Journal entry came after it, act on that round's verdict
  instead of running review again.

| Stage | Output | Store it as |
|---|---|---|
| refine | Brief | `brief.md`, replaced |
| plan | Plan | `plan.md`, replaced |
| implement | Journal entries (its prepared outputs are already in `prepared/`) | appended to `journal.md` |
| review | one round | appended to `review.md` |
| raise-pr | the PR result | a Journal `done` entry with its Status, PR URL and branch |

Drop the first two lines (the Status and the blank line) when storing, except for raise-pr,
whose Status is the result. Copy with `shell` (`tail -n +3 <tmp> > brief.md`, `>>` to append)
rather than re-sending the text through `write`. Start `journal.md` with `# Journal` and
`review.md` with `# Review` when you create them. Never drop or change an earlier entry or
round.

work writes its own Journal entries in implement's format: a `decision` starting `resolved:`
after a resolve, a `problem` with the reason when it blocks the work, a `ci` entry (a tag only
work uses) naming the check when CI fails because of the change, and the `done` entry for the
PR.

---

## Run mode

Set `run` in `item.md` from the Plan's `Size`, unless the user asked for one:

| Size | `run` |
|---|---|
| small | `combined` |
| standard | `combined` |
| large | `staged` |

`combined` runs every stage in one session. `staged` ends the session after each stage, and the
user says `continue <slug>` in a new session, so each stage gets a fresh context. A stage that
ends `pending: needs a session that can spawn subagents` also ends the session.

---

## Fix rounds

At most two fix rounds, counting a CI fix, so at most three review rounds per resolve. Fix
rounds spent are the `changes requested` rounds in `review.md`, plus the Journal's `ci`
entries, made after the latest `decision` entry starting `resolved:` (so resolving gives a
fresh budget). Count before you store the new round or write the new `ci` entry. A round
requests changes only for a ❌ or ⚠️; ℹ️ and ❓ alone approve, as follow-ups.

When a round requests changes and two fix rounds are already spent, block the work. Running
out of rounds never makes an open finding acceptable; on resolve the user can accept it, and
implement records it as `Declined: accepted by the user`.

---

## Deliverables

The Plan's Delivery says where each deliverable goes and in what state. Each kind of output is
prepared in one place and delivered one way; a piece of work can have several.

| Output | implement prepares it in | Delivered by |
|---|---|---|
| code or infra changes | a worktree on `work/<slug>` (`scripts/worktree.py`) | raise-pr, then CI |
| a document | `prepared/` | writing it unchanged to the brain, Notion or wherever Delivery names |
| proposed actions (mail, messages, labels, records) | `prepared/actions.md` | applying each action as written, then re-reading its target |
| a draft issue set | `prepared/issues.md` | work creates the epic if needed, the issues and their links, and writes the epic's index |
| a decision record | `prepared/decision.md` | work has the user confirm a recommendation, then posts it on the tracked issue, closes it and updates the epic's index; with no issue, work copies it to `decision.md` in the work directory as the deliverable |

Follow-ups from any work become tracker issues or a list in Result, never queued work.

A decomposition writes two types of issue. A delivery issue can be built on its own. A decision
issue holds a question the Brief left open; it blocks the issues that depend on its answer, so
work's epic search shows what can be taken next. Each decision issue is later worked as its own
piece of work whose outcome is a decision: refine settles it with the user when they can
decide now; otherwise implement investigates and recommends, and the user confirms at
delivery.

### Epic index

A decomposition's issues go under the Brief's epic, or under a new epic it creates. On Jira an
epic is an Epic issue; on GitHub it is a tracking issue whose sub-issues are the decomposition's
issues. Before creating one, search for an epic with the same title so a re-run doesn't make
two. Keep one comment on the epic as its index, so a fresh session can orient without reading
every issue; if the epic already has one, edit it. Never rewrite the epic's description.

```markdown
## Index

Decisions so far:
- <decision issue title> (<link>): <the answer in one line>

Open decisions: <decision issue titles with links, or "none">
Out of scope: <what the decomposition ruled out>
```

The decompose delivery writes it; each decision delivery moves its issue from Open decisions to
Decisions so far by editing the same comment, then re-reads it.

---

## Result

Written by work when the work ends. It is what a person, the tracked issue and a later
chief-of-staff run read.

```markdown
# Result: <title>

Outcome: done | cancelled
Delivered: <what, with links: the PR, the document, the actions, the issues; or "nothing
needed" and the evidence>
CI: <passed | failed: <check> | still running | unknown | none>   (PR work only)
Risk: <level>: <reason, from the approving round>
Not verified: <what and why, or "nothing">
Follow-ups: <items or tracker links, or "none">
Cancelled because: <cancelled work only>
```

Follow-ups come from the Journal's `discovery` entries and the approving round's open ℹ️ and
unanswered ❓ findings. Not verified comes
from the Journal and raise-pr's `Not verified`. With no PR (`no remote`), Delivered names the
branch and says how to publish it. After writing it, set `item.md`'s `summary` to the outcome
delivered. If the work is done and has a tracked issue (`tracking`, else an issue `source`),
post the Result as a comment on it and re-read it: working on an issue authorises reporting
back to it. Posting a Result doesn't close the issue; close it only when the Brief's outcome is
what finishes it. Leave out brain paths, which are private; say "a document in the brain"
instead. For cancelled work, ask before
posting. For a decision, the posted `decision.md` is that comment; don't post a second one.

---

## Rules for the work skill

- **Re-read after every external write** (a tracker issue or comment, a PR, a brain file) to
  confirm it happened as intended.
- **Hard stops.** Ask the user, or block the work, before anything destructive, irreversible or
  visible to others that the Brief's outcome and scope don't imply. These are implied by the
  work itself: claiming the tracked issue and releasing the claim on cancel, delivering the
  approved deliverables the Brief's Outcome names, as the Plan's Delivery sets out, creating a
  decomposition's epic and epic index, posting a decision on its issue and closing it,
  updating the epic index, and posting the Result to the tracked issue.
- **Deliver what was reviewed.** Delivery applies the reviewed version unchanged; any change
  goes back to review.
- **Never review in-session.** plan and review spawn fresh-context reviewers. If they can't,
  the stage is pending, not done.
