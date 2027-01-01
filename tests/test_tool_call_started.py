"""A tool call's start time: recorded on ``tool_call`` and carried into the transcript (#130)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import msgspec
from archie_agent.event_factory import EventFactory
from archie_shared.events import ToolCall, UserMessage
from archie_shared.transcript import TranscriptBuilder

OLD_TOOL_CALL = {
    "type": "tool_call",
    "id": "c1",
    "turn": 1,
    "iteration": 1,
    "scope": None,
    "request_id": "r1",
    "tool_use_id": "t1",
    "name": "read",
    "input": {"path": "a.py"},
}


def _factory() -> EventFactory:
    return EventFactory(Path("/tmp/x.jsonl"), "m", None)


def _call(factory: EventFactory, **extra) -> ToolCall:
    return factory.tool_call(
        turn=1, iteration=1, request_id="r1", tool_use_id="t1", name="read", input={}, **extra
    )


def test_the_factory_stamps_the_start_as_now():
    before = datetime.now(UTC)
    call = _call(_factory())
    after = datetime.now(UTC)

    started = datetime.fromisoformat(call.started_at)
    assert started.tzinfo is not None
    assert before <= started <= after


def test_the_factory_keeps_a_given_start():
    call = _call(_factory(), started_at="2027-01-01T00:00:00+00:00")

    assert call.started_at == "2027-01-01T00:00:00+00:00"


def test_a_tool_call_from_an_older_log_has_no_start():
    call = msgspec.json.decode(msgspec.json.encode(OLD_TOOL_CALL), type=ToolCall)

    assert call.started_at is None


def _tool_node(started_at: str | None):
    builder = TranscriptBuilder()
    builder.apply(UserMessage(id="u1", turn=1, scope=None, content="go"))
    fields = {key: value for key, value in OLD_TOOL_CALL.items() if key != "type"}
    builder.apply(ToolCall(**fields, started_at=started_at))
    return builder.tools["t1"]


def test_the_transcript_holds_the_start_as_epoch_seconds():
    expected = datetime(2027, 1, 1, 0, 0, 1, 500_000, tzinfo=UTC).timestamp()
    assert _tool_node("2027-01-01T00:00:01.5+00:00").started_at == expected


def test_a_missing_or_unreadable_start_is_none():
    assert _tool_node(None).started_at is None
    assert _tool_node("not a time").started_at is None
