"""A recording local API and plugin context fixtures for the tasks plugin tests."""

from __future__ import annotations

import pytest
from archie_agent import local_api
from archie_agent.exec.plugin import install_context
from archie_agent.exec.plugin_testing import make_plugin_context

TASK = {
    "id": 42,
    "title": "Fix it",
    "prompt": "Fix the build.",
    "workspace": "proj",
    "created_at": "2026-12-01T10:00:00+00:00",
    "updated_at": "2026-12-01T10:00:00+00:00",
    "state": "pending",
    "created_from": "proj-01kx77jkz8",
}


class FakeLocalApi:
    """Stands in for ``local_api.request``: records each call and answers from a script.

    ``answers`` maps an op to the body to return, or to a ``LocalApiError`` to raise.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.answers: dict[str, object] = {
            "create": {"task": TASK},
            "get": {"task": TASK},
            "list": {"tasks": [{k: v for k, v in TASK.items() if k != "prompt"}]},
        }

    def request(self, method, path, payload, *, timeout=local_api.REQUEST_TIMEOUT):
        self.calls.append((method, path, payload))
        answer = self.answers[payload["op"]]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def fake_api(monkeypatch) -> FakeLocalApi:
    fake = FakeLocalApi()
    monkeypatch.setattr(local_api, "request", fake.request)
    return fake


def tasks_context(tmp_path, *, read=True, write=True):
    return make_plugin_context(
        "tasks",
        tmp_path=tmp_path,
        policy={"tasks": {"read": {"enabled": read}, "write": {"enabled": write}}},
    )


@pytest.fixture(autouse=True)
def tasks_context_installed(tmp_path):
    install_context(tasks_context(tmp_path))
    yield
    install_context(None)
