"""The CLI and TUI log in and send the token (plan 100 M5: D11, D29-D33).

The module is marked ``real_auth``, so ``archie_cli.login`` keeps its real
``auth_headers``, ``ensure_login`` and ``check_unauthorized``. ``XDG_CONFIG_HOME`` points
at a fresh directory for every test (``tests/conftest.py``), so the token store is the
test's own. Sync HTTP goes through an ``httpx.MockTransport``; ``HttpOrchestrator`` gets
one by patching ``httpx.AsyncClient``.
"""

from __future__ import annotations

import functools
import json
import os
import stat
from pathlib import Path
from unittest.mock import AsyncMock

import click
import httpx
import msgspec
import pytest
from archie_cli import cli, login
from archie_cli.cli import main
from archie_cli.tui.client import HttpOrchestrator, NotLoggedInError, ProfileInfo
from archie_shared.schemas import OrchestratorProfile
from click.testing import CliRunner

from tests.tui_fakes import FakeOrchestrator, make_app, make_record, settle

pytestmark = pytest.mark.real_auth

BASE = "http://127.0.0.1:7600"
GPU = "http://127.0.0.2:7601"
FUTURE = "2999-01-01T00:00:00+00:00"
TOKEN = "tok-secret-value"


# --- Helpers ----------------------------------------------------------------------------


def _tokens_file() -> Path:
    return Path(os.environ["XDG_CONFIG_HOME"]) / "archie" / "tokens.json"


def _sync_http(monkeypatch, handler) -> list[httpx.Request]:
    """Route ``httpx.get/post/put/delete`` through ``handler``; returns the requests seen."""
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    for method in ("get", "post", "put", "delete"):
        monkeypatch.setattr(httpx, method, functools.partial(client.request, method.upper()))
    return seen


def _no_http(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected request {request.method} {request.url}")


def _async_http(monkeypatch, handler) -> list[httpx.Request]:
    import archie_cli.tui.client as client_module

    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        client_module.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(record), **kwargs),
    )
    return seen


def _grant(interval: int | None = 5) -> dict:
    """A device grant; ``interval=None`` leaves the field out."""
    grant = {
        "device_code": "dev-code",
        "user_code": "BCDF-GHJK",
        "verification_uri": f"{BASE}/device",
        "verification_uri_complete": f"{BASE}/device?code=BCDF-GHJK",
        "expires_in": 600,
    }
    if interval is not None:
        grant["interval"] = interval
    return grant


