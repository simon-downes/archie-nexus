"""Agent config sync on the orchestrator: replies, token auth, owner scoping and storage
(plans 090, 101 D21)."""

import dataclasses
import sqlite3
from contextlib import closing

import msgspec
import pytest
from archie_orchestrator import crypto
from archie_orchestrator.agent_api import answer_sync
from archie_orchestrator.app import app
from archie_orchestrator.credential_store import CredentialsLocked
from archie_orchestrator.crypto import DecryptError
from archie_orchestrator.docker import DockerError
from archie_orchestrator.store import SessionStore, db_path
from archie_shared.agent_sync import SyncItem, SyncRequest, SyncResponse, token_hash, version_of
from archie_shared.config import ConfigError, home_dir
from archie_shared.schemas import NexusConfig
from starlette.testclient import TestClient

from tests.credential_fakes import seed_credential
from tests.session_fakes import FakeRuntime, make_tracker, record, serve

TOKEN = "agent-token-0123456789"
# SHA-256 hex digests, computed outside the code under test.
TOKEN_SHA256 = "2ff1ec381ff9d272347c4d8e0e309fd0a22ac9a12a1e2040d31992f4f4dbd458"
PREPARED_TOKEN = "prepared-agent-token"
PREPARED_TOKEN_SHA256 = "6fb962242047becb7f4dacf7fd2f792502337a1abedfc802abbbb38da15c7fa0"
LIVE = "proj-01ktoken0001"
DEFAULTS = msgspec.to_builtins(NexusConfig())


def _answer(request, *, config=None, config_error=None, store=None):
    def load_config():
        if config_error is not None:
            raise ConfigError(config_error)
        return config or NexusConfig()

    def lookup(provider):
        if isinstance(store, Exception):
            raise store
        return (store or {}).get(provider)

    return answer_sync(request, load_config=load_config, lookup=lookup)


# ---------------------------------------------------------------------------
# answer_sync
# ---------------------------------------------------------------------------


def test_config_not_held_is_sent_with_its_version():
    response = _answer(SyncRequest())
    assert response.config == SyncItem(version=version_of(DEFAULTS), value=DEFAULTS)
    assert (response.config_error, response.credentials, response.credential_errors) == (
        None,
        {},
        {},
    )


def test_unchanged_versions_send_nothing():
    entry = {"personal_token": "p"}
    request = SyncRequest(config=version_of(DEFAULTS), credentials={"github": version_of(entry)})
    assert _answer(request, store={"github": entry}) == SyncResponse()


def test_changed_and_absent_credentials_are_sent():
    entry = {"personal_token": "new"}
    request = SyncRequest(
        config=version_of(DEFAULTS),
        credentials={"github": version_of({"personal_token": "old"}), "notion": None},
    )
    response = _answer(request, store={"github": entry})
    assert response.config is None
    assert response.credentials == {
        "github": SyncItem(version=version_of(entry), value=entry),
        "notion": SyncItem(version=version_of(None), value=None),
    }


def test_version_is_16_hex_and_ignores_key_order():
    assert version_of({"a": 1, "b": 2}) == version_of({"b": 2, "a": 1})
    assert len(version_of(None)) == 16
    assert version_of({"a": 1}) != version_of({"a": 2})


def test_invalid_config_is_reported_and_not_sent():
    response = _answer(SyncRequest(), config_error="Validation error in config.yaml: bad key")
    assert response.config is None
    assert response.config_error == "Validation error in config.yaml: bad key"


def test_unknown_provider_and_non_mapping_entry_are_errors():
    request = SyncRequest(credentials={"nosuch": None, "github": None})
    response = _answer(request, store={"github": "oops"})
    assert response.credentials == {}
    assert response.credential_errors == {
        "nosuch": "unknown provider 'nosuch'",
        "github": "the stored 'github' entry isn't a mapping",
    }


def test_unreadable_store_names_only_the_exception_type():
    request = SyncRequest(credentials={"github": None})
    response = _answer(request, store=ValueError("Invalid YAML: personal_token: s3cret"))
    assert response.credential_errors == {
        "github": "the credential store can't be read (ValueError)"
    }
    assert b"s3cret" not in msgspec.json.encode(response)


