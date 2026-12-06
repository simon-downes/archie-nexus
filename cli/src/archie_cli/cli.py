"""Archie CLI — orchestrator protocol client."""

import asyncio
import os
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from types import FrameType
from typing import NoReturn

import click
import httpx
import uvicorn
from archie_shared.protocol import API_PREFIX
from archie_shared.schemas import is_loopback_host
from archie_shared.session import SessionDescriptor
from rich.console import Console

from archie_cli import login
from archie_cli.project import detect_project_dir

# Repo root: cli.py is at {repo}/cli/src/archie_cli/cli.py → parents[3] = repo root
# Needed by `archie build` (direct Docker command — not routed via orchestrator).
_REPO_ROOT = Path(__file__).resolve().parents[3]
_IMAGE_TAG = "archie:latest"
# `archie start` polls the new session's record while it is starting (082 D22).
START_POLL_INTERVAL_S = 0.5
START_TIMEOUT_S = 60.0


@click.group(invoke_without_command=True)
@click.pass_context
def main(ctx: click.Context):
    """Archie — personal AI platform."""
    if ctx.invoked_subcommand is None:
        from archie_shared.schemas import get_profile, load_nexus_config

        config = load_nexus_config()
        profile = (
            _parse_archie_host(os.environ["ARCHIE_HOST"])
            if os.environ.get("ARCHIE_HOST")
            else get_profile(config.orchestrator)
        )
        _run_tui(profile, _profile_info(None, profile), focus=None)


# Ensure ConfigError surfaces as a clean ClickException rather than a raw traceback.
_orig_main_invoke = main.invoke


def _main_invoke(ctx):
    from archie_shared.config import ConfigError as _ConfigError

    try:
        return _orig_main_invoke(ctx)
    except _ConfigError as exc:
        raise click.ClickException(str(exc)) from None


main.invoke = _main_invoke


# Register subcommand groups
from archie_cli.auth import auth  # noqa: E402
from archie_cli.config_cmd import config  # noqa: E402
from archie_cli.stats import stats  # noqa: E402

main.add_command(auth)
main.add_command(login.login_cmd)
main.add_command(login.logout_cmd)
main.add_command(config)
main.add_command(stats)


@contextmanager
def _startup_status(kiro: bool) -> Iterator[None]:
    """Display terminal-aware activity feedback while the session starts."""
    message = "Starting Kiro session…" if kiro else "Starting session…"
    console = Console(stderr=True)
    if not console.is_terminal:
        console.print(message)
        yield
        return
    with console.status(message, spinner="dots"):
        yield


@main.command()
@click.option("--no-cache", is_flag=True, help="Build without Docker layer cache.")
def build(no_cache: bool):
    """Build the archie agent Docker image."""
    dockerfile = _REPO_ROOT / "Dockerfile"
    if not dockerfile.exists():
        raise click.ClickException(f"Dockerfile not found at {dockerfile}")

    # Container username is fixed to "archie" (matches Dockerfile ARG default and
    # orchestrator CONTAINER_USER) so mount targets under /home/archie always
    # resolve. UID is matched to the host user for file ownership on Linux bind
    # mounts. (macOS mounts present as root, so git's "dubious ownership" guard
    # needs safe.directory for /workspace in the user's mounted git config.)
    username = "archie"
    uid = str(os.getuid())

    click.echo(f"Building image: {_IMAGE_TAG}")
    click.echo(f"  User: {username} (UID {uid})")
    click.echo(f"  Dockerfile: {dockerfile}")
    click.echo()

    cmd = [
        "docker",
        "build",
        "--tag",
        _IMAGE_TAG,
        "--build-arg",
        f"USERNAME={username}",
        "--build-arg",
        f"USER_UID={uid}",
        "-f",
        str(dockerfile),
    ]

    if no_cache:
        cmd.append("--no-cache")

    cmd.append(str(_REPO_ROOT))

    result = subprocess.run(cmd, check=False)

    if result.returncode != 0:
        sys.exit(result.returncode)

    click.echo(f"\n✓ Image '{_IMAGE_TAG}' built successfully.")


