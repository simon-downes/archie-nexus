"""OAuth login, callback and refresh on the stored credential rows: only admins start logins or refresh; a flow stays bound to the user who started it."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from archie_orchestrator import access
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthError, AuthService, ProviderUnavailableError
from archie_orchestrator.users import User
from archie_shared.plugins.config import PluginConfig
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import (
    credential_rows,
    credential_store,
    seed_credential,
    stored_credential,
)


class FakeResponse:
    def __init__(self, data, *, status_code=200):
        self.data = data
        self.status_code = status_code
        self.is_error = status_code >= 400

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


class FakeTransport:
    async def request(self, method, url, **kwargs):
        assert method == "POST"
        assert kwargs["data"]["code_verifier"]
        return FakeResponse(
            {"access_token": "access", "refresh_token": "refresh", "expires_in": 3600}
        )


class RefreshTransport:
    async def request(self, method, url, **kwargs):
        assert method == "POST"
        assert kwargs["data"] == {
            "grant_type": "refresh_token",
            "refresh_token": "old-refresh",
            "client_id": "client",
        }
        return FakeResponse(
            {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}
        )


class RecordingTransport:
    """Answers every request with ``data`` and records (method, url, form)."""

    def __init__(self, data, *, status_code=200):
        self.response = FakeResponse(data, status_code=status_code)
        self.requests = []

    async def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs.get("data")))
        return self.response


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def fixed_clock(monkeypatch):
    """Freeze ``datetime.now`` in auth.py at 2026-01-01T12:00:00+00:00."""
    monkeypatch.setattr("archie_orchestrator.auth.datetime", _FixedDatetime)


class FailingTokenTransport:
    async def request(self, method, url, **kwargs):
        return FakeResponse(
            {"error": "invalid_client", "error_description": "The OAuth client is not valid"},
            status_code=400,
        )


class FailingRefreshTransport:
    def __init__(self, error):
        self.error = error

    async def request(self, method, url, **kwargs):
        raise self.error


ALICE = User(
    user_id="alice",
    username="alice",
    password_hash="",
    totp_secret=None,
    role="ADMIN",
    state="ACTIVE",
    created_at="2026-01-01T00:00:00+00:00",
)
SLACK_ROW = {"access_token": "old-access", "refresh_token": "old-refresh", "client_id": "client"}


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))


@pytest.fixture
def google_client():
    """The google OAuth client an admin configured (``client``, no secret)."""
    credential_store().put_oauth_client("google", "client", None)


@pytest.fixture
def slack_client():
    """The slack OAuth client an admin configured (``client``, no secret)."""
    credential_store().put_oauth_client("slack", "client", None)


@pytest.mark.asyncio
async def test_google_login_without_a_client_needs_an_admin():
    service = AuthService(NexusConfig())
    with pytest.raises(AuthError, match="an admin must configure the OAuth client for google"):
        await service.start_login("google", "http://test/auth/callback/google", ALICE)
    assert service.flows.flows == {}


@pytest.mark.asyncio
async def test_token_exchange_preserves_sanitized_provider_error(google_client):
    service = AuthService(NexusConfig(), transport=FailingTokenTransport())
    flow, _ = await service.start_login("google", "http://test/auth/callback/google", ALICE)
    with pytest.raises(AuthError, match="invalid_client: The OAuth client is not valid"):
        await service.complete(flow, "code")
    assert credential_rows() == []


@pytest.mark.asyncio
async def test_login_callback_contract_persists_normalized_tokens_in_the_provider_row(
    google_client,
):
    service = AuthService(NexusConfig(), transport=FakeTransport())
    flow, url = await service.start_login("google", "http://test/auth/callback/google", ALICE)
    assert flow.user_id == "alice"
    assert "code_challenge_method=S256" in url
    assert "client_id=client" in url
    status = await service.complete(flow, "code")
    assert status.state == "valid"
    stored = stored_credential("google")
    assert (stored["access_token"], stored["refresh_token"]) == ("access", "refresh")
    [row] = credential_rows()
    assert (row["provider"], row["kind"], row["has_refresh"]) == ("google", "oauth", 1)
    assert row["expires_at"] == stored["expires_at"]


@pytest.mark.asyncio
async def test_the_public_callback_stores_tokens_in_the_provider_row(google_client, monkeypatch):
    """The callback carries no login cookie; it replaces the stored google tokens."""
    service = AuthService(NexusConfig(), transport=FakeTransport())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    seed_credential("google", {"access_token": "before"})
    redirect = service.redirect_uri("http://test", "google")
    flow, _ = await service.start_login("google", redirect, ALICE)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        response = await http.get(
            "/auth/callback/google", params={"state": flow.state, "code": "abc"}
        )

    assert response.status_code == 200, response.text
    assert stored_credential("google")["access_token"] == "access"
    assert [r["provider"] for r in credential_rows()] == ["google"]
    assert service.flow_status(flow.flow_id, ALICE).status == "succeeded"


@pytest.mark.asyncio
async def test_completion_merges_into_the_row_as_it_is_after_the_token_call(google_client):
    """A refresh token written while the token call ran isn't lost."""

    class WritingTransport:
        async def request(self, method, url, **kwargs):
            seed_credential("google", {"access_token": "x", "refresh_token": "meanwhile"})
            return FakeResponse({"access_token": "access", "expires_in": 60})

    service = AuthService(NexusConfig(), transport=WritingTransport())
    flow, _ = await service.start_login("google", "http://test/auth/callback/google", ALICE)
    await service.complete(flow, "code")
    stored = stored_credential("google")
    assert (stored["access_token"], stored["refresh_token"]) == ("access", "meanwhile")


