"""The config documents API under /api/config (plan 125): members read, admins write."""

import pytest
from archie_orchestrator import access, config_store
from archie_orchestrator.app import app
from archie_orchestrator.config_source import config_source
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.users import User
from archie_shared.config import home_dir
from httpx import ASGITransport, AsyncClient


@pytest.fixture(autouse=True)
def _imported():
    (home_dir() / "config.yaml").write_text(
        "global:\n  workspace_root: ~/projects\nagent:\n  turn_cost_limit: 12.5\n"
        "plugins:\n  datadog:\n    settings: {site: us5.datadoghq.com}\n"
    )
    migrate(db_path(home_dir()))
    config_store.import_config(home_dir())


def _user(role: str) -> User:
    return User(
        user_id=f"{role.lower()}-1",
        username=role.lower(),
        password_hash="",
        totp_secret=None,
        role=role,
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )


@pytest.fixture
def act_as(monkeypatch):
    """Make requests act as the given role (by bearer, as the CLI does)."""

    def _act(role: str) -> None:
        user = _user(role)

        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "bearer"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_anonymous_requests_are_refused(monkeypatch):
    async def nobody(scope, policy):
        return None

    monkeypatch.setattr(access, "resolve_user", nobody)
    async with _client() as http:
        response = await http.get("/api/config")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_a_member_reads_every_document(act_as):
    act_as("MEMBER")
    async with _client() as http:
        listing = await http.get("/api/config")
        core = await http.get("/api/config/core")
        datadog = await http.get("/api/config/plugins/datadog")
        jira = await http.get("/api/config/plugins/jira")
    assert listing.status_code == 200
    names = [d["document"] for d in listing.json()["documents"]]
    assert names[0] == "core" and "plugin:datadog" in names and "plugin:jira" in names
    assert names[1:] == sorted(names[1:])
    body = core.json()
    assert body["revision"] == 1
    assert body["value"] == {"agent": {"turn_cost_limit": 12.5}}
    assert body["effective"]["agent"]["compaction"]["percent"] == 80
    assert "workspace_root" not in body["effective"]["global"]
    assert datadog.json()["value"] == {
        "enabled": True,
        "settings": {"site": "us5.datadoghq.com"},
    }
    assert jira.json()["revision"] == 1 and jira.json()["value"] == {"enabled": True}
    assert jira.json()["effective"]["enabled"] is True


@pytest.mark.asyncio
async def test_a_member_cannot_write(act_as):
    act_as("MEMBER")
    async with _client() as http:
        response = await http.put("/api/config/core", json={"revision": 1, "value": {}})
    assert response.status_code == 403
    assert config_store.read_document(db_path(home_dir()), "core").revision == 1


@pytest.mark.asyncio
async def test_an_admin_saves_core_and_the_config_follows(act_as):
    act_as("ADMIN")
    async with _client() as http:
        response = await http.put(
            "/api/config/core",
            json={"revision": 1, "value": {"agent": {"turn_cost_limit": 3}}},
        )
    assert response.status_code == 200
    body = response.json()
    assert (body["revision"], body["updated_by"]) == (2, "admin-1")
    assert body["value"] == {"agent": {"turn_cost_limit": 3.0}}
    assert config_source.get().agent.turn_cost_limit == 3.0


@pytest.mark.asyncio
async def test_an_admin_saves_a_new_plugin_document(act_as):
    act_as("ADMIN")
    async with _client() as http:
        response = await http.put(
            "/api/config/plugins/jira", json={"revision": 1, "value": {"enabled": False}}
        )
    assert response.status_code == 200 and response.json()["revision"] == 2
    assert config_source.get().plugins["jira"].enabled is False


@pytest.mark.asyncio
async def test_field_errors_are_a_422_and_save_nothing(act_as):
    act_as("ADMIN")
    async with _client() as http:
        response = await http.put(
            "/api/config/core",
            json={"revision": 1, "value": {"agent": {"compaction": {"percent": 10}}}},
        )
    assert response.status_code == 422
    assert response.json() == {
        "error": "Not saved: 1 error.",
        "errors": [
            {"path": "agent.compaction.percent", "message": "Enter a whole number of at least 50."}
        ],
    }
    assert config_store.read_document(db_path(home_dir()), "core").revision == 1


@pytest.mark.asyncio
async def test_a_stale_revision_is_a_409(act_as):
    act_as("ADMIN")
    async with _client() as http:
        first = await http.put("/api/config/core", json={"revision": 1, "value": {}})
        second = await http.put(
            "/api/config/core", json={"revision": 1, "value": {"kiro": {"effort": "low"}}}
        )
    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["revision"] == 2
    assert "Reload" in second.json()["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"{", b"[]", b'{"value": {}}', b'{"revision": 1, "value": 3}'])
async def test_a_malformed_body_is_a_400(act_as, body):
    act_as("ADMIN")
    async with _client() as http:
        response = await http.put("/api/config/core", content=body)
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_an_unknown_plugin_is_a_404(act_as):
    act_as("ADMIN")
    async with _client() as http:
        got = await http.get("/api/config/plugins/nope")
        put = await http.put("/api/config/plugins/nope", json={"revision": 0, "value": {}})
    assert got.status_code == 404 and put.status_code == 404
