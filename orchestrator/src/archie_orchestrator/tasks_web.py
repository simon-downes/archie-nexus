"""Web task pages: the Tasks list, New task, and one task's page with its actions.

  GET  /tasks                      — the list: pending, queued, needs attention, running and
                                     the 20 most recently started that ended (D22)
  GET  /tasks/new                  — the New task form
  POST /tasks/new                  — create a task; ``approve`` in the form ("Create &
                                     approve") approves it too; 303 to the task
  GET  /tasks/{task_id}            — one task: the approval card while it hasn't started,
                                     then its facts, last reply and session link
  POST /tasks/{task_id}            — save the approval card; ``approve`` in the form
                                     ("Save & approve") approves it in the same write
  POST /tasks/{task_id}/approve    — approve it unchanged; 303 to the task
  POST /tasks/{task_id}/run-again  — an approved copy; 303 to the copy
  POST /tasks/{task_id}/delete     — delete it; 303 to the list. A task whose session is
                                     live needs ``confirm=1`` (the page's dialog sends it);
                                     without it the answer is a confirmation page

The pages act through :class:`~archie_orchestrator.tasks.TaskService`, the service behind
``/api/tasks``, as the logged-in operator (``access.current_user``); any logged-in user may
use them. :class:`~archie_orchestrator.access.AccessMiddleware` checks the login and, for a
POST, the ``Origin``. Task text is untrusted and is escaped everywhere (Jinja autoescape);
the full last reply goes through ``markdown()``, which escapes raw HTML.

The approval card follows the form conventions in ``forms.py``: a 422 page with every
field's error, a 200 page for htmx, else a 303 back with ``saved=1``. New task is a plain
form (no htmx), because a successful create goes to the new task's own page. The action
buttons are plain forms answered with a 303; a refused action (409) shows the task's page
with the reason and that status, and an unknown task is a 404 page.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from archie_shared.config import ConfigError
from archie_shared.config_errors import FieldError
from archie_shared.schemas import expand_workspace_root
from archie_shared.tasks import MODEL_MAX, TITLE_MAX, TaskView, format_task_id, parse_task_id
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import access, forms, workspaces
from archie_orchestrator.credential_store import CredentialsLocked
from archie_orchestrator.tasks import BACKENDS, TIERS, TaskError, TaskService, field_errors
from archie_orchestrator.users import UserStore
from archie_orchestrator.web import STATUS_TONES, _fmt_activity, _viewer_response, templates

log = logging.getLogger(__name__)

ENDED_SHOWN = 20
"""Ended tasks on the list: the most recently started (D22)."""
REPLY_LIST_CHARS = 500
"""Characters of the last reply a list row shows (D10)."""
UNSTARTED = frozenset({"pending", "queued"})
LIVE_RUNNING = frozenset({"starting", "working", "idle", "stopping"})
"""States in the running bucket; an unseen idle session needs attention instead."""
UNDELIVERED_NOTICE = "prompt not delivered; Run again or send it in the session"

LABELS = {
    "title": "Title",
    "prompt": "Prompt",
    "workspace": "Workspace",
    "backend": "Backend",
    "tier": "Tier",
    "model": "Model",
}
FORM_FIELDS: tuple[tuple[str, forms.FieldKind], ...] = (
    ("title", "text"),
    ("workspace", "text"),
    ("backend", "optional"),
    ("tier", "optional"),
    ("model", "optional"),
)
"""The form's fields other than ``prompt``, which is read verbatim."""

LIST_TEMPLATE = "tasks/list.html"
NEW_TEMPLATE = "tasks/new.html"
TASK_TEMPLATE = "tasks/task.html"


def state_badge(view: TaskView) -> tuple[str, str]:
    """A task's state as a badge's ``(label, tone)``."""
    if view.state == "pending":
        return ("Pending approval", "warn")
    if view.state == "queued":
        return ("Queued", "info")
    if view.state == "ended":
        return ("Ended", "neutral")
    if view.state == "idle" and view.unseen:
        return ("Finished, unseen", "ok")
    return STATUS_TONES.get(view.state, (view.state, "neutral"))


def is_live(view: TaskView) -> bool:
    """Whether the task's session is running (any state between queued and ended)."""
    return view.state not in UNSTARTED and view.state != "ended"


