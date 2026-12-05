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

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Scope | All three fixes from the discussion (graceful timeout, streams end on shutdown, second Ctrl+C forces exit) plus the gateway stopping on the first signal | Timeout only | The user asked for the fixes as discussed | user |
| D2 | How streams learn of shutdown | An `asyncio.Event` on `app.state.stopping`, created by the lifespan and removed after it; the server sets it at the start of its `shutdown()` | Lifespan post-`yield` code; a module-level event; ending feed subscriptions through the tracker | The lifespan runs after the drain; a module event outlives its loop across tests, which share the module-level `app`; the tracker route covers only the feed, not the live view | self |
| D3 | What a stream sends when it ends for shutdown | Nothing: the body just ends | An SSE `end` event | `live.js` treats `end` as final and would stop reconnecting; both clients already reconnect on a plain end | self |
| D4 | Graceful shutdown bound | `timeout_graceful_shutdown=5` on both servers (`GRACEFUL_SHUTDOWN_SECONDS` in `cli.py`) | No bound; 10–30 s | Streams end at once (D2), so the bound only cuts slow requests; 5 s matches the gateway's upstream timeout | self |
| D5 | Where the server behaviour lives | A `uvicorn.Server` subclass in `cli.py` next to `_serve_servers`, used for both servers | Instance attribute patches as today; a new orchestrator module | The supervisor already lives there and patches `capture_signals` per instance; a subclass keeps the overrides in one reviewed place | self |
| D6 | Gateway on a signal | The main server's `handle_exit` sets `should_exit` on the gateway; a forced exit sets the gateway's `force_exit` and drops its connections too | Gateway captures its own signals | One signal handler per signal; uvicorn's `capture_signals` restores and re-raises signals, which two servers would do twice | self |
| D7 | Forced exit mechanism | On the second SIGINT, schedule `abort_clients()` on each listener with `loop.call_soon_threadsafe` | `close_clients()`; calling it directly in the handler | `close()` waits to flush to a client that may not read; the signal handler runs between arbitrary bytecodes, so the transport work goes through the loop | self |
| D8 | Supervisor waits | Wait for the main server without a supervisor timeout; keep a backstop for the gateway of `GRACEFUL_SHUTDOWN_SECONDS + 5` | Today's 5 s for whichever is pending | With both stopping together the gateway usually finishes first, and the 5 s cut would cancel the main server's drain and lifespan shutdown (`tracker.close()`); the main drain is now bounded by D4 and the second Ctrl+C | self |
| D9 | Signal re-raise and exit status | Keep uvicorn's behaviour (signal re-raised after `serve()`, click prints `Aborted!`) | Swallow the signal and exit 0 | Exit status was not part of the problem; changing it is out of scope | self |
| D10 | Main app reference | `_serve_servers` imports `archie_orchestrator.app.app` and passes the object to `uvicorn.Config` | Import string | The server needs the app object for `stopping.begin(app)` | self |

## Requirements

- MUST stop `archie serve` after one SIGINT within `GRACEFUL_SHUTDOWN_SECONDS` plus 3 s even when a response never ends.
  - AC: subprocess test: with an endless stream open that ignores the stop notice and a 1 s bound, the process exits within 6 s of SIGINT.
- MUST stop the agent gateway's listener as soon as the main server receives SIGINT.
  - AC: subprocess test: with an endless stream open and a 30 s bound, the gateway port refuses connections within 2 s of SIGINT while the process is still running.
- MUST stop the process within 3 s of a second SIGINT, whatever the open connections.
  - AC: subprocess test: with an endless stream open and a 30 s bound, a second SIGINT once the main listener refuses connections leads to exit within 3 s.
- MUST end `GET /api/sessions/feed` and `GET /sessions/{id}/live` responses when the server starts shutting down, without sending an `end` event.
  - AC: in-process tests: after `stopping.begin(app)`, the feed's body ends after the snapshot with no further event; the live view's response completes with no `end` event.
  - AC: subprocess test: with a stream that uses the stop notice and a 30 s bound, the process exits within 3 s of SIGINT and the response ends with the chunked terminator.
- MUST NOT cancel the main server's drain or lifespan shutdown because the gateway finished first.
  - AC: unit test of `_serve_servers` with fake servers: the gateway stops first; the main server's `serve()` still completes and is not cancelled.
