"""Host and Origin checks, CSRF rules and the ``archie serve`` HTTPS rule (plan 100 M3)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from archie_cli.cli import main, serve_config_error
from archie_orchestrator import access
from archie_orchestrator.access import build_policy, host_allowed, origin_allowed
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.login_state import LoginState
from archie_orchestrator.store import db_path
from archie_orchestrator.users import UserStore, hash_password
from archie_shared.agent_sync import token_hash
from archie_shared.config import home_dir
from archie_shared.schemas import NexusConfig, OrchestratorConfig, OrchestratorProfile
from click.testing import CliRunner
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.session_fakes import SID, FakeRuntime, record, serve

pytestmark = pytest.mark.real_auth

NOW = datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC)
BASE = "http://127.0.0.1:7600"
PUBLIC = "https://archie.example"
COOKIE = "archie_login_7600"
PASSWORD = "correct horse battery"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
AGENT_TOKEN = "agent-token-0123456789"


def _config(host: str = "127.0.0.1", port: int = 7600, public_url: str | None = PUBLIC):
    profile = OrchestratorProfile(host=host, port=port, public_url=public_url)
    return NexusConfig(orchestrator=OrchestratorConfig(profiles={"default": profile}))


@pytest.fixture
def tracker():
    """A tracker over a migrated ``archie.db``, and a policy for port 7600 and ``PUBLIC``."""
    app.state.login_state = LoginState(clock=lambda: NOW, policy=build_policy(_config()))
    app.state.start_time = datetime.now(UTC)
    with serve(app, runtime=FakeRuntime(run_error=RuntimeError("not in this test"))) as tracker:
        yield tracker


@pytest.fixture
def users(tracker) -> UserStore:
    return UserStore(db_path(home_dir()))


@pytest.fixture
def admin(users):
    return users.create_first_admin("alice", hash_password(PASSWORD), SECRET, now=NOW)


@pytest.fixture
def token(users, admin) -> str:
    return users.create_session(admin.user_id, "test", 30, now=NOW)


def _client(base_url: str = BASE) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url=base_url)


async def _request(method: str, path: str, *, host: str | None = None, **kwargs):
    headers = dict(kwargs.pop("headers", {}))
    if host is not None:
        headers["Host"] = host
    async with _client() as client:
        return await client.request(method, path, headers=headers, **kwargs)


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{COOKIE}={token}"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# The policy (D14)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1:7600",
        "localhost:7600",
        "LOCALHOST:7600",
        "[::1]:7600",
        "archie.example",
        "archie.example:443",
        "Archie.Example",
    ],
)
def test_allowed_hosts(host):
    assert host_allowed(build_policy(_config()), host)


@pytest.mark.parametrize(
    "host",
    [
        "",
        "evil.example",
        "127.0.0.1",
        "127.0.0.1:7601",
        "localhost",
        "[::1]",
        "::1",
        "::1:7600",
        "archie.example:80",
        "archie.example:8443",
        "archie.example.evil.example",
        "user@archie.example",
        "archie.example/x",
        "archie.example:",
        "127.0.0.1:7600 ",
        "[::1",
        "[]:7600",
        "[::1]x:7600",
        "127.0.0.1:99999",
    ],
)
def test_refused_hosts(host):
    assert not host_allowed(build_policy(_config()), host)


def test_only_a_loopback_bind_host_is_allowed_and_a_wildcard_adds_nothing():
    loopback = build_policy(_config(host="127.0.0.2"))
    assert host_allowed(loopback, "127.0.0.2:7600")
    assert origin_allowed(loopback, "http://127.0.0.2:7600")
    # A plain-http origin on any other address would carry the login form in cleartext.
    for host, netloc in (("10.0.0.5", "10.0.0.5:7600"), ("fd00::5", "[fd00::5]:7600")):
        remote = build_policy(_config(host=host, public_url="https://archie.example"))
        assert not host_allowed(remote, netloc)
        assert not origin_allowed(remote, f"http://{netloc}")
        assert host_allowed(remote, "archie.example")
    for wildcard in ("0.0.0.0", "::"):
        policy = build_policy(_config(host=wildcard))
        assert not host_allowed(policy, "0.0.0.0:7600")
        assert not host_allowed(policy, "[::]:7600")
        assert host_allowed(policy, "127.0.0.1:7600")


def test_public_url_forms():
    # A trailing slash, an explicit default port and a non-default port.
    assert host_allowed(
        build_policy(_config(public_url="https://archie.example/")), "archie.example"
    )
    explicit = build_policy(_config(public_url="https://archie.example:443"))
    assert host_allowed(explicit, "archie.example")
    assert origin_allowed(explicit, "https://archie.example")
    assert explicit.public_origin == "https://archie.example"
    other = build_policy(_config(public_url="https://archie.example:8443"))
    assert host_allowed(other, "archie.example:8443")
    assert not host_allowed(other, "archie.example")
    assert origin_allowed(other, "https://archie.example:8443")
    assert not origin_allowed(other, "https://archie.example")
    none = build_policy(_config(public_url=None))
    assert not host_allowed(none, "archie.example")
    assert none.public_origin is None


@pytest.mark.parametrize(
    "origin",
    [
        "http://127.0.0.1:7600",
        "http://localhost:7600",
        "http://[::1]:7600",
        "https://archie.example",
        "https://archie.example:443",
        "HTTPS://ARCHIE.EXAMPLE",
    ],
)
def test_allowed_origins(origin):
    assert origin_allowed(build_policy(_config()), origin)


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "null",
        "https://evil.example",
        "http://archie.example",  # the wrong scheme
        "https://127.0.0.1:7600",
        "http://127.0.0.1:7601",
        "http://127.0.0.1",
        "https://archie.example/",
        "https://archie.example/x",
        "https://archie.example?x",
        "https://user@archie.example",
        "ftp://archie.example",
        "archie.example",
        "https://archie.example, https://archie.example",
    ],
)
def test_refused_origins(origin):
    assert not origin_allowed(build_policy(_config()), origin)


def test_the_policy_is_built_once_and_kept(tracker):
    policy = access.policy(app)
    (home_dir() / "config.yaml").write_text(
        "orchestrator:\n  profiles:\n    default:\n      port: 9999\n"
    )
    assert access.policy(app) is policy


# ---------------------------------------------------------------------------
# Host over HTTP
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/health", "/api/sessions"])
async def test_a_foreign_host_is_400(tracker, path):
    response = await _request("GET", path, host="evil.example")
    assert (response.status_code, response.json()) == (400, {"error": "invalid host"})


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1:7600", "localhost:7600", "[::1]:7600", "archie.example", "archie.example:443"],
)
async def test_allowed_hosts_are_not_400(admin, token, host):
    health = await _request("GET", "/health", host=host)
    api = await _request("GET", "/api/sessions", host=host, headers=_bearer(token))
    assert (health.status_code, api.status_code) == (200, 200)


async def test_an_empty_or_repeated_host_is_400(tracker):
    empty = await _request("GET", "/health", host="")

    sent = []

    async def _send(message):
        sent.append(message)

    async def _receive():
        return {"type": "http.request", "body": b""}

    for headers in ([], [(b"host", b"127.0.0.1:7600"), (b"host", b"127.0.0.1:7600")]):
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/health",
            "raw_path": b"/health",
            "query_string": b"",
            "headers": headers,
            "app": app,
        }
        await access.AccessMiddleware(app.router)(scope, _receive, _send)

    assert empty.status_code == 400
    starts = [m["status"] for m in sent if m["type"] == "http.response.start"]
    assert starts == [400, 400]


# ---------------------------------------------------------------------------
# Origin and CSRF (D13)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_a_disallowed_origin_is_403(admin, token, method):
    response = await _request(
        method,
        "/api/sessions",
        headers={**_bearer(token), "Origin": "https://evil.example"},
        json={"workspace": "proj"} if method == "POST" else None,
    )
    assert (response.status_code, response.json()) == (403, {"error": "origin not allowed"})


async def test_a_disallowed_origin_is_403_on_a_public_path(tracker):
    response = await _request("GET", "/health", headers={"Origin": "null"})
    assert response.status_code == 403


async def test_an_allowed_origin_passes(admin, token):
    for origin in (BASE, PUBLIC):
        response = await _request(
            "GET", "/api/sessions", headers={**_cookie(token), "Origin": origin}
        )
        assert response.status_code == 200


async def test_a_bearer_post_without_origin_is_accepted(admin, token, tracker):
    response = await _request(
        "POST", "/api/sessions", headers=_bearer(token), json={"workspace": "proj"}
    )
    await tracker.close()
    assert response.status_code == 202


async def test_a_cookie_post_without_origin_is_403(admin, token, tracker):
    response = await _request(
        "POST", "/api/sessions", headers=_cookie(token), json={"workspace": "proj"}
    )
    assert (response.status_code, response.json()) == (403, {"error": "origin required"})
    assert tracker.store.list(include_ended=True) == []


async def test_a_cookie_post_with_an_allowed_origin_is_accepted(admin, token, tracker):
    response = await _request(
        "POST",
        "/api/sessions",
        headers={**_cookie(token), "Origin": BASE},
        json={"workspace": "proj"},
    )
    await tracker.close()
    assert response.status_code == 202


async def test_a_cookie_logout_without_origin_is_403(admin, token):
    response = await _request("POST", "/logout", headers=_cookie(token))
    assert (response.status_code, response.json()) == (403, {"error": "origin required"})


@pytest.mark.parametrize(
    "path", ["/setup", "/setup/key", "/setup/enrol", "/login", "/login/enrol", "/logout", "/device"]
)
async def test_form_posts_without_origin_are_403(admin, path):
    response = await _request("POST", path, data={"username": "alice"})
    assert (response.status_code, response.json()) == (403, {"error": "origin required"})


async def test_post_login_with_an_allowed_origin_is_handled(admin):
    response = await _request(
        "POST",
        "/login",
        headers={"Origin": BASE},
        data={"username": "alice", "password": "wrong password!!", "code": "000000"},
    )
    # The login handler's own answer: a failed login.
    assert response.status_code == 400
    assert "Incorrect username" in response.text


async def test_post_login_from_the_public_origin_is_handled(admin):
    response = await _request(
        "POST",
        "/login",
        host="archie.example",
        headers={"Origin": PUBLIC},
        data={"username": "alice", "password": "wrong password!!", "code": "000000"},
    )
    assert response.status_code == 400


async def test_device_api_without_origin_is_not_refused_by_the_origin_rule(tracker):
    code = await _request("POST", "/api/device/code", json={"label": "cli"})
    token = await _request("POST", "/api/device/token", json={"device_code": "unknown"})
    # The handlers' own answers, not the middleware's 403.
    assert code.status_code == 200
    assert set(code.json()) >= {"device_code", "user_code"}
    assert (token.status_code, token.json()) == (400, {"error": "invalid_grant"})


async def test_api_logout_with_a_bearer_and_no_origin_is_accepted(admin, token):
    response = await _request("POST", "/api/logout", headers=_bearer(token))
    assert response.status_code == 204


@pytest.mark.parametrize("path", ["/static/%2e%2e/app.py", "/sessions/%2E%2E/health"])
async def test_a_dot_segment_is_400(tracker, path):
    async with _client() as client:
        response = await client.send(client.build_request("GET", path))
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# WebSockets
# ---------------------------------------------------------------------------


def _stream(token: str, **headers) -> None:
    with TestClient(app).websocket_connect(
        f"ws://127.0.0.1:7600/api/sessions/{SID}/stream",
        headers={**_cookie(token), **headers},
    ) as ws:
        ws.receive_text()


def test_a_websocket_with_a_foreign_origin_is_refused_before_accept(admin, token):
    with pytest.raises(WebSocketDisconnect) as closed:
        _stream(token, origin="https://evil.example")
    assert closed.value.code == 1008


def test_a_websocket_with_a_foreign_host_is_refused_before_accept(admin, token):
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        TestClient(app).websocket_connect(
            f"ws://evil.example/api/sessions/{SID}/stream", headers=_cookie(token)
        ),
    ):
        pass
    assert closed.value.code == 1008


def test_a_websocket_with_an_allowed_origin_and_cookie_gets_past_the_middleware(admin, token):
    # Past the middleware, the proxy closes with 4004: there is no such live session.
    with pytest.raises(WebSocketDisconnect) as closed:
        _stream(token, origin=BASE)
    assert closed.value.code == 4004


# ---------------------------------------------------------------------------
# Public paths
# ---------------------------------------------------------------------------


async def test_public_paths_need_no_user(admin, monkeypatch):
    monkeypatch.setattr(app.state, "auth_service", AuthService(NexusConfig()), raising=False)
    health = await _request("GET", "/health")
    static = await _request("GET", "/static/viewer/viewer.css")
    callback = await _request("GET", "/auth/callback/x?state=s&code=c")
    assert health.status_code == 200
    assert static.status_code == 200
    assert callback.status_code == 400 and "Invalid or expired flow" in callback.text


async def test_gateway_forwarded_agent_sync_gets_agent_apis_own_answer(admin, tracker):
    # As the agent gateway forwards it: Host 127.0.0.1:<port>, no Origin, no user.
    item = record("proj-01ktoken0001")
    tracker.store.insert(item, agent_token_hash=token_hash(AGENT_TOKEN))
    tracker._records[item.session_id] = item

    unauthorised = await _request("POST", "/api/agent/sync", host="127.0.0.1:7600", content=b"{}")
    valid = await _request(
        "POST",
        "/api/agent/sync",
        host="127.0.0.1:7600",
        content=b"{}",
        headers=_bearer(AGENT_TOKEN),
    )

    assert (unauthorised.status_code, unauthorised.json()) == (401, {"error": "unauthorized"})
    assert valid.status_code == 200


# ---------------------------------------------------------------------------
# archie serve (D11, D40)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "public_url"),
    [
        ("127.0.0.1", None),
        ("127.0.0.2", None),
        ("localhost", None),
        ("::1", None),
        ("[::1]", None),
        ("127.0.0.1", "http://localhost:8080"),
        ("127.0.0.1", "https://archie.example/"),
        ("0.0.0.0", "https://archie.example"),
        ("::", "https://archie.example"),
        ("10.0.0.2", "HTTPS://archie.example/"),
    ],
)
def test_serve_rule_allows(host, public_url):
    assert serve_config_error(host, public_url) is None


@pytest.mark.parametrize(
    ("host", "public_url", "message"),
    [
        ("0.0.0.0", None, "https:// public_url"),
        ("::", None, "https:// public_url"),
        ("10.0.0.2", None, "https:// public_url"),
        ("archie.example", None, "https:// public_url"),
        ("0.0.0.0", "http://archie.example", "https:// public_url"),
        ("0.0.0.0", "https://", "https:// public_url"),
        ("0.0.0.0", "https://archie.example/x", "has a path"),
        ("127.0.0.1", "https://archie.example/x", "has a path"),
    ],
)
def test_serve_rule_refuses(host, public_url, message):
    error = serve_config_error(host, public_url)
    assert error is not None and message in error and "public_url" in error


def _serve(config: str):
    (home_dir() / "config.yaml").write_text(config)
    with (
        patch("archie_cli.cli._agent_gateway_host", return_value="127.0.0.1"),
        patch("archie_cli.cli._listener_probe") as probe,
        patch("archie_cli.cli._serve_servers", new_callable=AsyncMock) as servers,
    ):
        result = CliRunner().invoke(main, ["serve"])
    return result, probe, servers


def test_serve_refuses_a_wildcard_bind_without_https_before_binding():
    result, probe, servers = _serve(
        "orchestrator:\n  profiles:\n    default:\n      host: 0.0.0.0\n      port: 9910\n"
    )
    assert result.exit_code == 1
    assert "public_url" in result.output
    probe.assert_not_called()
    servers.assert_not_called()


def test_serve_refuses_a_public_url_with_a_path():
    result, probe, _ = _serve(
        "orchestrator:\n  profiles:\n    default:\n      public_url: https://archie.example/x\n"
    )
    assert result.exit_code == 1
    assert "public_url" in result.output
    probe.assert_not_called()


def test_serve_binds_a_wildcard_with_an_https_public_url():
    result, _, servers = _serve(
        "orchestrator:\n  profiles:\n    default:\n      host: 0.0.0.0\n      port: 9910\n"
        "      public_url: https://archie.example\n"
    )
    assert result.exit_code == 0, result.output
    servers.assert_awaited_once()
    assert servers.await_args.kwargs["main_host"] == "0.0.0.0"


def test_serve_binds_loopback_without_public_url():
    result, _, servers = _serve("orchestrator:\n  profiles:\n    default:\n      port: 9910\n")
    assert result.exit_code == 0, result.output
    servers.assert_awaited_once()
