"""Task sessions: start, task mode in the agent, and blocking a task left without an outcome."""

import asyncio
import json
from unittest.mock import patch

import msgspec
import pytest
from archie_agent import app as app_module
from archie_agent import task_mode
from archie_agent.harness import AgentHarness
from archie_agent.llm.fake import FakeLLMClient
from archie_agent.session import Session
from archie_orchestrator.lifecycle import prepare_start
from archie_orchestrator.tasks import TaskService, session_name
from archie_shared.models import DEFAULT_MODELS, BedrockProvider, CostConfig, ModelEntry, Rate
from archie_shared.schemas import GlobalConfig, NativeSubagentTiers, NexusConfig, SubagentsConfig
from archie_shared.tasks import TaskRecord
from starlette.testclient import TestClient

from tests.session_fakes import FakeRuntime, make_tracker, record

CONFIG = NexusConfig()


def _service(tracker) -> TaskService:
    service = TaskService(tracker.store.db, tracker=tracker)
    tracker.task_hook = service.on_session_event
    return service


def _submit(service: TaskService, **fields) -> TaskRecord:
    data = {"title": "Fix the flaky test", "request": "fix it", "brief": "## Ask\nfix", **fields}
    return service.submit(data)


async def _settle(tracker) -> None:
    """Let the tracker's background jobs (task hooks, follows) run."""
    for _ in range(20):
        await asyncio.sleep(0)
    if tracker._background:
        await asyncio.wait(list(tracker._background), timeout=2)


# ---------------------------------------------------------------------------
# Orchestrator: starting a task session
# ---------------------------------------------------------------------------


def test_prepare_start_passes_the_task_and_its_model(tmp_path):
    root = tmp_path / "dev"
    (root / "proj").mkdir(parents=True)
    config = NexusConfig(global_=GlobalConfig(workspace_root=str(root)))
    with (
        patch("archie_orchestrator.lifecycle.check_image", return_value=True),
        patch("archie_orchestrator.lifecycle.home_dir", return_value=tmp_path / ".nexus"),
    ):
        task = prepare_start("proj", config, task_id=7, model="m-1")
        plain = prepare_start("proj", config)
    assert (task.task_id, task.model) == (7, "m-1")
    assert "ARCHIE_TASK_ID=7" in task.command and "ARCHIE_TASK_MODEL=m-1" in task.command
    assert not any(arg.startswith("ARCHIE_TASK_") for arg in plain.command)


@pytest.mark.asyncio
async def test_start_claims_the_task_and_starts_a_named_task_session():
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task = _submit(service, workspace="proj", backend="kiro", model="claude-sonnet-5.5")

    started = await service.start(task.id, tracker, CONFIG)

    assert started.status == "in_progress"
    [(workspace, backend)] = runtime.prepared
    assert (workspace, backend) == ("proj", "kiro")
    [live] = [r for r in tracker._records.values() if r.task_id == task.id]
    assert (live.name, live.name_source) == ("Fix the flaky test", "user")
    assert service.store.session_task_id(live.session_id) == task.id
    await _settle(tracker)
    [prepared] = runtime.runs
    assert (prepared.task_id, prepared.model) == (task.id, "claude-sonnet-5.5")
    await tracker.close()


@pytest.mark.asyncio
async def test_start_without_a_workspace_uses_the_scratch_workspace():
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task = _submit(service)
    await service.start(task.id, tracker, CONFIG)
    assert runtime.prepared == [(CONFIG.global_.scratch_workspace, CONFIG.global_.backend)]
    await tracker.close()


@pytest.mark.asyncio
async def test_a_task_starts_once():
    tracker = make_tracker()
    service = _service(tracker)
    task = _submit(service, workspace="proj")
    await service.start(task.id, tracker, CONFIG)
    with pytest.raises(Exception, match="not pending"):
        await service.start(task.id, tracker, CONFIG)
    await tracker.close()


@pytest.mark.asyncio
async def test_a_failed_prepare_blocks_the_task_without_a_retry():
    runtime = FakeRuntime(prepare_error=ValueError("Workspace 'gone' not found"))
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task = _submit(service, workspace="gone")
    blocked = await service.start(task.id, tracker, CONFIG)
    assert blocked.status == "blocked"
    assert "Workspace 'gone' not found" in blocked.status_reason
    assert len(runtime.prepared) == 1
    await tracker.close()


