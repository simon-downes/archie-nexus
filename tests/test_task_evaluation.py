"""Representative task shapes end to end, without a model or real external writes.

Each test drives the orchestrator's task service and tracker the way a task session
would (plugin operations and session events), then builds the next session's prompt on
the agent side, so what one session leaves behind is what the next one reads.
"""

import asyncio
import json

import msgspec
import pytest
from archie_agent import task_mode
from archie_orchestrator.tasks import TaskService

from tests.session_fakes import FakeRuntime, make_tracker, record


def _service(tracker) -> TaskService:
    service = TaskService(tracker.store.db, tracker=tracker)
    tracker.task_hook = service.on_session_event
    return service


def _item(title: str, **fields) -> dict:
    return {"title": title, "request": f"do {title}", "brief": f"## Ask\n\n{title}", **fields}


async def _settle(tracker) -> None:
    for _ in range(20):
        await asyncio.sleep(0)
    if tracker._background:
        await asyncio.wait(list(tracker._background), timeout=2)


def _claim(tracker, service: TaskService, task_id: int, session_id: str) -> None:
    """What the scheduler's start does: the task is in progress in its own session."""
    service.store.transition(task_id, ("pending",), status="in_progress")
    item = record(session_id, task_id=task_id)
    tracker.store.insert(item)
    tracker._records[session_id] = item


def _frame(kind: str, **fields) -> str:
    return json.dumps({"type": kind, "id": f"e-{kind}", "turn": 1, "scope": None, **fields})


class _Host:
    """``host_config.current()`` for the agent: task reads answered by the service."""

    def __init__(self, service: TaskService) -> None:
        self.service = service

    def request(self, method, path, body):
        payload = msgspec.json.decode(body)
        assert (method, path, payload["op"]) == ("POST", task_mode.TASKS_PATH, "get")
        return 200, msgspec.json.encode(self.service.get(payload["id"]))


def _next_prompt(monkeypatch, service: TaskService, task_id: int) -> str:
    monkeypatch.setattr(task_mode.host_config, "current", lambda: _Host(service))
    return task_mode.prompt(task_mode.load_task(task_id))


@pytest.mark.asyncio
async def test_a_code_chain_hands_its_branch_to_the_next_task(monkeypatch):
    tracker = make_tracker(runtime=FakeRuntime())
    service = _service(tracker)
    first, second = service.submit_chain([_item("add the store"), _item("add the API")])
    assert [t.id for t in service.store.ready()] == [first.id]  # the successor waits

    _claim(tracker, service, first.id, "proj-01kchain001")
    service.write_plan(first.id, first.id, "# Plan: store")
    service.append_review(first.id, first.id, "round 1: no findings")
    service.finish(first.id, first.id, "Outcome: PR #7 open, branch feat/task-store, based on main")
    await tracker._on_frame("proj-01kchain001", _frame("turn_complete", stop_reason="end_turn"))
    await _settle(tracker)

    assert [t.id for t in service.store.ready()] == [second.id]
    prompt = _next_prompt(monkeypatch, service, second.id)
    assert f"## Predecessor T-{first.id}: add the store" in prompt
    assert "branch feat/task-store" in prompt  # the code reference stacks on it
    await tracker.close()


@pytest.mark.asyncio
async def test_a_crash_after_an_external_write_blocks_and_the_resume_sees_the_write(
    monkeypatch,
):
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task = service.submit(_item("reply to the customer"))
    _claim(tracker, service, task.id, "proj-01kcrash001")
    service.append_journal(task.id, task.id, "done: sent the reply, message id <m-42@example>")

    await tracker._on_frame("proj-01kcrash001", _frame("turn_error", message="model overloaded"))
    await _settle(tracker)
    blocked = service.get(task.id)
    assert (blocked.status, blocked.status_reason) == (
        "blocked",
        "task turn failed: model overloaded",
    )
    assert runtime.stops == ["proj-01kcrash001"]  # no retry: the session is stopped

    resumed = await service.resume(task.id, "## Ask\n\nreply, then label the thread")
    assert (resumed.status, resumed.request) == ("pending", "do reply to the customer")
    prompt = _next_prompt(monkeypatch, service, task.id)
    assert "<m-42@example>" in prompt  # the next session checks before sending again
    assert "reply, then label the thread" in prompt
    await tracker.close()


@pytest.mark.asyncio
async def test_no_change_needed_is_done_and_releases_the_successor():
    tracker = make_tracker(runtime=FakeRuntime())
    service = _service(tracker)
    first, second = service.submit_chain([_item("check the issue"), _item("fix it")])
    _claim(tracker, service, first.id, "proj-01knoop001")
    done = service.finish(first.id, first.id, "Outcome: No change needed: the issue is closed")
    assert done.status == "done"
    assert [t.id for t in service.store.ready()] == [second.id]
    await tracker.close()


@pytest.mark.asyncio
async def test_a_blocked_question_is_the_only_outcome_and_needs_the_user():
    tracker = make_tracker(runtime=FakeRuntime())
    service = _service(tracker)
    task = service.submit(_item("choose the queue"))
    _claim(tracker, service, task.id, "proj-01kblock001")
    blocked = service.block(task.id, task.id, "Keep SQS or move to Redis? I recommend SQS.")
    assert (blocked.status, blocked.result) == ("blocked", None)
    await tracker._on_frame("proj-01kblock001", _frame("turn_complete", stop_reason="end_turn"))
    await _settle(tracker)
    # The session's end doesn't overwrite the question with "ended without finish".
    assert service.get(task.id).status_reason.startswith("Keep SQS or move to Redis?")
    await tracker.close()