- MUST keep the existing supervisor behaviour when either server fails (the failure propagates and both servers are told to exit).
  - AC: `tests/test_agent_gateway.py::test_server_failure_stops_the_peer_server` and `test_pending_gateway_failure_propagates` pass (updated for the subclass).

Out of scope: the process exit status after Ctrl+C (D9); hangs in lifespan shutdown or in `asyncio.to_thread` workers at interpreter exit; the WebSocket proxy (uvicorn already closes it).

## Design

### Overview

`_serve_servers` builds both servers from one `uvicorn.Server` subclass. The main server
captures signals and passes them on to the gateway. Both have a 5 s graceful bound. When
the main server starts shutting down it sets `app.state.stopping`, which ends the two SSE
streams at their next wait. A second SIGINT aborts every connection on both listeners.

### Code structure

- `orchestrator/src/archie_orchestrator/stopping.py` (new):
  - `install(app)` sets `app.state.stopping = asyncio.Event()`; `uninstall(app)` removes it.
  - `event(app) -> asyncio.Event | None` reads it (None for an app driven without its lifespan).
  - `begin(app)` sets it if installed.
  - `STOPPED` sentinel and `async wait_unless_stopping(aw, stopping, timeout)`: the result of `aw`, `STOPPED` once `stopping` is set (checked before waiting too), or `TimeoutError` after `timeout`. With `stopping=None` it behaves as `asyncio.wait_for`. It cancels whatever it started on every exit path.
- `orchestrator/src/archie_orchestrator/app.py`: the lifespan calls `stopping.install(app)` before `yield` and `stopping.uninstall(app)` first after it.
- `orchestrator/src/archie_orchestrator/api.py`: `sessions_feed` passes `stopping.event(request.app)` to `_feed_events`, whose wait becomes `wait_unless_stopping(subscription.get(), stopping, FEED_PING_INTERVAL)`; on `STOPPED` it logs and returns.
- `orchestrator/src/archie_orchestrator/web.py`: `session_live` passes the event to `_live_events`, whose frame wait uses the same helper; on `STOPPED` it returns without yielding `end`.
- `cli/src/archie_cli/cli.py`:
  - `GRACEFUL_SHUTDOWN_SECONDS = 5` and `GATEWAY_STOP_BACKSTOP_SECONDS = GRACEFUL_SHUTDOWN_SECONDS + 5`.
  - `class _Server(uvicorn.Server)` with keyword options `on_shutdown` (a callable run at the start of `shutdown()`), `peers` (servers told to exit with this one) and `signals` (False replaces `capture_signals` with a no-op, as the gateway has today). `handle_exit` calls `super()`, then sets peers' `should_exit`; when `force_exit` is set it also sets peers' `force_exit` and schedules `abort_clients()` on its own and the peers' `self.servers` through the loop saved in `serve()`.
  - `_serve_servers` keeps its signature; builds the gateway, then the main server with `peers=(gateway_server,)` and `on_shutdown=lambda: stopping.begin(app)`; both configs get `timeout_graceful_shutdown`. The pending wait follows D8.
- `docs/architecture.md`: one paragraph after the `archie serve` mention on what Ctrl+C does.

### Data flow

First SIGINT → `_Server.handle_exit` (main) → main and gateway `should_exit` → each
`main_loop` exits → main `shutdown()` sets `app.state.stopping` and closes its listener;
the gateway closes its listener → SSE generators see `STOPPED` and return; their
connections finish → drains end (or hit the 5 s bound and uvicorn cancels the requests)
→ main lifespan shutdown (`tracker.close()`) → `serve()` returns and uvicorn re-raises
SIGINT → asyncio's runner cancels the supervisor → the process exits.

