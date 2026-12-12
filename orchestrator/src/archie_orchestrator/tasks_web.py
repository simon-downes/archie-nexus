"""Web task pages (plan 131): the board, every task, one task, and Start, Resume and Delete.

  GET  /tasks                       — the board: pending (with Briefs), stalled, in progress,
                                      ready in start order, the last 20 done
  GET  /tasks/all[?status=&page=]   — every task newest first, 50 a page; ``status`` is
                                      pending, ready, in_progress, stalled, done or all
  GET  /tasks/{task_id}             — one task: facts, request, artefacts and actions
  POST /tasks/{task_id}/start       — Start: a pending task becomes ready (303 to the task)
  POST /tasks/{task_id}/resume      — Resume: a stalled task gets a new session (303 to the task)
  POST /tasks/{task_id}/delete      — Delete (303 to the board); an ``in_progress`` task
                                      without ``confirm=1`` gets a confirmation page first

The pages act through :class:`~archie_orchestrator.tasks.TaskService`, the service behind
the operator JSON API (``/api/tasks``), so the two agree. Any logged-in user may use them
(D12); :class:`~archie_orchestrator.access.AccessMiddleware` checks the login and, for a
POST, the ``Origin``. Task text is untrusted: the artefacts go through ``markdown()``, which
escapes raw HTML, and the request and titles are escaped. A refused action (409, 502) shows
the task's page with the reason and that status; an unknown task is a 404 page.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from urllib.parse import urlencode

import msgspec
from archie_shared.config import ConfigError
from archie_shared.tasks import TaskRecord, TaskSummary, parse_task_id
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import access, agent_api
from archie_orchestrator.config_source import config_source
from archie_orchestrator.tasks import TaskError, TaskService
from archie_orchestrator.web import _fmt_activity, _viewer_response, templates

log = logging.getLogger(__name__)

PAGE_SIZE = 50
MAX_PAGE_DIGITS = 6
"""A page number longer than this is refused, which keeps the offset far from SQLite's limit."""
DONE_SHOWN = 20
"""Done tasks on the board, the latest to end first."""

LIST_FILTERS: tuple[tuple[str, str], ...] = (
    ("pending", "Pending"),
    ("ready", "Ready"),
    ("in_progress", "In progress"),
    ("stalled", "Stalled"),
    ("done", "Done"),
)
"""The ``status`` filter of ``/tasks/all``: the stored statuses, with ``stalled`` split
out of ``in_progress`` (which then means a task a live or starting session works)."""

templates.env.filters["when"] = _fmt_activity


def _service(request: Request) -> TaskService:
    return agent_api.task_service(request.app)


def _task_id(request: Request) -> int | None:
    try:
        return parse_task_id(request.path_params["task_id"])
    except ValueError:
        return None


def _page(request: Request, template: str, context: dict, status_code: int = 200) -> Response:
    context = {"user": access.current_user(request), **context}
    return _viewer_response(request, template, context, status_code=status_code)


def _error(request: Request, message: str, status_code: int) -> Response:
    return _page(request, "tasks/error.html", {"message": message}, status_code=status_code)


def _store_failed(request: Request, exc: sqlite3.Error) -> Response:
    log.error("Task store failed: %s", exc)
    return _error(request, "The task store is unavailable. Try again in a moment.", 500)


def _not_found(request: Request) -> Response:
    return _page(request, "tasks/not_found.html", {}, status_code=404)


def _marked[T: (TaskRecord, TaskSummary)](
    service: TaskService, records: list[T], live: set[str]
) -> list[T]:
    """``records`` with ``stalled`` set as the service computes it."""
    return [
        msgspec.structs.replace(item, stalled=service.is_stalled(item, live)) for item in records
    ]


# ---------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------


def _board_rows(
    service: TaskService,
) -> tuple[list[TaskRecord], list[TaskSummary], list[TaskSummary], list[TaskSummary]]:
    """The board's rows: the pending tasks in full (the board shows their Briefs), the rest
    as summaries."""
    store = service.store
    return (
        store.list(statuses=("pending",)),
        store.summaries(statuses=("in_progress",)),
        store.summaries(statuses=("ready",)),
        store.summaries(statuses=("done",), limit=DONE_SHOWN, by_updated=True),
    )


async def board_page(request: Request) -> Response:
    """GET /tasks — what needs the operator first, then the work under way.

    Pending tasks (oldest first, each with its Brief, Start and Delete), stalled tasks
    (Resume, Delete), tasks in progress (with their session), ready tasks in the order the
    scheduler starts them (oldest first), and the last 20 done (latest first).
    """
    service = _service(request)
    try:
        pending, in_progress, ready, done = await asyncio.to_thread(_board_rows, service)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    working = _marked(service, in_progress[::-1], service.tracker.live_ids())
    context = {
        "pending": pending[::-1],
        "stalled": [item for item in working if item.stalled],
        "in_progress": [item for item in working if not item.stalled],
        "ready": ready[::-1],
        "done": done,
        "done_shown": DONE_SHOWN,
    }
    return _page(request, "tasks/board.html", context)


# ---------------------------------------------------------------------------
# Every task
# ---------------------------------------------------------------------------


def _page_number(raw: str | None) -> int | None:
    """The 1-based page in ``raw`` (absent means 1), or None when it isn't a valid one."""
    if raw is None or raw == "":
        return 1
    if not (raw.isascii() and raw.isdigit()) or len(raw) > MAX_PAGE_DIGITS or int(raw) < 1:
        return None
    return int(raw)


