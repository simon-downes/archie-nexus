"""The device flow: ``/api/device/*`` and the ``/device`` approval page (plan 100 M4)."""

from __future__ import annotations

import logging
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pyotp
import pytest
from archie_orchestrator.access import build_policy
from archie_orchestrator.app import app
from archie_orchestrator.login_state import (
    DEVICE_MAX_PENDING,
    DeviceGrant,
    LoginState,
    device_code_key,
    device_label,
    normalise_user_code,
)
from archie_orchestrator.login_web import DEVICE_CHOOSE, DEVICE_CODE_FAILED, DEVICE_CODE_USED
from archie_orchestrator.store import db_path
from archie_orchestrator.users import UserStore, hash_password, token_hash
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.config import home_dir
from archie_shared.schemas import NexusConfig, OrchestratorConfig, OrchestratorProfile
from httpx import ASGITransport, AsyncClient
from markupsafe import escape

from tests.session_fakes import FakeRuntime, serve

pytestmark = pytest.mark.real_auth

NOW = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)
BASE = "http://127.0.0.1:7600"
COOKIE = "archie_login_7600"
PASSWORD = "correct horse battery"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
USER_CODE = re.compile(r"^[BCDFGHJKLMNPQRSTVWXZ]{4}-[BCDFGHJKLMNPQRSTVWXZ]{4}$")


