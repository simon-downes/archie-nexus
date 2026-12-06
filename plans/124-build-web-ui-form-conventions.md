# 124 — Web UI: form and save conventions for editing pages

Status: planning
Branch: build-it/124-web-ui-form-conventions (base: main @ 8f4327f)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/124-web-ui-form-conventions

## Objective

GitHub #101. Add the shared form behaviour and components that the coming Settings (#102)
and plugin (#83) pages will use, so every editing page saves, reports errors and guards
unsaved changes the same way. Nothing real is configured here: a working example form on
`/design` demonstrates every rule, with and without htmx.

## Context

- Issue #101 lists the scope: land the dialog-centring fix (`a83bae6` on `mock/config-ui`),
  set htmx `responseHandling` (2xx and 422 swap, other 4xx/5xx are errors), the form
  pattern (POST to own URL; 303 or 422 without htmx; re-rendered page + `hx-select` with
  htmx; `hx-preserve` for typed secrets), a sticky save bar with dirty tracking and a
  `beforeunload` prompt in `static/ui/ui.js`, an error summary plus per-field errors
  matched by dotted path, macro changes (`field` error lists, masked-secret placeholder,
  `min`/`max`/`step`; `dialog` `submit_attrs`; new save-bar and error-summary macros), a
  helper turning msgspec `Meta(ge, le)` constraints into input attributes, docs in
  `docs/web-ui.md`, and an example on `/design`. Everything runs under `VIEWER_CSP`.
- Shared context: brain doc `projects/archie/nexus-roadmap/config-in-db.md` (interaction
  rules, validation error contract: errors are `(path, message)` pairs, path is the dotted
  msgspec field path, form field `name`s are those paths, a save is all-or-nothing).
- Reference: the `mock/config-ui` branch (`templates/mock/_fields.html`,
  `templates/mock/plugin.html`, `static/mock/mock.{js,css}`, `mock_config_web.py`). Not
  copied verbatim.
- Codebase: macros in `orchestrator/src/archie_orchestrator/templates/ui/components.html`;
  shell `templates/ui/base.html` (htmx 2.0.11 config in a `<meta name="htmx-config">`);
  `static/ui/ui.css` layers (`archie.components` for macro classes); `static/ui/ui.js`
  (dialog opener only); `/design` is `design_web.py` + `templates/ui/design.html`, routed in
  `pages.py`; render tests in `tests/test_web_design.py`. `web._viewer_response` sets
  `VIEWER_CSP`. The access middleware requires `Origin` on unsafe browser requests and
  answers an unauthenticated htmx request with 401 + `HX-Redirect`.
- Constrained schema fields today: `shared/src/archie_shared/schemas.py`
  (`max_concurrent` 1–10, `percent` 50–95, `tokens >= 64000 | None`, floats `>= 0`).

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none (`.venv-archie` is gitignored)
- Failing before this work: none (`scripts/dev test tests/test_web_*.py` 371 passed; ruff clean)
- Not included: `mock-shots/`, `plans/060-spec-container-aws-profiles.md`,
  `plans/070-build-nexus-plugins.md` (untracked in the main checkout, unrelated)
