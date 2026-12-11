"""Archie's task records: create a task from a Brief, read one, list them (plan 131).

Every call goes through the agent's local socket (``POST /tasks``), which forwards it to
the orchestrator's ``POST /api/agent/tasks`` with the session's token. The orchestrator
decides what the calling session may do; this module never sees the token.
"""

# Annotations stay strings: this module's ``list`` tool shadows the builtin.
from __future__ import annotations

import asyncio
from typing import Any

from archie_agent import local_api
from archie_agent.exec.plugin import ToolError, tool


class TasksError(ToolError):
    """A task call failed; the message is the orchestrator's (or the agent's) reason."""


def task_id(value: int | str) -> int:
    """A task id from ``42``, ``"42"`` or ``"T-42"``.

    Raises:
        TasksError: For anything else.
    """
    if isinstance(value, str):
        text = value.strip()
        if text[:2] in {"T-", "t-"}:
            text = text[2:]
        if text.isdigit():
            value = int(text)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise TasksError(f"not a task id: {value!r} (use 42 or 'T-42')")
    return value


async def _call(operation: str, **payload: Any) -> Any:
    try:
        return await asyncio.to_thread(
            local_api.request, "POST", "/tasks", {"op": operation, **payload}
        )
    except local_api.LocalApiError as exc:
        raise TasksError(f"tasks.{operation} failed: {exc}") from None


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