def _list_url(status: str, page: int) -> str:
    params = {"status": status} if status else {}
    if page > 1:
        params["page"] = str(page)
    return f"/tasks/all?{urlencode(params)}" if params else "/tasks/all"


async def _list_rows(service: TaskService, status: str, offset: int) -> list[TaskSummary]:
    """Up to ``PAGE_SIZE + 1`` summaries from ``offset`` (one more tells of a next page)."""
    if status not in ("in_progress", "stalled"):
        statuses = (status,) if status else ()
        return await service.page(statuses=statuses, limit=PAGE_SIZE + 1, offset=offset)
    # stalled is computed, so these two filter every in_progress task (few: each is a
    # session, or one that ended before its task did).
    records = await asyncio.to_thread(service.store.summaries, statuses=("in_progress",))
    marked = _marked(service, records, service.tracker.live_ids())
    wanted = [item for item in marked if item.stalled == (status == "stalled")]
    return wanted[offset : offset + PAGE_SIZE + 1]


async def list_page(request: Request) -> Response:
    """GET /tasks/all — every task newest first, filtered by ``status``, 50 a page.

    An unknown status or a page that isn't a whole number from 1 is a 400 page. An htmx
    request (``HX-Request``) gets only the ``#results`` fragment; an htmx history restore
    gets the whole page.
    """
    status = request.query_params.get("status", "")
    if status == "all":
        status = ""
    if status and status not in dict(LIST_FILTERS):
        names = ", ".join(name for name, _ in LIST_FILTERS)
        return _error(request, f"Unknown status “{status}”: use {names} or all.", 400)
    page = _page_number(request.query_params.get("page"))
    if page is None:
        return _error(request, "The page must be a whole number from 1.", 400)
    try:
        found = await _list_rows(_service(request), status, (page - 1) * PAGE_SIZE)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    context = {
        "tasks": found[:PAGE_SIZE],
        "status": status,
        "page": page,
        "status_options": [("all", "Any status"), *LIST_FILTERS],
        "previous_url": _list_url(status, page - 1) if page > 1 else None,
        "next_url": _list_url(status, page + 1) if len(found) > PAGE_SIZE else None,
    }
    partial = (
        request.headers.get("hx-request") == "true"
        and request.headers.get("hx-history-restore-request") != "true"
    )
    response = _page(request, "tasks/_results.html" if partial else "tasks/list.html", context)
    response.headers["Vary"] = "HX-Request, HX-History-Restore-Request"
    return response


# ---------------------------------------------------------------------------
# One task
# ---------------------------------------------------------------------------


async def _detail(
    request: Request, task_id: int, *, notice: str | None = None, status_code: int = 200
) -> Response:
    """The task's page; ``notice`` is why an action was refused."""
    try:
        task = await _service(request).get({"id": task_id})
    except TaskError as exc:
        if exc.status == 404:
            return _not_found(request)
        return _error(request, str(exc), exc.status)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return _page(
        request, "tasks/detail.html", {"task": task, "notice": notice}, status_code=status_code
    )


async def detail_page(request: Request) -> Response:
    """GET /tasks/{task_id} — one task; a non-numeric or unknown id is a 404 page."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    return await _detail(request, task_id)


async def _refused(request: Request, task_id: int, exc: TaskError) -> Response:
    """The answer to an action the service refused: the task's page with the reason."""
    if exc.status == 404:
        return _not_found(request)
    return await _detail(request, task_id, notice=str(exc), status_code=exc.status)


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


async def start(request: Request) -> Response:
    """POST /tasks/{task_id}/start — a pending task becomes ready; 303 to the task."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    try:
        await _service(request).ready(task_id)
    except TaskError as exc:
        return await _refused(request, task_id, exc)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse(f"/tasks/{task_id}", status_code=303)


async def resume(request: Request) -> Response:
    """POST /tasks/{task_id}/resume — a stalled task gets a new session at once (D15);
    303 to the task. A session that can't be created is a 502 on the task's page."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    try:
        config = config_source.get()
        await _service(request).resume(task_id, config)
    except TaskError as exc:
        return await _refused(request, task_id, exc)
    except ConfigError as exc:
        return await _detail(
            request, task_id, notice=f"The config is invalid: {exc}", status_code=500
        )
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse(f"/tasks/{task_id}", status_code=303)


async def delete(request: Request) -> Response:
    """POST /tasks/{task_id}/delete — remove a task; 303 to the board.

    An ``in_progress`` task (live or stalled) without the form field ``confirm=1`` gets a
    page naming what stays behind, whose form posts ``confirm=1``. Every other status is
    deleted at once. A live session is stopped first; a failed stop keeps the task (502).
    """
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    form = await request.form()
    service = _service(request)
    try:
        if form.get("confirm") != "1":
            task = await service.get({"id": task_id})
            if task.status == "in_progress":
                return _page(request, "tasks/confirm_delete.html", {"task": task})
        await service.delete(task_id)
    except TaskError as exc:
        return await _refused(request, task_id, exc)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse("/tasks", status_code=303)


routes = [
    Route("/tasks", board_page, methods=["GET"]),
    Route("/tasks/all", list_page, methods=["GET"]),  # before /tasks/{task_id}
    Route("/tasks/{task_id}", detail_page, methods=["GET"]),
    Route("/tasks/{task_id}/start", start, methods=["POST"]),
    Route("/tasks/{task_id}/resume", resume, methods=["POST"]),
    Route("/tasks/{task_id}/delete", delete, methods=["POST"]),
]
