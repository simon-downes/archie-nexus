"""Operator task routes, under ``/api`` (plan 131); paths are relative to it.

  GET    /tasks              — ``{"tasks": [summary]}`` newest first
                               (``?status=`` repeated or comma-separated, ``limit`` 1-100,
                               default 20, ``offset`` from 0)
  GET    /tasks/{task_id}    — ``{"task": ...}``; the id is ``42`` or ``T-42``
  POST   /tasks/{task_id}/start — ``pending`` to ``ready``; the scheduler starts a session
                               when capacity allows (``{"task": ...}``)
  POST   /tasks/{task_id}/resume — a stalled task gets a new session at once
                               (``{"task": ...}``)
  DELETE /tasks/{task_id}    — remove a task, stopping its live session first
                               (``{"deleted": id}``)

Any logged-in user may call them (D12): :class:`~archie_orchestrator.access.AccessMiddleware`
refuses a caller who isn't logged in (401) and a write with neither an allowed ``Origin``
nor a bearer login (403). Every record and summary reports ``stalled``. Errors are
``{"error": message, "code": status}``: 400 for a bad parameter, 404 for an unknown task,
409 for a task in the wrong status (or being started), 500 when the store or the config
fails, and 502 when a session can't be started (Resume) or stopped (Delete).
"""

from __future__ import annotations

import logging
import sqlite3

import msgspec
from archie_shared.config import ConfigError
from archie_shared.tasks import TASK_ID_MAX_DIGITS
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from archie_orchestrator.agent_api import task_service
from archie_orchestrator.config_source import config_source
from archie_orchestrator.tasks import LIST_DEFAULT, LIST_MAX, TASK_STATUSES, TaskError, parse_id

log = logging.getLogger(__name__)


def _json(value: object, status: int = 200) -> Response:
    return Response(msgspec.json.encode(value), status_code=status, media_type="application/json")


def _error(message: str, status: int) -> Response:
    return _json({"error": message, "code": status}, status)


def _whole(value: str | None, name: str, default: int, low: int, high: int | None) -> int:
    if value is None:
        return default
    whole = value.isascii() and value.isdigit() and len(value) <= TASK_ID_MAX_DIGITS
    if not whole or int(value) < low or (high is not None and int(value) > high):
        top = f" to {high}" if high is not None else f" of up to {TASK_ID_MAX_DIGITS} digits"
        raise TaskError(f"{name} must be a whole number from {low}{top}")
    return int(value)


def _statuses(request: Request) -> tuple[str, ...]:
    found: list[str] = []
    for value in request.query_params.getlist("status"):
        found += [part.strip() for part in value.split(",") if part.strip()]
    unknown = sorted(set(found) - set(TASK_STATUSES))
    if unknown:
        raise TaskError(f"unknown status {', '.join(unknown)}: expected {', '.join(TASK_STATUSES)}")
    return tuple(dict.fromkeys(found))


async def tasks_get(request: Request) -> Response:
    """Task summaries newest first, filtered by ``status`` and paged."""
    params = request.query_params
    try:
        statuses = _statuses(request)
        limit = _whole(params.get("limit"), "limit", LIST_DEFAULT, 1, LIST_MAX)
        offset = _whole(params.get("offset"), "offset", 0, 0, None)
        found = await task_service(request.app).page(statuses=statuses, limit=limit, offset=offset)
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        log.error("Listing tasks failed: %s", exc)
        return _error("the task store can't be used", 500)
    return _json({"tasks": found})


async def task_get(request: Request) -> Response:
    """One task with all its text."""
    try:
        found = await task_service(request.app).get({"id": request.path_params["task_id"]})
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        log.error("Reading a task failed: %s", exc)
        return _error("the task store can't be used", 500)
    return _json({"task": found})


async def task_start(request: Request) -> Response:
    """Operator Start: a ``pending`` task becomes ``ready`` (409 in any other status)."""
    try:
        task_id = parse_id(request.path_params["task_id"])
        moved = await task_service(request.app).ready(task_id)
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        log.error("Starting a task failed: %s", exc)
        return _error("the task store can't be used", 500)
    return _json({"task": moved})


async def task_resume(request: Request) -> Response:
    """Operator Resume: a stalled ``in_progress`` task gets a new session at once (D15).

    409 unless the task is stalled; 502 (the task unchanged) when the session can't be
    created; 500 for an invalid config.
    """
    try:
        task_id = parse_id(request.path_params["task_id"])
        config = config_source.get()
        resumed = await task_service(request.app).resume(task_id, config)
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except ConfigError as exc:
        return _error(str(exc) or "the config is invalid", 500)
    except sqlite3.Error as exc:
        log.error("Resuming a task failed: %s", exc)
        return _error("the task store can't be used", 500)
    return _json({"task": resumed})


async def task_delete(request: Request) -> Response:
    """Operator Delete: remove a task; an ``in_progress`` task's live session is stopped
    first, and a failed stop (502) or a session starting or stopping (409) keeps it."""
    try:
        task_id = parse_id(request.path_params["task_id"])
        await task_service(request.app).delete(task_id)
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        log.error("Deleting a task failed: %s", exc)
        return _error("the task store can't be used", 500)
    return _json({"deleted": task_id})


routes = [
    Route("/tasks", tasks_get, methods=["GET"]),
    Route("/tasks/{task_id}", task_get, methods=["GET"]),
    Route("/tasks/{task_id}", task_delete, methods=["DELETE"]),
    Route("/tasks/{task_id}/start", task_start, methods=["POST"]),
    Route("/tasks/{task_id}/resume", task_resume, methods=["POST"]),
]
