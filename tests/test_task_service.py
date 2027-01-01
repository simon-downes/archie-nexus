"""TaskService: operator create and approve, model checks, derived state, ``undelivered``
and task ids."""

import logging
import tempfile
from pathlib import Path

import pytest
from archie_orchestrator import tasks as tasks_module
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.tasks import TaskError, TaskService, derive_state, parse_id
from archie_shared.config import ConfigError
from archie_shared.schemas import GlobalConfig, NexusConfig
from archie_shared.tasks import TaskRecord, format_task_id, parse_task_id

from tests.session_fakes import SID, record

T0 = "2026-12-01T10:00:00+00:00"


@pytest.fixture(autouse=True)
def _workspaces(monkeypatch, per_test_dirs):
    """Workspaces ``proj`` and ``w`` under the default ``workspace_root`` (``~/dev``)."""
    home = Path(tempfile.mkdtemp(prefix="user-", dir=per_test_dirs))
    for name in ("proj", "w"):
        (home / "dev" / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home / "dev"


class FakeTracker:
    """Session records by id, as ``SessionTracker.get`` returns them."""

    def __init__(self, *records) -> None:
        self.records = {r.session_id: r for r in records}
        self.pending: set[str] = set()  # sessions still holding their first messages

    async def get(self, session_id):
        return self.records.get(session_id)

    def live_ids(self):
        return {sid for sid, session in self.records.items() if not session.ended}

    def has_pending_first_messages(self, session_id):
        return session_id in self.pending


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
            "model": "kiro/gpt-5.6-sol",
        },
        user_id="user-1",
    )
    assert view.state == "pending"
    assert (view.title, view.prompt, view.workspace) == ("Fix it", "  Fix the build\n", "proj")
    assert (view.backend, view.tier, view.model) == ("kiro", "light", "kiro/gpt-5.6-sol")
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
# Workspace check (D17)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workspace", ["missing", ".hidden", "../proj", "a/b", "x" * 300])
async def test_create_rejects_a_workspace_that_does_not_exist(service, workspace):
    with pytest.raises(TaskError, match="no workspace named") as caught:
        await _create(service, workspace=workspace)
    assert caught.value.status == 400
    assert service.store.list() == []


async def test_the_workspace_is_read_under_global_workspace_root(tmp_path):
    root = tmp_path / "elsewhere"
    (root / "other").mkdir(parents=True)
    service = _service_with(tmp_path, NexusConfig(global_=GlobalConfig(workspace_root=str(root))))
    assert (await _create(service, workspace="other")).workspace == "other"
    with pytest.raises(TaskError, match="no workspace named 'proj'"):
        await _create(service)  # proj is under ~/dev, not this root


# ---------------------------------------------------------------------------
# Edit (D13)
# ---------------------------------------------------------------------------


@pytest.fixture
def clocked(tmp_path):
    """A service whose clock moves on a second with every reading."""
    db = db_path(tmp_path)
    migrate(db)
    ticks = iter(range(10_000))
    return TaskService(db, FakeTracker(), now=lambda: _at(next(ticks)))


async def test_edit_changes_the_fields_given_and_clears_approval(clocked):
    created = await _create(clocked, approve=True, tier="deep")
    woken = []
    clocked.on_approved = lambda: woken.append(True)

    edited = await clocked.update(
        created.id,
        {"title": " New title ", "prompt": "New prompt", "workspace": "w", "tier": None},
        user_id="user-2",
    )

    assert (edited.title, edited.prompt, edited.workspace, edited.tier) == (
        "New title",
        "New prompt",
        "w",
        None,
    )
    assert (edited.state, edited.approved_at, edited.approved_by) == ("pending", None, None)
    assert edited.updated_at > created.updated_at
    assert (edited.created_by, edited.created_at) == (created.created_by, created.created_at)
    assert woken == []


