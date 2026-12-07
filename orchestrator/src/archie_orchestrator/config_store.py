"""Config documents in ``archie.db`` (plan 125): reads, saves and the one-time import.

The database owns every config key except the host keys in ``config.yaml``
(:data:`archie_shared.schemas.HOST_KEYS`). There is one JSON document per ``config`` row:
``core`` (:class:`~archie_shared.schemas.CoreConfig`) and ``plugin:<id>``
(:class:`~archie_shared.plugins.config.PluginConfig`). Each has a ``revision`` that every
save bumps, and every saved version is kept in ``config_history``. A document holds only
the keys that were set (D4), so code defaults keep applying to the rest.

:func:`import_config` copies ``config.yaml`` into the database once, on the first
``archie serve`` after migration 7: it runs only while there is no ``core`` row.

Like :mod:`archie_orchestrator.store`, everything here is synchronous ``sqlite3`` with
one short-lived connection per call; async callers use ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import msgspec
import yaml
from archie_shared.config import ConfigError, read_yaml
from archie_shared.plugins.config import PluginConfig
from archie_shared.schemas import CoreConfig, parse_nexus_config, split_raw

from archie_orchestrator.store import connect, db_path, now_iso

log = logging.getLogger(__name__)

CORE: Final = "core"
PLUGIN_PREFIX: Final = "plugin:"
CONFIG_FILE: Final = "config.yaml"

_HOST_HEADER = (
    "# Host settings only. Everything else is in archie.db: change it in Settings in the\n"
    "# web UI. Keys: global.workspace_root, orchestrator.profiles, mounts.\n"
)


def plugin_document(plugin_id: str) -> str:
    """The document name of a plugin's config: ``plugin:<id>``."""
    return f"{PLUGIN_PREFIX}{plugin_id}"


def document_plugin(document: str) -> str | None:
    """The plugin id of a ``plugin:<id>`` document, or None for any other name."""
    return document[len(PLUGIN_PREFIX) :] if document.startswith(PLUGIN_PREFIX) else None


class StoredDocument(msgspec.Struct, frozen=True):
    """One ``config`` row.

    Attributes:
        document: ``core`` or ``plugin:<id>``.
        revision: Bumped by every save; 0 for a document that has never been saved.
        value: The stored (sparse) value.
        updated_at: When it was last saved, ISO 8601 UTC; None if never.
        updated_by: The user ID that saved it; None for the import or if never saved.
    """

    document: str
    revision: int
    value: dict[str, Any]
    updated_at: str | None = None
    updated_by: str | None = None


def _encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def revisions(db: Path) -> tuple[tuple[str, int], ...] | None:
    """``(document, revision)`` of every row, sorted; None before the import.

    "Before the import" is no database, no ``config`` table (a schema older than 7) or no
    ``core`` row. Never creates or migrates the database.

    Raises:
        sqlite3.Error: The database can't be read for another reason.
    """
    if not Path(db).exists():
        return None
    try:
        with closing(connect(db)) as conn:
            rows = conn.execute(
                "SELECT document, revision FROM config ORDER BY document"
            ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return None
        raise
    result = tuple((row[0], row[1]) for row in rows)
    return result if any(document == CORE for document, _ in result) else None


def read_documents(db: Path) -> dict[str, StoredDocument]:
    """Every stored document by name; empty without a database or ``config`` table.

    Raises:
        sqlite3.Error: The database can't be read for another reason.
        ValueError: A stored value isn't a JSON object.
    """
    if not Path(db).exists():
        return {}
    try:
        with closing(connect(db)) as conn:
            rows = conn.execute("SELECT * FROM config ORDER BY document").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return {}
        raise
    return {row["document"]: _from_row(row) for row in rows}


def _from_row(row: sqlite3.Row) -> StoredDocument:
    value = json.loads(row["value"])
    if not isinstance(value, dict):
        raise ValueError(f"the stored {row['document']} config isn't a JSON object")
    return StoredDocument(
        document=row["document"],
        revision=row["revision"],
        value=value,
        updated_at=row["updated_at"],
        updated_by=row["updated_by"],
    )


def read_document(db: Path, document: str) -> StoredDocument:
    """One document; revision 0 and ``{}`` when it has never been saved."""
    found = read_documents(db).get(document)
    return found if found is not None else StoredDocument(document=document, revision=0, value={})


# ---------------------------------------------------------------------------
# Normalising a value (D4)
# ---------------------------------------------------------------------------


def _prune(normalized: Any, given: Any) -> Any:
    """``normalized`` limited to the keys of ``given``, recursively through mappings."""
    if isinstance(normalized, dict) and isinstance(given, dict):
        return {key: _prune(normalized[key], given[key]) for key in given if key in normalized}
    return normalized


def normalize(value: dict[str, Any], struct_type: type) -> dict[str, Any]:
    """``value`` with each given key typed by ``struct_type``, and no other keys.

    ``{"agent": {"turn_cost_limit": "5"}}`` becomes ``{"agent": {"turn_cost_limit": 5.0}}``;
    defaults aren't added, so they keep following the code.

    Raises:
        msgspec.ValidationError: ``value`` doesn't fit ``struct_type``.
    """
    converted = msgspec.convert(value, struct_type, strict=False)
    return _prune(msgspec.to_builtins(converted), value)


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


@contextmanager
def _transaction(db: Path) -> Iterator[sqlite3.Connection]:
    """A ``BEGIN IMMEDIATE`` transaction on a migrated database."""
    with closing(connect(db)) as conn:
        conn.isolation_level = None  # explicit transaction below
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")


def _write(
    conn: sqlite3.Connection,
    document: str,
    value: dict[str, Any],
    *,
    old: StoredDocument | None,
    user_id: str | None,
    username: str | None,
) -> StoredDocument:
    """Upsert one document at the next revision and record it in ``config_history``."""
    revision = (old.revision if old is not None else 0) + 1
    now = now_iso()
    encoded = _encode(value)
    conn.execute(
        "INSERT INTO config (document, value, revision, updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (document) DO UPDATE SET value = excluded.value, "
        "revision = excluded.revision, updated_at = excluded.updated_at, "
        "updated_by = excluded.updated_by",
        (document, encoded, revision, now, user_id),
    )
    conn.execute(
        "INSERT INTO config_history "
        "(document, revision, old_value, new_value, user_id, username, changed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            document,
            revision,
            _encode(old.value) if old is not None else None,
            encoded,
            user_id,
            username,
            now,
        ),
    )
    return StoredDocument(document, revision, value, updated_at=now, updated_by=user_id)


