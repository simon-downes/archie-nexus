"""Access control for every orchestrator request: ``AccessMiddleware`` (plan 100 D15-D17).

One pure ASGI middleware in front of the whole app handles ``http`` and ``websocket``
scopes, in this order:

1. A path with a ``.`` or ``..`` segment (even percent-encoded) gets 400.
2. A ``Host`` that doesn't name this orchestrator gets 400 (:func:`host_allowed`); a
   present ``Origin`` that isn't this orchestrator's gets 403 (:func:`origin_allowed`).
   WebSockets are closed before accept instead.
3. An unsafe request (not GET/HEAD/OPTIONS) to a browser form path
   (:data:`FORM_POST_PATHS`) with no ``Origin`` gets 403 (D13).
4. Public paths (:data:`PUBLIC_PATHS`, :data:`PUBLIC_PREFIXES`) pass without a user.
5. :func:`resolve_user` finds the logged-in user from the login token: the
   ``archie_login_<port>`` cookie, or ``Authorization: Bearer`` on API and WebSocket
   requests (the bearer decides when both are sent). The user goes on
   ``request.state.user`` (:func:`current_user`); otherwise the request gets the D17
   response: a redirect to ``/setup`` or ``/login`` for pages, 401 JSON for the API,
   401 with ``HX-Redirect`` for htmx, 401 for ``EventSource``, and a close before accept
   for WebSockets.
6. An unsafe request with no ``Origin`` that wasn't authenticated by the bearer gets 403
   (D13): browsers always send ``Origin`` on writes; our CLI and TUI send a bearer.
7. While no credentials key is loaded, an ``ADMIN``'s page requests go to ``/admin/key``
   (plan 101 D12), except :data:`KEY_SETUP_PATHS`: a 303 for pages, ``HX-Redirect`` for
   htmx and 503 for ``EventSource``. API routes answer for themselves.

The middleware calls :func:`resolve_user`, :func:`host_allowed` and :func:`origin_allowed`
as module globals, so the test suite's ``_login_bypass`` fixture can patch them (D34).
A database error propagates to Starlette's 500 handler: the request is refused, never
let through.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any, Final, Literal
from urllib.parse import urlencode, urlsplit

import msgspec
from archie_shared.protocol import API_PREFIX
from archie_shared.schemas import NexusConfig, get_profile, is_loopback_host
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection, Request, cookie_parser
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response

from archie_orchestrator import crypto
from archie_orchestrator.agent_gateway import _has_dot_segment
from archie_orchestrator.config_source import config_source
from archie_orchestrator.login_state import login_state
from archie_orchestrator.users import User, UserStore

log = logging.getLogger(__name__)

PUBLIC_PATHS: Final = frozenset(
    {
        "/health",
        "/setup",
        "/setup/key",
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

FORM_POST_PATHS: Final = frozenset(
    {"/setup", "/setup/key", "/setup/enrol", "/login", "/login/enrol", "/logout", "/device"}
)
"""Browser form targets: an unsafe request to one needs an allowed ``Origin`` (D13)."""

SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})

KEY_SETUP_PATH: Final = "/admin/key"
KEY_SETUP_PATHS: Final = frozenset({KEY_SETUP_PATH, "/logout"})
"""Pages an ``ADMIN`` can still reach while no credentials key is loaded (plan 101 D12)."""

LoginVia = Literal["cookie", "bearer"]
"""What carried the login token, recorded by :func:`resolve_user` as ``login_via``."""

COOKIE_PREFIX: Final = "archie_login_"
LOOPBACK_HOSTS: Final = ("127.0.0.1", "localhost", "[::1]")
"""Host names always allowed with the bound port (D14)."""

_WILDCARD_HOSTS: Final = frozenset({"", "0.0.0.0", "::", "[::]"})
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}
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
        allowed_hosts: Normalised ``Host`` values that name this orchestrator: ``host:port``,
            plus the bare host when the port is its scheme's default (D14).
        allowed_origins: Normalised origins (``scheme://host[:port]``, the port left out
            when it is the scheme's default) a browser may send (D13, D14).
    """

    cookie_name: str
    port: int
    bind_host: str
    public_origin: str | None
    startup_origin: str
    allowed_hosts: frozenset[str] = frozenset()
    allowed_origins: frozenset[str] = frozenset()


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _split_host(value: str) -> tuple[str, int | None] | None:
    """The lower-cased host and optional port of a ``Host`` value, or None when malformed.

    IPv6 addresses keep their brackets; an unbracketed IPv6 address is malformed, as is
    anything with userinfo, a path, whitespace or a port outside 1-65535.
    """
    value = value.lower()
    if not value or any(char in value for char in "/\\@?# \t\r\n"):
        return None
    if value.startswith("["):
        end = value.find("]")
        if end < 2:
            return None
        host, rest = value[: end + 1], value[end + 1 :]
        if rest and not rest.startswith(":"):
            return None
        port_text = rest[1:] if rest else None
    else:
        if value.count(":") > 1:
            return None
        host, sep, port_text = value.partition(":")
        if not host:
            return None
        port_text = port_text if sep else None
    if port_text is None:
        return host, None
    if not (port_text.isascii() and port_text.isdigit()) or len(port_text) > 5:
        return None
    port = int(port_text)
    if not 0 < port <= 65535:
        return None
    return host, port


