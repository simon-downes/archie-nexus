# 138 — Google Sheets tools

Status: planning
Branch: build-it/138-google-sheets-tools (base: main @ 9e1b503)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/138-google-sheets-tools

## Objective

`drive.read` exports a Google Sheet as CSV through Drive, which returns only the first tab and
gives no sign that other tabs exist. Add a `sheets` namespace that reads any tab through the
Sheets API v4 (outline, values, structure, per-tab CSV download), a generic `drive.export` for
whole-file format conversion (xlsx, docx, pdf, ...), and make `drive.read` and `google.search`
point agents at the new tools.

## Context

The user asked why the Google Drive plugin can't handle multi-tab Sheets. Common use cases, in
the user's words: fetch the data from a sheet in a workbook (most common); download the data as
CSV to process elsewhere; understand the broader structure (filters, formatting, formulas);
export to xlsx.

Agreed in conversation before the build:

- Drive is the generic file container (search, metadata, comments, download, format export).
  Type namespaces (`sheets` now; `docs`, `slides` later) cover the inside of one file type via
  its own API.
- `sheets.read` takes a raw/formatted argument; the default is whatever reads best for agents.
- The Sheets API is enabled on the GCP project. A live prototype through exec confirmed that
  `spreadsheets.get` (with a `fields` mask) and `values:batchGet` work with the existing
  `drive.readonly` token; the Sheets reference lists `drive.readonly` as an accepted scope.

Codebase facts:

- Plugin lives in `plugins/google/`: one module per namespace (`drive.py`, `mail.py`, ...),
  `common.py` holds errors, validation, `credential()`, `require_read()` and the HTTP helpers
  `google_json` / `google_text` / `google_bytes`. `__init__.py` imports the modules relatively.
- `drive.py` routes every provider call through `drive_request(operation, payload, token)`,
  which tests monkeypatch. `_download_name` / `_write_download` write downloads to
  `tempfile.mkdtemp(prefix="archie-drive-")` with mode 0600.
- `meet.py` uses `drive.read_reference` as a private seam (pattern for cross-module reuse).
- `tests/test_plugin_layout.py` requires every tool `ns.fn` to appear as `` `ns.fn( `` in the
  plugin's skill, and every declared namespace to have tools.
- `discovery.py` maps result types to fixed `handoff` names (`file` → `drive.metadata`).

## Baseline

- Check commands: `scripts/dev test plugins/google/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py`; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`; full `scripts/dev test` before the PR.
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (322 passed in the plugin row; ruff clean on `plugins/google`)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How to reach non-first tabs | Sheets API v4 (`sheets.googleapis.com`) | Drive xlsx export only; undocumented `docs.google.com/.../export?gid=` | The API gives tab outline, per-tab values and structure without parsing a workbook; the `gid` URL is not a documented API | user (chat) |
| D2 | Namespace split | `drive` = file-level ops for any type (incl. format export); `sheets` = inside a Sheet | Put everything under `drive` | Docs/Slides namespaces are planned; keeps Drive the generic container | user (chat) |
| D3 | Where xlsx/docx/pdf export lives | Generic `drive.export(file_id, format)` | `sheets.download(format="xlsx")` | Export is a whole-file operation that also serves Docs/Slides | user (chat) |
| D4 | `sheets.read` default rendering | `values="formatted"` (`FORMATTED_VALUE`) | `raw` | Formatted keeps currency, percent and date meaning that agents otherwise misread (0.12, date serials); `raw` stays available | user (chat) |
| D5 | `sheets.download` default rendering | `values="raw"` | `formatted` | Output is for other programs; "£2,118,460" is awkward to process | user (chat) |
| D6 | Dates in `raw` mode | `UNFORMATTED_VALUE` + `dateTimeRenderOption=FORMATTED_STRING` | `SERIAL_NUMBER` | Raw numbers for arithmetic without turning dates into serials | self |
| D7 | `drive.read` on a Sheet | Keep first-tab CSV; add `tabs` (titles) and `handoff: "sheets.tabs"` | Return a reference only | Existing callers keep working; the agent learns other tabs exist | user (chat) |
| D8 | `drive.read` when the tab lookup fails | Fail open: `tabs: null`, `handoff` still set, CSV still returned | Fail the read | The CSV export already succeeded; the tab list is a hint | self |
| D9 | Shared temp-file writer | Move `_download_name` / `_write_download` to `common.py` as `download_name` / `write_download` | Import privates from `drive.py`; duplicate | Three callers (`drive.read`, `drive.export`, `sheets.download`); `common.py` is where shared plugin helpers live | self |
| D10 | Tab selection | `tab`: `None` = first tab by index, `str` = exact title, `int` = `sheet_id`; unknown → `GoogleNotFoundError` listing up to 50 titles | Case-insensitive match | Titles can differ only by case; the error lets the agent self-correct | self |
| D11 | `sheets.read` size bound | 50,000 cells per call. With no `range`, request only the rows that fit (`cap // grid columns`, +1 row to detect more) and return `next_range`; with a `range`, trim to the cap after fetching, guarded by a 20 MiB response cap | Fixed row limit argument | A cell cap fits wide and narrow tabs; the Brand tab (~23k cells) fits in one call | self |
| D12 | Row shape | Pad every row to the returned width with `""` | API's ragged rows | Agents index columns by position; ragged rows shift meaning | self |
| D13 | `sheets.inspect` bound | Default range = first 200 rows of the tab; at most 10,000 cells of grid data; lists capped (formulas 1,000, notes 500, others 200) with `truncated` flags | Whole tab | Grid data is the expensive Sheets call | self |
| D14 | `sheets.inspect` cell-level detail | Formulas and notes per cell; data validation and number formats grouped (identical rule → cell count + first 10 cells; number format → per column, most common) | Per-cell for everything | Validation and formats usually cover whole columns; per-cell lists flood context | self |
| D15 | `drive.export` formats | Sheet: `xlsx`, `ods`, `pdf`; Doc: `docx`, `odt`, `pdf`, `md`, `txt`; Slides: `pptx`, `odp`, `pdf`, `txt`. Non-native files → `GoogleValidationError` pointing at `drive.read` | All Drive export MIME types; CSV for Sheets | CSV via Drive is first-tab only (`sheets.download` covers it); the list covers the stated uses | self |
| D16 | Non-Sheet passed to `sheets.*` | Let the Sheets API error surface (sanitised by `common._google_get`); the skill says to use `drive.read` for uploaded `.xlsx` | Drive metadata pre-read on every call | Saves a request per call; the provider message already says the operation isn't supported | self |
| D17 | Discovery handoff for Sheets | `google.search` file results with the spreadsheet MIME type hand off to `sheets.tabs` | Always `drive.metadata` | Points the agent at the tool that shows the tabs | user (chat) |

