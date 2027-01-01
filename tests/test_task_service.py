"""TaskService: operator create and approve, derived state, and task ids."""

import pytest
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.tasks import TaskError, TaskService, derive_state, parse_id
from archie_shared.tasks import TaskRecord, format_task_id, parse_task_id

from tests.session_fakes import SID, record

T0 = "2026-12-01T10:00:00+00:00"


class FakeTracker:
    """Session records by id, as ``SessionTracker.get`` returns them."""

    def __init__(self, *records) -> None:
        self.records = {r.session_id: r for r in records}

    async def get(self, session_id):
        return self.records.get(session_id)


@pytest.fixture
def service(tmp_path) -> TaskService:
    db = db_path(tmp_path)
    migrate(db)
    return TaskService(db, FakeTracker())


def _task(**fields) -> TaskRecord:
    values = {
        "id": 1,
        "title": "Fix it",
        "prompt": "Fix the build",
        "workspace": "proj",
        "created_at": T0,
        "updated_at": T0,
    }
    values.update(fields)
    return TaskRecord(**values)


# ---------------------------------------------------------------------------
# Derived state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("task", "session", "expected"),
    [
        (_task(), None, "pending"),
        (_task(approved_at=T0), None, "queued"),
        (_task(approved_at=T0, session_id=SID), record(status="starting"), "starting"),
        (_task(approved_at=T0, session_id=SID), record(status="working"), "working"),
        (_task(approved_at=T0, session_id=SID), record(status="blocked"), "blocked"),
        (_task(approved_at=T0, session_id=SID), record(status="idle"), "idle"),
        (_task(approved_at=T0, session_id=SID), record(status="error"), "error"),
        (_task(approved_at=T0, session_id=SID), record(status="stopping"), "stopping"),
        (_task(approved_at=T0, session_id=SID), record(status="stopped"), "ended"),
        (_task(approved_at=T0, session_id=SID), record(status="exited"), "ended"),
        (_task(approved_at=T0, session_id=SID), record(status="failed"), "ended"),
        (_task(approved_at=T0, session_id=SID), None, "ended"),  # the row is missing
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_derive_state(task, session, expected):
    assert derive_state(task, session) == expected


async def test_view_carries_the_session_status_unseen_and_error(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    session = record(status="idle", unseen=True)
    service = TaskService(db, FakeTracker(session))
    created = await service.create(
        {"title": "t", "prompt": "p", "workspace": "proj", "approve": True}, user_id="u"
    )
    service.store.claim(
        created.id,
        session_id=SID,
        started_at=T0,
        expected_updated_at=created.updated_at,
        now="2026-12-01T11:00:00+00:00",
    )
    view = await service.get(created.id)
    assert (view.state, view.unseen, view.session_status, view.session_id) == (
        "idle",
        True,
        "idle",
        SID,
    )


# ---------------------------------------------------------------------------
# Create and approve
# ---------------------------------------------------------------------------


async def test_create_stores_a_pending_task_by_the_operator(service):
    woken = []
    service.on_approved = lambda: woken.append(True)
    view = await service.create(
        {
            "title": "  Fix it  ",
            "prompt": "  Fix the build\n",
            "workspace": "proj",
            "backend": "kiro",
            "tier": "light",
            "model": "kiro/auto",
        },
        user_id="user-1",
    )
    assert view.state == "pending"
    assert (view.title, view.prompt, view.workspace) == ("Fix it", "  Fix the build\n", "proj")
    assert (view.backend, view.tier, view.model) == ("kiro", "light", "kiro/auto")
    assert (view.created_by, view.created_from, view.untrusted) == ("user-1", None, False)
    assert view.approved_at is None and view.approved_by is None
    assert woken == []


async def test_create_with_approve_approves_and_wakes(service):
    woken = []
    service.on_approved = lambda: woken.append(True)
    view = await service.create(
        {"title": "t", "prompt": "p", "workspace": "proj", "approve": True}, user_id="user-1"
    )
    assert view.state == "queued"
    assert view.approved_by == "user-1" and view.approved_at == view.created_at
    assert woken == [True]


@pytest.mark.parametrize(
    ("change", "status", "message"),
    [
        ({"title": ""}, 400, "title"),
        ({"title": "a" * 81}, 400, "title"),
        ({"title": "two\nlines"}, 400, "control"),
        ({"title": 5}, 400, "title"),
        ({"prompt": "   "}, 400, "prompt"),
        ({"prompt": "x" * (64 * 1024 + 1)}, 413, "64 KiB"),
        ({"workspace": ""}, 400, "workspace"),
        ({"backend": "docker"}, 400, "backend"),
        ({"tier": "huge"}, 400, "tier"),
        ({"model": "m" * 201}, 400, "model"),
        ({"approve": "yes"}, 400, "approve"),
        ({"status": "done"}, 400, "unknown field"),
        ({"approved_at": T0}, 400, "unknown field"),
    ],
)
async def test_create_rejects_bad_fields(service, change, status, message):
    data = {"title": "t", "prompt": "p", "workspace": "proj", **change}
    with pytest.raises(TaskError, match=message) as caught:
        await service.create(data, user_id="u")
    assert caught.value.status == status
    assert service.store.list() == []


async def test_a_prompt_of_exactly_64_kib_is_accepted(service):
    view = await service.create(
        {"title": "t", "prompt": "x" * (64 * 1024), "workspace": "proj"}, user_id="u"
    )
    assert len(view.prompt) == 64 * 1024


async def test_approve_a_pending_task_then_again_is_a_no_op(service):
    woken = []
    service.on_approved = lambda: woken.append(True)
    created = await service.create({"title": "t", "prompt": "p", "workspace": "w"}, user_id="a")

    first = await service.approve(created.id, user_id="user-2")
    assert (first.state, first.approved_by) == ("queued", "user-2")
    second = await service.approve(created.id, user_id="user-3")
    assert second == first
    assert len(woken) == 2  # waking twice still starts one session (the claim)


async def test_approve_unknown_is_404_and_started_is_409(service):
    with pytest.raises(TaskError) as missing:
        await service.approve(42, user_id="u")
    assert missing.value.status == 404 and "T-42" in str(missing.value)

    created = await service.create(
        {"title": "t", "prompt": "p", "workspace": "w", "approve": True}, user_id="u"
    )
    service.store.claim(
        created.id, session_id=SID, started_at=T0, expected_updated_at=created.updated_at, now=T0
    )
    with pytest.raises(TaskError) as started:
        await service.approve(created.id, user_id="u")
    assert started.value.status == 409


async def test_get_unknown_is_404_and_list_is_newest_first(service):
    with pytest.raises(TaskError) as missing:
        await service.get(7)
    assert missing.value.status == 404
    first = await service.create({"title": "a", "prompt": "p", "workspace": "w"}, user_id="u")
    second = await service.create({"title": "b", "prompt": "p", "workspace": "w"}, user_id="u")
    assert [v.id for v in await service.list()] == [second.id, first.id]


# ---------------------------------------------------------------------------
# Ids
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [42, "42", "T-42", "t-42", " T-42 "])
def test_parse_task_id_accepts_plain_and_prefixed_ids(value):
    assert parse_task_id(value) == 42


@pytest.mark.parametrize(
    "value", [0, -1, True, 1.5, None, "", "T-", "T42", "x-42", "4 2", "٤٢", "1" * 19, 10**18]
)
def test_parse_task_id_refuses_anything_else(value):
    with pytest.raises(ValueError):
        parse_task_id(value)
    with pytest.raises(TaskError) as caught:
        parse_id(value)
    assert caught.value.status == 400


def test_format_task_id():
    assert format_task_id(42) == "T-42"
