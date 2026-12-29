"""OpenAI Responses API client for OpenAI models on Amazon Bedrock (bedrock-runtime)."""

import copy
import hashlib
import json
import logging
import re
import time
from collections.abc import Generator
from typing import Any

from archie_shared.models import normalize_responses_usage
from archie_shared.types import ReasoningBlock, TextBlock, ToolResultBlock, ToolUseBlock
from aws_bedrock_token_generator import provide_token
from botocore.credentials import CredentialProvider, Credentials
from botocore.session import Session
from openai import BedrockOpenAI
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseFailedEvent,
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseFunctionCallArgumentsDoneEvent,
    ResponseFunctionToolCall,
    ResponseIncompleteEvent,
    ResponseOutputItemAddedEvent,
    ResponseOutputItemDoneEvent,
    ResponseReasoningItem,
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseReasoningTextDeltaEvent,
    ResponseTextDeltaEvent,
)

from archie_agent.llm._images import data_url, text_with_image_note
from archie_agent.llm._reasoning import ReplayPolicy, replayable
from archie_agent.llm._types import (
    Done,
    ReasoningComplete,
    ReasoningDelta,
    StreamEvent,
    TextDelta,
    ToolUseEvent,
    ToolUseStart,
    Usage,
)
from archie_agent.prompt import SystemPrompt, flatten_system_prompt
from archie_agent.session import Turn

log = logging.getLogger(__name__)
_CACHE_OPTIONS = {"mode": "explicit", "ttl": "30m"}
_MARKER = {"mode": "explicit"}
_ENCRYPTED_INCLUDE = "reasoning.encrypted_content"
_SUMMARY_REQUEST = {"summary": "auto"}
# Words in a 4xx error that point at the reasoning features (D9). "include" covers an
# endpoint that rejects the encrypted-content include. "item with id" and "persisted"
# match the error for a replayed item the endpoint can't resolve
# ("Item with id 'rs_…' not found. Items are not persisted when `store` is false").
_REASONING_ERROR_WORDS = (
    "reasoning",
    "summary",
    "encrypted",
    "verif",
    "include",
    "item with id",
    "persisted",
)


def runtime_base_url(region: str) -> str:
    """Return the bedrock-runtime OpenAI-compatible base URL.

    bedrock-runtime accepts cross-Region inference profile IDs (``global.`` /
    ``us.``); the SDK's default bedrock-mantle endpoint only accepts bare IDs.
    """
    return f"https://bedrock-runtime.{region}.amazonaws.com/openai/v1"


class _StoredBedrockCredentialProvider(CredentialProvider):
    """Read Archie-managed credentials, falling back to the AWS chain."""

    METHOD = "archie"

    def load(self) -> Credentials | None:
        from archie_agent.host_config import get_credential

        credential = get_credential("bedrock")
        if credential and credential.aws_access_key_id and credential.aws_secret_access_key:
            return Credentials(
                credential.aws_access_key_id,
                credential.aws_secret_access_key,
                credential.aws_session_token,
            )
        return Session().get_credentials()


def _prompt_sections(system: SystemPrompt | str) -> tuple[str, str | None]:
    if isinstance(system, SystemPrompt):
        dynamic = system.dynamic_system.text if system.dynamic_system else None
        return system.static_system.text, dynamic or None
    return flatten_system_prompt(system), None


def _function_call(block: ToolUseBlock) -> dict[str, Any]:
    return {
        "type": "function_call",
        "call_id": block.tool_use_id,
        "name": block.name,
        "arguments": json.dumps(block.input),
    }


def _function_call_output(block: ToolResultBlock, can_see: bool) -> dict[str, Any]:
    content = block.content if can_see else text_with_image_note(block)
    output = f"Tool error: {content}" if block.is_error else content
    parts: list[dict[str, Any]] = [{"type": "input_text", "text": output}]
    if can_see:
        parts.extend(
            {"type": "input_image", "image_url": data_url(image), "detail": "auto"}
            for image in block.images
        )
    return {"type": "function_call_output", "call_id": block.tool_use_id, "output": parts}


def _reasoning_item(block: ReasoningBlock) -> dict[str, Any]:
    return {
        "type": "reasoning",
        "id": block.item_id,
        "summary": [{"type": "summary_text", "text": text} for text in block.summary],
        "encrypted_content": block.encrypted,
    }


