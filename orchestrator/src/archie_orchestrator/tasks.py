"""Task rules over :class:`~archie_orchestrator.store.TaskStore` (plan 131).

:class:`TaskService` validates every task operation, checks the caller, and computes
``stalled``. The agent route (``POST /api/agent/tasks``) calls it with the session its
bearer token names; the operator routes (:mod:`.tasks_api`) call it for a logged-in user.
:class:`TaskScheduler` starts a session for each ``ready`` task while capacity allows.
Store calls run in worker threads; tracker reads stay on the event loop, because the
tracker's records are only changed there.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import typing
import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import msgspec
from archie_shared.commands import ClientCommand, MessageCommand, SwitchModelCommand
from archie_shared.config import ConfigError
from archie_shared.session import SessionDescriptor
from archie_shared.tasks import TaskRecord, TaskSkill, TaskStatus, TaskSummary, summarize

from archie_orchestrator.store import SessionStore, TaskStore

if TYPE_CHECKING:
    from archie_shared.schemas import NexusConfig

    from archie_orchestrator.tracker import SessionTracker

log = logging.getLogger(__name__)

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
TICK_INTERVAL = 5.0
"""Seconds between scheduler passes when nothing wakes it."""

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
        self.on_ready: Callable[[], None] | None = None
        """Called when a task becomes ``ready`` (the app sets the scheduler's ``wake``)."""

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

    async def page(
        self, *, statuses: tuple[str, ...] = (), limit: int = LIST_DEFAULT, offset: int = 0
    ) -> list[TaskSummary]:
        """Summaries newest first for the operator, already-checked filter and paging."""
        found = await asyncio.to_thread(
            self.store.list, statuses=statuses, limit=limit, offset=offset
        )
        live = self.tracker.live_ids()
        return [summarize(self._with_stalled(item, live)) for item in found]

    async def ready(self, task_id: int) -> TaskRecord:
        """Operator Start: move a ``pending`` task to ``ready`` and wake the scheduler.

        Raises:
            TaskError: 404 for an unknown task, 409 when it isn't ``pending``.
        """
        found = await asyncio.to_thread(self.store.get, task_id)
        if found is None:
            raise TaskError(f"there is no task T-{task_id}", 404)
        try:
            moved = await asyncio.to_thread(
                self.store.transition,
                task_id,
                ("pending",),
                status="ready",
                updated_at=self._now(),
            )
        except KeyError:
            raise TaskError(f"there is no task T-{task_id}", 404) from None
        if moved is None:
            current = await asyncio.to_thread(self.store.get, task_id)
            status = current.status if current is not None else found.status
            raise TaskError(f"T-{task_id} is not pending ({status})", 409)
        if self.on_ready is not None:
            self.on_ready()
        return self._with_stalled(moved, self.tracker.live_ids())

    def running_count(self, in_progress: list[TaskRecord]) -> int:
        """How many of these ``in_progress`` tasks have a live or starting session (D21)."""
        live = self.tracker.live_ids()
        return sum(
            1
            for item in in_progress
            if item.id in self.starting or (item.session_id is not None and item.session_id in live)
        )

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
# Scheduler
# ---------------------------------------------------------------------------


def first_messages(record: TaskRecord) -> list[ClientCommand]:
    """What a session started for a task is sent first (D7): a model switch when the task
    names a model, then ``/<skill> T-<id>``."""
    commands: list[ClientCommand] = []
    if record.model:
        commands.append(SwitchModelCommand(model_key=record.model))
    commands.append(MessageCommand(content=f"/{record.skill} T-{record.id}"))
    return commands


class TaskScheduler:
    """Start a session for each ``ready`` task while capacity allows (plan 131).

    A pass starts ``ready`` tasks oldest first while fewer than ``tasks.max_running``
    ``in_progress`` tasks have a live or starting session. It runs every
    :data:`TICK_INTERVAL` seconds and whenever :meth:`wake` is called (a task became
    ``ready`` or a session ended).

    Args:
        service: The task service; its tracker starts the sessions.
        config: Returns the current config (``tasks.max_running`` and the defaults); it
            may raise :class:`ConfigError`, which skips the pass.
    """

    def __init__(self, service: TaskService, *, config: Callable[[], NexusConfig]) -> None:
        self.service = service
        self._config = config
        self._wakeup = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None

    def wake(self, *_: object) -> None:
        """Run a pass soon. Safe from any thread."""
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is None or running is loop:
            self._wakeup.set()
        else:
            loop.call_soon_threadsafe(self._wakeup.set)

    def on_session(self, record: SessionDescriptor) -> None:
        """Tracker listener: a session that ended may free a slot, so look again."""
        if record.ended:
            self.wake()

    async def run(self) -> None:
        """Pass after pass until cancelled; a failed pass is logged."""
        self._loop = asyncio.get_running_loop()
        while True:
            self._wakeup.clear()
            try:
                await self.start_ready()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the scheduler must outlive one bad pass
                log.exception("Task scheduler pass failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), TICK_INTERVAL)

    async def start_ready(self) -> list[TaskRecord]:
        """One pass: start what may start. Returns the tasks given a session."""
        try:
            config = self._config()
        except ConfigError as exc:
            log.warning("Not starting tasks: the config is invalid: %s", exc)
            return []
        service = self.service
        in_progress = await asyncio.to_thread(service.store.list, statuses=("in_progress",))
        room = config.tasks.max_running - service.running_count(in_progress)
        if room <= 0:
            return []
        ready = await asyncio.to_thread(service.store.list, statuses=("ready",))
        started: list[TaskRecord] = []
        for item in reversed(ready):  # oldest first: (created_at, id) ascending
            if len(started) >= room:
                break
            bound = await self._start(item, config)
            if bound is not None:
                started.append(bound)
        return started

    async def _start(self, record: TaskRecord, config: NexusConfig) -> TaskRecord | None:
        """Claim one ``ready`` task and start its session; None when it didn't start.

        A ``create`` that raises returns the task to ``pending`` (D14).
        """
        service = self.service
        service.starting.add(record.id)
        try:
            claimed = await asyncio.to_thread(
                service.store.transition,
                record.id,
                ("ready",),
                status="in_progress",
                updated_at=service._now(),
            )
            if claimed is None:
                return None  # changed meanwhile (deleted or moved by someone else)
            try:
                workspace = record.workspace or config.global_.scratch_workspace
                if not workspace:
                    raise ValueError("the task has no workspace and no scratch workspace is set")
                session = await service.tracker.create(
                    workspace,
                    backend=record.backend or config.global_.backend,
                    name=record.title,
                    name_source="agent",
                    config=config,
                    owner_id=record.created_by,
                    first_messages=first_messages(record),
                )
            except Exception as exc:  # noqa: BLE001 — a failed start returns the task (D14)
                log.warning("Task T-%d not started: %s", record.id, exc or type(exc).__name__)
                await asyncio.to_thread(
                    service.store.transition,
                    record.id,
                    ("in_progress",),
                    status="pending",
                    updated_at=service._now(),
                )
                return None
            log.info("Task T-%d started in session %s", record.id, session.session_id)
            return await asyncio.to_thread(
                service.store.update,
                record.id,
                session_id=session.session_id,
                updated_at=service._now(),
            )
        except KeyError:
            return None  # deleted meanwhile
        finally:
            service.starting.discard(record.id)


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
