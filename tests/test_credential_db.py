"""Migration 6, the ``archie.db`` mode, the key check value and ``reset_key`` (plan 101)."""

from __future__ import annotations

import sqlite3
import stat
from contextlib import closing

import pytest
from archie_orchestrator import store as store_module
from archie_orchestrator.credential_store import (
    KEY_CHECK_META,
    KEY_ID_META,
    KeyExistsError,
    encrypt_totp_secrets,
    key_state,
    reset_key,
    verify_key,
    write_key_check,
)
from archie_orchestrator.crypto import SecretBox, key_id, totp_aad
from archie_orchestrator.store import SessionStore, db_path, migrate

from tests.session_fakes import SID, record

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


def _query(db, sql, params=()):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql, params).fetchall()


def _columns(db, table):
    # (name, type, notnull, default, pk position)
    return [(r[1], r[2], r[3], r[4], r[5]) for r in _query(db, f"PRAGMA table_info({table})")]


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _write_check(db, key=KEY):
    with closing(sqlite3.connect(db)) as conn, conn:
        write_key_check(conn, SecretBox(key))


# ---------------------------------------------------------------------------
# Migration 6
# ---------------------------------------------------------------------------


def test_migration_6_on_a_fresh_database_creates_both_tables(tmp_path):
    db = db_path(tmp_path)
    assert migrate(db) == 6
    assert _columns(db, "credentials") == [
        ("scope", "TEXT", 1, None, 1),
        ("owner_id", "TEXT", 1, "''", 2),
        ("provider", "TEXT", 1, None, 3),
        ("kind", "TEXT", 1, None, 0),
        ("secret", "TEXT", 1, None, 0),
        ("expires_at", "TEXT", 0, None, 0),
        ("has_refresh", "INTEGER", 1, "0", 0),
        ("updated_at", "TEXT", 1, None, 0),
    ]
    assert _columns(db, "oauth_clients") == [
        ("provider", "TEXT", 0, None, 1),
        ("client_id", "TEXT", 1, None, 0),
        ("secret", "TEXT", 0, None, 0),
        ("updated_at", "TEXT", 1, None, 0),
    ]


def test_migration_6_upgrades_a_version_5_database(tmp_path, monkeypatch):
    db = db_path(tmp_path)
    monkeypatch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:5])
    assert migrate(db) == 5
    SessionStore(db).save(record(SID))
    monkeypatch.undo()

    assert migrate(db) == 6

    assert SessionStore(db).get(SID) == record(SID)
    assert _query(db, "SELECT COUNT(*) FROM credentials") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM oauth_clients") == [(0,)]


@pytest.mark.parametrize(
    ("scope", "owner_id"), [("SYSTEM", "alice"), ("USER", ""), ("SHARED", "alice")]
)
def test_credentials_scope_and_owner_are_checked(tmp_path, scope, owner_id):
    db = db_path(tmp_path)
    migrate(db)
    with closing(sqlite3.connect(db)) as conn, pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute(
            "INSERT INTO credentials (scope, owner_id, provider, kind, secret, updated_at) "
            "VALUES (?, ?, 'jira', 'static', 'v1.x.y', 'now')",
            (scope, owner_id),
        )


