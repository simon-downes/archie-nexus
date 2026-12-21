"""CircleCI client, credential, policy and error-mapping tests (no network)."""

import asyncio
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest
from archie_agent.exec.plugin import CredentialSource, PluginContextError, install_context
from archie_plugins.circleci import client as client_module
from archie_plugins.circleci.client import (
    CircleCiAuthenticationError,
    CircleCiAuthorizationError,
    CircleCiClient,
    CircleCiConfigurationError,
    CircleCiError,
    CircleCiInputError,
    CircleCiNotFoundError,
    CircleCiPolicyError,
    CircleCiRateLimitError,
    CircleCiRequestRejectedError,
    CircleCiResponseError,
    CircleCiTransportError,
    circleci_client,
    is_allowed_path,
)
from archie_plugins.circleci.policy import require_read
from archie_plugins.circleci.runs import list_runs
from archie_shared.credentials.models import CREDENTIAL_TYPES
from circleci_fakes import JOB_ID, PROJECT_ID, RUN_ID, WORKFLOW_ID, circleci_context

KEY = "secret-test-token-123"
SLUG = "gh/acme/api"


def _client(handler) -> CircleCiClient:
    """A client whose transport fails on any non-GET request or non-allowlisted path."""

    def guarded(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", "CircleCI client must only send GET"
        assert is_allowed_path(request.url.path), request.url.path
        return handler(request)

    return CircleCiClient(KEY, transport=httpx.MockTransport(guarded))


def _with_loader(tmp_path, loader):
    """A default CircleCI context whose credential comes from ``loader``."""
    return replace(
        circleci_context(tmp_path), credentials=CredentialSource("circleci", loader=loader)
    )


async def test_get_sends_bearer_token_to_fixed_cloud_host():
    seen = []

    def handler(request):
        seen.append((request.method, str(request.url), request.headers["Authorization"]))
        return httpx.Response(200, json={"data": []})

    await _client(handler).get("/api/v3/projects", {"filter[slug]": SLUG, "skip": None})
    assert seen == [
        (
            "GET",
            "https://circleci.com/api/v3/projects?filter%5Bslug%5D=gh%2Facme%2Fapi",
            f"Bearer {KEY}",
        )
    ]


def test_client_exposes_no_non_get_request_method():
    public = {name for name in dir(CircleCiClient) if not name.startswith("_")}
    assert public == {"get", "get_one", "get_page", "secret", "stream_text"}


@pytest.mark.parametrize(
    "path",
    [
        "/api/v3/projects",
        "/api/v3/runs",
        f"/api/v3/runs/{RUN_ID}",
        f"/api/v3/workflows/{WORKFLOW_ID}",
        "/api/v3/jobs",
        f"/api/v3/jobs/{JOB_ID}",
        f"/api/v3/jobs/{JOB_ID}/stdout",
        f"/api/v3/jobs/{JOB_ID}/stderr",
        f"/api/v3/jobs/{JOB_ID}/stdout/condensed",
    ],
)
def test_allowlisted_paths(path):
    assert is_allowed_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "/api/v2/runs",
        "/api/v3/orgs",
        "/api/v3/contexts",
        "/api/v3/projects/" + PROJECT_ID,
        "/api/v3/projects/" + PROJECT_ID + "/environment-variables",
        "/api/v3/projects/" + PROJECT_ID + "/settings",
        "/api/v3/projects/" + PROJECT_ID + "/update-settings",
        "/api/v3/projects/" + PROJECT_ID + "/rollback",
        "/api/v3/runs/search",
        "/api/v3/runs/facet-values",
        f"/api/v3/runs/{RUN_ID}/rerun",
        f"/api/v3/runs/{RUN_ID}/cancel",
        f"/api/v3/runs/{RUN_ID}/approve",
        "/api/v3/workflows",
        f"/api/v3/workflows/{WORKFLOW_ID}/cancel",
        f"/api/v3/workflows/{WORKFLOW_ID}/rerun",
        f"/api/v3/jobs/{WORKFLOW_ID}/artifacts",
        f"/api/v3/jobs/{WORKFLOW_ID}/resource-usage",
        f"/api/v3/jobs/{JOB_ID}/stderr/condensed",
        f"/api/v3/jobs/{JOB_ID}/stdout/other",
        f"/api/v3/jobs/{JOB_ID}/stdout/condensed/x",
        f"/api/v3/jobs/{JOB_ID}/stdout/",
        f"/api/v3/jobs/{JOB_ID}/tests",
        f"/api/v3/jobs/{JOB_ID}/cancel",
        f"/api/v3/jobs/{JOB_ID}/rerun",
        f"/api/v3/jobs/{JOB_ID}/../runs",
        "/api/v3/jobs/not-a-uuid/stdout",
        "/api/v3/approvals",
        "/api/v3/runs/not-a-uuid",
        f"/api/v3/runs/{RUN_ID}/../../orgs",
        f"/api/v3/runs/{RUN_ID}?x=1",
        f"https://example.com/api/v3/runs/{RUN_ID}",
        "//example.com/api/v3/runs",
        "",
        None,
    ],
)
async def test_non_allowlisted_path_is_refused_without_a_request(path):
    def handler(request):  # pragma: no cover - must not be reached
        raise AssertionError("a request was sent")

    assert not is_allowed_path(path)
    with pytest.raises(CircleCiInputError):
        await _client(handler).get(path)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, CircleCiAuthenticationError),
        (403, CircleCiAuthorizationError),
        (404, CircleCiNotFoundError),
        (400, CircleCiRequestRejectedError),
        (409, CircleCiRequestRejectedError),
        (422, CircleCiRequestRejectedError),
        (500, CircleCiResponseError),
        (503, CircleCiResponseError),
    ],
)
async def test_status_mapping_is_sanitized(status, error):
    body = {"error": {"type": "bad", "title": f"echo {KEY}", "detail": "private detail"}}
    with pytest.raises(error) as caught:
        await _client(lambda request: httpx.Response(status, json=body)).get("/api/v3/runs")
    assert KEY not in str(caught.value)
    assert "echo" not in str(caught.value)
    assert "private" not in str(caught.value)


