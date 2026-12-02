"""The ``/auth`` credentials page and its form routes (plan 101 D26)."""

import re
from datetime import UTC, datetime

import pytest
from archie_orchestrator import access, crypto
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.users import User
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import (
    credential_rows,
    credential_store,
    seed_credential,
    stored_credential,
)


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
ORIGIN = {"Origin": "http://test"}


@pytest.fixture(autouse=True)
def _app_state(monkeypatch):
    monkeypatch.setattr(app.state, "config", NexusConfig(), raising=False)
    monkeypatch.setattr(app.state, "start_time", datetime.now(UTC), raising=False)
    monkeypatch.setattr(app.state, "auth_service", AuthService(NexusConfig()), raising=False)


@pytest.fixture
def act_as(monkeypatch):
    """Make requests act as ``user``, logged in by cookie as a browser is."""

    def _act(user: User) -> None:
        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "cookie"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _section(html: str, heading: str) -> str:
    """The page's ``<section>`` whose heading is ``heading``."""
    start = html.index(f">{heading}</h3>")
    end = html.find("</section>", start)
    return html[start:end]


def _row(html: str, row_id: str) -> str:
    start = html.index(f'id="{row_id}"')
    return html[start : html.index("</tr>", start)]


@pytest.mark.asyncio
async def test_member_sees_their_providers_with_forms_and_system_status_without(act_as):
    act_as(MEMBER)
    async with _client() as http:
        response = await http.get("/auth")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    mine = _section(response.text, "Your credentials")
    jira = _row(mine, "credential-jira")
    assert 'action="/auth/credentials/jira"' in jira
    for field in ("email", "token", "cloud_id"):
        assert f'<label for="field-jira-{field}">{field}</label>' in jira
    assert re.search(r'name="token" type="password"', jira)
    assert re.search(r'name="email" type="text"', jira)
    assert 'autocomplete="off"' in jira and "value=" not in jira
    google = _row(mine, "credential-google")
    assert 'data-action="login"' in google and "Connect" in google
    assert "bedrock" not in mine and "openai" not in mine

    system = _section(response.text, "System")
    bedrock = _row(system, "credential-bedrock")
    assert "missing" in bedrock
    assert "<form" not in system and "Only an admin can change them" in system
    assert "OAuth clients" not in response.text
    assert 'href="/insights"' not in response.text


@pytest.mark.asyncio
async def test_post_saves_the_callers_static_credential_encrypted(act_as):
    act_as(MEMBER)
    seed_credential("jira", {"email": "r@x", "token": "root-tok", "cloud_id": "c"}, "root")
    fields = {"email": "a@example.com", "token": "alice-jira-token", "cloud_id": "cloud-1"}
    async with _client() as http:
        response = await http.post("/auth/credentials/jira", data=fields, headers=ORIGIN)
        page = await http.get(response.headers["location"])

    assert response.status_code == 303
    assert response.headers["location"] == "/auth?ok=saved&provider=jira"
    assert stored_credential("jira", "alice") == fields
    assert stored_credential("jira", "root")["token"] == "root-tok"
    row = next(r for r in credential_rows() if r["owner_id"] == "alice")
    assert row["scope"] == "USER" and row["provider"] == "jira"
    assert row["secret"].startswith("v1.")
    assert not any(value in row["secret"] for value in fields.values())
    assert "Saved the jira credential." in page.text
    assert "configured" in _row(page.text, "credential-jira")
    assert "alice-jira-token" not in page.text


@pytest.mark.asyncio
async def test_a_missing_field_is_refused_without_echoing_values(act_as):
    act_as(MEMBER)
    async with _client() as http:
        response = await http.post(
            "/auth/credentials/jira",
            data={"email": "a@example.com", "token": "half-typed-secret", "cloud_id": ""},
            headers=ORIGIN,
        )
        page = await http.get(response.headers["location"])

    assert response.status_code == 303
    assert "half-typed-secret" not in response.headers["location"]
    assert response.headers["location"] == "/auth?error=missing&provider=jira"
    assert stored_credential("jira", "alice") is None
    assert "Fill in every field for jira." in page.text


@pytest.mark.asyncio
async def test_the_page_never_contains_a_stored_secret(act_as):
    act_as(ADMIN)
    seed_credential(
        "github", {"personal_token": "gh-secret-p", "work_token": "gh-secret-w"}, "root"
    )
    seed_credential("openai", {"api_key": "sk-system-secret"}, None)
    seed_credential("google", {"access_token": "ya29-secret", "refresh_token": "1//r"}, "root")
    credential_store().put_oauth_client("google", "g-client", "g-client-secret")
    async with _client() as http:
        response = await http.get("/auth")

    assert response.status_code == 200
    for secret in ("gh-secret-p", "gh-secret-w", "sk-system-secret", "ya29-secret", "1//r"):
        assert secret not in response.text
    assert "g-client-secret" not in response.text
    assert "configured" in _row(response.text, "credential-github")


@pytest.mark.asyncio
async def test_admin_sees_system_forms_and_oauth_clients(act_as):
    act_as(ADMIN)
    credential_store().put_oauth_client("google", "g-client", "g-client-secret")
    async with _client() as http:
        response = await http.get("/auth")

    system = _section(response.text, "System")
    assert 'action="/auth/credentials/bedrock"' in system
    assert 'action="/auth/credentials/openai"' in system
    assert re.search(r'name="api_key" type="password"', system)
    clients = _section(response.text, "OAuth clients")
    google = _row(clients, "client-google")
    assert "g-client" in google and ">set<" in google
    assert 'action="/auth/clients/google"' in google
    assert 'action="/auth/clients/google/delete"' in google
    slack = _row(clients, "client-slack")
    assert "not set" in slack and "/delete" not in slack
    assert "client-notion" not in clients
    assert 'href="/insights"' in response.text


