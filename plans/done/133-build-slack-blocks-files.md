# 133 — Slack structured text and file downloads

Status: done
Branch: build-it/133-slack-blocks-files (base: main @ 6c64ec8)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/133-slack-blocks-files

## Objective

The Slack plugin's history and thread reads return only a message's `text`, so messages posted
by third-party tools (alerts, CI, ticketing bots) lose most of their content, which lives in Block
Kit blocks or legacy attachments. Files attached to messages are invisible and can't be fetched.
When done, `slack.messages` and `slack.thread` return the extra text from blocks and attachments
and the attached files' metadata, and a new `slack.download_file` downloads a Slack-hosted file to
a private temp directory.

## Context

User's words: "add capabilities to the slack plugin - specifically the ability to read messages
with structured blocks and the ability to download files linked in messages." Follow-up: "agree
on not duplicating text/rich_text. most messages aren't blocks so really blocks are a fallback
where info is missing - mostly blocks are posted by 3rd-party tools. don't worry about the deny
list. temp directory for download. both?" ("both" answered the question whether downloads should
take file IDs from message files, links pasted into text, or both.)

Codebase facts:

- `plugins/slack/messages.py::_project()` builds the history/thread projection; `thread.py`
  imports it. It raises `SlackResponseError` when `text` is not a string.
- Plan `plans/done/046-spec-slack-messages.md` deliberately excluded blocks and attachments; the
  `SKILL.md` Message section says so. This build changes that contract.
- `plugins/slack/client.py::api_call()` sends listed read methods as GET query parameters, others
  as JSON POST, and maps `missing_scope` to `SlackReauthorizationRequiredError`.
- `plugin.yaml` has no `files:read`. Slack's docs: `files.info` needs `files:read`
  (form-encoded/GET only, Tier 4), and downloading `url_private`/`url_private_download` needs a
  bearer token with `files:read`. Remote files (`mode: external`, `is_external: true`) carry an
  app-chosen `url_private` on any host; Slack's docs say never send credentials to it, compare
  the parsed host exactly, and turn off redirects or check each target.
- `plugins/google/drive.py` (`_download_name`, `_write_download`) and
  `plugins/google/common.py::_google_get` (streamed size cap) are the download pattern to copy.
  Plugins don't import each other.
- `tests/test_plugin_layout.py` requires every tool to be documented in the plugin's skill and the
  README to name the namespace.

## Baseline

