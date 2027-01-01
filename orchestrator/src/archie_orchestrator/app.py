"""Starlette application for the archie orchestrator.

Two route modules make up the table: the JSON API in :mod:`archie_orchestrator.api`,
mounted at ``API_PREFIX`` (``/api``), and the pages in :mod:`archie_orchestrator.pages`,
served at the root. The root also has ``/health`` (liveness probe) and ``/static/*``
(CSS, JS and vendored assets). :class:`archie_orchestrator.access.AccessMiddleware` runs in
front of every route: apart from a short public list, requests need a logged-in user.
"""

import asyncio
import logging
import traceback
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from archie_shared.config import home_dir
from archie_shared.protocol import API_PREFIX
from archie_shared.schemas import expand_workspace_root
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from archie_orchestrator import access, api, config_store, configure_logging, pages, stopping, store
from archie_orchestrator.agent_notify import (
    AgentNotifier,
    agent_notify_loop,
    change_fingerprint,
    live_endpoints,
)
from archie_orchestrator.auth import AuthService
from archie_orchestrator.config_source import StoredConfigError, config_source
from archie_orchestrator.credential_refresh import credential_refresh_loop
from archie_orchestrator.credential_store import (
    CredentialsLocked,
    CredentialStore,
    key_state,
    legacy_file,
)
from archie_orchestrator.login_state import LoginState, login_state
from archie_orchestrator.metrics import MetricsIndex, default_index
from archie_orchestrator.proxy import get_active_ws_connections
from archie_orchestrator.store import SessionStore, db_path
from archie_orchestrator.tasks import TaskScheduler, TaskService
from archie_orchestrator.titles import Titler
from archie_orchestrator.tracker import DockerRuntime, SessionTracker

_STATIC_DIR = Path(__file__).parent / "static"

log = logging.getLogger(__name__)


# Request targets whose query strings carry secrets: the OAuth callback's code and state,
# and the setup token (plan 100 D27). Matched after the method in an access-log line.
_HIDDEN_ACCESS_TARGETS = (" /auth/callback/", " /setup")


