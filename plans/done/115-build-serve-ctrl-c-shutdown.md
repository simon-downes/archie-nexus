# 115 — Ctrl+C stops archie serve

Status: done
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
| D10 | Main app reference | `_serve_servers` imports `archie_orchestrator.app.app` when called and passes the object to `uvicorn.Config` | Import string; a module-level import | The server needs the app object for `stopping.begin(app)`; a call-time import keeps `archie serve`'s startup order and lets the shutdown tests swap the app | self |
| D11 | Ports for the subprocess tests | The test binds port 0 to find two free ports, closes them and passes them in argv | Fixed ports; the child reporting its ports | Fixed ports are machine-wide state (CONTRIBUTING); `_serve_servers` takes explicit ports and the gateway's upstream needs the main port up front, so port 0 can't be passed through | self |

## Requirements

- MUST stop `archie serve` after one SIGINT within `GRACEFUL_SHUTDOWN_SECONDS` plus 5 s even when a response never ends.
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
- `orchestrator/src/archie_orchestrator/app.py`: the lifespan calls `stopping.install(app)` before `yield` and `stopping.uninstall(app)` in a `finally` around the `yield`, so an exception thrown in at the `yield` doesn't leave a stale event on the shared `app`.
- `orchestrator/src/archie_orchestrator/api.py`: `sessions_feed` passes `stopping.event(request.app)` to `_feed_events`, whose wait becomes `wait_unless_stopping(subscription.get(), stopping, FEED_PING_INTERVAL)`; on `STOPPED` it logs and returns.
- `orchestrator/src/archie_orchestrator/web.py`: `session_live` passes the event to `_live_events`, whose frame wait uses the same helper; on `STOPPED` it returns without yielding `end`.
- `cli/src/archie_cli/cli.py`:
  - `GRACEFUL_SHUTDOWN_SECONDS = 5`. The gateway backstop is `GRACEFUL_SHUTDOWN_SECONDS + 5`, computed when `_serve_servers` runs so it follows the bound.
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

Failure paths:

- `on_shutdown` raises: the exception propagates out of the main server's `serve()`, and
  the supervisor stops the gateway and re-raises it, as for any server failure today.
- The gateway fails while the main server drains: the supervisor already holds the
  failure; it waits for the main server (D8) and then re-raises the gateway's exception.
- A server fails while running: unchanged; the peer is told to exit and the failure
  propagates (Requirement 6).

## Milestones

### [x] M1 — One Ctrl+C stops both servers within the bound

- **Approach:** Bug fix: write the subprocess tests first and see them fail (time out) on
  the current code. New helper script `tests/serve_shutdown_app.py`: it builds a small
  Starlette app with `/health` and `/stream` (an endless `StreamingResponse` that yields one
  `event: hello` message first; `?honour=1` makes it wait with
  `stopping.wait_unless_stopping`, for M3) and a lifespan that calls `stopping.install` /
  `uninstall`; replaces `archie_orchestrator.app.app` with it; sets
  `cli.GRACEFUL_SHUTDOWN_SECONDS` from argv; runs `asyncio.run(cli._serve_servers(...))` on
  127.0.0.1 ports from argv (D11); exits 130 on `KeyboardInterrupt`. New test file
  `tests/test_serve_shutdown.py` starts it with `subprocess.Popen` (repo root as cwd,
  `ARCHIE_HOME_DIR` set to a per-test temp directory), waits (deadline poll)
  for the main port, opens `/stream` over a raw socket and reads until `hello`, sends
  SIGINT and measures. Then implement `_Server`, the bound and D8 in `cli.py`. M1 already
  passes the app object imported inside `_serve_servers` (D10); `on_shutdown` comes in M3.
  ⚠️ Keep that import inside the function: the script's app swap depends on it.
  Update the two existing supervisor tests in `tests/test_agent_gateway.py`: they patch
  `cli.uvicorn.Server` with a `FakeServer(config)` and pick the main server as
  `servers[0]`. Patch `cli._Server` instead, accept the keyword options, and identify the
  main server by `config.port == 7600` (the gateway is built first now). Add the D8 test
  there.
  ⚠️ The script imports `stopping` only from M3; in M1 `/stream` ignores `honour`.
- **Test seam:** the `_serve_servers` coroutine run in a child process, observed through
  its ports, its signals and its exit; `_serve_servers` with fake servers for D8.
- **Edge cases:** SIGINT before startup finished → uvicorn's own handling (unchanged).
- **Deliverable:** one SIGINT stops the process within the bound; the gateway listener
  closes at once.
