"""The tasks plugin's tools against a fake local API (plan 131 M1)."""

import pytest
from archie_agent.exec.plugin import ToolError
from archie_plugins import tasks as plugin

TASK = {"id": 42, "title": "Fix it", "status": "pending"}


@pytest.fixture
def calls(monkeypatch):
    """Record each local API call and answer like the orchestrator would."""
    seen = []

    def request(method, path, payload):
        seen.append((method, path, payload))
        return {"tasks": [TASK]} if payload["op"] == "list" else {"task": TASK}

    monkeypatch.setattr(plugin.local_api, "request", request)
    return seen


async def test_create_sends_every_field_and_returns_the_task(calls):
    result = await plugin.create("Fix it", "Please fix", "Brief", skill="task", sources=["s"])
    assert result == TASK
    assert calls == [
        (
            "POST",
            "/tasks",
            {
                "op": "create",
                "title": "Fix it",
                "request": "Please fix",
                "brief": "Brief",
                "skill": "task",
                "sources": ["s"],
            },
        )
    ]


async def test_create_defaults_to_build_and_omits_no_sources(calls):
    await plugin.create("t", "r", "b")
    assert calls[0][2] == {
        "op": "create",
        "title": "t",
        "request": "r",
        "brief": "b",
        "skill": "build",
    }


@pytest.mark.parametrize("value", [42, "42", "T-42", "t-42", " T-42 "])
async def test_get_accepts_a_number_or_a_t_id(calls, value):
    assert await plugin.get(value) == TASK
    assert calls == [("POST", "/tasks", {"op": "get", "id": 42})]


@pytest.mark.parametrize("value", ["T-", "abc", 0, -1, True, "T-4x", 4.0])
async def test_get_rejects_a_bad_id_without_calling(calls, value):
    with pytest.raises(plugin.TasksError, match="not a task id"):
        await plugin.get(value)
    assert calls == []


async def test_list_sends_statuses_as_a_list_and_the_limit(calls):
    assert await plugin.list() == [TASK]
    assert await plugin.list(status="done", limit=5) == [TASK]
    assert await plugin.list(status=["pending", "ready"]) == [TASK]
    assert [payload for _, _, payload in calls] == [
        {"op": "list", "limit": 20},
        {"op": "list", "limit": 5, "status": ["done"]},
        {"op": "list", "limit": 20, "status": ["pending", "ready"]},
    ]


async def test_an_error_raises_a_tool_error_with_the_orchestrators_message(monkeypatch):
    def refuse(method, path, payload):
        raise plugin.local_api.LocalApiError("HTTP 404: there is no task T-9")

    monkeypatch.setattr(plugin.local_api, "request", refuse)
    with pytest.raises(plugin.TasksError, match="tasks.get failed: HTTP 404: there is no task T-9"):
        await plugin.get(9)
    assert issubclass(plugin.TasksError, ToolError)


def test_the_tools_are_registered_in_the_tasks_namespace():
    from archie_agent.exec.plugin import plugin_tools

    names = {key for key in plugin_tools() if key.startswith("tasks.")}
    assert names == {"tasks.create", "tasks.get", "tasks.list"}