def textarea_value(text: str) -> str:
    """``text`` for a textarea's content: HTML drops one newline right after the opening
    tag, so a prompt that starts with one gets another in front."""
    return "\n" + text if text.startswith(("\n", "\r")) else text


templates.env.filters["when"] = _fmt_activity
templates.env.globals.update(
    task_badge=state_badge,
    task_live=is_live,
    task_ref=format_task_id,
    textarea_value=textarea_value,
)


def _service(request: Request) -> TaskService:
    return request.app.state.task_service


def _user_id(request: Request) -> str | None:
    user = access.current_user(request)
    return user.user_id if user is not None else None


def _task_id(request: Request) -> int | None:
    try:
        return parse_task_id(request.path_params["task_id"])
    except ValueError:
        return None


def _page(request: Request, template: str, context: dict, status_code: int = 200) -> Response:
    context = {"user": access.current_user(request), **context}
    return _viewer_response(request, template, context, status_code=status_code)


def _not_found(request: Request) -> Response:
    return _page(request, "tasks/not_found.html", {}, status_code=404)


def _store_failed(request: Request, exc: sqlite3.Error) -> Response:
    log.error("Task store failed: %s", exc)
    context = {"message": "The task store can't be used. Try again in a moment."}
    return _page(request, "tasks/error.html", context, status_code=500)


def _sentence(message: str) -> str:
    """A service message as a sentence: capital first letter, final full stop."""
    text = message[:1].upper() + message[1:]
    return text if text.endswith((".", "?", "!")) else text + "."


def _usernames(db, user_ids: Iterable[str | None]) -> dict[str, str]:
    """Each known user id's username; an id that can't be looked up is left out."""
    names: dict[str, str] = {}
    wanted = {user_id for user_id in user_ids if user_id}
    if not wanted:
        return names
    try:
        store = UserStore(db)
        for user_id in wanted:
            user = store.get(user_id)
            if user is not None:
                names[user_id] = user.username
    except (sqlite3.Error, CredentialsLocked, ValueError) as exc:
        log.warning("Cannot look up task creators: %s", exc)
    return names


async def _names(service: TaskService, views: Iterable[TaskView]) -> dict[str, str]:
    ids = [user_id for view in views for user_id in (view.created_by, view.approved_by)]
    return await asyncio.to_thread(_usernames, service.store.db, ids)


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------


def buckets(views: Iterable[TaskView]) -> dict[str, list[TaskView]]:
    """Tasks grouped for the list (D22), in the order the list shows them.

    ``pending`` and ``queued`` oldest first (the start order); ``attention`` (a blocked or
    errored session, an idle one with a finished turn not yet seen, or a prompt that
    wasn't delivered) and ``running`` latest started first; ``ended`` the
    :data:`ENDED_SHOWN` most recently started.
    """
    found = list(views)
    by_created = sorted(found, key=lambda view: (view.created_at, view.id))
    by_started = sorted(found, key=lambda view: (view.started_at or "", view.id), reverse=True)

    def attention(view: TaskView) -> bool:
        unseen = view.state == "idle" and view.unseen
        return view.state in ("blocked", "error") or unseen or view.undelivered

    live = [view for view in by_started if is_live(view)]
    return {
        "pending": [view for view in by_created if view.state == "pending"],
        "queued": [view for view in by_created if view.state == "queued"],
        "attention": [view for view in live if attention(view)],
        "running": [view for view in live if not attention(view) and view.state in LIVE_RUNNING],
        "ended": [view for view in by_started if view.state == "ended"][:ENDED_SHOWN],
    }


async def list_page(request: Request) -> Response:
    """GET /tasks — what needs the operator first, then the work under way.

    Only the tasks the buckets can show are read: every unended one and the
    :data:`ENDED_SHOWN` most recently started of the rest. The last reply is read only for
    the rows shown with a session (D22).
    """
    service = _service(request)
    try:
        grouped = buckets(await service.unended_and_recent(ENDED_SHOWN))
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    for key in ("attention", "running", "ended"):
        grouped[key] = [
            await service.with_last_reply(view, limit=REPLY_LIST_CHARS) for view in grouped[key]
        ]
    shown = [view for rows in grouped.values() for view in rows]
    context = {
        "buckets": grouped,
        "names": await _names(service, shown),
        "ended_shown": ENDED_SHOWN,
        "undelivered_notice": UNDELIVERED_NOTICE,
    }
    return _page(request, LIST_TEMPLATE, context)


