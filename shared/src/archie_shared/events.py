"""Public server-to-client event schema for live delivery and session history."""

from __future__ import annotations

from typing import ClassVar, Literal

import msgspec


class Event(msgspec.Struct, forbid_unknown_fields=True):
    """Base public event with a non-serialized persistence declaration."""

    persist: ClassVar[bool] = False


class PersistedEvent(Event):
    """Base for events that belong in durable session history."""

    persist: ClassVar[bool] = True


class SessionStarted(
    PersistedEvent, tag="session_started", tag_field="type", forbid_unknown_fields=True
):
    id: str
    schema_version: int
    sent_at: str
    model_key: str


class UserMessage(PersistedEvent, tag="user_message", tag_field="type", forbid_unknown_fields=True):
    id: str
    turn: int
    scope: str | None
    content: str
    subagent_index: int | None = None


class IterationStart(
    PersistedEvent, tag="iteration_start", tag_field="type", forbid_unknown_fields=True
):
    id: str
    turn: int
    iteration: int
    scope: str | None
    subagent_index: int | None = None


class TextDelta(Event, tag="text_delta", tag_field="type", forbid_unknown_fields=True):
    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    text: str
    subagent_index: int | None = None


class ReasoningDelta(Event, tag="reasoning_delta", tag_field="type", forbid_unknown_fields=True):
    """Live reasoning text for one block of a request.

    ``index`` is the 0-based ordinal of the block among the reasoning blocks of the request.
    """

    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    index: int
    text: str
    subagent_index: int | None = None


class LLMRequest(PersistedEvent, tag="llm_request", tag_field="type", forbid_unknown_fields=True):
    id: str
    scope: str | None
    turn: int
    iteration: int
    model_key: str
    sent_at: str
    duration_ms: int
    status: Literal["completed", "interrupted", "error", "no_usage"]
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    context_tokens: int
    cost_usd: float
    stop_reason: str | None = None
    error: str | None = None
    subagent_index: int | None = None
    purpose: Literal["conversation", "compaction"] = "conversation"
    # Kiro-backed turns only; absent (and not encoded) for native requests.
    credits: float | msgspec.UnsetType = msgspec.UNSET
    # Kiro-backed turns only (089): Kiro's root context usage, percent of the window measured
    # after a model response. ``context_pct`` is the turn's last figure, ``context_pct_max``
    # its highest, ``context_samples`` the number of distinct figures; all three are unset
    # when the turn saw none. ``kiro_requests`` is ``len(turn_completion.requestIds)``.
    context_pct: float | msgspec.UnsetType = msgspec.UNSET
    context_pct_max: float | msgspec.UnsetType = msgspec.UNSET
    context_samples: int | msgspec.UnsetType = msgspec.UNSET
    kiro_requests: int | msgspec.UnsetType = msgspec.UNSET


class CompactionStart(
    PersistedEvent, tag="compaction_start", tag_field="type", forbid_unknown_fields=True
):
    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    reason: Literal["manual", "threshold", "cold_cache"]
    tokens_before: int
    estimated_next_request_cost_usd: float | None
    model_key: str
    sent_at: str
    subagent_index: int | None = None


class CompactionComplete(
    PersistedEvent, tag="compaction_complete", tag_field="type", forbid_unknown_fields=True
):
    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    reason: Literal["manual", "threshold", "cold_cache"]
    status: Literal["success", "failure", "interrupted"]
    tokens_before: int
    tokens_after: int | None
    cost_saved_usd: float
    duration_ms: int
    error: str | None
    summary: str | None
    debug: str = ""
    subagent_index: int | None = None
    estimated_next_request_cost_usd: float | None = None
    skills_loaded: list[str] = []


class ContextCompacted(
    PersistedEvent, tag="context_compacted", tag_field="type", forbid_unknown_fields=True
):
    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    reason: Literal["manual", "threshold", "cold_cache"]
    summary: str
    model_key: str
    tokens_before: int
    tokens_after: int
    duration_ms: int
    debug: str
    subagent_index: int | None = None


class ToolCall(PersistedEvent, tag="tool_call", tag_field="type", forbid_unknown_fields=True):
    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    tool_use_id: str
    name: str
    input: dict[str, object]
    subagent_index: int | None = None
    started_at: str | None = None
    """When the call started (ISO-8601 UTC); absent in logs written before issue #130."""


