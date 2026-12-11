"""Archie agent — Starlette application with WebSocket and HTTP endpoints.

Endpoints:
- GET /status — health check + session metadata
- WS /stream — bidirectional event streaming
"""

import asyncio
import contextlib
import logging
import os
import signal
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, NoReturn

import msgspec
from archie_shared.commands import (
    AnswerCommand,
    InterruptCommand,
    MessageCommand,
    SwitchModelCommand,
    decode_command,
)
from archie_shared.config import ConfigError, home_dir
from archie_shared.events import (
    ErrorNotice,
    Handshake,
    SessionStarted,
    encode_event,
)
from archie_shared.models import get_model, load_models
from archie_shared.plugins.config import policy_snapshot
from archie_shared.plugins.manifest import load_manifests
from archie_shared.protocol import PROTOCOL_VERSION
from archie_shared.session.log import CursorNotFound
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect
from ulid import ULID

from archie_agent import host_config, local_api, task_mode
from archie_agent.compaction import is_compact_command
from archie_agent.exec.plugin_loader import PluginLoadError, run_startup_hooks
from archie_agent.harness import AgentHarness
from archie_agent.kiro.harness import KiroHarness, KiroStartupError, write_startup_error
from archie_agent.llm import create_llm_client
from archie_agent.session import Session
from archie_agent.tiers import unknown_native_tiers
from archie_agent.tool_policy_live import LiveToolPolicy, startup_runner_state

if TYPE_CHECKING:
    from archie_shared.models import ModelEntry
    from archie_shared.schemas import NexusConfig

log = logging.getLogger(__name__)

# Module-level agent reference, set during lifespan
_agent: "AgentHarness | KiroHarness | None" = None
_catalog: dict[str, "ModelEntry"] | None = None
_config: "NexusConfig | None" = None

# Strong references to running turns (prevents GC of fire-and-forget coroutines)
_active_turns: set[asyncio.Task] = set()

SHUTDOWN_GRACE_S = 8.0
"""How long shutdown waits for an interrupted turn to log its end (under docker
stop's 10 s before SIGKILL)."""

# Workspace path where .git/HEAD lives
_WORKSPACE = "/workspace"


def _read_git_branch() -> str:
    """Read the current git branch from /workspace/.git/HEAD.

    Returns:
        Branch name, first 8 chars of detached HEAD hash, or "—" if unavailable.
    """
    try:
        head_path = os.path.join(_WORKSPACE, ".git", "HEAD")
        with open(head_path) as f:
            content = f.read().strip()
    except OSError:
        return "—"

    if not content:
        return "—"

    # Normal branch: "ref: refs/heads/<branch>"
    if content.startswith("ref: refs/heads/"):
        return content[len("ref: refs/heads/") :]

    # Detached HEAD: raw commit hash
    return content[:8]


async def _end_active_turn(agent: "AgentHarness | KiroHarness", grace: float) -> None:
    """Interrupt a running turn and wait for it to log its end before shutdown.

    The interrupt stops the turn's subagents and kills its tool processes; the turn
    then writes its partial text, cancelled tool results and terminal events, so the
    session log ends consistent. A turn still running after ``grace`` seconds is
    cancelled, and its own cleanup writes a fallback terminal event.
    """
    turns = [turn for turn in _active_turns if not turn.done()]
    for starter in list(_starters):  # a task turn not started yet won't be
        starter.cancel()
    if not turns:
        return
    log.info("Interrupting the active turn before shutdown")
    agent.interrupt()
    _, pending = await asyncio.wait(turns, timeout=grace)
    if pending:
        log.warning("Turn did not end within %.0fs of shutdown; cancelling it", grace)
        for turn in pending:
            turn.cancel()
        await asyncio.wait(pending, timeout=1.0)


TASK_ATTACH_WAIT_S = 30.0
"""How long a task session waits for its first stream client (the orchestrator's tracker)
before it starts its turn anyway, so the tracker sees the turn's terminal event."""

