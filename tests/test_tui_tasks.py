"""TUI tasks (plan 270101 M6): status-bar counts, the ctrl+t list, opening and approving."""

from __future__ import annotations

import httpx
import msgspec
import pytest
from archie_cli.tui import app as tui_app
from archie_cli.tui.client import (
    HttpOrchestrator,
    NotLoggedInError,
    OrchestratorError,
    RequestRefused,
    TaskCounts,
)
from archie_cli.tui.status import StatusBar, task_counts_text
from archie_cli.tui.tasks import TaskDialog, TaskListDialog, task_row
from textual.widgets import Button, OptionList, Static

from tests.tui_fakes import (
    FakeOrchestrator,
    attached,
    make_app,
    make_record,
    make_task,
    settle,
)

SIZE = (170, 45)


def _client(*tasks, counts: TaskCounts | None = None) -> FakeOrchestrator:
    client = FakeOrchestrator(sessions=[make_record("s1")])
    client.task_list = list(tasks)
    client.counts = counts or TaskCounts()
    return client


def _plain(widget: Static) -> str:
    return str(widget.render())


def _notices(app) -> list[tuple[str, str]]:
    return [(n.title, n.text) for n in app.sidebar.notices.notices]


def _mock_httpx(monkeypatch, handler) -> None:
    import archie_cli.tui.client as client_module

    real = httpx.AsyncClient
    monkeypatch.setattr(
        client_module.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )


async def _open_list(app, pilot) -> TaskListDialog:
    await pilot.press("ctrl+t")
    await settle(pilot, lambda: isinstance(app.screen, TaskListDialog))
    return app.screen


async def _choose(app, pilot, index: int) -> None:
    dialog = await _open_list(app, pilot)
    options = dialog.query_one(OptionList)
    options.highlighted = index
    await pilot.press("enter")


# --- Status bar -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pending", "queued", "text"),
    [
        (0, 0, ""),
        (2, 0, "Tasks: 2 pending"),
        (0, 3, "Tasks: 3 queued"),
        (2, 1, "Tasks: 2 pending · 1 queued"),
    ],
)
def test_counts_text_leaves_out_zero_counts(pending, queued, text):
    assert task_counts_text(pending, queued).plain == text


def test_status_bar_shows_counts_before_the_cost_and_drops_them_when_narrow():
    bar = StatusBar()
    bar.model_name = "claude-opus"
    bar.git_branch = "main"
    assert "Tasks" not in bar.fit(200).plain  # both zero: hidden
    bar.task_pending = 2
    bar.task_queued = 1
    wide = bar.fit(200).plain
    assert "Tasks: 2 pending · 1 queued │ $0.0000" in wide
    narrow = bar.fit(50).plain
    assert "Tasks" not in narrow
    assert "$0.0000" in narrow
    assert "Ctx:" in narrow  # the context outlasts the task counts


async def test_app_reads_counts_on_mount_and_shows_them_in_the_status_bar():
    client = _client(counts=TaskCounts(pending=2, queued=1))
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: pane.status.task_pending == 2)
        assert pane.status.task_queued == 1
        assert "Tasks: 2 pending · 1 queued" in pane.status.fit(170).plain


async def test_app_polls_counts_on_its_interval(monkeypatch):
    monkeypatch.setattr(tui_app, "TASK_COUNTS_INTERVAL", 0.05)
    client = _client()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        assert pane.status.task_pending == 0
        client.counts = TaskCounts(pending=4)
        await settle(pilot, lambda: pane.status.task_pending == 4, tries=200)
        assert client.counts_reads >= 2


async def test_failed_counts_read_hides_the_counts_and_keeps_the_app():
    client = _client(counts=TaskCounts(pending=1))
    client.counts_error = OrchestratorError("counting tasks failed: 404", 404)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: client.counts_reads >= 1)
        await pilot.pause()
        assert pane.status.task_pending == 0
        assert app.return_code is None
        assert _notices(app) == []


async def test_refused_login_on_the_counts_read_exits_the_app():
    client = _client()
    client.counts_error = NotLoggedInError("Not logged in", 401)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot, lambda: app.return_code is not None)
    assert app.not_logged_in is client.counts_error


# --- List -----------------------------------------------------------------------------


def test_row_shows_the_id_title_and_state():
    row = task_row(make_task(12, title="Fix the [red]build[/]", state="queued")).plain
    assert row.startswith("T-12")
    assert "Fix the [red]build[/]" in row  # plain text, not markup
    assert row.endswith("queued")
    undelivered = make_task(3, state="idle", session_id="s9", undelivered=True)
    assert "prompt not delivered" in task_row(undelivered).plain


