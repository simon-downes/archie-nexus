"""Shared session access and insights for every logged-in user.

The caller is a MEMBER (or, where noted, a second ADMIN), set by patching
``access.resolve_user`` as the suite's login bypass does. Each test has two live
sessions the caller didn't start: one an admin started and one no user owns, plus a log
with no ``sessions`` row. ``owner_id`` is attribution only: the caller reaches both
sessions like their starter would.
"""

import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import msgspec
import pytest
from archie_orchestrator import access, api, proxy, web
from archie_orchestrator.app import app
from archie_orchestrator.users import User
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient
from starlette.responses import Response
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.session_fakes import make_tracker, record, use_tracker
from tests.test_sessions_feed import Feed, _session_event, _snapshot

ADMINS = "admn-01kx77jkz2"
"""A live session an admin started."""
NOBODY = "none-01kx77jkz3"
"""A live session no user owns."""
LOOSE = "loose-01kx77jkz4"
"""A log file with no ``sessions`` row."""
UNKNOWN = "nope-01kx77jkz8"
"""No row, no log, not live."""
PORT = 32771
NOT_FOUND = {"error": "session not found"}
SHARED = pytest.mark.parametrize("session_id", [ADMINS, NOBODY], ids=["admins", "unowned"])


def _user(user_id: str, role: str) -> User:
    return User(
        user_id=user_id,
        username=user_id,
        password_hash="",
        totp_secret=None,
        role=role,
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )


ADMIN = _user("admin-1", "ADMIN")
MEMBER = _user("member-1", "MEMBER")
ADMIN2 = _user("admin-2", "ADMIN")


@pytest.fixture(autouse=True)
def _app_state():
    app.state.config = NexusConfig()
    app.state.start_time = datetime.now(UTC)
    app.state.session_index = None


@pytest.fixture(params=[MEMBER], ids=["member"])
def caller(request, monkeypatch) -> User:
    """Every request is made as this user (authenticated as if by a bearer token)."""

    async def _resolve_user(scope, policy):
        scope.setdefault("state", {})["login_via"] = "bearer"
        return request.param

    monkeypatch.setattr(access, "resolve_user", _resolve_user)
    return request.param


any_caller = pytest.mark.parametrize(
    "caller", [MEMBER, ADMIN2], indirect=True, ids=["member", "other-admin"]
)


@pytest.fixture
def tracker(session_logs, caller):
    """Two live sessions with logs (plus a loose log), installed on the app."""
    tracker = make_tracker({ADMINS: PORT, NOBODY: PORT})
    conn = sqlite3.connect(tracker.store.db)
    with conn:
        conn.execute(
            "UPDATE sessions SET owner_id = ? WHERE session_id = ?", (ADMIN.user_id, ADMINS)
        )
    conn.close()
    for session_id in (ADMINS, NOBODY, LOOSE):
        session_logs.write(session_id, [session_logs.user(f"hello from {session_id}")])
    titled: list[str] = []
    tracker.title_if_untitled = titled.append
    tracker.titled = titled
    with use_tracker(app, tracker):
        yield tracker


@pytest.fixture
def agent(monkeypatch):
    """Stand-ins for the agent behind ``/events``, ``/metrics`` and the stream relay."""

    async def forward_http(session, path, *args, **kwargs):
        return Response(b"", media_type="application/x-ndjson")

    @asynccontextmanager
    async def refusing_connect(url, **kwargs):
        raise ConnectionRefusedError("refused")
        yield  # pragma: no cover

    monkeypatch.setattr(proxy, "forward_http", forward_http)
    monkeypatch.setattr(proxy.websockets, "connect", refusing_connect)
    monkeypatch.setattr(api, "_query_metrics", lambda db, session_id=None: {"requests": 1})

    async def no_agent(tracker, session_id):
        return None

    monkeypatch.setattr(web, "_resolve_live", no_agent)


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def test_owners_are_as_the_tests_assume(tracker):
    """Guard for the fixture: one session an admin started, one nobody did."""
    conn = sqlite3.connect(tracker.store.db)
    owners = dict(conn.execute("SELECT session_id, owner_id FROM sessions").fetchall())
    conn.close()
    assert owners == {ADMINS: ADMIN.user_id, NOBODY: None}


# ---------------------------------------------------------------------------
# Session routes: open to every logged-in user
# ---------------------------------------------------------------------------


@SHARED
async def test_member_reads_and_renames_a_session_they_did_not_start(tracker, agent, session_id):
    async with _client() as http:
        got = await http.get(f"/api/sessions/{session_id}")
        patched = await http.patch(f"/api/sessions/{session_id}", json={"name": "Shared"})
        events = await http.get(f"/api/sessions/{session_id}/events")
        metrics = await http.get(f"/api/sessions/{session_id}/metrics")
    assert got.status_code == 200 and got.json()["session_id"] == session_id
    assert patched.status_code == 200 and patched.json()["name"] == "Shared"
    assert tracker.live(session_id).name == "Shared"
    assert events.status_code == 200
    assert tracker.titled == [session_id]  # opening the events titles it, as for its starter
    assert metrics.status_code == 200 and metrics.json() == {"requests": 1}


