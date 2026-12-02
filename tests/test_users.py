"""Users and user sessions: migration 5, password and TOTP helpers, ``UserStore`` (plan 100)."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pyotp
import pytest
from archie_orchestrator import crypto
from archie_orchestrator import store as store_module
from archie_orchestrator.credential_store import (
    KEY_ID_META,
    CredentialsLocked,
    KeyExistsError,
    verify_key,
    write_key_check,
)
from archie_orchestrator.crypto import SecretBox, totp_aad
from archie_orchestrator.store import SessionStore, db_path, migrate
from archie_orchestrator.users import (
    SetupClosedError,
    UserStore,
    hash_password,
    new_token,
    new_totp_secret,
    password_error,
    provisioning_uri,
    qr_svg,
    token_hash,
    totp_step,
    username_error,
    verify_password,
)

from tests.session_fakes import SID, record


@pytest.fixture(autouse=True)
def _no_credentials_key():
    """These tests start from the no-key state (plan 101): no key loaded."""
    from archie_orchestrator import crypto

    crypto.set_key(None)


NOW = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


@pytest.fixture
def db(tmp_path):
    path = db_path(tmp_path)
    migrate(path)
    return path


@pytest.fixture
def users(db) -> UserStore:
    return UserStore(db)


def _insert_user(db, user_id, username, *, role="MEMBER", state="ACTIVE", secret=SECRET):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO users (user_id, username, password_hash, totp_secret, role, state, "
            "created_at) VALUES (?, ?, 'h', ?, ?, ?, '2026-01-01T00:00:00+00:00')",
            (user_id, username, secret, role, state),
        )


def _query(db, sql, params=()):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql, params).fetchall()


# ---------------------------------------------------------------------------
# Migration 5
# ---------------------------------------------------------------------------


def test_migration_5_on_a_fresh_database_creates_the_tables(tmp_path):
    db = db_path(tmp_path)
    assert migrate(db) == 6
    users = [(r[1], r[2], r[3], r[5]) for r in _query(db, "PRAGMA table_info(users)")]
    assert users == [
        ("user_id", "TEXT", 0, 1),
        ("username", "TEXT", 1, 0),
        ("password_hash", "TEXT", 1, 0),
        ("totp_secret", "TEXT", 0, 0),
        ("role", "TEXT", 1, 0),
        ("state", "TEXT", 1, 0),
        ("created_at", "TEXT", 1, 0),
    ]
    sessions = [(r[1], r[3], r[5]) for r in _query(db, "PRAGMA table_info(user_sessions)")]
    assert sessions == [
        ("user_session_id", 0, 1),
        ("user_id", 1, 0),
        ("token_hash", 1, 0),
        ("label", 0, 0),
        ("created_at", 1, 0),
        ("expires_at", 1, 0),
    ]
    assert "owner_id" in [r[1] for r in _query(db, "PRAGMA table_info(sessions)")]
    indexes = {r[1]: r[2] for r in _query(db, "PRAGMA index_list(user_sessions)")}
    assert "idx_user_sessions_user_id" in indexes
    assert 1 in indexes.values()  # the unique token_hash index


def test_migration_5_upgrades_a_version_4_database(tmp_path, monkeypatch):
    db = db_path(tmp_path)
    monkeypatch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:4])
    assert migrate(db) == 4
    SessionStore(db).save(record(SID))
    monkeypatch.undo()

    assert migrate(db) == 6

    assert _query(db, "SELECT owner_id FROM sessions") == [(None,)]
    assert SessionStore(db).get(SID) == record(SID)
    assert _query(db, "SELECT COUNT(*) FROM users") == [(0,)]


@pytest.mark.parametrize(("role", "state"), [("OWNER", "ACTIVE"), ("ADMIN", "GONE")])
def test_role_and_state_are_checked(db, role, state):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        _insert_user(db, "u1", "alice", role=role, state=state)


def test_usernames_are_unique_ignoring_case(db):
    _insert_user(db, "u1", "alice")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        _insert_user(db, "u2", "ALICE")


# ---------------------------------------------------------------------------
# Validation and passwords
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("username", ["alice", "a", "A.b-c_9", "x" * 64])
def test_good_usernames(username):
    assert username_error(username) is None


@pytest.mark.parametrize("username", ["", "x" * 65, "a b", "al/ice", "<b>", "élève", "a\n"])
def test_bad_usernames(username):
    assert username_error(username)


def test_password_length_rules():
    assert password_error("x" * 11)
    assert password_error("x" * 12) is None
    assert password_error("x" * 1024) is None
    assert password_error("x" * 1025)


def test_password_hash_is_argon2id_and_verifies():
    hashed = hash_password("correct horse battery")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "correct horse battery")
    assert not verify_password(hashed, "wrong horse battery")
    assert not verify_password(None, "correct horse battery")
    assert not verify_password("not a hash", "correct horse battery")
    assert not verify_password(hashed, "x" * 1025)


def test_tokens_are_prefixed_random_and_hashed_with_sha256():
    token = new_token()
    assert token.startswith("archie_") and len(token) >= 7 + 43
    assert new_token() != token
    assert token_hash(token) == hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------------------
# TOTP
# ---------------------------------------------------------------------------


def test_totp_step_accepts_one_step_of_drift():
    totp = pyotp.TOTP(SECRET)
    step = int(NOW.timestamp()) // 30
    assert totp_step(SECRET, totp.at(NOW), NOW) == step
    assert totp_step(SECRET, totp.at(NOW - timedelta(seconds=30)), NOW) == step - 1
    assert totp_step(SECRET, totp.at(NOW + timedelta(seconds=30)), NOW) == step + 1
    assert totp_step(SECRET, totp.at(NOW - timedelta(seconds=60)), NOW) is None
    assert totp_step(SECRET, totp.at(NOW + timedelta(seconds=60)), NOW) is None


def test_totp_step_ignores_spaces_and_rejects_malformed_codes():
    code = pyotp.TOTP(SECRET).at(NOW)
    assert totp_step(SECRET, f" {code[:3]} {code[3:]} ", NOW) is not None
    for bad in ("", "12345", "1234567", "abcdef", "１２３４５６"):
        assert totp_step(SECRET, bad, NOW) is None


def test_new_secret_provisioning_uri_and_qr():
    secret = new_totp_secret()
    assert len(secret) == 32
    uri = provisioning_uri(secret, "alice")
    assert uri.startswith("otpauth://totp/Archie:alice?") and f"secret={secret}" in uri
    svg = qr_svg(uri)
    assert svg.startswith("<svg") and "<script" not in svg and "style=" not in svg


# ---------------------------------------------------------------------------
# UserStore
# ---------------------------------------------------------------------------


def test_create_first_admin_owns_unowned_sessions(db, users):
    sessions = SessionStore(db)
    sessions.save(record(SID))
    sessions.save(record("proj-01abc12346"))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE sessions SET owner_id = 'other' WHERE session_id = 'proj-01abc12346'")
    assert not users.has_active_admin()

    admin = users.create_first_admin("Alice", "hash", SECRET, now=NOW)

    assert (admin.role, admin.state, admin.totp_secret) == ("ADMIN", "ACTIVE", SECRET)
    assert admin.created_at == "2026-07-01T12:00:00+00:00"
    assert users.has_active_admin()
    assert users.get(admin.user_id) == admin
    assert users.get_by_username("alice") == admin  # case-insensitive
    owners = dict(_query(db, "SELECT session_id, owner_id FROM sessions"))
    assert owners == {SID: admin.user_id, "proj-01abc12346": "other"}


def test_create_first_admin_refuses_when_an_active_admin_exists(db, users):
    users.create_first_admin("alice", "hash", SECRET)
    with pytest.raises(SetupClosedError):
        users.create_first_admin("bob", "hash", SECRET)
    assert _query(db, "SELECT username FROM users") == [("alice",)]


def test_a_disabled_admin_or_an_active_member_is_not_an_active_admin(db, users):
    _insert_user(db, "u1", "old-admin", role="ADMIN", state="DISABLED")
    _insert_user(db, "u2", "member")
    assert not users.has_active_admin()
    with pytest.raises(sqlite3.IntegrityError):
        users.create_first_admin("MEMBER", "hash", SECRET)
    assert users.create_first_admin("alice", "hash", SECRET).role == "ADMIN"


def test_set_totp_secret(db, users):
    _insert_user(db, "u1", "alice", secret=None)
    assert users.get("u1").totp_secret is None
    users.set_totp_secret("u1", SECRET)
    assert users.get("u1").totp_secret == SECRET


# ---------------------------------------------------------------------------
# TOTP secrets and the credentials key (plan 101)
# ---------------------------------------------------------------------------

KEY = bytes(range(32))


def _stored_secret(db, user_id):
    return _query(db, "SELECT totp_secret FROM users WHERE user_id = ?", (user_id,))[0][0]


def test_without_a_key_set_totp_secret_stores_plaintext(db, users):
    _insert_user(db, "u1", "alice", secret=None)
    users.set_totp_secret("u1", SECRET)
    assert _stored_secret(db, "u1") == SECRET


def test_with_a_key_create_first_admin_stores_ciphertext(db):
    crypto.set_key(KEY)
    users = UserStore(db)
    admin = users.create_first_admin("alice", "hash", SECRET, now=NOW)

    stored = _stored_secret(db, admin.user_id)
    assert stored.startswith(f"v1.{crypto.key_id(KEY)}.") and SECRET not in stored
    assert SecretBox(KEY).decrypt(stored, totp_aad(admin.user_id)) == SECRET
    assert admin.totp_secret == SECRET
    assert users.get(admin.user_id).totp_secret == SECRET
    assert users.get_by_username("alice").totp_secret == SECRET


def test_a_key_set_up_but_not_loaded_refuses_a_plaintext_secret(db, users):
    """A key being set up (check value written, holder not loaded yet) must not get a
    plaintext secret after it encrypted the existing ones."""
    _insert_user(db, "u1", "alice", secret=None)
    with closing(sqlite3.connect(db)) as conn, conn:
        write_key_check(conn, SecretBox(KEY))
    with pytest.raises(CredentialsLocked):
        users.set_totp_secret("u1", SECRET)
    assert _stored_secret(db, "u1") is None


def test_with_a_key_set_totp_secret_stores_ciphertext(db):
    crypto.set_key(KEY)
    users = UserStore(db)
    _insert_user(db, "u1", "alice", secret=None)
    users.set_totp_secret("u1", SECRET)

    stored = _stored_secret(db, "u1")
    assert stored.startswith("v1.") and SECRET not in stored
    assert users.get("u1").totp_secret == SECRET
    token = users.create_session("u1", None, 30, now=NOW)
    assert users.user_for_token(token, now=NOW)[0].totp_secret == SECRET


def test_a_plaintext_secret_is_read_unchanged_with_a_key(db, users):
    _insert_user(db, "u1", "alice")  # plaintext, from before the key existed
    crypto.set_key(KEY)
    assert users.get("u1").totp_secret == SECRET
    assert totp_step(users.get("u1").totp_secret, pyotp.TOTP(SECRET).at(NOW), NOW) is not None


def _meta(db):
    return dict(_query(db, "SELECT key, value FROM meta WHERE key LIKE 'credentials_key%'"))


def test_create_first_admin_with_a_new_key_writes_the_check_value_and_ciphertext(db):
    users = UserStore(db)
    admin = users.create_first_admin("alice", "hash", SECRET, now=NOW, key=KEY)

    stored = _stored_secret(db, admin.user_id)
    assert stored.startswith(f"v1.{crypto.key_id(KEY)}.") and SECRET not in stored
    assert SecretBox(KEY).decrypt(stored, totp_aad(admin.user_id)) == SECRET
    assert _meta(db)[KEY_ID_META] == crypto.key_id(KEY)
    assert verify_key(db, KEY)
    assert admin.totp_secret == SECRET
    assert crypto.box() is None  # the caller loads the key


def test_create_first_admin_with_a_new_key_ignores_a_loaded_one(db):
    crypto.set_key(bytes(range(1, 33)))
    admin = UserStore(db).create_first_admin("alice", "hash", SECRET, key=KEY)
    assert SecretBox(KEY).decrypt(_stored_secret(db, admin.user_id), totp_aad(admin.user_id))


def test_create_first_admin_calls_on_create_inside_its_transaction(db):
    seen = []

    def on_create(conn, user_id):
        # The new row is visible on the transaction's connection.
        row = conn.execute("SELECT username FROM users WHERE user_id = ?", (user_id,)).fetchone()
        seen.append((user_id, row[0]))

    admin = UserStore(db).create_first_admin("alice", "hash", SECRET, key=KEY, on_create=on_create)
    assert seen == [(admin.user_id, "alice")]


def test_a_failing_on_create_rolls_back_the_admin_and_the_key(db):
    def on_create(conn, user_id):
        raise RuntimeError("import failed")

    with pytest.raises(RuntimeError, match="import failed"):
        UserStore(db).create_first_admin("alice", "hash", SECRET, key=KEY, on_create=on_create)
    assert _query(db, "SELECT COUNT(*) FROM users") == [(0,)]
    assert _meta(db) == {}


def test_create_first_admin_with_a_key_when_one_exists_changes_nothing(db):
    with closing(sqlite3.connect(db)) as conn, conn:
        write_key_check(conn, SecretBox(KEY))
    with pytest.raises(KeyExistsError):
        UserStore(db).create_first_admin("alice", "hash", SECRET, key=bytes(range(1, 33)))
    assert _query(db, "SELECT COUNT(*) FROM users") == [(0,)]
    assert verify_key(db, KEY)


def test_box_source_is_injectable(db):
    users = UserStore(db, box_source=lambda: SecretBox(KEY))
    _insert_user(db, "u1", "alice", secret=None)
    users.set_totp_secret("u1", SECRET)
    assert _stored_secret(db, "u1").startswith("v1.")
    assert crypto.box() is None  # the holder wasn't touched


@pytest.mark.parametrize("loaded", [None, bytes(range(1, 33))])
def test_an_unreadable_secret_fails_totp_but_not_token_lookup(db, loaded):
    _insert_user(db, "u1", "alice", secret=None)
    UserStore(db, box_source=lambda: SecretBox(KEY)).set_totp_secret("u1", SECRET)
    crypto.set_key(loaded)  # no key, or another key
    users = UserStore(db)

    user = users.get("u1")
    assert user.totp_secret is not None and user.totp_secret.startswith("v1.")
    assert totp_step(user.totp_secret, pyotp.TOTP(SECRET).at(NOW), NOW) is None
    token = users.create_session("u1", None, 30, now=NOW)
    assert users.user_for_token(token, now=NOW) is not None


def test_session_round_trip_stores_only_the_hash(db, users):
    _insert_user(db, "u1", "alice")
    token = users.create_session("u1", "Browser: test", 30, now=NOW)

    [row] = _query(
        db,
        "SELECT user_session_id, user_id, token_hash, label, created_at, "
        "expires_at FROM user_sessions",
    )
    assert row[1:] == (
        "u1",
        token_hash(token),
        "Browser: test",
        "2026-07-01T12:00:00+00:00",
        "2026-07-31T12:00:00+00:00",
    )
    assert token not in str(row)
    found = users.user_for_token(token, now=NOW + timedelta(days=29))
    assert found is not None
    assert (found[0].user_id, found[1]) == ("u1", row[0])
    assert users.user_for_token("archie_unknown", now=NOW) is None


def test_an_expired_session_is_deleted_when_presented(db, users):
    _insert_user(db, "u1", "alice")
    token = users.create_session("u1", None, 1, now=NOW)
    assert users.user_for_token(token, now=NOW + timedelta(days=1)) is None
    assert _query(db, "SELECT COUNT(*) FROM user_sessions") == [(0,)]


def test_an_unreadable_expiry_does_not_authenticate_and_is_deleted(db, users):
    _insert_user(db, "u1", "alice")
    token = users.create_session("u1", None, 30, now=NOW)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE user_sessions SET expires_at = 'garbage'")

    assert users.user_for_token(token, now=NOW) is None
    assert _query(db, "SELECT COUNT(*) FROM user_sessions") == [(0,)]


def test_a_disabled_or_missing_user_does_not_authenticate(db, users):
    _insert_user(db, "u1", "alice", state="DISABLED")
    disabled = users.create_session("u1", None, 30, now=NOW)
    orphan = users.create_session("gone", None, 30, now=NOW)
    assert users.user_for_token(disabled, now=NOW) is None
    assert users.user_for_token(orphan, now=NOW) is None
    assert _query(db, "SELECT COUNT(*) FROM user_sessions") == [(2,)]


def test_delete_session_and_delete_expired(db, users):
    _insert_user(db, "u1", "alice")
    short = users.create_session("u1", None, 1, now=NOW)
    long = users.create_session("u1", None, 30, now=NOW)
    users.create_session("u1", None, 2, now=NOW)

    assert users.delete_expired(now=NOW + timedelta(days=2)) == 2
    assert users.user_for_token(short, now=NOW) is None
    found = users.user_for_token(long, now=NOW)
    assert found is not None
    users.delete_session(found[1])
    users.delete_session(found[1])  # a missing row is fine
    assert _query(db, "SELECT COUNT(*) FROM user_sessions") == [(0,)]
