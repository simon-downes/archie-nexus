"""JSON API for the orchestrator, mounted at ``API_PREFIX`` (``/api``).

Callers are code: the CLI, the TUI and agents. Every handler returns JSON (or
relays the session WebSocket); none renders a template. Paths in :data:`routes`
are relative to the mount:

  GET    /sessions                        — session records (?include=ended for all)
  POST   /sessions                        — start a new session (202, starting)
  GET    /sessions/defaults               — what a session started without options gets
  GET    /sessions/feed                   — SSE: a snapshot, then every session change
  GET    /sessions/{session_id}           — one session record
  PATCH  /sessions/{session_id}           — rename a session or mark it seen
  DELETE /sessions/{session_id}           — stop a running session (200, stopped)
  GET    /sessions/{session_id}/events    — proxy to session /events (the log once ended)
  GET    /sessions/{session_id}/metrics   — metrics for one session
  WS     /sessions/{session_id}/stream    — bidirectional WebSocket relay
  GET    /metrics                         — aggregate metrics
  GET    /workspaces                      — workspaces and their git repos
  GET    /workspaces/{name}               — one workspace and its git repos
  GET    /tasks                           — tasks (?status=&source=&q=&limit=&offset=)
  GET    /tasks/board                     — blocked, in progress, pending, then the last 20 ended
  GET    /tasks/{task_id}                 — one task and its sessions
  POST   /tasks/{task_id}/resume          — resume a blocked task ({"brief"?})
  POST   /tasks/{task_id}/cancel          — cancel a task that hasn't ended
  GET    /auth/providers                  — provider definitions
  GET    /auth/status                     — redacted status of the stored credentials
  GET    /auth/flow/{flow_id}             — OAuth flow status (the caller's flows only)
  POST   /auth/login/{provider}           — start OAuth login (admin)
  POST   /auth/refresh/{provider}         — refresh OAuth credentials (admin)
  PUT    /auth/credential/{provider}      — replace a static credential (admin)
  DELETE /auth/credential/{provider}      — remove a credential (admin)
  GET    /auth/clients                    — admin-managed OAuth clients, no secrets (admin)
  PUT    /auth/clients/{provider}         — set an OAuth client {client_id, client_secret?}
                                            (admin)
  DELETE /auth/clients/{provider}         — remove an OAuth client (admin)
  GET    /config                          — every config document (:mod:`.config_api`)
  GET    /config/core                     — the core config document
  PUT    /config/core                     — save it (admin)
  GET    /config/plugins/{plugin_id}      — one plugin's config document
  PUT    /config/plugins/{plugin_id}      — save it (admin)
  POST   /device/code                     — start a device login (public; :mod:`.device`)
  POST   /device/token                    — poll a device login for its token (public)
  POST   /logout                          — log out: delete the caller's user session
                                            (bearer token; :mod:`.device`)
  POST   /agent/sync                      — agent config and credential sync
                                            (bearer agent token; :mod:`.agent_api`)
  POST   /agent/tasks                     — task operations for agents (bearer agent token)
"""

import asyncio
import logging
import sqlite3
import unicodedata
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import httpx
import msgspec
from archie_shared.config import ConfigError, home_dir
from archie_shared.schemas import expand_workspace_root
from archie_shared.session import SessionDefaults, SessionDescriptor
from archie_shared.workspaces import Workspace
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route, WebSocketRoute

from archie_orchestrator import access, agent_api, config_api, device, stopping, store, workspaces
from archie_orchestrator.auth import AuthError
from archie_orchestrator.config_source import config_source
from archie_orchestrator.credential_store import LOCKED_MESSAGE, CredentialsLocked
from archie_orchestrator.docker import DockerError
from archie_orchestrator.lifecycle import BACKENDS
from archie_orchestrator.proxy import proxy_events, proxy_stream
from archie_orchestrator.tasks import TaskError
from archie_orchestrator.tracker import FeedSubscription, SessionConflictError

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


