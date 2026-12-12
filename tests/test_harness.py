"""Tests for the AgentHarness — full path from message to wire events + persistence."""

import asyncio
import json
import signal
import sys

import pytest
from archie_agent.harness import AgentHarness, _shell_result_is_error
from archie_agent.llm._types import Done, TextDelta, ToolUseEvent, ToolUseStart, Usage
from archie_agent.llm.fake import FakeLLMClient
from archie_agent.loop_events import (
    IterationStart as AgentIterationStart,
)
from archie_agent.loop_events import (
    RequestContext,
    RequestFinished,
)
from archie_agent.loop_events import (
    TextDelta as AgentTextDelta,
)
from archie_agent.loop_events import (
    TurnComplete as AgentTurnComplete,
)
from archie_agent.loop_events import (
    TurnInterrupted as AgentTurnInterrupted,
)
from archie_agent.session import Session
from archie_agent.tools import ToolSpec
from archie_shared.events import (
    AssistantMessage,
    LLMRequest,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnError,
    TurnInterrupted,
    UserMessage,
    decode_event,
)
from archie_shared.models import DEFAULT_MODELS, BedrockProvider, CostConfig, ModelEntry, Rate
from archie_shared.schemas import NativeSubagentTiers, SubagentsConfig
from archie_shared.session.log import EventIdConflict, LogAppendError


def test_shell_result_error_uses_only_first_line():
    assert _shell_result_is_error("[exit: 0]\noutput mentions [exit: 123] and error: text") is False
    assert _shell_result_is_error("[exit: 123]\noutput") is True
    assert _shell_result_is_error("[error: command timed out]\noutput") is True
    assert _shell_result_is_error("output mentions [exit: 123]") is False


def _read_events(log_path) -> list:
    """Decode all persisted canonical events from a session JSONL log."""
    if not log_path.exists():
        return []
    return [
        decode_event(line, persisted=True)
        for line in log_path.read_bytes().splitlines()
        if line.strip()
    ]


def _of(events, cls) -> list:
    return [e for e in events if isinstance(e, cls)]


# --- Fixtures ---


def _make_model() -> ModelEntry:
    """Create a test ModelEntry."""
    return ModelEntry(
        name="Test Model",
        provider=BedrockProvider(model_id="test-model-id", region="us-east-1"),
        cost=CostConfig(rates=[Rate(input=3.0, output=15.0)]),
        context=200000,
        max_output_tokens=4096,
    )


def _make_harness(
    tmp_path,
    responses: list[list],
    delay: float = 0.0,
    *,
    exec_python: str | None = None,
    exec_run_root=None,
) -> AgentHarness:
    """Create a harness with FakeLLMClient and a tmp log dir."""
    model = _make_model()
    session = Session(
        model_id="test-model",
        model=model,
        session_id="test-session-001",
    )
    llm = FakeLLMClient(responses=responses, delay=delay)
    return AgentHarness(
        session=session,
        llm_client=llm,
        model_name="Test Model",
        log_dir=tmp_path,
        exec_python=exec_python,
        exec_run_root=exec_run_root,
        # Every subagent tier resolves to the session model (095).
        model_catalog={**DEFAULT_MODELS, "test-model": model},
        subagents=SubagentsConfig(native=NativeSubagentTiers(*["test-model"] * 3)),
    )


class FakeWebSocket:
    """Captures sent messages for assertion."""

    def __init__(self):
        self.messages: list[str] = []
        self.closed = False

    async def send_text(self, data: str) -> None:
        self.messages.append(data)

    def parsed_events(self) -> list[dict]:
        return [json.loads(m) for m in self.messages]


# --- Tests ---


