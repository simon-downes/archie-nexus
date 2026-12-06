# 122 — Config: settle the schema before it moves into the database

Status: done
Branch: build-it/122-config-schema-cleanup (base: main @ 1e604e0)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/122-config-schema-cleanup

## Objective

GitHub #99: settle the `config.yaml` schema so the database import (#100) and the Settings
pages (#102) only handle the final shape. Add a default backend, put titles and compaction
on the Light subagent tier, bound `max_concurrent`, and remove the plugin auth overrides,
the empty `cli`/`web` sections and the ignored `load_models(overrides_path=)`. A file with
a removed key fails to load with a message naming the replacement, and
`archie config migrate` rewrites it. Config stays in `config.yaml`.

## Context

The issue's scope (verbatim intent): default backend (`native`|`kiro`, default `native`,
e.g. `global.backend`), `archie start --kiro` plus a native counterpart, every
session-creation path checked; titles always on, using the session backend's Light tier
(`agent.subagents.native.light`, or the existing Kiro titler with
`agent.subagents.kiro.light`), the `kiro` sentinel goes; `agent.compaction.model` goes,
compaction uses `agent.subagents.native.light`, keeping the `agent/app.py` startup check;
`agent.subagents.max_concurrent` 1–10 via `msgspec.Meta`; `plugins.<id>.auth`
(`PluginAuthConfig`) and the override merging go, auth behaviour is manifest-only, and the
OAuth client ID lives only in `oauth_clients` (existing `auth.client_id` values move there
once); `cli`/`web` sections and `load_models(overrides_path=...)` go; removed keys fail
like `_REMOVED_SECTIONS`; docs `config.md`, `kiro.md`, `plugins.md`, `auth-credentials.md`.
Out of scope: database storage, the import, any UI. The roadmap brain doc
`projects/archie/nexus-roadmap/config-in-db.md` holds the settled decisions.

Codebase facts:

- `shared/src/archie_shared/schemas.py`: `NexusConfig` and sections; `_REMOVED_SECTIONS`
  (`tools`, `auth`) is checked by `_reject_removed_sections` as `load_config`'s
  `raw_check` before decoding.
- `cli/src/archie_cli/config_cmd.py` `migrate`: parses YAML, runs
  `archie_shared.plugins.migrate.migrate_config` (070: `tools`/`auth` → `plugins`, which
  writes non-setting `auth.providers.<id>.<field>` into `plugins.<id>.auth`), validates the
  result with `load_nexus_config(tmp)`, backs up, replaces atomically.
- Session creation: `api.sessions_post` defaults `backend` to `"native"`; `archie start`
  sends `backend: kiro` only with `--kiro`; the TUI `NewSessionDialog` preselects the
  on-screen session's backend, else `"native"` (`tui/app.py` ~782), and always sends one;
  the web UI has no session creation. `tracker._adopt` and `store.py` derive the backend
  of existing sessions and are not creation paths.
- Titles: `titles.Titler.enabled()` and `generate()` read `orchestrator.title_model`
  (`kiro` sentinel → `kiro_titles`); the tracker (`_title_once`) holds the session record,
  so it knows `record.backend`.
- Compaction: `AgentHarness` reads `CompactionConfig.model`; `agent/app.py` exits on an
  unknown compaction model and on unknown native tier models.
- Overrides: `effective_provider(name, override)` (`credentials/providers.py`),
  `provider_override` (`credentials/api.py`), used in `credentials/runtime.py`,
  `orchestrator/auth.py` (refresh, `_admin_client`, `_dynamic_client`, `provider`,
  `providers`), `credential_store.py` (legacy import) and `cli/auth.py`.
- `oauth_clients(provider PK, client_id NOT NULL, secret NULL, updated_at)` in `archie.db`;
  `client_id` is plaintext, so writing it needs no credentials key. Only admin-client
  providers (OAuth without `server_url`: google, slack) read it
  (`credential_store.uses_admin_client`). The user's own config has
  `plugins.{google,slack}.auth.client_id`, and both already have `oauth_clients` rows.
