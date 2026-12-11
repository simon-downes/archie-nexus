"""Starting ready tasks, chains, cancel and resume, restart reconciliation and schedules."""

import asyncio
from datetime import UTC, datetime, timedelta

import msgspec
import pytest
from archie_orchestrator import config_store, schedules
from archie_orchestrator.app import app
from archie_orchestrator.docker import MemoryView, parse_size
from archie_orchestrator.tasks import TaskError, TaskScheduler, TaskService
from archie_shared.config_errors import ConfigValidationError
from archie_shared.schemas import CoreConfig, NexusConfig, TasksConfig
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import FakeRuntime, make_tracker, record, serve

GB = 1024**3
PLENTY = MemoryView(total=16 * GB, used=2 * GB, largest_session=1 * GB)


def _config(max_running: int = 10) -> NexusConfig:
    return NexusConfig(tasks=TasksConfig(max_running=max_running))


def _setup(*, max_running: int = 10, memory=PLENTY, schedule_source=None, now=None):
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = TaskService(tracker.store.db, tracker=tracker)
    tracker.task_hook = service.on_session_event

    def read_memory():
        if isinstance(memory, Exception):
            raise memory
        return memory

    scheduler = TaskScheduler(
        service,
        tracker,
        config=lambda: _config(max_running),
        memory=read_memory,
        schedule_source=schedule_source,
        **({"now": now} if now is not None else {}),
    )
    return runtime, tracker, service, scheduler


def _item(title: str, **fields) -> dict:
    return {"title": title, "request": f"do {title}", "brief": f"## Ask\n{title}", **fields}


def _status(service: TaskService, task_id: int) -> str:
    return service.get(task_id).status


# ---------------------------------------------------------------------------
# Starting ready tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ready_tasks_start_oldest_first_up_to_the_limit():
    _, tracker, service, scheduler = _setup(max_running=2)
    tasks = [service.submit(_item(f"t{i}", workspace="proj")) for i in range(3)]
    started = await scheduler.start_ready()
    assert [t.id for t in started] == [tasks[0].id, tasks[1].id]
    assert _status(service, tasks[2].id) == "pending"
    assert service.running_count() == 2
    assert await scheduler.start_ready() == []  # still full
    await tracker.close()


@pytest.mark.asyncio
async def test_interactive_sessions_dont_count_against_the_limit():
    _, tracker, service, scheduler = _setup(max_running=1)
    tracker._records["proj-01kchat0001"] = record("proj-01kchat0001")
    task = service.submit(_item("a", workspace="proj"))
    assert [t.id for t in await scheduler.start_ready()] == [task.id]
    await tracker.close()


@pytest.mark.asyncio
async def test_max_running_zero_starts_nothing():
    runtime, tracker, service, scheduler = _setup(max_running=0)
    service.submit(_item("a", workspace="proj"))
    assert await scheduler.start_ready() == []
    assert runtime.prepared == []
    await tracker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("view", "starts"),
    [
        (MemoryView(total=8 * GB, used=7 * GB, largest_session=2 * GB), 0),  # 1 GB free < 2
        (MemoryView(total=8 * GB, used=6 * GB, largest_session=2 * GB), 1),  # equal passes
        (MemoryView(total=8 * GB, used=8 * GB, largest_session=0), 2),  # no session runs
    ],
    ids=["short", "equal", "no-sessions"],
)
async def test_the_memory_check(view, starts):
    _, tracker, service, scheduler = _setup(memory=view)
    service.submit(_item("a", workspace="proj"))
    service.submit(_item("b", workspace="proj"))
    assert len(await scheduler.start_ready()) == starts
    await tracker.close()


@pytest.mark.asyncio
async def test_unknown_memory_starts_nothing_and_leaves_tasks_pending():
    _, tracker, service, scheduler = _setup(memory=OSError("docker not found"))
    task = service.submit(_item("a", workspace="proj"))
    assert await scheduler.start_ready() == []
    assert _status(service, task.id) == "pending"
    await tracker.close()


