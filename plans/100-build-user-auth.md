# 100 — User authentication for the orchestrator

Status: planning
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
- 28 test files drive the module-level `app` without its lifespan, with base URLs such as
  `http://test`, `testserver` and `http://10.0.0.2`. CLI tests patch `archie_cli.cli.httpx`.
- `~/.nexus` is mounted read-write into containers, so a container can write `archie.db`. The user
  chose to keep the auth tables there; removing the mount is a separate roadmap step.

## Baseline

- Check commands: `env -u ARCHIE_BACKEND scripts/dev test -q -p no:cacheprovider`;
  `scripts/dev ruff check .`; `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync` in the worktree; no config copied.
- Setup leftovers: none (`.venv-archie` is created by `scripts/dev sync` and is gitignored).
- Failing before this work: none with `ARCHIE_BACKEND` unset (5919 passed). With
  `ARCHIE_BACKEND=kiro` from the session environment, `test_ws_integration`, `test_question_tool`,
  `test_host_config` and `test_local_api` fail (no Kiro key); always run tests with it unset.
- Not included: the user's untracked `plans/060-spec-container-aws-profiles.md` and
  `plans/070-build-nexus-plugins.md`. The user's checkout is on `fix/google-gmail-attachment-ids`
  (one unmerged commit); this build is based on `origin/main` instead.
