"""The orchestrator nudges running agents to sync after a config or credential change (#123)."""

import asyncio
import logging
import sqlite3
import time

import httpx
import pytest
from archie_agent import host_config
from archie_agent.app import app as agent_app
from archie_orchestrator import config_store
from archie_orchestrator.agent_api import answer_sync
from archie_orchestrator.agent_notify import (
    AgentNotifier,
    agent_notify_loop,
    change_fingerprint,
    live_endpoints,
)
from archie_orchestrator.app import app as orchestrator_app
from archie_orchestrator.app import lifespan
from archie_orchestrator.proxy import AgentEndpoint
from archie_orchestrator.store import db_path, migrate
from archie_shared.config import ConfigError, home_dir
from archie_shared.schemas import NexusConfig

from tests.credential_fakes import credential_store
from tests.session_fakes import FakeRuntime, make_tracker, record, use_runtime

AWS_OLD = {"aws_access_key_id": "AKIAOLD", "aws_secret_access_key": "old"}
AWS_NEW = {"aws_access_key_id": "AKIANEW", "aws_secret_access_key": "new"}


class StoreSource:
    """An agent sync source answered by the orchestrator's ``answer_sync`` over the real store."""

    def __init__(self, store):
        self.store = store
        self.requests = []

    def sync(self, request):
        self.requests.append(request)
        return answer_sync(request, load_config=NexusConfig, lookup=self.store.get)


class Recorder:
    """An ``httpx.MockTransport`` handler that records requests and answers per port."""

    def __init__(self, answers=None):
        self.requests: list[httpx.Request] = []
        self.answers = answers or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.get(request.url.port, 202)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={})

    @property
    def ports(self) -> list[int]:
        return sorted(request.url.port for request in self.requests)