async def test_ctrl_t_lists_every_task_in_the_given_order():
    client = _client(
        make_task(3, title="Third", state="pending"),
        make_task(2, title="Second", state="working", session_id="s1"),
        make_task(1, title="First", state="ended", session_id="old"),
    )
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        dialog = await _open_list(app, pilot)
        options = dialog.query_one(OptionList)
        rows = [str(options.get_option_at_index(i).prompt) for i in range(3)]
        assert [r.split()[0] for r in rows] == ["T-3", "T-2", "T-1"]
        assert "Third" in rows[0] and "pending" in rows[0]
        assert "working" in rows[1]
        assert "ended" in rows[2]
        await pilot.press("escape")
        await settle(pilot, lambda: not isinstance(app.screen, TaskListDialog))


async def test_empty_list_says_there_are_no_tasks():
    app = make_app(_client())
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        dialog = await _open_list(app, pilot)
        assert "No tasks yet." in _plain(dialog.query_one(".dialog-body", Static))


@pytest.mark.parametrize(
    ("error", "title"),
    [
        (OrchestratorError("listing tasks failed: 404", 404), "No tasks"),
        (OrchestratorError("connection refused"), "Could not list tasks"),
    ],
)
async def test_list_errors_show_a_notice(error, title):
    client = _client()
    client.tasks_error = error
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await pilot.press("ctrl+t")
        await settle(pilot, lambda: _notices(app))
        assert _notices(app)[0][0] == title
        assert not isinstance(app.screen, TaskListDialog)


async def test_refused_login_on_the_list_exits_the_app():
    client = _client()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        client.tasks_error = NotLoggedInError("Not logged in", 401)
        await pilot.press("ctrl+t")
        await settle(pilot, lambda: app.return_code is not None)
    assert app.not_logged_in is client.tasks_error


# --- Open -----------------------------------------------------------------------------


async def test_choosing_a_started_task_shows_its_live_session():
    client = FakeOrchestrator(
        sessions=[
            make_record("s1", started_at="2026-11-12T10:00:00+00:00"),
            make_record("s2", status="working", started_at="2026-11-12T09:00:00+00:00"),
        ]
    )
    client.task_list = [make_task(7, state="working", session_id="s2")]
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await attached(app, pilot, "s2")
        assert app.current == "s2"
        assert not isinstance(app.screen, TaskListDialog | TaskDialog)


async def test_a_started_session_the_feed_lacks_is_fetched_then_shown():
    client = _client(make_task(7, state="starting", session_id="s5"))
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        client.records["s5"] = make_record("s5", status="idle")  # not yet published
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: app.current == "s5")
        assert "s5" in client.fetched


async def test_a_task_whose_session_has_ended_shows_its_facts():
    client = _client(
        make_task(
            4,
            state="ended",
            session_id="gone",
            started_at="2026-11-12T09:30:00+00:00",
            approved_at="2026-11-12T09:10:00+00:00",
            approved_by="u1",
            session_status="stopped",
        )
    )
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: isinstance(app.screen, TaskDialog))
        dialog = app.screen
        facts = _plain(dialog.query_one("#task-facts", Static))
        assert "gone" in facts and "2026-11-12T09:30:00+00:00" in facts and "stopped" in facts
        assert "ended" in _plain(dialog.query_one("#task-state", Static))
        assert not dialog.query("#approve")
        assert app.current == "s1"


async def test_a_pending_task_shows_its_prompt_settings_and_warning():
    prompt = "Line one [bold]not markup[/]\nLine two"
    client = _client(
        make_task(
            9,
            state="pending",
            prompt=prompt,
            workspace="proj",
            backend="kiro",
            tier="deep",
            created_by="u2",
            created_from="s1",
            untrusted=True,
            last_error="no memory",
        )
    )
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: isinstance(app.screen, TaskDialog))
        dialog = app.screen
        assert _plain(dialog.query_one("#task-prompt", Static)) == prompt
        facts = _plain(dialog.query_one("#task-facts", Static))
        for value in ("proj", "kiro", "deep tier", "u2", "s1"):
            assert value in facts
        warnings = _plain(dialog.query_one("#task-warnings", Static))
        assert "injected instructions" in warnings
        assert "failed to start: no memory" in warnings
        assert dialog.query_one("#approve", Button)


async def test_a_queued_task_has_no_approve_button():
    client = _client(make_task(5, state="queued", approved_at="2026-11-12T09:10:00+00:00"))
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: isinstance(app.screen, TaskDialog))
        assert not app.screen.query("#approve")
        assert not app.screen.query("#task-warnings")