## Requirements

- MUST add a `sheets` namespace with `sheets.tabs`, `sheets.read`, `sheets.inspect` and `sheets.download`, each gated by `require_read()`.
  - AC: with reads disabled each raises `GoogleAuthorizationError` before any provider call.
- MUST make `sheets.tabs(file_id)` return the workbook title, locale, time zone, named ranges, and per tab: title, `sheet_id`, index, type, hidden, row/column count, frozen rows/columns, and counts of merges, filter views, conditional formats, protected ranges, banded ranges and charts, plus whether a basic filter exists.
  - AC: a fake two-tab workbook projects to that shape; no cell data is requested (the `fields` mask has no `data`).
- MUST make `sheets.read(file_id, tab=None, range=None, values="formatted")` return one tab's cells for `values` in `formatted` / `raw` / `formula`, mapping to `FORMATTED_VALUE` / `UNFORMATTED_VALUE` (+ `dateTimeRenderOption=FORMATTED_STRING`) / `FORMULA`.
  - AC: each `values` option sends the mapped params; an unknown option raises `GoogleValidationError` before any provider call.
- MUST resolve `tab` per D10 and quote titles in A1 notation (`'It''s'!A1:B2`).
  - AC: `tab=None` picks index 0; a title with `'` is quoted with `''`; `tab=<sheet_id>` works; an unknown tab raises `GoogleNotFoundError` naming the valid titles.
- MUST validate `range` as A1 without a sheet prefix (`A1:F200`, `A:C`, `2:10`, `B5`).
  - AC: `Sheet1!A1`, `A1:`, `''` and `ZZZZ1` raise `GoogleValidationError` before any provider call.
- MUST bound `sheets.read` at 50,000 cells per D11 and pad rows per D12.
  - AC: a 3-column tab of 20,000 grid rows with no range requests `A1:C16667`; when 16,667 rows come back the result has 16,666 rows, `truncated: true` and `next_range: "16667:20000"`. A ranged read returning 60,000 cells is trimmed to whole rows within the cap with `truncated: true`. Ragged rows are padded.
