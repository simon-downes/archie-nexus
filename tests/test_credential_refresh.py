"""The OAuth refresh sweep over every user's stored rows (plan 101 D20)."""

from datetime import UTC, datetime, timedelta

import pytest
from archie_orchestrator import crypto
from archie_orchestrator.auth import AuthService
from archie_orchestrator.credential_refresh import refresh_expiring_credentials
from archie_shared.plugins.config import PluginAuthConfig, PluginConfig
from archie_shared.schemas import NexusConfig

from tests.credential_fakes import seed_credential, stored_credential

NOW = datetime.now(UTC)
SOON = (NOW + timedelta(minutes=2)).isoformat()
LATER = (NOW + timedelta(hours=2)).isoformat()
CONFIG = NexusConfig(
    plugins={
        name: PluginConfig(auth=PluginAuthConfig(client_id="client"))
        for name in ("google", "slack")
    }
)


class Response:
    def __init__(self, data, status_code=200):
        self.data = data
        self.status_code = status_code
        self.is_error = status_code >= 400

    def json(self):
        return self.data


class TokenEndpoint:
    """Answers refresh grants with a new token per refresh token; ``failing`` ones get 400."""

    def __init__(self, failing=()):
        self.failing = set(failing)
        self.refreshed: list[str] = []

    async def request(self, method, url, **kwargs):
        token = kwargs["data"]["refresh_token"]
        if token in self.failing:
            return Response({"error": "invalid_grant"}, status_code=400)
        self.refreshed.append(token)
        return Response({"access_token": f"new-{token}", "expires_in": 3600})


def _row(refresh_token: str, expires_at: str = SOON) -> dict:
    return {
        "access_token": "old",
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "client_id": "client",
    }


@pytest.mark.asyncio
async def test_every_users_expiring_row_is_refreshed_in_its_own_row():
    seed_credential("google", _row("alice-r"), "alice")
    seed_credential("google", _row("bob-r"), "bob")
    endpoint = TokenEndpoint()

    result = await refresh_expiring_credentials(AuthService(CONFIG, transport=endpoint), now=NOW)

    assert result == [("google", "alice"), ("google", "bob")]
    assert stored_credential("google", "alice")["access_token"] == "new-alice-r"
    assert stored_credential("google", "bob")["access_token"] == "new-bob-r"
    assert stored_credential("google", "bob")["refresh_token"] == "bob-r"  # kept


@pytest.mark.asyncio
async def test_one_failure_leaves_the_others_refreshed_and_itself_untouched():
    seed_credential("google", _row("alice-r"), "alice")
    seed_credential("slack", _row("bob-r"), "bob")
    endpoint = TokenEndpoint(failing={"alice-r"})

    result = await refresh_expiring_credentials(AuthService(CONFIG, transport=endpoint), now=NOW)

    assert result == [("slack", "bob")]
    assert stored_credential("slack", "bob")["access_token"] == "new-bob-r"
    assert stored_credential("google", "alice") == _row("alice-r")


@pytest.mark.asyncio
async def test_rows_not_near_expiry_or_without_a_refresh_token_are_untouched():
    seed_credential("google", _row("alice-r", LATER), "alice")
    seed_credential("slack", {"access_token": "t", "expires_at": SOON}, "alice")
    seed_credential("google", {"access_token": "t", "refresh_token": "r"}, "bob")  # no expiry
    endpoint = TokenEndpoint()

    result = await refresh_expiring_credentials(AuthService(CONFIG, transport=endpoint), now=NOW)

    assert result == [] and endpoint.refreshed == []
    assert stored_credential("google", "alice") == _row("alice-r", LATER)


@pytest.mark.asyncio
async def test_without_a_key_the_sweep_is_skipped():
    seed_credential("google", _row("alice-r"), "alice")
    crypto.set_key(None)
    endpoint = TokenEndpoint()
    assert (
        await refresh_expiring_credentials(AuthService(CONFIG, transport=endpoint), now=NOW) == []
    )
    assert endpoint.refreshed == []
