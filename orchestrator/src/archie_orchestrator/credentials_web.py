"""The ``/auth`` credentials page and its form routes (plan 101 D26).

The page has three sections:

- *Your credentials*: every enabled per-user provider, for the caller. Static providers
  get a form with one input per field (never filled with stored values) and Remove;
  OAuth providers get Connect and Refresh (the page's script calls ``/api/auth/*``) and
  Remove.
- *System*: the system providers (bedrock, openai). Everyone sees their state; only
  admins get the forms.
- *OAuth clients* (admins only): the admin-managed app registration of each OAuth
  provider without ``server_url`` (google, slack).

Every form POSTs to a route below and is answered with a 303 back to ``/auth`` carrying a
fixed notice code (``?ok=<code>&provider=<p>`` or ``?error=<code>&provider=<p>``);
submitted values are never echoed. Writes to system providers and to OAuth clients need
``ADMIN`` (403 page). Cookie-authenticated POSTs are Origin-checked by the access
middleware.

  GET  /auth                                   — the credentials page
  POST /auth/credentials/{provider}            — save a static credential
  POST /auth/credentials/{provider}/delete     — remove a credential
  POST /auth/clients/{provider}                — save an OAuth client; admins
  POST /auth/clients/{provider}/delete         — remove an OAuth client; admins
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final
from urllib.parse import urlencode

import msgspec
from archie_shared.credentials.api import CredentialStatus
from archie_shared.credentials.providers import StaticProvider
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from archie_orchestrator import access
from archie_orchestrator.auth import AuthError, CredentialValidationError, UnknownProviderError
from archie_orchestrator.credential_store import (
    LOCKED_MESSAGE,
    CredentialsLocked,
    uses_admin_client,
)
from archie_orchestrator.login_web import _form
from archie_orchestrator.web import _get_version, _uptime, templates

if TYPE_CHECKING:
    from archie_orchestrator.users import User

_SECRET_PARTS: Final = ("token", "secret", "password", "key")

OK_MESSAGES: Final = {
    "saved": "Saved the {provider} credential.",
    "removed": "Removed the {provider} credential.",
    "client_saved": "Saved the {provider} OAuth client.",
    "client_removed": "Removed the {provider} OAuth client.",
}
ERROR_MESSAGES: Final = {
    "missing": "Fill in every field for {provider}.",
    "invalid": "That isn't a valid value for {provider}.",
    "unknown": "Unknown or disabled provider.",
    "locked": "The credentials key is not set up yet; an admin must set it up first.",
    "bad_form": "The form couldn't be read. Try again.",
}
"""The only notices the page shows: fixed texts, so a crafted URL can't put text on it."""


def is_secret_field(field: str) -> bool:
    """Whether ``field`` holds a secret (rendered as a password input).

    The same rule as the CLI's hidden prompts (``archie_cli.auth._is_secret_field``).
    """
    return any(part in field.lower() for part in _SECRET_PARTS)


def _expiry(value: str | None) -> tuple[str, str]:
    """``value`` (ISO 8601) as a UTC time and a relative time, or dashes."""
    if not value:
        return "—", "—"
    try:
        expiry = datetime.fromisoformat(value)
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        expiry = expiry.astimezone(UTC)
    except (TypeError, ValueError):
        return value, "unknown"
    delta = expiry - datetime.now(UTC)
    seconds = int(abs(delta.total_seconds()))
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours and len(parts) < 2:
        parts.append(f"{hours}h")
    if minutes and len(parts) < 2:
        parts.append(f"{minutes}m")
    relative = " ".join(parts) or "<1m"
    return expiry.strftime("%Y-%m-%d %H:%M:%S UTC"), (
        f"in {relative}" if delta.total_seconds() >= 0 else f"{relative} ago"
    )


def _item(service, name: str, user: User | None, editable: bool) -> dict:
    """One provider's row: its redacted state and, when ``editable``, what its form needs."""
    provider = service.provider(name)
    static = isinstance(provider, StaticProvider)
    try:
        status = service.status(name, user)
    except CredentialsLocked:
        status = CredentialStatus(
            name,
            "static" if static else "oauth",
            False,
            "unavailable",
            error=LOCKED_MESSAGE,
            scope=provider.scope,
        )
    item = {
        "provider": name,
        "auth_type": status.auth_type,
        "state": status.state,
        "configured": status.configured,
        "error": status.error,
        "editable": editable,
        "removable": editable and status.state not in ("missing", "unavailable"),
    }
    if static:
        item["fields"] = [
            {"name": field, "id": f"{name}-{field}", "secret": is_secret_field(field)}
            for field in provider.fields
        ]
    else:
        item["expires"], item["relative"] = _expiry(status.expires_at)
        item["can_refresh"] = status.configured
    return item


def _clients(service) -> list[dict]:
    """The admin-managed OAuth client of every provider that takes one, never its secret."""
    stored = {client.provider: client for client in service.oauth_clients()}
    rows = []
    for name in service.provider_names():
        if not uses_admin_client(service.provider(name)):
            continue
        client = stored.get(name)
        rows.append(
            {
                "provider": name,
                "client_id": client.client_id if client else None,
                "has_secret": bool(client and client.has_secret),
            }
        )
    return rows


