"""The ``tasks`` table (migration 10) and :class:`TaskStore`."""

import sqlite3
from contextlib import closing

import pytest
from archie_orchestrator import store as store_module
from archie_orchestrator.store import SessionStore, TaskStore, db_path, migrate
from archie_shared.tasks import TaskRecord

from tests.session_fakes import SID, record

T0 = "2026-12-01T10:00:00+00:00"
T1 = "2026-12-01T10:05:00+00:00"
T2 = "2026-12-01T10:10:00+00:00"


@pytest.fixture
def tasks(tmp_path) -> TaskStore:
    db = db_path(tmp_path)
    migrate(db)
    return TaskStore(db)


def _insert(tasks: TaskStore, **fields) -> TaskRecord:
    values = {"title": "Fix it", "prompt": "Fix the build", "workspace": "proj", "created_at": T0}
    values.update(fields)
    return tasks.insert(**values)


def test_migration_10_upgrades_a_version_9_database_and_keeps_sessions(tmp_path, monkeypatch):
    db = db_path(tmp_path)
    monkeypatch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:9])
    assert migrate(db) == 9
    SessionStore(db).save(record(SID))
    monkeypatch.undo()

    assert migrate(db) == 10

    assert SessionStore(db).get(SID) == record(SID)
    with closing(sqlite3.connect(db)) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(tasks)")]
        indexes = [row[1] for row in conn.execute("PRAGMA index_list(tasks)")]
    assert columns == list(store_module.TASK_COLUMNS)
    assert "status" not in columns
    assert "idx_tasks_session_id" in indexes


def test_a_deleted_task_id_is_never_reused(tasks):
    first = _insert(tasks)
    newest = _insert(tasks)
    assert tasks.delete(newest.id)

    after = _insert(tasks)

    assert after.id > newest.id > first.id


def test_insert_and_get_round_trip_every_field(tasks):
    created = _insert(
        tasks,
        backend="kiro",
        tier="deep",
        model="kiro/claude",
        created_by="user-1",
        created_from="proj-01kabc",
        untrusted=True,
        approved_at=T1,
        approved_by="user-2",
    )
    assert created == TaskRecord(
        id=created.id,
        title="Fix it",
        prompt="Fix the build",
        workspace="proj",
        created_at=T0,
        updated_at=T0,
        backend="kiro",
        tier="deep",
        model="kiro/claude",
        created_by="user-1",
        created_from="proj-01kabc",
        untrusted=True,
        approved_at=T1,
        approved_by="user-2",
    )
    assert tasks.claim(created.id, session_id=SID, started_at=T2, expected_updated_at=T0, now=T2)
    with closing(sqlite3.connect(tasks.db)) as conn, conn:
        conn.execute("UPDATE tasks SET last_error = 'boom'")
    got = tasks.get(created.id)
    assert (got.session_id, got.started_at, got.updated_at, got.last_error) == (SID, T2, T2, "boom")
    assert got.untrusted is True


def test_defaults_and_unknown_id(tasks):
    created = _insert(tasks)
    assert (created.backend, created.tier, created.model, created.untrusted) == (
        None,
        None,
        None,
        False,
    )
    assert created.approved_at is None and created.session_id is None
    assert tasks.get(created.id + 1) is None


@pytest.mark.parametrize(("field", "value"), [("backend", "docker"), ("tier", "huge")])
def test_backend_and_tier_are_checked(tasks, field, value):
    with pytest.raises(sqlite3.IntegrityError):
        _insert(tasks, **{field: value})


def test_list_is_newest_first_and_queued_is_oldest_approved_without_a_session(tasks):
    old = _insert(tasks, created_at=T0, approved_at=T0)
    pending = _insert(tasks, created_at=T1)
    new = _insert(tasks, created_at=T2, approved_at=T2)
    started = _insert(tasks, created_at=T0, approved_at=T0)
    tasks.claim(started.id, session_id=SID, started_at=T1, expected_updated_at=T0, now=T1)

    assert [t.id for t in tasks.list()] == [new.id, pending.id, started.id, old.id]
    assert [t.id for t in tasks.queued()] == [old.id, new.id]