@pytest.mark.asyncio
async def test_normal_flow(tmp_path):
    """Complete message flow: text + usage + done → wire events + persistence."""
    harness = _make_harness(
        tmp_path,
        responses=[
            [
                TextDelta(text="Hello "),
                TextDelta(text="world"),
                Usage(
                    input_tokens=100,
                    output_tokens=10,
                    cache_read_input_tokens=5,
                    cache_write_input_tokens=2,
                ),
                Done(stop_reason="end_turn"),
            ]
        ],
    )

    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    await harness.handle_message("Hi there")

    events = ws.parsed_events()
    event_types = [e["type"] for e in events]

    # Verify wire event sequence
    assert "text_delta" in event_types
    # Usage is internal; the public ledger is llm_request.
    assert "usage" not in event_types
    assert "turn_complete" in event_types

    # Verify session state
    assert harness.session.total_input_tokens == 100
    assert harness.session.total_output_tokens == 10
    assert len(harness.session.turns) == 2  # user + assistant

    # Verify canonical event persistence
    log_path = tmp_path / "test-session-001.jsonl"
    assert log_path.exists()
    events = _read_events(log_path)

    # text_delta is live-only (not persisted); expect the canonical sequence.
    user_msgs = _of(events, UserMessage)
    assert len(user_msgs) == 1
    assert user_msgs[0].content == "Hi there"
    assert user_msgs[0].turn == 1

    requests = _of(events, LLMRequest)
    assert len(requests) == 1
    assert requests[0].status == "completed"
    assert requests[0].input_tokens == 100
    assert requests[0].output_tokens == 10
    assert requests[0].cost_usd > 0

    assistant_msgs = _of(events, AssistantMessage)
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "Hello world"
    assert assistant_msgs[0].interrupted is False
    assert assistant_msgs[0].request_id == requests[0].id
    assert assistant_msgs[0].iteration == 0

    assert len(_of(events, TurnComplete)) == 1


@pytest.mark.asyncio
async def test_interrupt_mid_stream(tmp_path):
    """Interrupt during streaming → TurnInterrupted wire event + partial persistence."""
    harness = _make_harness(
        tmp_path,
        responses=[
            [
                TextDelta(text="partial"),
                TextDelta(text=" text"),
                TextDelta(text=" more"),
                Done(stop_reason="end_turn"),
            ]
        ],
        delay=0.05,
    )

    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    # Set interrupt shortly after start
    async def _interrupt_soon():
        import asyncio

        await asyncio.sleep(0.08)
        harness.interrupt()

    import asyncio

    interrupter = asyncio.create_task(_interrupt_soon())
    await harness.handle_message("Tell me a story")
    await interrupter

    events = ws.parsed_events()
    event_types = [e["type"] for e in events]

    assert "turn_interrupted" in event_types
    assert "turn_complete" not in event_types

    # Verify persistence: user + partial assistant (interrupted) + turn_interrupted
    log_path = tmp_path / "test-session-001.jsonl"
    events = _read_events(log_path)

    assert len(_of(events, UserMessage)) == 1

    assistant_msgs = _of(events, AssistantMessage)
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].interrupted is True

    assert len(_of(events, TurnInterrupted)) == 1
    assert len(_of(events, TurnComplete)) == 0


@pytest.mark.asyncio
async def test_llm_error(tmp_path):
    """LLM exception → TurnError wire event."""

    class _ErrorLLM:
        model_id = "test-error"

        def stream(self, messages, system, tool_config=None):
            raise RuntimeError("Service unavailable")
            yield  # noqa: RET503

        def invoke(self, messages, system):
            return ""

    model = _make_model()
    session = Session(model_id="test", model=model, session_id="err-session")
    harness = AgentHarness(
        session=session,
        llm_client=_ErrorLLM(),
        model_name="Test Model",
        log_dir=tmp_path,
    )

    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    await harness.handle_message("hello")

    events = ws.parsed_events()
    event_types = [e["type"] for e in events]
    assert "turn_error" in event_types

    # Turn should be released
    assert harness.turn_active is False


@pytest.mark.asyncio
async def test_turn_already_active(tmp_path):
    """Second message while turn active → TurnError without invoking loop."""
    harness = _make_harness(
        tmp_path,
        responses=[
            [
                TextDelta(text="slow"),
                Done(stop_reason="end_turn"),
            ]
        ],
        delay=0.1,
    )

    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    import asyncio

    # Start first message (will be slow due to delay)
    turn = asyncio.create_task(harness.handle_message("first"))
    await asyncio.sleep(0.02)  # Let it start

    # Admission is owned by the WebSocket stream, not handle_message.
    assert harness.turn_active is True
    assert harness.try_begin_turn() is False

    await turn


@pytest.mark.asyncio
async def test_usage_updates_context_pct(tmp_path):
    """Usage updates session._last_input_tokens for context_pct."""
    harness = _make_harness(
        tmp_path,
        responses=[
            [
                TextDelta(text="x"),
                Usage(input_tokens=50000, output_tokens=100),
                Done(stop_reason="end_turn"),
            ]
        ],
    )

    await harness.handle_message("test")

    # context_pct should be based on the last request's context input.
    # 50000 / 200000 context * 100 = 25%
    assert harness.session.context_pct == pytest.approx(25.0)
    assert harness.session._last_input_tokens == 50000


