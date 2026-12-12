"""The TUI's task views: the status bar's counts, the ctrl+t list, and opening, starting and
resuming a task (plan 131 M8)."""

from __future__ import annotations

import httpx
import msgspec
import pytest
from archie_cli.tui import app as app_module
from archie_cli.tui import theme
from archie_cli.tui.client import HttpOrchestrator, OrchestratorError, RequestRefused
from archie_cli.tui.dialogs import KEYS
from archie_cli.tui.status import StatusBar, task_counts_text
from archie_cli.tui.tasks import (
    COUNTED_STATUSES,
    TaskBriefDialog,
    TaskListDialog,
    count_tasks,
)
from archie_shared.tasks import TaskRecord, TaskSummary, summarize
from textual.widgets import Button

from tests.tui_fakes import FakeOrchestrator, attached, make_app, make_record, settle

SIZE = (150, 40)
AT = "2026-12-11T10:00:00+00:00"


def make_task(task_id: int, status: str = "pending", **fields) -> TaskRecord:
    """A task record titled ``Task <id>`` with a Brief."""
    fields.setdefault("brief", f"# Brief {task_id}\n\nDo the **thing**.")
    return TaskRecord(
        id=task_id,
        title=fields.pop("title", f"Task {task_id}"),
        status=status,
        skill="build",
        request="do it",
        created_at=AT,
        updated_at=AT,
        **fields,
    )


def tasks_orchestrator(*records: TaskRecord, sessions=None) -> FakeOrchestrator:
    """A fake orchestrator serving these tasks, newest (highest id) first."""
    client = FakeOrchestrator(sessions=sessions or [make_record("s1")])
    ordered = sorted(records, key=lambda record: record.id, reverse=True)
    client.task_records = {record.id: record for record in ordered}
    client.task_summaries = [summarize(record) for record in ordered]
    return client


def _tasks() -> list[TaskRecord]:
    """One task per kind, T-6 down to T-1 in list order."""
    return [
        make_task(1, "done", session_id="ws-t1", result="The **result**."),
        make_task(2, "pending"),
        make_task(3, "ready"),
        make_task(4, "in_progress", session_id="ws-t4"),
        make_task(5, "in_progress", session_id="ws-gone", stalled=True),
        make_task(6, "done", session_id="ws-t6", result="Finished."),
    ]


def _client() -> FakeOrchestrator:
    """Tasks of every kind; T-4's session and T-1's are live in the feed."""
    return tasks_orchestrator(
        *_tasks(),
        sessions=[make_record("s1"), make_record("ws-t4"), make_record("ws-t1")],
    )


def _counts(app) -> dict[str, int]:
    return dict(app.pane.status.task_counts)


def _rows(dialog: TaskListDialog) -> list[str]:
    options = dialog.options
    return [options.get_option_at_index(i).prompt.plain for i in range(options.option_count)]


def _notices(app) -> list[tuple[str, str, str]]:
    return [(n.title, n.text, n.severity) for n in app.sidebar.notices.notices]


async def _open_list(app, pilot) -> TaskListDialog:
    await pilot.press("ctrl+t")
    await settle(pilot, lambda: isinstance(app.screen, TaskListDialog))
    return app.screen


async def _choose(app, pilot, task_id: int) -> None:
    """Open the list and choose a task of ``_tasks`` (T-6 is the first row)."""
    await _open_list(app, pilot)
    await pilot.press(*(["down"] * (6 - task_id)), "enter")
    await settle(pilot, lambda: not isinstance(app.screen, TaskListDialog))


async def _press(app, pilot, button: str) -> None:
    app.screen.query_one(f"#{button}", Button).press()
    await settle(pilot, lambda: not isinstance(app.screen, TaskBriefDialog))


# --- The status bar's counts ----------------------------------------------------------


def _dot_styles(text) -> dict[str, str]:
    """Each dot's colour, keyed by the count after it."""
    plain = text.plain
    return {
        plain[span.end + 1 :].split()[0]: str(span.style) for span in text.spans if span.end > 0
    }