# Set when the first stream client connects; made by _begin_task in a task session.
_first_client: asyncio.Event | None = None
_starters: set[asyncio.Task] = set()


def _begin_task(agent: "AgentHarness | KiroHarness", task: int | None) -> None:
    """In a task session, schedule its one turn (task mode); otherwise do nothing."""
    global _first_client
    if task is None:
        return
    _first_client = asyncio.Event()
    starter = asyncio.create_task(
        _run_task_turn(agent, task, _first_client), name=f"task-turn-{task}"
    )
    _starters.add(starter)
    starter.add_done_callback(_starters.discard)


async def _run_task_turn(
    agent: "AgentHarness | KiroHarness", task: int, attached: asyncio.Event
) -> None:
    """Pull the task, run its one turn with the Brief as the prompt, then check the outcome.

    A session that can't run its task shuts the agent down, so the container exits and
    frees its slot: a task that can't be read is blocked first (if the orchestrator
    answers; otherwise the container's exit blocks it), and a task that is no longer in
    progress (cancelled while the session started) runs nothing. A turn that ends without
    ``finish`` or ``block`` blocks the task here too, in case the orchestrator missed the
    turn's end.
    """
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(attached.wait(), TASK_ATTACH_WAIT_S)
    try:
        record = await asyncio.to_thread(task_mode.load_task, task)
    except task_mode.TaskModeError as exc:
        log.error("Cannot read task T-%d: %s", task, exc)
        await asyncio.to_thread(task_mode.block, task, f"task session can't read its task: {exc}")
        _shutdown_agent()
        return
    if record.get("status") != "in_progress":
        log.info("Task T-%d is %s; not running it", task, record.get("status"))
        _shutdown_agent()
        return
    if not agent.try_begin_turn():
        log.error("Task T-%d: a turn is already running", task)
        _shutdown_agent()
        return
    turn = asyncio.create_task(agent.handle_message(task_mode.prompt(record)))
    turn.add_done_callback(lambda done: _active_turns.discard(done))
    _active_turns.add(turn)
    await asyncio.wait([turn])
    try:
        after = await asyncio.to_thread(task_mode.call, "get", id=task)
    except task_mode.TaskModeError as exc:
        log.error("Cannot check task T-%d after its turn: %s", task, exc)
        return
    if isinstance(after, dict) and after.get("status") == "in_progress":
        await asyncio.to_thread(task_mode.block, task, TURN_WITHOUT_OUTCOME)


TURN_WITHOUT_OUTCOME = "task turn ended without finish or block"
"""The block reason for a turn that ended with no outcome (the tracker uses the same)."""


def _shutdown_agent() -> None:
    """Ask uvicorn to shut down (as ``docker stop`` would), so the container exits."""
    os.kill(os.getpid(), signal.SIGTERM)


def _backend() -> str:
    """The session backend from ``ARCHIE_BACKEND`` (``native`` when unset)."""
    backend = os.environ.get("ARCHIE_BACKEND", "").strip() or "native"
    if backend not in ("native", "kiro"):
        log.error("Unknown ARCHIE_BACKEND %r: expected 'native' or 'kiro'", backend)
        sys.exit(1)
    return backend


def _startup_failed(backend: str, reason: str) -> NoReturn:
    """Log why the agent can't start and exit 1.

    A Kiro session also records the reason where the orchestrator reads it (D17).
    """
    log.error("%s", reason)
    session_id = os.environ.get("ARCHIE_SESSION_ID")
    if backend == "kiro" and session_id:
        write_startup_error(session_id, reason)
    sys.exit(1)


def _host_config(backend: str) -> "NexusConfig":
    """The config synced from the orchestrator (plan 090); exits 1 if there is none."""
    try:
        return host_config.get_config()
    except (host_config.HostConfigError, ConfigError) as exc:
        _startup_failed(backend, f"Cannot get the config from the orchestrator: {exc}")