@pytest.mark.asyncio
async def test_a_container_that_fails_to_start_blocks_the_task():
    runtime = FakeRuntime(run_error=RuntimeError("agent never became ready"))
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task = _submit(service, workspace="proj")
    await service.start(task.id, tracker, CONFIG)
    await _settle(tracker)
    await _settle(tracker)
    stored = service.get(task.id)
    assert stored.status == "blocked"
    assert "agent never became ready" in stored.status_reason
    await tracker.close()


def test_session_name_is_the_title_cut_to_a_session_name():
    long = TaskRecord(id=3, title="x" * 100 + "\n", status="pending")
    assert len(session_name(long)) == 80 and session_name(long).endswith("…")
    assert session_name(TaskRecord(id=4, title="a\tb", status="pending")) == "a b"


# ---------------------------------------------------------------------------
# Orchestrator: a task session that ends without an outcome
# ---------------------------------------------------------------------------


def _frame(kind: str, **fields) -> str:
    return json.dumps({"type": kind, "id": f"e-{kind}", "turn": 1, "scope": None, **fields})


async def _live_task(tracker, service: TaskService, session_id: str = "proj-01ktask0001"):
    task = _submit(service, workspace="proj")
    service.store.transition(task.id, ("pending",), status="in_progress")
    item = record(session_id, task_id=task.id)
    tracker.store.insert(item)
    tracker._records[session_id] = item
    return task, session_id


@pytest.mark.asyncio
async def test_a_turn_end_without_finish_blocks_the_task_and_stops_the_session():
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task, sid = await _live_task(tracker, service)

    await tracker._on_frame(sid, _frame("turn_complete", stop_reason="end_turn"))
    await _settle(tracker)

    stored = service.get(task.id)
    assert stored.status == "blocked"
    assert stored.status_reason == "task turn ended without finish or block"
    assert runtime.stops == [sid]
    await tracker.close()


@pytest.mark.asyncio
async def test_a_turn_error_blocks_the_task_with_the_error():
    tracker = make_tracker()
    service = _service(tracker)
    task, sid = await _live_task(tracker, service)
    await tracker._on_frame(sid, _frame("turn_error", message="turn cost limit reached"))
    await _settle(tracker)
    assert service.get(task.id).status_reason == "task turn failed: turn cost limit reached"
    await tracker.close()


@pytest.mark.asyncio
async def test_a_finished_task_stays_done_when_its_turn_ends():
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task, sid = await _live_task(tracker, service)
    service.finish(task.id, task.id, "Merged-ready PR #12")

    await tracker._on_frame(sid, _frame("turn_complete", stop_reason="end_turn"))
    await _settle(tracker)

    stored = service.get(task.id)
    assert (stored.status, stored.result) == ("done", "Merged-ready PR #12")
    assert runtime.stops == [sid]  # the session still stops once its turn ends
    await tracker.close()


@pytest.mark.asyncio
async def test_a_dead_container_blocks_the_task():
    runtime = FakeRuntime(alive=False)
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task, sid = await _live_task(tracker, service)
    assert await tracker._still_running(sid) is False
    await _settle(tracker)
    stored = service.get(task.id)
    assert (stored.status, stored.status_reason) == ("blocked", "task session exited")
    await tracker.close()


@pytest.mark.asyncio
async def test_an_old_session_ending_after_a_resume_leaves_the_new_run_alone():
    runtime = FakeRuntime()
    tracker = make_tracker(runtime=runtime)
    service = _service(tracker)
    task, old = await _live_task(tracker, service)
    service.block(task.id, task.id, "Which region?")
    await service.resume(task.id)
    service.store.transition(task.id, ("pending",), status="in_progress")
    new = record("proj-01ktask0002", task_id=task.id, started_at="2999-01-01T00:00:00+00:00")
    tracker.store.insert(new)
    tracker._records[new.session_id] = new

    await tracker._on_frame(old, _frame("turn_complete", stop_reason="end_turn"))
    await _settle(tracker)

    assert service.get(task.id).status == "in_progress"  # the new run carries on
    assert runtime.stops == [old]  # the old session is still stopped
    await tracker.close()


