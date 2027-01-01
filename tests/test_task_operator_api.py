"""Operator task routes under /api/tasks: create, list, get, approve, edit, delete, Run again
and counts."""

import asyncio
import tempfile
from pathlib import Path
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


@pytest.fixture(autouse=True)
def _workspaces(monkeypatch, per_test_dirs):
    """Workspaces ``proj`` and ``w`` under the default ``workspace_root`` (``~/dev``)."""
    home = Path(tempfile.mkdtemp(prefix="user-", dir=per_test_dirs))
    for name in ("proj", "w"):
        (home / "dev" / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home / "dev"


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
        ("DELETE", "/api/tasks/42", 404),
        ("POST", "/api/tasks/42/run-again", 404),
        ("GET", "/api/tasks/abc", 400),
        ("POST", "/api/tasks/T-0/approve", 400),
        ("DELETE", "/api/tasks/T-0", 400),
        ("POST", "/api/tasks/x/run-again", 400),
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
            await http.patch("/api/tasks/1", json={"title": "x"}),
            await http.delete("/api/tasks/1"),
            await http.post("/api/tasks/1/run-again"),
            await http.get("/api/tasks/counts"),
        ]
    assert [r.status_code for r in responses] == [401] * 8
    assert wired[0].store.list() == []


def _started(service, task):
    """Give a task a session as the scheduler's claim would."""
    assert service.store.claim(
        task["id"],
        session_id="proj-01kabc",
        started_at=task["created_at"],
        expected_updated_at=task["updated_at"],
        now=task["updated_at"],
    )


async def test_patch_edits_and_clears_approval(wired):
    async with _client() as http:
        task = (await http.post("/api/tasks", json={**BODY, "approve": True})).json()["task"]
        response = await http.patch(
            f"/api/tasks/T-{task['id']}", json={"prompt": "Fix the tests.", "tier": "light"}
        )
    assert response.status_code == 200
    edited = response.json()["task"]
    assert (edited["prompt"], edited["tier"], edited["state"]) == (
        "Fix the tests.",
        "light",
        "pending",
    )
    assert edited["approved_at"] is None and edited["approved_by"] is None
    assert edited["updated_at"] >= task["updated_at"]


async def test_patch_with_approve_is_save_and_approve(wired):
    service = wired[0]
    woken = []
    async with _client() as http:
        task = (await http.post("/api/tasks", json=BODY)).json()["task"]
        service.on_approved = lambda: woken.append(True)
        response = await http.patch(
            f"/api/tasks/{task['id']}", json={"title": "Renamed", "approve": True}
        )
    assert response.status_code == 200
    edited = response.json()["task"]
    assert (edited["title"], edited["state"], edited["approved_by"]) == (
        "Renamed",
        "queued",
        TEST_ADMIN_ID,
    )
    assert woken == [True]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"not json", 400),
        (b'{"workspace": "missing"}', 400),
        (b'{"model": "no-such-model"}', 400),
        (b'{"session_id": "x"}', 400),
        (b'{"approved_at": "now"}', 400),
        (('{"prompt": "' + "x" * 70000 + '"}').encode(), 413),
    ],
)
async def test_patch_rejects_a_bad_body(wired, body, status):
    async with _client() as http:
        task = (await http.post("/api/tasks", json={**BODY, "approve": True})).json()["task"]
        response = await http.patch(
            f"/api/tasks/{task['id']}", content=body, headers={"content-type": "application/json"}
        )
        after = (await http.get(f"/api/tasks/{task['id']}")).json()["task"]
    assert response.status_code == status
    assert set(response.json()) == {"error"}
    assert after == task


async def test_patch_a_started_task_is_409(wired):
    service = wired[0]
    async with _client() as http:
        task = (await http.post("/api/tasks", json={**BODY, "approve": True})).json()["task"]
        _started(service, task)
        response = await http.patch(f"/api/tasks/{task['id']}", json={"title": "x"})
        unknown = await http.patch("/api/tasks/42", json={"title": "x"})
    assert response.status_code == 409 and "already started" in response.json()["error"]
    assert unknown.status_code == 404


