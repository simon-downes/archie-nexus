"""Session ownership and admin-only insights (plan 101 D22, D23).

The caller is a MEMBER or a second ADMIN, set by patching ``access.resolve_user`` as
the suite's login bypass does. Each test has three sessions: one the caller owns, one
the test admin owns (someone else's) and one no user owns.
"""

import sqlite3
from datetime import UTC, datetime

import msgspec
import pytest
from archie_orchestrator import access
from archie_orchestrator.app import app
from archie_orchestrator.users import User
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.credential_fakes import TEST_ADMIN_ID
from tests.session_fakes import make_tracker, record, use_tracker
from tests.test_sessions_feed import Feed, _session_event, _snapshot

MINE = "mine-01kx77jkz1"
THEIRS = "them-01kx77jkz2"
NOBODY = "none-01kx77jkz3"
LOOSE = "loose-01kx77jkz4"
"""A log file with no ``sessions`` row."""
PORT = 32771
NOT_FOUND = {"error": "session not found"}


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


MEMBER = _user("member-1", "MEMBER")
ADMIN2 = _user("admin-2", "ADMIN")


@pytest.fixture(autouse=True)
def _app_state():
    app.state.config = NexusConfig()
    app.state.start_time = datetime.now(UTC)
    app.state.session_index = None


@pytest.fixture(params=[MEMBER, ADMIN2], ids=["member", "admin"])
def caller(request, monkeypatch) -> User:
    """Every request is made as this user (authenticated as if by a bearer token)."""
    return _act_as(monkeypatch, request.param)


as_member = pytest.mark.parametrize("caller", [MEMBER], indirect=True, ids=["member"])
as_admin = pytest.mark.parametrize("caller", [ADMIN2], indirect=True, ids=["admin"])


def _act_as(monkeypatch, user: User) -> User:
    async def _resolve_user(scope, policy):
        scope.setdefault("state", {})["login_via"] = "bearer"
        return user

    monkeypatch.setattr(access, "resolve_user", _resolve_user)
    return user


@pytest.fixture
def tracker(session_logs, caller):
    """Three live sessions with logs (plus a loose log), installed on the app."""
    tracker = make_tracker({MINE: PORT, THEIRS: PORT, NOBODY: PORT})
    conn = sqlite3.connect(tracker.store.db)
    with conn:
        conn.execute(
            "UPDATE sessions SET owner_id = ? WHERE session_id = ?", (caller.user_id, MINE)
        )
        conn.execute("UPDATE sessions SET owner_id = NULL WHERE session_id = ?", (NOBODY,))
    conn.close()
    for session_id in (MINE, THEIRS, NOBODY, LOOSE):
        session_logs.write(session_id, [session_logs.user(f"hello from {session_id}")])
    titled: list[str] = []
    tracker.title_if_untitled = titled.append
    tracker.titled = titled
    with use_tracker(app, tracker):
        yield tracker


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# Owner-only routes: everyone else, admins included, gets 404
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("session_id", [THEIRS, NOBODY], ids=["theirs", "unowned"])
async def test_owner_only_api_routes_are_404_for_non_owners(tracker, session_id):
    async with _client() as http:
        responses = [
            await http.get(f"/api/sessions/{session_id}"),
            await http.patch(f"/api/sessions/{session_id}", json={"name": "x"}),
            await http.delete(f"/api/sessions/{session_id}"),
            await http.get(f"/api/sessions/{session_id}/events"),
            await http.get(f"/api/sessions/{session_id}/metrics"),
        ]
    assert [(r.status_code, r.json()) for r in responses] == [(404, NOT_FOUND)] * 5
    assert tracker.live(session_id).name == session_id  # PATCH changed nothing
    assert tracker.live(session_id).status == "idle"  # DELETE stopped nothing
    assert tracker.titled == []  # /events titles only the owner's sessions


async def test_owner_reaches_own_session(tracker):
    async with _client() as http:
        got = await http.get(f"/api/sessions/{MINE}")
        patched = await http.patch(f"/api/sessions/{MINE}", json={"name": "Mine"})
    assert got.status_code == 200 and got.json()["session_id"] == MINE
    assert patched.status_code == 200 and patched.json()["name"] == "Mine"


@pytest.mark.parametrize("session_id", [THEIRS, NOBODY], ids=["theirs", "unowned"])
async def test_live_view_is_404_for_non_owners(tracker, session_id):
    async with _client() as http:
        response = await http.get(f"/sessions/{session_id}/live")
    assert response.status_code == 404


