"""Web task pages: the board, the list of every task, one task, and its Resume and Cancel.

The pages read and act through :class:`archie_orchestrator.tasks.TaskService`, the same
service behind the operator JSON API (``/api/tasks``), so the two agree. Every logged-in
user may see every task and may resume or cancel one, as through that API. Task text
(request, Brief, journal and the rest) is untrusted: Markdown goes through the viewer's
renderer, which escapes raw HTML, and the request is shown verbatim, escaped.

  GET /tasks                       — the board: blocked, in progress, pending, recently ended
  GET /tasks/all[?status=&q=&page=] — every task, newest first, 50 a page
  GET /tasks/{task_id}             — one task, its sessions and its actions
  POST /tasks/{task_id}/resume     — a blocked task back to pending, with an optional revised Brief
  POST /tasks/{task_id}/cancel     — cancel a task that hasn't ended

Successful actions answer 303 to the task's page. A refused one (409, 400, 404) shows the
page with the reason and that status; a store failure is a 500 page.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from urllib.parse import urlencode

from archie_shared.tasks import TaskRecord
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import access, agent_api
from archie_orchestrator.tasks import TASK_STATUSES, TaskError, TaskService
from archie_orchestrator.web import _fmt_activity, _viewer_response, templates

log = logging.getLogger(__name__)

PAGE_SIZE = 50
MAX_PAGE_DIGITS = 6
"""A page number longer than this is refused, which keeps the offset far from SQLite's limit."""

STATUS_LABELS = {
    "blocked": "Blocked",
    "in_progress": "In progress",
    "pending": "Pending",
    "done": "Done",
    "cancelled": "Cancelled",
}

templates.env.filters["when"] = _fmt_activity


def _service(request: Request) -> TaskService:
    return agent_api.task_service(request.app)


def _task_id(request: Request) -> int | None:
    raw = request.path_params["task_id"]
    return int(raw) if raw.isascii() and raw.isdigit() and 0 < int(raw) else None


def _page(request: Request, template: str, context: dict, status_code: int = 200) -> Response:
    context = {"user": access.current_user(request), **context}
    return _viewer_response(request, template, context, status_code=status_code)


def _store_failed(request: Request, exc: sqlite3.Error) -> Response:
    log.error("Task store failed: %s", exc)
    return _page(
        request,
        "tasks/error.html",
        {"message": "The task store is unavailable. Try again in a moment."},
        status_code=500,
    )


def _not_found(request: Request) -> Response:
    return _page(request, "tasks/not_found.html", {}, status_code=404)


async def board_page(request: Request) -> Response:
    """GET /tasks — blocked, in progress and pending tasks, then the last 20 that ended.

    Refreshes every 5 seconds, like the running sessions page.
    """
    try:
        board = await asyncio.to_thread(_service(request).board)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    sections = [
        ("blocked", "Blocked", board.blocked, "Nothing is waiting for an answer."),
        ("in-progress", "In progress", board.in_progress, "No task is running."),
        ("pending", "Pending", board.pending, "No task is waiting to start."),
        ("recent", "Recent", board.recent, "No task has finished yet."),
    ]
    return _page(request, "tasks/board.html", {"sections": sections})


def _page_number(raw: str | None) -> int | None:
    """The 1-based page in ``raw`` (absent means 1), or None when it isn't a valid one."""
    if raw is None or raw == "":
        return 1
    if not (raw.isascii() and raw.isdigit()) or len(raw) > MAX_PAGE_DIGITS or int(raw) < 1:
        return None
    return int(raw)


def _list_url(status: str, q: str, page: int) -> str:
    params = {"status": status, "q": q}
    if page > 1:
        params["page"] = str(page)
    query = urlencode({key: value for key, value in params.items() if value})
    return f"/tasks/all?{query}" if query else "/tasks/all"


