# Pull request

The title, body and browser-evidence steps for the PR that raise-pr opens.

---

## Repo conventions first

- **Template.** If the repo has a PR template (`.github/pull_request_template.md`, a file in
  `.github/PULL_REQUEST_TEMPLATE/`, `docs/pull_request_template.md`, or
  `pull_request_template.md` at the root), fill in its sections with the content below and keep
  every section, marker and required line it has, such as a trailing HTML comment, exactly as
  the template says. If a template directory holds several, use the one whose name fits the
  change; with no clear fit, or no template, use the body template below.
- **Draft and obligations.** Follow what the repo's CONTRIBUTING or AGENTS file says about PRs:
  draft PRs (`pr.py open --draft`), required reviewers, extra sections.

---

## Title

`<type>[(<scope>)][!]: <specific outcome>`, under 100 characters, with the same types as the
commits. Write it from the final diff, not from the request.

- Bad: `fix: fix payment bug` (says nothing).
- Bad: `chore: prevent duplicate payment requests` (wrong type: this changes behaviour).
- Good: `fix(checkout): prevent duplicate payment requests`.

---

## Body

Write for a reviewer who didn't do the work and won't read anything but the PR. Delete any
section marked optional that has nothing useful to say.

```markdown
<Why: one short paragraph on the problem or need, in the user's terms.>

<What: one short paragraph on what changed and the choices that matter. Group by idea, not
by file or commit.>

<Closes #<n>, or a link to the source issue. Optional.>

## Testing

<Optional. Only what CI won't show: manual checks, Verify steps outside the test suite, and
anything not verified.>

## Risk

<Level>: <the worst failure the change can still cause, and what limits it>. Use the caller's
rating when it gives one.
<pr.py's warning about commits from before this change, when it reported one.>

## Worth a second look

<Optional. At most three choices with the most impact that a reviewer might make
differently, one line each.>

## Plan

<Optional. Only when the caller gives a plan: a summary a reviewer can check the diff against.
The approach in two or three sentences, the decisions that shaped it (each with the option
rejected and why), and any deviation from the plan during the work. Not the whole plan.>

## Evidence

<Optional. Only if collected: what each artifact proves, the URL path and viewport.>
```

- Risk levels: **low** (narrow, no credible failure path that matters, easy to notice and
  revert), **medium** (a reachable failure with limited impact; the default for ordinary code),
  **high** (a credible failure on a critical path, with sensitive data, or affecting many
  users), **severe** (a reachable path to an outage, data loss or a security exposure).
- Never link a plan file or a brain path: they are private to the session or the brain.
- Use `Closes #<n>` only when merging fully resolves the issue.
- Bad: "Added a new validation function and updated the controller to call it. Also added some
  tests." (Describes the diff, not the reason.)
- Good: "Customers sometimes see a payment failure when they submit checkout twice in quick
  succession, because we can create two payment requests for one order. This change makes
  payment creation idempotent, so a retry is safe. The checkout service now passes the order ID
  as the idempotency key."

---

## Browser evidence

Collect evidence only when the change has a user-visible result in a browser and the app can
run from the worktree without real credentials or external services. If the result is visible
but the app can't run that way, skip it and give the reason in Testing in one line.

1. **Define the flow** before you open a browser: the start URL, the actions and the expected
   result, taken from what the change is meant to do. Don't wander into unrelated pages.
2. **Start the app** with the project's documented dev command, in the background, from the
   worktree. Stop it when you are done.
3. **Capture** the smallest set that proves the change with a headless browser: a screenshot of
   a stable state, a before-and-after pair for a visual fix, or a short recording (under about
   30 seconds) where the movement matters.
4. **Store** artifacts in a temporary directory outside the worktree, and delete it after the
   PR step.
5. **Check every artifact before upload.** Open each one and look at it. Don't upload anything
   that shows credentials, tokens, cookies, personal data or real customer data. Strip
   sensitive query or fragment values from any URL you mention. If you can't confirm an
   artifact is safe, don't upload it.
6. **Attach** each artifact with `pr.py open --attach '<path>#<alt text>'`, and say in Evidence
   what each one proves.

Never present a failed attempt as proof. If the flow doesn't behave as intended, that is a
bug: stop and report it instead of opening the PR.
