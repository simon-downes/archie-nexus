"""TaskScheduler: order, one start a pass, the claim, start failures and wake sources."""

import asyncio
import logging
import sqlite3
from contextlib import closing

import pytest
from archie_orchestrator import tasks as tasks_module
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.tasks import TaskScheduler, TaskService
from archie_shared.commands import MessageCommand, SwitchModelCommand
from archie_shared.config import ConfigError
from archie_shared.schemas import NexusConfig

from tests.session_fakes import record


class FakeTracker:
    """Records what the scheduler asks of the tracker.

    Args:
        create_error: Raised by ``create`` instead of starting a session.
        on_create: Called with the create kwargs before ``create`` returns (to change the
            task between the pass's read and its claim).
        cancel_error: Raised by ``cancel_start``.
    """

    def __init__(self, *, create_error=None, on_create=None, cancel_error=None) -> None:
        self.create_error = create_error
        self.on_create = on_create
        self.cancel_error = cancel_error
        self.created: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.records: dict = {}

    async def create(self, workspace, **kwargs):
        self.created.append({"workspace": workspace, **kwargs})
        if self.create_error is not None:
            raise self.create_error
        session = record(f"{workspace}-01k{len(self.created):07d}", status="starting")
        self.records[session.session_id] = session
        if self.on_create is not None:
            self.on_create(kwargs)
        return session

    async def get(self, session_id):
        return self.records.get(session_id)

    async def release_first_messages(self, session_id):
        self.calls.append(("release", session_id))

    def drop_first_messages(self, session_id):
        self.calls.append(("drop", session_id))

    async def cancel_start(self, session_id):
        self.calls.append(("cancel", session_id))
        if self.cancel_error is not None:
            raise self.cancel_error


@pytest.fixture
def db(tmp_path):
    path = db_path(tmp_path)
    migrate(path)
    return path


def _scheduler(db, tracker, config=NexusConfig):
    service = TaskService(db, tracker)
    scheduler = TaskScheduler(service, config=config)
    service.on_approved = scheduler.wake
    return service, scheduler


async def _add(service, title="Fix it", *, approve=True, **fields):
    data = {"title": title, "prompt": f"Do {title}", "workspace": "proj", "approve": approve}
    return await service.create({**data, **fields}, user_id="user-1")


def _sql(db, statement, params=()):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(statement, params)


async def test_a_pass_starts_the_oldest_approved_task_only(db):
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    await _add(service, "pending", approve=False)
    first = await _add(service, "first")
    second = await _add(service, "second")

    started = await scheduler.start_next()

    assert started.id == first.id
    assert [c["name"] for c in tracker.created] == ["first"]
    session_id = started.session_id
    assert tracker.calls == [("release", session_id)]
    assert started.started_at == tracker.records[session_id].started_at

    again = await scheduler.start_next()
    assert again.id == second.id
    assert await scheduler.start_next() is None  # only the pending one is left
    assert len(tracker.created) == 2


async def test_the_session_is_named_after_the_task_and_gets_the_prompt(db):
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    await _add(service, "Fix it", prompt="  Fix the build.\nThen stop.  ")

    await scheduler.start_next()

    [created] = tracker.created
    assert created["name"] == "Fix it"
    assert created["name_source"] == "agent"
    assert created["workspace"] == "proj"
    assert created["backend"] == NexusConfig().global_.backend  # NULL is global.backend
    assert created["owner_id"] == "user-1"  # the approver
    assert created["first_messages"] == [MessageCommand(content="  Fix the build.\nThen stop.  ")]


async def test_a_task_backend_and_model_are_used(db):
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    await _add(service, backend="kiro", model="kiro/auto")

    await scheduler.start_next()

    [created] = tracker.created
    assert created["backend"] == "kiro"
    assert created["first_messages"] == [
        SwitchModelCommand(model_key="kiro/auto"),
        MessageCommand(content="Do Fix it"),
    ]


async def test_a_start_failure_returns_the_task_to_pending_with_the_error(db, caplog):
    tracker = FakeTracker(create_error=ValueError("Workspace 'proj' not found"))
    service, scheduler = _scheduler(db, tracker)
    task = await _add(service)

    with caplog.at_level(logging.WARNING):
        assert await scheduler.start_next() is None

    view = await service.get(task.id)
    assert view.state == "pending"
    assert (view.approved_at, view.approved_by) == (None, None)
    assert view.last_error == "Workspace 'proj' not found"
    assert f"T-{task.id}" in caplog.text
    # Not retried: the next pass has nothing to start.
    assert await scheduler.start_next() is None
    assert len(tracker.created) == 1


async def test_a_successful_start_clears_last_error(db):
    tracker = FakeTracker(create_error=RuntimeError("image missing"))
    service, scheduler = _scheduler(db, tracker)
    task = await _add(service)
    await scheduler.start_next()
    assert (await service.get(task.id)).last_error == "image missing"

    tracker.create_error = None
    await service.approve(task.id, user_id="user-1")
    started = await scheduler.start_next()
    assert started.session_id is not None and started.last_error is None