def _parse_origin(value: str, *, bare: bool) -> tuple[str, str, int] | None:
    """``(scheme, host, port)`` of an http(s) URL, or None when it isn't one.

    Args:
        value: The URL.
        bare: Require an origin only (an ``Origin`` header): no path, query or fragment.
    """
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.netloc:
        return None
    if bare and (parts.path or parts.query or parts.fragment or "?" in value or "#" in value):
        return None
    split = _split_host(parts.netloc)
    if split is None:
        return None
    host, port = split
    return scheme, host, _DEFAULT_PORTS[scheme] if port is None else port


def _origin_text(scheme: str, host: str, port: int) -> str:
    if port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _host_forms(scheme: str, host: str, port: int) -> tuple[str, ...]:
    if port == _DEFAULT_PORTS[scheme]:
        return (f"{host}:{port}", host)
    return (f"{host}:{port}",)


def build_policy(config: NexusConfig) -> AccessPolicy:
    """The access policy for the default profile of ``config`` (D12, D14, D25).

    Allowed: ``127.0.0.1``, ``localhost`` and ``[::1]`` with the bound port, the bind host
    when it is a specific loopback address, and ``public_url``'s origin.
    """
    profile = get_profile(config.orchestrator)
    port = profile.port
    host = profile.host.strip()
    specific = host.lower() not in _WILDCARD_HOSTS
    local_host = _url_host(host) if specific else "127.0.0.1"
    entries = [("http", name, port) for name in LOOPBACK_HOSTS]
    # A specific bind host is allowed only when it is loopback: a plain-http origin on
    # another address would let a login form cross the network in cleartext (D11).
    if specific and is_loopback_host(host):
        entries.append(("http", _url_host(host.lower()), port))
    public = _parse_origin(profile.public_url, bare=False) if profile.public_url else None
    if public is not None:
        entries.append(public)
    public_origin = _origin_text(*public) if public is not None else None
    return AccessPolicy(
        cookie_name=f"{COOKIE_PREFIX}{port}",
        port=port,
        bind_host=host,
        public_origin=public_origin,
        startup_origin=public_origin or f"http://{local_host}:{port}",
        allowed_hosts=frozenset(form for entry in entries for form in _host_forms(*entry)),
        allowed_origins=frozenset(_origin_text(*entry) for entry in entries),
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
    """Whether ``Host`` names this orchestrator (D14); an empty or malformed one doesn't.

    Compared case-insensitively; the port may be left out when it is the scheme default.
    """
    split = _split_host(host)
    if split is None:
        return False
    name, port = split
    return (name if port is None else f"{name}:{port}") in access_policy.allowed_hosts


def origin_allowed(access_policy: AccessPolicy, origin: str) -> bool:
    """Whether a present ``Origin`` is this orchestrator's (D13, D14).

    ``null`` and anything that isn't a bare http(s) origin are refused.
    """
    parsed = _parse_origin(origin, bare=True)
    return parsed is not None and _origin_text(*parsed) in access_policy.allowed_origins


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


def current_user(request: HTTPConnection) -> User | None:
    """The logged-in user the middleware put on the request, or None."""
    return getattr(request.state, "user", None)


def require_admin(request: Request) -> Response | None:
    """None when the caller is an ``ADMIN``, else the 403 response to return (plan 101 D25).

    API requests get ``{"error": "admin required"}``; pages get a 403 page.
    """
    user = current_user(request)
    if user is not None and user.role == "ADMIN":
        return None
    return forbidden(request)


def forbidden(request: Request) -> Response:
    """The 403 for a caller who isn't an ``ADMIN``: JSON for API requests, else a page."""
    if _is_api(request.url.path):
        return JSONResponse({"error": "admin required"}, status_code=403)
    # Imported here: ``web`` imports this module.
    from archie_orchestrator.web import _viewer_response

    response = _viewer_response(request, "login/forbidden.html", {}, status_code=403)
    response.headers["Cache-Control"] = "no-store"
    return response


def may_write_provider(request: Request, provider: str) -> bool:
    """Whether the caller may write ``provider``'s credential (plan 101 D27).

    System providers are shared, so only an ``ADMIN`` writes them; any other provider is
    the caller's own credential.
    """
    if not request.app.state.auth_service.is_system(provider):
        return True
    user = current_user(request)
    return user is not None and user.role == "ADMIN"


async def owns_session(conn: HTTPConnection, session_id: str) -> bool:
    """Whether the caller owns the session (plan 101 D22); False for no caller or owner.

    The check behind every owner-only session route, HTTP or WebSocket. A session no
    user owns, or one with no row, belongs to nobody. A store error counts as not owned,
    so the route answers 404 rather than letting the caller through.
    """
    user = current_user(conn)
    if user is None:
        return False
    try:
        owner = await conn.app.state.tracker.owner_of(session_id)
    except sqlite3.Error as exc:
        log.error("Session owner lookup failed for %s: %s", session_id, exc)
        return False
    return owner == user.user_id


def current_user_session_id(request: Request) -> str | None:
    """The ID of the user session whose token the request carried, or None."""
    return getattr(request.state, "user_session_id", None)


def _token(
    scope: dict[str, Any], headers: Headers, cookie_name: str
) -> tuple[str | None, LoginVia]:
    """The login token and what carried it: the bearer on API and WebSocket requests, else
    the cookie.

    When an ``Authorization`` header is sent to the API or a WebSocket it decides, so an
    invalid bearer fails even with a valid cookie (D17); a non-bearer scheme is invalid.
    """
    authorization = headers.get("authorization")
    if authorization is not None and (scope["type"] == "websocket" or _is_api(scope["path"])):
        scheme, _, credentials = authorization.partition(" ")
        if scheme.lower() != "bearer":
            return "", "bearer"
        return credentials.strip(), "bearer"
    return cookie_parser(headers.get("cookie", "")).get(cookie_name), "cookie"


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
    or None. With a user, also puts the user session's ID on
    ``scope["state"]["user_session_id"]`` and what carried the token (``"cookie"`` or
    ``"bearer"``) on ``scope["state"]["login_via"]``, which the CSRF rule reads (D13).
    Database calls run in a worker thread.
    """
    state = login_state(scope["app"])
    token, via = _token(scope, Headers(scope=scope), access_policy.cookie_name)
    found = await asyncio.to_thread(_lookup, state.users, token, state.now())
    if isinstance(found, tuple):
        user, user_session_id = found
        scope_state = scope.setdefault("state", {})
        scope_state["user_session_id"] = user_session_id
        scope_state["login_via"] = via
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


def _key_required(scope: dict[str, Any], user: User) -> bool:
    """Whether an admin's page request goes to the key setup instead (plan 101 D12)."""
    return (
        scope["type"] == "http"
        and user.role == "ADMIN"
        and not _is_api(scope["path"])
        and scope["path"] not in KEY_SETUP_PATHS
        and crypto.box() is None
    )


def _to_key_setup(headers: Headers) -> Response:
    if headers.get("hx-request"):
        return Response(status_code=503, headers={"HX-Redirect": KEY_SETUP_PATH})
    if "text/event-stream" in headers.get("accept", ""):
        return PlainTextResponse("credentials key not set up", status_code=503)
    return RedirectResponse(KEY_SETUP_PATH, status_code=303)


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
        # A missing or repeated Host or Origin is passed on as a value the checks refuse
        # (empty; comma-joined), so the two functions stay the only deciders (D34).
        hosts = headers.getlist("host")
        if not host_allowed(access_policy, hosts[0] if len(hosts) == 1 else ""):
            await _refuse(scope, receive, send, 400, "invalid host")
            return
        origins = headers.getlist("origin")
        origin = ", ".join(origins) if origins else None
        if origin is not None and not origin_allowed(access_policy, origin):
            await _refuse(scope, receive, send, 403, "origin not allowed")
            return
        unsafe = scope["type"] == "http" and scope["method"] not in SAFE_METHODS
        if unsafe and origin is None and scope["path"] in FORM_POST_PATHS:
            # Browser forms always send Origin; one without it isn't from our pages (D13).
            await _refuse(scope, receive, send, 403, "origin required")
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
        scope_state = scope.setdefault("state", {})
        if unsafe and origin is None and scope_state.get("login_via") != "bearer":
            # Only the bearer (sent by our CLI and TUI) may skip Origin on a write (D13).
            await _refuse(scope, receive, send, 403, "origin required")
            return
        scope_state["user"] = user
        if _key_required(scope, user):
            await _to_key_setup(headers)(scope, receive, send)
            return
        await self.app(scope, receive, send)


async def _close(send: Any) -> None:
    # Closing before accept makes the server answer the handshake with HTTP 403.
    await send({"type": "websocket.close", "code": 1008})


async def _refuse(scope: dict[str, Any], receive: Any, send: Any, status: int, error: str) -> None:
    if scope["type"] == "websocket":
        await _close(send)
        return
    await JSONResponse({"error": error}, status_code=status)(scope, receive, send)
