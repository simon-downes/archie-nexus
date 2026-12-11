"""Task records: the Brief, Plan, Review and Result of one piece of work (plan 131).

A task lives in the orchestrator's ``tasks`` table. Sessions read and write it through
``POST /api/agent/tasks``; these structs are what that route (and later the operator
routes) return. ``stalled`` is computed by the orchestrator, never stored.
"""

from typing import Literal

import msgspec

TaskStatus = Literal["pending", "ready", "in_progress", "done"]
"""``pending`` waits for the operator; ``ready`` waits for capacity; ``done`` is final."""

TaskSkill = Literal["build", "research", "task"]
"""The process skill a session started for the task runs (``/<skill> T-<id>``)."""


class TaskRecord(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """One task with all its text.

    Attributes:
        id: Shown as ``T-<id>``.
        title: 1-80 characters, no control characters.
        status: Where the task is in its lifecycle.
        skill: The process skill that works it.
        request: The original ask, verbatim.
        brief: The contract the work is done against.
        created_at: ISO 8601 UTC.
        updated_at: ISO 8601 UTC.
        sources: Issue references, e.g. ``github:org/repo#12``.
        session_id: The latest session bound to the task, if any.
        workspace: Workspace a started session uses; None means the scratch workspace.
        backend: Backend a started session uses; None means the default.
        model: Model a started session uses; None means the backend default.
        plan: The stored Plan.
        review: The stored Review rounds.
        result: The Result, set when the task is done.
        created_by: ``users.user_id`` of the creating session's owner.
        stalled: ``in_progress`` with no live session working it (computed).
    """

    id: int
    title: str
    status: TaskStatus
    skill: TaskSkill
    request: str
    brief: str
    created_at: str
    updated_at: str
    sources: list[str] = []
    session_id: str | None = None
    workspace: str | None = None
    backend: Literal["native", "kiro"] | None = None
    model: str | None = None
    plan: str | None = None
    review: str | None = None
    result: str | None = None
    created_by: str | None = None
    stalled: bool = False


class TaskSummary(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """A task without its text (request, Brief, Plan, Review, Result), for lists."""

    id: int
    title: str
    status: TaskStatus
    skill: TaskSkill
    created_at: str
    updated_at: str
    sources: list[str] = []
    session_id: str | None = None
    workspace: str | None = None
    backend: Literal["native", "kiro"] | None = None
    model: str | None = None
    created_by: str | None = None
    stalled: bool = False


def summarize(record: TaskRecord) -> TaskSummary:
    """The summary of a record: every field except the task's text."""
    return TaskSummary(
        id=record.id,
        title=record.title,
        status=record.status,
        skill=record.skill,
        created_at=record.created_at,
        updated_at=record.updated_at,
        sources=list(record.sources),
        session_id=record.session_id,
        workspace=record.workspace,
        backend=record.backend,
        model=record.model,
        created_by=record.created_by,
        stalled=record.stalled,
    )