Second SIGINT → `force_exit` on both → `abort_clients()` on both listeners →
`wait_closed()` returns → lifespan shutdown skipped (uvicorn's force path) → exit.

## Milestones

### [ ] M1 — One Ctrl+C stops both servers within the bound

- **Approach:** Bug fix: write the subprocess tests first and see them fail (time out) on
  the current code. New helper script `tests/serve_shutdown_app.py`: it builds a small
  Starlette app with `/health` and `/stream` (an endless `StreamingResponse` that yields one
  `event: hello` message first; `?honour=1` makes it wait with
  `stopping.wait_unless_stopping`, for M3) and a lifespan that calls `stopping.install` /
  `uninstall`; replaces `archie_orchestrator.app.app` with it; sets
  `cli.GRACEFUL_SHUTDOWN_SECONDS` from argv; runs `asyncio.run(cli._serve_servers(...))` on
  127.0.0.1 ports from argv; exits 130 on `KeyboardInterrupt`. New test file
  `tests/test_serve_shutdown.py` starts it with `subprocess.Popen`, waits (deadline poll)
  for the main port, opens `/stream` over a raw socket and reads until `hello`, sends
  SIGINT and measures. Then implement `_Server`, the bound and D8 in `cli.py`; update the
  two existing supervisor tests in `tests/test_agent_gateway.py`, which patch
  `cli.uvicorn.Server`, to patch `cli._Server`, and add the D8 test there.
  ⚠️ The script imports `stopping` only from M3; in M1 `/stream` ignores `honour`.
- **Test seam:** the `_serve_servers` coroutine run in a child process, observed through
  its ports, its signals and its exit; `_serve_servers` with fake servers for D8.
- **Edge cases:** SIGINT before startup finished → uvicorn's own handling (unchanged).
- **Deliverable:** one SIGINT stops the process within the bound; the gateway listener
  closes at once.
- **Verify:** `scripts/dev test tests/test_serve_shutdown.py tests/test_agent_gateway.py`
  passes, and the M1 subprocess tests failed before the fix.
- **Outcome:**

### [ ] M2 — A second Ctrl+C forces exit

- **Approach:** In `_Server.handle_exit`, when `force_exit` is set, propagate it to the
  peers and schedule `abort_clients()` for each `asyncio.Server` in `self.servers` of this
  server and its peers via `call_soon_threadsafe` on the loop saved at the start of
  `serve()`. Guard for a server that hasn't started (`servers` missing). Add the
  second-SIGINT subprocess test; it waits until the main port refuses connections before
  sending the second signal.
- **Test seam:** the child process as in M1.
- **Deliverable:** the second SIGINT ends the process within 3 s with a stream still open.
- **Verify:** `scripts/dev test tests/test_serve_shutdown.py` passes; the new test fails
  with the `abort_clients()` call removed.
- **Outcome:**

### [ ] M3 — SSE streams end when shutdown starts

- **Approach:** Add `stopping.py`, the lifespan install/uninstall, and the waits in
  `_feed_events` and `_live_events` as in Code structure; `_serve_servers` passes the app
  object (D10) and `on_shutdown`. Tests: in `tests/test_sessions_feed.py` (the `Feed` raw
  ASGI harness) and `tests/test_web_session_live.py` (`_live` with a `FakeAgent` whose
  frames include a long pause), install an event on `app.state` for the test, set it after
  the first message, and check the body ends with no `end`; unit tests for
  `wait_unless_stopping` (result, STOPPED when set before or during, TimeoutError,
  `stopping=None`) in new `tests/test_stopping.py`; the lifespan test in
  `tests/test_orchestrator_app_lifecycle.py` asserts the event exists during the lifespan
  and is gone after. Turn on `honour` in the script and add the clean-exit subprocess
  test. Update `docs/architecture.md`.
  ⚠️ Tests that set `app.state.stopping` must remove it afterwards (the module-level
  `app` is shared across tests).
- **Test seam:** the ASGI app (feed and live routes); `wait_unless_stopping`; the child
  process.
- **Deliverable:** open feed and live streams end at the start of shutdown and the
  process exits well inside the bound.
- **Verify:** the Orchestrator pages/API row, the Metrics/tracker row's
  `tests/test_sessions_feed.py`, `tests/test_orchestrator_app_lifecycle.py`,
  `tests/test_stopping.py` and `tests/test_serve_shutdown.py` pass.
- **Outcome:**

## Deviations

## Risks

- A hang inside lifespan shutdown (`tracker.close()`) or in an `asyncio.to_thread`
  worker at interpreter exit isn't covered by the bound or by force-exit (force-exit
  skips lifespan shutdown only if it arrives before it starts).
- Subprocess tests depend on timing; they use deadlines, not sleeps, and generous bounds.

## Review

## Outcome

PR: pending

## Follow-ups