@pytest.mark.asyncio
async def test_per_message_cost_not_cumulative(tmp_path):
    """Each assistant entry has per-message cost, not cumulative."""
    harness = _make_harness(
        tmp_path,
        responses=[
            [
                TextDelta(text="first"),
                Usage(input_tokens=100, output_tokens=10),
                Done(stop_reason="end_turn"),
            ],
            [
                TextDelta(text="second"),
                Usage(input_tokens=200, output_tokens=20),
                Done(stop_reason="end_turn"),
            ],
        ],
    )

    await harness.handle_message("msg1")
    await harness.handle_message("msg2")

    log_path = tmp_path / "test-session-001.jsonl"
    events = _read_events(log_path)

    requests = _of(events, LLMRequest)
    assert len(requests) == 2
    r1, r2 = requests

    # Each request carries its own per-message tokens/cost, not cumulative.
    assert r1.input_tokens == 100
    assert r2.input_tokens == 200
    # Second cost should be larger (more tokens)
    assert r2.cost_usd > r1.cost_usd
    # Neither should equal session total_cost
    assert r1.cost_usd != harness.session.total_cost


@pytest.mark.asyncio
async def test_partial_text_before_error(tmp_path):
    """LLM yields text then errors → partial assistant persisted + TurnError."""

    class _PartialErrorLLM:
        model_id = "test-partial-error"

        def stream(self, messages, system, tool_config=None):
            yield TextDelta(text="partial ")
            yield TextDelta(text="response")
            raise RuntimeError("Connection reset")

        def invoke(self, messages, system):
            return ""

    model = _make_model()
    session = Session(model_id="test", model=model, session_id="partial-err")
    harness = AgentHarness(
        session=session,
        llm_client=_PartialErrorLLM(),
        model_name="Test Model",
        log_dir=tmp_path,
    )

    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    await harness.handle_message("hello")

    events = ws.parsed_events()
    event_types = [e["type"] for e in events]

    # Should have text deltas AND a turn_error
    assert "text_delta" in event_types
    assert "turn_error" in event_types

    # Partial text should be persisted as an interrupted assistant message
    log_path = tmp_path / "partial-err.jsonl"
    events = _read_events(log_path)

    assistant_msgs = _of(events, AssistantMessage)
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "partial response"
    assert assistant_msgs[0].interrupted is True

    turn_errors = _of(events, TurnError)
    assert len(turn_errors) == 1
    assert "Connection reset" in turn_errors[0].message

    # Turn should be released
    assert harness.turn_active is False


@pytest.mark.asyncio
async def test_child_partial_text_is_persisted_before_interruption(tmp_path, monkeypatch):
    """A child interruption keeps its request-scoped partial assistant text."""
    harness = _make_harness(tmp_path, responses=[])

    async def interrupted_child_loop(**kwargs):
        yield AgentIterationStart(index=0)
        yield AgentTextDelta(text="partial child", request_id="child-request")
        yield RequestFinished(
            context=RequestContext("child-request", "2025-01-01T00:00:00Z"),
            duration_ms=1,
            status="interrupted",
            usage=None,
            stop_reason=None,
            error=None,
        )
        yield AgentTurnInterrupted()

    monkeypatch.setattr("archie_agent.agents.create_llm_client", lambda *args: object())
    monkeypatch.setattr("archie_agent.agents.run_loop", interrupted_child_loop)
    subagent_spec = harness._registry.get("subagent")
    assert subagent_spec is not None

    await subagent_spec.handler(
        tasks=[{"agent": "missing", "prompt": "child prompt", "tier": "light"}],
        _launch_scope="task-interrupt",
        _parent_turn=3,
    )

    events = _read_events(harness.log_path)
    child_events = [
        event
        for event in events
        if getattr(event, "scope", None) == "task-interrupt"
        and getattr(event, "subagent_index", None) == 0
    ]
    assistant = next(event for event in child_events if isinstance(event, AssistantMessage))
    terminal = next(event for event in child_events if isinstance(event, TurnInterrupted))

    assert assistant.content == "partial child"
    assert assistant.request_id == "child-request"
    assert assistant.iteration == 0
    assert assistant.interrupted is True
    assert child_events.index(assistant) < child_events.index(terminal)