- **Verify:** `scripts/dev test tests/test_serve_shutdown.py tests/test_cli_*.py
  tests/test_ws_client.py tests/test_config_migrate.py tests/test_orchestrator_cli.py
  tests/test_orchestrator_remote.py tests/test_access.py tests/test_login_web.py
  tests/test_logout.py tests/test_users.py tests/test_device_flow.py
  tests/test_agent_sync_api.py tests/test_agent_gateway.py` passes (CONTRIBUTING rows for
  other CLI code and the agent gateway), and the M1 subprocess tests failed before the fix.
- **Outcome:** Done. `_Server` (peers, `signals`), `GRACEFUL_SHUTDOWN_SECONDS = 5.0`,
  `GATEWAY_BACKSTOP_SECONDS = 5.0` (added over the bound at call time, as a named
  constant so the D8 test can shrink it) and the D8 supervisor waits are in `cli.py`;
  `_serve_servers` passes the app object. Before the fix both subprocess tests failed
  ("child still running 6.0s after SIGINT"; "timed out after 2.0s waiting for the gateway
  to stop"). After it, the M1 Verify set passed (620 passed); Ruff check and format are
  clean. The D8 test fails when the main wait is given the gateway backstop (checked by
  mutation). A manual run shows uvicorn logs one "Task cancelled, timeout graceful
  shutdown exceeded" traceback per request it cancels at the bound.

### [x] M2 — A second Ctrl+C forces exit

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
- **Outcome:** Done. `_Server.serve()` saves the loop; `handle_exit` passes `force_exit`
  to the peers and schedules `_abort_connections` (each started listener's
  `abort_clients()`) with `call_soon_threadsafe`. The second-SIGINT test failed before
  the abort ("child still running 3.0s after SIGINT") and passes after;
  `test_only_the_main_server_captures_signals_and_it_stops_the_gateway` now also checks
  `force_exit` reaches the gateway. `tests/test_serve_shutdown.py` and
  `tests/test_agent_gateway.py`: 17 passed; Ruff clean. A manual run shows the forced
  exit logs a `CancelledError` traceback from the lifespan, which uvicorn's force path
  never shuts down and asyncio cancels at exit.

### [x] M3 — SSE streams end when shutdown starts

- **Approach:** Add `stopping.py`, the lifespan install/uninstall, and the waits in
  `_feed_events` and `_live_events` as in Code structure; `_serve_servers` passes the app
  object (D10) and `on_shutdown`. Tests: in `tests/test_sessions_feed.py` (the `Feed` raw
  ASGI harness), install an event on `app.state`, set it after the snapshot, and check
  `feed.next()` returns None (body ended). In `tests/test_web_session_live.py`, drive
  `web._live_events` directly with a `FakeAgent` sending one event then a 30 s pause:
  take the first message, set the event, and the rest of the body must be empty within
  5 s. A route-level test opens `/sessions/{id}/live` with the event already set and
  checks the log replay is followed by the end of the body, with no `end`. (Setting the
  event from inside the agent's frames races the generator's first wait, which returns
  `STOPPED` at once when the event is already set.) Unit tests for
  `wait_unless_stopping` (result, STOPPED when set before or during, TimeoutError,
  `stopping=None`) in new `tests/test_stopping.py`. A new lifespan test in
  `tests/test_orchestrator_bounce.py` (which already drives `lifespan(app)` with a fake
  runtime) asserts the event exists during the lifespan and is gone after. Turn on
  `honour` in the script and add the clean-exit subprocess test. Update
  `docs/architecture.md`.
  ⚠️ Tests that set `app.state.stopping` must remove it afterwards (the module-level
  `app` is shared across tests).
- **Test seam:** the ASGI app (feed and live routes); `wait_unless_stopping`; the child
  process.
- **Deliverable:** open feed and live streams end at the start of shutdown and the
  process exits well inside the bound.
- **Verify:** `scripts/dev test tests/test_web_*.py tests/test_sessions_api.py
  tests/test_orchestrator_routes.py tests/test_orchestrator_app.py
  tests/test_orchestrator_proxy.py tests/test_orchestrator_ws_proxy.py
  tests/test_orchestrator_errors.py tests/test_sessions_feed.py
  tests/test_orchestrator_bounce.py tests/test_login_web.py
  tests/test_orchestrator_logging.py tests/test_stopping.py tests/test_serve_shutdown.py
  tests/test_agent_gateway.py` passes.
- **Outcome:** Done. New `stopping.py` (`install`, `uninstall`, `event`, `begin`,
  `STOPPED`, `wait_unless_stopping`); the lifespan installs the event and removes it in a
  `finally`; `_feed_events` and `_live_events` take the event (a required argument; each
  has one caller) and return on `STOPPED` with an info log; `_Server` gained `on_shutdown`,
  and `_serve_servers` passes `lambda: stopping.begin(app)`. Tests: `tests/test_stopping.py`
  (7), two feed tests, two live-view tests, the lifespan test in
  `tests/test_orchestrator_bounce.py`, the clean-exit subprocess test (checks the chunked
  terminator and no further event), and a `use_stopping` helper in `tests/session_fakes.py`.
  M3 Verify set: 559 passed; `scripts/dev ruff check .` and `ruff format --check .` clean.
  With `wait_unless_stopping` mutated to ignore the event, the 7 stop tests fail. The
  architecture doc's `archie serve` step describes the shutdown.

## Deviations

## Risks

- sse_starlette (pulled in by the MCP SDK) patches `uvicorn.Server.handle_exit` to set
  its process-wide `AppStatus.should_exit`, which is never reset. The full suite showed
  a unit test that calls `handle_exit` in-process broke later Kiro harness tests (their
  MCP streams ended at once); the test now resets that flag with `monkeypatch`.
- A child started from a background shell inherits SIGINT as ignored, so uvicorn's
  re-raised signal is dropped and the process exits 0; the shutdown test child restores
  the default SIGINT handler so the suite behaves the same run in the background.
- A hang inside lifespan shutdown (`tracker.close()`) or in an `asyncio.to_thread`
  worker at interpreter exit isn't covered by the bound or by force-exit (force-exit
  skips lifespan shutdown only if it arrives before it starts).
