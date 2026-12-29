"""Request-shape and usage tests for the Bedrock OpenAI Responses adapter."""

import logging
from unittest.mock import MagicMock

import pytest
from archie_agent.llm._types import (
    Done,
    ReasoningComplete,
    ReasoningDelta,
    TextDelta,
    ToolUseEvent,
    ToolUseStart,
    Usage,
)
from archie_agent.llm.bedrock_openai import (
    BedrockOpenAIClient,
    _turns_to_responses_input,
    prompt_cache_key,
    runtime_base_url,
)
from archie_agent.prompt import PromptSection, SystemPrompt
from archie_agent.session import Turn
from archie_shared.types import ReasoningBlock, TextBlock, ToolResultBlock, ToolUseBlock
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseFunctionCallArgumentsDoneEvent,
    ResponseFunctionToolCall,
    ResponseOutputItemAddedEvent,
    ResponseOutputItemDoneEvent,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseReasoningItem,
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseReasoningTextDeltaEvent,
    ResponseTextDeltaEvent,
    ResponseUsage,
)
from openai.types.responses.response_reasoning_item import Content, Summary
from openai.types.responses.response_usage import InputTokensDetails, OutputTokensDetails

MODEL = "openai.gpt-5.6-luna"


def _text_delta(delta: str) -> ResponseTextDeltaEvent:
    return ResponseTextDeltaEvent(
        content_index=0,
        delta=delta,
        item_id="msg_1",
        logprobs=[],
        output_index=0,
        sequence_number=0,
        type="response.output_text.delta",
    )


def _usage(input_tokens: int, output_tokens: int, cached: int, cache_write: int) -> ResponseUsage:
    return ResponseUsage(
        input_tokens=input_tokens,
        input_tokens_details=InputTokensDetails(
            cached_tokens=cached, cache_write_tokens=cache_write
        ),
        output_tokens=output_tokens,
        output_tokens_details=OutputTokensDetails(reasoning_tokens=0),
        total_tokens=input_tokens + output_tokens,
    )


def _response(usage: ResponseUsage | None) -> Response:
    return Response(
        id="resp_1",
        created_at=0.0,
        model="openai.gpt-5.6-luna",
        object="response",
        output=[],
        parallel_tool_calls=False,
        tool_choice="auto",
        tools=[],
        usage=usage,
    )


def _completed(response: Response) -> ResponseCompletedEvent:
    return ResponseCompletedEvent(response=response, sequence_number=0, type="response.completed")


def _function_call_item(call_id: str, item_id: str, name: str) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        arguments="", call_id=call_id, name=name, type="function_call", id=item_id
    )


def _response_stream(events: list):
    class ResponseStream(list):
        pass

    stream = ResponseStream(events)
    stream.close = MagicMock()
    return stream


def _make_client(
    can_cache: bool = False, reasoning_replay: str = "none", reasoning_summary: bool = False
) -> tuple[BedrockOpenAIClient, MagicMock]:
    fake_client = MagicMock()
    client = BedrockOpenAIClient.__new__(BedrockOpenAIClient)
    client.client = fake_client
    client.model_id = MODEL
    client._region = "us-east-1"
    client.max_output_tokens = 32_768
    client.can_cache = can_cache
    client._cache_enabled = can_cache
    client._previous_conversation_fingerprint = None
    client.reasoning_replay = reasoning_replay
    client.reasoning_summary = reasoning_summary
    client._reasoning_disabled = False
    return client, fake_client


def test_stream_text_and_usage_normalizes_billable_input():
    stream = _response_stream(
        [_text_delta("Hello"), _text_delta(" world"), _completed(_response(_usage(100, 20, 30, 5)))]
    )
    client, fake_client = _make_client()
    fake_client.responses.create.return_value = stream
    events = list(client.stream([Turn(role="user", content=[TextBlock(text="hi")])], "system"))
    assert [type(event) for event in events] == [TextDelta, TextDelta, Usage, Done]
    assert events[2].input_tokens == 65
    assert events[2].cache_read_tokens == 30
    assert events[2].cache_write_tokens == 5


def test_cached_input_over_raw_total_is_sanitized():
    response = _response(_usage(20, 5, 30, 5))
    client, _ = _make_client()
    usage = client  # keep construction through the public adapter below
    assert usage
    from archie_agent.llm.bedrock_openai import _response_usage

    normalized = _response_usage(response)
    assert normalized.input_tokens == 20
    assert normalized.cache_read_tokens == 0
    assert normalized.cache_write_tokens == 0


