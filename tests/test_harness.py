"""Tests for the AgentHarness — full path from message to wire events + persistence."""

import asyncio
import json
import signal
import sys
import threading

import pytest
from archie_agent.harness import AgentHarness, _shell_result_is_error
from archie_agent.llm._types import (
    Done,
    ReasoningComplete,
    ReasoningDelta,
    TextDelta,
    ToolUseEvent,
    ToolUseStart,
    Usage,
)
from archie_agent.llm.bedrock import _turns_to_bedrock_messages
from archie_agent.llm.fake import FakeLLMClient
from archie_agent.loop_events import (
    IterationStart as AgentIterationStart,
)
from archie_agent.loop_events import (
    ReasoningDelta as AgentReasoningDelta,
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
    AssistantReasoning,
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
from archie_shared.types import ReasoningBlock, TextBlock, ToolUseBlock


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


# --- Reasoning blocks in the native history ---

_FAKE_MODEL_ID = FakeLLMClient.model_id


def _thought(text: str, *, model_id: str = _FAKE_MODEL_ID) -> ReasoningBlock:
    return ReasoningBlock(source="converse", text=text, signature=f"sig-{text}", model_id=model_id)


def _reasoning_tool_request(thought: ReasoningBlock, tool_use_id: str) -> list:
    """A response that reasons, says something, and calls ``probe``."""
    return [
        ReasoningDelta(text=thought.text),
        ReasoningComplete(block=thought),
        TextDelta(text="Let me "),
        TextDelta(text="check."),
        ToolUseStart(tool_use_id=tool_use_id, name="probe"),
        ToolUseEvent(tool_use_id=tool_use_id, name="probe", input={}),
        Usage(input_tokens=10, output_tokens=5),
        Done(stop_reason="tool_use"),
    ]


def _reasoning_answer(thought: ReasoningBlock) -> list:
    return [
        ReasoningComplete(block=thought),
        TextDelta(text="done"),
        Usage(input_tokens=20, output_tokens=5),
        Done(stop_reason="end_turn"),
    ]


def _reasoning_harness(
    tmp_path, responses: list[list], replay: str = "current_turn", **kwargs
) -> AgentHarness:
    """A harness whose model replays reasoning per ``replay`` and has a ``probe`` tool."""
    harness = _make_harness(tmp_path, responses, **kwargs)
    harness.session.model.reasoning_replay = replay

    async def handler(**kwargs) -> str:
        return "probed"

    harness._registry.register(ToolSpec("probe", "test tool", {"type": "object"}, handler))
    return harness


def _reasoning_in(turn) -> list[str]:
    return [block.text for block in turn.content if isinstance(block, ReasoningBlock)]


@pytest.mark.asyncio
async def test_tool_loop_turn_keeps_reasoning_blocks_in_order(tmp_path):
    harness = _reasoning_harness(
        tmp_path,
        [_reasoning_tool_request(_thought("plan"), "tu_1"), _reasoning_answer(_thought("wrap"))],
    )
    await harness.handle_message("go")

    turns = harness.session.turns
    assert [turn.role for turn in turns] == ["user", "assistant", "user", "assistant"]
    assert turns[1].content == [
        _thought("plan"),
        TextBlock(text="Let me check."),
        ToolUseBlock(tool_use_id="tu_1", name="probe", input={}),
    ]
    assert [block.tool_use_id for block in turns[2].content] == ["tu_1"]
    assert turns[3].content == [_thought("wrap"), TextBlock(text="done")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replay", "carrying"),
    [("current_turn", [5, 7]), ("all_turns", [1, 3, 5, 7]), ("none", [])],
)
async def test_two_turn_history_replays_reasoning_per_policy(tmp_path, replay, carrying):
    harness = _reasoning_harness(
        tmp_path,
        [
            _reasoning_tool_request(_thought("a1"), "tu_1"),
            _reasoning_answer(_thought("a2")),
            _reasoning_tool_request(_thought("b1"), "tu_2"),
            _reasoning_answer(_thought("b2")),
        ],
        replay=replay,
    )
    await harness.handle_message("first")
    await harness.handle_message("second")

    messages = _turns_to_bedrock_messages(
        harness.session.turns, reasoning_replay=replay, model_id=_FAKE_MODEL_ID
    )
    assert len(messages) == 8
    assert [
        index
        for index, message in enumerate(messages)
        if any("reasoningContent" in block for block in message["content"])
    ] == carrying


@pytest.mark.asyncio
async def test_earlier_turn_reasoning_is_pruned_at_the_next_user_turn(tmp_path):
    harness = _reasoning_harness(
        tmp_path,
        [
            _reasoning_tool_request(_thought("a1"), "tu_1"),
            _reasoning_answer(_thought("a2")),
            _reasoning_answer(_thought("b")),
        ],
    )
    await harness.handle_message("first")
    await harness.handle_message("second")

    assert [_reasoning_in(turn) for turn in harness.session.turns] == [
        [],
        [],
        [],
        [],
        [],
        ["b"],
    ]
    # Only the reasoning went; the rest of the earlier turn is intact.
    assert harness.session.turns[1].content == [
        TextBlock(text="Let me check."),
        ToolUseBlock(tool_use_id="tu_1", name="probe", input={}),
    ]


@pytest.mark.asyncio
async def test_all_turns_reasoning_survives_the_next_user_turn(tmp_path):
    harness = _reasoning_harness(
        tmp_path,
        [_reasoning_answer(_thought("a")), _reasoning_answer(_thought("b"))],
        replay="all_turns",
    )
    await harness.handle_message("first")
    await harness.handle_message("second")

    assert [_reasoning_in(turn) for turn in harness.session.turns] == [[], ["a"], [], ["b"]]


@pytest.mark.asyncio
async def test_switch_model_prunes_reasoning_from_other_models(tmp_path):
    harness = _reasoning_harness(tmp_path, [_reasoning_answer(_thought("a"))], replay="all_turns")
    await harness.handle_message("first")
    model = harness.session.model

    harness.switch_model("test-model", model, FakeLLMClient(responses=[]))
    assert _reasoning_in(harness.session.turns[1]) == ["a"]

    other = FakeLLMClient(responses=[])
    other.model_id = "other-model"
    harness.switch_model("other", model, other)
    assert harness.session.turns[1].content == [TextBlock(text="done")]


@pytest.mark.asyncio
async def test_interrupt_mid_reasoning_keeps_no_reasoning_block(tmp_path):
    harness = _reasoning_harness(
        tmp_path,
        [
            [
                ReasoningDelta(text="thinking"),
                ReasoningDelta(text=" more"),
                ReasoningComplete(block=_thought("thinking more")),
                TextDelta(text="answer"),
                Done(stop_reason="end_turn"),
            ]
        ],
        delay=0.05,
    )

    async def _interrupt_soon():
        await asyncio.sleep(0.08)
        harness.interrupt()

    interrupter = asyncio.create_task(_interrupt_soon())
    await harness.handle_message("think hard")
    await interrupter

    assert len(_of(_read_events(harness.log_path), TurnInterrupted)) == 1
    assert not any(_reasoning_in(turn) for turn in harness.session.turns)


@pytest.mark.asyncio
async def test_interrupt_during_tool_batch_keeps_the_completed_request_blocks(tmp_path):
    harness = _reasoning_harness(
        tmp_path,
        [_reasoning_tool_request(_thought("plan"), "tu_1"), _reasoning_answer(_thought("x"))],
    )

    async def interrupting_handler(**kwargs) -> str:
        harness.interrupt()
        return "probed"

    harness._registry.register(
        ToolSpec("probe", "test tool", {"type": "object"}, interrupting_handler)
    )
    await harness.handle_message("go")

    turns = harness.session.turns
    assert len(_of(_read_events(harness.log_path), TurnInterrupted)) == 1
    assert [turn.role for turn in turns] == ["user", "assistant", "user"]
    assert turns[1].content == [
        _thought("plan"),
        TextBlock(text="Let me check."),
        ToolUseBlock(tool_use_id="tu_1", name="probe", input={}),
    ]
    assert [block.tool_use_id for block in turns[2].content] == ["tu_1"]


@pytest.mark.asyncio
async def test_max_tokens_after_truncated_tool_call_keeps_no_tool_use(tmp_path):
    harness = _reasoning_harness(
        tmp_path,
        [
            [
                ReasoningComplete(block=_thought("plan")),
                TextDelta(text="partial"),
                ToolUseStart(tool_use_id="tu_1", name="probe"),
                ToolUseEvent(tool_use_id="tu_1", name="probe", input={}, input_truncated=True),
                Usage(input_tokens=10, output_tokens=5),
                Done(stop_reason="max_tokens"),
            ]
        ],
    )
    await harness.handle_message("go")

    assert len(_of(_read_events(harness.log_path), TurnComplete)) == 1
    assert harness.session.turns[-1].role == "assistant"
    assert harness.session.turns[-1].content == [_thought("plan"), TextBlock(text="partial")]


# --- Reasoning events ---


@pytest.mark.asyncio
async def test_reasoning_events_precede_the_assistant_message(tmp_path):
    harness = _reasoning_harness(
        tmp_path,
        [
            [
                ReasoningDelta(text="plan"),
                ReasoningDelta(text=" it"),
                ReasoningComplete(block=_thought("plan it")),
                TextDelta(text="done"),
                Usage(input_tokens=20, output_tokens=5),
                Done(stop_reason="end_turn"),
            ]
        ],
    )
    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())
    await harness.handle_message("go")

    live = ws.parsed_events()
    (text_delta,) = [e for e in live if e["type"] == "text_delta"]
    reasoning = [e for e in live if e["type"] == "reasoning_delta"]
    assert [(e["text"], e["index"]) for e in reasoning] == [("plan", 0), (" it", 0)]
    assert {e["request_id"] for e in reasoning} == {text_delta["request_id"]}

    persisted = _read_events(harness.log_path)
    kinds = [type(e) for e in persisted if isinstance(e, (AssistantReasoning, AssistantMessage))]
    assert kinds == [AssistantReasoning, AssistantMessage]
    (thought,) = _of(persisted, AssistantReasoning)
    (request,) = _of(persisted, LLMRequest)
    assert thought.content == "plan it" and thought.index == 0 and not thought.interrupted
    assert thought.request_id == request.id == text_delta["request_id"]
    assert thought.scope is None and thought.subagent_index is None


