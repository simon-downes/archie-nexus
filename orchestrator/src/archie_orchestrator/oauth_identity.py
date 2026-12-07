"""Who an OAuth plugin's stored token belongs to, for "Connected as …" (plan 127).

Each lookup makes one cheap authenticated call with the access token: Google's OpenID
Connect userinfo (the ``userinfo.email`` scope the plugin requests) and Slack's
``auth.test``. Notion has none: its token is for the Notion MCP server, so its page says
"Connected" without a name. The plugin page asks for it when it loads, never in the
background.

A result never carries a response body or the token: an account name, or that the token
was refused, or that the lookup failed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final, NamedTuple

import httpx

TIMEOUT: Final = 10.0
GOOGLE_USERINFO: Final = "https://openidconnect.googleapis.com/v1/userinfo"
SLACK_AUTH_TEST: Final = "https://slack.com/api/auth.test"

HTTP_TRANSPORT: httpx.AsyncBaseTransport | None = None
"""The lookups' transport; None for the network (tests set a mock)."""

SLACK_REFUSED: Final = frozenset(
    {"invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive"}
)
"""``auth.test`` errors that mean the token itself is no good."""


class Identity(NamedTuple):
    """What a lookup found.

    Attributes:
        account: Who the token belongs to, or None.
        refused: The provider refused the token: it must be connected again.
        failed: The lookup didn't get an answer (network, timeout, an unexpected reply).
    """

    account: str | None = None
    refused: bool = False
    failed: bool = False


REFUSED: Final = Identity(refused=True)
FAILED: Final = Identity(failed=True)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT, transport=HTTP_TRANSPORT)


async def _google(token: str) -> Identity:
    async with _client() as client:
        response = await client.get(GOOGLE_USERINFO, headers={"Authorization": f"Bearer {token}"})
    if response.status_code in (401, 403):
        return REFUSED
    if response.is_error:
        return FAILED
    email = response.json().get("email")
    return Identity(account=email) if isinstance(email, str) and email else FAILED


async def _slack(token: str) -> Identity:
    async with _client() as client:
        response = await client.post(SLACK_AUTH_TEST, headers={"Authorization": f"Bearer {token}"})
    if response.status_code in (401, 403):
        return REFUSED
    if response.is_error:
        return FAILED
    body = response.json()
    if not body.get("ok"):
        return REFUSED if body.get("error") in SLACK_REFUSED else FAILED
    user, team = body.get("user"), body.get("team")
    if not isinstance(user, str) or not user:
        return FAILED
    return Identity(account=f"@{user} in {team}" if isinstance(team, str) and team else f"@{user}")


LOOKUPS: Final[dict[str, Callable[[str], Awaitable[Identity]]]] = {
    "google": _google,
    "slack": _slack,
}


async def lookup(provider: str, token: str) -> Identity | None:
    """Who ``token`` of ``provider`` belongs to; None when the provider has no lookup."""
    found = LOOKUPS.get(provider)
    if found is None:
        return None
    try:
        return await found(token)
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return FAILED
