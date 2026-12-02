"""Tests for orchestrator auth provider and credential endpoints (plan 101 D27)."""

import pytest
from archie_orchestrator import access, crypto
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.users import User
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import TEST_ADMIN_ID, credential_rows, stored_credential


@pytest.fixture(autouse=True)
def _app_state(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    app.state.config = NexusConfig()
    app.state.auth_service = AuthService(app.state.config)


GITHUB = {"personal_token": "personal-secret", "work_token": "work-secret"}
JIRA = {"email": "user@example.com", "token": "jira-secret", "cloud_id": "c1"}
BEDROCK = {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s", "aws_session_token": "t"}


def _user(user_id: str, role: str = "MEMBER") -> User:
    return User(
        user_id=user_id,
        username=user_id,
        password_hash="",
        totp_secret=None,
        role=role,
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )


@pytest.fixture
def act_as(monkeypatch):
    """Make requests act as the given user (by bearer, as the CLI does)."""

    def _act(user: User) -> None:
        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "bearer"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


async def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _by_provider(status: list[dict]) -> dict[str, dict]:
    return {item["provider"]: item for item in status}


@pytest.mark.asyncio
async def test_post_credentials_route_removed():
    async with await client() as http:
        response = await http.post("/credentials", content=b"bedrock: {}")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_provider_discovery_is_complete_and_secret_free():
    async with await client() as http:
        response = await http.get("/api/auth/providers")
    assert response.status_code == 200
    providers = {item["name"]: item for item in response.json()}
    assert set(providers) == {
        "cloudflare",
        "notion",
        "slack",
        "github",
        "aws",
        "scalr",
        "jira",
        "google",
        "bedrock",
        "datadog",
        "incident_io",
        "openai",
        "kiro",
    }
    assert providers["datadog"]["fields"] == ["api_key", "app_key"]
    assert "site" not in providers["datadog"]  # D8: site is plugins.datadog.settings.site
    assert providers["incident_io"]["fields"] == ["api_key"]
    assert providers["cloudflare"]["fields"] == ["api_token"]
    assert "site" not in providers["incident_io"]
    assert providers["bedrock"]["fields"] == [
        "aws_access_key_id",
        "aws_secret_access_key",
        "aws_session_token",
    ]
    assert "client_secret" not in response.text


@pytest.mark.asyncio
async def test_static_credential_replacement_and_deletion_preserve_other_entries():
    async with await client() as http:
        response = await http.put("/api/auth/credential/github", json=GITHUB)
        assert response.status_code == 200
        assert response.json()["state"] == "configured"
        response = await http.put("/api/auth/credential/incident_io", json={"api_key": "other"})
        assert response.status_code == 200
        response = await http.put(
            "/api/auth/credential/github", json={"personal_token": "p2", "work_token": "w2"}
        )
        assert response.status_code == 200
        response = await http.delete("/api/auth/credential/github")
        assert response.status_code == 200
        assert response.json()["state"] == "missing"

    assert [(row["owner_id"], row["provider"]) for row in credential_rows()] == [
        (TEST_ADMIN_ID, "incident_io")
    ]
    assert stored_credential("incident_io") == {"api_key": "other"}


@pytest.mark.asyncio
async def test_a_put_stores_the_fields_encrypted_and_no_response_holds_a_secret():
    async with await client() as http:
        put = await http.put("/api/auth/credential/github", json=GITHUB)
        status = await http.get("/api/auth/status")
        providers = await http.get("/api/auth/providers")
    [row] = credential_rows()
    assert row["secret"].startswith("v1.")
    for value in GITHUB.values():
        assert value not in row["secret"]
        assert value not in put.text and value not in status.text and value not in providers.text


@pytest.mark.asyncio
async def test_two_users_each_put_jira_and_see_only_their_own(act_as):
    alice, bob = _user("alice"), _user("bob")
    async with await client() as http:
        act_as(alice)
        assert (await http.put("/api/auth/credential/jira", json=JIRA)).status_code == 200
        alice_status = _by_provider((await http.get("/api/auth/status")).json())
        act_as(bob)
        bob_before = _by_provider((await http.get("/api/auth/status")).json())
        bob_jira = {"email": "bob@example.com", "token": "bob-secret", "cloud_id": "c2"}
        assert (await http.put("/api/auth/credential/jira", json=bob_jira)).status_code == 200
        assert (await http.delete("/api/auth/credential/jira")).status_code == 200
        act_as(alice)
        alice_after = _by_provider((await http.get("/api/auth/status")).json())

    assert (alice_status["jira"]["configured"], alice_status["jira"]["scope"]) == (True, "user")
    assert bob_before["jira"]["configured"] is False
    # Bob's PUT and DELETE changed only Bob's row.
    assert alice_after["jira"]["configured"] is True
    assert stored_credential("jira", "alice") == JIRA
    assert stored_credential("jira", "bob") is None
    assert [(row["scope"], row["owner_id"]) for row in credential_rows()] == [("USER", "alice")]


@pytest.mark.asyncio
async def test_status_lists_system_providers_with_their_scope(act_as):
    act_as(_user("alice"))
    async with await client() as http:
        status = _by_provider((await http.get("/api/auth/status")).json())
    assert status["bedrock"]["scope"] == "system"
    assert status["openai"]["scope"] == "system"
    assert status["github"]["scope"] == "user"


@pytest.mark.asyncio
async def test_a_member_cannot_write_a_system_provider(act_as):
    act_as(_user("alice"))
    bedrock = BEDROCK
    async with await client() as http:
        put = await http.put("/api/auth/credential/bedrock", json=bedrock)
        delete = await http.delete("/api/auth/credential/openai")
    assert (put.status_code, put.json()) == (403, {"error": "admin required"})
    assert (delete.status_code, delete.json()) == (403, {"error": "admin required"})
    assert credential_rows() == []


@pytest.mark.asyncio
async def test_an_admin_put_of_bedrock_creates_the_system_row(act_as):
    act_as(_user("root", role="ADMIN"))
    bedrock = BEDROCK
    async with await client() as http:
        response = await http.put("/api/auth/credential/bedrock", json=bedrock)
    assert response.status_code == 200
    assert (response.json()["configured"], response.json()["scope"]) == (True, "system")
    assert [(r["scope"], r["owner_id"], r["provider"]) for r in credential_rows()] == [
        ("SYSTEM", "", "bedrock")
    ]
    # Every user sees the one system credential.
    act_as(_user("alice"))
    async with await client() as http:
        status = _by_provider((await http.get("/api/auth/status")).json())
    assert status["bedrock"]["configured"] is True


@pytest.mark.asyncio
async def test_without_a_key_credential_routes_answer_503():
    crypto.set_key(None)
    async with await client() as http:
        responses = [
            await http.get("/api/auth/status"),
            await http.get("/api/auth/providers"),
            await http.put("/api/auth/credential/github", json=GITHUB),
            await http.delete("/api/auth/credential/github"),
            await http.post("/api/auth/login/google"),
            await http.post("/api/auth/refresh/google"),
        ]
    for response in responses:
        assert (response.status_code, response.json()) == (
            503,
            {"error": "credentials key not set up"},
        )
    assert credential_rows() == []


@pytest.mark.asyncio
async def test_static_credential_validation_does_not_modify_existing():
    async with await client() as http:
        assert (
            await http.put(
                "/api/auth/credential/github", json={"personal_token": "keep", "work_token": "w"}
            )
        ).status_code == 200
        response = await http.put("/api/auth/credential/github", json={**GITHUB, "extra": "bad"})
    assert response.status_code == 400
    assert stored_credential("github")["personal_token"] == "keep"


@pytest.mark.asyncio
async def test_github_requires_both_tokens_and_rejects_legacy_token():
    async with await client() as http:
        legacy = await http.put("/api/auth/credential/github", json={"token": "old"})
        partial = await http.put("/api/auth/credential/github", json={"personal_token": "p"})
        status = (await http.get("/api/auth/status")).json()
    assert legacy.status_code == 400
    assert partial.status_code == 400
    assert "work_token" in partial.json()["error"]
    github = next(item for item in status if item["provider"] == "github")
    assert github["state"] == "missing"


@pytest.mark.asyncio
async def test_github_provider_lists_both_fields_and_no_env():
    async with await client() as http:
        providers = {item["name"]: item for item in (await http.get("/api/auth/providers")).json()}
    assert providers["github"]["fields"] == ["personal_token", "work_token"]
    assert providers["github"]["env"] == {}
    assert providers["github"]["set_env"] is False


@pytest.mark.asyncio
async def test_unknown_and_oauth_static_updates_are_actionable():
    async with await client() as http:
        assert (await http.put("/api/auth/credential/nope", json={})).status_code == 404
        response = await http.put("/api/auth/credential/google", json={"access_token": "x"})
    assert response.status_code == 400
    assert "OAuth" in response.json()["error"]


@pytest.mark.asyncio
async def test_an_undecryptable_row_reports_needs_reauthentication():
    from tests.credential_fakes import seed_credential

    seed_credential("github", GITHUB)
    crypto.set_key(bytes(range(1, 33)))  # another key
    async with await client() as http:
        status = _by_provider((await http.get("/api/auth/status")).json())
    assert status["github"]["state"] == "needs_reauthentication"
    assert status["github"]["configured"] is False
