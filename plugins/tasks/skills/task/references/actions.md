# Actions: mail, messages, labels and records

For actions, doing the work is the delivery: there is no draft to review before it happens
unless the Brief's Outcome asks for drafts. Getting the target and the content right first time
matters more than anywhere else.

## Prepare

- Resolve every target to a stable reference before acting: a message id, a channel id, a
  record key, an email address. Never act on a name that matches more than one target.
- List the actions in the Plan, one line each, concrete enough to apply exactly:
  `<action> <target, by its stable reference> — <content, or its draft path> — <why, from its source>`.
- Check each action against the Brief's Scope. Deleting, sending to people outside the Brief's
  audience, or anything else that can't be undone needs the Brief to imply it; otherwise ask the
  operator first.

## Act

- Before each write, check whether it already happened (an earlier session may have done it
  before it stopped): search the sent folder, the channel, the record's history.
- Record each write's reference in the Plan's milestone Outcome as soon as it succeeds, and
  save the Plan after each batch of at most a few writes.
- If a write's outcome is unknown (a timeout, a dropped connection), read the target to
  establish it. If you still can't tell, ask the operator instead of repeating it.

## Read back

After acting, read each target back and compare it with the action: the label is on the
message, the record has the value, the message is in the thread.

## Review

Load the `review` skill. The reviewer checks the end state: every action against its source and
the Brief, by reading the targets. Findings are fixed with corrective actions (remove a wrong
label, post a correction), recorded the same way, and the end state is checked again.

The Result lists the actions taken, by target, and any corrections.
