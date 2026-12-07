---
name: refine
description: >
  Turn a request into an agreed Brief: a clear outcome, with every question only the user can
  answer settled, so the work isn't built on a wrong assumption. Takes a request (and
  optionally its source, such as an issue, a thread, an email or a document, or an existing
  Brief and a problem to resolve) and writes the Brief to a temp file for the caller. Use when
  asked to "refine this" or "write a brief for". Not for "work on ..." requests (use work),
  "build it" (use build-it), trivial, fully specified changes (just make them), or questions
  with a quick answer.
---

# Purpose

refine removes ambiguity from a request before anyone spends effort on it: it pins down the
outcome and settles what only the user can answer, asking well and rarely. It knows nothing
about what happens to the Brief next. Its only output is the Brief file.

# When to Use

- A request needs pinning down before anyone plans or does it.
- An existing Brief hit a problem (a blocked plan, a finding only the user can decide) and
  needs revising with the user.

# When Not to Use

- "Work on ..." or "continue <slug>": use work.
- "Build it": use build-it.
- A trivial, fully specified change, or a question: just do it, or answer it.

# Principles

- **Who can answer decides who answers.** A question about intent, preference or scope is the
  user's: ask it, or record what you assumed. A question the agent can answer by reading or
  reasoning (how to build it, which file, which source to trust) belongs to whoever plans the
  work. Leave it out of the Brief.
- **The outcome carries the meaning.** Describe the end state concretely enough that what is
  delivered, where it goes and what may be done to get there all follow from it. "Replies are
  sent" and "replies are drafted for me to review" are different outcomes, and so are "a
  merged PR" and "a branch to look at".
- **Good enough, not exhaustive.** Planning stops and comes back here when it meets a
  question only the user can answer. Settle the questions where a wrong guess is costly, not
  every question there is.
- **The Brief stands alone.** Whoever reads it next shouldn't need to reopen the source or
  repeat refine's searches.

---

# Inputs and output

- **Inputs:** the request, verbatim; optionally its source (`jira:FOO-123`,
  `github:org/repo#12`, or a link to a thread, an email or a document) and the repo or
  workspace the work is in. To revise, an existing Brief and the problem it has to resolve.
- **Output:** the Brief, written to a new temp file (`mktemp /tmp/brief-XXXXXX.md`). Your
  reply ends with `Output: <path>`. Write nothing else: the caller decides what to do with the
  file.

---

# Workflow

## 1. Gather

Read the request and its source, wherever the source lives. Don't fill a weak source's gaps
(no clear problem, outcome or way to tell it's done) with guesses: each gap is a question for
step 3.

Then read just enough of what the request touches to ask good questions: the conventions docs
(README, AGENTS, CONTRIBUTING), the code, data or documents involved, and the source's links.
Never ask the user a fact you can look up, but look up only facts that change what you would
ask, or whether the work should happen at all. Reading to work out how to do the work is
planning.

Check it hasn't been done or turned down already. Search the code by the domain concept, not
just the request's wording. Search the brain and the tracker for earlier decisions on the
same idea, such as a roadmap's "considered and dropped" list or a closed issue.

If the request is several independent deliverables, or a whole project to break up, use the
first question to pick one, or to make the outcome a set of tracker issues (a decomposition).
Record the others under Out, and record the epic the issues go under, if there is one.

If the request is a decision (a decision issue, or "decide whether..."), the outcome is the
recorded answer. When the user can decide now, settle it in the interview: the Brief's
Decisions hold the answer, its reasons and the options weighed, and `Decides: the user
(decided)`. When it needs investigating first, the outcome says what the investigation must
establish, and `Decides: investigation, then the user confirms`.

## 2. Revising

When given an existing Brief and a problem, start from that Brief. Work the problem through with
the user as in step 3, with a fresh budget of 10 questions. Keep every earlier decision and
Resolution entry unless the user changes it, and add the outcome as a new entry in the
`## Resolution` section (below).

## 3. Decide

1. **Map the open questions, breadth first.** Before resolving any, list what is uncertain
   about the outcome: what is delivered and in what form, where it goes, what changes and for
   whom, what is in and out, and anything done on the way that others would see or that can't
   be undone. Listing first stops whole branches being missed. Keep the map private.
2. **Sort them.** Keep the user's: intent, preference, scope, and anything two reasonable
   people would answer differently. Drop the ones the agent can settle on the evidence; they
   are for planning.
3. **Interview, at most 10 questions.** Ask about the question with the highest impact and
   uncertainty, then re-rank after every answer.
   - Ask when a wrong guess would be costly to reverse, or when the user is likely to answer
     differently from your default. Otherwise assume.
   - One question at a time, showing the count (`2/10`). Lead with your recommendation, then the
     realistic alternatives with a one-line reason each, so "yes" is a complete answer. Use a
     structured question tool if you have one.
   - Most work needs zero to four questions. "You decide" ends the interview.
   - If an answer contradicts an earlier one, name the conflict and ask which wins.
4. **Record the rest as assumptions.** Each of the user's questions you didn't ask becomes an
   assumption: what you assumed and why. If the user would be unhappy to find an assumption
   only after the work is done, ask it instead.

## 4. Write the Brief

Write the Brief in the format below to the output file. Check it is ready first:

- the Outcome says what exists or has changed, where, and in what state;
- each Done when item is a fact someone could confirm by looking;
- the Ask makes sense without the source;
- no question remains that the user would likely answer differently from your assumption.

An open question that fails the last check is one to ask now, not a `TBD`. The one exception is
a decomposition: a decision that can't be settled in this interview (it needs investigation,
other people, or the result of earlier work) goes under Open decisions, and becomes a decision
issue instead of a forced answer.