async def test_post_rejects_a_workspace_that_does_not_exist(wired):
    async with _client() as http:
        response = await http.post("/api/tasks", json={**BODY, "workspace": "missing"})
    assert response.status_code == 400
    assert response.json() == {"error": "no workspace named 'missing'"}


async def test_delete_removes_a_started_task_and_leaves_its_session(wired):
    service, _, tracker, _ = wired
    async with _client() as http:
        task = (await http.post("/api/tasks", json={**BODY, "approve": True})).json()["task"]
        _started(service, task)
        stopped = []

        async def no_stop(*args, **kwargs):
            stopped.append(args)

        tracker.stop = no_stop
        response = await http.delete(f"/api/tasks/T-{task['id']}")
        listing = await http.get("/api/tasks")
        again = await http.delete(f"/api/tasks/T-{task['id']}")
    assert response.status_code == 204 and response.content == b""
    assert listing.json() == {"tasks": []}
    assert again.status_code == 404
    assert stopped == []


async def test_run_again_creates_an_approved_copy_and_wakes_the_scheduler(wired):
    service = wired[0]
    woken = []
    async with _client() as http:
        task = (await http.post("/api/tasks", json={**BODY, "tier": "deep"})).json()["task"]
        service.on_approved = lambda: woken.append(True)
        response = await http.post(f"/api/tasks/{task['id']}/run-again")
    assert response.status_code == 201
    copy = response.json()["task"]
    assert copy["id"] != task["id"]
    assert (copy["title"], copy["prompt"], copy["tier"]) == ("Fix it", "Fix the build.", "deep")
    assert (copy["state"], copy["approved_by"], copy["created_by"]) == (
        "queued",
        TEST_ADMIN_ID,
        TEST_ADMIN_ID,
    )
    assert copy["created_from"] is None
    assert woken == [True]
    assert service.store.get(task["id"]).approved_at is None  # the original stays pending


async def test_counts(wired):
    service = wired[0]
    async with _client() as http:
        empty = await http.get("/api/tasks/counts")
        await http.post("/api/tasks", json=BODY)
        await http.post("/api/tasks", json={**BODY, "approve": True})
        started = (await http.post("/api/tasks", json={**BODY, "approve": True})).json()["task"]
        _started(service, started)
        counts = await http.get("/api/tasks/counts")
    assert empty.status_code == 200 and empty.json() == {"pending": 0, "queued": 0}
    assert counts.json() == {"pending": 1, "queued": 1}


async def test_get_tasks_pages_with_limit_and_offset(wired):
    async with _client() as http:
        made = [(await http.post("/api/tasks", json=BODY)).json()["task"]["id"] for _ in range(3)]
        first = await http.get("/api/tasks", params={"limit": 2})
        rest = await http.get("/api/tasks", params={"limit": 2, "offset": 2})
        default = await http.get("/api/tasks")
    newest = list(reversed(made))
    assert [t["id"] for t in first.json()["tasks"]] == newest[:2]
    assert [t["id"] for t in rest.json()["tasks"]] == newest[2:]
    assert [t["id"] for t in default.json()["tasks"]] == newest


async def test_get_tasks_defaults_to_100(wired):
    service = wired[0]
    seen = []
    real = service.store.list

    def recorded(limit=None, offset=0):
        seen.append((limit, offset))
        return real(limit, offset)

    service.store.list = recorded
    async with _client() as http:
        response = await http.get("/api/tasks")
    assert response.status_code == 200 and seen == [(100, 0)]


@pytest.mark.parametrize(
    "query",
    [
        {"limit": "0"},
        {"limit": "201"},
        {"limit": "-1"},
        {"limit": "ten"},
        {"limit": ""},
        {"limit": "1.5"},
        {"offset": "-1"},
        {"offset": "x"},
        {"offset": "9" * 5000},
    ],
)
async def test_get_tasks_refuses_a_bad_limit_or_offset(wired, query):
    async with _client() as http:
        response = await http.get("/api/tasks", params=query)
    assert response.status_code == 400
    assert set(response.json()) == {"error"}
