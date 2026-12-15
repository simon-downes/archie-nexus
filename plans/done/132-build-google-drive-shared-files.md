# 132 — Google Drive shared drives, file downloads and comments

Status: done
Branch: build-it/132-google-drive-shared-files (base: main @ d30d3d2)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/132-google-drive-shared-files

## Objective

The Google plugin's Drive tools can't see shared-drive files, can't return non-text files
such as uploaded `.docx`, and can't read comments. A session asked to read a `.docx` on a
shared drive and the comments it was tagged in got a 404 and had to work around it through
Gmail. When done, Drive tools find and read shared-drive files, `drive.read` downloads
binary files to a temp file and returns its path and type, `drive.comments` lists a file's
comments, and the skill tells the model how to use all three.

## Context

Session `tillo-platform-01m9x935zw` tried to read
`https://docs.google.com/document/d/1oOtDGfZ14hM5SFWtcdOc4I5LssIwOFRA/edit` (a `.docx`
uploaded to a shared drive: the Notion link carries `rtpof=true&sd=true`) and the comments
the user was tagged in. `drive.metadata` and `drive.read` raised `GoogleNotFoundError`;
`drive.search` on the exact filename returned nothing.

The user asked to fix four issues:

1. Shared drives: `plugins/google/drive.py` sends no `supportsAllDrives` on `files.get`
   (metadata, `alt=media` download) and no `supportsAllDrives` /
   `includeItemsFromAllDrives` / `corpora` on `files.list` (search, list). Google returns 404
   for shared-drive files on `files.get` without it and omits them from lists.
2. Binary files: `read_reference` returns reference-only for anything that isn't a native
   Doc/Sheet/Slides or one of five text MIME types. The user's direction: "don't convert to
   text as that's too brittle and doesn't cover other binary formats like images. just
   download to a temp file and return the location and filetype so the model can decide on
   the follow up action."
3. Comments: no wrapper for Drive `comments.list`.
4. Skill guidance: `skills/google/SKILL.md` says binary downloads are unsupported and has no
   comments or shared-drive guidance.

Codebase facts:

- `drive.py` routes every provider call through `drive_request(operation, payload, token)`;
  tests monkeypatch it or `google_json`. `common._google_get` already streams with a
  `max_response_bytes` cap and maps 401/403/404/429 to typed errors.
- `meet.py` calls `read_reference(id, "read")` for Google Doc notes and
  `read_reference(id, "metadata")`; Meet must keep getting text and never trigger a download.
- `discovery.py` calls `google_json` on `files.list` itself (not `search_references`), so it needs the shared-drive params too (found in code review).
- `mail.download_attachment` is the existing download pattern (10 MiB cap, `O_EXCL`,
  `O_NOFOLLOW`, safe basename) but writes into the workspace; Drive downloads go to a temp
  dir per the user.
- Exec runs in the session container; `/tmp` outside `/tmp/archie-runs/<run>` survives the
  run and is readable by the model's `read` and `shell` tools.
- Drive API docs (checked): `files.export` has no `supportsAllDrives` parameter;
  `comments.list` requires `fields`, `pageSize` max 100, and `Comment`/`Reply` carry
  `mentionedEmailAddresses` and `assigneeEmailAddress`; author email is never populated.
