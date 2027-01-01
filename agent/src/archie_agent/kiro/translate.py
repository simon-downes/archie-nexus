"""Translate Kiro ACP ``session/update`` notifications into canonical Archie events (077).

Pure: the caller supplies each update's receive time, and the translator returns the
events to emit in order. Segment rules follow D12, tool mapping D9/D10/D28, subagent
scope D11, images D26 and accounting D2.
"""

from __future__ import annotations

import base64
import binascii
import io
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import msgspec
from archie_shared.events import CompactionComplete, CompactionStart, Event, LLMRequest
from archie_shared.types import ImageBlock
from ulid import ULID

from archie_agent.event_factory import EventFactory
from archie_agent.kiro.agent_files import tier_of

log = logging.getLogger(__name__)

ARCHIE_TITLE_PREFIX = "@archie/"
SKILL_TOOL_ID = "disclose_context"
NO_COMPLETION_ERROR = "no turn_completion from Kiro"
# Kiro's first context figure after a compaction, before the real one (091 D8).
PLACEHOLDER_CONTEXT_PCT = 20.0


def _kiro_meta(update: dict) -> dict:
    meta = update.get("_meta")
    if not isinstance(meta, dict):
        return {}
    kiro = meta.get("kiro")
    return kiro if isinstance(kiro, dict) else {}


def context_pct(update: dict) -> float | None:
    """Kiro's root context usage from a ``session/update`` ``update``, or None (089 D6).

    Counts ``session_info_update`` frames of kind ``context_usage`` with a numeric
    ``usagePercentage`` and no ``agentSubtaskId``.
    """
    if update.get("sessionUpdate") != "session_info_update":
        return None
    meta = _kiro_meta(update)
    if meta.get("kind") != "context_usage" or meta.get("agentSubtaskId"):
        return None
    value = meta.get("usagePercentage")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


@dataclass(frozen=True)
class Summarization:
    """One Kiro compaction frame: ``kind`` is ``started``, ``completed`` or ``failed`` (091)."""

    kind: str
    summary: str | None = None
    reason: str | None = None  # ``error`` or ``canceled`` for a failed compaction
    subtask: str | None = None  # ``agentSubtaskId`` for a subagent's compaction


_SUMMARIZATION_KINDS = {
    "summarization_started": "started",
    "summarization_completed": "completed",
    "summarization_failed": "failed",
}


def summarization(update: dict) -> Summarization | None:
    """The compaction frame in a ``session/update`` ``update``, or None (091 D6).

    Kiro sends ``session_info_update`` with ``_meta.kiro.kind`` ``summarization_started``
    (automatic compaction only), ``summarization_completed`` (with the summary) or
    ``summarization_failed``.
    """
    if update.get("sessionUpdate") != "session_info_update":
        return None
    meta = _kiro_meta(update)
    kind = _SUMMARIZATION_KINDS.get(meta.get("kind"))
    if kind is None:
        return None
    detail = meta.get("summarization") if isinstance(meta.get("summarization"), dict) else {}
    summary_obj = detail.get("summary") if isinstance(detail.get("summary"), dict) else {}
    summary = summary_obj.get("conversationSummary") or meta.get("conversationSummary")
    reason = meta.get("reason") or detail.get("reason")
    return Summarization(
        kind,
        summary if isinstance(summary, str) and summary else None,
        reason if isinstance(reason, str) else None,
        meta.get("agentSubtaskId") or None,
    )


class RootContext:
    """Root context figures with Kiro's post-compaction placeholder dropped (091 D8).

    After a root ``summarization_completed``, Kiro reports exactly 20 % (twice) before the
    real figure. ``feed`` drops those frames until a frame with another value arrives.
    """

    def __init__(self) -> None:
        self._armed = False

    def feed(self, update: dict) -> float | None:
        """The root context percentage in ``update``, or None (also for a placeholder)."""
        info = summarization(update)
        if info is not None:
            if info.kind == "completed" and info.subtask is None:
                self._armed = True
            return None
        pct = context_pct(update)
        if pct is None:
            return None
        if self._armed:
            if pct == PLACEHOLDER_CONTEXT_PCT:
                return None
            self._armed = False
        return pct


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


