# 125 — Config: move config.yaml into archie.db

Status: planning
Branch: build-it/125-config-in-database (base: main @ 07ce681)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/125-config-in-database

## Objective

GitHub issue #100. Every config key except the host bootstrap keys moves from
`~/.nexus/config.yaml` into `archie.db`, which becomes the source of truth. The first
`archie serve` after the upgrade backs up the file, imports it, and rewrites it with the
host keys only. An admin API reads and writes the documents with field-level errors and
revision conflicts. The CLI and TUI stop reading database-owned keys from the file.

## Context

- Read first: brain doc `projects/archie/nexus-roadmap/config-in-db.md` (settled
  decisions, the validation error contract, the freeze window) and the issue text.
- Host keys that stay in the file: `orchestrator.profiles`, `mounts`,
  `global.workspace_root`. Everything else moves, including
  `orchestrator.user_session_days` and the rest of `global`.
- Today `orchestrator/config_source.py` re-reads `config.yaml` on stat change;
  `get()` raises `ConfigError`, `latest()` falls back to the last valid config. Callers:
  `app.py` lifespan, `api.py`, `agent_api.py`, `access.py`, `login_web.py`, `titles.py`,
  `tracker.py`.
- Agent sync (`agent_api.answer_sync`) sends `msgspec.to_builtins(NexusConfig)` with a
  content-hash version (`shared/agent_sync.version_of`). The agent never reads the file.
- `store.py` owns migrations 1–6 (`MIGRATIONS`), `PRAGMA user_version`, flock.
  Credentials (`credential_store.py`) are one encrypted JSON row per provider.
- #101 (merged) put the form side of the error contract in `orchestrator/forms.py`:
  `FieldError = tuple[str, str]`, `save_response`, `constraint_attrs`.
- Credential field secrecy is a name heuristic today (`providers.is_secret_field`), used
  by the CLI prompt and the `/auth` page.
- msgspec keeps a `__post_init__` exception as `__cause__` of the `ValidationError`
  and reports the struct's path (`- at $.kiro`); probed in this worktree.
- The CLI reads `config.yaml` with `load_nexus_config()` in `cli.py` (main, start,
  serve, ls, shell), `login._command_url`, `auth._orchestrator_url`; `auth.py` also reads
  `plugins` and writes settings through `config_edit.set_plugin_settings`; the TUI reads
  `kiro.models` in `tui/commands._kiro_models`. `archie start` writes a default
  `config.yaml` with `global.model` and `global.region`, which would become stray keys.
- `archie config migrate` (`cli/config_cmd.py`) is the only `archie config` command:
  070 `tools`/`auth` → `plugins`, 122 removed keys, OAuth client-ID adoption.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`,
  `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none (only ignored `.venv-archie/` and caches)
