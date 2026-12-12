"""Task records: migration 10 and ``TaskStore`` (plan 131)."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing

import pytest
from archie_orchestrator import store as store_module
from archie_orchestrator.store import SessionStore, TaskStore, db_path, migrate
from archie_shared.tasks import TaskRecord, summarize

from tests.session_fakes import SID, record

NOW = "2026-07-01T12:00:00+00:00"
LATER = "2026-07-01T13:00:00+00:00"


@pytest.fixture
def tasks(tmp_path) -> TaskStore:
    store = TaskStore(db_path(tmp_path))
    store.migrate()
    return store


def _new(tasks: TaskStore, title: str = "Title", created_at: str = NOW, **fields) -> TaskRecord:
    values = {
        "title": title,
        "skill": "build",
        "request": "Ask",
        "brief": "Brief",
        "created_at": created_at,
        "updated_at": created_at,
        **fields,
    }
    return tasks.create(**values)


def _query(db, sql):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


def test_migration_10_upgrades_a_version_9_database_and_keeps_its_sessions(tmp_path, monkeypatch):
    db = db_path(tmp_path)
    monkeypatch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:9])
    assert migrate(db) == 9
    SessionStore(db).insert(record(SID), owner_id="u1")
    monkeypatch.undo()

    assert migrate(db) == 10

    assert SessionStore(db).get(SID) == record(SID)
    assert SessionStore(db).owner_id(SID) == "u1"
    columns = [r[1] for r in _query(db, "PRAGMA table_info(tasks)")]
    assert columns == list(store_module.TASK_COLUMNS)
    indexes = {r[1] for r in _query(db, "PRAGMA index_list(tasks)")}
    assert {"idx_tasks_status", "idx_tasks_session_id"} <= indexes
    assert "task_id" not in [r[1] for r in _query(db, "PRAGMA table_info(sessions)")]


def test_owner_id_is_none_without_an_owner_or_a_row(tmp_path):
    sessions = SessionStore(db_path(tmp_path))
    sessions.migrate()
    sessions.insert(record(SID))
    assert sessions.owner_id(SID) is None
    assert sessions.owner_id("proj-01nosuch000") is None


def test_every_field_round_trips(tasks):
    created = _new(
        tasks,
        status="in_progress",
        skill="research",
        sources=["github:org/repo#12", "jira:ABC-1"],
        session_id=SID,
        workspace="proj",
        backend="kiro",
        model="kiro/claude",
        plan="Plan",
        review="Review",
        result="Result",
        created_by="u1",
    )
    assert created == TaskRecord(
        id=created.id,
        title="Title",
        status="in_progress",
        skill="research",
        request="Ask",
        brief="Brief",
        created_at=NOW,
        updated_at=NOW,
        sources=["github:org/repo#12", "jira:ABC-1"],
        session_id=SID,
        workspace="proj",
        backend="kiro",
        model="kiro/claude",
        plan="Plan",
        review="Review",
        result="Result",
        created_by="u1",
    )
    assert tasks.get(created.id) == created
    assert _query(tasks.db, "SELECT sources FROM tasks") == [
        ('["github:org/repo#12", "jira:ABC-1"]',)
    ]


def test_create_defaults_to_pending_with_no_sources(tasks):
    created = _new(tasks)
    assert (created.status, created.sources, created.session_id) == ("pending", [], None)
    assert created.stalled is False


@pytest.mark.parametrize(
    ("field", "value"),
    [("status", "blocked"), ("skill", "deploy"), ("backend", "openai")],
)
def test_the_checks_reject_unknown_values(tasks, field, value):
    with pytest.raises(sqlite3.IntegrityError):
        _new(tasks, **{field: value})
    assert tasks.list() == []


def test_create_rejects_unknown_and_missing_fields(tasks):
    with pytest.raises(ValueError, match="Unknown task fields: schedule"):
        _new(tasks, schedule="daily")
    with pytest.raises(ValueError, match="Missing task fields: brief"):
        tasks.create(title="t", skill="build", request="r", created_at=NOW, updated_at=NOW)


def test_list_is_newest_first_and_filters_by_status(tasks):
    first = _new(tasks, "first", NOW)
    second = _new(tasks, "second", LATER)
    same_time = _new(tasks, "same time", LATER, status="done")
    assert [t.id for t in tasks.list()] == [same_time.id, second.id, first.id]
    assert [t.id for t in tasks.list(limit=2)] == [same_time.id, second.id]
    assert [t.id for t in tasks.list(limit=2, offset=2)] == [first.id]
    assert [t.id for t in tasks.list(statuses=("done",))] == [same_time.id]
    assert [t.id for t in tasks.list(statuses=("pending", "ready"))] == [second.id, first.id]


def test_update_transition_and_delete(tasks):
    created = _new(tasks)
    updated = tasks.update(created.id, plan="P", sources=["a"], updated_at=LATER)
    assert (updated.plan, updated.sources, updated.updated_at) == ("P", ["a"], LATER)
    assert tasks.transition(created.id, ("ready",), status="in_progress") is None
    moved = tasks.transition(created.id, ("pending",), status="ready")
    assert moved is not None and moved.status == "ready"
    with pytest.raises(KeyError):
        tasks.transition(999, ("pending",), status="ready")
    with pytest.raises(KeyError):
        tasks.update(999, plan="x")
    with pytest.raises(ValueError):
        tasks.update(created.id, created_at=LATER)
    assert tasks.delete(created.id) is True
    assert tasks.delete(created.id) is False
    assert tasks.get(created.id) is None


def test_a_summary_has_no_text(tasks):
    summary = summarize(_new(tasks))
    for field in ("request", "brief", "plan", "review", "result"):
        assert not hasattr(summary, field)
    assert (summary.title, summary.stalled) == ("Title", False)


def test_summaries_read_no_text_columns(tasks, monkeypatch):
    """Lists polled every 5 s must not load up to five large text columns per row."""
    first = _new(tasks, "first", NOW, plan="P" * 1000, result="R")
    second = _new(tasks, "second", LATER, status="done")
    statements: list[str] = []
    connect = store_module.connect

    def tracing(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(store_module, "connect", tracing)
    found = tasks.summaries()
    assert found == [summarize(second), summarize(first)]
    assert [t.id for t in tasks.summaries(statuses=("done",), limit=1)] == [second.id]
    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert selects
    for sql in selects:
        assert "*" not in sql
        for column in store_module.TASK_TEXT_COLUMNS:
            assert not re.search(rf"\b{column}\b", sql), sql