def test_a_locked_store_or_an_undecryptable_row_is_an_error_per_name():
    request = SyncRequest(credentials={"github": None})
    locked = _answer(request, store=CredentialsLocked())
    assert locked.credential_errors == {"github": "credentials key not set up"}
    broken = _answer(request, store=DecryptError("encrypted with another key"))
    assert broken.credential_errors == {
        "github": "the stored 'github' credential can't be decrypted"
    }
    assert locked.credentials == broken.credentials == {}


def test_store_is_not_read_without_credentials():
    response = _answer(SyncRequest(config=version_of(DEFAULTS)), store=RuntimeError("unread"))
    assert response == SyncResponse()


# ---------------------------------------------------------------------------
# POST /api/agent/sync
# ---------------------------------------------------------------------------


def _with_token(
    tracker, session_id: str, token: str, *, live: bool = True, owner_id: str | None = None
) -> None:
    item = record(session_id) if live else record(session_id, status="stopped", ended_at="x")
    tracker.store.insert(item, agent_token_hash=token_hash(token), owner_id=owner_id)
    if live:
        tracker._records[session_id] = item


def _post(headers: dict, body: bytes = b"{}"):
    return TestClient(app).post("/api/agent/sync", content=body, headers=headers)


def test_sync_with_a_live_sessions_token_returns_the_host_config():
    (home_dir() / "config.yaml").write_text("global:\n  model: bedrock-claude-sonnet-4-6\n")
    with serve(app) as tracker:
        _with_token(tracker, LIVE, TOKEN)
        response = _post({"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    body = msgspec.json.decode(response.content, type=SyncResponse)
    assert body.config is not None
    assert body.config.value["global"]["model"] == "bedrock-claude-sonnet-4-6"


GITHUB_A = {"personal_token": "alice-p", "work_token": "alice-w"}
GITHUB_B = {"personal_token": "bob-p", "work_token": "bob-w"}
BEDROCK = {"aws_access_key_id": "AKIA-SYS", "aws_secret_access_key": "sys-secret"}
WANTED = b'{"credentials": {"github": null, "bedrock": null}}'


def _sync_as(owner_id: str | None) -> SyncResponse:
    with serve(app) as tracker:
        _with_token(tracker, LIVE, TOKEN, owner_id=owner_id)
        response = _post({"Authorization": f"Bearer {TOKEN}"}, WANTED)
    assert response.status_code == 200
    return msgspec.json.decode(response.content, type=SyncResponse)


@pytest.fixture
def two_users():
    seed_credential("github", GITHUB_A, "alice")
    seed_credential("github", GITHUB_B, "bob")
    seed_credential("bedrock", BEDROCK, None)


def test_a_session_gets_its_owners_credentials_and_the_system_ones(two_users):
    body = _sync_as("alice")
    assert body.credentials["github"].value == GITHUB_A
    assert body.credentials["bedrock"].value == BEDROCK
    assert body.credential_errors == {}


def test_another_owners_session_gets_its_own(two_users):
    assert _sync_as("bob").credentials["github"].value == GITHUB_B


def test_an_owner_with_nothing_stored_gets_absent_but_the_system_ones(two_users):
    carol = _sync_as("carol")
    assert carol.credentials["github"] == SyncItem(version=version_of(None), value=None)
    assert carol.credentials["bedrock"].value == BEDROCK


def test_an_unowned_session_gets_no_user_credentials(two_users):
    body = _sync_as(None)
    assert body.credentials["github"].value is None
    assert body.credentials["bedrock"].value == BEDROCK
    assert b"alice-p" not in msgspec.json.encode(body)


def test_without_a_key_the_sync_reports_each_credential(two_users):
    crypto.set_key(None)
    body = _sync_as("alice")
    assert body.credentials == {}
    assert body.credential_errors == {
        "bedrock": "credentials key not set up",
        "github": "credentials key not set up",
    }
    assert body.config is not None  # the config still syncs


def test_syncs_reuse_one_credential_store(two_users, monkeypatch):
    from archie_orchestrator import agent_api

    built = []
    real = agent_api.CredentialStore

    def counting(*args, **kwargs):
        built.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(agent_api, "CredentialStore", counting)
    monkeypatch.delattr(app.state, "sync_credentials", raising=False)
    monkeypatch.delattr(app.state, "auth_service", raising=False)
    with serve(app) as tracker:
        _with_token(tracker, LIVE, TOKEN, owner_id="alice")
        for _ in range(3):
            response = _post({"Authorization": f"Bearer {TOKEN}"}, WANTED)
            assert response.status_code == 200
    assert len(built) == 1


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer someone-else"},
        {"Authorization": TOKEN},
        {"Authorization": f"Basic {TOKEN}"},
        # Seven characters, like "Bearer ": only the scheme check refuses it.
        {"Authorization": f"Digest {TOKEN}"},
    ],
    ids=["no-header", "empty", "unknown", "no-scheme", "basic", "digest"],
)
def test_sync_without_a_valid_token_is_401(headers):
    with serve(app) as tracker:
        _with_token(tracker, LIVE, TOKEN)
        response = _post(headers)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}