- MUST make `sheets.download(file_id, tab=None, range=None, values="raw")` write the tab as UTF-8 CSV to a new private temp file (mode 0600, shell-safe name) and return `format: "file"`, `path`, `mime_type: "text/csv"`, `size`, `row_count`, `column_count`, `content: null`. It is capped at 50 MiB of provider response.
  - AC: the written file parses back with `csv` to the fake rows; the name is `<workbook>-<tab>.csv` reduced to `[A-Za-z0-9._-]`.
- MUST make `sheets.inspect(file_id, tab=None, range=None)` return, for the inspected range: formulas (cell + formula), notes, grouped data validation, per-column number formats, merges, basic filter and filter views (range, per-column criteria, sort), conditional formats (ranges, rule kind, condition type and values), protected ranges, banded ranges, charts (id, title) and named ranges on the tab, with caps and `truncated` per D13/D14.
  - AC: a fake grid payload projects to those fields with A1 cell references; with no range the request range is `A1:<last col>200` (or the grid size if smaller).
- MUST add `drive.export(file_id, format)` per D15, writing to a private temp file named `<name>.<ext>`, and returning the same `format: "file"` envelope as a `drive.read` download.
  - AC: a Sheet exported as `xlsx` sends the xlsx MIME type to `files/{id}/export`; `docx` on a Sheet and any format on a PDF raise `GoogleValidationError` with no export call.
- MUST make `drive.read` on a Sheet (format `auto` or `csv`) add `tabs` (titles in index order) and `handoff: "sheets.tabs"`, failing open per D8.
  - AC: the CSV result includes both keys; when the tab lookup raises a `GoogleError` the result has `tabs: null` and the CSV. Docs results are unchanged.
- MUST make `google.search` file results for Sheets hand off to `sheets.tabs`.
  - AC: a spreadsheet file result has `handoff: "sheets.tabs"`; other files keep `drive.metadata`.
- MUST document every new function in `skills/google/SKILL.md` (including the public-surface table and the Unsupported list) and in `README.md`, and declare `sheets` in `plugin.yaml`.
  - AC: `tests/test_plugin_layout.py` passes.
- MUST NOT change OAuth scopes.
  - AC: `plugin.yaml` scopes are unchanged in the diff.

Out of scope: Sheets writes, `docs` / `slides` namespaces, chart images, pivot-table detail, cell formatting beyond number formats (colours, fonts), per-tab CSV through Drive.

## Design

### Overview

A new `plugins/google/sheets.py` wraps three Sheets API calls behind `sheets_request(operation, payload, token)`, mirroring `drive_request`. Every public tool first fetches the cheap workbook outline (`spreadsheets.get` with a `fields` mask) to resolve the tab and its grid size, then makes one data call. `drive.py` gains `drive.export` and uses a private `sheets.tab_titles` seam for `drive.read`.

### Code structure

- `plugins/google/sheets.py` (new): `sheets_request`, A1 helpers (column letters, title quoting, range validation, GridRange → A1), tab resolution, projections, the four `@tool(namespace="sheets")` functions, and private `tab_titles(file_id, token)`.
- `plugins/google/common.py`: gains `download_name` and `write_download` (moved from `drive.py`, behaviour unchanged).
- `plugins/google/drive.py`: `drive_request` gains an `export_file` operation (`google_bytes` on `files/{id}/export`, 50 MiB, 120 s); new `export` tool; `read_reference` adds `tabs`/`handoff` for Sheets.
- `plugins/google/discovery.py`: per-item handoff override for the spreadsheet MIME type.
- `plugins/google/__init__.py`, `plugin.yaml` (namespaces, summary), `README.md`, `skills/google/SKILL.md`.
- Tests (new): `plugins/google/tests/test_google_sheets.py`; extend `test_google_drive.py`, `test_google_discovery.py`.

Follow `drive.py` for the request seam, projection style (`clean`, bounded lists) and download envelope; follow `tests/test_google_drive.py` for monkeypatching the request seam and the `temp_root` fixture.

### Data flow

- `sheets.read`: validate args → `require_read()` → `workbook` call → resolve tab → build A1 → `values` call (`/values/{a1}`) → pad, trim, project.
- `sheets.inspect`: validate → `require_read()` → `workbook` → resolve tab → `grid` call (`spreadsheets.get` with `ranges=<a1>` and a `fields` mask over `sheets(properties,merges,basicFilter,filterViews,conditionalFormats,protectedRanges,bandedRanges,charts,data(startRow,startColumn,rowData(values(userEnteredValue,note,dataValidation,userEnteredFormat/numberFormat))))`) → project.
- `drive.read` (Sheet): existing export → `tab_titles` → envelope gains `tabs`, `handoff`.