@pytest.mark.asyncio
async def test_the_scheduler_loop_starts_a_submitted_task_when_woken():
    _, tracker, service, scheduler = _setup()
    service.on_change = scheduler.wake
    loop = asyncio.create_task(scheduler.run())
    try:
        task = service.submit(_item("a", workspace="proj"))
        for _ in range(200):
            if _status(service, task.id) == "in_progress":
                break
            await asyncio.sleep(0.01)
        assert _status(service, task.id) == "in_progress"
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await tracker.close()


def test_parse_size():
    assert parse_size("1.5GiB") == int(1.5 * GB)
    assert parse_size("312kB") == 312_000
    assert parse_size("0B") == 0
    with pytest.raises(ValueError):
        parse_size("--")


# ---------------------------------------------------------------------------
# Chains
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_chain_runs_one_task_after_the_other():
    _, tracker, service, scheduler = _setup()
    first, second = service.submit_chain([_item("a", workspace="proj"), _item("b")])
    assert (first.after_id, second.after_id) == (None, first.id)
    assert [t.id for t in await scheduler.start_ready()] == [first.id]

    service.finish(first.id, first.id, "PR #1 on branch feat/a")
    assert [t.id for t in await scheduler.start_ready()] == [second.id]
    await tracker.close()


@pytest.mark.asyncio
async def test_a_blocked_predecessor_keeps_its_successor_waiting():
    _, tracker, service, scheduler = _setup()
    first, second = service.submit_chain([_item("a", workspace="proj"), _item("b")])
    await scheduler.start_ready()
    service.block(first.id, first.id, "Which API version?")
    assert await scheduler.start_ready() == []
    assert _status(service, second.id) == "pending"
    await tracker.close()


@pytest.mark.asyncio
async def test_cancelling_a_predecessor_blocks_its_successor_and_nothing_else():
    _, tracker, service, _ = _setup()
    a, b, c = service.submit_chain([_item("a"), _item("b"), _item("c")])
    await service.cancel(a.id)
    assert _status(service, a.id) == "cancelled"
    assert service.get(b.id).status_reason == "predecessor cancelled"
    assert _status(service, b.id) == "blocked"
    assert _status(service, c.id) == "pending"  # no cascade
    resumed = await service.resume(b.id)
    assert (resumed.status, resumed.after_id) == ("pending", None)
    await tracker.close()


def test_a_bad_chain_item_stores_nothing(tmp_path):
    service = TaskService(tmp_path / "archie.db")
    service.store.migrate()
    with pytest.raises(TaskError, match="brief"):
        service.submit_chain([_item("a"), {"title": "b", "request": "x"}])
    assert service.list() == []


def test_after_id_must_name_a_live_task(tmp_path):
    service = TaskService(tmp_path / "archie.db")
    service.store.migrate()
    with pytest.raises(TaskError, match="no task T-9"):
        service.submit(_item("a", after_id=9))


# ---------------------------------------------------------------------------
# Cancel, resume and restart
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancelling_a_running_task_stops_its_session_and_stays_cancelled():
    runtime, tracker, service, scheduler = _setup()
    task = service.submit(_item("a", workspace="proj"))
    await scheduler.start_ready()
    [sid] = [s for s in tracker.live_ids() if tracker.live(s).task_id == task.id]
    tracker._records[sid] = record(sid, task_id=task.id)  # running, as the fake never starts
    cancelled = await service.cancel(task.id)
    await asyncio.sleep(0.05)
    assert cancelled.status == "cancelled" and runtime.stops == [sid]
    assert _status(service, task.id) == "cancelled"  # the session's end didn't block it
    with pytest.raises(TaskError, match="already ended"):
        await service.cancel(task.id)
    await tracker.close()


@pytest.mark.asyncio
async def test_resume_revises_the_brief_but_never_the_request():
    _, tracker, service, scheduler = _setup()
    task = service.submit(_item("a", workspace="proj"))
    await scheduler.start_ready()
    service.block(task.id, task.id, "Which region?")
    resumed = await service.resume(task.id, "## Ask\na\n\n## Decisions\n- eu-west-1")
    assert resumed.status == "pending" and resumed.status_reason is None
    assert "eu-west-1" in resumed.brief and resumed.request == "do a"
    with pytest.raises(TaskError, match="not blocked"):
        await service.resume(task.id)
    await tracker.close()


