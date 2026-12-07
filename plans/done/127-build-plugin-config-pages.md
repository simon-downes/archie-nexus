# 127 — Web UI: plugin configuration pages, replacing Credentials

Status: done
Branch: build-it/127-plugin-config-pages (base: main @ cca6968)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/127-plugin-config-pages

## Objective

GitHub issue #83. Build the Settings › Plugins tab (one card per plugin) and one page per
plugin at `/settings/plugins/{id}` holding its status, credential (static fields or OAuth
Connect and client), settings and tool policy, generated from new manifest metadata. Then
remove the Credentials page (`/auth`), so an admin manages every plugin from Settings and
a member sees it all read-only.

## Context

- Read first: brain doc `projects/archie/nexus-roadmap/config-in-db.md` (settled
  decisions, validation error contract, interaction rules) and the issue. Reference branch
  `mock/config-ui` (`mock_config_web.py` `PLUGINS`/`_plugin`/`plugin_*` handlers,
  `templates/mock/plugin.html`, `_fields.html` `status_control`, the Plugins block of
  `settings.html`), validated against the real manifests, not copied. The prototype was
  never merged: `main` has no `/design/mock` routes, `mock_config_web.py`,
  `templates/mock/` or `static/mock/`, so "delete the prototype" is a check, not work.
- #102 (plan 126, merged as PR #107) built `settings_web.py`: tabs, `Field`/`Section`
  views, `_overlay`, `tab_value` (D5 pruning), `credential_changes` (merge typed fields
  over the decrypted row, every field required), `_provider_views`, `provider_status`,
  the `settings/_fields.html` macros (`row`, `control`, `facts`, `providers`,
  `remove_dialogs`) and `settings.css`. The Plugins tab is a placeholder linking `/auth`.
- Form conventions (plan 124): `forms.save_response`, `form_value`, `set_path`,
  `constraint_attrs` (reads `msgspec.Meta` from a struct path); `ui.edit_form`,
  `swap_region`, `save_bar`, `field(errors=, mask=)`, `dialog(submit_attrs=)`; ui.js dirty
  tracking.
- Plugin config: `plugin:<id>` documents (`PluginConfig`: `enabled: bool = True`,
  `policy.{read,write}.{enabled,scope}`, `settings`), validated by
  `config_store.validate_document` → `validate_plugins` (`PluginConfigError.errors`
  with document-relative paths). `effective_value` fills settings defaults. Scope is per
  block: Jira and Notion read both `policy.read.scope` and `policy.write.scope`; Slack
  validates `deny` in both.
- Manifests (`shared/plugins/manifest.py`): `PluginManifest`, `CredentialSpec`
  (`fields` as names or `CredentialField(name, secret, prefix)`), `PolicySpec`,
  `FieldSpec(type, default, fields, env)` compiled by `schema.compile_struct`; every
  struct forbids unknown fields. Ten plugins: aws, cloudflare, datadog, github, google,
  incident_io, jira, notion, scalr, slack; every one declares a credential (google,
  slack, notion OAuth; notion with `server_url`, a dynamic client). No manifest has a
  numeric setting.
- Enabled state: `enabled_plugins`, `is_enabled`, `policy_snapshot` treat a plugin with
  no document as enabled. `AuthService.provider()` raises `UnknownProviderError` for a
  disabled plugin, so today a disabled plugin can't save, connect, show status or delete
  a credential (`api.py` login/flow/credential routes answer 404). The CLI refuses
  `archie auth login` for a disabled plugin (`cli/auth.py` `login`).
- Running sessions (agent): `policy` is re-read from the synced config at each exec call
  (sync every 300 s, `host_config.SYNC_INTERVAL`); a disabled plugin's blocks are both
  off. `enabled` and `settings` are read once at session start (`tool_policy_live`).
  Credentials are synced from the orchestrator.
- `/auth` today: `credentials_web.py` (page plus `POST /auth/credentials/...` and
  `/auth/clients/...` form routes), `templates/auth_status.html`, `static/auth/auth.{js,css}`,
  the Credentials nav link. The OAuth callback `GET /auth/callback/{provider}`
  (`pages.auth_callback`) and the JSON API under `/api/auth/` stay.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`,
  `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none (`.venv-archie/` is ignored)
- Failing before this work: none (`scripts/dev test`: 7172 passed; ruff check and format
  clean)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the main checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | `archie auth login <plugin>` for a disabled plugin | Allowed: it saves the credential, then enables the plugin (no-op if already enabled) | Save and leave disabled with a hint; keep refusing | One command still sets a plugin up end to end, matching Connect | user Q1 |
