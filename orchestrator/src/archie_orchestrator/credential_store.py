"""Credentials in ``archie.db`` (plan 101): the credential store, the key check value,
TOTP secret encryption and the import of the legacy ``credentials.yaml``.

:class:`CredentialStore` keeps one ``credentials`` row per (scope, owner, provider): the
provider's fields as one JSON object encrypted with the loaded key (D5, D17). A provider's
scope comes from its definition (D14): ``system`` providers (``bedrock``, ``openai``) have
one row for the deployment, every other provider one row per user. Every read-modify-write
re-reads and writes its row in one ``BEGIN IMMEDIATE`` transaction (D20).

The key check value (D7) is two ``meta`` rows: ``credentials_key_id`` and
``credentials_key_check``, the encryption of :data:`KEY_CHECK_PLAINTEXT` with the
associated data ``key_check``. Their presence means a key has been set up, and
``archie serve`` then refuses to start without it (D8). :func:`reset_key` is the
destructive recovery from a lost key (D13).

Like :mod:`archie_orchestrator.store`, everything here is synchronous ``sqlite3``.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple

from archie_shared.credentials.api import provider_override
from archie_shared.credentials.models import to_credential
from archie_shared.credentials.providers import (
    PROVIDERS,
    OAuthProvider,
    effective_provider,
    is_system,
)

from archie_orchestrator import crypto
from archie_orchestrator.crypto import DecryptError, SecretBox
from archie_orchestrator.store import MIGRATIONS, connect, migrate, schema_version

if TYPE_CHECKING:
    from archie_shared.schemas import NexusConfig

log = logging.getLogger(__name__)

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


# ---------------------------------------------------------------------------
# The credential store
# ---------------------------------------------------------------------------

Scope = Literal["SYSTEM", "USER"]
Kind = Literal["static", "oauth"]
LOCKED_MESSAGE: Final = "credentials key not set up"


class CredentialsLocked(Exception):  # noqa: N818 — a state, like ``InteractiveReauthRequired``
    """No credentials key is loaded, so credentials can't be read or written (D12)."""

    def __init__(self) -> None:
        super().__init__(LOCKED_MESSAGE)


class NoOwnerError(ValueError):
    """A per-user credential was written without an owner."""


def provider_scope(provider: str) -> Scope:
    """``SYSTEM`` for system providers (D14); every other provider, unknown ones too, is ``USER``."""
    return "SYSTEM" if is_system(provider) else "USER"


def _place(provider: str, owner_id: str | None) -> tuple[Scope, str] | None:
    """The row a provider's credential lives in for ``owner_id``; None: a user provider
    with no owner, which has no row."""
    scope = provider_scope(provider)
    if scope == "SYSTEM":
        return scope, ""
    return (scope, owner_id) if owner_id else None


def _kind(provider: str) -> Kind:
    """``oauth`` for OAuth providers; static and unknown providers are ``static``."""
    return "oauth" if isinstance(PROVIDERS.get(provider), OAuthProvider) else "static"


def parse_expiry(value: object) -> datetime | None:
    """A stored ``expires_at`` as an aware UTC time; None when unset.

    An unparseable value is the earliest time, so it fails safe and is refreshed.
    """
    if value is None or value == "":
        return None
    try:
        result = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)


_UPSERT_SQL: Final = (
    "INSERT INTO credentials "
    "(scope, owner_id, provider, kind, secret, expires_at, has_refresh, updated_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (scope, owner_id, provider) DO UPDATE SET kind = excluded.kind, "
    "secret = excluded.secret, expires_at = excluded.expires_at, "
    "has_refresh = excluded.has_refresh, updated_at = excluded.updated_at"
)


