"""Canonical orchestrator datastore: ``<ARCHIE_HOME_DIR>/archie.db``.

The ``sessions`` table holds one record per session (see ``SessionDescriptor``). It is
never rebuilt: once a session ends its row stops changing, so it is the historical
record too. The schema is versioned with ``PRAGMA user_version`` and changed only by the
ordered migrations in :data:`MIGRATIONS`, which run under an exclusive ``flock`` on
``archie.db.lock``. Migration 1 imports every existing session log once as a ``stopped``
row; migration 2 moves a name's source into the name itself and drops ``name_fixed``;
migration 3 adds the ``location`` column (JSON, plan 084 D25); migration 4 adds
``agent_token_hash``, the SHA-256 of the session's agent token (plan 090 D1); migration 5
adds the ``users`` and ``user_sessions`` tables (read and written by
:mod:`archie_orchestrator.users`) and ``owner_id``, the user who started the session
(for attribution only). Migration 6 adds the encrypted ``credentials`` and
``oauth_clients`` tables. Migration 7 adds the ``config`` documents and their
``config_history`` (read and written by :mod:`archie_orchestrator.config_store`), and
``credentials.hints``. Migration 10 adds the ``tasks`` table (plan 131, :class:`TaskStore`).
``agent_token_hash`` and
``owner_id`` aren't part of ``SessionDescriptor``, so they aren't in :data:`COLUMNS` and
record writes leave them alone.

A stored ``name`` is ``<source>:<name>`` (``id:proj-01kx77jkz8``, ``user:Review PR 26``,
``llm:Workspaces API``), so queries show where a name came from. Only this module knows
the prefix: records and the API carry ``name`` and ``name_source`` separately.

Everything here is synchronous ``sqlite3`` with one short-lived connection per call;
async callers use ``asyncio.to_thread``.
"""

from __future__ import annotations

import fcntl
import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import msgspec
from archie_shared.events import PendingQuestion
from archie_shared.kiro import KIRO_MODEL_PREFIX
from archie_shared.session import SessionDescriptor, split_id
from archie_shared.tasks import TaskRecord, TaskSummary
from archie_shared.workspaces import SessionLocation

from archie_orchestrator.session_index import session_start

log = logging.getLogger(__name__)

DB_NAME = "archie.db"
LOCK_SUFFIX = ".lock"

# Every column of ``sessions``; ``container_name`` is computed, never stored.
COLUMNS = (
    "session_id",
    "workspace",
    "backend",
    "name",
    "status",
    "error",
    "question",
    "unseen",
    "model_key",
    "started_at",
    "last_activity_at",
    "ended_at",
    "location",
)
_ENDED_SQL = "('stopped', 'exited', 'failed')"


def db_path(home: Path) -> Path:
    """Return the database path under an Archie home directory."""
    return Path(home) / DB_NAME


