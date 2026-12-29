"""Async Dash0 REST client limited to an allowlist of read requests, with sanitized errors.

Dash0 query endpoints are POST requests, so the client cannot be GET-only. It sends only the
``(method, path)`` pairs in ``_ALLOWED`` (each a read-only query), ``GET`` of the dataset list,
and ``GET`` requests for the fixed asset roots in ``ASSET_ROOTS``, optionally followed by one
validated asset ID. This guards the tool interface; it is not process isolation (exec code runs
in the same process).
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import httpx
from archie_agent.exec.plugin import ToolError, context

_TIMEOUT = httpx.Timeout(30.0, connect=10.0, write=10.0, pool=10.0)
_DEADLINE_SECONDS = 60.0
MAX_ERROR = 300

_ALLOWED: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/logs"),
        ("POST", "/api/spans"),
        ("POST", "/api/trace/details"),
        ("POST", "/api/prometheus/api/v1/query"),
        ("POST", "/api/prometheus/api/v1/query_range"),
        ("POST", "/api/alerting/failed-checks"),
    }
)

# The organization's dataset list: a GET with no query parameters. Single datasets
# (``/api/datasets/<id>``) are not readable.
DATASETS_PATH = "/api/datasets"

# Dataset-scoped configuration asset families, by name. Reads are ``GET <root>`` (list) and
# ``GET <root>/<id>`` (one asset); nothing else under these roots is permitted.
ASSET_ROOTS: dict[str, str] = {
    "dashboards": "/api/dashboards",
    "check_rules": "/api/alerting/check-rules",
    "views": "/api/views",
    "synthetic_checks": "/api/synthetic-checks",
    "slos": "/api/slos",
    "recording_rules": "/api/recording-rules",
    "signal_to_metrics": "/api/signal-to-metrics",
}
MAX_ASSET_ID = 256
# An asset ID or origin is one path segment: it starts with a letter, digit or underscore (so
# it cannot be ``.`` or ``..``) and has no slash, ``%``, query, fragment, space or control character.
ASSET_ID = re.compile(rf"[A-Za-z0-9_][A-Za-z0-9._:~@=-]{{0,{MAX_ASSET_ID - 1}}}")
ASSET_RESERVED_IDS: dict[str, frozenset[str]] = {
    "synthetic_checks": frozenset({"locations"}),
    "signal_to_metrics": frozenset({"test"}),
}
_ASSET_ROOT_PATHS = frozenset(ASSET_ROOTS.values())
_ASSET_RESERVED_BY_ROOT = {
    ASSET_ROOTS[family]: reserved for family, reserved in ASSET_RESERVED_IDS.items()
}

_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*")
# A dataset slug, as sent in query bodies and the ``dataset`` query parameter.
DATASET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SUFFIX = ".dash0.com"


class Dash0Error(ToolError):
    """Base class for Dash0 tool failures."""


class Dash0ConfigurationError(Dash0Error):
    pass


class Dash0PolicyError(Dash0Error):
    pass


class Dash0InputError(Dash0Error):
    pass


class Dash0AuthenticationError(Dash0Error):
    pass


class Dash0AuthorizationError(Dash0Error):
    pass


class Dash0NotFoundError(Dash0Error):
    pass


class Dash0RateLimitError(Dash0Error):
    def __init__(self, retry_after_seconds: int | None):
        self.retry_after_seconds = retry_after_seconds
        suffix = (
            f"; retry after {retry_after_seconds} seconds"
            if retry_after_seconds is not None
            else ""
        )
        super().__init__(f"Dash0 rate limit reached{suffix}")


class Dash0RequestRejectedError(Dash0Error):
    pass


class Dash0ResponseError(Dash0Error):
    pass


class Dash0TransportError(Dash0Error):
    def __init__(self, message: str, *, transmitted: bool):
        super().__init__(message)
        self.transmitted = transmitted


def allowed(method: str, path: str) -> bool:
    """Whether ``method path`` is a permitted read: a query, the dataset list or an asset GET."""
    if (method, path) in _ALLOWED:
        return True
    if method != "GET":
        return False
    if path == DATASETS_PATH or path in _ASSET_ROOT_PATHS:
        return True
    root, _, asset_id = path.rpartition("/")
    return (
        root in _ASSET_ROOT_PATHS
        and asset_id not in _ASSET_RESERVED_BY_ROOT.get(root, ())
        and ASSET_ID.fullmatch(asset_id) is not None
    )


def parse_retry_after(value: Any) -> int | None:
    """Return ``Retry-After`` seconds as a non-negative int, or None."""
    if not isinstance(value, str) or not value.strip().isdigit():
        return None
    return int(value.strip())


def api_base(api_url: Any) -> str:
    """Return the validated base URL, or fail closed.

    The URL must be ``https://<name>.dash0.com`` with no userinfo, port, path, query or
    fragment, so the token cannot be sent to another host.
    """
    if not isinstance(api_url, str) or not api_url.strip():
        raise Dash0ConfigurationError("Dash0 API URL is not configured")
    text = api_url.strip()
    invalid = Dash0ConfigurationError(
        "Dash0 API URL must be an https URL on a dash0.com host, "
        "with no userinfo, port, path, query or fragment"
    )
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in text):
        raise invalid
    try:
        parts = urlsplit(text)
        _ = parts.port
    except ValueError as exc:
        raise invalid from exc
    host = (parts.hostname or "").lower()
    netloc = parts.netloc.lower()
    if (
        parts.scheme.lower() != "https"
        or parts.username is not None
        or parts.password is not None
        or netloc != host  # also rejects a port and an empty or odd authority
        or parts.path != ""
        or parts.query
        or parts.fragment
        or "?" in text
        or "#" in text
        or not host.endswith(_SUFFIX)
        or len(host) <= len(_SUFFIX)
        or not _HOST.fullmatch(host)
    ):
        raise invalid
    return f"https://{host}"


def _api_url() -> Any:
    return context().settings.get("api_url")


def _credential() -> str:
    source = context().credentials
    try:
        value = source.get()
    except Exception as exc:
        raise Dash0ConfigurationError("Dash0 credentials are unavailable or invalid") from exc
    token = getattr(value, "auth_token", None) if value is not None else None
    if not isinstance(token, str) or not token.strip():
        raise Dash0ConfigurationError("Dash0 credentials are incomplete")
    return token.strip()


def _error_detail(response: httpx.Response, secrets: tuple[str, ...]) -> str:
    """Return the provider error message, truncated, with any token text removed."""
    try:
        body = response.json()
    except ValueError:
        return ""
    message: Any = body
    if isinstance(body, dict):
        message = body.get("error", body.get("message"))
        if isinstance(message, dict):
            message = message.get("message")
    if not isinstance(message, str) or not message.strip():
        return ""
    detail = " ".join(message.split())
    for secret in secrets:
        detail = detail.replace(secret, "[redacted]")
    return f": {detail[:MAX_ERROR]}"


class Dash0Client:
    """Send allowlisted Dash0 requests; anything else raises before a request is made."""

    def __init__(
        self,
        token: str,
        base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._secrets = (token,)
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "archie-dash0-tool/1.0",
        }
        self._base_url = base_url
        self._transport = transport

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        """Send one allowlisted request.

        POST queries return a JSON object. Asset GETs take no body, must carry exactly the
        ``dataset`` query parameter, and return a JSON object or array (the caller checks which).
        The dataset list GET takes no body and no query parameters.
        """
        if not allowed(method, path):
            raise Dash0PolicyError(f"Dash0 request {method} {path} is not permitted")
        if method == "GET" and path == DATASETS_PATH:
            if json is not None or params is not None:
                raise Dash0PolicyError("Dash0 dataset list requests take no parameters")
        elif method == "GET":
            if (
                json is not None
                or not isinstance(params, dict)
                or set(params) != {"dataset"}
                or not isinstance(params["dataset"], str)
                or not DATASET.fullmatch(params["dataset"])
            ):
                raise Dash0PolicyError("Dash0 GET requests take only the dataset query parameter")
        elif params is not None:
            raise Dash0PolicyError("Dash0 POST requests take no query parameters")
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers=self._headers,
                timeout=_TIMEOUT,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.request(method, path, json=json, params=params)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise Dash0TransportError(
                "Dash0 request could not be completed", transmitted=False
            ) from exc
        except httpx.RequestError as exc:
            raise Dash0TransportError(
                "Dash0 request outcome is uncertain", transmitted=True
            ) from exc
        status = response.status_code
        if status == 401:
            raise Dash0AuthenticationError("Dash0 authentication failed")
        if status == 403:
            raise Dash0AuthorizationError(
                "Dash0 authorization denied" + _error_detail(response, self._secrets)
            )
        if status == 404:
            raise Dash0NotFoundError("Dash0 resource was not found")
        if status == 429:
            raise Dash0RateLimitError(parse_retry_after(response.headers.get("Retry-After")))
        if status in {400, 422}:
            raise Dash0RequestRejectedError(
                "Dash0 rejected the request" + _error_detail(response, self._secrets)
            )
        if status >= 300:
            raise Dash0ResponseError(f"Dash0 returned HTTP {status}")
        try:
            value = response.json()
        except ValueError as exc:
            raise Dash0ResponseError("Dash0 returned an invalid response") from exc
        if not isinstance(value, dict) and not (method == "GET" and isinstance(value, list)):
            raise Dash0ResponseError("Dash0 returned an invalid response")
        return value


@asynccontextmanager
async def dash0_client():
    """Yield a client under one overall deadline; a timeout is a transport error."""
    token = _credential()
    client = Dash0Client(token, api_base(_api_url()))
    try:
        async with asyncio.timeout(_DEADLINE_SECONDS):
            yield client
    except TimeoutError as exc:
        raise Dash0TransportError(
            "Dash0 request exceeded the time limit", transmitted=True
        ) from exc