NAME_MAX_CHARS = 80
PATCH_FIELDS = ("name", "unseen")
FEED_PING_INTERVAL = 15.0
"""Seconds without an event before the sessions feed sends a ``: ping`` comment."""
_INVALID_NAME = (
    f"Invalid 'name': expected a non-blank string of at most {NAME_MAX_CHARS} characters "
    "with no control characters"
)


def _not_found() -> JSONResponse:
    """The 404 for a session that doesn't exist."""
    return JSONResponse({"error": "session not found"}, status_code=404)


def _json(value: object, status_code: int = 200) -> Response:
    return Response(
        msgspec.json.encode(value), status_code=status_code, media_type="application/json"
    )


def _valid_name(value: object) -> str | None:
    """A session name trimmed, or None if it isn't a valid name.

    A valid name is a string that is non-blank, at most 80 characters once trimmed and
    free of control characters anywhere, even in the trimmed whitespace (Unicode category
    ``Cc``: newline, tab, ESC, DEL, C1), which would break terminal and log output. Other
    characters, such as emoji sequences joined by ZWJ, are allowed.
    """
    if not isinstance(value, str):
        return None
    if any(unicodedata.category(char) == "Cc" for char in value):
        return None
    name = value.strip()
    if not name or len(name) > NAME_MAX_CHARS:
        return None
    return name


