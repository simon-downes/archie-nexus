# Documents: analysis and writing

How a task prepares, verifies, reviews and delivers a document. The Brief's Outcome says where
the document goes (a brain entry, a file in a repo, a tracker comment, a reply) and in what
state (published or a draft).

## Prepare

- Use the `research` skill for research. Prefer primary sources: the code, the data, the
  specification, the vendor's documentation, the original thread.
- Keep the draft in the task's working directory (`/tmp/archie-tasks/T-<id>/`, beside the
  working files) until delivery, so review sees exactly what will be delivered.
- Every material claim cites a source that says it: a link, a path with line numbers, or the
  query that produced a figure. Record searches that found nothing; they are evidence too.
- Separate what you observed from what you inferred, and mark each inference.

## Analysis

Data work needs the checks a careful analyst would make:

- **Denominators.** State what each rate or share is a fraction of, and over which period.
- **Reconciliation.** Totals reconcile with the source data (row counts, sums, the source's
  own report). Explain any gap.
- **Missing data.** Say what is missing, how much, and how it could bias the result.
- **Causal claims.** Claim a cause only when the evidence supports one (an experiment, a clear
  mechanism with timing). Otherwise say "coincides with".
- **Known answers.** Where an answer is already known for part of the data, check your method
  reproduces it before trusting the rest.

When the evidence can't settle the question, the document says so: what was checked, what is
missing, and what would settle it. That is a valid result.

## Writing

Write for the reader the Brief names, in the format their destination uses (a brain entry has
frontmatter; a repo document follows the repo's docs conventions). Lead with the answer, then
the evidence.

## Review

Load the `review` skill. Give the reviewer the draft and its sources or data. The reviewer
checks the claims against the sources, not only the prose.

## Deliver

Write the reviewed draft to its destination unchanged, then read it back from there. Before
writing to a shared destination, check whether an earlier session already wrote it. Record the
location in the Result.