def _assistant_items(turn: Turn, can_see: bool) -> list[dict[str, Any]]:
    """Translate one assistant turn's blocks in stream order.

    Text accumulates until a reasoning item or function call follows it, so a
    turn without reasoning keeps its single message item ahead of its calls.
    Reasoning blocks without encrypted content are skipped.
    """
    items: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    text_parts: list[str] = []

    def flush_text() -> None:
        if text_parts:
            # Responses input messages use plain assistant content for prior
            # model text. input_text is only valid for user/developer input.
            items.append({"role": "assistant", "content": "".join(text_parts)})
            text_parts.clear()

    for block in turn.content:
        match block:
            case TextBlock(text=text) if text:
                text_parts.append(text)
            case ReasoningBlock(encrypted=encrypted) if encrypted:
                flush_text()
                items.append(_reasoning_item(block))
            case ToolUseBlock():
                flush_text()
                items.append(_function_call(block))
            case ToolResultBlock():
                results.append(_function_call_output(block, can_see))
    flush_text()
    return items + results


def _turns_to_responses_input(
    turns: list[Turn],
    can_see: bool = False,
    *,
    reasoning_replay: ReplayPolicy = "none",
    model_id: str = "",
) -> list[dict[str, Any]]:
    """Translate neutral turns to typed Responses input items.

    Tool-result images become ``input_image`` data-URL parts of the
    ``function_call_output`` when the model can see; otherwise the result text
    carries a note that image content was omitted.

    Reasoning items are sent back in stream order, unmodified, when
    ``reasoning_replay`` covers their turn, ``model_id`` wrote them and they carry
    encrypted content.

    Args:
        turns: Conversation history.
        can_see: Whether the model accepts images.
        reasoning_replay: The model's ``reasoning_replay`` catalog value.
        model_id: The client's provider model id.

    Returns:
        Responses input items, without the developer message.
    """
    items: list[dict[str, Any]] = []
    for turn in replayable(turns, reasoning_replay, "responses", model_id):
        if turn.role == "assistant":
            items.extend(_assistant_items(turn, can_see))
            continue
        text_parts: list[str] = []
        calls: list[dict[str, Any]] = []
        results: list[dict[str, Any]] = []
        for block in turn.content:
            match block:
                case TextBlock(text=text) if text:
                    text_parts.append(text)
                case ToolUseBlock():
                    calls.append(_function_call(block))
                case ToolResultBlock():
                    results.append(_function_call_output(block, can_see))
        if text_parts:
            text = "".join(text_parts)
            items.append({"role": turn.role, "content": [{"type": "input_text", "text": text}]})
        items.extend(calls)
        items.extend(results)
    return items


def _tool_config_to_responses(tool_config: list[dict]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": item["name"],
            "description": item.get("description", ""),
            "parameters": item["input_schema"],
            "strict": False,
        }
        for item in tool_config
    ]


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _cacheable_static_text(text: str) -> str:
    return re.sub(r"\n*<agents\.md>.*?</agents\.md>\n*", "\n", text, flags=re.DOTALL)


def prompt_cache_key(system: SystemPrompt | str, tool_config: list[dict] | None = None) -> str:
    """Build a stable key from schema, static prompt, and ordered tools."""
    static, _ = _prompt_sections(system)
    payload = {
        "schema": "v1",
        "static_system": _cacheable_static_text(static),
        "tools": _tool_config_to_responses(tool_config or []),
    }
    digest = hashlib.sha256(_canonical_json(payload).encode()).hexdigest()[:32]
    return f"archie:luna:v1:{digest}"


_prompt_cache_key = prompt_cache_key


def _block_fingerprint(ordinal: int, kind: str, text: str) -> str:
    return hashlib.sha256(
        _canonical_json({"index": ordinal, "kind": kind, "text": text}).encode()
    ).hexdigest()


def _iter_eligible_blocks(items: list[dict[str, Any]]):
    """Yield ``(item_index, ordinal, block_index, kind, text)`` for markable blocks.

    ``ordinal`` counts only user and ``function_call_output`` items (D18). Assistant
    items change shape when reasoning is dropped or text runs merge; these don't, so
    a fingerprint built from the ordinal survives those changes.
    """
    ordinal = -1
    for index, item in enumerate(items):
        if item.get("type") == "function_call_output":
            ordinal += 1
            for block_index, block in enumerate(item.get("output", [])):
                if block.get("type") == "input_text" and block.get("text"):
                    yield index, ordinal, block_index, "tool_result", block["text"]
        elif item.get("role") == "user":
            ordinal += 1
            for block_index, block in enumerate(item.get("content", [])):
                if block.get("type") == "input_text" and block.get("text"):
                    yield index, ordinal, block_index, "user", block["text"]