async def sessions_get(request: Request) -> Response:
    """Return session records as a JSON array of SessionDescriptors, newest first.

    Sessions that have not ended by default; ``?include=ended`` returns every record.
    Every logged-in user sees every session, whoever started it. Served
    from the tracker's memory and the store, never Docker.
    """
    include = request.query_params.get("include")
    if include not in (None, "ended"):
        return JSONResponse({"error": "Invalid 'include': expected 'ended'"}, status_code=400)
    try:
        records = await request.app.state.tracker.list(include_ended=include == "ended")
    except sqlite3.Error as exc:
        log.error("Session store read failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)
    return _json(records)


async def sessions_feed(request: Request) -> Response:
    """Stream session records as server-sent events (082 D20).

    On connect one ``snapshot`` event, ``data: {"sessions": [...]}``, holds what
    ``GET /api/sessions`` would return for the same ``include``. Then every change the
    tracker publishes (D11) is one ``session`` event with the full SessionDescriptor,
    whatever the filter, so a client sees a session's final terminal record. A ``: ping``
    comment is sent after :data:`FEED_PING_INTERVAL` seconds without an event. The stream
    ends if the client falls too far behind; it reconnects to a fresh snapshot. Snapshot
    and changes cover every session, whoever started it.

    Returns:
        200 ``text/event-stream``; 400 for an ``include`` other than ``ended``; 500 if
        the store can't be read for the snapshot.
    """
    include = request.query_params.get("include")
    if include not in (None, "ended"):
        return JSONResponse({"error": "Invalid 'include': expected 'ended'"}, status_code=400)
    tracker = request.app.state.tracker
    # Subscribe first, so a change made while the snapshot is read isn't lost (D20).
    subscription = tracker.subscribe_feed()
    try:
        records = await tracker.list(include_ended=include == "ended")
    except sqlite3.Error as exc:
        subscription.close()
        log.error("Session store read failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)
    return StreamingResponse(
        _feed_events(subscription, records, stopping.event(request.app)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _feed_message(event: str, value: object) -> str:
    # Compact JSON escapes every line break, so the data is always a single line.
    return f"event: {event}\ndata: {msgspec.json.encode(value).decode()}\n\n"


async def _feed_events(
    subscription: FeedSubscription,
    records: list[SessionDescriptor],
    stop: asyncio.Event | None,
) -> AsyncIterator[str]:
    """The feed body; closes the subscription when the stream ends or is cancelled.

    The body ends without a final event when the orchestrator starts shutting down
    (``stop``, plan 115); the client reconnects as it does after any end.
    """
    try:
        yield _feed_message("snapshot", {"sessions": records})
        while True:
            try:
                record = await stopping.wait_unless_stopping(
                    subscription.get(), stop, FEED_PING_INTERVAL
                )
            except TimeoutError:
                yield ": ping\n\n"
                continue
            if record is stopping.STOPPED:
                log.info("Sessions feed: ended for shutdown")
                return
            if record is None:
                log.info("Sessions feed: subscriber dropped after falling behind")
                return
            yield _feed_message("session", record)
    finally:
        subscription.close()


async def session_get(request: Request) -> Response:
    """Return one session record, or 404 for an unknown ID."""
    session_id = request.path_params["session_id"]
    try:
        record = await request.app.state.tracker.get(session_id)
    except sqlite3.Error as exc:
        log.error("Session store read failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)
    if record is None:
        return _not_found()
    return _json(record)


async def sessions_post(request: Request) -> Response:
    """Start a new agent session.

    Request body: ``{"workspace": "<name>", "backend": "native" | "kiro", "name": "<name>"}``
    (``backend`` and ``name`` optional; without ``backend``, the session gets
    ``global.backend``). The container starts in the background; poll
    ``GET /api/sessions/{id}`` until the status leaves ``starting``.

    Returns:
        202 + the ``starting`` SessionDescriptor.
        400 for a bad body, workspace, backend or name (not a string, blank after
        trimming, or over 80 characters).
        500 for a config error, a missing image or a failed record insert.
    """
    try:
        body = await request.body()
        data = msgspec.json.decode(body, type=dict)
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    workspace = data.get("workspace")
    if not workspace or not isinstance(workspace, str):
        return JSONResponse(
            {"error": "Missing or invalid 'workspace' field in request body"},
            status_code=400,
        )

    backend = data.get("backend")
    if backend is not None and backend not in BACKENDS:
        return JSONResponse(
            {"error": f"Invalid backend {backend!r}: expected 'native' or 'kiro'"},
            status_code=400,
        )

    name = None
    if data.get("name") is not None:
        name = _valid_name(data["name"])
        if name is None:
            return JSONResponse({"error": _INVALID_NAME}, status_code=400)

    try:
        config = config_source.get()
    except ConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    if backend is None:
        backend = config.global_.backend

    user = access.current_user(request)
    try:
        record = await request.app.state.tracker.create(
            workspace,
            backend=backend,
            name=name,
            config=config,
            owner_id=user.user_id if user is not None else None,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except (DockerError, RuntimeError, OSError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    except sqlite3.Error as exc:
        log.error("Session record insert failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)

    return _json(record, status_code=202)


async def sessions_defaults(request: Request) -> Response:
    """What a session started without options gets (122): ``{"backend": ...}``.

    The TUI's New session dialog preselects this backend when no session is on screen.

    Returns:
        200 + :class:`SessionDefaults`; 500 for a config error.
    """
    try:
        config = config_source.get()
    except ConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    return _json(SessionDefaults(backend=config.global_.backend))


async def session_patch(request: Request) -> Response:
    """Rename a session or mark it seen; allowed on ended sessions too (082 D18).

    Request body: a JSON object with ``name`` and/or ``unseen``. ``name`` is a string
    (stored trimmed; ``name_source`` becomes ``user``) or null (resets the name to the
    session ID and ``name_source`` to ``id``, so the title model may name it again);
    ``unseen`` must be false.

    Returns:
        200 + the updated SessionDescriptor.
        400 for a body that isn't such an object (unknown keys, no keys, an invalid name,
        ``unseen`` other than false).
        404 for an unknown ID.
        500 if the change could not be written.
    """
    session_id = request.path_params["session_id"]
    try:
        data = msgspec.json.decode(await request.body(), type=dict)
    except Exception:
        return JSONResponse({"error": "Invalid JSON body: expected an object"}, status_code=400)
    unknown = sorted(set(data) - set(PATCH_FIELDS))
    if unknown:
        return JSONResponse(
            {"error": f"Unknown fields: {', '.join(unknown)}; expected 'name' or 'unseen'"},
            status_code=400,
        )
    if not data:
        return JSONResponse({"error": "Expected 'name' or 'unseen'"}, status_code=400)

    changes: dict[str, object] = {}
    if "name" in data:
        if data["name"] is None:
            changes["name"] = None
        else:
            name = _valid_name(data["name"])
            if name is None:
                return JSONResponse({"error": _INVALID_NAME}, status_code=400)
            changes["name"] = name
    if "unseen" in data:
        if data["unseen"] is not False:
            return JSONResponse(
                {"error": "Invalid 'unseen': only false is accepted"}, status_code=400
            )
        changes["unseen"] = False

    try:
        record = await request.app.state.tracker.patch(session_id, **changes)
    except KeyError:
        return _not_found()
    except sqlite3.Error as exc:
        log.error("Session store write failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)
    return _json(record)


async def session_delete(request: Request) -> Response:
    """Stop a running session by exact session ID and wait for it (082 D19).

    Returns:
        200 + the ``stopped`` SessionDescriptor. A session that never received a prompt
        leaves no record afterwards (D19a).
        404 for an unknown ID.
        409 for a session that is ``starting``, ``stopping`` or has ended.
        500 if the container could not be stopped (its previous status is restored).
    """
    session_id = request.path_params["session_id"]
    try:
        record = await request.app.state.tracker.stop(session_id)
    except KeyError:
        return _not_found()
    except SessionConflictError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (DockerError, RuntimeError, OSError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    except sqlite3.Error as exc:
        log.error("Session store read failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)
    return _json(record)


# ---------------------------------------------------------------------------
# Metrics API
# ---------------------------------------------------------------------------


def _query_metrics(
    db_path: Path,
    session_id: str | None = None,
    since: str | None = None,
) -> dict:
    """Query aggregated metrics from ``metrics_requests``. Returns a metrics dict.

    Args:
        db_path: Path to ``archie.db``.
        session_id: If given, restrict to rows for this session.
        since: Optional ISO date string (YYYY-MM-DD). Filters to rows with
            timestamp >= since.

    Returns:
        Dict with total_cost, total_requests, token totals, and by_model breakdown.
    """
    empty = {
        "total_cost": 0.0,
        "total_requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "by_model": {},
    }

    if not db_path.exists():
        return empty

    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        log.error("Metrics DB open failed: %s", exc)
        return empty

    try:
        # Build WHERE clauses
        conditions = []
        params: list = []
        if session_id is not None:
            conditions.append("session_id = ?")
            params.append(session_id)
        if since is not None:
            conditions.append("timestamp >= ?")
            params.append(since)
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        # Aggregate totals
        row = conn.execute(
            f"SELECT "
            f"  COALESCE(SUM(cost_usd), 0.0) AS total_cost, "
            f"  COUNT(*) AS total_requests, "
            f"  COALESCE(SUM(input_tokens), 0) AS input_tokens, "
            f"  COALESCE(SUM(output_tokens), 0) AS output_tokens, "
            f"  COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens, "
            f"  COALESCE(SUM(cache_write_tokens), 0) AS cache_write_tokens "
            f"FROM metrics_requests {where}",
            params,
        ).fetchone()

        if row is None or row["total_requests"] == 0:
            if session_id is not None:
                raise KeyError(session_id)
            return empty

        # by_model breakdown
        model_rows = conn.execute(
            f"SELECT model_key AS model, "
            f"  COALESCE(SUM(cost_usd), 0.0) AS cost, "
            f"  COUNT(*) AS requests "
            f"FROM metrics_requests {where} "
            f"GROUP BY model",
            params,
        ).fetchall()

        by_model = {r["model"]: {"cost": r["cost"], "requests": r["requests"]} for r in model_rows}

        return {
            "total_cost": row["total_cost"],
            "total_requests": row["total_requests"],
            "input_tokens": row["input_tokens"],
            "output_tokens": row["output_tokens"],
            "cache_read_tokens": row["cache_read_tokens"],
            "cache_write_tokens": row["cache_write_tokens"],
            "by_model": by_model,
        }
    except KeyError:
        raise
    except sqlite3.Error as exc:
        log.error("Metrics DB query failed: %s", exc)
        return empty
    finally:
        conn.close()


async def get_metrics(request: Request) -> Response:
    """GET /api/metrics — aggregate metrics across all sessions.

    Optional query params:
        since=<ISO 8601>  — filter to entries with timestamp >= this value.
            Interpreted as UTC (stored timestamps are UTC). Accepts a date
            (YYYY-MM-DD) or a full ISO datetime. Non-ISO values return 400.
    """
    since = request.query_params.get("since")
    if since is not None:
        try:
            datetime.fromisoformat(since)
        except ValueError:
            return JSONResponse(
                {
                    "error": "Invalid 'since' — expected ISO 8601 (e.g. 2026-01-31 "
                    "or 2026-01-31T12:00:00), interpreted as UTC."
                },
                status_code=400,
            )
    result = await asyncio.to_thread(_query_metrics, store.db_path(home_dir()), since=since)
    return Response(msgspec.json.encode(result), media_type="application/json")


async def get_session_metrics(request: Request) -> Response:
    """GET /api/sessions/{session_id}/metrics — metrics for a single session.

    Returns 404 ``session not found`` for an unknown session, 404 if no
    metrics have been recorded for that session, and 500 if the session store can't be
    read.
    """
    session_id = request.path_params["session_id"]
    try:
        known = await request.app.state.tracker.get(session_id)
    except sqlite3.Error as exc:
        log.error("Session store read failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)
    if known is None:
        return _not_found()
    try:
        result = await asyncio.to_thread(
            _query_metrics, store.db_path(home_dir()), session_id=session_id
        )
    except KeyError:
        return JSONResponse(
            {"error": f"No metrics found for session '{session_id}'"},
            status_code=404,
        )
    return Response(msgspec.json.encode(result), media_type="application/json")


# ---------------------------------------------------------------------------
# Workspaces
# ---------------------------------------------------------------------------


async def _with_sessions(request: Request, items: list[Workspace]) -> list[Workspace]:
    """Fill ``live_sessions`` and ``last_session_at`` from the tracker and the store."""
    tracker = request.app.state.tracker
    live = await tracker.list()
    last = await tracker.last_started_by_workspace()
    for item in items:
        item.live_sessions = sum(1 for record in live if record.workspace == item.name)
        item.last_session_at = last.get(item.name)
    return items


async def workspaces_get(request: Request) -> Response:
    """Return every workspace under ``workspace_root`` with its repos, sorted by name.

    Read from the filesystem on every request; git is never run.

    Returns:
        200 + a JSON array of Workspaces; 500 for a config error or an unreadable store.
    """
    try:
        root = expand_workspace_root(config_source.get())
    except ConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    items = await asyncio.to_thread(workspaces.list_workspaces, root)
    try:
        return _json(await _with_sessions(request, items))
    except sqlite3.Error as exc:
        log.error("Session store read failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)


async def workspace_get(request: Request) -> Response:
    """Return one workspace with its repos.

    Returns:
        200 + the Workspace; 404 for a name that isn't a workspace (missing, hidden,
        or resolving outside ``workspace_root``); 500 for a config error or an
        unreadable store.
    """
    name = request.path_params["name"]
    try:
        root = expand_workspace_root(config_source.get())
    except ConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    try:
        if name.startswith("."):
            raise ValueError(name)
        item = await asyncio.to_thread(workspaces.read_workspace, root, name)
    except (ValueError, OSError):  # OSError: a name too long for the filesystem
        return JSONResponse({"error": f"No workspace named '{name}'"}, status_code=404)
    try:
        [item] = await _with_sessions(request, [item])
    except sqlite3.Error as exc:
        log.error("Session store read failed: %s", exc)
        return JSONResponse({"error": "Session store unavailable"}, status_code=500)
    return _json(item)


# ---------------------------------------------------------------------------
# Auth — every route acts on the stored credentials, one per provider. Every logged-in user
# reads status; only an ADMIN writes (static PUT/DELETE, OAuth login, refresh), refused before
# any store access.
# ---------------------------------------------------------------------------


def _locked() -> JSONResponse:
    """The answer to a credential route while no credentials key is loaded."""
    return JSONResponse({"error": LOCKED_MESSAGE}, status_code=503)


async def auth_providers(request: Request) -> Response:
    service = request.app.state.auth_service
    try:
        result = await asyncio.to_thread(service.providers)
    except CredentialsLocked:
        return _locked()
    return Response(msgspec.json.encode(result), media_type="application/json")


async def auth_status(request: Request) -> Response:
    service = request.app.state.auth_service

    def statuses():
        return [service.status(name) for name in service.provider_names()]

    try:
        result = await asyncio.to_thread(statuses)
    except CredentialsLocked:
        return _locked()
    return Response(msgspec.json.encode(result), media_type="application/json")


async def auth_credential_put(request: Request) -> Response:
    service = request.app.state.auth_service
    name = request.path_params["provider"]
    if (refused := access.require_admin(request)) is not None:
        return refused
    body = await request.body()
    try:
        status = await asyncio.to_thread(service.replace_static, name, body)
    except AuthError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except CredentialsLocked:
        return _locked()
    return Response(msgspec.json.encode(status), media_type="application/json")


async def auth_login(request: Request) -> Response:
    service = request.app.state.auth_service
    provider = request.path_params["provider"]
    if (refused := access.require_admin(request)) is not None:
        return refused
    origin = f"{request.url.scheme}://{request.url.netloc}"
    try:
        redirect_uri = service.redirect_uri(origin, provider)
        flow, authorization_url = await service.start_login(
            provider, redirect_uri, access.current_user(request)
        )
    except AuthError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except CredentialsLocked:
        return _locked()
    except (httpx.HTTPError, ValueError, TypeError):
        return JSONResponse({"error": "OAuth provider unavailable"}, status_code=502)
    from archie_shared.credentials.api import OAuthLoginResponse

    return Response(
        msgspec.json.encode(OAuthLoginResponse(flow.flow_id, authorization_url, redirect_uri)),
        media_type="application/json",
    )


async def auth_refresh(request: Request) -> Response:
    service = request.app.state.auth_service
    provider = request.path_params["provider"]
    if (refused := access.require_admin(request)) is not None:
        return refused
    try:
        result = await service.refresh(provider)
    except AuthError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except CredentialsLocked:
        return _locked()
    except (httpx.HTTPError, ValueError, TypeError):
        return JSONResponse({"error": "OAuth provider unavailable"}, status_code=502)
    return Response(msgspec.json.encode(result), media_type="application/json")


async def auth_flow(request: Request) -> Response:
    """The caller's OAuth flow; another user's flow is 404."""
    try:
        result = request.app.state.auth_service.flow_status(
            request.path_params["flow_id"], access.current_user(request)
        )
    except AuthError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    return Response(msgspec.json.encode(result), media_type="application/json")


async def auth_credential_delete(request: Request) -> Response:
    service = request.app.state.auth_service
    name = request.path_params["provider"]
    if (refused := access.require_admin(request)) is not None:
        return refused
    try:
        status = await asyncio.to_thread(service.delete, name)
    except AuthError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except CredentialsLocked:
        return _locked()
    return Response(msgspec.json.encode(status), media_type="application/json")


# Admin-managed OAuth clients. Only providers that take one (OAuth without
# server_url: google, slack) have a client: an unknown provider is 404; a static
# provider, or one with server_url that registers dynamically (notion), is 400. No response
# ever holds a client_secret, only has_secret.


async def auth_clients_get(request: Request) -> Response:
    if (refused := access.require_admin(request)) is not None:
        return refused
    try:
        result = await asyncio.to_thread(request.app.state.auth_service.oauth_clients)
    except CredentialsLocked:
        return _locked()
    return Response(msgspec.json.encode(result), media_type="application/json")


async def auth_client_put(request: Request) -> Response:
    if (refused := access.require_admin(request)) is not None:
        return refused
    service = request.app.state.auth_service
    body = await request.body()
    try:
        result = await asyncio.to_thread(
            service.put_oauth_client, request.path_params["provider"], body
        )
    except AuthError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except CredentialsLocked:
        return _locked()
    return Response(msgspec.json.encode(result), media_type="application/json")


async def auth_client_delete(request: Request) -> Response:
    if (refused := access.require_admin(request)) is not None:
        return refused
    provider = request.path_params["provider"]
    try:
        deleted = await asyncio.to_thread(
            request.app.state.auth_service.delete_oauth_client, provider
        )
    except AuthError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except CredentialsLocked:
        return _locked()
    return JSONResponse({"provider": provider, "deleted": deleted})


# ---------------------------------------------------------------------------
# Tasks (operators; agents use /agent/tasks)
# ---------------------------------------------------------------------------


TASK_QUERY_KEYS = frozenset({"status", "source", "q", "limit", "offset"})


def _task_error(exc: TaskError) -> Response:
    return JSONResponse({"error": str(exc), "code": exc.code}, status_code=exc.status)


def _task_id(request: Request) -> int | None:
    raw = request.path_params["task_id"]
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


async def tasks_get(request: Request) -> Response:
    """Tasks newest first: ``?status=`` (repeatable), ``source``, ``q`` (text), paging.

    Returns:
        200 + a JSON array of tasks; 400 for a bad filter; 500 if the store fails.
    """
    params = request.query_params
    unknown = sorted(set(params) - TASK_QUERY_KEYS)
    if unknown:
        return JSONResponse({"error": f"Unknown parameters: {', '.join(unknown)}"}, 400)
    query: dict[str, object] = {"status": params.getlist("status")}
    if "source" in params:
        query["source"] = params["source"]
    if params.get("q"):
        query["text"] = params["q"]
    for key in ("limit", "offset"):
        if key in params:
            if not params[key].isdigit():
                return JSONResponse({"error": f"Invalid '{key}': expected a number"}, 400)
            query[key] = int(params[key])
    service = agent_api.task_service(request.app)
    try:
        tasks = await asyncio.to_thread(service.query, query)
    except TaskError as exc:
        return _task_error(exc)
    except sqlite3.Error as exc:
        log.error("Task store read failed: %s", exc)
        return JSONResponse({"error": "Task store unavailable"}, status_code=500)
    return _json(tasks)


async def tasks_board(request: Request) -> Response:
    """The task board: blocked, in progress and pending oldest first, then the last 20 ended.

    Returns:
        200 + ``{"blocked": [...], "in_progress": [...], "pending": [...], "recent": [...]}``;
        500 if the store fails.
    """
    try:
        board = await asyncio.to_thread(agent_api.task_service(request.app).board)
    except sqlite3.Error as exc:
        log.error("Task store read failed: %s", exc)
        return JSONResponse({"error": "Task store unavailable"}, status_code=500)
    return _json(board)


async def task_get(request: Request) -> Response:
    """One task with its sessions, newest first: ``{"task": ..., "sessions": [ids]}``."""
    task_id = _task_id(request)
    if task_id is None:
        return JSONResponse({"error": "task not found"}, status_code=404)
    service = agent_api.task_service(request.app)
    try:
        task = await asyncio.to_thread(service.get, task_id)
        sessions = await asyncio.to_thread(service.store.task_sessions, task_id)
    except TaskError as exc:
        return _task_error(exc)
    except sqlite3.Error as exc:
        log.error("Task store read failed: %s", exc)
        return JSONResponse({"error": "Task store unavailable"}, status_code=500)
    return _json({"task": task, "sessions": sessions})


async def task_resume(request: Request) -> Response:
    """Resume a blocked task: body ``{}`` or ``{"brief": "<revised Brief>"}``.

    Returns:
        200 + the ``pending`` task; 400 for a bad body; 404; 409 unless it is blocked.
    """
    task_id = _task_id(request)
    if task_id is None:
        return JSONResponse({"error": "task not found"}, status_code=404)
    body = await request.body()
    try:
        data = msgspec.json.decode(body, type=dict) if body.strip() else {}
    except msgspec.DecodeError:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if set(data) - {"brief"}:
        return JSONResponse({"error": "Expected only 'brief'"}, status_code=400)
    try:
        task = await agent_api.task_service(request.app).resume(task_id, data.get("brief"))
    except TaskError as exc:
        return _task_error(exc)
    except sqlite3.Error as exc:
        log.error("Task store write failed: %s", exc)
        return JSONResponse({"error": "Task store unavailable"}, status_code=500)
    return _json(task)


async def task_cancel(request: Request) -> Response:
    """Cancel a task that hasn't ended; its session is stopped and successors blocked."""
    task_id = _task_id(request)
    if task_id is None:
        return JSONResponse({"error": "task not found"}, status_code=404)
    try:
        task = await agent_api.task_service(request.app).cancel(task_id)
    except TaskError as exc:
        return _task_error(exc)
    except sqlite3.Error as exc:
        log.error("Task store write failed: %s", exc)
        return JSONResponse({"error": "Task store unavailable"}, status_code=500)
    return _json(task)


routes = [
    Route("/tasks", tasks_get, methods=["GET"]),
    Route("/tasks/board", tasks_board, methods=["GET"]),  # before /tasks/{task_id}
    Route("/tasks/{task_id}", task_get, methods=["GET"]),
    Route("/tasks/{task_id}/resume", task_resume, methods=["POST"]),
    Route("/tasks/{task_id}/cancel", task_cancel, methods=["POST"]),
    Route("/sessions", sessions_get, methods=["GET"]),
    Route("/sessions", sessions_post, methods=["POST"]),
    Route("/sessions/feed", sessions_feed, methods=["GET"]),  # before /sessions/{session_id}
    Route("/sessions/defaults", sessions_defaults, methods=["GET"]),  # likewise
    Route("/sessions/{session_id}", session_get, methods=["GET"]),
    Route("/sessions/{session_id}", session_patch, methods=["PATCH"]),
    Route("/sessions/{session_id}", session_delete, methods=["DELETE"]),
    Route("/sessions/{session_id}/events", proxy_events, methods=["GET"]),
    Route("/sessions/{session_id}/metrics", get_session_metrics, methods=["GET"]),
    WebSocketRoute("/sessions/{session_id}/stream", proxy_stream),
    Route("/metrics", get_metrics, methods=["GET"]),
    Route("/workspaces", workspaces_get, methods=["GET"]),
    Route("/workspaces/{name}", workspace_get, methods=["GET"]),
    Route("/auth/providers", auth_providers, methods=["GET"]),
    Route("/auth/status", auth_status, methods=["GET"]),
    Route("/auth/flow/{flow_id}", auth_flow, methods=["GET"]),
    Route("/auth/login/{provider}", auth_login, methods=["POST"]),
    Route("/auth/refresh/{provider}", auth_refresh, methods=["POST"]),
    Route("/auth/credential/{provider}", auth_credential_put, methods=["PUT"]),
    Route("/auth/credential/{provider}", auth_credential_delete, methods=["DELETE"]),
    Route("/auth/clients", auth_clients_get, methods=["GET"]),
    Route("/auth/clients/{provider}", auth_client_put, methods=["PUT"]),
    Route("/auth/clients/{provider}", auth_client_delete, methods=["DELETE"]),
    *config_api.routes,
    *device.routes,
    Mount("/agent", routes=agent_api.routes),
]
