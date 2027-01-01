"""The agent's host config: environment, HTTP source, cache and startup (plan 090)."""

import asyncio
import logging
import os
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import httpx
import msgspec
import pytest
from archie_agent import host_config
from archie_agent.host_config import HostConfig, HostConfigError, HttpSource
from archie_orchestrator.app import app as orchestrator_app
from archie_shared.agent_sync import SyncItem, SyncResponse, token_hash, version_of
from archie_shared.config import ConfigError, home_dir
from archie_shared.credentials.models import OAuthCredential
from archie_shared.credentials.runtime import runtime_environment
from archie_shared.plugins.config import PluginConfig
from archie_shared.schemas import NexusConfig
from starlette.testclient import TestClient

from tests.credential_fakes import seed_credential
from tests.session_fakes import record, serve

TOKEN = "agent-token-for-tests"
LIVE = "proj-01khostcfg01"
MODEL = "bedrock-claude-sonnet-4-6"


def _container_env(monkeypatch, **values):
    monkeypatch.setenv("ARCHIE_AGENT_CONTAINER", "1")
    for name, value in values.items():
        monkeypatch.setenv(name, value)


class ScriptedSource:
    """Replies in order; an exception in the script is raised instead."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def sync(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _config_reply(config: NexusConfig) -> SyncResponse:
    value = msgspec.to_builtins(config)
    return SyncResponse(config=SyncItem(version=version_of(value), value=value))


# ---------------------------------------------------------------------------
# source_from_env
# ---------------------------------------------------------------------------


def test_source_from_env_pops_the_token(monkeypatch, real_source_from_env):
    _container_env(
        monkeypatch,
        ARCHIE_ORCHESTRATOR_URL="http://host.docker.internal:7600",
        ARCHIE_AGENT_TOKEN=TOKEN,
    )
    source = real_source_from_env()
    assert isinstance(source, HttpSource)
    assert "ARCHIE_AGENT_TOKEN" not in os.environ
    from archie_agent.exec.tools._runtime_env import subprocess_env

    assert "ARCHIE_AGENT_TOKEN" not in subprocess_env()[0]


@pytest.mark.parametrize(
    ("env", "missing"),
    [
        ({}, "ARCHIE_AGENT_CONTAINER"),
        ({"ARCHIE_AGENT_CONTAINER": "1", "ARCHIE_AGENT_TOKEN": TOKEN}, "ARCHIE_ORCHESTRATOR_URL"),
        (
            {"ARCHIE_AGENT_CONTAINER": "1", "ARCHIE_ORCHESTRATOR_URL": "http://h:1"},
            "ARCHIE_AGENT_TOKEN",
        ),
    ],
    ids=["no-flag", "no-url", "no-token"],
)
def test_source_from_env_names_what_is_missing(monkeypatch, real_source_from_env, env, missing):
    for name in ("ARCHIE_AGENT_CONTAINER", "ARCHIE_ORCHESTRATOR_URL", "ARCHIE_AGENT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(HostConfigError, match=missing):
        real_source_from_env()
    assert "ARCHIE_AGENT_TOKEN" not in os.environ


# ---------------------------------------------------------------------------
# HttpSource against the orchestrator's route
# ---------------------------------------------------------------------------


def _http_source(token: str = TOKEN) -> HttpSource:
    return HttpSource("http://testserver", token, client=TestClient(orchestrator_app))


def _live_token(tracker, token: str = TOKEN) -> None:
    tracker.store.insert(record(LIVE), agent_token_hash=token_hash(token))
    tracker._records[LIVE] = record(LIVE)


def test_http_source_starts_from_the_orchestrators_config():
    (home_dir() / "config.yaml").write_text(f"global:\n  model: {MODEL}\n")
    with serve(orchestrator_app) as tracker:
        _live_token(tracker)
        host = HostConfig(_http_source())
        host.start()
        assert host.config().global_.model == MODEL
        generation = host.generation
        host.sync()  # nothing changed
    assert host.generation == generation


def test_http_source_with_a_rejected_token_raises():
    with serve(orchestrator_app) as tracker:
        _live_token(tracker)
        with pytest.raises(HostConfigError, match="HTTP 401"):
            HostConfig(_http_source("wrong")).start()


def test_http_source_unreachable_raises():
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    with pytest.raises(HostConfigError, match="can't reach the orchestrator"):
        HttpSource("http://host.docker.internal:7600", TOKEN, client=client).sync(
            host_config.SyncRequest()
        )


def test_http_source_unreadable_reply_raises():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="[")))
    with pytest.raises(HostConfigError, match="can't be read"):
        HttpSource("http://o", TOKEN, client=client).sync(host_config.SyncRequest())


def test_http_source_forwards_a_task_call_with_the_sessions_token(monkeypatch, per_test_dirs):
    import tempfile
    from pathlib import Path

    from archie_orchestrator.store import db_path
    from archie_orchestrator.tasks import TaskService

    user_home = Path(tempfile.mkdtemp(prefix="user-", dir=per_test_dirs))
    (user_home / "dev" / "proj").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(user_home))
    with serve(orchestrator_app) as tracker:
        _live_token(tracker)
        orchestrator_app.state.task_service = TaskService(db_path(home_dir()), tracker)
        try:
            body = b'{"op": "create", "title": "t", "prompt": "p"}'
            host = HostConfig(_http_source())
            status, reply = host.request("POST", "/api/agent/tasks", body)
            refused, _ = HostConfig(_http_source("wrong")).request("POST", "/api/agent/tasks", body)
        finally:
            del orchestrator_app.state.task_service
    assert status == 200
    task = msgspec.json.decode(reply)["task"]
    assert (task["state"], task["created_from"], task["workspace"]) == ("pending", LIVE, "proj")
    assert refused == 401


def test_http_source_request_unreachable_raises():
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    with pytest.raises(HostConfigError, match="can't reach the orchestrator"):
        HttpSource("http://o", TOKEN, client=client).request("POST", "/api/agent/tasks", b"{}")


def test_http_source_request_sends_the_token_and_returns_any_status():
    seen = []

    def answer(request):
        seen.append((request.method, str(request.url), request.headers["authorization"]))
        return httpx.Response(409, content=b'{"error": "x"}')

    client = httpx.Client(transport=httpx.MockTransport(answer))
    status, body = HttpSource("http://o/", TOKEN, client=client).request("POST", "/p", b"{}")
    assert (status, body) == (409, b'{"error": "x"}')
    assert seen == [("POST", "http://o/p", f"Bearer {TOKEN}")]


# ---------------------------------------------------------------------------
# HostConfig
# ---------------------------------------------------------------------------


def test_start_with_an_invalid_host_config_raises_config_error():
    source = ScriptedSource(SyncResponse(config_error="Invalid YAML in config.yaml"))
    with pytest.raises(ConfigError, match="Invalid YAML"):
        HostConfig(source).start()


def test_config_error_keeps_the_config_until_a_good_sync_clears_it(caplog):
    good = NexusConfig()
    held = _config_reply(good).config.version
    source = ScriptedSource(
        _config_reply(good),
        SyncResponse(config_error="bad edit"),
        SyncResponse(config_error="bad edit"),
        SyncResponse(),  # restored to the held version: no item, no error
    )
    host = HostConfig(source)
    host.start()
    with caplog.at_level(logging.WARNING, logger="archie_agent.host_config"):
        host.sync()
        host.sync()
    assert host.config() == good
    assert host.config_error == "bad edit"
    assert caplog.text.count("bad edit") == 1  # warned once per error
    host.sync()
    assert host.config_error is None
    assert [r.config for r in source.requests] == [None, held, held, held]


def test_generation_moves_only_when_the_config_changes():
    first, second = NexusConfig(), msgspec.convert({"global": {"model": MODEL}}, NexusConfig)
    host = HostConfig(ScriptedSource(_config_reply(first), SyncResponse(), _config_reply(second)))
    host.start()
    start = host.generation
    host.sync()
    assert host.generation == start
    host.sync()
    assert host.generation == start + 1
    assert host.config().global_.model == MODEL


def test_failed_sync_raises_and_keeps_what_is_held():
    host = HostConfig(ScriptedSource(_config_reply(NexusConfig()), HostConfigError("down")))
    host.start()
    with pytest.raises(HostConfigError, match="down"):
        host.sync()
    assert host.config() == NexusConfig()


def test_current_builds_once_from_the_source_factory(monkeypatch):
    built = []

    def factory():
        built.append(1)
        return ScriptedSource(_config_reply(NexusConfig()))

    monkeypatch.setattr(host_config, "source_from_env", factory)
    assert host_config.current() is host_config.current()
    assert built == [1]


# ---------------------------------------------------------------------------
# Credentials (pull-through)
# ---------------------------------------------------------------------------


class CountingSource:
    """Answers from fixed config and store values; counts requests per credential."""

    def __init__(self, store=None, *, fail_after=None):
        self.store = dict(store or {})
        self.requests = []
        self.fail_after = fail_after

    def sync(self, request):
        from archie_orchestrator.agent_api import answer_sync

        if self.fail_after is not None and len(self.requests) >= self.fail_after:
            raise HostConfigError("orchestrator down")
        self.requests.append(request)
        return answer_sync(request, load_config=NexusConfig, lookup=self.store.get)

    def asked_for(self, name):
        return [r for r in self.requests if name in r.credentials]


def _started(source, **kwargs) -> HostConfig:
    host = HostConfig(source, **kwargs)
    host.start()
    return host


def test_repeated_reads_make_one_request_including_for_absent_credentials():
    source = CountingSource({"github": {"personal_token": "p"}})
    host = _started(source)
    assert host.get_credential("github").personal_token == "p"
    assert host.get_credential("github").personal_token == "p"
    assert host.get_credential("notion") is None
    assert host.get_credential("notion") is None
    assert len(source.requests) == 3  # start, github miss, notion miss
    assert source.requests[1].credentials == {"github": None}


def test_a_sync_sends_held_versions_and_applies_changes():
    source = CountingSource({"github": {"personal_token": "old"}})
    host = _started(source)
    host.get_credential("github")
    generation = host.generation
    source.store["github"] = {"personal_token": "new"}
    host.sync()
    assert source.requests[-1].credentials == {"github": version_of({"personal_token": "old"})}
    assert host.get_credential("github").personal_token == "new"
    assert host.generation == generation + 1


def test_a_miss_the_orchestrator_cant_answer_raises():
    host = _started(CountingSource())
    with pytest.raises(HostConfigError, match="'nosuch' credential"):
        host.get_credential("nosuch", OAuthCredential)
    with pytest.raises(KeyError, match="Unknown service"):
        host.get_credential("nosuch")


def test_an_error_for_a_held_credential_keeps_it(caplog):
    source = CountingSource({"github": {"personal_token": "kept"}})
    host = _started(source)
    host.get_credential("github")
    source.store = {"github": "not a mapping"}  # a mid-edit credentials.yaml
    with caplog.at_level(logging.WARNING, logger="archie_agent.host_config"):
        host.sync()
    assert host.get_credential("github").personal_token == "kept"
    assert "Keeping the held github credential" in caplog.text


def test_an_entry_that_doesnt_fit_its_type_raises_value_error():
    host = _started(CountingSource({"github": {"bogus_field": "x"}}))
    with pytest.raises(ValueError, match="Validation error for 'github'"):
        host.get_credential("github")


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


def _oauth(expires_at: datetime) -> dict:
    return {"access_token": "a", "refresh_token": "r", "expires_at": expires_at.isoformat()}


def test_a_read_near_expiry_syncs_first():
    clock = Clock()
    source = CountingSource({"notion": _oauth(clock.now + timedelta(seconds=100))})
    host = _started(source, now=clock)
    host.get_credential("notion")  # miss
    source.store["notion"] = _oauth(clock.now + timedelta(hours=1))
    assert len(source.asked_for("notion")) == 1

    held = host.credential_entry("notion")  # 100 s before expiry: syncs first
    assert len(source.asked_for("notion")) == 2
    assert held["expires_at"] == (clock.now + timedelta(hours=1)).isoformat()


def test_early_syncs_are_spaced_and_failures_return_the_held_value(caplog):
    clock = Clock()
    expiring = _oauth(clock.now + timedelta(seconds=100))
    source = CountingSource({"notion": expiring})
    host = _started(source, now=clock)
    host.get_credential("notion")
    host.get_credential("notion")  # early sync, refresh not done on the host yet
    clock.now += timedelta(seconds=10)
    host.get_credential("notion")  # within 30 s of the last early sync: no request
    assert len(source.asked_for("notion")) == 2

    source.fail_after = len(source.requests)
    clock.now += timedelta(seconds=30)
    with caplog.at_level(logging.WARNING, logger="archie_agent.host_config"):
        assert host.credential_entry("notion") == expiring
    assert "Early sync for the notion credential failed" in caplog.text


def test_a_credential_far_from_expiry_or_without_one_never_syncs_early():
    clock = Clock()
    source = CountingSource(
        {"notion": _oauth(clock.now + timedelta(hours=1)), "github": {"personal_token": "p"}}
    )
    host = _started(source, now=clock)
    for _ in range(3):
        host.get_credential("notion")
        host.get_credential("github")
    assert len(source.requests) == 3  # start and the two misses


def test_a_credential_just_outside_the_window_does_not_sync_early():
    """kr92: 240 s before expiry is outside the 180 s window; 179 s is inside."""
    clock = Clock()
    source = CountingSource({"notion": _oauth(clock.now + timedelta(seconds=240))})
    host = _started(source, now=clock)
    host.get_credential("notion")  # miss
    host.get_credential("notion")
    assert len(source.asked_for("notion")) == 1
    clock.now += timedelta(seconds=61)
    host.get_credential("notion")
    assert len(source.asked_for("notion")) == 2


def test_the_orchestrators_error_for_a_new_credential_is_reported():
    """kr93: an error for a credential that isn't held yet reaches the caller as given."""
    source = ScriptedSource(
        _config_reply(NexusConfig()),
        SyncResponse(credential_errors={"notion": "the stored entry is not a mapping"}),
    )
    host = _started(source)
    with pytest.raises(HostConfigError) as exc:
        host.credential_entry("notion")
    assert str(exc.value) == (
        "the orchestrator can't send the 'notion' credential: the stored entry is not a mapping"
    )


