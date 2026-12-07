"""Admin management of OAuth clients: ``/api/auth/clients``."""

import sqlite3
from contextlib import closing

import pytest
from archie_orchestrator import access, crypto
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.store import db_path
from archie_orchestrator.users import User
from archie_shared.config import home_dir
from archie_shared.plugins.config import PluginConfig
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import credential_store
from tests.credential_fakes import test_box as key_box  # not named test_*: not collected

SECRET = "g-client-secret-value"


def _user(user_id: str, role: str) -> User:
    return User(
        user_id=user_id,
        username=user_id,
        password_hash="",
        totp_secret=None,
        role=role,
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )


ADMIN = _user("root", "ADMIN")
MEMBER = _user("alice", "MEMBER")


@pytest.fixture(autouse=True)
def _app_state(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    config = NexusConfig(plugins={"google": PluginConfig(enabled=True)})
    monkeypatch.setattr(app.state, "config", config, raising=False)
    monkeypatch.setattr(app.state, "auth_service", AuthService(config), raising=False)


@pytest.fixture
def act_as(monkeypatch):
    """Make requests act as the given user (by bearer, as the CLI does)."""

    def _act(user: User) -> None:
        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "bearer"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _rows() -> list[tuple]:
    db = db_path(home_dir())
    if not db.exists():
        return []
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            "SELECT provider, client_id, secret FROM oauth_clients ORDER BY provider"
        ).fetchall()


@pytest.mark.asyncio
async def test_admin_put_then_get_shows_the_client_and_never_the_secret(act_as):
    act_as(ADMIN)
    async with _client() as http:
        put = await http.put(
            "/api/auth/clients/google", json={"client_id": "g-client", "client_secret": SECRET}
        )
        get = await http.get("/api/auth/clients")

    assert (put.status_code, put.json()) == (
        200,
        {"provider": "google", "client_id": "g-client", "has_secret": True},
    )
    assert (get.status_code, get.json()) == (
        200,
        [{"provider": "google", "client_id": "g-client", "has_secret": True}],
    )
    assert SECRET not in put.text and SECRET not in get.text
    [(provider, client_id, secret)] = _rows()
    assert (provider, client_id) == ("google", "g-client")
    assert secret.startswith("v1.") and SECRET not in secret
    assert key_box().decrypt(secret, crypto.oauth_client_aad("google")) == SECRET
    assert credential_store().oauth_client("google").client_secret == SECRET


@pytest.mark.asyncio
async def test_a_put_replaces_the_client_and_without_a_secret_stores_a_public_client(act_as):
    act_as(ADMIN)
    async with _client() as http:
        await http.put("/api/auth/clients/slack", json={"client_id": "s1", "client_secret": "x"})
        put = await http.put("/api/auth/clients/slack", json={"client_id": " s2 "})
        empty = await http.put(
            "/api/auth/clients/google", json={"client_id": "g", "client_secret": ""}
        )
        listed = (await http.get("/api/auth/clients")).json()
    assert put.json() == {"provider": "slack", "client_id": "s2", "has_secret": False}
    assert empty.json()["has_secret"] is False
    assert listed == [
        {"provider": "google", "client_id": "g", "has_secret": False},
        {"provider": "slack", "client_id": "s2", "has_secret": False},
    ]
    assert _rows() == [("google", "g", None), ("slack", "s2", None)]


@pytest.mark.asyncio
async def test_a_put_without_a_secret_replaces_a_stored_secret(act_as):
    """Unlike the plugin page's form, the API PUT replaces: no secret means a public client."""
    act_as(ADMIN)
    credential_store().put_oauth_client("google", "g", SECRET)
    async with _client() as http:
        put = await http.put("/api/auth/clients/google", json={"client_id": "g"})
    assert put.json() == {"provider": "google", "client_id": "g", "has_secret": False}
    assert credential_store().oauth_client("google").client_secret is None


@pytest.mark.asyncio
async def test_delete_removes_the_client(act_as):
    act_as(ADMIN)
    async with _client() as http:
        await http.put("/api/auth/clients/google", json={"client_id": "g", "client_secret": "s"})
        first = await http.delete("/api/auth/clients/google")
        second = await http.delete("/api/auth/clients/google")
        listed = await http.get("/api/auth/clients")
    assert (first.status_code, first.json()) == (200, {"provider": "google", "deleted": True})
    assert second.json() == {"provider": "google", "deleted": False}
    assert listed.json() == []
    assert _rows() == []


@pytest.mark.asyncio
async def test_a_member_gets_403_on_every_client_route(act_as):
    credential_store().put_oauth_client("google", "g", "s")
    act_as(MEMBER)
    async with _client() as http:
        responses = [
            await http.get("/api/auth/clients"),
            await http.put(
                "/api/auth/clients/google", json={"client_id": "mine", "client_secret": "m"}
            ),
            await http.delete("/api/auth/clients/google"),
        ]
    for response in responses:
        assert (response.status_code, response.json()) == (403, {"error": "admin required"})
    [(_, client_id, _)] = _rows()
    assert client_id == "g"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "status", "error"),
    [
        ("nope", 404, "Unknown auth provider 'nope'"),
        ("github", 400, "Provider 'github' is not an OAuth provider"),
        (
            "notion",
            400,
            "OAuth provider 'notion' registers its client dynamically; it has no admin-managed client",
        ),
    ],
)
async def test_providers_without_an_admin_client_are_refused(act_as, provider, status, error):
    act_as(ADMIN)
    async with _client() as http:
        put = await http.put(f"/api/auth/clients/{provider}", json={"client_id": "c"})
        delete = await http.delete(f"/api/auth/clients/{provider}")
    assert (put.status_code, put.json()) == (status, {"error": error})
    assert (delete.status_code, delete.json()) == (status, {"error": error})
    assert _rows() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [b"{}", b'{"client_id": "  "}', b'{"client_id": "c", "extra": 1}', b"not json"],
    ids=["missing", "blank", "unknown-field", "not-json"],
)
async def test_an_invalid_body_is_400_and_stores_nothing(act_as, body):
    act_as(ADMIN)
    async with _client() as http:
        response = await http.put("/api/auth/clients/google", content=body)
    assert response.status_code == 400
    assert "error" in response.json()
    assert _rows() == []


@pytest.mark.asyncio
async def test_without_a_key_the_client_routes_answer_503(act_as):
    act_as(ADMIN)
    crypto.set_key(None)
    async with _client() as http:
        responses = [
            await http.get("/api/auth/clients"),
            await http.put("/api/auth/clients/google", json={"client_id": "g"}),
            await http.delete("/api/auth/clients/google"),
        ]
    for response in responses:
        assert (response.status_code, response.json()) == (
            503,
            {"error": "credentials key not set up"},
        )
    assert _rows() == []


@pytest.mark.asyncio
async def test_providers_lists_the_admin_client_id_for_google(act_as):
    credential_store().put_oauth_client("google", "admin-client", SECRET)
    act_as(MEMBER)
    async with _client() as http:
        response = await http.get("/api/auth/providers")
    google = next(item for item in response.json() if item["name"] == "google")
    assert google["client_id"] == "admin-client"
    assert SECRET not in response.text