@pytest.mark.asyncio
async def test_reasoning_without_display_text_emits_no_events(tmp_path):
    omitted = ReasoningBlock(source="converse", signature="sig", model_id=_FAKE_MODEL_ID)
    harness = _reasoning_harness(tmp_path, [_reasoning_answer(omitted)])
    ws = FakeWebSocket()
    await harness.event_bus.register_client(ws, ())
    await harness.handle_message("go")

    types = {e["type"] for e in ws.parsed_events()}
    assert "reasoning_delta" not in types and "assistant_reasoning" not in types
    assert not _of(_read_events(harness.log_path), AssistantReasoning)


@pytest.mark.asyncio
async def test_streamed_reasoning_text_is_persisted_when_the_block_has_none(tmp_path):
    bare = ReasoningBlock(source="converse", signature="sig", model_id=_FAKE_MODEL_ID)
    harness = _reasoning_harness(
        tmp_path, [[ReasoningDelta(text="streamed"), *_reasoning_answer(bare)]]
    )
    await harness.handle_message("go")

    (thought,) = _of(_read_events(harness.log_path), AssistantReasoning)
    assert thought.content == "streamed"


@pytest.mark.asyncio
async def test_reasoning_cut_off_by_a_completed_request_is_persisted(tmp_path):
    """A request that ends (max_tokens) mid-reasoning still records what streamed."""
    harness = _reasoning_harness(
        tmp_path,
        [
            [
                ReasoningDelta(text="ran out "),
                ReasoningDelta(text="of room"),
                Usage(input_tokens=20, output_tokens=5),
                Done(stop_reason="max_tokens"),
            ]
        ],
    )
    await harness.handle_message("go")

    persisted = _read_events(harness.log_path)
    (thought,) = _of(persisted, AssistantReasoning)
    assert thought.content == "ran out of room" and thought.interrupted is True
    assert persisted.index(thought) < persisted.index(_of(persisted, TurnComplete)[0])
    assert not any(_reasoning_in(turn) for turn in harness.session.turns)