def test_refresh_syncs_the_named_credential(monkeypatch):
    source = CountingSource({"bedrock": {"aws_access_key_id": "A", "aws_secret_access_key": "S"}})
    host_config.install(_started(source))
    host_config.refresh("bedrock")
    assert source.requests[-1].credentials == {"bedrock": None}
    source.fail_after = len(source.requests)
    host_config.refresh("bedrock")  # a failure is logged, not raised


def test_runtime_environment_reads_through_the_lookup():
    seed_credential("scalr", {"token": "from-the-store"})
    source = CountingSource({"scalr": {"token": "from-the-orchestrator"}})
    host = _started(source)
    config = NexusConfig(
        plugins={"scalr": PluginConfig(enabled=True, settings={"hostname": "h", "account": "a"})}
    )
    env = runtime_environment(config, lookup=host.get_credential)
    assert env["SCALR_TOKEN"] == "from-the-orchestrator"


def test_bedrock_builds_from_and_refreshes_through_the_host_config():
    from archie_agent.llm.bedrock import BedrockClient

    source = CountingSource({"bedrock": {"aws_access_key_id": "A1", "aws_secret_access_key": "S"}})
    host_config.install(_started(source))
    with patch("archie_agent.llm.bedrock.boto3.client") as client:
        bedrock = BedrockClient("model", "eu-west-1")
        assert client.call_args.kwargs["aws_access_key_id"] == "A1"
        source.store["bedrock"] = {"aws_access_key_id": "A2", "aws_secret_access_key": "S"}
        assert bedrock._try_refresh_credentials()
        assert client.call_args.kwargs["aws_access_key_id"] == "A2"


