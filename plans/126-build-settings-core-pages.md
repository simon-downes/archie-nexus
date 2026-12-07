# 126 — Web UI: Settings pages for core config

Status: planning
Branch: build-it/126-settings-core-pages (base: main @ 3682d85)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/126-settings-core-pages

## Objective

GitHub issue #102. Build `/settings` with the tabs General, Agents, Providers, Plugins
(an empty placeholder until #83), Host and History, so an admin changes every core
setting and the Bedrock, Kiro and OpenAI credentials in the browser, and sees them apply
without a restart. Members see every tab read-only. Kiro and OpenAI become core
providers beside Bedrock, so they never appear as plugins.

## Context

- Read first: brain doc `projects/archie/nexus-roadmap/config-in-db.md` (settled
  decisions, validation error contract, interaction rules) and the issue text. Reference
  branch `mock/config-ui` (`mock_config_web.py`, `templates/mock/settings.html`,
  `_fields.html`, `_provider_status.html`, `static/mock/mock.css`); validated against the
  real schema, not copied.
- #100 (plan 125, merged) put config in `archie.db`: `config_store.save_document(db,
  "core", value, revision=, user_id=, username=)` validates (structs + context checks)
  and saves all-or-nothing, raising `ConfigValidationError` (`FieldError(path, message)`
  list) or `ConfigConflict`. Stored values are sparse (D4); `effective_value` fills
  defaults. `config_history(document, revision, old_value, new_value, user_id, username,
  changed_at)` exists, with no read function. `ConfigSource.get()` picks up a save on the
  next call, so saves apply without a restart.
- #101 (plan 124, merged) gave the form conventions: `forms.save_response`,
  `forms.constraint_attrs`, and the `swap_region`, `edit_form`, `save_bar`,
  `error_summary`, `field(errors=, mask=)` and `dialog(submit_attrs=)` macros in
  `templates/ui/components.html`; `ui.js` dirty tracking. The example is
  `design_web.py`. Its follow-up: a shared form-to-document parser against the real schema.
- msgspec reports one struct error per conversion, so a 422 lists the first struct error;
  context errors only run once the struct passes (`config_store.validate_document`).
- Core schema (`shared/src/archie_shared/schemas.py` `CoreConfig`): `global.{backend,
  model, region, scratch_workspace}`, `agent.{turn_cost_limit, subagents.{max_concurrent,
  native.{light,standard,deep}, kiro.{light,standard,deep}}, compaction.{percent, tokens,
  cold_cost_threshold}}`, `orchestrator.user_session_days`, `kiro.{default_model, models,
  effort, credits.{included, resets_on, rate_usd, overage_rate_usd}}`.
  `_SETTINGS_PAGES` maps stray file keys to pages (`kiro.*` → Providers today).
- Credentials: `credentials/providers.py` `PROVIDERS` holds core `bedrock` and providers
  generated from plugin manifests; `plugins/kiro` and `plugins/openai` are
  credential-only manifests (`api_key` with prefixes `ksk_`, `sk-`; env `KIRO_API_KEY`,
  `OPENAI_API_KEY`; `set_env: false`). `credentials/models.py` `CREDENTIAL_TYPES` the
  same. `CredentialStore.hints()` gives `{provider: {field: hint}}` without decrypting.
  `AuthService.replace_static` requires every field; `delete` removes a row.
- No Kiro HTTP API is used anywhere: `kiro-cli` runs only in the session image
  (`kiro_titles.py` spawns `docker run --rm -i --pull never archie:latest`). Probed here:
  `kiro-cli whoami` doesn't contact the service (prints `ApiKey` for an invalid key);
  `kiro-cli chat --list-models --format json` with an invalid key exits 1 with
  `error: service error`. OpenAI: `titles.py` calls `https://api.openai.com/v1`. Bedrock:
  `titles.py` builds boto3 clients from the stored credential; boto3 is an orchestrator
  dependency.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`,
  `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none (`.venv-archie/` is ignored)
- Failing before this work: none (`scripts/dev test`: 7077 passed; ruff check and format
  clean)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the main checkout, unrelated)
