"""Migration 6, the ``archie.db`` mode, the key check value, ``reset_key``, the credential
store and the ``credentials.yaml`` import (one row per provider)."""

from __future__ import annotations

import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from archie_orchestrator import store as store_module
from archie_orchestrator.credential_store import (
    KEY_CHECK_META,
    KEY_ID_META,
    CredentialsLocked,
    CredentialStore,
    KeyExistsError,
    LegacyImportError,
    encrypt_totp_secrets,
    import_legacy,
    key_state,
    legacy_file,
    remove_legacy_file,
    reset_key,
    verify_key,
    write_key_check,
)
from archie_orchestrator.crypto import DecryptError, SecretBox, key_id, totp_aad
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
    assert migrate(db) == 10
    # One row per provider, no scope or owner column.
    assert _columns(db, "credentials") == [
        ("provider", "TEXT", 0, None, 1),
        ("kind", "TEXT", 1, None, 0),
        ("secret", "TEXT", 1, None, 0),
        ("expires_at", "TEXT", 0, None, 0),
        ("has_refresh", "INTEGER", 1, "0", 0),
        ("updated_at", "TEXT", 1, None, 0),
        ("hints", "TEXT", 0, None, 0),  # migration 7
    ]
    assert _columns(db, "oauth_clients") == [
        ("provider", "TEXT", 0, None, 1),
        ("client_id", "TEXT", 1, None, 0),
        ("secret", "TEXT", 0, None, 0),
        ("updated_at", "TEXT", 1, None, 0),
        ("secret_hint", "TEXT", 0, None, 0),  # migration 9
    ]


def test_migration_6_upgrades_a_version_5_database(tmp_path, monkeypatch):
    db = db_path(tmp_path)
    monkeypatch.setattr(store_module, "MIGRATIONS", store_module.MIGRATIONS[:5])
    assert migrate(db) == 5
    SessionStore(db).save(record(SID))
    monkeypatch.undo()

    assert migrate(db) == 10

    assert SessionStore(db).get(SID) == record(SID)
    assert _query(db, "SELECT COUNT(*) FROM credentials") == [(0,)]
    assert _query(db, "SELECT COUNT(*) FROM oauth_clients") == [(0,)]


