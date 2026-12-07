---
name: refine
description: >
  Turn a request into an agreed Brief with the user: the problem, the outcome, the scope and
  checkable requirements, with every decision that changes the outcome settled. Takes a
  request (and optionally a source issue, or an existing Brief and a problem to resolve) and
  writes the Brief to a temp file for the caller. Use when asked to "refine this", "write a
  brief for", or when the work skill runs its refine stage. Not for "work on ..." requests
  (use work, which runs refine), "build it" (use build-it), trivial, fully specified changes
  (just make them), or questions with a quick answer.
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

- "Work on ..." or "continue <slug>": use work, which runs refine as its first stage.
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

If the request is several independent deliverables, use the first question to pick one, or
to make the outcome a set of tracker issues (a decomposition). Record the others under Out.

## 2. Revising

When given an existing Brief and a problem, start from that Brief. Work the problem through with
the user as in step 3, with a fresh budget of 10 questions. Keep every earlier decision unless
the user changes it, and record the outcome in a `## Resolution` section (below).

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
is a question to ask now, not a `TBD`. Tell the user in two or three sentences what will be
delivered, then end with the `Output:` line.

If the request turns out to be invalid (it already exists, or a constraint makes it
impossible), say so with the user, and write the Brief with `Outcome: blocked: <why>`.

---

# Brief format

```markdown
Outcome: complete | blocked: <why>

# Brief: <title, under 70 characters>

Source: <jira:FOO-123 | github:org/repo#12 | none>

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

## Resolution

<Revising only: the problem, what the user decided, and what changed in this Brief.>
```

- Each requirement states behaviour or a constraint, not a technique. Use a number or a named
  mechanism instead of an unmeasured adjective (fast, secure, robust). If you can't picture
  the check, the requirement isn't decided yet.
- For a decomposition, the requirements are what the set of issues must cover, and each issue
  must have a problem, an outcome and acceptance checks.

---

# Example

"Refine this: add `--json` to `archie ls`." refine reads `cli/ls.py` and finds that `archie
ps` already prints JSON through `cli/output.py`. The decision map covers the schema, hidden
entries, error output and colour codes. Two questions settle it: match `ps`'s schema, and
include hidden entries. The Brief has R1 (`archie ls --json` prints one JSON array matching
`ps`'s fields), R2 (hidden entries carry `"hidden": true`) and R3 (errors go to stderr with exit
2), each with a check. refine writes it to `/tmp/brief-k2P9xq.md` and ends with `Output:
/tmp/brief-k2P9xq.md`.