# --- Tool orchestration tests ---


@pytest.mark.asyncio
async def test_tool_round_trip_persists_and_broadcasts(tmp_path):
    """Full exec round-trip: persists ordered entries + broadcasts tool events."""
    import sys

    from archie_agent.llm._types import ToolUseEvent, ToolUseStart

    harness = _make_harness(
        tmp_path,
        responses=[
            # First: model calls exec
            [
                ToolUseStart(tool_use_id="tu_1", name="exec"),
                ToolUseEvent(
                    tool_use_id="tu_1",
                    name="exec",
                    input={"source": 'async def main():\n    return "hello"\n'},
                ),
                Usage(input_tokens=100, output_tokens=20),
                Done(stop_reason="tool_use"),
            ],
            # Second: model answers
            [
                TextDelta(text="The result is hello"),
                Usage(input_tokens=200, output_tokens=15),
                Done(stop_reason="end_turn"),
            ],
        ],
        exec_python=sys.executable,
        exec_run_root=tmp_path / "runs",
    )

    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    await harness.handle_message("run some code")

    # Check canonical event log
    log_path = harness.log_path
    events = _read_events(log_path)

    # Expected sequence: user_message → ... → tool_call → tool_result → assistant_message
    assert len(_of(events, UserMessage)) == 1
    assert len(_of(events, ToolCall)) == 1
    assert len(_of(events, ToolResult)) == 1
    assert len(_of(events, AssistantMessage)) == 1
    assert len(_of(events, TurnComplete)) == 1

    # Verify tool_call captured name + input
    tool_call = _of(events, ToolCall)[0]
    assert tool_call.name == "exec"
    assert "async def main" in tool_call.input["source"]

    # Verify tool_result content is the formatted result
    tool_result = _of(events, ToolResult)[0]
    assert "hello" in tool_result.content

    # tool_call/tool_result reference the tool-use request; assistant references the second request.
    assert tool_call.tool_use_id == tool_result.tool_use_id
    requests = _of(events, LLMRequest)
    assert len(requests) == 2
    assistant_msgs = _of(events, AssistantMessage)
    assert assistant_msgs[0].request_id == requests[1].id
    assert assistant_msgs[0].iteration == 1

    # Verify wire events include tool events
    messages = [json.loads(m) for m in ws.messages]
    types = [m["type"] for m in messages]
    assert "tool_call" in types
    assert "tool_result" in types
    assert "turn_complete" in types


@pytest.mark.asyncio
async def test_usage_accumulates_across_tool_iterations(tmp_path):
    """Token usage accumulates across multiple LLM requests in a tool turn."""
    import sys

    from archie_agent.llm._types import ToolUseEvent, ToolUseStart

    harness = _make_harness(
        tmp_path,
        responses=[
            [
                ToolUseStart(tool_use_id="tu_1", name="exec"),
                ToolUseEvent(
                    tool_use_id="tu_1",
                    name="exec",
                    input={"source": "async def main(): return 1\n"},
                ),
                Usage(input_tokens=100, output_tokens=20),
                Done(stop_reason="tool_use"),
            ],
            [
                TextDelta(text="done"),
                Usage(input_tokens=200, output_tokens=10),
                Done(stop_reason="end_turn"),
            ],
        ],
        exec_python=sys.executable,
        exec_run_root=tmp_path / "runs",
    )

    await harness.handle_message("test")

    # Total should be sum of both requests
    assert harness.session.total_input_tokens == 300
    assert harness.session.total_output_tokens == 30


@pytest.mark.asyncio
async def test_unexpected_turn_failure_persists_one_terminal_event(tmp_path):
    """A body exception is converted into one durable root turn_error."""
    harness = _make_harness(tmp_path, responses=[])

    async def fail_body(content: str) -> None:
        raise RuntimeError("body exploded")

    harness._handle_message_body = fail_body
    await harness.handle_message("hello")

    events = _read_events(harness.log_path)
    terminal = _of(events, TurnError)
    assert len(terminal) == 1
    assert terminal[0].message == "body exploded"
    assert harness.turn_active is False


