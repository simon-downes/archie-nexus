"""The agent's API for its own subprocesses, on a Unix socket (plan 090).

Subprocesses (the exec runner, the ``gh`` wrapper, AWS ``credential-process``) have no
agent token and don't read the host files. They ask the agent, which answers from its
``host_config`` cache:

  GET  /credentials/{provider}        — ``{"value": <raw stored entry or null>}``
  GET  /plugins/{plugin_id}/settings  — resolved settings (manifest defaults applied)
  POST /tasks                         — forwarded to the orchestrator's ``POST /api/agent/tasks``

The socket is :func:`socket_path` (``ARCHIE_AGENT_SOCKET``, default
:data:`DEFAULT_SOCKET`) in a 0700 directory. These routes are never on port 8080, which
Docker publishes to the host's loopback. Any process running as the container user can
ask; that is deliberate access, not incidental exposure. ``/tasks`` adds the session's
agent token, which subprocesses never see, so the orchestrator knows the calling session.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import msgspec
import uvicorn
from archie_shared.config import ConfigError
from archie_shared.credentials.models import CREDENTIAL_TYPES, credential_type_for, to_credential
from archie_shared.plugins.config import resolved_settings
from archie_shared.plugins.manifest import load_manifests
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from archie_agent import host_config

log = logging.getLogger(__name__)

SOCKET_ENV = "ARCHIE_AGENT_SOCKET"
DEFAULT_SOCKET = "/tmp/archie-agent/agent.sock"
CLIENT_TIMEOUT = 5.0
"""Seconds a subprocess waits for the agent's answer to a GET (:func:`fetch`)."""
REQUEST_TIMEOUT = 15.0
"""Seconds :func:`request` waits by default: longer than the agent's own wait for the
orchestrator (``host_config.REQUEST_TIMEOUT``), so a slow orchestrator reaches the caller
as the agent's 503 rather than as this client's timeout."""
TASKS_PATH = "/api/agent/tasks"
"""The orchestrator route that ``POST /tasks`` is forwarded to."""


class LocalApiError(RuntimeError):
    """The agent couldn't be asked over its socket, or couldn't answer.

    Attributes:
        status: The agent's HTTP status, or None when no answer came (the socket couldn't
            be reached, or the wait timed out).
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def socket_path() -> Path:
    """Where the agent's socket is: ``ARCHIE_AGENT_SOCKET``, else :data:`DEFAULT_SOCKET`."""
    return Path(os.environ.get(SOCKET_ENV) or DEFAULT_SOCKET)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------


def _json(value: object, status_code: int = 200) -> Response:
    return Response(
        msgspec.json.encode(value), status_code=status_code, media_type="application/json"
    )


async def credential(request: Request) -> Response:
    """One provider's raw stored entry, fetched through the cache on a miss."""
    name = request.path_params["provider"]
    if name not in CREDENTIAL_TYPES:
        return _json({"error": f"unknown provider '{name}'"}, 404)
    try:
        entry = await asyncio.to_thread(host_config.current().credential_entry, name)
    except (host_config.HostConfigError, ConfigError) as exc:
        return _json({"error": str(exc)}, 503)
    return _json({"value": entry})


async def plugin_settings(request: Request) -> Response:
    """One plugin's settings from the held config, with its manifest defaults (D25)."""
    plugin_id = request.path_params["plugin_id"]
    manifests = await asyncio.to_thread(load_manifests)
    if plugin_id not in manifests:
        return _json({"error": f"unknown plugin '{plugin_id}'"}, 404)
    try:
        config = host_config.get_config()
    except (host_config.HostConfigError, ConfigError) as exc:
        return _json({"error": str(exc)}, 503)
    return _json(resolved_settings(plugin_id, config.plugins, manifests))


async def task_call(request: Request) -> Response:
    """Forward one task operation to the orchestrator with the session's token.

    The orchestrator's status and body are returned unchanged; 503 when it can't be reached.
    """
    body = await request.body()
    try:
        status, reply = await asyncio.to_thread(
            host_config.current().request, "POST", TASKS_PATH, body
        )
    except (host_config.HostConfigError, ConfigError) as exc:
        return _json({"error": str(exc)}, 503)
    return Response(reply, status_code=status, media_type="application/json")