def _device_server(polls: list[httpx.Response], *, interval: int | None = 5):
    """A handler for the device endpoints: the grant, then ``polls`` in order."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/device/code":
            return httpx.Response(200, json=_grant(interval))
        if request.url.path == "/api/device/token":
            return polls.pop(0)
        raise AssertionError(f"unexpected {request.url}")

    return handler


def _error(name: str) -> httpx.Response:
    return httpx.Response(400, json={"error": name})


def _issued() -> httpx.Response:
    return httpx.Response(
        200, json={"access_token": TOKEN, "token_type": "Bearer", "expires_at": FUTURE}
    )


def _sessions(*session_ids: str) -> httpx.Response:
    return httpx.Response(200, content=msgspec.json.encode([make_record(s) for s in session_ids]))


def _two_profiles(monkeypatch, tmp_path) -> None:
    (tmp_path / "config.yaml").write_text(
        "orchestrator:\n  profiles:\n    gpu-box:\n      host: 127.0.0.2\n      port: 7601\n"
    )
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))


@pytest.fixture(autouse=True)
def _no_browser(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(login.webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.delenv("ARCHIE_HOST", raising=False)
    return opened


# --- Base URL ---------------------------------------------------------------------------


def test_base_url_prefers_public_url_and_brackets_ipv6():
    assert login.base_url(OrchestratorProfile()) == BASE
    assert login.base_url(OrchestratorProfile(host="::1", port=7700)) == "http://[::1]:7700"
    profile = OrchestratorProfile(host="0.0.0.0", public_url="https://archie.example/")
    assert login.base_url(profile) == "https://archie.example"


# --- Device login -------------------------------------------------------------------------


def test_device_login_polls_until_approved_and_stores_the_token(monkeypatch, _no_browser):
    polls = [_error("authorization_pending"), _error("slow_down"), _error("authorization_pending")]
    seen = _sync_http(monkeypatch, _device_server([*polls, _issued()]))
    sleeps: list[float] = []
    lines: list[str] = []

    token = login.device_login(BASE, "archie on box", sleep=sleeps.append, echo=lines.append)

    assert token == TOKEN
    assert sleeps == [5, 5, 10, 10]  # slow_down adds 5 s to every later poll
    assert json.loads(seen[0].content) == {"label": "archie on box"}
    assert all(json.loads(r.content) == {"device_code": "dev-code"} for r in seen[1:])
    assert all("origin" not in r.headers for r in seen)
    assert _no_browser == [f"{BASE}/device?code=BCDF-GHJK"]
    output = "\n".join(lines)
    assert "BCDF-GHJK" in output and f"{BASE}/device" in output
    assert TOKEN not in output

    path = _tokens_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert json.loads(path.read_text()) == {BASE: {"token": TOKEN, "expires_at": FUTURE}}
    assert login.load_token(BASE) == TOKEN
    assert [p.name for p in path.parent.iterdir()] == ["tokens.json"]  # no temp file left


def test_device_login_polls_at_once_when_the_interval_is_zero(monkeypatch, _no_browser):
    _sync_http(
        monkeypatch, _device_server([_error("authorization_pending"), _issued()], interval=0)
    )
    sleeps: list[float] = []

    login.device_login(BASE, "x", sleep=sleeps.append, echo=lambda s: None)

    assert sleeps == [0, 0]


def test_device_login_waits_five_seconds_when_the_grant_has_no_interval(monkeypatch, _no_browser):
    """RFC 8628 section 3.2: without ``interval`` the client waits 5 s between polls."""
    _sync_http(monkeypatch, _device_server([_issued()], interval=None))
    sleeps: list[float] = []

    login.device_login(BASE, "x", sleep=sleeps.append, echo=lambda s: None)

    assert sleeps == [5]


@pytest.mark.parametrize(
    ("value", "expected"), [("", 5.0), ("soon", 5.0), ([1], 5.0), (-3, 0.0), ("2", 2.0)]
)
def test_an_unreadable_or_negative_interval_is_safe(value, expected):
    assert login._poll_interval(value) == expected


def test_device_login_ignores_a_browser_that_fails(monkeypatch):
    def broken(url):
        raise RuntimeError("no display")

    monkeypatch.setattr(login.webbrowser, "open", broken)
    _sync_http(monkeypatch, _device_server([_issued()]))
    assert login.device_login(BASE, "x", sleep=lambda s: None, echo=lambda s: None) == TOKEN


def test_archie_login_uses_the_host_label(monkeypatch):
    monkeypatch.setattr(login.socket, "gethostname", lambda: "laptop")
    seen = _sync_http(monkeypatch, _device_server([_issued()], interval=0))

    result = CliRunner().invoke(main, ["login"])

    assert result.exit_code == 0, result.output
    assert json.loads(seen[0].content) == {"label": "archie on laptop"}
    assert f"Logged in to {BASE}." in result.output
    assert TOKEN not in result.output
    assert login.load_token(BASE) == TOKEN


@pytest.mark.parametrize(
    ("error", "message"),
    [("access_denied", "denied"), ("expired_token", "expired"), ("invalid_grant", "archie login")],
)
def test_archie_login_fails_on_a_terminal_error(monkeypatch, error, message):
    _sync_http(
        monkeypatch, _device_server([_error("authorization_pending"), _error(error)], interval=0)
    )

    result = CliRunner().invoke(main, ["login"])

    assert result.exit_code == 1
    assert message in result.output
    assert not _tokens_file().exists()


def test_archie_login_refuses_an_insecure_profile_before_contacting_it(monkeypatch, tmp_path):
    (tmp_path / "config.yaml").write_text(
        "orchestrator:\n  profiles:\n    remote:\n      host: 10.0.0.2\n"
    )
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    _sync_http(monkeypatch, _no_http)

    result = CliRunner().invoke(main, ["login", "remote"])

    assert result.exit_code == 1
    assert "public_url" in result.output


# --- Logout -------------------------------------------------------------------------------


def test_logout_sends_the_bearer_and_deletes_the_token(monkeypatch):
    login.save_token(BASE, TOKEN, FUTURE)
    seen = _sync_http(monkeypatch, lambda request: httpx.Response(204))

    result = CliRunner().invoke(main, ["logout"])

    assert result.exit_code == 0, result.output
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/api/logout")]
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert login.load_token(BASE) is None


def test_logout_deletes_the_token_when_the_server_call_fails(monkeypatch):
    login.save_token(BASE, TOKEN, FUTURE)
    login.save_token(GPU, "other", FUTURE)

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    _sync_http(monkeypatch, refuse)

    result = CliRunner().invoke(main, ["logout"])

    assert result.exit_code == 0, result.output
    assert login.load_token(BASE) is None
    assert login.load_token(GPU) == "other"


# --- Token store --------------------------------------------------------------------------


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"http://127.0.0.1:7600": "x"}'])
def test_a_corrupt_token_file_has_no_tokens(content):
    path = _tokens_file()
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert login.load_token(BASE) is None
    login.save_token(BASE, TOKEN, FUTURE)  # replaced, not merged with garbage
    assert login.load_token(BASE) == TOKEN


def test_an_unreadable_token_file_has_no_tokens():
    login.save_token(BASE, TOKEN, FUTURE)
    path = _tokens_file()
    path.chmod(0)
    try:
        if os.access(path, os.R_OK):
            pytest.skip("running with privileges that ignore file modes")
        assert login.load_token(BASE) is None
    finally:
        path.chmod(0o600)


def test_an_expired_token_is_no_token():
    login.save_token(BASE, TOKEN, "2000-01-01T00:00:00+00:00")
    assert login.load_token(BASE) is None
    login.save_token(BASE, TOKEN, "garbage")
    assert login.load_token(BASE) is None
    login.save_token(BASE, TOKEN, FUTURE)
    assert login.load_token(BASE) == TOKEN


# --- auth_headers -------------------------------------------------------------------------


def test_an_expiry_without_an_offset_is_utc():
    login.save_token(BASE, TOKEN, "2999-01-01T00:00:00")
    assert login.load_token(BASE) == TOKEN
    login.save_token(BASE, TOKEN, "2000-01-01T00:00:00")
    assert login.load_token(BASE) is None


def test_saving_a_token_makes_an_existing_directory_private():
    directory = _tokens_file().parent
    directory.mkdir(parents=True)
    directory.chmod(0o755)
    login.save_token(BASE, TOKEN, FUTURE)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(_tokens_file().stat().st_mode) == 0o600


def test_auth_headers_refuses_plain_http_to_a_remote_host():
    login.save_token("http://10.0.0.2:7600", TOKEN, FUTURE)
    with pytest.raises(click.ClickException, match="public_url"):
        login.auth_headers("http://10.0.0.2:7600")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:7600",
        "http://localhost:7600",
        "http://[::1]:7600",
        "https://archie.example",
    ],
)
def test_auth_headers_sends_the_token_to_loopback_and_https(url):
    login.save_token(url, TOKEN, FUTURE)
    assert login.auth_headers(url) == {"Authorization": f"Bearer {TOKEN}"}


def test_auth_headers_without_a_token_says_run_archie_login():
    with pytest.raises(click.ClickException) as raised:
        login.auth_headers(BASE)
    assert raised.value.message == f"Not logged in to {BASE}: run `archie login`"


# --- The token reaches the server -----------------------------------------------------------


def test_archie_ls_sends_the_bearer(monkeypatch):
    login.save_token(BASE, TOKEN, FUTURE)
    seen = _sync_http(monkeypatch, lambda request: _sessions("ws-01abc"))

    result = CliRunner().invoke(main, ["ls"])

    assert result.exit_code == 0, result.output
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert "ws-01abc" in result.output


def test_archie_auth_status_sends_the_bearer(monkeypatch):
    login.save_token(BASE, TOKEN, FUTURE)
    seen = _sync_http(monkeypatch, lambda request: httpx.Response(200, json=[]))

    result = CliRunner().invoke(main, ["auth", "status"])

    assert result.exit_code == 0, result.output
    assert str(seen[0].url) == f"{BASE}/api/auth/status"
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"


async def test_http_orchestrator_sends_the_headers_on_requests_and_the_feed(monkeypatch):
    headers = {"Authorization": f"Bearer {TOKEN}"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/workspaces":
            return httpx.Response(200, json=[{"name": "alpha", "live_sessions": 0}])
        if request.url.path == "/api/sessions/feed":
            return httpx.Response(200, text="", headers={"content-type": "text/event-stream"})
        return httpx.Response(200, content=msgspec.json.encode(make_record("ws-a")))

    seen = _async_http(monkeypatch, handler)
    client = HttpOrchestrator(BASE, headers=headers)
    assert [w.name for w in await client.workspaces()] == ["alpha"]
    assert (await client.session("ws-a")).session_id == "ws-a"
    assert [event async for event in client.feed()] == []
    assert [r.url.path for r in seen] == [
        "/api/workspaces",
        "/api/sessions/ws-a",
        "/api/sessions/feed",
    ]
    assert all(r.headers["authorization"] == f"Bearer {TOKEN}" for r in seen)


async def test_the_websocket_connect_carries_the_headers(monkeypatch):
    import archie_cli.ws_client as ws_client

    connect = AsyncMock(return_value=object())
    monkeypatch.setattr(ws_client.websockets, "connect", connect)
    headers = {"Authorization": f"Bearer {TOKEN}"}

    await HttpOrchestrator(BASE, headers=headers).stream("ws-a")
    await HttpOrchestrator(BASE).stream("ws-a")

    (url,), kwargs = connect.call_args_list[0]
    assert url == "ws://127.0.0.1:7600/api/sessions/ws-a/stream"
    assert kwargs["additional_headers"] == headers
    assert "additional_headers" not in connect.call_args_list[1].kwargs


# --- 401 and no token ---------------------------------------------------------------------


def test_archie_ls_profile_401_exits_and_forgets_the_token(monkeypatch, tmp_path):
    _two_profiles(monkeypatch, tmp_path)
    login.save_token(GPU, TOKEN, FUTURE)
    login.save_token(BASE, "keep", FUTURE)
    _sync_http(monkeypatch, lambda request: httpx.Response(401, json={"error": "login required"}))

    result = CliRunner().invoke(main, ["ls", "gpu-box"])

    assert result.exit_code == 1
    assert f"Not logged in to {GPU}: run `archie login`" in result.output
    assert GPU not in json.loads(_tokens_file().read_text())
    assert login.load_token(BASE) == "keep"


def test_archie_ls_reports_a_profile_without_login_and_lists_the_others(monkeypatch, tmp_path):
    _two_profiles(monkeypatch, tmp_path)
    login.save_token(BASE, TOKEN, FUTURE)
    seen = _sync_http(monkeypatch, lambda request: _sessions("ws-01abc"))

    result = CliRunner().invoke(main, ["ls"])

    assert result.exit_code == 0, result.output
    assert [str(r.url) for r in seen] == [f"{BASE}/api/sessions"]
    assert "[default]" in result.output and "ws-01abc" in result.output
    after_gpu = result.output.split("[gpu-box]", 1)[1]
    assert f"Not logged in to {GPU}: run `archie login`" in after_gpu


def test_archie_ls_across_profiles_continues_after_a_401(monkeypatch, tmp_path):
    _two_profiles(monkeypatch, tmp_path)
    login.save_token(BASE, TOKEN, FUTURE)
    login.save_token(GPU, "stale", FUTURE)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 7601:
            return httpx.Response(401, json={"error": "login required"})
        return _sessions("ws-01abc")

    _sync_http(monkeypatch, handler)

    result = CliRunner().invoke(main, ["ls"])

    assert result.exit_code == 0, result.output
    assert "ws-01abc" in result.output
    assert f"Not logged in to {GPU}" in result.output
    assert login.load_token(GPU) is None


async def test_http_orchestrator_401_raises_not_logged_in_and_forgets_the_token(monkeypatch):
    login.save_token(BASE, TOKEN, FUTURE)
    _async_http(monkeypatch, lambda request: httpx.Response(401, json={"error": "login required"}))
    client = HttpOrchestrator(BASE, headers={"Authorization": f"Bearer {TOKEN}"})

    with pytest.raises(NotLoggedInError) as raised:
        await client.workspaces()
    assert str(raised.value) == f"Not logged in to {BASE}: run `archie login`"
    assert raised.value.status_code == 401
    assert login.load_token(BASE) is None

    for call in (lambda: client.session("s"), lambda: client.events("s", None)):
        with pytest.raises(NotLoggedInError):
            await call()
    with pytest.raises(NotLoggedInError):
        async for _ in client.feed():
            pass


@pytest.mark.parametrize("args", [["ls"], ["auth", "status"], ["shell"], ["start", "-d", "ws"]])
def test_without_a_token_commands_exit_before_any_request(monkeypatch, args):
    _sync_http(monkeypatch, _no_http)

    result = CliRunner().invoke(main, args)

    assert result.exit_code == 1
    assert f"Not logged in to {BASE}: run `archie login`" in result.output


def test_start_without_a_token_logs_in_before_creating_the_session(monkeypatch):
    """``archie start`` opens the TUI, so it runs the device login first (D32)."""
    events: list[str] = []

    def fake_device_login(url, label, **kwargs):
        events.append("login")
        login.save_token(url, TOKEN, FUTURE)
        return TOKEN

    def handler(request):
        events.append(f"{request.method} {request.url.path}")
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(401, json={"error": "login required"})

    monkeypatch.setattr(login, "device_login", fake_device_login)
    _sync_http(monkeypatch, handler)

    result = CliRunner().invoke(main, ["start", "ws"])

    assert events == ["login", "POST /api/sessions"]
    assert result.exit_code == 1


def test_archie_host_refuses_an_http_url(monkeypatch):
    monkeypatch.setenv("ARCHIE_HOST", "http://archie.example:7600")
    _sync_http(monkeypatch, _no_http)

    result = CliRunner().invoke(main, ["ls"])

    assert result.exit_code == 1
    assert "use host[:port] or an https:// URL" in result.output


def test_archie_host_accepts_an_https_url(monkeypatch):
    monkeypatch.setenv("ARCHIE_HOST", "https://archie.example")
    login.save_token("https://archie.example", TOKEN, FUTURE)
    seen = _sync_http(monkeypatch, lambda request: _sessions())

    result = CliRunner().invoke(main, ["ls"])

    assert result.exit_code == 0, result.output
    assert [str(r.url) for r in seen] == ["https://archie.example/api/sessions"]
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"


# --- The TUI ------------------------------------------------------------------------------


LOCAL = ProfileInfo(label="local", web_url=f"{BASE}/", local=True)


def test_run_tui_logs_in_first_then_sends_the_token(monkeypatch):
    from archie_cli.tui.app import ArchieApp

    logins: list[tuple[str, str]] = []

    def fake_device_login(url, label, **kwargs):
        logins.append((url, label))
        login.save_token(url, TOKEN, FUTURE)
        return TOKEN

    clients = []
    monkeypatch.setattr(login, "device_login", fake_device_login)
    monkeypatch.setattr(ArchieApp, "run", lambda self: clients.append(self._client))

    cli._run_tui(OrchestratorProfile(), LOCAL, focus=None)
    cli._run_tui(OrchestratorProfile(), LOCAL, focus=None)  # a stored token: no new login

    assert logins == [(BASE, login.client_label())]
    assert [c.base_url for c in clients] == [BASE, BASE]
    assert clients[0].headers == {"Authorization": f"Bearer {TOKEN}"}


def test_run_tui_reports_a_lost_login_after_the_app_exits(monkeypatch):
    from archie_cli.tui.app import ArchieApp

    login.save_token(BASE, TOKEN, FUTURE)
    error = NotLoggedInError(login.not_logged_in_message(BASE), 401)
    monkeypatch.setattr(ArchieApp, "run", lambda self: error)

    with pytest.raises(click.ClickException) as raised:
        cli._run_tui(OrchestratorProfile(), LOCAL, focus=None)
    assert raised.value.message == f"Not logged in to {BASE}: run `archie login`"


async def test_the_app_exits_when_the_feed_is_refused():
    client = FakeOrchestrator(sessions=[make_record("s1")])
    error = NotLoggedInError(login.not_logged_in_message(BASE), 401)
    client.fail_feed(error)
    app = make_app(client)
    async with app.run_test() as pilot:
        await settle(pilot, lambda: app.not_logged_in is not None)
    assert app.not_logged_in is error
    assert app.return_value is error
    assert client.feed_connects == 1  # no reconnect


async def test_the_app_exits_when_an_action_is_refused():
    client = FakeOrchestrator(sessions=[make_record("s1")])
    error = NotLoggedInError(login.not_logged_in_message(BASE), 401)
    client.workspaces_error = error
    app = make_app(client)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_new_session()
        await settle(pilot, lambda: app.not_logged_in is not None)
    assert app.return_value is error