@pytest.mark.asyncio
async def test_user_message_append_failure_clears_turn_and_notifies(tmp_path):
    """A user-message append failure emits only a live storage notice."""
    harness = _make_harness(tmp_path, responses=[])
    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    def fail_append(event) -> bool:
        raise LogAppendError("disk full")

    harness.event_bus.log.append = fail_append
    await harness.handle_message("hello")

    events = _read_events(harness.log_path)
    assert not _of(events, UserMessage)
    assert not _of(events, TurnError)
    assert harness.turn_active is False
    notices = [event for event in ws.parsed_events() if event["type"] == "error_notice"]
    assert len(notices) == 1
    assert notices[0]["kind"] == "storage_error"


@pytest.mark.asyncio
async def test_normal_return_without_terminal_gets_fallback(tmp_path):
    """A body that exits without a terminal is repaired during teardown."""
    harness = _make_harness(tmp_path, responses=[])

    async def no_terminal(content: str) -> None:
        return None

    harness._handle_message_body = no_terminal
    await harness.handle_message("hello")

    events = _read_events(harness.log_path)
    assert len(_of(events, TurnError)) == 1
    assert "without a terminal" in _of(events, TurnError)[0].message
    assert harness.turn_active is False


@pytest.mark.asyncio
async def test_cancellation_after_terminal_append_does_not_duplicate(tmp_path):
    """Cancellation after append but before publish returns cannot add a fallback."""
    import asyncio

    harness = _make_harness(
        tmp_path,
        responses=[[TextDelta(text="done"), Done(stop_reason="end_turn")]],
    )
    appended = asyncio.Event()
    release = asyncio.Event()
    original_publish = harness.event_bus.emit

    async def delayed_publish(event) -> str:
        line = await original_publish(event)
        if isinstance(event, TurnComplete):
            appended.set()
            await release.wait()
        return line

    harness.event_bus.emit = delayed_publish
    turn = asyncio.create_task(harness.handle_message("hello"))
    await appended.wait()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    release.set()
    await asyncio.sleep(0)

    events = _read_events(harness.log_path)
    assert len(_of(events, TurnComplete)) == 1
    assert not _of(events, TurnError)
    assert harness.turn_active is False


@pytest.mark.asyncio
async def test_child_normal_return_gets_scoped_fallback(tmp_path, monkeypatch):
    """A child that returns without a terminal gets one scoped turn_error."""
    harness = _make_harness(tmp_path, responses=[])

    async def no_terminal_loop(**kwargs):
        if False:
            yield None

    monkeypatch.setattr("archie_agent.agents.create_llm_client", lambda *args: object())
    monkeypatch.setattr("archie_agent.agents.run_loop", no_terminal_loop)
    subagent_spec = harness._registry.get("subagent")
    assert subagent_spec is not None

    await subagent_spec.handler(
        tasks=[{"agent": "missing", "prompt": "child prompt", "tier": "light"}],
        _launch_scope="task-1",
        _parent_turn=1,
    )

    terminal = [
        event
        for event in _read_events(harness.log_path)
        if isinstance(event, TurnError) and event.scope == "task-1" and event.subagent_index == 0
    ]
    assert len(terminal) == 1
    assert "without a terminal" in terminal[0].message


@pytest.mark.asyncio
async def test_child_setup_failure_gets_scoped_fallback(tmp_path, monkeypatch):
    """A child setup exception still gets a canonical scoped terminal event."""
    harness = _make_harness(tmp_path, responses=[])

    def fail_client(*args):
        raise RuntimeError("child setup exploded")

    monkeypatch.setattr("archie_agent.agents.create_llm_client", fail_client)
    subagent_spec = harness._registry.get("subagent")
    assert subagent_spec is not None

    await subagent_spec.handler(
        tasks=[{"agent": "missing", "prompt": "child prompt", "tier": "light"}],
        _launch_scope="task-2",
        _parent_turn=1,
    )

    terminal = [
        event
        for event in _read_events(harness.log_path)
        if isinstance(event, TurnError) and event.scope == "task-2" and event.subagent_index == 0
    ]
    assert len(terminal) == 1
    assert terminal[0].message == "child setup exploded"


