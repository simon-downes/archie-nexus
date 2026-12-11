"""``POST /api/agent/tasks``: create, get and list (plan 131 M1)."""

from __future__ import annotations

import sqlite3

import msgspec
import pytest
from archie_orchestrator import agent_api
from archie_orchestrator.app import app
from archie_shared.agent_sync import token_hash
from starlette.testclient import TestClient

from tests.session_fakes import record, serve

TOKEN = "task-agent-token"
SESSION = "proj-01task00001"
OTHER = "other-01task00002"
BRIEF = "## Brief\n\nDo the thing."


@pytest.fixture
def tracker():
    with serve(app) as tracker:
        item = record(SESSION, backend="kiro", model_key="kiro/claude-sonnet")
        tracker.store.insert(item, agent_token_hash=token_hash(TOKEN), owner_id="user-1")
        tracker._records[SESSION] = item
        yield tracker
    if hasattr(app.state, "task_service"):
        del app.state.task_service


def _post(payload=None, *, token: str | None = TOKEN, content: bytes | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    client = TestClient(app)
    if content is not None:
        return client.post("/api/agent/tasks", content=content, headers=headers)
    return client.post("/api/agent/tasks", json=payload, headers=headers)


def _create(**fields):
    body = {"op": "create", "title": "Fix it", "request": "Please fix it", "brief": BRIEF}
    body.setdefault("skill", "build")
    body.update(fields)
    return _post(body)


def _body(reply):
    return msgspec.json.decode(reply.content)


def test_create_copies_the_callers_settings_and_owner(tracker):
    reply = _create(sources=["github:org/repo#12"], skill="research")
    assert reply.status_code == 200, reply.text
    task = _body(reply)["task"]
    assert task["status"] == "pending"
    assert (task["workspace"], task["backend"], task["model"], task["created_by"]) == (
        "proj",
        "kiro",
        "kiro/claude-sonnet",
        "user-1",
    )
    assert (task["title"], task["request"], task["brief"]) == ("Fix it", "Please fix it", BRIEF)
    assert (task["skill"], task["sources"], task["session_id"]) == (
        "research",
        ["github:org/repo#12"],
        None,
    )
    assert task["stalled"] is False
    assert task["created_at"] == task["updated_at"]


def test_create_with_no_model_reported_stores_null(tracker):
    tracker._records[SESSION] = record(SESSION)  # no model_key yet
    task = _body(_create())["task"]
    assert (task["backend"], task["model"]) == ("native", None)


def test_get_reads_back_a_created_task(tracker):
    created = _body(_create())["task"]
    for task_id in (created["id"], f"T-{created['id']}"):
        reply = _post({"op": "get", "id": task_id})
        assert reply.status_code == 200
        assert _body(reply)["task"] == created


def test_list_is_newest_first_and_summaries_have_no_text(tracker):
    service = agent_api.task_service(app)
    stamps = iter(["2026-07-01T10:00:00+00:00", "2026-07-01T11:00:00+00:00"] * 2)
    service._now = lambda: next(stamps)
    first = _body(_create(title="first"))["task"]
    second = _body(_create(title="second"))["task"]
    service._now = lambda: "2026-07-01T11:00:00+00:00"
    third = _body(_create(title="third"))["task"]  # same time as second: higher id first

    listed = _body(_post({"op": "list"}))["tasks"]
    assert [t["id"] for t in listed] == [third["id"], second["id"], first["id"]]
    assert not {"request", "brief", "plan", "review", "result"} & set(listed[0])
    assert listed[0]["stalled"] is False
    limited = _body(_post({"op": "list", "limit": 1}))["tasks"]
    assert [t["id"] for t in limited] == [third["id"]]
    assert _body(_post({"op": "list", "status": ["done"]}))["tasks"] == []


def test_stalled_is_in_progress_without_a_live_session(tracker):
    service = agent_api.task_service(app)
    created = _body(_create())["task"]
    bound = service.store.transition(
        created["id"], ("pending",), status="in_progress", session_id=SESSION
    )
    orphan = service.store.create(
        title="orphan",
        skill="task",
        request="r",
        brief="b",
        status="in_progress",
        session_id=OTHER,
        created_at="2026-07-01T00:00:00+00:00",
        updated_at="2026-07-01T00:00:00+00:00",
    )
    stalled = {t["id"]: t["stalled"] for t in _body(_post({"op": "list"}))["tasks"]}
    assert stalled == {bound.id: False, orphan.id: True}
    service.starting.add(orphan.id)  # being started (D25): not stalled
    assert _body(_post({"op": "get", "id": orphan.id}))["task"]["stalled"] is False


def test_no_token_or_an_unknown_token_is_401(tracker):
    for token in (None, "nope"):
        reply = _post({"op": "list"}, token=token)
        assert reply.status_code == 401
        assert _body(reply) == {"error": "unauthorized", "code": 401}


def test_an_ended_sessions_token_is_401(tracker):
    tracker._records[SESSION] = record(SESSION, status="stopped")
    assert _post({"op": "list"}).status_code == 401


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"id": 1}, "unknown op None"),
        ({"op": "start", "id": 1}, "unknown op 'start'"),
        ({"op": "save"}, "unknown op 'save'"),
        ({"op": "finish"}, "unknown op 'finish'"),
        ({"op": "get", "id": "forty"}, "id must be"),
        ({"op": "get", "id": True}, "id must be"),
        ({"op": "get", "id": 1, "extra": 1}, "unknown field: extra"),
        ({"op": "list", "limit": 0}, "limit must be"),
        ({"op": "list", "limit": 101}, "limit must be"),
        ({"op": "list", "status": ["blocked"]}, "status must be"),
        ({"op": "list", "status": "done"}, "status must be"),
    ],
)
def test_bad_ops_and_fields_are_400(tracker, payload, message):
    reply = _post(payload)
    assert reply.status_code == 400
    body = _body(reply)
    assert body["code"] == 400
    assert message in body["error"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"title": "x" * 81}, "title must be 1-80"),
        ({"title": "   "}, "title must be 1-80"),
        ({"title": "two\nlines"}, "control characters"),
        ({"title": 5}, "title must be a string"),
        ({"request": ""}, "request must be"),
        ({"request": "x" * (64 * 1024 + 1)}, "request must be at most 64 KiB"),
        ({"brief": "  "}, "brief must be"),
        ({"skill": "deploy"}, "skill must be one of build, research, task"),
        ({"sources": "github:org/repo#1"}, "sources must be a list"),
        ({"sources": ["s"] * 21}, "sources must be a list of at most 20"),
        ({"sources": [""]}, "each source must be 1-200"),
        ({"sources": ["x" * 201]}, "each source must be 1-200"),
        ({"schedule": "daily"}, "unknown field: schedule"),
        ({"workspace": "elsewhere"}, "unknown field: workspace"),
    ],
)
def test_create_rejects_bad_fields(tracker, fields, message):
    reply = _create(**fields)
    assert reply.status_code == 400, reply.text
    assert message in _body(reply)["error"]
    assert _body(_post({"op": "list"}))["tasks"] == []


def test_create_needs_a_brief(tracker):
    reply = _post({"op": "create", "title": "t", "request": "r", "skill": "build"})
    assert reply.status_code == 400
    assert "brief must be" in _body(reply)["error"]


def test_a_brief_over_1_mib_is_413(tracker):
    reply = _create(brief="x" * (1024 * 1024 + 1))
    assert reply.status_code == 413
    assert _body(reply) == {"error": "brief must be at most 1 MiB", "code": 413}


def test_a_body_that_isnt_a_json_object_is_400(tracker):
    for content in (b"{not json", b"[1, 2]"):
        reply = _post(content=content)
        assert reply.status_code == 400
        assert _body(reply)["code"] == 400


def test_an_unknown_task_is_404(tracker):
    reply = _post({"op": "get", "id": 999})
    assert reply.status_code == 404
    assert _body(reply) == {"error": "there is no task T-999", "code": 404}


def test_a_store_failure_is_500(tracker, monkeypatch):
    service = agent_api.task_service(app)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(service.store, "list", broken)
    reply = _post({"op": "list"})
    assert reply.status_code == 500
    assert _body(reply) == {"error": "the task store can't be used", "code": 500}
