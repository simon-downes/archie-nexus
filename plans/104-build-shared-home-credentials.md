# 104 — Home credentials and shared session access

Status: planning
Branch: build-it/104-shared-home-credentials (base: main @ 77c3f66)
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
| D10 | Import of `credentials.yaml` | Every provider becomes a home row with its fields; google/slack client fields still go to `oauth_clients` (plan 101 D19 otherwise unchanged); import no longer needs an owner | Keep the importing admin as owner | D1 | self |
| D11 | `/auth` page | One "Credentials" section listing every provider; forms only for admins; members see status only; "OAuth clients" stays admin-only | Keep "Your credentials" and "System" sections | D1, D2 | self |
| D12 | Kiro and model titles | Kiro titles use the home `kiro` row; `SessionTitler.generate` loses `owner_id` | Keep passing the owner | D1 | self |
| D13 | Owner plumbing for sessions | Remove `access.owns_session`, owner filters in `tracker.list`/`subscribe_feed`/`FeedSubscription`, the tracker `_owners` map and `owner_of`, `SessionStore.owned_by`/`owner_of` and the live-owners query, unless something else still needs them | Keep them unused | Dead code that implies an isolation property the system no longer has | self |
| D14 | Unknown-session answer | Keep `{"error": "session not found"}` 404 and WebSocket close 4004 for sessions that don't exist | Revert to the texts before plan 101 | Clients and tests already use the 101 texts; only the owner condition goes | self |
| D15 | Plan 101's record | Add a line under its header: "Superseded in part by plan 104 (home credentials, shared session access)" | Leave untouched; rewrite it | Keeps 101 as the historical record while warning readers | self |
| D16 | PR shape | One PR against `main` carrying plan 101's commits and this build's; #51 is closed with a link to it | Stack a PR on #51's branch | The user asked to replace #51 and keep it for reference | user (discussion) |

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
  - AC: `tests/test_orchestrator_auth_oauth.py`: a member starting an OAuth login or refresh gets
    403; an admin's google login stores tokens in the home row; another user polling that flow
    gets 404.
  - AC: `tests/test_web_auth_status.py`: a member's `/auth` shows every provider's state and no
    credential forms; a member POST to `/auth/credentials/jira` gets the 403 page; an admin sees
    forms and OAuth clients; no page contains a stored secret.
- MUST remove `credential.scope` from plugin manifests and provider definitions, and `scope`
  from `CredentialStatus`.
  - AC: `tests/test_plugin_manifest.py`: a manifest with `credential.scope` is rejected as an
    unknown key (as for any other unknown key); `rg -n "is_system|scope: system|\.scope =="
    shared orchestrator plugins cli` finds no credential-scope use.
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
    run is the stored `kiro` key whoever owns the session.

Sessions

- MUST give every logged-in user, member or admin, the same access to every session: list and
  feed include all sessions; GET, PATCH, DELETE, `/events`, `/metrics`, the stream WebSocket,
  `/sessions/{id}` with live follow and `/sessions/{id}/live` work for non-owners.
  - AC: `tests/test_session_access.py` (rewritten): a member gets 200 (or the WebSocket accepts)
    on each of those routes for an admin's session and for an unowned session; `GET
    /api/sessions` and the feed snapshot list both users' sessions; an unknown session still
    answers 404 `{"error": "session not found"}` and close 4004.
- MUST open insights to every logged-in user.
  - AC: `tests/test_web_insights.py`: a member gets 200 on `/insights`.
- MUST keep writing `sessions.owner_id` on create and at first-admin backfill.
  - AC: existing `tests/test_session_store.py` / `tests/test_users.py` owner tests still pass.

Docs

- MUST describe home credentials, admin-only writes, shared session access and `owner_id` as
  attribution in `docs/auth-credentials.md`, `docs/login.md`, `docs/architecture.md`,
  `docs/plugins.md` (no `credential.scope`), `docs/config.md`, `docs/kiro.md` and `README.md`
  where they mention scope, ownership or per-user credentials, and in module docstrings.
  - AC: `rg -n -i "per-user|per user|owner-only|system credential|credential\.scope|own
    credentials" docs README.md orchestrator/src shared/src plugins` finds no description of the
    old model.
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
- `api.py`, `credentials_web.py`, `templates/auth_status.html`: admin-only writes, one
  credentials section (D11); session routes without owner checks; lists without owner filters.