@asynccontextmanager
async def _periodic_sync():
    """Keep the host config current while the block runs (``host_config.sync_loop``)."""
    syncing = asyncio.create_task(host_config.sync_loop(host_config.current()))
    try:
        yield
    finally:
        syncing.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await syncing


@asynccontextmanager
async def lifespan(app):
    """Start the agent: host config, then the local API, then the backend (plan 090).

    The local API is up before plugin startup hooks and the harness run, so every
    subprocess they start finds ``ARCHIE_AGENT_SOCKET``.
    """
    backend = _backend()
    config = _host_config(backend)
    async with contextlib.AsyncExitStack() as stack:
        try:
            await stack.enter_async_context(local_api.serve_local())
        except (OSError, RuntimeError) as exc:
            _startup_failed(backend, f"Cannot start the agent's local API: {exc}")
        await stack.enter_async_context(_backend_lifespan(backend, config))
        yield


@asynccontextmanager
async def _backend_lifespan(backend: str, config: "NexusConfig"):
    """Initialize the agent loop for ``backend``; a task session then starts its turn."""
    global _agent, _catalog, _config

    try:
        task = task_mode.task_id()
    except ValueError as exc:
        _startup_failed(backend, str(exc))
    override = task_mode.task_model() if task is not None else None
    _config = config
    _catalog = load_models()
    if backend == "kiro":
        if override is not None:
            if override not in _config.kiro.models:
                _startup_failed(backend, f"The task's Kiro model {override!r} isn't configured")
            _config = msgspec.structs.replace(
                _config, kiro=msgspec.structs.replace(_config.kiro, default_model=override)
            )
        async with _kiro_lifespan(_config, task):
            yield
        return
    model_key = override or _config.global_.model
    try:
        model = get_model(_catalog, model_key)
    except KeyError:
        log.error("Unknown model: %s", model_key)
        sys.exit(1)
    # Also the compaction model check: compaction runs on the native light tier (plan 122).
    tier_errors = unknown_native_tiers(
        msgspec.structs.asdict(_config.agent.subagents.native), _catalog
    )
    if tier_errors:
        log.error("Unknown subagent tier model: %s", "; ".join(tier_errors))
        sys.exit(1)

    llm_client = create_llm_client(model, _config.global_.region)

    session_id = os.environ.get("ARCHIE_SESSION_ID")
    if not session_id:
        log.error(
            "ARCHIE_SESSION_ID is not set. "
            "This variable is injected by the host CLI at container start."
        )
        sys.exit(1)

    sessions_dir = home_dir() / "sessions"

    session = Session(
        model_id=model_key,
        model=model,
        session_id=session_id,
    )

    manifests = load_manifests()
    settings, enabled = startup_runner_state(_config, manifests)
    try:
        run_startup_hooks(manifests, enabled=enabled, settings=settings)
    except PluginLoadError as exc:
        log.error("%s", exc)
        sys.exit(1)
    _agent = AgentHarness(
        session=session,
        llm_client=llm_client,
        model_name=model.name,
        log_dir=sessions_dir,
        model_catalog=_catalog,
        region=_config.global_.region,
        subagents=_config.agent.subagents,
        tool_policy=LiveToolPolicy(
            policy_snapshot(_config.plugins, manifests), settings=settings, enabled=enabled
        ),
        turn_cost_limit=_config.agent.turn_cost_limit,
        compaction=_config.agent.compaction,
        task_mode=task is not None,
    )

    if not _agent.event_bus.log.read():
        await _agent.event_bus.emit(
            SessionStarted(
                id=str(ULID()),
                schema_version=2,
                sent_at=datetime.now(UTC).isoformat(),
                model_key=session.model_id,
            )
        )

    log.info(
        "Agent started",
        extra={
            "model": model_key,
            "region": _config.global_.region,
            "session": session_id,
            "task": task,
        },
    )
    async with _periodic_sync():
        _begin_task(_agent, task)
        yield
    log.info("Agent shutting down")
    await _end_active_turn(_agent, SHUTDOWN_GRACE_S)