async def list_page(request: Request) -> Response:
    """GET /tasks/all — every task newest first, filtered by ``status`` and ``q``.

    An htmx request (``HX-Request``) gets only the ``#results`` fragment; an htmx history
    restore gets the whole page. A bad status or page shows a notice and falls back to
    no status filter or the first page.
    """
    status = request.query_params.get("status", "")
    q = request.query_params.get("q", "").strip()
    notices: list[str] = []
    if status and status not in TASK_STATUSES:
        notices.append(f"Unknown status “{status}”; showing tasks of every status.")
        status = ""
    page = _page_number(request.query_params.get("page"))
    if page is None:
        notices.append("The page must be a whole number from 1; showing the first page.")
        page = 1
    query: dict[str, object] = {"limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE}
    if status:
        query["status"] = status
    if q:
        query["text"] = q
    try:
        found = await asyncio.to_thread(_service(request).query, query)
    except TaskError as exc:
        return _page(request, "tasks/error.html", {"message": str(exc)}, status_code=exc.status)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    context = {
        "tasks": found[:PAGE_SIZE],
        "status": status,
        "q": q,
        "page": page,
        "notices": notices,
        "status_options": [("", "Any status")]
        + [(name, STATUS_LABELS[name]) for name in TASK_STATUSES],
        "previous_url": _list_url(status, q, page - 1) if page > 1 else None,
        "next_url": _list_url(status, q, page + 1) if len(found) > PAGE_SIZE else None,
    }
    partial = (
        request.headers.get("hx-request") == "true"
        and request.headers.get("hx-history-restore-request") != "true"
    )
    response = _page(request, "tasks/_results.html" if partial else "tasks/list.html", context)
    response.headers["Vary"] = "HX-Request, HX-History-Restore-Request"
    return response


async def _detail(
    request: Request,
    task_id: int,
    *,
    notice: str | None = None,
    status_code: int = 200,
    draft: str | None = None,
) -> Response:
    """The task's page. ``notice`` is an error from an action; ``draft`` the Brief typed."""
    service = _service(request)
    try:
        task = await asyncio.to_thread(service.get, task_id)
        sessions = await asyncio.to_thread(service.store.task_sessions, task_id)
    except TaskError as exc:
        if exc.status == 404:
            return _not_found(request)
        return _page(request, "tasks/error.html", {"message": str(exc)}, status_code=exc.status)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    context = {
        "task": task,
        "sessions": sessions,
        "notice": notice,
        "draft": task.brief if draft is None else draft,
        "can_resume": task.status == "blocked",
        "can_cancel": task.status in ("pending", "in_progress", "blocked"),
    }
    return _page(request, "tasks/detail.html", context, status_code=status_code)


async def detail_page(request: Request) -> Response:
    """GET /tasks/{task_id} — one task: its state, sessions, Markdown sections and actions."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    return await _detail(request, task_id)


def _unchanged(task: TaskRecord, submitted: str) -> bool:
    """Whether the submitted Brief is the task's own (browsers send textarea line breaks as CRLF)."""
    return submitted.replace("\r\n", "\n").strip() == task.brief.strip()


async def resume(request: Request) -> Response:
    """POST /tasks/{task_id}/resume — a blocked task goes back to pending.

    The form's ``brief`` revises the Brief only when it differs from the stored one, so
    resuming as it is leaves the task's text untouched. Success is a 303 to the task.
    """
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    service = _service(request)
    form = await request.form()
    submitted = form.get("brief")
    brief: str | None = submitted.replace("\r\n", "\n") if isinstance(submitted, str) else None
    try:
        if brief is not None:
            task = await asyncio.to_thread(service.get, task_id)
            if _unchanged(task, brief):
                brief = None
        await service.resume(task_id, brief)
    except TaskError as exc:
        if exc.status == 404:
            return _not_found(request)
        return await _detail(request, task_id, notice=str(exc), status_code=exc.status, draft=brief)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse(f"/tasks/{task_id}", status_code=303)


async def cancel(request: Request) -> Response:
    """POST /tasks/{task_id}/cancel — cancel a task that hasn't ended. Success is a 303."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    try:
        await _service(request).cancel(task_id)
    except TaskError as exc:
        if exc.status == 404:
            return _not_found(request)
        return await _detail(request, task_id, notice=str(exc), status_code=exc.status)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse(f"/tasks/{task_id}", status_code=303)


routes = [
    Route("/tasks", board_page, methods=["GET"]),
    Route("/tasks/all", list_page, methods=["GET"]),  # before /tasks/{task_id}
    Route("/tasks/{task_id}", detail_page, methods=["GET"]),
    Route("/tasks/{task_id}/resume", resume, methods=["POST"]),
    Route("/tasks/{task_id}/cancel", cancel, methods=["POST"]),
]
