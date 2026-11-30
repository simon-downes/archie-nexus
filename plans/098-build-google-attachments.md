# 098 — Google attachment downloads

Status: planning
Branch: build-it/098-google-attachments (base: main @ 2e8b9cf)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/098-google-attachments

## Objective

Add a bounded Google plugin capability for downloading Gmail attachments into the active
workspace. The tool will expose enough attachment metadata through `mail.read` to select an
attachment, then write verified bytes beneath the workspace without exposing raw provider
responses or credentials.

## Context

The user reported that the Google plugin currently cannot download attachments and asked for
this capability to be implemented end to end. The plugin currently reads Gmail messages with
`format=full`, but `_message` drops MIME attachment metadata and `gmail_request` has no
attachment operation. The Google skill explicitly says attachment-byte access is unsupported.
The Jira plugin provides an existing workspace-confined file boundary in
`plugins/jira/attachments.py`, while the Google plugin uses the shared plugin SDK context,
policy gates, and HTTP helpers in `plugins/google/common.py`.

## Baseline

- Check commands: `scripts/dev test plugins/google`; `scripts/dev ruff check .`; full checks at delivery per `CONTRIBUTING.md`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none; Google tests 49 passed and Ruff passed
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (uncommitted in the user's checkout)

## Decisions

| # | Decision | Chosen | Rejected | Why | Source |
|---|---|---|---|---|---|
| D1 | Where downloaded bytes are delivered | `mail.download_attachment(message_id, attachment_id, directory, filename=None)` writes beneath the active workspace; `directory` is required and `filename` is an optional basename | Return bytes/base64; plugin temp/cache storage | The agent can use a workspace file without putting binary data in an exec result, and the user explicitly requested a required target directory with an optional filename | user Q1 |
| D2 | How the model selects an attachment | `mail.read` includes bounded normalized attachment metadata, including the provider attachment ID; download re-reads the message and verifies that ID | Accept a filename/index only; expose raw MIME parts | Gmail attachment IDs are the provider's stable selector, while the existing read tool is the documented message handoff and raw MIME payloads violate the plugin contract | self |
| D3 | Download source and response shape | Fetch the Gmail attachment endpoint through `gmail_request`, decode URL-safe base64, write the file, and return bounded metadata plus the workspace-relative path | Follow a returned URL; return the raw provider response | The plugin already owns the Gmail API boundary and must not follow arbitrary URLs or expose provider payloads | self |
| D4 | Size and overwrite policy | Reject attachments over 10 MiB and refuse an existing destination file; write only after a complete bounded decode, using an exclusive file create | Unbounded downloads; overwrite existing files | 10 MiB matches the existing Jira attachment limit, and refusing overwrite prevents accidental workspace data loss | self |
| D5 | Path and filename safety | Require an existing directory inside `context().workspace`; accept relative paths or absolute paths inside that workspace; accept only a basename as `filename` and reject traversal, symlinks, controls, and unsafe provider filenames | Arbitrary filesystem paths; silently sanitize path components; create directories | Plugin tools are container-side and must stay within the session workspace; the Jira attachment pattern already fails closed at the workspace boundary | self |

## Requirements

- MUST expose downloadable attachment metadata from `mail.read` without exposing attachment bytes or raw MIME payloads.
  - AC: a nested MIME fixture produces an `attachments` list containing only normalized `attachment_id`, `filename`, `mime_type`, and `size` fields, capped at 50 entries.
- MUST provide `mail.download_attachment(message_id, attachment_id, directory, filename=None)` as an exec tool under the existing `mail` namespace.
  - AC: the plugin tool registry contains `mail.download_attachment`, and a successful call returns the destination path and bounded attachment metadata.
- MUST validate IDs, the required directory, and the optional basename before policy or provider access.
  - AC: invalid inputs raise `GoogleValidationError` and the mocked Gmail client has zero calls.
- MUST require Google read policy and an active workspace before downloading.
  - AC: policy denial and a missing workspace raise typed errors without creating a file.
- MUST verify the requested attachment belongs to the requested message, reject missing or oversized attachments, fetch bytes through the Gmail attachment endpoint, and decode URL-safe base64.
  - AC: the tool performs a message metadata read followed by one attachment request; a missing ID and a declared or decoded size above 10 MiB create no destination file.
- MUST write only beneath the active workspace, reject symlink/path traversal escapes and existing destination files, and remove a partial destination if writing fails.
  - AC: outside paths, symlinked directories/files, and collisions fail before provider access or leave no new file; a valid call writes exact bytes to the requested directory.
- MUST update the Google README and skill to document the new function, directory/filename arguments, bounded output, and the revised attachment capability.
  - AC: plugin layout tests pass and the skill no longer lists Gmail attachment-byte access as unsupported while retaining the raw-HTTP/arbitrary-path restrictions.

Out of scope: Gmail sending, replying, forwarding, deletion, attachment upload, Drive binary downloads, arbitrary Google URLs, arbitrary MIME-part access, resumable/ranged downloads, and changes to OAuth scopes or plugin policy configuration.

## Design

### Overview

Extend the existing `mail.py` boundary. `_message` will normalize nested MIME attachment
parts, `gmail_request` will add the Gmail `attachments.get` operation, and the new public tool
will resolve message metadata before downloading. The bytes will never be returned to the model;
the tool will return the workspace-relative path and normalized metadata.

### Code structure

- `plugins/google/mail.py`: attachment normalization, Gmail attachment request, workspace-safe
  destination validation/writing, and the new `mail.download_attachment` tool.
- `plugins/google/tests/test_google_mail.py`: public-boundary tests for metadata, validation,
  policy, provider sequencing, exact bytes, size limits, path confinement, collisions, and
  partial-write cleanup.
- `plugins/google/README.md` and `plugins/google/skills/google/SKILL.md`: public surface and
  usage contract.

The workspace file handling will follow the no-follow and context-workspace approach in
`plugins/jira/attachments.py`, adapted for an exclusive destination write rather than a source
file read.

### Data flow

1. `mail.read` fetches a full Gmail message and returns bounded message fields plus normalized
   attachment metadata. The metadata contains only parts with a valid provider attachment ID.
2. `mail.download_attachment` validates all arguments, requires read policy, and obtains the
   active workspace and credential.
3. It reads the message privately, locates the exact attachment ID, checks the declared size,
   requests `messages.attachments.get`, validates the response shape, decodes URL-safe base64,
   and checks the decoded size.
4. It opens the requested existing directory beneath the workspace without following symlinks,
   creates the basename exclusively, writes the complete bytes, and returns the relative path,
   filename, MIME type, size, and `google.gmail` provenance.

Provider errors surface through the existing sanitized Google error classes. Validation,
workspace, missing attachment, size, collision, and write failures surface as typed Google
errors and do not expose tokens, raw responses, or attachment content.

### Non-functional

The maximum decoded attachment is 10 MiB. The normalized attachment list is capped at 50
entries, and filenames, MIME types, and returned paths remain bounded. Destination creation is
exclusive, so an existing file is never overwritten.

## Milestones

### [ ] M1 — Download a verified Gmail attachment into the workspace

- **Approach:** Extend `plugins/google/mail.py` using the existing `gmail_request`, policy,
  credential, error, and message-normalization patterns. Add nested attachment projection,
  the attachment API operation, and a no-follow/exclusive workspace writer modeled on
  `plugins/jira/attachments.py`. Add focused tests at the public `mail.read` and
  `mail.download_attachment` boundaries, then update the Google README and skill.
- **Test seam:** The public `mail.read` and `mail.download_attachment` functions with the
  installed Google plugin context and mocked `gmail_request`.
- **Edge cases:** malformed MIME parts are omitted; unknown attachment IDs raise not-found;
  missing/invalid directory or filename fails closed; outside-workspace and symlink paths are
  rejected; declared or decoded sizes above 10 MiB leave no file; existing destinations are
  not overwritten; provider/write failures leave no partial destination.
- **Deliverable:** A model can inspect attachment metadata from `mail.read`, choose an ID, and
  download the attachment to a specified workspace directory with an optional filename.
- **Verify:** `scripts/dev test plugins/google` passes with the new attachment cases, then
  `scripts/dev ruff check plugins/google` and `scripts/dev ruff format --check plugins/google`
  both pass.
- **Outcome:** Pending.

## Deviations

_None._

## Risks

- The Gmail API may return attachment metadata shapes not represented by the current fixtures;
  malformed parts will be omitted rather than exposed, and provider integration behavior is
  not exercised without live Google credentials.

## Review

- Plan review: pending
- Code review: pending
- Merge risk: pending

## Outcome

_To be completed._

PR: pending
CI: pending

## Follow-ups

_None._