def _write_row(
    conn: sqlite3.Connection,
    box: SecretBox,
    provider: str,
    place: tuple[Scope, str],
    fields: dict[str, Any],
    kind: Kind | None = None,
) -> None:
    """Insert or replace one row: the fields encrypted, ``expires_at`` and ``has_refresh``
    copied out of OAuth fields so the refresh loop and status needn't decrypt (D17)."""
    scope, owner = place
    kind = kind or _kind(provider)
    expires = fields.get("expires_at") if kind == "oauth" else None
    plaintext = json.dumps(fields, sort_keys=True)
    conn.execute(
        _UPSERT_SQL,
        (
            scope,
            owner,
            provider,
            kind,
            box.encrypt(plaintext, crypto.credential_aad(scope, owner, provider)),
            expires if isinstance(expires, str) and expires else None,
            int(kind == "oauth" and bool(fields.get("refresh_token"))),
            datetime.now(UTC).isoformat(),
        ),
    )


def _read_row(
    conn: sqlite3.Connection, box: SecretBox, provider: str, place: tuple[Scope, str]
) -> dict[str, Any] | None:
    """One row's decrypted fields, or None when there is no row.

    Raises:
        DecryptError: The row doesn't decrypt with this key and place, or isn't an object.
    """
    scope, owner = place
    row = conn.execute(
        "SELECT secret FROM credentials WHERE scope = ? AND owner_id = ? AND provider = ?",
        (scope, owner, provider),
    ).fetchone()
    if row is None:
        return None
    plaintext = box.decrypt(row[0], crypto.credential_aad(scope, owner, provider))
    try:
        fields = json.loads(plaintext)
    except ValueError:
        raise DecryptError("the stored credential isn't JSON") from None
    if not isinstance(fields, dict):
        raise DecryptError("the stored credential isn't an object")
    return fields


