"""The agent's local API on its Unix socket (plan 090)."""

import os
import stat
from pathlib import Path

import pytest
from archie_agent import host_config, local_api
from archie_agent.local_api import LocalApiError
from archie_shared.config import home_dir
from starlette.testclient import TestClient

from tests.credential_fakes import seed_credential


async def test_serves_credentials_and_settings_over_the_socket(monkeypatch):
    import asyncio

    (home_dir() / "config.yaml").write_text(
        "plugins:\n  github:\n    settings:\n      work_orgs: [tillo]\n"
    )
    seed_credential("datadog", {"api_key": "a", "app_key": "b"})
    path = local_api.socket_path()
    async with local_api.serve_local() as served:
        assert served == path
        assert os.environ["ARCHIE_AGENT_SOCKET"] == str(path)
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        credential = await asyncio.to_thread(local_api.get_credential, "datadog")
        absent = await asyncio.to_thread(local_api.fetch, "/credentials/notion")
        settings = await asyncio.to_thread(local_api.fetch, "/plugins/github/settings")
        with pytest.raises(LocalApiError, match="HTTP 404 unknown provider 'nosuch'"):
            await asyncio.to_thread(local_api.fetch, "/credentials/nosuch")
        with pytest.raises(LocalApiError, match="HTTP 404 unknown plugin 'nosuch'"):
            await asyncio.to_thread(local_api.fetch, "/plugins/nosuch/settings")
    assert (credential.api_key, credential.app_key) == ("a", "b")
    assert absent == {"value": None}
    assert settings["work_orgs"] == ["tillo"]
    assert not path.exists()


async def test_a_stale_socket_and_an_open_directory_are_fixed_at_start():
    """kr76, kr100: a restart in the same container replaces the old socket and tightens
    a directory something else created 0755."""
    import asyncio

    path = local_api.socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o755)
    path.write_text("")  # left by an earlier server
    async with local_api.serve_local() as served:
        assert stat.S_IMODE(served.parent.stat().st_mode) == 0o700
        assert stat.S_ISSOCK(served.stat().st_mode)
        absent = await asyncio.to_thread(local_api.fetch, "/credentials/notion")
    assert absent == {"value": None}


async def test_reads_go_through_the_cache(monkeypatch):
    import asyncio

    seed_credential("datadog", {"api_key": "first", "app_key": "b"})
    async with local_api.serve_local():
        first = await asyncio.to_thread(local_api.get_credential, "datadog")
        seed_credential("datadog", {"api_key": "second", "app_key": "b"})
        held = await asyncio.to_thread(local_api.get_credential, "datadog")
        await asyncio.to_thread(host_config.current().sync)
        synced = await asyncio.to_thread(local_api.get_credential, "datadog")
    assert (first.api_key, held.api_key, synced.api_key) == ("first", "first", "second")


async def test_orchestrator_failure_is_503(monkeypatch):
    import asyncio

    host = host_config.current()
    monkeypatch.setattr(host, "_source", _Down())
    async with local_api.serve_local():
        with pytest.raises(LocalApiError, match="HTTP 503"):
            await asyncio.to_thread(local_api.fetch, "/credentials/datadog")


class _Down:
    def sync(self, request):
        raise host_config.HostConfigError("orchestrator down")

    def request(self, method, path, body):
        raise host_config.HostConfigError("orchestrator down")


class _Tasks:
    """Answers forwarded requests from a script and records them."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body
        self.requests: list[tuple[str, str, bytes]] = []

    def request(self, method, path, body):
        self.requests.append((method, path, body))
        return self.status, self.body


async def test_post_tasks_is_forwarded_with_its_body_and_answer(monkeypatch):
    import asyncio

    host = host_config.current()
    source = _Tasks(200, b'{"task": {"id": 1, "state": "pending"}}')
    monkeypatch.setattr(host, "_source", source)
    async with local_api.serve_local():
        answer = await asyncio.to_thread(
            local_api.request, "POST", "/tasks", {"op": "get", "id": 1}
        )
    assert answer == {"task": {"id": 1, "state": "pending"}}
    assert source.requests == [("POST", "/api/agent/tasks", b'{"op":"get","id":1}')]


async def test_an_error_answer_is_passed_through_with_its_status(monkeypatch):
    import asyncio

    host = host_config.current()
    monkeypatch.setattr(host, "_source", _Tasks(400, b'{"error": "unknown op \'approve\'"}'))
    async with local_api.serve_local():
        with pytest.raises(LocalApiError, match="HTTP 400: unknown op 'approve'") as caught:
            await asyncio.to_thread(local_api.request, "POST", "/tasks", {"op": "approve"})
    assert caught.value.status == 400


async def test_post_tasks_is_503_when_the_orchestrator_cant_be_reached(monkeypatch):
    import asyncio

    host = host_config.current()
    monkeypatch.setattr(host, "_source", _Down())
    async with local_api.serve_local():
        with pytest.raises(LocalApiError, match="HTTP 503: orchestrator down") as caught:
            await asyncio.to_thread(local_api.request, "POST", "/tasks", {"op": "list"})
    assert caught.value.status == 503


def test_request_without_the_socket_has_no_status():
    with pytest.raises(LocalApiError, match="can't reach the agent") as caught:
        local_api.request("POST", "/tasks", {"op": "list"})
    assert caught.value.status is None


def test_the_agents_tcp_app_has_no_local_routes(monkeypatch):
    from unittest.mock import MagicMock, patch

    from archie_agent import app as app_module

    monkeypatch.setenv("ARCHIE_SESSION_ID", "test-session")
    with (
        patch.object(app_module, "create_llm_client", return_value=MagicMock()),
        TestClient(app_module.app) as agent,
    ):
        assert agent.get("/credentials/github").status_code == 404
        assert agent.get("/plugins/github/settings").status_code == 404
        assert agent.post("/tasks", json={"op": "list"}).status_code in {404, 405}
        # The lifespan served the socket for subprocesses meanwhile.
        assert Path(os.environ["ARCHIE_AGENT_SOCKET"]).is_socket()
