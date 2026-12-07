"""Masked credential hints, stored at save time so pages never decrypt (plan 125)."""

import sqlite3
from contextlib import closing

import pytest
from archie_orchestrator import crypto
from archie_orchestrator.app import app, lifespan
from archie_orchestrator.credential_store import CredentialsLocked, CredentialStore
from archie_orchestrator.store import db_path
from archie_shared.config import home_dir
from archie_shared.credentials.providers import PROVIDERS, credential_hints, field_hint
from archie_shared.plugins.manifest import CredentialField, CredentialSpec

from tests.credential_fakes import credential_store, seed_credential
from tests.session_fakes import FakeRuntime, use_runtime

PAT = "github_pat_11ABCDEFG0123456789wxyz"


@pytest.mark.parametrize(
    ("spec", "value", "hint"),
    [
        (CredentialField("token"), "abcdefghijklmnop", "…mnop"),
        (CredentialField("token", prefix="github_pat_"), PAT, "github_pat_…wxyz"),
        (CredentialField("token", prefix="github_pat_"), "ghp_abcdefghijklmnop", "…mnop"),
        (CredentialField("token"), "short7c", "…"),
        (CredentialField("token", prefix="sk-"), "sk-abc", "sk-…"),
        (CredentialField("email", secret=False), "user@example.com", "user@example.com"),
    ],
)
def test_field_hint(spec, value, hint):
    assert field_hint(spec, value) == hint


def test_hints_follow_each_providers_spec():
    assert credential_hints("github", {"personal_token": PAT, "work_token": None}) == {
        "personal_token": "github_pat_…wxyz"
    }
    assert credential_hints(
        "jira", {"email": "u@example.com", "token": "ATATT3xFfGF0Tok3nTail", "cloud_id": "c-1"}
    ) == {"email": "u@example.com", "token": "ATATT…Tail", "cloud_id": "c-1"}
    assert credential_hints(
        "bedrock", {"aws_access_key_id": "AKIAEXAMPLE", "aws_secret_access_key": "s" * 40}
    ) == {"aws_access_key_id": "AKIAEXAMPLE", "aws_secret_access_key": "…ssss"}
    assert credential_hints("slack", {"access_token": "xoxp-1234567890"}) == {}
    assert credential_hints("github", {"unknown_field": "x" * 20}) == {}


def test_manifest_fields_take_names_or_mappings():
    spec = CredentialSpec(
        kind="static", fields=["a", CredentialField("b", secret=False, prefix="p_")]
    )
    assert spec.field_names() == ["a", "b"]
    assert spec.field_specs()[0] == CredentialField("a")
    assert PROVIDERS["jira"].fields == ["email", "token", "cloud_id"]
    with pytest.raises(ValueError, match="unique"):
        CredentialSpec(kind="static", fields=["a", CredentialField("a")])


def test_hints_are_stored_with_every_write_and_read_without_a_key():
    seed_credential("github", {"personal_token": PAT})
    seed_credential("jira", {"email": "u@example.com", "token": "ATATT3xFfGF0Tok3nTail"})
    seed_credential("slack", {"access_token": "xoxp-1234567890", "refresh_token": "r"})
    locked = CredentialStore(db_path(home_dir()), box_source=lambda: None)
    assert locked.hints() == {
        "github": {"personal_token": "github_pat_…wxyz"},
        "jira": {"email": "u@example.com", "token": "ATATT…Tail"},
        "slack": {},
    }
    credential_store().merge("github", lambda current: {**(current or {}), "work_token": PAT})
    assert locked.hints()["github"] == {
        "personal_token": "github_pat_…wxyz",
        "work_token": "github_pat_…wxyz",
    }


def _clear_hints() -> None:
    with closing(sqlite3.connect(db_path(home_dir()))) as conn, conn:
        conn.execute("UPDATE credentials SET hints = NULL")


def test_backfill_fills_rows_without_hints():
    seed_credential("github", {"personal_token": PAT})
    _clear_hints()
    store = credential_store()
    assert store.hints() == {"github": {}}
    assert store.backfill_hints() == 1
    assert store.hints() == {"github": {"personal_token": "github_pat_…wxyz"}}
    assert store.backfill_hints() == 0


def test_backfill_needs_a_key():
    with pytest.raises(CredentialsLocked):
        CredentialStore(db_path(home_dir()), box_source=lambda: None).backfill_hints()


def test_backfill_skips_a_row_that_does_not_decrypt(caplog):
    seed_credential("github", {"personal_token": PAT})
    _clear_hints()
    other = CredentialStore(db_path(home_dir()), box_source=lambda: crypto.SecretBox(b"\x01" * 32))
    assert other.backfill_hints() == 0
    assert any("github" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_lifespan_backfills_hints():
    seed_credential("github", {"personal_token": PAT})
    _clear_hints()
    with use_runtime(app, FakeRuntime()):
        async with lifespan(app):
            pass
    assert credential_store().hints() == {"github": {"personal_token": "github_pat_…wxyz"}}