Tell the user in two or three sentences what will be delivered and the assumptions that matter
most, then end with the `Output:` line.

If the request turns out to be invalid (it already exists, or a constraint makes it
impossible), say so with the user, and write the Brief with `Outcome: blocked: <why>`.

---

# Brief format

```markdown
Outcome: complete | blocked: <why>

# Brief: <title, under 70 characters>

Source: <jira:FOO-123 | github:org/repo#12 | a link | none>
Epic: <a decomposition only: the epic its issues go under, or none>
Decides: <a decision only: the user (decided) | investigation, then the user confirms>

## Ask

<The request as the work should understand it: the problem or need, who it is for, and what
in the source matters (acceptance criteria, constraints, comments that changed the ask).>

## Outcome

<2-4 sentences: the end state. What exists or has changed, where it lives, and in what state
(merged or open for review, sent or drafted, recorded or recommended).>

Done when:

- <short name>: <a fact about the end state that someone could confirm by looking>

## Scope

In: <what the work covers>
Out: <explicit exclusions>

## Decisions

- <question> → <answer> — <the user's reason, if they gave one>

## Assumptions

- <what refine assumed instead of asking> — <why it is the likely answer>

## Context

- <a path, link or search, and what it showed in one line>

## Open decisions

- <the question> — <why it can't be settled now> — <what it blocks> (a decomposition
  only; each becomes a decision issue)

## Resolution

- <YYYY-MM-DD> <the problem> → <what the user decided, and what changed in this Brief>
  (revising only; one entry per revision, oldest first)
```

- No ids (`R1`, `Q2`, `A1`): copied into a PR, a journal or a chat, an id means nothing. Give
  each Done when item a short name of a few words, and refer to an item by its name or its
  text, never by position.
- Each Done when item says what is true at the end, not how it is achieved. Use a number or a
  named thing instead of an unmeasured adjective (fast, secure, robust). If you can't picture
  someone confirming it, it isn't decided yet.
- Context records what you found and where you looked, including searches that found nothing,
  so nobody repeats them. Point precisely (`cli/output.py:12-40`), and record facts, not plans.
- For a decomposition, the Done when items are what the set of issues must cover. Each
  delivery issue must have a problem, an outcome, a way to tell it's done and its out of
  scope; each open decision becomes a decision issue.

---

# Example

"Refine this: add `--json` to `archie ls`." refine reads `cli/ls.py` and finds that `archie
ps` already prints JSON through `cli/output.py`. The open questions are the schema, hidden
entries, error output and how the change lands. Error output follows the CLI's existing
convention, which planning can read, so refine drops it. Two questions settle the rest: match
`ps`'s schema, and include hidden entries. refine assumes the change lands as a PR for review,
because every change to the repo does. The Outcome is `archie ls --json` in an open PR, done
when "same fields as ps" (it prints one JSON array with `ps`'s fields) and "hidden entries
flagged" (each carries `"hidden": true`). Context records `cli/output.py`'s `emit_json`, and
that a search of issues and the brain found nothing earlier. refine writes
`/tmp/brief-k2P9xq.md` and ends with `Output: /tmp/brief-k2P9xq.md`.
