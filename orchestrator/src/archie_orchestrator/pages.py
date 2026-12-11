"""Page routes for the orchestrator, served at the root.

Callers are browsers. Every handler returns HTML (or server-sent HTML
fragments); none returns JSON. htmx fragments are served by their page: the page
URL returns a fragment when ``HX-Request`` is set, and a fragment with no page
of its own is a sub-path of its page (``/sessions/{id}/live``).

  GET /                                 — running sessions
  GET /sessions                         — session log viewer (list and search)
  GET /sessions/{session_id}            — session transcript
  GET /sessions/{session_id}/live       — live transcript fragments (SSE)
  GET /tasks                            — task board: blocked, in progress, pending, recent (tasks_web)
  GET /tasks/all[?status=&q=&page=]     — every task, newest first (tasks_web)
  GET /tasks/{task_id}                  — one task and its sessions (tasks_web)
  POST /tasks/{task_id}/resume          — resume a blocked task, with an optional revised Brief (tasks_web)
  POST /tasks/{task_id}/cancel          — cancel a task that hasn't ended (tasks_web)
  GET /insights[/sessions[/{id}]|/models|/tools|/subagents|/errors] — usage insights
  GET /brain[?q=<terms>]                — brain browser: tree, landing or search results
  GET /brain/{path}                     — brain browser: one file or directory
  GET /design[?scheme=light|dark]       — design system style guide (design_web)
  POST /design                          — save the style guide's example form (design_web)
  POST /design/example/reset            — reset the example form (design_web)
  GET /auth                             — 303 to /settings/plugins (the old credentials page)
  GET /auth/callback/{provider}         — OAuth callback (the browser lands here)
  GET|POST /setup, POST /setup/enrol    — first-admin setup (login_web)
  GET|POST /login, POST /login/enrol    — login and TOTP enrolment (login_web)
  POST /logout                          — log out (login_web)
  GET|POST /device[?code=]              — approve or deny a device login (login_web)
  GET|POST /admin/key                   — set up the credentials key; admins (admin_web)
  GET /settings[/{tab}], POST /settings/{general|agents|providers} — Settings (settings_web)
  POST /settings/providers/{provider}/remove — remove a provider credential (settings_web)
  GET|POST /settings/schedules[/_new|/{name}] — Schedules (settings_web)
  GET /settings/plugins, GET|POST /settings/plugins/{plugin} — plugin pages (plugins_web)
  POST /settings/plugins/{plugin}/{enable|disable} — enable or disable a plugin (plugins_web)
  GET /settings/plugins/{plugin}/account — an OAuth plugin's connected account (plugins_web)
"""

import asyncio
import html
import logging
import sqlite3
from datetime import UTC, datetime

import httpx
from archie_shared.config import home_dir
from archie_shared.config_errors import ConfigValidationError
from archie_shared.plugins.manifest import load_manifests
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from archie_orchestrator import (
    admin_web,
    brain_web,
    config_store,
    design_web,
    insights_web,
    login_web,
    plugins_web,
    settings_web,
    tasks_web,
)
from archie_orchestrator.auth import AuthError, AuthFlow
from archie_orchestrator.credential_store import CredentialsLocked
from archie_orchestrator.store import db_path
from archie_orchestrator.users import UserStore
from archie_orchestrator.web import (
    session_detail_page,
    session_list_page,
    session_live,
    sessions_page,
)

log = logging.getLogger(__name__)