async def test_an_edit_between_read_and_claim_fails_the_claim(db, caplog):
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    task = await _add(service)
    # Any write sets a new updated_at (an edit, or Save & approve).
    tracker.on_create = lambda _: _sql(
        db, "UPDATE tasks SET updated_at = '2099-01-01T00:00:00+00:00' WHERE id = ?", (task.id,)
    )

    with caplog.at_level(logging.WARNING):
        assert await scheduler.start_next() is None

    session_id = next(iter(tracker.records))
    assert tracker.calls == [("drop", session_id), ("cancel", session_id)]
    row = service.store.get(task.id)
    assert row.session_id is None and row.approved_at is not None  # untouched
    assert f"T-{task.id}" in caplog.text


async def test_a_task_deleted_meanwhile_fails_the_claim(db):
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    task = await _add(service)
    tracker.on_create = lambda _: _sql(db, "DELETE FROM tasks WHERE id = ?", (task.id,))

    assert await scheduler.start_next() is None

    session_id = next(iter(tracker.records))
    assert tracker.calls == [("drop", session_id), ("cancel", session_id)]


async def test_a_claim_that_raises_is_a_lost_claim(db, monkeypatch, caplog):
    tracker = FakeTracker(cancel_error=RuntimeError("docker stop failed"))
    service, scheduler = _scheduler(db, tracker)
    task = await _add(service)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.store, "claim", broken)
    with caplog.at_level(logging.WARNING):
        assert await scheduler.start_next() is None

    session_id = next(iter(tracker.records))
    assert tracker.calls == [("drop", session_id), ("cancel", session_id)]
    assert "docker stop failed" in caplog.text and f"T-{task.id}" in caplog.text


async def test_approving_twice_starts_one_session(db):
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    task = await _add(service, approve=False)
    await service.approve(task.id, user_id="user-1")
    await service.approve(task.id, user_id="user-1")

    await scheduler.start_next()
    await scheduler.start_next()

    assert len(tracker.created) == 1


async def test_an_invalid_config_skips_the_pass(db, caplog):
    def broken():
        raise ConfigError("bad config")

    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker, config=broken)
    task = await _add(service)

    with caplog.at_level(logging.WARNING):
        assert await scheduler.start_next() is None

    assert tracker.created == []
    assert service.store.get(task.id).approved_at is not None  # still queued
    assert "bad config" in caplog.text


# ---------------------------------------------------------------------------
# Wake sources
# ---------------------------------------------------------------------------


async def until(predicate, timeout: float = 3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


@pytest.fixture
def running(db, monkeypatch):
    """A scheduler loop that only passes when woken (the timer is an hour)."""
    monkeypatch.setattr(tasks_module, "TICK_INTERVAL", 3600.0)
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    return service, scheduler, tracker


async def _run(scheduler):
    loop = asyncio.create_task(scheduler.run())
    await asyncio.sleep(0.05)  # the first pass runs at once and finds nothing
    return loop


async def _stop(loop):
    loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop


async def test_create_with_approve_wakes_the_scheduler(running):
    service, scheduler, tracker = running
    loop = await _run(scheduler)
    await _add(service)
    await until(lambda: len(tracker.created) == 1)
    await _stop(loop)


async def test_approve_wakes_the_scheduler(running):
    service, scheduler, tracker = running
    task = await _add(service, approve=False)
    loop = await _run(scheduler)
    assert tracker.created == []
    await service.approve(task.id, user_id="user-1")
    await until(lambda: len(tracker.created) == 1)
    await _stop(loop)


async def test_an_ended_session_wakes_the_scheduler(running, db):
    service, scheduler, tracker = running
    loop = await _run(scheduler)
    service.on_approved = None  # only the session listener wakes it here
    await _add(service)
    await asyncio.sleep(0.05)
    scheduler.on_session(record(status="idle"))  # not ended: no pass
    await asyncio.sleep(0.05)
    assert tracker.created == []

    scheduler.on_session(record(status="exited"))
    await until(lambda: len(tracker.created) == 1)
    await _stop(loop)


async def test_the_timer_runs_a_pass(db, monkeypatch):
    monkeypatch.setattr(tasks_module, "TICK_INTERVAL", 0.05)
    tracker = FakeTracker()
    service, scheduler = _scheduler(db, tracker)
    service.on_approved = None
    loop = await _run(scheduler)
    await _add(service)
    await until(lambda: len(tracker.created) == 1)
    await _stop(loop)


async def test_wake_from_another_thread(running):
    service, scheduler, tracker = running
    service.on_approved = None
    loop = await _run(scheduler)
    await _add(service)
    await asyncio.to_thread(scheduler.wake)
    await until(lambda: len(tracker.created) == 1)
    await _stop(loop)


async def test_a_failed_pass_is_logged_and_the_loop_goes_on(running, monkeypatch, caplog):
    service, scheduler, tracker = running
    calls = []

    def flaky():
        calls.append(True)
        if len(calls) == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return []

    monkeypatch.setattr(service.store, "queued", flaky)
    with caplog.at_level(logging.ERROR):
        loop = await _run(scheduler)
        scheduler.wake()
        await until(lambda: len(calls) == 2)
    assert "Task scheduler pass failed" in caplog.text
    await _stop(loop)
