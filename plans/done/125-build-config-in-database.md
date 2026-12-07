# 125 — Config: move config.yaml into archie.db

Status: done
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
  `app.py` lifespan (which injects `config_source.latest` into `titles.py` and
  `tracker.py`), `api.py`, `agent_api.py`, `access.py`, `login_web.py`. Nothing constructs
  it with an explicit path.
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
| D3 | Struct split | New `CoreConfig`/`HostConfig` (+ `CoreGlobalConfig`, `HostGlobalConfig`, `CoreOrchestratorConfig`, `HostOrchestratorConfig`). `GlobalConfig(CoreGlobalConfig)` adds `workspace_root` and `OrchestratorConfig(CoreOrchestratorConfig)` adds `profiles`; the host structs declare the same two fields with shared default constants. `NexusConfig` keeps its shape | Change `NexusConfig`'s shape | `NexusConfig` is the agent sync wire value and is used everywhere; inheritance keeps one definition of each core field | self |
| D4 | What a document stores | The submitted value after validation, typed by the struct but only the keys that were given (sparse) | Full value with every default filled | Defaults that change in code keep applying to keys the user never set, as with the file today | self |
| D5 | ConfigSource before the import (no `core` row, no table, or no database) | Load the whole file as today | Defaults; an error | Import runs once at `archie serve` start; tests and tools that use `ConfigSource` without the lifespan keep working | self |
| D6 | Detecting database changes | `ConfigSource(home=None)` resolves `<home>/config.yaml` and `<home>/archie.db` per call; each `get()` reads `SELECT document, revision FROM config`; the assembled config is cached on (file signature, revisions). The query runs synchronously where `api.py` calls `get()` today (a WAL read, about a millisecond) | In-process invalidation only; `asyncio.to_thread` at every call site | Correct for any writer; WAL readers never wait for writers | self |
| D7 | Agent sync version | Unchanged content hash of the assembled config | A hash of the revisions | It changes whenever a document revision changes the config, and also covers the host keys; no agent change | self |
| D8 | Unknown plugin documents at load (a plugin removed from the repo) | Ignored with one warning | Load error | No API deletes a document, so an error would leave the config unloadable | self |
| D9 | Import ordering and crash window | Back up, commit the documents, then rewrite the file atomically | Rewrite before commit | A crash after the commit leaves a loud stray-key error, with the config already in the database; the other order loses config silently | self |
| D10 | Context checks at import | Not enforced; logged as warnings. The checks read `archie_shared.models.load_models()` and `ModelEntry.context` | Fail the import | A config that loads today must still upgrade; the checks apply to saves | self |
| D11 | A save equal to the stored value | No-op: no revision bump, no history row | Always bump | History shows real changes only | self |
| D12 | Admin API shape | `GET /api/config` → `{"documents": [...]}` for `core` and every manifest plugin; `GET\|PUT /api/config/core`, `GET\|PUT /api/config/plugins/{plugin_id}`. A document object is `{document, revision, value, effective, updated_at, updated_by}`: `value` is the stored sparse value (D4), `effective` the full value with defaults (`to_builtins` of the struct; plugin settings via `resolved_settings`). A missing document is revision 0, `value: {}`. PUT body `{"revision", "value"}` → 200 document object; 422 `{"error", "errors": [{path, message}]}`; 409 `{"error", "revision"}`; 404 unknown plugin | `/api/config/{document}` with `plugin:<id>` in the path; value only | Readable paths; clients such as the TUI need effective values without reimplementing defaults | self |
| D13 | Credential field spec | `credential.fields` entries are a name or `{name, secret: true, prefix: null}`; a bare name is secret. `CredentialSpec` keeps the list as given and adds `field_names()`/`field_specs()`; its env check uses the names. `plugins/credentials.provider_from_manifest` and `credential_type_from_manifest`, and `tests/test_plugin_layout.py`'s README check, use `field_names()`; `StaticProvider(fields=<names>, field_specs=...)`, so `auth._static_fields` and `_set_aws_from_chain` keep iterating names. `is_secret_field(provider, field)` reads `field_specs` | Keep the name heuristic; separate `public`/`prefixes` lists | One source of truth for secrecy; the mapping form can grow labels for #83 | self |
| D14 | Hint format | Secret: `<prefix>…<last 4>` when the value starts with the declared prefix, else `…<last 4>`; only `…` (plus prefix) when fewer than 8 characters follow the prefix. Non-secret: the full value. OAuth rows: `{}` | Show first 5 | Brain doc masking rule; short values don't leak half their characters | self |
| D15 | Where hints live | New nullable `credentials.hints` JSON column, written by `_write_row` (every write path, including a key loaded after startup); NULL means not computed. The lifespan backfills NULL rows when a key is loaded, which covers rows written before migration 7 | A separate table | Rows already carry plain metadata (`expires_at`, `has_refresh`) the same way | self |
| D16 | Stray-key page names | `global.backend`, `global.model`, `agent.*` → Settings › Agents; `global.region`, `kiro.*` → Settings › Providers; `global.scratch_workspace`, `orchestrator.user_session_days` → Settings › General; `plugins.<id>` → Settings › Plugins › <id>. After the import, other keys (070 `tools`/`auth`, 122 removed keys, typos) are `HostConfig` unknown-field errors | URLs | The pages don't exist until #102; tab names follow the mock | self |
| D17 | CLI host loader | `load_host_config(path=None) -> HostConfig` keeps `guard_host_files`, takes only the host keys from the file and validates them; everything else is ignored. `expand_workspace_root` and `get_profile` accept it | Error on other keys in the CLI | Before the import the file legitimately holds them; the orchestrator owns the stray-key error | self |
| D18 | TUI `kiro.models` | New `OrchestratorClient.kiro_models()` (`GET /api/config/core`, `effective.kiro.models`), awaited when the picker opens; defaults on any error | Read once at TUI start | Follows saves without restarting the TUI; the picker must always open | self |
| D21 | `archie auth login` for a provider with no plugin manifest (bedrock) | No config call; counts as enabled and has no settings | Call the API and treat 404 as enabled | Matches `plugins.config.is_enabled` today (`tests/test_plugin_enabled.py`) | self |
| D22 | Manifest settings `min`/`max`/`choices` (brain doc contract) | Out of scope here; #83 adds them with the plugin pages | Build them now | Issue #100's scope doesn't list them, no manifest needs them yet, and the save path enforces whatever the compiled settings struct declares, so adding them later needs no change here | self |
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
  - AC: a home with a full current-format `config.yaml` starts; the backup equals the
    original, the database holds the documents, the file holds only host keys, and
    `config_source.get()` equals the pre-upgrade `load_nexus_config()`. For a 070/122-format
    file, it equals `load_nexus_config()` of the file after the conversions.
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
  `archie config migrate` (including `CONTRIBUTING.md`'s test rows).
  - AC: `rg -n 'config migrate|config_edit|test_config_migrate' docs README.md CONTRIBUTING.md plugins`
    finds nothing, and `docs/config.md` lists only the host keys as file settings.
- MUST keep `scripts/dev test` and `scripts/dev ruff check .` passing.

Out of scope: the web pages (#101, #102, #83), a history read API, deleting documents,
showing hints anywhere (pages arrive in #83), manifest settings `min`/`max`/`choices`
(D22).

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
  `validate_document(document, value)`, context checks, `import_config(home)` (takes
  `_backup_path`, `_adopt_client_ids` and `_ADOPTION_NOTES` from `cli/config_cmd.py`; the
  adoption itself stays `credential_store.adopt_client_ids`).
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
- **Import:** lifespan, before today's first `config_source.get()` (`app.py` line 118) →
  `store.migrate(db)` (new call; today only `SessionStore`/`CredentialStore` migrate on first
  use) → `import_config(home)`: no-op if `core` exists → read YAML → conversions → validate
  as `NexusConfig` (error → `ConfigError`, startup fails, nothing written) → backup → adopt
  client IDs → insert documents and history in one transaction (re-checking `core` inside
  it) → atomic rewrite of the file (mode kept) → log notes.
- **Load:** `get()` → revisions query (no database, no table or no `core` row → whole-file
  path) → host file
  with `strays="error"` → merge → `NexusConfig` → `validate_plugins` (unknown plugin
  documents dropped with a warning).

### Error handling

- Import errors before the commit leave the file and database unchanged, except the
  backup and any `oauth_clients` rows `adopt_client_ids` stored in its own transaction;
  those are harmless on a rerun, where an existing row wins.
- A failed file rewrite after the commit raises; the next start reports the stray keys.
- A document that no longer validates (manifest change) is a load error; `latest()` keeps
  the last valid config, as with a broken file today.
- Hint backfill: a row that can't be decrypted keeps NULL hints and logs its provider.

### Non-functional

- The config API is behind `AccessMiddleware` like every `/api` route; writes call
  `access.require_admin` before reading the body. Documents never hold secrets.
- Hints reveal at most the last 4 characters of a secret.

## Milestones

### [x] M1 — Config documents in the database, imported once

- **Approach:** Split the structs (D3) and add `config_errors.py` (D19) with
  `FieldValueError` used by the existing `__post_init__` checks. Migration 7. New
  `config_store.py` with `read_documents` and `import_config` (without legacy conversions
  yet). `ConfigSource` per D5/D6/D8 with the stray-key check. Lifespan: migrate, import,
  then `config_source.get()`. `archie start`'s default `config.yaml` holds only
  `global.workspace_root` (otherwise it writes stray keys). Follow `store.py` migration
  style and `credential_store._transaction` for transactions. Until M5, `archie auth
  login` still writes plugin settings to the file; M5 fixes that in the same PR.
- **Test seam:** `import_config`, `ConfigSource.get/latest`, the app lifespan
  (`use_runtime` from `tests/session_fakes.py` plus `async with lifespan(app)`, as in
  `tests/test_orchestrator_bounce.py`).
- **Edge cases:** no file → empty `core`; empty file; invalid file → error, nothing
  written; second start → no-op; stray key → error with page; database at version 6.
- **Deliverable:** an existing home upgrades and sessions get the same config.
- **Verify:** `scripts/dev test tests/test_config_store.py tests/test_orchestrator_config_reload.py tests/test_nexus_config.py tests/test_session_store.py tests/test_agent_sync_api.py` passes (`test_config_store.py` is new), then `scripts/dev test` (M1 changes `shared/`).
- **Outcome:** Built `config_errors.py`, the struct split with `split_raw`/`stray_keys`/
  `load_host_raw`/`load_host_config`/`assemble`/`parse_nexus_config` in `schemas.py`,
  `read_yaml` in `config.py`, migration 7, `config_store.py` (reads, `normalize`, `_write`,
  `import_config`), the new `ConfigSource`, the lifespan import, and `archie start`'s
  host-only default file. `tests/test_config_store.py` (29 tests) covers the import, the
  stray-key pages, unknown plugin documents and the lifespan. Focused tests: 161 passed;
  full suite: 7017 passed after updating migration-count and table-list asserts
  (`test_users.py`, `test_session_store.py`, `test_credential_db.py`,
  `test_orchestrator_metrics.py`) and the tier messages in `test_subagents_config.py`.

### [x] M2 — Save path and admin API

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
- **Verify:** `scripts/dev test tests/test_config_store.py tests/test_config_api.py` (both new) `tests/test_web_forms.py tests/test_nexus_config.py tests/test_plugin_loader.py tests/test_local_api.py tests/test_agent_sync_api.py` passes.
- **Outcome:** `PluginConfigError` (document-relative `errors`, old `str()`),
  `validate_document`, `context_errors`, `effective_value`, `save_document`,
  `ConfigConflict`, `UnknownDocumentError` in `config_store.py`; `config_api.py` routes
  added to `api.routes` with full `/config...` paths (a `Mount` would need a trailing slash
  for `GET /api/config`); `forms.FieldError` is the shared type. Import logs context
  problems. Verify plus `test_orchestrator_routes.py` and `test_access.py`: 350 passed.

### [x] M3 — Credential hints

- **Approach:** `CredentialField` in the manifest (D13); `field_specs` on
  `StaticProvider` (bedrock: `aws_access_key_id` non-secret); manifests: jira `email`,
  `cloud_id` and aws `access_key_id` non-secret; prefixes: github `personal_token` and
  `work_token` `github_pat_`, jira `token` `ATATT`, kiro `api_key` `ksk_`, openai `api_key`
  `sk-`. `credential_hints`, hints in `_write_row`, `hints()`, `backfill_hints()` called in
  the lifespan when a key is loaded. `is_secret_field` callers (`auth.py`,
  `credentials_web.py`, `tests/test_providers.py`) pass the provider.
- **Test seam:** `CredentialStore` with the test key (`tests/credential_fakes.py`), the
  manifest loader, the lifespan for backfill.
- **Deliverable:** every saved credential row has hints.
- **Verify:** `scripts/dev test tests/test_credential*.py tests/test_plugin_credentials.py tests/test_plugin_layout.py tests/test_plugin_manifest.py tests/test_orchestrator_credentials.py tests/test_providers.py tests/test_web_auth_status.py tests/test_cli_auth_*.py` passes, then `scripts/dev test` (M3 changes `shared/`).
- **Outcome:** `CredentialField` and `field_names()`/`field_specs()` on `CredentialSpec`;
  `StaticProvider.field_specs` holds only the mapping entries a manifest declares;
  `is_secret_field(provider, field)`, `field_hint`, `credential_hints` in `providers.py`;
  hints written by `_write_row`, `CredentialStore.hints()`/`backfill_hints()`, lifespan
  backfill. Manifests: jira, aws, github, kiro, openai. New `tests/test_credential_hints.py`
  (15 tests). Verify: 304 passed; full suite: 7073 passed.

### [x] M4 — Legacy conversions in the import; `archie config` removed

- **Approach:** `import_config` runs `migrate_config`, `strip_removed` and
  `adopt_client_ids` before validating, and logs their notes. `archie serve` reads the
  file with `load_host_config()` (otherwise its `load_nexus_config()` rejects a legacy file
  before the lifespan can import it). Delete `config_cmd.py` and its registration.
  `removed_keys`/`schemas` messages stop naming the command.
  `tests/test_config_migrate.py` becomes import tests.
- **Test seam:** `import_config`; `archie serve`'s config read through `CliRunner`.
- **Deliverable:** a 070/122-format file upgrades on first start.
- **Verify:** `scripts/dev test tests/test_config_store.py tests/test_removed_keys.py tests/test_cli_*.py` passes; `scripts/dev run archie --help` lists no `config` command.
- **Outcome:** `import_config` converts (`_convert`) and adopts client IDs
  (`_adopt_client_ids`, `_ADOPTION_NOTES` moved from `config_cmd.py`; notes name
  `archie.db`), and returns the notes. `config_cmd.py` deleted; `archie serve` reads
  `load_host_config()`. `tests/test_config_migrate.py` renamed `tests/test_config_import.py`
  (the `migrate_config` unit tests kept, the CLI tests replaced by import tests);
  `tests/test_removed_keys.py` uses the import. Verify (plus `test_config_import.py`,
  `test_orchestrator_cli.py`): 306 passed; `archie --help` has no `config`.

### [x] M5 — CLI and TUI read only host keys

- **Approach:** `load_host_config()` in the rest of `cli.py`, `login.py`, `auth.py`.
  `auth.py`: `GET /api/config/plugins/<id>` for `is_enabled` and missing settings; saving
  merges the prompted values into the stored `value.settings` (not `effective`) and PUTs
  with that `revision`, and a 409 is a CLI error asking to run it again; a provider with no
  manifest skips the calls (D21). Copy that tells users to edit `config.yaml` for
  database-owned keys changes (`auth.py` settings messages,
  `templates/auth_status.html` "Enable a plugin in config.yaml"). TUI: `kiro_models()` on
  `OrchestratorClient`/`HttpOrchestrator` and the app, picker awaits it. Delete
  `config_edit.py` and `ruamel-yaml` (`uv lock`).
- **Test seam:** CLI commands through `CliRunner` with `httpx` mocked (follow
  `tests/test_cli_auth_prompting.py`); TUI fake client (`tests/test_tui_*`).
- **Deliverable:** CLI and TUI work with a host-only `config.yaml`.
- **Verify:** `scripts/dev test tests/test_cli_*.py tests/test_ws_client.py tests/test_orchestrator_cli.py tests/test_orchestrator_remote.py tests/test_plugin_enabled.py` and `scripts/dev test tests/test_tui_*.py tests/test_markup.py tests/test_cli_attach.py tests/test_model_switch.py tests/test_orchestrator_bounce.py` pass, then `scripts/dev test`.
- **Outcome:** CLI reads `load_host_config()` everywhere; `auth.py` has `_plugin_config`
  (GET), `_missing_settings(service, effective)`, `_save_settings` (merge into stored
  `value`, PUT at the read revision; 409 and 422 become CLI errors). TUI:
  `OrchestratorClient.kiro_models()`, `ArchieApp.kiro_models()` (defaults on
  `OrchestratorError`), `ModelActions.kiro_models`, `model_choices(key, kiro_models)`.
  `config_edit.py` and `ruamel-yaml` removed (`uv lock`: 11 lines out). `/auth` empty state
  points at Settings. New `tests/config_fakes.py`; `test_cli_auth_prompting.py` rewritten.
  Both rows: 2677 passed; full suite: 7072 passed; ruff check and format clean.

### [x] M6 — Docs

- **Approach:** rewrite `docs/config.md`; update `docs/architecture.md` (routes,
  migration 7, tables, import), `docs/auth-credentials.md`, `docs/plugins.md` (credential
  field form), `docs/login.md`, `docs/kiro.md`, `README.md`, `CONTRIBUTING.md` (CLI test
  row), plugin READMEs that show `config.yaml` keys.
- **Test seam:** none (docs); `tests/test_plugin_layout.py` if links change.
- **Deliverable:** docs match the code.
- **Verify:** the docs MUST's `rg` finds nothing.
- **Outcome:** `docs/config.md` rewritten (host keys, document shape, import, old formats,
  stray keys, how changes apply, the admin API); `architecture.md`, `auth-credentials.md`,
  `plugins.md`, `login.md`, `kiro.md`, `web-ui.md`, `README.md`, `CONTRIBUTING.md` (config
  modules and tests in the orchestrator API row) and all 12 plugin READMEs updated. The
  `rg` finds nothing; `tests/test_plugin_layout.py`: 61 passed.

## Deviations

- Review: a stored document that stops validating (a plugin renames a setting) no longer
  stops `archie serve`. `ConfigSource.get()` raises `StoredConfigError` naming the
  documents; before any valid load, `latest()` returns a degraded config (defaults for a
  broken `core`, a broken plugin disabled), so the admin API comes up to fix it. Session
  starts keep failing until then. Adds behaviour beyond the plan's "a document that no
  longer validates is a load error".
- Review: the import rewrites the target of a symlinked `config.yaml` instead of replacing
  the link.
- Review: the TUI picker asks for `kiro.models` once per palette opening, not per keystroke
  (D18 said "when the picker opens"; the first build asked on every search).
- Stray-key and CLI messages also name the admin API (`PUT /api/config/...`) while the
  Settings pages don't exist.

## Risks

- Tests that start the lifespan and then edit `config.yaml` will hit the stray-key error;
  they must write documents instead. Count unknown until M1 runs the suite.
- Comments in `config.yaml` are lost on the rewrite; the backup keeps them.

## Review

- Plan review pass 1: 3 ❌, 8 ⚠️, 9 ℹ️; all accepted and fixed. ❌ D12 GET shape
  (added `effective` and the list shape); ❌ manifest `min`/`max`/`choices` (D22, out of
  scope); ❌ wrong lifespan test pattern (now `use_runtime` + `lifespan`). ⚠️ fixes: exact
  Verify commands, `test_providers.py`, the 070 import AC, the database next to the home
  (D6), bedrock in `auth login` (D21), prefix fields and name normalisation (D13), the
  adoption transaction, the M1/M5 window (`archie start` moved to M1).
- Plan review pass 2: no ❌; 3 ⚠️, 8 ℹ️, all fixed: `archie serve`'s loader moved to M4
  so a legacy file reaches the import; every `spec.fields` reader named (D13); M3 Verify
  covers `test_plugin_credentials.py`, `test_plugin_layout.py` and the full suite; D3
  bases, D16 non-page keys, D17 return type, M5 merge-and-revision and copy updates.

- Code review round 1: `general` and `risk` (risk ran: the change adds an admin API, parses
  and rewrites the user's file, and touches credentials and CLI/API interfaces). No ❌.
  Fixed: ⚠️ broken stored document blocked startup (degraded fallback, `StoredConfigError`);
  ⚠️ symlinked `config.yaml` replaced by a file (now the target is rewritten); ⚠️ TUI
  fetched Kiro models per keystroke (cached per opening); ℹ️ `load_host_config` missing
  from `test_host_file_guard.FORBIDDEN`; ℹ️ dead `value or {}`; ℹ️ misleading CLI
  message for an invalid stored document; ℹ️ unwrapped docstrings; ℹ️ `load_manifests()`
  per document in `GET /api/config` (loaded once per request now). ❓ both reviewers:
  messages now also name `PUT /api/config/...` during the freeze window. Not changed:
  `_document_name` calling `load_manifests()` (~8 ms) on the event loop for plugin
  GET/PUT; an admin-only cold path, not worth a thread hop. No second round (no ❌).
- Merge risk: Medium: the first `archie serve` rewrites `config.yaml` and moves config into
  `archie.db`, so an import bug would change what sessions get; it validates before writing,
  keeps a timestamped backup, runs once, and a broken stored document degrades instead of
  blocking startup.

## Outcome

Delivered M1–M6 as planned, plus the review fixes above. Evidence: full suite 7077 passed
(`scripts/dev test`), `scripts/dev ruff check .` and `ruff format --check .` clean, the
docs `rg` finds nothing, `archie --help` lists no `config` command. Not verified: an
upgrade of a real `~/.nexus` against a live orchestrator and Docker (covered only by
lifespan tests with a fake runtime); the `/auth` empty-state copy in a browser.

PR: https://github.com/simon-downes/archie-nexus/pull/106

## Follow-ups

- `plugins/google/README.md` and `plugins/slack/README.md` still list `auth.client_id` as a
  config key, though plan 122 removed `plugins.<id>.auth`; the client ID is an OAuth client.
