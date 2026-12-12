"""Routes for agent containers, mounted at ``/api/agent`` (plan 090).

Agents don't read ``config.yaml`` or the credential store; they sync them from here:

  POST   /sync    — the agent's held versions in, what changed out
  POST   /tasks   — one task operation (``{"op": ...}``, plan 131)

Every request needs ``Authorization: Bearer <ARCHIE_AGENT_TOKEN>``. The token hashes to
one session's ``agent_token_hash``, and that session must still be live. A token
identifies its session only; it carries none of the user's authority. Every session,
whoever started it (or nobody), gets the same stored credentials.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import msgspec
from archie_shared.agent_sync import SyncItem, SyncRequest, SyncResponse, token_hash, version_of
from archie_shared.config import ConfigError
from archie_shared.credentials.models import CREDENTIAL_TYPES
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from archie_orchestrator.config_source import config_source
from archie_orchestrator.credential_store import CredentialsLocked, CredentialStore
from archie_orchestrator.crypto import DecryptError
from archie_orchestrator.tasks import TaskError, TaskService

if TYPE_CHECKING:
    from archie_shared.schemas import NexusConfig
    from starlette.applications import Starlette

log = logging.getLogger(__name__)

_BEARER = "bearer "


def answer_sync(
    request: SyncRequest,
    *,
    load_config: Callable[[], NexusConfig],
    lookup: Callable[[str], Any],
) -> SyncResponse:
    """Build the reply to one sync: only the items whose version differs from the request's.

    Args:
        request: The versions the agent holds.
        load_config: Returns the validated host config; raises ``ConfigError`` when invalid.
        lookup: Returns one provider's stored fields, or None: the provider's row, the
            same for every session. Called only for requested providers.

    Returns:
        The changed config and credentials, and the errors for what couldn't be answered.
        A credential that can't be read is reported by exception type only, so no error
        can quote a secret.
    """
    response = SyncResponse()
    try:
        config = load_config()
    except ConfigError as exc:
        response.config_error = str(exc) or type(exc).__name__
    else:
        value = msgspec.to_builtins(config)
        version = version_of(value)
        if version != request.config:
            response.config = SyncItem(version=version, value=value)
    for name, held in sorted(request.credentials.items()):
        if name not in CREDENTIAL_TYPES:
            response.credential_errors[name] = f"unknown provider '{name}'"
            continue
        try:
            entry = lookup(name)
        except CredentialsLocked as exc:
            response.credential_errors[name] = str(exc)
            continue
        except DecryptError:
            response.credential_errors[name] = f"the stored '{name}' credential can't be decrypted"
            continue
        except Exception as exc:  # noqa: BLE001 — any unreadable credential is reported per name
            response.credential_errors[name] = (
                f"the credential store can't be read ({type(exc).__name__})"
            )
            continue
        if entry is not None and not isinstance(entry, dict):
            response.credential_errors[name] = f"the stored '{name}' entry isn't a mapping"
            continue
        version = version_of(entry)
        if version != held:
            response.credentials[name] = SyncItem(version=version, value=entry)
    return response


def _json(value: object, status_code: int = 200) -> Response:
    return Response(
        msgspec.json.encode(value), status_code=status_code, media_type="application/json"
    )


async def _authenticated_session(request: Request) -> str | None:
    """The ID of the live session whose agent token the request carries, or None."""
    header = request.headers.get("authorization", "")
    if not header.lower().startswith(_BEARER):
        return None
    token = header[len(_BEARER) :].strip()
    if not token:
        return None
    tracker = request.app.state.tracker
    found = await asyncio.to_thread(tracker.store.session_for_token_hash, token_hash(token))
    if found is None or tracker.live(found) is None:
        return None
    return found


def _credential_store(app: Starlette) -> CredentialStore:
    """The app's one credential store, so a sync doesn't build (and migrate) its own.

    The lifespan's ``auth_service.credentials`` when it is for the tracker's database;
    otherwise (an app driven without its lifespan, as in tests) a store for that
    database, made once and kept on ``app.state``.
    """
    db = Path(app.state.tracker.store.db)
    service = getattr(app.state, "auth_service", None)
    if service is not None and service.credentials.db == db:
        return service.credentials
    store = getattr(app.state, "sync_credentials", None)
    if store is None or store.db != db:
        store = CredentialStore(db)
        app.state.sync_credentials = store
    return store


async def sync(request: Request) -> Response:
    """Answer an agent's sync (see :func:`answer_sync`); 401 without a live session's token."""
    session_id = await _authenticated_session(request)
    if session_id is None:
        return _json({"error": "unauthorized"}, 401)
    try:
        body = msgspec.json.decode(await request.body(), type=SyncRequest)
    except (msgspec.DecodeError, msgspec.ValidationError) as exc:
        return _json({"error": f"invalid sync request: {exc}"}, 400)
    credentials = _credential_store(request.app)
    response = await asyncio.to_thread(
        answer_sync,
        body,
        load_config=config_source.get,
        lookup=credentials.get,
    )
    sent = sorted(response.credentials)
    if response.config is not None:
        sent.insert(0, "config")
    errors = sorted(response.credential_errors)
    if response.config_error is not None:
        errors.insert(0, "config")
    if sent or errors:
        log.info(
            "Agent sync for %s: sent %s; errors %s",
            session_id,
            ", ".join(sent) or "nothing",
            ", ".join(errors) or "none",
        )
    else:
        log.debug("Agent sync for %s: nothing changed", session_id)
    return _json(response)


def task_service(app: Starlette) -> TaskService:
    """The app's task service: the one the lifespan wired to the scheduler, or, when no
    lifespan ran (ASGI tests) or the tracker changed, one made for the app's tracker and
    kept on ``app.state``."""
    tracker = app.state.tracker
    service = getattr(app.state, "task_service", None)
    if service is None or service.tracker is not tracker:
        service = TaskService(Path(tracker.store.db), tracker)
        app.state.task_service = service
    return service


async def tasks_post(request: Request) -> Response:
    """Run one task operation for the calling session: ``{"op": ..., ...}``.

    Operations (plan 131): ``create``, ``start``, ``get``, ``list``, ``save`` and
    ``finish``. The bearer token names the caller; ``create`` and ``start`` copy the
    caller's workspace, backend, model and owner, and ``start`` binds the task to the
    caller; ``save`` and ``finish`` change only the caller's own task in progress.

    Returns:
        200 with ``{"task": ...}`` or ``{"tasks": [...]}``; otherwise
        ``{"error": message, "code": status}`` with 400 for a bad body, op or field, 401
        without a live session's token, 403 for another session's task, 404 for an
        unknown task, 409 for a task in the wrong status or worked elsewhere, 413 for an
        oversized artefact and 500 when the store fails.
    """
    session_id = await _authenticated_session(request)
    if session_id is None:
        return _task_error("unauthorized", 401)
    try:
        data = msgspec.json.decode(await request.body(), type=dict[str, Any])
    except (msgspec.DecodeError, msgspec.ValidationError):
        return _task_error("the body must be a JSON object", 400)
    operation = data.pop("op", None)
    service = task_service(request.app)
    try:
        if operation == "create":
            result: dict[str, Any] = {"task": await service.create(data, session_id=session_id)}
        elif operation == "start":
            result = {"task": await service.start(data, session_id=session_id)}
        elif operation == "get":
            result = {"task": await service.get(data)}
        elif operation == "list":
            result = {"tasks": await service.list(data)}
        elif operation == "save":
            result = {"task": await service.save(data, session_id=session_id)}
        elif operation == "finish":
            result = {"task": await service.finish(data, session_id=session_id)}
        else:
            return _task_error(f"unknown op {operation!r}", 400)
    except TaskError as exc:
        return _task_error(str(exc), exc.status)
    except sqlite3.Error as exc:
        log.error("Task %s for %s failed: %s", operation, session_id, exc)
        return _task_error("the task store can't be used", 500)
    return _json(result)


def _task_error(message: str, status: int) -> Response:
    return _json({"error": message, "code": status}, status)


routes = [
    Route("/sync", sync, methods=["POST"]),
    Route("/tasks", tasks_post, methods=["POST"]),
]
