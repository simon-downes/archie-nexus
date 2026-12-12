"""``TaskScheduler``: sessions for ``ready`` tasks, oldest first, within capacity (plan 131 M2)
and Docker's free memory (M4)."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from unittest.mock import patch

import pytest
from archie_orchestrator import tasks as tasks_module
from archie_orchestrator.docker import DockerError, MemoryView
from archie_orchestrator.store import db_path
from archie_orchestrator.tasks import TaskScheduler, TaskService
from archie_shared.commands import MessageCommand, SwitchModelCommand, decode_command
from archie_shared.config import ConfigError, home_dir
from archie_shared.schemas import NexusConfig, TasksConfig

from tests.session_fakes import (
    FakeAgent,
    FakeRuntime,
    handshake_frame,
    make_tracker,
    migrated_store,
    record,
    status_frame,
)

LIVE = "proj-01live00001"
GB = 1024**3


class FakeTracker:
    """What the task service and scheduler use of the tracker; ``create`` is recorded."""

    def __init__(self, live: set[str] = frozenset(), error: Exception | None = None) -> None:
        self.live_set = set(live)
        self.error = error
        self.calls: list[tuple[str, dict]] = []
        self.seen_starting: list[tuple[set[int], bool]] = []
        self.service: TaskService | None = None

    def live_ids(self) -> set[str]:
        return set(self.live_set)

    def live(self, session_id: str):
        return record(session_id) if session_id in self.live_set else None

    async def create(self, workspace: str, **kwargs):
        self.calls.append((workspace, kwargs))
        if self.service is not None:
            claimed = self.service.store.list(statuses=("in_progress",))
            live = self.live_ids()
            self.seen_starting.append(
                (set(self.service.starting), any(self.service.is_stalled(t, live) for t in claimed))
            )
        if self.error is not None:
            raise self.error
        session_id = f"{workspace}-01k{len(self.calls):07d}"
        self.live_set.add(session_id)
        return record(session_id, name=kwargs["name"], name_source=kwargs["name_source"])


def _config(max_running: int = 10, **global_) -> NexusConfig:
    config = NexusConfig(tasks=TasksConfig(max_running=max_running))
    for key, value in global_.items():
        setattr(config.global_, key, value)
    return config


def _service(tracker) -> TaskService:
    migrated_store()
    service = TaskService(db_path(home_dir()), tracker)
    if isinstance(tracker, FakeTracker):
        tracker.service = service
    return service


def _task(service: TaskService, n: int, *, status: str = "ready", **fields):
    values = {
        "title": f"Task {n}",
        "skill": "build",
        "request": "r",
        "brief": "b",
        "workspace": "proj",
        "backend": "native",
        "created_at": f"2026-07-01T10:00:{n:02d}+00:00",
        "updated_at": f"2026-07-01T10:00:{n:02d}+00:00",
    }
    values.update(fields)
    return service.store.create(status=status, **values)


async def test_starts_ready_tasks_oldest_first_one_a_pass_up_to_the_limit():
    tracker = FakeTracker()
    service = _service(tracker)
    newest = _task(service, 3)
    oldest = _task(service, 1)
    middle = _task(service, 2)
    _task(service, 4, status="pending")
    scheduler = TaskScheduler(service, config=lambda: _config(2))

    started = [await scheduler.start_ready() for _ in range(3)]

    assert [[t.id for t in found] for found in started] == [[oldest.id], [middle.id], []]
    assert [kwargs["name"] for _, kwargs in tracker.calls] == ["Task 1", "Task 2"]
    for task_id in (oldest.id, middle.id):
        stored = service.store.get(task_id)
        assert stored.status == "in_progress"
        assert stored.session_id in tracker.live_ids()
    assert service.store.get(newest.id).status == "ready"
    assert service.starting == set()


async def test_same_created_at_starts_the_lower_id_first():
    tracker = FakeTracker()
    service = _service(tracker)
    first = _task(service, 1)
    _task(service, 1)
    started = await TaskScheduler(service, config=lambda: _config(1)).start_ready()
    assert [t.id for t in started] == [first.id]


async def test_max_running_0_starts_nothing():
    tracker = FakeTracker()
    service = _service(tracker)
    _task(service, 1)
    assert await TaskScheduler(service, config=lambda: _config(0)).start_ready() == []
    assert tracker.calls == []


async def test_live_in_progress_tasks_count_and_stalled_ones_do_not():
    tracker = FakeTracker(live={LIVE})
    service = _service(tracker)
    _task(service, 1, status="in_progress", session_id=LIVE)  # in-place build: counts
    _task(service, 2, status="in_progress", session_id="gone-01k0000001")  # stalled
    waiting = _task(service, 3)
    scheduler = TaskScheduler(service, config=lambda: _config(1))

    assert await scheduler.start_ready() == []
    tracker.live_set.discard(LIVE)
    assert [t.id for t in await scheduler.start_ready()] == [waiting.id]


async def test_create_gets_the_task_settings_and_its_first_messages():
    tracker = FakeTracker()
    service = _service(tracker)
    modelled = _task(service, 1, model="kiro/claude-sonnet", backend="kiro", created_by="u-1")
    plain = _task(service, 2, workspace=None, backend=None, skill="research")
    config = _config(scratch_workspace="chat", backend="native")
    scheduler = TaskScheduler(service, config=lambda: config)

    await scheduler.start_ready()
    await scheduler.start_ready()

    (ws1, first), (ws2, second) = tracker.calls
    assert (ws1, first["backend"], first["owner_id"]) == ("proj", "kiro", "u-1")
    assert (first["name"], first["name_source"], first["config"]) == ("Task 1", "agent", config)
    assert first["first_messages"] == [
        SwitchModelCommand(model_key="kiro/claude-sonnet"),
        MessageCommand(content=f"/build T-{modelled.id}"),
    ]
    assert (ws2, second["backend"], second["owner_id"]) == ("chat", "native", None)
    assert second["first_messages"] == [MessageCommand(content=f"/research T-{plain.id}")]


async def test_a_task_being_started_is_in_starting_and_not_stalled():
    tracker = FakeTracker()
    service = _service(tracker)
    item = _task(service, 1)
    await TaskScheduler(service, config=_config).start_ready()
    assert tracker.seen_starting == [({item.id}, False)]
    assert service.starting == set()


@pytest.mark.parametrize(
    "error", [ValueError("Workspace 'proj' not found"), RuntimeError("image missing")]
)
async def test_a_failed_create_returns_the_task_to_pending(caplog, error):
    tracker = FakeTracker(error=error)
    service = _service(tracker)
    item = _task(service, 1)

    with caplog.at_level(logging.WARNING, logger="archie_orchestrator.tasks"):
        assert await TaskScheduler(service, config=_config).start_ready() == []

    stored = service.store.get(item.id)
    assert (stored.status, stored.session_id) == ("pending", None)
    assert service.starting == set()
    assert any(f"T-{item.id} not started" in r.getMessage() for r in caplog.records)


async def test_no_workspace_and_no_scratch_workspace_returns_the_task_to_pending():
    tracker = FakeTracker()
    service = _service(tracker)
    item = _task(service, 1, workspace=None)
    await TaskScheduler(service, config=lambda: _config(scratch_workspace=None)).start_ready()
    assert tracker.calls == []
    assert service.store.get(item.id).status == "pending"


async def test_an_invalid_config_starts_nothing():
    tracker = FakeTracker()
    service = _service(tracker)
    _task(service, 1)

    def broken():
        raise ConfigError("bad")

    assert await TaskScheduler(service, config=broken).start_ready() == []
    assert tracker.calls == []


async def test_ready_wakes_the_running_scheduler(monkeypatch):
    monkeypatch.setattr(tasks_module, "TICK_INTERVAL", 60.0)
    tracker = FakeTracker()
    service = _service(tracker)
    scheduler = TaskScheduler(service, config=_config)
    service.on_ready = scheduler.wake
    item = _task(service, 1, status="pending")
    runner = asyncio.create_task(scheduler.run())
    try:
        await asyncio.sleep(0.05)  # the first pass found nothing ready
        assert tracker.calls == []
        await service.ready(item.id)
        for _ in range(100):
            if tracker.calls:
                break
            await asyncio.sleep(0.01)
        assert len(tracker.calls) == 1
    finally:
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner


async def test_an_ended_session_wakes_the_scheduler():
    scheduler = TaskScheduler(_service(FakeTracker()), config=_config)
    scheduler.on_session(record(LIVE))
    assert not scheduler._wakeup.is_set()
    scheduler.on_session(record(LIVE, status="exited", ended_at="2026-07-01T10:00:00+00:00"))
    assert scheduler._wakeup.is_set()


async def test_the_started_session_is_named_after_the_task_and_receives_the_command():
    """The deliverable: Start leads to an ``agent``-named session sent ``/<skill> T-<id>``."""
    tracker = make_tracker(runtime=FakeRuntime(port=40010))
    service = _service(tracker)
    service.store.create(
        title="Fix the parser",
        skill="build",
        request="r",
        brief="b",
        workspace="proj",
        backend="native",
        model="m2",
        status="pending",
        created_at="2026-07-01T10:00:00+00:00",
        updated_at="2026-07-01T10:00:00+00:00",
    )
    [item] = service.store.list()
    await service.ready(item.id)
    agent = FakeAgent([handshake_frame(), status_frame("idle"), 5.0])

    with patch("archie_orchestrator.tracker.websockets.connect", agent.connect()):
        [started] = await TaskScheduler(service, config=_config).start_ready()
        session = tracker.live(started.session_id)
        assert (session.name, session.name_source) == ("Fix the parser", "agent")
        for _ in range(300):
            if len(agent.sent) == 2:
                break
            await asyncio.sleep(0.01)
        await tracker.close()

    assert [decode_command(sent) for sent in agent.sent] == [
        SwitchModelCommand(model_key="m2"),
        MessageCommand(content=f"/build T-{item.id}"),
    ]
    assert service.store.get(item.id).status == "in_progress"


# --- the memory check (M4) ----------------------------------------------------


def _memory(view):
    """A memory view callable: returns ``view``, or raises it when it is an exception."""
    calls = []

    def read():
        calls.append(True)
        if isinstance(view, Exception):
            raise view
        return view

    read.calls = calls
    return read


@pytest.mark.parametrize(
    ("view", "starts"),
    [
        (MemoryView(total=8 * GB, used=7 * GB, largest_session=2 * GB), 0),  # 1 GB free < 2
        (MemoryView(total=8 * GB, used=6 * GB, largest_session=2 * GB), 1),  # equal passes once
        (MemoryView(total=8 * GB, used=2 * GB, largest_session=2 * GB), 1),  # three fit: one a pass
        (MemoryView(total=8 * GB, used=8 * GB, largest_session=0), 1),  # no session runs
    ],
    ids=["short", "equal", "three-fit", "no-sessions"],
)
async def test_the_memory_check_starts_one_when_the_largest_session_fits(view, starts):
    tracker = FakeTracker()
    service = _service(tracker)
    for n in range(1, 5):
        _task(service, n)
    scheduler = TaskScheduler(service, config=_config, memory=_memory(view))
    started = await scheduler.start_ready()
    assert [t.title for t in started] == [f"Task {n}" for n in range(1, starts + 1)]
    assert len(service.store.list(statuses=("ready",))) == 4 - starts


@pytest.mark.parametrize(
    "error", [OSError("docker not found"), DockerError(["docker", "stats"], "boom", 1)]
)
async def test_unknown_memory_starts_nothing_and_warns(caplog, error):
    tracker = FakeTracker()
    service = _service(tracker)
    item = _task(service, 1)
    scheduler = TaskScheduler(service, config=_config, memory=_memory(error))
    with caplog.at_level(logging.WARNING, logger="archie_orchestrator.tasks"):
        assert await scheduler.start_ready() == []
    assert tracker.calls == []
    assert service.store.get(item.id).status == "ready"
    assert any("Docker memory unknown" in r.getMessage() for r in caplog.records)


async def test_memory_is_read_only_when_something_may_start():
    tracker = FakeTracker()
    service = _service(tracker)
    memory = _memory(MemoryView(total=8 * GB, used=0, largest_session=0))
    assert await TaskScheduler(service, config=_config, memory=memory).start_ready() == []
    _task(service, 1)
    assert (
        await TaskScheduler(service, config=lambda: _config(0), memory=memory).start_ready() == []
    )
    assert memory.calls == []


async def test_a_task_a_session_is_binding_is_skipped():
    """D25: ``tasks.start(id)`` holds the id in ``starting``; the scheduler leaves it."""
    tracker = FakeTracker()
    service = _service(tracker)
    held = _task(service, 1)
    other = _task(service, 2)
    service.starting.add(held.id)
    started = await TaskScheduler(service, config=_config).start_ready()
    assert [t.id for t in started] == [other.id]
    assert service.store.get(held.id).status == "ready"
    assert service.starting == {held.id}


async def test_an_idle_host_starts_one_task_a_pass():
    """No session runs, so the memory check always passes: one a pass keeps a full room from
    starting at once."""
    tracker = FakeTracker()
    service = _service(tracker)
    for n in range(1, 6):
        _task(service, n)
    memory = _memory(MemoryView(total=64 * GB, used=0, largest_session=0))
    scheduler = TaskScheduler(service, config=lambda: _config(25), memory=memory)
    for passes in range(1, 6):
        assert len(await scheduler.start_ready()) == 1
        assert len(tracker.calls) == passes
    assert await scheduler.start_ready() == []


async def test_a_failed_session_id_write_is_logged_and_the_next_pass_goes_on(caplog, monkeypatch):
    tracker = FakeTracker()
    service = _service(tracker)
    first = _task(service, 1)
    second = _task(service, 2)
    scheduler = TaskScheduler(service, config=_config)
    update = service.store.update

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.store, "update", locked)
    with caplog.at_level(logging.WARNING, logger="archie_orchestrator.tasks"):
        [claimed] = await scheduler.start_ready()
    [session_id] = tracker.live_ids()
    assert (claimed.id, claimed.status, claimed.session_id) == (first.id, "in_progress", None)
    assert service.starting == set()
    assert any(
        f"T-{first.id}" in r.getMessage() and session_id in r.getMessage() for r in caplog.records
    )

    monkeypatch.setattr(service.store, "update", update)
    [started] = await scheduler.start_ready()
    assert started.id == second.id and started.session_id in tracker.live_ids()
