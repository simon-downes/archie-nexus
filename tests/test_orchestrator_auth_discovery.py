"""OAuth discovery and dynamic registration (notion), kept in the home row (plan 104 D17)."""

import pytest
from archie_orchestrator.auth import AuthService
from archie_orchestrator.users import User
from archie_shared.schemas import NexusConfig

from tests.credential_fakes import credential_rows, credential_store, stored_credential


class Response:
    def __init__(self, value):
        self.value = value
        self.is_error = False

    def raise_for_status(self):
        return None

    def json(self):
        return self.value


class Transport:
    def __init__(self):
        self.calls = []
        self.forms = []

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        if method == "POST" and url.endswith("/token"):
            self.forms.append(kwargs["data"])
            return Response({"access_token": "notion-access", "expires_in": 3600})
        if method == "GET" and url.endswith("oauth-protected-resource"):
            return Response({"authorization_servers": ["https://auth.example"]})
        if method == "GET":
            return Response(
                {
                    "authorization_endpoint": "https://auth.example/authorize",
                    "token_endpoint": "https://auth.example/token",
                    "registration_endpoint": "https://auth.example/register",
                }
            )
        if method == "POST" and url.endswith("register"):
            return Response({"client_id": "dynamic-client"})
        raise AssertionError((method, url))


def _admin(user_id: str) -> User:
    return User(
        user_id=user_id,
        username=user_id,
        password_hash="",
        totp_secret=None,
        role="ADMIN",
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )


ALICE = _admin("alice")
CAROL = _admin("carol")


@pytest.mark.asyncio
async def test_discovery_and_registration_are_used_for_server_url_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    transport = Transport()
    service = AuthService(NexusConfig(), transport=transport)
    flow, url = await service.start_login("notion", "http://test/auth/callback/notion", ALICE)
    assert flow.client_id == "dynamic-client"
    assert "dynamic-client" in url
    assert any(call[1].endswith("register") for call in transport.calls)
    # Notion's discovered endpoints and registration land in the home row (D15; plan 104 D17).
    assert stored_credential("notion") == {
        "authorization_endpoint": "https://auth.example/authorize",
        "token_endpoint": "https://auth.example/token",
        "registration_endpoint": "https://auth.example/register",
        "client_id": "dynamic-client",
    }
    assert [r["provider"] for r in credential_rows()] == ["notion"]


@pytest.mark.asyncio
async def test_a_second_login_reuses_the_homes_registration(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    transport = Transport()
    service = AuthService(NexusConfig(), transport=transport)
    await service.start_login("notion", "http://test/auth/callback/notion", ALICE)
    calls = len(transport.calls)
    flow, _ = await service.start_login("notion", "http://test/auth/callback/notion", ALICE)
    assert flow.client_id == "dynamic-client" and len(transport.calls) == calls


@pytest.mark.asyncio
async def test_another_admins_login_reuses_the_stored_client_and_endpoints(monkeypatch, tmp_path):
    """Plan 104 D17: one home, one registration; the second admin doesn't register again."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    transport = Transport()
    service = AuthService(NexusConfig(), transport=transport)
    first, _ = await service.start_login("notion", "http://test/auth/callback/notion", ALICE)
    await service.complete(first, "code")
    transport.calls.clear()

    flow, url = await service.start_login("notion", "http://test/auth/callback/notion", CAROL)

    assert (flow.client_id, flow.token_endpoint) == ("dynamic-client", "https://auth.example/token")
    assert url.startswith("https://auth.example/authorize?")
    assert transport.calls == []  # no discovery and no registration
    assert flow.user_id == "carol"
    assert [r["provider"] for r in credential_rows()] == ["notion"]


@pytest.mark.asyncio
async def test_notion_completion_keeps_its_registration_beside_the_tokens(monkeypatch, tmp_path):
    """D15: a server_url provider's row keeps endpoints and client; no oauth_clients row."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    transport = Transport()
    service = AuthService(NexusConfig(), transport=transport)
    flow, _ = await service.start_login("notion", "http://test/auth/callback/notion", ALICE)
    await service.complete(flow, "code")
    stored = stored_credential("notion")
    assert stored["access_token"] == "notion-access"
    assert stored["client_id"] == "dynamic-client"
    assert stored["token_endpoint"] == "https://auth.example/token"
    assert transport.forms[-1]["client_id"] == "dynamic-client"
    assert credential_store().oauth_clients() == []
