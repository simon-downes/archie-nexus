"""Users and user sessions in ``archie.db`` (plan 100), and their password and TOTP helpers.

The ``users`` and ``user_sessions`` tables are created by migration 5 in
:mod:`archie_orchestrator.store`. A user session is one login: its token is sent as the
``archie_login_<port>`` cookie by browsers and as ``Authorization: Bearer`` by the CLI and
TUI. Only the token's SHA-256 is stored (D5), so a copy of the database holds no working
token. Rows have a fixed ``expires_at`` (D6) and are deleted at logout, when presented
after expiry, or by :meth:`UserStore.delete_expired`.

Passwords are hashed with argon2id (``argon2-cffi`` defaults); TOTP uses the pyotp
defaults (SHA-1, 6 digits, 30 s) with one step of drift either way (D19).

Like :mod:`archie_orchestrator.store`, everything here is synchronous ``sqlite3`` with
one short-lived connection per call; async callers use ``asyncio.to_thread``, and so do
the argon2 helpers, which take tens of milliseconds.
"""

from __future__ import annotations

import binascii
import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Literal

import msgspec
import pyotp
import segno
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from archie_orchestrator import crypto
from archie_orchestrator.credential_store import KEY_CHECK_META, CredentialsLocked, write_key_check
from archie_orchestrator.crypto import DecryptError, SecretBox, is_encrypted, totp_aad
from archie_orchestrator.store import connect

log = logging.getLogger(__name__)

Role = Literal["ADMIN", "MEMBER"]
UserState = Literal["ACTIVE", "DISABLED"]

USERNAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
PASSWORD_MIN = 12
PASSWORD_MAX = 1024
TOKEN_PREFIX = "archie_"
TOTP_ISSUER = "Archie"

_hasher = PasswordHasher()


class User(msgspec.Struct, frozen=True):
    """One ``users`` row.

    Attributes:
        user_id: ``uuid4().hex``.
        username: 1-64 characters from ``[A-Za-z0-9._-]``, unique ignoring case.
        password_hash: The argon2id PHC string.
        totp_secret: Base32 TOTP secret; None until the user enrols (or after an admin
            clears it by hand to reset MFA).
        role: ``ADMIN`` or ``MEMBER``.
        state: ``ACTIVE`` or ``DISABLED``; only active users can log in or use a token.
        created_at: ISO 8601 UTC.
    """

    user_id: str
    username: str
    password_hash: str
    totp_secret: str | None
    role: Role
    state: UserState
    created_at: str


class SetupClosedError(Exception):
    """The first admin can't be created because an active admin already exists (D39)."""


# ---------------------------------------------------------------------------
# Validation, passwords, tokens and TOTP
# ---------------------------------------------------------------------------


def username_error(username: str) -> str | None:
    """Why ``username`` isn't acceptable, or None when it is."""
    if USERNAME_RE.fullmatch(username) is None:
        return "Use 1 to 64 letters, digits, dots, dashes or underscores for the username."
    return None


def password_error(password: str) -> str | None:
    """Why ``password`` isn't acceptable (D20: length only), or None when it is."""
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        return f"Use a password of {PASSWORD_MIN} to {PASSWORD_MAX:,} characters."
    return None


def hash_password(password: str) -> str:
    """The argon2id hash of ``password`` (a PHC string starting ``$argon2id$``)."""
    return _hasher.hash(password)


@cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe(16))


def verify_password(password_hash: str | None, password: str) -> bool:
    """Whether ``password`` matches ``password_hash``.

    With no hash (an unknown user) a dummy hash is checked anyway, so the answer takes
    about as long either way. Over-long passwords are refused without hashing (D20).
    """
    if len(password) > PASSWORD_MAX:
        return False
    try:
        matched = _hasher.verify(password_hash or _dummy_hash(), password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return matched and password_hash is not None


def new_token() -> str:
    """A new login token: ``archie_`` and 256 random bits."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """The hex SHA-256 of a token, the form stored in ``user_sessions.token_hash``."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_totp_secret() -> str:
    """A new base32 TOTP secret (160 bits)."""
    return pyotp.random_base32()


def totp_step(secret: str, code: str, now: datetime) -> int | None:
    """The time step ``code`` is valid for at ``now``, within one step either way (D19).

    Args:
        secret: The user's base32 secret.
        code: The code as typed; spaces are ignored.
        now: The current time.

    Returns:
        The matching step (``unix time // 30``), or None when the code doesn't match or
        the secret isn't valid base32 (an encrypted secret that couldn't be decrypted).
        The caller rejects a step that isn't later than the user's last accepted one.
    """
    code = "".join(code.split())
    try:
        totp = pyotp.TOTP(secret)
    except (binascii.Error, ValueError):
        return None
    if len(code) != totp.digits or not code.isascii() or not code.isdigit():
        return None
    current = int(now.timestamp()) // totp.interval
    matched = None
    for step in (current - 1, current, current + 1):
        # Check every candidate so the time taken doesn't depend on which one matches.
        if hmac.compare_digest(totp.at(step * totp.interval), code):
            matched = step
    return matched


def provisioning_uri(secret: str, username: str) -> str:
    """The ``otpauth://`` URI an authenticator app reads from the QR code."""
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=TOTP_ISSUER)