def test_credentials_hold_one_row_per_provider_and_check_the_kind(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    insert = (
        "INSERT INTO credentials (provider, kind, secret, updated_at) "
        "VALUES ('jira', ?, 'v1.x.y', 'now')"
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(insert, ("static",))
    with (
        closing(sqlite3.connect(db)) as conn,
        pytest.raises(sqlite3.IntegrityError, match="UNIQUE"),
    ):
        conn.execute(insert, ("static",))
    with closing(sqlite3.connect(db)) as conn, pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute(insert.replace("'jira'", "'slack'"), ("shared",))


def test_migrate_sets_the_database_to_0600(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    assert _mode(db) == 0o600


def test_migrate_restricts_an_existing_database(tmp_path):
    db = db_path(tmp_path)
    migrate(db)
    db.chmod(0o644)
    assert migrate(db) == 10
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
# reset_key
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
            "INSERT INTO credentials (provider, kind, secret, updated_at) "
            "VALUES ('jira', 'static', 'v1.x.y', 'now')"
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


# ---------------------------------------------------------------------------
# CredentialStore
# ---------------------------------------------------------------------------


def _store(tmp_path, key: bytes | None = KEY) -> CredentialStore:
    box = SecretBox(key) if key is not None else None
    return CredentialStore(db_path(tmp_path), box_source=lambda: box)


def _rows(tmp_path):
    with closing(sqlite3.connect(db_path(tmp_path))) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM credentials ORDER BY provider")]


def test_every_provider_has_one_row(tmp_path):
    """A second write of a provider replaces its one row."""
    store = _store(tmp_path)
    store.put("bedrock", {"aws_access_key_id": "AKIA-SYS"})
    store.put("jira", {"email": "a@example.com", "api_token": "first-token"})
    store.put("jira", {"email": "b@example.com", "api_token": "second-token"})

    assert [(r["provider"], r["kind"]) for r in _rows(tmp_path)] == [
        ("bedrock", "static"),
        ("jira", "static"),
    ]
    assert store.get("bedrock") == {"aws_access_key_id": "AKIA-SYS"}
    assert store.get("jira") == {"email": "b@example.com", "api_token": "second-token"}
    assert store.get("github") is None


def test_put_replaces_the_row_and_drops_fields_missing_from_the_new_one(tmp_path):
    """``put`` replaces one provider's fields; it doesn't merge into them or touch others."""
    store = _store(tmp_path)
    store.put("google", {"access_token": "a", "refresh_token": "r"})
    store.put("notion", {"access_token": "n"})
    store.put("google", {"access_token": "b"})
    assert store.get("google") == {"access_token": "b"}
    assert store.get("notion") == {"access_token": "n"}
    assert {r["provider"]: r["has_refresh"] for r in _rows(tmp_path)} == {"google": 0, "notion": 0}


def test_secrets_are_encrypted_and_hold_no_field_value(tmp_path):
    _store(tmp_path).put("jira", {"email": "a@example.com", "api_token": "tok-123"})
    [row] = _rows(tmp_path)
    assert row["secret"].startswith("v1.")
    assert "tok-123" not in row["secret"] and "a@example.com" not in row["secret"]
    raw = db_path(tmp_path).read_bytes()
    assert b"tok-123" not in raw


def test_without_a_key_reads_and_writes_are_locked(tmp_path):
    _store(tmp_path).put("jira", {"api_token": "x"})
    locked = _store(tmp_path, key=None)
    with pytest.raises(CredentialsLocked, match="credentials key not set up"):
        locked.get("jira")
    with pytest.raises(CredentialsLocked):
        locked.put("jira", {"api_token": "y"})
    with pytest.raises(CredentialsLocked):
        locked.refreshable(datetime.now(UTC))


def test_delete_without_a_key_is_locked_and_keeps_the_row(tmp_path):
    _store(tmp_path).put("jira", {"api_token": "x"})
    with pytest.raises(CredentialsLocked):
        _store(tmp_path, key=None).delete("jira")
    assert len(_rows(tmp_path)) == 1


def test_a_current_schema_is_not_migrated_again(tmp_path, monkeypatch):
    _store(tmp_path).put("jira", {"api_token": "x"})  # migrates the new database
    calls = []
    monkeypatch.setattr(
        "archie_orchestrator.credential_store.migrate", lambda *a, **k: calls.append(a)
    )
    assert _store(tmp_path).get("jira") == {"api_token": "x"}
    assert calls == []


def test_an_outdated_schema_is_migrated_on_first_use(tmp_path, monkeypatch):
    calls = []
    real = store_module.migrate
    monkeypatch.setattr(
        "archie_orchestrator.credential_store.migrate",
        lambda db, *a: calls.append(db) or real(db, *a),
    )
    store = _store(tmp_path)
    store.put("jira", {"api_token": "x"})
    store.get("jira")
    assert calls == [db_path(tmp_path)]


def test_another_key_or_a_moved_secret_does_not_decrypt(tmp_path):
    _store(tmp_path).put("jira", {"api_token": "alice-token"})
    with pytest.raises(DecryptError):
        _store(tmp_path, key=OTHER_KEY).get("jira")
    # Copy jira's ciphertext into slack's row: the associated data names jira.
    with closing(sqlite3.connect(db_path(tmp_path))) as conn, conn:
        conn.execute(
            "INSERT INTO credentials (provider, kind, secret, updated_at) "
            "SELECT 'slack', kind, secret, updated_at FROM credentials"
        )
    with pytest.raises(DecryptError):
        _store(tmp_path).get("slack")


def test_merge_reads_the_current_row_and_none_deletes_it(tmp_path):
    store = _store(tmp_path)
    store.put("notion", {"client_id": "c1", "access_token": "old"})
    seen = []

    def update(current):
        seen.append(current)
        return {**current, "access_token": "new"}

    assert store.merge("notion", update) == {"client_id": "c1", "access_token": "new"}
    assert seen == [{"client_id": "c1", "access_token": "old"}]
    assert store.get("notion")["access_token"] == "new"
    store.merge("notion", lambda current: None)
    assert store.get("notion") is None


def test_oauth_rows_record_expiry_and_refresh_token_for_refreshable(tmp_path):
    store = _store(tmp_path)
    now = datetime(2026, 7, 1, 12, tzinfo=UTC)
    soon = (now + timedelta(minutes=1)).isoformat()
    later = (now + timedelta(hours=2)).isoformat()
    store.put("google", {"access_token": "a", "refresh_token": "r", "expires_at": soon})
    store.put("github", {"personal_token": "t"})
    store.put("slack", {"access_token": "s", "expires_at": soon})  # no refresh token
    store.put("notion", {"access_token": "n", "refresh_token": "r", "expires_at": "bad"})
    store.put("jira", {"api_token": "t", "expires_at": soon})  # static: never

    rows = {r["provider"]: r for r in _rows(tmp_path)}
    assert (rows["google"]["expires_at"], rows["google"]["has_refresh"]) == (soon, 1)
    assert rows["slack"]["has_refresh"] == 0
    assert rows["jira"]["expires_at"] is None
    # Provider names only: an unparseable expiry fails safe.
    assert store.refreshable(now + timedelta(minutes=5)) == ["google", "notion"]
    store.put("google", {"access_token": "a", "refresh_token": "r", "expires_at": later})
    assert store.refreshable(now + timedelta(minutes=5)) == ["notion"]


# ---------------------------------------------------------------------------
# import_legacy and remove_legacy_file
# ---------------------------------------------------------------------------

LEGACY = """\
bedrock:
  aws_access_key_id: AKIA-LEGACY
  aws_secret_access_key: bedrock-secret
openai:
  api_key: sk-legacy
jira:
  email: admin@example.com
  api_token: jira-legacy
google:
  access_token: g-access
  refresh_token: g-refresh
  client_id: g-client
  client_secret: g-client-secret
  expires_at: 2026-07-01T12:00:00+00:00
mystery:
  key: value
  count: 3
"""


def _import(tmp_path, text: str) -> int:
    (tmp_path / "credentials.yaml").write_text(text)
    (tmp_path / "credentials.yaml").chmod(0o600)
    migrate(db_path(tmp_path))
    with closing(sqlite3.connect(db_path(tmp_path))) as conn, conn:
        return import_legacy(conn, SecretBox(KEY))


def _clients(tmp_path) -> list[tuple]:
    return _query(
        db_path(tmp_path), "SELECT provider, client_id, secret FROM oauth_clients ORDER BY 1"
    )


def test_import_maps_every_provider_to_its_row(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    assert _import(tmp_path, LEGACY) == 5

    rows = {r["provider"]: r for r in _rows(tmp_path)}
    assert {p: r["kind"] for p, r in rows.items()} == {
        "bedrock": "static",
        "google": "oauth",
        "jira": "static",
        "mystery": "static",
        "openai": "static",
    }
    # YAML reads the unquoted timestamp as a datetime; it is stored as ISO text.
    assert (rows["google"]["expires_at"], rows["google"]["has_refresh"]) == (
        "2026-07-01T12:00:00+00:00",
        1,
    )
    assert (rows["mystery"]["expires_at"], rows["mystery"]["has_refresh"]) == (None, 0)
    store = _store(tmp_path)
    assert store.get("bedrock")["aws_secret_access_key"] == "bedrock-secret"
    assert store.get("mystery") == {"key": "value", "count": 3}
    # Google's client goes to oauth_clients; its row keeps only the tokens.
    assert store.get("google") == {
        "access_token": "g-access",
        "refresh_token": "g-refresh",
        "expires_at": "2026-07-01T12:00:00+00:00",
    }
    client = store.oauth_client("google")
    assert (client.client_id, client.client_secret) == ("g-client", "g-client-secret")
    [(_, _, secret)] = _clients(tmp_path)
    assert secret.startswith("v1.") and "g-client-secret" not in secret
    assert all("legacy" not in row["secret"] for row in rows.values())


def test_import_splits_slack_with_the_stored_client_id(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    text = (
        "slack:\n  access_token: s-access\n  client_id: stored-client\n  client_secret: s-secret\n"
    )
    assert _import(tmp_path, text) == 1

    client = _store(tmp_path).oauth_client("slack")
    assert (client.client_id, client.client_secret) == ("stored-client", "s-secret")
    assert _store(tmp_path).get("slack") == {"access_token": "s-access"}


def test_import_without_any_client_id_writes_no_client_row(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    assert _import(tmp_path, "google:\n  access_token: g\n  refresh_token: r\n") == 1
    assert _clients(tmp_path) == []
    assert _store(tmp_path).get("google") == {"access_token": "g", "refresh_token": "r"}


def test_import_keeps_a_public_client_without_a_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    assert _import(tmp_path, "google:\n  access_token: g\n  client_id: public\n") == 1
    assert _clients(tmp_path) == [("google", "public", None)]


def test_import_keeps_notions_dynamic_registration_in_its_row(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    text = (
        "notion:\n  access_token: n\n  client_id: dynamic\n  client_secret: n-secret\n"
        "  token_endpoint: https://auth.example/token\n"
    )
    assert _import(tmp_path, text) == 1
    assert _clients(tmp_path) == []
    assert _store(tmp_path).get("notion") == {
        "access_token": "n",
        "client_id": "dynamic",
        "client_secret": "n-secret",
        "token_endpoint": "https://auth.example/token",
    }


# ---------------------------------------------------------------------------
# OAuth clients
# ---------------------------------------------------------------------------


def test_oauth_clients_round_trip_encrypted_and_bound_to_their_provider(tmp_path):
    store = _store(tmp_path)
    assert store.oauth_client("google") is None
    store.put_oauth_client("google", "g", "g-secret")
    store.put_oauth_client("slack", "s", None)

    assert store.oauth_client("google").client_secret == "g-secret"
    assert store.oauth_client("slack").client_secret is None
    assert [tuple(item) for item in store.oauth_clients()] == [
        ("google", "g", True, "…cret"),  # the secret's masked hint (plan 127)
        ("slack", "s", False, None),
    ]
    # A secret moved to another provider's row doesn't decrypt.
    db = db_path(tmp_path)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "UPDATE oauth_clients SET secret = (SELECT secret FROM oauth_clients "
            "WHERE provider = 'google') WHERE provider = 'slack'"
        )
    with pytest.raises(DecryptError):
        store.oauth_client("slack")
    assert store.delete_oauth_client("google") is True
    assert store.delete_oauth_client("google") is False
    assert [item.provider for item in store.oauth_clients()] == ["slack"]


def test_set_oauth_client_id_keeps_the_secret_and_a_new_client_is_public(tmp_path):
    store = _store(tmp_path)
    store.put_oauth_client("google", "g-old", "g-secret")
    assert store.set_oauth_client_id("google", "g-new") is True
    assert store.oauth_client("google") == ("google", "g-new", "g-secret")
    assert store.set_oauth_client_id("slack", "s-id") is False
    assert store.oauth_client("slack") == ("slack", "s-id", None)


def test_oauth_clients_need_the_key(tmp_path):
    store = CredentialStore(db_path(tmp_path), box_source=lambda: None)
    for call in (
        lambda: store.oauth_client("google"),
        store.oauth_clients,
        lambda: store.put_oauth_client("google", "g", "s"),
        lambda: store.set_oauth_client_id("google", "g"),
        lambda: store.delete_oauth_client("google"),
    ):
        with pytest.raises(CredentialsLocked):
            call()


@pytest.mark.parametrize(
    "text",
    ["bedrock: {aws_access_key_id: x\n", "- not\n- a mapping\n", "jira: just-a-string\n"],
    ids=["invalid-yaml", "not-a-mapping", "entry-not-a-mapping"],
)
def test_an_unimportable_file_raises_without_quoting_it(tmp_path, monkeypatch, text):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    with pytest.raises(LegacyImportError) as caught:
        _import(tmp_path, text)
    assert "just-a-string" not in str(caught.value)
    assert "aws_access_key_id" not in str(caught.value)


def test_without_a_file_nothing_is_imported(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    migrate(db_path(tmp_path))
    with closing(sqlite3.connect(db_path(tmp_path))) as conn, conn:
        assert import_legacy(conn, SecretBox(KEY)) == 0
    assert legacy_file() is None


def test_remove_legacy_file_deletes_the_file_and_its_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "credentials.yaml").write_text("{}\n")
    (tmp_path / "credentials.yaml.lock").write_text("")
    assert legacy_file() == tmp_path / "credentials.yaml"
    assert remove_legacy_file() is None
    assert not (tmp_path / "credentials.yaml").exists()
    assert not (tmp_path / "credentials.yaml.lock").exists()


def test_remove_legacy_file_reports_what_it_could_not_delete(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "credentials.yaml").write_text("{}\n")

    def refuse(self, missing_ok=False):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "unlink", refuse)
    message = remove_legacy_file()
    assert message is not None and "credentials.yaml" in message


def test_a_leftover_file_is_warned_about_only_once_a_key_exists(tmp_path, monkeypatch, caplog):
    """After the import the file is never read again; the lifespan names it."""
    import logging

    from archie_orchestrator.app import _warn_legacy_credentials

    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    db = db_path(tmp_path)
    migrate(db)
    (tmp_path / "credentials.yaml").write_text("{}\n")
    caplog.set_level(logging.WARNING, logger="archie_orchestrator.app")
    _warn_legacy_credentials(db)  # no key yet: /admin/key will import it
    # Only this logger's records: an earlier test may have left others at INFO.
    assert [r for r in caplog.records if r.name == "archie_orchestrator.app"] == []
    _write_check(db)
    _warn_legacy_credentials(db)
    [record] = [r for r in caplog.records if r.name == "archie_orchestrator.app"]
    assert "credentials.yaml is no longer read" in record.getMessage()


# --- OAuth client secret hints (plan 127, migration 9) ---


def test_a_client_id_change_keeps_the_secret_hint(tmp_path):
    store = _store(tmp_path)
    store.put_oauth_client("google", "g", "GOCSPX-abcdefghw2Lm")
    store.set_oauth_client_id("google", "g2")
    (client,) = store.oauth_clients()
    assert (client.client_id, client.secret_hint) == ("g2", "…w2Lm")


def test_backfill_fills_client_secret_hints(tmp_path):
    store = _store(tmp_path)
    store.put_oauth_client("google", "g", "GOCSPX-abcdefghw2Lm")
    store.put_oauth_client("slack", "s", None)
    with closing(sqlite3.connect(db_path(tmp_path))) as conn, conn:
        conn.execute("UPDATE oauth_clients SET secret_hint = NULL")
    assert store.backfill_hints() == 1
    hints = {c.provider: c.secret_hint for c in store.oauth_clients()}
    assert hints == {"google": "…w2Lm", "slack": None}
    assert store.backfill_hints() == 0
