# Plan format

The format and rules for a Plan. plan writes to it, and the plan reviewer checks against it.

---

## Template

```markdown
Outcome: complete | blocked: <why, or the open questions>

# Plan: <title>

Re-planned <YYYY-MM-DD>: <why>        (a re-plan only)
Size: small | standard | large
Kind: code | research | ops | decompose | decision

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

---

## Size

| Size | Looks like |
|---|---|
| small | one step in one area, low risk |
| standard | a few steps, or a public interface |
| large | many steps, or several deliverables |

## Kind

The Brief's outcome implies the kind. Verify means something different for each:

| Kind | Verify means |
|---|---|
| code or infra | tests, lint, `tofu plan` output |
| research | the question is answered and every claim cites a source that says it |
| ops (mail, Slack, todos) | each write matches its source, and re-reading the target shows it |
| decompose | every requirement maps to a delivery issue and every open decision to a decision issue that blocks what depends on it; no two overlap; each delivery issue is deliverable alone, states its out of scope, and names no file paths or line numbers |
| decision | the answer is recorded with its reasons, the options weighed and what it unblocks; with `Decides: the user (decided)` it is the user's answer from the Brief, otherwise it is a recommendation for the user to confirm |

---

## Rules

- Every requirement in the Brief is covered by a step, and every step covers a requirement.
- Each step is a vertical slice: one observable deliverable through every layer it touches. A
  layer-only step is allowed only when labelled `prefactor`. M1 is the tracer bullet: the core
  behaviour end to end, as thin as possible.
- A wide mechanical change (a rename or retype whose call sites span the codebase) can't be
  sliced vertically. Sequence it expand–contract instead: add the new form beside the old,
  migrate the call sites in batches that each keep the checks green, then remove the old form.
- Outline every step with its deliverable, Covers and Verify. Detail only M1 (Approach and Test
  seam). Whoever implements details each later step when it reaches it.
- Verify is exact: `scripts/dev test tests/test_ls.py -k json` passes. Never "test it". Don't
  pin details later steps will change, such as a test count: "all pass, including the new
  test for R2" holds up.
- A ruling settles a choice between materially different approaches: a library, where code
  lives, a pattern, a behaviour. A why that fits any project ("simpler", "best practice") is not
  a reason. Exact API calls and option names are left to implementation.
- Every file, module and dependency the Plan names exists or is marked new.
- A step that writes outside the repo (tracker issues, messages, documents) says how a re-run
  avoids duplicating the write.
