"""Tasks: a first prompt waiting to become a session, plus that session's settings.

A task lives in the orchestrator's ``tasks`` table. Its state is never stored: it is
derived from ``approved_at``, ``session_id`` and the session's record (:data:`TaskState`).
Operators reach tasks through ``/api/tasks``; these structs are what those routes return.
"""

from typing import Literal

import msgspec

TITLE_MAX = 80
"""Characters in a title; it becomes the session name, which has the same limit."""
PROMPT_MAX = 64 * 1024
"""UTF-8 bytes in a prompt."""
MODEL_MAX = 200
"""Characters in a model key."""
TASK_ID_MAX_DIGITS = 18
"""Digits in the longest task id accepted; every such number fits SQLite's 64-bit integers."""

type TaskBackend = Literal["native", "kiro"]
type TaskTier = Literal["light", "standard", "deep"]

type TaskState = Literal[
    "pending",
    "queued",
    "starting",
    "working",
    "blocked",
    "idle",
    "error",
    "stopping",
    "ended",
]
"""``pending``: not approved. ``queued``: approved, no session yet. ``ended``: the session
has a terminal status or no row. Anything else is the live session's status."""


def parse_task_id(value: object) -> int:
    """A task id from ``42``, ``"42"``, ``"T-42"`` or ``"t-42"`` (surrounding spaces allowed).

    A string's number must be 1-18 ASCII digits and an int must be from 1 to 18 digits long,
    so the id can always be looked up; a bool is refused.

    Raises:
        ValueError: For anything else.
    """
    if isinstance(value, str):
        text = value.strip()
        if text[:2] in {"T-", "t-"}:
            text = text[2:]
        if not (text.isascii() and text.isdigit() and len(text) <= TASK_ID_MAX_DIGITS):
            raise ValueError(f"not a task id: {value!r}")
        value = int(text)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"not a task id: {value!r}")
    if not 1 <= value < 10**TASK_ID_MAX_DIGITS:
        raise ValueError(f"not a task id: {value!r}")
    return value


def format_task_id(task_id: int) -> str:
    """How a task id is shown: ``T-42``."""
    return f"T-{task_id}"


class TaskRecord(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """One ``tasks`` row.

    Attributes:
        id: Shown as ``T-<id>``.
        title: 1-80 characters, no control characters; the session's name.
        prompt: Sent verbatim as the session's first user message.
        workspace: Workspace the session starts in.
        created_at: ISO 8601 UTC.
        updated_at: ISO 8601 UTC; every write sets a new value.
        backend: ``native`` or ``kiro``; None means ``global.backend``.
        tier: ``light``, ``standard`` or ``deep``; None means the backend's default.
        model: A model key that overrides the tier; None means use the tier.
        created_by: ``users.user_id`` of the creator, or of the creating session's owner.
        created_from: The creating session's id; None from the operator API.
        untrusted: The creating session had read web, mail or chat content.
        approved_at: When an operator approved it; None while pending.
        approved_by: ``users.user_id`` of that operator.
        session_id: The session started for it; set when the orchestrator claims it.
        started_at: When that session was created.
        last_error: The latest failure acting on the task; cleared on start.
    """

    id: int
    title: str
    prompt: str
    workspace: str
    created_at: str
    updated_at: str
    backend: TaskBackend | None = None
    tier: TaskTier | None = None
    model: str | None = None
    created_by: str | None = None
    created_from: str | None = None
    untrusted: bool = False
    approved_at: str | None = None
    approved_by: str | None = None
    session_id: str | None = None
    started_at: str | None = None
    last_error: str | None = None


class TaskView(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """A task as the API returns it: the row plus its derived state.

    Attributes:
        state: Derived from approval, ``session_id`` and the session record.
        unseen: The session's ``unseen`` flag (a finished turn waiting for review).
        session_status: The session record's status; None without a session record.
        session_error: The session's own error (a failed start), if any.
        undelivered: The session is live, started over 120 s ago and its log holds no
            root user message: the prompt was most likely lost (an orchestrator restart
            before it was sent). Run the task again or send the prompt in the session.
        last_reply: The session's last root assistant reply, read from its log; None
            unless the caller asked for it (the web pages do, D10), or when there is none.

    The other attributes are :class:`TaskRecord`'s.
    """

    id: int
    title: str
    prompt: str
    workspace: str
    created_at: str
    updated_at: str
    state: TaskState
    backend: TaskBackend | None = None
    tier: TaskTier | None = None
    model: str | None = None
    created_by: str | None = None
    created_from: str | None = None
    untrusted: bool = False
    approved_at: str | None = None
    approved_by: str | None = None
    session_id: str | None = None
    started_at: str | None = None
    last_error: str | None = None
    unseen: bool = False
    session_status: str | None = None
    session_error: str | None = None
    undelivered: bool = False
    last_reply: str | None = None