@main.command()
@click.option("-d", "--detach", is_flag=True, help="Start without attaching TUI")
@click.option("--kiro", is_flag=True, help="Run the session on the Kiro CLI backend")
@click.option("--native", is_flag=True, help="Run the session on Archie's own loop")
@click.argument("workspace", required=False, default=None)
def start(detach: bool, kiro: bool, native: bool, workspace: str | None):
    """Start a new agent session.

    WORKSPACE may be a plain workspace name ('myproject') or prefixed with a
    profile ('gpu-box/myproject'). Defaults to the current project directory.

    By default, attaches an interactive TUI after the container is ready.
    Use -d/--detach to start headless (print connection info and exit).
    Use --kiro to run the session on Kiro CLI, or --native on Archie's own loop;
    without either, the orchestrator's global.backend applies.
    """
    if kiro and native:
        raise click.UsageError("--kiro and --native can't be used together")
    backend = "kiro" if kiro else "native" if native else None
    from archie_shared.schemas import expand_workspace_root, get_profile, load_nexus_config

    config = load_nexus_config()

    if workspace is None:
        ws_name = detect_project_dir(workspace_root=expand_workspace_root(config)).name
        profile = get_profile(config.orchestrator)
    else:
        profile, ws_name = _resolve_target(workspace, config)

    # Ensure home dir and default config exist (pre-flight for fresh installs)
    from archie_shared.config import home_dir

    nexus_home = home_dir()
    nexus_home.mkdir(parents=True, exist_ok=True)
    config_file = nexus_home / "config.yaml"
    if not config_file.exists():
        config_file.write_text(
            'global:\n  model: "bedrock-openai-gpt-5-6-luna"\n'
            '  region: "eu-west-1"\n'
            '  workspace_root: "~/dev"\n'
        )

    url = login.base_url(profile)
    if not detach:
        # The TUI follows, so log in now rather than fail (plan 100 D32); a detached
        # start stays non-interactive.
        login.ensure_login(url)
    headers = login.auth_headers(url)
    with _startup_status(kiro):
        try:
            response = httpx.post(
                f"{url}{API_PREFIX}/sessions",
                json={"workspace": ws_name, **({"backend": backend} if backend else {})},
                headers=headers,
                timeout=30.0,
            )
        except httpx.HTTPError as exc:
            raise click.ClickException(
                f"Cannot reach the orchestrator at {url}: {exc}\nStart it first with: archie serve"
            ) from None

        login.check_unauthorized(response, url)
        if response.status_code == 400:
            raise click.ClickException(_error_body(response, "Bad request"))
        if response.status_code == 200:
            _reject_blocking_start(url, response)
        if response.status_code != 202:
            raise click.ClickException(
                f"Orchestrator error ({response.status_code}): {_error_body(response)}"
            )
        descriptor = _decode_session(response)
        descriptor = _wait_until_started(url, descriptor)

    # Always print session ID (visible in scrollback if TUI crashes)
    click.echo(f"Session: {descriptor.session_id}")

    if detach:
        click.echo(f"Container: {descriptor.container_name}")
    else:
        _run_tui(profile, _profile_info(workspace, profile), focus=descriptor.session_id)


def _run_tui(profile, info, *, focus: str | None) -> None:
    """Open the multi-session TUI on ``profile``'s orchestrator (084 D19).

    Runs the device login first when no token is stored for the orchestrator (plan 100
    D32). When the app stops because the orchestrator refused the token, exits 1 with
    the not-logged-in message (D33).
    """
    from archie_cli.tui.app import ArchieApp
    from archie_cli.tui.client import HttpOrchestrator, NotLoggedInError

    base = login.base_url(profile)
    login.ensure_login(base)
    client = HttpOrchestrator(base, headers=login.auth_headers(base))
    app = ArchieApp(client, profile=info, focus=focus)
    result = app.run()
    if isinstance(result, NotLoggedInError):
        raise click.ClickException(str(result))


def _profile_info(arg: str | None, profile):
    """The ``ProfileInfo`` for the profile a ``[profile/]value`` argument resolved to.

    The label is ``local`` for the default profile, the profile's name for a named one,
    or the ``ARCHIE_HOST`` value. ``local`` follows ``archie shell``'s rule: only the
    default profile with no ``ARCHIE_HOST`` reaches containers with ``docker exec``
    (084 D20). The web link is the profile's ``public_url``, else ``http://host:port``:
    the orchestrator's base URL (plan 100 D29).
    """
    from archie_cli.tui.client import ProfileInfo

    base = login.base_url(profile)
    env_host = os.environ.get("ARCHIE_HOST", "")
    if env_host:
        return ProfileInfo(label=env_host, web_url=f"{base}/", local=False)
    if arg is not None and "/" in arg:
        return ProfileInfo(label=arg.split("/", 1)[0], web_url=f"{base}/", local=False)
    return ProfileInfo(label="local", web_url=f"{base}/", local=True)