async def test_save_and_approve_keeps_it_approved_by_the_editor_with_a_new_updated_at(clocked):
    created = await _create(clocked, approve=True)
    woken = []
    clocked.on_approved = lambda: woken.append(True)

    edited = await clocked.update(
        created.id, {"prompt": "Changed", "approve": True}, user_id="user-2"
    )

    assert (edited.state, edited.prompt, edited.approved_by) == ("queued", "Changed", "user-2")
    assert edited.approved_at == edited.updated_at
    assert edited.updated_at > created.updated_at  # a claim read before it now fails
    assert woken == [True]


async def test_an_edit_with_no_change_writes_nothing(clocked):
    created = await _create(clocked, approve=True)
    same = await clocked.update(
        created.id, {"title": "t", "prompt": "p", "workspace": "proj"}, user_id="u"
    )
    assert same == created  # still approved, same updated_at


async def test_approve_with_no_change_approves_a_pending_task(clocked):
    created = await _create(clocked)
    approved = await clocked.update(created.id, {"approve": True}, user_id="user-2")
    assert (approved.state, approved.approved_by) == ("queued", "user-2")
    assert approved.updated_at > created.updated_at


async def test_edit_checks_the_model_against_the_resulting_backend(clocked):
    created = await _create(clocked, backend="kiro", model="kiro/gpt-5.6-sol")
    with pytest.raises(TaskError, match="catalogue") as caught:
        await clocked.update(created.id, {"backend": "native"}, user_id="u")
    assert caught.value.status == 400
    with pytest.raises(TaskError, match="isn't a Kiro model"):
        await clocked.update(created.id, {"model": "bedrock-claude-opus-5-5"}, user_id="u")
    both = await clocked.update(
        created.id, {"backend": "native", "model": "bedrock-claude-opus-5-5"}, user_id="u"
    )
    assert (both.backend, both.model) == ("native", "bedrock-claude-opus-5-5")
    cleared = await clocked.update(created.id, {"backend": None, "model": None}, user_id="u")
    assert (cleared.backend, cleared.model) == (None, None)


@pytest.mark.parametrize(
    ("change", "status", "message"),
    [
        ({"title": ""}, 400, "title"),
        ({"title": "a\nb"}, 400, "control"),
        ({"prompt": " "}, 400, "prompt"),
        ({"prompt": "x" * (64 * 1024 + 1)}, 413, "64 KiB"),
        ({"workspace": "missing"}, 400, "no workspace named"),
        ({"tier": "huge"}, 400, "tier"),
        ({"model": "no-such-model"}, 400, "catalogue"),
        ({"approve": "yes"}, 400, "approve"),
        ({"approved_at": T0}, 400, "unknown field"),
        ({"session_id": SID}, 400, "unknown field"),
    ],
)
async def test_edit_rejects_bad_fields_and_leaves_the_task(clocked, change, status, message):
    created = await _create(clocked, approve=True)
    with pytest.raises(TaskError, match=message) as caught:
        await clocked.update(created.id, change, user_id="u")
    assert caught.value.status == status
    assert (await clocked.get(created.id)) == created


async def test_edit_unknown_is_404_and_started_is_409(clocked):
    with pytest.raises(TaskError) as missing:
        await clocked.update(42, {"title": "x"}, user_id="u")
    assert missing.value.status == 404

    created = await _create(clocked, approve=True)
    clocked.store.claim(
        created.id, session_id=SID, started_at=T0, expected_updated_at=created.updated_at, now=T0
    )
    for change in ({"title": "x"}, {"approve": True}, {}):
        with pytest.raises(TaskError) as started:
            await clocked.update(created.id, change, user_id="u")
        assert started.value.status == 409
    assert clocked.store.get(created.id).title == "t"


async def test_edit_of_a_task_started_meanwhile_is_409(clocked, monkeypatch):
    created = await _create(clocked, approve=True)
    real_edit = clocked.store.edit

    def start_first(task_id, **kwargs):
        clocked.store.claim(
            task_id, session_id=SID, started_at=T0, expected_updated_at=created.updated_at, now=T0
        )
        return real_edit(task_id, **kwargs)

    monkeypatch.setattr(clocked.store, "edit", start_first)
    with pytest.raises(TaskError) as caught:
        await clocked.update(created.id, {"title": "x"}, user_id="u")
    assert caught.value.status == 409
    assert clocked.store.get(created.id).title == "t"