- Subprocess tests depend on timing; they use deadlines, not sleeps, and generous bounds.

## Review

- Plan review: one pass (no ❌, so no second). All findings accepted and fixed: the
  first MUST's bound now matches its AC (+5 s); M1 and M3 Verify list the CONTRIBUTING
  rows' files, plus the tests that drive the lifespan; D11 records how ports are chosen;
  the lifespan uninstalls in a `finally`; the lifespan test is new in
  `tests/test_orchestrator_bounce.py` (the cited `test_orchestrator_app_lifecycle.py` runs
  no lifespan); M1 says how the two supervisor tests change (keyword options, main found by
  port); the live-view test uses a callable frame in that file's `FakeAgent`; Data flow
  lists failure paths; the gateway backstop is computed at call time; the app import stays
  inside `_serve_servers` (⚠️); the child gets a temp `ARCHIE_HOME_DIR`; M1 passes the
  app object already.
- Code review: `general` and `risk` (the diff changes signal handling, process shutdown
  and per-request streaming code), one round. `risk`: no findings. `general`: three
  items, all accepted and fixed: the `_serve_servers` docstring now says the gateway
  backstop only applies without a signal (after a signal uvicorn re-raises it and
  asyncio's runner cancels the supervisor); new
  `test_a_gateway_that_does_not_stop_is_cancelled_after_the_backstop` covers the
  backstop branch; the architecture doc says a second Ctrl+C skips the lifespan shutdown
  only if that hasn't started. Rechecked: `tests/test_agent_gateway.py`,
  `tests/test_kiro_harness.py`, `tests/test_orchestrator_cli.py`, `tests/test_access.py`
  231 passed; Ruff clean.
- Merge risk: Medium: the change runs only while `archie serve` stops, and the worst
  failure is a slow request cut off by the 5 s bound or a stream that ends a few
  seconds early; both clients reconnect, and the behaviour is visible in the console.

## Outcome

One Ctrl+C stops `archie serve` within the 5 s bound: both listeners close at once,
the sessions feed and live view streams end with no final event, and slow requests are
cancelled at the bound. A second Ctrl+C aborts every open connection and exits within
3 s. Evidence: the subprocess tests in `tests/test_serve_shutdown.py` failed before the
fix and pass after; full suite 6803 passed; Ruff check and format clean. Not verified:
a real `archie serve` with Docker sessions and a browser live view (no Docker here);
the subprocess tests use a small app on the real `_serve_servers`.

PR: https://github.com/simon-downes/archie-nexus/pull/89

## Follow-ups

- Quieter shutdown logs: uvicorn logs a `CancelledError` traceback for each request it
  cancels at the bound, and the forced exit logs one from the cancelled lifespan.
- Exit status after Ctrl+C (D9): `archie serve` still ends through `KeyboardInterrupt`
  (click prints `Aborted!`, exit 1).