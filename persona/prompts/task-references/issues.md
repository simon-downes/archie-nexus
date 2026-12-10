# Issues: breaking down larger work

A breakdown turns a large piece of work into tracker issues that people or later
tasks pick up. The breakdown's state lives in the tracker, not in the task.

## Prepare

Draft the set in `/tmp/task-<id>/issues.md`, decision issues first, each a
`##` section:

```markdown
Epic: <the Brief's epic, or "new: <title>" to create one>

## <title> (decision)

Question: <the decision to make>
Why now: <what it blocks, and why it couldn't be settled earlier>
Known options: <with what's known for and against each>
Decides: <the user | investigation, then the user confirms>
Blocked by: <titles of the issues whose outcome it needs, or none>

## <title> (delivery)

Problem: <what is wrong or missing>
Outcome: <what is true when it's done>
Acceptance: <checks, each verifiable on its own>
Out of scope: <what it must not take on>
Blocked by: <titles of the decision or delivery issues it waits for, or none>
```

- Every Done when item maps to a delivery issue, and every open decision to a
  decision issue that blocks what depends on it.
- No two issues overlap, and each delivery issue is deliverable on its own.
- Issues wait days or weeks while the code moves, so describe behaviour,
  interfaces and contracts, never file paths or line numbers.
- Name blockers by title; the tracker links are made when the issues are
  created.

## Review

Follow `review.md`, giving the reviewer the draft file.

## Deliver

Create the issues with the tracker's plugin, then the links between them, in
dependency order. Before creating each one, search the epic for an issue with
the same title (an earlier session may have made it). Record each issue's key
in the Journal as it is created, then read the epic back. The Result lists the
issues by key and title.