@dataclass
class _Tool:
    """A tool call the translator has seen, with its mapping."""

    kind: str  # "archie" | "skill" | "subagent" | "other" | "internal"
    scope: str | None
    name: str = ""
    input: dict = field(default_factory=dict)
    started: float = 0.0
    iteration: int = 0
    request_id: str = ""
    done: bool = False


@dataclass
class _Compaction:
    """An automatic Kiro compaction that has started and not yet ended (091 D7)."""

    request_id: str
    iteration: int
    started: float


@dataclass
class _Scope:
    factory: EventFactory
    opened: bool = False
    iteration: int = -1
    request_id: str = ""
    text: str = ""  # current segment text not yet in an assistant_message
    flushed: bool = False  # an assistant_message was written in this iteration
    result_written: bool = False  # a tool_result was written in this iteration
    had_text: bool = False  # any text in this iteration
    boundary: bool = False  # the next text or tool call opens a new iteration
    ended: bool = False
    reasoning: str = ""  # current thought text not yet in an assistant_reasoning
    reasoning_index: int = 0  # ordinal of the next reasoning block in this iteration (139 D11)


class TurnTranslator:
    """Per-turn state machine from ACP updates to canonical events."""

    def __init__(self, log_path: Path, model_key: str, turn: int) -> None:
        self._log_path = log_path
        self._model_key = model_key
        self.turn = turn
        self._scopes: dict[str | None, _Scope] = {}
        self._tools: dict[str, _Tool] = {}
        self._subtasks: dict[str, str] = {}  # agentSubtaskId -> dispatch toolCallId
        self.completion: dict | None = None
        self._context_last: float | None = None  # root context figures this turn (089 D5)
        self._context_max: float | None = None
        self._context_seen: set[float] = set()
        self._context = RootContext()
        self._compactions: dict[str | None, _Compaction] = {}

    # -- scopes and segments ---------------------------------------------------

    def _scope(self, scope: str | None) -> _Scope:
        state = self._scopes.get(scope)
        if state is None:
            factory = EventFactory(
                self._log_path,
                self._model_key,
                None,
                scope=scope,
                subagent_index=None if scope is None else 0,
            )
            state = self._scopes[scope] = _Scope(factory)
        return state

    def _scope_of(self, update: dict) -> str | None:
        subtask = _kiro_meta(update).get("agentSubtaskId")
        if not subtask:
            return None
        scope = self._subtasks.get(subtask)
        if scope is None:
            log.warning("Kiro update for unknown subagent %s; logging it at root", subtask)
        return scope

    def _flush(self, state: _Scope, out: list[Event], *, interrupted: bool = False) -> None:
        if not state.text:
            return
        out.append(
            state.factory.assistant_message(
                turn=self.turn,
                iteration=state.iteration,
                request_id=state.request_id,
                content=state.text,
                interrupted=interrupted,
            )
        )
        state.text = ""
        state.flushed = True

    def _flush_reasoning(
        self, state: _Scope, out: list[Event], *, interrupted: bool = False
    ) -> None:
        """Write pending thought text as one reasoning block (139 D12).

        Sets neither ``flushed`` nor ``had_text``: reasoning alone doesn't end a segment.
        """
        if not state.reasoning:
            return
        out.append(
            state.factory.assistant_reasoning(
                turn=self.turn,
                iteration=state.iteration,
                request_id=state.request_id,
                index=state.reasoning_index,
                content=state.reasoning,
                interrupted=interrupted,
            )
        )
        state.reasoning = ""
        state.reasoning_index += 1

    def _open(self, state: _Scope, out: list[Event]) -> None:
        """Open iteration 0, or the next iteration once a boundary was reached."""
        if state.opened and not state.boundary:
            return
        self._flush_reasoning(state, out)
        self._flush(state, out)
        state.opened = True
        state.iteration += 1
        state.request_id = str(ULID())
        state.flushed = state.result_written = state.had_text = state.boundary = False
        state.reasoning_index = 0
        out.append(state.factory.iteration_start(turn=self.turn, iteration=state.iteration))

    def _thought(self, scope: str | None, text: str, out: list[Event]) -> None:
        state = self._scope(scope)
        # Text before the thought ends its message, so text after it opens a new
        # iteration through the ``flushed`` rule (139 D17).
        self._flush(state, out)
        if state.result_written:
            state.boundary = True
        self._open(state, out)
        state.reasoning += text
        out.append(
            state.factory.reasoning_delta(
                turn=self.turn,
                iteration=state.iteration,
                request_id=state.request_id,
                index=state.reasoning_index,
                text=text,
            )
        )

    def _text(self, scope: str | None, text: str, out: list[Event]) -> None:
        state = self._scope(scope)
        self._flush_reasoning(state, out)
        if state.flushed or state.result_written:
            # Text after this iteration's assistant_message or a tool result needs a
            # fresh request key, or the TUI drops its deltas (D12).
            state.boundary = True
        self._open(state, out)
        state.text += text
        state.had_text = True
        out.append(
            state.factory.text_delta(
                turn=self.turn, iteration=state.iteration, request_id=state.request_id, text=text
            )
        )

    # -- feed ------------------------------------------------------------------

    def feed(self, update: dict, at: float) -> list[Event]:
        """Translate one ``session/update`` ``update`` object received at ``at``."""
        out: list[Event] = []
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            text = content.get("text") if isinstance(content, dict) else None
            if text:
                self._text(self._scope_of(update), text, out)
        elif kind == "agent_thought_chunk":
            content = update.get("content") or {}
            text = content.get("text") if isinstance(content, dict) else None
            if text:
                self._thought(self._scope_of(update), text, out)
        elif kind in ("tool_call", "tool_call_update"):
            self._tool_update(update, at, out)
        elif kind == "session_info_update":
            meta = _kiro_meta(update)
            if meta.get("kind") == "turn_completion" and not meta.get("agentSubtaskId"):
                self.completion = meta
            info = summarization(update)
            if info is not None:
                self._summarization(info, self._scope_of(update), at, out)
            pct = self._context.feed(update)
            if pct is not None:
                self._context_last = pct
                self._context_max = (
                    pct if self._context_max is None else max(self._context_max, pct)
                )
                self._context_seen.add(pct)
        return out

    def tool_name(self, call_id: str) -> str | None:
        """The Archie tool name of a tool call this turn, or None (091 D10)."""
        tool = self._tools.get(call_id)
        return tool.name if tool is not None and tool.kind == "archie" else None

    def tool_input(self, call_id: str) -> dict | None:
        """The input of an Archie tool call this turn (its first ``rawInput``), or None."""
        tool = self._tools.get(call_id)
        return tool.input if tool is not None and tool.kind == "archie" else None

    # -- automatic compaction (091 D7) -------------------------------------------

    def _summarization(
        self, info: Summarization, scope: str | None, at: float, out: list[Event]
    ) -> None:
        state = self._scope(scope)
        if info.kind == "started":
            if scope not in self._compactions:
                self._start_compaction(state, at, out)
            return
        compaction = self._compactions.pop(scope, None)
        if compaction is None:
            # Kiro sent no ``started`` frame: write the start now, and don't leave it open.
            compaction = self._start_compaction(state, at, out)
            del self._compactions[scope]
        if info.kind == "completed":
            self._end_compaction(state, compaction, "success", None, info.summary, at, out)
        elif info.reason == "canceled":
            error = "Kiro compaction was cancelled"
            self._end_compaction(state, compaction, "interrupted", error, None, at, out)
        else:
            error = f"Kiro compaction failed: {info.reason or 'unknown error'}"
            self._end_compaction(state, compaction, "failure", error, None, at, out)

    def _start_compaction(self, state: _Scope, at: float, out: list[Event]) -> _Compaction:
        self._flush_reasoning(state, out)
        self._flush(state, out)
        compaction = _Compaction(str(ULID()), max(state.iteration, 0), at)
        self._compactions[state.factory.scope] = compaction
        out.append(
            CompactionStart(
                id=str(ULID()),
                turn=self.turn,
                iteration=compaction.iteration,
                scope=state.factory.scope,
                request_id=compaction.request_id,
                reason="threshold",
                tokens_before=0,  # Kiro reports no tokens
                estimated_next_request_cost_usd=None,
                model_key=self._model_key,
                sent_at=_iso(at),
                subagent_index=state.factory.subagent_index,
            )
        )
        return compaction

    def _end_compaction(
        self,
        state: _Scope,
        compaction: _Compaction,
        status: str,
        error: str | None,
        summary: str | None,
        at: float,
        out: list[Event],
    ) -> None:
        out.append(
            CompactionComplete(
                id=str(ULID()),
                turn=self.turn,
                iteration=compaction.iteration,
                scope=state.factory.scope,
                request_id=compaction.request_id,
                reason="threshold",
                status=status,
                tokens_before=0,
                tokens_after=None,
                cost_saved_usd=0.0,
                duration_ms=max(0, round((at - compaction.started) * 1000)),
                error=error,
                summary=summary,
                subagent_index=state.factory.subagent_index,
            )
        )
        # Kiro continues with a fresh model request after a compaction.
        state.boundary = True

    def _classify(self, update: dict, at: float) -> _Tool:
        meta = _kiro_meta(update)
        title = update.get("title") or ""
        raw = update.get("rawInput") if isinstance(update.get("rawInput"), dict) else {}
        scope = self._scope_of(update)
        if meta.get("kind") == "agent-subtask":
            # Workers have no subagent tool, so dispatches always come from the root.
            subtask = meta.get("agentSubtaskId")
            if subtask:
                self._subtasks[subtask] = update["toolCallId"]
            name = raw.get("name", "")
            task = {"agent": name, "prompt": raw.get("prompt", "")}
            tier = tier_of(name) if isinstance(name, str) else None
            if tier is not None:
                task["tier"] = tier  # the same task input shape as native (095 D12)
            return _Tool("subagent", None, "subagent", {"tasks": [task]}, at)
        if title in ("Tool Load", "Subagent Response") or "tool_ids" in raw:
            return _Tool("internal", scope)
        if meta.get("toolId") == SKILL_TOOL_ID:
            return _Tool("skill", scope, "skill", {"name": raw.get("name", "")}, at)
        if title.startswith(ARCHIE_TITLE_PREFIX):
            name = title.removeprefix(ARCHIE_TITLE_PREFIX)
            return _Tool("archie", scope, name, dict(raw), at)
        name = meta.get("toolId") or title or "unknown"
        log.warning("Unmapped Kiro tool call %r (%s); logging it as is", name, update["toolCallId"])
        return _Tool("other", scope, str(name), dict(raw), at)

    def _tool_update(self, update: dict, at: float, out: list[Event]) -> None:
        call_id = update.get("toolCallId")
        if not call_id:
            return
        tool = self._tools.get(call_id)
        if tool is None:
            tool = self._tools[call_id] = self._classify(update, at)
            if tool.kind == "internal":
                state = self._scope(tool.scope)
                if state.had_text:
                    state.boundary = True
            else:
                self._start_tool(call_id, tool, out)
        if tool.kind == "internal" or tool.done:
            return
        status = update.get("status")
        if status in ("completed", "failed"):
            self._end_tool(call_id, tool, update, at, out)

    def _start_tool(self, call_id: str, tool: _Tool, out: list[Event]) -> None:
        state = self._scope(tool.scope)
        self._flush_reasoning(state, out)
        if state.result_written:
            state.boundary = True
        self._open(state, out)
        self._flush(state, out)
        tool.iteration = state.iteration
        tool.request_id = state.request_id
        out.append(
            state.factory.tool_call(
                turn=self.turn,
                iteration=tool.iteration,
                request_id=tool.request_id,
                tool_use_id=call_id,
                name=tool.name,
                input=tool.input,
                # The clock ``duration_ms`` is measured on (``_write_result``).
                started_at=_iso(tool.started),
            )
        )

    def _end_tool(
        self, call_id: str, tool: _Tool, update: dict, at: float, out: list[Event]
    ) -> None:
        failed = update.get("status") == "failed"
        raw_output = update.get("rawOutput")
        content = _result_text(update)
        images: tuple[ImageBlock, ...] = ()
        if isinstance(raw_output, dict):
            images = _images(raw_output.get("imageBase64Urls"))
        if tool.kind == "subagent":
            child = self._scopes.get(call_id)
            if child is not None and not child.ended:
                self._end_scope(child, out, "cancelled" if failed else "end_turn", content)
        self._write_result(call_id, tool, content, failed, at, out, images)

    def _write_result(
        self,
        call_id: str,
        tool: _Tool,
        content: str,
        is_error: bool,
        at: float,
        out: list[Event],
        images: tuple[ImageBlock, ...] = (),
    ) -> None:
        tool.done = True
        state = self._scope(tool.scope)
        out.append(
            state.factory.tool_result(
                turn=self.turn,
                iteration=tool.iteration,
                request_id=tool.request_id,
                tool_use_id=call_id,
                content=content,
                is_error=is_error,
                duration_ms=max(0, round((at - tool.started) * 1000)),
                result_bytes=len(content.encode("utf-8")),
                result_lines=len(content.splitlines()),
                images=images,
            )
        )
        if state.iteration == tool.iteration:
            state.result_written = True

    def _end_scope(
        self,
        state: _Scope,
        out: list[Event],
        stop_reason: str | None,
        error: str | None = None,
    ) -> None:
        """Flush a scope's reasoning and text and write its terminal event (children only)."""
        state.ended = True
        interrupted = stop_reason == "cancelled"
        self._flush_reasoning(state, out, interrupted=interrupted)
        self._flush(state, out, interrupted=interrupted)
        if state.factory.scope is None:
            return
        if stop_reason == "cancelled":
            out.append(state.factory.turn_interrupted(turn=self.turn))
        elif stop_reason is None:
            out.append(state.factory.turn_error(turn=self.turn, message=error or "subagent failed"))
        else:
            out.append(state.factory.turn_complete(turn=self.turn, stop_reason=stop_reason))

    # -- finish ----------------------------------------------------------------

    def finish(
        self,
        *,
        stop_reason: str | None,
        error: str | None,
        sent_at: float,
        at: float,
        price: Callable[[float], float],
    ) -> list[Event]:
        """Close the turn: open tools and scopes, the ``llm_request``, the root terminal.

        Exactly one of ``stop_reason`` (the ``session/prompt`` result) and ``error``
        (a JSON-RPC error or Kiro exit) is set.
        """
        out: list[Event] = []
        cancelled = stop_reason == "cancelled"
        # First, so every compaction ends before its scope's terminal event (091 D7).
        for scope, compaction in list(self._compactions.items()):
            # Not ``error``: that parameter still carries the turn's own failure.
            ended = "Turn ended during the compaction"
            self._end_compaction(
                self._scope(scope), compaction, "interrupted", ended, None, at, out
            )
        self._compactions.clear()
        for call_id, tool in self._tools.items():
            if tool.kind != "internal" and not tool.done:
                reason = (
                    "Tool call was cancelled" if cancelled else "Tool call ended without a result"
                )
                if tool.kind == "subagent":
                    child = self._scopes.get(call_id)
                    if child is not None and not child.ended:
                        self._end_scope(child, out, "cancelled" if cancelled else None, error)
                self._write_result(call_id, tool, reason, True, at, out)
        for scope, state in self._scopes.items():
            if scope is not None and not state.ended:
                self._end_scope(state, out, "cancelled" if cancelled else None, error)
        root = self._scope(None)
        self._end_scope(root, out, stop_reason, error)
        out.append(self._llm_request(stop_reason, error, sent_at, at, price))
        if cancelled:
            out.append(root.factory.turn_interrupted(turn=self.turn))
        elif stop_reason is None:
            out.append(root.factory.turn_error(turn=self.turn, message=error or "Kiro turn failed"))
        else:
            out.append(root.factory.turn_complete(turn=self.turn, stop_reason=stop_reason))
        return out

    def credits(self) -> float:
        """Credits Kiro reported for this turn (0 without a ``turn_completion``)."""
        if self.completion is None:
            return 0.0
        total = 0.0
        for summary in self.completion.get("promptTurnSummaries") or ():
            if isinstance(summary, dict) and summary.get("unit") == "credit":
                try:
                    total += float(summary.get("usage") or 0)
                except (TypeError, ValueError):
                    continue
        return total

    def _llm_request(
        self,
        stop_reason: str | None,
        error: str | None,
        sent_at: float,
        at: float,
        price: Callable[[float], float],
    ) -> LLMRequest:
        completion = self.completion
        wall_ms = max(0, round((at - sent_at) * 1000))
        if completion is None:
            credits, cost, status, duration = 0.0, 0.0, "no_usage", wall_ms
            error = error or NO_COMPLETION_ERROR
        else:
            credits = self.credits()
            cost = price(credits)
            kiro_status = completion.get("status")
            status = {"success": "completed", "aborted": "interrupted"}.get(kiro_status, "error")
            elapsed = completion.get("elapsedTime")
            duration = int(elapsed) if isinstance(elapsed, (int, float)) else wall_ms
            if status == "error" and error is None:
                error = f"Kiro turn status: {kiro_status}"
        request_ids = completion.get("requestIds") if completion is not None else None
        seen = self._context_last is not None
        return LLMRequest(
            id=str(ULID()),
            scope=None,
            turn=self.turn,
            iteration=0,
            model_key=self._model_key,
            sent_at=_iso(sent_at),
            duration_ms=max(0, duration),
            status=status,
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            context_tokens=0,
            cost_usd=round(cost, 6),
            stop_reason=stop_reason,
            error=error,
            credits=round(credits, 6),
            context_pct=self._context_last if seen else msgspec.UNSET,
            context_pct_max=self._context_max if seen else msgspec.UNSET,
            context_samples=len(self._context_seen) if seen else msgspec.UNSET,
            kiro_requests=len(request_ids) if isinstance(request_ids, list) else msgspec.UNSET,
        )


