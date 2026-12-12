"""Archie's task records: create a task from a Brief, work one, read and list them (plan 131).

Every call goes through the agent's local socket (``POST /tasks``), which forwards it to
the orchestrator's ``POST /api/agent/tasks`` with the session's token. The orchestrator
decides what the calling session may do; this module never sees the token.

A task being worked keeps its artefacts in working files (:mod:`.files`): ``start``
writes the ones missing from the record (never replacing a file), and ``save`` and
``finish`` send what they hold.
"""

# Annotations stay strings: this module's ``list`` tool shadows the builtin.
from __future__ import annotations

import asyncio
from typing import Any

from archie_agent import local_api
from archie_agent.exec.plugin import ToolError, tool
from archie_shared.tasks import parse_task_id

from . import files


class TasksError(ToolError):
    """A task call failed; the message is the orchestrator's (or the agent's) reason."""


def task_id(value: int | str) -> int:
    """A task id from ``42``, ``"42"`` or ``"T-42"``.

    Raises:
        TasksError: For anything else.
    """
    try:
        return parse_task_id(value)
    except ValueError:
        raise TasksError(f"not a task id: {value!r} (use 42 or 'T-42')") from None


UNKNOWN_OUTCOME = (
    "the outcome is unknown: the orchestrator may have done it; check tasks.list or "
    "tasks.get before retrying"
)
"""Added to a failed ``create`` or ``start`` that got no answer from the orchestrator."""


async def _call(operation: str, **payload: Any) -> Any:
    try:
        return await asyncio.to_thread(
            local_api.request, "POST", "/tasks", {"op": operation, **payload}
        )
    except local_api.LocalApiError as exc:
        message = f"tasks.{operation} failed: {exc}"
        # 503 (the agent couldn't get an answer), a timeout or no socket: the write may
        # have committed, and repeating a create would make a second task.
        if operation in {"create", "start"} and exc.status in {None, 503}:
            message += f"; {UNKNOWN_OUTCOME}"
        raise TasksError(message) from None


@tool(namespace="tasks")
async def create(
    title: str,
    request: str,
    brief: str,
    skill: str = "build",
    sources: list[str] | None = None,
) -> dict:
    """Create a ``pending`` task from a Brief; it runs where this session runs.

    Args:
        title: 1-80 characters, one line.
        request: The original ask, verbatim.
        brief: The agreed Brief.
        skill: ``build``, ``research`` or ``task``.
        sources: Issue references, e.g. ``github:org/repo#12``.

    Returns:
        The task record.
    """
    payload: dict[str, Any] = {
        "title": title,
        "request": request,
        "brief": brief,
        "skill": skill,
    }
    if sources is not None:
        payload["sources"] = sources
    return (await _call("create", **payload))["task"]


@tool(namespace="tasks")
async def start(
    id: int | str | None = None,
    title: str | None = None,
    request: str | None = None,
    brief: str | None = None,
    skill: str = "build",
    sources: list[str] | None = None,
) -> dict:
    """Work a task in this session: bind task ``id``, or create one bound to this session.

    Binding takes a ``pending`` or ``ready`` task, a stalled one, or one already bound
    here. Either way the task becomes ``in_progress``, this session is named after it
    (unless the user named it), and each artefact without a working file gets one from the
    record. An existing working file is never replaced, so calling it again is safe.

    Args:
        id: The task to bind, 42 or ``"T-42"``; leave out to create a new task.
        title: For a new task: 1-80 characters, one line.
        request: For a new task: the original ask, verbatim.
        brief: For a new task: the agreed Brief.
        skill: For a new task: ``build``, ``research`` or ``task``.
        sources: For a new task: issue references, e.g. ``github:org/repo#12``.

    Returns:
        The task record plus ``files``: each artefact's working-file path
        (``brief``, ``plan``, ``review``, ``result``), whether or not it exists yet.
    """
    if id is not None:
        if title is not None or request is not None or brief is not None or sources is not None:
            raise TasksError("tasks.start takes id alone, or title, request and brief without id")
        payload: dict[str, Any] = {"id": task_id(id)}
    else:
        payload = {"title": title, "request": request, "brief": brief, "skill": skill}
        if sources is not None:
            payload["sources"] = sources
    record = (await _call("start", **payload))["task"]
    written = await asyncio.to_thread(files.write, record)
    return {**record, "files": written}


@tool(namespace="tasks")
async def save(id: int | str, artefact: str) -> dict:
    """Send one working file (``brief``, ``plan``, ``review`` or ``result``) to the task.

    The task must be this session's, ``in_progress``. Edit the file at the path
    ``tasks.start`` returned first.

    Returns:
        The task record.
    """
    number = task_id(id)
    if artefact not in files.ARTEFACTS:
        raise TasksError(f"artefact must be one of {', '.join(files.ARTEFACTS)}")
    text = await asyncio.to_thread(files.read, number, artefact)
    if text is None:
        raise TasksError(f"there is no working file {files.paths(number)[artefact]}")
    return (await _call("save", id=number, artefact=artefact, text=text))["task"]


@tool(namespace="tasks")
async def finish(id: int | str) -> dict:
    """Mark this session's task ``done``, sending every working file that has text.

    ``result.md`` must exist and not be blank; ``brief.md``, ``plan.md`` and ``review.md``
    are sent when present and not blank.

    Returns:
        The task record.
    """
    number = task_id(id)
    found: dict[str, Any] = {}
    for name in files.ARTEFACTS:
        text = await asyncio.to_thread(files.read, number, name)
        if text is not None and text.strip():
            found[name] = text
    if "result" not in found:
        path = files.paths(number)["result"]
        raise TasksError(f"write the Result to {path} first (it is missing or blank)")
    return (await _call("finish", id=number, **found))["task"]


@tool(namespace="tasks")
async def get(id: int | str) -> dict:
    """One task with its Brief, Plan, Review and Result; ``id`` is 42 or ``"T-42"``."""
    return (await _call("get", id=task_id(id)))["task"]


@tool(namespace="tasks")
async def list(status: str | list[str] | None = None, limit: int = 20) -> list[dict]:
    """Task summaries newest first (no text), optionally only some statuses.

    Args:
        status: One status or a list: ``pending``, ``ready``, ``in_progress``, ``done``.
        limit: 1-100.
    """
    payload: dict[str, Any] = {"limit": limit}
    if status is not None:
        payload["status"] = [status] if isinstance(status, str) else status
    return (await _call("list", **payload))["tasks"]