@pytest.mark.asyncio
async def test_interrupt_mid_reasoning_persists_the_streamed_text(tmp_path):
    release = threading.Event()

    class _ThinkingLLM:
        model_id = _FAKE_MODEL_ID

        def stream(self, messages, system, tool_config=None):
            yield ReasoningDelta(text="half a ")
            yield ReasoningDelta(text="thought")
            release.wait(30)
            yield ReasoningComplete(block=_thought("half a thought"))
            yield Done(stop_reason="end_turn")

        def invoke(self, messages, system):
            return ""

    harness = _reasoning_harness(tmp_path, [])
    harness._llm = _ThinkingLLM()

    class _InterruptingSocket(FakeWebSocket):
        async def send_text(self, data: str) -> None:
            await super().send_text(data)
            event = json.loads(data)
            if event["type"] == "reasoning_delta" and event["text"] == "thought":
                harness.interrupt()
                release.set()

    ws = _InterruptingSocket()
    await harness.event_bus.register_client(ws, ())
    try:
        await harness.handle_message("think hard")
    finally:
        release.set()

    persisted = _read_events(harness.log_path)
    (thought,) = _of(persisted, AssistantReasoning)
    assert thought.content == "half a thought" and thought.interrupted is True
    assert persisted.index(thought) < persisted.index(_of(persisted, TurnInterrupted)[0])
    assert not any(_reasoning_in(turn) for turn in harness.session.turns)


@pytest.mark.asyncio
async def test_child_interrupt_mid_reasoning_persists_the_streamed_text(tmp_path, monkeypatch):
    harness = _make_harness(tmp_path, responses=[])

    async def interrupted_child_loop(**kwargs):
        yield AgentIterationStart(index=0)
        yield AgentReasoningDelta(text="half", index=0, request_id="child-request")
        yield AgentTextDelta(text="partial child", request_id="child-request")
        yield AgentTurnInterrupted()

    monkeypatch.setattr("archie_agent.agents.create_llm_client", lambda *args: object())
    monkeypatch.setattr("archie_agent.agents.run_loop", interrupted_child_loop)
    subagent_spec = harness._registry.get("subagent")
    assert subagent_spec is not None

    await subagent_spec.handler(
        tasks=[{"agent": "default", "prompt": "child prompt", "tier": "light"}],
        _launch_scope="task-think",
        _parent_turn=3,
    )

    child = [e for e in _read_events(harness.log_path) if getattr(e, "scope", None) == "task-think"]
    kinds = [type(e) for e in child if not isinstance(e, (UserMessage, LLMRequest))]
    assert kinds[-3:] == [AssistantReasoning, AssistantMessage, TurnInterrupted]
    (thought,) = _of(child, AssistantReasoning)
    assert thought.content == "half" and thought.interrupted is True
    assert thought.request_id == "child-request" and thought.subagent_index == 0