# ---------------------------------------------------------------------------
# Delete, Run again and counts (D14, D15)
# ---------------------------------------------------------------------------


async def test_delete_removes_the_task_in_any_state(clocked):
    pending = await _create(clocked)
    started = await _create(clocked, approve=True)
    clocked.store.claim(
        started.id, session_id=SID, started_at=T0, expected_updated_at=started.updated_at, now=T0
    )
    await clocked.delete(pending.id)
    await clocked.delete(started.id)
    assert clocked.store.list() == []
    with pytest.raises(TaskError) as missing:
        await clocked.delete(started.id)
    assert missing.value.status == 404


async def test_run_again_creates_an_approved_copy_by_the_operator(clocked):
    source_row = clocked.store.insert(
        title="Fix it",
        prompt="Fix the build",
        workspace="proj",
        backend="kiro",
        tier="deep",
        model="kiro/gpt-5.6-sol",
        created_by="owner-1",
        created_from=SID,
        untrusted=True,
        created_at=T0,
    )
    clocked.store.edit(source_row.id, fields={}, approved_by="a", approve=True, now=T0)
    clocked.store.claim(
        source_row.id, session_id=SID, started_at=T0, expected_updated_at=T0, now=T0
    )
    woken = []
    clocked.on_approved = lambda: woken.append(True)

    copy = await clocked.run_again(source_row.id, user_id="user-2")

    assert copy.id != source_row.id
    assert (copy.title, copy.prompt, copy.workspace) == ("Fix it", "Fix the build", "proj")
    assert (copy.backend, copy.tier, copy.model) == ("kiro", "deep", "kiro/gpt-5.6-sol")
    assert (copy.created_by, copy.created_from, copy.untrusted) == ("user-2", None, True)
    assert (copy.state, copy.approved_by, copy.session_id) == ("queued", "user-2", None)
    assert woken == [True]
    assert clocked.store.get(source_row.id).session_id == SID  # the original is untouched

    with pytest.raises(TaskError) as missing:
        await clocked.run_again(999, user_id="u")
    assert missing.value.status == 404


async def test_counts_pending_and_queued_from_the_table(clocked):
    assert await clocked.counts() == {"pending": 0, "queued": 0}
    await _create(clocked)
    await _create(clocked)
    await _create(clocked, approve=True)
    started = await _create(clocked, approve=True)
    clocked.store.claim(
        started.id, session_id=SID, started_at=T0, expected_updated_at=started.updated_at, now=T0
    )
    assert await clocked.counts() == {"pending": 2, "queued": 1}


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


# ---------------------------------------------------------------------------
# Model checks (D8)
# ---------------------------------------------------------------------------


def _service_with(tmp_path, config: NexusConfig) -> TaskService:
    db = db_path(tmp_path)
    migrate(db)
    return TaskService(db, FakeTracker(), config=lambda: config)


async def _create(service, **fields):
    return await service.create(
        {"title": "t", "prompt": "p", "workspace": "proj", **fields}, user_id="u"
    )