def _reject_blocking_start(url: str, response: httpx.Response) -> NoReturn:
    """Fail a start answered 200 by an orchestrator older than this CLI (082 D22).

    Older orchestrators start the session before answering (and may ignore ``backend``),
    so the session the response names is stopped, best effort, before failing.
    """
    message = "The running orchestrator is older than this CLI; restart it with: archie serve"
    try:
        body = response.json()
    except ValueError:
        body = None
    session_id = body.get("session_id") if isinstance(body, dict) else None
    if not isinstance(session_id, str) or not session_id:
        raise click.ClickException(message)
    try:
        stopped = httpx.delete(
            f"{url}{API_PREFIX}/sessions/{session_id}",
            headers=login.auth_headers(url),
            timeout=15.0,
        )
        stopped_ok = stopped.status_code < 400
    except httpx.HTTPError:
        stopped_ok = False
    if stopped_ok:
        raise click.ClickException(
            f"{message}\n(the session it started, {session_id}, was stopped)"
        )
    raise click.ClickException(
        f"{message}\n(it started session {session_id}; stop it from the TUI)"
    )


def _decode_session(response: httpx.Response) -> SessionDescriptor:
    """Decode one session record from a response. Raises ClickException on bad JSON."""
    import msgspec

    try:
        return msgspec.json.decode(response.content, type=SessionDescriptor)
    except (msgspec.DecodeError, msgspec.ValidationError) as exc:
        raise click.ClickException(f"Unexpected response from orchestrator: {exc}") from None


def _wait_until_started(url: str, descriptor: SessionDescriptor) -> SessionDescriptor:
    """Poll a new session's record until it leaves ``starting`` (082 D22).

    Returns the record once the agent is ready. Raises ClickException (exit 1) when the
    start failed (with the stored error), the session ended another way, or it is still
    starting after START_TIMEOUT_S; the session is not stopped in that case.
    """
    deadline = time.monotonic() + START_TIMEOUT_S
    while descriptor.status == "starting":
        if time.monotonic() >= deadline:
            raise click.ClickException(
                f"Session is still starting after {START_TIMEOUT_S:.0f} s; check archie ls"
            )
        time.sleep(START_POLL_INTERVAL_S)
        try:
            response = httpx.get(
                f"{url}{API_PREFIX}/sessions/{descriptor.session_id}",
                headers=login.auth_headers(url),
                timeout=5.0,
            )
        except httpx.HTTPError as exc:
            raise click.ClickException(
                f"Cannot reach the orchestrator at {url}: {exc}\nStart it first with: archie serve"
            ) from None
        login.check_unauthorized(response, url)
        if response.status_code != 200:
            raise click.ClickException(
                f"Orchestrator error ({response.status_code}): {_error_body(response)}"
            )
        descriptor = _decode_session(response)
    if descriptor.status == "failed":
        raise click.ClickException(descriptor.error or "Session failed to start")
    if descriptor.ended:
        raise click.ClickException(f"Session ended during startup ({descriptor.status})")
    return descriptor


def _fetch_sessions(url: str) -> list[SessionDescriptor]:
    """Fetch running sessions from the orchestrator. Raises ClickException on error."""
    headers = login.auth_headers(url)
    try:
        response = httpx.get(f"{url}{API_PREFIX}/sessions", headers=headers, timeout=5.0)
        login.check_unauthorized(response, url)
        response.raise_for_status()
    except httpx.ConnectError:
        raise click.ClickException(
            f"Cannot connect to the orchestrator at {url}.\nStart it first with: archie serve"
        ) from None
    except httpx.HTTPStatusError as exc:
        raise click.ClickException(
            f"Orchestrator returned an error: {exc.response.status_code}"
        ) from None

    import msgspec

    try:
        return msgspec.json.decode(response.content, type=list[SessionDescriptor])
    except (msgspec.DecodeError, msgspec.ValidationError) as exc:
        raise click.ClickException(f"Unexpected response from orchestrator: {exc}") from None


