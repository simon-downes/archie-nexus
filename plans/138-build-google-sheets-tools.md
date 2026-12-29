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
| D9 | Shared temp-file writer | Move `_download_name` / `_write_download` to `common.py` as `download_name` / `write_download`, unchanged: the `archie-drive-` prefix and "Drive file could not be written" stay for all callers | Import privates from `drive.py`; duplicate; per-caller prefix/message | Three callers (`drive.read`, `drive.export`, `sheets.download`); every one writes content of a Drive file, so the existing prefix and message stay accurate | self |
| D10 | Tab selection | `tab`: `None` = first tab by index, `str` = exact title, `int` = `sheet_id`. `bool`, negative ints and other types → `GoogleValidationError`; a title or id with no match → `GoogleNotFoundError` listing up to 50 titles | Case-insensitive match | Titles can differ only by case; the error lets the agent self-correct; `bool` is rejected as in `common.bounded_limit` | self |
| D11 | `sheets.read` size bound | Resolve every read to a bounded rectangle (missing columns → `A`..last grid column, missing rows → 1..grid row count, clipped to the grid). Request at most 200,000 grid cells (`rows = 200_000 // width`, +1 row to detect more), then return at most 50,000 cells of the data actually returned (trailing empty columns are trimmed by the API), cut at whole rows. When rows remain, return `truncated: true` and `next_range`: the same rectangle starting at the first unreturned row (`B16671:D90000`). The 20 MiB response cap is a backstop | Grid-width-only cap; trim-after-fetch for ranged reads; a row-limit argument | Grid width overstates data width (Brand tab: 27 grid columns, 6 used), so a grid-only cap would split a 23k-cell tab into three calls; one rule makes ranged and unranged continuation identical | self |
| D12 | Row shape | Pad every row to the returned width with `""` | API's ragged rows | Agents index columns by position; ragged rows shift meaning | self |
| D13 | `sheets.inspect` bound | Same rectangle rule as D11 with a 10,000 grid-cell cap: with no `range`, rows = `min(200, grid rows, max(1, 10_000 // width))`; a `range` over the cap is cut to the rows that fit, with `truncated: true` and `next_range`. Lists capped (formulas 1,000, notes 500, others 200), each with a `truncated` flag | Whole tab; rejecting large ranges | Grid data is the expensive Sheets call; continuing beats failing | self |
| D14 | `sheets.inspect` cell-level detail | Formulas and notes per cell; data validation and number formats grouped (identical rule → cell count + first 10 cells; number format → per column, most common) | Per-cell for everything | Validation and formats usually cover whole columns; per-cell lists flood context | self |
| D15 | `drive.export` formats | Sheet: `xlsx`, `ods`, `pdf`; Doc: `docx`, `odt`, `pdf`, `md`, `txt`; Slides: `pptx`, `odp`, `pdf`, `txt`. Non-native files → `GoogleValidationError` pointing at `drive.read` | All Drive export MIME types; CSV for Sheets | CSV via Drive is first-tab only (`sheets.download` covers it); the list covers the stated uses | self |
| D16 | Non-Sheet passed to `sheets.*` | Let the Sheets API error surface (sanitised by `common._google_get`); the skill says to use `drive.read` for uploaded `.xlsx` | Drive metadata pre-read on every call | Saves a request per call; the provider message already says the operation isn't supported | self |
| D17 | Discovery handoff for Sheets | `google.search` file results with the spreadsheet MIME type hand off to `sheets.tabs` | Always `drive.metadata` | Points the agent at the tool that shows the tabs | user (chat) |
| D18 | Outline mask for `read`/`download`/`inspect`/`tab_titles` | A light `outline` mask (`properties(title)`, `namedRanges(name,range)`, `sheets.properties`) | The full `sheets.tabs` mask | These callers only need titles, ids, grid size and named ranges; `drive.read` pays it on every Sheet read | self |

## Requirements

- MUST add a `sheets` namespace with `sheets.tabs`, `sheets.read`, `sheets.inspect` and `sheets.download`, each gated by `require_read()`.
  - AC: with reads disabled each raises `GoogleAuthorizationError` before any provider call.
- MUST make `sheets.tabs(file_id)` return `{file_id, title, locale, time_zone, named_ranges: [{name, range}], tabs: [{title, sheet_id, index, type, hidden, row_count, column_count, frozen_rows, frozen_columns, has_basic_filter, filter_views, merges, conditional_formats, protected_ranges, banded_ranges, charts}], provenance: "google.sheets"}`; the per-tab structure fields are counts, and `named_ranges[].range` is A1 with the tab title.
  - AC: a fake two-tab workbook projects to that shape; the `fields` mask has no `data`.