@pytest.mark.asyncio
async def test_child_append_failure_notifies_without_terminal(tmp_path, monkeypatch):
    """A child append failure emits a live storage notice and no terminal."""
    harness = _make_harness(tmp_path, responses=[])
    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())

    def fail_append(event) -> bool:
        raise LogAppendError("disk full")

    harness.event_bus.log.append = fail_append
    monkeypatch.setattr("archie_agent.agents.create_llm_client", lambda *args: object())
    subagent_spec = harness._registry.get("subagent")
    assert subagent_spec is not None

    async def no_terminal_loop(**kwargs):
        if False:
            yield None

    monkeypatch.setattr("archie_agent.agents.run_loop", no_terminal_loop)
    await subagent_spec.handler(
        tasks=[{"agent": "missing", "prompt": "child prompt", "tier": "light"}],
        _launch_scope="task-3",
        _parent_turn=1,
    )

    assert not [event for event in _read_events(harness.log_path) if isinstance(event, TurnError)]
    notices = [event for event in ws.parsed_events() if event["type"] == "error_notice"]
    assert len(notices) == 1
    assert notices[0]["kind"] == "storage_error"


@pytest.mark.asyncio
async def test_child_failure_after_terminal_does_not_duplicate(tmp_path, monkeypatch):
    """A child failure after a terminal event does not emit a second terminal."""
    harness = _make_harness(tmp_path, responses=[])

    async def terminal_then_failure(**kwargs):
        yield AgentTurnComplete(stop_reason="end_turn")
        raise RuntimeError("late child failure")

    monkeypatch.setattr("archie_agent.agents.create_llm_client", lambda *args: object())
    monkeypatch.setattr("archie_agent.agents.run_loop", terminal_then_failure)
    subagent_spec = harness._registry.get("subagent")
    assert subagent_spec is not None

    await subagent_spec.handler(
        tasks=[{"agent": "missing", "prompt": "child prompt", "tier": "light"}],
        _launch_scope="task-4",
        _parent_turn=1,
    )

    terminals = [
        event
        for event in _read_events(harness.log_path)
        if isinstance(event, (TurnComplete, TurnError, TurnInterrupted)) and event.scope == "task-4"
    ]
    assert len(terminals) == 1
    assert isinstance(terminals[0], TurnComplete)


@pytest.mark.asyncio
async def test_terminal_publish_conflict_falls_back_to_one_error(tmp_path):
    """A non-storage terminal publication failure still gets one fallback terminal."""
    harness = _make_harness(
        tmp_path,
        responses=[[TextDelta(text="done"), Done(stop_reason="end_turn")]],
    )
    original_publish = harness.event_bus.emit
    failed = False

    async def fail_terminal_once(event) -> str:
        nonlocal failed
        if isinstance(event, TurnComplete) and not failed:
            failed = True
            raise EventIdConflict("injected terminal conflict")
        return await original_publish(event)

    harness.event_bus.emit = fail_terminal_once
    await harness.handle_message("hello")

    events = _read_events(harness.log_path)
    assert len(_of(events, TurnComplete)) == 0
    assert len(_of(events, TurnError)) == 1
    assert "injected terminal conflict" in _of(events, TurnError)[0].message
    assert harness.turn_active is False


# --- Tool result flags and cancellation ---


async def _tool_turn_result(tmp_path, name: str, output: str) -> ToolResult:
    """Run one turn whose model calls ``name``, which returns ``output``."""
    harness = _make_harness(
        tmp_path,
        responses=[
            [
                ToolUseStart(tool_use_id="tu_1", name=name),
                ToolUseEvent(tool_use_id="tu_1", name=name, input={}),
                Usage(input_tokens=10, output_tokens=5),
                Done(stop_reason="tool_use"),
            ],
            [TextDelta(text="done"), Usage(input_tokens=20, output_tokens=5), Done("end_turn")],
        ],
    )

    async def handler(**kwargs) -> str:
        return output

    harness._registry.register(ToolSpec(name, "test tool", {"type": "object"}, handler))
    await harness.handle_message("go")
    (result,) = _of(_read_events(harness.log_path), ToolResult)
    return result


@pytest.mark.asyncio
async def test_subagent_error_result_is_flagged(tmp_path):
    failed = await _tool_turn_result(tmp_path / "failed", "subagent", "Error: unknown agent")
    assert (failed.content, failed.is_error) == ("Error: unknown agent", True)

    ok = await _tool_turn_result(tmp_path / "ok", "subagent", "All tasks finished. Error: none")
    assert (ok.content, ok.is_error) == ("All tasks finished. Error: none", False)


