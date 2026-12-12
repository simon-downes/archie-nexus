"""Operator task routes: list, get and Start (plan 131 M2); Resume and Delete (M4)."""

from __future__ import annotations

import msgspec
import pytest
from archie_orchestrator import access, agent_api
from archie_orchestrator.app import app
from archie_orchestrator.users import User
from starlette.testclient import TestClient

from tests.session_fakes import record, serve

LIVE = "proj-01live00001"


@pytest.fixture
def service():
    with serve(app, {LIVE: None}):
        yield agent_api.task_service(app)
    if hasattr(app.state, "task_service"):
        del app.state.task_service


def _task(service, n: int, *, status: str = "pending", **fields):
    values = {
        "title": f"Task {n}",
        "skill": "build",
        "request": "r",
        "brief": "b",
        "created_at": f"2026-07-01T10:00:{n:02d}+00:00",
        "updated_at": f"2026-07-01T10:00:{n:02d}+00:00",
    }
    values.update(fields)
    return service.store.create(status=status, **values)


def _get(path: str, **kwargs):
    return TestClient(app).get(path, **kwargs)


def _post(path: str, **kwargs):
    return TestClient(app).post(path, **kwargs)


def _delete(path: str, **kwargs):
    return TestClient(app).delete(path, **kwargs)


def _body(reply):
    return msgspec.json.decode(reply.content)


def _ids(reply) -> list[int]:
    assert reply.status_code == 200, reply.text
    return [t["id"] for t in _body(reply)["tasks"]]


# --- GET /api/tasks ---------------------------------------------------------


def test_list_is_newest_first_filtered_and_paged(service):
    one = _task(service, 1)
    two = _task(service, 2, status="ready")
    three = _task(service, 3, status="done")

    assert _ids(_get("/api/tasks")) == [three.id, two.id, one.id]
    assert _ids(_get("/api/tasks?status=pending&status=ready")) == [two.id, one.id]
    assert _ids(_get("/api/tasks?status=pending,done")) == [three.id, one.id]
    assert _ids(_get("/api/tasks?limit=1&offset=1")) == [two.id]
    assert _ids(_get("/api/tasks?offset=5")) == []
    summary = _body(_get("/api/tasks"))["tasks"][0]
    assert not {"request", "brief", "plan", "review", "result"} & set(summary)


def test_list_and_get_report_stalled(service):
    live = _task(service, 1, status="in_progress", session_id=LIVE)
    gone = _task(service, 2, status="in_progress", session_id="gone-01k0000001")
    starting = _task(service, 3, status="in_progress")
    service.starting.add(starting.id)

    listed = {t["id"]: t["stalled"] for t in _body(_get("/api/tasks"))["tasks"]}
    assert listed == {live.id: False, gone.id: True, starting.id: False}
    assert _body(_get(f"/api/tasks/{gone.id}"))["task"]["stalled"] is True
    service.starting.clear()
    assert _body(_get(f"/api/tasks/T-{starting.id}"))["task"]["stalled"] is True


@pytest.mark.parametrize(
    "query",
    [
        "status=bogus",
        "status=pending,nope",
        "limit=0",
        "limit=101",
        "limit=x",
        "offset=-1",
        "offset=%C2%B2",  # a superscript two: a digit to str.isdigit, not to int()
        "limit=%C2%B2",
        "offset=" + "9" * 19,  # past SQLite's 64-bit integers
    ],
)
def test_bad_list_parameters_are_400(service, query):
    reply = _get(f"/api/tasks?{query}")
    assert reply.status_code == 400
    assert _body(reply)["code"] == 400 and _body(reply)["error"]


# --- GET /api/tasks/{id} ----------------------------------------------------


def test_get_returns_the_whole_task(service):
    item = _task(service, 1, brief="## Brief")
    reply = _get(f"/api/tasks/{item.id}")
    assert reply.status_code == 200
    task = _body(reply)["task"]
    assert (task["id"], task["brief"], task["status"], task["stalled"]) == (
        item.id,
        "## Brief",
        "pending",
        False,
    )


def test_get_unknown_is_404_and_a_bad_id_400(service):
    assert _body(_get("/api/tasks/999")) == {"error": "there is no task T-999", "code": 404}
    assert _get("/api/tasks/nope").status_code == 400


@pytest.mark.parametrize("task_id", ["T-%C2%B2", "%C2%B2", "1" * 20])
@pytest.mark.parametrize("method", ["get", "start", "resume", "delete"])
def test_an_id_that_isnt_ascii_digits_or_is_too_long_is_400(service, task_id, method):
    if method == "get":
        reply = _get(f"/api/tasks/{task_id}")
    elif method == "delete":
        reply = _delete(f"/api/tasks/{task_id}")
    else:
        reply = _post(f"/api/tasks/{task_id}/{method}")
    assert reply.status_code == 400
    assert _body(reply) == {"error": "id must be a task id such as 42 or T-42", "code": 400}