@asynccontextmanager
async def _kiro_lifespan(config: "NexusConfig", task: int | None = None):
    """Start a Kiro-backed session (077 D19): no native model or LLM client setup."""
    global _agent

    session_id = os.environ.get("ARCHIE_SESSION_ID")
    if not session_id:
        log.error(
            "ARCHIE_SESSION_ID is not set. "
            "This variable is injected by the host CLI at container start."
        )
        sys.exit(1)

    manifests = load_manifests()
    settings, enabled = startup_runner_state(config, manifests)
    try:
        run_startup_hooks(manifests, enabled=enabled, settings=settings)
    except PluginLoadError as exc:
        log.error("%s", exc)
        sys.exit(1)
    harness = KiroHarness(
        config,
        session_id=session_id,
        log_dir=home_dir() / "sessions",
        tool_policy=LiveToolPolicy(
            policy_snapshot(config.plugins, manifests), settings=settings, enabled=enabled
        ),
        task_mode=task is not None,
    )
    try:
        await harness.start()
    except Exception as exc:  # noqa: BLE001 — every startup failure is reported (D17)
        reason = str(exc) if isinstance(exc, KiroStartupError) else f"{type(exc).__name__}: {exc}"
        reason = harness.redact(reason)
        log.error("Kiro startup failed: %s", reason)
        write_startup_error(session_id, reason)
        await harness.close()
        sys.exit(1)
    _agent = harness

    try:
        if not harness.event_bus.log.read():
            await harness.event_bus.emit(
                SessionStarted(
                    id=str(ULID()),
                    schema_version=2,
                    sent_at=datetime.now(UTC).isoformat(),
                    model_key=harness.session.model_id,
                )
            )
        log.info(
            "Agent started",
            extra={"backend": "kiro", "model": harness.session.model_id, "session": session_id},
        )
        async with _periodic_sync():
            _begin_task(harness, task)
            yield
    finally:
        log.info("Agent shutting down")
        await _end_active_turn(harness, SHUTDOWN_GRACE_S)
        await harness.close()


async def status(request: Request) -> JSONResponse:
    """Health check + session metadata."""
    if _agent is None:
        return JSONResponse({"status": "starting"}, status_code=503)
    status_frame = _agent.status_event()
    return JSONResponse(
        {
            "status": "ok",
            "model": _agent.session.model_id,
            "session_id": _agent.session.session_id,
            "turn_count": _agent.session.turn_index,
            "turn_active": _agent.turn_active,
            "state": status_frame.state,
            "question": msgspec.to_builtins(status_frame.question),
        }
    )


async def events(request: Request):
    """Replay canonical persisted events as ordered NDJSON."""
    if _agent is None:
        return JSONResponse({"error": "no session"}, status_code=503)
    after = request.query_params.get("after")
    try:
        items = _agent.event_bus.log.read(after)
        body = "".join(encode_event(event) + "\n" for event in items)
        return Response(body, media_type="application/x-ndjson")
    except CursorNotFound:
        return JSONResponse({"error": "cursor_not_found", "cursor": after}, status_code=409)
    except Exception as exc:
        log.warning("Failed to replay events", exc_info=True)
        return JSONResponse({"error": str(exc)}, status_code=500)


async def _handle_model_switch(command: SwitchModelCommand, websocket: WebSocket) -> None:
    """Handle a model switch request."""
    assert _agent is not None
    assert _catalog is not None
    assert _config is not None

    if isinstance(_agent, KiroHarness):
        await _handle_kiro_model_switch(_agent, command, websocket)
        return

    if _agent.turn_active:
        await _agent.event_bus.emit(
            ErrorNotice(
                id=str(ULID()),
                kind="switch_during_turn",
                message="Cannot switch model during active turn",
            ),
            target=websocket,
        )
        return

    try:
        new_model = get_model(_catalog, command.model_key)
    except KeyError:
        await _agent.event_bus.emit(
            ErrorNotice(
                id=str(ULID()),
                kind="unknown_model",
                message=f"Unknown model: {command.model_key}",
            ),
            target=websocket,
        )
        return

    new_llm = create_llm_client(new_model, _config.global_.region)
    _agent.switch_model(command.model_key, new_model, new_llm)
    await _agent.event_bus.emit(_agent.status_event())
    log.info("Model switched", extra={"model_key": command.model_key, "model_name": new_model.name})


