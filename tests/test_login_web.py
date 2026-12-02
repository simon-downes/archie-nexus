"""Setup, login and the access middleware over HTTP, with the real checks (plan 100 M1)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pyotp
import pytest
from archie_orchestrator import app as app_module
from archie_orchestrator import crypto
from archie_orchestrator.app import CallbackAccessFilter, app, lifespan
from archie_orchestrator.auth import AuthService
from archie_orchestrator.credential_store import verify_key, write_key_check
from archie_orchestrator.login_state import LoginState, login_state
from archie_orchestrator.login_web import CODE_FAILED, KEY_EXPIRED, KEY_MISMATCH, LOGIN_FAILED
from archie_orchestrator.store import db_path
from archie_orchestrator.users import UserStore, hash_password
from archie_shared.config import ConfigError, home_dir
from archie_shared.schemas import NexusConfig, load_nexus_config
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.credential_fakes import TEST_KEY
from tests.session_fakes import SID, FakeRuntime, record, serve, use_runtime


@pytest.fixture(autouse=True)
def _no_credentials_key():
    """These tests start from the no-key state of a fresh install (plan 101)."""
    crypto.set_key(None)


pytestmark = pytest.mark.real_auth

NOW = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)
BASE = "http://127.0.0.1:7600"
WS_BASE = "ws://127.0.0.1:7600"
COOKIE = "archie_login_7600"
PASSWORD = "correct horse battery"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
THIRTY_DAYS = 30 * 86400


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
    """A tracker over a migrated ``archie.db``, as the lifespan would leave it."""
    app.state.start_time = datetime.now(UTC)
    with serve(app) as tracker:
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


async def _get(path: str, **kwargs):
    async with _client() as client:
        return await client.get(path, **kwargs)


async def _post(path: str, data: dict, **kwargs):
    async with _client() as client:
        return await client.post(path, data=data, **kwargs)


def _code(secret: str = SECRET, when: datetime = NOW) -> str:
    return pyotp.TOTP(secret).at(when)


def _rows(sql: str, params=()):
    with closing(sqlite3.connect(db_path(home_dir()))) as conn:
        return conn.execute(sql, params).fetchall()


def _session_count() -> int:
    return _rows("SELECT COUNT(*) FROM user_sessions")[0][0]


def _cookie_value(response) -> str:
    match = re.search(rf"{COOKIE}=([^;]+)", response.headers["set-cookie"])
    assert match, response.headers.get("set-cookie")
    return match.group(1)


def _field(html: str, name: str) -> str:
    match = re.search(rf'name="{name}" value="([^"]*)"', html)
    assert match, f"no {name} field"
    return match.group(1)


def _secret(html: str) -> str:
    match = re.search(r"Key: <code>([A-Z2-7]+)</code>", html)
    assert match, "no secret shown"
    return match.group(1)


async def _login(username="alice", password=PASSWORD, code=None, next_url="/"):
    return await _post(
        "/login",
        {"username": username, "password": password, "code": code or _code(), "next": next_url},
    )


def _token_for(users: UserStore, user_id: str, days: int = 30) -> str:
    return users.create_session(user_id, "test", days, now=NOW)


# ---------------------------------------------------------------------------
# The setup gate
# ---------------------------------------------------------------------------


async def test_without_an_admin_pages_go_to_setup_and_the_api_says_setup_required(tracker):
    page = await _get("/")
    login = await _get("/login?next=/sessions")
    api = await _get("/api/sessions")
    htmx = await _get("/sessions", headers={"HX-Request": "true"})
    events = await _get(f"/sessions/{SID}/live", headers={"Accept": "text/event-stream"})

    assert (page.status_code, page.headers["location"]) == (303, "/setup")
    assert (login.status_code, login.headers["location"]) == (303, "/setup")
    assert (api.status_code, api.json()) == (401, {"error": "setup required"})
    assert (htmx.status_code, htmx.headers["hx-redirect"]) == (401, "/setup")
    assert events.status_code == 401


async def test_a_token_is_not_accepted_before_setup(users):
    # A row inserted before any admin exists (say, by hand) doesn't get past the gate.
    token = _token_for(users, "someone")
    response = await _get("/api/sessions", headers={"Authorization": f"Bearer {token}"})
    assert (response.status_code, response.json()) == (401, {"error": "setup required"})


async def test_the_lifespan_prints_the_setup_url_to_stderr_and_not_to_the_log(capsys, caplog):
    app.state.login_state = None
    with (
        use_runtime(app, FakeRuntime()),
        patch("archie_orchestrator.app.config_source.get", return_value=NexusConfig()),
        # Keep the lifespan's log handler off capsys's stream, which closes after the test.
        patch("archie_orchestrator.app.configure_logging"),
        caplog.at_level(logging.DEBUG),
    ):
        async with lifespan(app):
            token = login_state(app).setup_token

    assert token
    err = capsys.readouterr().err
    assert f"Setup required: open http://127.0.0.1:7600/setup?token={token}" in err
    assert not [r for r in caplog.records if token in r.getMessage()]


async def test_the_lifespan_prints_nothing_once_an_admin_exists(admin, capsys):
    with (
        use_runtime(app, FakeRuntime()),
        patch("archie_orchestrator.app.config_source.get", return_value=NexusConfig()),
        patch("archie_orchestrator.app.configure_logging"),
    ):
        async with lifespan(app):
            assert login_state(app).setup_token is None
    assert "Setup required" not in capsys.readouterr().err


async def test_the_setup_url_uses_public_url(tracker, capsys):
    (home_dir() / "config.yaml").write_text(
        "orchestrator:\n  profiles:\n    default:\n      public_url: https://archie.example/\n"
    )
    response = await _get("/setup")
    assert response.status_code == 403
    token = login_state(app).setup_token
    assert f"open https://archie.example/setup?token={token}" in capsys.readouterr().err


async def test_get_setup_without_a_current_token_prints_one_and_refuses(tracker, capsys):
    response = await _get("/setup?token=guess")
    token = login_state(app).setup_token
    assert response.status_code == 403
    assert "archie serve" in response.text
    assert f"open {BASE}/setup?token={token}" in capsys.readouterr().err
    # Once per token: asking again prints nothing new.
    await _get("/setup")
    assert "Setup required" not in capsys.readouterr().err

    form = await _get(f"/setup?token={token}")
    assert form.status_code == 200
    assert _field(form.text, "token") == token
    assert form.headers["content-security-policy"].startswith("default-src 'self'")
    assert "<script" not in form.text


# ---------------------------------------------------------------------------
# The setup flow
# ---------------------------------------------------------------------------


def _setup_token() -> str:
    state = app.state.login_state
    state.setup_token = "setup-token-for-tests"
    return state.setup_token


def _shown_key(html: str) -> str:
    match = re.search(r"Key: <code>([A-Za-z0-9_-]{43})</code>", html)
    assert match, "no credentials key shown"
    return match.group(1)


def _meta_rows() -> list:
    return _rows("SELECT key FROM meta WHERE key LIKE 'credentials_key%' ORDER BY key")


async def _show_key(token: str):
    page = await _get(f"/setup?token={token}")
    assert page.status_code == 200, page.text
    return page


async def _paste_key(token: str, key_ref: str, key: str):
    return await _post("/setup/key", {"token": token, "key_ref": key_ref, "key": key})


async def _confirmed_key_ref(token: str) -> str:
    """Walk the key step (show the key, paste it back) and return the key reference."""
    page = await _show_key(token)
    key_ref = _field(page.text, "key_ref")
    confirmed = await _paste_key(token, key_ref, _shown_key(page.text))
    assert confirmed.status_code == 200, confirmed.text
    assert _field(confirmed.text, "key_ref") == key_ref
    return key_ref


async def _start_setup(
    token: str, username="alice", password=PASSWORD, password2=None, key_ref: str | None = None
):
    if key_ref is None:
        key_ref = await _confirmed_key_ref(token)
    return await _post(
        "/setup",
        {
            "token": token,
            "key_ref": key_ref,
            "username": username,
            "password": password,
            "password2": password if password2 is None else password2,
        },
    )


async def _finish_setup(enrol, code: str | None = None):
    return await _post(
        "/setup/enrol",
        {
            "enrolment": _field(enrol.text, "enrolment"),
            "key_ref": _field(enrol.text, "key_ref"),
            "code": code or _code(_secret(enrol.text)),
        },
    )


async def test_setup_with_a_wrong_token_is_403_and_creates_no_user(tracker):
    _setup_token()
    response = await _start_setup("wrong", key_ref="x")
    assert response.status_code == 403
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]
    assert (await _paste_key("wrong", "x", "y")).status_code == 403


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"password": "short"}, "12 to 1,024 characters"),
        ({"password2": PASSWORD + "!"}, "don&#39;t match"),
        ({"username": "bad name"}, "letters, digits"),
        ({"username": "<script>"}, "letters, digits"),
    ],
)
async def test_setup_form_errors_are_400(tracker, fields, message):
    token = _setup_token()
    key_ref = await _confirmed_key_ref(token)
    response = await _start_setup(token, key_ref=key_ref, **fields)
    assert response.status_code == 400
    assert message in response.text
    assert "<script>" not in response.text  # the username is escaped
    assert _field(response.text, "key_ref") == key_ref  # the re-render keeps the key
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]


async def test_setup_with_a_wrong_code_is_400_and_creates_no_user(tracker):
    enrol = await _start_setup(_setup_token())
    key_ref = _field(enrol.text, "key_ref")
    response = await _finish_setup(enrol, _code(_secret(enrol.text), NOW - timedelta(minutes=5)))
    assert response.status_code == 400
    assert CODE_FAILED.replace("'", "&#39;") in response.text
    assert _field(response.text, "key_ref") == key_ref
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]
    assert _meta_rows() == []


async def test_setup_creates_the_admin_owns_sessions_and_logs_in(tracker):
    tracker.store.save(record(SID))
    token = _setup_token()

    page = await _show_key(token)
    key_text = _shown_key(page.text)
    key_ref = _field(page.text, "key_ref")
    confirmed = await _paste_key(token, key_ref, f"  {key_text}\n")  # whitespace is fine
    enrol = await _start_setup(token, key_ref=key_ref)
    assert enrol.status_code == 200
    assert "<svg" in enrol.text and "no-store" in enrol.headers["cache-control"]
    assert confirmed.status_code == 200 and "no-store" in confirmed.headers["cache-control"]
    assert _field(enrol.text, "key_ref") == key_ref
    secret = _secret(enrol.text)
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]  # nothing until the code
    assert _meta_rows() == [] and crypto.box() is None

    done = await _finish_setup(enrol)

    assert (done.status_code, done.headers["location"]) == (303, "/")
    [(user_id, username, password_hash, totp_secret, role, state)] = _rows(
        "SELECT user_id, username, password_hash, totp_secret, role, state FROM users"
    )
    assert (username, role, state) == ("alice", "ADMIN", "ACTIVE")
    assert password_hash.startswith("$argon2id$")
    # The key check value and the TOTP secret are stored under the shown key, which is loaded.
    key = crypto.parse_key(key_text)
    assert totp_secret.startswith(f"v1.{crypto.key_id(key)}.") and secret not in totp_secret
    assert crypto.SecretBox(key).decrypt(totp_secret, crypto.totp_aad(user_id)) == secret
    assert _meta_rows() == [("credentials_key_check",), ("credentials_key_id",)]
    assert verify_key(db_path(home_dir()), key)
    assert crypto.box() is not None and crypto.box().key_id == crypto.key_id(key)
    assert key_text not in done.headers["location"]
    assert _rows("SELECT owner_id FROM sessions") == [(user_id,)]
    cookie = _cookie_value(done)
    assert _rows(
        "SELECT user_id FROM user_sessions WHERE token_hash = ?",
        (hashlib.sha256(cookie.encode()).hexdigest(),),
    ) == [(user_id,)]
    # The setup token is spent, and the cookie works.
    assert login_state(app).setup_token is None
    assert login_state(app).pending_keys == {}
    assert (await _start_setup(token, username="mallory", key_ref=key_ref)).status_code == 403
    assert (await _get(f"/setup?token={token}")).status_code == 403
    page = await _get("/", headers={"Cookie": f"{COOKIE}={cookie}"})
    assert page.status_code == 200
    # A later login with the TOTP code works through the encrypted secret.
    app.state.login_state.clock.advance(seconds=30)
    assert (await _login(code=_code(secret, NOW + timedelta(seconds=30)))).status_code == 303


LEGACY = """\
openai:
  api_key: sk-legacy-openai
