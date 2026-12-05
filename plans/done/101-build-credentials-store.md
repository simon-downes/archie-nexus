# 101 — Encrypted, per-user credential store in archie.db

Status: done
Branch: build-it/101-credentials-store (base: main @ 77c3f66)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/101-credentials-store
Superseded in part by plan 104 (home credentials, shared session access): see plans/104-build-shared-home-credentials.md.

## Objective

Credentials live in plaintext in `~/.nexus/credentials.yaml`, are global (every session and every
logged-in user can read or replace any of them), and reach agents as raw entries including refresh
tokens and client secrets. This build moves them into `archie.db`, encrypted with a key that is
supplied when the orchestrator starts and never stored next to the database, and makes every
credential either system-scoped (Bedrock, OpenAI) or owned by one user. When done, a session only
ever receives its owner's credentials plus the system ones, users manage their own credentials in
the web client, and admins manage system credentials and OAuth clients.

## Context

Agreed with the user in discussion before this build (decisions marked "user" below come from that
discussion, not from the interview):

- Threat model: no plaintext secrets in the database, and the key is never in the database.
  Compromise of the running orchestrator (process memory, environment) is accepted.
- The read-write `~/.nexus` mount into containers stays for now and is accepted risk; this work is
  the precursor to removing it, which is the final, separate step.
- Server-side AES-256-GCM with associated data and a `key_id`; TOTP secrets encrypted too.
- The key is a random 256-bit value shown once in web setup (before the admin step on a fresh
  install, or the admin-only `/admin/key` page on an existing one), kept by the user in a password manager, and supplied
  at each start via `ARCHIE_CREDENTIALS_KEY` or a terminal prompt. A stored key check value makes a
  wrong key fail start-up. `archie serve --reset-key` is the destructive recovery path.
- Only `bedrock` and `openai` are system credentials. Every other provider is per-user; shared
  API keys are an external-process concern.
- OAuth app registrations (Google, Slack `client_id`/`client_secret`/endpoints) become system
  records managed by admins; a user's credential holds only their tokens. Notion keeps its dynamic
  registration in the user's own record.
- Session access: owners have full access; admins can read session logs of all sessions but cannot
  stream, attach, exec or send input to sessions they don't own.
- System credentials still reach every container (the agent calls Bedrock itself): accepted risk.
- The config.yaml-to-database work is a separate follow-up build.

Codebase facts from discovery (at 77c3f66):

- Store: `shared/src/archie_shared/credentials/store.py` (YAML, `0600`, atomic replace, `flock` for
  read-modify-write; reads unlocked). Types in `credentials/models.py` (`BedrockCredential`,
  `OAuthCredential`, generated static structs from `shared/.../plugins/credentials.py`). Only
  `bedrock` is defined in code (`credentials/providers.py`); all others come from
  `plugins/<id>/plugin.yaml` `credential:` blocks.
- Writers: the orchestrator only, via `AuthService` (`orchestrator/.../auth.py`). Readers:
  `AuthService`, `agent_api.answer_sync`, `credential_refresh.py`, `titles.py` (bedrock, openai),
  `kiro_titles.py` (kiro). `AuthService.refresh`/`complete` read then write in separate steps.
- Delivery: `/api/agent/sync` (`agent_api.py`) returns raw store entries to any session token; the
  session's `owner_id` is not consulted. The agent serves them on its local socket
  (`/credentials/{provider}`) to exec plugins, the `gh` wrapper and AWS `credential_process`.
- OAuth flows (`AuthFlowStore` in `auth.py`) are in memory and carry no user id; the callback
  `/auth/callback/{provider}` is public and trusts `state`.
- API: `/api/auth/*` (`api.py`); `/auth` is a read-only status page (`web.py`). Roles exist on
  `users` but no route checks them. `sessions.owner_id` is recorded but not enforced
  (`docs/login.md:268`).
- `archie.db` migrations: `store.MIGRATIONS` with `PRAGMA user_version` (at 5). Setup flow,
  `LoginState` and TOTP enrolment are in `login_web.py`, `login_state.py`, `users.py` (plan 100).
- `cryptography` 50.0.1 is already in `uv.lock` (transitive).

## Baseline

- Check commands: `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider`;
  `scripts/dev ruff check .`; `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync` in the worktree; no config copied.
- Setup leftovers: none yet (`.venv-archie` is gitignored).
- Failing before this work: `ruff format --check` reports `persona/skills/python/assets/output.py`
  (untouched here); ruff check passes; `tests/test_kiro_harness.py::
  test_question_call_failed_by_kiro_clears_it` hangs indefinitely in this container, so every
  full run passes `--deselect` for it; with that, 6254 passed in 6 minutes. Milestones run
  focused tests; the full suite runs before review.
- Not included: the user's untracked `plans/060-spec-container-aws-profiles.md` and
  `plans/070-build-nexus-plugins.md`.

## Decisions