class ToolResultImage(msgspec.Struct, forbid_unknown_fields=True):
    """Metadata for an image returned in a tool result. Image bytes are never persisted."""

    format: str
    width: int
    height: int
    bytes: int
    source: str = ""


class ToolResult(PersistedEvent, tag="tool_result", tag_field="type", forbid_unknown_fields=True):
    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    tool_use_id: str
    content: str
    is_error: bool
    duration_ms: int = 0
    result_bytes: int = 0
    result_lines: int = 0
    subagent_index: int | None = None
    images: list[ToolResultImage] = msgspec.field(default_factory=list)


class AssistantMessage(
    PersistedEvent, tag="assistant_message", tag_field="type", forbid_unknown_fields=True
):
    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    content: str
    interrupted: bool
    subagent_index: int | None = None


class AssistantReasoning(
    PersistedEvent, tag="assistant_reasoning", tag_field="type", forbid_unknown_fields=True
):
    """Display text of one completed (or interrupted) reasoning block.

    The durable copy of a request's ``reasoning_delta`` events. Opaque provider data
    (signatures, encrypted content) is never recorded.
    """

    id: str
    turn: int
    iteration: int
    scope: str | None
    request_id: str
    index: int
    content: str
    interrupted: bool = False
    subagent_index: int | None = None


class TurnComplete(
    PersistedEvent, tag="turn_complete", tag_field="type", forbid_unknown_fields=True
):
    id: str
    turn: int
    scope: str | None
    stop_reason: str
    subagent_index: int | None = None


class TurnError(PersistedEvent, tag="turn_error", tag_field="type", forbid_unknown_fields=True):
    id: str
    turn: int
    scope: str | None
    message: str
    subagent_index: int | None = None


class TurnInterrupted(
    PersistedEvent, tag="turn_interrupted", tag_field="type", forbid_unknown_fields=True
):
    id: str
    turn: int
    scope: str | None
    subagent_index: int | None = None


class Handshake(Event, tag="handshake", tag_field="type", forbid_unknown_fields=True):
    id: str
    protocol_version: int
    session_id: str


class QuestionOption(msgspec.Struct, forbid_unknown_fields=True):
    """One choice offered by a pending question."""

    label: str
    description: str = ""


class PendingQuestion(msgspec.Struct, forbid_unknown_fields=True):
    """The question a root ``question`` tool call is waiting on (live state only).

    ``id`` is the tool call's ``tool_use_id``; ``recommended`` is a 0-based option index.
    """

    id: str
    question: str
    options: list[QuestionOption]
    recommended: int | None = None


type SessionState = Literal["idle", "working", "blocked", "done", "error"]


class SessionStatus(Event, tag="session_status", tag_field="type", forbid_unknown_fields=True):
    """Live session status.

    ``state`` follows the OSC 7501 vocabulary. ``blocked`` currently always means a pending
    question, carried in ``question``. ``context_pct`` is Kiro's latest root context usage
    (percent of the window, measured after a model response); it is unset, and not
    encoded, for native sessions and before Kiro reports a value (089).
    """

    id: str
    model_key: str
    git_branch: str
    state: SessionState = "idle"
    question: PendingQuestion | None = None
    context_pct: float | msgspec.UnsetType = msgspec.UNSET


class ErrorNotice(Event, tag="error_notice", tag_field="type", forbid_unknown_fields=True):
    id: str
    kind: str
    message: str


type SessionEvent = (
    SessionStarted
    | UserMessage
    | IterationStart
    | TextDelta
    | ReasoningDelta
    | LLMRequest
    | CompactionStart
    | CompactionComplete
    | ContextCompacted
    | ToolCall
    | ToolResult
    | AssistantMessage
    | AssistantReasoning
    | TurnComplete
    | TurnError
    | TurnInterrupted
    | Handshake
    | SessionStatus
    | ErrorNotice
)


def encode_event(event: Event) -> str:
    return msgspec.json.encode(event).decode("utf-8")


def decode_event(raw: str | bytes, *, persisted: bool = False) -> SessionEvent:
    event = msgspec.json.decode(raw, type=SessionEvent)
    if persisted and not event.persist:
        raise ValueError(f"event {type(event).__name__} is live-only")
    return event