def _apply_conversation_boundary(items, previous_fingerprint, history_boundary):
    eligible = list(_iter_eligible_blocks(items))
    if not eligible:
        return items, previous_fingerprint
    target = next(
        (
            item
            for item in reversed(eligible)
            if history_boundary is None or item[4] == history_boundary
        ),
        None,
    )
    if target is None:
        return items, previous_fingerprint
    target_fp = _block_fingerprint(target[1], target[3], target[4])
    old = next(
        (
            item
            for item in eligible
            if previous_fingerprint
            and _block_fingerprint(item[1], item[3], item[4]) == previous_fingerprint
        ),
        None,
    )
    if previous_fingerprint and old is None:
        log.warning("Previous Responses conversation cache marker no longer matches history")
    markers = [old] if old is not None and target_fp != previous_fingerprint else []
    markers.append(target)
    for item_index, _, block_index, _, _ in markers:
        item = items[item_index]
        blocks = item["output"] if item.get("type") == "function_call_output" else item["content"]
        blocks[block_index]["prompt_cache_breakpoint"] = copy.deepcopy(_MARKER)
    return items, target_fp


def _developer_message(system, cache_enabled):
    static, dynamic = _prompt_sections(system)
    first = {"type": "input_text", "text": static}
    if cache_enabled:
        first["prompt_cache_breakpoint"] = copy.deepcopy(_MARKER)
    content = [first]
    if dynamic:
        second = {"type": "input_text", "text": dynamic}
        if cache_enabled:
            second["prompt_cache_breakpoint"] = copy.deepcopy(_MARKER)
        content.append(second)
    return {"type": "message", "role": "developer", "content": content}


def _remove_cache_metadata(kwargs):
    fallback = copy.deepcopy(kwargs)
    fallback.pop("prompt_cache_key", None)
    extra = fallback.get("extra_body")
    if isinstance(extra, dict):
        extra.pop("prompt_cache_options", None)
        if not extra:
            fallback.pop("extra_body", None)
    for item in fallback.get("input", []):
        blocks = (
            item.get("output", [])
            if item.get("type") == "function_call_output"
            else item.get("content", [])
        )
        for block in blocks:
            block.pop("prompt_cache_breakpoint", None)
    return fallback


def _is_cache_validation_error(error: Exception) -> bool:
    return _is_client_error(error) and any(
        word in str(error).lower() for word in ("cache", "breakpoint", "prompt_cache")
    )


def _is_client_error(error: Exception) -> bool:
    """Whether ``error`` carries a 4xx HTTP status."""
    response = getattr(error, "response", None)
    status = getattr(error, "status_code", None) or getattr(response, "status_code", None)
    return isinstance(status, int) and 400 <= status < 500


def _is_reasoning_rejection(error: Exception) -> bool:
    """Whether ``error`` is a 4xx that points at the reasoning features (D9)."""
    lowered = str(error).lower()
    return _is_client_error(error) and any(word in lowered for word in _REASONING_ERROR_WORDS)


def _add_reasoning_fields(kwargs: dict[str, Any], replay: ReplayPolicy, summary: bool) -> None:
    """Ask for encrypted reasoning when it is replayed, and for summaries when wanted.

    Args:
        kwargs: Request kwargs, modified in place.
        replay: The effective replay policy (``"none"`` once reasoning is disabled).
        summary: Whether to request reasoning summaries.
    """
    if replay != "none":
        kwargs["include"] = [_ENCRYPTED_INCLUDE]
    if summary:
        kwargs["reasoning"] = copy.deepcopy(_SUMMARY_REQUEST)


