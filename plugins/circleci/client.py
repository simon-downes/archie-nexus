"""Async, GET-only CircleCI Cloud API v3 client with an exact path allowlist.

The client exposes no generic request method: every path is checked against
:data:`ALLOWED_PATHS` before a request is built, the only HTTP verb used is GET, and
redirects are never followed. Provider errors are mapped to fixed messages; response
bodies and provider error text are never returned.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from archie_agent.exec.plugin import ToolError, context

BASE_URL = "https://circleci.com"
API_PREFIX = "/api/v3"
_TIMEOUT = httpx.Timeout(30.0, connect=10.0, write=10.0, pool=10.0)
_DEADLINE_SECONDS = 60.0
_STREAM_CHUNK_SIZE = 64 * 1024

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

# Exact GET paths this plugin may request. Anything else is refused before a request is made.
ALLOWED_PATHS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        rf"{API_PREFIX}/projects",
        rf"{API_PREFIX}/runs",
        rf"{API_PREFIX}/runs/{_UUID}",
        rf"{API_PREFIX}/workflows/{_UUID}",
        rf"{API_PREFIX}/jobs",
        rf"{API_PREFIX}/jobs/{_UUID}",
        rf"{API_PREFIX}/jobs/{_UUID}/stdout",
        rf"{API_PREFIX}/jobs/{_UUID}/stderr",
        rf"{API_PREFIX}/jobs/{_UUID}/stdout/condensed",
    )
)


class CircleCiError(ToolError):
    """Base class for CircleCI tool failures."""


class CircleCiConfigurationError(CircleCiError):
    pass


class CircleCiPolicyError(CircleCiError):
    pass


class CircleCiInputError(CircleCiError):
    pass


class CircleCiAuthenticationError(CircleCiError):
    pass


class CircleCiAuthorizationError(CircleCiError):
    pass


class CircleCiNotFoundError(CircleCiError):
    pass


class CircleCiRateLimitError(CircleCiError):
    def __init__(self, retry_after_seconds: int | None):
        self.retry_after_seconds = retry_after_seconds
        suffix = (
            f"; retry after {retry_after_seconds} seconds"
            if retry_after_seconds is not None
            else ""
        )
        super().__init__(f"CircleCI rate limit reached{suffix}")


class CircleCiRequestRejectedError(CircleCiError):
    pass


class CircleCiResponseError(CircleCiError):
    pass


class CircleCiTransportError(CircleCiError):
    pass


def parse_retry_after(value: Any) -> int | None:
    """Return a non-negative integer number of seconds, or None."""
    if not isinstance(value, str) or not value.strip().isdigit():
        return None
    return int(value.strip())


def is_allowed_path(path: Any) -> bool:
    """True when ``path`` is exactly one of the allowlisted v3 paths."""
    return isinstance(path, str) and any(p.fullmatch(path) for p in ALLOWED_PATHS)


def _credential() -> str:
    source = context().credentials
    try:
        value = source.get()
    except Exception as exc:
        raise CircleCiConfigurationError("CircleCI credentials are unavailable or invalid") from exc
    token = getattr(value, "api_token", None) if value else None
    if not isinstance(token, str) or not token.strip():
        raise CircleCiConfigurationError("CircleCI credentials are incomplete")
    token = token.strip()
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        raise CircleCiConfigurationError("CircleCI credentials are unavailable or invalid")
    return token


def _check_status(response: httpx.Response) -> None:
    """Map a non-200 status to a typed error with a fixed message; never read the body."""
    status = response.status_code
    if status == 401:
        raise CircleCiAuthenticationError("CircleCI authentication failed")
    if status == 403:
        raise CircleCiAuthorizationError("CircleCI authorization denied")
    if status == 404:
        raise CircleCiNotFoundError("CircleCI resource was not found")
    if status == 429:
        raise CircleCiRateLimitError(parse_retry_after(response.headers.get("Retry-After")))
    if 400 <= status < 500:
        raise CircleCiRequestRejectedError("CircleCI rejected the request")
    if status >= 500:
        raise CircleCiResponseError(f"CircleCI returned HTTP {status}")
    if status != 200:
        # Redirects (never followed) and any other non-200 success are not expected.
        raise CircleCiResponseError("CircleCI returned an unexpected response")


class CircleCiClient:
    """Read-only client. It deliberately exposes no way to send a non-GET request."""

    def __init__(self, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self._token = token
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "archie-circleci-tool/1.0",
        }
        self._transport = transport

    @property
    def secret(self) -> str:
        """The configured token, for redacting it from returned text. Never return it."""
        return self._token

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=BASE_URL,
            headers=self._headers,
            timeout=_TIMEOUT,
            transport=self._transport,
            follow_redirects=False,
        )

    @staticmethod
    def _query(path: str, params: dict[str, Any] | None) -> dict[str, Any]:
        if not is_allowed_path(path):
            raise CircleCiInputError("CircleCI path is not allowed")
        return {key: value for key, value in (params or {}).items() if value is not None}

    @asynccontextmanager
    async def stream_text(
        self, path: str, params: dict[str, Any] | None = None
    ) -> AsyncIterator[AsyncIterator[bytes]]:
        """GET an allowlisted v3 path and yield its body as an async iterator of byte chunks.

        The body is never buffered here: the caller consumes it incrementally, so memory use
        is bounded by the chunk size. Status errors are raised before any chunk is yielded;
        a network failure while reading raises :class:`CircleCiTransportError`.
        """
        query = self._query(path, params)
        try:
            async with self._http() as client:
                async with client.stream(
                    "GET", path, params=query, headers={"Accept": "text/plain, */*"}
                ) as response:
                    _check_status(response)
                    yield response.aiter_bytes(chunk_size=_STREAM_CHUNK_SIZE)
        except httpx.RequestError as exc:
            raise CircleCiTransportError("CircleCI request could not be completed") from exc

    async def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """GET an allowlisted v3 path and return the JSON object body."""
        query = self._query(path, params)
        try:
            async with self._http() as client:
                response = await client.get(path, params=query)
        except httpx.RequestError as exc:
            raise CircleCiTransportError("CircleCI request could not be completed") from exc
        _check_status(response)
        try:
            value = response.json()
        except ValueError as exc:
            raise CircleCiResponseError("CircleCI returned an invalid response") from exc
        if not isinstance(value, dict):
            raise CircleCiResponseError("CircleCI returned an invalid response")
        return value

    async def get_one(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """GET a single-resource envelope and return its ``data`` object."""
        data = (await self.get(path, params)).get("data")
        if not isinstance(data, dict):
            raise CircleCiResponseError("CircleCI returned a malformed resource")
        return data

    async def get_page(
        self, path: str, params: dict[str, Any] | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """GET one page of a collection: ``(items, next_cursor)``. Never follows the cursor."""
        body = await self.get(path, params)
        data = body.get("data")
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise CircleCiResponseError("CircleCI returned a malformed collection")
        page = body.get("page")
        cursor = page.get("next") if isinstance(page, dict) else None
        return data, cursor if isinstance(cursor, str) and cursor else None


@asynccontextmanager
async def circleci_client():
    """Yield a client under one overall deadline; a timeout is a transport error."""
    client = CircleCiClient(_credential())
    try:
        async with asyncio.timeout(_DEADLINE_SECONDS):
            yield client
    except TimeoutError as exc:
        raise CircleCiTransportError("CircleCI request exceeded the time limit") from exc
