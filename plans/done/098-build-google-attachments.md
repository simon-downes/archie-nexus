# 098 — Google attachment downloads

Status: done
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
| D3 | How `filename=None` behaves | Use the provider filename only when it is a safe non-empty basename of at most 255 characters; otherwise require an explicit safe basename | Strip path components silently; invent a generated filename | Silent rewriting could save an attachment under a name the model did not choose; an explicit basename resolves missing or unsafe provider metadata | self |
| D4 | Download source and response shape | Fetch the Gmail attachment endpoint through `gmail_request`, decode URL-safe base64, write the file, and return a fixed metadata envelope plus the workspace-relative path | Follow a returned URL; return the raw provider response | The plugin already owns the Gmail API boundary and must not follow arbitrary URLs or expose provider payloads | self |
| D5 | Size and overwrite policy | Reject attachments over 10 MiB and refuse an existing destination file; write only after a complete bounded decode, using an exclusive file create | Unbounded downloads; overwrite existing files | 10 MiB matches the existing Jira attachment limit, and refusing overwrite prevents accidental workspace data loss | self |
| D6 | Path and filename safety | Require an existing directory inside `context().workspace`; accept relative paths or absolute paths inside that workspace; accept only a basename as `filename` and reject traversal, symlinks, controls, and unsafe provider filenames | Arbitrary filesystem paths; silently sanitize path components; create directories | Plugin tools are container-side and must stay within the session workspace; the Jira attachment pattern already fails closed at the workspace boundary | self |

## Requirements

- MUST expose downloadable attachment metadata from `mail.read` without exposing attachment bytes or raw MIME payloads.
  - AC: a nested MIME fixture produces an `attachments` list containing only `attachment_id: str`, `filename: str | None`, `mime_type: str | None`, and `size: int | None` fields, capped at 50 entries.
- MUST provide `mail.download_attachment(message_id, attachment_id, directory, filename=None)` as an exec tool under the existing `mail` namespace.
  - AC: the plugin tool registry contains `mail.download_attachment`, and a successful call returns `message_id: str`, `attachment_id: str`, `path: str`, `filename: str`, `mime_type: str | None`, `size: int`, and `provenance: "google.gmail"`.
- MUST validate IDs, the required directory string, and the optional explicit basename before policy or provider access.
  - AC: invalid types, empty/control-containing IDs or directory, and explicit basenames that are empty, contain `/` or `\\`, equal `.` or `..`, contain controls, or exceed 255 characters raise `GoogleValidationError` and the mocked Gmail client has zero calls.
- MUST require Google read policy and an active workspace before downloading.
  - AC: policy denial and a missing workspace raise `GoogleAuthorizationError` and `GoogleAttachmentError` respectively, without creating a file.
- MUST verify the requested attachment belongs to the requested message, reject missing or oversized attachments, fetch bytes through the Gmail attachment endpoint, and decode URL-safe base64.
  - AC: the tool performs a message metadata read followed by one attachment request; a missing ID raises `GoogleNotFoundError`; a declared or decoded size above 10 MiB creates no destination file; malformed attachment JSON or base64 raises `GoogleTransportError`.
- MUST write only beneath the active workspace, reject symlink/path traversal escapes and existing destination files, and remove a partial destination if writing fails.
  - AC: outside paths, symlinked directories/files, and collisions raise `GoogleAttachmentError`; a valid call writes exact bytes to the requested directory; an injected write failure leaves no destination file.
- MUST update the Google README and skill to document the new function, directory/filename arguments, bounded output, and the revised attachment capability.
  - AC: `tests/test_plugin_layout.py` and the Google plugin tests pass; the skill no longer lists Gmail attachment-byte access as unsupported while retaining the raw-HTTP/arbitrary-path restrictions.

Out of scope: Gmail sending, replying, forwarding, deletion, attachment upload, Drive binary downloads, arbitrary Google URLs, arbitrary MIME-part access, resumable/ranged downloads, and changes to OAuth scopes or plugin policy configuration.

## Design

### Overview

Extend the existing `mail.py` boundary. `_message` will normalize nested MIME attachment
parts, `gmail_request` will add the Gmail `attachments.get` operation, and the new public tool
will resolve message metadata before downloading. The bytes will never be returned to the model;
the tool will return the workspace-relative path and normalized metadata.