@pytest.mark.parametrize("session_id", [THEIRS, NOBODY], ids=["theirs", "unowned"])
def test_stream_is_closed_with_4004_for_non_owners(tracker, session_id):
    client = TestClient(app, raise_server_exceptions=False)
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/api/sessions/{session_id}/stream"):
            pass
    assert exc_info.value.code == 4004


# ---------------------------------------------------------------------------
# Lists: the caller's own sessions only, admins included
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("query", [{}, {"include": "ended"}], ids=["live", "all"])
async def test_session_list_is_the_callers_own(tracker, query):
    async with _client() as http:
        response = await http.get("/api/sessions", params=query)
    assert [r["session_id"] for r in response.json()] == [MINE]


async def test_sessions_page_lists_only_own(tracker):
    async with _client() as http:
        response = await http.get("/")
    assert response.status_code == 200
    assert MINE in response.text
    assert THEIRS not in response.text and NOBODY not in response.text


async def test_feed_snapshot_and_updates_are_the_callers_own(tracker):
    async with Feed() as feed:
        snapshot = await _snapshot(feed)
        # Someone else's and an unowned change are not delivered; the caller's is.
        tracker._publish(msgspec.structs.replace(tracker.live(THEIRS), status="working"))
        tracker._publish(msgspec.structs.replace(tracker.live(NOBODY), status="working"))
        ended = record(MINE, status="stopped", ended_at="2026-07-01T11:00:00+00:00")
        tracker._publish(ended)
        event = await _session_event(feed)
    assert [r["session_id"] for r in snapshot] == [MINE]
    assert (event["session_id"], event["status"]) == (MINE, "stopped")


# ---------------------------------------------------------------------------
# Log viewer: admins read every log, members their own
# ---------------------------------------------------------------------------


@as_member
async def test_member_log_list_is_own_only(tracker, caller):
    async with _client() as http:
        response = await http.get("/sessions")
    assert response.status_code == 200
    assert MINE in response.text
    for other in (THEIRS, NOBODY, LOOSE):
        assert other not in response.text


@as_admin
async def test_admin_log_list_shows_every_log(tracker, caller):
    async with _client() as http:
        response = await http.get("/sessions")
    for session_id in (MINE, THEIRS, NOBODY, LOOSE):
        assert session_id in response.text


@pytest.mark.parametrize("session_id", [THEIRS, NOBODY, LOOSE])
@as_member
async def test_member_cannot_read_other_logs(tracker, caller, session_id):
    async with _client() as http:
        response = await http.get(f"/sessions/{session_id}")
    assert response.status_code == 404
    assert f"hello from {session_id}" not in response.text
    assert tracker.titled == []


@pytest.mark.parametrize("session_id", [THEIRS, NOBODY, LOOSE])
@as_admin
async def test_admin_reads_other_logs_without_live_follow_or_title(tracker, caller, session_id):
    async with _client() as http:
        response = await http.get(f"/sessions/{session_id}")
    assert response.status_code == 200
    assert f"hello from {session_id}" in response.text
    assert "data-live-url" not in response.text
    assert "live.js" not in response.text
    assert tracker.titled == []


async def test_owner_log_page_follows_live_and_titles(tracker):
    async with _client() as http:
        response = await http.get(f"/sessions/{MINE}")
    assert response.status_code == 200
    assert f'data-live-url="/sessions/{MINE}/live"' in response.text
    assert tracker.titled == [MINE]


# ---------------------------------------------------------------------------
# Insights: admin-only
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/insights",
        "/insights/sessions",
        f"/insights/sessions/{MINE}",
        "/insights/models",
        "/insights/tools",
        "/insights/subagents",
        "/insights/errors",
    ],
)
@as_member
async def test_insights_are_403_for_members(session_logs, caller, path):
    async with _client() as http:
        response = await http.get(path)
    assert response.status_code == 403


@as_admin
async def test_insights_open_to_admins(session_logs, caller):
    async with _client() as http:
        response = await http.get("/insights")
    assert response.status_code == 200


def test_test_admin_owns_the_other_session(tracker):
    """Guard for the fixture: ``THEIRS`` belongs to the suite's default admin."""
    assert tracker.store.owner_of(THEIRS) == TEST_ADMIN_ID
    assert tracker.store.owner_of(NOBODY) is None