def test_developer_prompt_and_cache_metadata_shape():
    system = SystemPrompt(PromptSection("static"), PromptSection("dynamic"))
    stream = _response_stream([_completed(_response(_usage(10, 2, 0, 0)))])
    client, fake_client = _make_client(can_cache=True)
    fake_client.responses.create.return_value = stream
    list(
        client.stream(
            [Turn(role="user", content=[TextBlock(text="hi")])],
            system,
            tool_config=[{"name": "exec", "description": "run", "input_schema": {}}],
        )
    )
    request = fake_client.responses.create.call_args.kwargs
    assert "instructions" not in request
    assert request["input"][0]["type"] == "message"
    assert request["input"][0]["role"] == "developer"
    assert [block["type"] for block in request["input"][0]["content"]] == [
        "input_text",
        "input_text",
    ]
    assert all(
        block["prompt_cache_breakpoint"] == {"mode": "explicit"}
        for block in request["input"][0]["content"]
    )
    assert request["extra_body"]["prompt_cache_options"] == {"mode": "explicit", "ttl": "30m"}
    assert request["tools"][0]["name"] == "exec"
    assert (
        sum(
            "prompt_cache_breakpoint" in block
            for item in request["input"]
            if item.get("type") == "message"
            for block in item.get("content", [])
        )
        == 2
    )


def test_multi_turn_assistant_history_uses_valid_message_shape():
    stream = _response_stream([_completed(_response(_usage(10, 2, 0, 0)))])
    client, fake_client = _make_client()
    fake_client.responses.create.return_value = stream
    messages = [
        Turn(role="user", content=[TextBlock(text="first")]),
        Turn(role="assistant", content=[TextBlock(text="answer")]),
        Turn(role="user", content=[TextBlock(text="second")]),
    ]

    list(client.stream(messages, "system"))

    request = fake_client.responses.create.call_args.kwargs
    assert request["input"][1] == {
        "role": "user",
        "content": [{"type": "input_text", "text": "first"}],
    }
    assert request["input"][2] == {"role": "assistant", "content": "answer"}
    assert request["input"][3] == {
        "role": "user",
        "content": [{"type": "input_text", "text": "second"}],
    }


def test_stream_maps_function_call_and_never_marks_function_call_item():
    stream = _response_stream(
        [
            ResponseOutputItemAddedEvent(
                item=_function_call_item("call_1", "fc_1", "exec"),
                output_index=0,
                sequence_number=0,
                type="response.output_item.added",
            ),
            ResponseFunctionCallArgumentsDeltaEvent(
                delta='{"command":',
                item_id="fc_1",
                output_index=0,
                sequence_number=0,
                type="response.function_call_arguments.delta",
            ),
            ResponseFunctionCallArgumentsDoneEvent(
                arguments='{"command":"pwd"}',
                item_id="fc_1",
                name="exec",
                output_index=0,
                sequence_number=0,
                type="response.function_call_arguments.done",
            ),
            _completed(_response(_usage(120, 15, 0, 0))),
        ]
    )
    client, fake_client = _make_client(can_cache=True)
    fake_client.responses.create.return_value = stream
    events = list(client.stream([], "system", tool_config=[{"name": "exec", "input_schema": {}}]))
    assert isinstance(events[0], ToolUseStart)
    assert isinstance(events[1], ToolUseEvent)
    request = fake_client.responses.create.call_args.kwargs
    assert all(
        "prompt_cache_breakpoint" not in item
        for item in request["input"]
        if item.get("type") == "function_call"
    )


def test_invoke_uses_same_developer_shape():
    response = _response(_usage(10, 5, 0, 0))
    response.output = [
        ResponseOutputMessage(
            id="msg_1",
            content=[ResponseOutputText(annotations=[], text="answer", type="output_text")],
            role="assistant",
            status="completed",
            type="message",
        )
    ]
    client, fake_client = _make_client(can_cache=True)
    fake_client.responses.create.return_value = response
    assert client.invoke([Turn(role="user", content=[TextBlock(text="q")])], "system") == "answer"
    request = fake_client.responses.create.call_args.kwargs
    assert request["input"][0]["role"] == "developer"
    assert "instructions" not in request
    assert "stream" not in request


