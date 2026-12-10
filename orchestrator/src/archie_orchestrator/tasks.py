"""Task persistence and caller authorization for agent task operations."""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from archie_shared.tasks import TaskRecord

from archie_orchestrator.store import TaskStore

log = logging.getLogger(__name__)

SESSION_NAME_MAX = 80
"""A task session is named after its task; session names are at most 80 characters."""


def session_name(task: TaskRecord) -> str:
    """The session name for a task: its title without control characters, cut to fit."""
    title = "".join(" " if unicodedata.category(c) == "Cc" else c for c in task.title)
    title = " ".join(title.split()) or f"T-{task.id}"
    if len(title) > SESSION_NAME_MAX:
        title = title[: SESSION_NAME_MAX - 1].rstrip() + "…"
    return title


class TaskError(ValueError):
    """A task operation was invalid or not allowed."""

    def __init__(self, message: str, *, code: str = "invalid", status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class TaskService:
    """Validate task operations and delegate durable writes to :class:`TaskStore`.

    ``tracker`` (set by the app) is used to stop task sessions once their outcome is
    stored; without it nothing is stopped.
    """

    def __init__(
        self, db: Path, *, now: Callable[[], str] | None = None, tracker: Any = None
    ) -> None:
        self.store = TaskStore(db)
        self.tracker = tracker
        self._now = now or (lambda: datetime.now(UTC).isoformat())

    def submit(self, data: Mapping[str, Any], *, created_by: str | None = None) -> TaskRecord:
        """Submit one pending task from an interactive caller."""
        if "chain" in data:
            raise TaskError(
                "chain submission is not available yet", code="not_implemented", status=400
            )
        title = self._text(data, "title")
        request = self._text(data, "request")
        brief = self._text(data, "brief")
        workspace = data.get("workspace")
        if workspace is not None and (not isinstance(workspace, str) or not workspace.strip()):
            raise TaskError("workspace must be a non-empty string or null")
        backend = data.get("backend")
        if backend is not None and backend not in {"native", "kiro"}:
            raise TaskError("backend must be 'native', 'kiro' or null")
        model = data.get("model")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise TaskError("model must be a non-empty string or null")
        after_id = data.get("after_id")
        if after_id is not None:
            raise TaskError(
                "after_id is only available for chain submission", code="not_implemented"
            )
        now = self._now()
        return self.store.create(
            title=title,
            status="pending",
            after_id=None,
            source=self._optional_text(data, "source"),
            workspace=workspace.strip() if isinstance(workspace, str) else None,
            backend=backend,
            model=model.strip() if isinstance(model, str) else None,
            request=request,
            brief=brief,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )

    async def start(self, task_id: int, tracker: Any, config: Any) -> TaskRecord:
        """Claim one pending task and start its task session.

        The task is set to ``in_progress`` first, atomically, so two callers can't start
        it twice. A start that fails blocks the task with the error; nothing retries.

        Raises:
            TaskError: If the task is unknown (404) or not pending (409).
        """
        task = await asyncio.to_thread(self.get, task_id)
        claimed = await asyncio.to_thread(
            self.store.transition,
            task.id,
            ("pending",),
            status="in_progress",
            status_reason=None,
            updated_at=self._now(),
        )
        if claimed is None:
            raise TaskError(
                f"Task T-{task.id} is not pending ({task.status})", code="conflict", status=409
            )
        workspace = task.workspace or config.global_.scratch_workspace
        try:
            if not workspace:
                raise ValueError("the task has no workspace and no scratch workspace is set")
            await tracker.create(
                workspace,
                backend=task.backend or config.global_.backend,
                name=session_name(task),
                config=config,
                task_id=task.id,
                model=task.model,
            )
        except Exception as exc:  # noqa: BLE001 — a start failure blocks this task
            blocked = await asyncio.to_thread(
                self.store.transition,
                task.id,
                ("in_progress",),
                status="blocked",
                status_reason=f"task session failed to start: {exc or type(exc).__name__}",
                updated_at=self._now(),
            )
            return blocked or await asyncio.to_thread(self.get, task.id)
        return claimed

    async def on_session_event(self, record: Any, reason: str) -> None:
        """Block an in-progress task whose session ended a turn or stopped.

        Called by the tracker's ``task_hook``. A task that already finished, blocked or
        was cancelled is left alone, so the turn end that follows ``finish`` is a no-op.
        A live session is stopped after the task is blocked.
        """
        task_id = record.task_id
        if task_id is None:
            return
        try:
            blocked = await asyncio.to_thread(
                self.store.transition,
                task_id,
                ("in_progress",),
                status="blocked",
                status_reason=reason,
                updated_at=self._now(),
            )
        except KeyError:
            return
        if blocked is not None:
            log.info("Task T-%d blocked: %s", task_id, reason)
        if not record.ended and self.tracker is not None:
            await self.stop_session(record.session_id)

    async def stop_session(self, session_id: str) -> None:
        """Stop a task session; a failure is logged, the task outcome is already stored."""
        if self.tracker is None:
            return
        try:
            await self.tracker.stop(session_id)
        except Exception as exc:  # noqa: BLE001 — the outcome is durable either way
            log.info("Task session %s not stopped: %s", session_id, exc)

    def list(self) -> list[TaskRecord]:
        """List all tasks."""
        return self.store.list()

    def get(self, task_id: int) -> TaskRecord:
        """Get a task or raise a structured not-found error."""
        record = self.store.get(self._id(task_id))
        if record is None:
            raise TaskError(f"Task T-{task_id} not found", code="not_found", status=404)
        return record

    def write_plan(self, task_id: int, caller_task_id: int | None, text: str) -> TaskRecord:
        """Replace the current Plan from the owning task session."""
        self._own(task_id, caller_task_id)
        return self._update_text(task_id, "plan", text)

    def append_journal(self, task_id: int, caller_task_id: int | None, text: str) -> TaskRecord:
        """Append one named Journal entry from the owning task session."""
        self._own(task_id, caller_task_id)
        return self._append(task_id, "journal", text)

    def append_review(self, task_id: int, caller_task_id: int | None, text: str) -> TaskRecord:
        """Append one named Review entry from the owning task session."""
        self._own(task_id, caller_task_id)
        return self._append(task_id, "review", text)

    def _append(self, task_id: int, field: str, text: str) -> TaskRecord:
        try:
            return self.store.append(
                self._id(task_id), field, self._entry(field.title(), text), self._now()
            )
        except KeyError:
            raise TaskError(f"Task T-{task_id} not found", code="not_found", status=404) from None
        except ValueError as exc:
            raise TaskError(str(exc), code="conflict", status=409) from None

    def block(self, task_id: int, caller_task_id: int | None, question: str) -> TaskRecord:
        """Block the owning task and store the question in ``status_reason``."""
        self._own(task_id, caller_task_id)
        reason = self._text_value(question, "question")
        return self._transition(task_id, status="blocked", status_reason=reason, result=None)

    def finish(self, task_id: int, caller_task_id: int | None, result: str) -> TaskRecord:
        """Finish the owning task with its one-write Result."""
        self._own(task_id, caller_task_id)
        value = self._text_value(result, "result")
        return self._transition(task_id, status="done", status_reason=None, result=value)

    def _transition(self, task_id: int, **fields: object) -> TaskRecord:
        """Finish or block: only an ``in_progress`` task, so an outcome is written once."""
        try:
            updated = self.store.transition(
                self._id(task_id), ("in_progress",), updated_at=self._now(), **fields
            )
        except KeyError:
            raise TaskError(f"Task T-{task_id} not found", code="not_found", status=404) from None
        if updated is None:
            current = self.store.get(task_id)
            status = current.status if current is not None else "missing"
            raise TaskError(
                f"Task T-{task_id} is not in progress ({status})", code="conflict", status=409
            )
        return updated

    def _update_text(self, task_id: int, field: str, text: str) -> TaskRecord:
        value = self._text_value(text, field)
        try:
            return self.store.update(self._id(task_id), **{field: value, "updated_at": self._now()})
        except KeyError:
            raise TaskError(f"Task T-{task_id} not found", code="not_found", status=404) from None
        except ValueError as exc:
            raise TaskError(str(exc), code="conflict", status=409) from None

    def _own(self, task_id: int, caller_task_id: int | None) -> None:
        if caller_task_id != self._id(task_id):
            raise TaskError(
                "task session may only write its own task", code="forbidden", status=403
            )

    @staticmethod
    def _id(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise TaskError("task id must be a positive integer")
        return value

    @staticmethod
    def _text(data: Mapping[str, Any], key: str) -> str:
        return TaskService._text_value(data.get(key), key)

    @staticmethod
    def _text_value(value: object, key: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise TaskError(f"{key} must be a non-blank string")
        return value.strip()

    @staticmethod
    def _optional_text(data: Mapping[str, Any], key: str) -> str | None:
        value = data.get(key)
        if value is None:
            return None
        return TaskService._text_value(value, key)

    @staticmethod
    def _entry(kind: str, text: str) -> str:
        return f"### {kind}\n\n{TaskService._text_value(text, kind.lower())}"
