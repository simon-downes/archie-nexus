"""Pure agent loop — async generator that drives streamed tool turns."""

import asyncio
import contextlib
import inspect
import logging
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from archie_shared.types import ContentBlock, TextBlock, ToolResultBlock, ToolUseBlock

from archie_agent.llm._types import Done, StreamEvent, ToolUseEvent, ToolUseStart
from archie_agent.llm._types import ReasoningComplete as LLMReasoningComplete
from archie_agent.llm._types import ReasoningDelta as LLMReasoningDelta
from archie_agent.llm._types import TextDelta as LLMTextDelta
from archie_agent.llm._types import Usage as LLMUsage
from archie_agent.loop_events import (
    AgentEvent,
    AssistantContent,
    IterationStart,
    Reasoning,
    ReasoningDelta,
    RequestContext,
    RequestFinished,
    TextDelta,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnError,
    TurnInterrupted,
    Usage,
)
from archie_agent.prompt import SystemPrompt

if TYPE_CHECKING:
    from archie_agent.llm import LLMClient
    from archie_agent.session import Turn

log = logging.getLogger(__name__)
_SENTINEL_DONE = object()
_DEFAULT_MAX_ITERATIONS = 100


@dataclass
class PreRequest:
    messages: list["Turn"] | None = None
    error: str | None = None


@dataclass
class _WorkerError:
    msg: str


@dataclass
class _RequestResult:
    # One block per text delta; compaction reads these.
    text_blocks: list[TextBlock] = field(default_factory=list)
    tool_use_blocks: list[ToolUseBlock] = field(default_factory=list)
    # The assistant message in stream order: reasoning, text merged per run of
    # deltas, and tool uses. This is what the next request sends back.
    content: list[ContentBlock] = field(default_factory=list)
    reasoning_count: int = 0
    stop_reason: str | None = None
    usage: Usage | None = None
    interrupted: bool = False
    failed: bool = False
    error_msg: str | None = None


def _latest_history_boundary(messages: list["Turn"]) -> str | None:
    for turn in reversed(messages):
        for block in reversed(turn.content):
            if isinstance(block, TextBlock) and turn.role == "user" and block.text:
                return block.text
            if isinstance(block, ToolResultBlock) and block.content:
                return f"Tool error: {block.content}" if block.is_error else block.content
    return None


async def _execute_tool_batch(
    blocks: list[ToolUseBlock],
    execute_tool: Callable[[ToolUseBlock], Awaitable[ToolResultBlock]],
    interrupt: threading.Event,
    interrupt_async: asyncio.Event | None = None,
) -> AsyncGenerator[tuple[int, ToolResultBlock]]:
    """Execute one model tool batch concurrently and yield completed results.

    Interruption is delivered event-driven via ``interrupt_async`` (set by the
    harness through ``call_soon_threadsafe``); the batch races its workers
    against that event with a single ``asyncio.wait``. The threading ``interrupt``
    is only consulted for the pre-dispatch fast path. Callers that do not supply
    ``interrupt_async`` get a local event that is never set, so a pre-set
    threading event is honored solely by the pre-dispatch check below.
    """

    def cancelled(block: ToolUseBlock) -> ToolResultBlock:
        return ToolResultBlock(tool_use_id=block.tool_use_id, content="cancelled", is_error=True)

    if interrupt.is_set():
        for position, block in enumerate(blocks):
            yield position, cancelled(block)
        return

    if interrupt_async is None:
        interrupt_async = asyncio.Event()

    async def worker(position: int, block: ToolUseBlock) -> tuple[int, ToolResultBlock]:
        try:
            result = execute_tool(block)
            if inspect.isawaitable(result):
                result = await result
            if result.tool_use_id != block.tool_use_id:
                return position, ToolResultBlock(
                    tool_use_id=block.tool_use_id,
                    content=(
                        f"ValueError: tool result ID {result.tool_use_id!r} does not match "
                        f"requested ID {block.tool_use_id!r}"
                    ),
                    is_error=True,
                )
            return position, result
        except asyncio.CancelledError:
            return position, cancelled(block)
        except Exception as error:
            log.warning("execute_tool raised for %s: %s", block.name, error)
            return position, ToolResultBlock(
                tool_use_id=block.tool_use_id,
                content=f"{type(error).__name__}: {error}",
                is_error=True,
            )

    runs = [asyncio.create_task(worker(position, block)) for position, block in enumerate(blocks)]
    run_positions = {run: position for position, run in enumerate(runs)}
    pending: set[asyncio.Task[tuple[int, ToolResultBlock]]] = set(runs)
    emitted: set[int] = set()
    interrupt_wait = asyncio.create_task(interrupt_async.wait())
    try:
        while pending:
            done, _ = await asyncio.wait(
                {*pending, interrupt_wait}, return_when=asyncio.FIRST_COMPLETED
            )

            if interrupt_async.is_set() or interrupt.is_set():
                for run in pending:
                    run.cancel()
                outcomes = await asyncio.gather(*pending, return_exceptions=True)
                for run, outcome in zip(pending, outcomes, strict=True):
                    if isinstance(outcome, tuple):
                        position, result = outcome
                    else:
                        position = run_positions[run]
                        result = cancelled(blocks[position])
                    if position not in emitted:
                        emitted.add(position)
                        yield position, result
                return

            for run in done:
                if run is interrupt_wait or run not in pending:
                    continue
                pending.remove(run)
                position, result = run.result()
                emitted.add(position)
                yield position, result
    finally:
        for run in pending:
            run.cancel()
        await asyncio.gather(*runs, return_exceptions=True)
        interrupt_wait.cancel()
        await asyncio.gather(interrupt_wait, return_exceptions=True)


