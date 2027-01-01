"""Docker subprocess helpers for the orchestrator.

Discovers running archie sessions by parsing `docker ps` output and
querying port mappings via `docker port`. Also provides helpers for
starting, stopping, and health-checking containers.
"""

import ipaddress
import json
import logging
import os
import re
import subprocess
import time
import urllib.error
import urllib.request

import msgspec
from archie_shared.session import CONTAINER_PREFIX, parse_container_name

CONTAINER_PORT = "8080"
# Container-side username. Fixed at image build time (Dockerfile ARG USERNAME),
# independent of the host user running the orchestrator.
CONTAINER_USER = "archie"
CONTAINER_HOME = f"/home/{CONTAINER_USER}"
CONTAINER_NEXUS_HOME = f"{CONTAINER_HOME}/.nexus"
CONTAINER_AGENTS_HOME = f"{CONTAINER_HOME}/.agents"
CONTAINER_AGENT_DIR = "/opt/archie/agent"
CONTAINER_SHARED_DIR = "/opt/archie/shared"
CONTAINER_PERSONA_DIR = "/opt/archie/persona"
CONTAINER_PLUGINS_DIR = "/opt/archie/plugins"
CONTAINER_GH_WRAPPER = "/usr/local/bin/gh"
CONTAINER_WORKSPACE_DIR = "/workspace"
IMAGE_TAG = "archie:latest"

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class DockerError(Exception):
    """Raised when a Docker CLI command fails."""

    def __init__(self, command: str | list, stderr: str, returncode: int) -> None:
        self.command = command if isinstance(command, str) else " ".join(str(c) for c in command)
        self.stderr = stderr
        self.returncode = returncode
        super().__init__(f"Docker command failed ({self.command}): {stderr.strip()}")


class RunningContainer(msgspec.Struct, frozen=True):
    """A running archie container as seen by ``docker ps`` (orchestrator-internal).

    Attributes:
        session_id: The session identifier parsed from the container name.
        container_name: Docker container name (archie-{session_id}).
        port: Published host port, or None if not yet mapped.
        docker_status: Raw Status string from docker ps (for logs).
    """

    session_id: str
    container_name: str
    port: int | None = None
    docker_status: str = ""


# ---------------------------------------------------------------------------
# Low-level subprocess helpers
# ---------------------------------------------------------------------------


INSPECT_TIMEOUT_S = 10.0
"""Seconds :func:`container_running` waits for ``docker inspect``."""
_NO_SUCH_OBJECT = ("no such object", "no such container")


def container_running(name: str) -> bool:
    """Return whether the named container is currently running.

    False when it exists but isn't running, or when Docker reports no such container
    (a ``--rm`` container is removed once it exits).

    Raises:
        DockerError: If ``docker inspect`` fails for another reason (the daemon is down,
            for example) or doesn't answer within :data:`INSPECT_TIMEOUT_S`, so the
            caller can't tell whether the container runs.
        OSError: If the docker CLI cannot be executed.
    """
    cmd = ["docker", "inspect", "-f", "{{.State.Running}}", name]
    log.debug("docker %s", " ".join(cmd[1:]))
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=INSPECT_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        raise DockerError(
            command=cmd[:2], stderr=f"timed out after {INSPECT_TIMEOUT_S:.0f} s", returncode=-1
        ) from None
    if result.returncode == 0:
        return result.stdout.strip() == "true"
    stderr = result.stderr or ""
    if any(marker in stderr.lower() for marker in _NO_SUCH_OBJECT):
        return False
    raise DockerError(command=cmd[:2], stderr=stderr, returncode=result.returncode)


