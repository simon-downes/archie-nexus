# Plan

The Plan is how the task will reach the Brief's Outcome. Write it with
`tasks.write_plan` before doing the work, and check it against the checks below
before you start. Replace it only when re-planning, and say why at the top.

## Format

```markdown
# Plan: <title>

Re-planned <YYYY-MM-DD>: <why>        (a re-plan only)

## Approach

<One paragraph: the strategy, and the existing files or patterns it follows.>

## Rulings

- <short name>: <what> — <why, tied to this work> — <cost if wrong>

## Steps

### <step name: the deliverable, in a few words>

- Covers: <the Brief's Done when names>
- Output: <what the step produces and where it is kept until delivery>
- Approach: <files or sources, the pattern to follow, gotchas>
- Test seam: <the public boundary the tests exercise (code only)>
- Verify: <exact command or observation, and what passing looks like>

## Delivery

- <deliverable>: <where it goes and in what state, from the Brief's Outcome> — Verify:
  <how to confirm it arrived as reviewed> — Re-run: <how a repeat avoids duplicating it>

Whole outcome: <a final Verify, when the step checks don't add up to the Outcome>

## Risks

- <assumptions still to confirm, suspected work>
```

A small task gets one step and a short Delivery; keep every heading that has
content.

## Outputs

| Output | Verify means | Delivered by |
|---|---|---|
| code or infra changes | tests, lint, `tofu plan` output | a PR, then CI (`code.md`) |
| a document | the Brief's Done when standard; every material claim cites a source that says it; figures reconcile with the source data | writing the reviewed draft to its destination (`document.md`) |
| actions | each action matches its source and the Brief, by exact target | applying it, then reading each target back (`actions.md`) |
| a draft issue set | every Done when item maps to a delivery issue and every open decision to a decision issue | creating the issues and links (`issues.md`) |
| a decision record | the answer, reasons, options weighed and what it unblocks | writing it where the Brief says (`decision.md`) |

## Rules

- Every Done when item is covered by a step, and every step covers one.
- Name rulings, steps and Done when items; never number them.
- Each step makes verifiable progress, follows its dependencies, and takes the
  riskiest uncertainty first.
  - Code: vertical slices, one observable deliverable through every layer it
    touches, the first step the core behaviour end to end as thin as possible. A
    layer-only step is allowed only when labelled `prefactor`. A wide mechanical
    change (a rename across the codebase) goes expand–contract: add the new form
    beside the old, migrate call sites in batches that keep the checks green,
    then remove the old form.
  - Investigation: inputs validated, then evidence, then synthesis.
- A step may hold a decision point when the choice needs evidence the work will
  produce: name the options, the evidence that decides, and the limits.
- Detail the first step; outline later steps (Covers, Output, Verify) and
  detail each when you reach it.
- Steps prepare; Delivery publishes. Steps keep artefacts where they can be
  reviewed and make no consequential external write. Actions are the exception:
  their steps are the delivery (`actions.md`).
- Verify is exact: `scripts/dev test tests/test_ls.py -k json` passes, never
  "test it". Don't pin details later steps change, such as a test count.
- A ruling settles a choice between materially different approaches (a
  library, where code lives, a pattern, a behaviour), with a reason tied to this
  work. "Simpler" or "best practice" alone is not a reason.
- Every file, module and dependency the Plan names exists or is marked new.

## Checks before starting

Read the Plan as if you were meeting it fresh with only the Brief and the code:

- **Brief fit.** Nothing changes the Outcome, Scope, must-haves or exclusions,
  contradicts a Decision, or takes an action the Outcome and Scope don't imply.
- **Unresolved decisions.** For the first step: would you still have to choose
  a library, decide where code lives, invent a pattern, or decide a behaviour
  the user would notice? Settle each now as a ruling or a decision point. For
  later steps, settle only choices that change the outcome.
- **Codebase claims.** The named files, patterns, dependencies and check
  commands exist.
- **Failure handling.** Each external call or multi-step write has a named
  response to failure, and each external write says how a re-run avoids
  duplicating it.
- **Coherence.** The Approach, rulings and steps agree; suspected work sits in
  Risks.

If the Brief itself can't be planned (a Done when item nobody could check, two
that contradict, an open question that changes the outcome), block with that
question.
