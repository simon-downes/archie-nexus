"""Shared task records and status literals for autonomous work."""

from typing import Literal

import msgspec

TaskStatus = Literal["pending", "in_progress", "blocked", "done", "cancelled"]


class TaskRecord(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """The durable task record exchanged with interactive and task sessions."""

    id: int
    title: str
    status: TaskStatus
    status_reason: str | None = None
    after_id: int | None = None
    source: str | None = None
    workspace: str | None = None
    backend: Literal["native", "kiro"] | None = None
    model: str | None = None
    request: str = ""
    brief: str = ""
    plan: str | None = None
    journal: str | None = None
    review: str | None = None
    result: str | None = None
    created_by: str | None = None
    created_at: str = ""
    updated_at: str = ""


FINAL_TASK_STATUSES = frozenset({"done", "cancelled"})
"""Task statuses that cannot be written again."""