- The CLI package depends on `archie-orchestrator` and already imports it (`stats.py`).

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (full suite: 6915 passed; ruff check and format clean)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | TUI preselection | New read-only `GET /api/sessions/defaults` → `{"backend": "native"\|"kiro"}`; the New session dialog keeps the on-screen session's backend and uses the default only when nothing is on screen, fetched on each New session action (no cache) | always preselect the default; no TUI change | The TUI can't read config (remote profiles, #100) | user Q1 |
| D2 | Default backend key | `global.backend: Literal["native","kiro"] = "native"` | `orchestrator.default_backend`, a top-level key | Sits next to `global.model` (the native default model), as the issue suggests | self |
| D3 | CLI flags | `archie start --native` sends `backend: native`; `--kiro` sends `kiro`; both together is a usage error; neither omits `backend` so the orchestrator default applies | resolving the default in the CLI | The orchestrator's config is authoritative (remote profiles, #100) | self |
| D4 | Titler interface | `generate(session_id, title_input, backend)`; `enabled()` and the protocol method go; `titler=None` remains the only off switch (tests) | keep `enabled()` returning True | Nothing can turn titles off any more; a dead check misleads | self |
| D5 | Removed-key table | One table in new `shared/src/archie_shared/removed_keys.py` drives both the load error (`schemas.py`) and the migrate rewrite | separate lists in loader and migrator | One list can't drift | self |
| D6 | Moving `auth.client_id` | `archie config migrate` inserts `plugins.<id>.auth.client_id` into `oauth_clients` (no secret) when the provider uses the admin client and has no row; an existing row wins and is kept; done before the file is replaced, so a DB failure writes nothing. Lives in `credential_store.adopt_client_ids(db, ids)` | orchestrator-side import (config can't load with the key); the admin API (needs a running orchestrator and login); dropping with a note (loses the value) | `client_id` is plaintext, so no key is needed; the row-wins rule matches today's runtime precedence | self |
| D7 | Other removed values | Dropped by migrate with one note each: other `auth` fields ("now manifest-only"), a non-admin-client `client_id` ("registers dynamically"), `title_model`/`compaction.model` (note says the tier now used, and that titles are on when it was null), `cli`/`web` | carrying values into tiers | Copying `title_model` into `native.light` would silently change subagent routing | self |
| D9 | Legacy `credentials.yaml` import vs a migrated client row | `import_legacy` keeps replacing the `oauth_clients` row with the file's stored `client_id` and secret (now without a config override) | `ON CONFLICT DO NOTHING` for the import | The legacy file's secret belongs to its `client_id`; keeping a secretless migrated row would lose the secret | self |
| D10 | Compaction startup check | Delete the dedicated compaction-model check in `agent/app.py`; the existing `unknown_native_tiers` check already exits on an unknown `native.light`, which is the issue's "check applied to the tier" | a second check on the same key | Two checks on one key duplicate the message | self |
| D8 | Error wording | `<path>: removed keys: 'a' (replacement); 'b' (replacement). Run \`archie config migrate\` to convert this file.` listing every removed key present, after the existing `tools`/`auth` check | one key per error | The user fixes all at once | self |

## Requirements

- MUST add `global.backend` (`native`|`kiro`, default `native`); `POST /api/sessions` without `backend` uses it.
  - AC: with `global.backend: kiro`, a POST without `backend` creates a `kiro` session; an explicit `native` wins; an invalid value is a 400; an invalid `global.backend` fails config load.
- MUST give `archie start` `--native` and keep `--kiro`; neither flag lets the orchestrator default apply.
  - AC: request bodies: no flag → no `backend` key; `--native` → `native`; `--kiro` → `kiro`; both → usage error, no request.
- MUST expose `GET /api/sessions/defaults` returning `{"backend": <global.backend>}` to any logged-in user, and the TUI New session dialog MUST preselect it when no session is on screen (on-screen session's backend otherwise; `native` if the request fails).
  - AC: API test for the body; TUI test where the fake client's default is `kiro` and nothing is on screen → dialog value `kiro`.
- MUST remove `orchestrator.title_model` and the `kiro` sentinel; titles are always on and use `agent.subagents.native.light` (catalogue) for native sessions and `agent.subagents.kiro.light` (Kiro titler) for Kiro sessions.
  - AC: titler tests: a native session calls the native light model key; a kiro session goes through `kiro_titles.complete` with the kiro light model.
- MUST remove `agent.compaction.model`; compaction uses `agent.subagents.native.light`; agent startup exits when that key is not in the catalogue.
  - AC: harness compaction request's `model_key` equals the native light tier; startup with an unknown `native.light` exits.
- MUST constrain `agent.subagents.max_concurrent` to 1–10.
  - AC: 0 and 11 fail to load; 1 and 10 load.
- MUST remove `plugins.<id>.auth`/`PluginAuthConfig`, `provider_override` and the override merging; providers come from manifests only, and admin-client OAuth client IDs only from `oauth_clients`.
  - AC: `_admin_client` with no row raises the "an admin must configure" error; runtime env uses manifest `env`/`set_env`; `rg 'PluginAuthConfig|provider_override'` finds nothing outside plans.
- MUST remove the `cli` and `web` sections and `load_models`'s `overrides_path` parameter with its tests.
  - AC: `load_models(overrides_path=...)` is a TypeError; the `models.yaml` tests are gone.
- MUST fail to load a `config.yaml` holding any removed key (`orchestrator.title_model`, `agent.compaction.model`, `plugins.<id>.auth`, `cli`, `web`) with a `ConfigError` naming each key and its replacement and pointing to `archie config migrate`.
  - AC: loader tests per key and one with several.
- MUST make `archie config migrate` remove those keys (after the 070 step), print a note per dropped value, move admin-client `auth.client_id`s into `oauth_clients` when no row exists, keep an existing row, and leave a file that loads; a second run is a no-op.
  - AC: CLI tests: file rewritten and loads; `oauth_clients` row inserted (no secret) or kept; notes printed; second run says already migrated; a 070-era `auth.providers.google.client_id` ends in `oauth_clients`.
- MUST update `docs/config.md`, `docs/kiro.md`, `docs/plugins.md`, `docs/auth-credentials.md` (and other docs/README lines naming these keys) to the new shape.
  - AC: `rg 'title_model|compaction.model|\.auth\.|auth:|override fields|overrides_path' docs README.md` only finds migration notes and unrelated `archie auth` text; `docs/auth-credentials.md`'s "Supported override fields" section is gone.

Out of scope: database storage, the import, any UI beyond the TUI preselection, changing
`archie start`'s startup message.

## Design

### Overview

Schema edits in `shared/schemas.py` and `shared/plugins/config.py`, callers updated in
place. One removed-key table (`removed_keys.py`) feeds a `raw_check` in the loader and a
pure `strip_removed(raw)` that `archie config migrate` chains after the 070 migration; the
CLI then writes collected client IDs to `oauth_clients` and replaces the file.

### Code structure

- New `shared/src/archie_shared/removed_keys.py`: `REMOVED_KEYS` (dotted path pattern →
  replacement text, `plugins.*.auth` as a wildcard), `find_removed(raw) -> list[tuple[str, str]]`
  (concrete dotted keys present, with replacement), and `strip_removed(raw) -> StripResult`
  (`data`, `changed`, `notes`, `client_ids: dict[str, str]`). Pure; imports nothing from
  `schemas`. Follows `plugins/migrate.py`'s style (deep copy, no validation).
- `schemas.py`: `_reject_removed_sections` also raises for `find_removed`; drop
  `CliConfig`, `WebConfig`, `OrchestratorConfig.title_model`, `CompactionConfig.model`;
  add `GlobalConfig.backend`; bound `max_concurrent`. `shared/__init__.py` exports follow.
- `orchestrator/credential_store.py`: new `adopt_client_ids(db, client_ids) -> dict[str, str]`
  (provider → `stored` | `kept` | `same` | `dynamic` | `unknown`, the last for an id not in `PROVIDERS`), migrating the schema first like
  `CredentialStore._conn` (creating the db through `store.migrate` if absent), one
  `BEGIN IMMEDIATE` transaction, `INSERT … ON CONFLICT DO NOTHING`.
- `api.py`: `sessions_defaults` route before `/sessions/{session_id}`; shared struct
  `SessionDefaults(backend: SessionBackend)` in `shared/session/descriptor.py`.
- TUI: `OrchestratorClient.defaults()` (protocol + `HttpOrchestrator` + test fakes).

### Error handling

- Migrate: YAML/structure errors as today; a DB error from `adopt_client_ids` is a
  `ClickException` and nothing is written (the temp file is removed). If the backup or
  replace fails after the DB write, rows exist but the file keeps its keys; a rerun
  reports `same`/`kept`, so it is harmless.
- Endpoint: a config error is a 500 `{"error": ...}` like `sessions_post`; the TUI falls
  back to `native` on `OrchestratorError`.

## Milestones

### [x] M1 — Titles use the session backend's Light tier

- **Approach:** Add `removed_keys.py` with `orchestrator.title_model`; hook `find_removed`
  into the loader's `raw_check` (`schemas.py`); chain `strip_removed` after `migrate_config`
  in `config_cmd.migrate` (combined `changed`/notes). Remove `title_model`,
  `kiro_titles.KIRO_TITLE_MODEL`, `Titler.enabled()`; `generate(session_id, title_input,
  backend)` picks `_kiro` for `kiro` and `_catalogue(config.agent.subagents.native.light)`
  otherwise; update `SessionTitler` and `_title_once` (pass `record.backend`). Update
  module docstrings, `docs/config.md`, `docs/kiro.md`, `docs/architecture.md`.
- **Test seam:** `Titler.generate`, the tracker with a fake titler, `load_nexus_config`, the `archie config migrate` Click command.
- **Deliverable:** titles follow the backend; a file with `title_model` fails to load and migrate removes it.
- **Verify:** `scripts/dev test tests/test_session_titles.py tests/test_kiro_titles.py tests/test_session_title_tracking.py tests/test_config_migrate.py tests/test_nexus_config.py tests/test_plugin_enabled.py` passes.
- **Outcome:** `removed_keys.py` (table, `find_removed`, `strip_removed`) feeds the loader's `raw_check` and `archie config migrate`; `Titler.generate(..., backend)` with no `enabled()`; the tracker passes `record.backend`. New `tests/test_removed_keys.py`, a native-light title test and a tracker backend test. Verify set plus metrics/tracker/feed/app tests: 362 passed; ruff clean.

### [x] M2 — Compaction uses the native Light tier

- **Approach:** Remove `CompactionConfig.model` (+ removed key, migrate note). Harness takes the compaction key from `self._subagents.native.light`; `agent/app.py` drops its compaction check (D10). Update tests constructing `CompactionConfig(model=...)`; docs.
- **Test seam:** `AgentHarness` with mocked compaction client; agent startup via `tests/test_ws_integration.py`.
- **Deliverable:** compaction requests are made with the native light model.
- **Verify:** native-loop row from CONTRIBUTING plus `tests/test_ws_integration.py tests/test_nexus_config.py tests/test_config_migrate.py` pass.
- **Outcome:** `CompactionConfig.model` gone (removed key + migrate note); the harness compacts on `subagents.native.light`; `agent/app.py`'s compaction check dropped (D10), the tier check covers it (`test_startup_rejects_unknown_compaction_model` now sets `native.light`). Native-loop row + ws_integration, nexus_config, config_migrate, removed_keys, tui_canonical: 372 passed; ruff clean.

### [x] M3 — Plugin auth overrides removed

- **Approach:** Delete `PluginAuthConfig`, the `auth` field, `_OAUTH_ONLY_AUTH_FIELDS` and its validation; delete `provider_override` and `effective_provider` (callers use `PROVIDERS[name]`); simplify `auth.py` paths (`_admin_client`: row or error; refresh/dynamic: credential row values; `providers()`: row/persisted only), `credential_store` legacy import (stored `client_id` only), `runtime.py`, `cli/auth.py`. Add `plugins.*.auth` to the removed table; `strip_removed` collects string `client_id`s; add `credential_store.adopt_client_ids`; the CLI calls it after validating the temp file and before replacing, printing a note per outcome. Docs: `plugins.md`, `auth-credentials.md`.
- **Test seam:** `AuthManager` methods, `runtime_environment`, `import_legacy`, `adopt_client_ids`, the migrate command.
- **Edge cases:** row exists with another id → kept, note; `client_id` for notion (dynamic) → dropped, note; 070-era `auth.providers.slack.client_id` → `oauth_clients`; no `archie.db` → created by migrations then row inserted.
- **Deliverable:** auth is manifest-only and migrate moves client IDs into `oauth_clients`.
- **Verify:** the OAuth/credentials row from CONTRIBUTING plus `tests/test_config_migrate.py tests/test_nexus_config.py tests/test_plugin_*.py` pass, then the full suite (M3 changes `shared/credentials/`; `tests/test_orchestrator_routes.py` uses the overrides); `rg 'PluginAuthConfig|provider_override|effective_provider' --glob '!plans/**'` is empty.
- **Outcome:** `PluginAuthConfig`, `provider_override`, `effective_provider` and the auth validation are gone; `auth.py`, `runtime.py`, `cli/auth.py` and the legacy import use manifest providers, admin clients only from `oauth_clients`. `import_legacy`/`create_key` lost their `config` parameter (`admin_web.py`, `login_web.py`). `plugins.*.auth` is a removed key; `strip_removed` collects `client_id`s and the CLI stores them via new `credential_store.adopt_client_ids` before replacing the file. Tests rewritten to seed `oauth_clients` (worker) and new migrate tests (stored/kept/same/dynamic/070-era/DB failure). Full suite: 6924 passed; ruff clean; `rg` for the removed names is empty.

### [x] M4 — Small schema settles

- **Approach:** `max_concurrent: Annotated[int, msgspec.Meta(ge=1, le=10)] = 5`; remove `CliConfig`/`WebConfig` and the `cli`/`web` fields (+ removed keys, migrate drops them); remove `overrides_path` and `test_load_models_returns_built_in_catalog_and_ignores_models_yaml` (`tests/test_models_catalog.py`); the `models.yaml` tests in `tests/test_config_loader.py` test generic `load_config` and stay. `AgentHarness`'s own `max_concurrent <= 0` check stays (directly built structs). Docs/README.
- **Test seam:** `load_nexus_config`, `load_models`.
- **Deliverable:** bounds enforced, dead sections and parameter gone.
- **Verify:** `scripts/dev test tests/test_subagents_config.py tests/test_models_catalog.py tests/test_config_loader.py tests/test_nexus_config.py tests/test_config_migrate.py` passes.
- **Outcome:** `max_concurrent` is `Meta(ge=1, le=10)` (0/11 rejected, 1/10 load); `CliConfig`/`WebConfig` and the sections gone, `cli`/`web` are removed keys; `load_models()` takes no arguments and its `models.yaml` test became a plain catalogue test. Verify set plus task_tool/harness: passed; ruff clean.

### [x] M5 — Default backend

- **Approach:** `GlobalConfig.backend`; `sessions_post` resolves a missing `backend` from config after loading it; `sessions_defaults` endpoint; `archie start --native` (mutually exclusive with `--kiro`); TUI client `defaults()` and `action` fallback in `tui/app.py`. Docs `config.md`, `kiro.md`, `architecture.md` (new route).
- **Test seam:** Starlette TestClient on `/api/sessions` and `/api/sessions/defaults`; `archie start` via Click runner with a patched `httpx.post`; the TUI app with a fake client.
- **Deliverable:** sessions without an explicit backend use `global.backend` everywhere.
- **Verify:** `scripts/dev test tests/test_sessions_api.py tests/test_cli_start_stop.py tests/test_tui_*.py tests/test_nexus_config.py` passes, then the full suite and ruff.
- **Outcome:** `global.backend` (`Literal`); `sessions_post` resolves a missing backend after loading config; `GET /api/sessions/defaults` (shared `SessionDefaults`); `archie start --native`, both flags a usage error; TUI `OrchestratorClient.defaults()` and `_default_backend()` fallback (native on `OrchestratorError`). Tests: API default/explicit/defaults/500, CLI flag bodies and usage error, TUI preselection and HTTP client. Full suite: 6940 passed; ruff check and format clean; docs `rg` only finds migration notes.

## Deviations

- Review: `archie config migrate` stores client IDs in the `archie.db` next to the migrated file, not always `ARCHIE_HOME_DIR`'s (D6 said `credential_store.adopt_client_ids(db, ids)` without naming the db); for the default path the two are the same.

## Risks

- A user with `title_model: null` gets titles (and their small cost) after migrating; the migrate note says so.
- Users on defaults move from title model `bedrock-openai-gpt-5-6-luna` (old `title_model` default) to `native.light`'s `bedrock-openai-gpt-6-luna`, with no note (no key to drop).
- Titles now follow `native.light`; `titles._complete` supports only Bedrock, Bedrock-OpenAI and OpenAI, so a `native.light` on another provider logs a title error per attempt. #100's validators may reject it.
- Every Kiro session is now titled with Kiro (it was opt-in with `title_model: kiro`): one short `docker run` per title attempt, at most two at once (`_title_slots`), and a few hundredths of a credit each on the stored `kiro` key. This is the issue's decision (titles always on, on the backend's light tier).
- `archie config migrate` writes to `archie.db` while the orchestrator may be running; one short `BEGIN IMMEDIATE` insert, same as other writers.

## Review

- Plan review: 1 pass, no ❌. Fixed: M4 names the one test to delete (loader tests stay); M3 Verify adds the full suite; docs AC widened; legacy import precedence recorded (D9, accept overwrite); title-model default change and provider support added to Risks; D1 says per-action fetch; compaction check de-duplicated (D10); harness `max_concurrent` check stays; `unknown` outcome added; post-DB-write failure noted under Error handling.
- Code review: `general` and `risk` (the diff changes config keys, CLI flags, an API route and has the CLI write `archie.db`), one round, no ❌.
  - Fixed (risk ⚠️): migrate wrote client IDs to `ARCHIE_HOME_DIR`'s `archie.db` even with `--path` elsewhere; it now uses the `archie.db` next to the config file and names that path in each note (test: the home db stays absent). Deviation logged.
  - Fixed (general ℹ️): a static provider's `client_id` got the "registers its OAuth client itself" note; new `static` outcome ("doesn't use OAuth").
  - Fixed (general ℹ️): `Titler.generate`/`SessionTitler` take `SessionBackend`, not `str`; rewrapped three docstring lines over 100 columns.
  - Recorded (risk ℹ️): always-on Kiro titles cost container time and credits; added to Risks.
  - Answered (❓ non-admin client IDs): the only `server_url` provider is notion, whose discovery yields a registration endpoint, so dropping its config `client_id` leaves login working.
  - Answered (❓ `--path`): resolved by the fix above; `docs/config.md` says the db is the one next to the file.
- Merge risk: Medium: a `config.yaml` with a removed key (the user's own has `plugins.google/slack.auth`) stops loading after the upgrade until `archie config migrate` runs; the load error names each key and the command, migrate is tested end to end, and both affected client IDs already have `oauth_clients` rows.

## Outcome

Delivered all five milestones: titles and compaction on the Light tiers, plugin auth
overrides removed with client IDs moved to `oauth_clients`, `max_concurrent` bounded, the
`cli`/`web` sections and `load_models(overrides_path=)` gone, and `global.backend` with
`archie start --native`, `GET /api/sessions/defaults` and the TUI preselection. Removed
keys fail to load naming their replacement; `archie config migrate` rewrites the file.
Evidence: full suite 6940 passed after the review fixes; `scripts/dev ruff check .` and
`ruff format --check .` clean. Not verified: a live `archie serve` with a real Kiro or
Bedrock title call, and running migrate against the user's real `~/.nexus/config.yaml`
(left for the user; it would rewrite their file).

PR: https://github.com/simon-downes/archie-nexus/pull/104

## Follow-ups