@SHARED
async def test_member_stops_a_session_they_did_not_start(tracker, session_id):
    async with _client() as http:
        response = await http.delete(f"/api/sessions/{session_id}")
    await tracker.close()
    assert response.status_code == 200
    assert response.json()["status"] == "stopped"
    assert tracker.runtime.stops == [session_id]


@SHARED
def test_member_attaches_to_the_stream(tracker, agent, session_id):
    client = TestClient(app, raise_server_exceptions=False)
    # Entering the block means the relay accepted; it then closes with 4002 because the
    # stand-in agent refuses the backend connection.
    with client.websocket_connect(f"/api/sessions/{session_id}/stream") as ws:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_text()
    assert exc_info.value.code == 4002


@SHARED
async def test_member_log_page_follows_live_and_titles(tracker, agent, session_id):
    async with _client() as http:
        page = await http.get(f"/sessions/{session_id}")
        live = await http.get(f"/sessions/{session_id}/live")
    assert page.status_code == 200
    assert f"hello from {session_id}" in page.text
    assert f'data-live-url="/sessions/{session_id}/live"' in page.text
    assert tracker.titled == [session_id]
    assert live.status_code == 200
    assert live.headers["content-type"].startswith("text/event-stream")


async def test_member_reads_a_log_with_no_session_row(tracker):
    async with _client() as http:
        response = await http.get(f"/sessions/{LOOSE}")
    assert response.status_code == 200
    assert f"hello from {LOOSE}" in response.text
    assert "data-live-url" not in response.text  # not live: nothing to follow


# ---------------------------------------------------------------------------
# Unknown sessions: still 404 and 4004
# ---------------------------------------------------------------------------


async def test_unknown_session_api_routes_are_404(tracker, agent):
    async with _client() as http:
        responses = [
            await http.get(f"/api/sessions/{UNKNOWN}"),
            await http.patch(f"/api/sessions/{UNKNOWN}", json={"name": "x"}),
            await http.delete(f"/api/sessions/{UNKNOWN}"),
            await http.get(f"/api/sessions/{UNKNOWN}/events"),
            await http.get(f"/api/sessions/{UNKNOWN}/metrics"),
        ]
    assert [(r.status_code, r.json()) for r in responses] == [(404, NOT_FOUND)] * 5


async def test_unknown_session_pages_are_404(tracker):
    async with _client() as http:
        page = await http.get(f"/sessions/{UNKNOWN}")
        live = await http.get(f"/sessions/{UNKNOWN}/live")
    assert (page.status_code, live.status_code) == (404, 404)


def test_unknown_session_stream_is_closed_with_4004(tracker):
    client = TestClient(app, raise_server_exceptions=False)
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/api/sessions/{UNKNOWN}/stream"):
            pass
    assert exc_info.value.code == 4004


# ---------------------------------------------------------------------------
# Lists: every session, for every caller
# ---------------------------------------------------------------------------


@any_caller
@pytest.mark.parametrize("query", [{}, {"include": "ended"}], ids=["live", "all"])
async def test_session_list_has_every_session(tracker, caller, query):
    async with _client() as http:
        response = await http.get("/api/sessions", params=query)
    assert sorted(r["session_id"] for r in response.json()) == [ADMINS, NOBODY]


@any_caller
async def test_sessions_page_lists_every_session(tracker, caller):
    async with _client() as http:
        response = await http.get("/")
    assert response.status_code == 200
    assert ADMINS in response.text and NOBODY in response.text


@any_caller
async def test_feed_snapshot_and_updates_cover_every_session(tracker, caller):
    async with Feed() as feed:
        snapshot = await _snapshot(feed)
        tracker._publish(msgspec.structs.replace(tracker.live(ADMINS), status="working"))
        ended = record(NOBODY, status="stopped", ended_at="2026-07-01T11:00:00+00:00")
        tracker._publish(ended)
        first = await _session_event(feed)
        second = await _session_event(feed)
    assert sorted(r["session_id"] for r in snapshot) == [ADMINS, NOBODY]
    assert (first["session_id"], first["status"]) == (ADMINS, "working")
    assert (second["session_id"], second["status"]) == (NOBODY, "stopped")


@any_caller
async def test_log_list_shows_every_log(tracker, caller):
    async with _client() as http:
        response = await http.get("/sessions")
    assert response.status_code == 200
    for session_id in (ADMINS, NOBODY, LOOSE):
        assert session_id in response.text


# ---------------------------------------------------------------------------
# Insights: open to members
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/insights",
        "/insights/sessions",
        "/insights/models",
        "/insights/tools",
        "/insights/subagents",
        "/insights/errors",
    ],
)
async def test_member_opens_insights(session_logs, caller, path):
    async with _client() as http:
        response = await http.get(path)
    assert response.status_code == 200


async def test_member_session_insights_are_not_refused(session_logs, caller):
    async with _client() as http:
        response = await http.get(f"/insights/sessions/{ADMINS}")
    # No metrics are recorded for it, so the page is "not found", not the 403 page.
    assert response.status_code == 404


async def test_member_sees_the_insights_link(tracker):
    async with _client() as http:
        pages = [await http.get("/"), await http.get("/sessions"), await http.get("/insights")]
    for page in pages:
        assert page.status_code == 200
        # On /insights itself the link is marked as the current page.
        assert re.search(r'<a href="/insights"( aria-current="page")?>Insights</a>', page.text)