@pytest.mark.asyncio
async def test_admin_saves_a_system_credential_and_an_oauth_client(act_as):
    act_as(ADMIN)
    async with _client() as http:
        system = await http.post(
            "/auth/credentials/openai", data={"api_key": "sk-new"}, headers=ORIGIN
        )
        client = await http.post(
            "/auth/clients/google",
            data={"client_id": "g-id", "client_secret": "g-secret"},
            headers=ORIGIN,
        )

    assert system.status_code == 303 and client.status_code == 303
    assert client.headers["location"] == "/auth?ok=client_saved&provider=google"
    assert stored_credential("openai", None) == {"api_key": "sk-new"}
    assert [r["scope"] for r in credential_rows()] == ["SYSTEM"]
    stored = credential_store().oauth_client("google")
    assert (stored.client_id, stored.client_secret) == ("g-id", "g-secret")


@pytest.mark.asyncio
async def test_the_client_form_without_a_secret_keeps_the_stored_one(act_as):
    act_as(ADMIN)
    credential_store().put_oauth_client("google", "g-old", "g-secret")
    async with _client() as http:
        changed = await http.post(
            "/auth/clients/google", data={"client_id": "g-new", "client_secret": ""}, headers=ORIGIN
        )
        new = await http.post("/auth/clients/slack", data={"client_id": "s-id"}, headers=ORIGIN)
        page = await http.get("/auth")

    assert changed.headers["location"] == "/auth?ok=client_saved&provider=google"
    assert new.headers["location"] == "/auth?ok=client_saved&provider=slack"
    stored = credential_store().oauth_client("google")
    assert (stored.client_id, stored.client_secret) == ("g-new", "g-secret")
    assert credential_store().oauth_client("slack").client_secret is None  # a public client
    clients = _section(page.text, "OAuth clients")
    assert ">set<" in _row(clients, "client-google")
    assert "leave the secret empty to keep the current secret" in clients.lower()
    assert "Remove the client to clear it" in clients


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/auth/credentials/openai", {"api_key": "sk-member"}),
        ("/auth/credentials/bedrock/delete", {}),
        ("/auth/clients/google", {"client_id": "g-id", "client_secret": "s"}),
        ("/auth/clients/google/delete", {}),
    ],
)
async def test_member_writes_to_system_providers_or_clients_are_forbidden(act_as, path, data):
    seed_credential("bedrock", {"aws_access_key_id": "a"}, None)
    credential_store().put_oauth_client("google", "kept", None)
    act_as(MEMBER)
    async with _client() as http:
        response = await http.post(path, data=data, headers=ORIGIN)

    assert response.status_code == 403
    assert "Admin required" in response.text
    assert stored_credential("openai", None) is None
    assert stored_credential("bedrock", None) == {"aws_access_key_id": "a"}
    assert credential_store().oauth_client("google").client_id == "kept"


@pytest.mark.asyncio
async def test_remove_deletes_only_the_callers_row_and_clients(act_as):
    seed_credential("jira", {"email": "e", "token": "t", "cloud_id": "c"}, "alice")
    seed_credential("jira", {"email": "e", "token": "t", "cloud_id": "c"}, "root")
    credential_store().put_oauth_client("google", "g-id", "g-secret")
    act_as(MEMBER)
    async with _client() as http:
        page = await http.get("/auth")
        removed = await http.post("/auth/credentials/jira/delete", headers=ORIGIN)
        act_as(ADMIN)
        client = await http.post("/auth/clients/google/delete", headers=ORIGIN)

    assert 'action="/auth/credentials/jira/delete"' in _row(page.text, "credential-jira")
    assert removed.headers["location"] == "/auth?ok=removed&provider=jira"
    assert stored_credential("jira", "alice") is None
    assert stored_credential("jira", "root") is not None
    assert client.headers["location"] == "/auth?ok=client_removed&provider=google"
    assert credential_store().oauth_client("google") is None


@pytest.mark.asyncio
async def test_unknown_provider_and_crafted_notices(act_as):
    act_as(MEMBER)
    async with _client() as http:
        unknown = await http.post("/auth/credentials/nope", data={"x": "y"}, headers=ORIGIN)
        crafted = await http.get("/auth?error=<b>evil</b>&provider=<script>")
        known = await http.get("/auth?error=unknown&provider=<script>")

    assert unknown.headers["location"] == "/auth?error=unknown&provider=nope"
    assert "evil" not in crafted.text
    assert "<script>" not in known.text.split("<script>\nconst message")[0]
    assert "Unknown or disabled provider." in known.text


@pytest.mark.asyncio
async def test_without_a_key_the_page_says_so_and_writes_are_refused(act_as):
    act_as(MEMBER)
    crypto.set_key(None)
    async with _client() as http:
        page = await http.get("/auth")
        saved = await http.post(
            "/auth/credentials/jira",
            data={"email": "e", "token": "t", "cloud_id": "c"},
            headers=ORIGIN,
        )

    assert page.status_code == 200
    assert "credentials key is not set up" in page.text
    assert 'action="/auth/credentials/jira"' not in page.text
    assert saved.headers["location"] == "/auth?error=locked&provider=jira"


@pytest.mark.asyncio
async def test_auth_status_endpoint_remains_json(act_as):
    act_as(MEMBER)
    async with _client() as http:
        response = await http.get("/api/auth/status")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert {item["provider"] for item in response.json()} >= {"bedrock", "jira"}