def connect(db: Path, *, create: bool = False) -> sqlite3.Connection:
    """Open the database with WAL, a busy timeout and ``sqlite3.Row`` rows.

    Readers pass ``create=False`` (the default), so a missing database raises
    ``sqlite3.OperationalError`` instead of being created empty.
    """
    uri = f"{Path(db).resolve().as_uri()}?mode={'rwc' if create else 'rw'}"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def _locked(db: Path) -> Iterator[None]:
    """Hold the exclusive ``archie.db.lock`` flock for the duration of the block."""
    lock_path = Path(db).with_name(Path(db).name + LOCK_SUFFIX)
    with open(lock_path, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat()


def now_iso() -> str:
    """The current time as an ISO 8601 UTC string, the format of every stored time."""
    return _iso(datetime.now(UTC))


# ---------------------------------------------------------------------------
# Historical import
# ---------------------------------------------------------------------------


def id_start_time(session_id: str) -> str | None:
    """The session's start decoded from its ID's ULID suffix, or None."""
    start = session_start(session_id)
    return _iso(start) if start is not None else None


def import_log(path: Path) -> SessionDescriptor | None:
    """Build a ``stopped`` record for one session log (D7), or None if it can't be read.

    Lines are scanned as plain JSON by ``type`` so logs in older formats still import.
    ``started_at`` is the ``session_started`` time, else the ID's ULID time, else the
    log's mtime; ``last_activity_at`` and ``ended_at`` are the log's mtime; ``model_key``
    is the last root request's model, else the ``session_started`` model.
    """
    session_id = path.stem
    try:
        mtime = _iso(datetime.fromtimestamp(path.stat().st_mtime, UTC))
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        log.warning("Cannot read session log %s: %s", path, exc)
        return None
    started_at: str | None = None
    started_model: str | None = None
    request_model: str | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        kind = data.get("type")
        if kind == "session_started":
            if started_at is None and isinstance(data.get("sent_at"), str):
                started_at = data["sent_at"]
            if started_model is None and isinstance(data.get("model_key"), str):
                started_model = data["model_key"]
        elif kind == "llm_request" and data.get("scope") is None:
            if isinstance(data.get("model_key"), str):
                request_model = data["model_key"]
    model_key = request_model or started_model
    workspace, _ = split_id(session_id)
    return SessionDescriptor(
        session_id=session_id,
        workspace=workspace,
        backend="kiro" if (model_key or "").startswith(KIRO_MODEL_PREFIX) else "native",
        name=session_id,
        status="stopped",
        started_at=started_at or id_start_time(session_id) or mtime,
        model_key=model_key,
        last_activity_at=mtime,
        ended_at=mtime,
    )


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------


# Migration 1 writes the version 1 table, so it keeps that version's columns and plain
# names, spelled out: ``COLUMNS`` follows the current schema (migration 2 dropped
# ``name_fixed`` and prefixed the names).
_V1_COLUMNS = (
    "session_id",
    "workspace",
    "backend",
    "name",
    "name_fixed",
    "status",
    "error",
    "question",
    "unseen",
    "model_key",
    "started_at",
    "last_activity_at",
    "ended_at",
)
_V1_INSERT_SQL = (
    f"INSERT INTO sessions ({', '.join(_V1_COLUMNS)}) VALUES ({', '.join('?' * len(_V1_COLUMNS))})"
)


def _v1_row_values(record: SessionDescriptor) -> tuple:
    return tuple(
        0 if column == "name_fixed" else _column_value(column, getattr(record, column))
        for column in _V1_COLUMNS
    )


NAME_SOURCES = ("id", "llm", "agent", "user")
"""The prefixes of a stored ``name``, one per ``NameSource``."""


def encode_name(source: str, name: str) -> str:
    """The stored form of a name: ``<source>:<name>``."""
    return f"{source}:{name}"


def decode_name(stored: str, session_id: str) -> tuple[str, str]:
    """``(name, source)`` from a stored name.

    A value without a known prefix wasn't written by this version (an orchestrator from
    before migration 2 still running after it): it is the session ID or a user's name.
    """
    source, sep, name = stored.partition(":")
    if sep and source in NAME_SOURCES:
        return name, source
    return stored, "id" if stored == session_id else "user"


def _migration_1(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Create ``sessions`` and ``meta``, then import every existing session log."""
    conn.execute(
        """CREATE TABLE sessions (
 session_id TEXT PRIMARY KEY, workspace TEXT NOT NULL, backend TEXT NOT NULL,
 name TEXT NOT NULL, name_fixed INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
 error TEXT, question TEXT, unseen INTEGER NOT NULL DEFAULT 0, model_key TEXT,
 started_at TEXT NOT NULL, last_activity_at TEXT, ended_at TEXT)"""
    )
    conn.execute("CREATE INDEX idx_sessions_status ON sessions(status)")
    conn.execute("CREATE INDEX idx_sessions_started_at ON sessions(started_at)")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    imported = 0
    for path in sorted(sessions_dir.glob("*.jsonl")) if sessions_dir.is_dir() else ():
        record = import_log(path)
        if record is None:
            continue
        conn.execute(_V1_INSERT_SQL, _v1_row_values(record))
        imported += 1
    log.info("Imported %d session logs into %s", imported, DB_NAME)


def _migration_2(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Prefix each name with its source (``user:`` when ``name_fixed``, else ``id:``)
    and drop ``name_fixed``.

    An orchestrator from before this change that is still running when ``archie stats``
    migrates the database can't write sessions until it restarts.
    """
    del sessions_dir
    conn.execute(
        "UPDATE sessions SET name = CASE WHEN name_fixed = 1 THEN 'user:' || name "
        "ELSE 'id:' || session_id END"
    )
    conn.execute("ALTER TABLE sessions DROP COLUMN name_fixed")


def _migration_3(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Add the nullable ``location`` column (JSON); existing rows keep null."""
    del sessions_dir
    conn.execute("ALTER TABLE sessions ADD COLUMN location TEXT")


def _migration_4(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Add the nullable ``agent_token_hash`` column with a unique index (plan 090 D1).

    Existing rows keep null: their containers, if still running, predate agent tokens.
    """
    del sessions_dir
    conn.execute("ALTER TABLE sessions ADD COLUMN agent_token_hash TEXT")
    conn.execute("CREATE UNIQUE INDEX idx_sessions_agent_token_hash ON sessions(agent_token_hash)")


def _migration_5(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Add ``users``, ``user_sessions`` and ``sessions.owner_id`` (plan 100 D1-D4, D28).

    There are no foreign keys: deleting a user must not delete agent sessions (D4).
    Existing session rows keep a null owner until the first admin is created.
    """
    del sessions_dir
    conn.execute(
        """CREATE TABLE users (
 user_id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
 password_hash TEXT NOT NULL, totp_secret TEXT,
 role TEXT NOT NULL CHECK (role IN ('ADMIN', 'MEMBER')),
 state TEXT NOT NULL CHECK (state IN ('ACTIVE', 'DISABLED')),
 created_at TEXT NOT NULL)"""
    )
    conn.execute(
        """CREATE TABLE user_sessions (
 user_session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
 label TEXT, created_at TEXT NOT NULL, expires_at TEXT NOT NULL)"""
    )
    conn.execute("CREATE INDEX idx_user_sessions_user_id ON user_sessions(user_id)")
    conn.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT")


def _migration_6(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Add ``credentials`` and ``oauth_clients``.

    ``secret`` columns hold values encrypted by :mod:`archie_orchestrator.crypto`; a
    ``credentials`` row is one provider's fields as one encrypted JSON object. Every
    session gets the same credentials, so there is one row per provider. No foreign keys.
    """
    del sessions_dir
    conn.execute(
        """CREATE TABLE credentials (
 provider TEXT PRIMARY KEY,
 kind TEXT NOT NULL CHECK (kind IN ('static', 'oauth')),
 secret TEXT NOT NULL, expires_at TEXT, has_refresh INTEGER NOT NULL DEFAULT 0,
 updated_at TEXT NOT NULL)"""
    )
    conn.execute(
        """CREATE TABLE oauth_clients (
 provider TEXT PRIMARY KEY, client_id TEXT NOT NULL, secret TEXT,
 updated_at TEXT NOT NULL)"""
    )


def _migration_7(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Add ``config``, ``config_history`` and ``credentials.hints`` (plan 125).

    ``config`` holds one JSON document per row (``core``, ``plugin:<id>``) with a revision
    that each save bumps; ``config_history`` keeps every saved version. ``hints`` is a JSON
    object of each credential field's masked hint, so pages show it without decrypting;
    NULL until it is computed. The import of ``config.yaml`` isn't a migration: it rewrites
    the file, so the orchestrator runs it at startup.
    """
    del sessions_dir
    conn.execute(
        """CREATE TABLE config (
 document TEXT PRIMARY KEY, value TEXT NOT NULL,
 revision INTEGER NOT NULL CHECK (revision >= 1),
 updated_at TEXT NOT NULL, updated_by TEXT)"""
    )
    conn.execute(
        """CREATE TABLE config_history (
 history_id INTEGER PRIMARY KEY AUTOINCREMENT, document TEXT NOT NULL,
 revision INTEGER NOT NULL, old_value TEXT, new_value TEXT NOT NULL,
 user_id TEXT, username TEXT, changed_at TEXT NOT NULL)"""
    )
    conn.execute("CREATE INDEX idx_config_history_document ON config_history(document, revision)")
    conn.execute("ALTER TABLE credentials ADD COLUMN hints TEXT")


UPGRADE_USERNAME = "Upgrade"
"""The ``config_history`` username of the changes a migration makes (plan 127)."""


def _migration_8(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Pin every plugin's ``enabled`` state in an imported config (plan 127).

    A plugin with no stored ``enabled`` used to be enabled; now it is enabled only when it
    declares no credential, so plugins added later start disabled. For a database whose
    config was already imported (it has a ``core`` row), every manifest plugin whose
    ``plugin:<id>`` document has no ``enabled`` gets ``enabled: true``, so nothing that
    worked stops. Before the import there is nothing to pin: ``import_config`` writes
    every plugin's state itself. A missing plugins directory or a broken manifest stops
    the migration (``RuntimeError``), so it runs again once that is fixed.

    It writes as ``config_store._write`` does (that module imports this one): the next
    revision, ``updated_at`` now, sorted compact JSON, and a ``config_history`` row with no
    user and the username :data:`UPGRADE_USERNAME`.
    """
    del sessions_dir
    if conn.execute("SELECT 1 FROM config WHERE document = 'core'").fetchone() is None:
        return
    from archie_shared.config import plugins_dir
    from archie_shared.plugins.errors import PluginManifestError
    from archie_shared.plugins.manifest import load_manifests

    # Pinning runs once, so it must see the plugins: a missing directory would turn every
    # credential plugin off for good. RuntimeError rolls the migration back with a message.
    root = plugins_dir()
    if not root.is_dir():
        raise RuntimeError(
            f"Can't upgrade {DB_NAME}: the plugins directory {root} doesn't exist "
            "(set ARCHIE_PLUGINS_DIR to it)"
        )
    try:
        manifests = load_manifests(root)
    except PluginManifestError as exc:
        raise RuntimeError(f"Can't upgrade {DB_NAME}: {exc}") from exc
    now = now_iso()
    for pid in sorted(manifests):
        document = f"plugin:{pid}"
        row = conn.execute(
            "SELECT value, revision FROM config WHERE document = ?", (document,)
        ).fetchone()
        old = json.loads(row[0]) if row is not None else None
        if old is not None and (not isinstance(old, dict) or old.get("enabled") is not None):
            continue
        new = json.dumps({**(old or {}), "enabled": True}, sort_keys=True, separators=(",", ":"))
        revision = (row[1] if row is not None else 0) + 1
        conn.execute(
            "INSERT INTO config (document, value, revision, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, NULL) ON CONFLICT (document) DO UPDATE SET "
            "value = excluded.value, revision = excluded.revision, "
            "updated_at = excluded.updated_at, updated_by = NULL",
            (document, new, revision, now),
        )
        conn.execute(
            "INSERT INTO config_history "
            "(document, revision, old_value, new_value, user_id, username, changed_at) "
            "VALUES (?, ?, ?, ?, NULL, ?, ?)",
            (document, revision, row[0] if row is not None else None, new, UPGRADE_USERNAME, now),
        )


def _migration_9(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Add ``oauth_clients.secret_hint`` (plan 127): the client secret's masked hint.

    Pages show it without decrypting, as ``credentials.hints`` does for credentials. NULL
    for a public client, and until it is computed (``CredentialStore.backfill_hints``).
    """
    del sessions_dir
    conn.execute("ALTER TABLE oauth_clients ADD COLUMN secret_hint TEXT")


def _migration_10(conn: sqlite3.Connection, sessions_dir: Path) -> None:
    """Add the ``tasks`` table (plan 131), read and written by :class:`TaskStore`.

    ``sources`` is a JSON list of strings. ``session_id`` is the latest session bound to
    the task; like every other reference in this database it is not a foreign key.
    """
    del sessions_dir
    conn.execute(
        """CREATE TABLE tasks (
  id          INTEGER PRIMARY KEY,
  title       TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('pending','ready','in_progress','done')),
  skill       TEXT NOT NULL CHECK (skill IN ('build','research','task')),
  sources     TEXT NOT NULL DEFAULT '[]',
  session_id  TEXT,
  workspace   TEXT,
  backend     TEXT CHECK (backend IS NULL OR backend IN ('native','kiro')),
  model       TEXT,
  request     TEXT NOT NULL,
  brief       TEXT NOT NULL,
  plan        TEXT,
  review      TEXT,
  result      TEXT,
  created_by  TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
)"""
    )
    conn.execute("CREATE INDEX idx_tasks_status ON tasks(status)")
    conn.execute("CREATE INDEX idx_tasks_session_id ON tasks(session_id)")


MIGRATIONS: tuple[Callable[[sqlite3.Connection, Path], None], ...] = (
    _migration_1,
    _migration_2,
    _migration_3,
    _migration_4,
    _migration_5,
    _migration_6,
    _migration_7,
    _migration_8,
    _migration_9,
    _migration_10,
)
"""Canonical schema migrations; migration N brings ``user_version`` to N."""


def schema_version(db: Path) -> int | None:
    """Return the database's ``user_version``, or None when there is no database file."""
    if not Path(db).exists():
        return None
    with closing(sqlite3.connect(str(db))) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(db: Path, sessions_dir: Path | None = None) -> int:
    """Create or upgrade the canonical schema, each migration in its own transaction.

    Runs under the ``archie.db.lock`` flock, so concurrent callers (the orchestrator,
    ``archie stats``) migrate once. Callers must not already hold that lock. The database
    file (and its WAL and SHM files, when present) is then set to mode 0600;
    SQLite gives WAL and SHM files the database file's mode when it creates them.

    Args:
        db: Database path (``<home>/archie.db``).
        sessions_dir: Logs imported by migration 1; defaults to ``<db dir>/sessions``.

    Returns:
        The schema version after migrating.

    Raises:
        RuntimeError: If the database is newer than this code supports, or migration 8
            can't read the plugin manifests (it is rolled back).
        sqlite3.Error: If a migration fails (it is rolled back).
    """
    db = Path(db)
    sessions_dir = sessions_dir if sessions_dir is not None else db.parent / "sessions"
    db.parent.mkdir(parents=True, exist_ok=True)
    with _locked(db), closing(connect(db, create=True)) as conn:
        _restrict_mode(db)
        conn.isolation_level = None  # explicit transactions below
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(
                f"{db} has schema version {version}; this Archie supports up to "
                f"{len(MIGRATIONS)}. Update Archie."
            )
        for target in range(version + 1, len(MIGRATIONS) + 1):
            conn.execute("BEGIN IMMEDIATE")
            try:
                MIGRATIONS[target - 1](conn, sessions_dir)
                conn.execute(f"PRAGMA user_version = {target}")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
            log.info("Migrated %s to schema version %d", db, target)
            version = target
        return version


def _restrict_mode(db: Path) -> None:
    """Set the database and its WAL and SHM files to 0600; a failure is only logged."""
    for path in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        try:
            if path.exists():
                path.chmod(0o600)
        except OSError as exc:
            log.warning("Cannot set %s to mode 0600: %s", path, exc)


# ---------------------------------------------------------------------------
# Session rows
# ---------------------------------------------------------------------------

_INSERT_SQL = (
    f"INSERT INTO sessions ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})"
)
_SAVE_SQL = (
    _INSERT_SQL
    + " ON CONFLICT(session_id) DO UPDATE SET "
    + ", ".join(f"{column} = excluded.{column}" for column in COLUMNS[1:])
)


def _column_value(column: str, value: object) -> object:
    if column == "unseen":
        return int(bool(value))
    if column in ("question", "location") and value is not None:
        return msgspec.json.encode(value).decode("utf-8")
    return value


def _row_values(record: SessionDescriptor) -> tuple:
    return tuple(
        encode_name(record.name_source, record.name)
        if column == "name"
        else _column_value(column, getattr(record, column))
        for column in COLUMNS
    )


def _from_row(row: sqlite3.Row) -> SessionDescriptor:
    question = None
    if row["question"]:
        try:
            question = msgspec.json.decode(row["question"], type=PendingQuestion)
        except (msgspec.DecodeError, msgspec.ValidationError):
            log.warning("Ignoring an unreadable question for session %s", row["session_id"])
    location = None
    if row["location"]:
        try:
            location = msgspec.json.decode(row["location"], type=SessionLocation)
        except (msgspec.DecodeError, msgspec.ValidationError):
            log.warning("Ignoring an unreadable location for session %s", row["session_id"])
    name, name_source = decode_name(row["name"], row["session_id"])
    return SessionDescriptor(
        session_id=row["session_id"],
        workspace=row["workspace"],
        backend=row["backend"],
        name=name,
        status=row["status"],
        started_at=row["started_at"],
        name_source=name_source,
        error=row["error"],
        question=question,
        unseen=bool(row["unseen"]),
        model_key=row["model_key"],
        last_activity_at=row["last_activity_at"],
        ended_at=row["ended_at"],
        location=location,
    )


class SessionStore:
    """Reads and writes ``sessions`` rows; the database must already be migrated.

    Each call opens and closes its own connection, so one store can be used from
    worker threads.
    """

    def __init__(self, db: Path) -> None:
        self.db = Path(db)

    def migrate(self, sessions_dir: Path | None = None) -> int:
        """Run :func:`migrate` on this store's database."""
        return migrate(self.db, sessions_dir)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.db)) as conn, conn:
            yield conn

    def insert(
        self,
        record: SessionDescriptor,
        *,
        agent_token_hash: str | None = None,
        owner_id: str | None = None,
    ) -> None:
        """Insert a new row, with the hash of its agent token and its owner when it has them.

        Args:
            record: The session record.
            agent_token_hash: SHA-256 of the session's agent token (plan 090).
            owner_id: ID of the user who started the session (plan 100 D28); store-only,
                like ``agent_token_hash``, and attribution only: nothing reads it to decide
                access.

        Raises:
            sqlite3.IntegrityError: If a row with that session ID (or token hash) exists.
        """
        with self._conn() as conn:
            conn.execute(_INSERT_SQL, _row_values(record))
            if agent_token_hash is not None:
                conn.execute(
                    "UPDATE sessions SET agent_token_hash = ? WHERE session_id = ?",
                    (agent_token_hash, record.session_id),
                )
            if owner_id is not None:
                conn.execute(
                    "UPDATE sessions SET owner_id = ? WHERE session_id = ?",
                    (owner_id, record.session_id),
                )

    def session_for_token_hash(self, agent_token_hash: str) -> str | None:
        """The ID of the session whose agent token has this hash, or None."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT session_id FROM sessions WHERE agent_token_hash = ?",
                (agent_token_hash,),
            ).fetchone()
        return row["session_id"] if row is not None else None

    def owner_id(self, session_id: str) -> str | None:
        """The ID of the user who started a session, or None (no owner or no row)."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT owner_id FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return row["owner_id"] if row is not None else None

    def save(self, record: SessionDescriptor) -> None:
        """Write a whole record, inserting it if it has no row yet."""
        with self._conn() as conn:
            conn.execute(_SAVE_SQL, _row_values(record))

    def delete(self, session_id: str) -> None:
        """Delete one row (a stopped session that left no log, D19a); a missing row is fine."""
        with self._conn() as conn:
            conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))

    def get(self, session_id: str) -> SessionDescriptor | None:
        """Return one record, or None if there is no row."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return _from_row(row) if row is not None else None

    def list(self, include_ended: bool = False) -> list[SessionDescriptor]:
        """Return records newest first; ended ones only when ``include_ended``."""
        where = "" if include_ended else f"WHERE status NOT IN {_ENDED_SQL} "
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM sessions {where}ORDER BY started_at DESC, session_id DESC"
            ).fetchall()
        return [_from_row(row) for row in rows]

    def last_started_by_workspace(self) -> dict[str, str]:
        """The newest ``started_at`` of each workspace that has a session row."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT workspace, MAX(started_at) FROM sessions GROUP BY workspace"
            ).fetchall()
        return {row[0]: row[1] for row in rows}

    def set_model_name(self, session_id: str, name: str) -> SessionDescriptor | None:
        """Set a model-written name unless the user or its task named the session.

        Plan 083 D17; plan 131 D17 adds the task's (``agent``) name.

        Returns:
            The updated record, or None when there is no row or a user or task name stands.
        """
        with self._conn() as conn:
            cursor = conn.execute(
                "UPDATE sessions SET name = ? "
                "WHERE session_id = ? AND substr(name, 1, 5) != 'user:' "
                "AND substr(name, 1, 6) != 'agent:'",
                (encode_name("llm", name), session_id),
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return _from_row(row) if row is not None else None

    def update(self, session_id: str, **fields: object) -> SessionDescriptor:
        """Change some fields of one row and return the updated record.

        ``name`` and ``name_source`` share the ``name`` column: giving one keeps the
        stored value of the other.

        Raises:
            KeyError: If there is no row for ``session_id``.
            ValueError: If a field is not a record field stored in ``sessions``.
        """
        unknown = set(fields) - {*COLUMNS[1:], "name_source"}
        if unknown:
            raise ValueError(f"Unknown session fields: {', '.join(sorted(unknown))}")
        with self._conn() as conn:
            if "name" in fields or "name_source" in fields:
                stored = conn.execute(
                    "SELECT name FROM sessions WHERE session_id = ?", (session_id,)
                ).fetchone()
                if stored is None:
                    raise KeyError(session_id)
                name, source = decode_name(stored["name"], session_id)
                source = str(fields.pop("name_source", source))
                fields["name"] = encode_name(source, str(fields.get("name", name)))
            if fields:
                assignments = ", ".join(f"{column} = ?" for column in fields)
                values = [_column_value(column, value) for column, value in fields.items()]
                conn.execute(
                    f"UPDATE sessions SET {assignments} WHERE session_id = ?",
                    (*values, session_id),
                )
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        if row is None:
            raise KeyError(session_id)
        return _from_row(row)


# ---------------------------------------------------------------------------
# Task rows (plan 131)
# ---------------------------------------------------------------------------

TASK_COLUMNS = (
    "id",
    "title",
    "status",
    "skill",
    "sources",
    "session_id",
    "workspace",
    "backend",
    "model",
    "request",
    "brief",
    "plan",
    "review",
    "result",
    "created_by",
    "created_at",
    "updated_at",
)
"""Every column of ``tasks``; ``stalled`` is computed by the task service, never stored."""

TASK_TEXT_COLUMNS = ("request", "brief", "plan", "review", "result")
"""The task's text: up to 64 KiB for the request and 1 MiB for each artefact."""
TASK_SUMMARY_COLUMNS = tuple(c for c in TASK_COLUMNS if c not in TASK_TEXT_COLUMNS)
"""What :meth:`TaskStore.summaries` reads: every column but the text."""

_TASK_REQUIRED = frozenset({"title", "skill", "request", "brief", "created_at", "updated_at"})
_TASK_WRITABLE = frozenset(TASK_COLUMNS) - {"id", "created_at"}


def _task_value(column: str, value: object) -> object:
    if column == "sources":
        return json.dumps(list(value or ()))
    return value


def _task_values(row: sqlite3.Row) -> dict[str, object]:
    values = dict(row)
    values["sources"] = json.loads(values["sources"] or "[]")
    return values


def _task_from_row(row: sqlite3.Row) -> TaskRecord:
    """Convert one ``tasks`` row to the shared record (``stalled`` left False)."""
    return msgspec.convert(_task_values(row), TaskRecord)


def _summary_from_row(row: sqlite3.Row) -> TaskSummary:
    """Convert one row of :data:`TASK_SUMMARY_COLUMNS` to a summary (``stalled`` False)."""
    return msgspec.convert(_task_values(row), TaskSummary)


def _check_task_fields(fields: dict[str, object], allowed: frozenset[str]) -> None:
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Unknown task fields: {', '.join(sorted(unknown))}")


class TaskStore:
    """Reads and writes ``tasks`` rows; the database must already be migrated.

    It stores what it is given: the task service validates fields and decides which
    transitions are allowed. Lists are newest first (``created_at DESC, id DESC``).
    """

    def __init__(self, db: Path) -> None:
        self.db = Path(db)

    def migrate(self, sessions_dir: Path | None = None) -> int:
        """Run :func:`migrate` on this store's database."""
        return migrate(self.db, sessions_dir)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.db)) as conn, conn:
            yield conn

    def create(self, **fields: object) -> TaskRecord:
        """Insert a task (``pending`` unless ``status`` is given) and return it.

        Raises:
            ValueError: If a field isn't a column or a required one is missing.
            sqlite3.IntegrityError: If a value breaks a CHECK (an unknown status or skill).
        """
        _check_task_fields(fields, frozenset(TASK_COLUMNS) - {"id"})
        missing = _TASK_REQUIRED - set(fields)
        if missing:
            raise ValueError(f"Missing task fields: {', '.join(sorted(missing))}")
        values = {"status": "pending", **fields}
        columns = [column for column in TASK_COLUMNS if column in values]
        with self._conn() as conn:
            cursor = conn.execute(
                f"INSERT INTO tasks ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                [_task_value(column, values[column]) for column in columns],
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _task_from_row(row)

    def get(self, task_id: int) -> TaskRecord | None:
        """Return one task, or None when there is no row."""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _task_from_row(row) if row is not None else None

    def list(
        self,
        *,
        statuses: tuple[str, ...] = (),
        limit: int | None = None,
        offset: int = 0,
        by_updated: bool = False,
    ) -> list[TaskRecord]:
        """Return tasks with their text newest first, only those in ``statuses`` when given.

        ``by_updated`` orders by ``updated_at`` instead of ``created_at`` (the web board's
        latest ``done`` tasks: a done task is never changed again, so that is when it ended).
        """
        rows = self._select("*", statuses, limit, offset, by_updated)
        return [_task_from_row(row) for row in rows]

    def summaries(
        self,
        *,
        statuses: tuple[str, ...] = (),
        limit: int | None = None,
        offset: int = 0,
        by_updated: bool = False,
    ) -> list[TaskSummary]:
        """As :meth:`list`, without reading the text columns (:data:`TASK_TEXT_COLUMNS`)."""
        rows = self._select(", ".join(TASK_SUMMARY_COLUMNS), statuses, limit, offset, by_updated)
        return [_summary_from_row(row) for row in rows]

    def _select(
        self,
        columns: str,
        statuses: tuple[str, ...],
        limit: int | None,
        offset: int,
        by_updated: bool,
    ) -> list[sqlite3.Row]:
        sql = f"SELECT {columns} FROM tasks"
        params: list[object] = []
        if statuses:
            sql += f" WHERE status IN ({', '.join('?' for _ in statuses)})"
            params += statuses
        order = "updated_at" if by_updated else "created_at"
        sql += f" ORDER BY {order} DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params += [int(limit), int(offset)]
        with self._conn() as conn:
            return conn.execute(sql, params).fetchall()

    def update(self, task_id: int, **fields: object) -> TaskRecord:
        """Change some fields of one task, whatever its status, and return it.

        Raises:
            KeyError: If there is no task with that ID.
            ValueError: If a field isn't a writable column.
        """
        _check_task_fields(fields, _TASK_WRITABLE)
        with self._conn() as conn:
            if fields:
                assignments = ", ".join(f"{column} = ?" for column in fields)
                conn.execute(
                    f"UPDATE tasks SET {assignments} WHERE id = ?",
                    (*(_task_value(c, v) for c, v in fields.items()), task_id),
                )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return _task_from_row(row)

    def transition(
        self, task_id: int, from_statuses: tuple[str, ...], **fields: object
    ) -> TaskRecord | None:
        """Update a task only while its status is one of ``from_statuses`` (compare-and-set).

        Returns:
            The updated task, or None when it is in another status (nothing changes).

        Raises:
            KeyError: If there is no task with that ID.
            ValueError: If a field isn't a writable column, or no field or status is given.
        """
        _check_task_fields(fields, _TASK_WRITABLE)
        if not fields or not from_statuses:
            raise ValueError("transition needs fields and from_statuses")
        marks = ", ".join("?" for _ in from_statuses)
        assignments = ", ".join(f"{column} = ?" for column in fields)
        with self._conn() as conn:
            cursor = conn.execute(
                f"UPDATE tasks SET {assignments} WHERE id = ? AND status IN ({marks})",
                (*(_task_value(c, v) for c, v in fields.items()), task_id, *from_statuses),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return _task_from_row(row) if cursor.rowcount else None

    def delete(self, task_id: int) -> bool:
        """Delete one task; False when there was no row."""
        with self._conn() as conn:
            cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cursor.rowcount > 0
