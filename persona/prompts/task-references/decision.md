# Decision records

A decision task's output is the recorded answer. The Brief says who decides:
the user already did (`Decides: the user (decided)`), or the task investigates
and recommends.

## Prepare

Investigate as `document.md` says, then draft the record in
`/tmp/task-<id>/decision.md`:

```markdown
Decided by: <the user | recommendation, awaiting the user>
Answer: <the answer>
Reasons: <why, with the evidence>
Options weighed: <each, and why it lost>
Unblocks: <what can go ahead now>
```

With `Decides: the user (decided)`, the Answer is the user's answer from the
Brief. Otherwise it is your recommendation, marked
`recommendation, awaiting the user`. If the evidence can't separate the
options, say so and name what would; that is still a finished task.

## Review

Follow `review.md`, giving the reviewer the draft and its evidence.

## Deliver

Write the reviewed record where the Brief's Outcome says (a brain entry, a
tracker comment, a document in a repo), check it isn't already there, and read
it back. The Result gives the answer, who decided, and where it is recorded.
