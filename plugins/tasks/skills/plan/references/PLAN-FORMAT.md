# Plan format

The format and rules for a task's Plan. plan writes to it, the plan reviewer checks against
it, and the build and task skills keep it true while they work. The Plan lives in the task's
`plan.md` working file only, never in a repo or the brain.

---

## Template

```markdown
# Plan: <task title> (T-<id>)

Re-planned <YYYY-MM-DD>: <why>        (a re-plan only)
Size: small | standard | large
Work: <repo> · worktree <path> · branch <branch> · base <base branch> @ <short sha>   (code only)

## Approach

<One paragraph: the strategy, and the existing files or patterns it follows.>

## Baseline

(code only)
- Check commands: <test, lint, format, types, as the repo documents them>
- Setup: <the commands run in the worktree>
- Setup leftovers: <untracked files setup created or copied, or none>
- Failing before this work: <checks that already fail, or none>
- Left out: <uncommitted changes in the operator's checkout that the work doesn't include>

## Rulings

- <short name>: <what> — <why, tied to this work> — <cost if wrong>

## Milestones

### [ ] <milestone name: the deliverable, in a few words>

- Covers: <the Brief's Done when names>
- Output: <what it produces and where it is kept until delivery>
- Approach: <files or sources, the pattern to follow (a file to open), gotchas>
- Test seam: <the public boundary the tests exercise (code only)>
- Verify: <exact command or observation, and what passing looks like>
- Outcome: <filled when done: the evidence, the commit, anything left out>

### [ ] <next milestone name>

- Covers: <...>
- Output: <...>
- Verify: <...>
- Outcome:

## Delivery

- <deliverable>: <where it goes and in what state, from the Brief's Outcome> — Verify: <how to
  confirm it arrived as reviewed> — Re-run: <how a repeat avoids duplicating it>

Whole outcome: <a final Verify of the prepared work, run before review, when the milestone
checks don't add up to the Brief's Outcome>

## Deviations

- <what changed from the Plan, why, and what it affects>

## Risks

- <assumptions still to confirm, suspected work, review findings left open>

## Plan review

- Pass 1: <counts by severity>. Fixed: <what>. Rejected: <finding> — <reason>.
- Pass 2: <...>, only when pass 1 fixed a ❌.
```

A small task gets one milestone and a short Delivery; keep every heading that has content.

### Several issues

When the task has several source issues, Approach, Baseline and shared Rulings stay at the top,
and each issue gets a section, in the order it runs:

```markdown
## Issue: <#123 | FOO-123> <issue title>

Branch: <branch> · PR base: <the base branch, or the previous issue's branch when stacked>

### [ ] <milestone name>
...

Delivery: <its PR and its PR-link comment on the issue>
```

---

## Size

| Size | Looks like |
|---|---|
| small | one milestone in one area, low risk |
| standard | a few milestones, or a public interface |
| large | many milestones, or several deliverables or issues |

## Outputs, Verify and Delivery

A task can produce any mix of these:

| Output | Verify means | Delivered by |
|---|---|---|
| code or infra changes on the task branch | tests, lint, `tofu plan` output | a PR, then CI (the build skill) |
| a document (research, analysis, writing) | the standard the Brief's Done when sets: every material claim cites a source that says it; figures reconcile with the source data | writing the reviewed draft to its destination (the task skill's `document.md`) |
| actions (mail, messages, labels, records) | each action matches its source and the Brief, by exact target | applying it, then reading each target back (the task skill's `actions.md`) |

---

## Rules

- Every Done when item in the Brief is covered by a milestone, and every milestone covers one.
- Refer to rulings, milestones and Done when items by name, never by a number or id: a name
  still means something when it is quoted in a PR or a chat.
- Each milestone makes meaningful, verifiable progress, follows its dependencies, and takes the
  riskiest uncertainty first.
  - Code: vertical slices, one observable deliverable through every layer it touches, the
    first the core behaviour end to end as thin as possible. A layer-only milestone is allowed
    only when labelled `prefactor`. A wide mechanical change (a rename or retype across the
    codebase) goes expand–contract: add the new form beside the old, migrate the call sites in
    batches that keep the checks green, then remove the old form.
  - Investigation: inputs validated, then evidence, then synthesis.
- A milestone may hold a decision point when the choice needs evidence the work will produce
  (the cause of a latency rise): name the options, the evidence that decides, and the limits.
- Outline every milestone with its Covers, Output and Verify. Detail only the first (Approach,
  and Test seam for code); detail each later one when you reach it.
- Milestones prepare; Delivery publishes. A milestone keeps its output where it can be reviewed
  (the task branch, a draft, a proposed action set) and makes no consequential external write.
  Actions are the exception: their milestones are the delivery (`actions.md`).
- Verify is exact: `scripts/dev test tests/test_ls.py -k json` passes, never "test it". Don't
  pin details later milestones change, such as a test count.
- A ruling settles a choice between materially different approaches: a library, where code
  lives, a pattern, a behaviour. A why that fits any project ("simpler", "best practice") is
  not a reason. Exact API calls and option names are left to implementation.
- Every file, module and dependency the Plan names exists or is marked new.
- Each external call or multi-step write has a named response to failure, and each external
  write says how a re-run avoids duplicating it.
- Keep it true: tick a milestone only when its Verify passed and fill its Outcome; log a
  Deviation only when a change alters scope, behaviour or a ruling.

## Checks before starting

Read the Plan as if meeting it fresh with only the Brief and the code:

- **Brief fit.** Nothing changes the Outcome, Scope, must-haves or exclusions, contradicts a
  Decision, or takes an action the Outcome and Scope don't imply.
- **Unresolved decisions.** For the first milestone: would you still have to choose a library,
  decide where code lives, invent a pattern, or decide a behaviour the operator would notice?
  For later milestones, settle only choices that change the outcome.
- **Codebase claims.** The named files, patterns, dependencies and check commands exist.
- **Coherence.** The Approach, rulings and milestones agree; suspected work sits in Risks.