- Failing before this work: none (6990 passed; ruff check and format clean)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the main checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | What happens to `archie config migrate` | The import runs its conversions (`migrate_config`, `strip_removed`, `adopt_client_ids`) before copying; the `archie config` group goes | Keep the command; drop legacy support | Old-format files upgrade with no manual step, and no CLI command edits the file | user Q1 |
| D2 | Documents | `core` (global minus `workspace_root`, `agent`, `orchestrator.user_session_days`, `kiro`) and `plugin:<id>` (a `PluginConfig`) | One document per section | Matches the brain doc; one plugin page saves one document | self |
| D3 | Struct split | New `CoreConfig`/`HostConfig` (+ `CoreGlobalConfig`, `HostGlobalConfig`, `CoreOrchestratorConfig`, `HostOrchestratorConfig`); `GlobalConfig` and `OrchestratorConfig` subclass the core parts and add the host field; `NexusConfig` keeps its shape | Change `NexusConfig`'s shape | `NexusConfig` is the agent sync wire value and is used everywhere; inheritance keeps one definition per field | self |
| D4 | What a document stores | The submitted value after validation, typed by the struct but only the keys that were given (sparse) | Full value with every default filled | Defaults that change in code keep applying to keys the user never set, as with the file today | self |
| D5 | ConfigSource before the import (no `core` row, no table, or no database) | Load the whole file as today | Defaults; an error | Import runs once at `archie serve` start; tests and tools that use `ConfigSource` without the lifespan keep working | self |
| D6 | Detecting database changes | Each `get()` reads `SELECT document, revision FROM config`; the assembled config is cached on (file signature, revisions) | In-process invalidation only | Correct for any writer, one small query per call | self |
| D7 | Agent sync version | Unchanged content hash of the assembled config | A hash of the revisions | It changes whenever a document revision changes the config, and also covers the host keys; no agent change | self |
| D8 | Unknown plugin documents at load (a plugin removed from the repo) | Ignored with one warning | Load error | No API deletes a document, so an error would leave the config unloadable | self |
| D9 | Import ordering and crash window | Back up, commit the documents, then rewrite the file atomically | Rewrite before commit | A crash after the commit leaves a loud stray-key error, with the config already in the database; the other order loses config silently | self |
| D10 | Context checks at import | Not enforced; logged as warnings | Fail the import | A config that loads today must still upgrade; the checks apply to saves | self |
| D11 | A save equal to the stored value | No-op: no revision bump, no history row | Always bump | History shows real changes only | self |
| D12 | Admin API shape | `GET /api/config`, `GET\|PUT /api/config/core`, `GET\|PUT /api/config/plugins/{plugin_id}`; PUT body `{"revision", "value"}`; 422 `{"error", "errors": [{path, message}]}`; 409 `{"error", "revision"}` | `/api/config/{document}` with `plugin:<id>` in the path | Readable paths and a 404 for unknown plugins at routing | self |
| D13 | Credential field spec | `credential.fields` entries are a name or `{name, secret: true, prefix: null}`; a bare name is secret; `StaticProvider` gains `field_specs`; `is_secret_field(provider, field)` reads it | Keep the name heuristic; separate `public`/`prefixes` lists | One source of truth for secrecy; the mapping form can grow labels for #83 | self |
| D14 | Hint format | Secret: `<prefix>…<last 4>` when the value starts with the declared prefix, else `…<last 4>`; only `…` (plus prefix) when fewer than 8 characters follow the prefix. Non-secret: the full value. OAuth rows: `{}` | Show first 5 | Brain doc masking rule; short values don't leak half their characters | self |
| D15 | Where hints live | New nullable `credentials.hints` JSON column, written by `_write_row`; NULL means not computed; backfilled in the lifespan when a key is loaded | A separate table | Rows already carry plain metadata (`expires_at`, `has_refresh`) the same way | self |
| D16 | Stray-key page names | `global.backend`, `global.model`, `agent.*` → Settings › Agents; `global.region`, `kiro.*` → Settings › Providers; `global.scratch_workspace`, `orchestrator.user_session_days` → Settings › General; `plugins.<id>` → Settings › Plugins › <id> | URLs | The pages don't exist until #102; tab names follow the mock | self |
| D17 | CLI host loader | `load_host_config()` takes only the host keys from the file and validates them; everything else is ignored | Error on other keys in the CLI | Before the import the file legitimately holds them; the orchestrator owns the stray-key error | self |
| D18 | TUI `kiro.models` | New `OrchestratorClient.kiro_models()` (`GET /api/config/core`), awaited when the picker opens; defaults on any error | Read once at TUI start | Follows saves without restarting the TUI; the picker must always open | self |
| D19 | Error type location | `shared/archie_shared/config_errors.py`: `FieldError` (NamedTuple path, message), `FieldValueError` (raised in `__post_init__`), `ConfigValidationError`, msgspec translation; `forms.FieldError` becomes that type | Orchestrator-only | Shared structs raise it; the orchestrator renders it | self |
| D20 | History columns | `config_history(history_id, document, revision, old_value, new_value, user_id, username, changed_at)` | user_id only | Survives deleting the user, for the History tab | self |

## Requirements

- MUST store config in migration 7 tables: `config(document, value, revision,
  updated_at, updated_by)` and `config_history` (D20), plus `credentials.hints`.
  - AC: `migrate()` on a version-6 database gives `user_version` 7 and these columns.
- MUST import once at `archie serve` start when no `core` row exists: back up
  `config.yaml` to `config.yaml.bak-<UTC stamp>`, run the legacy conversions (D1), copy the
  database-owned keys into `core` and `plugin:<id>` (revision 1, history rows with no user),
  then rewrite the file with only host keys. No file: an empty `core` row, no backup.
  - AC: a home with a full `config.yaml` (and one with 070 `tools:` sections) starts; the
    backup equals the original, the database holds the documents, the file holds only host
    keys, and `config_source.get()` equals the pre-upgrade `load_nexus_config()`.
  - AC: a second start changes nothing (no new backup, revisions unchanged).
  - AC: an invalid file fails startup with the validation error and writes nothing.
