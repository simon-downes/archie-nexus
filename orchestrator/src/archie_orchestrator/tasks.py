"""Task rules over :class:`~archie_orchestrator.store.TaskStore` (plan 131).

:class:`TaskService` validates every task operation, checks the caller, and computes
``stalled``. The agent route (``POST /api/agent/tasks``) calls it with the session its
bearer token names. Store calls run in worker threads; tracker reads stay on the event
loop, because the tracker's records are only changed there.
"""

from __future__ import annotations

import asyncio
import typing
import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import msgspec
from archie_shared.tasks import TaskRecord, TaskSkill, TaskStatus, TaskSummary, summarize

from archie_orchestrator.store import SessionStore, TaskStore

if TYPE_CHECKING:
    from archie_orchestrator.tracker import SessionTracker

TASK_STATUSES: tuple[str, ...] = typing.get_args(TaskStatus)
TASK_SKILLS: tuple[str, ...] = typing.get_args(TaskSkill)

TITLE_MAX = 80
"""Characters in a title (it becomes the session name, which has the same limit)."""
REQUEST_MAX = 64 * 1024
"""UTF-8 bytes in a request."""
ARTEFACT_MAX = 1024 * 1024
"""UTF-8 bytes in each artefact (Brief, Plan, Review, Result); larger is 413."""
SOURCES_MAX = 20
"""Entries in ``sources``."""
SOURCE_MAX = 200
"""Characters in one ``sources`` entry."""
LIST_DEFAULT = 20
LIST_MAX = 100

CREATE_FIELDS = frozenset({"title", "request", "brief", "skill", "sources"})
GET_FIELDS = frozenset({"id"})
LIST_FIELDS = frozenset({"status", "limit"})


class TaskError(Exception):
    """A task operation that can't be done; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now(UTC).isoformat()


class TaskService:
    """Validated task operations for sessions (and, later, operators).

    Args:
        db: The canonical database (``archie.db``), already migrated.
        tracker: The session tracker: caller records and live session ids.
        now: Returns the current time as ISO 8601 (tests pass a fixed clock).
    """

    def __init__(self, db: Path, tracker: SessionTracker, *, now: Callable[[], str] = _now) -> None:
        self.store = TaskStore(db)
        self.sessions = SessionStore(db)
        self.tracker = tracker
        self._now = now
        self.starting: set[int] = set()
        """Ids of tasks being started (D25); such a task isn't stalled. The scheduler adds
        an id before it claims the task and drops it once ``session_id`` is stored."""

    # -- operations ----------------------------------------------------------

    async def create(self, data: Mapping[str, Any], *, session_id: str) -> TaskRecord:
        """Store a ``pending`` task with the caller's workspace, backend, model and owner.

        Raises:
            TaskError: 400 for a bad or unknown field, 413 for an oversized Brief, 401 when
                the caller is no longer live.
        """
        _known(data, CREATE_FIELDS)
        fields = {
            "title": _title(data.get("title")),
            "request": _request(data.get("request")),
            "brief": _artefact(data.get("brief"), "brief"),
            "skill": _skill(data.get("skill")),
            "sources": _sources(data.get("sources")),
        }
        caller = self.tracker.live(session_id)
        if caller is None:
            raise TaskError("the calling session is not live", 401)
        owner = await asyncio.to_thread(self.sessions.owner_id, session_id)
        now = self._now()
        created = await asyncio.to_thread(
            self.store.create,
            **fields,
            status="pending",
            workspace=caller.workspace,
            backend=caller.backend,
            model=caller.model_key,
            created_by=owner,
            created_at=now,
            updated_at=now,
        )
        return self._with_stalled(created, self.tracker.live_ids())

    async def get(self, data: Mapping[str, Any]) -> TaskRecord:
        """One task by ``id``.

        Raises:
            TaskError: 400 for a bad or unknown field, 404 for an unknown task.
        """
        _known(data, GET_FIELDS)
        task_id = parse_id(data.get("id"))
        found = await asyncio.to_thread(self.store.get, task_id)
        if found is None:
            raise TaskError(f"there is no task T-{task_id}", 404)
        return self._with_stalled(found, self.tracker.live_ids())

    async def list(self, data: Mapping[str, Any]) -> list[TaskSummary]:
        """Summaries newest first, filtered by ``status`` (a list), at most ``limit``.

        Raises:
            TaskError: 400 for a bad or unknown field.
        """
        _known(data, LIST_FIELDS)
        statuses = _statuses(data.get("status"))
        limit = _limit(data.get("limit", LIST_DEFAULT))
        found = await asyncio.to_thread(self.store.list, statuses=statuses, limit=limit)
        live = self.tracker.live_ids()
        return [summarize(self._with_stalled(item, live)) for item in found]

    # -- stalled -------------------------------------------------------------

    def is_stalled(self, record: TaskRecord, live_ids: set[str]) -> bool:
        """``in_progress``, not being started, and no live session bound to it."""
        return (
            record.status == "in_progress"
            and record.id not in self.starting
            and (record.session_id is None or record.session_id not in live_ids)
        )

    def _with_stalled(self, record: TaskRecord, live_ids: set[str]) -> TaskRecord:
        return msgspec.structs.replace(record, stalled=self.is_stalled(record, live_ids))


# ---------------------------------------------------------------------------
# Field checks
# ---------------------------------------------------------------------------


def _known(data: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise TaskError(f"unknown field{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}")


def _has_control(text: str) -> bool:
    return any(unicodedata.category(c) == "Cc" for c in text)


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def parse_id(value: object) -> int:
    """A task id: a positive integer, as ``42`` or ``"T-42"``.

    Raises:
        TaskError: 400 when it is neither.
    """
    if isinstance(value, str):
        text = value.strip()
        if text[:2] in {"T-", "t-"}:
            text = text[2:]
        value = int(text) if text.isdigit() else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise TaskError("id must be a task id such as 42 or T-42")
    return value


def _title(value: object) -> str:
    if not isinstance(value, str):
        raise TaskError("title must be a string")
    if _has_control(value):
        raise TaskError("title must not contain control characters such as newlines")
    title = value.strip()
    if not 1 <= len(title) <= TITLE_MAX:
        raise TaskError(f"title must be 1-{TITLE_MAX} characters")
    return title


def _request(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaskError("request must be a non-blank string")
    if _utf8_size(value) > REQUEST_MAX:
        raise TaskError(f"request must be at most {REQUEST_MAX // 1024} KiB")
    return value


def _artefact(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaskError(f"{name} must be a non-blank string")
    if _utf8_size(value) > ARTEFACT_MAX:
        raise TaskError(f"{name} must be at most 1 MiB", 413)
    return value


def _skill(value: object) -> str:
    if value not in TASK_SKILLS:
        raise TaskError(f"skill must be one of {', '.join(TASK_SKILLS)}")
    return typing.cast(str, value)


def _sources(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > SOURCES_MAX:
        raise TaskError(f"sources must be a list of at most {SOURCES_MAX} strings")
    for item in value:
        if not isinstance(item, str) or not 1 <= len(item) <= SOURCE_MAX or _has_control(item):
            raise TaskError(
                f"each source must be 1-{SOURCE_MAX} characters with no control characters"
            )
    return list(value)


def _statuses(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(item in TASK_STATUSES for item in value):
        raise TaskError(f"status must be a list of {', '.join(TASK_STATUSES)}")
    return tuple(value)


def _limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= LIST_MAX:
        raise TaskError(f"limit must be a whole number from 1 to {LIST_MAX}")
    return value
