"""Routes for agent containers, mounted at ``/api/agent`` (plan 090).

Agents don't read ``config.yaml`` or the credential store; they sync them from here:

  POST   /sync    — the agent's held versions in, what changed out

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


TASK_STOP_GRACE = 60.0
"""Seconds a task session may run on after ``finish`` or ``block`` before it is stopped.

The session is normally stopped when its turn ends (``TaskService.on_session_event``); this
is the fallback for a turn that keeps going.
"""
_stops: set[asyncio.Task] = set()
INTERACTIVE_ONLY = frozenset({"submit", "resume", "cancel"})
TASK_WRITES = frozenset({"write_plan", "append_journal", "append_review", "block", "finish"})
"""Operations that write the caller's own task; only its newest session may call them."""
"""Operations only an interactive session may call: a task never submits, resumes or
cancels tasks, so tasks can't spawn tasks."""


async def _stop_after_grace(service: TaskService, session_id: str, delay: float) -> None:
    """Stop a task session ``delay`` seconds after its outcome, if it still runs."""
    await asyncio.sleep(delay)
    tracker = service.tracker
    if tracker is not None and tracker.live(session_id) is not None:
        await service.stop_session(session_id)


def _schedule_stop(service: TaskService, session_id: str) -> None:
    stopper = asyncio.create_task(
        _stop_after_grace(service, session_id, TASK_STOP_GRACE), name=f"stop-{session_id}"
    )
    _stops.add(stopper)
    stopper.add_done_callback(_stops.discard)


def task_service(app: Starlette) -> TaskService:
    """The app's task service; one is made for the tracker's database when the lifespan
    didn't run (tests)."""
    service = getattr(app.state, "task_service", None)
    tracker = app.state.tracker
    if service is None or service.store.db != Path(tracker.store.db):
        service = TaskService(tracker.store.db, tracker=tracker)
        app.state.task_service = service
    return service


async def tasks_post(request: Request) -> Response:
    """Handle one task operation from an agent container (``{"op": ..., ...}``).

    The bearer token identifies the calling session; its ``task_id`` decides what it may
    do. An interactive session (no ``task_id``) may submit (one task or a ``chain``),
    resume, cancel, list, query and get; a task session may list, query and get, and
    write only its own task. After ``finish`` or ``block`` the task session is stopped.

    Returns:
        200 with the task (or a list of tasks); 400 for a bad request, 401 without a live
        session's token, 403 for an operation the caller may not do, 404 for an unknown
        task, 409 for a task in the wrong status, 500 when the store fails.
    """
    session_id = await _authenticated_session(request)
    if session_id is None:
        return _json({"error": "unauthorized", "code": "unauthorized"}, 401)
    try:
        data = msgspec.json.decode(await request.body(), type=dict)
    except (msgspec.DecodeError, msgspec.ValidationError):
        return _json({"error": "invalid task request", "code": "invalid"}, 400)
    operation = data.pop("op", None)
    if not isinstance(operation, str):
        return _json({"error": "missing task operation", "code": "invalid"}, 400)

    service = task_service(request.app)
    try:
        caller_task_id = await asyncio.to_thread(service.store.session_task_id, session_id)
        if operation in INTERACTIVE_ONLY and caller_task_id is not None:
            raise TaskError(f"a task session can't {operation} tasks", code="forbidden", status=403)
        if operation in TASK_WRITES and caller_task_id is not None:
            current = await asyncio.to_thread(
                service.is_current_session, caller_task_id, session_id
            )
            if not current:
                # The task was resumed and a newer session runs it now.
                raise TaskError("a newer session runs this task", code="conflict", status=409)
        if operation == "submit":
            owner = await asyncio.to_thread(service.store.session_owner, session_id)
            if "chain" in data:
                result = await asyncio.to_thread(
                    service.submit_chain, data["chain"], created_by=owner
                )
            else:
                result = await asyncio.to_thread(service.submit, data, created_by=owner)
        elif operation == "resume":
            result = await service.resume(data.get("id"), data.get("brief"))
        elif operation == "cancel":
            result = await service.cancel(data.get("id"))
        elif operation == "list":
            result = await asyncio.to_thread(service.list)
        elif operation == "query":
            result = await asyncio.to_thread(service.query, data)
        elif operation == "get":
            result = await asyncio.to_thread(service.get, data.get("id"))
        elif operation == "write_plan":
            result = await asyncio.to_thread(
                service.write_plan, data.get("id"), caller_task_id, data.get("plan")
            )
        elif operation == "append_journal":
            result = await asyncio.to_thread(
                service.append_journal, data.get("id"), caller_task_id, data.get("journal")
            )
        elif operation == "append_review":
            result = await asyncio.to_thread(
                service.append_review, data.get("id"), caller_task_id, data.get("review")
            )
        elif operation == "block":
            result = await asyncio.to_thread(
                service.block, data.get("id"), caller_task_id, data.get("question")
            )
        elif operation == "finish":
            result = await asyncio.to_thread(
                service.finish, data.get("id"), caller_task_id, data.get("result")
            )
        else:
            raise TaskError(f"unknown task operation '{operation}'", code="invalid", status=400)
        if operation in {"block", "finish"}:
            _schedule_stop(service, session_id)
    except TaskError as exc:
        return _json({"error": str(exc), "code": exc.code}, exc.status)
    except (sqlite3.Error, OSError) as exc:
        log.error("Task operation failed: %s", exc)
        return _json({"error": "task store unavailable", "code": "store"}, 500)
    return _json(result)


routes = [
    Route("/sync", sync, methods=["POST"]),
    Route("/tasks", tasks_post, methods=["POST"]),
]
