"""Fetch a session's raw events, filtered, with long strings truncated."""

from __future__ import annotations

import asyncio
from typing import Any

import msgspec
from archie_agent.exec.plugin import tool
from archie_shared.events import PersistedEvent

from .data import CURRENT, integer, load, require, resolve
from .errors import SessionsInputError

ANY_SCOPE = "any"
MAX_LIMIT = 500


def _event_types() -> frozenset[str]:
    """Every persisted event type tag (``user_message``, ``tool_call``, ...)."""
    found: set[str] = set()
    pending = [PersistedEvent]
    while pending:
        cls = pending.pop()
        pending.extend(cls.__subclasses__())
        tag = cls.__struct_config__.tag
        if isinstance(tag, str):
            found.add(tag)
    return frozenset(found)


@tool(namespace="sessions")
async def events(
    session_id: str = CURRENT,
    type: str | list[str] | None = None,  # noqa: A002 - the event field it filters on
    turn: int | None = None,
    scope: str | None = ANY_SCOPE,
    tool_use_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
    content_chars: int = 500,
) -> dict:
    """Return a session's events in log order, filtered, with long strings truncated."""
    require()
    types = _types(type)
    if turn is not None and (isinstance(turn, bool) or not isinstance(turn, int)):
        raise SessionsInputError("turn must be an integer or None")
    if scope is not None and not isinstance(scope, str):
        raise SessionsInputError('scope must be "any", None (root) or a subagent scope')
    if tool_use_id is not None and not isinstance(tool_use_id, str):
        raise SessionsInputError("tool_use_id must be a string or None")
    limit = integer(limit, "limit", minimum=1, maximum=MAX_LIMIT)
    offset = integer(offset, "offset", minimum=0)
    content_chars = integer(content_chars, "content_chars", minimum=1)
    return await asyncio.to_thread(
        _events, session_id, types, turn, scope, tool_use_id, limit, offset, content_chars
    )


def _types(value: Any) -> frozenset[str] | None:
    if value is None:
        return None
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
        raise SessionsInputError("type must be an event type or a non-empty list of them")
    known = _event_types()
    unknown = sorted(set(values) - known)
    if unknown:
        raise SessionsInputError(
            f"unknown event type {', '.join(unknown)}; known types: {', '.join(sorted(known))}"
        )
    return frozenset(values)


def _events(session_id, types, turn, scope, tool_use_id, limit, offset, content_chars) -> dict:
    path = resolve(session_id)
    matched = [
        event
        for event in load(path)
        if (types is None or event.__struct_config__.tag in types)
        and (turn is None or getattr(event, "turn", None) == turn)
        and (scope == ANY_SCOPE or getattr(event, "scope", None) == scope)
        and (tool_use_id is None or getattr(event, "tool_use_id", None) == tool_use_id)
    ]
    page = matched[offset : offset + limit]
    end = offset + len(page)
    return {
        "session_id": path.stem,
        "events": [_truncate(msgspec.to_builtins(event), content_chars) for event in page],
        "total": len(matched),
        "next_offset": end if end < len(matched) else None,
    }


def _truncate(value: Any, limit: int) -> Any:
    """Cut every string longer than ``limit`` and say how much was cut."""
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return value[:limit] + f"… [{len(value) - limit:,} more characters]"
    if isinstance(value, dict):
        return {key: _truncate(item, limit) for key, item in value.items()}
    if isinstance(value, list):
        return [_truncate(item, limit) for item in value]
    return value