def _without_reasoning_features(kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """Return a copy of ``kwargs`` without reasoning items, ``include`` or summary request.

    Returns:
        The stripped copy, or ``None`` when ``kwargs`` carried none of them.
    """
    stripped = copy.deepcopy(kwargs)
    removed = stripped.pop("reasoning", None) is not None
    include = stripped.get("include")
    if include and _ENCRYPTED_INCLUDE in include:
        kept = [value for value in include if value != _ENCRYPTED_INCLUDE]
        if kept:
            stripped["include"] = kept
        else:
            stripped.pop("include")
        removed = True
    items = stripped.get("input", [])
    kept_items = [item for item in items if item.get("type") != "reasoning"]
    if len(kept_items) != len(items):
        stripped["input"] = kept_items
        removed = True
    return stripped if removed else None


class _ReasoningStream:
    """Turn Responses reasoning stream events into reasoning stream events.

    Summary parts after the first are preceded by a blank-line delta, so the live
    text matches the completed block's ``text``.
    """

    def __init__(self, model_id: str):
        self._model_id = model_id
        self._started_parts: set[tuple[str, int]] = set()

    def events(self, event: object) -> list[StreamEvent] | None:
        """Map one SDK event.

        Returns:
            The events to yield, or ``None`` when ``event`` is not about reasoning.
        """
        if isinstance(event, ResponseReasoningSummaryTextDeltaEvent):
            if not event.delta:
                return []
            out: list[StreamEvent] = []
            part = (event.item_id, event.summary_index)
            if part not in self._started_parts:
                self._started_parts.add(part)
                if event.summary_index > 0:
                    out.append(ReasoningDelta(text="\n\n"))
            out.append(ReasoningDelta(text=event.delta))
            return out
        if isinstance(event, ResponseReasoningTextDeltaEvent):
            return [ReasoningDelta(text=event.delta)] if event.delta else []
        if isinstance(event, ResponseOutputItemDoneEvent) and isinstance(
            event.item, ResponseReasoningItem
        ):
            return [ReasoningComplete(block=self._block(event.item))]
        return None

    def _block(self, item: ResponseReasoningItem) -> ReasoningBlock:
        summary = tuple(part.text for part in item.summary)
        # Without a summary, show the raw reasoning text the deltas streamed.
        text = "\n\n".join(summary) or "".join(part.text for part in item.content or ())
        return ReasoningBlock(
            source="responses",
            text=text,
            item_id=item.id,
            summary=summary,
            # Encrypted content is only complete on output_item.done.
            encrypted=item.encrypted_content or "",
            model_id=self._model_id,
        )


def _response_usage(response: Response) -> Usage:
    raw = response.usage
    if raw is None:
        log.warning("Responses API returned no usage for model %s", response.model)
        return Usage(input_tokens=0, output_tokens=0)
    details = raw.input_tokens_details
    input_tokens, output_tokens, cache_read, cache_write = normalize_responses_usage(
        raw.input_tokens,
        raw.output_tokens,
        details.cached_tokens if details else 0,
        details.cache_write_tokens if details else 0,
    )
    return Usage(input_tokens, output_tokens, cache_read, cache_write)


class BedrockOpenAIClient:
    """LLM client for Bedrock models exposed through the Responses API."""

    def __init__(
        self,
        model_id,
        region,
        max_output_tokens=32_768,
        can_cache=False,
        can_see=False,
        reasoning_replay: ReplayPolicy = "none",
        reasoning_summary: bool = False,
    ):
        self.model_id = model_id
        self._region = region
        self.max_output_tokens = max_output_tokens
        self.can_cache = can_cache
        self.can_see = can_see
        self._cache_enabled = can_cache
        self._previous_conversation_fingerprint = None
        self.reasoning_replay: ReplayPolicy = reasoning_replay
        self.reasoning_summary = reasoning_summary
        # Set once the provider rejected the reasoning features (D9).
        self._reasoning_disabled = False
        self.client = BedrockOpenAI(
            aws_region=region,
            base_url=runtime_base_url(region),
            bedrock_token_provider=lambda: provide_token(
                region=region, aws_credentials_provider=_StoredBedrockCredentialProvider()
            ),
            max_retries=2,
        )

    def _request_kwargs(self, messages, system, tool_config, stream, history_boundary):
        cache_enabled = getattr(self, "_cache_enabled", getattr(self, "can_cache", False))
        previous = getattr(self, "_previous_conversation_fingerprint", None)
        reasoning_on = not getattr(self, "_reasoning_disabled", False)
        replay = getattr(self, "reasoning_replay", "none") if reasoning_on else "none"
        items = _turns_to_responses_input(
            messages,
            getattr(self, "can_see", False),
            reasoning_replay=replay,
            model_id=self.model_id,
        )
        if cache_enabled:
            items, fingerprint = _apply_conversation_boundary(items, previous, history_boundary)
            if fingerprint is not None:
                self._previous_conversation_fingerprint = fingerprint
        kwargs = {
            "model": self.model_id,
            "input": [_developer_message(system, cache_enabled), *items],
            "max_output_tokens": self.max_output_tokens,
            "store": False,
        }
        if stream:
            kwargs["stream"] = True
        if tool_config:
            kwargs["tools"] = _tool_config_to_responses(tool_config)
        if cache_enabled:
            kwargs["prompt_cache_key"] = prompt_cache_key(system, tool_config)
            kwargs["extra_body"] = {"prompt_cache_options": copy.deepcopy(_CACHE_OPTIONS)}
        _add_reasoning_fields(
            kwargs, replay, reasoning_on and getattr(self, "reasoning_summary", False)
        )
        return kwargs

    def _create_with_cache_fallback(self, kwargs):
        try:
            return self.client.responses.create(**kwargs)
        except Exception as error:
            enabled = getattr(self, "_cache_enabled", getattr(self, "can_cache", False))
            if enabled and _is_cache_validation_error(error):
                log.warning("Responses cache validation failed; retrying without cache metadata")
                self._cache_enabled = False
                return self.client.responses.create(**_remove_cache_metadata(kwargs))
            stripped = (
                _without_reasoning_features(kwargs) if _is_reasoning_rejection(error) else None
            )
            if stripped is None:
                raise
            # Retry once without reasoning; keep it off only if that works (D9).
            response = self.client.responses.create(**stripped)
            log.warning("Reasoning features rejected, disabling them for this client: %s", error)
            self._reasoning_disabled = True
            return response

    def stream(
        self, messages, system, tool_config=None, history_boundary=None
    ) -> Generator[StreamEvent]:
        kwargs = self._request_kwargs(messages, system, tool_config, True, history_boundary)
        start = time.time()
        calls_seen = False
        calls = {}
        item_calls = {}
        reasoning = _ReasoningStream(self.model_id)
        usage_emitted = False
        done_emitted = False
        response_stream = self._create_with_cache_fallback(kwargs)
        try:
            for event in response_stream:
                if (reasoning_events := reasoning.events(event)) is not None:
                    yield from reasoning_events
                elif isinstance(event, ResponseTextDeltaEvent):
                    if event.delta:
                        yield TextDelta(event.delta)
                elif isinstance(event, ResponseOutputItemAddedEvent) and isinstance(
                    event.item, ResponseFunctionToolCall
                ):
                    item = event.item
                    calls[item.call_id] = {"name": item.name, "arguments": ""}
                    if item.id:
                        item_calls[item.id] = item.call_id
                    calls_seen = True
                    yield ToolUseStart(item.call_id, item.name)
                elif isinstance(event, ResponseFunctionCallArgumentsDeltaEvent):
                    call_id = item_calls.get(event.item_id, event.item_id)
                    if call_id in calls:
                        calls[call_id]["arguments"] += event.delta
                elif isinstance(event, ResponseFunctionCallArgumentsDoneEvent):
                    call_id = item_calls.get(event.item_id, event.item_id)
                    calls.setdefault(call_id, {"name": event.name, "arguments": ""})[
                        "arguments"
                    ] = event.arguments
                    try:
                        data = json.loads(event.arguments) if event.arguments else {}
                        truncated = False
                    except json.JSONDecodeError:
                        data, truncated = {}, True
                    yield ToolUseEvent(call_id, calls[call_id]["name"], data, truncated)
                elif isinstance(event, ResponseCompletedEvent | ResponseIncompleteEvent):
                    if not usage_emitted:
                        yield _response_usage(event.response)
                        usage_emitted = True
                    if isinstance(event, ResponseIncompleteEvent):
                        detail = event.response.incomplete_details
                        reason = detail.reason if detail else None
                        stop_reason = (
                            "max_tokens" if reason == "max_output_tokens" else "incomplete"
                        )
                    else:
                        stop_reason = "tool_use" if calls_seen else "end_turn"
                    yield Done(stop_reason)
                    done_emitted = True
                elif isinstance(event, ResponseFailedEvent):
                    error = event.response.error
                    raise RuntimeError(error.message if error else "Responses API request failed")
        finally:
            response_stream.close()
        if not usage_emitted:
            yield Usage(0, 0)
        if not done_emitted:
            yield Done("tool_use" if calls_seen else "end_turn")
        log.info(
            "Bedrock Responses request complete",
            extra={
                "model": self.model_id,
                "region": self._region,
                "duration_s": round(time.time() - start, 2),
                "tool_calls": len(calls),
            },
        )

    def invoke(self, messages, system, tool_config=None, history_boundary=None) -> str:
        response = self._create_with_cache_fallback(
            self._request_kwargs(messages, system, tool_config, False, history_boundary)
        )
        return response.output_text or ""
