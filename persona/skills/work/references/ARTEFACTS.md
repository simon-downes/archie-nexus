# Work artefacts

The layout, formats and shared rules for the work skills: refine, plan, implement and review,
which the `work` skill ties together.
Each skill reads the artefacts it needs and writes one. Code is delivered through the generic
`raise-pr` skill, which only reads the artefacts. This file is the only
definition of the formats; the skills point here instead of restating them.

---

## Layout

One brain directory per piece of work:

```text
projects/<project>/work/<slug>/
  item.md      the work's brain entry: status in the frontmatter, the request as the body
  brief.md     refine
  plan.md      plan
  journal.md   implement, append-only
  review.md    review, append-only
  result.md    whoever sets done or cancelled
  issues.md    decompose only: the draft issue set (an output, like code in a worktree)
```

- `<project>`: an existing `projects/<name>/` the work belongs to (`archie` for archie-nexus),
  else the repo name, else `general`.
- `<slug>`: two to four lowercase hyphenated words, unique across projects. Find a piece of
  work by globbing `projects/*/work/<slug>/item.md` with the brain root (`~/.nexus/brain`) as
  the search path. Its git branch is `work/<slug>`.
- Only `item.md` has frontmatter, so only it is indexed by `brain_search`. The other files are
  plain markdown with no frontmatter.

Each file becomes a `work_items` column in roadmap item 2: the `item.md` frontmatter fills the
scalar columns, its body fills `request`, and each other file fills the column of its name.

---

## item.md

```markdown
---
name: <title, under 70 characters>
summary: <one line: the outcome wanted; on done, the outcome delivered>
tags: [work, <project>]
status: refine
status_reason: ''
source: <jira:FOO-123 | github:org/repo#12 | brain:<path>; omit when the work came from a prompt>
workspace: <repo path, such as /workspace/archie-nexus; omit for work outside a repo>
---

# Request

<the ask, verbatim>
```

- The body is the request. Never edit it.
- Change only frontmatter lines, with `edit`, and re-read the file first: the brain rewrites the
  frontmatter on every write (it sets `updated` and may re-quote values). Quote a value that
  contains `: ` or starts with a YAML special character, or the edit is rejected.
- Only one piece of work per `source` may be active (not done or cancelled).

---

## Status

| Status | The stage that runs next | Set by |
|---|---|---|
| `refine` | refine | refine, on creating the item |
| `plan` | plan | refine; a resolving refine |
| `implement` | implement | plan; review (changes requested, or CI failed); a resolving refine |
| `review` | review | implement |
| `blocked` | refine, in resolve mode | any stage that can't finish |
| `done` | nothing | review, after delivery |
| `cancelled` | nothing | refine, in cancel mode |

```text
refine → plan → implement → review → done
                     ↑          │ changes requested (at most two fix rounds)
                     └──────────┘
any active status → blocked → the stage the resolving refine sets
any status → cancelled
```

- `status` is the stage that runs next, not a progress flag. `status_reason` explains it, for
  example `fix round 1: 3 findings` or why the work is blocked. Set it to `''` when nothing
  needs explaining.
- Each skill sets the next status as its last write, then reads the Plan's `Run`:
  - `combined`: run the next skill in this session.
  - `staged`: stop, and give the user the next prompt: `continue <slug>` (the work skill) or
    `run <stage> on <slug>`, in a new session.
- A stage that must wait for a session able to spawn subagents leaves its status, sets
  `status_reason` to `<stage> pending: needs a session that can spawn subagents`, stops, and
  gives the user the same prompt for such a session.
- refine has no Plan to read yet, so it always continues into plan.

---

## Shared rules

Every work skill follows these.

- **Artefacts are the only input.** Don't rely on the conversation: whatever a later stage
  needs goes into an artefact.
- **Never review in-session.** A Plan or a change is always reviewed by fresh-context
  subagents (plan, review). A session that can't spawn them leaves the stage pending and stops.
- **Decide; don't ask.** Only refine asks the user. In every other stage, each uncertainty is a
  decision: take the conventional, reversible option that follows the existing patterns, and
  record it (a Plan ruling or a Journal `decision`).
- **Research only what changes a decision**, using the cheapest evidence that settles it: the
  code, a manifest, the docs. Otherwise record the assumption and let a Verify test it.
- **Never invent a fact.** Write `TBD` and an open question instead of guessing a path, flag,
  API, number or name.
- **Done means verified.** A step is done when you saw its check pass. Report everything else
  as not verified.
- **Re-read after every external write** (a tracker issue or comment, a PR, a Notion page, a
  brain file) to confirm it happened as intended.
