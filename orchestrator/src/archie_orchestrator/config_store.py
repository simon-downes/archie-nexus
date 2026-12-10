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
from archie_shared.config_errors import ConfigValidationError, FieldError, field_errors
from archie_shared.models import ModelEntry, load_models
from archie_shared.plugins.config import (
    PluginConfig,
    PluginConfigError,
    plugin_enabled,
    resolved_settings,
    validate_plugins,
)
from archie_shared.plugins.manifest import LoadedPlugin, load_manifests
from archie_shared.plugins.migrate import MigrationError, migrate_config
from archie_shared.removed_keys import strip_removed
from archie_shared.schemas import (
    HOST_KEYS,
    SUBAGENT_TIERS,
    CoreConfig,
    parse_nexus_config,
    split_raw,
)

from archie_orchestrator import schedules
from archie_orchestrator.credential_store import adopt_client_ids
from archie_orchestrator.store import MIGRATIONS, connect, db_path, migrate, now_iso, schema_version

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
# Validation (the error contract: archie_shared.config_errors)
# ---------------------------------------------------------------------------

_HOST_PATHS = frozenset(".".join(key) for key in HOST_KEYS)


class UnknownDocumentError(KeyError):
    """Not a config document: neither ``core`` nor ``plugin:<id>`` of a known plugin."""


def check_document(document: str, manifests: dict[str, LoadedPlugin] | None = None) -> str | None:
    """The plugin id of ``document`` (None for ``core``).

    Args:
        document: The document name.
        manifests: The loaded manifests, to save loading them again; None loads them.

    Raises:
        UnknownDocumentError: ``document`` isn't ``core`` or a known plugin's document.
    """
    if document == CORE:
        return None
    pid = document_plugin(document)
    if pid is None or pid not in (manifests if manifests is not None else load_manifests()):
        raise UnknownDocumentError(document)
    return pid


def _core_field_errors(exc: msgspec.ValidationError) -> list[FieldError]:
    """msgspec's error for a ``core`` value; a host key says where it is set instead."""
    return [
        FieldError(e.path, "This is a host setting: set it in config.yaml.")
        if e.path in _HOST_PATHS
        else e
        for e in field_errors(exc)
    ]


def context_errors(
    core: CoreConfig, catalog: dict[str, ModelEntry] | None = None
) -> list[FieldError]:
    """The rules that need more than the struct: the model catalogue (plan 125).

    - ``global.model`` and every ``agent.subagents.native`` tier are catalogue keys;
    - ``agent.compaction.tokens`` fits the native Light model's context, the model that
      summarises the transcript.

    ``kiro.default_model`` in ``kiro.models`` is a struct check (``KiroConfig``).
    """
    catalog = load_models() if catalog is None else catalog
    errors: list[FieldError] = []
    model = core.global_.model
    if model not in catalog:
        errors.append(FieldError("global.model", f"'{model}' isn't a model in the catalogue."))
    native = core.agent.subagents.native
    for tier in SUBAGENT_TIERS:
        key = getattr(native, tier)
        if key not in catalog:
            errors.append(
                FieldError(
                    f"agent.subagents.native.{tier}", f"'{key}' isn't a model in the catalogue."
                )
            )
    tokens = core.agent.compaction.tokens
    light = catalog.get(native.light)
    if tokens is not None and light is not None and tokens > light.context:
        errors.append(
            FieldError(
                "agent.compaction.tokens",
                f"Enter at most {light.context:,}, the context of the native Light tier's "
                f"model ({light.name}).",
            )
        )
    return errors


