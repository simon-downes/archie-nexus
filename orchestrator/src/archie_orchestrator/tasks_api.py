"""Operator task routes, under ``/api``; paths are relative to it.

  GET    /tasks                     — ``{"tasks": [task]}``, newest first; ``?limit=`` (1-200,
                                      default 100) and ``?offset=`` (default 0) page it
  POST   /tasks                     — create a task (201, ``{"task": task}``); body
                                      ``{title, prompt, workspace, backend?, tier?, model?,
                                      approve?}``; ``approve: true`` approves it at once
  GET    /tasks/counts              — ``{"pending": n, "queued": n}``, from the table alone
  GET    /tasks/{task_id}           — ``{"task": task}``; the id is ``42`` or ``T-42``
  PATCH  /tasks/{task_id}           — edit a task that hasn't started (``{"task": task}``);
                                      body: any of the create fields. A change clears the
                                      approval unless ``approve`` is true ("Save & approve")
  DELETE /tasks/{task_id}           — delete a task in any state (204); its session, if
                                      any, keeps running
  POST   /tasks/{task_id}/approve   — approve a task that hasn't started (``{"task": task}``)
  POST   /tasks/{task_id}/run-again — create an approved copy (201, ``{"task": task}``)

A task is a :class:`~archie_shared.tasks.TaskView`: the row plus its derived ``state``. Any
logged-in user may call these routes: :class:`~archie_orchestrator.access.AccessMiddleware`
refuses a caller who isn't logged in (401). The caller is recorded as ``created_by`` and
``approved_by``. Errors are ``{"error": message}``: 400 for a bad body, id, limit or offset,
404 for an unknown task, 409 for editing or approving a task that has started, 413 for a
prompt over 64 KiB, and 500 when the store can't be used.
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

LIST_DEFAULT = 100
LIST_MAX = 200
OFFSET_MAX = 1_000_000_000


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


async def _body(request: Request) -> dict:
    try:
        return msgspec.json.decode(await request.body(), type=dict)
    except (msgspec.DecodeError, msgspec.ValidationError):
        raise TaskError("Invalid JSON body: expected an object") from None


def _user_id(request: Request) -> str | None:
    user = access.current_user(request)
    return user.user_id if user is not None else None


def _page(request: Request) -> tuple[int, int]:
    """``limit`` (1 to :data:`LIST_MAX`, default :data:`LIST_DEFAULT`) and ``offset`` (0 to
    :data:`OFFSET_MAX`, default 0) from the query string.

    Raises:
        TaskError: 400 for a value that isn't an integer in range.
    """
    values = []
    for name, default, low, high in (
        ("limit", LIST_DEFAULT, 1, LIST_MAX),
        ("offset", 0, 0, OFFSET_MAX),
    ):
        raw = request.query_params.get(name)
        if raw is None:
            values.append(default)
            continue
        digits = raw.isascii() and raw.isdigit() and len(raw) <= len(str(high))
        if not (digits and low <= int(raw) <= high):
            raise TaskError(f"{name} must be an integer from {low} to {high}")
        values.append(int(raw))
    return values[0], values[1]


async def tasks_get(request: Request) -> Response:
    """A page of tasks, newest first (``?limit=&offset=``)."""
    try:
        limit, offset = _page(request)
        found = await task_service(request).list(limit, offset)
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        return _unavailable("Listing tasks", exc)
    return _json({"tasks": found})


async def tasks_post(request: Request) -> Response:
    """Create an operator task, approved at once when the body says ``approve: true``."""
    try:
        data = await _body(request)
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


async def tasks_counts(request: Request) -> Response:
    """How many tasks are pending and queued."""
    try:
        counts = await task_service(request).counts()
    except sqlite3.Error as exc:
        return _unavailable("Counting tasks", exc)
    return _json(counts)


async def task_patch(request: Request) -> Response:
    """Edit a task that hasn't started. 409 once it has."""
    try:
        task_id = parse_id(request.path_params["task_id"])
        data = await _body(request)
        edited = await task_service(request).update(task_id, data, user_id=_user_id(request))
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        return _unavailable("Editing a task", exc)
    return _json({"task": edited})


async def task_delete(request: Request) -> Response:
    """Delete a task; a session started for it keeps running."""
    try:
        task_id = parse_id(request.path_params["task_id"])
        await task_service(request).delete(task_id)
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        return _unavailable("Deleting a task", exc)
    return Response(status_code=204)


async def task_run_again(request: Request) -> Response:
    """Create an approved copy of a task; the scheduler then starts it."""
    try:
        task_id = parse_id(request.path_params["task_id"])
        created = await task_service(request).run_again(task_id, user_id=_user_id(request))
    except TaskError as exc:
        return _error(str(exc), exc.status)
    except sqlite3.Error as exc:
        return _unavailable("Running a task again", exc)
    return _json({"task": created}, 201)


routes = [
    Route("/tasks", tasks_get, methods=["GET"]),
    Route("/tasks", tasks_post, methods=["POST"]),
    Route("/tasks/counts", tasks_counts, methods=["GET"]),  # before /tasks/{task_id}
    Route("/tasks/{task_id}", task_get, methods=["GET"]),
    Route("/tasks/{task_id}", task_patch, methods=["PATCH"]),
    Route("/tasks/{task_id}", task_delete, methods=["DELETE"]),
    Route("/tasks/{task_id}/approve", task_approve, methods=["POST"]),
    Route("/tasks/{task_id}/run-again", task_run_again, methods=["POST"]),
]
