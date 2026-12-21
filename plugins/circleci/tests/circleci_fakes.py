"""Shared fakes for CircleCI tool tests (no network)."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager

import httpx
import pytest
from archie_agent.exec.plugin import install_context
from archie_agent.exec.plugin_testing import make_plugin_context
from archie_plugins.circleci import client as client_module
from archie_shared.credentials.models import CREDENTIAL_TYPES

_REAL_CLIENT = client_module.CircleCiClient  # the fixture may be installed more than once

API_TOKEN = "fake-circleci-token"
PROJECT_ID = "11111111-1111-4111-8111-111111111111"
RUN_ID = "22222222-2222-4222-8222-222222222222"
WORKFLOW_ID = "33333333-3333-4333-8333-333333333333"
JOB_ID = "44444444-4444-4444-8444-444444444444"


def fake_credential(api_token=API_TOKEN):
    """A CircleCI credential struct (complete by default)."""
    return CREDENTIAL_TYPES["circleci"](api_token=api_token)


def circleci_context(tmp_path, *, policy=None, settings=None, credential=None, **kwargs):
    """A CircleCI ``PluginContext``; defaults: manifest policy, a complete credential."""
    return make_plugin_context(
        "circleci",
        tmp_path=tmp_path,
        policy=policy,
        settings=settings,
        credential=fake_credential() if credential is None else credential,
        **kwargs,
    )


def run_resource(run_id=RUN_ID, **attributes):
    """A v3 run resource as the provider returns it."""
    return {
        "id": run_id,
        "attributes": {
            "number": 7,
            "phase": "ended",
            "current_outcome": "failed",
            "created_at": "2026-10-01T10:00:00Z",
            **attributes,
        },
        "references": {
            "event": {
                "attributes": {
                    "type": "push",
                    "vcs": {"branch": "main", "revision": "abc123", "origin_repository_url": "x"},
                }
            },
            "pipeline": {"id": "55555555-5555-4555-8555-555555555555"},
            "project": {"id": PROJECT_ID},
        },
    }


def workflow_resource(workflow_id=WORKFLOW_ID, **attributes):
    return {
        "id": workflow_id,
        "attributes": {
            "name": "build",
            "phase": "ended",
            "outcome": "failed",
            "current_outcome": "failed",
            "created_at": "2026-10-01T10:00:01Z",
            "ended_at": "2026-10-01T10:05:00Z",
            **attributes,
        },
        "references": {"run": {"id": RUN_ID}, "project": {"id": PROJECT_ID}},
    }


def job_resource(job_id=JOB_ID, **attributes):
    return {
        "id": job_id,
        "attributes": {
            "number": 3,
            "name": "test",
            "type": "build",
            "phase": "ended",
            "outcome": "failed",
            "started_at": "2026-10-01T10:00:05Z",
            "ended_at": "2026-10-01T10:04:00Z",
            **attributes,
        },
        "references": {
            "workflow": {"id": WORKFLOW_ID},
            "run": {"id": RUN_ID},
            "project": {"id": PROJECT_ID},
        },
    }


def step_resource(num=0, **fields):
    """A job step as the provider returns it, with the members the plugin must not return."""
    return {
        "name": "Run tests",
        "type": "test",
        "num": num,
        "phase": "ended",
        "outcome": "failed",
        "exit_code": 1,
        "started_at": "2026-10-01T10:00:10Z",
        "ended_at": "2026-10-01T10:03:00Z",
        "command": "pytest -x",
        "stdout_bytes": 1234,
        "stderr_bytes": 56,
        "output_url": "https://example.invalid/signed?sig=abc",
        "environment": {"DEPLOY_KEY": "hunter2"},
        "executions": [
            {"index": 0, "phase": "ended", "outcome": "success", "exit_code": 0},
            {"index": 1, "phase": "ended", "outcome": "failed", "exit_code": 1, "log_url": "x"},
        ],
        **fields,
    }


def job_detail_resource(job_id=JOB_ID, steps=None, **attributes):
    """A v3 job resource carrying steps."""
    resource = job_resource(job_id, **attributes)
    resource["attributes"]["steps"] = [step_resource()] if steps is None else steps
    return resource


def text_response(chunks, status=200, **kwargs):
    """A streamed plain-text response that delivers ``chunks`` (bytes) one at a time."""

    async def body():
        for chunk in chunks:
            yield chunk

    return httpx.Response(status, content=body(), **kwargs)


class FakeClient:
    """Records calls and serves canned responses keyed by API path.

    A value is either a list of ``(items, next_cursor)`` pages / a single resource dict.
    """

    secret = API_TOKEN

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def get_one(self, path, params=None):
        self.calls.append(("one", path, dict(params or {})))
        return self.responses[path]

    async def get_page(self, path, params=None):
        self.calls.append(("page", path, dict(params or {})))
        return self.responses[path]


@pytest.fixture(autouse=True)
def circleci_context_installed(tmp_path_factory):
    """Install a default CircleCI context (manifest policy, fake complete credential).

    Installed and cleared by value, not by token, because async tests run in a copied context.
    """
    root = tmp_path_factory.mktemp("circleci-ctx")
    install_context(circleci_context(root))
    yield root
    install_context(None)


@pytest.fixture
def policy(circleci_context_installed):
    """``policy(snapshot)`` installs a CircleCI context with that runner policy snapshot."""

    def install(snapshot):
        install_context(circleci_context(circleci_context_installed, policy=snapshot))

    return install


@pytest.fixture
def fake(monkeypatch):
    """Install a FakeClient as ``circleci_client`` in the named tool modules."""

    def install(responses, *modules):
        client = FakeClient(responses)

        @asynccontextmanager
        async def factory():
            yield client

        for module in modules:
            target = sys.modules[f"archie_plugins.circleci.{module}"]
            monkeypatch.setattr(target, "circleci_client", factory)
        return client

    return install


@pytest.fixture
def api(monkeypatch):
    """Route the real client through a GET-only, allowlist-checking ``httpx.MockTransport``.

    ``api(handler)`` returns the list of requests seen; ``handler(request)`` builds the response.
    """

    def install(handler):
        requests = []

        def guarded(request: httpx.Request) -> httpx.Response:
            assert request.method == "GET", "CircleCI client must only send GET"
            assert request.url.scheme == "https" and request.url.host == "circleci.com"
            assert client_module.is_allowed_path(request.url.path), request.url.path
            assert request.headers["Authorization"] == f"Bearer {API_TOKEN}"
            requests.append(request)
            return handler(request)

        transport = httpx.MockTransport(guarded)
        monkeypatch.setattr(
            client_module, "CircleCiClient", lambda token: _REAL_CLIENT(token, transport=transport)
        )
        return requests

    return install