def test_cache_key_excludes_model_dynamic_and_agents_but_changes_tools():
    first = SystemPrompt(
        PromptSection("static\n<agents.md>one</agents.md>"), PromptSection("dynamic-one")
    )
    second = SystemPrompt(
        PromptSection("static\n<agents.md>two</agents.md>"), PromptSection("dynamic-two")
    )
    tools = [{"name": "a", "description": "", "input_schema": {}}]
    assert prompt_cache_key(first, tools) == prompt_cache_key(second, tools)
    assert prompt_cache_key(first, tools) != prompt_cache_key(
        first, tools + [{"name": "b", "input_schema": {}}]
    )


def test_cache_validation_retries_without_metadata():
    client, fake_client = _make_client(can_cache=True)
    stream = _response_stream([_completed(_response(_usage(5, 1, 0, 0)))])
    error = RuntimeError("400 invalid prompt cache breakpoint")
    error.status_code = 400
    fake_client.responses.create.side_effect = [error, stream]
    list(client.stream([Turn(role="user", content=[TextBlock(text="hi")])], "system"))
    first, second = fake_client.responses.create.call_args_list
    assert "prompt_cache_key" in first.kwargs
    assert "prompt_cache_key" not in second.kwargs
    assert "extra_body" not in second.kwargs
    assert all(
        "prompt_cache_breakpoint" not in block
        for item in second.kwargs["input"]
        if item.get("type") == "message"
        for block in item.get("content", [])
    )
    assert client._cache_enabled is False


def test_client_targets_bedrock_runtime_for_inference_profiles():
    assert (
        runtime_base_url("us-east-1") == "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
    )
    client = BedrockOpenAIClient("global.openai.gpt-5.6-luna", "us-east-1")
    assert (
        str(client.client.base_url).rstrip("/")
        == "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
    )


# --- Reasoning items (plan 139, M2) ---


def _reasoning_item(
    item_id: str = "rs_1",
    summary: tuple[str, ...] = (),
    encrypted: str | None = None,
    content: tuple[str, ...] = (),
) -> ResponseReasoningItem:
    return ResponseReasoningItem(
        id=item_id,
        summary=[Summary(text=text, type="summary_text") for text in summary],
        content=[Content(text=text, type="reasoning_text") for text in content] or None,
        encrypted_content=encrypted,
        type="reasoning",
    )


def _summary_delta(delta: str, summary_index: int, item_id: str = "rs_1"):
    return ResponseReasoningSummaryTextDeltaEvent(
        delta=delta,
        item_id=item_id,
        output_index=0,
        sequence_number=0,
        summary_index=summary_index,
        type="response.reasoning_summary_text.delta",
    )


def _item_added(item) -> ResponseOutputItemAddedEvent:
    return ResponseOutputItemAddedEvent(
        item=item, output_index=0, sequence_number=0, type="response.output_item.added"
    )


def _item_done(item) -> ResponseOutputItemDoneEvent:
    return ResponseOutputItemDoneEvent(
        item=item, output_index=0, sequence_number=0, type="response.output_item.done"
    )


def _block(item_id: str = "rs_1", encrypted: str = "enc", model_id: str = MODEL) -> ReasoningBlock:
    return ReasoningBlock(
        source="responses",
        text="thought",
        item_id=item_id,
        summary=("thought",),
        encrypted=encrypted,
        model_id=model_id,
    )


def _wire(item_id: str = "rs_1", encrypted: str = "enc") -> dict:
    return {
        "type": "reasoning",
        "id": item_id,
        "summary": [{"type": "summary_text", "text": "thought"}],
        "encrypted_content": encrypted,
    }


def _call(call_id: str) -> dict:
    return {"type": "function_call", "call_id": call_id, "name": "exec", "arguments": "{}"}


def test_stream_captures_reasoning_item_and_summary_parts():
    stream = _response_stream(
        [
            _item_added(_reasoning_item(encrypted="stale")),
            _summary_delta("Plan", 0),
            _summary_delta(" it", 0),
            _summary_delta("Check", 1),
            _summary_delta(" twice", 1),
            _item_done(_reasoning_item(summary=("Plan it", "Check twice"), encrypted="enc-1")),
            _text_delta("answer"),
            _completed(_response(_usage(10, 2, 0, 0))),
        ]
    )
    client, fake_client = _make_client()
    fake_client.responses.create.return_value = stream

    events = list(client.stream([Turn(role="user", content=[TextBlock(text="hi")])], "system"))

    deltas = [event.text for event in events if isinstance(event, ReasoningDelta)]
    assert deltas == ["Plan", " it", "\n\n", "Check", " twice"]
    complete = [event for event in events if isinstance(event, ReasoningComplete)]
    assert complete == [
        ReasoningComplete(
            block=ReasoningBlock(
                source="responses",
                text="Plan it\n\nCheck twice",
                item_id="rs_1",
                summary=("Plan it", "Check twice"),
                encrypted="enc-1",
                model_id=MODEL,
            )
        )
    ]
    assert "".join(deltas) == complete[0].block.text
    assert [type(event) for event in events][-3:] == [TextDelta, Usage, Done]