- Check commands: `scripts/dev test plugins/slack/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py`; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`; full `scripts/dev test` before the PR.
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (251 passed in the focused set; ruff clean on `plugins/slack`)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How blocks reach the model | Render to one plain-text field, `structured_text` | Normalized block tree; raw blocks behind a flag | Blocks are a fallback for missing info; text is cheapest to read and matches the Jira ADF-to-text precedent | user (follow-up) |
| D2 | `rich_text` blocks | Render only when `text` is empty | Always render | `rich_text` duplicates `text` for ordinary user messages | user (follow-up) |
| D3 | Blocks on by default or opt-in | Always on; `structured_text` is `null` when blocks and attachments add nothing | `include_blocks` flag | Most messages have no non-`rich_text` blocks, so the cost is one null per message; an opt-in flag would hide bot content the model doesn't know to ask for | self |
| D4 | Legacy `attachments` | Rendered into `structured_text` with blocks | Ignored | Third-party tools (Datadog, PagerDuty, GitHub) still post attachments; skipping them loses the same content | self |
| D5 | Deny list on downloads | Not checked | Check `files.info` shares | User: "don't worry about the deny list"; matches `slack.messages` and `slack.thread` | user (follow-up) |
| D6 | Download destination | New private temp directory per download, Drive's naming rules | Caller-chosen workspace directory (Gmail pattern) | User choice | user (follow-up) |
| D7 | What `download_file` accepts | A file ID (`F…`) or a Slack file link (workspace permalink or `files.slack.com/files-pri/` URL); the ID is extracted and the file is always looked up with `files.info` | Fetching the given URL directly | User wants both; never fetching a caller-supplied URL means the token only ever goes to the URL Slack returns | user (follow-up) + self |
| D8 | Download transport | New `download()` in `client.py`: GET with redirects off, host must be exactly `files.slack.com` over https, streamed 50 MiB cap | Following redirects; reusing `api_call` | Slack's docs require exact host checks and deliberate redirects; `api_call` parses JSON | self |
| D9 | Redirect or HTML response on download | Fail with `SlackDownloadError` | Follow redirect with host check | Downloads with a valid `files:read` token return the file; a redirect or HTML body for a non-HTML file means Slack sent a login page | self |
| D10 | Missing `text` on a record | Treat absent or `null` `text` as `""`; other non-strings still raise | Keep raising | Block-only bot messages may omit `text`; one such record would otherwise fail the whole history read | self |
| D11 | File metadata in projections | `files` list (always present, `[]` when none) of `{id, name, title, mimetype, filetype, size, mode, permalink}`; no `url_private*` | Omit key when empty; include download URLs | Stable shape like the existing nullable fields; downloads go through the tool | self |
| D12 | `slack.search` | Unchanged | Add structured text/files | Real-time Search result shape for blocks/files is unknown; history and thread cover the request | self |
| D13 | Read policy gate on downloads | `download_file` calls `require_read()` before any request | Ungated | Every Slack read tool gates on `policy.read.enabled` (`messages.py:76`); D5 drops only the deny list | self |
| D14 | Where host/scheme/redirect checks live | `client.download()` enforces them, so no caller can skip them; `files.py` only checks `mode`/`is_external`/missing URL first for a clearer error | Checks in `files.py` only | The token-leak guard belongs at the one place that attaches the token | self |
| D15 | HTML body when `mimetype` is absent or not a string | Refuse (fail closed) | Allow | D9 treats HTML as a login page; an unknown type gives no reason to trust it | self |
| D16 | Link-unfurl attachments (`from_url`/`original_url` set) | Render only when `text` is empty | Always render; never render | Slack adds unfurls to ordinary messages with pasted links; rendering them always breaks D3's "null for ordinary messages" and the user's "fallback where info is missing" | self |
| D17 | Rendered segments that repeat `text` | Drop any rendered segment equal to the stripped `text`; `null` if nothing remains | Keep duplicates | Slack asks bots to copy content into `text` as the notification fallback, so this is common; dropping exact repeats costs one comparison per segment | self |

## Requirements

- MUST return `structured_text` on every `slack.messages` and `slack.thread` item: text rendered
  from `header`, `section` (text and fields), `context` (text elements), `markdown`, `divider`,
  `image` (title or alt text) blocks and legacy `attachments`, joined by newlines; `null` when
  nothing renders.
  - AC: a record with a `header` + `section` with fields + `context` + `divider` returns those
    texts in order; a record with only `rich_text` and non-empty `text` returns `null`.
- MUST render `rich_text` blocks (sections, lists, quotes, preformatted; text, link, user,
  channel, emoji, broadcast, usergroup elements) only when `text` is empty.
  - AC: `text=""` with a `rich_text` block returns its text; the same block with `text="hi"`
    returns `null`.
- MUST render link-unfurl attachments (`from_url` or `original_url` present) only when `text` is
  empty (D16), and drop rendered segments equal to the stripped `text` (D17).
  - AC: `text="see https://x"` with one unfurl attachment returns `null`; `text=""` with the same
    attachment returns its title; a section whose text equals `text` contributes nothing.
- MUST skip unknown or malformed blocks and attachments without failing the read, and cap
  `structured_text` at 40,000 characters.
  - AC: an unknown block type and a non-dict block are skipped; a 50,000-character render is
    40,000 characters.
- MUST accept records whose `text` is absent or `null` as `""`.
  - AC: history with `{"ts": ..., "blocks": [...]}` and no `text` returns `text == ""` and the
    rendered `structured_text`.
- MUST return `files` on every `slack.messages` and `slack.thread` item, `[]` when the record has
  none, with only `id, name, title, mimetype, filetype, size, mode, permalink`; at most 20
  entries; strings capped at 512 characters except `permalink`, which is `null` when over 2,048
  characters or not a safe https URL (`models.safe_permalink`); entries without a string `id` are
  dropped; `mode: tombstone` entries are kept.
  - AC: a record with one file returns exactly those keys; no value contains `url_private`.
  - AC: 25 files return 20; a 600-character name returns 512 characters; an `http://` permalink
    returns `null`.