@pytest.mark.asyncio
async def test_refresh_converts_transport_failure_to_concise_error(slack_client):
    seed_credential("slack", SLACK_ROW)
    service = AuthService(
        NexusConfig(),
        transport=FailingRefreshTransport(httpx.ConnectError("All connection attempts failed")),
    )

    with pytest.raises(ProviderUnavailableError, match="OAuth token refresh failed"):
        await service.refresh("slack")
    assert stored_credential("slack") == SLACK_ROW


@pytest.mark.asyncio
async def test_refresh_preserves_provider_error_message(slack_client):
    seed_credential("slack", SLACK_ROW)
    service = AuthService(NexusConfig(), transport=FailingTokenTransport())

    with pytest.raises(AuthError, match="invalid_client: The OAuth client is not valid"):
        await service.refresh("slack")


@pytest.mark.asyncio
async def test_refresh_accepts_slack_top_level_token_response(slack_client):
    seed_credential("slack", SLACK_ROW)
    service = AuthService(NexusConfig(), transport=RefreshTransport())

    status = await service.refresh("slack")

    assert status.state == "valid"
    stored = stored_credential("slack")
    assert (stored["access_token"], stored["refresh_token"]) == ("new-access", "new-refresh")


@pytest.mark.asyncio
async def test_refresh_with_nothing_stored_needs_reauthentication(slack_client):
    service = AuthService(NexusConfig(), transport=RefreshTransport())
    with pytest.raises(AuthError, match="requires reauthentication"):
        await service.refresh("slack")


NOTION_ROW = {
    "access_token": "old-access",
    "client_id": "stored-client",
    "client_secret": "stored-secret",
    "authorization_endpoint": "https://auth.example/authorize",
    "token_endpoint": "https://auth.example/token",
}
"""A dynamically registered (``server_url``) provider's row: tokens beside its client."""


@pytest.mark.asyncio
async def test_refresh_stores_rotated_tokens_and_new_expiry_and_keeps_client_fields(fixed_clock):
    """A ``server_url`` provider's refresh sends the row's client_id and secret to the row's
    token endpoint, and the row keeps its client fields."""
    seed_credential(
        "notion",
        {**NOTION_ROW, "refresh_token": "old-refresh", "expires_at": "2026-01-01T11:59:00+00:00"},
    )
    transport = RecordingTransport(
        {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}
    )
    service = AuthService(NexusConfig(), transport=transport)

    status = await service.refresh("notion")

    assert transport.requests == [
        (
            "POST",
            "https://auth.example/token",
            {
                "grant_type": "refresh_token",
                "refresh_token": "old-refresh",
                "client_id": "stored-client",
                "client_secret": "stored-secret",
            },
        )
    ]
    assert stored_credential("notion") == {
        **NOTION_ROW,
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "expires_at": "2026-01-01T13:00:00+00:00",
    }
    assert status.expires_at == "2026-01-01T13:00:00+00:00"


@pytest.mark.asyncio
async def test_refresh_of_an_admin_client_provider_stores_the_rotated_token_and_exact_expiry(
    google_client,
    fixed_clock,
):
    seed_credential("google", {"access_token": "old-access", "refresh_token": "old-refresh"})
    transport = RecordingTransport(
        {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}
    )
    service = AuthService(NexusConfig(), transport=transport)

    await service.refresh("google")

    assert [form["client_id"] for _, _, form in transport.requests] == ["client"]
    assert stored_credential("google") == {
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "expires_at": "2026-01-01T13:00:00+00:00",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [["access_token", "new-access"], "new-access"])
async def test_refresh_rejects_a_non_object_token_response_and_keeps_the_credential(
    google_client, body
):
    stored = {"access_token": "old-access", "refresh_token": "old-refresh"}
    seed_credential("google", stored)
    service = AuthService(NexusConfig(), transport=RecordingTransport(body))

    with pytest.raises(ProviderUnavailableError, match="returned an invalid response"):
        await service.refresh("google")

    assert stored_credential("google") == stored