@pytest.mark.asyncio
async def test_an_interactive_session_never_reaches_the_task_hook():
    tracker = make_tracker()
    seen = []

    async def hook(item, reason):
        seen.append(reason)

    tracker.task_hook = hook
    sid = "proj-01kplain001"
    tracker._records[sid] = record(sid)
    tracker.store.insert(tracker._records[sid])
    await tracker._on_frame(sid, _frame("turn_complete", stop_reason="end_turn"))
    await _settle(tracker)
    assert seen == []
    await tracker.close()


@pytest.mark.asyncio
async def test_task_sessions_are_not_titled():
    tracker = make_tracker()
    requested = []
    tracker.titler = object()  # titles on
    tracker._title_job = lambda sid: requested.append(sid)  # never reached
    sid = "proj-01ktitle01"
    tracker._records[sid] = record(sid, task_id=1)
    tracker.request_title(sid)
    tracker.title_if_untitled(sid)
    assert requested == [] and tracker._title_jobs == {}
    await tracker.close()


# ---------------------------------------------------------------------------
# Agent: task mode
# ---------------------------------------------------------------------------


def _model() -> ModelEntry:
    return ModelEntry(
        name="Test Model",
        provider=BedrockProvider(model_id="test-model-id", region="us-east-1"),
        cost=CostConfig(rates=[Rate(input=3.0, output=15.0)]),
        context=200000,
        max_output_tokens=4096,
    )


def _harness(tmp_path, *, task_mode_on: bool) -> AgentHarness:
    model = _model()
    return AgentHarness(
        session=Session(model_id="test-model", model=model, session_id="task-session-01"),
        llm_client=FakeLLMClient(responses=[]),
        model_name="Test Model",
        log_dir=tmp_path,
        model_catalog={**DEFAULT_MODELS, "test-model": model},
        subagents=SubagentsConfig(native=NativeSubagentTiers(*["test-model"] * 3)),
        task_mode=task_mode_on,
    )


def test_a_native_task_session_has_no_question_tool(tmp_path):
    names = {t["name"] for t in _harness(tmp_path, task_mode_on=True)._registry.to_tool_config()}
    assert "question" not in names and "subagent" in names
    interactive = _harness(tmp_path / "i", task_mode_on=False)._registry.to_tool_config()
    assert "question" in {t["name"] for t in interactive}


@pytest.mark.parametrize(
    "command",
    [
        {"type": "message", "content": "also do this"},
        {"type": "answer", "question_id": "q1", "text": "yes"},
        {"type": "switch_model", "model_key": "other"},
        {"type": "interrupt"},
    ],
    ids=["message", "answer", "switch_model", "interrupt"],
)
def test_a_task_session_rejects_every_command(tmp_path, monkeypatch, command):
    harness = _harness(tmp_path, task_mode_on=True)
    interrupted = []
    monkeypatch.setattr(harness, "interrupt", lambda *a: interrupted.append(a))
    monkeypatch.setattr(app_module, "_agent", harness)
    monkeypatch.setattr(app_module, "_first_client", None)
    with TestClient(app_module.app).websocket_connect("/stream") as ws:
        assert json.loads(ws.receive_text())["type"] == "handshake"
        assert json.loads(ws.receive_text())["type"] == "session_status"
        ws.send_text(json.dumps(command))
        notice = json.loads(ws.receive_text())
    assert (notice["type"], notice["kind"]) == ("error_notice", "task_session")
    assert not harness.turn_active and interrupted == []
    assert not (tmp_path / "task-session-01.jsonl").exists()  # no user_message was logged