@pytest.mark.parametrize(
    ("fields", "stored"),
    [
        ({"model": "bedrock-claude-opus-5-5"}, "bedrock-claude-opus-5-5"),  # global native
        ({"backend": "native", "model": " bedrock-claude-opus-5-5 "}, "bedrock-claude-opus-5-5"),
        ({"backend": "kiro", "model": "kiro/claude-opus-5.5"}, "kiro/claude-opus-5.5"),
        ({"tier": "deep"}, None),  # a tier is resolved at start
    ],
)
async def test_create_accepts_a_model_the_backend_can_use(service, fields, stored):
    assert (await _create(service, **fields)).model == stored


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"model": "no-such-model"}, "isn't a model in the catalogue"),
        ({"model": "kiro/claude-opus-5.5"}, "isn't a model in the catalogue"),  # native
        ({"backend": "kiro", "model": "bedrock-claude-opus-5-5"}, "isn't a Kiro model"),
        ({"backend": "kiro", "model": "kiro/claude-haiku-9"}, "isn't a Kiro model"),
        ({"backend": "kiro", "model": "kiro/"}, "isn't a Kiro model"),
    ],
)
async def test_create_rejects_a_model_the_backend_cannot_use(service, fields, message):
    with pytest.raises(TaskError, match=message) as caught:
        await _create(service, **fields)
    assert caught.value.status == 400
    assert service.store.list() == []


async def test_a_task_without_a_backend_is_checked_against_global_backend(tmp_path):
    service = _service_with(tmp_path, NexusConfig(global_=GlobalConfig(backend="kiro")))
    assert (await _create(service, model="kiro/gpt-5.6-sol")).model == "kiro/gpt-5.6-sol"
    with pytest.raises(TaskError, match="isn't a Kiro model"):
        await _create(service, model="bedrock-claude-opus-5-5")
    # An explicit backend wins over global.backend.
    assert (await _create(service, backend="native", model="bedrock-claude-opus-5-5")).model


async def test_a_model_cannot_be_checked_without_a_valid_config(tmp_path):
    db = db_path(tmp_path)
    migrate(db)

    def broken():
        raise ConfigError("bad config")

    service = TaskService(db, FakeTracker(), config=broken)
    with pytest.raises(TaskError, match="bad config") as caught:
        await _create(service, model="bedrock-claude-opus-5-5")
    assert caught.value.status == 400
    with pytest.raises(TaskError, match="cannot check the workspace") as caught:
        await _create(service)  # the workspace check needs global.workspace_root
    assert caught.value.status == 400
    assert service.store.list() == []


def test_check_model_is_usable_on_its_own(service):
    service.check_model("kiro/gpt-5.6-luna", "kiro")
    with pytest.raises(TaskError, match="catalogue"):
        service.check_model("kiro/gpt-5.6-luna", None)  # global.backend is native


# ---------------------------------------------------------------------------
# undelivered (D7a)
# ---------------------------------------------------------------------------


def _at(seconds: int) -> str:
    return f"2026-12-01T10:{seconds // 60:02d}:{seconds % 60:02d}+00:00"


@pytest.fixture
def started(tmp_path, session_logs):
    """A service whose clock the test sets, and a task started in SID at ``_at(0)``."""
    db = db_path(tmp_path)
    migrate(db)
    clock = [_at(0)]
    tracker = FakeTracker(record(SID, status="idle"))
    service = TaskService(db, tracker, now=lambda: clock[0])
    created = service.store.insert(
        title="t", prompt="p", workspace="proj", created_at=_at(0), approved_at=_at(0)
    )
    assert service.store.claim(
        created.id, session_id=SID, started_at=_at(0), expected_updated_at=_at(0), now=_at(0)
    )
    return service, tracker, clock, created.id, session_logs


async def test_a_live_session_with_no_prompt_after_120_s_is_undelivered(started, caplog):
    service, _, clock, task_id, _ = started
    clock[0] = _at(120)
    assert (await service.get(task_id)).undelivered is False  # not over 120 s yet

    clock[0] = _at(121)
    with caplog.at_level(logging.WARNING):
        assert (await service.get(task_id)).undelivered is True  # no log at all
        assert (await service.list())[0].undelivered is True
    logged = [r for r in caplog.records if "prompt not delivered" in r.getMessage()]
    assert len(logged) == 1  # logged the first time only
    assert f"T-{task_id}" in logged[0].getMessage()


