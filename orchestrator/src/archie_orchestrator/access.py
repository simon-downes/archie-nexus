"""Access control for every orchestrator request: ``AccessMiddleware`` (plan 100 D15-D17).

One pure ASGI middleware in front of the whole app handles ``http`` and ``websocket``
scopes, in this order:

1. A path with a ``.`` or ``..`` segment (even percent-encoded) gets 400.
2. The ``Host`` and ``Origin`` checks (:func:`host_allowed`, :func:`origin_allowed`).
3. Public paths (:data:`PUBLIC_PATHS`, :data:`PUBLIC_PREFIXES`) pass without a user.
4. :func:`resolve_user` finds the logged-in user from the login token: the
   ``archie_login_<port>`` cookie, or ``Authorization: Bearer`` on API and WebSocket
   requests (the bearer decides when both are sent). The user goes on
   ``request.state.user`` (:func:`current_user`); otherwise the request gets the D17
   response: a redirect to ``/setup`` or ``/login`` for pages, 401 JSON for the API,
   401 with ``HX-Redirect`` for htmx, 401 for ``EventSource``, and a close before accept
   for WebSockets.

The middleware calls :func:`resolve_user`, :func:`host_allowed` and :func:`origin_allowed`
as module globals, so the test suite's ``_login_bypass`` fixture can patch them (D34).
A database error propagates to Starlette's 500 handler: the request is refused, never
let through.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final
from urllib.parse import urlencode, urlsplit

import msgspec
from archie_shared.protocol import API_PREFIX
from archie_shared.schemas import NexusConfig, get_profile
from starlette.datastructures import Headers
from starlette.requests import Request, cookie_parser
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response

from archie_orchestrator.agent_gateway import _has_dot_segment
from archie_orchestrator.config_source import config_source
from archie_orchestrator.login_state import login_state
from archie_orchestrator.users import User, UserStore

PUBLIC_PATHS: Final = frozenset(
    {
        "/health",
        "/setup",
        "/setup/enrol",
        "/login",
        "/login/enrol",
        "/api/device/code",
        "/api/device/token",
    }
)
"""Paths reachable without a user, matched exactly on ``scope["path"]`` (D16)."""

PUBLIC_PREFIXES: Final = ("/static/", "/api/agent/", "/auth/callback/")
"""Path prefixes reachable without a user (D16). ``/api/agent/*`` authenticates its own
per-session agent token; the OAuth callback is protected by its one-time ``state``."""

COOKIE_PREFIX: Final = "archie_login_"
_WILDCARD_HOSTS: Final = frozenset({"", "0.0.0.0", "::", "[::]"})
_NEXT_MAX: Final = 2048


class _SetupRequired:
    """The type of :data:`SETUP`."""

    def __repr__(self) -> str:
        return "SETUP"


SETUP: Final = _SetupRequired()
"""Returned by :func:`resolve_user` while no ``ADMIN`` user is ``ACTIVE``."""


class AccessPolicy(msgspec.Struct, frozen=True):
    """Per-process access settings from the default profile (D12, D14, D25).

    Built once by :func:`build_policy` and kept in ``LoginState``: changing the profile
    needs a restart, as the bind already does.

    Attributes:
        cookie_name: ``archie_login_<port>``, so two orchestrators on one host don't
            overwrite each other's cookie (cookies ignore ports).
        port: The bound port.
        bind_host: The bound host as configured.
        public_origin: ``scheme://host[:port]`` of the profile's ``public_url``, or None.
        startup_origin: The origin printed at startup (D25): the public origin, else
            ``http://127.0.0.1:<port>`` or the specific bind host.
    """

    cookie_name: str
    port: int
    bind_host: str
    public_origin: str | None
    startup_origin: str


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _origin_of(url: str) -> str | None:
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def build_policy(config: NexusConfig) -> AccessPolicy:
    """The access policy for the default profile of ``config``."""
    profile = get_profile(config.orchestrator)
    public_origin = _origin_of(profile.public_url) if profile.public_url else None
    host = profile.host.strip()
    local_host = "127.0.0.1" if host in _WILDCARD_HOSTS else _url_host(host)
    return AccessPolicy(
        cookie_name=f"{COOKIE_PREFIX}{profile.port}",
        port=profile.port,
        bind_host=host,
        public_origin=public_origin,
        startup_origin=public_origin or f"http://{local_host}:{profile.port}",
    )


def policy(app: Any) -> AccessPolicy:
    """The app's access policy, built from the last valid config on first use (D14)."""
    state = login_state(app)
    if state.policy is None:
        state.policy = build_policy(config_source.latest())
    return state.policy


def external_origin(access_policy: AccessPolicy, request: Request) -> str:
    """The origin for URLs shown to the user: ``public_url``, else the request's (D25)."""
    return access_policy.public_origin or f"{request.url.scheme}://{request.url.netloc}"


def host_allowed(access_policy: AccessPolicy, host: str) -> bool:
    """Whether ``Host`` names this orchestrator (D14).

    Permissive until plan 100 M3 implements the check.
    """
    del access_policy, host
    return True


def origin_allowed(access_policy: AccessPolicy, origin: str) -> bool:
    """Whether a present ``Origin`` is this orchestrator's (D13, D14).

    Permissive until plan 100 M3 implements the check.
    """
    del access_policy, origin
    return True


def is_public(path: str) -> bool:
    """Whether ``path`` is reachable without a user (D16)."""
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _is_api(path: str) -> bool:
    return path == API_PREFIX or path.startswith(API_PREFIX + "/")


def safe_next(value: str | None) -> str:
    """``value`` when it is a same-site path, else ``/`` (no open redirects).

    A same-site path starts with ``/`` but not ``//`` or ``/\\``, and has no control
    characters, spaces or backslashes (browsers drop tabs and newlines, which would
    turn ``/\\t/evil.example`` into ``//evil.example``).
    """
    if not value or len(value) > _NEXT_MAX or not value.startswith("/"):
        return "/"
    if value.startswith(("//", "/\\")) or "\\" in value:
        return "/"
    if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in value):
        return "/"
    return value


def login_url(next_url: str) -> str:
    """``/login`` returning to ``next_url`` (when it is a same-site path)."""
    target = safe_next(next_url)
    return "/login" if target == "/" else f"/login?{urlencode({'next': target})}"


def current_user(request: Request) -> User | None:
    """The logged-in user the middleware put on the request, or None."""
    return getattr(request.state, "user", None)


def current_user_session_id(request: Request) -> str | None:
    """The ID of the user session whose token the request carried, or None."""
    return getattr(request.state, "user_session_id", None)


def _token(scope: dict[str, Any], headers: Headers, cookie_name: str) -> str | None:
    """The login token: the bearer on API and WebSocket requests, else the cookie.

    When an ``Authorization`` header is sent to the API or a WebSocket it decides, so an
    invalid bearer fails even with a valid cookie (D17); a non-bearer scheme is invalid.
    """
    authorization = headers.get("authorization")
    if authorization is not None and (scope["type"] == "websocket" or _is_api(scope["path"])):
        scheme, _, credentials = authorization.partition(" ")
        if scheme.lower() != "bearer":
            return ""
        return credentials.strip()
    return cookie_parser(headers.get("cookie", "")).get(cookie_name)


def _lookup(users: UserStore, token: str | None, now) -> User | _SetupRequired | None:
    if not users.has_active_admin():
        return SETUP
    if not token:
        return None
    return users.user_for_token(token, now=now)


async def resolve_user(
    scope: dict[str, Any], access_policy: AccessPolicy
) -> User | _SetupRequired | None:
    """The logged-in user for a request, :data:`SETUP`, or None (the one test seam, D34).

    Returns :data:`SETUP` while no ``ADMIN`` user is ``ACTIVE`` (before any token is
    looked at); otherwise the ``ACTIVE`` user whose unexpired token the request carries,
    or None. Also puts the user session's ID on ``scope["state"]["user_session_id"]``.
    Database calls run in a worker thread.
    """
    state = login_state(scope["app"])
    token = _token(scope, Headers(scope=scope), access_policy.cookie_name)
    found = await asyncio.to_thread(_lookup, state.users, token, state.now())
    if isinstance(found, tuple):
        user, user_session_id = found
        scope.setdefault("state", {})["user_session_id"] = user_session_id
        return user
    return found


def _request_target(scope: dict[str, Any]) -> str:
    query = scope.get("query_string", b"").decode("latin-1")
    return scope["path"] + (f"?{query}" if query else "")


def _htmx_target(headers: Headers, fallback: str) -> str:
    """The path (and query) of the page an htmx request came from."""
    current = headers.get("hx-current-url")
    if not current:
        return fallback
    parts = urlsplit(current)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _unauthenticated(scope: dict[str, Any], headers: Headers, setup: bool) -> Response:
    """The D17 response for an HTTP request with no user."""
    error = "setup required" if setup else "login required"
    if _is_api(scope["path"]):
        return JSONResponse({"error": error}, status_code=401)
    if headers.get("hx-request"):
        target = "/setup" if setup else login_url(_htmx_target(headers, _request_target(scope)))
        return Response(status_code=401, headers={"HX-Redirect": target})
    if "text/event-stream" in headers.get("accept", ""):
        return PlainTextResponse(error, status_code=401)
    target = "/setup" if setup else login_url(_request_target(scope))
    return RedirectResponse(target, status_code=303)


class AccessMiddleware:
    """Pure ASGI middleware applying the access rules to ``http`` and ``websocket`` scopes."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if _has_dot_segment(scope["path"]):
            await _refuse(scope, receive, send, 400, "bad request")
            return
        access_policy = policy(scope["app"])
        headers = Headers(scope=scope)
        if not host_allowed(access_policy, headers.get("host", "")):
            await _refuse(scope, receive, send, 400, "invalid host")
            return
        origin = headers.get("origin")
        if origin is not None and not origin_allowed(access_policy, origin):
            await _refuse(scope, receive, send, 403, "origin not allowed")
            return
        if is_public(scope["path"]):
            await self.app(scope, receive, send)
            return
        user = await resolve_user(scope, access_policy)
        if not isinstance(user, User):
            if scope["type"] == "websocket":
                await _close(send)
                return
            response = _unauthenticated(scope, headers, setup=user is SETUP)
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)


async def _close(send: Any) -> None:
    # Closing before accept makes the server answer the handshake with HTTP 403.
    await send({"type": "websocket.close", "code": 1008})


async def _refuse(scope: dict[str, Any], receive: Any, send: Any, status: int, error: str) -> None:
    if scope["type"] == "websocket":
        await _close(send)
        return
    await JSONResponse({"error": error}, status_code=status)(scope, receive, send)
