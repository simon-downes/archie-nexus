"""The TUI's task views: the status bar's counts, the ctrl+t list and a task's session or
Brief (plan 130)."""

from __future__ import annotations

import httpx
import msgspec
import pytest
from archie_cli.tui import app as app_module
from archie_cli.tui import theme
from archie_cli.tui.client import HttpOrchestrator, OrchestratorError, TaskDetail
from archie_cli.tui.status import StatusBar, task_counts_text
from archie_cli.tui.tasks import TaskBriefDialog, TaskListDialog
from archie_shared.tasks import TaskBoard, TaskRecord

from tests.tui_fakes import FakeOrchestrator, attached, make_app, make_record, settle

SIZE = (150, 40)


def make_task(task_id: int, status: str = "pending", **fields) -> TaskRecord:
    """A task record titled ``Task <id>``."""
    return TaskRecord(
        id=task_id, title=fields.pop("title", f"Task {task_id}"), status=status, **fields
    )


class TaskOrchestrator(FakeOrchestrator):
    """A fake orchestrator that also serves the task board and tasks.

    Attributes:
        board: What ``task_board`` returns.
        board_error: Raised by ``task_board`` when set (an older orchestrator: a 404).
        details: Task id → what ``task`` returns; an unknown id answers 404.
        board_reads: How many times ``task_board`` was called.
        task_error: Raised by ``task`` when set.
    """

    def __init__(self, board: TaskBoard | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.board = board or TaskBoard()
        self.board_error: Exception | None = None
        self.details: dict[int, TaskDetail] = {}
        self.board_reads = 0
        self.task_error: Exception | None = None

    async def task_board(self) -> TaskBoard:
        self.board_reads += 1
        if self.board_error is not None:
            raise self.board_error
        return self.board

    async def task(self, task_id: int) -> TaskDetail:
        if self.task_error is not None:
            raise self.task_error
        detail = self.details.get(task_id)
        if detail is None:
            raise OrchestratorError("task not found", 404)
        return detail


def _board() -> TaskBoard:
    """One task in each list, two pending in start order."""
    return TaskBoard(
        blocked=[make_task(3, "blocked", status_reason="needs the API key")],
        in_progress=[make_task(2, "in_progress")],
        pending=[make_task(4, after_id=2, brief="# Plan\n\nDo the **thing**."), make_task(5)],
        recent=[make_task(1, "done")],
    )


def _counts(app) -> dict[str, int]:
    return dict(app.pane.status.task_counts)


def _options(dialog: TaskListDialog) -> list[str]:
    options = dialog.options
    return [options.get_option_at_index(i).prompt.plain for i in range(options.option_count)]


async def _open_list(app, pilot) -> TaskListDialog:
    await pilot.press("ctrl+t")
    await settle(pilot, lambda: isinstance(app.screen, TaskListDialog))
    return app.screen


# --- The status bar's counts ----------------------------------------------------------


def _dot_styles(text) -> dict[str, str]:
    """Each dot's colour, keyed by the count after it."""
    plain = text.plain
    return {
        plain[span.end + 1 :].split()[0]: str(span.style) for span in text.spans if span.end > 0
    }


def test_counts_are_a_coloured_dot_and_a_count_per_state():
    text = task_counts_text({"blocked": 2, "in_progress": 1, "pending": 7})
    assert text.plain == "● 2  ● 1  ● 7"
    assert _dot_styles(text) == {"2": theme.ERROR, "1": theme.SUCCESS, "7": theme.MUTED}


def test_zero_counts_are_left_out():
    text = task_counts_text({"blocked": 0, "in_progress": 3})
    assert text.plain == "● 3"
    assert _dot_styles(text) == {"3": theme.SUCCESS}
    assert task_counts_text({}).plain == ""
    assert task_counts_text({"blocked": 0, "pending": 0}).plain == ""


def test_the_status_bar_shows_the_counts_before_the_cost_and_drops_them_when_narrow():
    bar = StatusBar()
    assert "●" not in bar.fit(200).plain
    bar.task_counts = {"blocked": 1, "pending": 2}
    line = bar.fit(200).plain
    assert "● 1  ● 2 │ $0.0000" in line
    narrow = bar.fit(14).plain
    assert "●" not in narrow and "$0.0000" in narrow


async def test_the_bar_shows_the_boards_counts_and_leaves_zero_counts_out():
    client = TaskOrchestrator(_board(), sessions=[make_record("s1")])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: bool(_counts(app)))
        assert _counts(app) == {"blocked": 1, "in_progress": 1, "pending": 2}
        assert "● 1  ● 1  ● 2" in pane.status.fit(200).plain

        client.board = TaskBoard(pending=[make_task(9)], recent=[make_task(1, "done")])
        app.refresh_tasks()
        await settle(pilot, lambda: _counts(app) == {"pending": 1})
        assert "● 1" in pane.status.fit(200).plain


