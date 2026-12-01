# 100 — User authentication for the orchestrator

Status: done
Branch: build-it/100-user-auth (base: main @ 8acdacc)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/100-user-auth

## Objective

The orchestrator accepts any caller that can reach it: any local process, any web page the user
visits (cross-origin POSTs and WebSockets are accepted), and anyone on the network when it binds a
non-loopback address. This build adds user authentication: users and user sessions in `archie.db`,
a web setup flow for the first admin, password plus required TOTP login, one token type sent as a
cookie by browsers and as a bearer token by the CLI and TUI, an RFC 8628 device flow for the CLI and
TUI, and Host/Origin checks. When done, every page and API route except a short public list needs a
logged-in user, and remote orchestrators are reachable only over HTTPS.

## Context

Roadmap item 2 (`~/.nexus/brain/projects/archie/nexus-roadmap/hardening.md`, "User authentication
(agreed 2026-11-30)"). The design was agreed with the user in discussion; decisions marked "user"
below come from that discussion, not from an interview.

Codebase facts from discovery:

- The orchestrator is a Starlette app (`orchestrator/src/archie_orchestrator/app.py`) with no
  middleware, loaded by uvicorn as `archie_orchestrator.app:app` from `archie serve`
  (`cli/src/archie_cli/cli.py`, `serve` and `_serve_servers`). Pages are in `pages.py`; the JSON API
  in `api.py` is mounted at `/api`.
- Agent containers reach the orchestrator through the agent gateway (plan 097,
  `agent_gateway.py`), which forwards only `GET /health` and `/api/agent/*` to the main listener
  over loopback with `Host: 127.0.0.1:<port>`. `/api/agent/sync` authenticates its own per-session
  bearer token (`agent_api.py`, plan 090).
- "auth" already means plugin credentials: `auth.py` (`AuthService`), the `/auth` page,
  `/auth/callback/{provider}`, `/api/auth/*` and `archie auth login|refresh|status`. A top-level
  `auth:` config key is rejected (`schemas.py` `_REMOVED_SECTIONS`). "session" means agent
  sessions. User auth therefore uses "login", "user" and "user session".
- `archie.db` is versioned by `PRAGMA user_version` with ordered migrations in `store.py`
  (currently 4). `archie stats` also migrates it.
- Browsers call back with htmx GETs, `EventSource` (`static/viewer/live.js`) and one `fetch` POST
  on the `/auth` page; there is no POST form and no browser WebSocket. The viewer CSP
  (`web.py` `VIEWER_CSP`) forbids inline scripts.
- CLI calls are scattered module-level `httpx.get/post/delete` calls in `cli.py` and `auth.py`,
  using `_profile_url(profile)` (`http://host:port`). The TUI uses `HttpOrchestrator`
  (`cli/src/archie_cli/tui/client.py`, a fresh `httpx.AsyncClient` per call, plus `WSClient` in
  `cli/src/archie_cli/ws_client.py` for the stream).
- 31 test files drive the module-level `app` without its lifespan, with base URLs such as
  `http://test`, `testserver` and `http://10.0.0.2`. CLI tests patch `archie_cli.cli.httpx`.
- `~/.nexus` is mounted read-write into containers, so a container can write `archie.db`. The user
  chose to keep the auth tables there; removing the mount is a separate roadmap step.

## Baseline

- Check commands: `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider`;
  `scripts/dev ruff check .`; `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync` in the worktree; no config copied.
- Setup leftovers: none (`.venv-archie` is created by `scripts/dev sync` and is gitignored).
- Failing before this work: none with `ARCHIE_BACKEND` unset (5919 passed). `scripts/dev ruff
  format --check .` already reports `persona/skills/python/assets/output.py` (untouched here). With
  `ARCHIE_BACKEND=kiro` from the session environment, `test_ws_integration`, `test_question_tool`,
  `test_host_config` and `test_local_api` fail (no Kiro key); always run tests with it unset.
- Not included: the user's untracked `plans/060-spec-container-aws-profiles.md` and
  `plans/070-build-nexus-plugins.md`. The user's checkout is on `fix/google-gmail-attachment-ids`
  (one unmerged commit); this build is based on `origin/main` instead.

## Decisions

| #   | Decision | Chosen | Rejected | Why | Source |
|-----|----------|--------|----------|-----|--------|
| D1  | Where users and user sessions live | `users` and `user_sessions` tables in `archie.db`, migration 5 | A separate database outside the container mount | User decision; removing the mount is a separate roadmap step | user |
| D2  | `users` columns | `user_id, username (unique, NOCASE), password_hash, totp_secret, role (ADMIN/MEMBER), state (ACTIVE/DISABLED), created_at` | `disabled_at`, prefixed IDs | `state` allows more states later | user |
| D3  | `user_sessions` columns | `user_session_id, user_id, token_hash (unique), label, created_at, expires_at` | `kind`, `revoked_at`, `created_via`, `approved_by`, `last_used_at` | Logout deletes the row; one token type | user |
| D4  | Foreign keys | None | FKs with cascade | Deleting a user must not delete agent sessions | user |
| D5  | Store the token or its hash | SHA-256 hash | The token | A copy of the database must not contain working tokens; same as `agent_token_hash` | user (agreed) |
| D6  | Expiry | Fixed `expires_at`, the same for browser and CLI/TUI, default 30 days, `orchestrator.user_session_days` | Sliding expiry, per-client expiry | Re-login is acceptable; agent sessions don't depend on user sessions | user |
| D7  | Login factors | Password (argon2id) plus required TOTP | Passkeys, SMS/email codes, optional MFA | User decision | user |
| D8  | First admin | Web setup flow at `/setup`, gated by a one-time setup token printed to the `archie serve` console | `archie users create`; an open setup page | User asked for web setup; the token stops a first visitor from claiming the admin | user |
| D9  | Resets and rate limiting | Out of scope | Building them now | User: edit the database directly for now | user |
| D10 | CLI and TUI login | RFC 8628 device flow; approval is a logged-in page that sends the user through login first when needed | Password typed into the TUI; loopback redirect | User decision; works for remote orchestrators | user |
| D11 | HTTPS | The orchestrator never terminates TLS. `archie serve` refuses a non-loopback bind unless the default profile's `public_url` is `https://`; clients refuse to send a token to a non-loopback `http://` URL | Built-in TLS; allowing remote http | Keeps local and remote on one code path | user |
| D12 | Cookie attributes | `Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=<seconds until expires_at>`, name `archie_login_<port>` (the bound port) | `SameSite=Strict`; the `__Host-` prefix; a fixed name | Lax lets links from other sites (Slack, the TUI's browser open) land logged in, and the Origin check blocks cross-site writes. A per-port name stops two orchestrators on one host overwriting each other's cookie, since cookies ignore ports. Browser handling of `__Host-` on `http://localhost` varies | self |
| D13 | CSRF protection | Reject any HTTP request or WebSocket whose `Origin` is present and not allowed; reject unsafe methods (not GET/HEAD/OPTIONS) authenticated by cookie with no `Origin`; the browser form POSTs (`/setup`, `/setup/enrol`, `/login`, `/login/enrol`, `/logout`, `/device`) require an allowed `Origin`. API calls from the CLI (`/api/device/*`, `/api/logout`) send no `Origin` and are checked only when one is present | CSRF tokens in forms | Every current browser sends `Origin` on POST, so no token plumbing in forms | self |
| D14 | Allowed Host and Origin values | `127.0.0.1`, `localhost` and `[::1]` with the bound port, the bind host when it's a specific loopback address, and `public_url`'s origin (code review: a non-loopback bind host would allow a plaintext login form). A Host matches with or without the port when the port is the scheme default (80/443). Computed once from the default profile (host, port, `public_url`) when first needed and kept in `LoginState`; changing them needs a restart, as the bind already does | Starlette `TrustedHostMiddleware` alone; re-reading the live config per request | One function serves both checks; re-reading would reject every request (including the gateway's `Host: 127.0.0.1:<port>`) after an edit to the profile while the bind is unchanged | self |
| D15 | Middleware shape | One pure ASGI middleware, `AccessMiddleware` in new `access.py`, for `http` and `websocket` scopes | `BaseHTTPMiddleware`; per-route decorators | `BaseHTTPMiddleware` skips WebSockets; per-route checks are easy to forget on new routes | self |
| D16 | Public paths (no user needed), matched on `scope["path"]` | Exact: `/health`, `/setup`, `/setup/enrol`, `/login`, `/login/enrol`, `/api/device/code`, `/api/device/token`. Prefix: `/static/`, `/api/agent/`, `/auth/callback/`. Any path with a `.` or `..` segment gets 400 first (reuse `agent_gateway._has_dot_segment`) | Gating the OAuth callback; prefix wildcards like `/login*` | Gating the callback would send an expired user to `/login` and lose the `code`; the flow's one-time `state` already protects it. Exact paths leave nothing to interpretation | self |
| D17 | Unauthenticated responses | No active admin: pages 303 to `/setup`, API 401 `{"error": "setup required"}`. Otherwise pages 303 to `/login?next=<path>`, API 401 `{"error": "login required"}`, WebSocket closed before accept (HTTP 403). htmx requests (`HX-Request`) get 401 with `HX-Redirect: /login?next=<HX-Current-URL path>`; `Accept: text/event-stream` gets 401. `/login` redirects to `/setup` while there is no active admin. When both a bearer header and a cookie are present, the bearer decides (an invalid bearer is 401 even with a valid cookie); a WebSocket may use either | A login page served at every URL | Redirects keep URLs clean; APIs need machine-readable errors | self |
| D18 | Login form | One form: username, password and 6-digit code. A user with NULL `totp_secret` (set by hand to reset MFA) gets the enrolment step after a correct password | Separate password and code steps | One POST; enrolment is shared with setup | self |
| D19 | TOTP parameters and replay | pyotp defaults (SHA-1, 6 digits, 30 s), ±1 step; a code's step must be later than the last accepted step for that user, kept in memory | Persisting the last step | Blocks replay without a schema column; a restart reopens at most a 90 s window | self |
| D20 | Password rules | 12 to 1,024 characters, no composition rules | Complexity rules | NIST SP 800-63B; the upper bound caps argon2 input per request | self |
| D21 | Enrolment display | QR code as inline SVG (segno) plus the base32 secret | Secret only; a JS QR library | Works under the no-inline-script CSP | self |
| D22 | Form parsing | `urllib.parse.parse_qs` on the request body | `python-multipart` (`request.form()`) | It's not a direct dependency; urlencoded forms are all we need | self |
| D23 | Device flow API | `POST /api/device/code {"label"}` → `{device_code, user_code, verification_uri, verification_uri_complete, expires_in: 600, interval: 5}`; `POST /api/device/token {"device_code"}` → 200 `{access_token, token_type: "Bearer", expires_at}` or 400 `{"error": authorization_pending / slow_down / access_denied / expired_token / invalid_grant}`. JSON bodies | Form-encoded per the RFC | The clients are ours and the API is JSON; error names follow RFC 8628 | self |
| D24 | User code | 8 letters from `BCDFGHJKLMNPQRSTVWXZ`, shown as `XXXX-XXXX`, compared case-insensitively without the dash | Digits | RFC 8628 §6.1 recommendation | self |
| D25 | External origin for printed and returned URLs | `public_url` when set, else the request's origin; at startup, `http://127.0.0.1:<port>` (or the specific bind host) | Always the request origin | Behind a front end the request origin may be `127.0.0.1` | self |
| D26 | Short-lived state | Setup token, pending enrolments (10 min) and device grants (10 min) live in a `LoginState` on `app.state`, created lazily | Database tables | All short-lived; matches the OAuth flow store; tests that skip the lifespan keep working | self |
| D27 | Setup token output | `print(..., file=sys.stderr)` from the lifespan when no active admin exists, and again when `/setup` is requested with no current token; never logged. `CallbackAccessFilter` (`app.py`) is fixed to match on `record.getMessage()` (it checks `record.msg`, the format string, so it matches nothing today) and also drops `uvicorn.access` records for `/setup` | Logging it; the token only in a form field | Logs go to `~/.nexus/logs`, which containers can read; a clickable URL is easiest for the user | self |
| D28 | Session ownership | `sessions.owner_id TEXT` (store-only column, like `agent_token_hash`); `POST /api/sessions` sets it to the caller; `UserStore.create_first_admin` sets it on rows where it's NULL in the same transaction | Adding it to `SessionDescriptor` | No API consumer needs it yet; avoids a wire-schema change | self |
| D29 | Client base URL | The profile's `public_url` when set, else `http://host:port`. `ARCHIE_HOST` also accepts an `https://` URL (becomes a profile with that `public_url`); a non-loopback `host:port` value can no longer carry a token | A new profile field; leaving `ARCHIE_HOST` host:port only | A remote profile is `{public_url: https://...}`; one URL per orchestrator; without the URL form `ARCHIE_HOST` couldn't reach a remote orchestrator at all | self |
| D30 | Client token store | `$XDG_CONFIG_HOME/archie/tokens.json` (default `~/.config/archie/tokens.json`), keyed by base URL, file 0600, directory 0700 | `~/.nexus`; `config.yaml` | `~/.nexus` and `~/.agents` are mounted into containers | self |
| D31 | CLI commands | `archie login [PROFILE]`, `archie logout [PROFILE]`; the profile argument follows `archie ls` | `archie user login`; folding into `archie auth` | `archie auth` is plugin credentials | self |
| D32 | TUI without a token | `_run_tui` calls `login.ensure_login(base_url)`, which runs the device flow in the terminal before the TUI starts (print the URL and code, open the browser, poll) when no token is stored | Fail with "run archie login" | One step for the user | self |
| D33 | 401 at the client | Delete the stored token, then: single-target CLI commands exit 1 with "Not logged in to <url>: run `archie login`"; `archie ls` across profiles prints that line for the profile and continues; the TUI raises `NotLoggedInError` (a subclass of `OrchestratorError`, raised before the generic 4xx mapping in `_check` and in `feed`), stops the feed loop and exits with the message | Silent re-login | Predictable; re-login is cheap; nothing in the TUI works without a token | self |
| D34 | Existing tests | An autouse fixture `_login_bypass` in `tests/conftest.py` monkeypatches `access.resolve_user` (the one seam that covers both the setup gate and the token lookup) to return a test admin, `access.host_allowed` and `access.origin_allowed` to return True, and `archie_cli.login.auth_headers` to `{}` and `archie_cli.login.ensure_login` to a no-op. The middleware calls these as module globals and every CLI call site uses `login.<name>(...)` (`from archie_cli import login`), so the patches take effect. New auth test modules set `pytestmark = pytest.mark.real_auth`, which the fixture checks; for those it instead resets `app.state.login_state = None` before and after each test, so no policy, setup token or grant leaks between tests; existing files stay unmarked | Logging in inside 31 test files | The suite tests behaviour behind auth; the bypass is a monkeypatch, so no production code path skips auth | self |
| D35 | Dependencies | `argon2-cffi>=25.1,<26`, `pyotp>=2.9,<3`, `segno>=1.6,<2` in `orchestrator/pyproject.toml`; exact versions in `uv.lock` | Exact `==` pins | Repository convention is ranges plus the lock | self |
| D36 | User listing and revocation UI | Out of scope | Building it now | Not asked for; `label` is stored for it | self |
| D37 | Template user context | Every page helper passes `user=access.current_user(request)` into its template context (`web.py` `_viewer_response`/`_render_viewer` callers, `brain_web._page`, `insights_web._page`, `sessions_page`, `auth_status_page`); both layouts read `user` | `request.state.user` in templates; a ContextVar | Brain pages render through `_render_viewer` in a worker thread with no `request` in the context | self |
| D38 | Pending device grants | At most 100 pending grants; creating one more drops the oldest | Unbounded | `/api/device/code` is public; a cap bounds memory without rate-limiting anyone | self |
| D39 | Setup race | `UserStore.create_first_admin` re-checks for an active admin inside `BEGIN IMMEDIATE` and fails if one exists; the handler answers 403 | Trusting the token alone | Two enrolments started from one token could otherwise both create an admin | self |
| D40 | `public_url` with a path | `archie serve` refuses a `public_url` whose path isn't empty or `/` | Ignoring the path | Redirects (`/login`, `/setup`) and `Path=/` cookies are root-relative | self |

## Requirements

Data and setup

- MUST add migration 5 creating `users`, `user_sessions` (index on `user_id`) and
  `sessions.owner_id`, with the columns and CHECK constraints in D2/D3.
  - AC: `tests/test_users.py` migrates a fresh and a version-4 database; `PRAGMA table_info` shows
    the columns; inserting `role='OWNER'` or `state='GONE'` fails; `migrate()` returns 5.
- MUST, when no `ADMIN` user is `ACTIVE`, redirect every non-public page to `/setup`, answer API
  calls with 401 `{"error": "setup required"}`, and print
  `Setup required: open <origin>/setup?token=<t>` to stderr once per generated token, never to a
  log.
  - AC: test with no users: `GET /` → 303 `/setup`; `GET /login` → 303 `/setup`;
    `GET /api/sessions` → 401 setup required; the lifespan prints the URL to stderr (capsys) and
    `caplog` contains no token; `CallbackAccessFilter` drops a `uvicorn.access` record for
    `GET /setup?token=...` and for `/auth/callback/...` (unit test on the filter with a record built
    the way uvicorn builds it, `msg` format string plus `args`).
- MUST complete setup only with the current setup token, a username of 1-64 characters from
  `[A-Za-z0-9._-]`, a password of 12-1,024 characters entered twice, and a correct TOTP code for the
  displayed secret; then create an `ACTIVE` `ADMIN`, set `owner_id` on sessions where it is NULL,
  invalidate the setup token, set the login cookie and 303 to `/`.
  - AC: wrong token → 403 and no user; short password or mismatch → 400 form error; wrong code →
    400 and no user; success → one user row with an argon2id hash (`$argon2id$`) and the secret,
    sessions with NULL owner now owned, `Set-Cookie` present, the same setup token rejected after;
    two pending enrolments from one token: the second to finish gets 403 and no second admin.
- MUST refuse `/setup` (403) once an active admin exists.
  - AC: test.

Login, cookies and logout

- MUST log in with username, password and a TOTP code in one POST to `/login`, create a
  `user_sessions` row with `expires_at` = now + `orchestrator.user_session_days`, set the cookie
  per D12, and 303 to `next` when it is a same-site path (starts with `/`, not `//` or `/\`), else
  `/`.
  - AC: success sets `archie_login_7600=...` with `HttpOnly`, `Path=/`, `SameSite=lax`, `Secure`
    and `Max-Age` of 30 days;
    a row exists whose `token_hash` is the SHA-256 of the cookie value; `next=//evil.example` →
    303 `/`.
- MUST reject a wrong username, password or code, a `DISABLED` user, and a code whose step was
  already accepted, with one generic 400 message and no row.
  - AC: tests for each, all with the same message text.
- MUST send a user with NULL `totp_secret` to enrolment after a correct password, before any user
  session is created.
  - AC: test: no row after the password step; a correct enrolment code stores the secret and logs
    in.
- MUST accept the token as the cookie (page, API and WebSocket requests) or as
  `Authorization: Bearer` (API and WebSocket requests), only while the user is `ACTIVE` and `expires_at` is in the future;
  an expired row is deleted when it is presented.
  - AC: tests: valid cookie → 200 page; valid bearer → 200 `/api/sessions`; expired → 401 and the
    row is gone; `DISABLED` user → 401; unknown token → 401; invalid bearer plus valid cookie →
    401; `HX-Request` with no login → 401 with `HX-Redirect`; `Accept: text/event-stream` with no
    login → 401.
- MUST log out with `POST /logout` (browser: deletes the row, clears the cookie, 303 `/login`) and
  `POST /api/logout` (bearer: deletes the row, 204).
  - AC: tests: the token stops working after each.
- MUST show the username and a logout button in both page layouts (`templates/base.html`,
  `templates/viewer/base.html`).
  - AC: page tests find the username and a `form` posting to `/logout` on `/`, `/sessions`,
    `/insights` and `/brain`.

Host, Origin and HTTPS

- MUST reject requests whose `Host` is not an allowed host (D14) with 400, before routing.
  - AC: `Host: evil.example` → 400 on `/health` and `/api/sessions`; `127.0.0.1:7600`,
    `localhost:7600` and the `public_url` host → not 400.
- MUST reject HTTP requests and WebSockets with a present, disallowed `Origin` (403, or close
  before accept), cookie-authenticated unsafe requests with no `Origin` (403), and the browser form
  POSTs listed in D13 without an allowed `Origin` (403), and any path with a dot segment (400).
  - AC: tests for each, including a WebSocket to `/api/sessions/{id}/stream` with
    `Origin: https://evil.example` refused; a bearer POST with no `Origin` is accepted;
    `POST /api/device/code` with no `Origin` is accepted; `POST /login` with no `Origin` → 403;
    `Host: archie.example` matches `public_url: https://archie.example`.
- MUST keep `/health`, `/static/*`, `/api/agent/*` and `/auth/callback/{provider}` reachable without
  a user, and keep `/api/agent/sync` working through the agent gateway.
  - AC: new tests in `tests/test_access.py` (module marked `real_auth`): `GET /health`, a static
    file and `/auth/callback/x` need no user; `POST /api/agent/sync` with no user and
    `Host: 127.0.0.1:7600` gets `agent_api`'s own answer (401 without an agent token, 200 with a
    valid one); existing `tests/test_agent_gateway.py` and `tests/test_agent_sync_api.py` stay
    unmarked and pass.
- MUST make `archie serve` exit with an error, before binding, when the default profile's host is
  not loopback (`127.0.0.0/8`, `::1`, `localhost`) and its `public_url` is not `https://`.
  - AC: serve tests: `host: 0.0.0.0` with no `public_url` → exit 1 with the message;
    with `public_url: https://archie.example` → serves; `127.0.0.1` → serves;
    `public_url: https://archie.example/x` → exit 1 (D40).

Device flow

- MUST implement `POST /api/device/code` and `POST /api/device/token` per D23/D24, with a 600 s
  expiry, a 5 s interval, `slow_down` (interval +5 s) when polled faster, `access_denied` after
  denial, `expired_token` after expiry, and one-time issue of the token on approval.
  - AC: `tests/test_device_flow.py` covers each response; a second poll after success →
    `invalid_grant`.
- MUST serve `GET /device[?code=]` and `POST /device` as logged-in pages: no user → 303 to
  `/login?next=` carrying the device URL; the page shows the code and the client label and approves
  or denies on an explicit button; approval creates the `user_sessions` row for the approving user
  with the client's label.
  - AC: tests: anonymous → redirect with `next`; approve → the poll returns a bearer token that
    authenticates `GET /api/sessions`; deny → `access_denied`; unknown code → 400 form error.

Sessions

- MUST set `sessions.owner_id` to the logged-in user on `POST /api/sessions`.
  - AC: test reads the row's `owner_id`.

CLI and TUI

- MUST add `archie login [PROFILE]`: start the device flow, print the verification URL and code,
  try to open the browser, poll at the server's interval until a token or a terminal error, and
  store the token per D30.
  - AC: `tests/test_cli_login.py` with `httpx.MockTransport`: pending → pending → token; the file
    is written with mode 0600 under `XDG_CONFIG_HOME`; `access_denied` and `expired_token` exit 1
    with a message.
- MUST add `archie logout [PROFILE]`: call `POST /api/logout` and delete the stored token even if
  the call fails.
  - AC: test.
- MUST send `Authorization: Bearer <token>` on every orchestrator call from `cli.py`, `auth.py`,
  `tui/client.py` and `ws_client.py`, using the base URL from D29.
  - AC: tests: a stored token reaches the server on `archie ls`, `archie auth status`,
    `HttpOrchestrator` list and feed calls, and the WebSocket connect headers.
- MUST refuse to send a token to a non-loopback `http://` base URL, with a message naming
  `public_url`.
  - AC: test with a profile `host: 10.0.0.2` and no `public_url`.
- MUST, on a 401 from the orchestrator, delete the stored token and act per D33 with the message
  ``Not logged in to <url>: run `archie login` ``; with no stored token, CLI commands do the same
  without calling the server.
  - AC: tests: `archie ls <profile>` 401 → exit 1, token file entry removed; `archie ls` over two
    profiles with one not logged in prints the message for it and the other's sessions;
    `HttpOrchestrator.list` 401 → `NotLoggedInError`.
- MUST run the device flow before the TUI starts when no token is stored for its base URL.
  - AC: test of `_run_tui` with `real_auth` and a fake device login: called once, then the app
    starts with the token in `HttpOrchestrator`'s headers.
- MUST accept an `https://` URL in `ARCHIE_HOST` (D29).
  - AC: `ARCHIE_HOST=https://archie.example archie ls` calls `https://archie.example/api/sessions`.

Docs

- MUST document the login model, routes, config key, CLI commands and HTTPS deployment in a new
  `docs/login.md`, and update `docs/architecture.md`, `docs/auth-credentials.md` (security
  model), `docs/config.md`, `docs/session-protocol-walkthrough.md` (transport trust boundary),
  `README.md`, and the module docstrings that list routes (`pages.py`, `api.py`, `app.py`,
  `web.py`).
  - AC: `rg -n "no client authentication|no client-to-orchestrator authentication|Localhost-only, no auth" docs orchestrator/src README.md`
    returns nothing; the route tables in `docs/architecture.md` list the new routes.

Out of scope: password and MFA resets, rate limiting and lockout, user listing and revocation UI,
member management, per-user plugin credentials, orchestrator-to-agent auth, removing the
`~/.nexus` mount, external OIDC login.

## Design

### Overview

A pure ASGI middleware in front of the whole app checks Host and Origin, lets a short list of
public paths through, and otherwise resolves a login token from the cookie or bearer header to an
`ACTIVE` user on `request.state.user`. Login pages create user sessions; the device flow lets the
CLI and TUI obtain the same kind of token through a logged-in browser.

### Stack

- New: `argon2-cffi` (argon2id `PasswordHasher` with its defaults), `pyotp` (TOTP), `segno`
  (QR code as SVG). Reused: Starlette, Jinja2, httpx, websockets, sqlite3.

### Code structure

Orchestrator (`orchestrator/src/archie_orchestrator/`):

- `store.py`: add `_migration_5` to `MIGRATIONS`; `SessionStore.insert(..., owner_id=None)`
  follows the `agent_token_hash` pattern (store-only column).
  `SessionTracker.create(..., owner_id=None)` passes it through (`tracker.py`).
- `users.py` (new): `User` (msgspec Struct), `UserStore(db)` with sync sqlite methods
  (`has_active_admin`, `get_by_username`, `get`, `create_first_admin` (D39 re-check and the
  `sessions.owner_id` backfill in one `BEGIN IMMEDIATE` transaction), `set_totp_secret`, `create_session(user_id, label, days) ->
  token`, `user_for_token(token) -> (User, user_session_id) | None`, `delete_session`,
  `delete_expired`); `hash_password`/`verify_password`; `new_totp_secret`,
  `totp_step(secret, code, now) -> int | None`. Opens connections with `store.connect`.
- `login_state.py` (new): `LoginState` (the `AccessPolicy`, built on first use by
  `access.build_policy`; setup token, pending enrolments, device grants, last accepted TOTP step
  per user, injectable clock) and `login_state(app)`, created lazily on
  `app.state` (pattern: `web.py` `_session_index`).
- `access.py` (new): `AccessPolicy` and `build_policy(config)` (allowed hosts and origins, cookie
  name, external origin; from the default profile, held by `LoginState`, D14), `host_allowed(policy, host)`,
  `origin_allowed(policy, origin)`, `async resolve_user(scope, policy) -> User | None | SETUP`
  (the setup gate plus token lookup, DB calls in `asyncio.to_thread`), `current_user(request)`,
  and `AccessMiddleware`, which calls the three functions as module globals (D34).
- `login_web.py` (new): page handlers for `/setup`, `/setup/enrol`, `/login`, `/login/enrol`,
  `/logout`, `/device`; exported `routes` appended inside `pages.routes`.
- `device.py` (new): `/api/device/code`, `/api/device/token` and `/api/logout` handlers; `routes`
  added to `api.routes`.
- `app.py`: `middleware=[Middleware(AccessMiddleware)]`; the lifespan calls
  `login_state(app).announce_setup(...)` after the tracker starts and runs the hourly
  `delete_expired` loop.
- `api.py`: `sessions_post` passes `request.state.user.user_id` as `owner_id`.
- Templates (new): `templates/login/{base,setup,enrol,login,device,done}.html`, no scripts, served
  with `VIEWER_CSP` (`web.py`). `templates/base.html` and `templates/viewer/base.html` show the
  user and a logout form when `user` is in the context (D37).

Shared: `shared/src/archie_shared/schemas.py` `OrchestratorConfig.user_session_days: int = 30`
(validated ≥ 1).

`app.py` `CallbackAccessFilter`: match on `record.getMessage()` and also drop `/setup` access
records (D27).

CLI (`cli/src/archie_cli/`):

- `login.py` (new): `base_url(profile)`, the token store (`load_token`, `save_token`,
  `delete_token`), `auth_headers(base_url) -> dict` (raises `click.ClickException` when there is
  no token or the URL is insecure; patched by tests), `check_unauthorized(response, base_url)`,
  `device_login(base_url, label, open_browser)`, `ensure_login(base_url)` (patched by tests), and
  the `login`/`logout` click commands registered in `cli.py` beside `auth`.
- `cli.py`: client calls use `login.base_url(profile)` instead of `_profile_url`; pass
  `headers=login.auth_headers(url)`; call `login.check_unauthorized` on responses;
  `_parse_archie_host` accepts `https://` URLs (D29). `auth.py`: `_orchestrator_url()` returns
  `login.base_url(default profile)` and the same headers and 401 handling apply to its six calls.
- `tui/client.py`: `HttpOrchestrator(base_url, headers=None)` passes headers to every
  `AsyncClient` and to `WSClient.connect`; a 401 raises `NotLoggedInError` with the D33 message.
- `ws_client.py`: `connect(url, headers=None)` passes `additional_headers`.
- `tui/app.py`: catch `NotLoggedInError` before `OrchestratorError` at the feed loop and fetch
  sites (around lines 394, 742, 765, 788, 805) and exit the app with the D33 message; `cli.py`
  prints it after the app returns.

Tests: `tests/conftest.py` autouse `_login_bypass` (D34) and the `real_auth` marker registered in
the root `pyproject.toml` pytest config.

Templates get the user per D37; follow `web.py` `_viewer_response` (sets `VIEWER_CSP`) for the
login pages.

### Data model

`users`:

| Column | Type | Required | Notes |
|---|---|---|---|
| `user_id` | TEXT PK | yes | `uuid4().hex` |
| `username` | TEXT UNIQUE COLLATE NOCASE | yes | `[A-Za-z0-9._-]{1,64}` |
| `password_hash` | TEXT | yes | argon2id PHC string |
| `totp_secret` | TEXT | no | base32; NULL until enrolment |
| `role` | TEXT CHECK IN ('ADMIN','MEMBER') | yes | |
| `state` | TEXT CHECK IN ('ACTIVE','DISABLED') | yes | |
| `created_at` | TEXT | yes | ISO 8601 UTC |

`user_sessions`:

| Column | Type | Required | Notes |
|---|---|---|---|
| `user_session_id` | TEXT PK | yes | `uuid4().hex` |
| `user_id` | TEXT | yes | indexed |
| `token_hash` | TEXT UNIQUE | yes | hex SHA-256 of the token |
| `label` | TEXT | no | `Browser: <User-Agent, first 80 chars>`, or the device client's label (max 80) |
| `created_at` | TEXT | yes | ISO 8601 UTC |
| `expires_at` | TEXT | yes | ISO 8601 UTC |

Lifecycle: a row is created at login, setup or device approval and deleted at logout, when
presented after expiry, or by `delete_expired()` (hourly from the lifespan). Tokens are
`archie_` + `secrets.token_urlsafe(32)`.

`sessions.owner_id`: TEXT, nullable, store-only.

In memory (`LoginState`): the setup token (`secrets.token_urlsafe(32)`); pending enrolments keyed
by a random ID (username and password hash for setup, or user ID for login; the TOTP secret; expiry
10 min); device grants keyed by the SHA-256 of the device code (user code, label, status
`pending|approved|denied`, issued token once approved, expiry, interval, last poll); the last
accepted TOTP step per user.

### Data flow

- Setup: `GET /setup?token=` → form → `POST /setup` (token, username, password twice) →
  enrolment page (QR, secret, hidden pending ID) → `POST /setup/enrol` (pending ID, code) → user
  created, cookie set, 303 `/`. Failures re-render the form with an error; an expired pending ID
  returns to `/setup`.
- Login: `GET /login?next=` → `POST /login` → 303 `next`; with no secret, the enrolment page →
  `POST /login/enrol` → 303 `next`.
- Device: CLI `POST /api/device/code` → prints the URL → the user opens `/device?code=` (login
  first when needed) → Approve → `POST /device` → grant approved with a new token → the CLI's
  next poll returns it once.
- Request: middleware → dot-segment check → Host check → Origin check → public path? →
  `resolve_user` (no active admin? → bearer, else cookie → user) → user on `scope["state"]`, or
  the D17 response.

### Error handling

- Argon2 hashing and verification, and every `UserStore` call from async code, run in
  `asyncio.to_thread` (`store.py` docstring rule).
- A database error in `resolve_user` propagates to Starlette's 500 handler: the request is
  refused, never let through.
- Invalid config at request time: `config_source.latest()` keeps the last valid config.
- A device poll for an unknown device code → `invalid_grant`.
- A corrupt or unreadable client token file is treated as no token.

### Non-functional

- Tokens carry 256 bits of randomness and are looked up by hash. TOTP codes are compared with
  `hmac.compare_digest`.
- Login failures return one message for every cause.
- `delete_expired` bounds table growth; `user_for_token` uses the unique index.

### Config

- `orchestrator.user_session_days` (int, default 30).
- Client token file `$XDG_CONFIG_HOME/archie/tokens.json`.
- Migration 5 on `archie.db` (run by the orchestrator and `archie stats`).

## Milestones

### [x] M1 — Setup and login in the browser behind the access middleware

- **Approach:** migration 5, `users.py`, `login_state.py`, `access.py` (dot segments, public
  paths, `resolve_user` and the D17 responses; Host/Origin checks arrive in M3 as permissive
  stubs), `login_web.py` with setup, login and enrolment, the login templates, the
  `CallbackAccessFilter` fix, `user_session_days`, the dependencies, and the `_login_bypass`
  fixture so existing tests keep passing. Follow `web.py` `_viewer_response` for templates and
  CSP, `store.py` migrations 3-4 for the schema, and `auth.py` `AuthFlowStore` for in-memory
  expiry. ⚠️ `tests/test_orchestrator_routes.py` asserts the root route order; login routes go
  inside `pages.routes`. ⚠️ `tests/test_session_store.py` and
  `tests/test_orchestrator_metrics.py:398` assert `user_version == 4`; they move to 5.
- **Test seam:** HTTP through the ASGI app (`httpx.AsyncClient(transport=ASGITransport(app))`)
  in modules marked `real_auth`; `UserStore` directly for the data model.
- **Edge cases:** `next` open redirects; an expired pending enrolment; a second setup attempt and
  the setup race (D39); a `DISABLED` user with a valid cookie; a replayed TOTP code.
- **Deliverable:** a fresh orchestrator prints a setup URL; the browser completes setup and lands
  logged in; pages and APIs require the cookie or bearer token.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider tests/test_users.py
  tests/test_login_web.py tests/test_session_store.py tests/test_orchestrator_routes.py` passes,
  then the full suite passes.
- **Outcome:** built `users.py`, `login_state.py`, `access.py`, `login_web.py`, the login
  templates, migration 5, the access-log filter fix, `user_session_days`, the new dependencies
  (argon2-cffi 25.1.0, pyotp 2.12.2, segno 1.6.6 in `uv.lock`) and the `_login_bypass` fixture.
  `tests/test_users.py` (34) and `tests/test_login_web.py` (72, `real_auth`) pass; full suite
  `6025 passed`; `ruff check .` passes. `tests/test_web_brain.py`'s `%2e%2e` cases now expect the
  D16 400.

### [x] M2 — Logout, the user in page layouts, and session ownership

- **Approach:** `POST /logout` in `login_web.py`; `POST /api/logout` in new `device.py`; D37 user
  context in every page helper and both layouts; `owner_id` through `api.sessions_post` →
  `SessionTracker.create` → `SessionStore.insert`.
- **Test seam:** the ASGI app with `real_auth`; `SessionStore` for the row.
- **Deliverable:** pages show who is logged in with a logout button; new sessions record their
  owner.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider tests/test_login_web.py
  tests/test_sessions_api.py` passes, then the full suite.
- **Outcome:** `POST /logout`, `POST /api/logout` (`device.py`), the user and logout form in both
  layouts for every page helper (D37), and `owner_id` through `sessions_post` →
  `SessionTracker.create` → `SessionStore.insert`. `tests/test_logout.py` (16, `real_auth`) plus
  one store test; full suite `6043 passed`; `ruff check .` passes. The tests live in
  `tests/test_logout.py` rather than `tests/test_login_web.py`/`test_sessions_api.py`.

### [x] M3 — Host and Origin checks and the HTTPS serve rule

- **Approach:** `AccessPolicy` from the default profile (D14), `host_allowed`/`origin_allowed`,
  Origin rules per D13 for HTTP and WebSocket. The `archie serve` loopback/https and `public_url`
  path checks (D11, D40) go in `cli.py` before `_listener_probe`. Update
  `tests/test_orchestrator_remote.py` and serve tests for the new rule.
- **Test seam:** the ASGI app with `real_auth` (HTTP, and `TestClient` for WebSocket); `archie
  serve` via `CliRunner` with `uvicorn.Server` patched as `tests/test_orchestrator_cli.py` does.
- **Edge cases:** an IPv6 `[::1]` Host; `public_url` with a trailing slash; a Host with no port for
  an https `public_url`; gateway-forwarded `/api/agent/sync` (`Host: 127.0.0.1:7600`, no Origin).
- **Deliverable:** cross-origin requests and foreign Hosts are refused; remote binds require
  https.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider tests/test_access.py
  tests/test_orchestrator_cli.py tests/test_orchestrator_remote.py tests/test_agent_gateway.py`
  passes, then the full suite.
- **Outcome:** `AccessPolicy.allowed_hosts/allowed_origins`, real `host_allowed`/`origin_allowed`,
  `login_via` recorded by `resolve_user`, the D13 rules in the middleware, and
  `serve_config_error` checked by `archie serve` before probing. `tests/test_access.py`
  (`real_auth`) covers the Host/Origin/HTTPS ACs; full suite `6148 passed`; ruff clean. The
  existing serve, remote and gateway tests needed no change.

### [x] M4 — Device flow endpoints and the approval page

- **Approach:** `/api/device/code` and `/api/device/token` in `device.py`; `/device` GET/POST in
  `login_web.py`; grants in `LoginState` with the D38 cap.
- **Test seam:** the ASGI app with `real_auth`; time injected through `LoginState`'s clock.
- **Edge cases:** polling too fast; approval after expiry; double approval; a user code typed in
  lower case or without the dash.
- **Deliverable:** a client obtains a bearer token when a logged-in user approves its code.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_device_flow.py` passes, then the full suite.
- **Outcome:** device grants in `LoginState` (cap 100), `POST /api/device/code` and
  `/api/device/token` in `device.py`, `GET`/`POST /device` with `device.html` and `done.html`.
  `tests/test_device_flow.py` (64, `real_auth`); full suite `6211 passed`; ruff clean.

### [x] M5 — CLI and TUI log in and send the token

- **Approach:** `cli/src/archie_cli/login.py`; `archie login`/`logout`; headers and 401 handling
  at every call site in `cli.py` and `auth.py`; `HttpOrchestrator` and `WSClient` headers and
  `NotLoggedInError` (raised in `tui/client.py`, handled in `tui/app.py`); `ensure_login` before the TUI; base URL and `ARCHIE_HOST` per D29. Update CLI
  tests whose URLs change because of D29.
- **Test seam:** `CliRunner` for commands, with `httpx.MockTransport` or patched `httpx`;
  `HttpOrchestrator` with `MockTransport`; `_run_tui` with a fake device login.
- **Edge cases:** a missing, unreadable or corrupt token file (no token); `archie ls` across
  profiles where one isn't logged in (D33).
- **Deliverable:** `archie login`, then `archie ls` and the TUI work against an authenticated
  orchestrator.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider tests/test_cli_login.py
  tests/test_tui_app.py tests/test_cli_profiles.py` passes, then the full suite.
- **Outcome:** `cli/src/archie_cli/login.py` (base URL, token store, `auth_headers`,
  `check_unauthorized`, `device_login`, `ensure_login`, `archie login`/`logout`); every call
  in `cli.py` and `auth.py` sends the bearer and handles 401; `HttpOrchestrator`/`WSClient`
  headers; `NotLoggedInError` handled in `tui/app.py`; `ARCHIE_HOST` accepts `https://` URLs.
  `tests/test_cli_login.py` (38, `real_auth`); full suite `6249 passed` (run by me after the
  last change); ruff clean.

### [x] M6 — Documentation

- **Approach:** new `docs/login.md` (model, routes, setup, device flow, HTTPS deployment with a
  front end, cookie rules, limits); update `docs/architecture.md` route tables and security
  sections, `docs/auth-credentials.md` security model, `docs/config.md` (`user_session_days`,
  the client base URL, `ARCHIE_HOST` URLs), `docs/session-protocol-walkthrough.md` transport trust
  boundary, `README.md` quick start (setup step, `archie login`), and module docstrings.
- **Test seam:** none (docs).
- **Deliverable:** the docs match the code.
- **Verify:** `rg -n "no client authentication|no client-to-orchestrator authentication|Localhost-only, no auth" docs orchestrator/src README.md`
  returns nothing; `scripts/dev ruff check .` passes.
- **Outcome:** new `docs/login.md`; `docs/architecture.md`, `docs/auth-credentials.md`,
  `docs/config.md`, `docs/session-protocol-walkthrough.md` and `README.md` updated. The stale-claim
  search returns nothing; ruff passes.

## Deviations

- M1: htmx and `text/event-stream` requests before setup get the same shapes as the login case
  (401 with `HX-Redirect: /setup`, 401); `GET /setup` without the current token shows a 403 page
  pointing to the console; an expired login enrolment returns to `/login`. These fill gaps in D17
  and the setup flow; no scope change.
- M3: fail-closed details beyond the plan: an unsafe request with no `Origin` is refused unless
  `login_via` is `bearer` (missing counts as cookie); repeated `Host`/`Origin` headers are
  refused; `Origin` must be a bare `scheme://host[:port]` (`null` refused); loopback origins are
  `http` only. No scope change.
- M4: a malformed device API body gets 400 `invalid_request` (RFC 6749 name, not in D23);
  expired grants are kept 600 s more so a late poll still sees `expired_token`; `slow_down`
  applies only while pending; approval claims the grant before the database write so two
  approvals cannot both issue a token. No scope change.
- M5: `_profile_url` was removed (no callers left); `archie ls <profile>`, `ARCHIE_HOST` and a
  default-only `archie ls` exit 1 when not logged in, only the multi-profile listing continues;
  `archie auth login` checks the user login before prompting for secrets; a 403 on the TUI
  WebSocket handshake is not mapped to `NotLoggedInError` (the feed 401 exits the TUI). No
  scope change.
- M6: writing the docs showed `archie start` (which opens the TUI) failed with "Not logged in"
  instead of running the device login (D32). `start` now calls `login.ensure_login` unless
  `--detach`; `ARCHIE_HOST` with a non-https scheme now gets a clear error instead of "port must
  be an integer". Two tests added in `tests/test_cli_login.py`.
- Review: the login layout's referrer policy is `same-origin` (it was `no-referrer`, which
  makes browsers send `Origin: null` and blocked every form POST); a specific bind host is
  allowed only when it is loopback (D14); `is_loopback_host` moved to `archie_shared.schemas`
  so the CLI and the orchestrator share one rule.

## Risks

- Until `~/.nexus` is no longer mounted into containers, a container can insert a
  `user_sessions` row and act as the user (user decision D1).
- Safari on `http://localhost` won't keep the `Secure` cookie (user decision).
- A TLS front end must forward the public `Host` (or the deployment must accept
  `127.0.0.1:<port>`); otherwise the Host check rejects proxied requests. Documented in
  `docs/login.md`.
- `SameSite=Lax` sends the cookie on top-level cross-site GET navigations, so GET handlers must
  stay free of side effects (true today).

## Review

- Plan review: 1 pass (deep reviewer). Fixed: the test bypass seam (D34: one `resolve_user`
  seam after the setup gate, `host_allowed`/`origin_allowed`, `ensure_login`, module-global call
  style); exact Origin-required paths so CLI calls aren't blocked (D13); the setup token leaking
  through the uvicorn access log (D27, `CallbackAccessFilter` fix); cookie `Max-Age` (D12);
  snapshotting the bound host and port (D14); the OAuth callback reason (D16); exact public paths
  and dot segments (D16); htmx, SSE, bearer-vs-cookie and `/login`-before-setup responses (D17);
  `ARCHIE_HOST` URLs (D29); `ensure_login` (D32); D33 per-command 401 behaviour and
  `NotLoggedInError`; brain pages' user context (D37); the pending-grant cap (D38); the setup race
  (D39); `public_url` paths (D40); `auth.py` `_orchestrator_url`; `_viewer_response`; threaded DB
  calls; one owner for the backfill; M1 split into M1/M2; the `real_auth` AC scope; the metrics
  `user_version` test. Rejected: none. Second pass: fixed the TUI exit path (`tui/app.py`
  handles `NotLoggedInError`), cookie auth on WebSockets made consistent, `AccessPolicy` owned by
  `LoginState`, the `resolve_user` name, and `LoginState` reset for `real_auth` tests.

- Code review: `general` and `risk` (the diff touches auth, secrets, external input and
  public CLI/config interfaces), one round. Fixed: ❌ `no-referrer` on the login layout made
  browsers send `Origin: null`, so every setup, login and device form POST got 403 (the
  reviewer reproduced it in headless Chromium; tests set `Origin` by hand) — now `same-origin`
  with a test; ⚠️ a specific non-loopback bind host was an allowed plain-http Host/Origin,
  so the login form could cross the LAN in cleartext — now only loopback bind hosts are
  allowed, with a test; ℹ️ the device token `expires_at` was recomputed from private
  `users._stamp` — now `users.session_expiry` is the one source; ℹ️ the redundant
  `cli._is_loopback_host` wrapper is gone (the helper now lives in `archie_shared.schemas`);
  ℹ️ the two "gets past the middleware" WebSocket tests now assert 4004. Rejected: ❓ Safari
  on `http://localhost` — the user decided cookies are always `Secure` and Safari there is
  unsupported (documented in `docs/login.md`). Round 2 (`general`, on the fix commit): confirmed the fixes,
  including `Origin` on a same-origin form POST in headless Chromium; fixed ⚠️ `docs/login.md`
  still said a front end rewriting `Host` to any upstream address works (only loopback does now)
  and ℹ️ `serve_config_error` now imports `is_loopback_host` from `archie_shared.schemas`.

- Merge risk: High: every page and API route now depends on the login path, so an
  environment-specific fault (a front end that rewrites `Host`, Safari on `http://localhost`,
  a damaged `archie.db`) locks the user out of their own orchestrator; it fails closed, the full
  setup, login, device and logout flow passed in headless Chromium, and the change reverts
  cleanly (migration 5 only adds tables and a nullable column).

## Outcome

Delivered users and user sessions in `archie.db` (migration 5), the web setup flow with a
console setup token, password plus required TOTP login, logout, one token sent as a `Secure`
cookie or a bearer header, Host/Origin/CSRF checks in one ASGI middleware, the RFC 8628 device
flow with an approval page, `archie login`/`logout`, the token on every CLI and TUI call, the
HTTPS rules for `archie serve` and clients, session ownership, and docs (`docs/login.md`).

Verification: full suite `6251 passed` before review and the auth modules (342) after the
review fixes; `ruff check .` clean; `ruff format --check` clean on every touched file (the one
pre-existing failure is untouched). Browser: in headless Chromium against the worktree app
(fake Docker runtime), `/` redirected to `/setup`, setup and TOTP enrolment logged in, the
layout showed the user, a device code was approved on `/device` and its bearer got 200 on
`/api/sessions` (401 without, 403 with a foreign `Origin`, 400 with a foreign `Host`), logout
returned to `/login`, and no setup token, device code or bearer appeared in the logs.

Not verified: Safari and Firefox; a real TLS front end (Tailscale Serve, Cloudflare Tunnel,
Caddy); `archie serve` with real Docker; the TUI against a live orchestrator.

PR: https://github.com/simon-downes/archie-nexus/pull/50
CI: none (no checks configured on the repository)

## Follow-ups

- Password and MFA resets, and user listing and revocation (D9, D36).
- Remove the read-write `~/.nexus` mount so containers cannot write `user_sessions` (D1).
- Orchestrator-to-agent auth on the agent's `/status`, `/events` and `/stream`.
- Map a 403 on the TUI WebSocket handshake to the not-logged-in exit.
- Rename `access._unauthenticated` so the docs stale-claim search is fully clean.