def test_llm_and_kiro_credentials_come_from_the_host_config(monkeypatch):
    from archie_agent.kiro.harness import resolve_api_key
    from archie_agent.llm import openai_api

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    source = CountingSource({"openai": {"api_key": "sk-host"}, "kiro": {"api_key": "k-host"}})
    host_config.install(_started(source))
    assert openai_api._api_key() == "sk-host"
    assert resolve_api_key() == "k-host"


# ---------------------------------------------------------------------------
# Periodic sync
# ---------------------------------------------------------------------------


async def _run_loop(host, until) -> None:
    """Run the sync loop every 10 ms until ``until()`` holds (5 s bound), then stop it."""
    syncing = asyncio.create_task(host_config.sync_loop(host, interval=0.01))
    try:
        deadline = time.monotonic() + 5
        while not until():
            assert time.monotonic() < deadline, "the sync loop never got there"
            await asyncio.sleep(0.01)
    finally:
        syncing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await syncing


async def test_sync_loop_brings_host_edits_in():
    source = CountingSource({"github": {"personal_token": "old"}})
    host = _started(source)
    host.get_credential("github")
    source.store["github"] = {"personal_token": "new"}
    await _run_loop(
        host,
        until=lambda: (
            len(source.requests) > 2 and host.get_credential("github").personal_token == "new"
        ),
    )


