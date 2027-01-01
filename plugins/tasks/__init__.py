"""Tasks: queue a first prompt for a new session, for an operator to approve.

Every call goes to the agent's local socket (``POST /tasks``), which forwards it to the
orchestrator's ``POST /api/agent/tasks`` with the session's token. The orchestrator decides
what the calling session may do: create (always pending), list and get. This module never
sees the token, and nothing here can approve, edit, start or delete a task.
"""

# Annotations stay strings: this module's ``list`` tool shadows the builtin.
from __future__ import annotations

import asyncio
from typing import Any

from archie_agent import local_api
from archie_agent.exec.plugin import ToolError, require_read, require_write, tool
from archie_shared.tasks import format_task_id, parse_task_id

PENDING = (
    "{ref} is pending: it waits for an operator to approve it, then starts in a new session. "
    "Don't wait for it or create it again."
)
UNKNOWN_OUTCOME = (
    "the outcome is unknown: the task may have been created; check tasks.list before "
    "creating it again"
)
"""Added to a failed ``create`` that got no answer from the orchestrator."""


class TasksError(ToolError):
    """A task call failed; the message is the orchestrator's (or the agent's) reason."""


class TasksPolicyError(TasksError):
    """The plugin's tool policy turns this call off."""


def _task_id(value: int | str) -> int:
    try:
        return parse_task_id(value)
    except ValueError:
        raise TasksError(f"not a task id: {value!r} (use 42 or 'T-42')") from None


async def _call(operation: str, **payload: Any) -> Any:
    try:
        return await asyncio.to_thread(
            local_api.request, "POST", "/tasks", {"op": operation, **payload}
        )
    except local_api.LocalApiError as exc:
        message = f"tasks.{operation} failed: {exc}"
        # 503 (the agent got no answer), a timeout or no socket: the create may have been
        # stored, and repeating it would make a second task.
        if operation == "create" and exc.status in {None, 503}:
            message += f"; {UNKNOWN_OUTCOME}"
        raise TasksError(message) from None


@tool(namespace="tasks")
async def create(
    title: str,
    prompt: str,
    workspace: str | None = None,
    backend: str | None = None,
    tier: str | None = None,
) -> dict:
    """Queue a first prompt for a new session; it is pending until an operator approves it.

    Args:
        title: 1-80 characters, one line; the new session's name.
        prompt: The first user message, sent verbatim (at most 64 KiB).
        workspace: The workspace to start in; defaults to this session's.
        backend: ``native`` or ``kiro``; defaults to the configured backend.
        tier: ``light``, ``standard`` or ``deep``; defaults to the backend's default model.

    Returns:
        ``task`` (the stored task, state ``pending``) and ``message``.
    """
    require_write(TasksPolicyError, "creating tasks is disabled by policy")
    payload: dict[str, Any] = {"title": title, "prompt": prompt}
    for name, value in (("workspace", workspace), ("backend", backend), ("tier", tier)):
        if value is not None:
            payload[name] = value
    task = (await _call("create", **payload))["task"]
    return {"task": task, "message": PENDING.format(ref=format_task_id(task["id"]))}


@tool(namespace="tasks")
async def get(id: int | str) -> dict:
    """One task with its prompt and state; ``id`` is 42 or ``"T-42"``."""
    require_read(TasksPolicyError, "reading tasks is disabled by policy")
    return (await _call("get", id=_task_id(id)))["task"]


@tool(namespace="tasks")
async def list(limit: int = 20) -> list[dict]:
    """The newest tasks first, without their prompts; ``limit`` is 1-100."""
    require_read(TasksPolicyError, "reading tasks is disabled by policy")
    return (await _call("list", limit=limit))["tasks"]