- MUST, after the import, fail the load when `config.yaml` holds a database-owned key,
  naming the key and its Settings page (D16).
  - AC: `agent: {turn_cost_limit: 5}` in the file → `ConfigError` mentioning `agent` and
    "Settings › Agents"; `latest()` keeps the last valid config.
- MUST assemble `NexusConfig` from the host file and the documents in `ConfigSource`,
  keeping `get()`/`latest()` semantics; a saved document applies on the next `get()`.
  - AC: after `save_document`, `config_source.get()` returns the new value without a
    restart; agent sync returns a new version and value.
- MUST save a whole document through one service function that validates with the
  structs and `validate_plugins` plus the context checks (catalogue keys for `global.model`
  and `agent.subagents.native.*`, `kiro.default_model` in `kiro.models`,
  `agent.compaction.tokens` ≤ the native Light model's context), checks the expected
  revision, bumps it, and writes history. Any error saves nothing.
  - AC: errors are `FieldError(path, message)` with dotted paths (`agent.compaction.percent`,
    `kiro.default_model`, `settings.<name>`) and plain-sentence messages; nothing written.
  - AC: a stale revision raises a conflict carrying the current revision; nothing written.
- MUST serve the admin API (D12): members read, admins write.
  - AC: member PUT → 403; admin PUT → 200 with the new revision; bad value → 422 with
    `errors`; stale revision → 409; unknown plugin → 404.
- MUST store a hint per credential field at save time (D13, D14) and backfill rows
  without one; pages read hints without decrypting.
  - AC: `CredentialStore.hints()` returns `{"github": {"personal_token": "github_pat_…abcd"}}`
    and `{"jira": {"email": "<full>"}}`; a row written before migration 7 gets hints at
    lifespan start.
- MUST make the CLI read only host keys from the file and use the API for plugin
  settings: `auth.is_enabled`, `auth._missing_settings`, saving prompted settings, and the
  TUI's `kiro.models`. `config_edit.py` and `archie config` are removed. `archie start`
  writes only host keys into a new `config.yaml`.
  - AC: CLI and TUI tests pass with a host-only `config.yaml`; `archie auth login` saves
    prompted settings with `PUT /api/config/plugins/<id>`.
- MUST update `docs/config.md` (host keys only; everything else in Settings) and
  `docs/architecture.md`, and the other docs that name `config.yaml` keys or
  `archie config migrate`.
- MUST keep `scripts/dev test` and `scripts/dev ruff check .` passing.

Out of scope: the web pages (#101, #102, #83), a history read API, deleting documents,
showing hints anywhere (pages arrive in #83).

## Design

### Overview

The file keeps host keys; the database keeps `core` and `plugin:<id>` JSON documents with
revisions. `ConfigSource` merges the two raw mappings and converts once into
`NexusConfig`. One service function validates and saves a document. The lifespan migrates,
imports once, backfills hints, then loads config as before.

### Code structure

- `shared/src/archie_shared/schemas.py`: split structs (D3), `HOST_KEYS`,
  `split_raw(raw) -> (host, core, plugins)`, `load_host_config(path=None, *, strays=
  "ignore" | "error")`, `stray_keys(raw)` with page names (D16),
  `assemble(host_raw, core_raw, plugins_raw) -> NexusConfig`. `__post_init__` checks raise
  `FieldValueError`. `load_nexus_config` stays (whole-file load, used before the import).
- `shared/src/archie_shared/config_errors.py` (new): D19.
- `shared/src/archie_shared/plugins/config.py`: `validate_plugins` raises
  `PluginConfigError(ValueError)` with document-relative `errors`; `str()` unchanged.
- `orchestrator/src/archie_orchestrator/store.py`: `_migration_7`.
- `orchestrator/src/archie_orchestrator/config_store.py` (new): `read_documents(db)`,
  `save_document(db, document, value, *, revision, user)`, `ConfigConflict`,
  `validate_document(document, value)`, context checks, `import_config(home)` (moves
  `_backup_path`/adoption from `cli/config_cmd.py`).
- `orchestrator/src/archie_orchestrator/config_source.py`: D5, D6, D8.
- `orchestrator/src/archie_orchestrator/config_api.py` (new): the routes, mounted from
  `api.py` as `Mount("/config", routes=config_api.routes)`, following `agent_api.py`.
- `orchestrator/src/archie_orchestrator/credential_store.py`: hints in `_write_row`,
  `hints()`, `backfill_hints()`; `shared/.../credentials/providers.py`:
  `field_specs`, `credential_hints(provider, fields)`, `is_secret_field(provider, field)`;
  `shared/.../plugins/manifest.py`: `CredentialField`.
- CLI: `cli.py`, `login.py`, `auth.py`, `tui/client.py`, `tui/commands.py`, `tui/app.py`;
  delete `config_cmd.py`, `config_edit.py`, the `ruamel-yaml` dependency.

### Data model

- `config`: `document TEXT PRIMARY KEY` (`core` | `plugin:<id>`), `value TEXT NOT NULL`
  (JSON object), `revision INTEGER NOT NULL` (≥1), `updated_at TEXT NOT NULL`,
  `updated_by TEXT` (user ID, NULL for the import).
- `config_history`: `history_id INTEGER PRIMARY KEY AUTOINCREMENT`, `document TEXT NOT
  NULL`, `revision INTEGER NOT NULL`, `old_value TEXT` (NULL for a new document),
  `new_value TEXT NOT NULL`, `user_id TEXT`, `username TEXT`, `changed_at TEXT NOT NULL`;
  index on `(document, revision)`.
- `credentials.hints TEXT` (JSON `{field: hint}`), nullable.
- A missing document reads as revision 0 and `{}`; PUT with revision 0 creates it.

### Data flow

- **Save:** API handler → `save_document` in a thread: validate (errors → 422) → `BEGIN
  IMMEDIATE` → read current revision (≠ expected → 409) → equal value → no-op → upsert with
  revision+1, insert history → commit. The next `ConfigSource.get()` sees the new revision.
- **Import:** lifespan → `store.migrate(db)` → `import_config(home)`: no-op if `core`
  exists → read YAML → conversions → validate as `NexusConfig` (error → `ConfigError`,
  startup fails, nothing written) → backup → adopt client IDs → insert documents and
  history in one transaction (re-checking `core` inside it) → atomic rewrite of the file
  (mode kept) → log notes.
- **Load:** `get()` → revisions query (no table/database → whole-file path) → host file
  with `strays="error"` → merge → `NexusConfig` → `validate_plugins` (unknown plugin
  documents dropped with a warning).

### Error handling

- Import errors before the commit leave the file and database unchanged except the backup.
- A failed file rewrite after the commit raises; the next start reports the stray keys.
- A document that no longer validates (manifest change) is a load error; `latest()` keeps
  the last valid config, as with a broken file today.
- Hint backfill: a row that can't be decrypted keeps NULL hints and logs its provider.

### Non-functional

- The config API is behind `AccessMiddleware` like every `/api` route; writes call
  `access.require_admin` before reading the body. Documents never hold secrets.
- Hints reveal at most the last 4 characters of a secret.

## Milestones

### [ ] M1 — Config documents in the database, imported once

- **Approach:** Split the structs (D3) and add `config_errors.py` (D19) with
  `FieldValueError` used by the existing `__post_init__` checks. Migration 7. New
  `config_store.py` with `read_documents` and `import_config` (without legacy conversions
  yet). `ConfigSource` per D5/D6/D8 with the stray-key check. Lifespan: migrate, import,
  then `config_source.get()`. Follow `store.py` migration style and
  `credential_store._transaction` for transactions.
- **Test seam:** `import_config`, `ConfigSource.get/latest`, the app lifespan
  (`asgi_lifespan`/`use_runtime` pattern in `tests/test_orchestrator_app_lifecycle.py`).
- **Edge cases:** no file → empty `core`; empty file; invalid file → error, nothing
  written; second start → no-op; stray key → error with page; database at version 6.
- **Deliverable:** an existing home upgrades and sessions get the same config.
- **Verify:** `scripts/dev test tests/test_config_store.py tests/test_orchestrator_config_reload.py tests/test_nexus_config.py tests/test_session_store.py tests/test_agent_sync_api.py` passes.
- **Outcome:**

### [ ] M2 — Save path and admin API

- **Approach:** `validate_document`, context checks, msgspec message translation,
  `save_document` with revision check, history and no-op (D11). `PluginConfigError` in
  `plugins/config.py`. `config_api.py` routes (D12) mounted in `api.py`.
  `forms.FieldError` re-exports the shared type.
- **Test seam:** `save_document`/`validate_document` and HTTP via `ASGITransport`
  (follow `tests/test_orchestrator_credentials.py` for logged-in admin/member clients).
- **Edge cases:** unknown field; wrong type; out of range; `__post_init__` field;
  catalogue key; compaction tokens over the Light context; stale revision; revision 0 on
  a new plugin document; unknown plugin 404; member 403; equal value no-op.
- **Deliverable:** an admin reads and writes each document over the API.
- **Verify:** `scripts/dev test tests/test_config_store.py tests/test_config_api.py tests/test_web_forms.py tests/test_plugin_config.py` passes.
- **Outcome:**

### [ ] M3 — Credential hints

- **Approach:** `CredentialField` in the manifest (D13); `field_specs` on
  `StaticProvider` (bedrock: access key ID non-secret); manifests: jira `email`,
  `cloud_id` and aws `access_key_id` non-secret; prefixes github `github_pat_`, jira
  `ATATT`, kiro `ksk_`, openai `sk-`. `credential_hints`, hints in `_write_row`,
  `hints()`, `backfill_hints()` called in the lifespan when a key is loaded.
  `is_secret_field` callers (`auth.py`, `credentials_web.py`) pass the provider.
- **Test seam:** `CredentialStore` with the test key (`tests/credential_fakes.py`), the
  manifest loader, the lifespan for backfill.
- **Deliverable:** every saved credential row has hints.
- **Verify:** `scripts/dev test tests/test_credential*.py tests/test_plugin_manifest.py tests/test_orchestrator_credentials.py tests/test_web_auth_status.py tests/test_cli_auth_*.py` passes.
- **Outcome:**

### [ ] M4 — Legacy conversions in the import; `archie config` removed

- **Approach:** `import_config` runs `migrate_config`, `strip_removed` and
  `adopt_client_ids` before validating, and logs their notes. Delete `config_cmd.py` and
  its registration. `removed_keys`/`schemas` messages stop naming the command.
  `tests/test_config_migrate.py` becomes import tests.
- **Test seam:** `import_config`.
- **Deliverable:** a 070/122-format file upgrades on first start.
- **Verify:** `scripts/dev test tests/test_config_store.py tests/test_removed_keys.py tests/test_cli_*.py` passes; `archie config` is gone (`archie --help`).
- **Outcome:**

### [ ] M5 — CLI and TUI read only host keys

- **Approach:** `load_host_config()` in `cli.py`, `login.py`, `auth.py`; `archie start`
  default file holds only `global.workspace_root`. `auth.py`: `GET`/`PUT
  /api/config/plugins/<id>` for `is_enabled`, missing settings and saving them. TUI:
  `kiro_models()` on `OrchestratorClient`/`HttpOrchestrator` and the app, picker awaits it.
  Delete `config_edit.py` and `ruamel-yaml` (`uv lock`).
- **Test seam:** CLI commands through `CliRunner` with `httpx` mocked (follow
  `tests/test_cli_auth_prompting.py`); TUI fake client (`tests/test_tui_*`).
- **Deliverable:** CLI and TUI work with a host-only `config.yaml`.
- **Verify:** CONTRIBUTING rows for TUI and other CLI code pass.
- **Outcome:**

### [ ] M6 — Docs

- **Approach:** rewrite `docs/config.md`; update `docs/architecture.md` (routes,
  migration 7, tables, import), `docs/auth-credentials.md`, `docs/plugins.md` (credential
  field form), `docs/login.md`, `docs/kiro.md`, `README.md`, plugin READMEs that show
  `config.yaml` keys.
- **Test seam:** none (docs); `tests/test_plugin_layout.py` if links change.
- **Deliverable:** docs match the code.
- **Verify:** `rg -n 'config migrate|config_edit' docs README.md plugins` finds nothing stale.
- **Outcome:**

## Deviations

## Risks

- Tests that start the lifespan and then edit `config.yaml` will hit the stray-key error;
  they must write documents instead. Count unknown until M1 runs the suite.
- Comments in `config.yaml` are lost on the rewrite; the backup keeps them.

## Review

## Outcome

PR: pending

## Follow-ups
