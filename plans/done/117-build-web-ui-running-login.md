# 117 — Running and login pages on the new shell

Status: done
Branch: build-it/117-web-ui-running-login (base: main @ 0904d03)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/117-web-ui-running-login

## Objective

Move the Running sessions page (`/`) and every login page onto the design system shell
from #82 (GitHub #87). Running gets the full shell with nav, dark mode and the shared
table, badge and empty-state components. The login pages (log in, setup, setup key,
enrol, device, done, forbidden, and the admin key page) get the minimal shell and the
shared field, notice and button components. Their behaviour doesn't change.

## Context

Part of the web UI redesign (#81). Foundations are merged (#90): `templates/ui/base.html`,
`ui/minimal.html` (brand and version, no scripts, `same-origin` referrer),
`ui/components.html` macros, `static/ui/ui.css`, and the conventions in `docs/web-ui.md`.

- `/` is `web.sessions_page`, rendered with `templates.TemplateResponse` and
  `sessions.html` on the old `base.html`/`style.css`, without a CSP. It auto-refreshes
  every 5 s with `<meta http-equiv="refresh">` and shows uptime and version in the header.
- The login templates extend `templates/login/base.html` (nimble + `viewer.css`) and render
  through `login_web._page` / `_viewer_response` under `VIEWER_CSP` with `no-store`.
  `admin_web` renders `login/setup_key.html` through the same helper, for the setup flow
  and for logged-in admins at `/admin/key`. `access.forbidden` renders `login/forbidden.html`.
- Tests that pin markup: `tests/test_web_console.py` (`<td>myproject</td>`, `<td>blocked</td>`,
  header text "Archie Orchestrator", `/static/style.css`, the column headers), `test_login_web.py`
  (`name="x" value="y"` hidden inputs, `Key: <code>…</code>`, no `<script` on setup, the
  referrer meta), `test_admin_key.py` (no `<script` on `/admin/key`, which is logged in).
- `static/style.css` and `base.html` stay until #88; Credentials (`/auth`) still uses them.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (web, login, admin key, access and logout rows: 553 passed; ruff clean; main's CI ran the full suite green at 0904d03)
- Browser checks: `agent-browser` against `/tmp/preview-tools/serve.py` (outside the repo; patches login like `tests/conftest.py` `_login_bypass`, `FakeRuntime`, copied sessions and brain in `/tmp/preview-tools/home`), started from the worktree with `PREVIEW_REPO=<worktree> PREVIEW_HOME=/tmp/preview-tools/home scripts/dev run python /tmp/preview-tools/serve.py`, port 8765. Login pages are reachable directly (`/login`, `/setup`, `/device`).
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Shell for login-family pages | every `login/*.html` page extends `ui/minimal.html`, including forbidden and `/admin/key` for logged-in users | full shell when a user is present | Those pages can show secrets (the credentials key, the TOTP key) and `test_admin_key.py` pins "no scripts" on `/admin/key`; minimal has no scripts. Forbidden and key pages link back to Running instead of showing the nav | self |
| D2 | Running page rendering | `sessions_page` renders `sessions.html` through `_viewer_response` (adds `VIEWER_CSP`), extending `ui/base.html` with `active_nav = "running"` | keep `TemplateResponse` without CSP | Every page on the shell is served under the CSP (`docs/web-ui.md`); a meta refresh is allowed by it | self |
| D3 | Status display | a badge with a label and tone from `web.STATUS_TONES`, computed in `sessions_page`: starting "Starting", idle "Idle", stopping "Stopping", stopped "Stopped", exited "Exited" (all neutral); working "Working" (info); blocked "Waiting for input" (warn); error "Error", failed "Failed" (err) | raw status text; mapping in the template | The tone mapping will be reused by the session log pages (#84); Python keeps it testable | self |
| D4 | Running page content | page header "Running sessions" with description "Sessions that haven't ended, from every user. Updates every 5 seconds." and the uptime as muted metadata; with the uptime at the end of the description ("…; the orchestrator has been up 2h 15m."); columns Session (mono ID, a link to `/sessions/<id>` only when `session_log_path` finds the log, plain text otherwise, since the viewer 404s before a starting session writes its log), Name (em dash when unset), Workspace, Status, Last activity (a date, so not `.num`); empty state "No running sessions" with hint "Start one with archie start <workspace>."; page title "Running sessions" (the shell appends " — Archie") | today's columns without links; always linking | The log viewer follows a live session, so the ID link is the natural next step; empty name shows the em-dash convention | self |
| D5 | Login page layout | a `.narrow` helper in `ui.css` `archie.base` (`max-inline-size: 28rem`) holding the page's `h1`, text and form; errors as `ui.notice(error, "err", role="alert")` rendered by each page that receives one (`login.html`, `setup.html`, `enrol.html`, `setup_key.html` and `device.html`, from `login_web.py` and `admin_web.py`), plus `setup_key.html`'s `removal_error`; inputs through `ui.field` with their current ids passed as `id=` (`username`, `password`, `password2`, `code`, `key`) and every other attribute in `attrs` (autocomplete, autocapitalize, spellcheck, pattern, minlength, maxlength, inputmode, placeholder); hidden inputs stay plain HTML; titles keep today's text without the suffix, and the brand subtitles go | a login-only stylesheet | Several pages share the narrow form layout; the field macro already carries the ARIA wiring | self |
| D6 | Device approval buttons | Approve primary, Deny `secondary outline` | two primary buttons (today) | One primary action per view (`docs/web-ui.md`) | self |

## Requirements

- MUST render `/` on `ui/base.html` under `VIEWER_CSP`, with the Running nav link marked current, the page header and uptime, and the 5 s meta refresh.
  - AC: `GET /` has `Content-Security-Policy` equal to `VIEWER_CSP`, `<a href="/" aria-current="page">Running</a>`, `/static/ui/ui.css`, `http-equiv="refresh" content="5"`, the uptime, and no `/static/style.css`.
- MUST list each running session with its ID linking to `/sessions/<id>`, name (em dash when unset), workspace, status badge (D3) and last activity; ended sessions stay hidden; no sessions shows the empty state.
  - AC: `test_web_console.py` checks updated to the new cells: the link (and plain text when there is no log), `—` for an unset name, `<span class="badge tone-warn">Waiting for input</span>` for `blocked`, `tone-neutral` "Starting" for `starting`, the five column headers, and the empty state text. Assertions to rewrite: the `<td>([^<]*)</td>` and `<th>([^<]*)</th>` parsers (cells now carry attributes and links), `<td>myproject</td>`, `<td>blocked</td>`, `<td>starting</td>`, the uptime regex (now `the orchestrator has been up (\d+h )?\d+m\.`), and `test_page_includes_base_template_structure` (now the new shell: `/static/ui/ui.css`, the brand, no `/static/style.css`). `"/ui/" not in resp.text` becomes a check for no `href="/ui/` link, since `/static/ui/` is now linked. The `/static/style.css` token tests stay until #88.
  - AC: unit test: every `SessionRecordStatus` value has a `STATUS_TONES` entry.
- MUST move every `login/*.html` page onto `ui/minimal.html` with the shared components, keeping each form's fields, names, values, actions and attributes.
  - AC: `test_login_web.py`, `test_admin_key.py`, `test_access.py` and `test_logout.py` pass unchanged (hidden inputs, `Key: <code>`, no `<script`, referrer meta).
  - AC: new test: each login page (login, setup, setup with invalid token, setup key, enrol, device form, device approve, done, forbidden) links `/static/ui/ui.css`, not `/static/viewer/viewer.css`, and has no `<nav`.
  - AC: an error renders as a `notice tone-err` with `role="alert"` (test on a failed login).
- MUST delete `templates/login/base.html` once nothing extends it.
  - AC: the file is gone; `rg 'login/base.html' orchestrator` finds nothing.

Out of scope: Credentials (#92), the log viewer (#84), Insights (#85), Brain (#86), deleting `base.html`/`style.css` (#88), any change to login behaviour.

## Design

### Overview

Template moves plus one small Python change: `sessions_page` renders through
`_viewer_response` and adds a status label and tone per row.

### Code structure

- `web.py`: `STATUS_TONES: dict[str, tuple[str, str]]` (status → label, tone); `sessions_page` passes `label`, `tone` and `user`, renders via `_viewer_response`.
- `templates/sessions.html`: extends `ui/base.html`; its meta refresh goes in a new `head` block.
- `templates/ui/base.html`: add `{% block head %}{% endblock %}` inside `<head>`, before the stylesheets (`styles` is for stylesheets and `scripts` for scripts, so a meta tag gets its own block).
- `admin_web.py`: no change; it renders `login/setup_key.html` through `login_web._page`.
- `templates/login/*.html`: extend `ui/minimal.html`; `.narrow` wrapper; `ui.field`, `ui.notice`, `ui.button`.
- `access.forbidden`: no change needed (minimal shell takes no user).
- `static/ui/ui.css`: `.narrow` in `archie.base`.
- `tests/test_web_console.py`: update the markup assertions; `tests/test_web_login_pages.py` (new): the shell checks across login pages; `tests/test_web_design.py`: the no-inline-styles-or-scripts test also covers `sessions.html` and `login/*.html`.
- `docs/web-ui.md`: mention `.narrow` with the helpers.

## Milestones

### [x] M1 — Running page on the shell

- **Approach:** add the `head` block to `ui/base.html`; `STATUS_TONES` and the new context in `sessions_page`; rewrite `sessions.html` with `ui.page_header`, `ui.table`, `ui.badge`, `ui.empty`; update `test_web_console.py`.
- **Test seam:** `GET /` through the ASGI app with `tests.session_fakes.serve` (pattern in `tests/test_web_console.py`).
- **Deliverable:** `/` shows running sessions on the new shell.
- **Verify:** `scripts/dev test tests/test_web_console.py tests/test_web_design.py` passes; browser (`agent-browser set media dark` for dark mode): `/` shows the empty state, and with `PREVIEW_FAKE_RUNNING=1` (the preview script then patches `SessionTracker.list` to return sample records of several statuses) the table, with readable badges in both schemes and no CSP errors in the console.
- **Outcome:** `sessions_page` renders `sessions.html` on `ui/base.html` through `_viewer_response` with `STATUS_TONES` badges and a log link only when the log exists; `ui/base.html` gained a `head` block; `test_web_console.py`'s page tests were rewritten for the new markup (the `style.css` token tests stay). `scripts/dev test tests/test_web_console.py tests/test_web_design.py`: 68 passed. Browser (preview with `PREVIEW_FAKE_RUNNING=1`, light and dark): table with links, the em dash for unset names and activity, readable badges for working, waiting, idle, error and starting; no CSP errors. Small change after the screenshots: the uptime sits in the page description instead of a separate line, which left a gap.

### [x] M2 — Login pages on the minimal shell

- **Approach:** add `.narrow`; rewrite each `login/*.html` on `ui/minimal.html` with the components, keeping every field attribute; delete `login/base.html`; add `tests/test_web_login_pages.py`; note `.narrow` in `docs/web-ui.md`.
- **Test seam:** the login routes through the ASGI app (patterns in `tests/test_login_web.py`, `tests/test_admin_key.py`).
- **Deliverable:** every login-family page uses the minimal shell and shared components.
- **Verify:** `scripts/dev test tests/test_login_web.py tests/test_admin_key.py tests/test_access.py tests/test_logout.py tests/test_web_login_pages.py` passes; browser (`set media dark` for dark mode): `/login` after a failed attempt shows the error notice, and `/setup?token=x` and `/device` show a narrow, readable form in both schemes with no CSP errors.
- **Outcome:** All seven `login/*.html` pages extend `ui/minimal.html` inside `.narrow`, with `ui.field` (ids kept), `ui.notice` errors, `ui.button`, and the Deny button as `secondary outline`; `login/base.html` is deleted. Added `.narrow` and `.facts` to `ui.css`. The field macro now emits `id` and `name` first and drops reserved keys from `attrs`, instead of copying `attrs` and overwriting. New `tests/test_web_login_pages.py` renders every page and state; `test_web_design.py`'s no-inline test covers the moved templates. `scripts/dev test tests/test_login_web.py tests/test_admin_key.py tests/test_access.py tests/test_logout.py tests/test_device_flow.py tests/test_web_design.py tests/test_web_login_pages.py`: all pass. Browser (light and dark): `/setup?token=x`, `/device` and `/device?code=ABCD-EFGH`, which showed the invalid-code error as a notice. `/login` redirects to setup on the preview (no admin), so the login form was checked by render test only.

## Deviations

- M1: the uptime moved from its own line under the header into the page description, after the screenshots showed the separate line left a gap; D4 and the AC are updated.

- M2: `tests/test_device_flow.py` (not in the plan's list) pinned `<input id="code" name="code"` and `<form method="post" action="/device">`. The form markup is kept (the buttons sit in a wrapper `div.cluster`); the input assertion now matches the macro's `<input type="text" id="code" name="code" … required>`. The error notice is tested by rendering each template with `error`, not by a failed-login request; the flow tests already cover failed logins.

## Risks

- The login tests use the real access checks; a template change that drops a hidden field breaks login, which those tests cover.

## Review

- Plan review: 1 pass (0 ❌, 4 ⚠️, 9 ℹ️); all agreed and fixed: concrete browser pass criteria and dark mode via `set media dark`; a preview switch for sample running records; the full list of `test_web_console.py` assertions to rewrite; link the session ID only when its log exists (D4); all nine status labels (D3); last activity isn't `.num`; uptime placement; why a new `head` block; `admin_web.py` needs no change; the five templates that render errors, plus `removal_error`; keep input ids and list every attribute (D5); titles; extend the no-inline test to the moved templates.

- Code review: `general` and `risk` (risk ran because the change rewrites the auth-flow forms that carry hidden tokens and secrets, the shared field macro, and moves `/` under the CSP), one round, no ❌. Fixed: the per-row log check now runs in `asyncio.to_thread`, like `session_list_page`'s file work; dropped the unstyled `qr` and `key` classes; D4, the AC and Deviations now describe the uptime as built. Answered the ❓: yes, `field` deliberately owns `aria-describedby` and `aria-invalid` (its comment and `docs/web-ui.md` say so); a caller that needs to describe a field by other text adds it as the field's `hint`. No rejections.
- Merge risk: Low: template and markup changes to pages whose flows are covered by the login, admin key, device and access tests (all passing); the only Python change is the Running page's context and CSP.

## Outcome

Delivered #87: `/` on the full shell under `VIEWER_CSP` with status badges, log links and the empty state; the seven login-family pages on the minimal shell with the shared components; `login/base.html` deleted. Evidence: full suite (`scripts/dev test`) 6,877 passed before the review fixes, and the affected rows (web console, login pages, admin key, login web) passed after them; ruff clean. Browser checks in light and dark as recorded under M1 and M2. Not verified: the `/login` form in a browser (the preview redirects to setup without an admin; render tests cover it).

PR: https://github.com/simon-downes/archie-nexus/pull/93

## Follow-ups