### Code structure

- `plugins/google/common.py`: add `GoogleAttachmentError` for workspace and destination
  failures, and an optional response-content bound used by the attachment JSON request.
- `plugins/google/mail.py`: attachment normalization, Gmail attachment request, workspace-safe
  destination validation/writing, and the new `mail.download_attachment` tool.
- `plugins/google/tests/test_google_mail.py`: public-boundary tests for metadata, validation,
  policy, provider sequencing, exact bytes, size limits, path confinement, collisions, and
  partial-write cleanup.
- `plugins/google/README.md` and `plugins/google/skills/google/SKILL.md`: public surface and
  usage contract.

The workspace file handling will use the no-follow and context-workspace approach in
`plugins/jira/attachments.py`, adapted for an exclusive destination write rather than a source
file read.

### Data model

`mail.read` adds `attachments: list[dict[str, str | int | None]]`, capped at 50. Each entry has
exactly these fields: `attachment_id` is a non-empty string of at most 256 characters;
`filename` is a safe basename of at most 255 characters or `None` when Gmail omitted it or
provided an unsafe name; `mime_type` is a cleaned string of at most 256 characters or `None`;
`size` is a non-negative integer or `None` when Gmail provides no valid size. Parts without a
valid attachment ID are omitted, and attachment bytes are never included.

A safe basename is a trimmed, non-empty string of at most 255 characters containing no `/`,
`\\`, control character, or path component equal to `.` or `..`; Unicode and internal
whitespace are allowed. Explicit basenames failing this predicate raise `GoogleValidationError`.
An unsafe or absent provider filename becomes `None` in metadata and causes
`GoogleAttachmentError` when no explicit filename is supplied.

A successful download returns exactly:

```json
{
  "message_id": "message-id",
  "attachment_id": "attachment-id",
  "path": "downloads/report.pdf",
  "filename": "report.pdf",
  "mime_type": "application/pdf",
  "size": 1234,
  "provenance": "google.gmail"
}
```

`path` is a workspace-relative POSIX path, `filename` is the actual basename, and `size` is
the decoded byte count. `mime_type` may be `None`; the other fields are required strings except
that `size` is a required non-negative integer.

### Data flow

1. `mail.read` fetches a full Gmail message and returns bounded message fields plus normalized
   attachment metadata. The metadata contains only parts with a valid provider attachment ID.
2. `mail.download_attachment` validates all arguments, requires read policy, and obtains the
   active workspace and credential.
3. It reads the message privately, locates the exact attachment ID, chooses the explicit
   filename or the safe provider filename, checks the declared size, requests
   `messages.attachments.get`, validates the response shape, decodes URL-safe base64, and
   checks the decoded size.
4. It opens the requested existing directory beneath the workspace without following symlinks,
   creates the basename exclusively, writes the complete bytes, and returns the relative path,
   filename, MIME type, size, message ID, attachment ID, and `google.gmail` provenance.

### Error handling

`GoogleValidationError` handles invalid public arguments, including explicit filename syntax.
`GoogleAuthorizationError` handles a read-policy denial. `GoogleNotFoundError` handles a
message attachment ID absent from the message. `GoogleTransportError` handles malformed
provider attachment JSON, invalid base64, response content over 14 MiB, and provider/network
failures. The new `GoogleAttachmentError` handles missing workspace, a directory that is
outside the workspace, missing or symlinked destination directories, an unsafe provider
filename when no explicit basename was supplied, destination collisions, decoded or declared
size over 10 MiB, and local write failures. All local-write failures close descriptors and
unlink a partially written destination; no error includes attachment bytes, raw payloads, or
tokens.

### Non-functional

The maximum decoded attachment is 10 MiB. The base64 JSON attachment response is capped at
14 MiB before JSON parsing, which allows the base64 representation of a 10 MiB attachment plus
its small JSON envelope. MIME traversal is capped at 1,000 nodes and 32 levels of nesting. The
normalized attachment list is capped at 50 entries. Attachment IDs are capped at 256
characters, filenames at 255, MIME types at 256, directory inputs at 4096, and returned
workspace-relative paths at 4096 characters. Destination creation is exclusive, so an existing
file is never overwritten.

## Milestones

### [x] M1 — Download a verified Gmail attachment into the workspace