- MUST provide `slack.download_file(file)` that accepts an `F…` ID, a workspace file permalink
  (`https://<host>.slack.com/files/<user>/<F…>/<name>`) or a `https://files.slack.com/files-pri/<T…>-<F…>/…`
  URL, calls `files.info` with the extracted ID, and writes the file to a new private temp
  directory.
  - AC: each input form leads to a `files.info` request with `file=F…`; the result has `path`
    inside a new `archie-slack-` temp dir, `size`, and the file metadata; the file bytes match.
  - AC: any other string raises `SlackValidationError` before any request.
- MUST refuse downloads when Slack reads are disabled by policy.
  - AC: `read.enabled: false` raises `SlackPolicyError` and makes no request.
- MUST map unavailable files to typed errors before any download request: `file_not_found`,
  `file_deleted`, `not_visible` or `mode: tombstone` → `SlackNotFoundError`; `mode: external`,
  `is_external: true`, `mode: hidden_by_limit` or no download URL → `SlackDownloadError`.
  - AC: one parametrized test per case asserts the error type and that no download request was made.
- MUST send the token only to an https URL whose parsed host is exactly `files.slack.com`, with
  redirects off; `client.download()` enforces this itself.
  - AC: `client.download()` called with `https://evil.example/x`, `http://files.slack.com/x` or
    `https://files.slack.com.evil.example/x` raises `SlackDownloadError` with no request; a
    `files.info` result whose URL is off-host raises `SlackDownloadError` and makes no download
    request; a 302 from the download raises `SlackDownloadError`.
- MUST refuse files over 50 MiB, by declared size before the request and by streamed size during
  it, leaving no file behind.
  - AC: declared oversize makes no download request; a streamed body over the cap raises
    `SlackDownloadError` and no temp dir remains.
- MUST refuse an HTML body when the file's `mimetype` is not HTML, or is absent (D15).
  - AC: `content-type: text/html` for a `image/png` file, and for a file with no `mimetype`,
    raises `SlackDownloadError`; for a `text/html` file it succeeds.
- MUST request `files:read` in `plugin.yaml`; a token without it surfaces
  `SlackReauthorizationRequiredError`.
  - AC: manifest `user_scope` contains `files:read`; `files.info` returning `missing_scope` raises
    `SlackReauthorizationRequiredError`.
- MUST name downloaded files with Drive's shell-safe ASCII rules (`plugins/google/drive.py::_download_name`), falling back to the file ID.
  - AC: `"$(id) report.pdf"` becomes `id_report.pdf`; a name with no safe characters becomes `F123.<ext>`.
- MUST document the new fields, the new function, its errors and the scope in `SKILL.md` and
  `README.md` without naming raw Slack methods (`files.info`) in `SKILL.md`. Named `SKILL.md`
  changes: the "Raw blocks, attachments … are excluded" line is reworded; the "Message text is
  returned whole" rule notes the `structured_text` cap; the Message example gains
  `structured_text` and `files`; the function table, read functions and error list gain
  `slack.download_file` and `SlackDownloadError`. README's module list gains `blocks.py`,
  `files.py` and `client.download()`.
  - AC: `tests/test_plugin_layout.py` and `plugins/slack/tests/test_slack_skill.py` pass;
    `test_slack_skill.py` additionally asserts `files.info` is absent and `download_file` present.

Out of scope: search projections, file upload, thumbnails, remote/external file fetching,
canvases without a download URL, the read deny list, interactive elements (`actions`, `input`,
buttons and menus are not rendered).

## Design

### Overview

A new renderer turns a message record's blocks and attachments into `structured_text`, and
`_project()` adds it plus a `files` list. A new `slack.download_file` resolves a file ID, reads
`files.info`, and streams the Slack-hosted bytes through a new restricted `client.download()`
into a private temp file.

