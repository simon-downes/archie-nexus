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
