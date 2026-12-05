# 116 — Web UI foundations

Status: done
Branch: build-it/116-web-ui-foundations (base: main @ cf6a2c2)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/116-web-ui-foundations

## Objective

The orchestrator's web pages have two shells, two token systems, heavy monospace, mixed
casing and misaligned controls (GitHub #81). This build lays the foundations every page
will move onto (GitHub #82): design tokens, our CSS layered over the full nimble.css, one
base template, the component macros, a living style guide at `/design`, and written
conventions. No existing page changes.

## Context

The user wants to "design with purpose and nail the foundations before rolling out
updates to the pages", keep nimble.css (the full build, not `nimble-core`) and no
framework. Later sub-issues move each area onto the system: plugin configuration
replacing Credentials (#83), session logs with TUI-style tool rows (#84), Insights (#85),
Brain (#86), Running and login (#87), then retiring `base.html` and `style.css` (#88).

Findings from running the pages against real data (December 2026):

- `templates/base.html` + `static/style.css` (Running, Credentials) have no dark mode and
  a different header; `templates/viewer/base.html` + nimble + `static/viewer/viewer.css`
  serve Logs, Insights and Brain; `templates/login/base.html` serves the login pages.
- The Insights filter select draws its chevron under the value and moves it when opened.
  Cause, reproduced with nimble alone: nimble's `label > select { display: block }`
  combined with its `appearance: base-select`. Bare selects and `<label for>` selects are
  fine. The nimble rule is `:where(label:not(:has([type=checkbox],[type=radio]))) > :where(input,select,textarea) { display: block }`, so it also blocks inputs and textareas wrapped in a label. `display: flex` on the select fixes it (checked in the browser).
- In dark mode nimble's select chevron is near-black on the dark surface.
- Pages serve under `VIEWER_CSP` (`web.py`): `style-src 'self'` and `script-src 'self'`,
  so no inline styles or scripts.
- nimble 0.24.1 ships its rules in `nimble.reset`, `nimble.base` and `nimble.utilities`
  layers, exposes `--nc-*` custom properties, and provides `.secondary`, `.outline`,
  `.nc-button`, `.nc-join`, `role="switch"` checkboxes, `<dialog>` styling,
  `.visually-hidden`, and `[data-theme=light|dark]` to force a colour scheme. Inside a
  `form`, nimble gives every control after the first `margin-block-start: var(--nc-spacing)`.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (6,785 passed; ruff clean)
- Browser checks: `agent-browser` against a preview server, `/tmp/116-preview/serve.py` (outside the repo), run with `scripts/dev run python /tmp/116-preview/serve.py` from the worktree. It imports `archie_orchestrator.app:app` from the worktree, patches `access.resolve_user`, `host_allowed` and `origin_allowed` as `tests/conftest.py` `_login_bypass` does, sets `ARCHIE_HOME_DIR` to a scratch home under `/tmp/116-preview/home`, injects `tests.session_fakes.FakeRuntime`, blocks title calls, and serves uvicorn on `127.0.0.1:8765`; `/design` is `http://127.0.0.1:8765/design`.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | UI typeface | nimble's `system-ui, sans-serif` stack; nimble's mono stack only for code, commands, paths and IDs | vendored Inter; another vendored font | No asset or licence to add, native on each OS; the fix comes from scale, weight and less mono | user Q1 |
| D2 | nimble build | the full `nimble.min.css` already vendored, unchanged | `nimble-core`; a fork of its Sass | User's call: full nimble unless a strong reason; the select bug is our markup plus one nimble rule, fixed in our layer | user (issue #81) |
| D3 | How our CSS sits over nimble | one new stylesheet `static/ui/ui.css` whose rules all live in cascade layers `archie.tokens`, `archie.base`, `archie.components`, declared after nimble's; page CSS later goes in `archie.pages` | unlayered overrides with `.viewer` prefixes (today's pattern); several stylesheets | Layer order, not specificity, decides who wins; one file keeps the no-build stack to one extra request | self |
| D4 | Token naming | `--ui-*` custom properties defined from nimble's `--nc-*` where nimble has one (text, border, surfaces, primary, fonts) | redefine colours from scratch; reuse `--v-*` | Keeps nimble's light/dark derivation; `--v-*` belongs to `viewer.css`, which #88 retires | self |
| D5 | Where the new templates live | `templates/ui/base.html` (shell), `templates/ui/minimal.html` (brand and version only, for login pages, like `templates/login/base.html`), `templates/ui/components.html` (macros, imported `as ui`), `templates/ui/design.html` | replacing `base.html` / `viewer/base.html` now | No existing page changes in this issue; old bases are retired in #88 | self |
| D6 | Which parts are macros | macros for parts with repeated structure or ARIA wiring (button, page header, sub-nav, breadcrumbs, table with `caller(row)`, badge, tag, notice, empty state, stat tile, field, filter bar, dialog). Shapes: table `columns` is a list of `{"label": str, "num": bool}` dicts (`num` optional); select `options` is a list of `(value, label)` pairs; sub-nav and breadcrumb items are `(label, href)` pairs (breadcrumb `href` may be `None` for the current page); `tone` is one of `neutral`, `info`, `ok`, `warn`, `err`. Buttons reuse nimble's classes (`.secondary`, `.outline`, `.nc-button` for links) and add only `.danger`. `stat(label, value, hint=None)`. `filter_bar(action="", reset_href="?")` is a GET form whose `caller` holds the fields, followed by Apply and a Reset link. `dialog(id, title, description=None, action=None, submit_label="Save")`: with `action`, one POST `<form>` wraps body and footer and Cancel is `formmethod="dialog" formnovalidate`; without it, the footer is a `<form method="dialog">` with Close; plain classes for layout helpers (`.stack`, `.cluster`, `.num`, `.mono`, `.muted`) | macros for everything; CSS classes only | Macros carry the markup contract (labels, `aria-describedby`, `aria-current`); a macro for a one-class helper adds nothing | self |
| D7 | Brand and nav | brand "Archie" with no section suffix; nav Running `/`, Logs `/sessions`, Insights `/insights`, Brain `/brain`, Credentials `/auth`; a child template sets `active_nav` to `running`, `logs`, `insights`, `brain` or `credentials` and the shell marks that link `aria-current="page"`; log out is a neutral outline button (`secondary outline`) | per-section brand suffix (today); primary-blue log out | The suffix was wrong on Insights; log out is not the page's main action | self |
| D8 | Showing both colour schemes on `/design` | `?scheme=light|dark` sets nimble's own `data-theme` attribute on `<html>`; links switch it; any other value means system | our own scheme classes; client-side toggle; light and dark side by side | nimble already maps `data-theme` to `color-scheme`, and its tokens are `light-dark()` values, so everything switches; CSP forbids inline styles; server-side keeps it testable and JS-free | self |
| D9 | Who can open `/design` | any logged-in user (the access middleware's default); not in the primary nav | admin only; public | Shows sample data only; like `/insights` | self |
| D10 | Dialog open and close | native `<dialog>` opened by a button with `data-dialog-open="<id>"` through a small deferred `static/ui/ui.js`; cancel is a `form method="dialog"` button; Esc closes natively | HTML invoker commands (`commandfor`) only; htmx-loaded modal | Invoker support isn't universal yet; CSP allows same-origin scripts; a few lines of JS works everywhere | self |
| D11 | Secret field | write-only: shows a "Set"/"Not set" badge and an empty password input; when set, the hint says an empty value keeps the current one | a Replace button that reveals the input via JS | Matches today's "leave empty to keep" OAuth secret rule; no JS needed | self |
| D12 | Select layout fix | rule in `archie.base`: a `select` inside a `label` uses `display: flex` (inside `@supports (appearance: base-select)`); convention is `<label for>` + sibling control; dark-mode chevron redrawn as a `currentColor` mask | changing nimble; dropping base-select | Reproduced the bug with nimble alone; `display: flex` fixed it in the browser | self |
| D13 | Control sizing | one height for inputs, selects and buttons: nimble's input formula `calc(1.5em + 2 × var(--nc-control-padding-block, .5em) + 2px)` (42px at 1rem with the default padding), which nimble also applies to `<button>` and `.nc-button`; a `.compact` container sets `--nc-control-padding-block: 0.375em` and sets `font-size: 0.875rem` on the controls themselves (`.compact :where(input, select, textarea, button, .nc-button)`), since nimble fixes control font size at 1rem; that is about 33px; convention: buttons are `<button>`, not `<input type=submit>`, which nimble's min-height skips | per-component heights | nimble derives input and button heights from the same variable, so one knob aligns them | self |
| D14 | Unknown values | a `dash` Jinja filter: `None` or `""` renders `—`; `0` stays `0` | blank cells; showing `0` | Kiro sessions show `0` tokens today when the backend reports none | self |
| D15 | Conventions doc | new `docs/web-ui.md`, linked from `docs/architecture.md` | README section; comments in `ui.css` | Docs hold system contracts here; the style guide shows, the doc explains rules | self |

## Requirements

- MUST serve `GET /design` to logged-in users as HTML under `VIEWER_CSP`, rendered with `templates/ui/base.html`.
  - AC: response 200, `text/html`, `Content-Security-Policy` equals `VIEWER_CSP`; the body links `/static/vendor/nimble.min.css` then `/static/ui/ui.css`.
  - AC: the new templates contain no `style=` attribute and no `<script>` without `src` (test reads `templates/ui/*.html`).
  - AC: in a test marked `@pytest.mark.real_auth` (as in `tests/test_agent_gateway.py`), `GET /design` with no login gets the same redirect as `GET /insights`.
- MUST render the shell: brand "Archie", the five nav links in order, the username and a log-out form posting to `/logout` when a user is present, and the version.
  - AC: `/design` has those links in order and none has `aria-current`; a test render of a child template with `active_nav="insights"` marks only the Insights link `aria-current="page"`.
  - AC: `/design` shows the username, `v<version>` and a `form` posting to `/logout` whose button has class `secondary`; a test render with `user=None` has no log-out form.
- MUST provide `templates/ui/minimal.html`: brand and version, no nav, no user form.
  - AC: a test render has the brand and version, no `<nav>` and no log-out form.
- MUST layer every rule in `static/ui/ui.css` under `archie.tokens`, `archie.base` or `archie.components`, with the layer order declared before any rule.
  - AC: the file's first statement is `@layer archie.tokens, archie.base, archie.components, archie.pages;`, and no rule sits outside an `@layer` block (the test strips comments and scans brace depth: every depth-0 statement is an `@layer`).
  - AC: the file contains no `text-transform: uppercase`.
- MUST define the tokens: five text sizes (0.75, 0.875, 1, 1.25, 1.5rem), the 4px-based space scale `--ui-space-1`…`--ui-space-8`, radius, muted text, and ok/warn/err/info tones for light and dark mode.
  - AC: the test finds each named token in `ui.css`; `/design` has sections `f-type`, `f-colour` and `f-spacing` showing the type scale, tone swatches and spacing.
- MUST provide the macros in D6, each shown on `/design` in its own section (`id="c-<name>"`).
  - AC: `/design` has a section for each: button, page-header, subnav, crumbs, table, badge, tag, notice, empty, stat, field, filter-bar, dialog.
- MUST give the field macro accessible markup: a `<label for>` matching the control id, hint and error linked by `aria-describedby`, `aria-invalid` with an error, and the types text, password, date, number, select, textarea, toggle (`role="switch"` checkbox) and secret (D11).
  - AC: macro render tests check the id/for pair, the `aria-describedby` ids, `aria-invalid="true"` with an error, the selected option, `role="switch"`, and that a secret field never renders a `value` attribute.
- MUST make the dialog macro a native `<dialog>` with `aria-labelledby` pointing at its title, opened by `data-dialog-open` buttons through `static/ui/ui.js`, closable by a cancel button and Esc.
  - AC: render test checks the `<dialog id>`, `aria-labelledby`, a form-wrapped dialog whose Cancel has `formmethod="dialog"` and `formnovalidate`, and a plain dialog whose Close sits in a `method="dialog"` form; `/design` loads `/static/ui/ui.js`; browser check: the button opens it and Esc and Cancel close it.
- MUST give controls in one row one height: text, date, select and button in the default size and in `.compact`.
  - AC: browser check on `/design`: the heights of the filter-bar controls are equal (measured with `getBoundingClientRect`), and the select chevron sits right of the value when closed and open, in light and dark mode; in the dark screenshot the chevron is visibly light on the dark control.
- MUST switch `/design` between light, dark and system with `?scheme=`.
  - AC: `?scheme=dark` gives `<html data-theme="dark">`, `?scheme=light` gives `data-theme="light"`, and `?scheme=x` and no param give no `data-theme`.
- MUST register the `dash` filter (D14).
  - AC: unit test: `None` and `""` give `—`, `0` gives `0`, `"x"` gives `x`.
- MUST leave existing pages unchanged.
  - AC: the diff touches no template or stylesheet other than the new `templates/ui/` and `static/ui/` files; the existing web tests pass unchanged.
- MUST document the conventions in `docs/web-ui.md` (type, mono rule, casing, spacing, controls, colour tones, unknown values, dialog vs page, the layer rules, how to add a component) and add `/design` to the route table in `docs/architecture.md` and the `pages.py` docstring.
  - AC: the files contain those sections and rows.

Out of scope: moving any existing page onto the shell (#83–#87); deleting `base.html`, `style.css` or the viewer CSS (#88); a user-facing theme switch; the TUI-style tool row component (#84); changing nimble.

## Design

### Overview

A new shell, stylesheet and macro library sit beside the old ones. `/design` is their
only consumer in this build, and it renders every component from the real macros with
sample data. Later issues move pages onto the shell one area at a time.

### Code structure

- `orchestrator/src/archie_orchestrator/static/ui/ui.css` (new): the layer statement, then `@layer archie.tokens { :root { --ui-* } }`, `@layer archie.base { typography, headings, links, code, controls, select fixes, .compact, helpers }`, `@layer archie.components { .topbar, .page-header, .subnav, .crumbs, .data-table, .badge, .tag, .notice, .empty, .stats/.stat, .field, .filter-bar (resets nimble's in-form control margin), dialog, .danger }`.
- `orchestrator/src/archie_orchestrator/static/ui/ui.js` (new): on `DOMContentLoaded`, delegate clicks on `[data-dialog-open]` to `document.getElementById(id).showModal()`.
- `templates/ui/base.html` (new): follows `templates/viewer/base.html` (htmx-config meta, nimble, htmx defer) plus `ui.css` and `ui.js`; blocks `title`, `styles`, `scripts`, `topbar`, `content`; `<html data-theme="{{ scheme }}">` when `scheme` is set.
- `templates/ui/minimal.html` (new): extends `ui/base.html`, overrides `topbar` with the brand and version only.
- `templates/ui/components.html` (new): the D6 macros.
- `templates/ui/design.html` (new): extends `ui/base.html`; a contents list and one `<section id="c-…">` per foundation and component.
- `orchestrator/src/archie_orchestrator/design_web.py` (new): `design_page(request)`; renders through `web._viewer_response` with `user`, `scheme` and sample data.
- `web.py`: register the `dash` filter next to `tokens` and `usd`.
- `pages.py`: add `Route("/design", design_web.design_page, methods=["GET"])` and its docstring line.
- `tests/test_web_design.py` (new): page, shell, CSP, scheme, macro render tests (through `web.templates.env`), `ui.css` structure, `dash`.
- `docs/web-ui.md` (new); `docs/architecture.md`: the `/design` row and a link.

### Non-functional

- Security: `/design` uses `VIEWER_CSP`; `ui.js` is same-origin; no inline styles or scripts in the new templates (the test checks for `style=` and inline `<script>` bodies).

## Milestones

### [x] M1 — Shell, tokens and `/design` page

- **Approach:** add `static/ui/ui.css` with the layer statement, `archie.tokens` and `archie.base` (type, headings, links, code/mono, select fixes from D12, `.compact`, helpers), and the `.topbar` component; `templates/ui/base.html` and `minimal.html`; `design_web.py` and the route; `design.html` with the scheme switch and the Foundations sections (type scale, tones, spacing); register `dash`. Pass `scheme` only when it is `light` or `dark`.
- **Test seam:** `GET /design` through the ASGI app (pattern: `tests/test_web_brain.py` `_get`); template renders through `web.templates.env`; reading `static/ui/ui.css`.
- **Deliverable:** `/design` renders in the new shell with foundations and the scheme switch.
- **Verify:** `scripts/dev test tests/test_web_design.py tests/test_orchestrator_routes.py` passes; the browser shows the shell in light and dark.
- **Outcome:** Added `static/ui/ui.css` (layer statement, tokens, base, tones, `.topbar`), `static/ui/ui.js` (dialog opener, used from M3), `templates/ui/base.html` and `minimal.html`, `design_web.py`, `/design` with the scheme switch and the Foundations sections, the `dash` filter, the route, the `pages.py` docstring line and the architecture row. The style guide's own layout (specimens, swatches, spacing bars) is in a small `static/ui/design.css` in `archie.pages`, so `ui.css` holds only what pages use. `scripts/dev test tests/test_web_design.py tests/test_orchestrator_routes.py`: 55 passed. The real-auth test needs `serve(app)` (a migrated `archie.db`) and the loopback base URL. Browser: `/design?scheme=light` and `?scheme=dark` render the shell, type scale, swatches and spacing in both schemes.

### [x] M2 — Display components

- **Approach:** in `components.html`, add button (`<button>` or `<a class="nc-button">`; variants primary, secondary, outline, danger), page_header (title, description, `caller` for actions), subnav, crumbs, table (`columns` with `num` flags and `caller(row)`), badge (tone), tag (optional count), notice (tone, `caller` optional), empty (title, hint), stat; their CSS in `archie.components`; a `/design` section each, with sample data including a `None` value through `dash`.
- **Test seam:** macro renders through `web.templates.env`; `GET /design`.
- **Deliverable:** `/design` shows every display component.
- **Verify:** `scripts/dev test tests/test_web_design.py` passes; browser screenshots in light and dark.
- **Outcome:** Added the ten display macros to `templates/ui/components.html`, their CSS (plus a neutral `secondary outline` button), and a `/design` section and contents link for each, with sample data including an unknown value through `dash`. `scripts/dev test tests/test_web_design.py`: 36 passed. Browser: buttons, page header, sub-nav, breadcrumbs, table (with the em dash and an empty table), badges, tags, notices, empty state and stats checked in light and dark.

### [x] M3 — Forms, filter bar, dialog and conventions

- **Approach:** add field (types per the requirement; ids from `name` unless given), filter_bar (`caller`, `.compact`, Apply and a Reset link), dialog (`caller` body, footer with Cancel), and `ui.js`; their CSS; `/design` sections, including a dialog holding a form with a secret field; write `docs/web-ui.md` and the architecture rows.
- **Test seam:** macro renders through `web.templates.env`; `GET /design`; browser check for heights, chevrons and dialog.
- **Deliverable:** forms, filter bar and dialog work on `/design`, and the conventions are written down.
- **Verify:** `scripts/dev test tests/test_web_*.py tests/test_orchestrator_routes.py` passes; `scripts/dev ruff check .` and `scripts/dev ruff format --check .` pass; browser: equal control heights, chevron right of the value closed and open in both schemes, dialog opens and closes.
- **Outcome:** Added `field`, `filter_bar` and `dialog` macros and their CSS, `/design` sections for each (a dialog form with a secret field and a plain dialog), and `docs/web-ui.md`. Browser findings fixed on the way: a date input's picker made it 2px taller than its neighbours, so `archie.base` now gives single-line controls a fixed `block-size` from nimble's formula; fields in a grid stretched their controls (`align-content: start`); a `.mono` input shrank with the 0.875em code size (mono controls keep the control size); nimble's pill-shaped search input now matches its neighbours. The dialog's Save comes before Cancel in the markup, so Enter saves; `row-reverse` shows Cancel on the left. The dialog `method` parameter lets the style guide demo close instead of posting. Evidence: `scripts/dev test tests/test_web_*.py tests/test_orchestrator_routes.py`: 339 passed; `scripts/dev ruff check .` and `ruff format --check .` clean. Browser (Chromium, light and dark): filter-bar select, date, search and button all measure 33.5px with equal bottoms; default controls and buttons 42px; the select chevron sits right of the value closed and open, and shows light on the dark control; Configure opens the dialog, Esc and Cancel close it, and Close closes the plain dialog.

## Deviations

- M2: log out uses `secondary outline`, a neutral outline added in `ui.css`, instead of nimble's filled `.secondary`. The filled button was the heaviest thing in the top bar in the M1 screenshots, and nimble's `.outline` alone is primary-blue. The shell test checks the new class.

## Risks

- `appearance: base-select` is Chromium-only today; other browsers get native selects, where the label rule and chevron mask don't apply. The browser checks run on Chromium only.
- Equal heights rest on nimble's shared formula for inputs and buttons; the M3 browser check measures them.
- Visual quality is judged from screenshots, not by the user, until the PR review.

## Review

- Plan review: 1 pass (1 ❌, 4 ⚠️, 7 ℹ️); all agreed and fixed: preview-server recipe for browser checks (Baseline); shell AC for username, version and secondary log-out; Foundations section ids; `real_auth` marker; dark chevron visibility AC; exact ruff commands; brace-depth scan; D13 numbers and the button min-height assumption (Risks); macro data shapes and tones (D6); `minimal.html` shows the version (D5); buttons reuse nimble classes plus `.danger` (D6); the nimble label rule also covers inputs and textareas (Context).
- Plan review pass 2 (2 ❌, 3 ⚠️, 4 ℹ️); all agreed and fixed: nimble already gives buttons the input min-height (D13, Risks corrected); `.compact` sets font size on the controls, not the container (D13); use nimble's `data-theme` instead of new scheme classes (D8, AC, Context); filter bar resets nimble's in-form margin (Code structure, Context); dialog form/Cancel structure (D6, AC); the five `active_nav` keys (D7); `filter_bar` and `stat` shapes (D6); `minimal.html` wording and `.danger` in Code structure; the inline style/script check is now an AC.
- Code review: `general` and `risk` (risk ran because of the new route and query input, the CSP, and the macros later pages will feed secrets and external data through), one round, no ❌. Fixed: `minimal.html` loaded htmx and `ui.js` and lacked the `same-origin` referrer meta that login pages rely on (new `shell_scripts` block, emptied in `minimal.html`; referrer meta in the shell; tests); the fixed `block-size` squashed multi-line selects and wrapping buttons (now single-line inputs and selects only; buttons keep nimble's `min-height`; measured: filter bar still level at 33.5px, a `multiple size=4` select 96px, a wrapping button grows); the dialog's documented "Remove in the body with `formaction`" would take over Enter (new `danger_action`, rendered after Save and Cancel in the footer; docs say no submit buttons in the body); the secret input's `autocomplete="off"` lets browsers fill a saved login password (now `new-password`); `attrs` could give a secret a value or override the id and ARIA wiring (attrs are applied first, `value` dropped for secrets); select values compared without coercion (now as strings); the toggle ignored `value` and `required`; docs said the stale reason for avoiding `<input type=submit>`. Answered the ❓s: login pages stay script-free (above); every page on the shell is served under `VIEWER_CSP`, now a documented rule, including that the CSP is what neutralises `javascript:` hrefs. No rejections.
- Merge risk: Low: the change adds a page, a stylesheet, templates and a Jinja filter that no existing page uses, so the worst case is a broken `/design` page behind login; existing web tests pass unchanged.

## Outcome

Delivered the design system foundations for GitHub #82: `static/ui/ui.css` (cascade layers over the unmodified full nimble.css, tokens, base, components), `static/ui/ui.js` (dialog opener), the `templates/ui/` shell, minimal shell and macros, the `/design` style guide with a light/dark/system switch, the `dash` filter and `docs/web-ui.md`. No existing page changed. Evidence: full suite (`scripts/dev test`) 6,836 passed after the review fixes, `ruff check` and `ruff format --check` clean. Browser checks (headless Chromium, 1440x900): filter-bar controls level at 33.5px, default controls 42px, chevron stays right of the value closed and open and shows in dark mode, dialogs open and close with Esc, Cancel and Close. Not verified: Firefox and Safari (no `base-select`, native selects); real password-manager behaviour with `autocomplete="new-password"`.

PR: https://github.com/simon-downes/archie-nexus/pull/90

## Follow-ups
