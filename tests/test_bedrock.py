"""Tests for the Bedrock streaming client with mocked boto3."""

from unittest.mock import MagicMock, patch

import pytest
from archie_agent.llm import BedrockClient, Done, TextDelta, Usage
from archie_agent.llm._types import ReasoningComplete, ReasoningDelta, ToolUseEvent, ToolUseStart
from archie_agent.llm.bedrock import _turns_to_bedrock_messages
from archie_agent.session import Turn
from archie_shared.types import ReasoningBlock, TextBlock, ToolResultBlock, ToolUseBlock


def _make_mock_stream(events: list[dict]):
    """Create a mock EventStream that yields the given events."""
    stream = MagicMock()
    stream.__iter__ = MagicMock(return_value=iter(events))
    stream.close = MagicMock()
    return stream


def test_stream_text_response():
    """Verify stream yields TextDelta, Usage, and Done for a simple text response."""
    mock_events = [
        {"contentBlockStart": {"start": {}, "contentBlockIndex": 0}},
        {"contentBlockDelta": {"delta": {"text": "Hello"}, "contentBlockIndex": 0}},
        {"contentBlockDelta": {"delta": {"text": " world"}, "contentBlockIndex": 0}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {
            "metadata": {
                "usage": {
                    "inputTokens": 100,
                    "outputTokens": 10,
                    "cacheReadInputTokens": 50,
                    "cacheWriteInputTokens": 5,
                }
            }
        },
        {"messageStop": {"stopReason": "end_turn"}},
    ]

    mock_stream = _make_mock_stream(mock_events)

    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.converse_stream.return_value = {
            "ResponseMetadata": {"RequestId": "test-123"},
            "stream": mock_stream,
        }

        client = BedrockClient(model_id="test-model", region="us-east-1", can_cache=True)
        messages = [Turn(role="user", content=[TextBlock(text="hi")], turn_index=1)]

        events = list(client.stream(messages, system="You are helpful."))

    # Should yield: TextDelta("Hello"), TextDelta(" world"), Usage(...), Done(...)
    assert len(events) == 4
    assert isinstance(events[0], TextDelta)
    assert events[0].text == "Hello"
    assert isinstance(events[1], TextDelta)
    assert events[1].text == " world"
    assert isinstance(events[2], Usage)
    assert events[2].input_tokens == 100
    assert events[2].output_tokens == 10
    assert events[2].cache_read_input_tokens == 50
    assert events[2].cache_write_input_tokens == 5
    assert isinstance(events[3], Done)
    assert events[3].stop_reason == "end_turn"

    # Verify stream was closed
    mock_stream.close.assert_called_once()


def test_stream_closes_on_early_exit():
    """Verify EventStream is closed even if consumer stops early (interrupt)."""
    mock_events = [
        {"contentBlockStart": {"start": {}, "contentBlockIndex": 0}},
        {"contentBlockDelta": {"delta": {"text": "Hello"}, "contentBlockIndex": 0}},
        {"contentBlockDelta": {"delta": {"text": " world"}, "contentBlockIndex": 0}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"metadata": {"usage": {"inputTokens": 50, "outputTokens": 5}}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]

    mock_stream = _make_mock_stream(mock_events)

    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.converse_stream.return_value = {
            "ResponseMetadata": {"RequestId": "test-456"},
            "stream": mock_stream,
        }

        client = BedrockClient(model_id="test-model", region="us-east-1", can_cache=True)
        messages = [Turn(role="user", content=[TextBlock(text="hi")], turn_index=1)]

        # Only consume the first event then break (simulating interrupt)
        gen = client.stream(messages, system="test")
        first = next(gen)
        assert isinstance(first, TextDelta)
        gen.close()  # This triggers the finally block

    # Stream must still be closed
    mock_stream.close.assert_called_once()


def test_stream_preserves_converse_cache_counts_separately_from_uncached_input():
    """Converse inputTokens is uncached and may be smaller than cache-read input."""
    mock_events = [
        {
            "metadata": {
                "usage": {
                    "inputTokens": 10,
                    "outputTokens": 2,
                    "cacheReadInputTokens": 20,
                    "cacheWriteInputTokens": 5,
                }
            }
        },
        {"messageStop": {"stopReason": "end_turn"}},
    ]
    mock_stream = _make_mock_stream(mock_events)

    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.converse_stream.return_value = {
            "ResponseMetadata": {},
            "stream": mock_stream,
        }

        client = BedrockClient(model_id="test-model", region="us-east-1")
        events = list(client.stream([], system="test"))

    usage = next(event for event in events if isinstance(event, Usage))
    assert usage.input_tokens == 10
    assert usage.cache_read_tokens == 20
    assert usage.cache_write_tokens == 5


# --- Reasoning (thinking) blocks ---

_MODEL = "test-model"


def _client(mock_boto3, *, replay="current_turn", summary=False) -> tuple[BedrockClient, MagicMock]:
    """A BedrockClient on a mocked boto3 client whose exceptions are real classes."""
    mock_client = MagicMock()
    for name in ("ThrottlingException", "ValidationException", "AccessDeniedException"):
        setattr(mock_client.exceptions, name, type(name, (Exception,), {}))
    mock_boto3.client.return_value = mock_client
    client = BedrockClient(
        model_id=_MODEL,
        region="us-east-1",
        reasoning_replay=replay,
        reasoning_summary=summary,
    )
    return client, mock_client


def _response(events: list[dict] | None = None) -> dict:
    events = events or [{"messageStop": {"stopReason": "end_turn"}}]
    return {"ResponseMetadata": {}, "stream": _make_mock_stream(events)}


def _reasoning(text: str, *, model_id: str = _MODEL, redacted: bytes = b"") -> ReasoningBlock:
    return ReasoningBlock(
        source="converse",
        text=text,
        signature=f"sig-{text}" if not redacted else "",
        redacted=redacted,
        model_id=model_id,
    )


def _replayed(text: str) -> dict:
    return {"reasoningContent": {"reasoningText": {"text": text, "signature": f"sig-{text}"}}}


def _tool_turn(reasoning: ReasoningBlock, tool_use_id: str) -> list[Turn]:
    """An assistant tool call carrying ``reasoning``, then its tool result."""
    return [
        Turn(
            "assistant", [reasoning, TextBlock("checking"), ToolUseBlock(tool_use_id, "exec", {})]
        ),
        Turn("user", [ToolResultBlock(tool_use_id, "ok")]),
    ]


def _reasoning_parts(messages: list[dict]) -> list[list[dict]]:
    """The ``reasoningContent`` blocks of each message."""
    return [[b for b in m["content"] if "reasoningContent" in b] for m in messages]


def test_stream_captures_reasoning_text_and_signature():
    events = [
        {"contentBlockDelta": {"delta": {"reasoningContent": {"text": "Let me"}}}},
        {"contentBlockDelta": {"delta": {"reasoningContent": {"text": " think"}}}},
        {"contentBlockDelta": {"delta": {"reasoningContent": {"signature": "sig-1"}}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"contentBlockStart": {"start": {}, "contentBlockIndex": 1}},
        {"contentBlockDelta": {"delta": {"text": "Checking."}}},
        {"contentBlockStop": {"contentBlockIndex": 1}},
        {
            "contentBlockStart": {
                "start": {"toolUse": {"toolUseId": "tu_1", "name": "exec"}},
                "contentBlockIndex": 2,
            }
        },
        {"contentBlockDelta": {"delta": {"toolUse": {"input": "{}"}}}},
        {"contentBlockStop": {"contentBlockIndex": 2}},
        {"messageStop": {"stopReason": "tool_use"}},
    ]
    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        client, mock_client = _client(mock_boto3)
        mock_client.converse_stream.return_value = _response(events)
        result = list(client.stream([Turn("user", [TextBlock("hi")])], system="s"))

    assert result == [
        ReasoningDelta(text="Let me"),
        ReasoningDelta(text=" think"),
        ReasoningComplete(
            block=ReasoningBlock(
                source="converse", text="Let me think", signature="sig-1", model_id=_MODEL
            )
        ),
        TextDelta(text="Checking."),
        ToolUseStart(tool_use_id="tu_1", name="exec"),
        ToolUseEvent(tool_use_id="tu_1", name="exec", input={}),
        Done(stop_reason="tool_use"),
    ]


def test_stream_captures_redacted_reasoning_without_display_text():
    events = [
        {"contentBlockDelta": {"delta": {"reasoningContent": {"redactedContent": b"opa"}}}},
        {"contentBlockDelta": {"delta": {"reasoningContent": {"redactedContent": b"que"}}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]
    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        client, mock_client = _client(mock_boto3)
        mock_client.converse_stream.return_value = _response(events)
        result = list(client.stream([Turn("user", [TextBlock("hi")])], system="s"))

    assert result == [
        ReasoningComplete(
            block=ReasoningBlock(source="converse", redacted=b"opaque", model_id=_MODEL)
        ),
        Done(stop_reason="end_turn"),
    ]


def test_translator_replays_current_turn_reasoning_in_stream_order():
    turns = [
        Turn("user", [TextBlock("go")]),
        Turn(
            "assistant",
            [
                _reasoning("first"),
                TextBlock("checking"),
                _reasoning("", redacted=b"opaque"),
                ToolUseBlock("tu_1", "exec", {"a": 1}),
            ],
        ),
        Turn("user", [ToolResultBlock("tu_1", "ok")]),
    ]
    messages = _turns_to_bedrock_messages(turns, reasoning_replay="current_turn", model_id=_MODEL)

    assert messages[1] == {
        "role": "assistant",
        "content": [
            _replayed("first"),
            {"text": "checking"},
            {"reasoningContent": {"redactedContent": b"opaque"}},
            {"toolUse": {"toolUseId": "tu_1", "name": "exec", "input": {"a": 1}}},
        ],
    }


def test_translator_skips_earlier_turns_under_current_turn_but_not_all_turns():
    turns = [
        Turn("user", [TextBlock("first")]),
        *_tool_turn(_reasoning("old"), "tu_1"),
        Turn("assistant", [TextBlock("answer")]),
        Turn("user", [TextBlock("second")]),
        *_tool_turn(_reasoning("new"), "tu_2"),
    ]
    current = _turns_to_bedrock_messages(turns, reasoning_replay="current_turn", model_id=_MODEL)
    everything = _turns_to_bedrock_messages(turns, reasoning_replay="all_turns", model_id=_MODEL)
    none = _turns_to_bedrock_messages(turns, reasoning_replay="none", model_id=_MODEL)

    assert _reasoning_parts(current) == [[], [], [], [], [], [_replayed("new")], []]
    assert _reasoning_parts(everything) == [
        [],
        [_replayed("old")],
        [],
        [],
        [],
        [_replayed("new")],
        [],
    ]
    assert all(parts == [] for parts in _reasoning_parts(none))
    # The rest of the earlier assistant message is unchanged.
    assert current[1]["content"] == everything[1]["content"][1:]


def test_translator_skips_reasoning_from_another_model():
    turns = [Turn("user", [TextBlock("go")]), *_tool_turn(_reasoning("x", model_id="other"), "t")]
    messages = _turns_to_bedrock_messages(turns, reasoning_replay="all_turns", model_id=_MODEL)
    assert _reasoning_parts(messages) == [[], [], []]


def test_translator_drops_all_reasoning_from_a_reasoning_final_message():
    turns = [
        Turn("user", [TextBlock("go")]),
        Turn("assistant", [_reasoning("a"), TextBlock("partial"), _reasoning("b")]),
        Turn("user", [TextBlock("more")]),
        Turn("assistant", [_reasoning("only")]),
    ]
    messages = _turns_to_bedrock_messages(turns, reasoning_replay="all_turns", model_id=_MODEL)
    # The reasoning-only message is left out entirely.
    assert messages == [
        {"role": "user", "content": [{"text": "go"}]},
        {"role": "assistant", "content": [{"text": "partial"}]},
        {"role": "user", "content": [{"text": "more"}]},
    ]


def test_translator_skips_reasoning_without_text_signature_or_redacted_data():
    empty = ReasoningBlock(source="converse", model_id=_MODEL)
    turns = [Turn("user", [TextBlock("go")]), *_tool_turn(empty, "tu_1")]
    messages = _turns_to_bedrock_messages(turns, reasoning_replay="current_turn", model_id=_MODEL)
    assert _reasoning_parts(messages) == [[], [], []]


def test_stream_replays_reasoning_in_converse_kwargs():
    turns = [Turn("user", [TextBlock("go")]), *_tool_turn(_reasoning("plan"), "tu_1")]
    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        client, mock_client = _client(mock_boto3)
        mock_client.converse_stream.return_value = _response()
        list(client.stream(turns, system="s"))

    (call,) = mock_client.converse_stream.call_args_list
    assert call.kwargs["messages"][1]["content"][0] == _replayed("plan")


@pytest.mark.parametrize("summary", [True, False])
def test_summary_request_only_for_reasoning_summary_entries(summary):
    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        client, mock_client = _client(mock_boto3, summary=summary)
        mock_client.converse_stream.return_value = _response()
        list(client.stream([Turn("user", [TextBlock("hi")])], system="s"))

    kwargs = mock_client.converse_stream.call_args.kwargs
    if summary:
        assert kwargs["additionalModelRequestFields"] == {
            "thinking": {"type": "adaptive", "display": "summarized"}
        }
    else:
        assert "additionalModelRequestFields" not in kwargs


def _has_reasoning(kwargs: dict) -> bool:
    return "additionalModelRequestFields" in kwargs or any(
        "reasoningContent" in block for m in kwargs["messages"] for block in m["content"]
    )


def test_reasoning_rejection_retries_without_reasoning_and_keeps_it_off():
    turns = [Turn("user", [TextBlock("go")]), *_tool_turn(_reasoning("plan"), "tu_1")]
    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        client, mock_client = _client(mock_boto3, summary=True)
        rejected = mock_client.exceptions.ValidationException(
            "Invalid `signature` in `thinking` block"
        )
        mock_client.converse_stream.side_effect = [rejected, _response(), _response()]
        list(client.stream(turns, system="s"))
        list(client.stream(turns, system="s"))

    first, retry, later = (call.kwargs for call in mock_client.converse_stream.call_args_list)
    assert _has_reasoning(first)
    assert not _has_reasoning(retry)
    assert not _has_reasoning(later)
    # Only the reasoning went; the rest of the message is still sent.
    assert retry["messages"][1]["content"][0] == {"text": "checking"}


def test_reasoning_rejection_raises_the_retry_error_when_the_retry_fails():
    turns = [Turn("user", [TextBlock("go")]), *_tool_turn(_reasoning("plan"), "tu_1")]
    with patch("archie_agent.llm.bedrock.boto3") as mock_boto3:
        client, mock_client = _client(mock_boto3, summary=True)
        validation = mock_client.exceptions.ValidationException
        unrelated = validation("Input is too long for requested model")
        mock_client.converse_stream.side_effect = [validation("thinking is invalid"), unrelated]
        with pytest.raises(validation) as raised:
            list(client.stream(turns, system="s"))

    assert raised.value is unrelated
    assert client._reasoning_disabled is False