class CredentialStore:
    """Reads and writes ``credentials`` rows, encrypted with the loaded key (D17-D20).

    Each call opens and closes its own connection, so one store can be used from worker
    threads. The database is migrated on first use when its schema isn't current (a current
    schema skips ``migrate`` and its ``archie.db.lock`` flock). ``owner_id`` arguments name the user
    a per-user provider is read or written for; system providers ignore it.

    Args:
        db: The ``archie.db`` path.
        box_source: Returns the box of the loaded key, or None while no key is loaded.
    """

    def __init__(self, db: Path, box_source: Callable[[], SecretBox | None] = crypto.box) -> None:
        self.db = Path(db)
        self._box_source = box_source
        self._migrated = False

    def box(self) -> SecretBox:
        """The loaded key's box.

        Raises:
            CredentialsLocked: No key is loaded.
        """
        box = self._box_source()
        if box is None:
            raise CredentialsLocked()
        return box

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        if not self._migrated:
            if schema_version(self.db) != len(MIGRATIONS):
                migrate(self.db)
            self._migrated = True
        with closing(connect(self.db)) as conn:
            yield conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """A ``BEGIN IMMEDIATE`` transaction: no other writer between its read and write."""
        with self._conn() as conn:
            conn.isolation_level = None  # explicit transaction below
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def get(self, provider: str, owner_id: str | None) -> dict[str, Any] | None:
        """The provider's stored fields: the system row, or ``owner_id``'s row.

        Returns:
            The fields, or None when nothing is stored (always for a user provider with no
            owner).

        Raises:
            CredentialsLocked: No key is loaded.
            DecryptError: The row can't be decrypted.
        """
        place = _place(provider, owner_id)
        if place is None:
            return None
        box = self.box()
        with self._conn() as conn:
            return _read_row(conn, box, provider, place)

    def typed(self, provider: str, owner_id: str | None) -> Any:
        """The stored fields as the provider's credential struct, or None.

        Raises:
            CredentialsLocked: No key is loaded.
            DecryptError: The row can't be decrypted.
            KeyError: The provider isn't known.
            ValueError: The fields don't fit the provider's struct.
        """
        entry = self.get(provider, owner_id)
        if entry is None:
            return None
        return to_credential(provider, entry, origin="in archie.db")

    def put(self, provider: str, owner_id: str | None, fields: dict[str, Any]) -> None:
        """Replace the provider's row with ``fields``.

        Raises:
            CredentialsLocked: No key is loaded.
            NoOwnerError: A user provider was given no owner.
        """
        place = self._place(provider, owner_id)
        box = self.box()
        with self._transaction() as conn:
            _write_row(conn, box, provider, place, dict(fields))

    def merge(
        self,
        provider: str,
        owner_id: str | None,
        update: Callable[[dict[str, Any] | None], dict[str, Any] | None],
    ) -> dict[str, Any] | None:
        """Re-read the row and write ``update(current)`` in one transaction (D20).

        ``update`` gets the current fields (None when there is no row or it can't be
        decrypted, so a fresh login replaces a broken row) and returns the new fields, or
        None to delete the row. It runs inside the transaction: do no I/O in it.

        Returns:
            What ``update`` returned.

        Raises:
            CredentialsLocked: No key is loaded.
            NoOwnerError: A user provider was given no owner.
        """
        place = self._place(provider, owner_id)
        box = self.box()
        scope, owner = place
        with self._transaction() as conn:
            try:
                current = _read_row(conn, box, provider, place)
            except DecryptError:
                log.warning("Replacing an undecryptable %s credential", provider)
                current = None
            fields = update(current)
            if fields is None:
                conn.execute(
                    "DELETE FROM credentials WHERE scope = ? AND owner_id = ? AND provider = ?",
                    (scope, owner, provider),
                )
            else:
                _write_row(conn, box, provider, place, dict(fields))
        return fields

    def delete(self, provider: str, owner_id: str | None) -> None:
        """Delete the provider's row; a missing row (or a user provider with no owner) is fine.

        Raises:
            CredentialsLocked: No key is loaded (like every credential write, D12).
        """
        self.box()
        place = _place(provider, owner_id)
        if place is None:
            return
        scope, owner = place
        with self._transaction() as conn:
            conn.execute(
                "DELETE FROM credentials WHERE scope = ? AND owner_id = ? AND provider = ?",
                (scope, owner, provider),
            )

    def refreshable(self, before: datetime) -> list[tuple[str, str | None]]:
        """OAuth rows with a refresh token that expire at or before ``before``.

        Read from the plain ``expires_at`` and ``has_refresh`` columns, without
        decrypting. An unparseable expiry counts as expired.

        Returns:
            ``(provider, owner_id)`` pairs (``owner_id`` None for system rows), ordered by
            provider then owner.

        Raises:
            CredentialsLocked: No key is loaded (nothing could be refreshed).
        """
        self.box()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT provider, owner_id, expires_at FROM credentials "
                "WHERE kind = 'oauth' AND has_refresh = 1 AND expires_at IS NOT NULL "
                "ORDER BY provider, owner_id"
            ).fetchall()
        due: list[tuple[str, str | None]] = []
        for provider, owner, expires_at in rows:
            expiry = parse_expiry(expires_at)
            if expiry is not None and expiry <= before:
                due.append((provider, owner or None))
        return due

    @staticmethod
    def _place(provider: str, owner_id: str | None) -> tuple[Scope, str]:
        place = _place(provider, owner_id)
        if place is None:
            raise NoOwnerError(f"the '{provider}' credential belongs to a user; none was given")
        return place

    # -- OAuth clients (D15) ------------------------------------------------

    def oauth_client(self, provider: str) -> OAuthClient | None:
        """The admin-managed OAuth client of ``provider``, its secret decrypted.

        Returns:
            The client, or None when no admin has configured one.

        Raises:
            CredentialsLocked: No key is loaded.
            DecryptError: The client secret can't be decrypted.
        """
        box = self.box()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT client_id, secret FROM oauth_clients WHERE provider = ?", (provider,)
            ).fetchone()
        if row is None:
            return None
        client_id, secret = row
        client_secret = (
            None if secret is None else box.decrypt(secret, crypto.oauth_client_aad(provider))
        )
        return OAuthClient(provider, client_id, client_secret)

    def oauth_clients(self) -> list[OAuthClientInfo]:
        """Every configured OAuth client, without decrypting secrets, ordered by provider.

        Raises:
            CredentialsLocked: No key is loaded.
        """
        self.box()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT provider, client_id, secret IS NOT NULL FROM oauth_clients "
                "ORDER BY provider"
            ).fetchall()
        return [
            OAuthClientInfo(provider, client_id, bool(has)) for provider, client_id, has in rows
        ]

    def put_oauth_client(self, provider: str, client_id: str, client_secret: str | None) -> None:
        """Replace ``provider``'s OAuth client; ``client_secret`` None stores a public client.

        Raises:
            CredentialsLocked: No key is loaded.
        """
        box = self.box()
        secret = (
            None
            if client_secret is None
            else box.encrypt(client_secret, crypto.oauth_client_aad(provider))
        )
        with self._transaction() as conn:
            _write_client(conn, provider, client_id, secret)

    def set_oauth_client_id(self, provider: str, client_id: str) -> bool:
        """Set ``provider``'s client_id and keep its stored secret (a new client is public).

        Returns:
            Whether the client has a secret.

        Raises:
            CredentialsLocked: No key is loaded (like every credential write, D12).
        """
        self.box()
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO oauth_clients (provider, client_id, secret, updated_at) "
                "VALUES (?, ?, NULL, ?) ON CONFLICT (provider) DO UPDATE SET "
                "client_id = excluded.client_id, updated_at = excluded.updated_at",
                (provider, client_id, datetime.now(UTC).isoformat()),
            )
            row = conn.execute(
                "SELECT secret IS NOT NULL FROM oauth_clients WHERE provider = ?", (provider,)
            ).fetchone()
        return bool(row[0])

    def delete_oauth_client(self, provider: str) -> bool:
        """Delete ``provider``'s OAuth client.

        Returns:
            Whether there was one.

        Raises:
            CredentialsLocked: No key is loaded (like every credential write, D12).
        """
        self.box()
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM oauth_clients WHERE provider = ?", (provider,))
            return cursor.rowcount > 0