- MUST make `sheets.read(file_id, tab=None, range=None, values="formatted")` return `{file_id, title, tab, sheet_id, range, values, rows, row_count, column_count, truncated, next_range, provenance: "google.sheets"}`, where `range` is the A1 rectangle read without the tab prefix, `rows` a list of lists and `next_range` `null` unless truncated. `values` is `formatted` / `raw` / `formula`, mapping to `FORMATTED_VALUE` / `UNFORMATTED_VALUE` (+ `dateTimeRenderOption=FORMATTED_STRING`) / `FORMULA`.
  - AC: each `values` option sends the mapped params; an unknown option raises `GoogleValidationError` before any provider call.
- MUST resolve `tab` per D10 and quote titles in A1 notation (`'It''s'!A1:B2`), percent-encoding the A1 string in the URL path with `quote(..., safe="")`.
  - AC: `tab=None` picks index 0; a title with `'` and `/` is quoted and encoded; `tab=<sheet_id>` works; `tab=True` and `tab=-1` raise `GoogleValidationError`; an unknown title or id raises `GoogleNotFoundError` naming the valid titles.
- MUST validate `range` as A1 without a sheet prefix (`A1:F200`, `A:C`, `2:10`, `B5`).
  - AC: `Sheet1!A1`, `A1:`, `''` and `ZZZZ1` raise `GoogleValidationError` before any provider call.
- MUST bound `sheets.read` per D11 and pad rows per D12.
  - AC: a 3-column, 100,000-row grid with no range requests `A1:C66667`; when 66,667 rows of 3 cells return, the result has 16,666 rows, `truncated: true`, `next_range: "A16667:C100000"`. `range="B5:D90000"` on that grid continues as `B16671:D90000`. A tab whose data fits returns `truncated: false`, `next_range: null`. Ragged rows are padded with `""`.
- MUST make `sheets.download(file_id, tab=None, range=None, values="raw")` write the selected rectangle as UTF-8 CSV to a new private temp file (mode 0600, `common.write_download`) and return `{file_id, title, tab, sheet_id, range, values, format: "file", path, mime_type: "text/csv", size, row_count, column_count, provenance: "google.sheets", content: null}`. The values response is capped at 50 MiB (`GoogleDownloadError`); the cell caps of D11 don't apply.
  - AC: the written file parses back with `csv` to the fake rows; the name is `<workbook>-<tab>.csv` reduced by `download_name`; an oversize response raises `GoogleDownloadError` and writes nothing.
- MUST make `sheets.inspect(file_id, tab=None, range=None)` return `{file_id, title, tab, sheet_id, range, truncated, next_range, formulas: [{cell, formula}], notes: [{cell, note}], data_validation: [{condition, values, strict, cells, sample}], number_formats: [{column, type, pattern, cells}], merges: [a1], basic_filter, filter_views: [{title, range, criteria, sort}], conditional_formats: [{ranges, kind, condition, values}], protected_ranges: [{range, description, warning_only}], banded_ranges: [a1], charts: [{chart_id, title}], named_ranges: [{name, range}], list_truncated: {<list>: bool}, provenance: "google.sheets"}`. Structure lists come from the grid response, which Google limits to objects intersecting the inspected range; `named_ranges` come from the outline, filtered to the tab. Caps per D13/D14.
  - AC: a fake grid payload projects to those fields with A1 references; with no range on a 26-column, 1,000-row grid the request range is `A1:Z200`; on a 100-column grid it is `A1:CV100`.
- MUST add `drive.export(file_id, format)` per D15, writing to a private temp file named `<name>.<ext>`, and returning the `drive.read` download envelope (`file`, `folder_id`, `format: "file"`, `path`, `mime_type`, `size`, `provenance`, `content: null`).
  - AC: a Sheet exported as `xlsx` sends the xlsx MIME type to `files/{id}/export`; `docx` on a Sheet and any format on a PDF raise `GoogleValidationError` with no export call.
- MUST make every `drive.read` that exports a Sheet as CSV (formats `auto`, `text` and `csv`, which all reach the same export) add `tabs` (titles in index order) and `handoff: "sheets.tabs"`, failing open per D8. Meet's private `read_reference` calls never reach a Sheet export and are unchanged.
  - AC: the CSV result includes both keys for each of the three formats; when the tab lookup raises a `GoogleError` the result has `tabs: null` and the CSV. Docs results have neither key.
- MUST make `google.search` file results for Sheets hand off to `sheets.tabs`.
  - AC: a Drive `files` payload item with the spreadsheet `mimeType` yields `handoff: "sheets.tabs"`; other files keep `drive.metadata`.