async def test_a_prompt_in_the_log_is_delivered(started, monkeypatch):
    service, _, clock, task_id, logs = started
    reads = []
    real = tasks_module._has_root_prompt

    def counted(path):
        reads.append(path)
        return real(path)

    monkeypatch.setattr(tasks_module, "_has_root_prompt", counted)
    logs.write(SID, [logs.user("Do it", scope="tu1", index=0)])  # a subagent's only
    clock[0] = _at(300)
    assert (await service.get(task_id)).undelivered is True

    logs.write(SID, [logs.user("p")])
    assert (await service.get(task_id)).undelivered is False
    assert len(reads) == 2
    assert (await service.get(task_id)).undelivered is False
    assert len(reads) == 2  # a log that held the prompt isn't read again


async def test_a_prompt_the_tracker_still_holds_is_not_undelivered(started, monkeypatch):
    service, tracker, clock, task_id, _ = started
    reads = []
    monkeypatch.setattr(tasks_module, "_has_root_prompt", lambda path: reads.append(path))
    tracker.pending.add(SID)  # released, but the agent hasn't been ready yet
    clock[0] = _at(600)
    assert (await service.get(task_id)).undelivered is False
    assert reads == []  # not even the log is read

    tracker.pending.discard(SID)  # sent, yet the log has no prompt
    assert (await service.get(task_id)).undelivered is True


@pytest.mark.parametrize("status", ["stopped", "exited", "failed"])
async def test_an_ended_session_is_never_undelivered(started, status):
    service, tracker, clock, task_id, _ = started
    tracker.records[SID] = record(SID, status=status)
    clock[0] = _at(600)
    view = await service.get(task_id)
    assert (view.state, view.undelivered) == ("ended", False)


async def test_an_unreadable_log_is_not_undelivered(started, monkeypatch, caplog):
    service, _, clock, task_id, _ = started
    clock[0] = _at(600)

    def broken(path):
        raise OSError("permission denied")

    monkeypatch.setattr("archie_orchestrator.tasks._has_root_prompt", broken)
    assert (await service.get(task_id)).undelivered is False
    assert "permission denied" in caplog.text


async def test_an_unstarted_task_is_never_undelivered(service):
    created = await _create(service, approve=True)
    assert created.undelivered is False


# ---------------------------------------------------------------------------
# Last reply (D10) and form field errors
# ---------------------------------------------------------------------------


async def test_with_last_reply_reads_the_last_root_reply_and_trims_it(started):
    service, _, _, task_id, logs = started
    view = await service.get(task_id)
    assert (await service.with_last_reply(view)).last_reply is None  # no log yet
    logs.write(
        SID,
        [
            logs.user("p"),
            logs.assistant("first"),
            logs.assistant("second reply"),
            logs.assistant("   "),
            logs.assistant("a subagent's", scope="tu1", index=0),
        ],
    )
    assert (await service.with_last_reply(view)).last_reply == "second reply"
    assert (await service.with_last_reply(view, limit=6)).last_reply == "secon\u2026"
    assert view.last_reply is None  # the API's views leave it out


async def test_with_last_reply_of_an_unreadable_log_is_none(started, monkeypatch, caplog):
    service, _, _, task_id, _ = started

    def broken(path):
        raise OSError("unreadable")

    monkeypatch.setattr("archie_orchestrator.tasks.read_last_reply", broken)
    with caplog.at_level(logging.WARNING):
        view = await service.with_last_reply(await service.get(task_id))
    assert view.last_reply is None and "last reply" in caplog.text


async def test_with_last_reply_of_an_unstarted_task_reads_nothing(service):
    created = await service.create({"title": "t", "prompt": "p", "workspace": "proj"}, user_id="u")
    assert await service.with_last_reply(created) is created


def test_field_errors_names_each_bad_field():
    from archie_orchestrator.tasks import field_errors

    errors = field_errors({"title": "", "prompt": "ok", "tier": "huge", "model": "x" * 201})
    assert [error.field for error in errors] == ["title", "tier", "model"]
    assert field_errors({"title": "t", "prompt": "p", "workspace": "w"}) == []