| D2 | What a plugin with no stored `enabled` is | `PluginConfig.enabled: bool \| None = None`; None resolves to "enabled when the manifest declares no credential", through one shared helper used by `enabled_plugins`, `is_enabled`, `policy_snapshot` and `config_store.effective_value` | Keep `true` for everything; a manifest `default_enabled` key | The issue's recommendation: a credential plugin can't work until its credential is saved, and Enable needs that credential | self (issue) |
| D3 | Keeping today's effective state | (a) New store migration 8: when a `core` row exists, write `enabled: true` into every manifest plugin's `plugin:<id>` document that has no `enabled`. It can't import `config_store` (which imports `store`), so it repeats `config_store._write`'s two statements (revision + 1, `updated_at = now_iso()`, `_encode`'s JSON form) with a history row whose `old_value` is the stored value or None, `user_id` None and `username` "Upgrade"; `settings_web.history_changes`'s import test becomes `old_value is None and user_id is None and username is None`, so an "Upgrade" row reads as a diff (`enabled: default → true`). (b) `import_config` writes `enabled` explicitly for every manifest plugin when it imports a file (`false` only where the file said so). A fresh install without a file pins nothing | Pin only at import (the live database is already imported); a stored "known plugins" list | Migrations run exactly once per database; existing plugins keep working and only plugins added later start disabled | self |
| D4 | Where the pages live | New `plugins_web.py`: `GET /settings/plugins` (the tab), `GET\|POST /settings/plugins/{id}`, `POST /settings/plugins/{id}/enable`, `POST /settings/plugins/{id}/disable`, `GET /settings/plugins/{id}/account`; its routes go before `settings_web.routes` in `pages.py`; `settings_web`'s tab loop skips `plugins`. Unknown id → the settings 404 page | Adding them to `settings_web.py` (1006 lines) | Separate module, shared helpers imported from `settings_web` | self |
| D5 | Manifest metadata | All optional: `PluginManifest.title`, `summary`; `CredentialField.label`, `hint`; `CredentialSpec.client_hint` (where to make the admin-managed OAuth client); `FieldSpec.label`, `hint`, `min`, `max`, `choices` (each a value or `{value, label}`); `PolicyBlockSpec.hint`. Missing title/label falls back to the name with `_` as spaces, capitalised. `tests/test_plugin_layout.py` requires title, summary and every label in the in-repo manifests | Required keys | Optional keeps test and third-party manifests loading; the layout test enforces the in-repo ones | self |
| D6 | Enforcing `min`/`max`/`choices` | Compiled into the settings/scope struct by `schema.compile_type`: `Annotated[int\|float, Meta(ge=min, le=max)]`, `Literal[...]` for choices; `min`/`max` only on `int`/`float`, `choices` only on `str`/`int`/`float` (else a `PluginManifestError`). The page's number inputs get `forms.constraint_attrs(settings_type, name)` | Checks in the page only | Brain doc: one validator, browser limits generated from the struct | self |
| D7 | Form names and controls | Plugin document paths: `settings.<f>[.<sub>]`, `policy.<read\|write>.enabled`, `policy.<read\|write>.scope[.<sub>]`; static credential `credentials.<id>.<field>`; admin OAuth client `oauth_client.client_id`, `oauth_client.client_secret`. By type: `str` text (a select with `choices`), `int`/`float` number (converted by the page; a bad number is a field error), `bool` toggle, `list[str]` textarea one per line, `dict[str,str]` textarea `name = value` per line, `object` flattened to its fields. An empty text, number, list or map removes the key | Storing None for empty | A stored None overrides the manifest default (`resolved_settings`), so clearing must restore the default | self |
| D8 | Keys a save writes | Overlay the submitted paths on the stored document; drop a path that wasn't stored before and equals its manifest default (plan 126 D5's rule) | Store every shown value | Later manifest default changes keep applying | self |
| D9 | Scope fields | Each policy block shows its own scope fields under its toggle (read always; write when the manifest has writes) | One merged scope | Config and the plugins read scope per block (`jira/policy.py`, `notion/policy.py`, `slack/policy.py`) | self |
| D10 | Static credential on the page | `settings_web.credential_changes` generalised to any static provider (names and labels passed in); the same merge-over-stored and every-field rules; saving never enables | Saving enables | The issue: Enable is its own direct POST | self |
| D11 | Enable and Disable | Direct POSTs from small forms in the swap region, outside the edit form. Enable shows only when the credential is configured (`AuthService.status(id).configured`) or none is declared; otherwise a line "Save the credential to enable it." / "Connect an account to enable it.". A POST enable without it → 409 page with a notice. Disable: `ui.dialog(submit_attrs={"hx-post": …})`; deletes the credential (`AuthService.delete`; the `oauth_clients` row stays), then saves `enabled: false` via new `config_store.set_plugin_enabled` (read, overlay, save at the current revision, up to 3 tries on a conflict). Locked store → 503 with a notice, nothing changed | Disable first, then delete | Deleting first means a locked store changes nothing. If the delete succeeds and the disable save then fails, the answer is a 422 page with a notice ("The credential was deleted, but <Title> couldn't be disabled: … Try again."), as plan 126 answers a write that fails after a save | self |
| D12 | Disabled plugins in `AuthService` | `provider()` no longer rejects disabled plugins, so save, connect, status and delete work while disabled; `provider_names()` (CLI status, `/api/auth/status`, `/api/auth/providers`) still lists enabled ones only | A flag per call | Connect-then-enable and save-then-enable need every write path | self |
| D13 | "Connecting OAuth enables the plugin" | `pages.auth_callback`, after a successful `complete()`, calls `set_plugin_enabled(id, True)` as the flow's user (username from `UserStore.get`; a flow with no user, or a user no longer stored, saves with `user_id`/`username` None) | Enable from the page's JavaScript | The CLI and the web share the callback, so both get it | self |
| D14 | Connect on the page | New `static/settings/plugin.js`: Connect POSTs `/api/auth/login/{id}`, opens `authorization_url` in a new tab (as `auth.js` does), polls `GET /api/auth/flow/{flow_id}` every 2 s for up to 10 minutes, then `htmx.ajax` GETs the page into `#plugin-status` (the status line's new id) and `#section-credential` (the credential row: `settings/_fields.html` `row` renders its existing `id` argument as the `<section>`'s `id`, for every row), each with its own `select`; a failure shows in the section's message line (`[data-connect-message]`). Typed but unsaved `oauth_client.*` values in that section are replaced; they don't matter by then, because Connect uses the stored client. The form's dirty flag is left as it was | Reloading the page | Keeps unsaved edits in the Settings and Tool access rows | self |
| D15 | "Connected as …" | `GET /settings/plugins/{id}/account`, an htmx fragment loaded with `hx-trigger="load"` when a token is stored. New `oauth_identity.py` `LOOKUPS`: google `GET https://openidconnect.googleapis.com/v1/userinfo` → email; slack `POST https://slack.com/api/auth.test` → `@<user> in <team>`; 10 s timeout; patchable `HTTP_TRANSPORT`. Notion has no lookup and shows "Connected". An `expired` token is refreshed first (`AuthService.refresh`, what `credential_refresh` would do); a refused token, a failed refresh or `needs_reauthentication` → "Reconnect to restore access."; network failure → "Connected (the account couldn't be looked up)." | Storing the account at connect time | Works for accounts connected before this change, with no new stored field | self |
| D16 | Masked OAuth client secret | New store migration 9 adds `oauth_clients.secret_hint`; `put_oauth_client` writes `field_hint` of the secret; `CredentialStore.backfill_hints` also fills client rows with a secret and no hint | A "Set" badge only | Brain doc: secrets show their last 4 from a hint stored at save time | self |
| D17 | Saying what reaches running sessions | Settings row: "Read when a session starts."; Tool access row: "Running sessions pick up changes within 5 minutes."; Enable notice "<Title> is enabled. New sessions get it."; Disable dialog body "Running sessions lose access within 5 minutes." | A general banner | `enabled` and settings are startup-only; policy and credentials sync every 300 s | self |
| D18 | Members | The same pages read-only (`facts`), with no forms, Connect, Enable or Disable; the card button reads "View"; the account lookup still runs. Every POST calls `access.require_admin` first | Hiding the pages | Brain doc: members see everything read-only | self |
| D19 | Removing `/auth` | Delete `credentials_web.py` (page and its `/auth/credentials/*`, `/auth/clients/*` form routes), `templates/auth_status.html`, `static/auth/`; `GET /auth` → 303 `/settings/plugins`; drop the Credentials nav link; point the legacy `templates/base.html` and `viewer/base.html` links at `/settings/plugins` | Keeping the form routes | Only that page posts to them; the CLI uses `/api/auth/*` | self |
| D20 | Plugin page layout | Crumbs Settings › Plugins › Title; header with the title; status line (pill, summary, Enable/Disable); rows Credential, Settings (if any), Tool access (if a policy) in one `ui.edit_form` with `back=("Back to plugins", "/settings/plugins")`; the credential row's aside has "Or run `archie auth login <id>` on the host." (admins) and the exported env names when the manifest sets any. An admin OAuth client block shows the Redirect URI (`AuthService.redirect_uri`) to admins and members | The mock's own save bar | Reuses the #101 macros, as the brain doc requires | self |