def test_counts_are_a_coloured_dot_and_a_count_per_state():
    text = task_counts_text({"pending": 7, "ready": 2, "in_progress": 1, "stalled": 3})
    assert text.plain == "● 7  ● 2  ● 1  ● 3"
    assert _dot_styles(text) == {
        "7": theme.MUTED,
        "2": theme.PRIMARY,
        "1": theme.SUCCESS,
        "3": theme.ERROR,
    }


def test_zero_counts_are_left_out():
    text = task_counts_text({"pending": 0, "stalled": 3})
    assert text.plain == "● 3"
    assert _dot_styles(text) == {"3": theme.ERROR}
    assert task_counts_text({}).plain == ""
    assert task_counts_text({"ready": 0, "in_progress": 0}).plain == ""


def test_a_stalled_task_counts_as_stalled_and_not_as_in_progress():
    summaries = [summarize(record) for record in _tasks()]
    assert count_tasks(summaries) == {"pending": 1, "ready": 1, "in_progress": 1, "stalled": 1}


def test_the_status_bar_shows_the_counts_before_the_cost_and_drops_them_when_narrow():
    bar = StatusBar()
    assert "●" not in bar.fit(200).plain
    bar.task_counts = {"pending": 1, "stalled": 2}
    assert "● 1  ● 2 │ $0.0000" in bar.fit(200).plain
    narrow = bar.fit(14).plain
    assert "●" not in narrow and "$0.0000" in narrow


async def test_the_bar_shows_one_read_of_the_open_tasks_with_stalled_apart():
    client = _client()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: bool(_counts(app)))
        assert _counts(app) == {"pending": 1, "ready": 1, "in_progress": 1, "stalled": 1}
        assert "● 1  ● 1  ● 1  ● 1" in pane.status.fit(200).plain
        # One request, for the open statuses only: done tasks aren't counted.
        assert client.task_reads[0][0] == COUNTED_STATUSES
        assert {read[0] for read in client.task_reads} == {COUNTED_STATUSES}


async def test_the_bar_shows_nothing_when_there_are_no_open_tasks():
    client = tasks_orchestrator(make_task(1, "done"))
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: bool(client.task_reads))
        await pilot.pause()
        assert _counts(app) == {}
        assert "●" not in pane.status.fit(200).plain


async def test_an_orchestrator_without_tasks_shows_no_counts_and_no_error():
    client = _client()
    client.tasks_error = OrchestratorError("listing tasks failed: 404", 404)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        pane = await attached(app, pilot, "s1")
        await settle(pilot, lambda: bool(client.task_reads))
        await pilot.pause()
        assert _counts(app) == {}
        assert "●" not in pane.status.fit(200).plain
        assert _notices(app) == []
        assert app.return_code is None

        # The list says so in a notice instead of opening.
        await pilot.press("ctrl+t")
        await settle(pilot, lambda: bool(_notices(app)))
        assert _notices(app)[0][0] == "No tasks"
        assert not isinstance(app.screen, TaskListDialog)


async def test_counts_clear_when_the_orchestrator_stops_answering():
    client = _client()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await settle(pilot, lambda: bool(_counts(app)))
        client.tasks_error = OrchestratorError("task store unavailable", 500)
        app.refresh_tasks()
        await settle(pilot, lambda: _counts(app) == {})
        assert _notices(app) == []


async def test_the_counts_are_read_on_a_timer(monkeypatch):
    monkeypatch.setattr(app_module, "TASK_POLL_INTERVAL", 0.05)
    client = tasks_orchestrator()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        assert _counts(app) == {}
        record = make_task(7, "ready")
        client.task_summaries = [summarize(record)]
        await settle(pilot, lambda: _counts(app) == {"ready": 1})