- **Hard stops.** Block the work instead of going on when:
  - an action is destructive, irreversible, or visible outside the work branch and its PR, and
    the Brief doesn't authorise it;
  - three meaningfully different approaches to one problem have failed;
  - a discovery invalidates the work (it already exists, or a constraint makes the outcome
    impossible).
  In refine, which is interactive, ask the user instead.
- **Blocked.** When a stage can't finish, set `status: blocked` and a `status_reason` that a
  person can act on, append a Journal `problem` entry if `journal.md` exists, tell the user to
  say "resolve <slug>", and stop.
- **Re-runs.** A stage may be re-run after a crash or interruption. Each skill reconciles what
  already exists before it starts.

---

## Kinds of work

There is no kind field. The Brief's outcome implies the kind, and the Plan states it.

| Kind | implement uses | Verify means | Delivered by |
|---|---|---|---|
| code or infra | a worktree; the `python` and `terraform` skills | tests, lint, `tofu plan` output | review, after approval: a PR through `raise-pr`, then CI |
| research | the `research` skill | the question is answered and every claim is cited | implement: a document in the brain or Notion |
| ops (mail, Slack, todos) | plugin tools | each write matches its source | implement: the external writes |
| decompose | a tracker plugin, read-only | every requirement maps to an issue, no two issues overlap, each is deliverable alone | review, after approval: the issues in `issues.md` created in the tracker |

Decompose writes each issue with a problem, an outcome and acceptance checks, and the
tracker's own links (epic membership, "blocks" links, sub-issues). Refuse to write a weak issue:
one that lacks these becomes an open question instead. Follow-ups from any kind become tracker
issues or a list in Result, never queued work.

---

## Brief

Written by refine. The Brief is ready when nothing still open would change the outcome.

```markdown
# Brief: <title>

## Problem and outcome

<2-4 sentences: what is wrong or missing, and what is true when the work is done.>

## Context

<Links (source issue, docs, code paths) and facts found while refining. For an external ticket,
link it and record only what refine added; don't copy the ticket.>

## Scope

In: <what the work covers>
Out: <explicit exclusions>

## Requirements

- R1: <observable behaviour or a real constraint>
  - Check: <the test, command or observation that shows it is met>

## Decisions

- Q1: <question> → <answer> (user)
- <a decision refine made that changes the outcome> (refine)
```

- Each requirement states behaviour or a constraint, not a technique. Use a number or a named
  mechanism instead of an unmeasured adjective (fast, secure, robust). If you can't picture
  the check, the requirement isn't decided yet.

---

## Plan

Written by plan, and revised by plan while its review runs. Once plan hands on, it is final
until a re-plan, which replaces the file and starts it with `Re-planned <YYYY-MM-DD>: <why>`.

```markdown
# Plan: <title>

Size: small | standard | large
Kind: code | research | ops | decompose
Run: combined | staged

## Approach

<One paragraph: the strategy, and the existing files or patterns it follows.>

## Rulings

- D1: <what> — <why, tied to this work> — <cost if wrong>

## Steps

### M1: <deliverable>

- Covers: R1, R2
- Approach: <files, the pattern to follow (a file to open), gotchas>
- Test seam: <the public boundary the tests exercise>
- Verify: <exact command or observation, and what passing looks like>

### M2: <deliverable>

- Covers: R3
- Verify: <...>

## Risks

- <assumptions still to confirm, suspected work>

## Plan review

- Pass 1: <n ❌, n ⚠️, n ℹ️>. Fixed: <what>. Rejected: <finding> — <reason>.
- Pass 2: <...>, only when pass 1 fixed a ❌.
```

| Size | Looks like | Process |
|---|---|---|
| small | one step in one area, low risk | one-step Plan; review uses the `general` lens unless a `risk` trigger applies; `Run: combined` |
| standard | a few steps, or a public interface | the full flow; `Run: combined`, or `staged` when the work is long or risky |
| large | many steps, or several deliverables | `Run: staged`, or a decomposition |

Every Plan, whatever its size, is reviewed by a subagent before implement starts.