@pytest.mark.asyncio
async def test_login_completion_keeps_stored_fields_and_sends_the_flow_secret(fixed_clock):
    """A ``server_url`` provider's login reuses the row's client and endpoints, sends
    its stored secret, and completion merges the tokens into the row."""
    seed_credential("notion", NOTION_ROW)
    transport = RecordingTransport(
        {"access_token": "access", "refresh_token": "refresh", "expires_in": 7200}
    )
    service = AuthService(NexusConfig(), transport=transport)
    flow, url = await service.start_login("notion", "http://test/auth/callback/notion", ALICE)
    assert url.startswith("https://auth.example/authorize?")
    assert transport.requests == []  # no discovery or registration

    await service.complete(flow, "the-code")

    assert transport.requests == [
        (
            "POST",
            "https://auth.example/token",
            {
                "grant_type": "authorization_code",
                "code": "the-code",
                "client_id": "stored-client",
                "redirect_uri": "http://test/auth/callback/notion",
                "code_verifier": flow.verifier,
                "client_secret": "stored-secret",
            },
        )
    ]
    assert stored_credential("notion") == {
        **NOTION_ROW,
        "access_token": "access",
        "refresh_token": "refresh",
        "expires_at": "2026-01-01T14:00:00+00:00",
    }


# ---------------------------------------------------------------------------
# Admin-managed OAuth clients and admin-only writes
# ---------------------------------------------------------------------------

BOB = User(
    user_id="bob",
    username="bob",
    password_hash="",
    totp_secret=None,
    role="MEMBER",
    state="ACTIVE",
    created_at="2026-01-01T00:00:00+00:00",
)