def validate_document(document: str, value: object) -> dict[str, Any]:
    """Validate a whole document's value and return it normalised (D4).

    Args:
        document: ``core`` or ``plugin:<id>``.
        value: The submitted value.

    Returns:
        The value to store.

    Raises:
        UnknownDocumentError: ``document`` isn't a config document.
        ConfigValidationError: The value doesn't validate; one error per problem found.
    """
    if schedules.document_schedule(document) is not None:
        if not isinstance(value, dict):
            raise ConfigValidationError([FieldError("", "The config must be an object.")])
        try:
            return normalize(value, schedules.ScheduleConfig)
        except msgspec.ValidationError as e:
            raise ConfigValidationError(field_errors(e)) from None
    pid = check_document(document)
    if not isinstance(value, dict):
        raise ConfigValidationError([FieldError("", "The config must be an object.")])
    if pid is None:
        try:
            normalized = normalize(value, CoreConfig)
        except msgspec.ValidationError as e:
            raise ConfigValidationError(_core_field_errors(e)) from None
        errors = context_errors(msgspec.convert(normalized, CoreConfig))
        if errors:
            raise ConfigValidationError(errors)
        return normalized
    try:
        normalized = normalize(value, PluginConfig)
    except msgspec.ValidationError as e:
        raise ConfigValidationError(field_errors(e)) from None
    try:
        validate_plugins({pid: msgspec.convert(normalized, PluginConfig)}, load_manifests())
    except PluginConfigError as e:
        raise ConfigValidationError(e.errors) from None
    return normalized


def effective_value(
    document: str, value: dict[str, Any], manifests: dict[str, LoadedPlugin] | None = None
) -> dict[str, Any] | None:
    """The document's full value with every default filled; None if it doesn't validate.

    A plugin's ``settings`` are its manifest defaults merged with the stored ones, and its
    ``enabled`` is resolved (``plugin_enabled``: without a stored value, a plugin that
    declares a credential is disabled). Pass ``manifests`` when computing several, so they
    are loaded once.
    """
    manifests = manifests if manifests is not None else load_manifests()
    try:
        if schedules.document_schedule(document) is not None:
            return msgspec.to_builtins(msgspec.convert(value, schedules.ScheduleConfig))
        pid = check_document(document, manifests)
        if pid is None:
            return msgspec.to_builtins(msgspec.convert(value, CoreConfig, strict=False))
        config = msgspec.convert(value, PluginConfig, strict=False)
        full = msgspec.to_builtins(config)
        full["enabled"] = plugin_enabled(pid, {pid: config}, manifests)
        full["settings"] = resolved_settings(pid, {pid: config}, manifests)
        return full
    except (UnknownDocumentError, msgspec.ValidationError, ValueError):
        return None


class HistoryEntry(msgspec.Struct, frozen=True):
    """One ``config_history`` row: a saved version of a document.

    Attributes:
        document: ``core`` or ``plugin:<id>``.
        revision: The revision this save made.
        old_value: The stored value before it; None for a new document.
        new_value: The stored value it saved.
        user_id: Who saved it; None for the import.
        username: Their name at the time; None for the import.
        changed_at: When, ISO 8601 UTC.
    """

    document: str
    revision: int
    old_value: dict[str, Any] | None
    new_value: dict[str, Any]
    user_id: str | None
    username: str | None
    changed_at: str


HISTORY_LIMIT: Final = 200