@pytest.mark.parametrize(("header", "expected"), [("30", 30), ("soon", None), (None, None)])
async def test_rate_limit_reports_retry_after(header, expected):
    headers = {"Retry-After": header} if header else {}
    with pytest.raises(CircleCiRateLimitError) as caught:
        await _client(lambda request: httpx.Response(429, headers=headers)).get("/api/v3/runs")
    assert caught.value.retry_after_seconds == expected
    assert ("retry after 30 seconds" in str(caught.value)) is (expected == 30)


async def test_malformed_json_is_response_error():
    with pytest.raises(CircleCiResponseError):
        await _client(lambda request: httpx.Response(200, text="<html>")).get("/api/v3/runs")
    with pytest.raises(CircleCiResponseError):
        await _client(lambda request: httpx.Response(200, json=[1])).get("/api/v3/runs")


async def test_redirect_is_a_response_error_and_is_not_followed():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://evil.example/"})

    with pytest.raises(CircleCiResponseError) as caught:
        await _client(handler).get("/api/v3/runs")
    assert seen == ["https://circleci.com/api/v3/runs"]
    assert "evil" not in str(caught.value)


async def test_network_failure_is_transport_error():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(CircleCiTransportError):
        await _client(handler).get("/api/v3/runs")

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(CircleCiTransportError):
        await _client(timeout).get("/api/v3/runs")


async def test_get_one_requires_a_data_object():
    for body in ({}, {"data": []}, {"data": "x"}):
        with pytest.raises(CircleCiResponseError):
            await _client(lambda request, body=body: httpx.Response(200, json=body)).get_one(
                "/api/v3/runs"
            )


async def test_get_page_returns_one_page_and_the_provider_cursor():
    calls = []

    def handler(request):
        calls.append(dict(request.url.params))
        return httpx.Response(
            200, json={"data": [{"id": "a"}], "page": {"next": "c2", "prev": None}}
        )

    items, cursor = await _client(handler).get_page("/api/v3/runs", {"page[cursor]": "c1"})
    assert items == [{"id": "a"}]
    assert cursor == "c2"
    assert calls == [{"page[cursor]": "c1"}]


