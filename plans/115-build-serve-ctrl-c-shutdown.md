# 115 — Ctrl+C stops archie serve

Status: planning
Branch: build-it/115-serve-ctrl-c-shutdown (base: main @ 7c1e9f9)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/115-serve-ctrl-c-shutdown

## Objective

Ctrl+C doesn't stop `archie serve` while a client holds a server-sent events stream open;
the user has to `kill -9` the process. When this is done, one Ctrl+C ends open streams
and stops both listeners within a bounded time, and a second Ctrl+C stops the process at
once. The agent gateway stops on the first Ctrl+C too.

## Context

The user's log: `^C`, "Shutting down", WebSocket clients disconnected, then "Waiting for
connections to close. (CTRL+C to force quit)", a gateway 502 on `POST /api/agent/sync`
four seconds later, and further `^C^C^C` doing nothing.

Causes found during discovery (uvicorn 0.50.0 per `uv.lock`, Python 3.13):

- `GET /api/sessions/feed` (`api.py` `_feed_events`, followed by the TUI) and
  `GET /sessions/{id}/live` (`web.py` `_live_events`, opened by `live.js`) are
  `StreamingResponse` generators that never end on their own. uvicorn's HTTP
  `shutdown()` only sets `keep_alive = False` on a busy connection, and
  `cli._serve_servers` sets no `timeout_graceful_shutdown`, so the drain waits forever.
- A second SIGINT sets `force_exit`, which stops uvicorn's polling loops, but
  `_wait_tasks_to_complete` then awaits `asyncio.Server.wait_closed()`, which since
  Python 3.12 waits for every connection to drop. Force-quit therefore never happens.
  uvicorn 0.54 has the same code.
- Only the main server captures signals (`gateway_server.capture_signals = lambda:
  nullcontext()`); the supervisor stops the gateway only after the main server's
  `serve()` returns, so the gateway keeps forwarding to a closed listener (the 502).
- The lifespan's post-`yield` code runs after uvicorn's drain, so it can't be what tells
  streams to end.
- `live.js` treats an SSE `end` event as final and stops reconnecting; a dropped
  connection makes it reconnect with `?after=<last id>`. The TUI's `_follow_feed`
  (`cli/src/archie_cli/tui/app.py`) reconnects whenever the feed ends.
- `AgentGateway` buffers whole requests and responses with five-second timeouts, so its
  own drain is already short.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none (the environment is the gitignored `.venv-archie`)
- Failing before this work: none (6785 passed; Ruff check and format clean)
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)