async def test_approve_calls_the_api_then_refreshes_the_list_and_counts():
    client = _client(make_task(9, state="pending"), counts=TaskCounts(pending=1))
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: pane.status.task_pending == 1)
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: isinstance(app.screen, TaskDialog))
        await pilot.click("#approve")
        await settle(pilot, lambda: isinstance(app.screen, TaskListDialog))
        assert client.approved == [9]
        row = str(app.screen.query_one(OptionList).get_option_at_index(0).prompt)
        assert row.endswith("queued")
        await settle(pilot, lambda: pane.status.task_queued == 1)
        assert pane.status.task_pending == 0
        assert ("T-9 approved", "Its session starts when capacity allows.") in _notices(app)


async def test_close_returns_to_the_list_without_approving():
    client = _client(make_task(9, state="pending"))
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: isinstance(app.screen, TaskDialog))
        await pilot.click("#close")
        await settle(pilot, lambda: isinstance(app.screen, TaskListDialog))
        assert client.approved == []


async def test_a_refused_approval_shows_the_server_message():
    client = _client(make_task(9, state="pending"))
    client.approve_error = RequestRefused("the task has started", 409)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: isinstance(app.screen, TaskDialog))
        await pilot.click("#approve")
        await settle(pilot, lambda: _notices(app))
        assert ("T-9 not approved", "the task has started") in _notices(app)


async def test_a_refused_login_on_approve_exits_the_app():
    client = _client(make_task(9, state="pending"))
    client.approve_error = NotLoggedInError("Not logged in", 401)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: isinstance(app.screen, TaskDialog))
        await pilot.click("#approve")
        await settle(pilot, lambda: app.return_code is not None)
    assert app.not_logged_in is client.approve_error


async def test_a_task_deleted_since_listing_shows_a_notice():
    client = _client(make_task(9, state="pending"))
    client.task_error = RequestRefused("No task T-9", 404)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 0)
        await settle(pilot, lambda: _notices(app))
        assert ("Could not open T-9", "No task T-9") in _notices(app)
        await settle(pilot, lambda: isinstance(app.screen, TaskListDialog))


# --- HTTP client ----------------------------------------------------------------------


def _task_json(task_id: int, **fields) -> dict:
    return msgspec.to_builtins(make_task(task_id, **fields))


async def test_http_task_methods_use_the_operator_routes(monkeypatch):
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path == "/api/tasks":
            return httpx.Response(200, json={"tasks": [_task_json(2), _task_json(1)]})
        if path == "/api/tasks/counts":
            return httpx.Response(200, json={"pending": 2, "queued": 1})
        if path == "/api/tasks/2":
            return httpx.Response(200, json={"task": _task_json(2)})
        if path == "/api/tasks/2/approve":
            return httpx.Response(200, json={"task": _task_json(2, state="queued")})
        return httpx.Response(404, json={"error": "no such route"})

    _mock_httpx(monkeypatch, handler)
    client = HttpOrchestrator("http://orch:7600")
    assert [t.id for t in await client.tasks()] == [2, 1]
    assert await client.task_counts() == TaskCounts(pending=2, queued=1)
    assert (await client.task(2)).state == "pending"
    assert (await client.approve_task(2)).state == "queued"
    assert seen == [
        ("GET", "/api/tasks"),
        ("GET", "/api/tasks/counts"),
        ("GET", "/api/tasks/2"),
        ("POST", "/api/tasks/2/approve"),
    ]


async def test_http_task_errors(monkeypatch):
    replies = iter(
        [
            httpx.Response(409, json={"error": "the task has started"}),
            httpx.Response(500, json={"error": "the task store can't be used"}),
            httpx.Response(200, json={"tasks": [{"id": 1}]}),
            httpx.Response(401),
        ]
    )
    monkeypatch.setattr("archie_cli.login.delete_token", lambda base_url: None)
    _mock_httpx(monkeypatch, lambda request: next(replies))
    client = HttpOrchestrator("http://orch:7600")
    with pytest.raises(RequestRefused, match="the task has started") as refused:
        await client.approve_task(3)
    assert refused.value.status_code == 409
    with pytest.raises(OrchestratorError, match="can't be used") as failed:
        await client.tasks()
    assert failed.value.status_code == 500
    with pytest.raises(OrchestratorError, match="unexpected task reply"):
        await client.tasks()
    with pytest.raises(NotLoggedInError):
        await client.task_counts()


async def test_http_transport_error_is_an_orchestrator_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    _mock_httpx(monkeypatch, handler)
    with pytest.raises(OrchestratorError, match="refused") as error:
        await HttpOrchestrator("http://orch:7600").task_counts()
    assert error.value.status_code is None