def _result_text(update: dict) -> str:
    raw = update.get("rawOutput")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        for key in ("response", "message"):
            value = raw.get(key)
            if isinstance(value, str) and value:
                return value
    parts: list[str] = []
    for block in update.get("content") or ():
        inner = block.get("content") if isinstance(block, dict) else None
        if isinstance(inner, dict) and inner.get("type") == "text":
            parts.append(str(inner.get("text", "")))
    return "".join(parts)


def _images(urls: Any) -> tuple[ImageBlock, ...]:
    """Image metadata from ``data:`` URLs (D26); undecodable entries are skipped."""
    if not isinstance(urls, list):
        return ()
    from PIL import Image

    images: list[ImageBlock] = []
    for url in urls:
        if not isinstance(url, str) or not url.startswith("data:") or "," not in url:
            continue
        header, payload = url[5:].split(",", 1)
        mime = header.split(";", 1)[0]
        fmt = mime.removeprefix("image/") or "png"
        try:
            data = base64.b64decode(payload, validate=False)
            with Image.open(io.BytesIO(data)) as img:
                width, height = img.size
        except (binascii.Error, ValueError, OSError):
            log.warning("Cannot decode an image in a Kiro tool result")
            continue
        images.append(ImageBlock(format=fmt, data=data, width=width, height=height))
    return tuple(images)
