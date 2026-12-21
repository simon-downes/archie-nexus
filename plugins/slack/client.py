"""Single-attempt Slack Web API transport and sanitized error mapping."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx
from archie_agent.exec.plugin import context
from archie_shared.credentials.models import OAuthCredential

from .errors import (
    SlackAuthenticationError,
    SlackConfigurationError,
    SlackDownloadError,
    SlackNotFoundError,
    SlackRateLimitError,
    SlackReauthorizationRequiredError,
    SlackResponseError,
    SlackTransportError,
)

RTS_URL = "https://slack.com/api/assistant.search.context"
_API_URL = "https://slack.com/api/"
# The only host the token is sent to for file downloads (see ``_download_target``).
_FILE_NETLOCS = frozenset({"files.slack.com", "files.slack.com:443"})


def parse_retry_after(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if not isinstance(value, str) or not value.strip().isdigit():
        return None
    result = int(value.strip())
    return result if result >= 0 else None


def _credential() -> OAuthCredential:
    credentials = context().credentials  # no context fails closed with PluginContextError
    try:
        credential = credentials.get()
    except Exception as exc:
        raise SlackConfigurationError("Slack credentials are unavailable or invalid") from exc
    if (
        not isinstance(credential, OAuthCredential)
        or not credential.access_token
        or not credential.access_token.strip()
    ):
        raise SlackConfigurationError("Slack credentials are incomplete")
    return credential


async def api_call(method: str, payload: dict[str, Any]) -> dict[str, Any]:
    credential = _credential()
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            headers = {
                "Authorization": f"Bearer {credential.access_token.strip()}",
                "Accept": "application/json",
                "User-Agent": "archie-slack-tool/1.0",
            }
            if method in {
                "users.conversations",
                "conversations.list",
                "users.list",
                "conversations.history",
                "conversations.replies",
                "reactions.get",
                "files.info",
            }:
                query = dict(payload)
                if method in {"users.conversations", "conversations.list"}:
                    query.setdefault("exclude_muted", False)
                query = {
                    key: str(value).lower() if isinstance(value, bool) else value
                    for key, value in query.items()
                }
                response = await client.get(_API_URL + method, params=query, headers=headers)
            else:
                response = await client.post(
                    _API_URL + method,
                    json=payload,
                    headers={**headers, "Content-Type": "application/json"},
                )
    except httpx.HTTPError as exc:
        raise SlackTransportError("Slack request could not be completed") from exc
    retry_after = parse_retry_after(response.headers.get("Retry-After"))
    if response.status_code == 429:
        raise SlackRateLimitError(method, retry_after)
    if response.status_code in (401, 403):
        raise SlackAuthenticationError("Slack authentication failed")
    try:
        body = response.json()
    except ValueError as exc:
        raise SlackResponseError("Slack returned a malformed response") from exc
    if not isinstance(body, dict):
        raise SlackResponseError("Slack returned a malformed response")
    error = body.get("error")
    if error in {"ratelimited", "rate_limited"}:
        raise SlackRateLimitError(method, retry_after or parse_retry_after(body.get("retry_after")))
    if error == "missing_scope":
        needed = body.get("needed")
        scopes = [needed] if isinstance(needed, str) and needed else []
        raise SlackReauthorizationRequiredError(scopes)
    if error in {
        "account_inactive",
        "invalid_auth",
        "token_expired",
        "token_revoked",
        "token_denied",
        "not_authed",
        "two_factor_setup_required",
    }:
        raise SlackAuthenticationError("Slack authentication failed")
    return body


async def search_context(payload: dict[str, Any], *, required_scopes: list[str]) -> dict[str, Any]:
    del required_scopes  # Scope validation is supplied by the shared credential seam.
    return await api_call("assistant.search.context", payload)


def _download_target(url: Any) -> str:
    """Return ``url`` if it is an https URL on exactly ``files.slack.com``, else raise.

    Remote files carry an app-chosen URL on any host, and the token must never reach one,
    so the parsed host is compared exactly rather than by prefix or suffix.
    """
    if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise SlackDownloadError("Slack file URL is not a Slack file host")
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise SlackDownloadError("Slack file URL is not a Slack file host") from exc
    if parsed.scheme != "https" or parsed.netloc.lower() not in _FILE_NETLOCS:
        raise SlackDownloadError("Slack file URL is not a Slack file host")
    return url


async def download(url: str, *, max_bytes: int, timeout: float = 120) -> tuple[bytes, str | None]:
    """GET a Slack-hosted file with the user token; return its body and content type.

    Redirects are not followed: a redirect is reported as ``SlackDownloadError``, so the
    token is only ever sent to the checked URL. The body is streamed and refused once it
    exceeds ``max_bytes``.
    """
    target = _download_target(url)
    credential = _credential()
    headers = {
        "Authorization": f"Bearer {credential.access_token.strip()}",
        "User-Agent": "archie-slack-tool/1.0",
    }
    too_large = f"Slack file exceeds {max_bytes // (1024 * 1024)} MiB"
    body = b""
    content_type: str | None = None
    try:
        async with (
            httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client,
            client.stream("GET", target, headers=headers) as response,
        ):
            status = response.status_code
            response_headers = response.headers
            if 200 <= status < 300:
                content_type = response_headers.get("content-type")
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                    total += len(chunk)
                    if total > max_bytes:
                        raise SlackDownloadError(too_large)
                    chunks.append(chunk)
                body = b"".join(chunks)
    except httpx.HTTPError as exc:
        raise SlackTransportError("Slack file download could not be completed") from exc
    if 300 <= status < 400:
        raise SlackDownloadError("Slack redirected the file download")
    if status in (401, 403):
        raise SlackAuthenticationError("Slack authentication failed")
    if status == 404:
        raise SlackNotFoundError("Slack file was not found")
    if status == 429:
        raise SlackRateLimitError(
            "file download", parse_retry_after(response_headers.get("Retry-After"))
        )
    if not 200 <= status < 300:
        raise SlackTransportError(f"Slack file download failed (HTTP {status})")
    return body, content_type
