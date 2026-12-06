# 121 — Credentials on the new shell (interim)

Status: done
Branch: build-it/121-web-ui-credentials (base: main @ 0904d03)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/121-web-ui-credentials

## Objective

Move the Credentials page (`/auth`) onto the design system shell (GitHub #92), using the
pattern the plugin configuration UI (#83) will use: one action per row that opens a
dialog with the provider's fields and an explanation, Remove inside the dialog, and
shared components throughout. Storage and the form endpoints don't change. The page's
inline script moves to a static file so the page can be served under `VIEWER_CSP`.

## Context

Part of the web UI redesign (#81). The user called this page's UX the worst: "replace is
a drop down that shows an inline form … too many buttons and not enough explanation …
should have a single Configure button that shows a modal form". #83 (plugin config) waits
for config to move into the database; the user chose this interim move so the page
improves now and #88 can retire `base.html`.

- `templates/auth_status.html` extends the old `base.html` (`style.css`, no CSP), renders
  two tables (credentials; admin-only OAuth clients) with `<details>` "Set up"/"Replace"
  disclosures holding inline forms, Remove forms, Connect/Refresh buttons, and an inline
  `<script>` that POSTs `/api/auth/login|refresh/<provider>` and shows a message.
- `credentials_web.credentials_page` renders it with `templates.TemplateResponse`
  (`no-store`). Context: `credentials` (items: `provider`, `auth_type`, `state`,
  `configured`, `error`, `editable`, `removable`, static `fields` [`name`, `id`, `secret`]
  or OAuth `expires`, `relative`, `can_refresh`), `clients` (`provider`, `client_id`,
  `has_secret`) or `None`, `is_admin`, `locked`, `notice` (`(text, is_error)` from fixed
  messages), `user`, `version`, `uptime`.
- Writes: `POST /auth/credentials/{p}` (every field required; "Saving a form replaces every
  field"), `POST /auth/credentials/{p}/delete`, `POST /auth/clients/{p}` (an empty secret
  keeps the current one), `POST /auth/clients/{p}/delete`; all 303 back with a notice code.
- States: `valid`, `configured`, `expired`, `missing`, `needs_reauthentication`,
  `unavailable` (key locked).
- `tests/test_web_auth_status.py` pins: `<label for="field-jira-{field}">{field}</label>`,
  `data-action="login"` and "Connect", `>set<` for a client secret, "Remove the client to
  clear it", no forms or `data-action` for non-admins, no inline `<script>` before the
  message script.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (auth page, credentials, OAuth clients and design rows: 100 passed; main's CI ran the full suite green at 0904d03)
- Browser checks: `agent-browser` against `/tmp/preview-tools/restart.sh <worktree>` (login bypassed as an admin, test credentials key, a scratch `archie.db`; providers come from the copied `config.yaml`), port 8765; dark mode via `set media dark`.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Shell and CSP | `auth_status.html` extends `ui/base.html` with `active_nav = "credentials"`; `credentials_page` renders through `web._viewer_response` (adds `VIEWER_CSP`) and keeps `no-store`; the inline script moves to `static/auth/auth.js` (deferred, through the `scripts` block, with `auth.css` through `styles`, as `templates/insights/base.html` does), unchanged in behaviour except its message element: `<div id="auth-message" class="notice" role="status" hidden><p></p></div>`, whose tone class `auth.js` sets to `tone-ok` or `tone-err`, switching `role` to `alert` for an error (the old `.message` classes lived in `style.css`) | keep the old shell | `docs/web-ui.md`: every page on the shell runs under the CSP | self |
| D2 | Page layout | `ui.page_header("Credentials", "Every session uses these credentials. Stored values are never shown.")`; the notice as `ui.notice` (ok `role="status"`, error `role="alert"`); the locked state as an err notice linking `/admin/key`; two sections with `h2` headings ("Providers", "OAuth clients") and a one-line muted explanation each, the Providers one ending "Only an admin can change them." for members (pinned by the tests) and the clients one keeping "Leave the secret empty to keep the current secret; Remove the client to clear it."; the "Refresh page" link goes, since each action reloads the page with its notice; tables as hand-written `data-table`s (rows keep their ids) | `ui.table` | Rows need ids and per-row dialogs | self |
| D3 | States | a badge per state: valid "Valid" ok, configured "Set" ok, expired "Expired" warn, needs_reauthentication "Needs login" err, missing "Not set" neutral, unavailable "Unavailable" err; the OAuth expiry column shows "in 3d 4h" with the UTC time in `title`, — for static providers | coloured raw state words | Sentence case and the shared tones | self |
| D4 | Static provider action | one button per row ("Set up" when missing, "Configure" otherwise) opening `ui.dialog` `cred-<provider>` ("Configure <provider>", description "Saving replaces every field. Stored values are never shown.") posting to `/auth/credentials/<p>`, with one `ui.field` per field: `type="password"` for secret fields and `text` otherwise, all `required`, ids `field-<item field id>` and labels the field names (the tests pin both); Remove as the dialog's `danger_action` when `removable` | ui "secret" fields | The save route requires every field, so a "leave empty to keep" secret would fail; password inputs say what the route does | self |
| D5 | OAuth provider actions | "Connect" (or "Reconnect" when configured) as the row's button with `data-action="login"`; "Refresh" as a `secondary outline` button when `can_refresh`; Remove, when `removable`, as a `danger outline` button opening a confirmation `ui.dialog` with id `remove-<provider>` ("Remove the <provider> credential?", submit "Remove" in the danger style) posting to the delete route | Remove as a bare form button | A destructive action gets a confirmation and the danger style | self |
| D6 | Dialog submit style | `ui.dialog` gains `submit_variant` (default `primary`, which renders no class, so existing dialogs and their pins are unchanged; `"danger"` renders `class="danger"`). Every dialog on this page renders inside its row's Actions cell, so the tests' `_row` slices still reach the fields and forms | a separate confirm macro | One small parameter on the shared dialog; #83 will need confirmations too | self |
| D7 | OAuth client action | one button ("Set up"/"Configure") opening `ui.dialog` `client-<provider>` posting to `/auth/clients/<p>` with `client_id` (text, prefilled, required) and `client_secret` as a `ui.field` `type="secret"` with `is_set=has_secret` (the route keeps an empty secret); Remove as `danger_action` when a client is set; the Secret column as a badge "Set"/"Not set"; the explanation keeps "Remove the client to clear it" | today's inline form | The secret field's write-only rule matches this route exactly | self |
| D8 | Non-admin and locked views | members see only the Providers section (the OAuth clients section stays admin-only, as `clients` is `None` for them), without the Actions column, buttons or dialogs; for admins, a provider row gets actions only when `editable` and its state isn't `unavailable`, and OAuth clients only when the key isn't locked, as today | disabled buttons | Matches today's rules | self |
| D9 | `style.css` | `auth_status.html` stops using it; `base.html` and `style.css` stay for #88: on `main`, `sessions.html` still extends `base.html` until PR #93 merges, and #88 deletes them after that | delete them here | #88 owns the removal and its tests | self |

## Requirements

- MUST render `/auth` on `ui/base.html` under `VIEWER_CSP` with `no-store`, Credentials marked current, no inline `<script>` and `/static/auth/auth.js` loaded.
  - AC: test: CSP equals `VIEWER_CSP`, `Cache-Control: no-store`, `<a href="/auth" aria-current="page">Credentials</a>`, `<script src="/static/auth/auth.js" defer>`, no `<script>` without `src`, no `/static/style.css`.
- MUST give each admin-editable static provider one Set up/Configure button that opens its dialog with the fields and Remove (D4).
  - AC: test: the row has exactly one `data-dialog-open="cred-<p>"` button; the dialog posts to `/auth/credentials/<p>`, has `<label for="field-<p>-<field>"><field></label>` per field, password inputs for secrets with no `value`, and a `formaction="/auth/credentials/<p>/delete"` Remove only when removable.
- MUST give OAuth providers Connect/Reconnect, Refresh when it can refresh, and a confirmed Remove (D5, D6).
  - AC: test: `data-action="login"` with "Connect", "Reconnect" once configured, `data-action="refresh"` only with `can_refresh`, and a confirmation dialog posting to the delete route with a `class="danger"` submit.
- MUST give OAuth clients one Set up/Configure dialog with a write-only secret and Remove (D7).
  - AC: test: the dialog posts to `/auth/clients/<p>`, `client_id` prefilled, the secret field never has a `value` and, when `has_secret`, says an empty value keeps it, the Secret column badge reads "Set" when stored, and "Remove the client to clear it" is on the page.
- MUST show states as badges (D3) and keep the non-admin view read-only (D8).
  - AC: tests: `<span class="badge tone-neutral">Not set</span>` for a missing credential; inside `<main>`, a member's page has no `<form`, `<dialog`, `data-action` or "OAuth clients"; an admin's page with the key locked has no `data-dialog-open` or `data-action` buttons.
- MUST keep `auth.js`'s behaviour: Connect opens the authorization URL and shows a message; Refresh reloads after success; errors show in the message.
  - AC: browser: Connect on a provider without a client shows an error message; the static file is served; no CSP errors in the console.

Out of scope: plugin configuration (#83), storage or route changes, deleting `base.html`/`style.css` (#88).

## Design

### Overview

A template rewrite onto the shell, a static script, one context helper for badges, and a
`submit_variant` parameter on the shared dialog macro.

### Code structure

- `templates/auth_status.html` (rewritten), `static/auth/auth.js` (new; the old inline script), `static/auth/auth.css` (new, `archie.pages`: actions column, expiry cell).
- `credentials_web.py`: render through `_viewer_response`; add each item's `badge` (label, tone) from a `STATE_BADGES` map.
- `templates/ui/components.html`: `dialog(…, submit_variant="primary")`; `docs/web-ui.md` notes it; `tests/test_web_design.py` covers it.
- `tests/test_web_auth_status.py`: pins updated; new assertions per the ACs.

## Milestones

### [x] M1 — Credentials page on the shell with dialogs

- **Approach:** everything above in one slice: template, script, CSS, context, dialog parameter, tests.
- **Test seam:** `GET /auth` through the ASGI app as an admin and as a member (patterns in `tests/test_web_auth_status.py`); the existing POST route tests stay as they are.
- **Deliverable:** `/auth` on the new shell with one action per row and dialogs.
- **Verify:** `scripts/dev test tests/test_web_auth_status.py tests/test_orchestrator_credentials.py tests/test_orchestrator_oauth_clients.py tests/test_web_design.py` passes; ruff passes; browser: open and cancel a static provider's dialog, a client dialog and a Remove confirmation, press Connect, in light and dark.
- **Outcome:** `auth_status.html` rewritten on `ui/base.html`; `static/auth/auth.js` and `auth.css`; `credentials_web` renders through `_viewer_response` with `STATE_BADGES`; `ui.dialog` gained `submit_variant`. Browser fixes: the client dialog id clashed with its row's `id="client-<p>"`, so `getElementById` found the row and the dialog never opened (now `client-dialog-<p>`, with a test that every id is unique and every opener names a dialog); row actions became `secondary outline`, since thirteen filled buttons made the table heavy. Browser (1280×900, light and dark): the provider and client dialogs open and close; Connect showed its "Authorization started" message in the ok tone. `scripts/dev test tests/test_web_auth_status.py tests/test_web_design.py tests/test_logout.py tests/test_orchestrator_credentials.py tests/test_orchestrator_oauth_clients.py` passes.

## Deviations

- `auth.js` re-enables Connect after it opens the login tab (the old script left it disabled until reload), so a closed tab can be retried.

- The locked-key AC for admins is untestable as written: an admin without a key is redirected to `/admin/key` before the page renders (`test_without_a_key_the_page_says_so_and_writes_are_refused`). The template still hides actions for `unavailable` rows; members see the locked notice, which the existing test covers.

## Risks

- Saving from the dialog uses the existing routes, whose behaviour isn't touched. Some route tests re-render the page and check old markup, so these pins change: `"configured" in _row(...)` becomes the "Set" badge, `">set<"` becomes `">Set<"`, and `name="token" type="password"` becomes the macro's `type="password" id=… name="token"` order. The `_section` helper matches `>{heading}</h3>`, so it moves to `h2` and "Providers" for the renamed section, and the `<script>\nconst message` split pin goes with the inline script. `tests/test_logout.py`'s `/auth` case then also checks the CSP, no inline script and no `style=`; its stale `templates/base.html` comment is updated.

## Review

- Plan review: 1 pass (3 ❌, 5 ⚠️, 3 ℹ️); all agreed and fixed: the member AC is scoped to `<main>` (the shell's log-out form); D9's reason (`sessions.html` still extends `base.html` on `main`); the member and locked views (D8); the kept member and client sentences and the dropped Refresh link (D2); the confirmation dialog id (D5); the route tests' pins that change (Risks); the message element without `style.css` (D1); where the page's CSS and JS load. A second pass ran for the ❌s (1 ❌, 1 ⚠️, 3 ℹ️); all fixed: dialogs render inside the row's Actions cell (D6); `submit_variant` renders no class by default; the hint AC applies when a secret is stored; errors switch the message to `role="alert"`; the `_section` helper and the script-split pin join the list of changed pins.

- Code review: `general` and `risk` (risk ran because the change rewrites the admin credential and client forms, moves the OAuth script under the CSP and changes the shared dialog), one round, no ❌. Risk found nothing: the delete routes ignore the posted body, Save stays the first submit, secrets never get a value, and the CSP covers the script's same-origin fetches. General, fixed: `docs/auth-credentials.md` described the old page (now the Providers section, dialogs, Reconnect and the confirmed Remove); a test pins all six state badges. Rejected: removing the badge map's fallback to the raw state, because a state added later should still render; the new test fails if the known states drift from the map. Answered the ❓: re-enabling Connect after it opens the login tab is intended, so a closed tab can be retried without reloading; it's recorded under Deviations.
- Merge risk: Low: the write routes and their tests are unchanged, the page is admin-gated as before, and the risk review found no exposure; the change is the page's markup, a static copy of its script and one optional dialog parameter.

## Outcome

Delivered #92: `/auth` on the shared shell under `VIEWER_CSP`, one action per row with dialogs, state badges, a static `auth.js`, and `ui.dialog`'s `submit_variant`. Evidence: full suite (`scripts/dev test`) 6,862 passed before the review fixes; after them, `tests/test_web_auth_status.py` 26 passed; ruff clean. Browser checks as recorded under M1. Pressing Connect in the preview started a real Google OAuth flow with the deployment's client (it stopped at Google's redirect-URI error); later checks avoided Connect. Not verified: Refresh's reload (needs a refreshable token), Firefox and Safari.

PR: https://github.com/simon-downes/archie-nexus/pull/97

## Follow-ups
