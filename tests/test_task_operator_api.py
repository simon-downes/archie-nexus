"""Operator task routes: ``GET /api/tasks``, ``GET /api/tasks/{id}``, Start (plan 131 M2)."""

from __future__ import annotations

import msgspec
import pytest
from archie_orchestrator import access, agent_api
from archie_orchestrator.app import app
from archie_orchestrator.users import User
from starlette.testclient import TestClient

from tests.session_fakes import serve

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
    ["status=bogus", "status=pending,nope", "limit=0", "limit=101", "limit=x", "offset=-1"],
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