# ---------------------------------------------------------------------------
# The form
# ---------------------------------------------------------------------------


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n")


def read_form(form: FormData, stored_prompt: str | None = None) -> dict[str, Any]:
    """The task fields a New task or approval-card form submitted.

    The prompt is kept verbatim except that the browser's CRLF line breaks become LF.
    When that equals ``stored_prompt`` (the task's, on the approval card) with its own
    CRLFs made LF, the stored prompt is used exactly, so an untouched prompt is no change
    even when it was stored with CRLFs. Empty backend, tier and model are None (the
    defaults); ``approve`` is whether a submit button named it was used.
    """
    data = forms.form_value(form, FORM_FIELDS)
    prompt = form.get("prompt")
    if isinstance(prompt, str):
        prompt = _lf(prompt)
        if stored_prompt is not None and prompt == _lf(stored_prompt):
            prompt = stored_prompt
        data["prompt"] = prompt
    data["approve"] = "approve" in form
    return data


def _errors(exceptions: Iterable[TaskError]) -> list[FieldError]:
    return [FieldError(exc.field or "", _sentence(str(exc))) for exc in exceptions]


async def _form_context(
    request: Request, values: Mapping[str, Any], errors: list[FieldError] | None = None
) -> dict[str, Any]:
    """What the task fields need: the values, the workspace and backend choices."""
    service = _service(request)
    try:
        config = service.config()
        default_backend = config.global_.backend
        names = [
            ws.name
            for ws in await asyncio.to_thread(
                workspaces.list_workspaces, expand_workspace_root(config)
            )
        ]
    except ConfigError:
        default_backend, names = None, []
    workspace = values.get("workspace") or ""
    if workspace and workspace not in names:
        names.append(workspace)  # keep a stored or typed name that no longer exists
    backend_default = f"Default ({default_backend})" if default_backend else "Default"
    return {
        "values": {name: values.get(name) for name in LABELS},
        "errors": errors or [],
        "labels": LABELS,
        "workspace_options": [(name, name) for name in names],
        "backend_options": [("", backend_default), *((b, b.capitalize()) for b in BACKENDS)],
        "tier_options": [("", "Backend default"), *((t, t.capitalize()) for t in TIERS)],
        "title_max": TITLE_MAX,
        "model_max": MODEL_MAX,
    }


def _values(view: TaskView) -> dict[str, Any]:
    return {name: getattr(view, name) for name in LABELS}


# ---------------------------------------------------------------------------
# New task
# ---------------------------------------------------------------------------


async def new_page(request: Request) -> Response:
    """GET /tasks/new — the New task form."""
    return _page(request, NEW_TEMPLATE, await _form_context(request, {}))


async def new_create(request: Request) -> Response:
    """POST /tasks/new — create the task (and approve it with "Create & approve").

    Invalid fields are a 422 page with every field's error; a created task is a 303 to
    its page.
    """
    data = read_form(await request.form())
    errors = _errors(field_errors(data))
    if not errors:
        try:
            created = await _service(request).create(data, user_id=_user_id(request))
        except TaskError as exc:
            errors = _errors([exc])
        except sqlite3.Error as exc:
            return _store_failed(request, exc)
        else:
            return RedirectResponse(f"/tasks/{created.id}", status_code=303)
    context = await _form_context(request, data, errors)
    return _page(request, NEW_TEMPLATE, context, status_code=422)


# ---------------------------------------------------------------------------
# One task
# ---------------------------------------------------------------------------


async def _task_context(
    request: Request,
    view: TaskView,
    *,
    values: Mapping[str, Any] | None = None,
    errors: list[FieldError] | None = None,
    notice: str | None = None,
) -> dict[str, Any]:
    """The task page's context. ``values`` are the card's submitted values after a failed
    save (else the stored ones); ``notice`` is why an action was refused."""
    service = _service(request)
    if view.session_id is not None:
        view = await service.with_last_reply(view)
    context = await _form_context(request, values if values is not None else _values(view))
    context.update(
        task=view,
        errors=errors or [],
        changed=values is not None,
        notice=notice,
        names=await _names(service, [view]),
        saved=forms.just_saved(request),
        undelivered_notice=UNDELIVERED_NOTICE,
    )
    return context


