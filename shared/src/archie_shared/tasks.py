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

BOARD_STATUSES: tuple[TaskStatus, ...] = ("blocked", "in_progress", "pending")
"""The states a task board shows first, in this order (each oldest first)."""

BOARD_RECENT = 20
"""How many done or cancelled tasks a board shows, most recently ended first."""


class TaskBoard(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """The tasks the web list and the TUI show, in their order.

    ``blocked``, ``in_progress`` and ``pending`` are oldest first (``pending`` is then
    start order); ``recent`` is the last :data:`BOARD_RECENT` done or cancelled tasks,
    most recently ended first. Older tasks are found through the task query.
    """

    blocked: list[TaskRecord] = []
    in_progress: list[TaskRecord] = []
    pending: list[TaskRecord] = []
    recent: list[TaskRecord] = []

    def counts(self) -> dict[str, int]:
        """The number of tasks in each board state, zero counts left out."""
        return {
            status: len(getattr(self, status)) for status in BOARD_STATUSES if getattr(self, status)
        }
