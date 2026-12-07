# 126 — Web UI: Settings pages for core config

Status: done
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
- Browser checks: `agent-browser` against a harness at `/tmp/preview-126/serve.py`
  (outside the repo, modelled on plan 124's: patches `access.resolve_user` to an admin or,
  with `PREVIEW_ROLE=MEMBER`, a member; `host_allowed`/`origin_allowed`; loads the test
  credentials key; imports a sample `config.yaml`; stubs `provider_checks.CHECKS`; runs
  uvicorn with `lifespan="off"` on port 8766), started with
  `nohup scripts/dev run python /tmp/preview-126/serve.py &` and stopped with
  `pkill -f '[p]review-126/serve.py'`.

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How an admin deletes a provider's stored credential | A red "Remove…" link beside a stored provider's status opens a centred `ui.dialog`; confirming POSTs `/settings/providers/<id>/remove` | A checkbox applied on Save; no removal in Settings | Secret inputs are write-only (empty keeps), so "clear the fields" can't express it; matches the plugin page's confirmed Disable | user Q1 |
| D2 | Routes and module | New `settings_web.py`. `GET /settings` → 303 `/settings/general`; `GET\|POST /settings/{general,agents,providers}`; `GET /settings/{plugins,host,history}`; `GET /settings/providers/{id}/status`; `POST /settings/providers/{id}/remove`. Unknown tab or provider → 404 with a new `templates/settings/not_found.html` (the existing not-found pages are session-specific) | One route with a `{tab}` parameter for everything | Fixed routes give the read-only tabs no POST (405) | self |
| D3 | Where `global.region` and `kiro.*` live | `global.region` on Providers under Bedrock; every `kiro.*` key (default model, models, effort, credits) on Agents. `_SETTINGS_PAGES` maps `kiro` to Settings › Agents | `kiro.models` and credits on Providers (the mock) | Issue #102 puts the Kiro default model, effort and credits on Agents (beside the tier grid); keeping all of `kiro` together lets the default-model select and Kiro tiers sit beside the list they choose from | self |
| D4 | Turning a submitted tab into the `core` value | `forms.form_value(form, fields)`: each field is `(path, kind)`; kinds `text` (stripped), `optional` (empty → None), `lines` (one item per non-empty line), `toggle` (present → True). Numbers pass as strings; `config_store.normalize` converts them (`strict=False`) and reports bad input on the path | A parser per tab; converting numbers in the page | #101 left this shared parser to #102 for #83 to reuse; msgspec already owns type errors and their sentences | self |
| D5 | Keys a tab writes into the sparse `core` value (plan 125 D4) | Start from the stored value; overlay the tab's fields; validate; then drop each tab path that wasn't stored before and whose normalised value equals the code default; save the result at the form's `revision` | Store every submitted key | Saving a tab must not pin every default it shows, or later code-default changes stop applying | self |
| D6 | A stale revision | 409 page: the tab as it is now, with an error notice "These settings changed since you opened the page. Reload it and make your change again." (htmx shows ui.js's "Not saved (error 409). Reload the page and try again.") | Treating it as a 422 | Brain doc: a conflict isn't a validation error; htmx's `responseHandling` already reports 4xx in the save bar | self |
| D7 | The native model select | `<optgroup>` per provider label, in this order: Bedrock (`bedrock` and `bedrock-openai`), OpenAI, Ollama; options by name; label `Name (Provider)`, dropping a trailing ` (Provider)` already in the catalogue name. A stored key not in the catalogue is added as `<key> (not in the catalogue)` and selected | One flat list; disabling providers without a credential | The issue asks for grouping and order; disabling needs the provider checks, which run only on the Providers tab | self |
| D8 | Option groups in the macro | `ui.field` gains `groups=[]`: `(label, options)` pairs rendered as `<optgroup>`s after any `options` | A page-local select macro | The tier grid and default model need field errors and ARIA wiring the macro already has | self |
| D9 | Kiro selects (default model, three Kiro tiers) | Options are the effective `kiro.models`, by name, plus the stored value if it isn't one | Free text | `KiroConfig` requires `default_model` in `models`; tiers have no such check, so a stored odd value must still show | self |
| D10 | Provider credential fields and paths | Names `credentials.<provider>.<field>` beside `global.region`. Non-secret fields (Bedrock's access key ID) prefilled from the hint; secrets show the hint as `mask`, empty keeps. A provider changes when a secret is typed or a non-secret differs from its hint; its new value is the stored credential (decrypted server-side) with the typed fields replaced, saved through `AuthService.replace_static` | Partial writes; a form per provider | One form per tab (brain doc); `replace_static` keeps today's every-field rule and writes hints | self |
| D11 | All-or-nothing across `core` and credentials | Validate `global.region` (the `core` save's validation) and every changed provider (all fields present) first; with any error, nothing is written. A credential change while the store is locked is an error on the summary. Then save `core`, then each credential. Remove while the store is locked → 503 with the Providers page and an error notice (htmx: ui.js's "That didn't work …" in the region's save status) | A cross-store transaction | Separate stores; validating first leaves only write failures (disk, lock) after the `core` save, recorded in Risks | self |
| D12 | Provider status | Disabled (no row in `CredentialStore.hints()`) renders without a request. Otherwise the cell shows "Checking…" and has `hx-get=".../status" hx-trigger="load"`; the endpoint runs that provider's check and returns `_provider_status.html`: Enabled (ok), Expired (warn) with the check's one-line reason, or Unavailable (err) when the store is locked. Always 200, `Cache-Control: no-store` | Background checks; status from `AuthService.status` only | Brain doc: the check runs when the tab loads, never in the background | self |
| D13 | The checks | New `provider_checks.py`, `CHECKS = {"bedrock", "kiro", "openai"} → async fn(credential, config) -> CheckResult(ok, reason)`. Bedrock: boto3 STS `get_caller_identity` in a thread, region `global.region`, 10 s timeouts, 1 attempt. OpenAI: httpx `GET https://api.openai.com/v1/models` with the key as bearer, 10 s. Kiro: `docker run --rm --pull never --name archie_check_<token> -e KIRO_API_KEY <IMAGE_TAG> kiro-cli chat --list-models --format json` in `asyncio.to_thread`, key in the docker CLI's environment, 30 s host timeout, then `docker rm -f` the named container (as `kiro_titles.complete` and `_remove` do); exit 0 passes. Checks are single-flight per provider: a request while one runs awaits the same result, so at most one check (one Kiro container) per provider runs at a time; nothing is cached | `kiro-cli whoami` (probed: never contacts the service); a model call (costs credits) | `--list-models` is the only authenticated Kiro call found that spends no credits; it needs the session image, as Kiro titles do | self |
| D14 | Members | Same pages with values as `<dl class="facts">` (secrets as their hints), no forms, no Remove, no "Or run …" CLI hint; status checks still load. Every POST calls `access.require_admin` first (403 page) | Hiding secret hints from members | Brain doc: members see everything read-only; a hint shows at most 4 characters | self |
| D15 | Kiro and OpenAI as core providers | `StaticProvider` entries for `kiro` and `openai` in `providers.py` (same fields, prefixes, env, `set_env=False`), hand-written `KiroCredential`/`OpenaiCredential` in `credentials/models.py`, `CORE_PROVIDERS = ("bedrock", "kiro", "openai")`; delete `plugins/kiro` and `plugins/openai`. Stored `plugin:kiro`/`plugin:openai` documents stay and are ignored with plan 125's one warning | A migration deleting those rows | Plan 125 D8 already handles a removed plugin's documents; deleting stored data isn't needed for correctness | self |
| D16 | History rows | `config_store.read_history(db, limit=200)`, newest first. Columns: When (`YYYY-MM-DD HH:MM UTC`), Who (username, or —), Document (`Core` or the plugin id), Change: one line per changed leaf of the stored values, `path: old → new` (JSON-compact, cut at 80 characters; an unset side reads `default`); an import row (no user, no old value) reads "Imported from config.yaml", or "Started with the default settings" when its value is `{}` (no file to import) | Raw JSON; paging | Sparse values make leaf diffs short; 200 rows covers a long history without a paging UI | self |
| D17 | Host tab | From `config_source.latest()`: workspace root, mounts (as written: `spec` or `src → dst`), and a profiles table (name, `host:port`, public URL or —), with "Set in `<home>/config.yaml` on the host." | Showing the raw file | The brain doc keeps these host-only and read-only; the assembled config is what sessions use | self |
| D18 | Plugins tab until #83 | One line: "Plugin settings arrive here soon. Plugin credentials are on the Credentials page." with a link to `/auth` | Building cards now | The issue puts the Plugins content in #83 | self |
| D19 | Nav | Add Settings (`/settings`, key `settings`) after Brain; keep Credentials until #83 removes `/auth` | Replacing Credentials | Removing `/auth` is out of scope | self |
| D20 | Page styles | New `static/settings/settings.css` (layer `archie.pages`) with the mock's settings rows, field row, tier grid, status line and link-button rules; templates under `templates/settings/` extending `ui/base.html`, as `templates/insights/` does | Mock CSS in `ui.css` | Page rules stay with their page area, as for insights and brain | self |
| D21 | An error on a path that isn't on the submitted tab (every save validates the whole `core`, so a stored model that left the catalogue fails a General save) | Shown unlinked in the summary as `<Tab> › <Label>: <message>` | Unlinked bare message | The user must know which tab to fix | self |

## Requirements

Shell and access

- MUST serve `/settings/<tab>` for general, agents, providers, plugins, host and history
  with a Settings page header and a subnav of the six tabs; `/settings` redirects to
  General; the top nav has Settings.
  - AC: each GET is 200 with `aria-current="page"` on its tab; `GET /settings` is 303 to
    `/settings/general`; `GET /settings/nope` is 404.
- MUST give members read-only tabs and refuse their POSTs.
  - AC: as a member, no tab has `data-save-form`, `save-bar` or a form whose action starts
    with `/settings`, and the values show; member POST to each of the three save URLs and
    to `/remove` is 403 and changes nothing.

Saving core settings

- MUST save General, Agents and Providers each as one form into the `core` document by
  the #101 conventions, applied without a restart.
  - AC: admin POST (plain) to `/settings/agents` is 303 to `/settings/agents?saved=1`;
    with `HX-Request` it is 200 with "Saved"; afterwards `config_source.get()` holds the
    new values.
  - AC: General sets `global.scratch_workspace` (empty → null) and
    `orchestrator.user_session_days`; Agents sets `global.backend`, `global.model`,
    `kiro.default_model`, `kiro.models`, `kiro.effort`, `kiro.credits.{included,
    resets_on, rate_usd, overage_rate_usd}`, `agent.subagents.{native,kiro}.{light,
    standard,deep}`, `agent.subagents.max_concurrent`, `agent.compaction.{percent, tokens,
    cold_cost_threshold}` and `agent.turn_cost_limit`; Providers sets `global.region`.
- MUST save nothing on invalid input and show the summary and per-field errors.
  - AC: `agent.compaction.percent=120` → 422, a summary item linking `#field-agent.compaction.percent`, the field's message, the `core` revision unchanged; `global.model=nope` → 422 on `global.model`; a stale `revision` → 409 with the reload notice, nothing saved.
- MUST keep untouched defaults out of the stored value (D5).
  - AC: saving Agents unchanged on a just-imported `core` stores no new keys (revision
    unchanged);
    changing only `agent.turn_cost_limit` stores only that key.
- MUST list native models as "Model name (Provider)", grouped by provider and ordered by
  name, and offer the Agent Tiers grid (native and Kiro × Light, Standard, Deep).
  - AC: the Agents page has `<optgroup label="Bedrock">` before `OpenAI`, options sorted
    by name within each, `GPT-6 Luna (OpenAI)` (no doubled suffix); six tier selects named
    `agent.subagents.{native,kiro}.{light,standard,deep}`.

Providers

- MUST show Bedrock, Kiro and OpenAI with their credential fields (non-secrets in full,
  secrets as masked hints) and save changed credentials all-or-nothing with the region.
  - AC: a stored Kiro key renders placeholder `ksk_…<last 4>` and no value; typing only
    Bedrock's secret key keeps the stored access key ID and session token; a new provider
    with a missing field → 422 on that field and nothing written (no credential, `core`
    revision unchanged).
- MUST show each provider's status: Enabled (values present, check passes), Expired
  (present, check fails), Disabled (no values), checked only when the tab loads.
  - AC: with checks stubbed, the status endpoint returns "Enabled" for a passing check
    and "Expired" plus the reason for a failing one; a provider with no row renders
    "Disabled" with no `hx-get`; a stored provider's cell carries `hx-trigger="load"`.
  - AC: each check, with its client stubbed, passes on success and fails with a reason on
    refusal and on a network error or timeout, without the key in the reason.
- MUST let an admin remove a stored provider credential after a confirmation (D1).
  - AC: POST `/settings/providers/openai/remove` deletes the row; the page then shows
    OpenAI as Disabled; htmx → 200 page, plain → 303 `/settings/providers`; with the
    store locked → 503 with the notice, nothing deleted.
- MUST make `kiro` and `openai` core providers, never plugins, with `archie auth login
  kiro|openai` unchanged.
  - AC: `load_manifests()` has neither; `PROVIDERS` and `CREDENTIAL_TYPES` have both with
    the same fields, prefixes and env; `tests/test_cli_auth_*.py` and the Kiro and OpenAI
    credential tests pass.

Host and History

- MUST show `global.workspace_root`, `mounts` and `orchestrator.profiles` read-only and
  say they are edited in `config.yaml` on the host.
  - AC: with a profile and two mounts in the file, the Host page lists them and names
    the file path; it has no form.
- MUST list `config_history` entries: when, who, which document, what changed.
  - AC: with the `tests/test_config_api.py`-style fixture (imported `turn_cost_limit:
    12.5`), after an admin saves 20, the first row reads the admin's username, `Core`,
    `agent.turn_cost_limit: 12.5 → 20.0`; the import row reads "Imported from
    config.yaml"; an import without a file reads "Started with the default settings".

Docs and checks

- MUST update `docs/web-ui.md` (Settings pages, `field` `groups`) and `docs/config.md`
  (Settings tabs as the way to change keys; Kiro and OpenAI as providers), plus the docs
  that name the `kiro`/`openai` plugins.
  - AC: `rg -n 'plugins/(kiro|openai)' docs README.md CONTRIBUTING.md` finds nothing;
    `docs/config.md` names each tab and its keys.
- MUST keep `scripts/dev test`, `scripts/dev ruff check .` and `ruff format --check .`
  passing, under `VIEWER_CSP` (no inline script or style).
  - AC: the commands pass; `test_shell_templates_have_no_inline_styles_or_scripts`
    covers `templates/settings/`.

Out of scope: Plugins tab content and plugin pages (#83), removing `/auth`, editing host
keys, history paging, credential changes in History (they aren't in `config_history`),
changing Bedrock's every-field rule.

## Design

### Overview

One new page module, `settings_web.py`, renders `templates/settings/settings.html` for
every tab from the assembled config, the stored `core` document, credential hints and
the catalogue. Editable tabs are one `edit_form` each inside a `swap_region`; their POST
parses the tab's fields (D4), overlays them on the stored `core` value (D5) and calls
`config_store.save_document`. Providers adds credential writes through `AuthService`
and an on-load status fragment backed by `provider_checks.py`.

### Code structure

- `orchestrator/src/archie_orchestrator/settings_web.py` (new): tab table, field specs
  per tab (`path`, `label`, `kind`, input type, hint), context builders, handlers
  `settings_root`, `tab_page`, `tab_save`, `provider_status`, `provider_remove`. Handlers
  follow `design_web.py` (`forms.save_response`) and `config_api.py` (`asyncio.to_thread`
  around `config_store`, `access.require_admin`, user id and name for the save).
- `orchestrator/src/archie_orchestrator/provider_checks.py` (new): `CheckResult`,
  `check_bedrock`, `check_kiro`, `check_openai`, `CHECKS`. Kiro's docker call follows
  `kiro_titles.py` (`IMAGE_TAG`, key via env, `--pull never`).
- `orchestrator/src/archie_orchestrator/forms.py`: `form_value(form, fields)`.
- `orchestrator/src/archie_orchestrator/config_store.py`: `read_history(db, limit)` and
  `HistoryEntry`; a helper `core_defaults()` (`msgspec.to_builtins(CoreConfig())`) for D5.
- `orchestrator/src/archie_orchestrator/pages.py`: routes and docstring list.
- Templates (new): `templates/settings/settings.html` (shell, tabs, General, Agents,
  Providers, Plugins, Host, History blocks), `templates/settings/_fields.html` (settings
  row macro, member values), `templates/settings/_provider_status.html`.
- `templates/ui/base.html` (nav), `templates/ui/components.html` (`field(groups=)`).
- `static/settings/settings.css` (new).
- `shared/src/archie_shared/credentials/providers.py`, `credentials/models.py` (D15);
  `shared/src/archie_shared/schemas.py` (`_SETTINGS_PAGES`: `kiro` → Agents).
- Delete `plugins/kiro/`, `plugins/openai/`.
- Tests (new): `tests/test_web_settings.py`, `tests/test_provider_checks.py`; updated:
  `tests/test_web_design.py` (inline-style test covers `settings/`, `field(groups=)`),
  `tests/test_providers.py`, `tests/test_config_store.py` (`read_history`, stray page),
  any test listing plugin ids.

### Data flow

- **Save (General/Agents):** POST → `require_admin` → form → `form_value` → overlay on
  stored `core` → `validate_document` (errors → 422 with submitted values) → prune
  defaults (D5) → `save_document(revision=form revision)` (conflict → 409) →
  `save_response` (303 / 200 with stored values).
- **Save (Providers):** as above for `global.region`, plus per provider: changed? →
  merge with the decrypted stored row → every field present? (else error on
  `credentials.<p>.<field>`). Any error → 422, nothing written. Else save `core` (if
  changed), then `replace_static` per changed provider.
- **Status:** page renders → htmx GETs `/settings/providers/<p>/status` per stored
  provider → typed credential (locked → Unavailable) → `CHECKS[p]` → fragment.

### Error handling

- Check failures (refused, timeout, network, docker or image missing) become Expired with
  a one-line reason; an unexpected exception is logged and shown as "The check failed
  unexpectedly." Reasons never include credential values.
- `sqlite3.Error` reading or saving config → the app's existing unhandled-error answer
  (JSON 500, `app.py`); no HTML 500 page is added for this rare case.
- A credential write failing after the `core` save → summary error "The credential
  wasn't saved: …"; the region change stays saved (Risks).

### Non-functional

- Security: every POST is admin-only (`require_admin` before reading the body) and passes
  the access middleware's Origin check; secrets are never rendered (only hints); a typed
  secret survives a 422 only through `hx-preserve`. Check reasons are built from status
  codes and exception types, not response bodies that might echo a key.
- The status endpoint is single-flight per provider (D13): however many loads arrive, at
  most one check per provider runs at a time, so at most one Kiro container.

## Milestones

### [x] M1 — Settings shell and the General tab, saved end to end

- **Approach:** `settings_web.py` with the tab table and General's two fields;
  `forms.form_value`; D5 pruning (`config_store.core_defaults`); routes in `pages.py`;
  nav link; `templates/settings/settings.html` and `_fields.html` (mock's settings rows,
  `ui.edit_form` in `ui.swap_region("settings-main")`, hidden `revision`); member view;
  `settings.css`. The other five tabs render a stub body until their milestone. Follow
  `design_web.py` for the save handler and `tests/test_config_api.py` for the test
  fixtures (`_imported`, `act_as`).
- **Test seam:** HTTP through `AsyncClient(ASGITransport(app))`; `config_source.get()`;
  `forms.form_value` directly.
- **Edge cases:** empty scratch workspace → null stored; `user_session_days=0` → 422;
  stale revision → 409; member POST → 403; `/settings/nope` → 404.
- **Deliverable:** an admin changes General and sees it apply; a member sees it read-only.
- **Verify:** `scripts/dev test tests/test_web_settings.py tests/test_web_forms.py tests/test_web_design.py` passes.
- **Outcome:** `settings_web.py` (tab table, `Field`/`Section` specs, `tab_value` pruning,
  `_place_errors`, page/save/404 handlers, `routes` added to `pages.py`),
  `forms.form_value` and `forms.set_path`, `config_store.core_defaults`, templates
  `settings/{settings,_fields,not_found}.html`, `static/settings/settings.css`, the Settings
  nav link. New `tests/test_web_settings.py` (29 tests); `test_web_design.py` nav lists and
  the inline-style check now cover `settings/`. The web/config rows
  (`tests/test_web_*.py`, sessions API, routes, app, config store and API): 641 passed;
  ruff check and format clean.

### [x] M2 — Agents tab

- **Approach:** Agents' field specs and sections (Backend and models; Agent tiers;
  Kiro: models, effort, credits; Limits; Compaction), model groups (D7), Kiro options
  (D9), `field(groups=)` (D8), `constraint_attrs(CoreConfig, path)` on numbers, effort
  select (`""` → Model default → null); `_SETTINGS_PAGES` `kiro` → Agents.
- **Test seam:** HTTP; macro render through `templates.env` (as `tests/test_web_design.py`).
- **Edge cases:** compaction tokens over the Light model's context → 422 on
  `agent.compaction.tokens`; `kiro.default_model` not in `kiro.models` → 422 on it;
  stored `global.model` not in the catalogue → shown selected with "(not in the
  catalogue)".
- **Deliverable:** every Agents key from the issue saves from the page.
- **Verify:** `scripts/dev test tests/test_web_settings.py tests/test_web_design.py tests/test_config_store.py tests/test_nexus_config.py` passes.
- **Outcome:** `AGENTS` sections in `settings_web.py` (Defaults, Agent tiers, Kiro, Kiro
  credits, Limits, Compaction), `native_model_groups` and the Kiro options, the tier
  grid macro and CSS, `ui.field(groups=)`, `_SETTINGS_PAGES` `kiro` → Agents (the
  stray-key test updated). 13 new tests in `test_web_settings.py` (every Agents key saves;
  five error paths; the D21 off-tab error; members), one in `test_web_design.py`. Verify:
  224 passed; ruff check and format clean.

### [x] M3 — Kiro and OpenAI as core providers

- **Approach:** D15. Search for `plugins/kiro`, `plugins/openai`, `plugins/<id>` comments
  (`tests/test_kiro_harness.py` "Without plugins/kiro …") and plugin-id lists in tests
  and fix each. Update the CONTRIBUTING note that names `openai` and `kiro` plugins.
- **Test seam:** `PROVIDERS`, `CREDENTIAL_TYPES`, `load_manifests()`; the CLI auth tests.
- **Deliverable:** `archie auth login kiro` works with no `plugins/kiro`.
- **Verify:** `scripts/dev test tests/test_providers.py tests/test_plugin_*.py tests/test_credential*.py tests/test_cli_auth_*.py tests/test_openai_api.py tests/test_kiro_titles.py`, then `scripts/dev test` (a `shared/` change), pass.
- **Outcome:** `CORE_PROVIDERS` and the `kiro`/`openai` `StaticProvider`s in
  `providers.py`; `KiroCredential`/`OpenaiCredential` in `credentials/models.py`;
  `plugins/kiro` and `plugins/openai` deleted (their READMEs' content goes to the docs in
  M7). `test_providers.py` checks the order (core first) and that the core providers have
  no manifest; the `test_kiro_harness.py` comment and CONTRIBUTING's plugin note updated.
  Verify row: 469 passed before the test updates (2 registry asserts expected the old
  shape); full suite after: 7119 passed; ruff check and format clean.

### [x] M4 — Providers tab: credentials, region and Remove

- **Approach:** D10, D11, D1. Fields from `PROVIDERS[p].fields` and
  `is_secret_field`, labels from a small table in `settings_web.py` ("Access key ID",
  "Secret access key", "Session token", "API key"); hints from
  `CredentialStore.hints()` (through `request.app.state.auth_service.credentials`);
  `global.region` under Bedrock; summaries from the mock. Static "Disabled" status for
  providers without a row; stored ones show a "Checking…" placeholder (the endpoint
  comes in M5). Remove dialog inside the swap region, as `design.html`'s reset dialog.
  Follow `tests/test_orchestrator_credentials.py` for credential fixtures.
- **Test seam:** HTTP; `credential_fakes.seed_credential` / `credential_store().get`.
- **Edge cases:** only a secret typed → merged; nothing typed → credentials untouched;
  new provider with a missing field → 422; region invalid and a credential typed → 422,
  credential not written; store locked with a typed secret → 422 summary error.
- **Deliverable:** an admin sets, replaces and removes provider credentials.
- **Verify:** `scripts/dev test tests/test_web_settings.py tests/test_orchestrator_credentials.py tests/test_web_auth_status.py` passes.
- **Outcome:** `PROVIDER_INFO`, `REGION`, `credential_changes` (merge typed fields over the
  decrypted row; every field required), `_provider_views`, the Providers branch of the
  save (validate core and credentials, then save core, then `replace_static` each),
  `provider_remove` and its route; `providers`/`remove_dialogs` macros; status-line and
  link-button CSS. Found: the access middleware already sends an admin to `/admin/key`
  while no key is loaded, so the locked paths (summary error, Remove 503) only guard a
  key unloaded mid-request; they are tested at `credential_changes` and with a patched
  `delete`. 14 new tests. Verify (plus `test_web_design.py`): 170 passed; ruff clean.

### [x] M5 — Provider status checks

- **Approach:** `provider_checks.py` (D13), status endpoint and fragment (D12),
  `hx-get`/`hx-trigger="load"` cells.
- **Test seam:** each check with its client stubbed (boto3 client factory, httpx
  `MockTransport`, `subprocess.run`); the endpoint with `CHECKS` monkeypatched.
- **Edge cases:** timeout; refused key; docker missing; image missing; locked store →
  Unavailable; unknown provider → 404.
- **Deliverable:** the Providers tab shows Enabled, Expired or Disabled.
- **Verify:** `scripts/dev test tests/test_provider_checks.py tests/test_web_settings.py` passes.
- **Outcome:** `provider_checks.py` (`check_bedrock` via `_sts_client`, `check_openai` via
  `HTTP_TRANSPORT`, `check_kiro` via `_run_docker`/`_remove`, `CHECKS`, single-flight
  `run_check`); `settings_web.provider_status` and its route; `_provider_status.html`;
  stored providers' cells carry `hx-get`/`hx-trigger="load"` with their own `hx-target`
  and `hx-select` (the swap region's would otherwise be inherited). New
  `tests/test_provider_checks.py` (16 tests) and 7 endpoint tests. Verify: 82 passed;
  ruff clean.

### [x] M6 — Host and History tabs

- **Approach:** D17, D16 (`config_store.read_history`, leaf diff in `settings_web.py`),
  `ui.table` for profiles and history.
- **Test seam:** HTTP; `read_history` directly.
- **Deliverable:** both tabs show their data read-only.
- **Verify:** `scripts/dev test tests/test_web_settings.py tests/test_config_store.py` passes.
- **Outcome:** `config_store.HistoryEntry`, `read_history`, `HISTORY_LIMIT`;
  `settings_web._host_view`, `history_changes` (leaf diff, `default` for an unset side,
  80-character cut, import wording), `_history_view`; Host, History and Plugins
  placeholder blocks in `settings.html`. 6 new tests. Verify: 133 passed; ruff clean.

### [x] M7 — Docs

- **Approach:** `docs/web-ui.md` (Settings pages, `field` `groups`), `docs/config.md`
  (tabs and their keys; the API section after them; stray-key pages), `docs/plugins.md`,
  `docs/auth-credentials.md`, `docs/kiro.md`, `docs/architecture.md` (routes, modules).
  `docs/config.md`'s stray-key table moves `kiro.*` to Agents; `docs/plugins.md`'s list of
  manifest-only plugins drops `openai`;
  `CONTRIBUTING.md` (test rows for `settings_web.py`, `provider_checks.py`).
- **Test seam:** none (docs only).
- **Deliverable:** docs match the code.
- **Verify:** the docs MUST's `rg` finds nothing; `scripts/dev test tests/test_plugin_layout.py` passes.
- **Outcome:** `docs/web-ui.md` (Settings pages section, `groups`, `form_value`),
  `docs/config.md` (a Settings tab/key table and how saves, Providers, Host and History
  behave; the API section after it; `kiro.*` → Agents), `docs/plugins.md`,
  `docs/auth-credentials.md` (core providers, a Kiro row and paragraph, OpenAI notes from
  the deleted README), `docs/kiro.md` (key on Providers, settings on Agents, key check),
  `docs/architecture.md` (the five `/settings` routes), `README.md`, `CONTRIBUTING.md`
  (row modules and `test_provider_checks.py`). The stray-key error in `schemas.py` no
  longer says the pages don't exist. The `rg` finds nothing; `test_plugin_layout.py`,
  `test_config_store.py`, `test_removed_keys.py`: 138 passed.

## Deviations

- Review: `removed_keys.py` gains `plugins.kiro` and `plugins.openai`. A `config.yaml` not
  yet imported that still configures either (or a 070 `auth.providers.kiro|openai` block)
  had become an import error once the manifests were gone; the import now drops them with
  a note, and `load_nexus_config` names them as removed keys. Extends D15 to the file.
- Review: checks are single-flight per provider and credential, not per provider (D13),
  so a newly saved key gets its own check instead of the old key's result.
- Review: a credential write that fails after the `core` save answers 422 with a notice
  (not 500), so htmx swaps it in and the admin sees what was kept and the new revision.
- M4: the access middleware sends admins to `/admin/key` while no key is loaded, so the
  locked-store paths only guard a key unloaded mid-request (no behaviour change).

## Risks

- The Kiro check assumes `kiro-cli chat --list-models` succeeds with a valid key; only
  the invalid-key failure was observed. If it doesn't, Kiro shows Expired with a valid
  key.
- A credential write that fails after the `core` save leaves the region saved (D11).
- Every Providers tab load starts a Kiro container when a Kiro key is stored, for members
  too (D14); single-flight per credential keeps it to one at a time per key.

## Review

- Plan review pass 1: no ❌; 8 ⚠️ and 9 ℹ️, all accepted and fixed. ⚠️: the member
  AC now checks `data-save-form`/`save-bar`/`/settings` actions (the old string couldn't
  fail); Agents paths listed in the AC and D3's reason restated; the History AC uses the
  imported 12.5 → 20 (50 is the default, which reads `default`); the Kiro check names its
  container and removes it after a timeout (D13); a locked Remove answers 503 (D11);
  off-tab error paths shown as `<Tab> › <Label>` (D21); checks are single-flight per
  provider (D13, Non-functional); the 500 case uses the app's JSON handler. ℹ️: "just
  imported" in the D5 AC; Kiro check in `to_thread`; D2's reason; a settings 404
  template; the empty-import History wording (D16); the docs table and `plugins.md`
  list in M7; the `test_kiro_harness.py` comment in M3; "Checking…" in D12; M7 seam.

- Code review round 1: `general` and `risk` in parallel (`risk` ran: the change handles
  credentials, makes outbound calls, spawns docker and adds admin POST routes). No ❌.
  Fixed: ⚠️ both: a check of an old credential was joined by a newly saved one (keyed on
  a credential digest now, with a test); ⚠️ risk: the import rejected
  `plugins.kiro|openai` in a not-yet-imported file (now removed keys, 3 tests); ⚠️
  general: untested paths (unreadable credential status, decrypt fallback in
  `credential_changes`, write failure after the core save; 3 tests); ℹ️ the write failure
  answered 500, which htmx doesn't swap (now 422); ℹ️ the Remove test asserts the
  Disabled badge; ℹ️ Remove goes through `AuthService.delete`. ❓ members triggering
  checks: intended (D14), bounded by single-flight. No second round (no ❌). After the
  fixes: full suite 7172 passed; ruff check and format clean.
- Browser walkthrough (preview harness, stubbed checks, headless Chromium 1280×1000):
  Agents renders as the mock; a server-only error (`agent.compaction.tokens` 2,000,000)
  swapped a 422 with the summary focused and "Unsaved changes"; a valid save showed
  "✓ Saved" and revision 2; Providers showed Expired with the reason, Enabled and
  Disabled; the Remove dialog opened centred and confirming swapped Kiro to Disabled;
  History listed the save and the import; the member view had no forms or inputs. Found
  and fixed: each status cell's request inherited the form's `hx-disabled-elt` (a console
  error); the cell sets `hx-disabled-elt="this"` now (test updated). No CSP errors.
- Spec check: every MUST traces to code and a passing test (milestone Outcomes and the
  tests named there); the removed-key entries trace to the core-providers MUST (logged as a
  deviation).

- Merge risk: Medium: the Providers tab writes credentials and every Settings save
  rewrites the `core` document sessions read, so a bug could break model access; saves
  validate everything before writing, use revisions, reach admins only, and History shows
  each change.

## Outcome

Delivered #102's Settings shell and the General, Agents, Providers, Host and History tabs
(Plugins is a placeholder for #83), Kiro and OpenAI as core providers, on-load provider
checks, and the docs. Evidence: full suite 7172 passed; ruff check and format clean;
`node --check ui.js`; the browser walkthrough above. Not verified: the real checks
against live AWS, OpenAI and Kiro (stubbed everywhere; the Kiro `--list-models` call was
only seen failing on an invalid key); screen-reader behaviour of the tier grid.

PR: https://github.com/simon-downes/archie-nexus/pull/107

## Follow-ups

- #83: plugin pages on the Plugins tab, removing `/auth` and the Credentials nav link.
- Bedrock still requires a session token (every-field rule), so long-term IAM keys can't
  be used without one; the mock marked it optional.