## Requirements

Manifests

- MUST let a manifest declare a title, summary, field labels and hints, `min`/`max`/
  `choices` on settings fields, and read/write hints, and generate the plugin page from
  them; every in-repo manifest fills in title, summary and every label.
  - AC: `tests/test_plugin_layout.py` fails for an in-repo manifest without a title,
    summary or a credential/settings/scope label; all ten pass.
  - AC: a settings field `{type: int, min: 1, max: 10}` rejects 0 and 11 with field
    errors on `settings.<name>` and renders `min="1" max="10"`; `choices` rejects a value
    not listed and renders a select; `min` on a `str` field is a `PluginManifestError`.

Plugins tab and pages

- MUST show one card per plugin on `/settings/plugins` (title, Enabled/Disabled pill,
  summary, Configure button), enabled first by title, then disabled by title.
  - AC: with jira enabled and datadog and slack disabled, the cards read Jira, then
    Datadog, Slack; each links `/settings/plugins/<id>`; badges `tone-ok` Enabled and
    `tone-neutral` Disabled.
- MUST serve `/settings/plugins/{id}` with the status first, then the Credential,
  Settings and Tool access rows as one form with the save bar and "Back to plugins".
  - AC: the page has the pill before the summary and Disable… (or Enable) after it; one
    `data-save-form` form posting to its own URL; a `Back to plugins` link; no Remove,
    Refresh or Advanced control; `/settings/plugins/nope` is 404.
