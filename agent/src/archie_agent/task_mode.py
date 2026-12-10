"""Task mode: a session the orchestrator started for one task (``ARCHIE_TASK_ID``).

A task session pulls its task from the orchestrator, builds its one prompt from the
Brief, and runs one turn. It takes no input: the agent's stream rejects every command.
Task operations go through ``host_config`` (the agent process holds the agent token);
exec subprocesses use the local API's ``/tasks`` proxy instead.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import msgspec

from archie_agent import host_config

log = logging.getLogger(__name__)

TASK_ID_ENV = "ARCHIE_TASK_ID"
TASK_MODEL_ENV = "ARCHIE_TASK_MODEL"
TASKS_PATH = "/api/agent/tasks"
NO_INPUT = "This is a task session: it takes no input. Cancel the task to stop it."


class TaskModeError(RuntimeError):
    """The task couldn't be read or written through the orchestrator."""


def task_id() -> int | None:
    """The task this session runs (``ARCHIE_TASK_ID``), or None for an interactive one.

    Raises:
        ValueError: If the variable is set but isn't a positive integer.
    """
    raw = os.environ.get(TASK_ID_ENV, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{TASK_ID_ENV} must be a positive integer, not {raw!r}") from None
    if value < 1:
        raise ValueError(f"{TASK_ID_ENV} must be a positive integer, not {raw!r}")
    return value


def task_model() -> str | None:
    """The task's model (``ARCHIE_TASK_MODEL``), or None for the backend's default."""
    return os.environ.get(TASK_MODEL_ENV, "").strip() or None


def call(operation: str, **payload: Any) -> Any:
    """One task operation through the orchestrator, with this session's agent token.

    Raises:
        TaskModeError: If the orchestrator can't be reached or answers with an error.
    """
    body = msgspec.json.encode({"op": operation, **payload})
    try:
        status, content = host_config.current().request("POST", TASKS_PATH, body)
    except (host_config.HostConfigError, OSError) as exc:
        raise TaskModeError(f"can't reach the task service: {exc}") from None
    try:
        reply = msgspec.json.decode(content) if content else None
    except msgspec.DecodeError:
        reply = None
    if status != 200:
        reason = reply.get("error") if isinstance(reply, dict) else None
        raise TaskModeError(f"task {operation} failed with HTTP {status}: {reason or 'no reason'}")
    return reply


def load_task(identifier: int) -> dict[str, Any]:
    """The task record, pulled from the orchestrator, with its predecessor if it has one.

    The predecessor's Result names what the task builds on (a branch to stack on, a
    document); it is under ``predecessor``.
    """
    task = call("get", id=identifier)
    if not isinstance(task, dict):
        raise TaskModeError("the task service returned no task")
    after = task.get("after_id")
    if after is not None:
        task = {**task, "predecessor": call("get", id=after)}
    return task


def block(identifier: int, reason: str) -> None:
    """Block the task with ``reason``; a failure is logged (nothing else can report it)."""
    try:
        call("block", id=identifier, question=reason)
    except TaskModeError as exc:
        log.error("Cannot block task T-%d (%s): %s", identifier, reason, exc)


def prompt(task: dict[str, Any]) -> str:
    """The task session's one user message: the task and its artefacts so far.

    The task-mode rules are in the system prompt; this carries the task itself, so a
    resumed task sees its Plan, Journal and Review from earlier sessions.
    """
    parts = [
        f"# Task T-{task.get('id')}: {task.get('title')}",
        "Do this task now, following the task-mode rules. The Brief is your authority.",
        f"\n## Brief\n\n{task.get('brief') or ''}",
    ]
    for field, heading in (("plan", "Plan"), ("journal", "Journal"), ("review", "Review")):
        if task.get(field):
            parts.append(f"\n## {heading} so far\n\n{task[field]}")
    predecessor = task.get("predecessor")
    if isinstance(predecessor, dict):
        parts.append(
            f"\n## Predecessor T-{predecessor.get('id')}: {predecessor.get('title')}\n\n"
            f"This task follows it. Its Result:\n\n{predecessor.get('result') or '(none)'}"
        )
    return "\n".join(parts)
