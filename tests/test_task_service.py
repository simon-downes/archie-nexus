"""Durable task storage and service behavior."""

import sqlite3

import pytest
from archie_orchestrator.store import TaskStore, migrate, schema_version
from archie_orchestrator.tasks import TaskError, TaskService


def test_migration_adds_task_table_and_session_marker(tmp_path):
    db = tmp_path / "archie.db"
    assert migrate(db) == 10
    with sqlite3.connect(db) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        session_columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
    assert {"title", "status", "request", "brief", "result"} <= columns
    assert "task_id" in session_columns
    assert schema_version(db) == 10


def test_task_store_round_trips_all_fields(tmp_path):
    db = tmp_path / "archie.db"
    store = TaskStore(db)
    store.migrate()
    created = store.create(
        title="Review design",
        status="pending",
        status_reason=None,
        after_id=None,
        source="jira:ABC-1",
        workspace="proj",
        backend="native",
        model="model-a",
        request="Review the design",
        brief="## Brief",
        plan=None,
        journal="### Journal\n\nstarted",
        review=None,
        result=None,
        created_by="u1",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    assert store.get(created.id) == created
    assert store.list() == [created]


def test_task_service_writes_only_owner_and_final_is_immutable(tmp_path):
    db = tmp_path / "archie.db"
    service = TaskService(db, now=lambda: "2026-01-01T00:00:01+00:00")
    service.store.migrate()
    task = service.submit({"title": "Do it", "request": "do", "brief": "brief"})
    with pytest.raises(TaskError, match="own task"):
        service.write_plan(task.id, 99, "plan")
    with pytest.raises(TaskError, match="not in progress"):
        service.finish(task.id, task.id, "too early")

    service.store.transition(task.id, ("pending",), status="in_progress")
    done = service.finish(task.id, task.id, "Result")
    assert done.status == "done" and done.result == "Result"
    with pytest.raises(TaskError, match="final"):
        service.append_journal(task.id, task.id, "late")