- MUST document the new functions and changed behaviour in `skills/google/SKILL.md` (frontmatter description, surface table, Drive section incl. the `.xlsx` follow-up, new Sheets section, Unsupported list entry about exporting native files) and `README.md` (intro API list, namespace counts, functions, a setup note that the Sheets API must be enabled on the OAuth client's GCP project, and what happens when it isn't), and update `plugin.yaml` (`namespaces`, `summary`, read hint) and the `__init__.py` docstring.
  - AC: `tests/test_plugin_layout.py` passes; `rg -n "Five namespaces|all five" plugins/google` returns nothing.
- MUST NOT change OAuth scopes.
  - AC: `git diff main -- plugins/google/plugin.yaml` shows no change under `scopes`.

Out of scope: Sheets writes, `docs` / `slides` namespaces, chart images, pivot-table detail, cell formatting beyond number formats (colours, fonts), per-tab CSV through Drive.

## Design

### Overview

A new `plugins/google/sheets.py` wraps three Sheets API calls behind `sheets_request(operation, payload, token)`, mirroring `drive_request`: `outline` (light `spreadsheets.get` mask, D18), `structure` (the `sheets.tabs` mask) and `values` (`values.get`), plus `grid` (`spreadsheets.get` with `ranges` and grid data). `sheets.tabs` makes one `structure` call; `read`, `download` and `inspect` make an `outline` call to resolve the tab and grid size, then one data call. `drive.py` gains `drive.export` and uses a private `sheets.tab_titles` seam (one `outline` call) for `drive.read`.

### Code structure

- `plugins/google/sheets.py` (new): `sheets_request`, A1 helpers (column letters, title quoting, range parsing/validation, rectangle resolution, GridRange → A1), tab resolution, projections, the four `@tool(namespace="sheets")` functions, and private `tab_titles(file_id, token)`.
- `plugins/google/common.py`: gains `download_name` and `write_download` (moved from `drive.py`, D9), and an `oversize_error` parameter on `google_json` passed through to `_google_get`, as `google_bytes` already does.
- `plugins/google/drive.py`: `drive_request` gains an `export_file` operation (`google_bytes` on `files/{id}/export`, 50 MiB, 120 s); new `export` tool; `read_reference` adds `tabs`/`handoff` after a Sheet export.
- `plugins/google/discovery.py`: `search_sources` carries `mimeType` into each file dict; `_reference` uses `handoff: "sheets.tabs"` for the spreadsheet MIME type.
- `plugins/google/__init__.py`, `plugin.yaml`, `README.md`, `skills/google/SKILL.md`.
- Tests: new `plugins/google/tests/test_google_sheets.py`; extend `test_google_drive.py` (and move its `drive.os.open` / `drive.tempfile.mkdtemp` patches at lines ~212-234 to `common`), `test_google_discovery.py`.

Follow `drive.py` for the request seam, projection style (`clean`, bounded lists) and download envelope; follow `tests/test_google_drive.py` for monkeypatching the request seam and the `temp_root` fixture.

### Data flow

- `sheets.read`: validate args → `require_read()` → `outline` → resolve tab → resolve rectangle (D11) → `values` on `/values/{quote(a1)}` → trim to 50,000 cells at whole rows, pad, project.
- `sheets.download`: as `read` but the rectangle is the whole range/tab and no cell cap → CSV bytes → `write_download`.
- `sheets.inspect`: validate → `require_read()` → `outline` → resolve tab and rectangle (D13) → `grid` (`ranges=<a1>`, `fields=sheets(properties(sheetId,title),merges,basicFilter,filterViews,conditionalFormats,protectedRanges,bandedRanges,charts(chartId,spec(title)),data(startRow,startColumn,rowData(values(userEnteredValue,note,dataValidation,userEnteredFormat/numberFormat))))`) → project; named ranges from the `outline`.
- `drive.read` (Sheet): existing export → `tab_titles` → envelope gains `tabs`, `handoff`.

### Error handling

- Provider errors use the existing `common._google_get` mapping (401/403/404/429/other). A disabled Sheets API returns 403 `SERVICE_DISABLED`, which surfaces as `GoogleAuthorizationError` with Google's message; `drive.read` treats it per D8.
- Oversized responses: `values` for `read` 20 MiB → `GoogleTransportError` asking for a smaller range or `sheets.download`; `values` for `download` 50 MiB → `GoogleDownloadError`; `export_file` 50 MiB → `GoogleDownloadError`; `grid` 10 MiB → `GoogleTransportError` asking for a smaller range. All via `oversize_error`.
- Malformed provider JSON (missing `sheets`, non-list values) projects to empty values, as in `drive.py`.

### Non-functional

- No token leaves `common.py` helpers. Downloads/exports reuse the 0600 private temp-dir writer and shell-safe names.
- Every list in a result has a numeric cap (D11, D13, D14).

## Milestones

The plugin test row below is `scripts/dev test plugins/google/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py`, plus `scripts/dev ruff check plugins/google` and `scripts/dev ruff format --check plugins/google`.