async def test_the_bar_shows_nothing_when_every_count_is_zero():
    client = TaskOrchestrator(
        TaskBoard(recent=[make_task(1, "done")]), sessions=[make_record("s1")]
    )
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: client.board_reads > 0)
        await pilot.pause()
        assert _counts(app) == {}
        assert "●" not in pane.status.fit(200).plain


async def test_an_orchestrator_without_tasks_does_not_break_the_window():
    client = TaskOrchestrator(_board(), sessions=[make_record("s1")])
    client.board_error = OrchestratorError("reading the task board failed: 404", 404)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: client.board_reads > 0)
        await pilot.pause()
        assert _counts(app) == {}
        assert "●" not in pane.status.fit(200).plain
        assert app.return_code is None

        # The list says so in a notice instead of opening.
        await pilot.press("ctrl+t")
        await settle(pilot, lambda: client.board_reads > 1)
        await pilot.pause()
        assert not isinstance(app.screen, TaskListDialog)


async def test_a_board_that_becomes_unreadable_clears_the_counts():
    client = TaskOrchestrator(_board(), sessions=[make_record("s1")])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await settle(pilot, lambda: bool(_counts(app)))
        client.board_error = OrchestratorError("Task store unavailable", 500)
        app.refresh_tasks()
        await settle(pilot, lambda: _counts(app) == {})


async def test_the_board_is_read_on_a_timer(monkeypatch):
    monkeypatch.setattr(app_module, "TASK_POLL_INTERVAL", 0.05)
    client = TaskOrchestrator(TaskBoard(), sessions=[make_record("s1")])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        assert _counts(app) == {}
        client.board = TaskBoard(blocked=[make_task(3, "blocked")])
        await settle(pilot, lambda: _counts(app) == {"blocked": 1})


async def test_a_task_session_in_the_feed_reads_the_board_at_once():
    client = TaskOrchestrator(TaskBoard(), sessions=[make_record("s1")])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await settle(pilot, lambda: client.board_reads > 0)
        client.board = TaskBoard(in_progress=[make_task(2, "in_progress")])
        reads = client.board_reads
        client.publish(make_record("ws-t2", task_id=2, status="working"))
        await settle(pilot, lambda: _counts(app) == {"in_progress": 1})
        assert client.board_reads > reads

        # A record of an ordinary session does not.
        reads = client.board_reads
        client.publish(make_record("s1", status="working"))
        await pilot.pause()
        assert client.board_reads == reads


# --- The task list ----------------------------------------------------------------------


async def test_ctrl_t_lists_blocked_then_in_progress_then_pending_then_recent():
    client = TaskOrchestrator(_board(), sessions=[make_record("s1")])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")  # the input has focus: the binding still works
        dialog = await _open_list(app, pilot)
        assert [option.id for option in dialog.options.options] == ["3", "2", "4", "5", "1"]
        rows = _options(dialog)
        assert rows[0].startswith("T-3") and "Task 3" in rows[0]
        assert rows[0].endswith("blocked · needs the API key")
        assert rows[1].endswith("in progress")
        assert rows[2].endswith("pending · after T-2")
        assert rows[3].endswith("pending") and "after" not in rows[3]
        assert rows[4].endswith("done")
        assert dialog.options.has_focus
        assert dialog.options.highlighted == 0

        await pilot.press("escape")
        await settle(pilot, lambda: not isinstance(app.screen, TaskListDialog))


async def test_the_list_is_keyboard_navigable():
    client = TaskOrchestrator(_board(), sessions=[make_record("s1")])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        dialog = await _open_list(app, pilot)
        await pilot.press("down", "down")
        assert dialog.options.highlighted == 2
        await pilot.press("up")
        assert dialog.options.highlighted == 1


async def test_the_list_says_when_there_are_no_tasks():
    client = TaskOrchestrator(TaskBoard(), sessions=[make_record("s1")])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        dialog = await _open_list(app, pilot)
        assert dialog.tasks == []
        await pilot.press("escape")
        await settle(pilot, lambda: not isinstance(app.screen, TaskListDialog))


# --- Opening a task -----------------------------------------------------------------------


