"""The live config: ``config.yaml``'s host keys plus the documents in ``archie.db``.

Since plan 125 the database owns every key except the host keys
(:data:`archie_shared.schemas.HOST_KEYS`). :meth:`ConfigSource.get` assembles both into
one ``NexusConfig`` on use, so a saved document or a file edit applies without restarting
the orchestrator. The result is cached against the file's stat signature (mtime, size,
inode) and the documents' revisions, so a repeated read costs one ``stat`` and one small
query until something changes. Paths are resolved from ``ARCHIE_HOME_DIR`` on every call.

Before the import (no database, no ``config`` table or no ``core`` document; see
:func:`archie_orchestrator.config_store.import_config`) the whole file is the config, as
it was before plan 125. After it, a database-owned key in the file is a load error that
names the Settings page where the key now lives.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from archie_shared.config import ConfigError, home_dir
from archie_shared.plugins.manifest import load_manifests
from archie_shared.schemas import (
    NexusConfig,
    assemble,
    load_host_raw,
    load_nexus_config,
)

from archie_orchestrator import config_store
from archie_orchestrator.store import db_path

log = logging.getLogger(__name__)

_FileSignature = tuple[str, int, int, int] | tuple[str, None]
_Signature = tuple[_FileSignature, tuple[tuple[str, int], ...] | None]


def _file_signature(path: Path) -> _FileSignature:
    try:
        st = path.stat()
    except FileNotFoundError:
        return (str(path), None)
    return (str(path), st.st_mtime_ns, st.st_size, st.st_ino)


class ConfigSource:
    """Load the Nexus config on demand, reloading when the file or a document changes.

    Args:
        home: The Archie home; None resolves ``ARCHIE_HOME_DIR`` on each call. The file
            is ``<home>/config.yaml`` and the database ``<home>/archie.db``.
    """

    def __init__(self, home: Path | None = None) -> None:
        self._home = home
        self._lock = threading.Lock()
        self._signature: _Signature | None = None
        self._config: NexusConfig | None = None
        self._last_valid: NexusConfig | None = None
        self._warned: _Signature | None = None
        self._dropped: frozenset[str] = frozenset()

    def _resolve(self) -> tuple[Path, Path]:
        home = self._home if self._home is not None else home_dir()
        return home / config_store.CONFIG_FILE, db_path(home)

    def _current_signature(self) -> _Signature:
        path, db = self._resolve()
        try:
            revisions = config_store.revisions(db)
        except sqlite3.Error as exc:
            raise ConfigError(f"Cannot read the config from {db.name}: {exc}") from None
        return (_file_signature(path), revisions)

    def get(self) -> NexusConfig:
        """Return the current config; raise ``ConfigError`` if it is invalid."""
        path, db = self._resolve()
        signature = self._current_signature()
        with self._lock:
            if signature == self._signature and self._config is not None:
                return self._config
        if signature[1] is None:
            # Before the import the whole file is the config; a missing file is defaults.
            if self._home is None:
                config = load_nexus_config()
            else:
                config = load_nexus_config(path) if path.exists() else NexusConfig()
        else:
            config = self._assemble(path, db)
        with self._lock:
            if self._signature is not None and signature != self._signature:
                log.info("Reloaded the config")
            self._signature = signature
            self._config = config
            self._last_valid = config
            self._warned = None
        return config

    def _assemble(self, path: Path, db: Path) -> NexusConfig:
        host = load_host_raw(path, strays="error")
        try:
            documents = config_store.read_documents(db)
        except (sqlite3.Error, ValueError) as exc:
            raise ConfigError(f"Cannot read the config from {db.name}: {exc}") from None
        core = documents[config_store.CORE].value if config_store.CORE in documents else {}
        known = load_manifests()
        plugins: dict[str, object] = {}
        dropped: set[str] = set()
        for name, stored in documents.items():
            pid = config_store.document_plugin(name)
            if pid is None:
                continue
            if pid in known:
                plugins[pid] = stored.value
            else:
                dropped.add(pid)
        new = frozenset(dropped) - self._dropped
        if new:
            log.warning("Ignoring stored config for unknown plugins: %s", ", ".join(sorted(new)))
        self._dropped = frozenset(dropped)
        return assemble(host, core, plugins)

    def latest(self) -> NexusConfig:
        """Return the current config, or the last valid one if it is invalid.

        Logs one warning per invalid version. Raises ``ConfigError`` only when no valid
        config has been loaded yet.
        """
        try:
            return self.get()
        except ConfigError as exc:
            with self._lock:
                last_valid = self._last_valid
            try:
                signature: _Signature | None = self._current_signature()
            except ConfigError:
                signature = None
            with self._lock:
                first_warning = signature is None or signature != self._warned
                self._warned = signature
            if last_valid is None:
                raise
            if first_warning:
                log.warning("Invalid config; using the last valid config. %s", exc)
            return last_valid


config_source = ConfigSource()
