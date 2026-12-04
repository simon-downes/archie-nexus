from datetime import UTC, datetime

import httpx
import pytest
from archie_orchestrator.auth import AuthError, AuthService, ProviderUnavailableError
from archie_shared.credentials.store import load_store, replace_credential
from archie_shared.plugins.config import PluginAuthConfig, PluginConfig
from archie_shared.schemas import NexusConfig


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


@pytest.mark.asyncio
async def test_google_login_requires_client_id(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    service = AuthService(NexusConfig())
    with pytest.raises(AuthError, match="google.*client_id"):
        await service.start_login("google", "http://test/auth/callback/google")


@pytest.mark.asyncio
async def test_token_exchange_preserves_sanitized_provider_error(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    config = NexusConfig(
        plugins={"google": PluginConfig(auth=PluginAuthConfig(client_id="client"))}
    )
    service = AuthService(config, transport=FailingTokenTransport())
    flow, _ = await service.start_login("google", "http://test/auth/callback/google")
    with pytest.raises(AuthError, match="invalid_client: The OAuth client is not valid"):
        await service.complete(flow, "code")


@pytest.mark.asyncio
async def test_login_callback_contract_persists_normalized_tokens(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    config = NexusConfig(
        plugins={"google": PluginConfig(auth=PluginAuthConfig(client_id="client"))}
    )
    service = AuthService(config, transport=FakeTransport())
    flow, url = await service.start_login("google", "http://test/auth/callback/google")
    assert "code_challenge_method=S256" in url
    assert "client_id=client" in url
    status = await service.complete(flow, "code")
    assert status.state == "valid"
    stored = (tmp_path / "credentials.yaml").read_text()
    assert "access" in stored and "refresh" in stored


@pytest.mark.asyncio
async def test_refresh_converts_transport_failure_to_concise_error(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    config = NexusConfig(plugins={"slack": PluginConfig(auth=PluginAuthConfig(client_id="client"))})
    replace_credential(
        "slack",
        {"access_token": "old-access", "refresh_token": "old-refresh", "client_id": "client"},
    )
    service = AuthService(
        config,
        transport=FailingRefreshTransport(httpx.ConnectError("All connection attempts failed")),
    )

    with pytest.raises(ProviderUnavailableError, match="OAuth token refresh failed"):
        await service.refresh("slack")


@pytest.mark.asyncio
async def test_refresh_preserves_provider_error_message(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    config = NexusConfig(plugins={"slack": PluginConfig(auth=PluginAuthConfig(client_id="client"))})
    replace_credential(
        "slack",
        {"access_token": "old-access", "refresh_token": "old-refresh", "client_id": "client"},
    )
    service = AuthService(config, transport=FailingTokenTransport())

    with pytest.raises(AuthError, match="invalid_client: The OAuth client is not valid"):
        await service.refresh("slack")


@pytest.mark.asyncio
async def test_refresh_accepts_slack_top_level_token_response(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    config = NexusConfig(plugins={"slack": PluginConfig(auth=PluginAuthConfig(client_id="client"))})
    replace_credential(
        "slack",
        {
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "client_id": "client",
        },
    )
    service = AuthService(config, transport=RefreshTransport())

    status = await service.refresh("slack")

    assert status.state == "valid"
    stored = (tmp_path / "credentials.yaml").read_text()
    assert "new-access" in stored
    assert "new-refresh" in stored


@pytest.mark.asyncio
async def test_refresh_stores_rotated_tokens_and_new_expiry_and_keeps_client_fields(
    monkeypatch, tmp_path, fixed_clock
):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    replace_credential(
        "google",
        {
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "expires_at": "2026-01-01T11:59:00+00:00",
            "client_id": "stored-client",
            "client_secret": "stored-secret",
        },
    )
    transport = RecordingTransport(
        {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}
    )
    service = AuthService(_google(), transport=transport)

    status = await service.refresh("google")

    # The config client_id overrides the stored one, and the stored secret is sent.
    assert transport.requests == [
        (
            "POST",
            "https://oauth2.googleapis.com/token",
            {
                "grant_type": "refresh_token",
                "refresh_token": "old-refresh",
                "client_id": "config-client",
                "client_secret": "stored-secret",
            },
        )
    ]
    assert load_store() == {
        "google": {
            "access_token": "new-access",
            "refresh_token": "new-refresh",
            "expires_at": "2026-01-01T13:00:00+00:00",
            "client_id": "stored-client",
            "client_secret": "stored-secret",
        }
    }
    assert status.expires_at == "2026-01-01T13:00:00+00:00"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [["access_token", "new-access"], "new-access"])
async def test_refresh_rejects_a_non_object_token_response_and_keeps_the_credential(
    monkeypatch, tmp_path, body
):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    stored = {"access_token": "old-access", "refresh_token": "old-refresh", "client_id": "c"}
    replace_credential("google", stored)
    service = AuthService(_google(), transport=RecordingTransport(body))

    with pytest.raises(ProviderUnavailableError, match="returned an invalid response"):
        await service.refresh("google")

    assert load_store() == {"google": stored}


@pytest.mark.asyncio
async def test_login_completion_keeps_stored_fields_and_sends_the_flow_secret(
    monkeypatch, tmp_path, fixed_clock
):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    replace_credential(
        "google",
        {
            "access_token": "old-access",
            "client_secret": "stored-secret",
            "authorization_endpoint": "https://auth.example/authorize",
            "token_endpoint": "https://auth.example/token",
        },
    )
    transport = RecordingTransport(
        {"access_token": "access", "refresh_token": "refresh", "expires_in": 7200}
    )
    service = AuthService(_google("client"), transport=transport)
    flow, url = await service.start_login("google", "http://test/auth/callback/google")
    assert url.startswith("https://auth.example/authorize?")

    await service.complete(flow, "the-code")

    assert transport.requests == [
        (
            "POST",
            "https://auth.example/token",
            {
                "grant_type": "authorization_code",
                "code": "the-code",
                "client_id": "client",
                "redirect_uri": "http://test/auth/callback/google",
                "code_verifier": flow.verifier,
                "client_secret": "stored-secret",
            },
        )
    ]
    assert load_store() == {
        "google": {
            "access_token": "access",
            "client_id": "client",
            "client_secret": "stored-secret",
            "authorization_endpoint": "https://auth.example/authorize",
            "token_endpoint": "https://auth.example/token",
            "refresh_token": "refresh",
            "expires_at": "2026-01-01T14:00:00+00:00",
        }
    }