### [ ] M1 — Read any tab with sheets.tabs and sheets.read

- **Approach:** create `sheets.py` with `sheets_request` (`outline`, `structure`, `values`), A1 helpers, tab and rectangle resolution, `tabs` and `read`; add `oversize_error` to `common.google_json`; register in `__init__.py`; update `plugin.yaml` namespaces, summary, read hint; document both in SKILL.md (frontmatter, surface table, Sheets section) and README (intro, counts, functions, Sheets API setup note). ⚠️ The `values` API trims trailing empty rows and cells; detect truncation from the extra requested row.
- **Test seam:** `sheets.tabs` / `sheets.read` with `sheets.sheets_request` monkeypatched; `sheets_request` URL/params with `sheets.google_json` monkeypatched.
- **Edge cases:** reads disabled → `GoogleAuthorizationError`; unknown tab → `GoogleNotFoundError`; bad range/values/tab type → `GoogleValidationError`; empty tab → `rows: []`, `truncated: false`; range beyond the grid → clipped.
- **Deliverable:** an agent can list tabs and read any tab's cells.
- **Verify:** the plugin test row passes.
- **Outcome:**

### [ ] M2 — Download a tab as CSV with sheets.download

- **Approach:** move `_download_name` / `_write_download` to `common.py` as `download_name` / `write_download`; update `drive.py` and the `drive.os.open` / `drive.tempfile.mkdtemp` patches in `test_google_drive.py` to target `common`; add `download` to `sheets.py` using `csv.writer` over `io.StringIO`, encoded UTF-8; skill + README.
- **Test seam:** `sheets.download` with `sheets_request` monkeypatched and the `temp_root` pattern from `test_google_drive.py`.
- **Deliverable:** a per-tab CSV file on disk for processing elsewhere.
- **Verify:** the plugin test row passes, including the existing Drive download tests.
- **Outcome:**

### [ ] M3 — Export whole files with drive.export

- **Approach:** `export_file` operation in `drive_request`; `export` tool with the D15 format table; metadata pre-read through `read_reference(file_id, "metadata")`; skill (Drive section, Unsupported list, `.xlsx` follow-up) + README.
- **Test seam:** `drive.export` with `drive.drive_request` monkeypatched.
- **Deliverable:** xlsx/docx/pptx/pdf exports land as temp files.
- **Verify:** the plugin test row passes.
- **Outcome:**

### [ ] M4 — Describe structure with sheets.inspect

- **Approach:** `grid` operation and `inspect` tool per D13/D14; GridRange → A1 helper shared with `sheets.tabs` named ranges; skill + README.
- **Test seam:** `sheets.inspect` with `sheets_request` monkeypatched with a realistic grid payload.
- **Deliverable:** formulas, filters, validation, formats and other structure for a tab.
- **Verify:** the plugin test row passes.
- **Outcome:**

### [ ] M5 — Point drive.read and google.search at sheets

- **Approach:** `read_reference` calls `sheets.tab_titles` (lazy import, as `meet.py` imports `drive`) after a successful Sheet CSV export; `discovery.search_sources` carries `mimeType` and `_reference` picks the handoff from it; skill + README.
- **Test seam:** `drive.read` with `drive_request` and `sheets.tab_titles` monkeypatched; `google.search` with `discovery.google_json` monkeypatched to return a `files` payload with `mimeType`.
- **Deliverable:** agents reading a Sheet through Drive see all tab names and the handoff.
- **Verify:** the plugin test row passes, including the Meet tests.
- **Outcome:**

## Deviations

## Risks

- Drive's export endpoint rejects files over about 10 MB with a 403 (`exportSizeLimitExceeded`); `drive.export` surfaces it as `GoogleAuthorizationError` with Google's message rather than a custom error.
- I plan a live check of the new tools against the user's sheet after M4 by importing the worktree module in exec with the borrowed plugin context; until then the live prototype only exercised `spreadsheets.get` and `values:batchGet`; `values.get` with a path range and grid-data field masks are verified only against fakes.

## Review

- Plan review pass 1: all findings accepted and fixed. Result envelopes for `sheets.*` and `drive.export` are now in Requirements; `format="text"` on a Sheet is included (same export path); D11 rewritten as one rectangle rule with `next_range` for ranged and unranged reads; D13 given a mechanism and consistent ACs; D10 rejects `bool`/negative ints; D9 states the prefix and message stay; `google_json` gains `oversize_error` (Code structure); discovery carries `mimeType` through `search_sources`; README/skill/manifest/docstring updates listed, with a Sheets API setup note; M2 names the tests to repoint; D18 adds a light outline mask; inspect named ranges come from the outline; A1 path encoding stated; Verify commands written out.

## Outcome

PR: pending

## Follow-ups
