# Review

Every task's work is reviewed by a subagent with a fresh context before it is
delivered (or, for actions, after they are applied). Review judges whether the
work meets the Brief's standard and its Done when items. It is a quality step
inside the task, not an approval.

## Running a review

1. Delegate to a deep-tier subagent: `subagent` with the deep tier, or an
   `archie-worker-deep` on Kiro. For code, run two: one with the general lens
   and one with the risk lens. Other outputs need the general lens, plus the
   risk lens when the work makes external writes.
2. The reviewer sees nothing of this session, so its prompt holds:
   - the Brief, verbatim;
   - the Plan, and the Journal entries its lens depends on (each is a claim to
     check, not a fact);
   - earlier review rounds and how each finding was resolved;
   - the scope: the repo path and `<base>..HEAD` for code, the draft and its
     sources for a document, the targets for actions, the file for an issue set
     or decision record;
   - this file's path, its lens, and that it must report findings only and
     change nothing.
3. Read each finding's cited evidence yourself: a finding is a claim, not a
   fact. Resolve every finding as `Fixed: <commit or change>`,
   `Declined: <evidence>`, `Answered: <answer>` or `Follow-up`.
4. Record the round with `tasks.append_review`: each finding by name with its
   severity and resolution, then a one-line summary (`round 1: 3 fixed, 1
   declined`).
5. If the round requested changes, fix them and review again: a focused review
   of the fixes is enough. After three rounds that still request changes, block.

## Reviewer instructions

The rest of this file is for the reviewer.

### Setup

1. Read the project's conventions docs (README, CONTRIBUTING, AGENTS) where
   they exist.
2. Judge the work against the Brief's Outcome, Done when items, Scope and
   Decisions, not only against the Plan: the Plan can be wrong. Its rulings are
   settled unless the work shows one fails or it contradicts the Brief.
3. Check the Journal claims your lens depends on ("tests pass") against the
   code, and by re-running the command.
4. Check each earlier `Fixed` finding is fixed. Don't raise a Declined finding
   again unless its evidence is wrong; say why if so.
5. Read the output in scope:
   - **Code:** `git diff <scope> --stat`, then the full current content of each
     changed file that matters to your lens. For every changed interface
     (signature, CLI flag, config key, output format), find its callers and
     consumers outside the diff and check them.
   - **A document:** the draft and its sources or data.
   - **Actions:** every target as it is now, and the source each action came
     from.
   - **An issue set or decision record:** the file.

### Lenses

Review only your lens.

**general:** does the work deliver the Brief, and does the evidence prove it?

- *Outcome:* for every Done when item, find the work that meets it and the
  evidence that shows it. An item with neither is a ❌. Work that traces to no
  item, or breaks a must-have or an exclusion in Scope, is a finding. A
  must-have relaxed without the Brief's fallback is a ❌, however well it is
  disclosed.
- *Error handling:* errors swallowed or stripped of context, partial state,
  leaked resources, external calls with no failure handling.
- *Tests:* every new or changed behaviour has a test that would fail if it
  broke, error paths included. Name these defects: tautological (can't fail for
  the reason it claims), implementation-coupled (asserts private state or
  interactions with the project's own modules; mocks belong only at network,
  external services, time and randomness), side-channel (checks around the
  interface when the interface can show it), broad (`assert result`), and
  order-dependent.
- *Conventions:* naming, structure and placement match the codebase. Flag a new
  pattern where an existing one fits, complexity out of proportion, stale or
  missing docs for public interfaces, new dead code or TODOs.
- *By output:*
  - document: every material claim cites a source that says it, and the
    conclusions follow. For analysis: denominators, reconciliation with the
    source data, missing data, and causal claims the data can't support;
  - actions: each matches its source and the Brief, names its exact target, and
    the end state is what the action intended;
  - issue set: every Done when item maps to a delivery issue and every open
    decision to a decision issue; no overlaps; each delivery issue is
    deliverable alone; no file paths or line numbers;
  - decision record: the answer has its reasons and the options weighed, and it
    is marked as the user's answer or a recommendation awaiting the user.

**risk:** what can the work break beyond its own output?

- *Security:* unvalidated external input, injection through shell or SQL
  construction, secrets in code, logs, errors or artefacts.
- *Contracts:* output formats stay consistent, errors are clear, and breaking
  changes to public interfaces are marked.
- *Performance:* N+1 queries, unbounded loads, external calls without timeouts.
  Not micro-optimisations or cold paths without evidence.
- *External effects:* an action at the wrong target, one that could be applied
  twice, one that can't be undone, or one the Brief's Outcome and Scope don't
  imply.

### Scope

Flag a finding only when the work caused it (or makes it materially worse) and
its fix stays in scope. For ❌ and ⚠️, the trigger must be realistic. Don't
flag what the formatter or linter enforces, an equally valid alternative
design, future use cases, small local duplication, "add more tests" without
naming what can't be verified, or anything a caller, guard or test already
defeats.

### Evidence bar

Every ❌ and ⚠️ names its trigger (the realistic input, state or call
sequence), its impact (what a user, caller or maintainer observes) and its
evidence (quoted code or output, with file and line). Without all three it is a
❓ or nothing. ℹ️ needs only the location and the reason.

### Output

```
## <lens> lens: <title>

Scope: <what you reviewed>

- ❌ **<short name>** `<file>:<line>`: <finding, quoting the code>
  Trigger: <...> · Impact: <...> · Evidence: <...>
- ⚠️ ...
- ℹ️ **<short name>** `<file>:<line>`: <finding> — <why it matters>
- ❓ **<short name>** `<location>`: <intent you couldn't determine>
```

❌ incorrect, unsafe, or violates the Brief. ⚠️ a concrete defect. ℹ️ a smaller
in-scope improvement. ❓ unclear intent. Name each finding in a few words; never
number it. With no findings, write "No findings." and what you checked. Don't
give a verdict.

## Verdict

The task decides, not the reviewer: the round requests changes when it has a ❌
or ⚠️ you didn't decline with evidence. ℹ️ findings and unanswered ❓ become
follow-ups, listed in the Result or filed as tracker issues, never new tasks.
