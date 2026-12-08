# Plan format

The format and rules for a Plan. plan writes to it, and the plan reviewer checks against it.

---

## Template

```markdown
Status: complete | blocked: <why, or the open questions>

# Plan: <title>

Re-planned <YYYY-MM-DD>: <why>        (a re-plan only)
Size: small | standard | large

## Approach

<One paragraph: the strategy, and the existing files or patterns it follows.>

## Rulings

- <short name>: <what> — <why, tied to this work> — <cost if wrong>

## Steps

### <step name: the deliverable, in a few words>

- Covers: <the Brief's Done when names>
- Output: <what the step produces and where it is kept until delivery>
- Approach: <files or sources, the pattern to follow (a file to open), gotchas>
- Test seam: <the public boundary the tests exercise (code only)>
- Verify: <exact command or observation, and what passing looks like>

### <next step name>

- Covers: <...>
- Output: <...>
- Verify: <...>

## Delivery

- <deliverable>: <where it goes and in what state, from the Brief's Outcome> — Verify:
  <how to confirm it arrived as reviewed>

Whole outcome: <a final Verify of the prepared work, run before review, when the step checks
don't add up to the Brief's outcome>

## Risks

- <assumptions still to confirm, suspected work>

## Plan review

- Pass 1: <counts by severity>. Fixed: <what>. Rejected: <finding> — <reason>.
- Pass 2: <...>, only when pass 1 fixed a ❌.
```

---

## Size

| Size | Looks like |
|---|---|
| small | one step in one area, low risk |
| standard | a few steps, or a public interface |
| large | many steps, or several deliverables |

## Outputs, Verify and Delivery

The pipeline never needs to know what kind of task it runs. It needs to know what each step
produces, how that is verified, and where it is delivered. A task can produce any mix:

| Output | Verify means | Delivered by |
|---|---|---|
| code or infra changes on the work branch | tests, lint, `tofu plan` output | a PR, then CI |
| a document (research, analysis, writing) | the standard the Brief's Done when sets: every material claim cites a source that says it; figures reconcile with the source data | writing the reviewed draft to its destination |
| proposed actions (mail, messages, labels, records) | each action matches its source and the Brief; the set is concrete: target, action, content | applying exactly that set, then re-reading each target |
| a draft issue set (a decomposition) | every Done when item maps to a delivery issue and every open decision to a decision issue that blocks what depends on it; no two overlap; each delivery issue is deliverable alone, states its out of scope, and names no file paths or line numbers | creating the issues and their links |
| a decision record | the answer, its reasons, the options weighed and what it unblocks; with `Decides: the user (decided)` it is the user's answer from the Brief, otherwise a recommendation for the user to confirm | the user's confirmation, then posting it |

---

## Rules

- Every Done when item in the Brief is covered by a step, and every step covers one.
- Refer to rulings, steps and Done when items by name, never by a number or id: a name still
  means something when it is quoted in a PR, a Journal or a chat.
- Each step makes meaningful, verifiable progress towards the outcome, follows its
  dependencies, and takes the riskiest uncertainty early. For code, that means vertical slices:
  one observable deliverable through every layer it touches, the first step the core behaviour
  end to end as thin as possible. A layer-only code step is allowed only when labelled
  `prefactor`. A wide mechanical change (a rename or retype whose call sites span the codebase)
  is sequenced expand–contract instead: add the new form beside the old, migrate the call sites
  in batches that each keep the checks green, then remove the old form. Investigative work
  sequences by what it must learn first: inputs validated, then evidence, then synthesis.
- A step may hold a decision point when the choice needs evidence the work will produce (the
  cause of a latency rise): name the options, the evidence that decides between them, and the
  limits. That is a ruling made later, not an open question.
- Outline every step with its Covers, Output and Verify. Detail only the first (Approach, and
  Test seam for code). Whoever implements details each later step when it reaches it.
- Steps prepare; Delivery publishes. A step keeps its output where it can be reviewed (the work
  branch, a draft, a proposed action set) and makes no consequential external write. Reads,
  and reversible intermediate writes the work needs, are fine; a step that makes one names it
  and says how a re-run avoids duplicating it.
- Verify is exact: `scripts/dev test tests/test_ls.py -k json` passes. Never "test it". Don't
  pin details later steps will change, such as a test count: "all pass, including the new
  test for hidden entries" holds up.
- A ruling settles a choice between materially different approaches: a library, where code
  lives, a pattern, a behaviour. A why that fits any project ("simpler", "best practice") is not
  a reason. Exact API calls and option names are left to implementation.
- Every file, module and dependency the Plan names exists or is marked new.
- Delivery says, for each external write, how a re-run avoids duplicating it.