def test_stream_raw_reasoning_text_streams_and_completes():
    delta = ResponseReasoningTextDeltaEvent(
        content_index=0,
        delta="raw thought",
        item_id="rs_1",
        output_index=0,
        sequence_number=0,
        type="response.reasoning_text.delta",
    )
    stream = _response_stream(
        [
            delta,
            _item_done(_reasoning_item(content=("raw thought",))),
            _completed(_response(_usage(10, 2, 0, 0))),
        ]
    )
    client, fake_client = _make_client()
    fake_client.responses.create.return_value = stream

    events = list(client.stream([Turn(role="user", content=[TextBlock(text="hi")])], "system"))

    assert events[0] == ReasoningDelta(text="raw thought")
    assert isinstance(events[1], ReasoningComplete)
    assert events[1].block.text == "raw thought"
    assert events[1].block.encrypted == ""


def test_translator_replays_current_turn_reasoning_in_stream_order():
    turns = [
        Turn(role="user", content=[TextBlock(text="q")]),
        Turn(
            role="assistant",
            content=[
                _block("rs_1"),
                TextBlock(text="a"),
                TextBlock(text="b"),
                ToolUseBlock("call_1", "exec", {}),
                _block("rs_2"),
                ToolUseBlock("call_2", "exec", {}),
            ],
        ),
        Turn(
            role="user",
            content=[ToolResultBlock("call_1", "one"), ToolResultBlock("call_2", "two")],
        ),
    ]

    items = _turns_to_responses_input(turns, reasoning_replay="current_turn", model_id=MODEL)

    assert items[1:6] == [
        _wire("rs_1"),
        {"role": "assistant", "content": "ab"},
        _call("call_1"),
        _wire("rs_2"),
        _call("call_2"),
    ]
    assert [item["type"] for item in items[6:]] == ["function_call_output"] * 2


def test_translator_replays_only_the_current_turn():
    turns = [
        Turn(role="user", content=[TextBlock(text="q1")]),
        Turn(role="assistant", content=[_block("rs_old"), TextBlock(text="a1")]),
        Turn(role="user", content=[TextBlock(text="q2")]),
        Turn(role="assistant", content=[_block("rs_new"), ToolUseBlock("call_1", "exec", {})]),
        Turn(role="user", content=[ToolResultBlock("call_1", "one")]),
    ]

    items = _turns_to_responses_input(turns, reasoning_replay="current_turn", model_id=MODEL)

    assert [item["id"] for item in items if item.get("type") == "reasoning"] == ["rs_new"]
    assert items[1] == {"role": "assistant", "content": "a1"}


@pytest.mark.parametrize(
    ("block", "policy"),
    [
        (_block(model_id="openai.other-model"), "current_turn"),
        (_block(), "none"),
        (_block(encrypted=""), "current_turn"),
        (ReasoningBlock(source="converse", text="t", signature="s", model_id=MODEL), "all_turns"),
    ],
    ids=["other-model", "policy-none", "no-encrypted-content", "converse-block"],
)
def test_translator_skips_reasoning_it_may_not_replay(block, policy):
    turns = [
        Turn(role="user", content=[TextBlock(text="q")]),
        Turn(
            role="assistant",
            content=[TextBlock(text="a"), block, TextBlock(text="b"), ToolUseBlock("c", "x", {})],
        ),
    ]

    items = _turns_to_responses_input(turns, reasoning_replay=policy, model_id=MODEL)

    assert items[1:] == [
        {"role": "assistant", "content": "ab"},
        {"type": "function_call", "call_id": "c", "name": "x", "arguments": "{}"},
    ]