def _resolve_prefix(
    sessions: list[SessionDescriptor],
    session_id: str | None,
) -> SessionDescriptor:
    """Resolve a session by prefix match or picker. Raises ClickException on failure."""
    if not sessions:
        raise click.ClickException("No running sessions. Start one with: archie start")
    if session_id is None:
        return sessions[0] if len(sessions) == 1 else _pick_session(sessions)
    matches = [s for s in sessions if s.session_id.startswith(session_id)]
    if len(matches) == 0:
        raise click.ClickException(
            f"No session matching '{session_id}'.\nRun 'archie ls' to see available sessions."
        )
    if len(matches) == 1:
        return matches[0]
    click.echo(f"Multiple sessions match '{session_id}':")
    return _pick_session(matches)


def _error_body(response: httpx.Response, default: str = "unknown error") -> str:
    """Safely extract an error message from a response body.

    Falls back to a truncated raw body when the response is not JSON, so a
    non-JSON error page never raises an uncaught traceback.
    """
    try:
        return response.json().get("error", default)
    except (ValueError, AttributeError):
        text = response.text.strip()
        return text[:200] if text else default


def _parse_archie_host(env_host: str):
    """Parse ARCHIE_HOST='host:port', 'host' or 'https://...' into an OrchestratorProfile.

    An ``https://`` URL becomes a profile with that ``public_url`` (plan 100 D29).

    Raises click.ClickException on malformed port.
    """
    from archie_shared.schemas import OrchestratorProfile

    if env_host.lower().startswith("https://"):
        return OrchestratorProfile(public_url=env_host)
    if "://" in env_host:
        raise click.ClickException(
            f"Invalid ARCHIE_HOST value '{env_host}': use host[:port] or an https:// URL."
        )
    host, _, raw_port = env_host.partition(":")
    if raw_port:
        try:
            port = int(raw_port)
        except ValueError:
            raise click.ClickException(
                f"Invalid ARCHIE_HOST value '{env_host}': port must be an integer."
            ) from None
    else:
        port = 7600
    return OrchestratorProfile(host=host, port=port)


def _resolve_target(arg: str, config) -> tuple:
    """Parse a 'profile/value' or 'value' positional argument.

    Respects ARCHIE_HOST env var (overrides profile resolution for all commands).
    When ARCHIE_HOST is set and arg contains a '/', the profile prefix is stripped
    so the remainder is used as the workspace/session value.

    Returns:
        (OrchestratorProfile, value) where value is the workspace or session ID remainder.

    Raises:
        click.ClickException: If the profile name is unknown or ARCHIE_HOST is malformed.
    """
    from archie_shared.schemas import get_profile

    env_host = os.environ.get("ARCHIE_HOST", "")
    if env_host:
        # Strip profile prefix if present — host comes from env, value is the remainder
        _, sep, remainder = arg.partition("/")
        value = remainder if sep else arg
        return _parse_archie_host(env_host), value

    if "/" in arg:
        profile_name, value = arg.split("/", 1)
        profile = config.orchestrator.profiles.get(profile_name)
        if profile is None:
            raise click.ClickException(
                f"Unknown profile: '{profile_name}'.\n"
                "Add it to ~/.nexus/config.yaml under orchestrator.profiles."
            )
        return profile, value

    return get_profile(config.orchestrator), arg


def serve_config_error(host: str, public_url: str | None) -> str | None:
    """Why ``archie serve`` must refuse this profile, or None when it may serve.

    The orchestrator never terminates TLS, so a non-loopback bind needs an ``https://``
    ``public_url`` (a TLS front end) (plan 100 D11). ``public_url`` must have no path,
    since redirects and the ``Path=/`` cookie are root-relative (D40).
    """
    from urllib.parse import urlsplit

    parts = None
    if public_url:
        try:
            parts = urlsplit(public_url.strip())
        except ValueError:
            return f"public_url {public_url!r} is not a valid URL."
        if parts.path not in ("", "/"):
            return (
                f"public_url {public_url!r} has a path; archie must be served at the root "
                "of its origin. Set orchestrator.profiles.default.public_url to "
                "https://<host> with no path."
            )
    if is_loopback_host(host):
        return None
    if parts is None or parts.scheme.lower() != "https" or not parts.netloc:
        return (
            f"Refusing to bind {host}: a non-loopback bind needs an https:// public_url. "
            "The orchestrator does not terminate TLS; put an HTTPS front end in front of it "
            "and set orchestrator.profiles.default.public_url to its https:// URL, or bind "
            "127.0.0.1."
        )
    return None


