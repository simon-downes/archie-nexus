"""API routes for user sessions from non-browser clients (plan 100): the RFC 8628 device
flow and logout. Paths are relative to the ``/api`` mount:

  POST /device/code  — start a device login (public): ``{"label"}`` → device and user codes
  POST /device/token — poll for the token (public): ``{"device_code"}`` → the token once
                       approved, else 400 with an RFC 8628 error name
  POST /logout       — delete the caller's user session (204); the token stops working

The device paths are public (``access.PUBLIC_PATHS``): the CLI has no login yet. A person
approves the grant on the logged-in ``/device`` page (:mod:`.login_web`), which creates
the user session; the next poll hands its token over exactly once. Grants live in
``LoginState`` (D26, D38). Bodies are JSON (D23). Device codes and tokens are never
logged.

``/logout`` is not public: the access middleware has already authenticated the caller,
so the handler only deletes the row the middleware matched. Database calls run in a
worker thread.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlencode

import msgspec
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from archie_orchestrator import access
from archie_orchestrator.login_state import (
    DEVICE_INTERVAL,
    DEVICE_TTL,
    DeviceGrant,
    format_user_code,
    login_state,
)

BODY_MAX_BYTES = 4 * 1024
"""Largest device request body read; these endpoints are public."""

INVALID_REQUEST = "invalid_request"


async def _json_object(request: Request) -> dict[str, Any] | None:
    """The body as a JSON object, or None when it is too big, not JSON or not an object."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > BODY_MAX_BYTES:
            return None
    try:
        data = msgspec.json.decode(bytes(body))
    except msgspec.DecodeError:
        return None
    return data if isinstance(data, dict) else None


def _error(name: str) -> JSONResponse:
    return JSONResponse({"error": name}, status_code=400, headers={"Cache-Control": "no-store"})


async def device_code(request: Request) -> Response:
    """POST /api/device/code — start a device login.

    Body: ``{"label": "..."}``; the label is optional (trimmed to 80 characters, ``CLI``
    when missing).

    Returns:
        200 ``{device_code, user_code, verification_uri, verification_uri_complete,
        expires_in: 600, interval: 5}``; the URIs use the external origin (D25). 400
        ``{"error": "invalid_request"}`` for a body that isn't a JSON object or a label
        that isn't a string.
    """
    data = await _json_object(request)
    if data is None:
        return _error(INVALID_REQUEST)
    label = data.get("label")
    if label is not None and not isinstance(label, str):
        return _error(INVALID_REQUEST)
    code, letters = login_state(request.app).create_device_grant(label)
    user_code = format_user_code(letters)
    verification_uri = f"{access.external_origin(access.policy(request.app), request)}/device"
    return JSONResponse(
        {
            "device_code": code,
            "user_code": user_code,
            "verification_uri": verification_uri,
            "verification_uri_complete": f"{verification_uri}?{urlencode({'code': user_code})}",
            "expires_in": int(DEVICE_TTL.total_seconds()),
            "interval": DEVICE_INTERVAL,
        },
        headers={"Cache-Control": "no-store"},
    )


async def device_token(request: Request) -> Response:
    """POST /api/device/token — poll for the token of a device login.

    Body: ``{"device_code": "..."}``.

    Returns:
        200 ``{access_token, token_type: "Bearer", expires_at}`` once, after approval.
        Otherwise 400 ``{"error": ...}`` with ``authorization_pending``, ``slow_down``
        (the client must add 5 s to its interval), ``access_denied``, ``expired_token``,
        ``invalid_grant`` (unknown code, or the token was already delivered) or
        ``invalid_request`` (a body that isn't ``{"device_code": <non-empty string>}``).
    """
    data = await _json_object(request)
    code = data.get("device_code") if data is not None else None
    if not isinstance(code, str) or not code:
        return _error(INVALID_REQUEST)
    result = login_state(request.app).poll_device_grant(code)
    if not isinstance(result, DeviceGrant):
        return _error(result)
    return JSONResponse(
        {
            "access_token": result.token,
            "token_type": "Bearer",
            "expires_at": result.token_expires_at,
        },
        headers={"Cache-Control": "no-store"},
    )


async def logout(request: Request) -> Response:
    """POST /api/logout — delete the user session behind the caller's bearer token.

    Returns:
        204 with no body. A repeated call can't reach this handler: the deleted token is
        refused with 401 by the middleware.
    """
    user_session_id = access.current_user_session_id(request)
    if user_session_id is not None:
        await asyncio.to_thread(login_state(request.app).users.delete_session, user_session_id)
    return Response(status_code=204)


routes = [
    Route("/device/code", device_code, methods=["POST"]),
    Route("/device/token", device_token, methods=["POST"]),
    Route("/logout", logout, methods=["POST"]),
]