@pytest.mark.asyncio
async def test_reconcile_blocks_in_progress_tasks_without_a_live_session():
    _, tracker, service, _ = _setup()
    gone = service.submit(_item("gone"))
    alive = service.submit(_item("alive"))
    for task in (gone, alive):
        service.store.transition(task.id, ("pending",), status="in_progress")
    tracker._records["proj-01klive001"] = record("proj-01klive001", task_id=alive.id)
    [blocked] = service.reconcile()
    assert blocked.id == gone.id and blocked.status == "blocked"
    assert _status(service, alive.id) == "in_progress"
    await tracker.close()


# ---------------------------------------------------------------------------
# Operator API
# ---------------------------------------------------------------------------


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_operators_list_read_resume_and_cancel_tasks():
    with serve(app, runtime=FakeRuntime()) as tracker:
        service = TaskService(tracker.store.db, tracker=tracker)
        app.state.task_service = service
        try:
            blocked = service.submit(_item("a"))
            service.store.transition(blocked.id, ("pending",), status="blocked")
            other = service.submit(_item("b"))
            async with _client() as http:
                listed = await http.get("/api/tasks", params={"status": "blocked"})
                one = await http.get(f"/api/tasks/{blocked.id}")
                resumed = await http.post(
                    f"/api/tasks/{blocked.id}/resume", json={"brief": "## Ask\nrevised"}
                )
                again = await http.post(f"/api/tasks/{blocked.id}/resume", json={})
                cancelled = await http.post(f"/api/tasks/{other.id}/cancel")
                missing = await http.get("/api/tasks/999")
                bad = await http.get("/api/tasks", params={"status": "nope"})
        finally:
            del app.state.task_service
    assert [t["id"] for t in listed.json()] == [blocked.id]
    assert one.json()["task"]["title"] == "a" and one.json()["sessions"] == []
    assert resumed.status_code == 200 and resumed.json()["brief"] == "## Ask\nrevised"
    assert again.status_code == 409
    assert cancelled.json()["status"] == "cancelled"
    assert (missing.status_code, bad.status_code) == (404, 400)


# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cron", "when", "expected"),
    [
        ("0 9 * * 1-5", datetime(2026, 12, 14, 9, 0), True),  # a Monday
        ("0 9 * * 1-5", datetime(2026, 12, 13, 9, 0), False),  # a Sunday
        ("*/15 * * * *", datetime(2026, 12, 13, 9, 45), True),
        ("*/15 * * * *", datetime(2026, 12, 13, 9, 46), False),
        ("0 0 1 * 0", datetime(2026, 12, 13, 0, 0), True),  # Sunday: either day field
        ("0 0 1 * 7", datetime(2026, 12, 13, 0, 0), True),  # 7 is Sunday too
        ("30 8 1,15 * *", datetime(2026, 12, 15, 8, 30), True),
    ],
)
def test_cron_matching(cron, when, expected):
    assert schedules.Cron.parse(cron).matches(when) is expected


@pytest.mark.parametrize(
    "cron", ["* * * *", "60 * * * *", "5-1 * * * *", "*/0 * * * *", "a * * * *"]
)
def test_bad_cron_is_rejected(cron):
    with pytest.raises(ValueError):
        schedules.Cron.parse(cron)


def test_due_uses_the_schedule_time_zone():
    cron = schedules.Cron.parse("0 9 * * *")
    # 09:00 in London in December is 09:00 UTC; in New York it is 14:00 UTC.
    after = datetime(2026, 12, 14, 8, 30, tzinfo=UTC)
    assert schedules.due(cron, "Europe/London", after, after + timedelta(hours=1))
    assert not schedules.due(cron, "America/New_York", after, after + timedelta(hours=1))


