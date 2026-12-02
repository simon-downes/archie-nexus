"""Credentials in ``archie.db`` (plan 101): the key check value and TOTP secret encryption.

The key check value (D7) is two ``meta`` rows: ``credentials_key_id`` and
``credentials_key_check``, the encryption of :data:`KEY_CHECK_PLAINTEXT` with the
associated data ``key_check``. Their presence means a key has been set up, and
``archie serve`` then refuses to start without it (D8). :func:`reset_key` is the
destructive recovery from a lost key (D13).

Like :mod:`archie_orchestrator.store`, everything here is synchronous ``sqlite3``.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Final, Literal

from archie_orchestrator import crypto
from archie_orchestrator.crypto import DecryptError, SecretBox
from archie_orchestrator.store import connect

KEY_ID_META: Final = "credentials_key_id"
KEY_CHECK_META: Final = "credentials_key_check"
KEY_CHECK_PLAINTEXT: Final = "archie-key-check"

KeyState = Literal["none", "present"]


class KeyExistsError(Exception):
    """A credentials key has already been set up for this database."""


def _read_check(db: Path) -> tuple[str | None, str | None]:
    """``(key_id, check)`` from ``meta`` read-only; ``(None, None)`` without a database."""
    db = Path(db)
    if not db.exists():
        return None, None
    uri = f"{db.resolve().as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
            rows = dict(
                conn.execute(
                    "SELECT key, value FROM meta WHERE key IN (?, ?)",
                    (KEY_ID_META, KEY_CHECK_META),
                ).fetchall()
            )
    except sqlite3.OperationalError as exc:
        # Before migration 1 there is no meta table: no key has been set up.
        if "no such table" in str(exc):
            return None, None
        raise
    return rows.get(KEY_ID_META), rows.get(KEY_CHECK_META)


def key_state(db: Path) -> KeyState:
    """Whether a credentials key has been set up: ``present`` when the check value exists.

    Reads ``meta`` read-only, so it works before the lifespan migrates; a missing
    database, table or row answers ``none``.
    """
    _, check = _read_check(db)
    return "present" if check is not None else "none"


def verify_key(db: Path, key: bytes) -> bool:
    """Whether ``key`` decrypts this database's key check value (False when there is none)."""
    stored_id, check = _read_check(db)
    if check is None:
        return False
    try:
        box = SecretBox(key)
    except crypto.KeyFormatError:
        return False
    if stored_id is not None and stored_id != box.key_id:
        return False
    try:
        return box.decrypt(check, crypto.KEY_CHECK_AAD) == KEY_CHECK_PLAINTEXT
    except DecryptError:
        return False


def write_key_check(conn: sqlite3.Connection, box: SecretBox) -> None:
    """Store the key check value for ``box``'s key inside the caller's transaction.

    Raises:
        KeyExistsError: If a key check value is already stored.
    """
    existing = conn.execute("SELECT 1 FROM meta WHERE key = ?", (KEY_CHECK_META,)).fetchone()
    if existing is not None:
        raise KeyExistsError("a credentials key already exists")
    conn.executemany(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
        (
            (KEY_ID_META, box.key_id),
            (KEY_CHECK_META, box.encrypt(KEY_CHECK_PLAINTEXT, crypto.KEY_CHECK_AAD)),
        ),
    )


def encrypt_totp_secrets(conn: sqlite3.Connection, box: SecretBox) -> int:
    """Encrypt every plaintext ``users.totp_secret`` inside the caller's transaction.

    Returns:
        How many secrets were encrypted.
    """
    rows = conn.execute(
        "SELECT user_id, totp_secret FROM users WHERE totp_secret IS NOT NULL"
    ).fetchall()
    plain = [(row[0], row[1]) for row in rows if not crypto.is_encrypted(row[1])]
    conn.executemany(
        "UPDATE users SET totp_secret = ? WHERE user_id = ?",
        [(box.encrypt(secret, crypto.totp_aad(user_id)), user_id) for user_id, secret in plain],
    )
    return len(plain)


def reset_key(db: Path) -> None:
    """Forget the credentials key and everything encrypted with it (D13, ``--reset-key``).

    In one ``BEGIN IMMEDIATE`` transaction: deletes every ``credentials`` and
    ``oauth_clients`` row, sets every ``users.totp_secret`` to NULL (users re-enrol at
    their next login) and deletes the key check value. Freed bytes are overwritten
    (``secure_delete``) and the WAL is checkpointed afterwards. The database must be
    migrated.
    """
    with closing(connect(db)) as conn:
        conn.isolation_level = None  # explicit transaction below
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM credentials")
            conn.execute("DELETE FROM oauth_clients")
            conn.execute("UPDATE users SET totp_secret = NULL WHERE totp_secret IS NOT NULL")
            conn.execute("DELETE FROM meta WHERE key IN (?, ?)", (KEY_ID_META, KEY_CHECK_META))
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