class Fingerprint:
    """A fingerprint the test sets, or an exception to raise."""

    def __init__(self, value=0):
        self.value = value

    def __call__(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


def _notifier(endpoints, fingerprint, handler, **kwargs) -> AgentNotifier:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AgentNotifier(lambda: endpoints, fingerprint, client, **kwargs)


def _endpoints(*ports: int) -> list[AgentEndpoint]:
    return [AgentEndpoint(session_id=f"s-{port}", port=port) for port in ports]


async def test_the_first_check_is_the_baseline_and_nudges_nobody():
    recorder = Recorder()
    notifier = _notifier(_endpoints(9001), Fingerprint(), recorder)
    assert await notifier.check() == 0
    assert await notifier.check() == 0
    assert recorder.requests == []


async def test_a_change_nudges_every_agent_once_with_an_empty_post():
    recorder = Recorder()
    fingerprint = Fingerprint()
    notifier = _notifier(_endpoints(9001, 9002), fingerprint, recorder)
    await notifier.check()
    fingerprint.value = 1
    assert await notifier.check() == 2
    assert await notifier.check() == 0  # unchanged since
    assert recorder.ports == [9001, 9002]
    for request in recorder.requests:
        assert request.method == "POST"
        assert request.url.host == "127.0.0.1"
        assert request.url.path == "/sync"
        assert request.content == b""


async def test_no_live_sessions_sends_nothing():
    recorder = Recorder()
    fingerprint = Fingerprint()
    notifier = _notifier([], fingerprint, recorder)
    await notifier.check()
    fingerprint.value = 1
    assert await notifier.check() == 0
    assert recorder.requests == []


async def test_failed_agents_dont_stop_the_others_or_raise(caplog):
    """Unreachable, timing out, refusing and pre-#123 agents (404) are skipped quietly."""
    recorder = Recorder(
        {
            9001: httpx.ConnectError("refused"),
            9002: httpx.ReadTimeout("slow"),
            9003: 404,
            9004: 503,
        }
    )
    fingerprint = Fingerprint()
    notifier = _notifier(_endpoints(9001, 9002, 9003, 9004, 9005), fingerprint, recorder)
    await notifier.check()
    fingerprint.value = 1
    with caplog.at_level(logging.WARNING, logger="archie_orchestrator.agent_notify"):
        assert await notifier.check() == 1
    assert recorder.ports == [9001, 9002, 9003, 9004, 9005]
    assert caplog.records == []


async def test_a_slow_agent_is_cut_off_at_the_timeout():
    """A real hanging agent: the nudge gives up at the timeout and the healthy one is nudged."""
    release = asyncio.Event()

    async def hang(reader, writer):
        await release.wait()
        writer.close()

    server = await asyncio.start_server(hang, "127.0.0.1", 0)
    slow_port = server.sockets[0].getsockname()[1]
    recorder = Recorder()
    fingerprint = Fingerprint()

    class Split(httpx.AsyncBaseTransport):
        def __init__(self):
            self.real = httpx.AsyncHTTPTransport()
            self.mock = httpx.MockTransport(recorder)

        async def handle_async_request(self, request):
            if request.url.port == slow_port:
                return await self.real.handle_async_request(request)
            return await self.mock.handle_async_request(request)

    client = httpx.AsyncClient(transport=Split())
    endpoints = _endpoints(slow_port, 9005)
    notifier = AgentNotifier(lambda: endpoints, fingerprint, client, timeout=0.2)
    try:
        await notifier.check()
        fingerprint.value = 1
        started = time.monotonic()
        assert await notifier.check() == 1
        assert time.monotonic() - started < 2
        assert recorder.ports == [9005]
    finally:
        release.set()
        server.close()
        await server.wait_closed()
        await client.aclose()


@pytest.mark.parametrize(
    "error", [ConfigError("bad db"), sqlite3.OperationalError("database is locked")]
)
async def test_an_unreadable_fingerprint_warns_once_and_keeps_the_last_one(caplog, error):
    recorder = Recorder()
    fingerprint = Fingerprint()
    notifier = _notifier(_endpoints(9001), fingerprint, recorder)
    await notifier.check()
    fingerprint.value = error
    with caplog.at_level(logging.WARNING, logger="archie_orchestrator.agent_notify"):
        for _ in range(3):
            assert await notifier.check() == 0
    assert len(caplog.records) == 1
    assert str(error) in caplog.text
    fingerprint.value = 0  # readable again and unchanged: no nudge
    assert await notifier.check() == 0
    fingerprint.value = 1
    assert await notifier.check() == 1


async def test_a_failed_first_read_leaves_the_baseline_to_the_first_good_one():
    recorder = Recorder()
    fingerprint = Fingerprint(ConfigError("not yet"))
    notifier = _notifier(_endpoints(9001), fingerprint, recorder)
    assert await notifier.check() == 0
    fingerprint.value = 5
    assert await notifier.check() == 0  # the baseline
    assert recorder.requests == []


async def test_the_loop_outlives_an_unexpected_error(caplog):
    calls = []

    class Flaky:
        async def check(self):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return 0

    with caplog.at_level(logging.ERROR, logger="archie_orchestrator.agent_notify"):
        looping = asyncio.create_task(agent_notify_loop(Flaky(), interval=0.01))
        deadline = time.monotonic() + 5
        while len(calls) < 3:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.01)
        looping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await looping
    assert "Checking for config and credential changes failed" in caplog.text


def test_live_endpoints_skips_sessions_without_a_port():
    tracker = make_tracker({"ws-a": 9001, "ws-b": None, "ws-c": 9003})
    assert live_endpoints(tracker) == [
        AgentEndpoint(session_id="ws-a", port=9001),
        AgentEndpoint(session_id="ws-c", port=9003),
    ]


# ---------------------------------------------------------------------------
# The fingerprint over the real store
# ---------------------------------------------------------------------------


def test_every_credential_write_changes_the_fingerprint():
    store = credential_store()
    seen = [change_fingerprint(store)]
    store.put("aws", AWS_OLD)
    seen.append(change_fingerprint(store))
    store.put("aws", AWS_OLD)  # the same fields again still count: the row was written
    seen.append(change_fingerprint(store))
    store.merge("aws", lambda current: {**(current or {}), "region": "eu-west-1"})
    seen.append(change_fingerprint(store))
    store.delete("aws")
    seen.append(change_fingerprint(store))
    # Each write differs from the one before (the last equals the first: both are empty).
    assert all(before != after for before, after in zip(seen, seen[1:], strict=False))
    assert change_fingerprint(store) == seen[-1]