def test_approve_sets_approval_once_and_never_on_a_started_task(tasks):
    created = _insert(tasks)
    approved = tasks.approve(created.id, approved_by="user-1", now=T1)
    assert (approved.approved_at, approved.approved_by, approved.updated_at) == (T1, "user-1", T1)

    again = tasks.approve(created.id, approved_by="user-2", now=T2)
    assert again == approved  # an approved task is unchanged

    assert tasks.approve(created.id + 1, approved_by="user-1", now=T1) is None


def test_clear_approval_returns_an_unstarted_task_to_pending_with_the_error(tasks):
    created = _insert(tasks, approved_at=T0, approved_by="user-1")
    assert tasks.clear_approval(created.id, last_error="no such workspace", now=T1)
    got = tasks.get(created.id)
    assert (got.approved_at, got.approved_by, got.last_error, got.updated_at) == (
        None,
        None,
        "no such workspace",
        T1,
    )


def test_clear_approval_leaves_a_started_task_alone(tasks):
    created = _insert(tasks, approved_at=T0)
    tasks.claim(created.id, session_id=SID, started_at=T1, expected_updated_at=T0, now=T1)
    assert not tasks.clear_approval(created.id, last_error="x", now=T2)
    assert tasks.get(created.id).approved_at == T0


def test_claim_sets_the_session_and_clears_last_error(tasks):
    created = _insert(tasks, approved_at=T0)
    tasks.clear_approval(created.id, last_error="first try failed", now=T1)
    reapproved = tasks.approve(created.id, approved_by="user-1", now=T2)

    assert tasks.claim(
        created.id, session_id=SID, started_at=T2, expected_updated_at=reapproved.updated_at, now=T2
    )
    got = tasks.get(created.id)
    assert (got.session_id, got.started_at, got.last_error) == (SID, T2, None)


def test_claim_is_a_compare_and_set(tasks):
    pending = _insert(tasks)
    assert not tasks.claim(
        pending.id, session_id=SID, started_at=T1, expected_updated_at=T0, now=T1
    )

    approved = _insert(tasks, approved_at=T0)
    # Changed since it was read: another updated_at.
    assert not tasks.claim(
        approved.id, session_id=SID, started_at=T1, expected_updated_at=T1, now=T1
    )
    assert tasks.claim(approved.id, session_id=SID, started_at=T1, expected_updated_at=T0, now=T1)
    # Claimed already: a second claim fails.
    assert not tasks.claim(
        approved.id, session_id="other-01k", started_at=T2, expected_updated_at=T1, now=T2
    )
    assert tasks.get(approved.id).session_id == SID
    assert not tasks.claim(999, session_id=SID, started_at=T1, expected_updated_at=T0, now=T1)


def test_list_pages_in_the_query(tasks):
    made = [_insert(tasks, created_at=at) for at in (T0, T1, T2)]
    newest = [t.id for t in reversed(made)]
    assert [t.id for t in tasks.list(2)] == newest[:2]
    assert [t.id for t in tasks.list(2, 2)] == newest[2:]
    assert [t.id for t in tasks.list(offset=1)] == newest[1:]
    assert tasks.list(5, 3) == []


def test_unended_and_recent_is_every_unended_task_and_the_latest_started_others(tasks):
    pending = _insert(tasks, created_at=T0)
    started = []
    for n, at in enumerate((T0, T1, T2)):
        row = _insert(tasks, created_at=T0, approved_at=T0)
        tasks.claim(row.id, session_id=f"{SID}{n}", started_at=at, expected_updated_at=T0, now=at)
        started.append(row)
    live = [f"{SID}0"]  # the oldest start is still live

    found = {t.id for t in tasks.unended_and_recent(live, 1)}
    assert found == {pending.id, started[0].id, started[2].id}  # T2 is the latest ended
    assert {t.id for t in tasks.unended_and_recent([], 0)} == {pending.id}
    assert len(tasks.unended_and_recent(live, 5)) == 4