async def test_a_session_starting_or_ending_reads_the_counts_at_once():
    client = tasks_orchestrator()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await settle(pilot, lambda: bool(client.task_reads))
        client.task_summaries = [summarize(make_task(7, "in_progress", session_id="ws-t7"))]
        reads = len(client.task_reads)
        client.publish(make_record("ws-t7", status="starting"))
        await settle(pilot, lambda: _counts(app) == {"in_progress": 1})
        assert len(client.task_reads) > reads

        # A change of an ordinary session's status does not.
        reads = len(client.task_reads)
        client.publish(make_record("s1", status="working"))
        await pilot.pause()
        assert len(client.task_reads) == reads

        # Its end does.
        client.task_summaries = [summarize(make_task(7, "in_progress", stalled=True))]
        client.publish(make_record("ws-t7", status="stopped"))
        await settle(pilot, lambda: _counts(app) == {"stalled": 1})


# --- The task list --------------------------------------------------------------------


async def test_ctrl_t_lists_every_task_newest_first_with_stalled_shown():
    app = make_app(_client())
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")  # the input has focus: the binding still works
        dialog = await _open_list(app, pilot)
        assert [option.id for option in dialog.options.options] == ["6", "5", "4", "3", "2", "1"]
        rows = _rows(dialog)
        assert rows[0].startswith("T-6") and "Task 6" in rows[0] and rows[0].endswith("done")
        assert rows[1].startswith("T-5") and rows[1].endswith("stalled")
        assert rows[2].endswith("in progress")
        assert rows[3].endswith("ready")
        assert rows[4].endswith("pending")
        assert dialog.options.has_focus
        assert dialog.options.highlighted == 0

        await pilot.press("escape")
        await settle(pilot, lambda: not isinstance(app.screen, TaskListDialog))


async def test_the_list_says_when_there_are_no_tasks():
    app = make_app(tasks_orchestrator())
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        dialog = await _open_list(app, pilot)
        assert dialog.entries == []
        await pilot.press("escape")
        await settle(pilot, lambda: not isinstance(app.screen, TaskListDialog))


async def test_ctrl_t_is_in_the_key_help_and_the_palette():
    from archie_cli.tui.commands import session_commands

    assert any(keys == "ctrl+t" for _section, rows in KEYS for keys, _what in rows)
    app = make_app(_client())
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        assert "Tasks…" in [command.name for command in session_commands(app)]


# --- Opening a task -------------------------------------------------------------------


async def test_a_task_with_a_live_session_opens_that_session():
    client = _client()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 4)
        await attached(app, pilot, "ws-t4")
        assert app.current == "ws-t4"
        assert not isinstance(app.screen, TaskBriefDialog)
        assert client.started == [] and client.resumed == []


async def test_a_pending_task_shows_its_brief_and_start_calls_the_client():
    client = _client()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 2)
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        dialog = app.screen
        assert dialog.record.id == 2
        assert dialog.markdown.source == "# Brief 2\n\nDo the **thing**."
        assert not dialog.query("#resume")
        assert app.current == "s1"

        await _press(app, pilot, "start")
        assert client.started == [2]
        assert client.resumed == []
        await settle(pilot, lambda: bool(_notices(app)))
        title, text, severity = _notices(app)[0]
        assert title == "T-2 started" and "capacity" in text and severity == "information"


async def test_close_does_not_start_the_task():
    client = _client()
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 2)
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        await _press(app, pilot, "close")
        await pilot.pause()
        assert client.started == [] and _notices(app) == []


async def test_a_failed_start_shows_the_servers_message():
    client = _client()
    client.start_error = RequestRefused("T-2 is not pending (ready)", 409)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 2)
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        await _press(app, pilot, "start")
        await settle(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [("T-2 not started", "T-2 is not pending (ready)", "error")]
        assert app.return_code is None


async def test_a_stalled_task_offers_resume_which_shows_the_new_session():
    client = _client()
    client.resume_result = make_task(5, "in_progress", session_id="ws-new")
    client.publish(make_record("ws-new", status="starting"))
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 5)
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        dialog = app.screen
        assert dialog.record.id == 5
        assert not dialog.query("#start")

        await _press(app, pilot, "resume")
        assert client.resumed == [5]
        assert client.started == []
        await settle(pilot, lambda: app.current == "ws-new")