class CallbackAccessFilter(logging.Filter):
    """Keep OAuth callback and ``/setup`` requests out of the uvicorn access log.

    uvicorn logs a format string with the request target in ``args``, so the filter
    matches the formatted message, not ``record.msg``.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "uvicorn.access":
            return True
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return False  # can't tell what it holds: drop it
        return not any(target in message for target in _HIDDEN_ACCESS_TARGETS)


log.addFilter(CallbackAccessFilter())
logging.getLogger("uvicorn.access").addFilter(CallbackAccessFilter())

METRICS_SYNC_INTERVAL = 15.0
USER_SESSION_PURGE_INTERVAL = 3600.0


async def _metrics_sync_loop(index: MetricsIndex) -> None:
    """Sync the metrics index from the session logs every METRICS_SYNC_INTERVAL seconds."""
    while True:
        try:
            await asyncio.to_thread(index.sync)
        except Exception as exc:  # noqa: BLE001 — the loop must survive a bad sync
            log.warning("Metrics index sync failed: %s", exc)
        await asyncio.sleep(METRICS_SYNC_INTERVAL)


async def _user_session_purge_loop(state: LoginState) -> None:
    """Delete expired user sessions every USER_SESSION_PURGE_INTERVAL seconds."""
    while True:
        try:
            await asyncio.to_thread(state.users.delete_expired)
        except Exception as exc:  # noqa: BLE001 — the loop must survive a failed purge
            log.warning("Deleting expired user sessions failed: %s", type(exc).__name__)
        await asyncio.sleep(USER_SESSION_PURGE_INTERVAL)


def _warn_legacy_credentials(db: Path) -> None:
    """Warn about a ``credentials.yaml`` left after a key was set up.

    It is never read again (a second import could overwrite newer rows), so the user
    should delete it. Before a key exists, ``/admin/key`` imports it.
    """
    path = legacy_file()
    if path is not None and key_state(db) == "present":
        log.warning(
            "%s is no longer read: credentials are stored in %s. Delete the file.", path, db.name
        )


async def _backfill_hints(credentials: CredentialStore) -> None:
    """Give rows from before migration 7 their field hints, when a key is loaded (plan 125).

    Rows written later get hints as they are written, so this only matters once.
    """
    try:
        filled = await asyncio.to_thread(credentials.backfill_hints)
    except CredentialsLocked:
        return
    except Exception as exc:  # noqa: BLE001 — hints are cosmetic; startup must go on
        log.warning("Computing credential hints failed: %s", type(exc).__name__)
        return
    if filled:
        log.info("Computed field hints for %d stored credentials", filled)


# ---------------------------------------------------------------------------
# Lifespan — import and validate config at startup; it is re-read on use afterwards
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: Starlette):
    """Import config.yaml once, validate config at startup and wire the live config source."""
    configure_logging()
    app.state.start_time = datetime.now(UTC)
    home = home_dir()
    db = db_path(home)
    # Migrate, then copy config.yaml into archie.db if that hasn't happened yet (plan 125).
    await asyncio.to_thread(store.migrate, db)
    await asyncio.to_thread(config_store.import_config, home)
    # Fail fast on an invalid config file at startup; later reads go through
    # config_source so edits apply without restarting the orchestrator. A stored document
    # that no longer validates only degrades it, so an admin can fix it through the API.
    try:
        config_source.get()
    except StoredConfigError as exc:
        log.error("Invalid stored config: %s", exc)
    credentials = CredentialStore(db)
    app.state.auth_service = AuthService(config_source.latest, credentials)
    # Migrate archie.db, reconcile with Docker and follow running sessions before the
    # metrics loop takes its lock (D13). Tests inject a fake runtime (D16).
    runtime = getattr(app.state, "runtime", None) or DockerRuntime(config_source.latest)
    # Titles read the last valid config, so an invalid edit doesn't stop them (083 D10);
    # so does the workspace root that session locations are read under (084 D29).
    tracker = SessionTracker(
        SessionStore(db),
        runtime,
        titler=Titler(config_source.latest, credentials=credentials),
        workspace_root=lambda: expand_workspace_root(config_source.latest()),
        scratch_workspace=lambda: config_source.latest().global_.scratch_workspace,
    )
    await tracker.start()
    app.state.tracker = tracker
    log.info("Discovered %d running sessions", len(tracker.live_ids()))
    await asyncio.to_thread(_warn_legacy_credentials, db)
    await _backfill_hints(credentials)

    # With no active admin, print the setup URL to the console, never to a log (D27).
    state = login_state(app)
    await asyncio.to_thread(state.announce_setup, access.policy(app).startup_origin)

    # Keep the metrics index in step with the session logs.
    metrics_loop = asyncio.create_task(_metrics_sync_loop(default_index()), name="metrics-sync")

    def _log_loop_exit(handle: asyncio.Task) -> None:
        if handle.cancelled():
            return
        exc = handle.exception()
        if exc is not None:
            log.error("Background loop %s exited unexpectedly: %s", handle.get_name(), exc)

    metrics_loop.add_done_callback(_log_loop_exit)

    refresh_loop = asyncio.create_task(
        credential_refresh_loop(app.state.auth_service), name="credential-refresh"
    )
    refresh_loop.add_done_callback(_log_loop_exit)

    purge_loop = asyncio.create_task(_user_session_purge_loop(state), name="user-session-purge")
    purge_loop.add_done_callback(_log_loop_exit)

    # Nudge running agents to sync when the stored config or credentials change (#123).
    notify_client = httpx.AsyncClient(trust_env=False)
    notifier = AgentNotifier(
        lambda: live_endpoints(tracker),
        lambda: change_fingerprint(credentials),
        notify_client,
    )
    notify_loop = asyncio.create_task(agent_notify_loop(notifier), name="agent-notify")
    notify_loop.add_done_callback(_log_loop_exit)

    # Start a session for each approved task within tasks.max_running and Docker's free
    # memory; an approval or an ended session wakes it. Fake runtimes have no memory check.
    task_service = TaskService(db, tracker, config=config_source.get)
    scheduler = TaskScheduler(
        task_service, config=config_source.get, memory=getattr(runtime, "memory", None)
    )
    task_service.on_approved = scheduler.wake
    tracker.add_listener(scheduler.on_session)
    app.state.task_service = task_service
    scheduler_loop = asyncio.create_task(scheduler.run(), name="task-scheduler")
    scheduler_loop.add_done_callback(_log_loop_exit)

    # The server sets this as its shutdown starts, which ends the SSE streams (plan 115).
    stopping.install(app)
    try:
        yield
    finally:
        stopping.uninstall(app)

    loops = (metrics_loop, refresh_loop, purge_loop, notify_loop, scheduler_loop)
    for handle in loops:
        handle.cancel()
    for handle in loops:
        try:
            await handle
        except asyncio.CancelledError:
            pass
    await notify_client.aclose()
    await tracker.close()

    active = get_active_ws_connections()
    log.info("Orchestrator stopping (%d active connections)", active)


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------


async def health(request: Request) -> JSONResponse:
    """Liveness probe — always returns 200 OK."""
    return JSONResponse({"status": "ok"})


# ---------------------------------------------------------------------------
# Global exception handler
# ---------------------------------------------------------------------------


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch unexpected exceptions, log with origin, return 500."""
    tb = traceback.extract_tb(exc.__traceback__)
    origin = f"{tb[-1].filename}:{tb[-1].lineno}" if tb else "unknown"
    log.error("Unhandled %s (at %s)", type(exc).__name__, origin)
    # Do not leak internal exception detail to the client.
    return JSONResponse(
        {"error": "Internal server error"},
        status_code=500,
    )


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must revalidate before each use.

    The asset URLs carry no version, so a browser that reused a stylesheet from its
    heuristic cache after an upgrade would apply the old rules to new markup.
    ``no-cache`` keeps the copy but checks its ``ETag`` first: an unchanged file costs a
    304 with no body.
    """

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = Starlette(
    lifespan=lifespan,
    routes=[
        *pages.routes,
        Route("/health", health),
        Mount(API_PREFIX, routes=api.routes),
        Mount("/static", app=RevalidatedStaticFiles(directory=str(_STATIC_DIR)), name="static"),
    ],
    middleware=[Middleware(access.AccessMiddleware)],
    exception_handlers={Exception: unhandled_exception_handler},
)
