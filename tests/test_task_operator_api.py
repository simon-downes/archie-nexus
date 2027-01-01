"""Operator task routes under /api/tasks: create, list, get and approve."""

import asyncio
from unittest.mock import patch

import pytest
from archie_orchestrator import access
from archie_orchestrator import tasks as tasks_module
from archie_orchestrator.app import app
from archie_orchestrator.store import db_path
from archie_orchestrator.tasks import TaskScheduler, TaskService
from archie_shared.commands import MessageCommand, encode_command
from archie_shared.config import home_dir
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import TEST_ADMIN_ID
from tests.session_fakes import FakeAgent, FakeRuntime, handshake_frame, make_tracker, status_frame


async def until(predicate, timeout: float = 3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


@pytest.fixture
def wired(monkeypatch):
    """A tracker over FakeRuntime and a task service with its scheduler, installed on the app
    as the lifespan would (ASGI tests run no lifespan). The scheduler passes only when woken."""
    monkeypatch.setattr(tasks_module, "TICK_INTERVAL", 3600.0)
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = TaskService(db_path(home_dir()), tracker)
    scheduler = TaskScheduler(service, config=NexusConfig)
    service.on_approved = scheduler.wake
    tracker.add_listener(scheduler.on_session)
    app.state.tracker = tracker
    app.state.task_service = service
    yield service, scheduler, tracker, runtime
    del app.state.task_service
    del app.state.tracker


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


BODY = {"title": "Fix it", "prompt": "Fix the build.", "workspace": "proj"}


async def test_post_approved_starts_a_session_that_receives_the_prompt_once(wired, fast_retry):
    service, scheduler, tracker, runtime = wired
    agent = FakeAgent(
        [handshake_frame(), status_frame("idle")],
        [handshake_frame(), status_frame("idle"), 5.0],
    )
    with patch("archie_orchestrator.tracker.websockets.connect", agent.connect()):
        loop = asyncio.create_task(scheduler.run())
        try:
            async with _client() as http:
                created = await http.post("/api/tasks", json={**BODY, "approve": True})
                assert created.status_code == 201
                task = created.json()["task"]
                assert task["approved_by"] == TEST_ADMIN_ID
                assert task["created_by"] == TEST_ADMIN_ID

                await until(
                    lambda: agent.sent == [encode_command(MessageCommand("Fix the build."))]
                )
                await until(lambda: len(agent.urls) == 2)  # reconnected after delivery
                got = (await http.get(f"/api/tasks/T-{task['id']}")).json()["task"]
        finally:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
        await asyncio.sleep(0.05)
        assert len(agent.sent) == 1  # never resent
        await tracker.close()

    session_id = got["session_id"]
    assert session_id is not None and got["started_at"] is not None
    assert got["state"] == "idle"
    session = tracker.store.get(session_id)
    assert (session.name, session.name_source, session.workspace) == ("Fix it", "agent", "proj")
    assert len(runtime.runs) == 1


@pytest.fixture
def fast_retry(monkeypatch):
    from archie_orchestrator import tracker as tracker_module

    monkeypatch.setattr(tracker_module, "RESUBSCRIBE_DELAYS", (0.01,))


async def test_post_creates_a_pending_task_and_get_lists_it(wired):
    async with _client() as http:
        created = await http.post("/api/tasks", json={**BODY, "tier": "deep"})
        listing = await http.get("/api/tasks")
        one = await http.get(f"/api/tasks/{created.json()['task']['id']}")
    assert created.status_code == 201
    task = created.json()["task"]
    assert task["state"] == "pending"
    assert (task["title"], task["prompt"], task["tier"]) == ("Fix it", "Fix the build.", "deep")
    assert task["created_by"] == TEST_ADMIN_ID and task["approved_at"] is None
    assert listing.status_code == 200 and listing.json() == {"tasks": [task]}
    assert one.status_code == 200 and one.json() == {"task": task}


async def test_approve_makes_a_pending_task_queued_and_again_is_a_no_op(wired):
    async with _client() as http:
        task = (await http.post("/api/tasks", json=BODY)).json()["task"]
        first = await http.post(f"/api/tasks/T-{task['id']}/approve")
        second = await http.post(f"/api/tasks/t-{task['id']}/approve")
    assert first.status_code == 200
    approved = first.json()["task"]
    assert (approved["state"], approved["approved_by"]) == ("queued", TEST_ADMIN_ID)
    assert second.status_code == 200 and second.json() == first.json()


async def test_approve_a_started_task_is_409(wired):
    service = wired[0]
    async with _client() as http:
        task = (await http.post("/api/tasks", json={**BODY, "approve": True})).json()["task"]
        service.store.claim(
            task["id"],
            session_id="proj-01kabc",
            started_at=task["created_at"],
            expected_updated_at=task["updated_at"],
            now=task["updated_at"],
        )
        response = await http.post(f"/api/tasks/{task['id']}/approve")
    assert response.status_code == 409
    assert "already started" in response.json()["error"]


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/api/tasks/42", 404),
        ("POST", "/api/tasks/42/approve", 404),
        ("GET", "/api/tasks/abc", 400),
        ("POST", "/api/tasks/T-0/approve", 400),
    ],
)
async def test_unknown_and_bad_ids(wired, method, path, status):
    async with _client() as http:
        response = await http.request(method, path)
    assert response.status_code == status
    assert set(response.json()) == {"error"}


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"not json", 400),
        (b"[1, 2]", 400),
        (b'{"title": "t", "workspace": "w"}', 400),
        (b'{"title": "t", "prompt": "p", "workspace": "w", "approved_at": "now"}', 400),
        (('{"title": "t", "workspace": "w", "prompt": "' + "x" * 70000 + '"}').encode(), 413),
    ],
)
async def test_post_rejects_a_bad_body(wired, body, status):
    async with _client() as http:
        response = await http.post(
            "/api/tasks", content=body, headers={"content-type": "application/json"}
        )
        listing = await http.get("/api/tasks")
    assert response.status_code == status
    assert set(response.json()) == {"error"}
    assert listing.json() == {"tasks": []}


async def test_routes_need_a_login(wired, monkeypatch):
    async def nobody(scope, policy):
        return None

    monkeypatch.setattr(access, "resolve_user", nobody)
    async with _client() as http:
        responses = [
            await http.get("/api/tasks"),
            await http.post("/api/tasks", json=BODY),
            await http.get("/api/tasks/1"),
            await http.post("/api/tasks/1/approve"),
        ]
    assert [r.status_code for r in responses] == [401, 401, 401, 401]
    assert wired[0].store.list() == []
