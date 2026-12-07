# 127 — Web UI: plugin configuration pages, replacing Credentials

Status: planning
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