class _Host:
    """A stand-in for ``host_config.current()``: answers task operations."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def request(self, method, path, body):
        self.calls.append((method, path, msgspec.json.decode(body)))
        return self.replies.pop(0)


TASK = {"id": 5, "title": "Write the report", "status": "in_progress", "brief": "## Ask\nreport"}


def test_load_task_uses_the_agent_token_route(monkeypatch):
    host = _Host([(200, msgspec.json.encode(TASK))])
    monkeypatch.setattr(task_mode.host_config, "current", lambda: host)
    assert task_mode.load_task(5) == TASK
    assert host.calls == [("POST", "/api/agent/tasks", {"op": "get", "id": 5})]


def test_load_task_reports_the_orchestrators_error(monkeypatch):
    host = _Host([(403, b'{"error": "forbidden"}')])
    monkeypatch.setattr(task_mode.host_config, "current", lambda: host)
    with pytest.raises(task_mode.TaskModeError, match="HTTP 403: forbidden"):
        task_mode.load_task(5)


def test_the_prompt_carries_the_brief_and_earlier_artefacts():
    text = task_mode.prompt({**TASK, "plan": "step one", "journal": "### Journal\n\nstarted"})
    assert "# Task T-5: Write the report" in text
    assert "## Brief\n\n## Ask\nreport" in text
    assert "## Plan so far\n\nstep one" in text and "## Journal so far" in text
    assert "Review so far" not in text


@pytest.mark.parametrize(("value", "expected"), [("", None), ("12", 12)])
def test_task_id_reads_the_marker(monkeypatch, value, expected):
    monkeypatch.setenv("ARCHIE_TASK_ID", value)
    assert task_mode.task_id() == expected


@pytest.mark.parametrize("value", ["x", "0", "-3"])
def test_a_bad_task_marker_is_an_error(monkeypatch, value):
    monkeypatch.setenv("ARCHIE_TASK_ID", value)
    with pytest.raises(ValueError, match="positive integer"):
        task_mode.task_id()


class _Agent:
    def __init__(self):
        self.messages = []
        self.active = False

    def try_begin_turn(self):
        if self.active:
            return False
        self.active = True
        return True

    async def handle_message(self, content):
        self.messages.append(content)


@pytest.fixture
def shutdowns(monkeypatch):
    """Record the agent's self-shutdowns instead of signalling the test process."""
    calls = []
    monkeypatch.setattr(app_module, "_shutdown_agent", lambda: calls.append(True))
    return calls


DONE = {**TASK, "status": "done"}


@pytest.mark.asyncio
async def test_the_task_turn_starts_once_a_client_attaches(monkeypatch, shutdowns):
    host = _Host([(200, msgspec.json.encode(TASK)), (200, msgspec.json.encode(DONE))])
    monkeypatch.setattr(task_mode.host_config, "current", lambda: host)
    agent = _Agent()
    attached = asyncio.Event()
    starter = asyncio.create_task(app_module._run_task_turn(agent, 5, attached))
    await asyncio.sleep(0.05)
    assert host.calls == []  # still waiting for the tracker
    attached.set()
    await starter
    assert len(agent.messages) == 1 and "# Task T-5: Write the report" in agent.messages[0]
    assert [call[2]["op"] for call in host.calls] == ["get", "get"]  # done: no block
    assert shutdowns == []


@pytest.mark.asyncio
async def test_a_turn_that_ends_without_an_outcome_blocks_the_task(monkeypatch, shutdowns):
    replies = [(200, msgspec.json.encode(TASK)), (200, msgspec.json.encode(TASK)), (200, b"{}")]
    host = _Host(replies)
    monkeypatch.setattr(task_mode.host_config, "current", lambda: host)
    attached = asyncio.Event()
    attached.set()
    await app_module._run_task_turn(_Agent(), 5, attached)
    block = host.calls[2][2]
    assert (block["op"], block["question"]) == ("block", app_module.TURN_WITHOUT_OUTCOME)


@pytest.mark.asyncio
async def test_a_task_that_cant_be_read_is_blocked_and_the_agent_exits(monkeypatch, shutdowns):
    host = _Host([(500, b'{"error": "task store unavailable"}'), (200, b"{}")])
    monkeypatch.setattr(task_mode.host_config, "current", lambda: host)
    agent = _Agent()
    attached = asyncio.Event()
    attached.set()
    await app_module._run_task_turn(agent, 5, attached)
    assert agent.messages == []
    op, payload = host.calls[1][2]["op"], host.calls[1][2]
    assert op == "block" and "task store unavailable" in payload["question"]
    assert shutdowns == [True]  # the container exits, so the slot is freed either way


@pytest.mark.asyncio
async def test_a_task_cancelled_while_its_session_started_runs_nothing(monkeypatch, shutdowns):
    cancelled = {**TASK, "status": "cancelled"}
    host = _Host([(200, msgspec.json.encode(cancelled))])
    monkeypatch.setattr(task_mode.host_config, "current", lambda: host)
    agent = _Agent()
    attached = asyncio.Event()
    attached.set()
    await app_module._run_task_turn(agent, 5, attached)
    assert agent.messages == [] and shutdowns == [True]
    assert len(host.calls) == 1  # no block: the task already ended
