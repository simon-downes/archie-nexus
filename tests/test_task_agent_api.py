"""Authenticated agent task operation routes."""

import msgspec
from archie_orchestrator.app import app
from archie_orchestrator.tasks import TaskService
from archie_shared.agent_sync import token_hash
from starlette.testclient import TestClient

from tests.session_fakes import record, serve

TOKEN = "task-agent-token"
SESSION = "proj-01task00001"


def _post(payload):
    return TestClient(app).post(
        "/api/agent/tasks",
        json=payload,
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


def test_interactive_agent_can_submit_and_read_task():
    with serve(app) as tracker:
        item = record(SESSION)
        tracker.store.insert(item, agent_token_hash=token_hash(TOKEN))
        tracker._records[SESSION] = item
        app.state.task_service = TaskService(tracker.store.db)
        try:
            submitted = _post(
                {"op": "submit", "title": "Title", "request": "Ask", "brief": "Brief"}
            )
            assert submitted.status_code == 200
            body = msgspec.json.decode(submitted.content)
            assert body["status"] == "pending"
            listed = _post({"op": "list"})
            assert listed.status_code == 200
            assert len(msgspec.json.decode(listed.content)) == 1
        finally:
            del app.state.task_service


def test_task_session_can_finish_only_its_own_task():
    with serve(app) as tracker:
        item = record(SESSION)
        tracker.store.insert(item, agent_token_hash=token_hash(TOKEN))
        tracker._records[SESSION] = item
        service = TaskService(tracker.store.db)
        app.state.task_service = service
        task = service.submit({"title": "Title", "request": "Ask", "brief": "Brief"})
        service.store.set_session_task(SESSION, task.id)
        service.store.transition(task.id, ("pending",), status="in_progress")
        try:
            forbidden = _post({"op": "submit", "title": "Other", "request": "x", "brief": "y"})
            assert forbidden.status_code == 403
            finished = _post({"op": "finish", "id": task.id, "result": "Done"})
            assert finished.status_code == 200
            assert msgspec.json.decode(finished.content)["status"] == "done"
        finally:
            del app.state.task_service


TASK_SESSION = "proj-01task00002"
TASK_TOKEN = "task-session-token"


def _post_as(token, payload=None, *, content=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if content is not None:
        return TestClient(app).post("/api/agent/tasks", content=content, headers=headers)
    return TestClient(app).post("/api/agent/tasks", json=payload, headers=headers)


def _two_sessions(tracker):
    """An interactive session (TOKEN) and a task session (TASK_TOKEN) owning one task."""
    service = TaskService(tracker.store.db)
    app.state.task_service = service
    own = service.submit({"title": "Own", "request": "a", "brief": "b"})
    other = service.submit({"title": "Other", "request": "a", "brief": "b"})
    for session, token, task in ((SESSION, TOKEN, None), (TASK_SESSION, TASK_TOKEN, own.id)):
        item = record(session, task_id=task)
        tracker.store.insert(item, agent_token_hash=token_hash(token))
        tracker._records[session] = item
    service.store.transition(own.id, ("pending",), status="in_progress")
    service.store.transition(other.id, ("pending",), status="in_progress")
    return service, own, other


def test_the_route_rejects_bad_callers_and_requests():
    with serve(app) as tracker:
        _, own, _ = _two_sessions(tracker)
        try:
            replies = {
                "no token": _post_as(None, {"op": "list"}),
                "unknown token": _post_as("nope", {"op": "list"}),
                "bad json": _post_as(TOKEN, content=b"{not json"),
                "no op": _post_as(TOKEN, {"id": own.id}),
                "unknown op": _post_as(TOKEN, {"op": "explode"}),
                "unknown task": _post_as(TOKEN, {"op": "get", "id": 999}),
            }
        finally:
            del app.state.task_service
    statuses = {name: reply.status_code for name, reply in replies.items()}
    assert statuses == {
        "no token": 401,
        "unknown token": 401,
        "bad json": 400,
        "no op": 400,
        "unknown op": 400,
        "unknown task": 404,
    }


def test_a_task_session_writes_only_its_own_task_and_never_manages_tasks():
    with serve(app) as tracker:
        service, own, other = _two_sessions(tracker)
        try:
            cross = _post_as(TASK_TOKEN, {"op": "append_journal", "id": other.id, "journal": "x"})
            interactive_write = _post_as(TOKEN, {"op": "finish", "id": own.id, "result": "x"})
            resume = _post_as(TASK_TOKEN, {"op": "resume", "id": own.id})
            cancel = _post_as(TASK_TOKEN, {"op": "cancel", "id": other.id})
            read_other = _post_as(TASK_TOKEN, {"op": "get", "id": other.id})
            finished = _post_as(TASK_TOKEN, {"op": "finish", "id": own.id, "result": "Done"})
            again = _post_as(TASK_TOKEN, {"op": "block", "id": own.id, "question": "?"})
        finally:
            del app.state.task_service
    assert [r.status_code for r in (cross, interactive_write, resume, cancel)] == [403] * 4
    assert read_other.status_code == 200  # reads are open to every session
    assert finished.status_code == 200 and service.get(own.id).result == "Done"
    assert again.status_code == 409  # the outcome is written once
    assert service.get(other.id).journal is None


def test_an_older_session_of_a_resumed_task_cant_write_it():
    with serve(app) as tracker:
        service, own, _ = _two_sessions(tracker)
        newer = record("proj-01task00003", task_id=own.id, started_at="2999-01-01T00:00:00+00:00")
        tracker.store.insert(newer, agent_token_hash=token_hash("newer-token"))
        tracker._records[newer.session_id] = newer
        try:
            stale = _post_as(TASK_TOKEN, {"op": "finish", "id": own.id, "result": "old"})
            current = _post_as("newer-token", {"op": "finish", "id": own.id, "result": "new"})
        finally:
            del app.state.task_service
    assert (stale.status_code, current.status_code) == (409, 200)
    assert service.get(own.id).result == "new"
