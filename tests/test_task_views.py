"""Task views: the shared task board, the web task pages, the TUI and Settings (plan 130 M5)."""

import pytest
from archie_orchestrator.app import app
from archie_orchestrator.tasks import TaskService
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import FakeRuntime, make_tracker, serve


def _item(title: str, **fields) -> dict:
    return {"title": title, "request": f"do {title}", "brief": f"## Ask\n{title}", **fields}


def _set(service: TaskService, task_id: int, status: str, at: str) -> None:
    """Put a task in ``status`` as of ``at`` (the board orders ended tasks by it)."""
    service.store.update(task_id, status=status, updated_at=at)


def _board_fixture(service: TaskService) -> dict[str, int]:
    ids = {name: service.submit(_item(name)).id for name in ("p1", "b1", "r1", "p2", "d1", "c1")}
    _set(service, ids["b1"], "blocked", "2026-12-01T00:00:00+00:00")
    _set(service, ids["r1"], "in_progress", "2026-12-01T00:00:00+00:00")
    _set(service, ids["d1"], "done", "2026-12-02T00:00:00+00:00")
    _set(service, ids["c1"], "cancelled", "2026-12-03T00:00:00+00:00")
    return ids


def _titles(tasks) -> list[str]:
    return [task.title if hasattr(task, "title") else task["title"] for task in tasks]


def test_the_board_orders_blocked_running_pending_then_recently_ended():
    service = TaskService(make_tracker().store.db)
    _board_fixture(service)
    board = service.board()
    assert _titles(board.blocked) == ["b1"]
    assert _titles(board.in_progress) == ["r1"]
    assert _titles(board.pending) == ["p1", "p2"]  # start order: oldest first
    assert _titles(board.recent) == ["c1", "d1"]  # most recently ended first
    assert board.counts() == {"blocked": 1, "in_progress": 1, "pending": 2}


def test_the_board_keeps_only_the_last_twenty_ended_tasks():
    service = TaskService(make_tracker().store.db)
    for n in range(25):
        task = service.submit(_item(f"t{n}"))
        _set(service, task.id, "done", f"2026-12-01T00:{n:02d}:00+00:00")
    board = service.board()
    assert len(board.recent) == 20 and board.recent[0].title == "t24"
    assert board.counts() == {}  # zero counts are left out


@pytest.mark.asyncio
async def test_the_operator_api_serves_the_board():
    with serve(app, runtime=FakeRuntime()) as tracker:
        service = TaskService(tracker.store.db, tracker=tracker)
        app.state.task_service = service
        try:
            _board_fixture(service)
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as http:
                reply = await http.get("/api/tasks/board")
        finally:
            del app.state.task_service
    body = reply.json()
    assert reply.status_code == 200
    assert [_titles(body[key]) for key in ("blocked", "in_progress", "pending", "recent")] == [
        ["b1"],
        ["r1"],
        ["p1", "p2"],
        ["c1", "d1"],
    ]