def test_sync_with_an_ended_sessions_token_is_401():
    with serve(app) as tracker:
        _with_token(tracker, LIVE, TOKEN, live=False)
        response = _post({"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 401


def test_sync_rejects_a_malformed_body():
    with serve(app) as tracker:
        _with_token(tracker, LIVE, TOKEN)
        response = _post({"Authorization": f"Bearer {TOKEN}"}, b'{"config": 5}')
    assert response.status_code == 400
    assert response.json()["error"].startswith("invalid sync request")


# ---------------------------------------------------------------------------
# Token storage
# ---------------------------------------------------------------------------


def test_token_hash_is_the_sha256_hex_of_the_token():
    assert token_hash(TOKEN) == TOKEN_SHA256


def test_token_hash_is_stored_looked_up_and_kept_by_record_writes(tmp_path):
    store = SessionStore(db_path(tmp_path))
    store.migrate()
    store.insert(record("a-01k0000001"), agent_token_hash="h1", owner_id="alice")
    store.insert(record("b-01k0000002"), agent_token_hash="h3")
    store.insert(record("c-01k0000003"))  # a second row without a token
    store.save(record("a-01k0000001", status="working"))
    assert store.session_for_token_hash("h1") == ("a-01k0000001", "alice")
    assert store.session_for_token_hash("h3") == ("b-01k0000002", None)
    assert store.session_for_token_hash("h2") is None
    with pytest.raises(sqlite3.IntegrityError):
        store.insert(record("d-01k0000004"), agent_token_hash="h1")


class _TokenRuntime(FakeRuntime):
    def prepare(self, workspace, config, backend):
        prepared = super().prepare(workspace, config, backend)
        return dataclasses.replace(prepared, agent_token=PREPARED_TOKEN)


async def test_create_stores_the_hash_of_the_prepared_token():
    tracker = make_tracker(runtime=_TokenRuntime(run_error=DockerError("docker run", "x", 1)))
    created = await tracker.create("proj", backend="native", name=None, config=NexusConfig())
    with closing(sqlite3.connect(tracker.store.db)) as conn:
        [(stored,)] = conn.execute(
            "SELECT agent_token_hash FROM sessions WHERE session_id = ?", (created.session_id,)
        ).fetchall()
    # The hash at rest, never the token itself (plan 090 D1).
    assert stored == PREPARED_TOKEN_SHA256
    assert PREPARED_TOKEN not in stored
    assert tracker.store.session_for_token_hash(PREPARED_TOKEN_SHA256) == (created.session_id, None)
    await tracker.close()


async def test_create_without_a_token_stores_none():
    tracker = make_tracker(runtime=FakeRuntime(run_error=DockerError("docker run", "x", 1)))
    await tracker.create("proj", backend="native", name=None, config=NexusConfig())
    await tracker.create("proj", backend="native", name=None, config=NexusConfig())
    assert tracker.store.session_for_token_hash(token_hash("")) is None
    await tracker.close()