class TokenEndpoint:
    """An ``httpx.MockTransport`` token endpoint that records each form it receives."""

    def __init__(self, tokens: dict):
        self.tokens = tokens
        self.forms: list[dict[str, str]] = []
        self.urls: list[str] = []

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        self.forms.append({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
        return httpx.Response(200, json=self.tokens)


@pytest.fixture
def act_as(monkeypatch):
    """Make API requests act as the given user (by bearer, as the CLI does)."""

    def _act(user: User) -> None:
        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "bearer"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


@pytest.mark.asyncio
async def test_google_login_uses_the_admin_client_and_the_callback_stores_only_tokens(
    monkeypatch,
):
    """An admin starts a login; the public callback writes only token fields to the provider's row,
    and the token endpoint gets the client_secret from oauth_clients."""
    credential_store().put_oauth_client("google", "admin-client", "admin-secret")
    endpoint = TokenEndpoint(
        {"access_token": "a-access", "refresh_token": "a-refresh", "expires_in": 3600}
    )
    service = AuthService(NexusConfig(), transport=endpoint.client())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    # A row from before admin-managed clients still carries client fields.
    seed_credential("google", {"access_token": "old", "client_id": "x", "client_secret": "y"})
    redirect = service.redirect_uri("http://test", "google")
    flow, url = await service.start_login("google", redirect, ALICE)
    assert parse_qs(urlparse(url).query)["client_id"] == ["admin-client"]
    assert "admin-secret" not in url

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        response = await http.get(
            "/auth/callback/google", params={"state": flow.state, "code": "the-code"}
        )

    assert response.status_code == 200, response.text
    assert endpoint.urls == ["https://oauth2.googleapis.com/token"]
    assert endpoint.forms == [
        {
            "grant_type": "authorization_code",
            "code": "the-code",
            "client_id": "admin-client",
            "redirect_uri": redirect,
            "code_verifier": flow.verifier,
            "client_secret": "admin-secret",
        }
    ]
    stored = stored_credential("google")
    assert set(stored) == {"access_token", "refresh_token", "expires_at"}
    assert (stored["access_token"], stored["refresh_token"]) == ("a-access", "a-refresh")
    assert [r["provider"] for r in credential_rows()] == ["google"]


@pytest.mark.asyncio
async def test_the_oauth_clients_row_wins_over_the_config_client_id():
    credential_store().put_oauth_client("google", "admin-client", None)
    service = AuthService(NexusConfig())  # config client_id "client"
    flow, url = await service.start_login("google", "http://test/auth/callback/google", ALICE)
    assert (flow.client_id, flow.client_secret) == ("admin-client", None)
    assert parse_qs(urlparse(url).query)["client_id"] == ["admin-client"]


@pytest.mark.asyncio
async def test_login_without_a_client_answers_400_with_the_admin_message(act_as, monkeypatch):
    act_as(ALICE)
    monkeypatch.setattr(app.state, "auth_service", AuthService(NexusConfig()), raising=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        response = await http.post("/api/auth/login/google")
    assert (response.status_code, response.json()) == (
        400,
        {"error": "an admin must configure the OAuth client for google"},
    )


@pytest.mark.asyncio
async def test_refresh_sends_the_admin_client_secret_and_writes_only_token_fields():
    credential_store().put_oauth_client("slack", "admin-client", "admin-secret")
    seed_credential(
        "slack",
        {**SLACK_ROW, "client_secret": "stale-secret", "expires_at": "2020-01-01T00:00:00+00:00"},
    )
    endpoint = TokenEndpoint({"access_token": "new-access", "expires_in": 3600})
    service = AuthService(NexusConfig(), transport=endpoint.client())

    status = await service.refresh("slack")

    assert status.state == "valid"
    assert endpoint.urls == ["https://slack.com/api/oauth.v2.access"]
    assert endpoint.forms == [
        {
            "grant_type": "refresh_token",
            "refresh_token": "old-refresh",
            "client_id": "admin-client",
            "client_secret": "admin-secret",
        }
    ]
    stored = stored_credential("slack")
    assert set(stored) == {"access_token", "refresh_token", "expires_at"}
    assert (stored["access_token"], stored["refresh_token"]) == ("new-access", "old-refresh")
    assert stored["expires_at"] > "2026"


@pytest.mark.asyncio
async def test_refresh_without_any_client_fails_and_leaves_the_row():
    seed_credential("slack", SLACK_ROW)
    endpoint = TokenEndpoint({"access_token": "never"})
    service = AuthService(NexusConfig(), transport=endpoint.client())
    with pytest.raises(AuthError, match="an admin must configure the OAuth client for slack"):
        await service.refresh("slack")
    assert endpoint.forms == []
    assert stored_credential("slack") == SLACK_ROW


@pytest.mark.asyncio
async def test_another_user_polling_a_flow_gets_404(google_client, act_as, monkeypatch):
    service = AuthService(NexusConfig())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        act_as(ALICE)
        login = await http.post("/api/auth/login/google")
        flow_id = login.json()["flow_id"]
        own = await http.get(f"/api/auth/flow/{flow_id}")
        act_as(BOB)
        other = await http.get(f"/api/auth/flow/{flow_id}")
    assert (own.status_code, own.json()["status"]) == (200, "pending")
    assert (other.status_code, other.json()) == (404, {"error": "Unknown or expired OAuth flow"})
    assert service.flows.flows[flow_id].user_id == "alice"


@pytest.mark.asyncio
async def test_another_admin_polling_a_flow_gets_404(google_client, act_as, monkeypatch):
    """The flow is bound to the admin who started it, not to the role."""
    service = AuthService(NexusConfig())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    carol = User(
        user_id="carol",
        username="carol",
        password_hash="",
        totp_secret=None,
        role="ADMIN",
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        act_as(ALICE)
        flow_id = (await http.post("/api/auth/login/google")).json()["flow_id"]
        act_as(carol)
        other = await http.get(f"/api/auth/flow/{flow_id}")
    assert other.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["login", "refresh"])
async def test_a_member_cannot_start_a_login_or_refresh(google_client, act_as, monkeypatch, action):
    """403 before any flow or store access."""
    seed_credential("google", {"access_token": "a", "refresh_token": "r"})
    service = AuthService(NexusConfig(), transport=FakeTransport())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    act_as(BOB)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        response = await http.post(f"/api/auth/{action}/google")
    assert (response.status_code, response.json()) == (403, {"error": "admin required"})
    assert service.flows.flows == {}
    assert stored_credential("google") == {"access_token": "a", "refresh_token": "r"}


@pytest.mark.asyncio
async def test_an_admins_google_login_through_the_api_fills_the_google_row(
    google_client, act_as, monkeypatch
):
    config = NexusConfig(plugins={"google": PluginConfig(enabled=True)})
    service = AuthService(config, transport=FakeTransport())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    act_as(ALICE)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        login = await http.post("/api/auth/login/google")
        flow = service.flows.flows[login.json()["flow_id"]]
        callback = await http.get(
            "/auth/callback/google", params={"state": flow.state, "code": "abc"}
        )
        act_as(BOB)
        status = {s["provider"]: s for s in (await http.get("/api/auth/status")).json()}
    assert (login.status_code, callback.status_code) == (200, 200)
    assert stored_credential("google")["access_token"] == "access"
    assert status["google"]["state"] == "valid"  # a member sees the stored credential
