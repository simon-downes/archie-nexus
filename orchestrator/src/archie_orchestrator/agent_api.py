"""Routes for agent containers, mounted at ``/api/agent`` (plan 090).

Agents don't read ``config.yaml`` or the credential store; they sync them from here:

  POST   /sync    — the agent's held versions in, what changed out
  POST   /tasks   — one task operation for the calling session: ``{"op": ..., ...}``
                    with ``op`` ``create``, ``list`` or ``get`` (the agent's local socket
                    forwards its ``POST /tasks`` here)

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
from archie_orchestrator.tasks import TaskError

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


TASK_OPS = ("create", "list", "get")
"""What a session may do with tasks; approving, editing, starting and deleting are the
operator's."""


async def tasks_post(request: Request) -> Response:
    """Run one task operation for the calling session: ``{"op": ..., ...}``.

    ``create`` takes ``title``, ``prompt`` and optionally ``workspace`` (default: the
    caller's), ``backend`` and ``tier``, and always stores a pending task; a body with any
    other field (``approve``, ``approved_at``, ``model``) is refused. ``get`` takes ``id``;
    ``list`` takes ``limit`` (1-100, default 20) and leaves out each task's prompt.

    The ``tasks`` plugin's state and tool policy are enforced here as well as in the
    plugin, so a caller that skips the plugin is held to them too: ``create`` needs the
    write block, ``list`` and ``get`` the read block.

    Returns:
        200 with ``{"task": ...}`` or ``{"tasks": [...]}``; otherwise ``{"error": message}``
        with 400 for a bad body, op or field, 401 without a live session's token, 403 when
        the plugin is disabled or the operation's policy block is off, 404 for an unknown
        task, 413 for a prompt over 64 KiB and 500 when the store fails.
    """
    session_id = await _authenticated_session(request)
    if session_id is None:
        return _json({"error": "unauthorized"}, 401)
    try:
        data = msgspec.json.decode(await request.body(), type=dict[str, Any])
    except (msgspec.DecodeError, msgspec.ValidationError):
        return _json({"error": "the body must be a JSON object"}, 400)
    operation = data.pop("op", None)
    if operation not in TASK_OPS:
        return _json({"error": f"unknown op {operation!r}: use one of {', '.join(TASK_OPS)}"}, 400)
    service = request.app.state.task_service
    try:
        await service.check_session_policy(operation)
        if operation == "create":
            result: dict[str, Any] = {
                "task": await service.create_for_session(data, session_id=session_id)
            }
        elif operation == "get":
            result = {"task": await service.agent_get(data)}
        else:
            found = msgspec.to_builtins(await service.agent_list(data))
            result = {"tasks": [{k: v for k, v in item.items() if k != "prompt"} for item in found]}
    except TaskError as exc:
        return _json({"error": str(exc)}, exc.status)
    except sqlite3.Error as exc:
        log.error("Task %s for session %s failed: %s", operation, session_id, exc)
        return _json({"error": "the task store can't be used"}, 500)
    return _json(result)


routes = [
    Route("/sync", sync, methods=["POST"]),
    Route("/tasks", tasks_post, methods=["POST"]),
]