async def run_loop(
    *,
    messages: "list[Turn]",
    system: SystemPrompt | str,
    llm: "LLMClient",
    interrupt: threading.Event,
    interrupt_async: asyncio.Event | None = None,
    tool_config: list[dict] | None = None,
    execute_tool: Callable[[ToolUseBlock], Awaitable[ToolResultBlock]] | None = None,
    max_iterations: int | None = _DEFAULT_MAX_ITERATIONS,
    turn_cost_limit: float | None = None,
    request_cost_factory: Callable[[Usage], float] | None = None,
    request_context_factory: Callable[[], RequestContext] | None = None,
    before_request: Callable[[list["Turn"], int], Awaitable[PreRequest | None]] | None = None,
) -> AsyncGenerator[AgentEvent | RequestFinished]:
    """Yield AgentEvents by streaming from the LLM client in a tool loop."""
    working_messages: list[Turn] = list(messages)
    iteration = 0
    turn_cost = 0.0
    while max_iterations is None or iteration < max_iterations:
        yield IterationStart(index=iteration)
        if before_request is not None:
            prepared = await before_request(working_messages, iteration)
            if prepared is not None:
                if prepared.error is not None:
                    yield TurnError(error=prepared.error)
                    return
                if prepared.messages is not None:
                    working_messages = list(prepared.messages)
            if interrupt.is_set():
                # An interrupt during pre-request work (e.g. compaction) must not
                # be followed by a conversation request.
                yield TurnInterrupted()
                return
        result = _RequestResult()
        request_context = (
            request_context_factory()
            if request_context_factory
            else RequestContext(request_id="", sent_at=datetime.now(UTC).isoformat())
        )
        started = datetime.now(UTC)
        async for event in stream_once(
            messages=working_messages,
            system=system,
            llm=llm,
            interrupt=interrupt,
            tool_config=tool_config,
            history_boundary=_latest_history_boundary(working_messages),
            result=result,
            request_id=request_context.request_id,
            interrupt_async=interrupt_async,
        ):
            yield event
        if request_context_factory is not None:
            status = (
                "interrupted"
                if result.interrupted
                else "error"
                if result.failed
                else "completed"
                if result.usage is not None
                else "no_usage"
            )
            yield RequestFinished(
                context=request_context,
                duration_ms=max(0, int((datetime.now(UTC) - started).total_seconds() * 1000)),
                status=status,
                usage=result.usage,
                stop_reason=result.stop_reason,
                error=result.error_msg,
            )
        if result.failed:
            yield TurnError(error=result.error_msg or "unknown error")
            return
        if result.interrupted:
            if result.tool_use_blocks and execute_tool:
                # The caller rebuilds history from these events; run_loop ends here.
                for block in result.tool_use_blocks:
                    yield ToolResult(
                        tool_use_id=block.tool_use_id, content="cancelled", is_error=True
                    )
            yield TurnInterrupted()
            return
        yield AssistantContent(blocks=list(result.content))
        has_tool_use = bool(result.tool_use_blocks)
        if result.usage is not None:
            yield result.usage
            if request_cost_factory is not None:
                turn_cost += request_cost_factory(result.usage)
        if turn_cost_limit is not None and turn_cost >= turn_cost_limit:
            yield TurnError(error="turn cost limit exceeded")
            return
        if has_tool_use and result.stop_reason == "tool_use" and execute_tool:
            from archie_agent.session import Turn as TurnType

            working_messages.append(TurnType(role="assistant", content=list(result.content)))
            for block in result.tool_use_blocks:
                yield ToolCall(tool_use_id=block.tool_use_id, name=block.name, input=block.input)
            tool_results: list[ToolResultBlock | None] = [None] * len(result.tool_use_blocks)
            async for position, result_block in _execute_tool_batch(
                result.tool_use_blocks, execute_tool, interrupt, interrupt_async
            ):
                tool_results[position] = result_block
                yield ToolResult(
                    tool_use_id=result_block.tool_use_id,
                    content=result_block.content,
                    is_error=result_block.is_error,
                    duration_ms=result_block.duration_ms,
                    result_lines=result_block.result_lines,
                    result_bytes=result_block.result_bytes,
                    images=result_block.images,
                )
            ordered_results = [
                block
                if block is not None
                else ToolResultBlock(
                    tool_use_id=source.tool_use_id, content="cancelled", is_error=True
                )
                for source, block in zip(result.tool_use_blocks, tool_results, strict=True)
            ]
            working_messages.append(TurnType(role="user", content=ordered_results))
            if interrupt.is_set():
                yield TurnInterrupted()
                return
            iteration += 1
            continue
        yield TurnComplete(stop_reason=result.stop_reason or "end_turn")
        return
    yield TurnError(error="max tool iterations")