async def auth_callback(request: Request) -> Response:
    service = request.app.state.auth_service
    provider_name = request.path_params["provider"]
    state = request.query_params.get("state")
    try:
        flow = service.find_flow(provider_name, state or "")
    except AuthError:
        return Response(
            "<h1>Authentication failed</h1><p>Invalid or expired flow.</p>",
            status_code=400,
            media_type="text/html",
        )
    expected_uri = service.redirect_uri(
        f"{request.url.scheme}://{request.url.netloc}", provider_name
    )
    if flow.redirect_uri != expected_uri:
        flow.status = "failed"
        flow.error = "Callback URI mismatch"
        return Response(
            "<h1>Authentication failed</h1><p>Callback URI mismatch.</p>",
            status_code=400,
            media_type="text/html",
        )
    if request.query_params.get("error") or not request.query_params.get("code"):
        flow.status = "failed"
        flow.error = "Provider authorization failed"
        flow.expires_at = datetime.now(UTC) + service.flows.retention
        return Response(
            "<h1>Authentication failed</h1><p>Authorization was not completed.</p>",
            status_code=400,
            media_type="text/html",
        )
    try:
        flow.credential_status = await service.complete(flow, request.query_params["code"])
    except AuthError as exc:
        flow.status = "failed"
        flow.error = str(exc)
        flow.expires_at = datetime.now(UTC) + service.flows.retention
        return Response(
            f"<h1>Authentication failed</h1><p>{html.escape(str(exc))}</p>",
            status_code=exc.status_code,
            media_type="text/html",
        )
    except CredentialsLocked as exc:
        flow.status = "failed"
        flow.error = str(exc)
        flow.expires_at = datetime.now(UTC) + service.flows.retention
        return Response(
            "<h1>Authentication failed</h1><p>The credentials key is not set up.</p>",
            status_code=503,
            media_type="text/html",
        )
    except (httpx.HTTPError, ValueError, TypeError):
        flow.status = "failed"
        flow.error = "Token exchange failed"
        flow.expires_at = datetime.now(UTC) + service.flows.retention
        return Response(
            "<h1>Authentication failed</h1><p>Token exchange failed.</p>",
            status_code=502,
            media_type="text/html",
        )
    await asyncio.to_thread(_enable_connected, flow)
    flow.status = "succeeded"
    flow.expires_at = datetime.now(UTC) + service.flows.retention
    return Response(
        "<h1>Authentication successful</h1><p>You can close this window.</p>",
        media_type="text/html",
    )


async def credentials_moved(request: Request) -> Response:
    """GET /auth — the credentials page moved to each plugin's page (plan 127)."""
    return RedirectResponse("/settings/plugins", status_code=303)


def _enable_connected(flow: AuthFlow) -> None:
    """Enable the plugin whose OAuth login just completed, as the flow's user (plan 127).

    Connecting is how an OAuth plugin is set up, from its page or ``archie auth login``.
    A failure is logged and the login still succeeds: the tokens are stored, and the page
    then offers Enable.
    """
    if flow.provider not in load_manifests():
        return
    db = db_path(home_dir())
    username = None
    if flow.user_id is not None:
        try:
            user = UserStore(db).get(flow.user_id)
        except (sqlite3.Error, CredentialsLocked, ValueError):
            user = None
        username = user.username if user is not None else None
    try:
        config_store.set_plugin_enabled(
            db, flow.provider, True, user_id=flow.user_id, username=username
        )
    except (config_store.ConfigConflict, ConfigValidationError, sqlite3.Error, KeyError) as exc:
        log.error("Enabling %s after its OAuth login failed: %s", flow.provider, exc)


routes = [
    Route("/", sessions_page, methods=["GET"]),
    Route("/sessions", session_list_page, methods=["GET"]),
    Route("/sessions/{session_id}", session_detail_page, methods=["GET"]),
    Route("/sessions/{session_id}/live", session_live, methods=["GET"]),
    Route("/insights", insights_web.overview_page, methods=["GET"]),
    Route("/insights/sessions", insights_web.sessions_page, methods=["GET"]),
    Route("/insights/sessions/{session_id}", insights_web.session_page, methods=["GET"]),
    Route("/insights/models", insights_web.models_page, methods=["GET"]),
    Route("/insights/tools", insights_web.tools_page, methods=["GET"]),
    Route("/insights/subagents", insights_web.subagents_page, methods=["GET"]),
    Route("/insights/errors", insights_web.errors_page, methods=["GET"]),
    Route("/brain", brain_web.index_page, methods=["GET"]),
    Route("/brain/{path:path}", brain_web.path_page, methods=["GET"]),
    Route("/design", design_web.design_page, methods=["GET"]),
    Route("/design", design_web.design_save, methods=["POST"]),
    Route("/design/example/reset", design_web.design_reset, methods=["POST"]),
    Route("/auth", credentials_moved, methods=["GET"]),
    Route("/auth/callback/{provider}", auth_callback, methods=["GET"]),
    *tasks_web.routes,
    *login_web.routes,
    *admin_web.routes,
    *plugins_web.routes,  # before settings_web's catch-all 404
    *settings_web.routes,
]