def _saved(document: str, value: dict) -> None:
    db = db_path(home_dir())
    stored = config_store.read_document(db, document)
    config_store.save_document(
        db, document, value, revision=stored.revision, user_id=None, username=None
    )


async def test_config_saves_and_plugin_toggles_nudge_running_agents():
    migrate(db_path(home_dir()))
    store = credential_store()
    recorder = Recorder()
    notifier = _notifier(_endpoints(9001), lambda: change_fingerprint(store), recorder)
    await notifier.check()  # the baseline
    _saved(config_store.CORE, {"global": {"scratch_workspace": "scratch"}})
    assert await notifier.check() == 1
    config_store.set_plugin_enabled(db_path(home_dir()), "jira", False, user_id=None, username=None)
    assert await notifier.check() == 1
    config_store.set_plugin_enabled(db_path(home_dir()), "jira", True, user_id=None, username=None)
    assert await notifier.check() == 1
    assert await notifier.check() == 0  # nothing changed since
    assert recorder.ports == [9001, 9001, 9001]


async def test_an_edit_to_the_config_file_nudges_running_agents():
    store = credential_store()
    recorder = Recorder()
    notifier = _notifier(_endpoints(9001), lambda: change_fingerprint(store), recorder)
    await notifier.check()
    (home_dir() / "config.yaml").write_text("global:\n  model: other\n")
    assert await notifier.check() == 1


# ---------------------------------------------------------------------------
# End to end: a stored credential reaches a running agent
# ---------------------------------------------------------------------------


async def _until(condition, notifier: AgentNotifier, seconds: float = 10.0) -> float:
    """Run the notifier's checks until ``condition()`` holds; return the seconds it took."""
    started = time.monotonic()
    while not condition():
        assert time.monotonic() - started < seconds, "the agent never got the change"
        await notifier.check()
        await asyncio.sleep(0.02)
    return time.monotonic() - started


async def test_a_stored_credential_and_its_removal_reach_a_running_agent_within_seconds():
    store = credential_store()
    store.put("aws", AWS_OLD)
    source = StoreSource(store)
    host = host_config.HostConfig(source)
    host.start()
    host_config.install(host)
    assert host.credential_entry("aws") == AWS_OLD  # held before the change
    # The agent's own poll is 300 s, so only the nudge can bring the change in time.
    syncing = asyncio.create_task(host_config.sync_loop(host, interval=300, spacing=0))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=agent_app))
    notifier = AgentNotifier(lambda: _endpoints(8080), lambda: change_fingerprint(store), client)
    try:
        await notifier.check()  # the baseline
        requests_before = len(source.requests)
        store.put("aws", AWS_NEW)
        took = await _until(lambda: host.credential_entry("aws") == AWS_NEW, notifier)
        assert took < 10
        assert len(source.requests) > requests_before
        store.delete("aws")
        await _until(lambda: host.credential_entry("aws") is None, notifier)
    finally:
        syncing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await syncing
        await client.aclose()


async def test_the_agent_route_without_a_sync_loop_is_503():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent_app), base_url="http://agent"
    ) as client:
        reply = await client.post("/sync")
    assert reply.status_code == 503
    assert reply.json() == {"error": "no sync loop"}


async def test_the_orchestrator_nudges_a_tracked_session_after_a_login(monkeypatch):
    """The lifespan runs the loop against the app's own store and tracker."""
    from archie_orchestrator import agent_notify

    monkeypatch.setattr(agent_notify, "NOTIFY_INTERVAL", 0.2)
    nudges: list[bytes] = []

    async def agent(reader, writer):
        nudges.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(agent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with use_runtime(orchestrator_app, FakeRuntime()):
            async with lifespan(orchestrator_app):
                tracker = orchestrator_app.state.tracker
                tracker._records["ws-nudged"] = record("ws-nudged")
                tracker._ports["ws-nudged"] = port
                await asyncio.sleep(0.5)  # past the first check, the baseline
                assert nudges == []
                started = time.monotonic()
                credential_store().put("aws", AWS_NEW)
                while not nudges:
                    assert time.monotonic() - started < 10, "the session was never nudged"
                    await asyncio.sleep(0.05)
        assert nudges[0].startswith(b"POST /sync HTTP/1.1")
    finally:
        server.close()
        await server.wait_closed()