class Clock:
    """A settable clock for ``LoginState``."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock() -> Clock:
    clock = Clock(NOW)
    app.state.login_state = LoginState(clock=clock)
    return clock


@pytest.fixture
def tracker(clock):
    """A tracker over a migrated ``archie.db`` whose sessions never start a container."""
    app.state.start_time = datetime.now(UTC)
    with serve(app, runtime=FakeRuntime(run_error=RuntimeError("not in this test"))) as tracker:
        yield tracker


@pytest.fixture
def users(tracker) -> UserStore:
    return UserStore(db_path(home_dir()))


@pytest.fixture
def admin(users):
    return users.create_first_admin("alice", hash_password(PASSWORD), SECRET, now=NOW)


@pytest.fixture
def cookie(users, admin) -> dict[str, str]:
    """A browser login cookie for alice."""
    return {"Cookie": f"{COOKIE}={users.create_session(admin.user_id, 'test', 30, now=NOW)}"}


def _client(**kwargs) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE, **kwargs)


def _browser() -> AsyncClient:
    # Same-origin, as a browser sends it: form POSTs need an allowed Origin (D13).
    return _client(headers={"Origin": BASE})


async def _start(label: str | None = "laptop", **kwargs) -> dict:
    body = {} if label is None else {"label": label}
    async with _client() as client:
        response = await client.post("/api/device/code", json=body, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


async def _poll(device_code: str):
    async with _client() as client:
        return await client.post("/api/device/token", json={"device_code": device_code})


async def _decide(cookie: dict, user_code: str, action: str):
    async with _browser() as client:
        return await client.post(
            "/device", data={"user_code": user_code, "action": action}, headers=cookie
        )


def _error(response) -> str:
    assert response.status_code == 400, response.text
    return response.json()["error"]


def _rows(sql: str, params=()):
    with closing(sqlite3.connect(db_path(home_dir()))) as conn:
        return conn.execute(sql, params).fetchall()


def _grant(device_code: str) -> DeviceGrant:
    return app.state.login_state.device_grants[device_code_key(device_code)]


# ---------------------------------------------------------------------------
# POST /api/device/code
# ---------------------------------------------------------------------------


async def test_code_returns_the_codes_uris_expiry_and_interval(tracker):
    async with _client() as client:
        response = await client.post("/api/device/code", json={"label": "laptop"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {
        "device_code",
        "user_code",
        "verification_uri",
        "verification_uri_complete",
        "expires_in",
        "interval",
    }
    assert len(body["device_code"]) == 43  # token_urlsafe(32)
    assert USER_CODE.match(body["user_code"])
    assert body["verification_uri"] == f"{BASE}/device"
    assert body["verification_uri_complete"] == f"{BASE}/device?code={body['user_code']}"
    assert (body["expires_in"], body["interval"]) == (600, 5)


async def test_code_keeps_only_the_device_code_hash(tracker):
    body = await _start()
    grants = app.state.login_state.device_grants
    assert list(grants) == [device_code_key(body["device_code"])]
    assert body["device_code"] not in repr(grants)
    grant = _grant(body["device_code"])
    assert (grant.status, grant.label, grant.interval) == ("pending", "laptop", 5)
    assert grant.expires_at == NOW + timedelta(seconds=600)


async def test_code_needs_no_login_and_no_setup(tracker):
    # No admin exists yet: the public path still answers.
    body = await _start()
    assert USER_CODE.match(body["user_code"])


async def test_each_code_is_new(tracker):
    first, second = await _start(), await _start()
    assert first["device_code"] != second["device_code"]
    assert first["user_code"] != second["user_code"]


@pytest.mark.parametrize(
    ("label", "stored"),
    [
        (None, "CLI"),
        ("", "CLI"),
        ("   ", "CLI"),
        ("  archie TUI on host  ", "archie TUI on host"),
        ("x" * 200, "x" * 80),
    ],
)
async def test_code_label_is_trimmed_and_defaults_to_cli(tracker, label, stored):
    body = await _start(label)
    assert _grant(body["device_code"]).label == stored


@pytest.mark.parametrize(
    "content",
    [b"", b"not json", b"[]", b'"laptop"', b"null", b'{"label": 5}', b'{"label": ["x"]}'],
)
async def test_code_with_a_bad_body_is_400(tracker, content):
    async with _client() as client:
        response = await client.post(
            "/api/device/code", content=content, headers={"Content-Type": "application/json"}
        )
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})
    assert app.state.login_state.device_grants == {}


async def test_code_with_an_oversized_body_is_400(tracker):
    async with _client() as client:
        response = await client.post("/api/device/code", json={"label": "x" * 10_000})
    assert _error(response) == "invalid_request"


async def test_code_uses_public_url_for_the_verification_uri(tracker):
    profile = OrchestratorProfile(host="127.0.0.1", port=7600, public_url="https://archie.example")
    config = NexusConfig(orchestrator=OrchestratorConfig(profiles={"default": profile}))
    app.state.login_state.policy = build_policy(config)
    body = await _start()
    assert body["verification_uri"] == "https://archie.example/device"
    assert body["verification_uri_complete"] == (
        f"https://archie.example/device?code={body['user_code']}"
    )


async def test_code_without_public_url_uses_the_request_origin(tracker):
    body = await _start(headers={"Host": "localhost:7600"})
    assert body["verification_uri"] == "http://localhost:7600/device"


async def test_the_grant_cap_drops_the_oldest_pending_grant(tracker, cookie):
    first = await _start("first")
    rest = [await _start(f"grant {n}") for n in range(DEVICE_MAX_PENDING)]
    grants = app.state.login_state.device_grants
    assert len(grants) == DEVICE_MAX_PENDING
    assert device_code_key(first["device_code"]) not in grants
    assert _error(await _poll(first["device_code"])) == "invalid_grant"
    async with _browser() as client:
        page = await client.get("/device", params={"code": first["user_code"]}, headers=cookie)
    assert page.status_code == 400
    assert _error(await _poll(rest[0]["device_code"])) == "authorization_pending"
    assert _error(await _poll(rest[-1]["device_code"])) == "authorization_pending"


async def test_the_grant_cap_counts_only_pending_grants(tracker, cookie):
    decided = await _start("decided")
    await _decide(cookie, decided["user_code"], "deny")
    for n in range(DEVICE_MAX_PENDING):
        await _start(f"grant {n}")
    # The denied grant isn't pending, so it isn't what the cap drops.
    assert _error(await _poll(decided["device_code"])) == "access_denied"
    pending = [g for g in app.state.login_state.device_grants.values() if g.status == "pending"]
    assert len(pending) == DEVICE_MAX_PENDING


# ---------------------------------------------------------------------------
# POST /api/device/token
# ---------------------------------------------------------------------------


async def test_token_is_pending_until_approved(tracker):
    body = await _start()
    response = await _poll(body["device_code"])
    assert (response.status_code, response.json()) == (400, {"error": "authorization_pending"})
    assert response.headers["cache-control"] == "no-store"


async def test_polling_too_fast_is_slow_down_and_adds_five_seconds(tracker, clock):
    body = await _start()
    code = body["device_code"]
    assert _error(await _poll(code)) == "authorization_pending"
    clock.advance(seconds=4)
    assert _error(await _poll(code)) == "slow_down"
    assert _grant(code).interval == 10
    # Measured from the last poll, against the new interval.
    clock.advance(seconds=9)
    assert _error(await _poll(code)) == "slow_down"
    assert _grant(code).interval == 15
    clock.advance(seconds=15)
    assert _error(await _poll(code)) == "authorization_pending"
    clock.advance(seconds=15)
    assert _error(await _poll(code)) == "authorization_pending"
    assert _grant(code).interval == 15


async def test_polling_at_the_interval_is_not_slow_down(tracker, clock):
    body = await _start()
    for _ in range(3):
        assert _error(await _poll(body["device_code"])) == "authorization_pending"
        clock.advance(seconds=5)


async def test_token_after_expiry_is_expired_token(tracker, clock):
    body = await _start()
    clock.advance(seconds=600)
    assert _error(await _poll(body["device_code"])) == "expired_token"
    assert _error(await _poll(body["device_code"])) == "expired_token"


async def test_expired_grants_are_pruned_when_the_store_is_touched(tracker, clock):
    old = await _start()
    clock.advance(seconds=1200)
    await _start()
    assert device_code_key(old["device_code"]) not in app.state.login_state.device_grants
    assert _error(await _poll(old["device_code"])) == "invalid_grant"


async def test_token_for_an_unknown_code_is_invalid_grant(tracker):
    assert _error(await _poll("not-a-device-code")) == "invalid_grant"


@pytest.mark.parametrize(
    "content",
    [b"", b"[]", b"{}", b'{"device_code": ""}', b'{"device_code": 5}', b'{"label": "x"}'],
)
async def test_token_with_a_bad_body_is_invalid_request(tracker, content):
    async with _client() as client:
        response = await client.post(
            "/api/device/token", content=content, headers={"Content-Type": "application/json"}
        )
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})


async def test_approved_grant_without_its_token_yet_is_still_pending():
    state = LoginState(clock=lambda: NOW)
    code, letters = state.create_device_grant("cli")
    grant = state.device_grant_for_user_code(letters)
    assert state.decide_device_grant(grant, "u1", approve=True)
    # The user session is being created: the client keeps polling.
    assert state.poll_device_grant(code) == "authorization_pending"
    # A second decision while the first is in flight is refused.
    assert not state.decide_device_grant(grant, "u2", approve=True)
    state.reopen_device_grant(grant)
    assert (grant.status, grant.user_id) == ("pending", None)


def test_decide_refuses_a_grant_at_its_expiry():
    # The page finds grants with device_grant_for_user_code, which already skips expired
    # ones; decide_device_grant checks again, and an expired grant is kept in the store
    # (for expired_token polls), so its own check is what refuses it.
    clock = Clock(NOW)
    state = LoginState(clock=clock)
    code, letters = state.create_device_grant("cli")
    grant = state.device_grant_for_user_code(letters)
    clock.advance(seconds=600)

    assert device_code_key(code) in state.device_grants
    assert not state.decide_device_grant(grant, "u1", approve=True)
    assert (grant.status, grant.user_id) == ("pending", None)
    assert state.poll_device_grant(code) == "expired_token"


# ---------------------------------------------------------------------------
# The whole flow
# ---------------------------------------------------------------------------


async def test_approve_then_poll_returns_a_bearer_token_once(tracker, admin, cookie, caplog):
    caplog.set_level(logging.DEBUG)
    body = await _start("archie CLI on laptop")
    async with _browser() as client:
        page = await client.get("/device", params={"code": body["user_code"]}, headers=cookie)
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == VIEWER_CSP
    assert page.headers["cache-control"] == "no-store"
    assert body["user_code"] in page.text
    assert "archie CLI on laptop" in page.text
    assert '<form method="post" action="/device">' in page.text
    assert 'name="action" value="approve"' in page.text
    assert 'name="action" value="deny"' in page.text
    assert "<script" not in page.text

    done = await _decide(cookie, body["user_code"], "approve")
    assert done.status_code == 200
    assert "You can return to your terminal" in done.text
    assert "<script" not in done.text

    response = await _poll(body["device_code"])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    token = response.json()
    assert set(token) == {"access_token", "token_type", "expires_at"}
    assert token["token_type"] == "Bearer"
    assert token["access_token"].startswith("archie_")
    assert token["expires_at"] == "2026-07-31T12:00:00+00:00"

    rows = _rows(
        "SELECT user_id, label, expires_at FROM user_sessions WHERE token_hash = ?",
        (token_hash(token["access_token"]),),
    )
    assert rows == [(admin.user_id, "archie CLI on laptop", token["expires_at"])]

    async with _client() as client:
        sessions = await client.get(
            "/api/sessions", headers={"Authorization": f"Bearer {token['access_token']}"}
        )
    assert sessions.status_code == 200

    # Delivered once: the next poll is invalid_grant.
    assert _error(await _poll(body["device_code"])) == "invalid_grant"
    assert app.state.login_state.device_grants == {}

    logged = caplog.text
    assert body["device_code"] not in logged
    assert token["access_token"] not in logged


async def test_deny_then_poll_is_access_denied(tracker, admin, cookie):
    body = await _start("laptop")
    done = await _decide(cookie, body["user_code"], "deny")
    assert done.status_code == 200
    assert "denied" in done.text
    assert "Device approved" not in done.text
    assert _error(await _poll(body["device_code"])) == "access_denied"
    assert _error(await _poll(body["device_code"])) == "access_denied"
    assert _rows("SELECT COUNT(*) FROM user_sessions") == [(1,)]  # only the cookie's


async def test_approval_after_expiry_is_400_and_the_poll_is_expired_token(tracker, clock, cookie):
    body = await _start()
    clock.advance(seconds=601)
    response = await _decide(cookie, body["user_code"], "approve")
    assert response.status_code == 400
    assert escape(DEVICE_CODE_FAILED) in response.text
    assert _error(await _poll(body["device_code"])) == "expired_token"
    assert _rows("SELECT COUNT(*) FROM user_sessions") == [(1,)]


async def test_double_approval_is_400_and_creates_one_session(tracker, cookie):
    body = await _start()
    first = await _decide(cookie, body["user_code"], "approve")
    second = await _decide(cookie, body["user_code"], "approve")
    deny = await _decide(cookie, body["user_code"], "deny")
    assert first.status_code == 200
    for response in (second, deny):
        assert response.status_code == 400
        assert escape(DEVICE_CODE_USED) in response.text
        assert '<form method="get" action="/device">' in response.text
    assert _rows("SELECT COUNT(*) FROM user_sessions") == [(2,)]
    assert (await _poll(body["device_code"])).status_code == 200


async def test_approving_after_a_deny_is_400(tracker, cookie):
    body = await _start()
    await _decide(cookie, body["user_code"], "deny")
    response = await _decide(cookie, body["user_code"], "approve")
    assert response.status_code == 400
    assert escape(DEVICE_CODE_USED) in response.text
    assert _error(await _poll(body["device_code"])) == "access_denied"


async def test_a_decided_code_on_the_page_is_400(tracker, cookie):
    body = await _start()
    await _decide(cookie, body["user_code"], "deny")
    async with _browser() as client:
        page = await client.get("/device", params={"code": body["user_code"]}, headers=cookie)
    assert page.status_code == 400
    assert escape(DEVICE_CODE_USED) in page.text


@pytest.mark.parametrize(
    "typed",
    [
        lambda code: code.lower(),
        lambda code: code.replace("-", ""),
        lambda code: code.replace("-", "").lower(),
        lambda code: f"  {code[:2]} {code[2:].lower()} ",
    ],
    ids=["lower", "no-dash", "lower-no-dash", "spaces"],
)
async def test_codes_match_ignoring_case_dashes_and_spaces(tracker, cookie, typed):
    body = await _start()
    entered = typed(body["user_code"])
    async with _browser() as client:
        page = await client.get("/device", params={"code": entered}, headers=cookie)
    assert page.status_code == 200
    # The page shows the normalised code.
    assert f"<code>{body['user_code']}</code>" in page.text
    done = await _decide(cookie, entered, "approve")
    assert done.status_code == 200
    assert (await _poll(body["device_code"])).status_code == 200


@pytest.mark.parametrize("typed", ["BCDF-GHJK", "AAAA-AAAA", "BCDF-GHJ", "x" * 500])
async def test_an_unknown_code_is_a_400_form_error(tracker, cookie, typed):
    await _start()
    async with _browser() as client:
        page = await client.get("/device", params={"code": typed}, headers=cookie)
    post = await _decide(cookie, typed, "approve")
    for response in (page, post):
        assert response.status_code == 400
        assert escape(DEVICE_CODE_FAILED) in response.text
        assert '<form method="get" action="/device">' in response.text
        assert '<label for="code">' in response.text


async def test_post_without_an_action_is_400_and_decides_nothing(tracker, cookie):
    body = await _start()
    for action in ("", "approve-all"):
        response = await _decide(cookie, body["user_code"], action)
        assert response.status_code == 400
        assert escape(DEVICE_CHOOSE) in response.text
        assert 'name="action" value="approve"' in response.text
    assert _grant(body["device_code"]).status == "pending"


async def test_page_without_a_code_shows_the_code_form(tracker, cookie):
    async with _browser() as client:
        page = await client.get("/device", headers=cookie)
    assert page.status_code == 200
    assert '<form method="get" action="/device">' in page.text
    assert '<label for="code">Code</label>' in page.text
    assert re.search(r'<input type="text" id="code" name="code"[^>]*\brequired>', page.text)
    assert "<script" not in page.text


async def test_the_label_is_escaped(tracker, cookie):
    body = await _start("<script>alert(1)</script>")
    async with _browser() as client:
        page = await client.get("/device", params={"code": body["user_code"]}, headers=cookie)
    done = await _decide(cookie, body["user_code"], "deny")
    for response in (page, done):
        assert "<script>" not in response.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


async def test_the_typed_code_is_escaped(tracker, cookie):
    async with _browser() as client:
        page = await client.get("/device", params={"code": '"><b>x'}, headers=cookie)
    assert page.status_code == 400
    assert '"><b>' not in page.text


# ---------------------------------------------------------------------------
# Login gating
# ---------------------------------------------------------------------------


async def test_anonymous_page_redirects_to_login_and_back(tracker, admin):
    body = await _start()
    async with _browser() as client:
        page = await client.get("/device", params={"code": body["user_code"]})
        assert page.status_code == 303
        location = page.headers["location"]
        assert location == f"/login?next=%2Fdevice%3Fcode%3D{body['user_code']}"
        next_url = parse_qs(urlsplit(location).query)["next"][0]
        assert next_url == f"/device?code={body['user_code']}"

        login = await client.post(
            "/login",
            data={
                "username": "alice",
                "password": PASSWORD,
                "code": pyotp.TOTP(SECRET).at(NOW),
                "next": next_url,
            },
        )
        assert (login.status_code, login.headers["location"]) == (303, next_url)
        # The cookie is Secure, so httpx won't send it back over http: pass it by hand.
        value = re.search(rf"{COOKIE}=([^;]+)", login.headers["set-cookie"]).group(1)
        landed = await client.get(
            login.headers["location"], headers={"Cookie": f"{COOKIE}={value}"}
        )
    assert landed.status_code == 200
    assert 'name="action" value="approve"' in landed.text


async def test_anonymous_post_is_redirected_and_decides_nothing(tracker, admin):
    body = await _start()
    response = await _decide({}, body["user_code"], "approve")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")
    assert _grant(body["device_code"]).status == "pending"


async def test_before_setup_the_page_goes_to_setup(tracker):
    body = await _start()
    async with _browser() as client:
        page = await client.get("/device", params={"code": body["user_code"]})
    assert (page.status_code, page.headers["location"]) == (303, "/setup")


async def test_post_without_origin_is_403(tracker, cookie):
    body = await _start()
    async with _client() as client:
        response = await client.post(
            "/device", data={"user_code": body["user_code"], "action": "approve"}, headers=cookie
        )
    assert response.status_code == 403
    assert _grant(body["device_code"]).status == "pending"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "letters"),
    [
        ("BCDF-GHJK", "BCDFGHJK"),
        ("bcdfghjk", "BCDFGHJK"),
        (" bcdf - ghjk ", "BCDFGHJK"),
        ("BCDF-GHJ", None),
        ("BCDF-GHJKL", None),
        ("ABCD-EFGH", None),
        ("", None),
    ],
)
def test_normalise_user_code(typed, letters):
    assert normalise_user_code(typed) == letters


def test_device_label():
    assert device_label(None) == "CLI"
    assert device_label(" a ") == "a"
    assert len(device_label("y" * 81)) == 80