def _status_ok(port: str) -> bool:
    """Return True if the agent /status endpoint at the given port returns 200."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/status")
        with urllib.request.urlopen(req, timeout=1):
            return True
    except (urllib.error.URLError, OSError):
        return False


def check_image(tag: str = IMAGE_TAG) -> bool:
    """Return True if the Docker image exists locally."""
    result = subprocess.run(
        ["docker", "image", "inspect", tag],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def docker_bridge_gateway() -> str:
    """Return the IPv4 gateway address of Docker's default bridge network.

    Raises:
        DockerError: If Docker cannot inspect the bridge or returns a non-IP gateway.
    """
    cmd = [
        "docker",
        "network",
        "inspect",
        "bridge",
        "--format",
        "{{(index .IPAM.Config 0).Gateway}}",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=10.0)
    except subprocess.TimeoutExpired:
        raise DockerError(
            command=cmd, stderr="bridge inspection timed out after 10 seconds", returncode=-1
        ) from None
    except OSError as exc:
        raise DockerError(command=cmd, stderr=str(exc), returncode=-1) from None
    gateway = result.stdout.strip()
    if result.returncode != 0:
        raise DockerError(
            command=cmd,
            stderr=result.stderr or "bridge inspection failed",
            returncode=result.returncode,
        )
    try:
        address = ipaddress.ip_address(gateway)
    except ValueError:
        raise DockerError(
            command=cmd,
            stderr=f"Docker returned an invalid bridge gateway: {gateway!r}",
            returncode=1,
        ) from None
    if address.version != 4:
        raise DockerError(
            command=cmd, stderr=f"Docker bridge gateway is not IPv4: {gateway!r}", returncode=1
        )
    return gateway


def run_container(cmd: list[str], env: dict[str, str] | None = None) -> None:
    """Execute a `docker run` command.

    Args:
        cmd: Full docker run command list (starting with "docker").
        env: Variables added to the docker CLI's environment, for ``-e NAME`` flags that
            take their value from it (the agent token). The rest of ``os.environ`` is kept:
            the CLI needs ``PATH``, ``HOME`` and ``DOCKER_HOST``.

    Raises:
        DockerError: If docker run returns a non-zero exit code.
    """
    # Log only the docker subcommand — never the full argv, which contains
    # -e/-v pairs that may include secrets (credentials, tokens).
    log.debug("docker run (%d args)", len(cmd))
    full_env = {**os.environ, **env} if env else None
    result = subprocess.run(cmd, capture_output=True, text=True, check=False, env=full_env)
    if result.returncode != 0:
        raise DockerError(
            command=cmd[:3],
            stderr=result.stderr,
            returncode=result.returncode,
        )


def stop_container(name: str) -> None:
    """Stop a running container by name.

    Args:
        name: Docker container name.

    Raises:
        DockerError: If docker stop returns a non-zero exit code.
    """
    log.debug("docker stop %s", name)
    result = subprocess.run(
        ["docker", "stop", name],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise DockerError(
            command=["docker", "stop", name],
            stderr=result.stderr,
            returncode=result.returncode,
        )


def wait_for_ready(
    name: str,
    docker_run_cmd: list[str],
    timeout: float = 30.0,
) -> str:
    """Wait for a container's agent to be ready. Returns the host port string.

    Polls container liveness, port publication, and agent /status endpoint.

    Args:
        name: Container name to wait on.
        docker_run_cmd: The original docker run command. Not echoed in errors: a re-run
            without a live session's agent token can't start (plan 090).
        timeout: Maximum seconds to wait before raising.

    Raises:
        DockerError: If the container crashes, ``docker inspect`` fails (liveness can't
            be checked, so startup is abandoned) or the timeout is exceeded.
    """
    deadline = time.monotonic() + timeout
    port: str | None = None

    while time.monotonic() < deadline:
        if not container_running(name):
            raise DockerError(
                command=["docker", "inspect", name],
                stderr=(
                    f"Container '{name}' exited during startup (removed by --rm).\n"
                    "Re-running its docker command by hand can't reproduce the start: the "
                    "agent needs the token of a live session (plan 090). Start a new session "
                    "and check the orchestrator log."
                ),
                returncode=1,
            )
        if port is None:
            port = _query_port(name)
        if port and _status_ok(port):
            return port
        time.sleep(0.5)

    raise DockerError(
        command=["docker", "inspect", name],
        stderr=f"Container '{name}' did not become ready within {timeout:.0f}s.\nCheck logs: docker logs {name}",
        returncode=1,
    )


def _query_port(name: str) -> str | None:
    """Query the mapped host port for a container. Returns port string or None."""
    log.debug("docker port %s %s", name, CONTAINER_PORT)
    result = subprocess.run(
        ["docker", "port", name, CONTAINER_PORT],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    # Output is like "127.0.0.1:32771" — extract the port from the first line
    line = result.stdout.strip().splitlines()[0]
    return line.rsplit(":", 1)[-1]


def list_sessions() -> list[RunningContainer]:
    """List running archie containers.

    Identifies archie-nexus containers by name pattern via parse_container_name.

    Raises:
        DockerError: If ``docker ps`` exits non-zero (an empty list means none run).
        OSError: If the docker CLI cannot be executed.
    """
    cmd = ["docker", "ps", "--filter", f"name={CONTAINER_PREFIX}", "--format", "{{json .}}"]
    log.debug("docker ps --filter name=%s", CONTAINER_PREFIX)
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise DockerError(command=cmd[:2], stderr=result.stderr or "", returncode=result.returncode)
    if not result.stdout.strip():
        return []

    sessions = []
    for line in result.stdout.strip().splitlines():
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        name = data.get("Names", "")
        session_id = parse_container_name(name)
        if session_id is None:
            continue
        port_str = _query_port(name)
        sessions.append(
            RunningContainer(
                session_id=session_id,
                container_name=name,
                port=int(port_str) if port_str else None,
                docker_status=data.get("Status", ""),
            )
        )
    return sessions


# ---------------------------------------------------------------------------
# Memory (the task scheduler's start check)
# ---------------------------------------------------------------------------

MEMORY_TIMEOUT_S = 20.0
_UNITS = {
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}
_SIZE_RE = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*([a-zA-Z]+)\s*$")


class MemoryView(msgspec.Struct, frozen=True):
    """Docker's memory, in bytes.

    Attributes:
        total: The daemon's memory (``docker info`` ``MemTotal``); on Docker Desktop that is
            the VM's, not the host's.
        used: What every running container uses now (``docker stats``).
        largest_session: The most any running archie session uses now; 0 when none runs.
    """

    total: int
    used: int
    largest_session: int

    @property
    def free(self) -> int:
        """``total`` less ``used``, never below 0."""
        return max(self.total - self.used, 0)


def parse_size(text: str) -> int:
    """Bytes from a ``docker stats`` size such as ``1.5GiB`` or ``312kB``.

    Raises:
        ValueError: Not a size.
    """
    match = _SIZE_RE.match(text)
    if match is None or match.group(2).lower() not in _UNITS:
        raise ValueError(f"not a size: {text!r}")
    return int(float(match.group(1)) * _UNITS[match.group(2).lower()])


def _docker_output(cmd: list[str]) -> str:
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=MEMORY_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        raise DockerError(cmd[:2], f"timed out after {MEMORY_TIMEOUT_S:.0f} s", -1) from None
    if result.returncode != 0:
        raise DockerError(cmd[:2], result.stderr or "", result.returncode)
    return result.stdout


def memory_view() -> MemoryView:
    """Docker's total memory and what running containers use now.

    Raises:
        DockerError: A docker command failed or its output can't be read.
        OSError: The docker CLI can't be executed.
    """
    total_text = _docker_output(["docker", "info", "--format", "{{.MemTotal}}"]).strip()
    try:
        total = int(total_text)
    except ValueError:
        raise DockerError(
            ["docker", "info"], f"MemTotal isn't a number: {total_text!r}", 1
        ) from None
    stats = _docker_output(
        ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}"]
    )
    used = largest = 0
    for line in stats.splitlines():
        name, _, usage = line.partition("\t")
        if not usage or usage.strip().startswith("--"):
            continue  # Docker prints "--" while a container's stats aren't available
        try:
            current = parse_size(usage.split("/", 1)[0])
        except ValueError:
            raise DockerError(["docker", "stats"], f"unreadable usage {usage!r}", 1) from None
        used += current
        if parse_container_name(name.strip()) is not None:
            largest = max(largest, current)
    return MemoryView(total=total, used=used, largest_session=largest)
