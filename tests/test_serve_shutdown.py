"""Ctrl+C handling of ``archie serve``'s two servers (plan 115).

Each test runs ``tests/serve_shutdown_app.py`` in a child process, holds a server-sent
events stream open on the main listener, sends SIGINT and watches the ports and the exit.
"""

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
START_TIMEOUT = 30.0
READ_TIMEOUT = 5.0

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _accepts(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _until(condition: Callable[[], bool], timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout}s waiting for {what}")
        time.sleep(0.02)


def _read_to_eof(sock: socket.socket) -> bytes:
    received = b""
    while chunk := sock.recv(4096):
        received += chunk
    return received


class Child:
    """The child process and its two ports."""

    def __init__(self, home: Path, graceful: float) -> None:
        self.main_port = _free_port()
        self.gateway_port = _free_port()
        self.output = home / "child.log"
        env = {**os.environ, "ARCHIE_HOME_DIR": str(home)}
        with self.output.open("wb") as out:
            self.proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "tests.serve_shutdown_app",
                    str(self.main_port),
                    str(self.gateway_port),
                    str(graceful),
                ],
                cwd=ROOT,
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
            )

    def log(self) -> str:
        return self.output.read_text(errors="replace")

    def wait_started(self) -> None:
        def listening() -> bool:
            if self.proc.poll() is not None:
                raise AssertionError(f"child exited early:\n{self.log()}")
            return _accepts(self.main_port) and _accepts(self.gateway_port)

        _until(listening, START_TIMEOUT, "both listeners")

    def open_stream(self, query: str = "") -> socket.socket:
        """Open ``/stream`` and read until its first message."""
        sock = socket.create_connection(("127.0.0.1", self.main_port), timeout=READ_TIMEOUT)
        target = f"/stream?{query}" if query else "/stream"
        sock.sendall(f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        received = b""
        while b"event: hello" not in received:
            chunk = sock.recv(4096)
            assert chunk, f"stream closed before its first message: {received!r}"
            received += chunk
        return sock

    def interrupt(self) -> None:
        self.proc.send_signal(signal.SIGINT)

    def wait_exit(self, timeout: float) -> float:
        """Seconds until the child exits; fails if it is still running after ``timeout``."""
        start = time.monotonic()
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError(
                f"child still running {timeout}s after SIGINT:\n{self.log()}"
            ) from None
        return time.monotonic() - start


@pytest.fixture
def child_factory(tmp_path) -> Iterator[Callable[[float], Child]]:
    children: list[Child] = []

    def make(graceful: float) -> Child:
        child = Child(tmp_path, graceful)
        children.append(child)
        child.wait_started()
        return child

    yield make
    for child in children:
        if child.proc.poll() is None:
            child.proc.kill()
            child.proc.wait()


def test_one_sigint_ends_streams_that_watch_for_shutdown(child_factory):
    # With a 30 s bound, a quick exit means the stream ended as shutdown started.
    child = child_factory(30.0)
    stream = child.open_stream("honour=1")
    try:
        child.interrupt()
        child.wait_exit(timeout=3.0)
        rest = _read_to_eof(stream)
    finally:
        stream.close()
    assert child.proc.returncode == 130, child.log()
    # The chunked body ended cleanly: no error, no further event.
    assert rest.endswith(b"0\r\n\r\n"), rest
    assert b"event:" not in rest


def test_one_sigint_stops_within_the_graceful_bound(child_factory):
    # The stream never ends, so only the 1 s graceful bound can end the drain.
    child = child_factory(1.0)
    stream = child.open_stream()
    try:
        child.interrupt()
        child.wait_exit(timeout=6.0)
    finally:
        stream.close()
    assert child.proc.returncode == 130, child.log()


def test_the_gateway_stops_listening_on_the_first_sigint(child_factory):
    # With a 30 s bound the main server is still draining the open stream.
    child = child_factory(30.0)
    stream = child.open_stream()
    try:
        child.interrupt()
        _until(lambda: not _accepts(child.gateway_port), 2.0, "the gateway to stop")
        assert child.proc.poll() is None, child.log()
    finally:
        stream.close()


def test_a_second_sigint_forces_exit(child_factory):
    # With a 30 s bound only the forced exit can end the drain in time.
    child = child_factory(30.0)
    stream = child.open_stream()
    try:
        child.interrupt()
        _until(lambda: not _accepts(child.main_port), 2.0, "the main server to stop listening")
        child.interrupt()
        child.wait_exit(timeout=3.0)
    finally:
        stream.close()
    assert child.proc.returncode == 130, child.log()