def test_migrate_sets_the_database_to_0600(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    assert _mode(db) == 0o600


def test_migrate_restricts_an_existing_database(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    db.chmod(0o644)
    assert migrate(db) == 6
    assert _mode(db) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        if sidecar.exists():
            assert _mode(sidecar) == 0o600


# ---------------------------------------------------------------------------
# Key check value
# ---------------------------------------------------------------------------


def test_key_state_is_none_without_a_database(tmp_path):
    db = db_path(tmp_path)
    assert key_state(db) == "none"
    assert not db.exists()  # read-only: nothing is created


def test_key_state_is_none_before_migration_and_without_the_row(tmp_path):
    db = db_path(tmp_path)
    sqlite3.connect(db).close()  # an empty file, no meta table
    assert key_state(db) == "none"
    migrate(db)
    assert key_state(db) == "none"


def test_write_key_check_then_key_state_and_verify_key(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    _write_check(db)

    rows = dict(_query(db, "SELECT key, value FROM meta"))
    assert rows[KEY_ID_META] == key_id(KEY)
    assert rows[KEY_CHECK_META].startswith(f"v1.{key_id(KEY)}.")
    assert key_state(db) == "present"
    assert verify_key(db, KEY)
    assert not verify_key(db, OTHER_KEY)
    assert not verify_key(db, b"short")


def test_verify_key_is_false_without_a_check_value(tmp_path):
    db = db_path(tmp_path)
    assert not verify_key(db, KEY)
    migrate(db)
    assert not verify_key(db, KEY)


def test_a_tampered_check_value_fails_verification(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    _write_check(db)
    with closing(sqlite3.connect(db)) as conn, conn:
        # A check value from another key under this key's ID.
        forged = SecretBox(OTHER_KEY).encrypt("archie-key-check", "key_check")
        forged = forged.replace(key_id(OTHER_KEY), key_id(KEY), 1)
        conn.execute("UPDATE meta SET value = ? WHERE key = ?", (forged, KEY_CHECK_META))
    assert not verify_key(db, KEY)


def test_write_key_check_refuses_a_second_key(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    _write_check(db)
    with pytest.raises(KeyExistsError):
        _write_check(db, OTHER_KEY)
    assert verify_key(db, KEY)


def test_encrypt_totp_secrets_encrypts_only_plaintext(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    box = SecretBox(KEY)
    already = box.encrypt(SECRET, totp_aad("u2"))
    with closing(sqlite3.connect(db)) as conn, conn:
        for user_id, secret in (("u1", SECRET), ("u2", already), ("u3", None)):
            conn.execute(
                "INSERT INTO users (user_id, username, password_hash, totp_secret, role, state, "
                "created_at) VALUES (?, ?, 'h', ?, 'MEMBER', 'ACTIVE', 'now')",
                (user_id, user_id, secret),
            )
    with closing(sqlite3.connect(db)) as conn, conn:
        assert encrypt_totp_secrets(conn, box) == 1

    stored = dict(_query(db, "SELECT user_id, totp_secret FROM users"))
    assert stored["u1"].startswith("v1.")
    assert box.decrypt(stored["u1"], totp_aad("u1")) == SECRET
    assert stored["u2"] == already
    assert stored["u3"] is None


# ---------------------------------------------------------------------------
# reset_key (D13)
# ---------------------------------------------------------------------------


def seed_encrypted_install(db) -> None:
    """A migrated database with a key, two users, a credential, an OAuth client and a session."""
    migrate(db)
    box = SecretBox(KEY)
    _write_check(db)
    with closing(sqlite3.connect(db)) as conn, conn:
        for user_id, secret in (("u1", box.encrypt(SECRET, totp_aad("u1"))), ("u2", SECRET)):
            conn.execute(
                "INSERT INTO users (user_id, username, password_hash, totp_secret, role, state, "
                "created_at) VALUES (?, ?, 'h', ?, 'ADMIN', 'ACTIVE', 'now')",
                (user_id, user_id, secret),
            )
        conn.execute(
            "INSERT INTO credentials (scope, owner_id, provider, kind, secret, updated_at) "
            "VALUES ('USER', 'u1', 'jira', 'static', 'v1.x.y', 'now')"
        )
        conn.execute(
            "INSERT INTO oauth_clients (provider, client_id, secret, updated_at) "
            "VALUES ('google', 'cid', 'v1.x.y', 'now')"
        )
        conn.execute(
            "INSERT INTO user_sessions (user_session_id, user_id, token_hash, label, "
            "created_at, expires_at) VALUES ('s1', 'u1', 'hash', NULL, 'now', 'later')"
        )
        conn.execute("INSERT INTO meta (key, value) VALUES ('other', 'kept')")


def test_reset_key_deletes_every_secret_and_the_check_value(tmp_path):
    db = db_path(tmp_path)
    seed_encrypted_install(db)

    reset_key(db)

    assert _query(db, "SELECT COUNT(*) FROM credentials") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM oauth_clients") == [(0,)]
    assert _query(db, "SELECT user_id, totp_secret FROM users ORDER BY user_id") == [
        ("u1", None),
        ("u2", None),
    ]
    meta = dict(_query(db, "SELECT key, value FROM meta"))
    assert KEY_ID_META not in meta and KEY_CHECK_META not in meta
    assert meta["other"] == "kept"  # other meta rows stay
    assert key_state(db) == "none"
    # Users and their logins stay; they re-enrol TOTP at the next login.
    assert _query(db, "SELECT COUNT(*) FROM user_sessions") == [(1,)]