# ---------------------------------------------------------------------------
# The one-time import
# ---------------------------------------------------------------------------


def _backup_path(path: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = path.with_name(f"{path.name}.bak-{stamp}")
    candidate = base
    n = 0
    while candidate.exists():
        n += 1
        candidate = base.with_name(f"{base.name}-{n}")
    return candidate


def _rewrite_host_only(path: Path, host: dict[str, Any]) -> None:
    """Replace ``path`` atomically with the host keys only, keeping its mode."""
    text = _HOST_HEADER + (
        yaml.safe_dump(host, sort_keys=False, default_flow_style=False) if host else ""
    )
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _has_core(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM config WHERE document = ?", (CORE,)).fetchone() is not None


class ImportResult(msgspec.Struct, frozen=True):
    """What :func:`import_config` did.

    Attributes:
        documents: The documents it stored, sorted.
        backup: The copy of the original ``config.yaml``, or None when there was no file.
        notes: One line per conversion of an old-format key.
    """

    documents: tuple[str, ...]
    backup: Path | None = None
    notes: tuple[str, ...] = ()


def import_config(home: Path) -> ImportResult | None:
    """Copy ``<home>/config.yaml`` into ``archie.db`` if no ``core`` document exists yet.

    The database must be migrated. In order (plan 125 D9):

    1. Parse and validate the whole file as the pre-import ``NexusConfig``.
    2. Copy it to ``config.yaml.bak-<UTC stamp>``.
    3. Store ``core`` and one ``plugin:<id>`` per configured plugin, revision 1, with
       history rows that have no user, in one transaction.
    4. Rewrite the file with the host keys only.

    Without a file it stores an empty ``core`` document, so the import still runs once.

    Returns:
        What was imported, or None when a ``core`` document already existed.

    Raises:
        ConfigError: The file can't be read or doesn't validate; nothing is stored and
            the file is unchanged.
        OSError: The backup or the rewrite failed. After a failed rewrite the documents
            are stored, so the next load reports the file's database-owned keys.
    """
    home = Path(home)
    db = db_path(home)
    path = home / CONFIG_FILE
    with closing(connect(db)) as conn:
        if _has_core(conn):
            return None
    if not path.exists():
        with _transaction(db) as conn:
            if _has_core(conn):
                return None
            _write(conn, CORE, {}, old=None, user_id=None, username=None)
        log.info("No %s to import; stored an empty core config in %s", CONFIG_FILE, db.name)
        return ImportResult(documents=(CORE,))

    raw = read_yaml(path)
    if not isinstance(raw, dict):
        raise ConfigError(f"Validation error in {path}: the top level must be a mapping")
    parse_nexus_config(raw, path)
    host, core, plugins = split_raw(raw)
    try:
        documents = {CORE: normalize(core, CoreConfig)} | {
            plugin_document(pid): normalize(value or {}, PluginConfig)
            for pid, value in plugins.items()
        }
    except msgspec.ValidationError as e:  # parse_nexus_config passed, so not expected
        raise ConfigError(f"Validation error in {path}: {e}") from None

    backup = _backup_path(path)
    shutil.copy2(path, backup)
    with _transaction(db) as conn:
        if _has_core(conn):
            log.info("Config was imported by another process; %s left as is", path)
            return None
        for document, value in documents.items():
            _write(conn, document, value, old=None, user_id=None, username=None)
    _rewrite_host_only(path, host)
    log.info(
        "Imported %s into %s (%s); backup at %s. %s now holds only the host keys.",
        path,
        db.name,
        ", ".join(sorted(documents)),
        backup,
        CONFIG_FILE,
    )
    return ImportResult(documents=tuple(sorted(documents)), backup=backup)