def test_translator_keeps_message_before_calls_without_reasoning():
    turns = [
        Turn(
            role="assistant",
            content=[
                TextBlock(text="a"),
                ToolUseBlock("call_1", "exec", {}),
                ToolUseBlock("call_2", "exec", {}),
            ],
        )
    ]

    assert _turns_to_responses_input(turns) == [
        {"role": "assistant", "content": "a"},
        _call("call_1"),
        _call("call_2"),
    ]


@pytest.mark.parametrize(
    ("replay", "summary", "include", "reasoning"),
    [
        ("current_turn", True, ["reasoning.encrypted_content"], {"summary": "auto"}),
        ("all_turns", False, ["reasoning.encrypted_content"], None),
        ("none", True, None, {"summary": "auto"}),
        ("none", False, None, None),
    ],
)
def test_request_reasoning_fields_follow_catalog_flags(replay, summary, include, reasoning):
    client, fake_client = _make_client(reasoning_replay=replay, reasoning_summary=summary)
    fake_client.responses.create.return_value = _response_stream([])

    list(client.stream([Turn(role="user", content=[TextBlock(text="hi")])], "system"))

    request = fake_client.responses.create.call_args.kwargs
    assert request.get("include") == include
    assert request.get("reasoning") == reasoning


def _tool_loop_turns() -> list[Turn]:
    return [
        Turn(role="user", content=[TextBlock(text="q")]),
        Turn(role="assistant", content=[_block(), ToolUseBlock("call_1", "exec", {})]),
        Turn(role="user", content=[ToolResultBlock("call_1", "one")]),
    ]


def _has_reasoning(request: dict) -> bool:
    return (
        "include" in request
        or "reasoning" in request
        or any(item.get("type") == "reasoning" for item in request["input"])
    )


def _rejection(message: str, status: int = 400) -> RuntimeError:
    error = RuntimeError(message)
    error.status_code = status
    return error


@pytest.mark.parametrize(
    "message",
    [
        "400 Your organization must be verified to generate reasoning summaries",
        "400 Item with id 'rs_abc' not found. Items are not persisted when `store` is set to "
        "false.",
        "400 Unknown parameter: 'include'.",
    ],
)
def test_reasoning_rejection_retries_once_without_reasoning_and_disables_it(caplog, message):
    client, fake_client = _make_client(reasoning_replay="current_turn", reasoning_summary=True)
    fake_client.responses.create.side_effect = [
        _rejection(message),
        _response_stream([]),
        _response_stream([]),
    ]

    with caplog.at_level(logging.WARNING):
        list(client.stream(_tool_loop_turns(), "system"))
    list(client.stream(_tool_loop_turns(), "system"))

    first, second, third = fake_client.responses.create.call_args_list
    assert _has_reasoning(first.kwargs)
    assert not _has_reasoning(second.kwargs)
    assert not _has_reasoning(third.kwargs)
    assert [item.get("type") for item in second.kwargs["input"][1:]] == [
        None,
        "function_call",
        "function_call_output",
    ]
    assert client._reasoning_disabled is True
    assert "Reasoning features rejected" in caplog.text


def test_reasoning_rejection_raises_the_retry_error_when_retry_fails():
    client, fake_client = _make_client(reasoning_replay="current_turn", reasoning_summary=True)
    retry_error = _rejection("400 something else entirely")
    fake_client.responses.create.side_effect = [
        _rejection("400 invalid encrypted_content"),
        retry_error,
    ]

    with pytest.raises(RuntimeError) as raised:
        list(client.stream(_tool_loop_turns(), "system"))

    assert raised.value is retry_error
    assert fake_client.responses.create.call_count == 2
    assert client._reasoning_disabled is False


@pytest.mark.parametrize(
    ("error", "replay"),
    [
        (_rejection("500 reasoning backend down", status=500), "current_turn"),
        (_rejection("400 bad tool schema"), "current_turn"),
        (_rejection("400 reasoning is not supported"), "none"),
    ],
    ids=["server-error", "unrelated-4xx", "no-reasoning-features-sent"],
)
def test_other_errors_are_raised_without_reasoning_retry(error, replay):
    client, fake_client = _make_client(reasoning_replay=replay)
    fake_client.responses.create.side_effect = [error]

    with pytest.raises(RuntimeError) as raised:
        list(client.stream([Turn(role="user", content=[TextBlock(text="hi")])], "system"))

    assert raised.value is error
    assert fake_client.responses.create.call_count == 1
    assert client._reasoning_disabled is False