async def test_sync_loop_keeps_values_and_runs_on_after_failures(caplog):
    source = CountingSource({"github": {"personal_token": "kept"}})
    host = _started(source)
    host.get_credential("github")
    source.fail_after = len(source.requests)
    with caplog.at_level(logging.WARNING, logger="archie_agent.host_config"):
        await _run_loop(host, until=lambda: caplog.text.count("Periodic sync failed") >= 2)
    assert host.get_credential("github").personal_token == "kept"
    assert caplog.text.count("Periodic sync failed") >= 2


async def test_sync_loop_survives_an_unexpected_error(caplog):
    source = ScriptedSource(
        _config_reply(NexusConfig()), RuntimeError("boom"), *([SyncResponse()] * 50)
    )
    host = _started(source)
    after_start = len(source.requests)
    with caplog.at_level(logging.ERROR, logger="archie_agent.host_config"):
        # The first loop request raises; one more request shows the loop carried on.
        await _run_loop(host, until=lambda: len(source.requests) >= after_start + 2)
    assert "Periodic sync failed unexpectedly" in caplog.text
    assert host.config() == NexusConfig()


def test_the_agent_syncs_while_it_runs(monkeypatch):
    from archie_agent import app as app_module

    (home_dir() / "config.yaml").write_text(f'global:\n  model: "{MODEL}"\n')
    monkeypatch.setenv("ARCHIE_SESSION_ID", "test-session")
    monkeypatch.setattr(host_config, "SYNC_INTERVAL", 0.02)
    with (
        patch.object(app_module, "create_llm_client", return_value=MagicMock()),
        TestClient(app_module.app),
    ):
        (home_dir() / "config.yaml").write_text(
            f'global:\n  model: "{MODEL}"\nplugins:\n  jira: {{enabled: false}}\n'
        )
        deadline = time.monotonic() + 3
        while host_config.current().config().plugins.get("jira") is None:
            assert time.monotonic() < deadline, "the agent never synced"
            time.sleep(0.02)
        assert host_config.current().config().plugins["jira"].enabled is False