def _notice(request: Request, names: list[str]) -> tuple[str, bool] | None:
    """The page's notice from the query string: (text, is_error), or None."""
    provider = request.query_params.get("provider", "")
    if provider not in names:
        provider = "the provider"
    if (code := request.query_params.get("error")) in ERROR_MESSAGES:
        return ERROR_MESSAGES[code].format(provider=provider), True
    if (code := request.query_params.get("ok")) in OK_MESSAGES:
        return OK_MESSAGES[code].format(provider=provider), False
    return None


def _page_data(request: Request) -> dict:
    service = request.app.state.auth_service
    user = access.current_user(request)
    admin = user is not None and user.role == "ADMIN"
    names = sorted(service.provider_names(), key=str.lower)
    mine = [_item(service, n, user, True) for n in names if not service.is_system(n)]
    system = [_item(service, n, user, admin) for n in names if service.is_system(n)]
    locked = any(item["state"] == "unavailable" for item in mine + system)
    clients = None
    if admin:
        try:
            clients = _clients(service)
        except CredentialsLocked:
            locked, clients = True, []
    return {
        "mine": mine,
        "system": system,
        "clients": clients,
        "is_admin": admin,
        "locked": locked,
        "notice": _notice(request, names),
    }


async def credentials_page(request: Request) -> HTMLResponse:
    """GET /auth — the caller's credentials, system status and (admins) OAuth clients."""
    data = await asyncio.to_thread(_page_data, request)
    response = templates.TemplateResponse(
        request,
        "auth_status.html",
        {
            **data,
            "uptime": _uptime(request.app.state.start_time),
            "version": _get_version(),
            "user": access.current_user(request),
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _back(provider: str, *, ok: str | None = None, error: str | None = None) -> Response:
    """303 to ``/auth`` with a notice code; never the submitted values."""
    query = {"ok": ok} if ok else {"error": error or "invalid"}
    query["provider"] = provider
    return RedirectResponse(f"/auth?{urlencode(query)}", status_code=303)


def _system_write_refused(request: Request, provider: str) -> Response | None:
    """403 page for a non-admin writing a system provider, else None."""
    if not request.app.state.auth_service.is_system(provider):
        return None
    return access.require_admin(request)


async def _write(provider: str, call, ok: str) -> Response:
    """Run a blocking service ``call`` and answer with the 303 for its outcome."""
    try:
        await asyncio.to_thread(call)
    except UnknownProviderError:
        return _back(provider, error="unknown")
    except CredentialValidationError as exc:
        return _back(provider, error="missing" if "Missing" in str(exc) else "invalid")
    except AuthError:
        return _back(provider, error="invalid")
    except CredentialsLocked:
        return _back(provider, error="locked")
    return _back(provider, ok=ok)


async def credential_save(request: Request) -> Response:
    """POST /auth/credentials/{provider} — save the caller's (or the system) static credential.

    The form has one input per provider field; every field is required, and saving
    replaces the whole stored credential.
    """
    service = request.app.state.auth_service
    name = request.path_params["provider"]
    if (refused := _system_write_refused(request, name)) is not None:
        return refused
    form = await _form(request)
    if form is None:
        return _back(name, error="bad_form")
    user = access.current_user(request)

    def save() -> None:
        provider = service.provider(name)
        if not isinstance(provider, StaticProvider):
            raise AuthError(f"Provider '{name}' requires OAuth login")
        body = msgspec.json.encode({field: form.get(field, "") for field in provider.fields})
        service.replace_static(name, body, user)

    return await _write(name, save, "saved")


async def credential_delete(request: Request) -> Response:
    """POST /auth/credentials/{provider}/delete — remove the caller's (or the system) row."""
    service = request.app.state.auth_service
    name = request.path_params["provider"]
    if (refused := _system_write_refused(request, name)) is not None:
        return refused
    user = access.current_user(request)
    return await _write(name, lambda: service.delete(name, user), "removed")


async def client_save(request: Request) -> Response:
    """POST /auth/clients/{provider} — set an OAuth client (``client_id``, ``client_secret``).

    An empty ``client_secret`` stores a public client. Admins only.
    """
    if (refused := access.require_admin(request)) is not None:
        return refused
    service = request.app.state.auth_service
    name = request.path_params["provider"]
    form = await _form(request)
    if form is None:
        return _back(name, error="bad_form")
    body = msgspec.json.encode(
        {
            "client_id": form.get("client_id", ""),
            "client_secret": form.get("client_secret") or None,
        }
    )
    return await _write(name, lambda: service.put_oauth_client(name, body), "client_saved")


async def client_delete(request: Request) -> Response:
    """POST /auth/clients/{provider}/delete — remove an OAuth client. Admins only."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    service = request.app.state.auth_service
    name = request.path_params["provider"]
    return await _write(name, lambda: service.delete_oauth_client(name), "client_removed")