class OAuthClient(NamedTuple):
    """An admin-managed OAuth app registration (D15), its secret decrypted."""

    provider: str
    client_id: str
    client_secret: str | None


class OAuthClientInfo(NamedTuple):
    """An OAuth client as listed to admins: never the secret, only whether there is one."""

    provider: str
    client_id: str
    has_secret: bool


_CLIENT_UPSERT_SQL: Final = (
    "INSERT INTO oauth_clients (provider, client_id, secret, updated_at) VALUES (?, ?, ?, ?) "
    "ON CONFLICT (provider) DO UPDATE SET client_id = excluded.client_id, "
    "secret = excluded.secret, updated_at = excluded.updated_at"
)


def _write_client(
    conn: sqlite3.Connection, provider: str, client_id: str, secret: str | None
) -> None:
    """Insert or replace one ``oauth_clients`` row; ``secret`` is already encrypted."""
    conn.execute(_CLIENT_UPSERT_SQL, (provider, client_id, secret, datetime.now(UTC).isoformat()))


TOKEN_FIELDS: Final = ("access_token", "refresh_token", "expires_at")
"""The only fields a user row of an admin-client OAuth provider holds (D15)."""


def uses_admin_client(provider: object) -> bool:
    """Whether an OAuth provider takes its client from ``oauth_clients`` (D15, D16).

    OAuth providers without ``server_url`` (google, slack) share one admin-managed app
    registration; providers with one (notion) register dynamically per user.
    """
    return isinstance(provider, OAuthProvider) and not provider.server_url


# ---------------------------------------------------------------------------
# Importing the legacy credentials.yaml (D19)
# ---------------------------------------------------------------------------


class LegacyImportError(Exception):
    """``credentials.yaml`` can't be imported; the message never quotes the file's values."""


