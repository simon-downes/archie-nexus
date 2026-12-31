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

Write for a reviewer who didn't do the work. Between them, the sections answer four questions,
each once: why the change was needed, what changed, what the reviewer should check, and how it
was verified. Keep the length in proportion to the change: a two-line fix needs a few
sentences. Delete any section marked optional that has nothing useful to say.

```markdown
<Why: the problem or need, in the user's terms. Usually one paragraph.>

<What: what changed and the choices that matter, including any approach rejected and why. As
long as the change needs: one paragraph for a small change; for a larger one, a few paragraphs
or a short list grouped by idea. Never by file or commit.>

<Optional: `Closes #<n>`, or a link to the source issue or ticket.>

## Risk

<Level>: <the worst failure the change can still cause, and what limits it>. Use the caller's
rating when it gives one.
<pr.py's warning about commits from before this change, when it reported one.>

## Testing

<Optional. Only what CI won't show: manual checks, verification outside the test suite, and
anything not verified.>

## Worth a second look

<Optional. At most three choices with the most impact that a reviewer might make
differently, one line each.>

## Screenshots

<Optional. Only browser evidence you collected: what each capture proves, with its URL path
and viewport.>
```

- Risk is required. Levels: **low** (narrow, no credible failure path that matters, easy to
  notice and revert), **medium** (a reachable failure with limited impact; the default for
  ordinary code), **high** (a credible failure on a critical path, with sensitive data, or
  affecting many users), **severe** (a reachable path to an outage, data loss or a security
  exposure).
- Documents the caller gives for reviewers, such as a plan or a report, go in the Artifacts
  tab, not the body. Never link a local file or a brain path: reviewers can't open them.
- Don't copy the ticket into the body, and don't rely on it either: "See PAY-1842" leaves the
  reviewer without the why.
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
4. **Store** captures in a temporary directory outside the worktree, and delete it after the
   PR step.
5. **Check every capture before upload.** Open each one and look at it. Don't upload anything
   that shows credentials, tokens, cookies, personal data or real customer data. Strip
   sensitive query or fragment values from any URL you mention. If you can't confirm an
   capture is safe, don't upload it.
6. **Attach** each capture with `pr.py open --attach '<path>#<alt text>'`, and say in
   Screenshots what each one proves.

Never present a failed attempt as proof. If the flow doesn't behave as intended, that is a
bug: stop and report it instead of opening the PR.