@pytest.mark.parametrize("page", [None, {}, {"next": None}, {"next": ""}, {"next": 5}, "x"])
async def test_get_page_without_a_usable_next_cursor_returns_none(page):
    body = {"data": [], "page": page}
    _, cursor = await _client(lambda request: httpx.Response(200, json=body)).get_page(
        "/api/v3/runs"
    )
    assert cursor is None


@pytest.mark.parametrize("body", [{}, {"data": {}}, {"data": [1]}, {"data": None}])
async def test_get_page_rejects_a_malformed_collection(body):
    with pytest.raises(CircleCiResponseError):
        await _client(lambda request: httpx.Response(200, json=body)).get_page("/api/v3/runs")


def test_missing_or_blank_credential_is_configuration_error(tmp_path):
    for value in (
        None,
        CREDENTIAL_TYPES["circleci"](api_token=None),
        CREDENTIAL_TYPES["circleci"](api_token="  "),
    ):
        install_context(_with_loader(tmp_path, lambda value=value: value))
        with pytest.raises(CircleCiConfigurationError, match="incomplete"):
            client_module._credential()

    def broken():
        raise ValueError("bad yaml")

    install_context(_with_loader(tmp_path, broken))
    with pytest.raises(CircleCiConfigurationError, match="unavailable or invalid"):
        client_module._credential()

    bad = CREDENTIAL_TYPES["circleci"](api_token="tok\nen")
    install_context(_with_loader(tmp_path, lambda: bad))
    with pytest.raises(CircleCiConfigurationError) as caught:
        client_module._credential()
    assert "tok" not in str(caught.value)


def test_credential_is_stripped(tmp_path):
    value = CREDENTIAL_TYPES["circleci"](api_token=f"  {KEY}\n")
    install_context(_with_loader(tmp_path, lambda: value))
    assert client_module._credential() == KEY


async def test_missing_credential_makes_no_request(tmp_path):
    install_context(_with_loader(tmp_path, lambda: None))
    with patch("httpx.AsyncClient.get") as request:
        with pytest.raises(CircleCiConfigurationError):
            await list_runs(SLUG)
        request.assert_not_called()
        install_context(None)
        with pytest.raises(PluginContextError):
            await list_runs(SLUG)
        request.assert_not_called()


async def test_deadline_is_transport_error():
    with (
        patch.object(client_module, "_credential", return_value=KEY),
        patch.object(client_module, "_DEADLINE_SECONDS", 0.01),
    ):
        with pytest.raises(CircleCiTransportError, match="time limit"):
            async with circleci_client():
                await asyncio.sleep(1)


def test_every_error_is_a_circleci_error():
    for error in (
        CircleCiConfigurationError,
        CircleCiPolicyError,
        CircleCiInputError,
        CircleCiAuthenticationError,
        CircleCiAuthorizationError,
        CircleCiNotFoundError,
        CircleCiRequestRejectedError,
        CircleCiResponseError,
        CircleCiTransportError,
        CircleCiRateLimitError,
    ):
        assert issubclass(error, CircleCiError)


def test_policy_defaults_to_read_enabled(policy):
    policy({})
    require_read()
    for scope in (None, [], {}):
        policy({"circleci": {"read": {"enabled": True, "scope": scope}}})
        require_read()


def test_policy_disabled_read_is_rejected(policy):
    policy({"circleci": {"read": {"enabled": False}}})
    with pytest.raises(CircleCiPolicyError, match="^CircleCI reads are disabled by policy$"):
        require_read()


def test_policy_scope_is_unsupported(policy):
    policy({"circleci": {"read": {"enabled": True, "scope": ["x"]}}})
    with pytest.raises(
        CircleCiPolicyError, match="^CircleCI read scope is not supported; remove it$"
    ):
        require_read()


async def test_disabled_policy_makes_no_request(policy):
    policy({"circleci": {"read": {"enabled": False}}})
    with patch.object(client_module, "_credential") as credential:
        with pytest.raises(CircleCiPolicyError):
            await list_runs(SLUG)
        credential.assert_not_called()
