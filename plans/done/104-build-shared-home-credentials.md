# 104 — Home credentials and shared session access

Status: done
Branch: build-it/104-shared-home-credentials (base: main @ 77c3f66)
Built on: build-it/101-credentials-store @ 8bcffb2 (main..HEAD includes plan 101's commits)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/104-shared-home-credentials

## Objective

Plan 101 (PR #51, not merged) encrypted credentials into `archie.db`, but scoped them per user
and put every session behind its owner. That models several users with their own authority,
which the 2026-12-03 principle "one principal per home; operators log in individually" rules
out. When done, every credential belongs to the home, every session receives the home's
credentials, only an `ADMIN` writes credentials, and every logged-in user can see and drive
every session. `sessions.owner_id` stays as attribution only. The PR replaces #51 and carries
its commits.

## Context

The principle is in the brain at `projects/archie/nexus-roadmap/principles.md` (section "One
principal per home; operators log in individually") and `nexus-roadmap/operators.md`. In short:
a home acts with one principal's authority, a person or a team backed by bot identities.
Operators each have their own login and share that authority. `ADMIN` manages the home (key,
credentials, OAuth clients, operators); `MEMBER` operates sessions. A session acts as the home,
never as the operator who started it.

The user's summary of the change: "there are no user_credentials just credentials …
everything uses system creds, no restrictions on viewing/attaching to sessions", plus admin-only
credential writes (agreed in discussion).

This branch starts from the head of `build-it/101-credentials-store` (8bcffb2); read
`plans/done/101-build-credentials-store.md` for its design. Decisions in plan 101 that this
build reverses: D5 (associated data with scope and owner), D14 (system/user scopes), D19 (import
mapping by scope), D21 (sync by owner), D22 (owner-only session routes), D23 (admin-only
insights), D24 (owner map and owner-filtered feed), D27 (`/api/auth/*` acting on the caller's
rows), D28 (owner's Kiro key). Everything else in plan 101 stands: encryption, key lifecycle,
`--reset-key`, TOTP encryption, `oauth_clients`, D20 transactions, `archie.db` at 0600, the
`/auth` page, and binding an OAuth flow to the user who started it.

Codebase facts (at 8bcffb2):

- Scope lives in `shared/src/archie_shared/plugins/manifest.py` (`CredentialSpec.scope`),
  `shared/src/archie_shared/plugins/credentials.py`, `shared/src/archie_shared/credentials/
  providers.py` (`scope` fields, `is_system`, bedrock `scope="system"`),
  `shared/src/archie_shared/credentials/api.py` (`CredentialStatus.scope`), and
  `plugins/openai/plugin.yaml` (`scope: system`). The CLI (`cli/src/archie_cli/auth.py`) never
  reads `scope`.
- Owner-scoped credential code: `orchestrator/src/archie_orchestrator/credential_store.py`
  (`_place`, every method takes `owner_id`, `refreshable` returns pairs, `import_legacy`),
  `crypto.credential_aad`, `store._migration_6`, `auth.py` (`_owner`, `status_for`, `is_system`),
  `agent_api.py` (owner lookup), `credential_refresh.py`, `credentials_web.py`, `api.py` auth
  routes (`_system_write_refused`), `access.may_write_provider`, `admin_web.py` and
  `login_web.py` (import on key creation), `titles.py` (`_kiro_key(owner_id)`), `tracker.py`
  (titler call with `owner_id`).
- Owner-scoped session code: `access.owns_session` (used in `api.py`, `proxy.py`, `web.py`),
  owner filters in `tracker.list`/`subscribe_feed`/`FeedSubscription`, the tracker's `_owners`
  map and `owner_of`, `store.owned_by`/`owner_of`/the live-owners query, `web.py` list pages,
  `insights_web.py` `require_admin`.
- This home's `archie.db` is at `user_version` 5 and still has `credentials.yaml`: plan 101's
  migration 6 has not run on it.

## Baseline

- Check commands: `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider --deselect
  tests/test_kiro_harness.py::test_question_call_failed_by_kiro_clears_it`;
  `scripts/dev ruff check .`; `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync` in the worktree; no config copied.
- Setup leftovers: none (`.venv-archie` is gitignored).
- Failing before this work: `ruff format --check` reports `persona/skills/python/assets/output.py`
  (untouched here); `tests/test_kiro_harness.py::test_question_call_failed_by_kiro_clears_it`
  hangs in this container and is deselected. With that: 6497 passed in 6 minutes; ruff check clean.
- Not included: the user's untracked `plans/060-spec-container-aws-profiles.md` and
  `plans/070-build-nexus-plugins.md` in the main checkout.

## Decisions

| #   | Decision | Chosen | Rejected | Why | Source |
|-----|----------|--------|----------|-----|--------|
| D1  | Credential ownership | Every credential belongs to the home: one row per provider | Keep system/user scopes; per-operator credentials | Principle "one principal per home": a session acts as the home | user (discussion) |
| D2  | Who writes credentials | `ADMIN` only: static PUT/DELETE, OAuth login, manual refresh and removal, OAuth clients. Members read status | Members write their own; anyone writes | Writing a credential changes the home's authority | user (discussion) |
| D3  | Session access | Every logged-in user lists, views, streams, attaches to, renames, stops and deletes every session; insights for everyone | Owner-only (plan 101 D22); admin read-only | Operators share the principal's authority | user (discussion) |
| D4  | `sessions.owner_id` | Kept: written on create, backfilled at first-admin creation; read by nothing | Drop the column; expose as started-by now | Attribution is roadmap item 12 and needs a `shared/` wire change; keeping the write costs nothing | self |
| D5  | Schema change | Edit plan 101's unreleased migration 6 in place: `credentials(provider PRIMARY KEY, kind, secret, expires_at, has_refresh, updated_at)` | Migration 7 that collapses rows | Migration 6 never shipped (#51 unmerged; this home is at version 5); a migration 7 would carry a dead schema forever | self |
| D6  | Associated data | `credential|<provider>` | Keep `credential|<scope>|<owner>|<provider>` | No scope or owner left to bind; the provider still stops ciphertext moving between rows | self |
| D7  | `scope` in contracts | Remove `credential.scope` from the manifest schema, provider definitions, `is_system`, and `CredentialStatus.scope`; drop `scope: system` from `plugins/openai/plugin.yaml` | Keep the field, ignored | A field that means nothing invites drift back to per-user scope; the CLI never reads `CredentialStatus.scope` | self |
| D8  | Agent sync | Every session (owned or not) gets every credential it requests from the home rows; `session_for_token_hash` returns only the session id | Keep the owner in the lookup | D1; no owner-dependent behaviour remains | self |
| D9  | OAuth flows | Still bound to the admin who started them: another user polling the flow gets 404; the callback writes the home row | Unbound flows | Binding stops a second user reading someone else's flow state; it isn't an ownership of the credential | self |
| D10 | Import of `credentials.yaml` | Every provider becomes a home row with its fields; google/slack client fields still go to `oauth_clients` (plan 101 D19 otherwise unchanged). `admin_web.create_key` gains `import_legacy: bool` in place of `owner_id` (the production caller passes True; tests that today pass no owner pass False), so key creation never needs an owner | Keep the importing admin as owner | D1 | self |
| D11 | `/auth` page | One "Credentials" section listing every provider; forms only for admins; members see status only; "OAuth clients" stays admin-only | Keep "Your credentials" and "System" sections | D1, D2 | self |
| D12 | Kiro and model titles | Kiro titles use the home `kiro` row; `SessionTitler.generate` loses `owner_id` | Keep passing the owner | D1 | self |
| D13 | Owner plumbing for sessions | Remove `access.owns_session`, owner filters in `tracker.list`/`subscribe_feed`/`FeedSubscription`, the tracker `_owners` map and `owner_of`, `SessionStore.owned_by`/`owner_of` and the live-owners query, plus `SessionStore.owners()` (the live-owners query, used by the tracker) and `api._caller_id` | Keep them unused | Dead code that implies an isolation property the system no longer has | self |
| D14 | Unknown-session answer | Keep `{"error": "session not found"}` 404 and WebSocket close 4004 for sessions that don't exist | Revert to the texts before plan 101 | Clients and tests already use the 101 texts; only the owner condition goes | self |
| D15 | Plan 101's record | Add a line under its header: "Superseded in part by plan 104 (home credentials, shared session access)" | Leave untouched; rewrite it | Keeps 101 as the historical record while warning readers | self |
| D16 | PR shape | One PR against `main` carrying plan 101's commits and this build's; #51 is closed with a link to it | Stack a PR on #51's branch | The user asked to replace #51 and keep it for reference | user (discussion) |
| D17 | Dynamic OAuth registration (notion) | Stored in the home `notion` row; a later admin's login reuses the stored client and endpoints, and registers only when the row has no `client_id` (the existing `_dynamic_client` logic, without the owner) | Register per admin | One home, one client registration; matches how `_dynamic_client` already reuses stored metadata | self |
| D18 | Unowned sessions and Kiro titles | Titled with the home `kiro` key like any other session | Keep skipping them | D1: ownership no longer changes behaviour | self |

## Requirements

Credentials

- MUST store one `credentials` row per provider, with no scope or owner column, encrypted with
  associated data `credential|<provider>`.
  - AC: `tests/test_credential_db.py`: `PRAGMA table_info(credentials)` lists `provider, kind,
    secret, expires_at, has_refresh, updated_at` and `provider` is the primary key;
    `tests/test_crypto.py`: a value encrypted for one provider fails to decrypt with another
    provider's associated data.
- MUST give every session the home's credentials on agent sync, including a session with no
  owner.
  - AC: `tests/test_agent_sync_api.py`: sessions owned by user A, by user B and by nobody each
    receive the same stored `jira` fields and `bedrock`.
- MUST let only an `ADMIN` write credentials, through the API and the `/auth` page; members read
  status.
  - AC: `tests/test_orchestrator_credentials.py`: a member PUT or DELETE of `jira` and of
    `bedrock` answers 403 `{"error": "admin required"}` and changes nothing; an admin PUT of
    `jira` is visible as `configured` in a member's `GET /api/auth/status`.
  - AC: `tests/test_orchestrator_auth_discovery.py`: after one admin's notion login stores a
    registration in the home row, a second admin's login reuses its `client_id` and endpoints
    and the registration endpoint isn't called again (D17).
  - AC: `tests/test_orchestrator_auth_oauth.py`: a member starting an OAuth login or refresh gets
    403; an admin's google login stores tokens in the home row; another user polling that flow
    gets 404.
  - AC: `tests/test_web_auth_status.py`: a member's `/auth` shows every provider's state and no
    credential forms; a member POST to `/auth/credentials/jira` gets the 403 page; an admin sees
    forms and OAuth clients; no page contains a stored secret.
- MUST remove `credential.scope` from plugin manifests and provider definitions, and `scope`
  from `CredentialStatus`.
  - AC: `tests/test_plugin_manifest.py`: a manifest with `credential.scope` is rejected as an
    unknown key (as for any other unknown key); `rg -n "is_system|scope: system|provider\.scope\b|spec\.scope\b|scope=\"system\""
    shared orchestrator plugins cli` finds nothing.
- MUST import every provider in `credentials.yaml` into a home row on key creation (google/slack
  client fields to `oauth_clients`, as before).
  - AC: `tests/test_admin_key.py`: after key creation, `bedrock`, `jira`, `google` (tokens only)
    and an unknown provider each have a row, `oauth_clients` has google's client, and the file is
    gone.
- MUST refresh each expiring OAuth row once per provider, one failure not stopping the rest.
  - AC: `tests/test_credential_refresh.py`: two expiring providers both refresh; one provider
    error leaves the other refreshed.
- MUST title Kiro sessions with the home `kiro` key.
  - AC: `tests/test_kiro_titles.py` / `tests/test_session_titles.py`: the key passed to the Kiro
    run is the stored `kiro` key for a session owned by an admin, by a member and by nobody.

Sessions

- MUST give every logged-in user, member or admin, the same access to every session: list and
  feed include all sessions; GET, PATCH, DELETE, `/events`, `/metrics`, the stream WebSocket,
  `/sessions/{id}` with live follow and `/sessions/{id}/live` work for non-owners.
  - AC: `tests/test_session_access.py` (rewritten): a member gets 200 (or the WebSocket accepts)
    on each of those routes for an admin's session and for an unowned session; `GET
    /api/sessions`, the feed snapshot, the `/` page and the `/sessions` log list show both users'
    sessions; a member's `/sessions/{id}` for an admin's live session has live follow and an
    untitled one triggers a title; an unknown session still answers 404
    `{"error": "session not found"}` and close 4004.
- MUST open insights to every logged-in user.
  - AC: `tests/test_session_access.py` (replacing `test_insights_are_403_for_members`): a member
    gets 200 on `/insights`, and a member's page shows the Insights link (`templates/base.html`).
- MUST keep writing `sessions.owner_id` on create and at first-admin backfill.
  - AC: `tests/test_logout.py::test_post_sessions_records_the_logged_in_user_as_owner`, the
    owner backfill test in `tests/test_login_web.py`, and the owner tests in
    `tests/test_session_store.py` and `tests/test_users.py` still pass.

Docs

- MUST describe home credentials, admin-only writes, shared session access and `owner_id` as
  attribution in `docs/auth-credentials.md`, `docs/login.md`, `docs/architecture.md`,
  `docs/plugins.md` (no `credential.scope`), `docs/config.md`, `docs/kiro.md` and `README.md`
  where they mention scope, ownership or per-user credentials, and in module docstrings.
  - AC: `rg -n -i "per-user|per user|owner-only|owner's|system credential|credential\.scope|own
    credentials|their own|each user" docs README.md orchestrator/src shared/src agent/src plugins`
    finds no description of the old model. Lines expected to keep matching, because they are
    about logins or unrelated: `orchestrator/src/archie_orchestrator/login_state.py` (TOTP step
    per user), `shared/src/archie_shared/config.py` (`user_session_days`),
    `agent/src/archie_agent/exec/runner.py`, `agent/src/archie_agent/oom.py`,
    `agent/src/archie_agent/event_factory.py`, `agent/src/archie_agent/harness.py`,
    `agent/src/archie_agent/host_config.py` ("their own" unrelated to credentials),
    `docs/session-protocol-walkthrough.md`, `plugins/datadog/formatting.py`, and `docs/login.md`'s
    per-session agent token line; any other match is checked by hand and listed in M3's Outcome.
- MUST mark plan 101 as superseded in part (D15).
  - AC: the line is under the header of `plans/done/101-build-credentials-store.md`.

Out of scope: operator management (invite, disable, MFA reset), started-by on session
descriptors, routing questions to the starter (all roadmap item 12); plan 101's follow-ups (A4,
removing the `~/.nexus` mount, config in the database, key rotation).

## Design

### Overview

Collapse plan 101's two credential scopes into one set of home credentials keyed by provider,
make every credential write an admin operation, and delete the owner checks on session routes.
The encryption, key lifecycle and page structure from plan 101 stay; the change mostly removes
parameters, branches and tests.

### Code structure

- `shared/src/archie_shared/plugins/manifest.py`, `plugins/credentials.py`,
  `credentials/providers.py`, `credentials/api.py`: drop `scope` and `is_system`.
  `shared/src/archie_shared/agent_sync.py` and `agent/src/archie_agent/host_config.py`:
  docstrings only.
  `plugins/openai/plugin.yaml`: drop `scope: system`.
- `orchestrator/src/archie_orchestrator/store.py`: `_migration_6` creates the D5 table;
  remove `owned_by`, `owner_of` and the live-owners query if unused (D13);
  `session_for_token_hash` returns the session id.
- `crypto.py`: `credential_aad(provider)`.
- `credential_store.py`: methods take `provider` only (`get`, `typed`, `put`, `merge`, `delete`);
  `refreshable` returns provider names; `import_legacy(conn, box, config)` without an owner.
- `auth.py`: `AuthService` acts on the home row; remove `_owner`/`is_system`/owner arguments;
  flows keep `user_id` for the poll check (D9).
- `access.py`: remove `may_write_provider` and `owns_session`; callers use `require_admin` for
  credential writes.
- `api.py` and `credentials_web.py` each have their own `_system_write_refused`; both become
  `require_admin` checks. With `templates/auth_status.html`: admin-only writes, one
  credentials section (D11); session routes without owner checks; lists without owner filters.
- `agent_api.py`, `credential_refresh.py`, `admin_web.py`, `login_web.py`, `titles.py`,
  `kiro_titles.py` (docstring), `tracker.py`, `proxy.py`, `web.py`, `insights_web.py`: follow the
  removals above.
- Tests: update the files that exercise these paths; rewrite `tests/test_session_access.py` to
  assert shared access (D3).

### Data model

`credentials` (migration 6, edited in place):

| Column | Type | Notes |
|---|---|---|
| `provider` | TEXT, primary key | provider name |
| `kind` | TEXT NOT NULL, `static` or `oauth` | unchanged |
| `secret` | TEXT NOT NULL | `v1.<key_id>.<b64>`, associated data `credential|<provider>` |
| `expires_at` | TEXT, optional | unchanged |
| `has_refresh` | INTEGER NOT NULL DEFAULT 0 | unchanged |
| `updated_at` | TEXT NOT NULL | unchanged |

`oauth_clients` unchanged.

### Non-functional

- Every credential now reaches every session that requests it. In a personal home this equals
  plan 101's behaviour for its one user; in a team home it is the intended model (D1).
- Member writes are refused before any store access (403 from `require_admin`).

## Milestones

### [x] M1 — Home credentials with admin-only writes

- **Approach:** remove credential scope end to end as in Code structure: shared contracts,
  migration 6, associated data, `CredentialStore`, `AuthService`, agent sync, refresh loop,
  import, titles, API auth routes and the `/auth` page with its template. Replace
  `may_write_provider` with `require_admin` on every credential write route (API and page). Keep
  the flow-poll check of plan 101 M4. Follow the existing early-return `require_admin` pattern in
  `api.py` (`/api/auth/clients` routes). Update the tests listed in the Credentials requirements
  and every other test that passes `owner_id` to the credential store, seeds per-user rows or
  fakes owner-taking signatures: `tests/credential_fakes.py`, `tests/conftest.py`,
  `tests/session_fakes.py` (fake titler), `tests/test_orchestrator_cli.py` (direct
  `credentials` insert), `tests/test_plugin_enabled.py` and
  `tests/test_orchestrator_config_reload.py` (fake `refresh(name, owner_id)` and pair
  assertions), `tests/test_session_title_tracking.py` (titler owners).
- **Test seam:** ASGI requests to `/api/auth/*`, `/auth`, `/api/agent/sync`; `CredentialStore`
  and `crypto` unit tests; manifest loading.
- **Edge cases:** member POST to a page route → 403 page; no key loaded → existing 503 paths
  unchanged; legacy `credentials.yaml` with an unknown provider → imported as a home row.
- **Deliverable:** every session receives the home's credentials, and only admins change them.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider tests/test_crypto.py
  tests/test_credential_db.py tests/test_credential_store.py tests/test_agent_sync_api.py
  tests/test_orchestrator_credentials.py tests/test_orchestrator_auth_oauth.py
  tests/test_orchestrator_auth_discovery.py tests/test_orchestrator_oauth_clients.py
  tests/test_credential_refresh.py tests/test_admin_key.py tests/test_login_web.py
  tests/test_web_auth_status.py tests/test_plugin_manifest.py tests/test_providers.py
  tests/test_kiro_titles.py tests/test_session_titles.py tests/test_cli_auth_status.py
  tests/test_orchestrator_cli.py tests/test_plugin_enabled.py
  tests/test_orchestrator_config_reload.py tests/test_session_title_tracking.py` passes, and the
  `rg` in the scope requirement finds nothing.
- **Outcome:** one `credentials` row per provider (migration 6 edited), `credential_aad(provider)`,
  provider-only `CredentialStore`, `AuthService` on the home row (`status_for` folded into
  `status`), agent sync from home rows for every session, refresh by provider name,
  `create_key(import_legacy=)`, Kiro titles from the home key, notion registration reused from
  the home row; `scope`/`is_system` removed from shared contracts and the openai manifest;
  `require_admin` on every credential write (API and page), `may_write_provider` and both
  `_system_write_refused` gone; `/auth` has one Credentials section with forms for admins only.
  Also updated `test_credentials_runtime.py`, `test_kiro_credits.py`, `test_kiro_harness.py`,
  `test_runtime_env_live.py` (they called the store with an owner); `test_kiro_titles.py` gained
  an autouse fixture that migrates `archie.db`, since titling unowned sessions now reads it.
  Evidence: M1 Verify 562 passed; scope `rg` no matches; full suite 6506 passed (1 deselected);
  ruff check clean.

### [x] M2 — Shared session access and insights

- **Approach:** remove `access.owns_session` and its calls in `api.py`, `proxy.py` and `web.py`;
  keep the not-found answers for unknown sessions (D14). Remove owner filters from
  `tracker.list`, `subscribe_feed` and `FeedSubscription`, and from the `web.py` list and detail
  pages (live follow and titling for everyone). Remove `require_admin` from `insights_web.py` and
  show the Insights link to members (`templates/base.html`). Delete the owner plumbing that becomes unused (D13). Keep
  the `owner_id` writes (D4). Rewrite `tests/test_session_access.py` per the Sessions
  requirement.
- **Test seam:** ASGI requests and WebSocket connections as a member, with sessions owned by an
  admin and by nobody (patch `access.resolve_user` as `tests/conftest.py` does).
- **Deliverable:** any logged-in user can see and drive every session and open insights.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_session_access.py tests/test_sessions_api.py tests/test_sessions_feed.py
  tests/test_orchestrator_ws_proxy.py tests/test_web_session_list.py
  tests/test_web_session_detail.py tests/test_web_session_live.py tests/test_web_insights.py
  tests/test_session_tracker.py tests/test_session_store.py tests/test_users.py
  tests/test_logout.py tests/test_login_web.py tests/test_session_title_tracking.py` passes, and
  `rg -n "owns_session|owned_by|owner_of|_caller_id|def owners" orchestrator/src` finds nothing.
- **Outcome:** `owns_session`, `_caller_id`, the tracker `_owners` map and `owner_of`, the feed
  owner filter and `SessionStore.owned_by`/`owner_of`/`owners()` removed; `/`, `/sessions`,
  `/sessions/{id}` (live follow and titling) and `/sessions/{id}/live` serve every user;
  insights open to members, with the nav link in both layouts. `get_session_metrics` now looks
  the session up with `tracker.get` so an unknown ID still answers `session not found` (D14).
  `tests/test_session_access.py` rewritten; `test_orchestrator_bounce.py` and
  `list_and_change` in `test_sessions_feed.py` back to their pre-101 form. Evidence: M2 Verify
  525 passed (565 with the touched extras); `rg` no matches; full suite 6495 passed (1
  deselected; fewer parametrized access cases than 101's); ruff check clean.

### [x] M3 — Docs

- **Approach:** update the docs and docstrings named in the Docs requirement. `docs/login.md`:
  roles mean administration versus operation; `owner_id` is attribution; drop "every logged-in
  user sees every session" from Known limits and state it as the behaviour.
  `docs/auth-credentials.md`: home credentials, admin-only writes, the import mapping. Add the
  D15 line to plan 101.
- **Test seam:** none (docs).
- **Deliverable:** docs describe the home model.
- **Verify:** the Docs `rg` finds only the expected lines; the Baseline test command passes with
  no new failures (6497 before, adjusted for added and removed tests).
- **Outcome:** README, `docs/auth-credentials.md` ("Scope" replaced by "Home credentials";
  storage, import, OAuth clients, page, CLI, API, agent access and security model),
  `docs/login.md` ("Roles and session ownership" renamed "Roles and shared access", links
  updated; insights limit removed), `docs/architecture.md`, `docs/kiro.md`, `docs/plugins.md`;
  the D15 line in plan 101. `docs/config.md` needed no change. Evidence: the Docs `rg` leaves
  only the expected lines plus `shared/src/archie_shared/config.py:89` ("not per-user data",
  about content) and the two new lines stating `credential.scope` is rejected; every
  `#roles-and-shared-access`, `#credentials-page`, `#credential-storage` and
  `#home-credentials` link resolves.

## Deviations

## Risks

- A home that ran the #51 branch would be at `user_version` 6 with the old `credentials` table;
  D5 doesn't migrate it. Evidence that none exists: this home is at 5. Recovery: stop serve,
  `DROP TABLE credentials`, recreate it with the new schema, and re-enter credentials.
- Every credential reaches every session (accepted under the principle).

## Review

- Code review round 1: `general` and `risk` (risk run because the diff touches credential
  storage, associated data, admin checks, OAuth and removed access checks). `general`: 3 ℹ️
  (docstring lines over 100 columns in `admin_web.py`, `credential_store.py`,
  `credentials_web.py`), fixed. `risk`: no findings; one ❓: the home's single notion
  registration carries the redirect URI of the first login, so a later login from another
  origin may be refused. Answer: intended under D17. With a `public_url` every login uses the
  same origin; Google and Slack already need one redirect URI per deployment; and plan 101 had
  the same behaviour for one user logging in from two origins. Documented in
  `docs/auth-credentials.md` with the recovery (remove the `notion` credential, connect
  again). No ❌, so no second round.
- Merge risk: High: the PR carries plan 101's import, which deletes the only plaintext
  `credentials.yaml`, and every credential read and write path changed again; an import or
  mapping bug would lose credentials. Limited by the one-transaction import that keeps the file
  on error, tests per mapping and route, and credentials being re-enterable on `/auth`.
- Plan review pass 1: 2 ❌, 4 ⚠️, 6 ℹ️, all accepted and fixed. ❌ the scope `rg` matched
  insights filter scopes: narrowed to credential patterns. ❌ M1 Verify missed tests that fake or
  seed owner-scoped credentials: named in Approach and Verify. ⚠️ Sessions AC missed the `/` and
  `/sessions` pages and non-owner live follow/titling: added. ⚠️ M3 Verify made exact. ⚠️ Docs
  `rg` widened (`owner's`, `their own`, `each user`, `agent/src`) with expected matches listed.
  ⚠️ notion dynamic registration: D17. ℹ️ owner_id write tests named; insights AC moved to
  `test_session_access.py` with the nav link; D18 for unowned Kiro titles; D13 names
  `owners()` and `_caller_id`; `credentials_web._system_write_refused` named; header notes
  the 101 base; `kiro_titles.py` qualifier dropped. 
- Plan review pass 2: 1 ❌, 1 ⚠️, 4 ℹ️, all accepted and fixed. ❌ the scope `rg` still matched
  OAuth `scopes`: word boundaries added. ⚠️ `create_key`'s owner parameter: D10 names
  `import_legacy: bool`. ℹ️ D17 AC added; expected Docs `rg` matches listed; this line; D16
  order. Stopped after two passes.

## Outcome

Delivered home credentials (one row per provider, admin-only writes, every session syncing
the home's credentials) and shared session access for every logged-in user, on top of plan
101, with docs. Evidence: full suite 6495 passed (1 pre-existing hang deselected); ruff check
clean; ruff format reports only the pre-existing `persona/skills/python/assets/output.py`;
browser check of `/auth` as a member and as an admin on a throwaway home (Docker bridge lookup
stubbed). Not verified: a real OAuth round trip (mock token endpoints only) and the import
against a real `credentials.yaml`.

PR: https://github.com/simon-downes/archie-nexus/pull/64
CI: none (no checks configured on the repository)

## Follow-ups

- Roadmap item 12 (operators): invite, disable and revoke, MFA reset, started-by attribution,
  routing questions to the starter.