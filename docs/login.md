# User login

The orchestrator needs a logged-in user for every page and API route except a short public list. This document covers users, the setup and login flows, cookies and bearer tokens, the device flow the CLI and TUI use, the Host and Origin checks, and HTTPS deployment. Plugin credentials (`archie auth ...`, the credential row of each plugin's page in Settings › Plugins) and the credentials key are a separate subject: see [Authentication and credentials](auth-credentials.md).

Code: `orchestrator/src/archie_orchestrator/` `access.py` (middleware, policy, `require_admin`), `users.py` (users, passwords, TOTP), `login_state.py` (short-lived state), `login_web.py` (pages), `admin_web.py` (`/admin/key`), `device.py` (device and logout API); `cli/src/archie_cli/login.py` (client side).

## Trust model

`AccessMiddleware` runs in front of every route and WebSocket. For each request it:

1. Answers 400 for a path with a `.` or `..` segment (percent-encoded too).
2. Checks `Host` and `Origin` (see [Host, Origin and CSRF](#host-origin-and-csrf)).
3. Lets the public paths through.
4. Otherwise finds the user from the login token. No user means a redirect or 401.

The public paths, exactly as `access.py` lists them:

| Match | Paths |
| --- | --- |
| Exact | `/health`, `/setup`, `/setup/key`, `/setup/enrol`, `/login`, `/login/enrol`, `/api/device/code`, `/api/device/token` |
| Prefix | `/static/`, `/api/agent/`, `/auth/callback/` |

Public means no user is needed; the Host and Origin checks still apply. `/api/agent/*` authenticates its own per-session agent token (see [Agent config and credentials](architecture.md#agent-config-and-credentials)). The OAuth callback `/auth/callback/{provider}` is protected by its one-time `state`; gating it would send an expired user to `/login` and lose the authorization `code`. The setup, login and device handlers check their own conditions.

What a request with no user gets:

| Request | Response |
| --- | --- |
| No active admin yet, page | 303 to `/setup` |
| No active admin yet, `/api/*` | 401 `{"error": "setup required"}` |
| Page | 303 to `/login?next=<path>` |
| `/api/*` | 401 `{"error": "login required"}` |
| htmx request (`HX-Request`) | 401 with `HX-Redirect: /login?next=<path of HX-Current-URL>` (`/setup` before setup) |
| `Accept: text/event-stream` | 401 |
| WebSocket | closed before accept; the client sees HTTP 403 |

A database error while looking up the user is a 500: the request is refused, never let through.

## Data model

`archie.db` migration 5 (`store.py`) adds two tables and one column. There are no foreign keys, so deleting a user never deletes agent sessions.

`users`:

| Column | Notes |
| --- | --- |
| `user_id` | primary key, `uuid4().hex` |
| `username` | unique, case-insensitive; 1 to 64 characters from `[A-Za-z0-9._-]` |
| `password_hash` | argon2id PHC string |
| `totp_secret` | base32, encrypted with the credentials key (`v1.` values) once one is set up; NULL until enrolment (or after a manual reset or `--reset-key`) |
| `role` | `ADMIN` or `MEMBER` (CHECK) |
| `state` | `ACTIVE` or `DISABLED` (CHECK); only active users can log in or use a token |
| `created_at` | ISO 8601 UTC |

`user_sessions` (one row per login, index on `user_id`):

| Column | Notes |
| --- | --- |
| `user_session_id` | primary key, `uuid4().hex` |
| `user_id` | the user |
| `token_hash` | unique; hex SHA-256 of the token, so a copy of the database holds no working token |
| `label` | `Browser: <User-Agent, first 80 characters>`, or the device client's label (default `archie on <hostname>` from the CLI) |
| `created_at`, `expires_at` | ISO 8601 UTC; `expires_at` is fixed at login |

A row is created at setup, login or device approval. It is deleted at logout, when its token is presented after expiry, and by an hourly purge of expired rows in the orchestrator.

`sessions.owner_id` is a nullable, store-only column (like `agent_token_hash`; it is not in `SessionDescriptor` or any API response). `POST /api/sessions` sets it to the calling user, and creating the first admin sets it on every session row that has none. It is attribution only: nothing reads it to decide who may reach a session (see [Roles and shared access](#roles-and-shared-access)).

The schema allows `MEMBER` users and the `DISABLED` state, but only the first admin can be created through the product; anything else is a hand edit of `archie.db`.

A token is `archie_` plus 256 random bits (`secrets.token_urlsafe(32)`).

## Setup

While no `ADMIN` user is `ACTIVE`, every non-public page redirects to `/setup`, and `/login` does too.

1. When the orchestrator starts with no active admin, `archie serve` prints this to its console (stderr) and never to a log file:

   ```text
   Setup required: open <origin>/setup?token=<setup token>
   ```

   `<origin>` is the default profile's `public_url` when set, else `http://127.0.0.1:<port>` (or the bind host when it is a specific address). `GET /setup` with no current token prints a new URL the same way (using the request's origin when `public_url` is unset).
2. Open the URL. The setup token proves you can read the orchestrator's console; without it, whoever reached the port first could claim the admin account. `GET /setup` without the current token shows a 403 page. The token lives in memory only: a restart prints a new one.
3. The first page shows a generated credentials key (see [The credentials key](auth-credentials.md#the-credentials-key)). Save it in a password manager and paste it back; `POST /setup/key` checks the copy. The key is never put in a URL, and the key pages send `Cache-Control: no-store`. Nothing is stored yet.
4. Choose a username and a password (entered twice). Passwords are 12 to 1,024 characters, with no composition rules.
5. The next page shows a QR code (inline SVG) and the base32 secret for an authenticator app. TOTP is SHA-1, 6 digits, 30 seconds, issuer `Archie`. Enter the current code.
6. A correct code, in one transaction, writes the key check value, creates the `ACTIVE` `ADMIN` with an encrypted TOTP secret, backfills `sessions.owner_id` and imports a legacy `credentials.yaml` when there is one (then deletes it). It then loads the key, invalidates the setup token, sets the login cookie and redirects to `/`. From then on `archie serve` needs the key at every start.

The pending key and the pending enrolment each live 10 minutes in memory; an abandoned flow stores nothing. `/setup` answers 403 once an active admin exists. The final step re-checks that inside one `BEGIN IMMEDIATE` transaction, so two enrolments started from one token can't both create an admin.

The uvicorn access log drops records for `/setup` and `/auth/callback/*`, so the setup token never reaches `~/.nexus/logs`.

### Setting up a key on an existing install

An install set up before credentials were encrypted has no key. While none exists, an admin's page requests are redirected to `/admin/key` (except `/logout` and static files). That admin-only page shows a generated key and asks for it to be pasted back (`POST /admin/key`); on a match, one transaction writes the key check value, encrypts every plaintext TOTP secret and imports `credentials.yaml`, after which the file is deleted and the key is loaded. A member gets 403, and once a key exists the page answers 409. Until then a TOTP enrolment stores its secret in plaintext, and key creation encrypts it.

`archie serve --reset-key` recovers from a lost key; it clears every user's TOTP secret, so everyone enrols again at their next login (see [The credentials key](auth-credentials.md#the-credentials-key)).

## Roles and shared access

An orchestrator acts on behalf of one principal: a person, a team, or an Archie identity backed by machine accounts. Operators each log in individually and share that principal's authority, so a session acts with it, never as the operator who started it. To give people separate authority, run separate orchestrators (see [Who credentials belong to](auth-credentials.md#who-credentials-belong-to)). The two roles divide the work:

- `ADMIN` administers the orchestrator: the credentials key (`/admin/key`), credentials and OAuth clients.
- `MEMBER` operates sessions.

Admin-only routes answer members with 403 (`{"error": "admin required"}` on the API, a 403 page otherwise): `/admin/key`, every credential write (static set and remove, OAuth login, refresh and removal), the OAuth client routes and every POST on the plugin pages (save, enable, disable). Members see credential status on the plugin pages under `/settings/plugins` and `GET /api/auth/status` (see [Authentication and credentials](auth-credentials.md)).

Every logged-in user, member or admin, has the same access to every session:

- `GET /api/sessions`, the feed and the `/` page list every session. `GET`, `PATCH` and `DELETE /api/sessions/{id}`, `/events`, `/metrics`, the `/stream` WebSocket and `/sessions/{id}/live` work for any session, so a user can view, attach to, rename, stop and delete sessions another user started.
- The session log viewer (`/sessions`, `/sessions/{id}`) shows every session, with live follow and titling for everyone, and `/insights` is open to every logged-in user.
- A session that doesn't exist answers 404 `{"error": "session not found"}`, or a WebSocket close with 4004 before accept.
- `sessions.owner_id` records who started a session and nothing reads it for access: a session with no owner is reached like any other.

A session's agent gets the stored credentials, whoever owns the session.

## Login

`GET /login?next=<path>` shows one form: username, password and a 6-digit TOTP code. `POST /login` checks all three.

- Every failure (unknown user, wrong password, disabled user, wrong or already used code) gets the same message, `Incorrect username, password or code.`, and creates no row. A password is verified even for an unknown user, so the timing doesn't tell them apart.
- A code is accepted within one 30-second step either way, and only if its step is later than the last one accepted for that user, so a code works once. The last step is kept in memory; a restart reopens at most a 90-second replay window.
- A user whose `totp_secret` is NULL, after a correct password, gets the enrolment page instead of a login (`POST /login/enrol` takes the first code, stores the secret and logs in). No user session exists before that code is accepted.
- Success creates a `user_sessions` row that expires after `orchestrator.user_session_days` (default 30), sets the cookie and redirects to `next`. `next` is used only when it is a same-site path: it starts with `/`, not `//` or `/\`, has no control characters, spaces or backslashes, and is at most 2,048 characters. Otherwise the redirect goes to `/`.

### Resetting MFA

There is no reset UI. To make a user enrol again, set the secret to NULL by hand:

```bash
sqlite3 ~/.nexus/archie.db "UPDATE users SET totp_secret = NULL WHERE username = 'alice'"
```

The next login with the correct password shows the enrolment step. Existing logins stay valid; to end them, delete the user's rows from `user_sessions`. Password resets don't exist either.

## Cookies

A browser login sets one cookie:

```text
archie_login_<port>=<token>; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=<user_session_days * 86400>
```

- `<port>` is the default profile's port. Cookies ignore ports, so the name keeps two orchestrators on one host from overwriting each other's cookie.
- There is no `Domain`, so the cookie belongs to the exact host.
- `Secure` means the browser must treat the origin as secure. That holds for `https://` and for loopback `http://` in browsers that count `localhost` as secure. **Safari on `http://localhost` doesn't keep a `Secure` cookie and is unsupported**; use an HTTPS front end (see [HTTPS deployment](#https-deployment)).
- `SameSite=Lax` lets links from other sites land logged in. Cross-site writes are stopped by the Origin rules below, and GET handlers must stay free of side effects.
- `POST /logout` deletes the user session row, clears the cookie with the same attributes and redirects to `/login`. Both page layouts show the username and a logout button.

## Bearer tokens

The CLI and TUI send the same kind of token as `Authorization: Bearer <token>`. The middleware reads the header only on `/api/*` and WebSocket requests; there it decides: an invalid or non-Bearer header is 401 even when a valid cookie is also sent. Pages use the cookie only.

A token works only while its user is `ACTIVE` and `expires_at` is in the future. The expiry is fixed when the row is created, the same for browsers and clients, and set by `orchestrator.user_session_days` (Settings › General; an integer of at least 1, default 30; see [Configuration](config.md)). It doesn't slide, so users log in again after that many days. Agent sessions don't depend on user sessions.

`POST /api/logout` with a bearer token deletes its user session and returns 204.

## Device flow

The CLI and TUI log in through the RFC 8628 device flow, with JSON bodies, so no password is typed into a terminal and a remote orchestrator works the same way as a local one.

### `POST /api/device/code`

Public. Body: `{"label": "archie on myhost"}`. The label is optional, is trimmed to 80 characters, and is `CLI` when missing or blank.

```json
{
  "device_code": "...",
  "user_code": "BCDF-GHJK",
  "verification_uri": "https://archie.example/device",
  "verification_uri_complete": "https://archie.example/device?code=BCDF-GHJK",
  "expires_in": 600,
  "interval": 5
}
```

The URIs use the `public_url` origin when set, else the request's origin. A user code is 8 letters from `BCDFGHJKLMNPQRSTVWXZ`, shown as `XXXX-XXXX`; typing is case-insensitive and the dash is optional. A body that isn't a JSON object, or a non-string label, gets 400 `{"error": "invalid_request"}`. At most 100 grants wait for approval; the oldest is dropped when another is created.

### `POST /api/device/token`

Public. Body: `{"device_code": "..."}`. After approval, once:

```json
{"access_token": "archie_...", "token_type": "Bearer", "expires_at": "2026-12-31T12:00:00+00:00"}
```

Otherwise 400 `{"error": <name>}`:

| Error | Meaning |
| --- | --- |
| `authorization_pending` | not approved yet; poll again after `interval` seconds |
| `slow_down` | polled faster than `interval`; the interval grows by 5 seconds |
| `access_denied` | the user chose Deny |
| `expired_token` | 600 seconds passed without approval (still answered for 600 more seconds) |
| `invalid_grant` | unknown device code, or its token was already delivered |
| `invalid_request` | the body isn't `{"device_code": <non-empty string>}` |

### `/device` approval page

`GET /device[?code=XXXX-XXXX]` is a normal logged-in page. With no login the middleware sends the browser to `/login?next=/device?code=...` and back. The page shows the code and the client's label, with Approve and Deny buttons; `POST /device` carries `user_code` and `action` (`approve` or `deny`). Approval creates a `user_sessions` row for the approving user, labelled with the client's label, and the client's next poll receives its token. Unknown, expired or already decided codes show an error. Grants live in memory, so a restart drops them.

### `archie login` and `archie logout`

`archie login [PROFILE]` calls `/api/device/code`, prints the verification URL and code, tries to open the browser on the complete URL, and polls at the server's interval (plus 5 seconds per `slow_down`) until it gets a token or a terminal error. `archie logout [PROFILE]` calls `POST /api/logout`, and deletes the stored token even if that call fails. `PROFILE` works as for `archie ls`, and `ARCHIE_HOST` overrides it.

Tokens are stored per base URL in `$XDG_CONFIG_HOME/archie/tokens.json` (default `~/.config/archie/tokens.json`), outside `~/.nexus` and `~/.agents`, which are mounted into containers. The directory is mode `0700` and the file `0600`, written atomically:

```json
{
  "https://archie.example": {"token": "archie_...", "expires_at": "2026-12-31T12:00:00+00:00"}
}
```

A missing, unreadable or corrupt file counts as no token, as does an entry past its `expires_at`.

Every orchestrator call from `cli.py`, `auth.py`, `HttpOrchestrator` and the WebSocket client sends the token. With no stored token, a command exits 1 with ``Not logged in to <url>: run `archie login` `` without calling the server. A 401 from the orchestrator deletes the stored token and gives the same message; `archie ls` over several profiles prints it for that profile and carries on with the rest, and the TUI stops and exits with it. Running `archie`, or `archie start` without `--detach`, with no token stored runs the device login in the terminal before anything else. The other commands, including `archie start --detach`, don't: they exit with the message, so run `archie login` first.

## Host, Origin and CSRF

The allowed values come from the default profile when the orchestrator first needs them and stay fixed until it restarts, as the bind does:

- **Hosts:** `127.0.0.1`, `localhost` and `[::1]` with the bound port; the bind host with the port when it is a specific loopback address (such as `127.0.0.2`); and the `public_url` host. A port that is the scheme's default (80 or 443) may be left out. A specific non-loopback bind address is not allowed, so a browser can't reach the login form over plain HTTP on the network; use the `public_url`.
- **Origins:** `http://` plus the same loopback names and bound port, a loopback bind host, and the `public_url` origin.

The checks, in order:

| Check | Result |
| --- | --- |
| `Host` missing, repeated, malformed or not allowed | 400 `{"error": "invalid host"}` |
| `Origin` present but not allowed (also repeated, `null`, or anything but a bare `scheme://host[:port]`) | 403 `{"error": "origin not allowed"}`; a WebSocket is closed before accept |
| Unsafe method (not `GET`, `HEAD` or `OPTIONS`) to `/setup`, `/setup/key`, `/setup/enrol`, `/login`, `/login/enrol`, `/logout` or `/device` with no `Origin` | 403 `{"error": "origin required"}` |
| Unsafe method with no `Origin`, from a user found by cookie | 403 `{"error": "origin required"}` |

Browsers send `Origin` on every cross-origin and every POST request, so there are no CSRF tokens in forms. Only a bearer-authenticated request may omit `Origin`, which is how the CLI and TUI call the API. `/api/device/*` and `/api/agent/*` calls without an `Origin` pass these checks; one with a wrong `Origin` doesn't.

The agent gateway forwards `/api/agent/*` to the main listener over loopback with `Host: 127.0.0.1:<port>`, which is allowed.

## HTTPS deployment

The orchestrator never terminates TLS. Cookies are `Secure` and tokens are bearer credentials, so a remote orchestrator must sit behind an HTTPS front end such as Tailscale Serve, Cloudflare Tunnel or Caddy.

`archie serve` checks the default profile before it binds anything and exits with an error when:

- the host isn't loopback (`127.0.0.0/8`, `::1` or `localhost`; `0.0.0.0` and `::` count as non-loopback) and `public_url` isn't an `https://` URL; or
- `public_url` has a path other than `/`, because redirects such as `/login` and the `Path=/` cookie are relative to the root.

```yaml
# ~/.nexus/config.yaml on the server
orchestrator:
  profiles:
    default:
      host: 0.0.0.0
      port: 7600
      public_url: https://archie.example
```

```yaml
# ~/.nexus/config.yaml on a client machine
orchestrator:
  profiles:
    work:
      public_url: https://archie.example
```

Point the front end at the bound port and make it:

- forward the public `Host` header unchanged. If it rewrites `Host` to the upstream address, that only works when the upstream is a loopback address (`127.0.0.1:<port>`); a non-loopback upstream such as `10.0.0.5:7600` must receive the public `Host`, and any other `Host` gets 400;
- pass WebSockets and server-sent events through.

Clients refuse to send a token to a non-loopback `http://` URL. The error names `public_url`.

### Client base URL

A client reaches an orchestrator at the profile's `public_url` (trailing `/` removed) when set, else `http://<host>:<port>` (IPv6 hosts in brackets). The same string keys the stored token, so changing it needs a new login. On the server the same `public_url` also feeds the setup and device URLs, and it is the OAuth callback origin described in [Authentication and credentials](auth-credentials.md).

`ARCHIE_HOST` overrides profile selection and accepts:

| Value | Becomes |
| --- | --- |
| `host` | `http://host:7600` |
| `host:port` | `http://host:port` |
| `https://host[:port]` | a profile with that `public_url` |

A non-loopback `host[:port]` value can't carry a token, so it can no longer log in; use the `https://` form for a remote orchestrator. Any other URL scheme, such as `http://`, is refused.

## Known limits

- No password reset, MFA reset UI, rate limiting or lockout, user listing, revocation UI or member management. Fix users by editing `archie.db` ([Resetting MFA](#resetting-mfa)).
- `~/.nexus`, which holds `archie.db`, is still mounted read-write into agent containers. A container can't decrypt credentials or TOTP secrets, but it can write a `user_sessions` row and act as that user, until the mount is removed.
- The agent's own port (8080, published on host loopback) has no user login, and neither does the orchestrator-to-agent direction.
- Setup tokens, pending enrolments, device grants and the last accepted TOTP steps are in memory and don't survive a restart.
- Only the first admin can be created through the product; members are a hand edit of `archie.db`.