- **Approach:** Extend `plugins/google/mail.py` at the existing `gmail_request` and `_message`
  boundaries, add `GoogleAttachmentError` and the bounded JSON response option beside the
  other shared Google helpers, and use the no-follow/exclusive workspace writer pattern from
  `plugins/jira/attachments.py`. Keep the public result and attachment projection exactly as
  specified in the Data model. Add focused tests at the public `mail.read` and
  `mail.download_attachment` boundaries, then update the Google README and skill to match the
  new surface.
- **Test seam:** The public `mail.read` and `mail.download_attachment` functions with the
  installed Google plugin context and mocked `gmail_request`.
- **Edge cases:** malformed MIME parts are omitted; unknown attachment IDs raise not-found;
  absent or unsafe provider filenames require an explicit safe basename; missing/invalid
  directory fails closed; outside-workspace and symlink paths are rejected; declared or decoded
  sizes above 10 MiB leave no file; existing destinations are not overwritten; provider,
  response-size, decode, and write failures leave no partial destination.
- **Deliverable:** A model can inspect attachment metadata from `mail.read`, choose an ID, and
  download the attachment to a specified workspace directory with an optional filename.
- **Verify:** `scripts/dev test tests/test_plugin_layout.py plugins/google` passes with the new
  attachment cases, then `scripts/dev ruff check plugins/google` and
  `scripts/dev ruff format --check plugins/google` both pass.
- **Outcome:** Added bounded nested Gmail attachment metadata to `mail.read`, implemented `mail.download_attachment` with message ownership checks, 10 MiB and 14 MiB decoded/encoded response bounds, URL-safe base64 decoding, workspace confinement, no-follow directory traversal, exclusive writes, and cleanup. Updated README and skill. Verify passed: `scripts/dev test tests/test_plugin_layout.py plugins/google` (120 passed), `scripts/dev ruff check plugins/google`, and `scripts/dev ruff format --check plugins/google`.

## Deviations

- M1: Added a 1,000-node/32-level MIME traversal bound to both body and attachment
  normalization, checked the attachment endpoint's own declared size, and streamed the bounded
  JSON response after code review. These changes keep malformed or unexpectedly large provider
  input from bypassing the 10 MiB limit or consuming unbounded traversal work; the public scope
  is unchanged.

## Risks

- Live Google behavior is not verified because this sandbox has no Google OAuth credential; provider response handling is covered with mocked network seams.
- The final full suite reports 5,751 passed, 17 failed, and 9 errors. The failures are in existing host-config, local API, question-tool, and WebSocket tests; their startup logs show `No Kiro API key`, and none exercise the changed Google plugin.
- `scripts/dev ruff check .` passes. Full `scripts/dev ruff format --check .` reports only the pre-existing unrelated `persona/skills/python/assets/output.py` formatting drift.

## Review

- Plan review: 2 passes; fixed the approach wording, filename fallback, schemas, error mapping, bounds, plugin-layout verification, error-class contradiction, basename predicate, and encoded-response bound findings.
- Code review: `general` and `risk` roles, 2 rounds. Fixed endpoint/message size validation, decoded-size error classification, streaming response limits, MIME traversal bounds, partial-write coverage, malformed-envelope coverage, and the body-normalizer recursion path. No findings remain from the second-round blockers; the second-round ℹ️ coverage finding was also fixed.
- Merge risk: Medium: a reachable provider or workspace-path failure can prevent a requested download, but read policy, workspace confinement, 10 MiB decoded/14 MiB streamed bounds, exclusive writes, and cleanup limit impact to the requested attachment.

## Outcome

Implemented `mail.download_attachment(message_id, attachment_id, directory, filename=None)`.
`mail.read` now returns bounded attachment metadata, and downloads verify message ownership,
read policy, workspace confinement, provider sizes, base64 integrity, safe filenames, and
exclusive destination writes before returning a workspace-relative result envelope. README,
skill documentation, tests, and typed attachment errors are included.

Verified with 125 targeted/plugin-contract tests, full Ruff lint, and Google-plugin formatting.
The whole suite was executed; its unrelated Kiro-credential failures are recorded under Risks.

PR: https://github.com/simon-downes/archie-nexus/pull/48
CI: pending

## Follow-ups

_None._