github:
  personal_token: gh-legacy-personal
  work_token: gh-legacy-work
"""


async def test_setup_imports_credentials_yaml_for_the_new_admin_and_deletes_it(tracker):
    """Plan 101 D10, D19: the import joins the setup transaction."""
    from archie_orchestrator.credential_store import CredentialStore

    path = home_dir() / "credentials.yaml"
    path.write_text(LEGACY)
    path.chmod(0o600)
    token = _setup_token()
    page = await _show_key(token)
    key = crypto.parse_key(_shown_key(page.text))
    key_ref = _field(page.text, "key_ref")
    await _paste_key(token, key_ref, _shown_key(page.text))
    enrol = await _start_setup(token, key_ref=key_ref)

    done = await _finish_setup(enrol)

    assert done.status_code == 303
    [(user_id,)] = _rows("SELECT user_id FROM users")
    assert _rows("SELECT scope, owner_id, provider FROM credentials ORDER BY provider") == [
        ("USER", user_id, "github"),
        ("SYSTEM", "", "openai"),
    ]
    store = CredentialStore(db_path(home_dir()), box_source=lambda: crypto.SecretBox(key))
    assert store.get("github", user_id)["work_token"] == "gh-legacy-work"
    assert store.get("openai", None) == {"api_key": "sk-legacy-openai"}
    assert not path.exists()


async def test_an_unimportable_file_fails_setup_and_stores_nothing(tracker):
    path = home_dir() / "credentials.yaml"
    path.write_text("github: [not, a, mapping\n")
    enrol = await _start_setup(_setup_token())

    failed = await _finish_setup(enrol)

    assert failed.status_code == 500 and "credentials.yaml" in failed.text
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]
    assert _meta_rows() == [] and _rows("SELECT COUNT(*) FROM credentials") == [(0,)]
    assert path.exists() and crypto.box() is None
    # Fixed, the same enrolment completes.
    path.write_text(LEGACY)
    done = await _finish_setup(failed)
    assert done.status_code == 303 and not path.exists()


async def test_get_setup_shows_a_generated_key_once_per_page(tracker):
    token = _setup_token()
    first = await _show_key(token)
    second = await _show_key(token)

    assert "no-store" in first.headers["cache-control"]
    assert 'action="/setup/key"' in first.text and 'autocomplete="off"' in first.text
    assert _field(first.text, "token") == token
    assert _shown_key(first.text) != _shown_key(second.text)
    assert _field(first.text, "key_ref") != _field(second.text, "key_ref")
    assert crypto.parse_key(_shown_key(first.text))  # a valid key
    assert _meta_rows() == [] and crypto.box() is None


@pytest.mark.parametrize("pasted", ["other", "", "AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA"])
async def test_a_wrong_pasted_key_is_400_shows_the_same_key_and_stores_nothing(tracker, pasted):
    token = _setup_token()
    page = await _show_key(token)
    key_ref = _field(page.text, "key_ref")

    response = await _paste_key(token, key_ref, pasted)

    assert response.status_code == 400
    assert KEY_MISMATCH.replace("'", "&#39;") in response.text
    assert _shown_key(response.text) == _shown_key(page.text)
    assert _field(response.text, "key_ref") == key_ref
    assert "no-store" in response.headers["cache-control"]
    assert _meta_rows() == [] and crypto.box() is None
    # The key isn't confirmed, so the admin step can't be reached with it.
    skipped = await _start_setup(token, key_ref=key_ref)
    assert (skipped.status_code, skipped.headers["location"]) == (303, "/setup")


async def test_an_expired_setup_key_is_replaced_by_a_new_one(tracker):
    token = _setup_token()
    page = await _show_key(token)
    app.state.login_state.clock.advance(minutes=11)

    response = await _paste_key(token, _field(page.text, "key_ref"), _shown_key(page.text))

    assert response.status_code == 400
    assert KEY_EXPIRED in response.text
    assert _shown_key(response.text) != _shown_key(page.text)
    assert _field(response.text, "key_ref") != _field(page.text, "key_ref")
    assert _meta_rows() == []


async def test_an_abandoned_setup_stores_nothing(tracker):
    token = _setup_token()
    enrol = await _start_setup(token)
    assert enrol.status_code == 200
    # The browser goes away here: no code is entered.
    assert _meta_rows() == []
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]
    assert crypto.box() is None


@pytest.mark.parametrize("case", ["missing", "unknown", "expired"])
async def test_the_admin_step_without_a_confirmed_key_returns_to_setup(tracker, case):
    token = _setup_token()
    key_ref = await _confirmed_key_ref(token)
    if case == "missing":
        key_ref = ""
    elif case == "unknown":
        key_ref = "made-up"
    else:
        app.state.login_state.clock.advance(minutes=11)

    response = await _start_setup(token, key_ref=key_ref)

    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]


@pytest.mark.parametrize("case", ["missing", "other", "expired"])
async def test_enrolment_without_its_key_returns_to_setup_and_stores_nothing(tracker, case):
    token = _setup_token()
    enrol = await _start_setup(token)
    other_ref = await _confirmed_key_ref(token)
    fields = {
        "enrolment": _field(enrol.text, "enrolment"),
        "key_ref": _field(enrol.text, "key_ref"),
        "code": _code(_secret(enrol.text)),
    }
    if case == "missing":
        del fields["key_ref"]
    elif case == "other":
        fields["key_ref"] = other_ref  # another confirmed key: not the one shown with it
    else:
        app.state.login_state.pending_keys[fields["key_ref"]].expires_at = NOW

    response = await _post("/setup/enrol", fields)

    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]
    assert _meta_rows() == [] and crypto.box() is None


async def test_a_taken_username_at_setup_keeps_the_key(tracker):
    _rows_write(
        "INSERT INTO users VALUES ('u2', 'alice', 'h', NULL, 'MEMBER', 'DISABLED', '2026-01-01')"
    )
    token = _setup_token()
    key_ref = await _confirmed_key_ref(token)

    response = await _start_setup(token, key_ref=key_ref)

    assert response.status_code == 400 and "That username is taken." in response.text
    assert _field(response.text, "key_ref") == key_ref
    assert _field(response.text, "token") == token
    assert _meta_rows() == []


async def test_a_username_taken_during_enrolment_keeps_the_key_and_stores_nothing(tracker):
    token = _setup_token()
    enrol = await _start_setup(token)
    key_ref = _field(enrol.text, "key_ref")
    _rows_write(
        "INSERT INTO users VALUES ('u2', 'alice', 'h', NULL, 'MEMBER', 'DISABLED', '2026-01-01')"
    )

    response = await _finish_setup(enrol)

    assert response.status_code == 400 and "That username is taken." in response.text
    assert _field(response.text, "key_ref") == key_ref
    assert _meta_rows() == [] and crypto.box() is None
    # The same key carries on with another name.
    retry = await _start_setup(token, username="alice2", key_ref=key_ref)
    assert retry.status_code == 200
    assert (await _finish_setup(retry)).status_code == 303
    assert len(_meta_rows()) == 2


async def test_setup_skips_the_key_step_when_a_key_already_exists(tracker):
    # Setup reopens with no active admin left; the key from serve stays in use.
    key = bytes(range(32))
    with closing(sqlite3.connect(db_path(home_dir()))) as conn, conn:
        write_key_check(conn, crypto.SecretBox(key))
    crypto.set_key(key)
    token = _setup_token()

    form = await _get(f"/setup?token={token}")
    assert form.status_code == 200 and 'action="/setup"' in form.text
    assert 'name="key_ref"' not in form.text
    enrol = await _start_setup(token, key_ref="")
    assert enrol.status_code == 200
    done = await _post(
        "/setup/enrol",
        {"enrolment": _field(enrol.text, "enrolment"), "code": _code(_secret(enrol.text))},
    )

    assert done.status_code == 303
    [(totp_secret,)] = _rows("SELECT totp_secret FROM users")
    assert totp_secret.startswith(f"v1.{crypto.key_id(key)}.")
    assert verify_key(db_path(home_dir()), key)


async def test_two_enrolments_from_one_token_make_one_admin(tracker):
    token = _setup_token()
    first = await _start_setup(token, username="alice")
    second = await _start_setup(token, username="bob")

    clock = app.state.login_state.clock
    done = await _finish_setup(first)
    clock.advance(seconds=30)
    late = await _finish_setup(second, _code(_secret(second.text), clock.now))

    assert done.status_code == 303
    assert late.status_code == 403
    assert _rows("SELECT username FROM users") == [("alice",)]


async def test_the_setup_race_is_closed_in_the_store(tracker, monkeypatch):
    # Both enrolments pass the handler's early check; the store's re-check stops the second.
    token = _setup_token()
    first = await _start_setup(token, username="alice")
    second = await _start_setup(token, username="bob")
    state = app.state.login_state
    second_id = _field(second.text, "enrolment")
    second_ref = _field(second.text, "key_ref")
    pending = state.enrolments[second_id]
    pending_key = state.pending_keys[second_ref]
    assert (await _finish_setup(first)).status_code == 303
    first_check = _rows("SELECT value FROM meta WHERE key = 'credentials_key_check'")
    # As if it raced past close_setup.
    state.enrolments[second_id] = pending
    state.pending_keys[second_ref] = pending_key
    monkeypatch.setattr("archie_orchestrator.login_web._has_active_admin", _never)

    late = await _post(
        "/setup/enrol",
        {"enrolment": second_id, "key_ref": second_ref, "code": _code(pending.totp_secret)},
    )

    assert late.status_code == 403
    assert _rows("SELECT username FROM users") == [("alice",)]
    # The first admin's key stays; the second key wasn't stored or loaded.
    assert _rows("SELECT value FROM meta WHERE key = 'credentials_key_check'") == first_check
    assert crypto.box().key_id != crypto.key_id(pending_key.key)


async def _never(state) -> bool:
    return False


async def test_an_expired_setup_enrolment_returns_to_setup(tracker):
    enrol = await _start_setup(_setup_token())
    app.state.login_state.clock.advance(minutes=11)
    response = await _finish_setup(enrol)
    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]


async def test_setup_is_refused_once_an_admin_exists(admin):
    token = _setup_token()
    assert (await _get(f"/setup?token={token}")).status_code == 403
    assert (await _paste_key(token, "x", "y")).status_code == 403
    assert (await _start_setup(token, username="bob", key_ref="")).status_code == 403
    assert (await _post("/setup/enrol", {"enrolment": "x", "code": "123456"})).status_code == 403


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------


async def test_login_sets_the_cookie_and_creates_a_user_session(admin):
    form = await _get("/login?next=/sessions")
    assert form.status_code == 200
    assert _field(form.text, "next") == "/sessions"

    response = await _login(
        next_url="/sessions?q=a",
    )

    assert (response.status_code, response.headers["location"]) == (303, "/sessions?q=a")
    header = response.headers["set-cookie"]
    assert header.startswith(f"{COOKIE}=archie_")
    for attribute in ("HttpOnly", "Path=/", "SameSite=lax", "Secure", f"Max-Age={THIRTY_DAYS}"):
        assert attribute in header
    cookie = _cookie_value(response)
    [(user_id, label, created, expires)] = _rows(
        "SELECT user_id, label, created_at, expires_at FROM user_sessions WHERE token_hash = ?",
        (hashlib.sha256(cookie.encode()).hexdigest(),),
    )
    assert user_id == admin.user_id
    assert label.startswith("Browser: ")
    assert (created, expires) == ("2026-07-01T12:00:00+00:00", "2026-07-31T12:00:00+00:00")


async def test_user_session_days_sets_the_expiry(admin):
    (home_dir() / "config.yaml").write_text("orchestrator:\n  user_session_days: 2\n")
    response = await _login()
    assert "Max-Age=172800" in response.headers["set-cookie"]
    assert _rows("SELECT expires_at FROM user_sessions") == [("2026-07-03T12:00:00+00:00",)]


def test_user_session_days_must_be_positive(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("orchestrator:\n  user_session_days: 0\n")
    with pytest.raises(ConfigError):
        load_nexus_config(path)
    assert NexusConfig().orchestrator.user_session_days == 30


@pytest.mark.parametrize(
    "next_url",
    ["//evil.example", "/\\evil.example", "https://evil.example", "/\t/evil.example", "", "evil"],
)
async def test_next_outside_the_site_goes_to_the_root(admin, next_url):
    response = await _login(next_url=next_url)
    assert (response.status_code, response.headers["location"]) == (303, "/")


async def test_login_page_drops_an_unsafe_next(admin):
    form = await _get("/login", params={"next": "//evil.example"})
    assert _field(form.text, "next") == "/"


async def test_login_pages_keep_the_origin_on_form_posts(admin):
    # ``no-referrer`` makes browsers send ``Origin: null`` on form POSTs, which the
    # Origin check refuses; ``same-origin`` keeps the Origin and still keeps the setup
    # token out of cross-site Referers.
    page = await _get("/login")
    assert '<meta name="referrer" content="same-origin">' in page.text
    assert "no-referrer" not in page.text


@pytest.mark.parametrize(
    "case", ["unknown user", "wrong password", "wrong code", "no code", "disabled"]
)
async def test_login_failures_share_one_message_and_create_no_session(admin, case):
    fields = {}
    if case == "unknown user":
        fields["username"] = "mallory"
    elif case == "wrong password":
        fields["password"] = PASSWORD + "x"
    elif case == "wrong code":
        fields["code"] = _code(when=NOW - timedelta(minutes=2))
    elif case == "no code":
        fields["code"] = " "
    else:
        # Another user: disabling the only admin would reopen setup instead.
        _rows_write(
            "INSERT INTO users VALUES ('u2', 'bob', ?, ?, 'MEMBER', 'DISABLED', '2026-01-01')",
            (hash_password(PASSWORD), SECRET),
        )
        fields["username"] = "bob"

    response = await _login(**fields)

    assert response.status_code == 400
    assert LOGIN_FAILED in response.text
    assert "set-cookie" not in response.headers
    assert _session_count() == 0


async def test_a_replayed_code_is_refused(admin):
    assert (await _login()).status_code == 303
    replay = await _login()
    assert replay.status_code == 400
    assert LOGIN_FAILED in replay.text
    # An earlier step than the last accepted one is a replay too.
    earlier = await _login(code=_code(when=NOW - timedelta(seconds=30)))
    assert earlier.status_code == 400
    assert _session_count() == 1
    # The next step is accepted.
    app.state.login_state.clock.advance(seconds=30)
    assert (await _login(code=_code(when=NOW + timedelta(seconds=30)))).status_code == 303


async def test_login_is_case_insensitive_on_the_username(admin):
    assert (await _login(username="ALICE")).status_code == 303


def _rows_write(sql: str, params=()) -> None:
    with closing(sqlite3.connect(db_path(home_dir()))) as conn, conn:
        conn.execute(sql, params)


async def test_a_user_without_a_secret_enrols_before_a_session_exists(admin):
    _rows_write("UPDATE users SET totp_secret = NULL")

    enrol = await _post(
        "/login", {"username": "alice", "password": PASSWORD, "code": "", "next": "/brain"}
    )

    assert enrol.status_code == 200
    assert "set-cookie" not in enrol.headers
    assert _session_count() == 0
    enrolment = _field(enrol.text, "enrolment")
    secret = _secret(enrol.text)
    wrong = await _post("/login/enrol", {"enrolment": enrolment, "code": "000000"})
    assert wrong.status_code == 400 and _session_count() == 0

    done = await _post("/login/enrol", {"enrolment": enrolment, "code": _code(secret)})

    assert (done.status_code, done.headers["location"]) == (303, "/brain")
    assert _rows("SELECT totp_secret FROM users") == [(secret,)]
    assert _session_count() == 1
    assert f"{COOKIE}=" in done.headers["set-cookie"]


async def test_a_second_login_enrolment_cannot_replace_an_enrolled_secret(admin):
    # After an MFA reset two enrolments can be pending for one user (two tabs, or the user
    # and someone holding the password). Whoever finishes second must not take over MFA.
    _rows_write("UPDATE users SET totp_secret = NULL")
    first = await _login(code="")
    second = await _login(code="")
    first_secret, second_secret = _secret(first.text), _secret(second.text)
    assert first_secret != second_secret

    done = await _post(
        "/login/enrol", {"enrolment": _field(first.text, "enrolment"), "code": _code(first_secret)}
    )
    assert done.status_code == 303
    # A later TOTP step, so the replay check can't be what refuses the second enrolment.
    app.state.login_state.clock.advance(seconds=30)
    late = await _post(
        "/login/enrol",
        {
            "enrolment": _field(second.text, "enrolment"),
            "code": _code(second_secret, NOW + timedelta(seconds=30)),
        },
    )

    assert late.status_code == 400 and LOGIN_FAILED in late.text
    assert "set-cookie" not in late.headers
    assert _session_count() == 1
    assert _rows("SELECT totp_secret FROM users") == [(first_secret,)]


async def test_a_user_without_a_secret_still_needs_the_password(admin):
    _rows_write("UPDATE users SET totp_secret = NULL")
    response = await _login(password="wrong password!!", code="")
    assert response.status_code == 400 and LOGIN_FAILED in response.text


# ---------------------------------------------------------------------------
# TOTP secrets and the credentials key (plan 101)
# ---------------------------------------------------------------------------

KEY = bytes(range(32))


async def _enrol_by_login() -> str:
    """Enrol alice (whose secret is NULL) through /login and return the new secret."""
    enrol = await _login(code="")
    secret = _secret(enrol.text)
    done = await _post(
        "/login/enrol", {"enrolment": _field(enrol.text, "enrolment"), "code": _code(secret)}
    )
    assert done.status_code == 303
    return secret


async def test_without_a_key_enrolment_stores_plaintext_and_login_works(admin):
    _rows_write("UPDATE users SET totp_secret = NULL")
    secret = await _enrol_by_login()
    assert _rows("SELECT totp_secret FROM users") == [(secret,)]

    app.state.login_state.clock.advance(seconds=30)
    when = NOW + timedelta(seconds=30)
    assert (await _login(code=_code(secret, when))).status_code == 303


async def test_enrolment_while_a_key_is_being_set_up_is_a_retryable_error(admin):
    _rows_write("UPDATE users SET totp_secret = NULL")
    with closing(sqlite3.connect(db_path(home_dir()))) as conn, conn:
        write_key_check(conn, crypto.SecretBox(KEY))  # the key exists; not loaded yet
    enrol = await _login(code="")
    enrolment = _field(enrol.text, "enrolment")
    secret = _secret(enrol.text)

    refused = await _post("/login/enrol", {"enrolment": enrolment, "code": _code(secret)})

    assert refused.status_code == 503
    assert "credentials key is being set up" in refused.text
    assert _rows("SELECT totp_secret FROM users") == [(None,)]
    assert _session_count() == 0
    # Once the key is loaded the same enrolment completes with the next code.
    crypto.set_key(KEY)
    app.state.login_state.clock.advance(seconds=30)
    done = await _post(
        "/login/enrol",
        {"enrolment": enrolment, "code": _code(secret, NOW + timedelta(seconds=30))},
    )
    assert done.status_code == 303
    [(stored,)] = _rows("SELECT totp_secret FROM users")
    assert stored.startswith("v1.")


async def test_with_a_key_enrolment_stores_ciphertext_and_login_works(admin):
    crypto.set_key(KEY)
    _rows_write("UPDATE users SET totp_secret = NULL")
    secret = await _enrol_by_login()

    [(stored,)] = _rows("SELECT totp_secret FROM users")
    assert stored.startswith(f"v1.{crypto.key_id(KEY)}.") and secret not in stored
    app.state.login_state.clock.advance(seconds=30)
    when = NOW + timedelta(seconds=30)
    assert (await _login(code=_code(secret, when))).status_code == 303


async def test_a_plaintext_secret_still_logs_in_after_a_key_is_loaded(admin):
    assert _rows("SELECT totp_secret FROM users") == [(SECRET,)]
    crypto.set_key(KEY)
    assert (await _login()).status_code == 303


async def test_an_undecryptable_secret_fails_login_closed(admin, users):
    crypto.set_key(KEY)
    _rows_write("UPDATE users SET totp_secret = NULL")
    users.set_totp_secret(admin.user_id, SECRET)
    token = _token_for(users, admin.user_id)
    crypto.set_key(None)  # the key isn't loaded: the stored value can't be read

    response = await _login()
    assert response.status_code == 400 and LOGIN_FAILED in response.text
    # A login token doesn't use the secret, so it keeps working.
    page = await _get("/api/sessions", headers={"Authorization": f"Bearer {token}"})
    assert page.status_code == 200


async def test_an_expired_login_enrolment_returns_to_login(admin):
    _rows_write("UPDATE users SET totp_secret = NULL")
    enrol = await _login(code="")
    app.state.login_state.clock.advance(minutes=11)
    response = await _post(
        "/login/enrol",
        {"enrolment": _field(enrol.text, "enrolment"), "code": _code(_secret(enrol.text))},
    )
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    assert _rows("SELECT totp_secret FROM users") == [(None,)]


async def test_a_setup_enrolment_id_does_not_work_for_login(tracker):
    enrol = await _start_setup(_setup_token())
    response = await _post(
        "/login/enrol",
        {"enrolment": _field(enrol.text, "enrolment"), "code": _code(_secret(enrol.text))},
    )
    # No admin yet, so /login/enrol sends the browser to setup and creates nothing.
    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert _rows("SELECT COUNT(*) FROM users") == [(0,)]


def test_an_enrolment_is_found_only_for_its_own_kind():
    state = LoginState(clock=lambda: NOW)
    login_id = state.add_enrolment("login", totp_secret=SECRET, user_id="u1")
    setup_id = state.add_enrolment("setup", totp_secret=SECRET, username="alice")

    assert state.enrolment(login_id, "setup") is None
    assert state.enrolment(setup_id, "login") is None
    assert state.enrolment(login_id, "login").user_id == "u1"
    assert state.enrolment(setup_id, "setup").username == "alice"


async def test_an_oversized_form_is_refused(admin):
    response = await _post("/login", {"username": "alice", "password": "x" * 20000})
    assert response.status_code == 400
    assert _session_count() == 0


# ---------------------------------------------------------------------------
# Using the token
# ---------------------------------------------------------------------------


async def test_a_valid_cookie_opens_pages_and_the_api(admin, users):
    crypto.set_key(TEST_KEY)  # without a key an admin's pages go to /admin/key
    token = _token_for(users, admin.user_id)
    cookie = {"Cookie": f"{COOKIE}={token}"}
    assert (await _get("/", headers=cookie)).status_code == 200
    assert (await _get("/api/sessions", headers=cookie)).status_code == 200


async def test_a_valid_bearer_opens_the_api(admin, users):
    token = _token_for(users, admin.user_id)
    response = await _get("/api/sessions", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


async def test_a_bearer_does_not_open_pages(admin, users):
    token = _token_for(users, admin.user_id)
    response = await _get("/", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 303


async def test_an_expired_token_is_401_and_its_row_is_deleted(admin, users):
    token = _token_for(users, admin.user_id, days=1)
    app.state.login_state.clock.advance(days=1)
    response = await _get("/api/sessions", headers={"Authorization": f"Bearer {token}"})
    assert (response.status_code, response.json()) == (401, {"error": "login required"})
    assert _session_count() == 0


async def test_a_disabled_user_with_a_valid_cookie_is_refused(admin, users):
    member = "m1"
    _rows_write(
        "INSERT INTO users VALUES (?, 'bob', 'h', NULL, 'MEMBER', 'DISABLED', '2026-01-01')",
        (member,),
    )
    token = _token_for(users, member)
    page = await _get("/", headers={"Cookie": f"{COOKIE}={token}"})
    api = await _get("/api/sessions", headers={"Authorization": f"Bearer {token}"})
    assert page.status_code == 303 and page.headers["location"].startswith("/login")
    assert api.status_code == 401


@pytest.mark.parametrize("header", ["Bearer archie_unknown", "Bearer ", "Basic abc", "archie_x"])
async def test_an_unknown_or_malformed_bearer_is_401(admin, header):
    response = await _get("/api/sessions", headers={"Authorization": header})
    assert (response.status_code, response.json()) == (401, {"error": "login required"})


async def test_an_invalid_bearer_wins_over_a_valid_cookie(admin, users):
    token = _token_for(users, admin.user_id)
    response = await _get(
        "/api/sessions",
        headers={"Authorization": "Bearer archie_wrong", "Cookie": f"{COOKIE}={token}"},
    )
    assert response.status_code == 401


async def test_a_non_bearer_authorization_wins_over_a_valid_cookie(admin, users):
    # D17: on the API an Authorization header decides, and a non-bearer scheme is invalid.
    token = _token_for(users, admin.user_id)
    response = await _get(
        "/api/sessions", headers={"Authorization": "Basic abc", "Cookie": f"{COOKIE}={token}"}
    )
    assert (response.status_code, response.json()) == (401, {"error": "login required"})


async def test_a_cookie_with_another_ports_name_is_ignored(admin, users):
    token = _token_for(users, admin.user_id)
    response = await _get("/api/sessions", headers={"Cookie": f"archie_login_7601={token}"})
    assert response.status_code == 401


async def test_without_login_pages_redirect_to_login_with_next(admin):
    response = await _get("/sessions?q=a b")
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fsessions%3Fq%3Da%2520b"


async def test_without_login_htmx_gets_401_and_hx_redirect(admin):
    response = await _get(
        "/sessions",
        headers={"HX-Request": "true", "HX-Current-URL": f"{BASE}/insights?days=7"},
    )
    assert response.status_code == 401
    assert response.headers["hx-redirect"] == "/login?next=%2Finsights%3Fdays%3D7"


async def test_without_login_htmx_with_a_foreign_current_url_goes_to_plain_login(admin):
    response = await _get(
        "/sessions", headers={"HX-Request": "true", "HX-Current-URL": "//evil.example/x"}
    )
    # Only the path is kept, so the redirect stays on this site.
    assert response.headers["hx-redirect"] == "/login?next=%2Fx"


async def test_without_login_event_streams_get_401(admin):
    response = await _get(f"/sessions/{SID}/live", headers={"Accept": "text/event-stream"})
    assert response.status_code == 401
    assert "location" not in response.headers


def test_without_login_a_websocket_is_closed_before_accept(admin):
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        TestClient(app).websocket_connect(f"{WS_BASE}/api/sessions/{SID}/stream"),
    ):
        pass
    assert closed.value.code == 1008


def test_a_websocket_with_a_valid_cookie_gets_past_the_middleware(admin, users):
    token = _token_for(users, admin.user_id)
    # Past the middleware, the proxy closes with 4004: there is no such live session.
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        TestClient(app).websocket_connect(
            f"{WS_BASE}/api/sessions/{SID}/stream", headers={"Cookie": f"{COOKIE}={token}"}
        ) as ws,
    ):
        ws.receive_text()
    assert closed.value.code == 4004


# ---------------------------------------------------------------------------
# Public paths
# ---------------------------------------------------------------------------


async def test_public_paths_need_no_user(admin, monkeypatch):
    monkeypatch.setattr(app.state, "auth_service", AuthService(NexusConfig()), raising=False)
    health = await _get("/health")
    static = await _get("/static/viewer/viewer.css")
    callback = await _get("/auth/callback/x?state=s&code=c")
    agent = await _post("/api/agent/sync", {})
    assert health.status_code == 200
    assert static.status_code == 200
    assert callback.status_code == 400 and "Invalid or expired flow" in callback.text
    assert (agent.status_code, agent.json()) == (401, {"error": "unauthorized"})


@pytest.mark.parametrize(
    "path", ["/loginx", "/login/other", "/setupx", "/healthz", "/static", "/api/agent", "/auth"]
)
async def test_near_misses_of_public_paths_need_a_user(admin, path):
    response = await _get(path)
    assert response.status_code in (303, 401)


@pytest.mark.parametrize(
    "path", ["/static/%2e%2e/app.py", "/sessions/%2E%2E/health", "/api/agent/%252e%252e/sessions"]
)
async def test_dot_segments_are_400(admin, path):
    async with _client() as client:
        response = await client.send(client.build_request("GET", path))
    assert (response.status_code, response.json()) == (400, {"error": "bad request"})


# ---------------------------------------------------------------------------
# Expired-session purge and the access log
# ---------------------------------------------------------------------------


async def test_the_purge_loop_deletes_expired_sessions(admin, users):
    users.create_session(admin.user_id, None, 1, now=NOW - timedelta(days=2))
    users.create_session(admin.user_id, None, 30, now=datetime.now(UTC))
    purge_loop = asyncio.create_task(app_module._user_session_purge_loop(app.state.login_state))
    try:
        for _ in range(100):
            if _session_count() == 1:
                break
            await asyncio.sleep(0.02)
    finally:
        purge_loop.cancel()
    assert _session_count() == 1


def _access_record(target: str, name: str = "uvicorn.access") -> logging.LogRecord:
    # Built the way uvicorn builds it: a format string plus args.
    return logging.LogRecord(
        name,
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", target, "1.1", 200),
        None,
    )


@pytest.mark.parametrize(
    "target",
    ["/setup?token=secret", "/setup", "/setup/key", "/setup/enrol", "/auth/callback/github?code=c"],
)
def test_the_access_log_drops_setup_and_callback_requests(target):
    assert CallbackAccessFilter().filter(_access_record(target)) is False


@pytest.mark.parametrize("target", ["/sessions", "/login", "/api/sessions"])
def test_the_access_log_keeps_other_requests(target):
    assert CallbackAccessFilter().filter(_access_record(target)) is True


def test_the_access_filter_leaves_other_loggers_alone():
    assert CallbackAccessFilter().filter(_access_record("/setup?token=x", name="other")) is True
