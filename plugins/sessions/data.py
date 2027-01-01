"""Resolve session IDs to logs and load each log once per exec call.

Every exec call runs in its own subprocess, so ``_LOADED`` lives for exactly one call:
several functions reading the same session in one call parse its log once. Later
analysis functions (``metrics``, ``compare``) are meant to build on :func:`load` too.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from archie_agent.exec.plugin import context, require_read
from archie_shared.session import split_id
from archie_shared.session.index import SessionSummary, read_events, sessions_dir

from .errors import SessionsInputError, SessionsNotFoundError, SessionsPolicyError

CURRENT = "current"
FIRST_PROMPT_CHARS = 300
MAX_CANDIDATES = 10

_LOADED: dict[Path, tuple[tuple[int, int], list]] = {}


def require() -> None:
    """Fail unless the plugin's read policy is enabled."""
    require_read(SessionsPolicyError, "sessions reads are disabled by policy")


def sessions_root() -> Path:
    """The directory holding this home's session logs."""
    return sessions_dir()


def log_paths() -> list[Path]:
    """Every ``*.jsonl`` file in the sessions directory; empty if it is missing."""
    try:
        return sorted(path for path in sessions_root().glob("*.jsonl") if path.is_file())
    except OSError:
        return []


def integer(value: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    """Validate an integer argument (``bool`` is rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise SessionsInputError(f"{name} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise SessionsInputError(f"{name} must be {bounds}, got {value}")
    return value


def current_session_id() -> str | None:
    """The running session's ID, or None outside a session."""
    return context().session_id


def resolve(session_id: Any) -> Path:
    """Return the log for ``"current"``, a full session ID, or a unique ID prefix.

    A prefix may start the full ID (``archie-01m8``) or its ULID suffix (``01m8``) and
    matches case-insensitively. Only filenames are compared, so the input is never
    joined into a path.
    """
    if not isinstance(session_id, str) or not session_id.strip():
        raise SessionsInputError('session_id must be a session ID, an ID prefix or "current"')
    wanted = session_id.strip()
    if wanted.lower() == CURRENT:
        current = current_session_id()
        if not current:
            raise SessionsInputError('"current" needs a running session; pass a session ID')
        wanted = current
    paths = log_paths()
    for path in paths:
        if path.stem == wanted:
            return path
    needle = wanted.lower()
    hits = [
        path
        for path in paths
        if path.stem.lower().startswith(needle) or split_id(path.stem)[1].startswith(needle)
    ]
    if not hits:
        raise SessionsNotFoundError(f"no session log matches {wanted!r}")
    if len(hits) > 1:
        # ULID suffixes sort by time, so reverse order is newest first.
        names = sorted(
            (path.stem for path in hits),
            key=lambda stem: (split_id(stem)[1], stem),
            reverse=True,
        )
        shown = ", ".join(names[:MAX_CANDIDATES])
        more = f" and {len(names) - MAX_CANDIDATES} more" if len(names) > MAX_CANDIDATES else ""
        raise SessionsInputError(
            f"{wanted!r} matches {len(names)} sessions: {shown}{more}; pass more of the ID"
        )
    return hits[0]


def load(path: Path) -> list:
    """Return the log's valid events, parsing it at most once per exec call."""
    try:
        stat = path.stat()
    except OSError as exc:
        raise SessionsNotFoundError(f"session log {path.stem} can't be read: {exc}") from exc
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _LOADED.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    events, error = read_events(path)
    if error:
        raise SessionsNotFoundError(f"session log {path.stem} can't be read: {error}")
    _LOADED[path] = (stamp, events)
    return events


def loaded_size(path: Path) -> int:
    """The size of the log as :func:`load` last read it."""
    return _LOADED[path][0][1]


def clip(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, marked with an ellipsis when cut."""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def summary_dict(summary: SessionSummary) -> dict:
    """A summary as plain JSON-ready data."""
    return {
        "session_id": summary.session_id,
        "workspace": summary.workspace,
        "started_at": summary.started_at.isoformat() if summary.started_at else None,
        "turns": summary.turns,
        "first_prompt": clip(summary.first_prompt, FIRST_PROMPT_CHARS),
        "models": [{"model": model, "turns": turns} for model, turns in summary.models],
        "cost_usd": summary.cost_usd,
        "error": summary.error,
    }
