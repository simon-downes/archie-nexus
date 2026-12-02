"""``/admin/key``: setting up the credentials key on an existing install (plan 101 M1)."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pyotp
import pytest
from archie_orchestrator import crypto
from archie_orchestrator.admin_web import KEY_EXPIRED, KEY_MISMATCH
from archie_orchestrator.app import app
from archie_orchestrator.credential_store import key_state, verify_key
from archie_orchestrator.crypto import totp_aad
from archie_orchestrator.login_state import LoginState
from archie_orchestrator.store import db_path
from archie_orchestrator.users import UserStore, hash_password
from archie_shared.config import home_dir
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import serve

pytestmark = pytest.mark.real_auth

NOW = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)
BASE = "http://127.0.0.1:7600"
COOKIE = "archie_login_7600"
PASSWORD = "correct horse battery"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
MEMBER_SECRET = "KRSXG5CTMVRXEZLUKRSXG5CTMVRXEZLU"


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    clock = Clock(NOW)
    app.state.login_state = LoginState(clock=clock)
    return clock


@pytest.fixture
def users(clock) -> UserStore:
    app.state.start_time = datetime.now(UTC)
    with serve(app):
        yield UserStore(db_path(home_dir()))


@pytest.fixture
def admin(users):
    return users.create_first_admin("alice", hash_password(PASSWORD), SECRET, now=NOW)


@pytest.fixture
def member(users, admin):
    with closing(sqlite3.connect(db_path(home_dir()))) as conn, conn:
        conn.execute(
            "INSERT INTO users (user_id, username, password_hash, totp_secret, role, state, "
            "created_at) VALUES ('m1', 'bob', ?, ?, 'MEMBER', 'ACTIVE', '2026-01-01T00:00:00')",
            (hash_password(PASSWORD), MEMBER_SECRET),
        )
    return users.get("m1")


def _cookie(users: UserStore, user_id: str) -> dict[str, str]:
    return {"Cookie": f"{COOKIE}={users.create_session(user_id, 'test', 30, now=NOW)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE, headers={"Origin": BASE})


async def _get(path: str, **kwargs):
    async with _client() as client:
        return await client.get(path, **kwargs)


async def _post(path: str, data: dict, **kwargs):
    async with _client() as client:
        return await client.post(path, data=data, **kwargs)


def _db():
    return db_path(home_dir())


def _rows(sql: str, params=()):
    with closing(sqlite3.connect(_db())) as conn:
        return conn.execute(sql, params).fetchall()


def _meta_count() -> int:
    return _rows("SELECT COUNT(*) FROM meta WHERE key LIKE 'credentials_key_%'")[0][0]


def _shown_key(html: str) -> str:
    match = re.search(r"Key: <code>([A-Za-z0-9_-]{43})</code>", html)
    assert match, "no key shown"
    return match.group(1)


def _key_ref(html: str) -> str:
    match = re.search(r'name="key_ref" value="([^"]*)"', html)
    assert match, "no key_ref field"
    return match.group(1)


def _db_bytes() -> bytes:
    db = _db()
    data = db.read_bytes()
    wal = db.with_name(db.name + "-wal")
    return data + (wal.read_bytes() if wal.exists() else b"")


def _checkpoint() -> None:
    """Move everything into the main file, as a long-running install would have."""
    with closing(sqlite3.connect(_db())) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


# ---------------------------------------------------------------------------
# Access
# ---------------------------------------------------------------------------


async def test_a_member_gets_403_and_nothing_is_stored(users, member):
    cookie = _cookie(users, member.user_id)
    page = await _get("/admin/key", headers=cookie)
    post = await _post("/admin/key", {"key_ref": "x", "key": "y"}, headers=cookie)

    assert page.status_code == 403 and "Admin required" in page.text
    assert post.status_code == 403
    assert page.headers["cache-control"] == "no-store"
    assert _meta_count() == 0
    assert crypto.box() is None


async def test_without_login_the_page_redirects_to_login(admin):
    response = await _get("/admin/key")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


async def test_a_post_without_origin_is_refused(users, admin):
    cookie = _cookie(users, admin.user_id)
    page = await _get("/admin/key", headers=cookie)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as client:
        response = await client.post(
            "/admin/key",
            data={"key_ref": _key_ref(page.text), "key": _shown_key(page.text)},
            headers=cookie,
        )
    assert response.status_code == 403
    assert _meta_count() == 0


# ---------------------------------------------------------------------------
# The key steps
# ---------------------------------------------------------------------------


async def test_the_page_shows_a_new_key_once_never_cached(users, admin):
    cookie = _cookie(users, admin.user_id)
    first = await _get("/admin/key", headers=cookie)
    second = await _get("/admin/key", headers=cookie)

    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    assert first.headers["content-security-policy"].startswith("default-src 'self'")
    assert "<script" not in first.text
    key = _shown_key(first.text)
    assert len(crypto.parse_key(key)) == 32
    assert _shown_key(second.text) != key
    assert 'action="/admin/key"' in first.text and key not in _key_ref(first.text)
    assert _meta_count() == 0  # nothing is stored until the key is confirmed


async def test_a_wrong_pasted_key_is_400_and_shows_the_same_key(users, admin):
    cookie = _cookie(users, admin.user_id)
    page = await _get("/admin/key", headers=cookie)
    key, key_ref = _shown_key(page.text), _key_ref(page.text)

    for wrong in (crypto.generate_key(), "not a key", ""):
        response = await _post("/admin/key", {"key_ref": key_ref, "key": wrong}, headers=cookie)
        assert response.status_code == 400
        assert KEY_MISMATCH.replace("'", "&#39;") in response.text
        assert _shown_key(response.text) == key
        assert _key_ref(response.text) == key_ref

    assert _meta_count() == 0
    assert crypto.box() is None


async def test_an_expired_pending_key_restarts_with_a_new_key(users, admin, clock):
    cookie = _cookie(users, admin.user_id)
    page = await _get("/admin/key", headers=cookie)
    key = _shown_key(page.text)
    clock.now += timedelta(minutes=11)

    response = await _post(
        "/admin/key", {"key_ref": _key_ref(page.text), "key": key}, headers=cookie
    )

    assert response.status_code == 400
    assert KEY_EXPIRED in response.text
    assert _shown_key(response.text) != key
    assert _meta_count() == 0


async def test_another_admins_pending_key_is_not_accepted(users, admin):
    with closing(sqlite3.connect(_db())) as conn, conn:
        conn.execute(
            "INSERT INTO users (user_id, username, password_hash, totp_secret, role, state, "
            "created_at) VALUES ('a2', 'carol', 'h', NULL, 'ADMIN', 'ACTIVE', 'now')"
        )
    page = await _get("/admin/key", headers=_cookie(users, admin.user_id))
    response = await _post(
        "/admin/key",
        {"key_ref": _key_ref(page.text), "key": _shown_key(page.text)},
        headers=_cookie(users, "a2"),
    )
    assert response.status_code == 400 and KEY_EXPIRED in response.text
    assert _meta_count() == 0


async def test_completion_encrypts_totp_secrets_and_writes_the_check_value(users, admin, member):
    _checkpoint()
    assert SECRET.encode() in _db_bytes()  # the plaintext is in the file before
    cookie = _cookie(users, admin.user_id)
    page = await _get("/admin/key", headers=cookie)
    key = _shown_key(page.text)

    # Pasted from a password manager, with surrounding whitespace.
    done = await _post(
        "/admin/key", {"key_ref": _key_ref(page.text), "key": f"  {key}\n"}, headers=cookie
    )

    assert done.status_code == 200, done.text
    assert "The credentials key is set up" in done.text
    assert key not in done.text
    assert done.headers["cache-control"] == "no-store"
    key_bytes = crypto.parse_key(key)
    assert key_state(_db()) == "present" and verify_key(_db(), key_bytes)
    assert _meta_count() == 2
    stored = dict(_rows("SELECT user_id, totp_secret FROM users"))
    box = crypto.SecretBox(key_bytes)
    for user_id, secret in ((admin.user_id, SECRET), (member.user_id, MEMBER_SECRET)):
        assert stored[user_id].startswith(f"v1.{crypto.key_id(key_bytes)}.")
        assert box.decrypt(stored[user_id], totp_aad(user_id)) == secret
    data = _db_bytes()
    assert SECRET.encode() not in data and MEMBER_SECRET.encode() not in data
    # The key is loaded, and login with the TOTP code still works.
    holder = crypto.box()
    assert holder is not None and holder.key_id == crypto.key_id(key_bytes)
    login = await _post(
        "/login",
        {"username": "bob", "password": PASSWORD, "code": pyotp.TOTP(MEMBER_SECRET).at(NOW)},
    )
    assert login.status_code == 303


async def test_once_a_key_exists_the_page_and_a_second_completion_get_409(users, admin):
    cookie = _cookie(users, admin.user_id)
    first = await _get("/admin/key", headers=cookie)
    second = await _get("/admin/key", headers=cookie)
    done = await _post(
        "/admin/key",
        {"key_ref": _key_ref(first.text), "key": _shown_key(first.text)},
        headers=cookie,
    )
    assert done.status_code == 200
    check = _rows("SELECT value FROM meta WHERE key = 'credentials_key_check'")

    late = await _post(
        "/admin/key",
        {"key_ref": _key_ref(second.text), "key": _shown_key(second.text)},
        headers=cookie,
    )
    page = await _get("/admin/key", headers=cookie)

    assert late.status_code == 409 and "already exists" in late.text
    assert page.status_code == 409 and "Key: <code>" not in page.text
    assert _rows("SELECT value FROM meta WHERE key = 'credentials_key_check'") == check
    assert crypto.box().key_id == crypto.key_id(crypto.parse_key(_shown_key(first.text)))


async def test_a_completion_racing_another_gets_409(users, admin, monkeypatch):
    # The key is written by another request between the check and the transaction.
    from archie_orchestrator import admin_web

    cookie = _cookie(users, admin.user_id)
    first = await _get("/admin/key", headers=cookie)
    second = await _get("/admin/key", headers=cookie)
    admin_web.create_key(_db(), crypto.parse_key(_shown_key(first.text)))
    monkeypatch.setattr(admin_web, "key_state", lambda db: "none")

    late = await _post(
        "/admin/key",
        {"key_ref": _key_ref(second.text), "key": _shown_key(second.text)},
        headers=cookie,
    )

    assert late.status_code == 409
    assert verify_key(_db(), crypto.parse_key(_shown_key(first.text)))
    assert crypto.box() is None
