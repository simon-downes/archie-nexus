"""Pure construction helpers for canonical session events."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from archie_shared.events import (
    AssistantMessage,
    AssistantReasoning,
    IterationStart,
    LLMRequest,
    ReasoningDelta,
    TextDelta,
    ToolCall,
    ToolResult,
    ToolResultImage,
    TurnComplete,
    TurnError,
    TurnInterrupted,
)
from archie_shared.models import ModelEntry, calculate_cost
from archie_shared.types import ImageBlock
from ulid import ULID

from archie_agent.loop_events import Reasoning, Usage
from archie_agent.loop_events import ReasoningDelta as LoopReasoningDelta


class EventFactory:
    """Create canonical events with immutable model/accounting data.

    Construction is intentionally separate from persistence and delivery. The
    path argument remains accepted for compatibility with existing callers but
    is not accessed.
    """

    def __init__(
        self,
        path: Path,
        model_key: str,
        model: ModelEntry | None,
        scope: str | None = None,
        subagent_index: int | None = None,
    ):
        # ``model`` is None for backends without a token-priced catalog entry (Kiro);
        # those build their own ``LLMRequest`` and must not call ``request()``.
        self.path = path
        self.model_key = model_key
        self.model = model
        self.scope = scope
        self.subagent_index = subagent_index

    def request(
        self,
        *,
        turn: int,
        iteration: int,
        sent_at: str,
        duration_ms: int,
        status: Literal["completed", "interrupted", "error", "no_usage"],
        usage: Usage | None = None,
        stop_reason: str | None = None,
        error: str | None = None,
        request_id: str | None = None,
        purpose: Literal["conversation", "compaction"] = "conversation",
    ) -> LLMRequest:
        if self.model is None:
            raise RuntimeError(f"no token pricing for {self.model_key}; build LLMRequest directly")
        actual_usage = usage
        usage = usage or Usage(0, 0, 0, 0)
        context_tokens = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
        cost = (
            0.0
            if status != "completed" or actual_usage is None
            else calculate_cost(
                self.model.cost,
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_read_tokens,
                usage.cache_write_tokens,
            )
        )
        return LLMRequest(
            id=request_id or str(ULID()),
            scope=self.scope,
            subagent_index=self.subagent_index,
            turn=turn,
            iteration=iteration,
            model_key=self.model_key,
            sent_at=sent_at,
            duration_ms=max(0, duration_ms),
            status=status,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            context_tokens=context_tokens,
            cost_usd=round(cost, 6),
            stop_reason=stop_reason,
            error=error,
            purpose=purpose,
        )

    def iteration_start(self, *, turn: int, iteration: int) -> IterationStart:
        return IterationStart(
            id=str(ULID()),
            turn=turn,
            iteration=iteration,
            scope=self.scope,
            subagent_index=self.subagent_index,
        )

    def text_delta(self, *, turn: int, iteration: int, request_id: str, text: str) -> TextDelta:
        return TextDelta(
            id=str(ULID()),
            turn=turn,
            iteration=iteration,
            scope=self.scope,
            subagent_index=self.subagent_index,
            request_id=request_id,
            text=text,
        )

    def reasoning_delta(
        self, *, turn: int, iteration: int, request_id: str, index: int, text: str
    ) -> ReasoningDelta:
        return ReasoningDelta(
            id=str(ULID()),
            turn=turn,
            iteration=iteration,
            scope=self.scope,
            subagent_index=self.subagent_index,
            request_id=request_id,
            index=index,
            text=text,
        )

    def assistant_reasoning(
        self,
        *,
        turn: int,
        iteration: int,
        request_id: str,
        index: int,
        content: str,
        interrupted: bool = False,
    ) -> AssistantReasoning:
        return AssistantReasoning(
            id=str(ULID()),
            turn=turn,
            iteration=iteration,
            scope=self.scope,
            subagent_index=self.subagent_index,
            request_id=request_id,
            index=index,
            content=content,
            interrupted=interrupted,
        )

    def tool_call(
        self,
        *,
        turn: int,
        iteration: int,
        request_id: str,
        tool_use_id: str,
        name: str,
        input: dict[str, object],
        started_at: str | None = None,
    ) -> ToolCall:
        """A ``tool_call``; ``started_at`` defaults to now, as the call starts."""
        return ToolCall(
            id=str(ULID()),
            turn=turn,
            iteration=iteration,
            scope=self.scope,
            subagent_index=self.subagent_index,
            request_id=request_id,
            tool_use_id=tool_use_id,
            name=name,
            input=input,
            started_at=started_at or datetime.now(UTC).isoformat(),
        )

    def tool_result(
        self,
        *,
        turn: int,
        iteration: int,
        request_id: str,
        tool_use_id: str,
        content: str,
        is_error: bool,
        duration_ms: int,
        result_bytes: int,
        result_lines: int = 0,
        images: tuple[ImageBlock, ...] = (),
    ) -> ToolResult:
        return ToolResult(
            id=str(ULID()),
            turn=turn,
            iteration=iteration,
            scope=self.scope,
            subagent_index=self.subagent_index,
            request_id=request_id,
            tool_use_id=tool_use_id,
            content=content,
            is_error=is_error,
            duration_ms=duration_ms,
            result_bytes=result_bytes,
            result_lines=result_lines,
            images=[
                ToolResultImage(
                    format=i.format,
                    width=i.width,
                    height=i.height,
                    bytes=len(i.data),
                    source=i.source,
                )
                for i in images
            ],
        )

    def assistant_message(
        self,
        *,
        turn: int,
        iteration: int,
        request_id: str,
        content: str,
        interrupted: bool,
    ) -> AssistantMessage:
        return AssistantMessage(
            id=str(ULID()),
            turn=turn,
            iteration=iteration,
            scope=self.scope,
            subagent_index=self.subagent_index,
            request_id=request_id,
            content=content,
            interrupted=interrupted,
        )

    def turn_complete(self, *, turn: int, stop_reason: str) -> TurnComplete:
        return TurnComplete(
            id=str(ULID()),
            turn=turn,
            scope=self.scope,
            subagent_index=self.subagent_index,
            stop_reason=stop_reason,
        )

    def turn_error(self, *, turn: int, message: str) -> TurnError:
        return TurnError(
            id=str(ULID()),
            turn=turn,
            scope=self.scope,
            subagent_index=self.subagent_index,
            message=message,
        )

    def turn_interrupted(self, *, turn: int) -> TurnInterrupted:
        return TurnInterrupted(
            id=str(ULID()),
            turn=turn,
            scope=self.scope,
            subagent_index=self.subagent_index,
        )


def now_utc() -> str:
    return datetime.now(UTC).isoformat()


class ReasoningRecorder:
    """Turn loop reasoning events into public events for one agent scope.

    Streamed text is buffered per ``(request_id, index)`` until its block completes, so a
    turn that ends mid-reasoning can persist the unfinished text with ``interrupted=True``.
    Blocks without display text (Claude's default omitted display) produce no events.
    """

    def __init__(self, factory: EventFactory) -> None:
        self._factory = factory
        # (request_id, index) -> (iteration, streamed text)
        self._pending: dict[tuple[str, int], tuple[int, str]] = {}

    def delta(
        self, event: LoopReasoningDelta, *, turn: int, iteration: int, request_id: str
    ) -> ReasoningDelta | None:
        """Return the public delta for streamed reasoning text, or None when it is empty."""
        if not event.text:
            return None
        key = (request_id, event.index)
        _, text = self._pending.get(key, (iteration, ""))
        self._pending[key] = (iteration, text + event.text)
        return self._factory.reasoning_delta(
            turn=turn,
            iteration=iteration,
            request_id=request_id,
            index=event.index,
            text=event.text,
        )

    def complete(
        self, event: Reasoning, *, turn: int, iteration: int, request_id: str
    ) -> AssistantReasoning | None:
        """Return the persisted event for a finished block, or None when it has no text."""
        _, streamed = self._pending.pop((request_id, event.index), (iteration, ""))
        content = event.block.text or streamed
        if not content:
            return None
        return self._factory.assistant_reasoning(
            turn=turn,
            iteration=iteration,
            request_id=request_id,
            index=event.index,
            content=content,
        )

    def unfinished(self, *, turn: int) -> list[AssistantReasoning]:
        """Return interrupted events for every block that streamed text but never finished."""
        events = [
            self._factory.assistant_reasoning(
                turn=turn,
                iteration=iteration,
                request_id=request_id,
                index=index,
                content=text,
                interrupted=True,
            )
            for (request_id, index), (iteration, text) in self._pending.items()
            if text
        ]
        self._pending.clear()
        return events
