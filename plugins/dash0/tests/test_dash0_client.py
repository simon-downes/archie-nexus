"""Dash0 client, URL, credential, allowlist, policy and error-mapping tests (no network)."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx
import pytest
from archie_agent.exec.plugin import CredentialSource, PluginContextError, install_context
from archie_plugins.dash0 import client as client_module
from archie_plugins.dash0 import validation
from archie_plugins.dash0.client import (
    Dash0AuthenticationError,
    Dash0AuthorizationError,
    Dash0Client,
    Dash0ConfigurationError,
    Dash0Error,
    Dash0InputError,
    Dash0NotFoundError,
    Dash0PolicyError,
    Dash0RateLimitError,
    Dash0RequestRejectedError,
    Dash0ResponseError,
    Dash0TransportError,
    allowed,
    api_base,
    dash0_client,
)
from archie_plugins.dash0.logs import query_logs
from archie_plugins.dash0.policy import require_read
from archie_shared.credentials.models import CREDENTIAL_TYPES
from dash0_fakes import API_URL, AUTH_TOKEN, dash0_context

Dash0Credential = CREDENTIAL_TYPES["dash0"]

READ_ENDPOINTS = [
    "/api/logs",
    "/api/spans",
    "/api/trace/details",
    "/api/prometheus/api/v1/query",
    "/api/prometheus/api/v1/query_range",
    "/api/alerting/failed-checks",
]


def _client(handler, seen=None) -> Dash0Client:
    def record(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)

    return Dash0Client(AUTH_TOKEN, API_URL, transport=httpx.MockTransport(record))


async def test_request_sends_bearer_token_json_body_to_host():
    seen = []
    client = _client(lambda request: httpx.Response(200, json={"ok": True}), seen)
    assert await client.request("POST", "/api/logs", json={"dataset": "default"}) == {"ok": True}
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == f"{API_URL}/api/logs"
    assert request.headers["Authorization"] == f"Bearer {AUTH_TOKEN}"
    assert request.headers["Accept"] == "application/json"
    assert json.loads(request.content) == {"dataset": "default"}


@pytest.mark.parametrize("path", READ_ENDPOINTS)
async def test_every_read_endpoint_is_allowed(path):
    assert allowed("POST", path)
    seen = []
    await _client(lambda request: httpx.Response(200, json={}), seen).request("POST", path)
    assert [request.url.path for request in seen] == [path]


def test_allowlist_is_exactly_the_read_endpoints():
    assert client_module._ALLOWED == {("POST", path) for path in READ_ENDPOINTS}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/logs"),
        ("PUT", "/api/logs"),
        ("PATCH", "/api/spans"),
        ("DELETE", "/api/logs"),
        ("DELETE", "/api/dashboards/abc"),
        ("post", "/api/logs"),
        ("POST", "/api/logs/"),
        ("POST", "/api/logs/../auth-tokens"),
        ("POST", "/api/dashboards"),
        ("POST", "/api/auth-tokens"),
        ("POST", "/api/alerting/check-rules"),
        ("POST", "/api/prometheus/api/v1/admin/tsdb/delete_series"),
        ("POST", "/api/prometheus/api/v1/series"),
        ("POST", "/v1/logs"),
        ("POST", "https://evil.example/api/logs"),
        ("GET", "/"),
    ],
)
async def test_requests_outside_allowlist_are_refused_without_sending(method, path):
    seen = []
    client = _client(lambda request: httpx.Response(200, json={}), seen)
    with pytest.raises(Dash0PolicyError):
        await client.request(method, path)
    assert seen == []


def test_post_allowlist_has_only_queries_and_asset_roots_are_get_only():
    assert {method for method, _ in client_module._ALLOWED} == {"POST"}
    for root in client_module.ASSET_ROOTS.values():
        assert allowed("GET", root)
        assert not any(allowed(method, root) for method in ("POST", "PUT", "PATCH", "DELETE"))


@pytest.mark.parametrize(
    ("url", "base"),
    [
        ("https://api.eu-west-1.aws.dash0.com", "https://api.eu-west-1.aws.dash0.com"),
        ("https://api.us-west-2.aws.dash0.com", "https://api.us-west-2.aws.dash0.com"),
        ("https://api.dash0.com", "https://api.dash0.com"),
    ],
)
def test_api_base_accepts_dash0_hosts(url, base):
    assert api_base(url) == base


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "   ",
        42,
        "http://api.eu-west-1.aws.dash0.com",
        "api.eu-west-1.aws.dash0.com",
        "ftp://api.dash0.com",
        "https://dash0.com",
        "https://.dash0.com",
        "https://evil.example",
        "https://api.dash0.com.evil.example",
        "https://evildash0.com",
        "https://api.dash0.com@evil.example",
        "https://user@api.dash0.com",
        "https://user:pass@api.dash0.com",
        "https://evil.example@api.dash0.com",
        "https://api.dash0.com:443",
        "https://api.dash0.com:",
        "https://api.dash0.com/api",
        "https://api.dash0.com/",
        "https://api.dash0.com//",
        "https://api.dash0.com?x=1",
        "https://api.dash0.com/?x=1",
        "https://api.dash0.com#frag",
        "https://evil.example#.dash0.com",
        "https://evil.example\\@api.dash0.com",
        "https://api.dash0.com\n/x",
        "https://api dash0.com",
        "https://[::1]",
        "https://127.0.0.1",
    ],
)
def test_api_base_rejects_everything_else(url):
    with pytest.raises(Dash0ConfigurationError):
        api_base(url)


@pytest.mark.parametrize("credential", [None, Dash0Credential(auth_token=" ")])
async def test_missing_credentials_fail_before_request(credential, tmp_path):
    install_context(_with_loader(tmp_path, lambda: credential))
    with pytest.raises(Dash0ConfigurationError, match="incomplete"):
        async with dash0_client():
            pass


def _with_loader(tmp_path, loader):
    """A default Dash0 context whose credential comes from ``loader``."""
    return replace(dash0_context(tmp_path), credentials=CredentialSource("dash0", loader=loader))


async def test_unreadable_credential_store_is_configuration_error(tmp_path):
    def broken():
        raise RuntimeError("bad")

    install_context(_with_loader(tmp_path, broken))
    with pytest.raises(Dash0ConfigurationError, match="unavailable or invalid"):
        async with dash0_client():
            pass


async def test_no_context_fails_closed_before_request():
    install_context(None)
    with pytest.raises(PluginContextError):
        async with dash0_client():
            pass


async def test_missing_api_url_is_configuration_error_at_call_time(tmp_path):
    install_context(dash0_context(tmp_path, settings={"api_url": None}))
    with pytest.raises(Dash0ConfigurationError, match="not configured"):
        async with dash0_client():
            pass


async def test_tool_call_without_api_url_fails_before_any_request(tmp_path):
    install_context(dash0_context(tmp_path, settings={"api_url": ""}))
    with pytest.raises(Dash0ConfigurationError):
        await query_logs("default")


async def test_non_dash0_api_url_fails_before_request(tmp_path):
    install_context(dash0_context(tmp_path, settings={"api_url": "https://evil.example"}))
    with pytest.raises(Dash0ConfigurationError, match="dash0.com"):
        async with dash0_client():
            pass


async def test_configured_url_and_token_reach_the_request(monkeypatch):
    seen = []
    real = client_module.Dash0Client

    def build(token, base_url):
        return real(
            token,
            base_url,
            transport=httpx.MockTransport(
                lambda request: seen.append(request) or httpx.Response(200, json={})
            ),
        )

    monkeypatch.setattr(client_module, "Dash0Client", build)
    async with dash0_client() as client:
        await client.request("POST", "/api/logs")
    assert str(seen[0].url) == f"{API_URL}/api/logs"
    assert seen[0].headers["Authorization"] == f"Bearer {AUTH_TOKEN}"


def test_dataset_argument_is_trimmed():
    assert validation.dataset("default") == "default"
    assert validation.dataset(" prod.eu_1-a ") == "prod.eu_1-a"


@pytest.mark.parametrize("value", [None, "", "  ", "a b", "x/y", "../other", "a" * 200, 7])
async def test_invalid_dataset_is_input_error_before_any_request(fake, value):
    client = fake({}, "logs")
    with pytest.raises(Dash0InputError, match="list_datasets"):
        validation.dataset(value)
    with pytest.raises(Dash0InputError, match="dataset"):
        await query_logs(value)
    assert client.calls == []


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, Dash0AuthenticationError),
        (403, Dash0AuthorizationError),
        (404, Dash0NotFoundError),
        (400, Dash0RequestRejectedError),
        (422, Dash0RequestRejectedError),
        (500, Dash0ResponseError),
        (502, Dash0ResponseError),
        (503, Dash0ResponseError),
        (418, Dash0ResponseError),
        (302, Dash0ResponseError),
    ],
)
async def test_status_mapping_never_leaks_the_token(status, error):
    body = {"error": {"code": status, "message": f"bad token {AUTH_TOKEN} here"}}
    with pytest.raises(error) as caught:
        await _client(lambda request: httpx.Response(status, json=body)).request(
            "POST", "/api/logs"
        )
    assert type(caught.value) is error
    assert AUTH_TOKEN not in str(caught.value)


async def test_redirects_are_not_followed():
    seen = []

    def handler(request):
        if request.url.host == "api.eu-west-1.aws.dash0.com":
            return httpx.Response(302, headers={"Location": "https://evil.example/steal"})
        return httpx.Response(200, json={})

    with pytest.raises(Dash0ResponseError, match="HTTP 302"):
        await _client(handler, seen).request("POST", "/api/logs")
    assert [request.url.host for request in seen] == ["api.eu-west-1.aws.dash0.com"]


async def test_rejected_request_carries_sanitized_provider_message():
    body = {"error": {"code": 400, "message": f"bad query {AUTH_TOKEN}\n" + "x" * 500}}
    with pytest.raises(Dash0RequestRejectedError) as caught:
        await _client(lambda request: httpx.Response(400, json=body)).request("POST", "/api/logs")
    message = str(caught.value)
    assert "bad query [redacted] x" in message
    assert AUTH_TOKEN not in message
    assert "\n" not in message
    assert len(message) < 340


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"error": "bad promql"}, "bad promql"),
        ({"status": "error", "errorType": "bad_data", "error": "parse error"}, "parse error"),
        ("plain message", "plain message"),
        ({"message": "top level"}, "top level"),
    ],
)
async def test_error_message_shapes(body, expected):
    with pytest.raises(Dash0RequestRejectedError, match=expected):
        await _client(lambda request: httpx.Response(400, json=body)).request("POST", "/api/logs")


async def test_unparseable_error_body_has_no_detail():
    with pytest.raises(Dash0RequestRejectedError) as caught:
        await _client(lambda request: httpx.Response(400, text="<html>")).request(
            "POST", "/api/logs"
        )
    assert str(caught.value) == "Dash0 rejected the request"


@pytest.mark.parametrize(("header", "expected"), [("7", 7), ("soon", None), (None, None)])
async def test_rate_limit_reports_retry_after(header, expected):
    headers = {"Retry-After": header} if header else {}
    with pytest.raises(Dash0RateLimitError) as caught:
        await _client(lambda request: httpx.Response(429, headers=headers)).request(
            "POST", "/api/logs"
        )
    assert caught.value.retry_after_seconds == expected


async def test_malformed_success_bodies_are_response_errors():
    for response in (
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json="x"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json=None),
    ):
        with pytest.raises(Dash0ResponseError):
            await _client(lambda request, r=response: r).request("POST", "/api/logs")


async def test_no_retry_after_server_error():
    seen = []
    with pytest.raises(Dash0ResponseError):
        await _client(lambda request: httpx.Response(503), seen).request("POST", "/api/logs")
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("error", "transmitted"),
    [
        (httpx.ConnectError, False),
        (httpx.ConnectTimeout, False),
        (httpx.ReadError, True),
        (httpx.ReadTimeout, True),
        (httpx.WriteError, True),
        (httpx.RemoteProtocolError, True),
    ],
)
async def test_transport_errors_report_whether_the_request_was_sent(error, transmitted):
    def handler(request):
        raise error(f"boom {AUTH_TOKEN}", request=request)

    with pytest.raises(Dash0TransportError) as caught:
        await _client(handler).request("POST", "/api/logs")
    assert caught.value.transmitted is transmitted
    assert AUTH_TOKEN not in str(caught.value)


async def test_overall_deadline_is_transmitted_transport_error(monkeypatch):
    monkeypatch.setattr(client_module, "_DEADLINE_SECONDS", 0.01)
    with pytest.raises(Dash0TransportError, match="time limit") as caught:
        async with dash0_client():
            await asyncio.sleep(1)
    assert caught.value.transmitted is True


def test_all_errors_share_a_base_class():
    for error in (
        Dash0ConfigurationError,
        Dash0PolicyError,
        Dash0AuthenticationError,
        Dash0AuthorizationError,
        Dash0NotFoundError,
        Dash0RequestRejectedError,
        Dash0ResponseError,
        Dash0InputError,
        Dash0RateLimitError,
        Dash0TransportError,
    ):
        assert issubclass(error, Dash0Error)


def test_policy_defaults_read_on(policy):
    require_read()


def test_policy_has_no_write_block(dash0_context_installed):
    from archie_agent.exec.plugin import context

    assert context().policy.write is None


def test_policy_read_disabled(policy):
    policy({"dash0": {"read": {"enabled": False}}})
    with pytest.raises(Dash0PolicyError, match="reads are disabled"):
        require_read()


@pytest.mark.parametrize("scope", [["team-1"], {"x": 1}])
def test_policy_scope_fails_closed(policy, scope):
    policy({"dash0": {"read": {"enabled": True, "scope": scope}}})
    with pytest.raises(Dash0PolicyError, match="scope is not supported"):
        require_read()


@pytest.mark.parametrize("scope", [None, [], {}])
def test_empty_scope_is_allowed(policy, scope):
    policy({"dash0": {"read": {"enabled": True, "scope": scope}}})
    require_read()


async def test_disabled_read_makes_no_request(policy, monkeypatch):
    policy({"dash0": {"read": {"enabled": False}}})
    calls = []

    @asynccontextmanager
    async def factory():
        calls.append(1)
        yield None

    monkeypatch.setattr("archie_plugins.dash0.logs.dash0_client", factory)
    with pytest.raises(Dash0PolicyError):
        await query_logs("default")
    assert calls == []