Plan rules (plan's reviewer checks the Plan against these):

- Every requirement is covered by a step, and every step covers a requirement.
- Each step is a vertical slice: one observable deliverable through every layer it touches. A
  layer-only step is allowed only when labelled `prefactor`. M1 is the tracer bullet: the core
  behaviour end to end, as thin as possible.
- Outline every step with its deliverable, Covers and Verify. Detail only M1 (Approach and Test
  seam). implement details each later step when it reaches it, and records those choices as
  Journal `decision` entries.
- Verify is exact: `scripts/dev test tests/test_ls.py -k json` passes. Never "test it".
- A ruling settles a choice between materially different approaches: a library, where code
  lives, a pattern, a behaviour. A why that fits any project ("simpler", "best practice") is not
  a reason. Exact API calls and option names are left to implement.
- Every file, module and dependency the plan names exists or is marked new.

---

## Journal

Append-only. implement writes most entries; refine's resolve mode, review's delivery and a
stage that blocks add their own. Short, dated entries that record what happened, including approaches
that failed and why. It is the handoff to a later fix session and the source for Result.

```markdown
## <YYYY-MM-DD HH:MM> · <tag> · <session id>

<1-5 lines>
```

- Tags: `done`, `decision`, `problem`, `deviation`, `discovery`, `review round`.
- The session id is `$ARCHIE_SESSION_ID`. Item 2 uses it to find a piece of work's past
  sessions.
- The first entry of a code piece of work is a `decision` that records the setup: branch,
  worktree, base, check commands, checks already failing, and setup leftovers (untracked files
  or directories that setup or the checks created or copied).
- Append with `edit` on the last lines, or rewrite the whole file with `write`; never drop or
  change an earlier entry. The same applies to `review.md`.
- A `done` entry names the step, the Verify command and its result, and the commit.
- A `deviation` records where reality disagreed with the Plan and what was done instead.
- A `review round` entry ends every fix round, CI fixes included, and summarises it: `round 1:
  3 fixed, 1 declined`.
- A `decision` entry starting `resolved:` is written by refine's resolve mode and says what the
  next stage must do. A stage whose `status_reason` starts `resolved:` reads the latest such
  entry first and follows it.

---

## Review

Written by review, append-only, one section per round, headed `## Round <N>: <verdict> ·
<YYYY-MM-DD HH:MM>` with the verdict `approved`, `changes requested` or `blocked`. The time lets
a stage tell whether Journal entries came after the round. implement adds resolutions under
the findings.

```markdown
## Round 1: changes requested · 2026-12-07 14:05

Scope: <base sha>..<head sha> · Lenses: general, risk

- R1-1 ❌ `path/to/file.py:42`: <finding, quoting the code>
  Trigger: <...> · Impact: <...> · Evidence: <...>
  - Fixed: <sha>
- R1-2 ℹ️ `path/to/file.py:80`: <finding> — <why it matters>
  - Declined: <evidence>
- R1-3 ❓ `Plan M2`: <intent the reviewer couldn't determine>
  - Answered: <answer>

## Round 2: approved · 2026-12-07 15:20

Scope: <...> · Lenses: general
Risk: <low | medium | high | severe>: <the worst failure the change can still cause, and what limits it>
```

- Severities: ❌ incorrect, unsafe, or violates a requirement; ⚠️ a concrete defect; ℹ️ a smaller
  in-scope improvement (duplicated logic that can drift, dead code, a stale doc); ❓ unclear intent.
- Resolutions: `Fixed: <sha>` and `Declined: <evidence>` close a finding. `Answered: <answer>`
  closes a ❓. `Blocked: <reason>` blocks the work. A finding's last resolution counts: after
  blocked work is resolved, implement adds a new resolution under the `Blocked:` one.
- Verdict: a round is `changes requested` when it raises any ❌, ⚠️ or ℹ️, and `approved`
  otherwise. ❓ alone never requests changes.
- Fix rounds: at most two, counting a fix for a CI failure. Count them as the Journal's
  `review round` entries after the latest `decision` entry that starts `resolved:`, so
  resolving blocked work gives it a fresh budget. review uses this count for review and CI. The
  round after the second fix round is `approved` if no ❌ remains, and `blocked` if one does.
- An approving round's open findings, including unanswered ❓, go to Result's follow-ups.
- A later round reads earlier rounds and doesn't raise a Declined finding, or one a `resolved:`
  Journal decision accepts, again unless its evidence is wrong.
- Risk, on the approving round: **low** (narrow, no credible failure path that matters, easy to
  notice and revert), **medium** (a reachable failure with limited impact; the default for
  ordinary code), **high** (a credible failure on a critical path, with sensitive data, or
  affecting many users), **severe** (a reachable path to an outage, data loss or a security
  exposure).

---

## Result

Written by whoever sets `done` or `cancelled`. It is what a person, the source issue and a
later chief-of-staff run read.

```markdown
# Result: <title>

Outcome: done | cancelled
Delivered: <what, with links: the PR, the document, the issues>
CI: <passed | failed: <check> | still running | none>   (PR work only)
Not verified: <what and why, or "nothing">
Follow-ups: <items or tracker links, or "none">
Cancelled because: <cancelled work only>
```

After writing it, set `item.md`'s `summary` to the outcome delivered. If `source` is set and
the work is done, post the Result as a comment on the source issue through its tracker plugin
and re-read it: working on an issue authorises reporting back to it. Leave out brain paths,
which are private; say "a document in the brain" instead. For cancelled work, ask before
posting.