- MUST save settings, policy (read, write, per-block scope) and a static credential from
  that form, all or nothing, by the form conventions.
  - AC: for jira, posting `policy.write.enabled`, `policy.read.scope` and
    `policy.write.scope` (lines) and `credentials.jira.email`/`token`/`cloud_id` stores
    them (plain POST 303 `?saved=1`, htmx 200 "Saved"); for datadog, `settings.site`
    saves. A new credential with a missing field → 422 on that field, document revision
    and credential unchanged; a stale revision → 409 (plain POST: the page with the reload
    notice; htmx: ui.js's error line). Submitted names the page doesn't render are
    ignored.
  - AC: clearing `settings.region` for aws removes the key (effective `eu-west-1`);
    saving an untouched page stores no new keys.
- MUST show secrets only as masked hints; non-secret credential fields in full.
  - AC: a stored jira token renders placeholder `ATATT…<last 4>` and no value; `email`
    renders as the input value; an admin OAuth client secret renders its hint.
- MUST give members the same pages read-only and refuse their POSTs.
  - AC: as a member, no `data-save-form`, Connect, Enable or Disable… appears and the
    values and hints show; member POSTs to the save, enable and disable URLs are 403 and
    change nothing.

Enable, disable and default state

- MUST make Disable a confirmed action that deletes the stored credential (OAuth tokens
  included) and keeps the settings.
  - AC: Disable… opens a `ui-dialog`; POST `/disable` deletes the credential row, sets
    `enabled: false`, keeps `settings` and the `oauth_clients` row; htmx → 200 page with
    the notice, plain → 303; locked store → 503 (the page with a notice for a plain POST;
    htmx shows ui.js's error line), nothing changed.
- MUST block Enable until the required credential is saved, and enable on a direct POST
  otherwise.
  - AC: without a credential the page shows no Enable button and the hint line; POST
    `/enable` → 409, still disabled; with a stored credential POST `/enable` sets
    `enabled: true`.
- MUST let an admin save a static credential and connect OAuth while the plugin is
  disabled; completing an OAuth connect enables the plugin.
  - AC: with slack disabled, `POST /api/auth/login/slack` is 200 (not 404); the callback
    stores tokens and the `plugin:slack` document reads `enabled: true` with the flow
    user's name in history; `PUT /api/auth/credential/jira` works while jira is disabled.
- MUST start a newly added plugin that declares a credential as disabled, and keep each
  existing plugin's effective state.
  - AC: `enabled_plugins` with no documents excludes credential plugins and includes a
    plugin without one; on an imported database, migration 8 writes `enabled: true` into
    each manifest plugin without a stored `enabled` and keeps `false`, and History shows
    "Upgrade" with `enabled: default → true`; `import_config` of
    a file with `plugins.jira.enabled: false` stores `enabled: false` for jira and `true`
    for the other nine.
- MUST say on the page which changes apply only to new sessions (D17).
  - AC: the Settings row reads "Read when a session starts."; the Tool access row
    "Running sessions pick up changes within 5 minutes."; the Enable notice ends "New
    sessions get it."

OAuth

- MUST offer Connect for OAuth plugins, which starts the flow, polls
  `GET /api/auth/flow/{id}` and refreshes the credential section and status.
  - AC: the page has a Connect button with `data-oauth-connect="<id>"` and loads
    `/static/settings/plugin.js`; `node --check` passes; a browser walkthrough with a
    stubbed flow shows the section refreshed.
- MUST show "Connected as …" from a per-provider identity lookup.
  - AC: with the transport stubbed, google's fragment reads "Connected as
    a@example.com", slack's "Connected as @sam in Example"; a 401 reads "Reconnect to
    restore access."; notion reads "Connected"; no token → "No account connected." with no
    `hx-get`.
- MUST let an admin set the admin-managed OAuth client (`oauth_clients`) on the page.
  - AC: posting `oauth_client.client_id` and `oauth_client.client_secret` for google
    stores them; an empty secret keeps the stored one; a secret without a client ID → 422
    on `oauth_client.client_id`; notion has no client fields.

CLI

- MUST make `archie auth login <plugin>` work for a disabled plugin: save the credential,
  then enable it (D1).
  - AC: with jira disabled, login PUTs the credential and then PUTs the `plugin:jira`
    document with `enabled: true` at its revision, and prints "✓ Enabled jira."; with
    jira enabled, no enable PUT. For an OAuth plugin that was disabled, the callback
    enables it and the CLI prints the same line without a PUT.

Removing `/auth` and docs

- MUST remove the Credentials page and redirect `/auth` to `/settings/plugins`, keeping the
  `/api/auth/*` endpoints and the OAuth callback.
  - AC: `GET /auth` → 303 `/settings/plugins`; `POST /auth/credentials/jira` → 404 or 405;
    `credentials_web.py`, `templates/auth_status.html`, `static/auth/` are gone; the nav
    has no Credentials link; `tests/test_cli_auth_*.py` pass.
- MUST update `docs/plugins.md`, `docs/auth-credentials.md`, `docs/web-ui.md` (and the
  other docs naming `/auth`: `docs/config.md`, `docs/login.md`, `docs/architecture.md`,
  `README.md`, `CONTRIBUTING.md` rows).
  - AC: `rg -n '/auth\b' docs README.md CONTRIBUTING.md orchestrator/src shared/src agent/src cli/src`
    shows only `/api/auth/*`, the API-relative routes in `api.py` (mounted under `/api`)
    and the CLI's `{API_PREFIX}/auth/...` calls, `/auth/callback`, OAuth endpoint URLs
    and the redirect (route and its doc line).
- MUST confirm the prototype is absent and keep the checks passing under `VIEWER_CSP`.
  - AC: `rg -n 'design/mock|mock_config_web' orchestrator` finds nothing; `scripts/dev
    test`, `scripts/dev ruff check .`, `ruff format --check .` pass;
    `test_shell_templates_have_no_inline_styles_or_scripts` covers the new templates.

Out of scope: optional credential fields (Bedrock/AWS session token), Remove/Refresh/
Advanced controls, editing manifests from the UI, Notion identity, applying `enabled` or
`settings` to running sessions, deleting the local `mock/config-ui` branch (after merge).

## Design

### Overview

`plugins_web.py` builds a view of each plugin from its manifest, its stored `plugin:<id>`
document (effective values), its credential hints and status, and (OAuth) its admin
client. The page is `templates/settings/plugin.html`, one `ui.edit_form` in a
`swap_region("plugin-main")` with the Enable/Disable forms and dialog beside it. Saving
parses the form by field type (D7), overlays it on the stored document (D8), validates the
whole document and every credential change first, then writes the document, the
credential and the client. Enabled state gets a manifest-aware default (D2) with a
one-time pin (D3); `AuthService` stops refusing disabled plugins (D12) and the OAuth
callback enables (D13).

### Code structure

- `shared/src/archie_shared/plugins/manifest.py`: D5 fields; `CredentialSpec.field_specs`
  unchanged in shape.
- `shared/src/archie_shared/plugins/schema.py`: `FieldSpec` D5 fields, `Choice` struct,
  constraints in `compile_type` (D6), `label_of(name, label)` fallback.
- `shared/src/archie_shared/plugins/config.py`: `PluginConfig.enabled: bool | None`,
  `default_enabled(loaded)`, `plugin_enabled(pid, plugins, manifests)`; `is_enabled`
  resolves a missing value from `PROVIDERS`/`CORE_PROVIDERS` (lazy import, D2).
- `plugins/*/plugin.yaml`: metadata for all ten.
- `orchestrator/src/archie_orchestrator/store.py`: `_migration_8` (D3a, the
  `enabled` pin), `_migration_9` (D16, `oauth_clients.secret_hint`).
- `orchestrator/src/archie_orchestrator/config_store.py`: import pin (D3b),
  `effective_value` resolves `enabled`, `set_plugin_enabled(db, pid, enabled, *, user_id,
  username)`.
- `orchestrator/src/archie_orchestrator/credential_store.py`: client secret hints
  (`put_oauth_client`, `oauth_clients()` returns `secret_hint`, `backfill_hints`).
- `orchestrator/src/archie_orchestrator/auth.py`: D12.
- `orchestrator/src/archie_orchestrator/pages.py`: callback enables (D13); routes; `/auth`
  redirect; credentials_web routes removed.
- `orchestrator/src/archie_orchestrator/settings_web.py`: generalised
  `credential_changes`; tab loop skips `plugins`.
- `orchestrator/src/archie_orchestrator/plugins_web.py` (new): views, form parsing,
  handlers. Follow `settings_web.py` (`_save`, `provider_status`, `provider_remove`).
- `orchestrator/src/archie_orchestrator/oauth_identity.py` (new): `LOOKUPS`,
  `HTTP_TRANSPORT`, `lookup(provider, token) -> Identity`. Follow `provider_checks.py`.
- Templates (new): `templates/settings/plugin.html`, `_plugin_account.html`; Plugins block
  in `settings.html`; macros in `settings/_fields.html`. CSS in `static/settings/settings.css`
  (cards from `static/mock/mock.css` on the mock branch). JS: `static/settings/plugin.js`.
- `cli/src/archie_cli/auth.py`: D1.
- Delete `credentials_web.py`, `templates/auth_status.html`, `static/auth/`,
  `tests/test_web_auth_status.py`.
- Tests (new): `tests/test_web_plugins.py`, `tests/test_oauth_identity.py`; updated:
  `tests/test_plugin_manifest.py`, `tests/test_plugin_layout.py`,
  `tests/test_plugin_enabled.py`, `tests/test_config_store.py`, the store migration
  tests, `tests/test_orchestrator_auth_oauth.py`, `tests/test_orchestrator_oauth_clients.py`,
  `tests/test_cli_auth_login.py`, `tests/test_web_design.py`, `tests/test_web_settings.py`.

### Data model

- `plugin:<id>` document: `enabled` becomes optional (absent = D2 default); otherwise
  unchanged.
- `oauth_clients.secret_hint TEXT NULL` (migration 9): `field_hint(CredentialField(
  "client_secret"), secret)` for a client with a secret, NULL otherwise.
- Migration 8 writes rows in `config` and `config_history` only (no schema change).

### Data flow

- **Save:** POST → `require_admin` → parse (D7; number errors collected) → overlay on the
  stored document → `validate_document` → credential changes (`credential_changes`) and
  client change → any error: 422, nothing written → prune (D8) → `save_document` at the
  form's revision (409 on conflict) → `replace_static` → `put_oauth_client(keep_secret)`
  → `save_response`. A write failing after the document save → 422 with a notice saying
  what was kept (plan 126's pattern).
- **Enable:** POST → admin → configured? (no → 409) → `set_plugin_enabled(True)` → page
  with notice (htmx) or 303.
- **Disable:** POST → admin → `AuthService.delete` (locked → 503) →
  `set_plugin_enabled(False)` → page with notice or 303.
- **Connect:** plugin.js → `/api/auth/login` → browser → `/auth/callback` → `complete()`
  → `set_plugin_enabled(True)` → flow `succeeded` → plugin.js refreshes the status and
  credential section → the account fragment loads.

### Error handling

- Identity lookups: 401/403 → reconnect message; other HTTP errors, timeouts, bad JSON →
  "couldn't be looked up"; never echo response bodies or tokens.
- `set_plugin_enabled` failing in the callback (sqlite error, conflict after 3 tries) is
  logged and the flow still succeeds (the tokens are stored); the page then shows
  Disabled with Enable available.
- Locked store on the page: status shows Unavailable and no Enable; saves with a typed
  secret → summary error (plan 126's `LOCKED_NOTICE`).

### Non-functional

- A stored credential for a disabled plugin is now a normal state (save-then-enable).
  That was already possible (disabling through the config API kept the credential). The
  agent sync still answers any requested provider (`agent_api.answer_sync`), and the agent
  filters by enabled (`credentials/runtime.py`, plugin loading); the model never receives
  credentials. Unchanged.
- Security: every POST is admin-only before reading the body and passes the access
  middleware's Origin check; secrets render only as hints; tokens are decrypted only
  server-side for the identity lookup and never rendered; `plugin.js` uses the existing
  cookie-authenticated `/api/auth` routes, which require `ADMIN` for login.
- No inline script or style (`VIEWER_CSP`).

## Milestones

### [x] M1 — Manifest metadata

- **Why a prefactor:** it's a `shared/` contract change (full suite) that every later
  milestone renders from; keeping it apart keeps M2's diff to the orchestrator.
- **Approach:** D5, D6 in `manifest.py` and `schema.py`; fill in all ten manifests (labels
  and hints from the mock where they match the real fields; datadog `site` stays free
  text, since stored values may be `datadoghq.eu` or `app.datadoghq.eu`); layout test.
- **Test seam:** `load_manifest` on temp manifests; `load_manifests()` for the repo.
- **Edge cases:** `min` on `str` → error; `choices` with a value of the wrong type → error;
  `min > max` → error.
- **Deliverable:** manifests carry the page copy, and constraints validate.
- **Verify:** `scripts/dev test tests/test_plugin_manifest.py tests/test_plugin_layout.py tests/test_plugin_*.py tests/test_skills.py` passes.
- **Outcome:** `schema.py`: `label_for`, `Choice`, `FieldSpec.{label,hint,min,max,choices}`
  and `choice_items()`, `_constrained` (`Annotated[..., Meta(ge, le)]`; `Literal` for
  choices, which msgspec allows for `str`/`int` only, so `float` choices are refused);
  `manifest.py`: `CredentialField.{label,hint,title}`, `CredentialSpec.client_hint` (OAuth
  only), `PolicyBlockSpec.hint`, `PluginManifest.{title,summary}`, `LoadedPlugin.title`.
  All ten manifests carry the copy (datadog `site` stays free text). Tests: 6 new in
  `test_plugin_manifest.py` (14 cases), `test_every_plugin_has_page_copy`;
  `test_providers.py`'s registry check now compares secrecy and prefix per field. Verify
  row plus providers/models: 288 passed; full suite 7187 passed; ruff check and format
  clean.

### [x] M2 — Plugins tab and plugin pages that save

- **Approach:** `plugins_web.py` (D4, D7–D10, D18, D20), generalised
  `credential_changes`, templates, CSS. Status pill and Enable/Disable area render but the
  POSTs come in M3. OAuth plugins show the credential row with a placeholder line until M4.
  Follow `tests/test_web_settings.py` (`_imported`, `act_as`, `_request`).
- **Test seam:** HTTP through `AsyncClient(ASGITransport(app))`; `config_store.read_document`;
  `credential_store().get`.
- **Edge cases:** bad number → 422 on its path; malformed `name = value` line → 422; scope
  object fields; member view; unknown id → 404.
- **Deliverable:** an admin configures datadog's settings, policy and credential.
- **Verify:** `scripts/dev test tests/test_web_plugins.py tests/test_web_settings.py tests/test_web_design.py` passes.
- **Outcome:** `plugins_web.py` (`PageField`, `settings_fields`, `policy_blocks`,
  `parse_form`, `document_value`, `field_view`, `credential_views`, `exported_names`,
  `plugin_cards`, handlers `plugins_tab`, `plugin_page`, `plugin_save`; routes before
  `settings_web`'s), `settings_web.credential_changes(names=, copy=)` and `_lower_first`,
  the tab loop skipping `plugins`; `templates/settings/plugin.html`, the Plugins cards in
  `settings.html`, plugin macros in `_fields.html` (`row` now renders its `id`, `control`
  passes `checked`), card and page CSS. An unchanged page saves no revision (a
  never-stored document would otherwise get revision 1). 26 new tests in
  `tests/test_web_plugins.py`. Verify: 170 passed; web/config rows 622 passed; ruff
  clean.

### [x] M3 — Default state, Enable and Disable

- **Approach:** D2, D3, D11, D12, D17; `set_plugin_enabled`; migration 8; import pin;
  `effective_value`; routes and dialog; `history_changes` wording for "Upgrade" rows.
  ⚠️ D2 flips every credential plugin without a document to disabled, and all ten
  declare one: tests that build a `NexusConfig` with no plugin documents and expect
  plugins enabled (runtime env projection, skills, `tool_policy_live`, `credential_refresh`,
  `AuthService.provider_names`) will fail by design. Give them explicit
  `plugins: {<id>: {enabled: true}}`, not a code workaround. `tests/test_session_store.py`
  asserts `migrate(db) == 7` (several places): 8 after M3, 9 after M4.
- **Test seam:** HTTP; `enabled_plugins`/`is_enabled`/`policy_snapshot`; `migrate` on a
  fixture database; `import_config`.
- **Edge cases:** enable without credential → 409; disable with locked store → 503;
  stored `enabled: false` kept by migration 8; fresh install without a file → credential
  plugins disabled.
- **Deliverable:** plugins enable and disable from their pages; existing state is kept.
- **Verify:** `scripts/dev test tests/test_web_plugins.py tests/test_plugin_enabled.py tests/test_config_store.py tests/test_session_store.py tests/test_orchestrator_auth_*.py tests/test_credentials_runtime.py`, then the full suite (a `shared/` change), pass.
- **Outcome:** `plugins/config.py`: `enabled: bool | None`, `default_enabled`,
  `plugin_enabled` (used by `enabled_plugins`, `policy_snapshot`), `is_enabled` resolving
  core providers and non-providers to enabled; `config_store.effective_value` resolves
  `enabled`, `import_config` pins every manifest plugin, `set_plugin_enabled` (3 tries);
  `store._migration_8` (username "Upgrade"); `history_changes` import test includes
  `username`; `AuthService.provider()` accepts disabled plugins; `plugin_enable`,
  `plugin_disable` and the dialog. The D2 fallout (85 tests across 24 files that assumed
  plugins enabled with no config, or schema version 7) was updated to explicit
  `enabled: true` or the new behaviour; no product workaround. New: 9 enable/disable tests
  in `test_web_plugins.py`, 6 in `test_config_store.py` (import pin, fresh install,
  migration 8 before/after the import, `set_plugin_enabled` and its retry), one default
  test in `test_plugin_enabled.py`. Full suite 7236 passed; ruff check and format clean.

### [x] M4 — OAuth: client, Connect and "Connected as"

- **Approach:** D13–D16; migration 9; `oauth_identity.py`; account fragment; `plugin.js`;
  callback enabling; Redirect URI line; `row(id=)` and `#plugin-status`.
- **Test seam:** HTTP (page, fragment, callback with a stubbed token endpoint as
  `tests/test_orchestrator_auth_oauth.py` does); `oauth_identity.lookup` with
  `httpx.MockTransport`; `CredentialStore` client hints.
- **Edge cases:** 401 → reconnect; timeout; notion without lookup; client secret typed
  without ID → 422; backfill of an existing client.
- **Deliverable:** an admin sets the Google client, connects, and sees "Connected as".
- **Verify:** `scripts/dev test tests/test_web_plugins.py tests/test_oauth_identity.py tests/test_orchestrator_auth_*.py tests/test_orchestrator_oauth_clients.py tests/test_credential*.py` passes; `node --check orchestrator/src/archie_orchestrator/static/settings/plugin.js`.
- **Outcome:** `store._migration_9`; `credential_store`: `client_secret_hint`,
  `OAuthClientInfo.secret_hint`, hints written by `put_oauth_client` and the legacy
  import, `backfill_hints` fills client rows; `oauth_identity.py` (`lookup`, google
  userinfo, slack `auth.test`, `REFUSED`/`FAILED`, `HTTP_TRANSPORT`); `plugins_web`:
  `client_view`, `client_change`, the client save after the credential, `_account` (an
  expired token refreshed first) and `plugin_account`; `pages._enable_connected` after a
  successful callback; templates: client fields and Redirect URI, `account_line`,
  `plugin_account` (load-triggered), Connect and its message line, the Disable dialog
  moved inside `#plugin-status` (so a refreshed status has it); `_plugin_account.html`;
  `static/settings/plugin.js`; connect-line CSS. Tests: `tests/test_oauth_identity.py`
  (15), 12 OAuth tests in `test_web_plugins.py` (the callback test checks the user ID; the
  username comes from `UserStore`, None for a user that isn't stored), 2 client-hint
  tests and the schema/count updates in `test_credential_db.py` and the migration-count
  tests. Verify row plus `tests/test_web_*.py`: 674 passed; `node --check` ok; ruff clean.

### [x] M5 — CLI login saves and enables

- **Approach:** D1 in `cli/auth.py` `login`: drop the refusal; note the effective
  `enabled` before; after the credential step, re-read the document and PUT
  `enabled: true` when it isn't true; print "✓ Enabled <id>." when it was false before.
- **Test seam:** `tests/test_cli_auth_login.py` (its fake orchestrator).
- **Deliverable:** `archie auth login jira` sets up a disabled jira end to end.
- **Verify:** `scripts/dev test tests/test_cli_auth_*.py` passes.
- **Outcome:** landed in M3's commit (see Deviations). `cli/auth.py`: the refusal is gone;
  `_put_document` (shared with `_save_settings`) and `_enable` (re-reads the document,
  PUTs `enabled: true` when it isn't, prints "✓ Enabled <id>." when it was off). The
  autouse fixture in `test_cli_auth_login.py` now stores every plugin enabled; 5 new
  tests (disabled static, never stored at revision 0, already enabled, OAuth enabled by
  the callback, a refused enable); `test_plugin_enabled.py`'s refusal test now checks the
  set-up. `tests/test_cli_auth_*.py`: 41 passed.

### [x] M6 — Remove `/auth`, and docs

- **Approach:** D19; docs listed in the requirement; CONTRIBUTING line 82's row gains
  `plugins_web.py` and `oauth_identity.py` and `tests/test_oauth_identity.py`; user-facing
  strings naming `/auth`: `shared/src/archie_shared/removed_keys.py` (the OAuth client
  message), `agent/src/archie_agent/kiro/harness.py` ("credentials page (/auth)"), and the
  docstrings in `shared/src/archie_shared/credentials/providers.py`, `auth.py`
  (`keep_secret`) and `web.py`; confirm no prototype.
- **Test seam:** HTTP for the redirect and the removed routes.
- **Deliverable:** `/auth` is gone and the docs match.
- **Verify:** `scripts/dev test tests/test_web_*.py tests/test_orchestrator_routes.py tests/test_plugin_layout.py tests/test_removed_keys.py tests/test_kiro_harness.py` passes; the docs `rg` shows only the allowed lines; the prototype `rg` finds nothing.
- **Outcome:** deleted `credentials_web.py`, `templates/auth_status.html`, `static/auth/`,
  `tests/test_web_auth_status.py` (its `/api/auth/status` case is covered by
  `test_plugin_enabled.py`); `pages.credentials_moved` (`GET /auth` → 303); the nav link
  gone and the legacy shell links point at `/settings/plugins`; the strings in
  `removed_keys.py`, `kiro/harness.py` (now names Settings › Providers), `providers.py`,
  `auth.py`, `api.py`, `web.py`. Docs: `plugins.md` (metadata keys, `enabled` default and
  pinning, a Plugin pages section), `auth-credentials.md` (plugin pages replace the
  Credentials page section; client secret hints; CLI enabling), `web-ui.md`, `config.md`,
  `login.md`, `architecture.md` (routes, migrations 8 and 9), `README.md`,
  `CONTRIBUTING.md` (row modules and `tests/test_oauth_identity.py`), and
  `plugins/slack/README.md` (also its stale `auth.client_id` row, removed in plan 122).
  Two redirect tests and a removed-form-routes test. Verify: 856 passed (web rows,
  routes, layout, removed keys, kiro harness, logout, admin key, login); the docs `rg`
  shows only the allowed lines; the prototype `rg` finds nothing.

## Deviations

- Review: D15 no longer refreshes an expired token on page load (see Review); the account
  line says the token renews automatically while the plugin is enabled.
- Review: migration 8 refuses to run without a readable plugins directory (D3a), so a
  missing `ARCHIE_PLUGINS_DIR` can't turn every credential plugin off.

- M3: M5's CLI change landed in M3's commit. D2 turns every credential plugin with no
  document off, so the CLI's old refusal would have broken `archie auth login` (and its
  tests) between the two commits. No scope change.

## Risks

- The Google userinfo and Slack `auth.test` calls are only exercised with stubbed
  transports here; the real responses are assumed from their public docs.
- `plugin.js`'s popup opens after an `await`, as `auth.js` did; a strict popup blocker may
  block it.
- An agent running code older than the orchestrator decodes `"enabled": null` (a plugin
  document saved without `enabled`, e.g. by the CLI for a plugin never stored) against
  `enabled: bool = True` and keeps its last valid config. Migration 8 pins every existing
  plugin, and sessions restart with the upgrade, so this needs a mixed-version session.

## Review

- Plan review pass 1: one ❌, 10 ⚠️, 9 ℹ️; all accepted. ❌ migrations were numbered
  against the milestone order (the pin is now 8, in M3; the client hint 9, in M4). ⚠️:
  M1 keeps the prefactor label with its reason; the save AC uses jira (scoped) and says
  unrendered names are ignored; migration 8's history row and what it repeats from
  `_write` are named, with "Upgrade" as the username; D14 names the new ids and the
  dropped client edits; 409/503 notices are plain-POST only (htmx shows ui.js's line), as
  in plan 126; an expired token is refreshed before the lookup; the disabled-credential
  sync is stated as unchanged; M3 names the D2 test fallout; the `/auth` code strings
  are in M6. ℹ️: docs `rg` widened and matched to M6; CONTRIBUTING row wording; D11's
  delete-then-fail answer; the Redirect URI line; D13 with no user; the null-`enabled`
  skew as a Risk; the CLI's OAuth line.
- Plan review pass 2: one ❌ (Code structure still had the old migration numbers),
  2 ⚠️ (`row` already takes an `id`: render it on the section; the docs `rg` allows API-relative
  routes and `API_PREFIX` calls), 2 ℹ️ (the exact `history_changes` condition; the
  migration-count asserts). All fixed; no third pass (two-pass limit).
- Code review round 1: `general` and `risk` in parallel (`risk` ran: the change handles
  credentials and OAuth tokens, adds admin POST routes, a migration and a CLI behaviour).
  No ❌. Fixed:
  - ⚠️ both: after Connect the form kept its old revision, so the next save was a 409;
    the hidden input is `#plugin-revision` and `plugin.js` refreshes it with the status
    and credential row (test).
  - ⚠️ general: a locked store blocked every save of google/slack; now only a typed
    client needs the store (test).
  - ❓ risk (answered by a change): the account fragment refreshed an expired token on
    GET for any user, unserialised against `credential_refresh`, which could spend a
    rotating refresh token twice; it now shows "Connected" with "The access token has
    expired. It renews automatically while the plugin is enabled." (D15 deviation; test).
  - ❓ risk (answered by a change): migration 8 with no plugins directory would pin
    nothing for good; it now raises `RuntimeError` (rolled back) for a missing directory
    or a broken manifest, which `archie stats` reports cleanly (ℹ️ risk; 2 tests).
  - ℹ️ general: `is_enabled` keeps its manifest-free rule; the module docstring says so
    and a test checks it agrees with `plugin_enabled` for every provider. `pages.py`'s
    route list names the new routes. New HTTP tests: a credential-free plugin with
    `min`/`max`/`choices` (render, 422 paths, number parse error, save) and its direct
    enable/disable; a failed enable after Connect still completes the login.
  - Rejected (ℹ️ general): the locked-Disable test patches `AuthService.delete`, because
    the access middleware sends admins to `/admin/key` while no key is loaded, so a real
    locked store never reaches the handler (plan 126 tested it the same way); the
    `parse_form`/`_REMOVE` unit tests stay, since `parse_form` is the parsing seam.
  - ❓ general (answered): a card shows Disabled for a document that no longer validates,
    as `config_source` gives sessions `{"enabled": false}` for it.
  No second round (no ❌). After the fixes: full suite 7249 passed; ruff clean.
- Browser walkthrough (harness at `/tmp/preview-127/serve.py`, outside the repo: patched
  `resolve_user`, test key, stubbed identity lookups and token endpoint, a `start_login`
  wrapper pointing at the local callback; headless Chromium 1280×1000). Passed: the cards
  order; jira save → "✓ Saved" → Enable → notice and Enabled pill, the token then shown as
  `ATATT…Q8vk`; google "Connected as", client ID, `…w2Lm`, Redirect URI; slack Connect
  through the callback tab turned the page Enabled with "Connected as @sam in Example"
  without a reload, and a following save gave "✓ Saved" (the revision fix); the member
  view had no inputs; `/auth` landed on `/settings/plugins`; no console or CSP errors.
  Found and fixed: `.plugin-status > *` reset the Disable dialog's `margin: auto`, so it
  sat top-left; the rule now skips `dialog` (re-checked centred).
- Spec check: every MUST traces to code and a passing test (milestone Outcomes and the
  review tests); the connect AC's "flow user's name" is checked as the user ID (the
  username comes from `UserStore`). The Slack README row removal and the review changes
  are logged above.
- Merge risk: Medium: a bug in the enabled default or migration 8 could switch plugins off
  for running installs, and the pages write credentials; migration 8 pins every existing
  plugin and refuses to run without the manifests, saves validate before writing, only
  admins write, and History records each change.

## Outcome

Delivered issue #83: the Plugins tab and a page per plugin generated from new manifest
metadata (credential, settings, tool policy, Enable/Disable, OAuth client, Connect and
"Connected as"), credential plugins disabled by default with existing state pinned
(migration 8), masked OAuth client secrets (migration 9), CLI login that enables, and
`/auth` removed with a redirect. Evidence: full suite 7249 passed, then the web rows 526
passed after the CSS fix; ruff check and format clean; `node --check plugin.js`; the
browser walkthrough above. Not verified: the real Google userinfo and Slack `auth.test`
calls and a real OAuth round trip (stubbed everywhere); screen-reader behaviour.

PR: https://github.com/simon-downes/archie-nexus/pull/109

## Follow-ups

- Delete the local `mock/config-ui` branch once this merges (brain doc).
- A Notion identity lookup (needs an MCP call from the orchestrator).
