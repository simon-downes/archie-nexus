"""Shared fake Dash0 client, context fixtures and sample responses for tool tests (no network)."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager

import pytest
from archie_agent.exec.plugin import install_context
from archie_agent.exec.plugin_testing import make_plugin_context
from archie_plugins.dash0.client import allowed
from archie_shared.credentials.models import CREDENTIAL_TYPES

AUTH_TOKEN = "auth_fake-dash0-token"
API_URL = "https://api.eu-west-1.aws.dash0.com"
TRACE_ID = "0123456789abcdef0123456789abcdef"


def fake_credential(auth_token=AUTH_TOKEN):
    """A Dash0 credential struct (complete by default)."""
    return CREDENTIAL_TYPES["dash0"](auth_token=auth_token)


def dash0_context(tmp_path, *, policy=None, settings=None, credential=None, **kwargs):
    """A Dash0 ``PluginContext``; defaults: manifest policy, an API URL, a complete credential."""
    return make_plugin_context(
        "dash0",
        tmp_path=tmp_path,
        policy=policy,
        settings={"api_url": API_URL, **(settings or {})},
        credential=fake_credential() if credential is None else credential,
        **kwargs,
    )


class FakeClient:
    """Records calls and serves canned responses keyed by ``(method, path)``.

    A response may be an exception instance (raised). Every call is checked against the real
    client allowlist. ``calls`` holds ``(method, path, json)``; ``queries`` holds the query
    parameters of each call, in the same order.
    """

    def __init__(self, responses):
        self.responses = dict(responses)
        self.calls = []
        self.queries = []

    async def request(self, method, path, *, json=None, params=None):
        assert allowed(method, path), f"{method} {path} is outside the allowlist"
        self.calls.append((method, path, json))
        self.queries.append(params)
        value = self.responses[(method, path)]
        if isinstance(value, BaseException):
            raise value
        return value


def log_record(index, body="boom"):
    return {
        "timeUnixNano": str(1_700_000_000_000_000_000 + index),
        "severityText": "ERROR",
        "body": {"stringValue": f"{body} {index}"},
        "attributes": [{"key": "http.status", "value": {"intValue": "500"}}],
    }


def span(index, name="GET /"):
    return {
        "traceId": TRACE_ID,
        "spanId": f"{index:016x}",
        "name": f"{name} {index}",
        "startTimeUnixNano": str(1_700_000_000_000_000_000 + index),
        "status": {"code": 2},
    }


def resource(service="api"):
    return {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}


def resource_logs(*scopes, service="api"):
    """One ResourceLogs; each scope is a list of log records."""
    return {
        "resource": resource(service),
        "scopeLogs": [
            {"scope": {"name": f"scope-{i}", "version": "1.0"}, "logRecords": list(records)}
            for i, records in enumerate(scopes)
        ],
    }


def resource_spans(*scopes, service="api"):
    """One ResourceSpans; each scope is a list of spans."""
    return {
        "resource": resource(service),
        "scopeSpans": [
            {"scope": {"name": f"scope-{i}"}, "spans": list(spans)}
            for i, spans in enumerate(scopes)
        ],
    }


def issue(index, status="critical", end="1970-01-01T00:00:00Z"):
    return {
        "id": f"issue-{index}",
        "checkRule": {"id": "rule-1", "name": "High error rate", "version": 1},
        "instanceStatus": status,
        "summary": f"Errors {index}",
        "start": "2026-01-01T00:00:00Z",
        "end": end,
        "labels": [{"key": "priority", "value": {"stringValue": "p1"}}],
    }


def asset(index, **extra):
    """A minimal asset list item or definition."""
    return {"id": f"asset-{index}", "name": f"Asset {index}", **extra}


def prom(result_type, result, **extra):
    return {"status": "success", "data": {"resultType": result_type, "result": result}, **extra}


def series(index, points=2):
    return {
        "metric": {"__name__": "up", "instance": f"host-{index}"},
        "values": [[1_700_000_000 + 60 * n, "1"] for n in range(points)],
    }


def sample(index):
    return {
        "metric": {"__name__": "up", "instance": f"host-{index}"},
        "value": [1_700_000_000, "1"],
    }


@pytest.fixture(autouse=True)
def dash0_context_installed(tmp_path_factory):
    """Install a default Dash0 context (manifest policy, API URL, fake complete credential).

    Installed and cleared by value, not by token, because async tests run in a copied context.
    """
    root = tmp_path_factory.mktemp("dash0-ctx")
    install_context(dash0_context(root))
    yield root
    install_context(None)


@pytest.fixture
def policy(dash0_context_installed):
    """``policy(snapshot)`` installs a Dash0 context with that runner policy snapshot."""

    def install(snapshot):
        install_context(dash0_context(dash0_context_installed, policy=snapshot))

    return install


@pytest.fixture
def fake(monkeypatch):
    """Install a FakeClient as ``dash0_client`` in the named tool modules."""

    def install(responses, *modules):
        client = FakeClient(responses)

        @asynccontextmanager
        async def factory():
            yield client

        for module in modules:
            target = sys.modules[f"archie_plugins.dash0.{module}"]
            monkeypatch.setattr(target, "dash0_client", factory)
        return client

    return install