@pytest.mark.asyncio
async def test_model_subagent_call_launches_child_under_its_tool_use_id(tmp_path, monkeypatch):
    """A model-issued ``subagent`` call goes through dispatch, which injects the launch scope."""
    tasks = [{"agent": "default", "prompt": "look around", "tier": "light"}]
    harness = _make_harness(
        tmp_path,
        responses=[
            [
                ToolUseStart(tool_use_id="tu_sub", name="subagent"),
                ToolUseEvent(tool_use_id="tu_sub", name="subagent", input={"tasks": tasks}),
                Usage(input_tokens=10, output_tokens=5),
                Done(stop_reason="tool_use"),
            ],
            [TextDelta(text="done"), Usage(input_tokens=20, output_tokens=5), Done("end_turn")],
        ],
    )

    async def child_loop(**kwargs):
        yield AgentIterationStart(index=0)
        yield AgentTextDelta(text="child report", request_id="child-request")
        yield AgentTurnComplete(stop_reason="end_turn")

    monkeypatch.setattr("archie_agent.agents.create_llm_client", lambda *args: object())
    monkeypatch.setattr("archie_agent.agents.run_loop", child_loop)
    await harness.handle_message("delegate")

    events = _read_events(harness.log_path)
    (call,) = [e for e in _of(events, ToolCall) if e.scope is None]
    assert (call.name, call.input) == ("subagent", {"tasks": tasks})
    child = [e for e in _of(events, TurnComplete) if e.scope == "tu_sub"]
    assert [e.subagent_index for e in child] == [0]
    (result,) = [e for e in _of(events, ToolResult) if e.tool_use_id == "tu_sub"]
    assert result.is_error is False and "child report" in result.content


@pytest.mark.asyncio
async def test_legacy_task_tool_name_is_not_registered(tmp_path):
    """``task`` is reserved for Archie's own task concept; only ``subagent`` delegates."""
    harness = _make_harness(tmp_path, responses=[])
    assert harness._registry.get("task") is None
    assert "task" not in [tool["name"] for tool in harness._registry.to_tool_config()]


@pytest.mark.asyncio
async def test_tool_result_bytes_count_utf8_bytes(tmp_path):
    # 7 characters, 10 UTF-8 bytes ("é" is 2, "✓" is 3).
    result = await _tool_turn_result(tmp_path, "probe", "héllo ✓")
    assert (result.result_bytes, result.result_lines, result.is_error) == (10, 1, False)


_IGNORE_SIGTERM = (
    "import signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)\n"
)


@pytest.mark.asyncio
async def test_interrupt_kills_tool_process_that_ignores_sigterm(tmp_path):
    harness = _make_harness(tmp_path, responses=[])
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _IGNORE_SIGTERM,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        # The child reports once SIGTERM is ignored, so the signal can't race the handler.
        assert await asyncio.wait_for(proc.stdout.readline(), 10) == b"ready\n"
        harness._on_proc_start(proc)

        harness.interrupt()

        # SIGTERM is ignored; only the scheduled SIGKILL (after a 2 s grace) ends it.
        assert await asyncio.wait_for(proc.wait(), 10) == -signal.SIGKILL
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def _sent_user_texts(harness) -> list[str]:
    return [
        block.text
        for call in harness._llm.calls
        for turn in call["messages"]
        if turn.role == "user"
        for block in turn.content
        if hasattr(block, "text")
    ]


@pytest.mark.asyncio
async def test_a_plugin_command_reaches_the_model_expanded_and_is_logged_as_typed(tmp_path):
    harness = _make_harness(tmp_path, responses=[[Done(stop_reason="end_turn")]])

    await harness.handle_message("/task write the report")

    assert _sent_user_texts(harness) == [
        "The user ran the `/task` command. Load the `task` skill and follow it with this "
        "request, verbatim:\n\nwrite the report"
    ]
    events = _read_events(tmp_path / "test-session-001.jsonl")
    assert [e.content for e in _of(events, UserMessage)] == ["/task write the report"]


@pytest.mark.asyncio
async def test_a_message_that_is_not_a_plugin_command_is_sent_as_typed(tmp_path):
    harness = _make_harness(
        tmp_path,
        responses=[[Done(stop_reason="end_turn")], [Done(stop_reason="end_turn")]],
    )

    await harness.handle_message("/tasks everything")
    await harness.handle_message("/unknown thing")

    assert _sent_user_texts(harness)[0] == "/tasks everything"
    assert "/unknown thing" in _sent_user_texts(harness)