### Code structure

- `plugins/slack/blocks.py` (new): `structured_text(record) -> str | None`.
- `plugins/slack/files.py` (new): `file_projection(raw) -> dict | None`, `parse_file_reference()`,
  `_download_name()`, `_write_download()`, and the `@tool download_file`. Follow
  `plugins/google/drive.py` lines 147-207 for naming and writing.
- `plugins/slack/client.py`: add `files.info` to the GET set; add
  `async download(url, *, max_bytes) -> tuple[bytes, str | None]` (body, content type), following
  the streaming loop in `plugins/google/common.py::_google_get`.
- `plugins/slack/errors.py`: add `SlackDownloadError(SlackError)`.
- `plugins/slack/messages.py::_project()`: add `structured_text` and `files`; relax missing text.
- `plugins/slack/__init__.py`: export `download_file`.
- `plugin.yaml`, `README.md`, `skills/slack/SKILL.md`: scope, function, fields, errors.

### Data model

Message projection gains:

- `structured_text: str | None` — required key.
- `files: list[File]` — required key, at most 20 entries (Slack's per-message limit is 10).

`File`: `id: str` (required; records without a string ID are dropped), `name`, `title`,
`mimetype`, `filetype`, `mode` (`str | None`, capped at 512), `permalink` (`str | None`;
`null` when not a safe https URL or over 2,048 characters), `size: int | None`. Tombstoned files
are kept with their `mode`.

`download_file` result: `{"file": File, "path": str, "size": int}`.

### Error handling

| Failure | Response |
|---|---|
| Unparseable `file` argument | `SlackValidationError`, no request |
| Reads disabled by policy | `SlackPolicyError`, no request |
| `files.info` `missing_scope` | `SlackReauthorizationRequiredError` (existing mapping) |
| `files.info` `file_not_found` / `file_deleted` / `not_visible`, or `mode: tombstone` | `SlackNotFoundError` |
| `files.info` other `ok: false` or no `file` object | `SlackResponseError` |
| External file, `hidden_by_limit`, no download URL (checked in `files.py`) | `SlackDownloadError`, no download request |
| Wrong scheme or host (checked in `client.download()`) | `SlackDownloadError`, no download request |
| Declared or streamed size over 50 MiB | `SlackDownloadError("Slack file exceeds 50 MiB")`, no file left |
| Download 3xx, or HTML body for a non-HTML file | `SlackDownloadError` |
| Download 401/403 | `SlackAuthenticationError`; 404 `SlackNotFoundError`; 429 `SlackRateLimitError`; other ≥400 or network error `SlackTransportError` |
| Temp dir or write failure | `SlackDownloadError("Slack file could not be written")`, temp dir removed |

### Non-functional

- Token sent only to `https://files.slack.com` (exact parsed host, no userinfo), redirects off
  (`httpx.AsyncClient(follow_redirects=False)`), 120 s timeout.
- Temp file mode `0o600`, opened `O_EXCL | O_NOFOLLOW` in a `tempfile.mkdtemp(prefix="archie-slack-")` dir.
- Streamed cap 50 MiB in 64 KiB chunks.

## Milestones

### [x] M1 — Download a Slack file by ID or link

- **Approach:** Add `files.py` (`file_projection`, `parse_file_reference`, naming, writing,
  `download_file`), `client.download()`, `SlackDownloadError`, `files:read`, and document
  `slack.download_file` in `SKILL.md` and `README.md`. `parse_file_reference`: bare
  `^F[A-Z0-9]{8,}$`; otherwise parse as URL, require https; host `files.slack.com` with path
  `/files-pri/<T…>-<F…>/…`, or a host ending `.slack.com` with path `/files/<U…>/<F…>/…`. Prefer
  `url_private_download`, else `url_private`. `files.py` checks `mode`/`is_external`/missing URL
  first; `client.download()` re-checks scheme and exact host itself (D14). ⚠️ httpx
  `aiter_bytes()` decodes content-encoding; build no `httpx.Response`, just join chunks. ⚠️ Mock
  transport tests must patch `httpx.AsyncClient` like
  `plugins/google/tests/test_google_drive.py::test_drive_download_refuses_streamed_oversize`, and
  isolate `tempfile.tempdir` to `tmp_path` (as `test_google_drive.py` lines 90-91 do).
  Adding `files:read` also needs: a `download_file: files.info` group in the `plugin.yaml`
  scope comments; the pinned Slack scope sets in `tests/test_providers.py` (lines 104-124 and
  `_SLACK_USER_SCOPE`, lines 164-172); the scope list in `docs/auth-credentials.md` (lines 98-101).
  `file_projection` is built here for the `download_file` result; its caps (20 entries is an M2
  concern; 512-character strings and the `permalink` null rule) get unit tests here in
  `test_slack_files.py`, and M2 adds one projection test through `slack.messages`.
- **Test seam:** `slack.download_file(...)` and `client.download(...)` with `httpx.MockTransport`.
- **Edge cases:** permalink with query string → ID parsed; `F` ID lowercase → rejected; files.info
  `size` as non-int → treated as unknown; empty body → written as empty file.
- **Deliverable:** `slack.download_file("F123…")` writes the file and returns its path.
- **Verify:** `scripts/dev test plugins/slack/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py tests/test_providers.py` passes, including new `plugins/slack/tests/test_slack_files.py`; `scripts/dev ruff check plugins/slack tests/test_providers.py` and `scripts/dev ruff format --check plugins/slack tests/test_providers.py` clean.
- **Outcome:** Built `files.py` (`file_projection`, `parse_file_reference`, `download_file`),
  `client.download()` with the exact-host guard, `SlackDownloadError`, `files:read` in the manifest,
  `tests/test_providers.py` and `docs/auth-credentials.md`, README and `SKILL.md` docs. Evidence:
  focused set `352 passed`; `ruff check` and `ruff format --check` clean on `plugins/slack` and
  `tests/test_providers.py`. Also updated the skill frontmatter description to mention file
  downloads.

### [x] M2 — Structured text and attached files in history and threads

- **Approach:** Add `blocks.py`; in `_project()` add `structured_text` and `files` (via
  `files.file_projection`), and relax missing `text`. Update the `SKILL.md` Message example and
  the "excluded" and "returned whole" lines. Existing `test_slack_history.py` tests stay valid
  (they assert on `text` only).
  Rendering: `header` → text; `section` → text, then each field on its own line; `context` → text
  elements joined by a space (image elements skipped); `markdown` → text; `divider` → `---`;
  `image` → `[image: <title or alt_text>]`; `rich_text` (only when `text` is empty) → elements
  concatenated, `link` as `<url|text>` or url, `user` `<@U…>`, `channel` `<#C…>`, `emoji`
  `:name:`, `broadcast` `@here`, `usergroup` `<!subteam^S…>`, list items prefixed `- `, quote
  lines `> `, preformatted fenced with triple backticks. Attachments: `pretext`, `author_name`,
  `title` (with `title_link` as `<link|title>`), `text`, `fields` as `title: value`, `footer`,
  their own `blocks`; `fallback` only when none of those render; unfurls (`from_url` or
  `original_url`) only when `text` is empty (D16). Lines joined with `\n`; empty
  result → `None`; cap 40,000.
- **Test seam:** `slack.messages(...)` and `slack.thread(...)` with patched `api_call`.
- **Edge cases:** `header`/`section` `text` not a dict → skipped (`markdown` blocks carry `text`
  as a plain string and are rendered); fields not a list → skipped; attachment with
  only `fallback` → fallback; a segment equal to stripped `text` is dropped (D17).
- **Deliverable:** a Datadog-style message with empty `text` and attachments returns readable
  `structured_text`, and an attached file is listed in `files`.
- **Verify:** the M1 focused test set passes, including new `plugins/slack/tests/test_slack_blocks.py` and projection tests in `test_slack_history.py`; `scripts/dev ruff check plugins/slack` and `scripts/dev ruff format --check plugins/slack` clean.
- **Outcome:** Built `blocks.py` (`structured_text`) and added `structured_text` and `files` to
  `_project()`; absent or `null` `text` becomes `""`. Projection tests landed in the new
  `test_slack_blocks.py` (history and thread) rather than `test_slack_history.py`. A render left
  with only dividers returns `null`, so a duplicate section plus divider doesn't produce `---`.
  `SKILL.md` Message example, field descriptions and the cap note updated; README lists
  `blocks.py`. Evidence: focused set `371 passed`; ruff check and format clean on `plugins/slack`.

## Deviations

- Code review: D16 narrowed. Shared-message attachments (`is_share` or `is_msg_unfurl`) are
  rendered even when `text` is set, and their `message_blocks` are rendered too, because a
  forwarded alert with an "FYI" comment otherwise lost the alert body. Plain link previews still
  render only when `text` is empty.
- Code review: `client.download()` takes an `oversize_error` (as `plugins/google/common.py`
  does) instead of building its own message, so the declared and streamed oversize errors match.

## Risks

- Live Slack behaviour is not tested: whether `files.slack.com` ever redirects a valid download,
  and whether some workspaces (Enterprise Grid) serve downloads from another host. If so,
  downloads fail closed with `SlackDownloadError`, which is safe but would need a host addition.
- Existing tokens lack `files:read`; users must re-run `archie auth login slack`. If Slack rejects
  authorize requests for user scopes the app doesn't list (unverified), every Slack login fails
  until an admin adds `files:read` to the app's User Token Scopes. Documented in the README and
  the PR body.

## Review

- Plan review: two passes. Pass 1 fixed: added D13 (`require_read()` gate) with an AC (the
  ❌); split M1 to the download path and moved the `files` projection to M2; ACs for the `files`
  caps and the error-mapping cases; D15 for HTML with absent `mimetype`; `permalink` null when
  unsafe or over 2,048 characters; named the README module list and `SKILL.md` lines to change and
  kept `files.info` out of `SKILL.md`; D14 makes `client.download()` authoritative for host
  checks; tombstoned files stay in `files`; `markdown` exempted from the dict-`text` rule.
  Pass 2 fixed: `tests/test_providers.py`, `docs/auth-credentials.md` and the `plugin.yaml`
  comment named in M1 and added to Verify; D16 (unfurls only when `text` is empty) and D17 (drop
  segments repeating `text`) with an AC; said where the `file_projection` caps are tested; added
  `ruff format --check` to Verify.
- Code review: one round, `general` and `risk`. Risk: no findings. General, fixed: duplicated
  oversize message (now `oversize_error`, a deviation); `_is_html` counted
  `application/xhtml+xml` but the exemption didn't (now `text/html` only); added a test that
  `files.slack.com:443` is accepted and one that a non-int `size` falls back to the streamed cap.
  General ❓ on shared messages: agreed, fixed (deviation). Risk ❓ on the Slack app's User Token
  Scopes: not verifiable here; README Credential section now says to add `files:read` to the app
  and re-run login, and the PR body flags it.
- Merge risk: Medium: adding `files:read` could make Slack logins fail until the Slack app lists the scope (unverified; documented, fixed by an app setting); the download path is fenced by an exact-host check, no redirects and a 50 MiB cap, all tested.

## Outcome

`slack.messages` and `slack.thread` items now carry `structured_text` (blocks and legacy
attachments rendered as text, `null` for ordinary messages) and `files` (metadata only).
`slack.download_file` takes a file ID or Slack file link and writes the Slack-hosted file to a
new private temp directory; the token only goes to `https://files.slack.com`, redirects are
refused, and files over 50 MiB, remote files and HTML sign-in pages are refused. `files:read`
added to the manifest.

Evidence: full suite `7421 passed` before review fixes; after them the focused set
(`plugins/slack/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py tests/test_providers.py`)
`374 passed`; `ruff check .` and `ruff format --check .` clean.

Not verified: behaviour against a live Slack workspace (real `files.info` responses, whether
`files.slack.com` ever redirects a valid download, whether Slack rejects logins for scopes the
app doesn't list).

PR: https://github.com/simon-downes/archie-nexus/pull/116

## Follow-ups

- Structured text and file metadata in `slack.search` results, once the Real-time Search result
  shape for them is known.