async def test_a_failed_resume_shows_the_servers_message():
    client = _client()
    client.resume_error = OrchestratorError("T-5 not resumed: no image", 502)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 5)
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        await _press(app, pilot, "resume")
        await settle(pilot, lambda: bool(_notices(app)))
        assert _notices(app) == [("T-5 not resumed", "T-5 not resumed: no image", "error")]
        assert app.current == "s1"


async def test_a_ready_task_shows_its_brief_with_no_action():
    app = make_app(_client())
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 3)
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        dialog = app.screen
        assert dialog.offer is None
        assert not dialog.query("#start") and not dialog.query("#resume")
        assert dialog.query("#close")
        await pilot.press("escape")
        await settle(pilot, lambda: not isinstance(app.screen, TaskBriefDialog))


async def test_a_done_task_opens_its_session_when_the_list_still_has_it():
    app = make_app(_client())
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 1)  # ws-t1 is in the feed
        await attached(app, pilot, "ws-t1")
        assert not isinstance(app.screen, TaskBriefDialog)


async def test_a_done_task_without_its_session_shows_its_result():
    app = make_app(_client())
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 6)  # ws-t6 is gone
        await settle(pilot, lambda: isinstance(app.screen, TaskBriefDialog))
        dialog = app.screen
        assert dialog.section == "Result"
        assert dialog.markdown.source == "Finished."
        assert dialog.offer is None
        assert app.current == "s1"


async def test_a_task_that_cannot_be_read_leaves_the_window_as_it_was():
    client = _client()
    client.task_error = OrchestratorError("reading the task failed", 500)
    app = make_app(client)
    async with app.run_test(size=SIZE) as pilot:
        await attached(app, pilot, "s1")
        await _choose(app, pilot, 2)
        await settle(pilot, lambda: bool(_notices(app)))
        assert _notices(app)[0][0] == "Could not open T-2"
        assert app.current == "s1" and app.return_code is None


# --- The HTTP client ------------------------------------------------------------------


def _http_client(handler) -> HttpOrchestrator:
    """An ``HttpOrchestrator`` whose requests go to ``handler`` instead of the network."""

    class Client(HttpOrchestrator):
        def _client(self, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    return Client("http://orchestrator")


async def test_the_http_client_reads_summaries_with_filters_and_one_task():
    seen: list[httpx.URL] = []
    pending = make_task(4)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        if request.url.path == "/api/tasks":
            body = {"tasks": [msgspec.to_builtins(summarize(pending))]}
        else:
            body = {"task": msgspec.to_builtins(pending)}
        return httpx.Response(200, content=msgspec.json.encode(body))

    client = _http_client(handler)
    found = await client.tasks(("pending", "ready"), limit=50, offset=10)
    assert found == [summarize(pending)] and isinstance(found[0], TaskSummary)
    assert seen[0].params["status"] == "pending,ready"
    assert (seen[0].params["limit"], seen[0].params["offset"]) == ("50", "10")
    assert await client.task(4) == pending
    assert seen[1].path == "/api/tasks/4"

    await client.tasks()
    assert "status" not in seen[2].params


async def test_the_http_client_posts_start_and_resume():
    seen: list[tuple[str, str]] = []
    record = make_task(4, "ready")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(
            200, content=msgspec.json.encode({"task": msgspec.to_builtins(record)})
        )

    client = _http_client(handler)
    assert await client.start_task(4) == record
    assert await client.resume_task(4) == record
    assert seen == [("POST", "/api/tasks/4/start"), ("POST", "/api/tasks/4/resume")]


async def test_the_http_client_raises_the_servers_message_and_status():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tasks":
            return httpx.Response(404, text="Not Found")  # an orchestrator without tasks
        return httpx.Response(409, json={"error": "T-4 is not pending (ready)", "code": 409})

    client = _http_client(handler)
    with pytest.raises(OrchestratorError) as raised:
        await client.tasks()
    assert raised.value.status_code == 404
    with pytest.raises(RequestRefused, match=r"T-4 is not pending \(ready\)") as refused:
        await client.start_task(4)
    assert refused.value.status_code == 409
