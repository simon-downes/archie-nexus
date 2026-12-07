""" "Connected as …" lookups for OAuth plugins (oauth_identity.py, plan 127)."""

from __future__ import annotations

import httpx
import pytest
from archie_orchestrator import oauth_identity
from archie_orchestrator.oauth_identity import Identity

TOKEN = "ya29.secret-token"


def _serve(monkeypatch, handler):
    seen = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(oauth_identity, "HTTP_TRANSPORT", httpx.MockTransport(recording))
    return seen


async def test_google_reads_the_email(monkeypatch):
    seen = _serve(monkeypatch, lambda r: httpx.Response(200, json={"email": "a@example.com"}))
    assert await oauth_identity.lookup("google", TOKEN) == Identity(account="a@example.com")
    (request,) = seen
    assert str(request.url) == oauth_identity.GOOGLE_USERINFO
    assert request.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    "response, expected",
    [
        (httpx.Response(401, json={"error": "invalid_token"}), oauth_identity.REFUSED),
        (httpx.Response(403), oauth_identity.REFUSED),
        (httpx.Response(500, text="oops"), oauth_identity.FAILED),
        (httpx.Response(200, json={}), oauth_identity.FAILED),
        (httpx.Response(200, text="not json"), oauth_identity.FAILED),
    ],
)
async def test_google_failures(monkeypatch, response, expected):
    _serve(monkeypatch, lambda r: response)
    assert await oauth_identity.lookup("google", TOKEN) == expected


async def test_a_network_error_is_a_failed_lookup(monkeypatch):
    def down(request):
        raise httpx.ConnectTimeout("timed out", request=request)

    _serve(monkeypatch, down)
    assert await oauth_identity.lookup("slack", TOKEN) == oauth_identity.FAILED


async def test_slack_reads_the_user_and_team(monkeypatch):
    seen = _serve(
        monkeypatch,
        lambda r: httpx.Response(200, json={"ok": True, "user": "sam", "team": "Example"}),
    )
    assert await oauth_identity.lookup("slack", TOKEN) == Identity(account="@sam in Example")
    assert seen[0].method == "POST" and str(seen[0].url) == oauth_identity.SLACK_AUTH_TEST


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"ok": False, "error": "invalid_auth"}, oauth_identity.REFUSED),
        ({"ok": False, "error": "token_revoked"}, oauth_identity.REFUSED),
        ({"ok": False, "error": "ratelimited"}, oauth_identity.FAILED),
        ({"ok": True, "team": "Example"}, oauth_identity.FAILED),
        ({"ok": True, "user": "sam"}, Identity(account="@sam")),
    ],
)
async def test_slack_answers(monkeypatch, body, expected):
    _serve(monkeypatch, lambda r: httpx.Response(200, json=body))
    assert await oauth_identity.lookup("slack", TOKEN) == expected


async def test_providers_without_a_lookup_answer_none():
    assert await oauth_identity.lookup("notion", TOKEN) is None