# --- POST /api/tasks/{id}/start ---------------------------------------------


def test_start_moves_pending_to_ready_and_wakes_the_scheduler(service):
    woken = []
    service.on_ready = lambda: woken.append(True)
    item = _task(service, 1)

    reply = _post(f"/api/tasks/T-{item.id}/start")

    assert reply.status_code == 200, reply.text
    assert _body(reply)["task"]["status"] == "ready"
    assert service.store.get(item.id).status == "ready"
    assert woken == [True]


@pytest.mark.parametrize("status", ["ready", "in_progress", "done"])
def test_start_of_a_task_that_is_not_pending_is_409(service, status):
    item = _task(service, 1, status=status)
    reply = _post(f"/api/tasks/{item.id}/start")
    assert reply.status_code == 409
    assert _body(reply) == {"error": f"T-{item.id} is not pending ({status})", "code": 409}
    assert service.store.get(item.id).status == status


def test_start_unknown_is_404(service):
    assert _post("/api/tasks/999/start").status_code == 404


# --- POST /api/tasks/{id}/resume --------------------------------------------


@pytest.fixture
def creates(service, monkeypatch):
    """Replace ``tracker.create`` with one that records its call and makes a live record."""
    tracker = service.tracker
    seen = []

    async def create(workspace, **kwargs):
        seen.append((workspace, kwargs))
        made = record(f"{workspace}-01knew{len(seen):05d}", status="starting")
        tracker._records[made.session_id] = made
        return made

    monkeypatch.setattr(tracker, "create", create)
    return seen


@pytest.mark.parametrize("bound_to", [None, "gone-01k0000001"])
def test_resume_starts_a_session_for_a_stalled_task_at_once(service, creates, bound_to):
    item = _task(service, 1, status="in_progress", session_id=bound_to, workspace="proj")

    reply = _post(f"/api/tasks/T-{item.id}/resume")

    assert reply.status_code == 200, reply.text
    task = _body(reply)["task"]
    [(workspace, kwargs)] = creates
    assert (workspace, kwargs["name"], kwargs["name_source"]) == ("proj", "Task 1", "agent")
    assert [c.content for c in kwargs["first_messages"]] == [f"/build T-{item.id}"]
    assert (task["status"], task["session_id"], task["stalled"]) == (
        "in_progress",
        "proj-01knew00001",
        False,
    )
    assert service.store.get(item.id).session_id == "proj-01knew00001"
    assert service.starting == set()


def test_resume_ignores_the_capacity_limit(service, creates, monkeypatch):
    from archie_orchestrator import config_source as source_module
    from archie_shared.schemas import NexusConfig, TasksConfig

    full = NexusConfig(tasks=TasksConfig(max_running=0))
    monkeypatch.setattr(source_module.config_source, "get", lambda: full)
    item = _task(service, 1, status="in_progress", workspace="proj")
    assert _post(f"/api/tasks/{item.id}/resume").status_code == 200
    assert creates[0][1]["config"] is full


@pytest.mark.parametrize("status", ["pending", "ready", "done"])
def test_resume_of_a_task_not_in_progress_is_409(service, creates, status):
    item = _task(service, 1, status=status)
    reply = _post(f"/api/tasks/{item.id}/resume")
    assert reply.status_code == 409
    assert _body(reply)["error"] == f"T-{item.id} is not in progress ({status})"
    assert creates == []


def test_resume_of_a_live_or_starting_task_is_409(service, creates):
    live = _task(service, 1, status="in_progress", session_id=LIVE)
    starting = _task(service, 2, status="in_progress")
    service.starting.add(starting.id)
    reply = _post(f"/api/tasks/{live.id}/resume")
    assert reply.status_code == 409
    assert _body(reply)["error"] == f"T-{live.id} is being worked in session {LIVE}"
    reply = _post(f"/api/tasks/{starting.id}/resume")
    assert reply.status_code == 409
    assert "is being started" in _body(reply)["error"]
    assert creates == []
    assert starting.id in service.starting  # the starter still holds it
    assert _post("/api/tasks/999/resume").status_code == 404


def test_a_failed_resume_is_502_and_leaves_the_task_stalled(service, monkeypatch):
    async def refuse(workspace, **kwargs):
        raise RuntimeError("image missing")

    monkeypatch.setattr(service.tracker, "create", refuse)
    item = _task(service, 1, status="in_progress", session_id="gone-01k0000001", workspace="p")

    reply = _post(f"/api/tasks/{item.id}/resume")

    assert reply.status_code == 502
    assert _body(reply) == {"error": f"T-{item.id} not resumed: image missing", "code": 502}
    stored = service.store.get(item.id)
    assert (stored.status, stored.session_id) == ("in_progress", "gone-01k0000001")
    assert _body(_get(f"/api/tasks/{item.id}"))["task"]["stalled"] is True
    assert service.starting == set()