| #   | Decision | Chosen | Rejected | Why | Source |
|-----|----------|--------|----------|-----|--------|
| D1  | Scope of this build | Slices A1-A3: encrypted store with key setup, role and session-ownership enforcement, per-user credentials with web pages | A1-A4 in one PR; A1 only | A4 (access tokens only to agents, no env projection, log audit) changes how plugin CLIs get tokens and is separable | user Q1 |
| D2  | Threat model | No plaintext secrets in `archie.db`; the key never in the database; compromise of the running orchestrator accepted | Per-user password-derived keys | Headless sessions, the refresh loop and restarts need the orchestrator to decrypt without the user | user |
| D3  | Cipher | AES-256-GCM from `cryptography` (`AESGCM`), 96-bit random nonce per value, associated data binding each value to its place | Fernet (no associated data); PyNaCl (new dependency) | `cryptography` is already locked; associated data stops ciphertext being moved between users or rows | user |
| D4  | Ciphertext encoding | Text `v1.<key_id>.<base64url(nonce + ciphertext)>` in a TEXT column | BLOB plus separate key_id column | One self-describing column; `key_id` enables later rotation; base32 TOTP secrets never contain `.`, so legacy plaintext is distinguishable | self |
| D5  | Associated data | `credential\|<SYSTEM or USER>\|<owner_id or empty>\|<provider>`, `oauth_client\|<provider>`, `totp\|<user_id>`, `key_check` | Row ids | Each credential place is unique by (scope, owner, provider); upserts replace rows, so row ids would change | self |
| D6  | Key format | 32 random bytes shown as unpadded base64url (43 characters); `key_id` = first 16 hex of SHA-256 over `b"archie-key-id:" + key` | A typed passphrase with Argon2id | User keeps it in a password manager; a random key needs no KDF and can't be weak | user |
| D7  | Key check value | `meta` rows `credentials_key_id` and `credentials_key_check` (encryption of the constant `archie-key-check` with associated data `key_check`) | A new table | Migration 1 already created the unused `meta (key, value)` table | self |
| D8  | Key supply | `archie serve` reads `ARCHIE_CREDENTIALS_KEY` (removing it from `os.environ`), else prompts with hidden input on a TTY, else exits 1 naming the variable; a key that fails the check value exits 1; one attempt | Key file; sealed start with web unlock | User decision: key never beside the database and no file to lose | user |
| D9  | Key handed from `serve` to the app | Module-level holder in new `crypto.py` (`crypto.set_key`, `crypto.box()`), set before `asyncio.run`; one process, no reload, so the app sees it | `app.state` (not set until import); keeping the env var | `_serve_servers` runs uvicorn in-process with an import string; tests patch `_serve_servers` with exact kwargs, so no new kwarg | self |
| D10 | Key creation, fresh install | Web setup gains a key step before the admin step: `GET /setup?token=` shows a generated key; `POST /setup/key` checks the pasted copy; the admin and TOTP steps follow; `POST /setup/enrol` writes the check value, admin and encrypted TOTP secret in one transaction | Generating the key on the console | User decision; key before admin so TOTP is never stored in plaintext | user |
| D11 | Key creation, existing install | Admin-only `GET/POST /admin/key` with the same generate-and-confirm steps; completion encrypts every TOTP secret and imports `credentials.yaml` in one transaction, then deletes the file | Naming it `/setup/key` | `/setup/*` paths are public and token-gated; this page is a logged-in admin page, so it gets a separate path | self |
| D12 | Behaviour while no key exists | Admin page requests 303 to `/admin/key` (except `/admin/key`, `/logout`, `/static/*`); credential API routes answer 503 `{"error": "credentials key not set up"}`; agent sync answers each requested credential with a `credential_errors` entry; `credentials.yaml` is not read | Serving credentials from `credentials.yaml` until the key exists | One reader of plaintext would stay in the code; the window is one admin action | self |
| D13 | `--reset-key` | `archie serve --reset-key` asks the user to type `RESET` (TTY only, else exit 1), then in one transaction deletes all `credentials` and `oauth_clients` rows, sets every `totp_secret` to NULL and deletes the two `meta` rows, then serves with no key | No recovery path | Users re-enrol TOTP at next login (existing NULL-secret path) and re-enter credentials | user |
| D14 | Credential scope | `credential.scope: user \| system` on `CredentialSpec` (default `user`); `openai` manifest sets `system`; `bedrock` (in code) is `system`; providers carry `scope` | Shared or user-or-shared scopes; scope set by admins | User decision: only Bedrock and OpenAI are system | user |
| D15 | OAuth app registrations | New `oauth_clients` table (provider, client_id, encrypted client_secret), admin-managed; for providers without `server_url` a user's credential holds only `access_token`, `refresh_token`, `expires_at`; providers with `server_url` (notion) keep endpoints and the dynamic registration in the user's row | Per-user OAuth apps | User decision; all users share one deployment redirect URI | user |
| D16 | `client_id` precedence (non-dynamic OAuth) | `oauth_clients` row, then `plugins.<id>.auth.client_id` from config; missing both: 400 "an admin must configure the OAuth client for <p>" | Config only | Config stays valid until the config build; the table carries the secret | self |
| D17 | Schema | Migration 6: `credentials` (one row per scope/owner/provider, fields as one encrypted JSON object, plain `kind`, `expires_at`, `has_refresh`, `updated_at`) and `oauth_clients` | One row per field | The refresh loop and status pages need expiry without decrypting; fields are always read together | self |
| D18 | Where store code lives | New `orchestrator/.../crypto.py` (key, `SecretBox`, holder) and `orchestrator/.../credential_store.py` (`CredentialStore`, key check, import, reset); the shared YAML store keeps only `load_store`/`store_path` for the import, and the write functions, `get_credential` and the dead `refresh.py` `refresh_credential` are deleted | Keeping the store in `shared/` | Only the orchestrator reads or writes credentials; `shared/` would pull `cryptography` into the agent image | self |
| D19 | Import mapping | `bedrock`, `openai` to SYSTEM; other known providers to USER for the importing admin; for google/slack the `client_secret` and the client_id (config override, else stored) go to `oauth_clients` and only token fields stay in the user row; notion's whole record goes to the user row; unknown providers are imported as USER rows with their raw fields | Skipping unknown providers | The file is deleted after import, so nothing may be lost | self |
| D20 | Concurrent writes | Every read-modify-write (OAuth complete, refresh, merge of discovery metadata) re-reads and writes the row inside one `BEGIN IMMEDIATE` transaction; the HTTP token call happens before it | The current read, then later write | Fixes the lost-update race in `AuthService.refresh`/`complete` | self |
| D21 | Agent sync scoping | `session_for_token_hash` returns `(session_id, owner_id)`; `answer_sync` gets a `lookup(provider) -> dict or None` that reads the system row for system providers and the owner's row for user providers (NULL owner: absent) | Filtering after a full load | Each session sees only its owner's credentials plus system ones | user |
| D22 | Session access rule | Owner-only (404 `{"error": "session not found"}`, WebSocket close 4004 before accept) for every `/api/sessions/{id}*` route, `/sessions/{id}/live`, PATCH and DELETE; API list, feed and the `/` page list only the caller's sessions, admins included; the log viewer (`/sessions`, `/sessions/{id}`) shows all sessions to admins and own sessions to members; a non-owner admin's `/sessions/{id}` has no live follow and triggers no title | 403 for foreign sessions; admins attaching | User decision (admins read logs only); 404 is what the TUI already treats as gone and doesn't reveal existence | user |
| D23 | Insights for members | Insights pages are admin-only (403 page) | Per-member insights | Every insights query aggregates all sessions; scoping them is separate work and no members exist yet | self |
| D24 | Owner lookup | `SessionStore.owner_of(id)` plus a tracker `_owners` map filled on create and on start; feed subscriptions take an owner filter | Adding `owner_id` to `SessionDescriptor` | Keeps the wire schema unchanged (plan 100 D28) | self |
| D25 | Roles | `access.require_admin(request)` returning a 403 response (API JSON `{"error": "admin required"}`, pages a 403 page) or None | A decorator | Matches the handlers' existing early-return style | self |
| D26 | Credential management UI | `/auth` becomes the credentials page: a "Your credentials" section for user providers (static fields as forms, OAuth Connect/Refresh/Remove), a "System" section (status for all; forms for admins) and "OAuth clients" (admins); forms POST to page routes and 303 back to `/auth`; secrets are never rendered back | JS calling the JSON API for static fields | No new JS under the page CSP; the middleware's Origin rule already covers cookie POSTs | self |
| D27 | API shape changes | `/api/auth/*` act for the caller: user providers use the caller's row, system providers need ADMIN to write; `CredentialStatus` gains `scope`; new admin routes `GET /api/auth/clients`, `PUT` and `DELETE /api/auth/clients/{provider}`; flows record `user_id` and `GET /api/auth/flow/{id}` returns 404 for another user's flow | New routes for user credentials | The CLI already sends the caller's token, so `archie auth` keeps working unchanged | self |
| D28 | Kiro titles | `SessionTitler.generate(session_id, title_input, *, owner_id)`; the tracker resolves the owner; `kiro_titles.complete` takes the API key; Bedrock and OpenAI titles read the system rows | Titler reading the session store itself | The tracker already owns the store | self |
| D29 | `archie.db` permissions | `migrate` sets `archie.db` to 0600 (SQLite gives WAL and SHM files the database file's mode) | Leaving the umask | Cheap defence for TOTP and user-session data | self |
| D30 | Leftover `credentials.yaml` once a key exists | Not read; the lifespan logs one warning naming the file | Importing again | A second import could overwrite newer database rows | self |

## Requirements

Key lifecycle

- MUST add migration 6 creating `credentials` and `oauth_clients` (Design: Data model) and set
  `archie.db` to mode 0600 in `migrate`.
  - AC: `tests/test_credential_db.py` (new) migrates a fresh and a version-5 database; `PRAGMA
    table_info` shows the columns; `migrate()` returns 6; the file mode is `0o600`.
- MUST encrypt with AES-256-GCM into `v1.<key_id>.<b64>` text, with the associated data in D5, and
  fail decryption for a different key, a modified value, or a value moved to another place.
  - AC: `tests/test_crypto.py` (new): round trip; wrong key raises `DecryptError`; flipping one
    character raises; decrypting a USER value with another owner's associated data raises; two
    encryptions of one value differ.
- MUST make `archie serve` require the key when the database holds a check value: from
  `ARCHIE_CREDENTIALS_KEY` (then removed from `os.environ`), else a hidden TTY prompt, else exit 1
  with `ARCHIE_CREDENTIALS_KEY is not set and there is no terminal to prompt on`; a key that is
  malformed or fails the check exits 1 with `the credentials key does not match this database`.
  With no check value, `serve` starts without a key and ignores the variable with one warning.
  `key_state` reads `meta` read-only and answers "none" when `archie.db` or the row is missing, so
  it works before the lifespan migrates.
  - AC: serve tests (patched `_serve_servers`): env key accepted and absent from `os.environ`
    after; prompt used on a TTY; no TTY and no env exits 1 with the message; wrong key exits 1;
    no check value starts with no prompt; `crypto.box()` holds the key after a successful start.
- MUST add `archie serve --reset-key` per D13; it runs `store.migrate` first so the tables exist.
  - AC: test: after typing `RESET`, `credentials` and `oauth_clients` are empty, every
    `totp_secret` is NULL and the `meta` rows are gone; without a TTY it exits 1 and changes
    nothing; a wrong confirmation exits 1 and changes nothing.
- MUST, on a fresh install, show a generated key at `GET /setup?token=` and require it pasted
  back at `POST /setup/key` before the admin form; the key is never put in a URL, the pages send
  `Cache-Control: no-store`, and nothing is stored until `POST /setup/enrol` succeeds, which
  writes the check value, the admin with an encrypted TOTP secret and imports `credentials.yaml`
  (when present) in one transaction, then deletes `credentials.yaml` and its lock file and loads
  the key into the holder.
  - AC: `tests/test_login_web.py`: a wrong pasted key re-renders with 400 and no `meta` row; an
    abandoned flow leaves no `meta` row; success leaves `meta` rows, `users.totp_secret` starting
    `v1.`, login with the TOTP code working, and `crypto.box()` set.
- MUST give an admin of an existing install with no key `GET/POST /admin/key` with the same
  steps; completion encrypts every plaintext TOTP secret and imports `credentials.yaml` in one
  transaction, then deletes `credentials.yaml` and its lock file and loads the key. Members get 403.
  - AC (M1): `tests/test_admin_key.py` (new): member 403; admin success encrypts the secret and
    writes the check value; a second completion after a key exists gets 409.
  - AC (M3): the same file: completion creates rows per D19 and removes the file; while no key
    exists, admin page requests 303 to `/admin/key` and `/api/auth/status` answers 503.
- MUST read TOTP secrets through the box (`v1.` values decrypted; plaintext accepted) and, while a
  key is loaded, write them only encrypted. While no key exists (an existing install before
  `/admin/key`, or after `--reset-key`), a TOTP enrolment stores plaintext, and key creation
  encrypts every plaintext secret in its transaction.
  - AC: `tests/test_users.py`: with a key, `create_first_admin` and `set_totp_secret` store `v1.`
    values and `get` returns the plaintext secret; without a key, `set_totp_secret` stores
    plaintext and login works; a plaintext row still logs in after a key is loaded.

Credentials

- MUST store every credential write in `credentials` (fields encrypted) and never write
  `credentials.yaml`; the shared YAML write functions and `get_credential` are removed.
  - AC: `rg -n "replace_credential|set_credential|delete_credential|save_store|get_credential\("
    shared orchestrator cli` finds no store use; a PUT of a static credential leaves a row whose
    `secret` starts `v1.` and contains none of the field values.
- MUST give providers a `scope` (D14): `bedrock` and `openai` are `system`, all others `user`.
  - AC: `tests/test_plugin_manifest.py` accepts `scope: system`, rejects `scope: shared`; provider
    registry test shows the two system providers.
- MUST make `/api/auth/*` act for the caller (D27): status lists system providers and the caller's
  user providers with `scope`; PUT/DELETE of a user provider changes only the caller's row; a
  MEMBER writing a system provider gets 403 `{"error": "admin required"}`; no response contains a
  secret value.
  - AC: `tests/test_orchestrator_credentials.py`: two users each PUT `jira`, and each sees only
    their own `configured` state and row; member PUT `bedrock` 403; admin PUT `bedrock` creates a
    SYSTEM row.
- MUST scope agent sync by session owner (D21).
  - AC: `tests/test_agent_sync_api.py`: a session owned by A gets A's `jira` and the system
    `bedrock`; a session owned by B gets B's or absent; a session with NULL owner gets absent for
    user providers.
- MUST bind OAuth flows to the user who started them and write the callback's tokens to that
  user's row; non-dynamic providers take `client_id`/`client_secret` from `oauth_clients` (D16);
  notion keeps its discovered endpoints and registration in the user's row.
  - AC: `tests/test_orchestrator_auth_oauth.py`: user A starts google login, the callback
    (no login cookie) stores tokens in A's row only, without client fields; the token endpoint
    receives `client_secret` from `oauth_clients`; user B polling A's flow gets 404;
    `tests/test_orchestrator_auth_discovery.py`: notion's registration lands in the user's row.
- MUST refresh expiring OAuth credentials for every user row with a refresh token, each in its own
  transaction (D20), one failure not stopping the rest.
  - AC: `tests/test_credential_refresh.py`: two users' expiring rows both refresh; one provider
    error leaves the other refreshed; a row not near expiry is untouched.
- MUST provide admin management of OAuth clients (`GET /api/auth/clients`,
  `PUT/DELETE /api/auth/clients/{provider}` with `{client_id, client_secret?}`), never returning
  `client_secret`.
  - AC: test: admin PUT then GET shows `client_id` and `has_secret: true`; member 403.
- MUST title Kiro sessions with the owner's `kiro` key and Bedrock/OpenAI titles with the system
  rows (D28).
  - AC: `tests/test_kiro_titles.py`/`tests/test_session_titles.py`: the key passed to the Kiro run
    is the owner's; no owner key gives the existing no-key error.
- MUST serve the `/auth` credentials page per D26.
  - AC: `tests/test_web_auth_status.py`: a member sees their user providers with forms and system
    status without forms; a POST saves the caller's static credential and 303s to `/auth`; the
    page never contains a stored secret value; an admin sees system forms and OAuth clients.

Access

- MUST enforce D22 on every session route and D23 on insights.
  - AC: `tests/test_session_access.py` (new): a member gets 404 for another user's session on GET,
    PATCH, DELETE, `/events`, `/metrics` and `/sessions/{id}/live`, and the stream WebSocket is
    closed with 4004; an admin non-owner gets the same on those routes but 200 on
    `/sessions/{id}` with no live-follow attribute; `GET /api/sessions` and the feed snapshot
    list only the caller's sessions; a member gets 403 on `/insights`.

Docs

- MUST update `docs/auth-credentials.md` (storage, scope, key, security model), `docs/login.md`
  (setup key step, `/admin/key`, roles, ownership), `docs/architecture.md` (persistence and route
  tables), `docs/plugins.md` (`credential.scope`), `docs/config.md` (`ARCHIE_CREDENTIALS_KEY`)
  `docs/kiro.md` and `README.md`, the docstrings that describe the store
  (`shared/src/archie_shared/agent_sync.py`, `agent/src/archie_agent/host_config.py`,
  `orchestrator/src/archie_orchestrator/agent_api.py`), and reword the Kiro harness's no-key
  message.
  - AC: `rg -n "credentials\.yaml" docs README.md agent orchestrator shared cli` finds only
    the import, the legacy warning, the host-file guard and their docs; the route tables list the
    new routes.

Out of scope: A4 (access tokens only to agents, dropping env projection, log redaction audit),
removing the `~/.nexus` mount (accepted risk), orchestrator-to-agent auth and Docker network
isolation, read-only `agent/`/`persona/` mounts, key rotation command, user management UI, member
insights, config in the database, `/api/metrics` and `/api/workspaces` aggregates per user.

## Design

### Overview

A module-level key holder, loaded by `archie serve` or by the setup pages, feeds a `SecretBox` that
encrypts credential fields, OAuth client secrets and TOTP secrets into `archie.db`. A
`CredentialStore` replaces the YAML store for every orchestrator reader and writer and resolves
each provider to the system row or the owner's row. Access checks put each session behind its
owner and system management behind `ADMIN`.

### Stack

- `cryptography` (new direct dependency of `orchestrator`, `cryptography>=50,<51`; already locked
  at 50.0.1 through `mcp`): `AESGCM`. Rejected: PyNaCl (new package).
- Reused: sqlite3 and the `store.py` migration pattern, Starlette, Jinja2, msgspec, click.

### Code structure

Orchestrator (`orchestrator/src/archie_orchestrator/`):

- `crypto.py` (new): `generate_key() -> str`, `parse_key(text) -> bytes` (raises `KeyFormatError`),
  `key_id(key)`, `SecretBox(key)` with `encrypt(plaintext: str, aad: str) -> str` and
  `decrypt(value: str, aad: str) -> str` (raises `DecryptError`), `is_encrypted(value)`, and the
  holder `set_key(key: bytes | None)`, `box() -> SecretBox | None`.
- `credential_store.py` (new): `CredentialStore(db, box_source=crypto.box)` with
  `get(provider, owner_id) -> dict | None` (routes by provider scope), `put(provider, owner_id,
  fields)`, `merge(provider, owner_id, update: Callable[[dict | None], dict])` (D20),
  `delete(provider, owner_id)`, `refreshable(before) -> list[(provider, owner_id)]`,
  `oauth_client(provider)`, `put_oauth_client`, `delete_oauth_client`; module functions
  `key_state(db) -> "none" | "present"`, `verify_key(db, key)`, `write_key_check(conn, box)`,
  `encrypt_totp_secrets(conn, box)`, `import_legacy(conn, box, owner_id, config)`,
  `reset_key(db)`. Raises `CredentialsLocked` when no key is loaded.
- `store.py`: `_migration_6`; `migrate` chmods the file; `SessionStore.owner_of(id)`;
  `session_for_token_hash` returns `(session_id, owner_id)`.
- `users.py`: `UserStore(db, box_source=crypto.box)` encrypts on write when a key is loaded,
  decrypts in `_user`; `create_first_admin(..., key: bytes | None = None, on_create:
  Callable[[sqlite3.Connection, str], None] | None = None)` writes the check value and calls
  `on_create(conn, user_id)` in its transaction. The setup handler passes
  `functools.partial(import_legacy, box=..., config=config_source.latest())` as `on_create`, so
  `users.py` needs no config access.
- `login_state.py`: `PendingKey` (key, expires_at) in `LoginState.pending_keys`, 10-minute TTL;
  `PendingEnrolment.key_ref`.
- `login_web.py`: setup key step, `POST /setup/key` (added to `PUBLIC_PATHS` and
  `FORM_POST_PATHS` in `access.py`); new `admin_web.py` for `/admin/key`.
- `access.py`: `require_admin`; the no-key redirect for admin page requests (D12).
- `auth.py`: `AuthService(source, credentials: CredentialStore)`; methods take the caller (`User`)
  or `owner_id`; `AuthFlow.user_id`; oauth client methods.
- `credential_refresh.py`: iterate `CredentialStore.refreshable`.
- `agent_api.py`: owner-aware `answer_sync`.
- `titles.py`, `kiro_titles.py`, `tracker.py`: D28; tracker `_owners`, `owner_of`, feed filter.
- `api.py`, `proxy.py`, `web.py`, `insights_web.py`, `pages.py`: access checks; credential
  routes; `/auth` page routes.
- `templates/auth_status.html` (rewritten), `templates/login/setup_key.html` (new, used by both
  setup and `/admin/key`).
- `cli/src/archie_cli/cli.py`: `serve` key loading and `--reset-key`, between
  `serve_config_error` and the listener probes.

Shared and plugins: `CredentialSpec.scope` (`shared/.../plugins/manifest.py`), forwarded by
`provider_from_manifest` (`shared/.../plugins/credentials.py`) to `StaticProvider`/`OAuthProvider`
(`shared/.../credentials/providers.py`, bedrock `scope="system"`); `CredentialStatus.scope`
(`shared/.../credentials/api.py`); `plugins/openai/plugin.yaml` `scope: system`. Shared
`credentials/store.py` keeps only `store_path` and `load_store`; `credentials/__init__.py` stops
exporting the removed functions and `refresh_credential`; `runtime_environment`'s `lookup` becomes
a required argument (its only production caller, `agent/.../exec/tools/_runtime_env.py:57`,
already passes one).

Tests: `tests/conftest.py` gains an autouse fixture that loads a fixed test key into the holder
(and clears it after); a new `tests/credential_fakes.py` helper `seed_credential(provider, fields,
owner_id=TEST_ADMIN_ID)` migrates the temp home's `archie.db` and writes through `CredentialStore`,
replacing YAML seeding and the removed store functions; `session_fakes.make_tracker` sets
`owner_id` to `TEST_ADMIN_ID` on the rows it saves. The root `conftest.py` `FileSource.sync` calls
`answer_sync` with a lookup over a `CredentialStore` on the temp home's migrated `archie.db`, owner
`TEST_ADMIN_ID` and the test key, so agent tests (`test_host_config.py`, `test_local_api.py` and
others) seed with `seed_credential`. `tests/test_credential_store.py` keeps only the `load_store`
tests; store and migration tests go in the new `tests/test_credential_db.py`.

### Data model

```sql
CREATE TABLE credentials (
  scope       TEXT NOT NULL CHECK (scope IN ('SYSTEM', 'USER')),
  owner_id    TEXT NOT NULL DEFAULT '',     -- '' for SYSTEM, a user_id for USER
  provider    TEXT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('static', 'oauth')),
  secret      TEXT NOT NULL,                -- encrypted JSON object of the fields
  expires_at  TEXT,                          -- copied from OAuth fields, for refresh and status
  has_refresh INTEGER NOT NULL DEFAULT 0,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (scope, owner_id, provider),
  CHECK ((scope = 'SYSTEM') = (owner_id = ''))
);
CREATE TABLE oauth_clients (
  provider   TEXT PRIMARY KEY,
  client_id  TEXT NOT NULL,
  secret     TEXT,                           -- encrypted client_secret; NULL for public clients
  updated_at TEXT NOT NULL
);
```

`meta` rows: `credentials_key_id`, `credentials_key_check`. Lifecycle: rows are created by
import, API/page writes and OAuth completion; replaced in place; deleted by DELETE routes and
`--reset-key`. No foreign keys (plan 100 D4).

### Data flow

- Start with a key: `serve` -> `key_state(db) == "present"` -> env or prompt -> `verify_key` ->
  `crypto.set_key` -> uvicorn -> lifespan -> `CredentialStore` reads use `crypto.box()`.
- Fresh setup: `GET /setup` creates `PendingKey` -> `POST /setup/key` confirms -> `POST /setup`
  -> `POST /setup/enrol` -> `create_first_admin(key=)` writes everything -> `crypto.set_key`.
- Sync: agent token -> `(session_id, owner_id)` -> `lookup(provider)` -> system or owner row ->
  version hash -> response (unchanged wire shape).
- OAuth: `POST /api/auth/login/{p}` records `user_id` in the flow -> provider -> public callback
  -> `find_flow` -> token exchange -> `merge` into the flow user's row.

### Error handling

- No key loaded: `CredentialsLocked` -> API 503 `{"error": "credentials key not set up"}`, sync
  `credential_errors`, refresh loop skips the cycle with a debug log, titles fail as "no key".
- `DecryptError` on a row: status `needs_reauthentication`; sync `credential_errors[name]`; the
  refresh loop logs and continues.
- Import: any error rolls back the whole transaction and leaves `credentials.yaml` in place; the
  page shows the error and nothing is stored. Deleting the file after commit: a failure is logged
  and shown on the result page.

### Non-functional

- Secrets never appear in responses, logs, URLs or templates after entry; key pages send
  `Cache-Control: no-store` and use `autocomplete="off"`.
- `ARCHIE_CREDENTIALS_KEY` is removed from `os.environ` before any subprocess runs
  (`docker.py:189` and `kiro_titles.py:238` pass the full environment to children).

### Config / infra

- Env var `ARCHIE_CREDENTIALS_KEY`. New flag `archie serve --reset-key`. Migration 6.

## Milestones

### [x] M1 — Key lifecycle on an existing install, with encrypted TOTP secrets

- **Approach:** add `cryptography` to `orchestrator/pyproject.toml` and lock. Write `crypto.py`
  and the key-check/reset parts of `credential_store.py`; `_migration_6` (both tables) and the
  chmod in `store.py` (follow `_migration_5`). `serve` loads and verifies the key per D8, using
  the TTY check pattern in `cli/src/archie_cli/auth.py:96-121`. `UserStore`
  encrypts/decrypts TOTP via `crypto.box()`. New `admin_web.py` with `GET/POST /admin/key` and
  `templates/login/setup_key.html` (follow `login_web._page`); completion runs
  `write_key_check` + `encrypt_totp_secrets` in one `BEGIN IMMEDIATE` transaction. Add
  `require_admin` to `access.py`. `--reset-key` is M2; credential import, the D12 redirect and the
  503 mapping are M3. ⚠️ `_lookup`
  calls `user_for_token`, which decrypts `totp_secret` in `_user`: make decryption lazy-safe for
  legacy plaintext and a missing key (return the stored value unchanged when it isn't `v1.`).
  ⚠️ Serve tests assert `_serve_servers` kwargs exactly; don't add kwargs.
- **Test seam:** `crypto` functions; `archie serve` via `CliRunner` with `_serve_servers`
  patched; `/admin/key` and `/login` over ASGI (`real_auth`); `UserStore`.
- **Edge cases:** malformed key -> exit 1; key with surrounding whitespace -> accepted; pending
  key expired -> page restarts with a new key; second admin completing after the first -> 409 page
  "a key already exists".
- **Deliverable:** an admin sets up a key at `/admin/key`; TOTP secrets are ciphertext; restarting
  `serve` needs the key.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider tests/test_crypto.py
  tests/test_credential_db.py tests/test_admin_key.py tests/test_users.py
  tests/test_login_web.py tests/test_access.py tests/test_orchestrator_cli.py` passes (the M1 ACs).
- **Outcome:** `crypto.py`, key-check functions in `credential_store.py`, migration 6 with
  0600, `serve` key loading (`_load_credentials_key` in `cli.py`), encrypted TOTP in `UserStore`,
  `/admin/key` in new `admin_web.py`, `require_admin`. Verify files plus `test_session_store.py`:
  326 passed; `ruff check .` clean.

### [x] M2 — Key step in fresh-install setup, and `--reset-key`

- **Approach:** in `login_web.py`, `GET /setup?token=` creates a `PendingKey` and renders
  `setup_key.html`; `POST /setup/key` checks token, pending id and the pasted key
  (`hmac.compare_digest` on the parsed bytes) and renders `setup.html` with a hidden `key_ref`;
  `/setup` and `/setup/enrol` carry it; `create_first_admin(key=)` writes the check value and the
  encrypted secret in its existing transaction; on success `crypto.set_key`. Add `/setup/key` to
  `PUBLIC_PATHS` and `FORM_POST_PATHS`. Credential import joins this transaction in M3 (through
  `on_create`). `--reset-key` in `serve` per D13, using `reset_key(db)` after `store.migrate`.
- **Test seam:** ASGI requests to `/setup*` (`real_auth`, helpers in `tests/test_login_web.py`);
  `archie serve --reset-key` via `CliRunner`.
- **Edge cases:** wrong pasted key -> 400, same key shown again; every `setup.html` and
  `enrol.html` render in the flow, including the 400 and username-taken re-renders
  (`login_web.py:213-219`, `268-278`), carries `key_ref`; missing or expired `key_ref` at
  `/setup` or `/setup/enrol` -> 303 `/setup`; abandoned flow -> no `meta` row.
- **Deliverable:** a fresh install sets the key during setup and never stores plaintext TOTP;
  `--reset-key` recovers from a lost key.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_login_web.py tests/test_users.py tests/test_orchestrator_cli.py
  tests/test_credential_db.py` passes.
- **Outcome:** setup key step (`GET /setup`, `POST /setup/key`, `key_ref` on every render),
  `create_first_admin(key=, on_create=)`, `reset_key` and `serve --reset-key`. Verify files plus
  admin key, access, device flow, logout and crypto tests: 403 passed; `ruff check .` clean.

### [x] M3 — Credentials in the database, scoped per user

- **Approach:** `CredentialStore` get/put/merge/delete/refreshable, plus
  `typed(provider, owner_id)` returning the struct via `models.to_credential` for callers that
  used `get_credential`'s typed result (`titles.py`, `kiro_titles.py`, `auth.py`);
  `CredentialSpec.scope` and provider `scope`; `import_legacy` per D19, called by `/admin/key`
  (M1) and `create_first_admin` (M2) through `on_create`, then the file deletion; in this
  milestone google/slack records import whole into the user row (M4 splits out the client).
  `AuthService(source, credentials)` moves every path onto the store, acting for an owner:
  `status(name, user)`, `providers(user)`, `replace_static`, `delete`, `start_login(name,
  redirect_uri, user)` with `AuthFlow.user_id`, `complete` merging into the flow user's row,
  discovery/registration merges into the caller's row, `refresh(name, owner_id)`;
  `credential_refresh` iterates `refreshable`. `api.py` auth handlers pass
  `access.current_user`, check `require_admin` for system writes and map `CredentialsLocked` to
  503; `web._auth_status_data` passes `access.current_user(request)` (the page itself is M6);
  `CredentialStatus.scope`; `agent_api` owner-aware sync (D21). Owner lookup for titles and sync:
  `SessionStore.owner_of`, tracker `_owners` (filled in `create` and `start`) and
  `tracker.owner_of` (D24), reused by M5; titles per D28; remove the shared YAML write functions and
  `refresh.py`'s `refresh_credential`, and the `__init__.py` exports; D30 warning; the D12
  redirect in `access.py`. Move test seeding to `seed_credential`; test-key fixture in
  `tests/conftest.py`; `make_tracker` owners; `FileSource` per Code structure.
- **Test seam:** `/api/auth/*` and `/api/agent/sync` over ASGI; `CredentialStore`; `Titler`.
- **Edge cases:** unknown provider in the file -> imported as a USER row with its raw fields,
  `kind` `static`, `expires_at` NULL, `has_refresh` 0; invalid YAML -> import
  fails, nothing stored, file kept; decrypt failure -> `needs_reauthentication`.
- **Deliverable:** every credential is stored encrypted per user or system, OAuth logins and
  refresh act for their user, sessions get only their owner's, and the import moves an existing
  `credentials.yaml` into the database.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_credential_store.py tests/test_orchestrator_credentials.py
  tests/test_agent_sync_api.py tests/test_session_titles.py tests/test_kiro_titles.py
  tests/test_admin_key.py tests/test_host_config.py tests/test_local_api.py
  tests/test_plugin_manifest.py tests/test_providers.py tests/test_plugin_credentials.py
  tests/test_credentials_runtime.py tests/test_plugin_enabled.py tests/test_runtime_env_live.py
  tests/test_host_file_guard.py tests/test_openai_api.py tests/test_kiro_credits.py
  tests/test_orchestrator_config_reload.py tests/test_login_web.py
  tests/test_orchestrator_auth_oauth.py tests/test_orchestrator_auth_discovery.py
  tests/test_orchestrator_routes.py tests/test_credential_refresh.py tests/test_kiro_harness.py
  tests/test_web_auth_status.py` passes, and `rg` from the Credentials requirement finds no store
  use.
- **Outcome:** `CredentialStore` and `import_legacy` in `credential_store.py`; provider `scope`;
  `AuthService`, refresh loop, owner-scoped sync, titles and the D12 redirect/503 on the store;
  shared YAML writers removed. Verify list: 618 passed (1 pre-existing hang deselected); full
  suite run by the implementor: 6391 passed; the `rg` finds only `_reset_credentials_key`
  (a name, not store use); `ruff check .` clean.

### [x] M4 — Admin-managed OAuth clients, token-only user rows

- **Approach:** `start_login` and `refresh` take `client_id`/`client_secret` per D15/D16 from
  `oauth_clients` for providers without `server_url`; `complete` and `refresh` write only token
  fields to the user row for those providers; `import_legacy` splits google/slack per D19;
  `flow_status` returns 404 for another user's flow; oauth client routes in `api.py` (admin).
  Notion keeps its discovery and registration in the user row (already so from M3).
- **Test seam:** `/api/auth/login|flow|refresh|clients` and `/auth/callback/{p}` over ASGI with an
  `httpx.MockTransport` token endpoint (follow `tests/test_orchestrator_auth_oauth.py`);
  `refresh_expiring_credentials`.
- **Edge cases:** no client configured -> 400 message (D16); callback for a flow whose user was
  disabled -> tokens still stored for that user (flow already authorised); refresh with no
  refresh token -> skipped.
- **Deliverable:** admins set the OAuth clients once; each user's Google/Slack row holds only their
  tokens; one user can't see another's login flow.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_orchestrator_auth_oauth.py tests/test_orchestrator_auth_discovery.py
  tests/test_credential_refresh.py tests/test_orchestrator_routes.py` passes.
- **Outcome:** `oauth_clients` store methods, admin client routes (`GET/PUT/DELETE /api/auth/clients`),
  admin client used for google/slack login and refresh, token-only user rows, import split, 404
  for another user's flow. M4 and M5 test files together: 689 passed; ruff clean.

### [x] M5 — Session ownership and admin-only insights

- **Approach:** reuse M3's `tracker.owner_of`; add `list(owner_id=)`, `subscribe_feed(owner_id=)`;
  one helper
  `_owned(request, session_id) -> bool` in `api.py` reused by `proxy.py` and `web.py`. Apply D22
  to these routes:
  - owner-only: `api.session_get`, `api.session_patch`, `api.session_delete`
    (`GET/PATCH/DELETE /api/sessions/{id}`), `api.get_session_metrics`
    (`GET /api/sessions/{id}/metrics`), `proxy.proxy_events` (`GET /api/sessions/{id}/events`),
    `proxy.proxy_stream` (WS `/api/sessions/{id}/stream`, checked before accept),
    `web.session_live` (`GET /sessions/{id}/live`);
  - caller's sessions only: `api.sessions_get` (`GET /api/sessions`), `api.sessions_feed`
    (`GET /api/sessions/feed`, snapshot and updates), `web.sessions_page` (`GET /`);
  - admins all, members own: `web.session_list_page` (`GET /sessions`), `web.session_detail_page`
    (`GET /sessions/{id}`; non-owner admin: `active` false and no `title_if_untitled`);
  - admin-only: every `insights_web` page (`/insights`, `/insights/sessions`,
    `/insights/sessions/{id}` and the other `/insights/*` routes), via `require_admin`.
- **Test seam:** ASGI requests acting as a MEMBER and a second ADMIN (patch `access.resolve_user`
  in the test, as `tests/conftest.py` does).
- **Edge cases:** session with NULL owner -> owner-only routes 404 for everyone, log viewer for
  admins only; log file with no row -> admins only.
- **Deliverable:** users only reach their own sessions; admins read every log but cannot interact.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_session_access.py tests/test_sessions_api.py tests/test_sessions_feed.py
  tests/test_orchestrator_ws_proxy.py tests/test_web_session_list.py
  tests/test_web_session_detail.py tests/test_web_session_live.py tests/test_web_insights.py`
  passes.
- **Outcome:** owner checks via `access.owns_session` on every listed route, owner-filtered lists and
  feed (`tracker.list/subscribe_feed(owner_id=)`, `SessionStore.owned_by`), admin/member log viewer,
  admin-only insights. M4 and M5 test files together: 689 passed; ruff clean.

### [x] M6 — Credentials page and docs

- **Approach:** rewrite `templates/auth_status.html` and `web.auth_status_page` per D26; page
  routes `POST /auth/credentials/{provider}`, `POST /auth/credentials/{provider}/delete`,
  `POST /auth/clients/{provider}`, `POST /auth/clients/{provider}/delete` in `pages.py`, parsing
  with `login_web._form`; keep the existing OAuth connect/refresh script. Field inputs are
  `type=password` for names containing token/secret/password/key (match
  `cli/src/archie_cli/auth.py` `_is_secret_field`). Reword the Kiro harness message; update the docs
  listed in the Docs requirement.
- **Test seam:** ASGI page requests (`tests/test_web_auth_status.py`).
- **Deliverable:** users and admins manage credentials in the web client.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_web_auth_status.py tests/test_kiro_harness.py` passes; the Docs `rg` matches only what
  the Docs AC allows; browser check of `/auth` as admin.
- **Outcome:** credentials page in new `credentials_web.py` with the four POST routes,
  Credentials nav link, Insights link hidden for members, Kiro no-key message, docs and
  docstrings. Focused files: 241 passed; the full suite exposed four tests broken by M5's
  ownership rules (unowned fixtures and the old not-found text), fixed here: 31 passed. Browser
  check is done in review.

## Deviations

- M1: the key-creation transaction (`create_key`) lives in `admin_web.py`, not
  `credential_store.py`; `PendingKey` records the admin it was shown to, so another admin can't
  confirm it; key creation turns on `secure_delete` and checkpoints the WAL so old plaintext TOTP
  pages don't linger; an undecryptable TOTP secret fails the code check instead of raising.
- M4: an unknown or expired flow still answers 400 (only another user's flow is 404); client
  routes answer 404 for unknown/disabled providers and 400 for static or dynamic ones; completion
  keeps the stored refresh token when the provider returns none.
- M5: the ownership helper is `access.owns_session` (not `api._owned`), because `api.py` imports
  `proxy.py`; unknown sessions now answer the same `{"error": "session not found"}` as foreign ones,
  so a 404 doesn't reveal that a session exists.
- M6: the page handlers live in a new `credentials_web.py` rather than `web.py`; saving a static
  credential needs every field (stored values are never pre-filled); the 303 notice is
  `?ok=|error=<code>&provider=<p>` rendered from fixed texts.

## Risks

- Many tests seed credentials through `credentials.yaml` or the removed store functions (11
  files seed, 6 patch `get_credential`); moving them is a large mechanical part of M3.
- System credentials (Bedrock, OpenAI) still reach every container (accepted).
- The `~/.nexus` mount lets a container write `archie.db` (accepted until the mount is removed):
  it can change `sessions.owner_id` or insert `user_sessions` rows, so per-user isolation holds
  only once the mount is gone.

## Review

- Plan review pass 1: 2 ❌, 6 ⚠️, 8 ℹ️, all accepted and fixed. ❌ TOTP writes with no key: plaintext
  while no key exists, encrypted by key creation (TOTP requirement). ❌ M5 route list: listed
  explicitly by module. ⚠️ M1 size: `--reset-key` moved to M2, the D12 redirect and 503 to M3.
  ⚠️ `test_admin_key.py` ACs split by milestone. ⚠️ M3 Verify now lists every test file that
  imports the removed functions plus the manifest/provider tests. ⚠️ Context path fixed to
  `/admin/key`. ⚠️ serve before migration: `key_state` tolerates a missing DB or row;
  `--reset-key` migrates first. ⚠️ fresh setup also deletes `credentials.yaml`. ℹ️ new files
  marked; migration tests in new `test_credential_db.py`; `on_create` callback supplies config to
  the import; `runtime_environment` lookup required and `__init__` exports listed;
  `_is_secret_field`; `FileSource` spelt out; docs AC file list widened.
- Plan review pass 2: 1 ❌, 4 ⚠️, 3 ℹ️, all accepted and fixed. ❌ M3 removed store functions that
  OAuth paths still used: all `AuthService` paths, flow `user_id`, per-owner refresh and
  `refreshable` moved into M3; M4 now covers only OAuth clients and token-only rows. ⚠️ M3 Verify
  lists the OAuth, routes, refresh, Kiro harness and auth page tests; `/auth` passes the caller from
  M3. ⚠️ owner lookup moved to M3. ⚠️ unknown-provider row columns stated. ⚠️ `key_ref` on every
  setup render. ℹ️ `typed()` conversion named; M1 wording; M6 Verify wording. Stopped after two
  passes.
- Code review round 1: `general` and `risk` (risk run because the diff touches secrets,
  encryption, auth, roles and SQL). Fixed: ⚠️ CLI dropped the new 503/403 error bodies (now shown
  via `_response_error`); ⚠️ a new `CredentialStore` per sync ran `migrate` under the blocking
  `archie.db.lock` flock (now migrates only on an outdated schema, and sync reuses one store);
  ℹ️ a plaintext TOTP secret could be written between key commit and holder load
  (`set_totp_secret` now refuses plaintext when a check value exists, in one transaction, and
  enrolment shows a retryable 503); ℹ️ Kiro titles now fall back to `KIRO_API_KEY` on
  `CredentialsLocked`/`DecryptError` (answers the general ❓); ℹ️ `delete` checks the key first;
  ℹ️ one shared `is_secret_field` and one `access.may_write_provider` rule; ℹ️ stale
  `host_config.py` docstrings; ❓ OAuth client form with an empty secret now keeps the stored
  secret (API PUT still replaces). Rejected: setup's failed `credentials.yaml` deletion is only
  logged, not shown, because setup ends in a login redirect and the D30 start-up warning repeats
  it; caching unowned sessions in `_owners` would miss the first-admin backfill, and the cost is
  one store read per feed update for unowned live sessions only. No ❌, so no second round.
- Merge risk: High: key creation imports `credentials.yaml` and then deletes the only plaintext
  copy, and every credential and session read now goes through new owner checks, so an import or
  scoping bug would lose credentials or hide them from sessions; this is limited by the import
  running in one transaction that keeps the file on any error, tests for each mapping and
  ownership route, and credentials being re-enterable from the new page.

## Outcome

Delivered A1-A3: an AES-256-GCM credential store in `archie.db` with the key supplied at start-up
(web setup creates it; `/admin/key` for existing installs; `--reset-key` recovery), encrypted TOTP
secrets, system/user credential scopes with owner-scoped agent sync, admin-managed OAuth clients,
session-ownership and admin checks on every session and insights route, and the `/auth`
credentials page with docs. Evidence: the full suite after the review fixes passed (implementor
run: 6497 passed, 1 pre-existing hang deselected; my focused re-run of the touched files: 541
passed); `ruff check .` clean; `ruff format --check` reports only the pre-existing
`persona/skills/python/assets/output.py`; browser check of `/auth` and the setup key step on a
throwaway home. Not verified: a real OAuth round trip with Google, Slack or Notion (mock token
endpoints only), and the import against a real `credentials.yaml`.

PR: https://github.com/simon-downes/archie-nexus/pull/51
CI: none (no checks configured on the repository)

## Follow-ups

- A4: agents receive access tokens only; no env projection of secrets; log redaction audit.
- Orchestrator-to-agent auth, isolated Docker network, read-only `agent/` and `persona/` mounts.
- Remove the read-write `~/.nexus` mount.
- Config in the database (separate build).
- Per-member insights; per-user `/api/metrics` and `/api/workspaces` aggregates.
- `archie credentials rotate-key`.
- Members still see aggregate cost in `/api/metrics` and live counts in `/api/workspaces`.
