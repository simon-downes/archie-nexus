"""Setup, login, logout and device approval pages (plan 100): the first admin, password plus
TOTP login, and approving a CLI or TUI login (the RFC 8628 device flow).

The setup and login paths are public (``access.PUBLIC_PATHS``), so each of their handlers
checks the setup gate itself; ``/logout`` and ``/device`` are not public, so the
middleware has already found the user:

  GET  /setup?token=<t>   — first-admin form, only with the current setup token
  POST /setup             — check the token, username and password; show the enrolment
  POST /setup/enrol       — check the first code, create the admin, log in
  GET  /login?next=<path> — login form (``/setup`` while there is no active admin)
  POST /login             — username, password and code; enrolment when the user has no
                            TOTP secret yet
  POST /login/enrol       — check the first code, store the secret, log in
  POST /logout            — delete the user session, clear the cookie, 303 to ``/login``
  GET  /device[?code=]    — the code form, or the device login to approve or deny
  POST /device            — approve (create the client's user session) or deny

Forms are urlencoded and parsed with ``urllib.parse.parse_qs`` (D22). Pages render
through ``web._viewer_response`` with the viewer CSP and contain no scripts; the TOTP QR
code is inline SVG (D21). Every login failure gets the same message. Argon2 and every
``UserStore`` call run in a worker thread.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import timedelta
from urllib.parse import parse_qs

from markupsafe import Markup
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import access
from archie_orchestrator.config_source import config_source
from archie_orchestrator.login_state import (
    DeviceGrant,
    LoginState,
    PendingEnrolment,
    format_user_code,
    login_state,
)
from archie_orchestrator.users import (
    SetupClosedError,
    _stamp,
    hash_password,
    new_totp_secret,
    password_error,
    provisioning_uri,
    qr_svg,
    totp_step,
    username_error,
    verify_password,
)
from archie_orchestrator.web import _viewer_response

LOGIN_FAILED = "Incorrect username, password or code."
CODE_FAILED = "That code didn't match. Enter the current code from your authenticator app."
DEVICE_CODE_FAILED = "That code isn't valid or has expired. Check the code in your terminal."
DEVICE_CODE_USED = "That code has already been approved or denied."
DEVICE_CHOOSE = "Choose Approve or Deny."
FORM_MAX_BYTES = 16 * 1024
_FORM_MAX_FIELDS = 20
_LABEL_UA_CHARS = 80
_DEVICE_CODE_ECHO = 32


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _form(request: Request) -> dict[str, str] | None:
    """The urlencoded body's first value per field, or None when it is too big or invalid."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > FORM_MAX_BYTES:
            return None
    try:
        parsed = parse_qs(
            body.decode("utf-8"),
            keep_blank_values=True,
            strict_parsing=False,
            max_num_fields=_FORM_MAX_FIELDS,
        )
    except (UnicodeDecodeError, ValueError):
        return None
    return {key: values[0] for key, values in parsed.items()}


def _bad_form() -> Response:
    return PlainTextResponse("Bad request", status_code=400)