### Error handling

- Provider errors use the existing `common._google_get` mapping (401/403/404/429/other).
- Oversized responses: `values` 20 MiB → `GoogleTransportError` telling the agent to narrow the range or use `sheets.download`; `download` and `export` 50 MiB → `GoogleDownloadError`; `grid` 10 MiB → `GoogleTransportError` asking for a smaller range.
- Malformed provider JSON (missing `sheets`, non-list values) projects to empty values, as in `drive.py`.

### Non-functional

- No token leaves `common.py` helpers. Downloads/exports reuse the 0600 private temp-dir writer and shell-safe names.
- Every list in a result has a numeric cap (D11, D13, D14).

## Milestones

### [ ] M1 — Read any tab with sheets.tabs and sheets.read

- **Approach:** create `sheets.py` with `sheets_request` (`workbook`, `values` operations), A1 helpers, tab resolution, `tabs` and `read`; register in `__init__.py`; add `sheets` to `plugin.yaml` namespaces and summary; document both in SKILL.md (new Sheets section, surface table) and README. ⚠️ `values` API trims trailing empty rows/cells; detect truncation by requesting one extra row.
- **Test seam:** `sheets.tabs` / `sheets.read` with `sheets.sheets_request` monkeypatched; `sheets_request` URL/params with `sheets.google_json` monkeypatched.
- **Edge cases:** reads disabled → `GoogleAuthorizationError`; unknown tab → `GoogleNotFoundError`; bad range/values → `GoogleValidationError`; empty tab → `rows: []`, `truncated: false`.
- **Deliverable:** an agent can list tabs and read any tab's cells.
- **Verify:** `scripts/dev test plugins/google/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py` passes; ruff check/format clean.
- **Outcome:**

### [ ] M2 — Download a tab as CSV with sheets.download

- **Approach:** move `_download_name` / `_write_download` to `common.py` as `download_name` / `write_download` and update `drive.py` and its tests; add `download` to `sheets.py` using `csv.writer` into bytes and `write_download`; skill + README.
- **Test seam:** `sheets.download` with `sheets_request` monkeypatched and the `temp_root` pattern from `test_google_drive.py`.
- **Deliverable:** a per-tab CSV file on disk for processing elsewhere.
- **Verify:** plugin test row passes; existing Drive download tests still pass.
- **Outcome:**

### [ ] M3 — Export whole files with drive.export

- **Approach:** `export_file` operation in `drive_request`; `export` tool with the D15 format table; metadata pre-read through `read_reference(file_id, "metadata")`; skill (Drive section, Unsupported list) + README.
- **Test seam:** `drive.export` with `drive.drive_request` monkeypatched.
- **Deliverable:** xlsx/docx/pptx/pdf exports land as temp files.
- **Verify:** plugin test row passes.
- **Outcome:**

### [ ] M4 — Describe structure with sheets.inspect

- **Approach:** `grid` operation and `inspect` tool per D13/D14; GridRange → A1 helper; skill + README.
- **Test seam:** `sheets.inspect` with `sheets_request` monkeypatched with a realistic grid payload.
- **Deliverable:** formulas, filters, validation, formats and other structure for a tab.
- **Verify:** plugin test row passes.
- **Outcome:**

### [ ] M5 — Point drive.read and google.search at sheets

- **Approach:** `read_reference` calls `sheets.tab_titles` (lazy import, as `meet.py` does for `drive`) after a successful Sheet export; discovery adds the MIME-based handoff; skill + README.
- **Test seam:** `drive.read` with `drive_request` and `sheets.tab_titles` monkeypatched; `google.search` with `discovery.google_json` monkeypatched.
- **Deliverable:** agents reading a Sheet through Drive see all tab names and the handoff.
- **Verify:** plugin test row passes; Meet tests unchanged.
- **Outcome:**

## Deviations

## Risks

- Drive's export endpoint rejects files over about 10 MB with a 403 (`exportSizeLimitExceeded`); `drive.export` surfaces it as `GoogleAuthorizationError` with Google's message rather than a custom error.
- The live prototype only exercised `spreadsheets.get` and `values:batchGet`; `values.get` with a path range and grid-data field masks are verified only against fakes.

## Review

## Outcome

PR: pending

## Follow-ups