def _schedule(**fields) -> schedules.ScheduleConfig:
    values = {"cron": "0 9 * * *", "brief": "## Ask\ntriage the inbox", "title": "Inbox"}
    return schedules.ScheduleConfig(**{**values, **fields})


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


@pytest.mark.asyncio
async def test_a_schedule_creates_one_run_per_match_and_skips_while_one_is_open():
    clock = _Clock(datetime(2026, 12, 14, 8, 59, tzinfo=UTC))
    found = {"inbox": _schedule()}
    _, tracker, service, scheduler = _setup(schedule_source=lambda: found, now=clock)
    assert await scheduler.run_schedules() == []  # first look: no match yet
    clock.now += timedelta(minutes=2)
    [run] = await scheduler.run_schedules()
    assert (run.source, run.request, run.created_by) == (
        "schedule:inbox",
        "Scheduled run: inbox",
        None,
    )
    assert run.after_id is None and run.title == "Inbox"
    clock.now += timedelta(days=1)
    assert await scheduler.run_schedules() == []  # the last run is still pending
    service.store.transition(run.id, ("pending",), status="blocked")
    clock.now += timedelta(days=1)
    [second] = await scheduler.run_schedules()  # a blocked run doesn't stall it
    assert second.id != run.id
    await tracker.close()


@pytest.mark.asyncio
async def test_a_run_missed_while_down_happens_once():
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    found = {"inbox": _schedule()}
    _, tracker, service, scheduler = _setup(schedule_source=lambda: found, now=lambda: now)
    week_ago = (now - timedelta(days=7)).isoformat()
    service.store.set_meta(schedules.last_run_key("inbox"), week_ago)
    assert len(await scheduler.run_schedules()) == 1  # seven 09:00s missed, one run
    assert service.store.get_meta(schedules.last_run_key("inbox")) == now.isoformat()
    await tracker.close()


@pytest.mark.asyncio
async def test_a_disabled_schedule_creates_nothing():
    clock = _Clock(datetime(2026, 12, 14, 8, 59, tzinfo=UTC))
    found = {"inbox": _schedule(enabled=False)}
    _, tracker, _, scheduler = _setup(schedule_source=lambda: found, now=clock)
    await scheduler.run_schedules()
    clock.now += timedelta(minutes=2)
    assert await scheduler.run_schedules() == []
    await tracker.close()


@pytest.mark.parametrize(
    ("value", "path"),
    [
        ({"cron": "nope", "brief": "b", "title": "t"}, "cron"),
        ({"cron": "0 9 * * *", "brief": "b", "title": "t", "timezone": "Mars/Base"}, "timezone"),
        ({"cron": "0 9 * * *", "brief": " ", "title": "t"}, "brief"),
    ],
)
def test_schedule_documents_are_validated(value, path):
    with pytest.raises(ConfigValidationError) as exc:
        config_store.validate_document("schedule:inbox", value)
    assert [e.path for e in exc.value.errors] == [path]


def test_a_schedule_document_saves_with_history(tmp_path):
    db = tmp_path / "archie.db"
    value = {"cron": "0 9 * * *", "brief": "## Ask\nx", "title": "Inbox"}
    saved = config_store.save_document(
        db, "schedule:inbox", value, revision=0, user_id="u1", username="ada"
    )
    assert saved.revision == 1
    from archie_orchestrator.tasks import stored_schedules

    assert stored_schedules(db)["inbox"].cron == "0 9 * * *"
    assert config_store.read_history(db)[0].document == "schedule:inbox"


@pytest.mark.parametrize("value", [-1, 26])
def test_max_running_is_0_to_25(value):
    with pytest.raises(msgspec.ValidationError):
        msgspec.convert({"tasks": {"max_running": value}}, CoreConfig)
    assert CoreConfig().tasks.max_running == 10