# ---------------------------------------------------------------------------
# Syncing on request: the orchestrator's nudge (#123)
# ---------------------------------------------------------------------------


async def _wait_for(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        await asyncio.sleep(0.005)


async def _started_loop(host, **kwargs) -> asyncio.Task:
    syncing = asyncio.create_task(host_config.sync_loop(host, **kwargs))
    await _wait_for(lambda: host_config._wake is not None)
    return syncing


async def _stop(syncing: asyncio.Task) -> None:
    syncing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await syncing


async def test_request_sync_without_a_loop_returns_false():
    assert host_config.request_sync() is False
    source = CountingSource()
    syncing = await _started_loop(_started(source), interval=300)
    assert host_config.request_sync() is True
    await _stop(syncing)
    assert host_config.request_sync() is False


async def test_requests_coalesce_into_one_sync():
    source = CountingSource()
    host = _started(source)
    syncing = await _started_loop(host, interval=300, spacing=0)
    before = len(source.requests)
    try:
        for _ in range(5):
            host_config.request_sync()
        await _wait_for(lambda: len(source.requests) > before)
        await asyncio.sleep(0.1)
        assert len(source.requests) == before + 1
    finally:
        await _stop(syncing)


async def test_requested_syncs_are_spaced():
    source = CountingSource()
    host = _started(source)
    syncing = await _started_loop(host, interval=300, spacing=0.3)
    before = len(source.requests)
    try:
        host_config.request_sync()  # no sync for 0.3 s before it: at once
        await _wait_for(lambda: len(source.requests) == before + 1, seconds=0.25)
        first = time.monotonic()
        host_config.request_sync()
        await _wait_for(lambda: len(source.requests) == before + 2)
        assert time.monotonic() - first >= 0.25
    finally:
        await _stop(syncing)


async def test_a_request_during_a_sync_causes_another_sync():
    """The request is cleared before the sync starts, so one made mid-sync isn't lost."""
    import threading

    entered = threading.Event()
    release = threading.Event()

    class Blocking(CountingSource):
        blocking = False

        def sync(self, request):
            if self.blocking:
                self.blocking = False
                entered.set()
                release.wait(5)
            return super().sync(request)

    source = Blocking()
    host = _started(source)
    syncing = await _started_loop(host, interval=300, spacing=0)
    before = len(source.requests)
    try:
        source.blocking = True
        host_config.request_sync()
        await _wait_for(entered.is_set)
        host_config.request_sync()  # while the first sync is still running
        release.set()
        await _wait_for(lambda: len(source.requests) >= before + 2)
    finally:
        release.set()
        await _stop(syncing)


def test_post_sync_makes_the_running_agent_sync_now(monkeypatch):
    """The agent's ``POST /sync`` route brings a host edit in long before its 300 s poll."""
    from archie_agent import app as app_module

    (home_dir() / "config.yaml").write_text(f'global:\n  model: "{MODEL}"\n')
    monkeypatch.setenv("ARCHIE_SESSION_ID", "test-session")
    with (
        patch.object(app_module, "create_llm_client", return_value=MagicMock()),
        TestClient(app_module.app) as agent,
    ):
        (home_dir() / "config.yaml").write_text(
            f'global:\n  model: "{MODEL}"\nplugins:\n  jira: {{enabled: false}}\n'
        )
        reply = agent.post("/sync")
        assert reply.status_code == 202
        assert reply.json() == {"status": "accepted"}
        deadline = time.monotonic() + 5
        while host_config.current().config().plugins.get("jira") is None:
            assert time.monotonic() < deadline, "the agent never synced"
            time.sleep(0.02)


# ---------------------------------------------------------------------------
# Agent startup
# ---------------------------------------------------------------------------


async def test_lifespan_exits_when_the_orchestrator_cant_be_asked(monkeypatch, caplog):
    from archie_agent import app as app_module

    monkeypatch.setenv("ARCHIE_SESSION_ID", "test-session")
    monkeypatch.setattr(
        host_config, "source_from_env", lambda: ScriptedSource(HostConfigError("no route"))
    )
    with (
        caplog.at_level(logging.ERROR, logger="archie_agent.app"),
        pytest.raises(SystemExit) as exc,
    ):
        async with app_module.lifespan(app_module.app):
            pass
    assert exc.value.code == 1
    assert "Cannot get the config from the orchestrator: no route" in caplog.text


async def test_kiro_lifespan_records_why_it_has_no_config(monkeypatch):
    from archie_agent import app as app_module

    monkeypatch.setenv("ARCHIE_BACKEND", "kiro")
    monkeypatch.setenv("ARCHIE_SESSION_ID", "kirotest-02")
    (home_dir() / "config.yaml").write_text("plugins: [unclosed\n")
    with pytest.raises(SystemExit) as exc:
        async with app_module.lifespan(app_module.app):
            pass
    assert exc.value.code == 1
    reason = (home_dir() / "logs" / "kiro" / "kirotest-02.startup-error").read_text()
    assert "Cannot get the config from the orchestrator" in reason
    assert "Invalid YAML" in reason


async def test_kiro_lifespan_records_a_local_api_failure(monkeypatch):
    from contextlib import asynccontextmanager

    from archie_agent import app as app_module

    @asynccontextmanager
    async def broken():
        raise OSError("AF_UNIX path too long")
        yield

    monkeypatch.setenv("ARCHIE_BACKEND", "kiro")
    monkeypatch.setenv("ARCHIE_SESSION_ID", "kirotest-03")
    monkeypatch.setattr(app_module.local_api, "serve_local", broken)
    with pytest.raises(SystemExit) as exc:
        async with app_module.lifespan(app_module.app):
            pass
    assert exc.value.code == 1
    reason = (home_dir() / "logs" / "kiro" / "kirotest-03.startup-error").read_text()
    assert "Cannot start the agent's local API: AF_UNIX path too long" in reason


def test_agent_runs_with_the_config_the_orchestrator_serves(monkeypatch):
    from archie_agent import app as app_module

    (home_dir() / "config.yaml").write_text(f'global:\n  model: "{MODEL}"\n  region: "eu-west-1"\n')
    monkeypatch.setenv("ARCHIE_SESSION_ID", "test-session")
    with serve(orchestrator_app) as tracker:
        _live_token(tracker)
        monkeypatch.setattr(host_config, "source_from_env", _http_source)
        with (
            patch.object(app_module, "create_llm_client", return_value=MagicMock()),
            TestClient(app_module.app) as agent,
        ):
            status = agent.get("/status").json()
    assert status["model"] == MODEL
