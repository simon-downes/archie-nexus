"""Operator task routes, under ``/api``; paths are relative to it.

  GET    /tasks                     — ``{"tasks": [task]}``, newest first
  POST   /tasks                     — create a task (201, ``{"task": task}``); body
                                      ``{title, prompt, workspace, backend?, tier?, model?,
                                      approve?}``; ``approve: true`` approves it at once
  GET    /tasks/{task_id}           — ``{"task": task}``; the id is ``42`` or ``T-42``
  POST   /tasks/{task_id}/approve   — approve a task that hasn't started (``{"task": task}``)

A task is a :class:`~archie_shared.tasks.TaskView`: the row plus its derived ``state``. Any
logged-in user may call these routes: :class:`~archie_orchestrator.access.AccessMiddleware`
refuses a caller who isn't logged in (401). The caller is recorded as ``created_by`` and
``approved_by``. Errors are ``{"error": message}``: 400 for a bad body or id, 404 for an
unknown task, 409 for approving a task that has started, 413 for a prompt over 64 KiB, and
500 when the store can't be used.
"""

from __future__ import annotations

import logging
import sqlite3

import msgspec
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from archie_orchestrator import access
from archie_orchestrator.tasks import TaskError, TaskService, parse_id

log = logging.getLogger(__name__)


def task_service(request: Request) -> TaskService:
    """The app's task service, set up by the lifespan."""
    return request.app.state.task_service


def _json(value: object, status: int = 200) -> Response:
    return Response(msgspec.json.encode(value), status_code=status, media_type="application/json")


def _error(message: str, status: int) -> Response:
    return _json({"error": message}, status)


def _unavailable(action: str, exc: Exception) -> Response:
    log.error("%s failed: %s", action, exc)
    return _error("the task store can't be used", 500)


def _user_id(request: Request) -> str | None:
    user = access.current_user(request)
    return user.user_id if user is not None else None


async def tasks_get(request: Request) -> Response:
    """Every task, newest first."""
    try:
        found = await task_service(request).list()
    except sqlite3.Error as exc:
        return _unavailable("Listing tasks", exc)
    return _json({"tasks": found})


async def tasks_post(request: Request) -> Response:
    """Create an operator task, approved at once when the body says ``approve: true``."""
    try:
        data = msgspec.json.decode(await request.body(), type=dict)
    except (msgspec.DecodeError, msgspec.ValidationError):
        return _error("Invalid JSON body: expected an object", 400)
    try:
        created = await task_service(request).create(data, user_id=_user_id(request))
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        return _unavailable("Creating a task", exc)
    return _json({"task": created}, 201)


async def task_get(request: Request) -> Response:
    """One task."""
    try:
        task_id = parse_id(request.path_params["task_id"])
        found = await task_service(request).get(task_id)
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        return _unavailable("Reading a task", exc)
    return _json({"task": found})


async def task_approve(request: Request) -> Response:
    """Approve a task; the scheduler then starts its session. 409 once it has started."""
    try:
        task_id = parse_id(request.path_params["task_id"])
        approved = await task_service(request).approve(task_id, user_id=_user_id(request))
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        return _unavailable("Approving a task", exc)
    return _json({"task": approved})


routes = [
    Route("/tasks", tasks_get, methods=["GET"]),
    Route("/tasks", tasks_post, methods=["POST"]),
    Route("/tasks/{task_id}", task_get, methods=["GET"]),
    Route("/tasks/{task_id}/approve", task_approve, methods=["POST"]),
]