# ---------------------------------------------------------------------------
# Review fixes: wakeups, chains, sources, list size, Docker output, cron, skips
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_submit_from_a_worker_thread_wakes_the_scheduler():
    runtime, tracker, service, scheduler = _setup()
    service.on_change = scheduler.wake
    loop = asyncio.create_task(scheduler.run())
    try:
        await asyncio.sleep(0.05)  # the first pass found nothing
        task = await asyncio.to_thread(service.submit, _item("a", workspace="proj"))
        for _ in range(100):
            if _status(service, task.id) == "in_progress":
                break
            await asyncio.sleep(0.01)
    finally:
        loop.cancel()
    assert _status(service, task.id) == "in_progress"  # well before the 5 s tick
    await tracker.close()


def test_only_a_session_that_ended_wakes_the_scheduler():
    _, _, _, scheduler = _setup()
    scheduler.on_session(record("proj-01kactive01", status="working"))
    assert not scheduler._wakeup.is_set()
    scheduler.on_session(
        record("proj-01kended001", status="exited", ended_at="2026-12-01T00:00:00")
    )
    assert scheduler._wakeup.is_set()


def test_a_chain_is_stored_whole_or_not_at_all(tmp_path, monkeypatch):
    _, _, service, _ = _setup()
    real = service.store.create_chain

    def failing(rows, *, after_id):
        return real([*rows[:1], {**rows[1], "bogus": 1}], after_id=after_id)

    monkeypatch.setattr(service.store, "create_chain", failing)
    with pytest.raises(ValueError, match="Unknown task fields"):
        service.submit_chain([_item("a"), _item("b")])
    assert service.list() == []


def test_a_schedule_source_is_reserved_for_the_scheduler():
    _, _, service, _ = _setup()
    with pytest.raises(TaskError, match="reserved for schedules"):
        service.submit(_item("a", source="schedule:nightly"))
    assert service.submit(_item("b", source="jira:FOO-1")).source == "jira:FOO-1"


def test_list_returns_only_the_newest_tasks():
    _, _, service, _ = _setup()
    for n in range(55):
        service.submit(_item(f"t{n}"))
    listed = service.list()
    assert len(listed) == 50 and listed[0].title == "t54"


def test_memory_view_skips_containers_without_stats(monkeypatch):
    from archie_orchestrator import docker

    outputs = {
        "info": "17179869184\n",
        "stats": "proj-01kabc\t1GiB / 16GiB\nother\t-- / --\n",
    }
    monkeypatch.setattr(docker, "_docker", lambda cmd: outputs[cmd[1]])
    view = docker.memory_view()
    assert (view.total, view.used) == (16 * GB, 1 * GB)


def test_a_stepped_day_field_counts_as_unrestricted():
    cron = schedules.Cron.parse("0 0 */2 * 1")  # odd days that are Mondays, as in cron
    assert cron.matches(datetime(2026, 12, 7, 0, 0))  # Monday the 7th
    assert not cron.matches(datetime(2026, 12, 14, 0, 0))  # Monday the 14th
    assert not cron.matches(datetime(2026, 12, 9, 0, 0))  # Wednesday the 9th


@pytest.mark.asyncio
async def test_a_skipped_match_is_not_run_after_a_restart():
    start = datetime(2026, 12, 14, 8, 59, tzinfo=UTC)
    clock = {"now": start}
    schedule = _schedule(cron="0 9 * * *")
    _, tracker, service, scheduler = _setup(
        schedule_source=lambda: {"daily": schedule}, now=lambda: clock["now"]
    )
    await scheduler.run_schedules()  # 08:59: nothing due, the check time is noted
    service.submit(_item("open run", workspace="proj"))
    open_run = service.store.query(limit=1)[0]
    service.store.update(open_run.id, source="schedule:daily")  # the open scheduled run
    clock["now"] = start + timedelta(minutes=2)
    assert await scheduler.run_schedules() == []  # 09:00 matched, skipped: a run is open
    service.store.update(open_run.id, status="done")
    restarted = TaskScheduler(
        service,
        tracker,
        config=lambda: _config(),
        memory=lambda: PLENTY,
        schedule_source=lambda: {"daily": schedule},
        now=lambda: clock["now"] + timedelta(minutes=1),
    )
    assert await restarted.run_schedules() == []  # the skipped 09:00 isn't run late
    await tracker.close()