def qr_svg(data: str) -> str:
    """An inline SVG QR code of ``data`` (D21); no scripts or style attributes."""
    return segno.make(data, error="m").svg_inline(scale=4, light="#fff")


def _stamp(when: datetime) -> str:
    # One fixed format, so stored times also compare correctly as strings.
    return when.astimezone(UTC).isoformat(timespec="seconds")


def session_expiry(now: datetime, days: int) -> str:
    """The stored ``expires_at`` of a user session created at ``now`` for ``days``."""
    return _stamp(now + timedelta(days=days))


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

_USER_COLUMNS = "user_id, username, password_hash, totp_secret, role, state, created_at"

BoxSource = Callable[[], SecretBox | None]


class UserStore:
    """Reads and writes ``users`` and ``user_sessions``; the database must be migrated.

    Each call opens and closes its own connection, so one store can be used from
    worker threads.

    TOTP secrets go through the box from ``box_source`` (plan 101): while a key is loaded
    they are written encrypted; while none exists they are written as plaintext, which key
    creation encrypts. Once a key exists but isn't loaded (it is being set up), a secret
    can't be written at all. Reads decrypt ``v1.`` values and return legacy plaintext unchanged.
    """

    def __init__(self, db: Path, box_source: BoxSource = crypto.box) -> None:
        self.db = Path(db)
        self._box_source = box_source

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.db)) as conn, conn:
            yield conn

    def _open(self, user_id: str, stored: str | None) -> str | None:
        """The TOTP secret from its stored form.

        Plaintext (from before the key existed) is returned unchanged. An encrypted value
        that can't be decrypted (no key loaded, or another key) is returned as stored: it
        is no base32 secret, so :func:`totp_step` matches no code and login fails closed,
        while token lookups, which don't use the secret, keep working.
        """
        if stored is None or not is_encrypted(stored):
            return stored
        box = self._box_source()
        if box is None:
            return stored
        try:
            return box.decrypt(stored, totp_aad(user_id))
        except DecryptError:
            log.warning("Cannot decrypt the TOTP secret of user %s", user_id)
            return stored

    def _user(self, row: sqlite3.Row) -> User:
        return User(
            user_id=row["user_id"],
            username=row["username"],
            password_hash=row["password_hash"],
            totp_secret=self._open(row["user_id"], row["totp_secret"]),
            role=row["role"],
            state=row["state"],
            created_at=row["created_at"],
        )

    def has_active_admin(self) -> bool:
        """Whether any ``ADMIN`` user is ``ACTIVE`` (setup is complete)."""
        with self._conn() as conn:
            return _has_active_admin(conn)

    def get(self, user_id: str) -> User | None:
        """One user by ID, or None."""
        with self._conn() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return self._user(row) if row is not None else None

    def get_by_username(self, username: str) -> User | None:
        """One user by username, ignoring case, or None."""
        with self._conn() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE username = ?", (username,)
            ).fetchone()
        return self._user(row) if row is not None else None

    def create_first_admin(
        self,
        username: str,
        password_hash: str,
        totp_secret: str,
        *,
        now: datetime | None = None,
        key: bytes | None = None,
        on_create: Callable[[sqlite3.Connection, str], None] | None = None,
    ) -> User:
        """Create the first ``ACTIVE`` ``ADMIN`` and make it the owner of unowned sessions.

        The check for an existing active admin, the insert and the ``sessions.owner_id``
        backfill run in one ``BEGIN IMMEDIATE`` transaction (D28, D39). The TOTP secret is
        stored encrypted when a key is loaded (plan 101); the returned user holds it in
        plaintext.

        Args:
            username: The admin's username.
            password_hash: The argon2id hash of the admin's password.
            totp_secret: The admin's base32 TOTP secret.
            now: The creation time; defaults to the current time.
            key: A new credentials key set up with the admin (fresh-install setup, plan 101
                D10): its key check value is written in the same transaction and the TOTP
                secret is encrypted with it instead of the loaded key. The holder isn't
                changed; the caller loads the key after this returns.
            on_create: Called with the connection and the new user's ID inside the
                transaction, after the insert; an exception rolls everything back.

        Raises:
            SetupClosedError: If an active admin already exists.
            KeyExistsError: If ``key`` is given and a key has already been set up.
            sqlite3.IntegrityError: If a user with that username exists.
        """
        box = SecretBox(key) if key is not None else self._box_source()
        user = User(
            user_id=uuid.uuid4().hex,
            username=username,
            password_hash=password_hash,
            totp_secret=totp_secret,
            role="ADMIN",
            state="ACTIVE",
            created_at=_stamp(now or datetime.now(UTC)),
        )
        with closing(connect(self.db)) as conn:
            conn.isolation_level = None  # explicit transaction below
            conn.execute("BEGIN IMMEDIATE")
            try:
                if _has_active_admin(conn):
                    raise SetupClosedError("an active admin already exists")
                if key is not None:
                    write_key_check(conn, box)
                stored_secret = (
                    box.encrypt(totp_secret, totp_aad(user.user_id))
                    if box is not None
                    else totp_secret
                )
                conn.execute(
                    f"INSERT INTO users ({_USER_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        user.user_id,
                        user.username,
                        user.password_hash,
                        stored_secret,
                        user.role,
                        user.state,
                        user.created_at,
                    ),
                )
                conn.execute(
                    "UPDATE sessions SET owner_id = ? WHERE owner_id IS NULL", (user.user_id,)
                )
                if on_create is not None:
                    on_create(conn, user.user_id)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        return user

    def set_totp_secret(self, user_id: str, secret: str) -> None:
        """Store a user's TOTP secret (enrolment): encrypted when a key is loaded.

        Without a loaded key the secret is stored as plaintext only while no key has been
        set up. The check and the write share one ``BEGIN IMMEDIATE`` transaction, so a
        key set up concurrently (``admin_web.create_key``, which encrypts the plaintext
        secrets it finds) either sees this secret or makes this write refuse.

        Raises:
            CredentialsLocked: A key check value exists but no key is loaded yet; the
                caller can retry once the key is loaded.
        """
        box = self._box_source()
        with closing(connect(self.db)) as conn:
            conn.isolation_level = None  # explicit transaction below
            conn.execute("BEGIN IMMEDIATE")
            try:
                if box is None:
                    keyed = conn.execute(
                        "SELECT 1 FROM meta WHERE key = ?", (KEY_CHECK_META,)
                    ).fetchone()
                    if keyed is not None:
                        raise CredentialsLocked()
                stored = box.encrypt(secret, totp_aad(user_id)) if box is not None else secret
                conn.execute(
                    "UPDATE users SET totp_secret = ? WHERE user_id = ?", (stored, user_id)
                )
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def create_session(
        self, user_id: str, label: str | None, days: int, *, now: datetime | None = None
    ) -> str:
        """Create a user session that expires ``days`` from now and return its token.

        Only the token's hash is stored; the token itself can't be recovered later.
        """
        now = now or datetime.now(UTC)
        token = new_token()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO user_sessions (user_session_id, user_id, token_hash, label, "
                "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex,
                    user_id,
                    token_hash(token),
                    label or None,
                    _stamp(now),
                    session_expiry(now, days),
                ),
            )
        return token

    def user_for_token(self, token: str, *, now: datetime | None = None) -> tuple[User, str] | None:
        """The ``ACTIVE`` user a token belongs to and the user session's ID, or None.

        A session presented after it expired is deleted (and None returned). A session
        whose user is missing or ``DISABLED`` is kept but doesn't authenticate.
        """
        now = now or datetime.now(UTC)
        with self._conn() as conn:
            session = conn.execute(
                "SELECT user_session_id, user_id, expires_at FROM user_sessions "
                "WHERE token_hash = ?",
                (token_hash(token),),
            ).fetchone()
            if session is None:
                return None
            if not _before(now, session["expires_at"]):
                conn.execute(
                    "DELETE FROM user_sessions WHERE user_session_id = ?",
                    (session["user_session_id"],),
                )
                return None
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", (session["user_id"],)
            ).fetchone()
        if row is None or row["state"] != "ACTIVE":
            return None
        return self._user(row), session["user_session_id"]

    def delete_session(self, user_session_id: str) -> None:
        """Delete one user session (logout); a missing row is fine."""
        with self._conn() as conn:
            conn.execute("DELETE FROM user_sessions WHERE user_session_id = ?", (user_session_id,))

    def delete_expired(self, *, now: datetime | None = None) -> int:
        """Delete every expired user session and return how many were deleted."""
        with self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM user_sessions WHERE expires_at <= ?",
                (_stamp(now or datetime.now(UTC)),),
            )
        return cursor.rowcount


def _has_active_admin(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM users WHERE role = 'ADMIN' AND state = 'ACTIVE' LIMIT 1"
    ).fetchone()
    return row is not None


def _before(now: datetime, stamp: str) -> bool:
    """Whether ``now`` is before the stored time; an unreadable time counts as passed."""
    try:
        when = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return now < when
