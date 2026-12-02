"""Seeding and reading encrypted credentials in the test's ``archie.db`` (plan 101).

Every test runs with :data:`TEST_KEY` loaded (``tests/conftest.py``), and the root
``conftest.py`` answers agent syncs from the same store for :data:`TEST_ADMIN_ID`, so a
credential seeded here is what orchestrator and agent code under test read.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from archie_orchestrator.credential_store import CredentialStore
from archie_orchestrator.crypto import SecretBox
from archie_orchestrator.store import db_path
from archie_shared.config import home_dir

TEST_ADMIN_ID = "test-admin"
"""The user the test login bypass acts as, and the owner of seeded user credentials."""

TEST_KEY = bytes(range(32))
"""The credentials key every test runs with."""


def test_box() -> SecretBox:
    """A box for :data:`TEST_KEY`."""
    return SecretBox(TEST_KEY)


def credential_store(home: Path | None = None) -> CredentialStore:
    """A store over ``archie.db`` in ``home`` (the test's ARCHIE_HOME_DIR), with the test key."""
    return CredentialStore(db_path(home or home_dir()), box_source=test_box)


def seed_credential(
    provider: str,
    fields: dict[str, Any],
    owner_id: str | None = TEST_ADMIN_ID,
    *,
    home: Path | None = None,
) -> None:
    """Store ``fields`` as ``provider``'s credential: the system row, or ``owner_id``'s."""
    credential_store(home).put(provider, owner_id, fields)


def stored_credential(
    provider: str, owner_id: str | None = TEST_ADMIN_ID, *, home: Path | None = None
) -> dict[str, Any] | None:
    """``provider``'s stored fields for ``owner_id`` (the system row for system providers)."""
    return credential_store(home).get(provider, owner_id)


def typed_lookup(provider: str, credential_type: type | None = None) -> Any:
    """``runtime_environment``'s ``lookup`` over the test store, for :data:`TEST_ADMIN_ID`."""
    return credential_store().typed(provider, TEST_ADMIN_ID)


def credential_rows(home: Path | None = None) -> list[dict[str, Any]]:
    """Every ``credentials`` row as stored (``secret`` still encrypted), in key order."""
    db = db_path(home or home_dir())
    if not db.exists():
        return []
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM credentials ORDER BY scope, owner_id, provider"
        ).fetchall()
    return [dict(row) for row in rows]