def _listener_probe(host: str, port: int, label: str) -> None:
    """Fail before logging if a listener address is unavailable."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((host, port))
    except OSError as exc:
        raise click.ClickException(
            f"Cannot start {label} on {host}:{port}: {exc.strerror or 'address unavailable'}"
        ) from None


def _agent_gateway_host() -> str:
    """Return the host address reachable through ``host.docker.internal``."""
    if not sys.platform.startswith("linux"):
        return "127.0.0.1"
    from archie_orchestrator.docker import DockerError, docker_bridge_gateway

    try:
        return docker_bridge_gateway()
    except DockerError as exc:
        raise click.ClickException(
            f"Cannot determine the Docker bridge address for the agent gateway: {exc}"
        ) from None


def _upstream_host(bind_host: str) -> str:
    """Choose a connectable address for a server bind host."""
    return {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(bind_host, bind_host)


# Seconds each server waits for open requests on shutdown before uvicorn cancels them.
GRACEFUL_SHUTDOWN_SECONDS = 5.0
# Seconds past that bound the supervisor waits for the gateway before cancelling it.
GATEWAY_BACKSTOP_SECONDS = 5.0


class _Server(uvicorn.Server):
    """One of ``archie serve``'s two uvicorn servers (plan 115).

    Only one server may capture SIGINT/SIGTERM: uvicorn restores and re-raises the signals
    it captured once ``serve()`` returns. That server passes each signal on to its peers,
    so they stop at the same moment.

    A second SIGINT makes uvicorn set ``force_exit``, but its shutdown still awaits
    ``asyncio.Server.wait_closed()``, which since Python 3.12 waits for every connection.
    So a forced exit also aborts the open connections of this server and its peers.

    Args:
        config: The uvicorn config.
        peers: Servers told to exit when this one receives a signal.
        signals: Whether this server captures the process signals.
        on_shutdown: Called as shutdown starts, before uvicorn waits for open responses.
    """

    def __init__(
        self,
        config: uvicorn.Config,
        *,
        peers: Sequence[uvicorn.Server] = (),
        signals: bool = True,
        on_shutdown: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(config)
        self.peers = tuple(peers)
        self.signals = signals
        self.on_shutdown = on_shutdown
        self._loop: asyncio.AbstractEventLoop | None = None

    async def serve(self, sockets: list[socket.socket] | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        await super().serve(sockets)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        if self.on_shutdown is not None:
            self.on_shutdown()
        await super().shutdown(sockets)

    def capture_signals(self) -> AbstractContextManager[None]:
        if not self.signals:
            return nullcontext()
        return super().capture_signals()

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        for peer in self.peers:
            peer.should_exit = True
            peer.force_exit = peer.force_exit or self.force_exit
        if self.force_exit and self._loop is not None:
            # A signal handler runs between arbitrary bytecodes: touch transports from
            # the loop, not from here.
            self._loop.call_soon_threadsafe(self._abort_connections)

    def _abort_connections(self) -> None:
        for server in (self, *self.peers):
            # ``servers`` (the listeners) exists once the server has started.
            for listener in getattr(server, "servers", ()):
                listener.abort_clients()


async def _serve_servers(
    *, main_host: str, main_port: int, gateway_host: str, gateway_port: int, upstream_host: str
) -> None:
    """Run the main orchestrator and agent gateway until either one exits.

    A signal stops both together. Each drain is bounded by ``GRACEFUL_SHUTDOWN_SECONDS``.
    The main server is never cut short here, so its lifespan shutdown always runs. After
    a signal, uvicorn re-raises it once the main server's ``serve()`` returns, and
    asyncio's runner then cancels this coroutine, so a gateway still draining by then is
    cancelled. The backstop below only applies when a server fails or exits without a
    signal.
    """
    from archie_orchestrator import stopping
    from archie_orchestrator.agent_gateway import AgentGateway, upstream_url

    # Imported when called, not at module level: tests/serve_shutdown_app.py swaps it.
    from archie_orchestrator.app import app

    graceful = GRACEFUL_SHUTDOWN_SECONDS
    gateway = AgentGateway(upstream_url(upstream_host, main_port))
    gateway_server = _Server(
        uvicorn.Config(
            gateway,
            host=gateway_host,
            port=gateway_port,
            log_config=None,
            timeout_graceful_shutdown=graceful,
        ),
        signals=False,
    )
    main_server = _Server(
        uvicorn.Config(
            app,
            host=main_host,
            port=main_port,
            log_config=None,
            timeout_graceful_shutdown=graceful,
        ),
        peers=(gateway_server,),
        # Ends the SSE streams, which would otherwise hold the drain open.
        on_shutdown=lambda: stopping.begin(app),
    )
    main_run = asyncio.create_task(main_server.serve(), name="archie-orchestrator")
    gateway_run = asyncio.create_task(gateway_server.serve(), name="archie-agent-gateway")
    server_runs = [main_run, gateway_run]
    try:
        await asyncio.wait(server_runs, return_when=asyncio.FIRST_COMPLETED)
        main_server.should_exit = True
        gateway_server.should_exit = True
        await asyncio.wait([main_run])
        _, pending = await asyncio.wait([gateway_run], timeout=graceful + GATEWAY_BACKSTOP_SECONDS)
        if pending:
            gateway_run.cancel()
            await asyncio.gather(gateway_run, return_exceptions=True)
        for run in server_runs:
            if not run.cancelled() and (exception := run.exception()) is not None:
                raise exception
    finally:
        for server in (main_server, gateway_server):
            server.should_exit = True
        for run in server_runs:
            if not run.done():
                run.cancel()
        await asyncio.gather(*server_runs, return_exceptions=True)
        await gateway.close()


KEY_NO_TERMINAL = "ARCHIE_CREDENTIALS_KEY is not set and there is no terminal to prompt on"
KEY_MISMATCH = "the credentials key does not match this database"


def _stdin_is_terminal() -> bool:
    return sys.stdin.isatty()


def _load_credentials_key() -> None:
    """Load the credentials key into the orchestrator's holder.

    ``ARCHIE_CREDENTIALS_KEY`` is always removed from the environment, so no child process
    inherits it. When the database holds a key check value the key is required: from the
    variable, else a hidden prompt on a terminal. One attempt; a malformed key or one that
    fails the check value stops ``serve``. With no check value there is no key yet, and a
    set variable is ignored with a warning.
    """
    from archie_orchestrator import crypto
    from archie_orchestrator.credential_store import key_state, verify_key
    from archie_orchestrator.store import db_path
    from archie_shared.config import home_dir

    supplied = os.environ.pop(crypto.KEY_ENV, None)
    db = db_path(home_dir())
    if key_state(db) == "none":
        if supplied is not None:
            click.echo(
                f"Warning: ignoring {crypto.KEY_ENV}: no credentials key has been set up yet "
                "(an admin sets one up at /admin/key).",
                err=True,
            )
        crypto.set_key(None)
        return
    if supplied is None:
        if not _stdin_is_terminal():
            raise click.ClickException(KEY_NO_TERMINAL)
        supplied = click.prompt("Credentials key", hide_input=True, err=True)
    try:
        key = crypto.parse_key(supplied)
    except crypto.KeyFormatError:
        raise click.ClickException(KEY_MISMATCH) from None
    if not verify_key(db, key):
        raise click.ClickException(KEY_MISMATCH)
    crypto.set_key(key)


RESET_NO_TERMINAL = "--reset-key needs a terminal to confirm the reset"
RESET_CANCELLED = "the reset was not confirmed; nothing was changed"
RESET_WORD = "RESET"


def _reset_credentials_key() -> None:
    """Delete the credentials key and everything encrypted with it, after confirmation.

    Only on a terminal, and only when the user types ``RESET``; otherwise nothing changes.
    The database is migrated first so the tables exist.
    """
    from archie_orchestrator.credential_store import reset_key
    from archie_orchestrator.store import db_path, migrate
    from archie_shared.config import home_dir

    if not _stdin_is_terminal():
        raise click.ClickException(RESET_NO_TERMINAL)
    click.echo(
        "This deletes every stored credential and OAuth client and every user's "
        "authenticator (users set one up again at their next login), and forgets the "
        "credentials key. It can't be undone.",
        err=True,
    )
    typed = click.prompt(f"Type {RESET_WORD} to continue", default="", show_default=False, err=True)
    if typed.strip() != RESET_WORD:
        raise click.ClickException(RESET_CANCELLED)
    db = db_path(home_dir())
    migrate(db)
    reset_key(db)
    click.echo("The credentials key and the secrets encrypted with it were deleted.", err=True)


@main.command()
@click.option(
    "--reset-key",
    is_flag=True,
    help="Delete the credentials key and every secret encrypted with it (after confirmation).",
)
def serve(reset_key: bool):
    """Start the archie orchestrator and its agent gateway.

    The operator-facing server binds to 127.0.0.1:7600 by default. Agents use the
    adjacent gateway port, 7601, which exposes only health and /api/agent/* routes.
    A non-loopback bind needs an https:// ``public_url`` (a TLS front end), and
    ``public_url`` may not have a path. Once a credentials key has been set up, it must be
    supplied in ``ARCHIE_CREDENTIALS_KEY`` or at the prompt. ``--reset-key`` recovers from a
    lost key by deleting it and every secret encrypted with it, then starts with no key.
    """
    from archie_orchestrator.agent_gateway import gateway_port
    from archie_shared.schemas import get_profile, load_nexus_config

    cfg = load_nexus_config()
    profile = get_profile(cfg.orchestrator)
    host = profile.host
    port = profile.port
    if (error := serve_config_error(host, profile.public_url)) is not None:
        raise click.ClickException(error)
    try:
        agent_port = gateway_port(port)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from None
    if reset_key:
        _reset_credentials_key()
    _load_credentials_key()
    # Check the main socket first so an occupied operator port fails without requiring
    # Docker bridge discovery. Neither server starts until both sockets are available.
    upstream_host = _upstream_host(host)
    _listener_probe(host, port, "orchestrator")
    gateway_host = _agent_gateway_host()
    _listener_probe(gateway_host, agent_port, "agent gateway")

    from archie_orchestrator import configure_logging

    configure_logging()
    click.echo(f"Starting archie orchestrator on {host}:{port}")
    click.echo(
        f"Agent gateway on {gateway_host}:{agent_port} -> {upstream_host}:{port} "
        "(health and /api/agent/*)"
    )
    asyncio.run(
        _serve_servers(
            main_host=host,
            main_port=port,
            gateway_host=gateway_host,
            gateway_port=agent_port,
            upstream_host=upstream_host,
        )
    )


@main.command(name="migrate-sessions")
@click.option(
    "--sessions-dir",
    type=click.Path(path_type=Path, file_okay=False, dir_okay=True),
    default=None,
    help="Directory containing session .jsonl files (default: ~/.nexus/sessions).",
)
@click.option(
    "--db",
    "db",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Archie database whose metrics tables are rebuilt (default: ~/.nexus/archie.db).",
)
@click.option("--force", is_flag=True, help="Overwrite existing .legacy log backups.")
def migrate_sessions(sessions_dir: Path | None, db: Path | None, force: bool):
    """Migrate stopped session logs and rebuild the metrics index.

    Only the metrics tables of the database are rebuilt; session records are kept.
    Stop all sessions and the orchestrator before running this one-shot command.
    """
    from archie_orchestrator.metrics import reset_and_backfill
    from archie_orchestrator.store import db_path
    from archie_shared.config import home_dir
    from archie_shared.session.migrate import migrate_session_logs

    sessions_dir = sessions_dir or home_dir() / "sessions"
    db = db or db_path(home_dir())
    if not sessions_dir.exists():
        raise click.ClickException(f"Session directory not found: {sessions_dir}")

    paths = sorted(sessions_dir.glob("*.jsonl"))
    try:
        stats = migrate_session_logs(paths, force=force)
        reset_and_backfill(db, paths)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise click.ClickException(str(exc)) from None

    click.echo(
        f"Migrated {stats.logs_migrated} session logs; removed "
        f"{stats.shell_records_removed} shell records and "
        f"{stats.model_switch_records_removed} model-switch records; "
        f"rebuilt metrics in {db}"
    )


@main.command(name="ls")
@click.argument("profile", required=False, default=None)
def ls_cmd(profile: str | None):
    """List running agent sessions.

    With no argument, lists sessions across all configured profiles (plus the
    implicit default); a profile this machine isn't logged in to is reported and
    skipped. With a profile name, lists sessions for that profile only.
    """
    from archie_shared.schemas import get_profile, load_nexus_config

    config = load_nexus_config()

    # ARCHIE_HOST env override: query that single address regardless of profiles
    env_host = os.environ.get("ARCHIE_HOST", "")
    if env_host:
        _print_sessions_for_profile(
            login.base_url(_parse_archie_host(env_host)), label="ARCHIE_HOST"
        )
        return

    if profile is not None:
        # Single named profile
        prof = config.orchestrator.profiles.get(profile)
        if prof is None:
            raise click.ClickException(
                f"Unknown profile: '{profile}'.\n"
                "Add it to ~/.nexus/config.yaml under orchestrator.profiles."
            )
        _print_sessions_for_profile(login.base_url(prof), label=profile)
    else:
        # All profiles: explicit ones + implicit default
        all_profiles: dict[str, object] = {"default": get_profile(config.orchestrator)}
        for name, prof in config.orchestrator.profiles.items():
            all_profiles[name] = prof

        multiple = len(all_profiles) > 1
        for label, prof in all_profiles.items():
            url = login.base_url(prof)
            if not multiple:
                _print_sessions_for_profile(url, label=label, show_label=False)
                continue
            try:
                _print_sessions_for_profile(url, label=label)
            except click.ClickException as exc:
                # Not logged in (or an insecure URL): report it and go on (D33).
                click.echo(f"  ✗ {exc.message}")


def _print_sessions_for_profile(url: str, label: str, show_label: bool = True) -> None:
    """Fetch and print sessions for a single orchestrator URL.

    Raises:
        click.ClickException: No login for ``url`` (none stored, or the orchestrator
            answered 401 and the token was deleted), or ``url`` is insecure.
    """
    import msgspec

    if show_label:
        click.echo(f"\n[{label}]")

    headers = login.auth_headers(url)
    try:
        response = httpx.get(f"{url}{API_PREFIX}/sessions", headers=headers, timeout=5.0)
        login.check_unauthorized(response, url)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        click.echo(f"  ✗ Error {exc.response.status_code} from {url}")
        return
    except httpx.HTTPError:
        click.echo(f"  ✗ Unreachable: {url}")
        return

    try:
        sessions = msgspec.json.decode(response.content, type=list[SessionDescriptor])
    except (msgspec.DecodeError, msgspec.ValidationError):
        click.echo(f"  ✗ Unexpected response from {url}")
        return

    if not sessions:
        click.echo("No running sessions.")
        return

    click.echo(f"{'SESSION ID':<40} {'WORKSPACE':<20} {'STATUS':<10} {'NAME'}")
    click.echo(f"{'-' * 40} {'-' * 20} {'-' * 10} {'-' * 20}")
    for s in sessions:
        click.echo(_format_session_row(s))


@main.command()
@click.argument("session_id", required=False)
def shell(session_id: str | None):
    """Open an interactive bash shell in a running session.

    Resolves the session via the orchestrator, then execs directly.
    Supports prefix matching on session ID. If no session specified or match
    is ambiguous, displays a picker.

    Note: shell always uses the default orchestrator profile for session resolution
    and runs docker exec locally. Profile-prefixed session IDs are not supported
    because docker exec requires local container access.
    """
    from archie_shared.schemas import get_profile, load_nexus_config

    config = load_nexus_config()
    profile = get_profile(config.orchestrator)
    url = login.base_url(profile)
    sessions = _fetch_sessions(url)
    target = _resolve_prefix(sessions, session_id)

    exec_cmd = ["docker", "exec", "-it", "-w", "/workspace", target.container_name, "bash"]
    result = subprocess.run(exec_cmd, check=False)
    sys.exit(result.returncode)


def _format_session_row(session: SessionDescriptor, prefix: str = "") -> str:
    """Format one session consistently for lists and selection prompts."""
    name = session.name if session.name_source != "id" else ""
    return (
        f"{prefix}{session.session_id:<40} {session.workspace:<20} {session.status:<10} {name}"
    ).rstrip()


def _pick_session(sessions: list[SessionDescriptor]) -> SessionDescriptor:
    """Display a numbered session table and prompt the user to choose."""
    click.echo()
    click.echo(f"{'#':<4} {'SESSION ID':<40} {'WORKSPACE':<20} {'STATUS':<10} {'NAME'}")
    click.echo(f"{'-' * 4} {'-' * 40} {'-' * 20} {'-' * 10} {'-' * 20}")
    for i, s in enumerate(sessions, 1):
        click.echo(_format_session_row(s, prefix=f"{i:<4} "))
    click.echo()

    while True:
        try:
            choice = click.prompt("Select session", type=int)
            if 1 <= choice <= len(sessions):
                return sessions[choice - 1]
            click.echo(f"  Enter a number between 1 and {len(sessions)}")
        except (ValueError, click.Abort):
            raise SystemExit(1) from None
