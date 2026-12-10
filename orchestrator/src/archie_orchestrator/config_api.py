"""Config documents over the API, under ``/api`` (plan 125); paths are relative to it.

  GET    /config                      — ``{"documents": [...]}``: ``core``, each plugin, each
                                         schedule
  GET    /config/core                 — the ``core`` document
  PUT    /config/core                 — save it (admin)
  GET    /config/plugins/{plugin_id}  — one plugin's document
  PUT    /config/plugins/{plugin_id}  — save it (admin)
  GET    /config/schedules/{schedule} — one schedule's document (``schedule:<name>``)
  PUT    /config/schedules/{schedule} — save it (admin); ``enabled: false`` turns it off

Every logged-in user reads; only an ``ADMIN`` writes, refused before the body is read. A
document object is ``{document, revision, value, effective, updated_at, updated_by}``:
``value`` is what is stored (only the keys that were set), ``effective`` the full value
with defaults (None if the stored value no longer validates). A document that was never
saved is revision 0 with ``value: {}``.

A PUT body is ``{"revision": <the revision loaded>, "value": {...}}`` and replaces the
whole document:

- 200: the saved document (unchanged when the value equals the stored one);
- 400: a body that isn't that object;
- 404: an unknown plugin;
- 409: ``{"error", "revision"}`` when the document changed since it was loaded;
- 422: ``{"error", "errors": [{"path", "message"}]}``; nothing is saved.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any

import msgspec
from archie_shared.config import home_dir
from archie_shared.config_errors import ConfigValidationError
from archie_shared.plugins.manifest import LoadedPlugin, load_manifests
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from archie_orchestrator import access, config_store, schedules
from archie_orchestrator.store import db_path

log = logging.getLogger(__name__)


class SaveRequest(msgspec.Struct, forbid_unknown_fields=True):
    """A PUT body: the revision the client loaded and the whole new value."""

    revision: int
    value: dict[str, Any]


def _json(value: object, status_code: int = 200) -> Response:
    return Response(
        msgspec.json.encode(value), status_code=status_code, media_type="application/json"
    )


def _document_json(
    stored: config_store.StoredDocument, manifests: dict[str, LoadedPlugin] | None = None
) -> dict[str, Any]:
    return {
        "document": stored.document,
        "revision": stored.revision,
        "value": stored.value,
        "effective": config_store.effective_value(stored.document, stored.value, manifests),
        "updated_at": stored.updated_at,
        "updated_by": stored.updated_by,
    }


def _list() -> list[dict[str, Any]]:
    stored = config_store.read_documents(db_path(home_dir()))
    manifests = load_manifests()
    names = [config_store.CORE] + [config_store.plugin_document(pid) for pid in sorted(manifests)]
    names += sorted(name for name in stored if schedules.document_schedule(name) is not None)
    return [
        _document_json(stored.get(name) or config_store.StoredDocument(name, 0, {}), manifests)
        for name in names
    ]


def _unavailable(exc: Exception) -> Response:
    log.error("Config store failed: %s", exc)
    return _json({"error": "Config store unavailable"}, 500)


async def config_list(request: Request) -> Response:
    """Every config document: ``core``, each plugin's (saved or not), then each schedule."""
    try:
        documents = await asyncio.to_thread(_list)
    except (sqlite3.Error, ValueError) as exc:
        return _unavailable(exc)
    return _json({"documents": documents})


def _document_name(request: Request) -> str | None:
    """The document a route names, or None for an unknown plugin or a bad schedule name."""
    schedule = request.path_params.get("schedule")
    if schedule is not None:
        return schedules.schedule_document(schedule) if schedules.valid_name(schedule) else None
    pid = request.path_params.get("plugin_id")
    if pid is None:
        return config_store.CORE
    return config_store.plugin_document(pid) if pid in load_manifests() else None


def _no_plugin(request: Request) -> Response:
    if "schedule" in request.path_params:
        return _json(
            {"error": "A schedule name is lower-case letters, digits, '-' and '_' (at most 63)"},
            404,
        )
    return _json({"error": f"No plugin named '{request.path_params['plugin_id']}'"}, 404)


async def document_get(request: Request) -> Response:
    """One document (revision 0 and ``{}`` if never saved); 404 for an unknown plugin."""
    name = _document_name(request)
    if name is None:
        return _no_plugin(request)
    try:
        stored = await asyncio.to_thread(config_store.read_document, db_path(home_dir()), name)
    except (sqlite3.Error, ValueError) as exc:
        return _unavailable(exc)
    return _json(_document_json(stored))


async def document_put(request: Request) -> Response:
    """Save one whole document (admin); see the module docstring for the answers."""
    if (refused := access.require_admin(request)) is not None:
        return refused
    name = _document_name(request)
    if name is None:
        return _no_plugin(request)
    try:
        body = msgspec.json.decode(await request.body(), type=SaveRequest)
    except (msgspec.DecodeError, msgspec.ValidationError) as exc:
        return _json({"error": f"Invalid body: expected {{revision, value}} ({exc})"}, 400)
    user = access.current_user(request)
    try:
        stored = await asyncio.to_thread(
            config_store.save_document,
            db_path(home_dir()),
            name,
            body.value,
            revision=body.revision,
            user_id=user.user_id if user is not None else None,
            username=user.username if user is not None else None,
        )
    except ConfigValidationError as exc:
        count = len(exc.errors)
        return _json(
            {
                "error": f"Not saved: {count} {'error' if count == 1 else 'errors'}.",
                "errors": [{"path": e.path, "message": e.message} for e in exc.errors],
            },
            422,
        )
    except config_store.ConfigConflict as exc:
        return _json({"error": str(exc), "revision": exc.revision}, 409)
    except (sqlite3.Error, ValueError) as exc:
        return _unavailable(exc)
    log.info(
        "Config %s saved at revision %d by %s",
        name,
        stored.revision,
        user.username if user is not None else "an unknown user",
    )
    return _json(_document_json(stored))


routes = [
    Route("/config", config_list, methods=["GET"]),
    Route("/config/core", document_get, methods=["GET"]),
    Route("/config/core", document_put, methods=["PUT"]),
    Route("/config/plugins/{plugin_id}", document_get, methods=["GET"]),
    Route("/config/plugins/{plugin_id}", document_put, methods=["PUT"]),
    Route("/config/schedules/{schedule}", document_get, methods=["GET"]),
    Route("/config/schedules/{schedule}", document_put, methods=["PUT"]),
]