async def stream_once(
    *,
    messages: "list[Turn]",
    system: SystemPrompt | str,
    llm: "LLMClient",
    interrupt: threading.Event,
    tool_config: list[dict] | None,
    history_boundary: str | None,
    result: _RequestResult,
    request_id: str,
    interrupt_async: asyncio.Event | None = None,
) -> AsyncGenerator[AgentEvent]:
    """Stream one request while supporting older test doubles.

    The threading ``interrupt`` is seen only when the provider sends an event. When
    ``interrupt_async`` is given, setting it ends the request at once, even while the
    provider sends nothing (a long wait for the first token); the worker thread is
    left to notice ``interrupt`` and close the provider stream on its next event.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[StreamEvent | _WorkerError | object] = asyncio.Queue()
    # Set when this call stops waiting; ``interrupt`` is cleared by the next turn, so
    # an abandoned worker needs its own signal to close the old provider stream.
    stop = threading.Event()

    def _post(item: object) -> None:
        # The loop may be gone once an interrupted request has stopped waiting.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, item)

    def _worker() -> None:
        gen: Generator[StreamEvent] | None = None
        try:
            kwargs = {"messages": messages, "system": system, "tool_config": tool_config}
            try:
                parameters = inspect.signature(llm.stream).parameters
            except (TypeError, ValueError):
                parameters = {}
            if "history_boundary" in parameters:
                kwargs["history_boundary"] = history_boundary
            gen = llm.stream(**kwargs)
            for event in gen:
                if interrupt.is_set() or stop.is_set():
                    gen.close()
                    break
                _post(event)
        except Exception as error:
            log.exception("Stream worker error")
            _post(_WorkerError(f"{type(error).__name__}: {error}"))
        finally:
            _post(_SENTINEL_DONE)

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    current_tool_use_id = ""
    current_tool_name = ""
    interrupt_wait = (
        asyncio.ensure_future(interrupt_async.wait()) if interrupt_async is not None else None
    )
    abandoned = False
    try:
        while True:
            if interrupt_wait is None:
                event = await queue.get()
            else:
                get = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait(
                    {get, interrupt_wait}, return_when=asyncio.FIRST_COMPLETED
                )
                if get not in done:
                    # Interrupted while the provider is silent: stop waiting for it.
                    get.cancel()
                    result.interrupted = True
                    abandoned = True
                    break
                event = get.result()
            if event is _SENTINEL_DONE:
                if interrupt.is_set():
                    result.interrupted = True
                break
            if isinstance(event, _WorkerError):
                result.failed = True
                result.error_msg = event.msg
                while await queue.get() is not _SENTINEL_DONE:
                    pass
                break
            if interrupt.is_set():
                result.interrupted = True
                if interrupt_wait is not None:
                    abandoned = True  # don't wait for a silent provider to close
                    break
                while await queue.get() is not _SENTINEL_DONE:
                    pass
                break
            if isinstance(event, LLMTextDelta):
                result.text_blocks.append(TextBlock(text=event.text))
                if result.content and isinstance(result.content[-1], TextBlock):
                    result.content[-1] = TextBlock(text=result.content[-1].text + event.text)
                else:
                    result.content.append(TextBlock(text=event.text))
                yield TextDelta(text=event.text, request_id=request_id)
            elif isinstance(event, LLMReasoningDelta):
                yield ReasoningDelta(
                    text=event.text, index=result.reasoning_count, request_id=request_id
                )
            elif isinstance(event, LLMReasoningComplete):
                result.content.append(event.block)
                yield Reasoning(
                    block=event.block, index=result.reasoning_count, request_id=request_id
                )
                result.reasoning_count += 1
            elif isinstance(event, ToolUseStart):
                current_tool_use_id, current_tool_name = event.tool_use_id, event.name
            elif isinstance(event, ToolUseEvent):
                block = ToolUseBlock(
                    tool_use_id=event.tool_use_id or current_tool_use_id,
                    name=event.name or current_tool_name,
                    input=event.input,
                )
                result.tool_use_blocks.append(block)
                result.content.append(block)
            elif isinstance(event, LLMUsage):
                result.usage = Usage(
                    input_tokens=event.input_tokens,
                    output_tokens=event.output_tokens,
                    cache_read_tokens=event.cache_read_tokens,
                    cache_write_tokens=event.cache_write_tokens,
                )
            elif isinstance(event, Done):
                result.stop_reason = event.stop_reason
    finally:
        if interrupt_wait is not None:
            interrupt_wait.cancel()
        if abandoned:
            # The worker stops at its next provider event; a daemon thread, so it
            # cannot hold up shutdown, and joining here would block the event loop.
            stop.set()
        else:
            thread.join(timeout=5.0)
            if thread.is_alive():
                log.warning(
                    "Stream worker thread did not exit within 5s (likely blocked on network I/O)"
                )
