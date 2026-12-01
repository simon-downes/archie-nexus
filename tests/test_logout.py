"""Logout, the user in the page layouts, and session ownership, with real auth (plan 100 M2)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.login_state import LoginState
from archie_orchestrator.store import db_path
from archie_orchestrator.users import UserStore, hash_password
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.config import home_dir
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import SID, FakeRuntime, serve

pytestmark = pytest.mark.real_auth

NOW = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)
BASE = "http://127.0.0.1:7600"
COOKIE = "archie_login_7600"
PASSWORD = "correct horse battery"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


@pytest.fixture
def tracker():
    """A tracker over a migrated ``archie.db`` whose sessions never start a container."""
    app.state.login_state = LoginState(clock=lambda: NOW)
    app.state.start_time = datetime.now(UTC)
    with serve(app, runtime=FakeRuntime(run_error=RuntimeError("not in this test"))) as tracker:
        yield tracker


@pytest.fixture
def users(tracker) -> UserStore:
    return UserStore(db_path(home_dir()))


@pytest.fixture
def admin(users):
    return users.create_first_admin("alice", hash_password(PASSWORD), SECRET, now=NOW)


def _client() -> AsyncClient:
    # Same-origin, as a browser sends it: form POSTs need an allowed Origin (D13).
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


def _token(users: UserStore, admin) -> str:
    return users.create_session(admin.user_id, "test", 30, now=NOW)


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{COOKIE}={token}"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _rows(sql: str, params=()):
    with closing(sqlite3.connect(db_path(home_dir()))) as conn:
        return conn.execute(sql, params).fetchall()


def _session_count() -> int:
    return _rows("SELECT COUNT(*) FROM user_sessions")[0][0]


# ---------------------------------------------------------------------------
# POST /logout (browser)
# ---------------------------------------------------------------------------


async def test_logout_deletes_the_row_clears_the_cookie_and_goes_to_login(admin, users):
    token = _token(users, admin)
    async with _client() as client:
        before = await client.get("/", headers=_cookie(token))
        response = await client.post("/logout", headers=_cookie(token))
        page = await client.get("/", headers=_cookie(token))
        api = await client.get("/api/sessions", headers=_cookie(token))

    assert before.status_code == 200
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    header = response.headers["set-cookie"]
    assert header.startswith(f'{COOKIE}="";')
    for attribute in ("Max-Age=0", "Path=/", "SameSite=lax", "Secure", "HttpOnly"):
        assert attribute in header
    assert _session_count() == 0
    assert (page.status_code, page.headers["location"].split("?")[0]) == (303, "/login")
    assert (api.status_code, api.json()) == (401, {"error": "login required"})


async def test_logout_ends_only_the_callers_session(admin, users):
    laptop, phone = _token(users, admin), _token(users, admin)
    async with _client() as client:
        await client.post("/logout", headers=_cookie(laptop))
        gone = await client.get("/api/sessions", headers=_cookie(laptop))
        kept = await client.get("/api/sessions", headers=_cookie(phone))
    assert (gone.status_code, kept.status_code) == (401, 200)
    assert _session_count() == 1


async def test_logout_without_a_login_redirects_to_login_and_deletes_nothing(admin, users):
    _token(users, admin)
    async with _client() as client:
        response = await client.post("/logout")
    assert (response.status_code, response.headers["location"].split("?")[0]) == (303, "/login")
    assert "set-cookie" not in response.headers
    assert _session_count() == 1


# ---------------------------------------------------------------------------
# POST /api/logout (bearer)
# ---------------------------------------------------------------------------


async def test_api_logout_deletes_the_row_and_the_token_stops_working(admin, users):
    token = _token(users, admin)
    other = _token(users, admin)
    async with _client() as client:
        before = await client.get("/api/sessions", headers=_bearer(token))
        response = await client.post("/api/logout", headers=_bearer(token))
        after = await client.get("/api/sessions", headers=_bearer(token))
        again = await client.post("/api/logout", headers=_bearer(token))
        kept = await client.get("/api/sessions", headers=_bearer(other))

    assert before.status_code == 200
    assert (response.status_code, response.content) == (204, b"")
    assert (after.status_code, after.json()) == (401, {"error": "login required"})
    assert again.status_code == 401
    assert kept.status_code == 200
    assert _session_count() == 1


async def test_api_logout_needs_a_login(admin):
    async with _client() as client:
        response = await client.post("/api/logout")
    assert (response.status_code, response.json()) == (401, {"error": "login required"})


# ---------------------------------------------------------------------------
# The user in both layouts
# ---------------------------------------------------------------------------

PAGES = [
    "/",  # templates/base.html
    "/sessions",
    "/insights",
    "/brain",
    "/auth",  # templates/base.html
    "/brain/missing.md",  # the 404 pane
    f"/sessions/{SID}",  # the viewer's 404 page
    f"/insights/sessions/{SID}",  # the insights 404 page
]


@pytest.mark.parametrize("path", PAGES)
async def test_pages_show_the_username_and_a_logout_form(admin, users, monkeypatch, path):
    monkeypatch.setattr(app.state, "auth_service", AuthService(NexusConfig()), raising=False)
    token = _token(users, admin)
    async with _client() as client:
        response = await client.get(path, headers=_cookie(token))

    assert response.status_code in (200, 404)
    assert '<span class="username">alice</span>' in response.text
    assert 'method="post" action="/logout"' in response.text
    # The viewer layout is served under the CSP, so the new markup mustn't need to relax it.
    if "content-security-policy" in response.headers:
        assert response.headers["content-security-policy"] == VIEWER_CSP
        assert "<script>" not in response.text
        assert "style=" not in response.text


async def test_the_username_is_escaped_in_the_layout(admin, users):
    # Usernames are validated, but the layout must not trust that.
    with closing(sqlite3.connect(db_path(home_dir()))) as conn, conn:
        conn.execute("UPDATE users SET username = ?", ("<b>x</b>",))
    token = _token(users, admin)
    async with _client() as client:
        response = await client.get("/sessions", headers=_cookie(token))
    assert "&lt;b&gt;x&lt;/b&gt;" in response.text
    assert "<b>x</b>" not in response.text


async def test_login_pages_show_no_logout_form(admin):
    async with _client() as client:
        response = await client.get("/login")
    assert response.status_code == 200
    assert "/logout" not in response.text


# ---------------------------------------------------------------------------
# Session ownership
# ---------------------------------------------------------------------------


async def test_post_sessions_records_the_logged_in_user_as_owner(admin, users, tracker):
    token = _token(users, admin)
    async with _client() as client:
        response = await client.post(
            "/api/sessions", json={"workspace": "proj"}, headers=_bearer(token)
        )
    await tracker.close()

    assert response.status_code == 202
    session_id = response.json()["session_id"]
    assert _rows("SELECT owner_id FROM sessions WHERE session_id = ?", (session_id,)) == [
        (admin.user_id,)
    ]


async def test_each_user_owns_the_sessions_they_start(admin, users, tracker):
    with closing(sqlite3.connect(db_path(home_dir()))) as conn, conn:
        conn.execute(
            "INSERT INTO users VALUES ('u2', 'bob', 'h', NULL, 'MEMBER', 'ACTIVE', '2026-01-01')"
        )
    alice, bob = _token(users, admin), users.create_session("u2", "test", 30, now=NOW)
    async with _client() as client:
        first = await client.post(
            "/api/sessions", json={"workspace": "proj"}, headers=_bearer(alice)
        )
        second = await client.post(
            "/api/sessions", json={"workspace": "proj"}, headers=_bearer(bob)
        )
    await tracker.close()

    owners = dict(_rows("SELECT session_id, owner_id FROM sessions"))
    assert owners[first.json()["session_id"]] == admin.user_id
    assert owners[second.json()["session_id"]] == "u2"
