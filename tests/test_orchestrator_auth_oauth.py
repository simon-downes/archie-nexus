"""OAuth login, callback and refresh on the credential store, for the flow's user (plan 101)."""

from datetime import UTC, datetime

import httpx
import pytest
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthError, AuthService, ProviderUnavailableError
from archie_orchestrator.users import User
from archie_shared.plugins.config import PluginAuthConfig, PluginConfig
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import credential_rows, seed_credential, stored_credential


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


def _google(client_id="config-client"):
    return NexusConfig(plugins={"google": PluginConfig(auth=PluginAuthConfig(client_id=client_id))})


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
    role="MEMBER",
    state="ACTIVE",
    created_at="2026-01-01T00:00:00+00:00",
)
GOOGLE = NexusConfig(plugins={"google": PluginConfig(auth=PluginAuthConfig(client_id="client"))})
SLACK = NexusConfig(plugins={"slack": PluginConfig(auth=PluginAuthConfig(client_id="client"))})
SLACK_ROW = {"access_token": "old-access", "refresh_token": "old-refresh", "client_id": "client"}


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))


@pytest.mark.asyncio
async def test_google_login_requires_client_id():
    service = AuthService(NexusConfig())
    with pytest.raises(AuthError, match="google.*client_id"):
        await service.start_login("google", "http://test/auth/callback/google", ALICE)


@pytest.mark.asyncio
async def test_token_exchange_preserves_sanitized_provider_error():
    service = AuthService(GOOGLE, transport=FailingTokenTransport())
    flow, _ = await service.start_login("google", "http://test/auth/callback/google", ALICE)
    with pytest.raises(AuthError, match="invalid_client: The OAuth client is not valid"):
        await service.complete(flow, "code")
    assert credential_rows() == []


@pytest.mark.asyncio
async def test_login_callback_contract_persists_normalized_tokens_for_the_flows_user():
    service = AuthService(GOOGLE, transport=FakeTransport())
    flow, url = await service.start_login("google", "http://test/auth/callback/google", ALICE)
    assert flow.user_id == "alice"
    assert "code_challenge_method=S256" in url
    assert "client_id=client" in url
    status = await service.complete(flow, "code")
    assert (status.state, status.scope) == ("valid", "user")
    stored = stored_credential("google", "alice")
    assert (stored["access_token"], stored["refresh_token"]) == ("access", "refresh")
    [row] = credential_rows()
    assert (row["scope"], row["owner_id"], row["kind"], row["has_refresh"]) == (
        "USER",
        "alice",
        "oauth",
        1,
    )
    assert row["expires_at"] == stored["expires_at"]


@pytest.mark.asyncio
async def test_the_public_callback_stores_tokens_in_the_row_of_the_user_who_started(monkeypatch):
    """The callback carries no login cookie; the flow decides whose row it writes."""
    service = AuthService(GOOGLE, transport=FakeTransport())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    seed_credential("google", {"access_token": "bob-access"}, "bob")
    redirect = service.redirect_uri("http://test", "google")
    flow, _ = await service.start_login("google", redirect, ALICE)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        response = await http.get(
            "/auth/callback/google", params={"state": flow.state, "code": "abc"}
        )

    assert response.status_code == 200, response.text
    assert stored_credential("google", "alice")["access_token"] == "access"
    assert stored_credential("google", "bob") == {"access_token": "bob-access"}
    assert service.flow_status(flow.flow_id).status == "succeeded"


@pytest.mark.asyncio
async def test_completion_merges_into_the_row_as_it_is_after_the_token_call():
    """D20: a field written while the token call ran isn't lost."""

    class WritingTransport:
        async def request(self, method, url, **kwargs):
            seed_credential("google", {"access_token": "x", "scope_note": "meanwhile"}, "alice")
            return FakeResponse({"access_token": "access", "expires_in": 60})

    service = AuthService(GOOGLE, transport=WritingTransport())
    flow, _ = await service.start_login("google", "http://test/auth/callback/google", ALICE)
    await service.complete(flow, "code")
    stored = stored_credential("google", "alice")
    assert (stored["access_token"], stored["scope_note"]) == ("access", "meanwhile")


@pytest.mark.asyncio
async def test_refresh_converts_transport_failure_to_concise_error():
    seed_credential("slack", SLACK_ROW, "alice")
    service = AuthService(
        SLACK,
        transport=FailingRefreshTransport(httpx.ConnectError("All connection attempts failed")),
    )

    with pytest.raises(ProviderUnavailableError, match="OAuth token refresh failed"):
        await service.refresh("slack", "alice")
    assert stored_credential("slack", "alice") == SLACK_ROW


@pytest.mark.asyncio
async def test_refresh_preserves_provider_error_message():
    seed_credential("slack", SLACK_ROW, "alice")
    service = AuthService(SLACK, transport=FailingTokenTransport())

    with pytest.raises(AuthError, match="invalid_client: The OAuth client is not valid"):
        await service.refresh("slack", "alice")


@pytest.mark.asyncio
async def test_refresh_accepts_slack_top_level_token_response():
    seed_credential("slack", SLACK_ROW, "alice")
    seed_credential("slack", SLACK_ROW, "bob")
    service = AuthService(SLACK, transport=RefreshTransport())

    status = await service.refresh("slack", "alice")

    assert status.state == "valid"
    stored = stored_credential("slack", "alice")
    assert (stored["access_token"], stored["refresh_token"]) == ("new-access", "new-refresh")
    assert stored_credential("slack", "bob") == SLACK_ROW  # only the owner's row


@pytest.mark.asyncio
async def test_refresh_of_another_owner_with_nothing_stored_needs_reauthentication():
    seed_credential("slack", SLACK_ROW, "alice")
    service = AuthService(SLACK, transport=RefreshTransport())
    with pytest.raises(AuthError, match="requires reauthentication"):
        await service.refresh("slack", "bob")