app = Starlette(
    routes=[
        Route("/credentials/{provider}", credential, methods=["GET"]),
        Route("/plugins/{plugin_id}/settings", plugin_settings, methods=["GET"]),
        Route("/tasks", task_call, methods=["POST"]),
    ]
)


class _NestedServer(uvicorn.Server):
    """A uvicorn server that leaves signal handling to the agent's main server (D15).

    uvicorn swaps the process's SIGINT/SIGTERM handlers while a server runs; a nested
    server doing so would take SIGTERM from the main one and stop first.
    """

    def capture_signals(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()


@contextlib.asynccontextmanager
async def serve_local(path: Path | None = None) -> AsyncIterator[Path]:
    """Serve :data:`app` on a Unix socket for the duration of the block.

    Sets ``ARCHIE_AGENT_SOCKET`` in ``os.environ`` so every subprocess finds the socket.

    Raises:
        RuntimeError: If the server stops during startup.
    """
    path = path or socket_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.unlink(missing_ok=True)  # a socket left by an earlier server in this container
    # log_config=None and no log_level: uvicorn.Config would otherwise reconfigure the
    # process-wide uvicorn loggers that the agent's main server uses.
    config = uvicorn.Config(app, uds=str(path), lifespan="off", log_config=None, access_log=False)
    server = _NestedServer(config)
    serving = asyncio.create_task(server.serve())
    while not server.started and not serving.done():
        await asyncio.sleep(0.01)
    if serving.done():
        serving.result()
        raise RuntimeError(f"the agent's local API stopped during startup ({path})")
    os.environ[SOCKET_ENV] = str(path)
    log.info("Local API listening on %s", path)
    try:
        yield path
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError):
            await serving
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Client (subprocesses)
# ---------------------------------------------------------------------------


def fetch(path: str) -> Any:
    """GET ``path`` from the agent's socket and return the decoded JSON body.

    Raises:
        LocalApiError: If the socket can't be reached or the agent answers with an error.
    """
    where = socket_path()
    transport = httpx.HTTPTransport(uds=str(where))
    try:
        with httpx.Client(transport=transport, timeout=CLIENT_TIMEOUT) as client:
            reply = client.get(f"http://agent{path}")
    except httpx.HTTPError as exc:
        raise LocalApiError(f"can't reach the agent at {where}: {exc}") from None
    if reply.status_code != 200:
        try:
            reason = reply.json().get("error", "")
        except ValueError:
            reason = ""
        raise LocalApiError(
            f"the agent answered {path} with HTTP {reply.status_code} {reason}", reply.status_code
        )
    return reply.json()


def request(method: str, path: str, payload: object, *, timeout: float = REQUEST_TIMEOUT) -> Any:
    """Send ``payload`` as JSON to ``path`` on the agent's socket; return the decoded body.

    Args:
        method: The HTTP method.
        path: The route on the agent's socket, e.g. ``/tasks``.
        payload: Encoded as the JSON body.
        timeout: Seconds to wait for the answer (:data:`REQUEST_TIMEOUT`).

    Raises:
        LocalApiError: If the socket can't be reached, the wait times out (``status``
            None), or the answer isn't 200; the message carries the status and the
            answer's ``error``.
    """
    where = socket_path()
    transport = httpx.HTTPTransport(uds=str(where))
    try:
        with httpx.Client(transport=transport, timeout=timeout) as client:
            reply = client.request(
                method,
                f"http://agent{path}",
                content=msgspec.json.encode(payload),
                headers={"Content-Type": "application/json"},
            )
    except httpx.HTTPError as exc:
        raise LocalApiError(f"can't reach the agent at {where}: {exc}") from None
    try:
        body = reply.json()
    except ValueError:
        body = None
    if reply.status_code != 200:
        reason = body.get("error") if isinstance(body, dict) else None
        raise LocalApiError(
            f"HTTP {reply.status_code}: {reason or reply.text[:200]}", reply.status_code
        )
    return body


def get_credential[T](name: str, credential_type: type[T] | None = None) -> T | None:
    """A provider's credential from the agent, as its typed struct, or None.

    Raises:
        KeyError: If ``name`` isn't a known provider and no type is given.
        LocalApiError: If the agent can't be asked or can't send it.
        ValueError: If the entry doesn't fit the type.
    """
    kind = credential_type or credential_type_for(name)
    entry = fetch(f"/credentials/{name}")["value"]
    if entry is None:
        return None
    return to_credential(name, entry, kind, origin="from the agent")
