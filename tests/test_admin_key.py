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


@pytest.fixture(autouse=True)
def _no_credentials_key():
    """These tests start from the no-key state (plan 101): no key loaded."""
    from archie_orchestrator import crypto

    crypto.set_key(None)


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


def test_create_key_calls_on_commit_once_the_key_is_committed(users, admin):
    from archie_orchestrator import admin_web

    key = crypto.parse_key(crypto.generate_key())
    seen = []
    admin_web.create_key(_db(), key, on_commit=lambda: seen.append(key_state(_db())))
    assert seen == ["present"]


def test_a_failed_create_key_does_not_call_on_commit(users, admin):
    from archie_orchestrator import admin_web
    from archie_orchestrator.credential_store import KeyExistsError

    admin_web.create_key(_db(), crypto.parse_key(crypto.generate_key()))
    seen = []
    with pytest.raises(KeyExistsError):
        admin_web.create_key(
            _db(), crypto.parse_key(crypto.generate_key()), on_commit=lambda: seen.append(1)
        )
    assert seen == []


# ---------------------------------------------------------------------------
# Importing credentials.yaml, and the no-key state (plan 101 M3)
# ---------------------------------------------------------------------------

LEGACY = """\
bedrock:
  aws_access_key_id: AKIA-LEGACY
  aws_secret_access_key: bedrock-legacy-secret
  aws_session_token: bedrock-legacy-token
jira:
  email: alice@example.com
  token: jira-legacy-token
  cloud_id: c1
google:
  access_token: google-legacy-access
  refresh_token: google-legacy-refresh
  client_id: google-client
  client_secret: google-legacy-client-secret
mystery:
  key: mystery-legacy-value
"""


def _legacy_file(text: str = LEGACY):
    path = home_dir() / "credentials.yaml"
    path.write_text(text)
    path.chmod(0o600)
    path.with_name("credentials.yaml.lock").write_text("")
    return path


async def _complete(cookie: dict[str, str]):
    page = await _get("/admin/key", headers=cookie)
    key = _shown_key(page.text)
    done = await _post("/admin/key", {"key_ref": _key_ref(page.text), "key": key}, headers=cookie)
    return done, crypto.parse_key(key)


@pytest.fixture
def auth_service(monkeypatch):
    from archie_orchestrator.auth import AuthService
    from archie_shared.schemas import NexusConfig

    monkeypatch.setattr(app.state, "auth_service", AuthService(NexusConfig()), raising=False)


async def test_completion_imports_credentials_yaml_and_deletes_it(users, admin):
    """Plan 104 D10: every provider becomes a home row; google's client goes to oauth_clients."""
    from archie_orchestrator.credential_store import CredentialStore

    path = _legacy_file()
    done, key = await _complete(_cookie(users, admin.user_id))

    assert done.status_code == 200, done.text
    assert "were imported, and the file was deleted" in done.text
    assert not path.exists() and not path.with_name("credentials.yaml.lock").exists()
    rows = _rows("SELECT provider, kind, secret FROM credentials ORDER BY 1")
    assert [row[:2] for row in rows] == [
        ("bedrock", "static"),
        ("google", "oauth"),
        ("jira", "static"),
        ("mystery", "static"),
    ]
    assert all(row[2].startswith("v1.") and "legacy" not in row[2] for row in rows)
    store = CredentialStore(_db(), box_source=lambda: crypto.SecretBox(key))
    assert store.get("jira")["token"] == "jira-legacy-token"
    assert store.get("bedrock")["aws_secret_access_key"] == "bedrock-legacy-secret"
    assert store.get("mystery") == {"key": "mystery-legacy-value"}
    assert store.get("google") == {
        "access_token": "google-legacy-access",
        "refresh_token": "google-legacy-refresh",
    }
    client = store.oauth_client("google")
    assert (client.client_id, client.client_secret) == (
        "google-client",
        "google-legacy-client-secret",
    )
    _checkpoint()
    assert b"jira-legacy-token" not in _db_bytes()


async def test_an_unimportable_file_stores_nothing_and_is_kept(users, admin):
    path = _legacy_file("jira: {token: [unclosed\n")
    cookie = _cookie(users, admin.user_id)
    page = await _get("/admin/key", headers=cookie)
    key, key_ref = _shown_key(page.text), _key_ref(page.text)

    failed = await _post("/admin/key", {"key_ref": key_ref, "key": key}, headers=cookie)

    assert failed.status_code == 500
    assert "credentials.yaml" in failed.text and "unclosed" not in failed.text
    assert _shown_key(failed.text) == key  # the same key can be confirmed after a fix
    assert path.exists()
    assert _meta_count() == 0 and _rows("SELECT COUNT(*) FROM credentials") == [(0,)]
    assert _rows("SELECT totp_secret FROM users") == [(SECRET,)]  # rolled back too
    assert crypto.box() is None

    _legacy_file()  # fixed: the same key now completes and imports
    done = await _post("/admin/key", {"key_ref": key_ref, "key": key}, headers=cookie)
    assert done.status_code == 200 and not path.exists()


async def test_without_a_key_admin_pages_go_to_the_key_page(users, admin, auth_service):
    cookie = _cookie(users, admin.user_id)

    page = await _get("/", headers=cookie)
    htmx = await _get("/sessions", headers={**cookie, "HX-Request": "true"})
    auth_page = await _get("/auth", headers=cookie)
    key_page = await _get("/admin/key", headers=cookie)
    api = await _get("/api/auth/status", headers=cookie)

    assert (page.status_code, page.headers["location"]) == (303, "/admin/key")
    assert htmx.headers["hx-redirect"] == "/admin/key"
    assert auth_page.status_code == 303
    assert key_page.status_code == 200
    assert (api.status_code, api.json()) == (503, {"error": "credentials key not set up"})
    assert (await _get("/api/sessions", headers=cookie)).status_code == 200
    logout = await _post("/logout", {}, headers=cookie)
    assert logout.status_code == 303 and logout.headers["location"] != "/admin/key"


async def test_without_a_key_members_are_not_sent_to_the_key_page(users, member, auth_service):
    response = await _get("/", headers=_cookie(users, member.user_id))
    assert response.status_code == 200


async def test_once_the_key_is_set_up_pages_open_again(users, admin, auth_service):
    cookie = _cookie(users, admin.user_id)
    done, _ = await _complete(cookie)
    assert done.status_code == 200
    assert (await _get("/", headers=cookie)).status_code == 200
    assert (await _get("/api/auth/status", headers=cookie)).status_code == 200
