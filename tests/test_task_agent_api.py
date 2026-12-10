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