# --- DELETE /api/tasks/{id} --------------------------------------------------


@pytest.mark.parametrize(
    ("status", "bound_to"),
    [("pending", None), ("ready", None), ("done", LIVE), ("in_progress", "gone-01k0000001")],
)
def test_delete_removes_a_task_without_a_live_session(service, status, bound_to):
    item = _task(service, 1, status=status, session_id=bound_to)
    reply = _delete(f"/api/tasks/T-{item.id}")
    assert reply.status_code == 200, reply.text
    assert _body(reply) == {"deleted": item.id}
    assert service.store.get(item.id) is None
    assert service.tracker.runtime.stops == []  # a done task's session is left alone
    assert service.tracker.live(LIVE) is not None


def test_delete_stops_a_live_session_then_removes_the_row(service):
    item = _task(service, 1, status="in_progress", session_id=LIVE)
    reply = _delete(f"/api/tasks/{item.id}")
    assert reply.status_code == 200, reply.text
    assert service.tracker.runtime.stops == [LIVE]
    assert service.tracker.live(LIVE) is None
    assert service.store.get(item.id) is None


def test_delete_with_a_failing_stop_is_502_and_keeps_the_row(service):
    service.tracker.runtime.stop_error = RuntimeError("docker hung")
    item = _task(service, 1, status="in_progress", session_id=LIVE)
    reply = _delete(f"/api/tasks/{item.id}")
    assert reply.status_code == 502
    assert _body(reply)["error"] == (
        f"T-{item.id} not deleted: session {LIVE} can't be stopped: docker hung"
    )
    assert service.store.get(item.id).session_id == LIVE
    assert service.tracker.live(LIVE).status == "idle"  # the tracker restored it
    assert service.starting == set()


def test_delete_while_the_session_is_starting_or_the_task_is_being_started_is_409(service):
    service.tracker._records[LIVE] = record(LIVE, status="starting")
    bound = _task(service, 1, status="in_progress", session_id=LIVE)
    reply = _delete(f"/api/tasks/{bound.id}")
    assert reply.status_code == 409
    assert "still starting" in _body(reply)["error"]
    claimed = _task(service, 2, status="in_progress")
    service.starting.add(claimed.id)
    assert _delete(f"/api/tasks/{claimed.id}").status_code == 409
    assert {t.id for t in service.store.list()} == {bound.id, claimed.id}
    assert service.tracker.runtime.stops == []


def test_delete_unknown_is_404(service):
    assert _body(_delete("/api/tasks/999")) == {"error": "there is no task T-999", "code": 404}


# --- Access -----------------------------------------------------------------


def _as(monkeypatch, user: User | None, login_via: str = "bearer") -> None:
    async def _resolve_user(scope, policy):
        scope.setdefault("state", {})["login_via"] = login_via
        return user

    monkeypatch.setattr(access, "resolve_user", _resolve_user)


MEMBER = User(
    user_id="member-1",
    username="member",
    password_hash="",
    totp_secret=None,
    role="MEMBER",
    state="ACTIVE",
    created_at="2026-01-01T00:00:00+00:00",
)


def test_without_login_every_route_is_401(service, monkeypatch):
    item = _task(service, 1)
    _as(monkeypatch, None)
    assert _get("/api/tasks").status_code == 401
    assert _get(f"/api/tasks/{item.id}").status_code == 401
    assert _post(f"/api/tasks/{item.id}/start").status_code == 401
    assert _post(f"/api/tasks/{item.id}/resume").status_code == 401
    assert _delete(f"/api/tasks/{item.id}").status_code == 401
    assert service.store.get(item.id).status == "pending"


def test_any_logged_in_user_may_start(service, monkeypatch):
    item = _task(service, 1)
    _as(monkeypatch, MEMBER)
    assert _get("/api/tasks").status_code == 200
    assert _post(f"/api/tasks/{item.id}/start").status_code == 200


def test_a_cookie_login_needs_an_origin_to_start(service, monkeypatch):
    item = _task(service, 1)
    _as(monkeypatch, MEMBER, login_via="cookie")
    assert _post(f"/api/tasks/{item.id}/start").status_code == 403
    assert service.store.get(item.id).status == "pending"
    reply = _post(f"/api/tasks/{item.id}/start", headers={"Origin": "http://testserver"})
    assert reply.status_code == 200