def _json_default(value: object) -> str:
    # YAML reads an unquoted timestamp (an ``expires_at``) as a date or datetime.
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def import_legacy(
    conn: sqlite3.Connection,
    box: SecretBox,
    owner_id: str,
    config: NexusConfig | None = None,
) -> int:
    """Import ``credentials.yaml`` into ``credentials`` inside the caller's transaction (D19).

    ``bedrock`` and ``openai`` become SYSTEM rows; every other provider, unknown ones
    included (``kind`` ``static``, so no ``expires_at`` or ``has_refresh``), becomes a
    USER row of ``owner_id`` with its fields as they are, so nothing is lost when the
    file is deleted. OAuth providers with an admin-managed client (google, slack:
    :func:`uses_admin_client`) are split: the ``oauth_clients`` row gets the client_id
    (the config's ``plugins.<id>.auth.client_id``, else the stored one) and the stored
    ``client_secret``, and the user row keeps only :data:`TOKEN_FIELDS`; with no
    client_id at all no client row is written. Existing rows for those places are
    replaced. The caller deletes the file after its transaction commits
    (:func:`remove_legacy_file`).

    Args:
        conn: A connection inside the caller's transaction.
        box: The new key's box.
        owner_id: The importing admin.
        config: The config, for ``client_id`` overrides and provider ``server_url``.

    Returns:
        How many providers were imported (0 without a file).

    Raises:
        LegacyImportError: The file isn't a YAML mapping of mappings, or holds a value
            that can't be stored; the caller's transaction must roll back.
    """
    from archie_shared.credentials.store import load_store, store_path

    path = store_path()
    if not path.exists():
        return 0
    try:
        data = load_store()
    except (OSError, ValueError):
        raise LegacyImportError(f"{path} can't be read as a YAML mapping") from None
    for provider, fields in data.items():
        if not isinstance(provider, str) or not provider or not isinstance(fields, dict):
            raise LegacyImportError(f"an entry in {path} isn't a provider name with fields")
        try:
            normalised = json.loads(json.dumps(fields, default=_json_default))
        except (TypeError, ValueError):
            raise LegacyImportError(
                f"the '{provider}' entry in {path} has a value that can't be stored"
            ) from None
        scope = provider_scope(provider)
        place: tuple[Scope, str] = (scope, "" if scope == "SYSTEM" else owner_id)
        if _import_splits_client(provider, config):
            normalised = _import_client(conn, box, provider, normalised, config)
        _write_row(conn, box, provider, place, normalised)
    log.info("Imported %d credentials from %s", len(data), path)
    return len(data)


def _import_splits_client(provider: str, config: NexusConfig | None) -> bool:
    """Whether ``provider``'s imported record is split into a client and tokens (D19)."""
    if provider not in PROVIDERS:
        return False
    override = provider_override(config, provider) if config is not None else None
    return uses_admin_client(effective_provider(provider, override))


def _import_client(
    conn: sqlite3.Connection,
    box: SecretBox,
    provider: str,
    fields: dict[str, Any],
    config: NexusConfig | None,
) -> dict[str, Any]:
    """Write ``provider``'s ``oauth_clients`` row from an imported record; returns the
    record's token fields, which are all its user row keeps (D15, D19)."""
    override = provider_override(config, provider) if config is not None else None
    client_id = (override.client_id if override is not None else None) or fields.get("client_id")
    client_secret = fields.get("client_secret")
    if isinstance(client_id, str) and client_id:
        secret = (
            box.encrypt(client_secret, crypto.oauth_client_aad(provider))
            if isinstance(client_secret, str) and client_secret
            else None
        )
        _write_client(conn, provider, client_id, secret)
    return {key: fields[key] for key in TOKEN_FIELDS if fields.get(key) is not None}


def remove_legacy_file() -> str | None:
    """Delete ``credentials.yaml`` and its ``.lock`` after an import committed.

    Returns:
        None, or what couldn't be deleted (also logged), to show the user.
    """
    from archie_shared.credentials.store import store_path

    path = store_path()
    failed: list[str] = []
    for target in (path, path.with_name(path.name + ".lock")):
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            log.error("Cannot delete %s: %s", target, exc.strerror or exc)
            failed.append(f"{target} ({exc.strerror or type(exc).__name__})")
    if not failed:
        return None
    return "Couldn't delete " + ", ".join(failed) + "; delete it by hand."


def legacy_file() -> Path | None:
    """The leftover ``credentials.yaml`` (D30), or None when there is none."""
    from archie_shared.credentials.store import store_path

    path = store_path()
    return path if path.exists() else None
