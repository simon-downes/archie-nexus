"""Repo-root pytest setup: install ``archie_plugins`` and isolate the Nexus home."""

import http.server
import json
import os
import shutil
import socketserver
import tempfile
import threading
from pathlib import Path

# Provider keys that product code falls back to when no stored credential exists.
STRIPPED_ENV = ("KIRO_API_KEY", "OPENAI_API_KEY")


def _strip_session_env() -> None:
    """Remove the Archie session's variables before anything reads them (plan 103).

    An Archie session container exports ``ARCHIE_*`` variables for the live agent. Leaks
    of these broke the suite twice: ``ARCHIE_PLUGINS_DIR``/``ARCHIE_PERSONA_DIR`` (October
    2026, now pinned below) and ``ARCHIE_BACKEND=kiro`` (December 2026). Every ``ARCHIE_*``
    name goes, plus :data:`STRIPPED_ENV`; tests that need one set it with ``monkeypatch``.
    This runs at import, before the ``archie_*`` imports, and edits ``os.environ`` so the
    subprocesses tests start don't see them either.
    """
    for name in list(os.environ):
        if name.startswith("ARCHIE_") or name in STRIPPED_ENV:
            del os.environ[name]


_strip_session_env()

import pytest  # noqa: E402 — after _strip_session_env, so imports see a clean environment
from archie_agent import host_config  # noqa: E402
from archie_agent.exec.plugin_loader import install_package  # noqa: E402
from archie_shared.agent_sync import TOKEN_ENV  # noqa: E402
from archie_shared.config import AGENT_CONTAINER_ENV  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent
REPO_PLUGINS_DIR = REPO_ROOT / "plugins"

# Pin plugin and persona lookups to this checkout. An Archie session container exports
# both variables pointing at the live agent's mounts; without this, runner and server
# subprocesses load plugins from there and clash with the package installed below.
# Set in os.environ (not monkeypatch) so subprocesses spawned by tests inherit it.
os.environ["ARCHIE_PLUGINS_DIR"] = str(REPO_PLUGINS_DIR)
os.environ["ARCHIE_PERSONA_DIR"] = str(REPO_ROOT / "persona")

# Make ``archie_plugins.<id>`` importable for plugin tests (D2, D16).
install_package(REPO_PLUGINS_DIR)


def pytest_collect_directory(path, parent):
    """Collect ``plugins/<id>/`` as a plain directory, not a ``Package``.

    A plugin's ``__init__.py`` makes pytest treat its dir as a package and import
    ``__init__.py`` as top-level ``<id>`` (plugins/ itself has no ``__init__.py``),
    bypassing ``archie_plugins.<id>`` and breaking the SDK's module-name check.
    """
    if path.parent == REPO_PLUGINS_DIR and (path / "__init__.py").is_file():
        return pytest.Dir.from_parent(parent, path=path)
    return None


@pytest.fixture(scope="session")
def per_test_dirs(tmp_path_factory) -> Path:
    """One base directory for the fresh directories that autouse fixtures make per test.

    ``tmp_path_factory.mktemp`` scans the whole base temp directory on every call, so
    calling it from autouse fixtures cost seconds per thousand tests (plan 103). Make them
    with ``tempfile.mkdtemp(dir=per_test_dirs)`` instead; they stay under pytest's base
    temp directory and its retention rules.
    """
    return tmp_path_factory.mktemp("per-test")


@pytest.fixture(autouse=True)
def _isolated_nexus_home(per_test_dirs, monkeypatch):
    """Point ARCHIE_HOME_DIR at a fresh temp dir so tests never read ~/.nexus (D20)."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", tempfile.mkdtemp(prefix="home-", dir=per_test_dirs))


class FileSource:
    """A ``host_config`` source answered from the test's ``ARCHIE_HOME_DIR``.

    It runs the orchestrator's own :func:`~archie_orchestrator.agent_api.answer_sync` over
    ``config.yaml`` and the stored credentials in the temp home's ``archie.db``, with the
    test key (``tests/credential_fakes.py``), so agent tests that write ``config.yaml`` or
    seed credentials keep working while versions and replies follow the real rules.
    Requests are recorded in :attr:`requests`.
    """

    def __init__(self) -> None:
        self.requests: list = []

    def sync(self, request):
        from archie_orchestrator.agent_api import answer_sync
        from archie_shared.schemas import load_nexus_config

        from tests.credential_fakes import credential_store

        self.requests.append(request)
        store = credential_store()
        return answer_sync(
            request,
            load_config=load_nexus_config,
            lookup=store.get,
        )

    def request(self, method, path, body):
        """No orchestrator routes here; tests of task calls install their own source."""
        raise host_config.HostConfigError(f"no orchestrator for {method} {path} in tests")


_REAL_SOURCE_FROM_ENV = host_config.source_from_env


@pytest.fixture(autouse=True)
def _host_config_from_files(monkeypatch):
    """Give agent code a file-backed host config and a clean container environment.

    Clears the container flag and the agent token (a session container exports the flag;
    tests that need it set it themselves), patches ``source_from_env`` with
    :class:`FileSource`, and forgets the installed ``HostConfig`` before and after.
    """
    monkeypatch.delenv(AGENT_CONTAINER_ENV, raising=False)
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    monkeypatch.setattr(host_config, "source_from_env", FileSource)
    host_config.reset()
    yield
    host_config.reset()


@pytest.fixture
def real_source_from_env():
    """The unpatched ``host_config.source_from_env``."""
    return _REAL_SOURCE_FROM_ENV


@pytest.fixture(autouse=True)
def _agent_socket_path(monkeypatch):
    """Pin ``ARCHIE_AGENT_SOCKET`` to a fresh short path (plan 090 D9).

    A session container exports the live agent's socket; tests must never reach it.
    Unix socket paths are limited to about 100 bytes, hence ``/tmp``, not ``tmp_path``.
    """
    directory = tempfile.mkdtemp(prefix="archie-sock-", dir="/tmp")
    monkeypatch.setenv("ARCHIE_AGENT_SOCKET", f"{directory}/agent.sock")
    yield
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def fake_agent_socket():
    """Serve canned agent socket routes at ``ARCHIE_AGENT_SOCKET``; yields the route map.

    Set ``routes["/credentials/github"] = (200, {"value": {...}})``; unknown paths get
    404. For the scripts that read the agent's socket (``gh``, ``credential-process``).
    """
    path = os.environ["ARCHIE_AGENT_SOCKET"]
    routes: dict[str, tuple[int, object]] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — http.server's handler name
            status, body = routes.get(self.path, (404, {"error": "not found"}))
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def address_string(self):
            return "agent-socket"

        def log_message(self, format, *args):  # noqa: A002 — http.server's signature
            pass

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    server = Server(path, Handler)
    # A short poll interval: shutdown() waits up to one interval (0.5 s by default).
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield routes
    finally:
        server.shutdown()
        server.server_close()
        Path(path).unlink(missing_ok=True)