def _page(request: Request, name: str, context: dict, status_code: int = 200) -> Response:
    """Render a login template with the viewer CSP; never cached (it may hold a secret)."""
    response = _viewer_response(request, f"login/{name}", context, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    return response


async def _has_active_admin(state: LoginState) -> bool:
    return await asyncio.to_thread(state.users.has_active_admin)


def _setup_closed(request: Request) -> Response:
    return _page(request, "setup.html", {"closed": True}, status_code=403)


def _setup_refused(request: Request) -> Response:
    return _page(request, "setup.html", {"invalid_token": True}, status_code=403)


def _enrol_page(
    request: Request,
    *,
    action: str,
    enrolment_id: str,
    pending: PendingEnrolment,
    username: str,
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    uri = provisioning_uri(pending.totp_secret, username)
    return _page(
        request,
        "enrol.html",
        {
            "action": action,
            "enrolment_id": enrolment_id,
            # segno's SVG is built from our own URI; it holds no user markup.
            "qr": Markup(qr_svg(uri)),
            "secret": pending.totp_secret,
            "username": username,
            "error": error,
        },
        status_code=status_code,
    )


def _login_form(
    request: Request, *, next_url: str, username: str = "", error: str | None = None
) -> Response:
    return _page(
        request,
        "login.html",
        {"next": next_url, "username": username, "error": error},
        status_code=400 if error else 200,
    )


async def _logged_in(request: Request, state: LoginState, user_id: str, next_url: str) -> Response:
    """Create a user session, set the login cookie (D12) and redirect to ``next_url``."""
    days = config_source.latest().orchestrator.user_session_days
    agent = request.headers.get("user-agent", "")[:_LABEL_UA_CHARS]
    token = await asyncio.to_thread(
        state.users.create_session, user_id, f"Browser: {agent}", days, now=state.now()
    )
    response = RedirectResponse(access.safe_next(next_url), status_code=303)
    response.set_cookie(
        access.policy(request.app).cookie_name,
        token,
        max_age=days * 86400,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------


async def setup_page(request: Request) -> Response:
    """GET /setup — the first-admin form, shown only with the current setup token."""
    state = login_state(request.app)
    if await _has_active_admin(state):
        return _setup_closed(request)
    if state.setup_token is None:
        # Print a new URL to the console (D27); the presented token can't be it.
        origin = access.external_origin(access.policy(request.app), request)
        await asyncio.to_thread(state.announce_setup, origin)
    token = request.query_params.get("token", "")
    if not state.setup_token_valid(token):
        return _setup_refused(request)
    return _page(request, "setup.html", {"token": token, "username": ""})


async def setup_post(request: Request) -> Response:
    """POST /setup — check the token, username and password, then show the enrolment."""
    form = await _form(request)
    if form is None:
        return _bad_form()
    state = login_state(request.app)
    if await _has_active_admin(state):
        return _setup_closed(request)
    token = form.get("token", "")
    if not state.setup_token_valid(token):
        return _setup_refused(request)
    username = form.get("username", "").strip()
    password = form.get("password", "")
    error = username_error(username) or password_error(password)
    if error is None and password != form.get("password2", ""):
        error = "The passwords don't match."
    if error is None and await asyncio.to_thread(state.users.get_by_username, username):
        error = "That username is taken."
    if error is not None:
        return _page(
            request,
            "setup.html",
            {"token": token, "username": username, "error": error},
            status_code=400,
        )
    password_hash = await asyncio.to_thread(hash_password, password)
    enrolment_id = state.add_enrolment(
        "setup", totp_secret=new_totp_secret(), username=username, password_hash=password_hash
    )
    pending = state.enrolments[enrolment_id]
    return _enrol_page(
        request,
        action="/setup/enrol",
        enrolment_id=enrolment_id,
        pending=pending,
        username=username,
    )


async def setup_enrol(request: Request) -> Response:
    """POST /setup/enrol — check the first code, create the admin and log in."""
    form = await _form(request)
    if form is None:
        return _bad_form()
    state = login_state(request.app)
    if await _has_active_admin(state):
        return _setup_closed(request)
    enrolment_id = form.get("enrolment", "")
    pending = state.enrolment(enrolment_id, "setup")
    if pending is None:
        return RedirectResponse("/setup", status_code=303)
    step = totp_step(pending.totp_secret, form.get("code", ""), state.now())
    if step is None:
        return _enrol_page(
            request,
            action="/setup/enrol",
            enrolment_id=enrolment_id,
            pending=pending,
            username=pending.username,
            error=CODE_FAILED,
            status_code=400,
        )
    try:
        user = await asyncio.to_thread(
            state.users.create_first_admin,
            pending.username,
            pending.password_hash,
            pending.totp_secret,
            now=state.now(),
        )
    except SetupClosedError:
        state.drop_enrolment(enrolment_id)
        return _setup_closed(request)
    except sqlite3.IntegrityError:
        # A user with this name was added meanwhile (by hand); pick another name.
        state.drop_enrolment(enrolment_id)
        if state.setup_token is None:
            return _setup_refused(request)
        context = {
            "token": state.setup_token,
            "username": pending.username,
            "error": "That username is taken.",
        }
        return _page(request, "setup.html", context, status_code=400)
    state.accept_step(user.user_id, step)
    state.close_setup()
    return await _logged_in(request, state, user.user_id, "/")


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------


async def login_page(request: Request) -> Response:
    """GET /login — the login form; ``/setup`` while there is no active admin."""
    state = login_state(request.app)
    if not await _has_active_admin(state):
        return RedirectResponse("/setup", status_code=303)
    return _login_form(request, next_url=access.safe_next(request.query_params.get("next")))


async def login_post(request: Request) -> Response:
    """POST /login — username, password and code in one form (D18)."""
    form = await _form(request)
    if form is None:
        return _bad_form()
    state = login_state(request.app)
    if not await _has_active_admin(state):
        return RedirectResponse("/setup", status_code=303)
    next_url = access.safe_next(form.get("next"))
    username = form.get("username", "").strip()
    password = form.get("password", "")
    user = await asyncio.to_thread(state.users.get_by_username, username) if username else None
    # Verify even without a user, so an unknown username takes as long as a wrong password.
    password_ok = await asyncio.to_thread(
        verify_password, user.password_hash if user is not None else None, password
    )
    if user is None or not password_ok or user.state != "ACTIVE":
        return _login_form(request, next_url=next_url, username=username, error=LOGIN_FAILED)
    if user.totp_secret is None:
        # MFA was reset by hand: enrol before any user session exists.
        enrolment_id = state.add_enrolment(
            "login", totp_secret=new_totp_secret(), user_id=user.user_id, next_url=next_url
        )
        return _enrol_page(
            request,
            action="/login/enrol",
            enrolment_id=enrolment_id,
            pending=state.enrolments[enrolment_id],
            username=user.username,
        )
    step = totp_step(user.totp_secret, form.get("code", ""), state.now())
    if step is None or not state.accept_step(user.user_id, step):
        return _login_form(request, next_url=next_url, username=username, error=LOGIN_FAILED)
    return await _logged_in(request, state, user.user_id, next_url)


async def login_enrol(request: Request) -> Response:
    """POST /login/enrol — check the first code, store the secret and log in."""
    form = await _form(request)
    if form is None:
        return _bad_form()
    state = login_state(request.app)
    if not await _has_active_admin(state):
        return RedirectResponse("/setup", status_code=303)
    enrolment_id = form.get("enrolment", "")
    pending = state.enrolment(enrolment_id, "login")
    if pending is None:
        return RedirectResponse("/login", status_code=303)
    user = await asyncio.to_thread(state.users.get, pending.user_id)
    if user is None or user.state != "ACTIVE" or user.totp_secret is not None:
        state.drop_enrolment(enrolment_id)
        return _login_form(request, next_url=pending.next_url, error=LOGIN_FAILED)
    step = totp_step(pending.totp_secret, form.get("code", ""), state.now())
    if step is None or not state.accept_step(user.user_id, step):
        return _enrol_page(
            request,
            action="/login/enrol",
            enrolment_id=enrolment_id,
            pending=pending,
            username=user.username,
            error=CODE_FAILED,
            status_code=400,
        )
    await asyncio.to_thread(state.users.set_totp_secret, user.user_id, pending.totp_secret)
    state.drop_enrolment(enrolment_id)
    return await _logged_in(request, state, user.user_id, pending.next_url)


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------


async def logout_post(request: Request) -> Response:
    """POST /logout — delete the caller's user session, clear the cookie, go to ``/login``.

    Not a public path: the middleware has already found the user session (its ID is on
    ``request.state``), so a caller with no valid cookie is redirected to ``/login`` before
    reaching this handler. The cookie is cleared with the attributes it was set with.
    """
    user_session_id = access.current_user_session_id(request)
    if user_session_id is not None:
        await asyncio.to_thread(login_state(request.app).users.delete_session, user_session_id)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(
        access.policy(request.app).cookie_name,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


# ---------------------------------------------------------------------------
# Device approval (D10, D24)
# ---------------------------------------------------------------------------


def _device_form(
    request: Request, *, code: str = "", error: str | None = None, status_code: int = 200
) -> Response:
    """The page asking for the code shown in the terminal."""
    context = {"code": code[:_DEVICE_CODE_ECHO], "error": error}
    return _page(request, "device.html", context, status_code=status_code)


def _device_confirm(
    request: Request, grant: DeviceGrant, *, error: str | None = None, status_code: int = 200
) -> Response:
    """The page showing a pending grant's code and label with Approve and Deny buttons."""
    context = {
        "grant_code": format_user_code(grant.user_code),
        "label": grant.label,
        "error": error,
    }
    return _page(request, "device.html", context, status_code=status_code)


async def device_page(request: Request) -> Response:
    """GET /device[?code=] — the code form, or the grant to approve or deny.

    Not a public path: a visitor with no login is sent to ``/login?next=/device?code=...``
    by the middleware and comes back here afterwards.
    """
    typed = request.query_params.get("code", "")
    if not typed.strip():
        return _device_form(request)
    grant = login_state(request.app).device_grant_for_user_code(typed)
    if grant is None:
        return _device_form(request, code=typed, error=DEVICE_CODE_FAILED, status_code=400)
    if grant.status != "pending":
        return _device_form(request, error=DEVICE_CODE_USED, status_code=400)
    return _device_confirm(request, grant)


async def device_post(request: Request) -> Response:
    """POST /device — approve or deny a pending grant (``user_code``, ``action``).

    Approval creates a user session for the logged-in user, labelled with the client's
    label, whose token the client's next poll receives once.
    """
    form = await _form(request)
    if form is None:
        return _bad_form()
    user = access.current_user(request)
    if user is None:
        # The middleware only lets a logged-in user through; refuse if that ever changes.
        return RedirectResponse(access.login_url("/device"), status_code=303)
    state = login_state(request.app)
    typed = form.get("user_code", "")
    grant = state.device_grant_for_user_code(typed)
    if grant is None:
        return _device_form(request, code=typed, error=DEVICE_CODE_FAILED, status_code=400)
    action = form.get("action", "")
    if action not in ("approve", "deny"):
        if grant.status != "pending":
            return _device_form(request, error=DEVICE_CODE_USED, status_code=400)
        return _device_confirm(request, grant, error=DEVICE_CHOOSE, status_code=400)
    approve = action == "approve"
    if not state.decide_device_grant(grant, user.user_id, approve=approve):
        return _device_form(request, error=DEVICE_CODE_USED, status_code=400)
    if approve:
        days = config_source.latest().orchestrator.user_session_days
        now = state.now()
        try:
            token = await asyncio.to_thread(
                state.users.create_session, user.user_id, grant.label, days, now=now
            )
        except BaseException:
            state.reopen_device_grant(grant)
            raise
        state.issue_device_token(grant, token, _stamp(now + timedelta(days=days)))
    return _page(request, "done.html", {"approved": approve, "label": grant.label})


routes = [
    Route("/setup", setup_page, methods=["GET"]),
    Route("/setup", setup_post, methods=["POST"]),
    Route("/setup/enrol", setup_enrol, methods=["POST"]),
    Route("/login", login_page, methods=["GET"]),
    Route("/login", login_post, methods=["POST"]),
    Route("/login/enrol", login_enrol, methods=["POST"]),
    Route("/logout", logout_post, methods=["POST"]),
    Route("/device", device_page, methods=["GET"]),
    Route("/device", device_post, methods=["POST"]),
]
