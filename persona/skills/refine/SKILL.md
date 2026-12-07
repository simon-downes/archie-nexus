---
name: refine
description: >
  Turn a request into an agreed Brief with the user: the problem, the outcome, the scope and
  checkable requirements, with every decision that changes the outcome settled. Takes a
  request (and optionally a source issue, or an existing Brief and a problem to resolve) and
  writes the Brief to a temp file for the caller. Use when asked to "refine this" or "write a
  brief for". Not for "work on ..." requests (use work), "build it" (use build-it), trivial,
  fully specified changes (just make them), or questions with a quick answer.
---

# Purpose

refine turns a request into a Brief that later work can be done from without asking anything
more. It is interactive: it asks well and rarely, and settles everything else itself. It knows
nothing about what happens to the Brief next. Its only output is the Brief file.

# When to Use

- A request needs pinning down before anyone plans or builds it.
- An existing Brief hit a problem (a blocked plan, a finding only the user can decide) and
  needs revising with the user.

# When Not to Use

- "Work on ..." or "continue <slug>": use work.
- "Build it": use build-it.
- A trivial, fully specified change, or a question: just do it, or answer it.

---

# Inputs and output

- **Inputs:** the request, verbatim; optionally a source issue (`jira:FOO-123`,
  `github:org/repo#12`) and the repo the work is in. To revise, an existing Brief and the
  problem it has to resolve.
- **Output:** the Brief, written to a new temp file (`mktemp /tmp/brief-XXXXXX.md`). Your
  reply ends with `Output: <path>`. Write nothing else: the caller decides what to do with the
  file.

---

# Workflow

## 1. Gather

Read the inputs. For a source issue, read it through its plugin (`jira`, or `gh` for GitHub).
Don't fill a weak ticket's gaps (no clear problem, outcome or acceptance checks) with guesses:
each gap is a decision for step 3. Then read what the request touches, read-only: the repo's
conventions docs (README, AGENTS, CONTRIBUTING), the code or documents involved, and the
issue's links. Never ask the user a fact you can look up.

Check it hasn't been done or turned down already. Search the code by the domain concept, not
just the request's wording, for an existing implementation. Search the brain and the tracker
for earlier decisions on the same idea, such as a roadmap's "considered and dropped" list or a
closed issue. Record where you looked, and what you found, under Context.

If the request is several independent deliverables, or a whole project to break up, use the
first question to pick one, or to make the outcome a set of tracker issues (a decomposition).
Record the others under Out, and record the epic the issues go under, if there is one.

If the request is a decision (a decision issue, or "decide whether..."), the outcome is the
recorded answer. When the user can decide now, settle it in the interview: the Brief's
Decisions hold the answer, its reasons and the options weighed, and `Decides: the user
(decided)`. When it needs investigating first, the requirements say what the investigation
must establish, and `Decides: investigation, then the user confirms`.

## 2. Revising

When given an existing Brief and a problem, start from that Brief. Work the problem through with
the user as in step 3, with a fresh budget of 10 questions. Keep every earlier decision and
Resolution entry unless the user changes it, and add the outcome as a new entry in the
`## Resolution` section (below).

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
   layout, patterns) to whoever plans the work.

## 4. Write the Brief

Write the Brief in the format below to the output file. Check it is ready first: every
requirement has a check, and nothing open would change the outcome. An item you can't settle
is a question to ask now, not a `TBD`. The one exception is a decomposition: a decision that
can't be settled in this interview (it needs investigation, other people, or the result of
earlier work) goes under Open decisions, and becomes a decision issue instead of a forced
answer. Tell the user in two or three sentences what will be
delivered, then end with the `Output:` line.

If the request turns out to be invalid (it already exists, or a constraint makes it
impossible), say so with the user, and write the Brief with `Outcome: blocked: <why>`.

---

# Brief format

```markdown
Outcome: complete | blocked: <why>

# Brief: <title, under 70 characters>

Source: <jira:FOO-123 | github:org/repo#12 | none>
Epic: <the epic a decomposition's issues go under, or none>
Decides: <a decision only: the user (decided) | investigation, then the user confirms>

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

- Q1: <question> → <answer> — <the user's reason, if they gave one> (user)
- <a decision refine made that changes the outcome> — <why> (refine)

## Open decisions

- O1: <the question> — <why it can't be settled now> — <what it blocks> (a decomposition
  only; each becomes a decision issue)

## Resolution

- <YYYY-MM-DD> <the problem> → <what the user decided, and what changed in this Brief>
  (revising only; one entry per revision, oldest first)
```

- Each requirement states behaviour or a constraint, not a technique. Use a number or a named
  mechanism instead of an unmeasured adjective (fast, secure, robust). If you can't picture
  the check, the requirement isn't decided yet.
- For a decomposition, the requirements are what the set of issues must cover. Each delivery
  issue must have a problem, an outcome, acceptance checks and its out of scope; each open
  decision becomes a decision issue.

---

# Example

"Refine this: add `--json` to `archie ls`." refine reads `cli/ls.py` and finds that `archie
ps` already prints JSON through `cli/output.py`. The decision map covers the schema, hidden
entries, error output and colour codes. Two questions settle it: match `ps`'s schema, and
include hidden entries. The Brief has R1 (`archie ls --json` prints one JSON array matching
`ps`'s fields), R2 (hidden entries carry `"hidden": true`) and R3 (errors go to stderr with exit
2), each with a check. refine writes it to `/tmp/brief-k2P9xq.md` and ends with `Output:
/tmp/brief-k2P9xq.md`.
