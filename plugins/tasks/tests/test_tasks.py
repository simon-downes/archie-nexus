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


@pytest.mark.asyncio
async def test_each_function_sends_its_operation(monkeypatch):
    monkeypatch.setattr(tasks.local_api, "request", lambda method, path, payload: payload)
    chain = [{"title": "a", "request": "r", "brief": "b"}]
    assert await tasks.submit_chain(chain) == {"op": "submit", "chain": chain}
    assert await tasks.query(status=["blocked"], text="x") == {
        "op": "query",
        "status": ["blocked"],
        "text": "x",
        "limit": 50,
        "offset": 0,
    }
    assert await tasks.resume(3) == {"op": "resume", "id": 3}
    assert await tasks.resume(3, brief="new") == {"op": "resume", "id": 3, "brief": "new"}
    assert await tasks.cancel(3) == {"op": "cancel", "id": 3}
    assert await tasks.get(3) == {"op": "get", "id": 3}
    assert await tasks.list() == {"op": "list"}
    assert await tasks.write_plan(3, "p") == {"op": "write_plan", "id": 3, "plan": "p"}
    assert await tasks.append_journal(3, "j") == {"op": "append_journal", "id": 3, "journal": "j"}
    assert await tasks.append_review(3, "r") == {"op": "append_review", "id": 3, "review": "r"}
    assert await tasks.block(3, "q?") == {"op": "block", "id": 3, "question": "q?"}


@pytest.mark.asyncio
async def test_a_refused_operation_raises_with_the_status(monkeypatch):
    def refuse(method, path, payload):
        raise tasks.local_api.LocalApiError("the agent answered /tasks with HTTP 403 forbidden")

    monkeypatch.setattr(tasks.local_api, "request", refuse)
    with pytest.raises(tasks.local_api.LocalApiError, match="HTTP 403"):
        await tasks.submit("t", "r", "b")