async def test_a_task_with_sessions_opens_its_newest_one_read_only():
    board = _board()
    client = TaskOrchestrator(board, sessions=[make_record("s1"), make_record("ws-t2b", task_id=2)])
    client.details[2] = TaskDetail(board.in_progress[0], ["ws-t2b", "ws-t2a"])  # newest first
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _open_list(app, pilot)
        await pilot.press("down", "enter")  # T-2
        pane = await attached(app, pilot, "ws-t2b")
        assert app.current == "ws-t2b"
        assert not isinstance(app.screen, TaskListDialog)
        assert client.fetched == []  # the feed already had its record
        # Read-only: the input is off, whatever the turn state, and nothing is sent.
        assert pane.input.disabled
        await pilot.press("x", "enter")
        assert client.stream_for("ws-t2b").sent == []


async def test_an_ended_task_session_the_feed_lacks_is_fetched_and_shown_read_only():
    board = _board()
    ended = make_record("ws-t1", task_id=1, status="stopped", ended_at="2026-11-12T12:00:00+00:00")
    client = TaskOrchestrator(board, sessions=[make_record("s1"), ended])
    client.details[1] = TaskDetail(board.recent[0], ["ws-t1"])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        assert "ws-t1" not in app.records  # ended sessions are not in the feed's snapshot
        await _open_list(app, pilot)
        await pilot.press("end", "enter")  # T-1, the last row
        pane = await attached(app, pilot, "ws-t1")
        assert client.fetched == ["ws-t1"]
        assert app.current == "ws-t1"
        assert pane.input.disabled


async def test_a_task_session_is_read_only_even_while_it_works():
    board = _board()
    client = TaskOrchestrator(board, sessions=[make_record("ws-t2", task_id=2, status="idle")])
    client.details[2] = TaskDetail(board.in_progress[0], ["ws-t2"])
    app = make_app(client, focus="ws-t2")
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "ws-t2")
        assert pane.input.disabled  # opened any way at all, a task session takes no input


async def test_a_task_without_a_session_shows_its_brief():
    board = _board()
    client = TaskOrchestrator(board, sessions=[make_record("s1")])
    client.details[4] = TaskDetail(board.pending[0], [])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _open_list(app, pilot)
        await pilot.press("down", "down", "enter")  # T-4
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        dialog = app.screen
        assert dialog.record.id == 4
        assert dialog.markdown.source == "# Plan\n\nDo the **thing**."
        assert app.current == "s1"  # no session opened

        await pilot.press("escape")
        await settle(pilot, lambda: not isinstance(app.screen, TaskBriefDialog))


async def test_an_empty_brief_says_so():
    board = _board()
    client = TaskOrchestrator(board, sessions=[make_record("s1")])
    client.details[5] = TaskDetail(board.pending[1], [])
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _open_list(app, pilot)
        await pilot.press("down", "down", "down", "enter")  # T-5
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        await settle(pilot, lambda: app.screen.markdown.source == "*No Brief.*")


@pytest.mark.parametrize("status_code", [404, 500])
async def test_a_task_that_cannot_be_read_leaves_the_window_as_it_was(status_code):
    client = TaskOrchestrator(_board(), sessions=[make_record("s1")])
    client.task_error = OrchestratorError("reading the task failed", status_code)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _open_list(app, pilot)
        await pilot.press("enter")
        await settle(pilot, lambda: not isinstance(app.screen, TaskListDialog))
        await pilot.pause()
        assert app.current == "s1"
        assert app.return_code is None


async def test_ctrl_t_is_listed_in_the_keys_dialog():
    from archie_cli.tui.dialogs import KEYS

    assert any(keys == "ctrl+t" for _section, rows in KEYS for keys, _what in rows)


# --- The HTTP client ----------------------------------------------------------------------


def _http_client(handler) -> HttpOrchestrator:
    """An ``HttpOrchestrator`` whose requests go to ``handler`` instead of the network."""

    class Client(HttpOrchestrator):
        def _client(self, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    return Client("http://orchestrator")


async def test_the_http_client_reads_the_board_and_a_task():
    seen: list[str] = []
    board = _board()

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/api/tasks/board":
            return httpx.Response(200, content=msgspec.json.encode(board))
        detail = TaskDetail(board.pending[0], ["ws-t4b", "ws-t4a"])
        return httpx.Response(200, content=msgspec.json.encode(detail))

    client = _http_client(handler)
    assert await client.task_board() == board
    detail = await client.task(4)
    assert detail.task.id == 4 and detail.sessions == ["ws-t4b", "ws-t4a"]
    assert seen == ["/api/tasks/board", "/api/tasks/4"]


async def test_the_http_client_raises_for_an_orchestrator_without_tasks():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "Not found"})

    with pytest.raises(OrchestratorError) as raised:
        await _http_client(handler).task_board()
    assert raised.value.status_code == 404