async def _handle_kiro_model_switch(
    agent: KiroHarness, command: SwitchModelCommand, websocket: WebSocket
) -> None:
    if agent.turn_active:
        await agent.event_bus.emit(
            ErrorNotice(
                id=str(ULID()),
                kind="switch_during_turn",
                message="Cannot switch model during active turn",
            ),
            target=websocket,
        )
        return
    error = await agent.switch_model(command.model_key)
    if error is not None:
        await agent.event_bus.emit(
            ErrorNotice(id=str(ULID()), kind="unknown_model", message=error), target=websocket
        )
        return
    await agent.event_bus.emit(agent.status_event())
    log.info("Model switched", extra={"model_key": command.model_key, "backend": "kiro"})


async def stream(websocket: WebSocket) -> None:
    """Bidirectional WebSocket endpoint for event streaming.

    On connect: sends one canonical Handshake followed by SessionStatus.
    Receives: message, interrupt, switch_model and answer commands.
    On disconnect: removes the client from the session bus.
    """
    await websocket.accept()

    if _agent is None:
        await websocket.close(code=1013, reason="Agent not ready")
        return

    # Register and enqueue the connect sequence as one ordered operation.
    await _agent.event_bus.register_client(
        websocket,
        (
            Handshake(
                id=str(ULID()),
                protocol_version=PROTOCOL_VERSION,
                session_id=_agent.session.session_id,
            ),
            _agent.status_event(),
        ),
    )
    if _first_client is not None:
        _first_client.set()

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                command = decode_command(raw)
            except (ValueError, KeyError) as e:
                log.warning("Malformed WS message: %s", e)
                continue

            if getattr(_agent, "task_mode", False):
                # A task session takes no input of any kind; the gate is here, not only in
                # the orchestrator's proxy, because the container port is reachable directly.
                await _agent.event_bus.emit(
                    ErrorNotice(id=str(ULID()), kind="task_session", message=task_mode.NO_INPUT),
                    target=websocket,
                )
                continue
            if isinstance(command, MessageCommand):
                if _agent.try_begin_turn():
                    # Keep a reference so the turn isn't garbage-collected;
                    # it removes itself from the set when it finishes.
                    turn = asyncio.create_task(
                        _agent.run_manual_compaction()
                        if is_compact_command(command.content)
                        else _agent.handle_message(command.content)
                    )
                    turn.add_done_callback(lambda done: _active_turns.discard(done))
                    _active_turns.add(turn)
                else:
                    await _agent.event_bus.emit(
                        ErrorNotice(
                            id=str(ULID()),
                            kind="turn_active",
                            message="Turn already active",
                        ),
                        target=websocket,
                    )
            elif isinstance(command, InterruptCommand):
                _agent.interrupt(command.target)
            elif isinstance(command, SwitchModelCommand):
                await _handle_model_switch(command, websocket)
            elif isinstance(command, AnswerCommand):
                notice = _agent.answer_question(command)
                if notice is not None:
                    await _agent.event_bus.emit(notice, target=websocket)

    except WebSocketDisconnect:
        pass
    finally:
        _agent.event_bus.discard_client(websocket)


app = Starlette(
    routes=[
        Route("/status", status, methods=["GET"]),
        Route("/events", events, methods=["GET"]),
        WebSocketRoute("/stream", stream),
    ],
    lifespan=lifespan,
)