def read_history(db: Path, limit: int = HISTORY_LIMIT) -> list[HistoryEntry]:
    """The latest ``limit`` saves of any document, newest first; empty before migration 7.

    Raises:
        sqlite3.Error: The database can't be read for another reason.
    """
    if not Path(db).exists():
        return []
    try:
        with closing(connect(db)) as conn:
            rows = conn.execute(
                "SELECT * FROM config_history ORDER BY history_id DESC LIMIT ?", (limit,)
            ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return []
        raise
    return [
        HistoryEntry(
            document=row["document"],
            revision=row["revision"],
            old_value=json.loads(row["old_value"]) if row["old_value"] is not None else None,
            new_value=json.loads(row["new_value"]),
            user_id=row["user_id"],
            username=row["username"],
            changed_at=row["changed_at"],
        )
        for row in rows
    ]


def core_defaults() -> dict[str, Any]:
    """The ``core`` document's full value when nothing is stored: every code default."""
    return msgspec.to_builtins(CoreConfig())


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


class ConfigConflict(Exception):  # noqa: N818 — names the condition, as HTTP 409 does
    """The document's revision isn't the one the save expected; nothing was saved.

    Attributes:
        document: The document.
        revision: Its current revision.
    """

    def __init__(self, document: str, revision: int) -> None:
        super().__init__(
            f"The {document} config has changed since it was loaded (it is now revision "
            f"{revision}). Reload it and make the change again."
        )
        self.document = document
        self.revision = revision


def save_document(
    db: Path,
    document: str,
    value: object,
    *,
    revision: int,
    user_id: str | None,
    username: str | None,
) -> StoredDocument:
    """Validate and save one whole document: all or nothing.

    The save bumps the revision and records the old and new value in ``config_history``.
    A value equal to the stored one saves nothing and returns the stored document (D11).
    The next ``ConfigSource.get()`` sees the change.

    Args:
        db: The ``archie.db`` path; migrated first if its schema isn't current.
        document: ``core`` or ``plugin:<id>``.
        value: The whole new value.
        revision: The revision the caller loaded; 0 for a document never saved.
        user_id: Who saved it, for ``updated_by`` and the history.
        username: The same user's name at the time, for the history.

    Raises:
        UnknownDocumentError: ``document`` isn't a config document.
        ConfigValidationError: The value doesn't validate.
        ConfigConflict: ``revision`` isn't the current one.
    """
    normalized = validate_document(document, value)
    if schema_version(db) != len(MIGRATIONS):
        migrate(db)
    with _transaction(db) as conn:
        row = conn.execute("SELECT * FROM config WHERE document = ?", (document,)).fetchone()
        current = _from_row(row) if row is not None else None
        current_revision = current.revision if current is not None else 0
        if revision != current_revision:
            raise ConfigConflict(document, current_revision)
        if current is not None and current.value == normalized:
            return current
        return _write(conn, document, normalized, old=current, user_id=user_id, username=username)


ENABLE_TRIES: Final = 3
"""How many times :func:`set_plugin_enabled` retries a save that lost a revision race."""


def set_plugin_enabled(
    db: Path, plugin_id: str, enabled: bool, *, user_id: str | None, username: str | None
) -> StoredDocument:
    """Store ``enabled`` in the plugin's document, keeping everything else (plan 127).

    Enabling and disabling are direct actions with no form revision, so this reads the
    document and saves it at the revision it read, again if another save got there first.

    Raises:
        UnknownDocumentError: There is no such plugin.
        ConfigValidationError: The stored document doesn't validate.
        ConfigConflict: Every try lost the race.
    """
    document = plugin_document(plugin_id)
    for attempt in range(ENABLE_TRIES):
        stored = read_document(db, document)
        try:
            return save_document(
                db,
                document,
                {**stored.value, "enabled": enabled},
                revision=stored.revision,
                user_id=user_id,
                username=username,
            )
        except ConfigConflict:
            if attempt == ENABLE_TRIES - 1:
                raise
    raise AssertionError("unreachable")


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
    """Replace ``path`` atomically with the host keys only, keeping its mode.

    A symlinked ``config.yaml`` (a dotfiles checkout) keeps its link: the target is
    rewritten, as the old ``archie auth login`` settings writer did.
    """
    path = path.resolve()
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


_ADOPTION_NOTES: Final = {
    "stored": "moved {key} into {db} as the {pid} OAuth client",
    "same": "removed {key}: the {pid} OAuth client in {db} already has it",
    "kept": "removed {key}: kept the {pid} OAuth client in {db}, whose client ID differs",
    "dynamic": "removed {key}: {pid} registers its OAuth client itself",
    "static": "removed {key}: {pid} doesn't use OAuth",
    "unknown": "removed {key}: there is no {pid} provider",
}


def _adopt_client_ids(db: Path, client_ids: dict[str, str]) -> list[str]:
    """Store dropped ``plugins.<id>.auth.client_id`` values in ``oauth_clients`` (plan 122).

    Returns:
        One note per client ID.
    """
    if not client_ids:
        return []
    outcomes = adopt_client_ids(db, client_ids)
    return [
        _ADOPTION_NOTES[outcome].format(key=f"plugins.{pid}.auth.client_id", pid=pid, db=db.name)
        for pid, outcome in outcomes.items()
    ]


def _convert(raw: dict, path: Path) -> tuple[dict, list[str], dict[str, str]]:
    """Convert an old-format file: 070 ``tools``/``auth`` into ``plugins``, then drop the
    keys removed in 122 (plan 125 D1; this was ``archie config migrate``).

    Returns:
        The converted mapping, one note per change, and the OAuth client IDs to adopt.

    Raises:
        ConfigError: The old sections can't be converted.
    """
    try:
        migrated = migrate_config(raw)
    except MigrationError as e:
        raise ConfigError(f"{path}: {e}") from None
    stripped = strip_removed(migrated.data)
    return stripped.data, [*migrated.notes, *stripped.notes], stripped.client_ids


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

    1. Parse it, convert an old format (070 ``tools``/``auth`` sections, keys removed in
       122), and validate the result as the pre-import ``NexusConfig``.
    2. Copy the file to ``config.yaml.bak-<UTC stamp>``.
    3. Store the dropped ``plugins.<id>.auth.client_id`` values as OAuth clients (their
       own transaction; an existing client wins, so a rerun is harmless).
    4. Store ``core`` and one ``plugin:<id>`` per plugin, revision 1, with history rows
       that have no user, in one transaction. Every plugin's ``enabled`` is written out
       (``true`` unless the file said otherwise), so the plugins the file had enabled by
       default stay enabled (plan 127).
    5. Rewrite the file with the host keys only.

    Without a file it stores an empty ``core`` document, so the import still runs once.

    Returns:
        What was imported, or None when a ``core`` document already existed.

    Raises:
        ConfigError: The file can't be read, converted or validated; nothing is stored
            and the file is unchanged.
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
    raw, notes, client_ids = _convert(raw, path)
    parse_nexus_config(raw, path)
    host, core, plugins = split_raw(raw)
    try:
        documents = {CORE: normalize(core, CoreConfig)} | {
            plugin_document(pid): normalize(value, PluginConfig) for pid, value in plugins.items()
        }
    except msgspec.ValidationError as e:  # parse_nexus_config passed, so not expected
        raise ConfigError(f"Validation error in {path}: {e}") from None
    # The file's plugins were enabled unless it said otherwise; keep that (plan 127).
    for pid in load_manifests():
        value = documents.setdefault(plugin_document(pid), {})
        if value.get("enabled") is None:
            value["enabled"] = True
    # A config that loads today still upgrades; saves enforce these rules (D10).
    for error in context_errors(msgspec.convert(documents[CORE], CoreConfig)):
        log.warning("Imported config: %s: %s Fix it in Settings.", error.path, error.message)

    backup = _backup_path(path)
    shutil.copy2(path, backup)
    notes += _adopt_client_ids(db, client_ids)
    with _transaction(db) as conn:
        if _has_core(conn):
            log.info("Config was imported by another process; %s left as is", path)
            return None
        for document, value in documents.items():
            _write(conn, document, value, old=None, user_id=None, username=None)
    _rewrite_host_only(path, host)
    for note in notes:
        log.info("Imported config: %s", note)
    log.info(
        "Imported %s into %s (%s); backup at %s. %s now holds only the host keys.",
        path,
        db.name,
        ", ".join(sorted(documents)),
        backup,
        CONFIG_FILE,
    )
    return ImportResult(documents=tuple(sorted(documents)), backup=backup, notes=tuple(notes))
