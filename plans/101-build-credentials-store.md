# 101 — Encrypted, per-user credential store in archie.db

Status: planning
Branch: build-it/101-credentials-store (base: main @ 77c3f66)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/101-credentials-store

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
  install, or `/setup/key` on an existing one), kept by the user in a password manager, and supplied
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
  (untouched here); ruff check passes; test suite result pending (running in the background; the
  suite is slow, so milestones run focused tests and the full suite runs only before review).
- Not included: the user's untracked `plans/060-spec-container-aws-profiles.md` and
  `plans/070-build-nexus-plugins.md`.