- The OAuth scope `drive.readonly` already covers shared drives, downloads and comments.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync` in the worktree
- Setup leftovers: none (`git status --short` clean after sync)
- Failing before this work: plugin row (`plugins/google/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py`) 247 passed; full suite 7258 passed (278 s); ruff check clean on `plugins/google`. No failures.
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How binary files are returned | Download to a temp file; return path and MIME type | Convert Office files to text in the plugin | User: conversion is brittle and doesn't cover images or other formats | user (instruction) |
| D2 | Where the download is exposed | `drive.read(format="auto")` downloads files it can't return as text; `format="reference"` never downloads | A separate `drive.download` function | The failing session called `drive.read` and got nothing; making the function the model already reaches for do the right thing removes that trap, and `reference` stays as the opt-out | self |
| D3 | Download location | A fresh `tempfile.mkdtemp(prefix="archie-drive-")` per call, file named by the Drive name when it's a safe basename, else the file ID | Workspace directory like `mail.download_attachment` | User asked for a temp file; temp files don't pollute repos and need no directory argument | user (instruction) |
| D4 | Download size cap | 50 MiB, checked against metadata `size` before download and enforced while streaming | 10 MiB (Gmail's cap); no cap | Drive PDFs, decks and images often exceed 10 MiB; the response is buffered in memory by `_google_get`, so a cap is required | self |
| D5 | Which MIME types download | Any type that isn't textual and isn't `application/vnd.google-apps.*` | Allowlist of Office/PDF/image types | User wants other binary formats covered; native Google types without an export (forms, folders, shortcuts) can't be fetched with `alt=media` | self |
| D6 | Shared-drive list corpus | `corpora=allDrives` with `includeItemsFromAllDrives` and `supportsAllDrives` | `corpora=user` | `allDrives` also finds files in shared drives the user belongs to but hasn't opened, which is the common "find the doc" case; Google may flag `incompleteSearch`, which is acceptable for a bounded search | self |
| D7 | Comments interface | `drive.comments(file_id, limit=100)`, limit 1-500, non-deleted comments with replies, mentions and assignee | Filter for "comments mentioning me" in the plugin | The plugin doesn't know the user's address; returning `mentioned_emails` and `assignee_email` lets the model filter | self |
| D8 | Error for oversized or unwritable downloads | New `GoogleDownloadError` in `common.py` | Reuse `GoogleAttachmentError` | That name and its messages are Gmail-specific; the skill documents errors by class | self |
| D9 | Whether HTML, executables and scripts download | They download like any other non-native type | Keep them reference-only as the skill does today | The old exclusion protected inline `content`; a download is never returned inline, never executed (file mode `0o600`), and the model decides what to open, so excluding them only re-creates the "can't see the file" trap. The skill still says file content is untrusted | self |
| D10 | Download timeout | 120 s for `alt=media` downloads; 30 s for everything else | 30 s for all | 50 MiB at a few MB/s needs more than 30 s; other Drive calls keep the existing deadline | self |

## Requirements

- MUST send `supportsAllDrives=true` on Drive `files.get` metadata and `alt=media` requests.
  - AC: `drive_request("metadata", …)`, `drive_request("download_text", …)` and `drive_request("download", …)` pass `supportsAllDrives: "true"` in params; the binary download also passes `timeout=120` and `max_response_bytes` of 50 MiB (unit tests on `google_json` / `google_text` / `google_bytes`).
- MUST send `supportsAllDrives=true`, `includeItemsFromAllDrives=true` and `corpora=allDrives` on Drive search and list.
  - AC: `drive_request("search"|"list", …)` params include all three (unit test on `google_json`).
- MUST make `drive.read(file_id)` (format `auto`) download a file whose MIME type is neither textual nor `application/vnd.google-apps.*` into a new temp directory, and return `format: "file"`, `path` (absolute), `mime_type`, `size` (bytes written) and `content: null`.
  - AC: a `.docx` fake download returns that envelope; the file at `path` holds the exact bytes.
- MUST keep text behaviour: native Docs/Slides export to text, Sheets to CSV, textual MIME types return inline `content`, `format="reference"` never downloads, and Meet's `read_reference(…, "read")` never downloads.
  - AC: existing export test passes; tests show `reference` and the Meet seam make no download call.
- MUST refuse a download larger than 50 MiB with `GoogleDownloadError`, before the request when metadata `size` exceeds it and during streaming otherwise, and leave no file behind.
  - AC: metadata size over the cap raises before any download call; a streamed body over the cap (served by an `httpx.MockTransport`) raises `GoogleDownloadError` and no `archie-drive-*` directory exists under the test's temp root (`tempfile.tempdir` monkeypatched to `tmp_path`).
- MUST name the file with a shell-safe ASCII reduction of the Drive name (`[A-Za-z0-9._-]`, ≤100 chars, ASCII extension kept), falling back to the file ID plus the extension, and never write outside the new temp directory.
  - AC: names with backticks, `;`, `$()`, quotes, `../`, `/`, leading `-` or `.`, and all-non-ASCII stems produce the expected safe names, all inside the temp dir.
- MUST add `size` (int bytes or null) to Drive metadata projections.
  - AC: metadata with `"size": "78390"` projects to `78390`; missing or invalid projects to `null`.
- MUST add `drive.comments(file_id, limit=100)` returning `{"file", "comments", "truncated"}`, paging `comments.list` at up to 100 per page until `limit` or the last page, with each comment's `id`, `author`, `content`, `quoted_text`, `resolved`, `created_time`, `modified_time`, `mentioned_emails`, `assignee_email` and `replies` (each with `id`, `author`, `content`, `action`, `created_time`, `mentioned_emails`, `assignee_email`).
  - AC: a two-page fake returns comments from both pages and passes `pageToken`; `limit=1` with more pages sets `truncated: true`; deleted comments and replies are dropped.
- MUST validate `drive.comments` arguments (limit 1-500, safe file ID) and require read policy before any provider call.
  - AC: `limit=0`, `limit=501`, `limit=True` and `file_id=""` raise `GoogleValidationError`; reads disabled raises `GoogleAuthorizationError`; no provider call in either case.
- MUST update `skills/google/SKILL.md` and `README.md` to document shared-drive coverage, the download envelope and follow-ups, `drive.comments`, `GoogleDownloadError`, and remove the "binary downloads unsupported" lines.
  - AC: `tests/test_skills.py tests/test_plugin_layout.py` pass; the skill frontmatter `description` mentions shared drives, file downloads and comments; the stale lines in `SKILL.md` ("binary downloads" in the Drive intro and Unsupported list, "Binary, unknown, executable, HTML, and unsafe formats remain reference-only", "Never expect arbitrary file bytes", "Drive requests have a 30-second deadline", "Drive may return a reference-only result for binary, unknown, executable, HTML, or otherwise unsafe formats" in Shared output rules, and "executable/HTML retrieval" in the Unsupported list) are rewritten; `README.md`'s `drive` line lists `drive.comments`; `rg -n -i "binary download|reference-only|arbitrary file bytes|30-second" plugins/google/skills` shows only accurate lines.

Out of scope: capping the existing inline text download (`google_text` is unbounded today; see Follow-ups), Drive writes, comment creation or replies, exporting native Docs as `.docx`/PDF, resolving shortcuts, converting downloaded files, cleanup of temp files (they go when the session container stops), OAuth scope changes.

## Design

### Overview

All changes live in `plugins/google/`. `drive_request` gains shared-drive params on every
`files.get`/`files.list` call, a `download` operation that returns bytes, and a `comments`
operation. `read_reference` gains a keyword `download: bool = False`; only public
`drive.read` passes `True`, so Meet's private reads are unchanged. A new `drive.comments`
tool pre-reads metadata, then pages comments.

### Code structure

- `plugins/google/common.py`: add `GoogleDownloadError(GoogleError)` and
  `google_bytes(url, token, *, params, timeout, max_response_bytes) -> bytes` built on
  `_google_get` (follows `google_text`).
- `plugins/google/drive.py`:
  - `_SHARED_DRIVES = {"supportsAllDrives": "true"}` merged into metadata and download
    params; list/search also get `includeItemsFromAllDrives: "true"` and
    `corpora: "allDrives"`.
  - `_FIELDS` gains `size`; `_metadata` projects `size` as int or None.
  - `drive_request("download", {"id"})` calls `google_bytes` with `alt=media`,
    supportsAllDrives, 120 s timeout and `max_response_bytes=_MAX_DOWNLOAD_BYTES` (50 MiB).
    The existing text `download` operation for textual MIME types becomes `"download_text"`
    and also gets supportsAllDrives.
  - `drive_request("comments", {"id", "pageSize", "pageToken"?})` calls
    `google_json(.../files/{id}/comments, params={pageSize, pageToken?, fields})`.
  - `_download(file_id, name, size)`: pre-check size, fetch bytes, then `mkdtemp` and
    write with `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW` mode `0o600`; remove the temp dir if the
    write fails. A fetch failure happens before any temp dir exists. Filename via
    `safe_basename`, moved from `mail.py` into `common.py` together with
    `MAX_FILENAME = 255`; `mail.py` imports both (it uses the constant at
    `_explicit_filename`).
  - `read_content(file_id, format)` computes `download = format == "auto"` and passes it
    to `read_reference(file_id, purpose, download=...)`; `format="text"` never downloads.
  - `comments(file_id, limit=100)` tool plus `_comment`/`_reply` projections; `__all__`
    gains `comments`.
- `plugins/google/skills/google/SKILL.md`, `plugins/google/README.md`: docs.
- Tests in `plugins/google/tests/test_google_drive.py` (new; existing Drive tests stay in
  `test_google_calendar_drive.py`, which only needs the list-fields expectation updated).

### Data model

`drive.read` file envelope (new `format: "file"`):

| Field | Type | Notes |
|---|---|---|
| `file` | object | existing metadata projection, now with `size: int \| null` |
| `folder_id` | str \| null | unchanged |
| `format` | `"file"` | |
| `path` | str | absolute path of the downloaded file |
| `mime_type` | str \| null | the Drive MIME type |
| `size` | int | bytes written |
| `content` | null | |
| `provenance` | `"google.drive"` | |

`drive.comments` envelope:

| Field | Type | Notes |
|---|---|---|
| `file` | object | the metadata projection (same as `drive.read`'s `file`, without `parents`) |
| `comments` | list | comment projections, in provider order, at most `limit` |
| `truncated` | bool | true only when `limit` valid comments were collected and either a `nextPageToken` remained or valid comments on the last page were left out. Deleted or invalid entries are skipped, don't count toward `limit` and never set `truncated` |
| `provenance` | `"google.drive"` | |

Each page requests `pageSize = min(100, limit - collected)`, where `collected` counts valid comments only. Paging stops at 5 pages even if skipped entries left `collected` short of `limit`; that case sets `truncated: true` when a token remained.

Comment projection: `id` str; `author` str\|null (display name); `content` str\|null
(≤20,000 chars); `quoted_text` str\|null (≤5,000); `resolved` bool; `created_time`,
`modified_time` str\|null; `mentioned_emails` list[str] (≤50); `assignee_email` str\|null;
`replies` list (≤200) of `id`, `author`, `content`, `action` (`resolve`\|`reopen`\|null),
`created_time`, `mentioned_emails`, `assignee_email`.

Temp files live until the container stops; the plugin never deletes a successful download.

### Error handling

- Metadata 404/403 → existing typed errors (unchanged mapping).
- Metadata `size` > 50 MiB → `GoogleDownloadError("Drive file exceeds 50 MiB")`, no request.
- Streamed body > 50 MiB → `GoogleDownloadError("Drive file exceeds 50 MiB")`. Mechanism:
  `_google_get` gains an optional keyword `oversize_error: GoogleError | None`; when set, it
  is raised instead of the default `GoogleTransportError` size error at both size checks
  (inside the stream loop and after the response). `google_bytes`
  forwards it. Existing callers are unchanged.
- Temp write failure (`OSError`) → remove the temp dir, raise
  `GoogleDownloadError("Drive file could not be written")`.
- Comments page with a non-list `comments` or invalid entries → skip invalid entries;
  non-dict response → `GoogleTransportError("Google returned an invalid response")`.

### Non-functional

- Memory: a download peaks at about 2× the cap (~100 MiB): `_google_get` joins the streamed chunks into one buffer.
- Comments: at most 5 provider pages per call (500 / 100).
- Temp dir `0o700` (mkdtemp), file `0o600`.

## Milestones

### [x] M1 — Shared-drive files are found and read

- **Approach:** Add shared-drive params in `drive_request` for metadata, search, list and
  the text download; leave export unchanged (no such param). Add `size` to `_FIELDS` and
  `_metadata`. Bug fix: write the param tests first and see them fail.
- **Test seam:** `drive.drive_request` with `google_json`/`google_text` monkeypatched;
  `drive.metadata` with `drive_request` faked for the `size` projection.
- **Deliverable:** every `files.get`/`files.list` request carries the shared-drive params.
- **Verify:** `scripts/dev test plugins/google/tests` passes, including new param tests that failed before the change.
- **Outcome:** `drive.py` adds `_SHARED_DRIVES`/`_ALL_DRIVES` params to metadata, text download, search and list, and projects `size`. The textual download operation is now `download_text`. New `tests/test_google_drive.py` param and size tests failed first (10 failed), then `scripts/dev test plugins/google/tests` 77 passed; ruff check and format clean.

### [x] M2 — `drive.read` downloads binary files to a temp file

- **Approach:** `google_bytes` + `GoogleDownloadError` in `common.py`; `_download` and the
  `download` keyword on `read_reference` in `drive.py`; `drive.read` passes
  `download=format == "auto"`. Reuse the safe-basename rule from `mail.py` by moving
  `_safe_basename` into `common.py` as `safe_basename` and importing it in both modules.
- **Test seam:** `drive.read` with `drive_request` faked; the streamed cap through
  `drive.read` → `drive_request("download")` → `google_bytes` with `httpx.AsyncClient`
  patched to a `MockTransport` (pattern: `test_bounded_response_decodes_gzip_once` in
  `plugins/google/tests/test_google_errors.py`); Meet seam via `read_reference(id, "read")`.
- **Edge cases:** unsafe name → file ID; metadata size over cap → error, no download call;
  streamed oversize → `GoogleDownloadError`, no temp dir created; write error → temp dir
  removed; `format="reference"` and `format="text"` on a `.docx` → reference envelope, no
  download; native form/folder → reference.
- **Deliverable:** `drive.read` on a `.docx` returns `format: "file"` with a path to the bytes.
- **Verify:** `scripts/dev test plugins/google/tests` passes.
- **Outcome:** `common.py` gains `GoogleDownloadError`, `safe_basename`/`MAX_FILENAME` (moved from `mail.py`), `google_bytes` and `_google_get(oversize_error=...)` at both size checks. `drive.py` gains the `download` operation (120 s, 50 MiB cap, quoted file IDs in every Drive URL), `_download`/`_write_download`, and `read_reference(..., download=)` set only by `read_content` for `auto`. 25 new tests in `test_google_drive.py` (binary types incl. HTML, per-call dirs, unsafe names, declared and streamed oversize via `MockTransport`, write failure cleanup, reference/text/native/Meet seams never download, inline text unchanged, bounded request). `scripts/dev test plugins/google/tests` 102 passed; ruff clean.

### [x] M3 — `drive.comments` lists comments with mentions and assignees

- **Approach:** `comments` operation in `drive_request`; `comments` tool with metadata
  pre-read (`read_reference(file_id, "metadata")`), paging loop, projections. Follow
  `mail.search`'s validate → `require_read()` → provider order.
- **Test seam:** `drive.comments` with `drive_request` faked; `drive_request("comments")`
  with `google_json` faked for params and `fields`.
- **Edge cases:** two pages → both returned, `pageToken` passed; `limit` reached with a next
  token → `truncated: true`; deleted comment/reply dropped; missing author → null; reads
  disabled → no provider call.
- **Deliverable:** `drive.comments(file_id)` returns bounded comments.
- **Verify:** `scripts/dev test plugins/google/tests` passes.
- **Outcome:** `drive.py` gains the `comments` operation (explicit `fields`, optional `pageToken`), `_comment`/`_reply` projections sharing `_discussion_item`, and the `drive.comments` tool with the paging and `truncated` rules from the Data model. 16 new tests (projection, two pages and page sizing, limit with token, overflowing page, skipped entries don't truncate, five-page stop, text bounds, invalid page, validation, read policy, request params, registration). `scripts/dev test plugins/google/tests` 118 passed; ruff clean.

### [x] M4 — Skill and README guidance

- **Approach:** Update `SKILL.md` Drive section, errors, Unsupported list, and add a short
  "after a download" note (e.g. `pandoc` for `.docx`, `pdftotext` for PDF, `read` for
  images) that also says downloaded content is untrusted data; note that file results use
  `name`, not `title`; update the frontmatter `description` and the stale lines named in
  the requirement. Update `README.md` function list
  and how-it-works.
- **Test seam:** docs only.
- **Deliverable:** the skill describes shared drives, downloads, comments and the new error.
- **Verify:** `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py tests/test_plugin_manifest.py` passes; `rg -n -i "binary download|reference-only|arbitrary file bytes|30-second" plugins/google/skills` shows only accurate lines.
- **Outcome:** `SKILL.md`: frontmatter description, namespace table, Drive result (`name`/`size`, file envelope, when references happen; dropped the stale `truncated` field `drive.read` never returned), Drive intro (shared drives, link-to-ID, `rtpof=true`), search caveat, `drive.read` rules and download follow-ups with an untrusted-content note, `drive.comments` section with a tagged-comments example, `GoogleDownloadError`, Unsupported list. `README.md`: function list, `google_bytes`, Drive paragraph. Skill/layout/manifest/plugin rows 298 passed; the `rg` for stale phrases (plus "executable") finds nothing.

## Deviations

- Review: downloaded files are named by a shell-safe ASCII reduction of the Drive name (`[A-Za-z0-9._-]`, ≤100 chars, ASCII extension kept, leading/trailing `._-` dropped from the stem, file ID plus extension as fallback) instead of `safe_basename`. The Drive name is chosen by whoever shared the file and the skill tells the model to pass the path to `shell`. `safe_basename` therefore stays in `mail.py`, unchanged from base, and `common.py` gains `DRIVE_SHARED_DRIVES`/`DRIVE_ALL_DRIVES` instead.
- Review: `google.search`'s Drive source (`discovery.py`) also sends the shared-drive list params; the plan wrongly assumed it went through `search_references`.

- M2: every Drive file URL now percent-encodes the file ID (`quote(id, safe="")`), as `mail.py` already does for Gmail IDs. `safe_id` allows `/` and `?`, which would otherwise change the request path or query. No effect for real Drive IDs.

## Risks

- Not verified against live Google: the shared-drive root cause rests on the `sd=true` link
  and Drive API docs. The user can confirm by re-reading the doc after merge.
- Comments on an uploaded `.docx` edited in Docs are assumed to be Drive comments visible to
  `comments.list` (the notification emails came from Docs).
- `corpora=allDrives` can be slower and may return `incompleteSearch`.

## Review

- Merge risk: Medium: a Drive request with the new parameters could behave differently against live Google than the docs say (slower `allDrives` search, or a download of a shared file the user didn't expect). It is limited to read-only Drive calls, a 50 MiB cap, private temp files and typed errors, and reverts cleanly.
- Code review round 2 (`risk`): round 1 fixes confirmed. Fixed: ⚠️ all-non-ASCII names (`Отчёт.docx`) fell back to the bare file ID and lost the extension, so `pandoc` guessed Markdown → the extension (ASCII alphanumeric, ≤15 chars) is now split off first and kept on the file-ID fallback; ℹ️ `.pdf` / `.....pdf` lost the extension → now `<id>.pdf`; ℹ️ non-ASCII extensions became `._` → now dropped. Tests cover each case. Two rounds reached; nothing left open.
- Code review round 1: `general` and `risk` (risk ran: provider-controlled names written to disk, public tool interface). Fixed: ❌ (risk) shell-unsafe characters in the download path the skill tells the model to use in `shell` → ASCII name sanitizer and quoted skill templates; ⚠️ (risk) byte-length `ENAMETOOLONG` for non-ASCII names → fixed by the same sanitizer (ASCII, ≤100 chars), tested with a long CJK name; ⚠️ (risk) `google.search` Drive source lacked shared-drive params → added with a test; ℹ️ (risk) memory is ~2× cap → plan wording corrected; ℹ️ (risk) 120 s is a per-operation httpx timeout → skill and README wording; ℹ️ (general) no success-path HTTP test → `MockTransport` test with plain and gzip bodies checks exact bytes; ℹ️ (general) `mkdtemp` failure untested → test added; ℹ️ (general) `pop`/re-add of `content` → comment. ❓ (general) uploaded-docx comments stated as fact → skill now tells the model to report an empty result on an uploaded Office file instead of concluding there are none. ❓ (risk) `drive.list` now includes shared drives → intended: the skill says every Drive function covers shared drives, and a list that hides them recreates the original bug.
- Plan review: 1 pass. Fixed: ❌ D5 silently reversed the HTML/executable exclusion (added D9); ⚠️ cap test seam now `MockTransport`; ⚠️ temp-dir order made consistent; ⚠️ `read_content` named as where the download flag is computed; ⚠️ `drive.comments` envelope table added; ℹ️ invalid file ID AC, stale skill lines named, timeout row (D10), `MAX_FILENAME` location, both oversize sites, page sizing and `truncated` rule, skill frontmatter. Deferred: ℹ️ unbounded inline text download predates this plan (Follow-ups). Pass 2: no ❌; fixed ⚠️ `truncated` ambiguity (skipped entries never count or truncate), ⚠️ named the two remaining stale skill lines; ℹ️ timeout/cap AC, README AC, D-row order.

## Outcome

Delivered all four fixes in `plugins/google/`. Drive `files.get`/`files.list` calls (including `google.search`'s Drive source) send the shared-drive parameters. `drive.read(format="auto")` downloads non-text, non-native files to `/tmp/archie-drive-*/<safe name>` (0600, 50 MiB cap, 120 s timeout) and returns `format: "file"`, `path`, `mime_type`, `size`. `drive.comments` pages comments with replies, mentions and assignees. The skill and README document all of it, including download follow-ups.

Evidence: `scripts/dev test` 7325 passed (baseline 7258); `scripts/dev ruff check .` and `ruff format --check .` clean; Google plugin tests 134 passed.

Not verified: behaviour against live Google APIs (shared-drive 404 root cause, `comments.list` on an uploaded `.docx`, `corpora=allDrives` latency); no test credentials in the worktree.

PR: https://github.com/simon-downes/archie-nexus/pull/114

## Follow-ups

- Cap the inline text download (`google_text`, used for textual MIME types) so a very large text file can't be buffered without limit.