async def _task_page(
    request: Request, task_id: int, *, notice: str | None = None, status_code: int = 200
) -> Response:
    try:
        view = await _service(request).get(task_id)
    except TaskError as exc:
        if exc.status == 404:
            return _not_found(request)
        raise
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    context = await _task_context(request, view, notice=notice)
    return _page(request, TASK_TEMPLATE, context, status_code=status_code)


async def _refused(request: Request, task_id: int, exc: TaskError) -> Response:
    """An action the service refused: the task's page with the reason and its status."""
    if exc.status == 404:
        return _not_found(request)
    return await _task_page(request, task_id, notice=_sentence(str(exc)), status_code=exc.status)


async def task_page(request: Request) -> Response:
    """GET /tasks/{task_id} — one task; an id that isn't a task's is a 404 page."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    return await _task_page(request, task_id)


async def task_save(request: Request) -> Response:
    """POST /tasks/{task_id} — save the approval card: Save, or Save & approve.

    A change clears the approval unless the same save approves (D13). Invalid fields are
    a 422 page showing what was submitted; a task that started meanwhile is a 409 page.
    """
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    service = _service(request)
    form = await request.form()
    url = f"/tasks/{task_id}"
    try:
        stored = await asyncio.to_thread(service.store.get, task_id)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    if stored is None:
        return _not_found(request)
    data = read_form(form, stored.prompt)
    errors = _errors(field_errors(data))
    try:
        if errors:
            view = await service.get(task_id)
        else:
            try:
                view = await service.update(task_id, data, user_id=_user_id(request))
            except TaskError as exc:
                if exc.status not in (400, 413):
                    return await _refused(request, task_id, exc)
                errors = _errors([exc])
                view = await service.get(task_id)
    except TaskError as exc:
        return await _refused(request, task_id, exc)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    if errors:
        context = await _task_context(request, view, values=data, errors=errors)
    else:
        context = await _task_context(request, view)
    return forms.save_response(request, TASK_TEMPLATE, context, errors=errors, redirect=url)


async def task_approve(request: Request) -> Response:
    """POST /tasks/{task_id}/approve — approve it as it is; 303 to the task."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    try:
        await _service(request).approve(task_id, user_id=_user_id(request))
    except TaskError as exc:
        return await _refused(request, task_id, exc)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse(f"/tasks/{task_id}", status_code=303)


async def task_run_again(request: Request) -> Response:
    """POST /tasks/{task_id}/run-again — an approved copy (D15); 303 to the copy."""
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    try:
        created = await _service(request).run_again(task_id, user_id=_user_id(request))
    except TaskError as exc:
        return await _refused(request, task_id, exc)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse(f"/tasks/{created.id}", status_code=303)


async def task_delete(request: Request) -> Response:
    """POST /tasks/{task_id}/delete — remove the task (D14); 303 to the list.

    A task whose session is live, posted without ``confirm=1``, gets a page saying the
    session keeps running, whose form posts ``confirm=1``. Other tasks go at once.
    """
    task_id = _task_id(request)
    if task_id is None:
        return _not_found(request)
    form = await request.form()
    service = _service(request)
    try:
        if form.get("confirm") != "1":
            view = await service.get(task_id)
            if is_live(view):
                return _page(request, "tasks/confirm_delete.html", {"task": view})
        await service.delete(task_id)
    except TaskError as exc:
        return await _refused(request, task_id, exc)
    except sqlite3.Error as exc:
        return _store_failed(request, exc)
    return RedirectResponse("/tasks", status_code=303)


routes = [
    Route("/tasks", list_page, methods=["GET"]),
    Route("/tasks/new", new_page, methods=["GET"]),  # before /tasks/{task_id}
    Route("/tasks/new", new_create, methods=["POST"]),
    Route("/tasks/{task_id}", task_page, methods=["GET"]),
    Route("/tasks/{task_id}", task_save, methods=["POST"]),
    Route("/tasks/{task_id}/approve", task_approve, methods=["POST"]),
    Route("/tasks/{task_id}/run-again", task_run_again, methods=["POST"]),
    Route("/tasks/{task_id}/delete", task_delete, methods=["POST"]),
]