- `agent_api.py`, `credential_refresh.py`, `admin_web.py`, `login_web.py`, `titles.py`,
  `kiro_titles.py` (if touched), `tracker.py`, `proxy.py`, `web.py`, `insights_web.py`: follow the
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

### [ ] M1 — Home credentials with admin-only writes

- **Approach:** remove credential scope end to end as in Code structure: shared contracts,
  migration 6, associated data, `CredentialStore`, `AuthService`, agent sync, refresh loop,
  import, titles, API auth routes and the `/auth` page with its template. Replace
  `may_write_provider` with `require_admin` on every credential write route (API and page). Keep
  the flow-poll check of plan 101 M4. Follow the existing early-return `require_admin` pattern in
  `api.py` (`/api/auth/clients` routes). Update the tests listed in the Credentials requirements
  and every other test that passes `owner_id` to the credential store or seeds per-user rows
  (`tests/credential_fakes.py`, `tests/conftest.py`).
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
  tests/test_kiro_titles.py tests/test_session_titles.py tests/test_cli_auth_status.py` passes,
  and the `rg` in the scope requirement finds nothing.
- **Outcome:**

### [ ] M2 — Shared session access and insights

- **Approach:** remove `access.owns_session` and its calls in `api.py`, `proxy.py` and `web.py`;
  keep the not-found answers for unknown sessions (D14). Remove owner filters from
  `tracker.list`, `subscribe_feed` and `FeedSubscription`, and from the `web.py` list and detail
  pages (live follow and titling for everyone). Remove `require_admin` from `insights_web.py` and
  show the Insights link to members. Delete the owner plumbing that becomes unused (D13). Keep
  the `owner_id` writes (D4). Rewrite `tests/test_session_access.py` per the Sessions
  requirement.
- **Test seam:** ASGI requests and WebSocket connections as a member, with sessions owned by an
  admin and by nobody (patch `access.resolve_user` as `tests/conftest.py` does).
- **Deliverable:** any logged-in user can see and drive every session and open insights.
- **Verify:** `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider
  tests/test_session_access.py tests/test_sessions_api.py tests/test_sessions_feed.py
  tests/test_orchestrator_ws_proxy.py tests/test_web_session_list.py
  tests/test_web_session_detail.py tests/test_web_session_live.py tests/test_web_insights.py
  tests/test_session_tracker.py tests/test_session_store.py tests/test_users.py` passes, and
  `rg -n "owns_session|owned_by|owner_of" orchestrator/src` finds nothing.
- **Outcome:**

### [ ] M3 — Docs

- **Approach:** update the docs and docstrings named in the Docs requirement. `docs/login.md`:
  roles mean administration versus operation; `owner_id` is attribution; drop "every logged-in
  user sees every session" from Known limits and state it as the behaviour.
  `docs/auth-credentials.md`: home credentials, admin-only writes, the import mapping. Add the
  D15 line to plan 101.
- **Test seam:** none (docs).
- **Deliverable:** docs describe the home model.
- **Verify:** the Docs `rg` finds no description of the old model; `tests/` still pass.
- **Outcome:**

## Deviations

## Risks

- A home that ran the #51 branch would be at `user_version` 6 with the old `credentials` table;
  D5 doesn't migrate it. Evidence that none exists: this home is at 5. Recovery: stop serve,
  `DROP TABLE credentials`, recreate it with the new schema, and re-enter credentials.
- Every credential reaches every session (accepted under the principle).

## Review

## Outcome

PR: pending
CI: pending

## Follow-ups

- Roadmap item 12 (operators): invite, disable and revoke, MFA reset, started-by attribution,
  routing questions to the starter.
