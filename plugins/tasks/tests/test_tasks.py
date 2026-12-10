"""Tasks plugin transport tests."""

import pytest
from archie_plugins import tasks


@pytest.mark.asyncio
async def test_submit_uses_local_task_proxy(monkeypatch):
    calls = []

    def request(method, path, payload):
        calls.append((method, path, payload))
        return {"id": 1, "status": "pending"}

    monkeypatch.setattr(tasks.local_api, "request", request)
    result = await tasks.submit("Title", "Request", "Brief")
    assert result == {"id": 1, "status": "pending"}
    assert calls == [
        (
            "POST",
            "/tasks",
            {
                "op": "submit",
                "title": "Title",
                "request": "Request",
                "brief": "Brief",
                "workspace": None,
                "source": None,
                "backend": None,
                "model": None,
            },
        )
    ]


@pytest.mark.asyncio
async def test_finish_uses_the_owning_task_operation(monkeypatch):
    monkeypatch.setattr(tasks.local_api, "request", lambda method, path, payload: payload)
    assert await tasks.finish(4, "done") == {"op": "finish", "id": 4, "result": "done"}
