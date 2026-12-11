"""Task persistence and caller authorization for agent task operations."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import typing
import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import msgspec
from archie_shared.tasks import BOARD_RECENT, BOARD_STATUSES, TaskBoard, TaskRecord, TaskStatus

from archie_orchestrator import config_store, schedules
from archie_orchestrator.store import TaskStore

log = logging.getLogger(__name__)

TASK_STATUSES = typing.get_args(TaskStatus)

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
        self.on_change: Callable[[], None] | None = None
        self._now = now or (lambda: datetime.now(UTC).isoformat())
        self._background: set[asyncio.Task] = set()

    def submit(self, data: Mapping[str, Any], *, created_by: str | None = None) -> TaskRecord:
        """Submit one pending task; ``after_id`` makes it wait on an existing task.

        Raises:
            TaskError: A bad field (400) or an unknown or cancelled predecessor (400).
        """
        if "chain" in data:
            raise TaskError("use submit_chain for a chain")
        fields = self._fields(data)
        after_id = self._predecessor(data.get("after_id"))
        return self.create(fields, after_id=after_id, created_by=created_by)

    def submit_chain(self, items: object, *, created_by: str | None = None) -> list[TaskRecord]:
        """Submit tasks that each wait on the one before; the first may name an ``after_id``.

        Every item is checked before any is stored, so a bad item stores nothing.
        """
        if not isinstance(items, list) or not items:
            raise TaskError("chain must be a non-empty list of tasks")
        if not all(isinstance(item, Mapping) for item in items):
            raise TaskError("every chain item must be an object")
        checked = [self._fields(item) for item in items]
        if any("after_id" in item for item in items[1:]):
            raise TaskError("only the first chain item may set after_id")
        after_id = self._predecessor(items[0].get("after_id"))
        now = self._now()
        created = self.store.create_chain(
            [
                {
                    **fields,
                    "status": "pending",
                    "created_by": created_by,
                    "created_at": now,
                    "updated_at": now,
                }
                for fields in checked
            ],
            after_id=after_id,
        )
        self.wake()
        return created

    def _predecessor(self, after_id: object) -> int | None:
        """A checked ``after_id``: None, or an existing task that wasn't cancelled."""
        if after_id is None:
            return None
        predecessor = self.store.get(self._id(after_id))
        if predecessor is None:
            raise TaskError(f"after_id: there is no task T-{after_id}")
        if predecessor.status == "cancelled":
            raise TaskError(f"after_id: T-{after_id} was cancelled")
        return predecessor.id

    def _fields(self, data: Mapping[str, Any]) -> dict[str, Any]:
        workspace = data.get("workspace")
        if workspace is not None and (not isinstance(workspace, str) or not workspace.strip()):
            raise TaskError("workspace must be a non-empty string or null")
        backend = data.get("backend")
        if backend is not None and backend not in {"native", "kiro"}:
            raise TaskError("backend must be 'native', 'kiro' or null")
        model = data.get("model")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise TaskError("model must be a non-empty string or null")
        source = self._optional_text(data, "source")
        if source is not None and source.startswith(schedules.SOURCE_PREFIX):
            # The scheduler's overlap check reads this source; only it may use it.
            raise TaskError(f"source: '{schedules.SOURCE_PREFIX}' is reserved for schedules")
        return {
            "title": self._text(data, "title"),
            "request": self._text(data, "request"),
            "brief": self._text(data, "brief"),
            "source": source,
            "workspace": workspace.strip() if isinstance(workspace, str) else None,
            "backend": backend,
            "model": model.strip() if isinstance(model, str) else None,
        }

    def create(
        self, fields: dict[str, Any], *, after_id: int | None, created_by: str | None
    ) -> TaskRecord:
        """Store one checked task as ``pending`` and wake the scheduler."""
        now = self._now()
        created = self.store.create(
            **fields,
            status="pending",
            after_id=after_id,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        self.wake()
        return created

    def wake(self) -> None:
        """Ask the scheduler to look for tasks to start now (no-op without one)."""
        if self.on_change is not None:
            self.on_change()

    def query(self, data: Mapping[str, Any]) -> list[TaskRecord]:
        """Tasks newest first: ``status`` (one or a list), ``source``, ``text``, paging."""
        status = data.get("status")
        statuses = (status,) if isinstance(status, str) else tuple(status or ())
        unknown = set(statuses) - set(TASK_STATUSES)
        if unknown:
            raise TaskError(f"status: unknown {', '.join(sorted(map(str, unknown)))}")
        source = data.get("source")
        text = data.get("text")
        if source is not None and not isinstance(source, str):
            raise TaskError("source must be a string")
        if text is not None and not isinstance(text, str):
            raise TaskError("text must be a string")
        limit = data.get("limit", 50)
        offset = data.get("offset", 0)
        for name, value, top in (("limit", limit, 200), ("offset", offset, None)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise TaskError(f"{name} must be a whole number")
            if top is not None and value > top:
                raise TaskError(f"{name} must be at most {top}")
        return self.store.query(
            statuses=statuses, source=source, text=text, limit=limit, offset=offset
        )

    async def resume(self, task_id: int, brief: object = None) -> TaskRecord:
        """Set a blocked task back to ``pending``, with a revised Brief when one is given.

        ``request`` is never edited. A task blocked because its predecessor was cancelled no
        longer waits on it.

        Raises:
            TaskError: Unknown (404), not blocked (409) or a blank Brief (400).
        """
        task = await asyncio.to_thread(self.get, task_id)
        fields: dict[str, Any] = {"status": "pending", "status_reason": None}
        if brief is not None:
            fields["brief"] = self._text_value(brief, "brief")
        if task.after_id is not None:
            predecessor = await asyncio.to_thread(self.store.get, task.after_id)
            if predecessor is not None and predecessor.status == "cancelled":
                fields["after_id"] = None
        resumed = await asyncio.to_thread(
            self.store.transition, task.id, ("blocked",), updated_at=self._now(), **fields
        )
        if resumed is None:
            raise TaskError(
                f"Task T-{task.id} is not blocked ({task.status})", code="conflict", status=409
            )
        self.wake()
        return resumed

    async def cancel(self, task_id: int) -> TaskRecord:
        """Cancel a task that hasn't finished, stop its session and block its successors.

        Nothing cascades further: a successor is ``blocked`` ("predecessor cancelled") and
        the user decides what happens to it.

        Raises:
            TaskError: Unknown (404) or already final (409).
        """
        task = await asyncio.to_thread(self.get, task_id)
        cancelled = await asyncio.to_thread(
            self.store.transition,
            task.id,
            ("pending", "in_progress", "blocked"),
            status="cancelled",
            status_reason="cancelled by the user",
            updated_at=self._now(),
        )
        if cancelled is None:
            raise TaskError(
                f"Task T-{task.id} has already ended ({task.status})", code="conflict", status=409
            )
        # Cancelled first, so the stopped session's end can't block it (on_session_event).
        # The stops run in the background: a stop takes seconds, longer than an agent's
        # request may wait, and the cancellation is already durable. A session still
        # starting can't be stopped; its agent sees the cancelled task and exits.
        for session_id in self._live_sessions(task.id):
            self._spawn(self.stop_session(session_id), f"stop-{session_id}")
        for successor in await asyncio.to_thread(self.store.successors, task.id):
            await asyncio.to_thread(
                self.store.transition,
                successor.id,
                ("pending",),
                status="blocked",
                status_reason="predecessor cancelled",
                updated_at=self._now(),
            )
        self.wake()
        return cancelled

    def _live_sessions(self, task_id: int) -> list[str]:
        if self.tracker is None:
            return []
        return sorted(
            sid for sid in self.tracker.live_ids() if self.tracker.live(sid).task_id == task_id
        )

    def running_count(self) -> int:
        """Task sessions that haven't ended (interactive sessions don't count)."""
        if self.tracker is None:
            return 0
        return sum(1 for sid in self.tracker.live_ids() if self.tracker.live(sid).task_id)

    def reconcile(self) -> list[TaskRecord]:
        """At startup, block every ``in_progress`` task with no live session.

        A session that survived the restart keeps its task in progress; one that didn't
        can't be resumed safely (an external write may be repeated), so the user decides.
        """
        live = set()
        if self.tracker is not None:
            live = {self.tracker.live(sid).task_id for sid in self.tracker.live_ids()}
        blocked = []
        for task in self.store.query(statuses=("in_progress",)):
            if task.id in live:
                continue
            updated = self.store.transition(
                task.id,
                ("in_progress",),
                status="blocked",
                status_reason="the orchestrator restarted and the task session was gone",
                updated_at=self._now(),
            )
            if updated is not None:
                log.info("Task T-%d blocked: no live session after restart", task.id)
                blocked.append(updated)
        return blocked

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
        # Only the task's newest session speaks for it: an older one still winding down
        # after the task was resumed mustn't block the new run.
        if await asyncio.to_thread(self.is_current_session, task_id, record.session_id):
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

    def is_current_session(self, task_id: int, session_id: str) -> bool:
        """Whether ``session_id`` is the task's newest session (the one that may write it)."""
        sessions = self.store.task_sessions(task_id)
        return bool(sessions) and sessions[0] == session_id

    def _spawn(self, coroutine: Any, name: str) -> None:
        job = asyncio.create_task(coroutine, name=name)
        self._background.add(job)
        job.add_done_callback(self._background.discard)

    async def stop_session(self, session_id: str) -> None:
        """Stop a task session; a failure is logged, the task outcome is already stored."""
        if self.tracker is None:
            return
        try:
            await self.tracker.stop(session_id)
        except Exception as exc:  # noqa: BLE001 — the outcome is durable either way
            log.info("Task session %s not stopped: %s", session_id, exc)

    def board(self) -> TaskBoard:
        """The tasks the web list and the TUI show, in their order (:class:`TaskBoard`)."""
        groups: dict[str, list[TaskRecord]] = {status: [] for status in BOARD_STATUSES}
        recent: list[TaskRecord] = []
        for task in self.store.board(BOARD_RECENT):
            groups.get(task.status, recent).append(task)
        return TaskBoard(recent=recent, **groups)

    def list(self) -> list[TaskRecord]:
        """The :data:`LIST_LIMIT` newest tasks (``query`` pages through the rest)."""
        return self.store.list(limit=LIST_LIMIT)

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


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

TICK_INTERVAL = 5.0
"""Seconds between scheduler passes when nothing wakes it sooner."""
LIST_LIMIT = 50
"""How many tasks the ``list`` operation returns, newest first."""
SCHEDULE_INTERVAL = 60.0
"""Seconds between schedule checks; cron has minute resolution."""


def stored_schedules(db: Path) -> dict[str, schedules.ScheduleConfig]:
    """Every valid ``schedule:<name>`` document by name; an invalid one is logged and left out."""
    found: dict[str, schedules.ScheduleConfig] = {}
    for document, stored in config_store.read_documents(db).items():
        name = schedules.document_schedule(document)
        if name is None:
            continue
        try:
            found[name] = msgspec.convert(stored.value, schedules.ScheduleConfig)
        except msgspec.ValidationError as exc:
            log.warning("Ignoring schedule %s: %s", name, exc)
    return found


class TaskScheduler:
    """Start ready tasks and create scheduled runs.

    A ``pending`` task starts when its predecessor (if any) is ``done``, fewer task
    sessions run than ``tasks.max_running``, and Docker's free memory is at least the
    current usage of the largest running session (passes when none runs). Ready tasks
    start oldest first. A pass runs every :data:`TICK_INTERVAL` seconds and whenever
    :meth:`wake` is called (a task changed or a session ended).

    Args:
        service: The task service.
        tracker: The session tracker task sessions start through.
        config: Returns the current config (``tasks.max_running``, defaults).
        memory: Returns Docker's :class:`~archie_orchestrator.docker.MemoryView`; it may
            raise, which skips starting anything this pass.
        schedule_source: Returns the stored schedules by name.
        now: The current time (aware).
    """

    def __init__(
        self,
        service: TaskService,
        tracker: Any,
        *,
        config: Callable[[], Any],
        memory: Callable[[], Any],
        schedule_source: Callable[[], dict[str, Any]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.service = service
        self.tracker = tracker
        self._config = config
        self._memory = memory
        self._schedules = schedule_source or dict
        self._now = now
        self._wakeup = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._checked: dict[str, datetime] = {}
        self._schedules_due = 0.0

    def wake(self, *_: object) -> None:
        """Run a pass soon. Safe from any thread: task writes run in worker threads."""
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is None or running is loop:
            self._wakeup.set()
        else:
            loop.call_soon_threadsafe(self._wakeup.set)

    def on_session(self, record: Any) -> None:
        """Tracker listener: a session that ended frees a slot, so look again."""
        if record.ended:
            self.wake()

    async def run(self) -> None:
        """Pass after pass until cancelled; a failed pass is logged."""
        self._loop = asyncio.get_running_loop()
        while True:
            self._wakeup.clear()
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the scheduler must outlive one bad pass
                log.exception("Task scheduler pass failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), TICK_INTERVAL)

    async def tick(self) -> list[TaskRecord]:
        """One pass: due schedules, then start what may start. Returns the started tasks."""
        loop_time = asyncio.get_running_loop().time()
        if loop_time >= self._schedules_due:
            self._schedules_due = loop_time + SCHEDULE_INTERVAL
            await self.run_schedules()
        return await self.start_ready()

    async def start_ready(self) -> list[TaskRecord]:
        config = self._config()
        room = config.tasks.max_running - self.service.running_count()
        if room <= 0:
            return []
        ready = await asyncio.to_thread(self.service.store.ready)
        if not ready:
            return []
        try:
            view = await asyncio.to_thread(self._memory)
        except Exception as exc:  # noqa: BLE001 — unknown memory: start nothing, try later
            log.warning("Not starting tasks: Docker memory unknown: %s", exc)
            return []
        free, need = view.free, view.largest_session
        started: list[TaskRecord] = []
        for task in ready[:room]:
            if free < need:
                log.info(
                    "Not starting T-%d: Docker has %d bytes free, a session uses up to %d",
                    task.id,
                    free,
                    need,
                )
                break
            try:
                started.append(await self.service.start(task.id, self.tracker, config))
            except TaskError as exc:
                log.info("Task T-%d not started: %s", task.id, exc)
                continue
            free -= need  # the new session will use about as much; nothing measures it yet
        return started

    async def run_schedules(self) -> list[TaskRecord]:
        """Create one run for each enabled schedule whose cron matched since it was checked.

        A schedule whose latest run is still ``pending`` or ``in_progress`` is skipped, so
        two runs never overlap; a ``blocked`` run doesn't stall it. A run missed while the
        orchestrator was down happens once.
        """
        now = self._now()
        created: list[TaskRecord] = []
        for name, schedule in sorted(self._schedules().items()):
            try:
                run = await asyncio.to_thread(self._schedule_once, name, schedule, now)
            except Exception:  # noqa: BLE001 — one bad schedule mustn't stop the others
                log.exception("Schedule %s failed", name)
                continue
            if run is not None:
                created.append(run)
        return created

    def _schedule_once(self, name: str, schedule: Any, now: datetime) -> TaskRecord | None:
        store = self.service.store
        after = self._checked.get(name)
        if after is None:
            last = store.get_meta(schedules.last_run_key(name))
            after = datetime.fromisoformat(last) if last else now
        self._checked[name] = now
        if not schedule.enabled:
            return None
        if not schedules.due(schedules.Cron.parse(schedule.cron), schedule.timezone, after, now):
            return None
        source = f"{schedules.SOURCE_PREFIX}{name}"
        [latest] = store.query(source=source, limit=1) or [None]
        if latest is not None and latest.status in ("pending", "in_progress"):
            log.info("Schedule %s: T-%d is still %s; skipped", name, latest.id, latest.status)
            # Recorded as handled, so a restart doesn't make the skipped match a run.
            store.set_meta(schedules.last_run_key(name), now.astimezone(UTC).isoformat())
            return None
        run = self.service.create(
            {
                "title": schedule.title,
                "request": f"Scheduled run: {name}",
                "brief": schedule.brief,
                "source": source,
                "workspace": schedule.workspace,
                "backend": schedule.backend,
                "model": schedule.model,
            },
            after_id=None,
            created_by=None,
        )
        store.set_meta(schedules.last_run_key(name), now.astimezone(UTC).isoformat())
        log.info("Schedule %s: created T-%d", name, run.id)
        return run
