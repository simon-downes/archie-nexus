"""Find one session, or search every session log with the web viewer's query syntax."""

from __future__ import annotations

import asyncio
import re

from archie_agent.exec.plugin import tool
from archie_shared.session.index import SessionIndex, SessionSummary, summarize_events
from archie_shared.session.search import matches, parse_query

from .data import (
    CURRENT,
    current_session_id,
    integer,
    load,
    loaded_size,
    require,
    resolve,
    sessions_root,
    summary_dict,
)
from .errors import SessionsInputError

MAX_LIMIT = 200
SNIPPETS = 3
SNIPPET_CHARS = 160

# Module-level like data._LOADED: it lives for one exec call, and it re-reads only logs
# whose mtime or size changed, so repeated searches in one call parse each log once.
_INDEX = SessionIndex()


@tool(namespace="sessions")
async def find(session_id: str = CURRENT) -> dict:
    """Resolve ``"current"``, a session ID or a unique prefix to one session's summary."""
    require()
    return await asyncio.to_thread(_find, session_id)


def _find(session_id: str) -> dict:
    path = resolve(session_id)
    events = load(path)
    summary = summarize_events(path.stem, events)
    return {
        **summary_dict(summary),
        "current": path.stem == current_session_id(),
        "log_bytes": loaded_size(path),
    }


@tool(namespace="sessions")
async def search(query: str = "", limit: int = 20) -> dict:
    """Search every session log, newest first (syntax as the web session log viewer)."""
    require()
    if not isinstance(query, str):
        raise SessionsInputError("query must be a string")
    limit = integer(limit, "limit", minimum=1, maximum=MAX_LIMIT)
    return await asyncio.to_thread(_search, query, limit)


def _search(query: str, limit: int) -> dict:
    parsed = parse_query(query)
    summaries = _INDEX.summaries(sessions_root())
    found = [summary for summary in summaries if matches(summary, parsed)]
    terms = list(dict.fromkeys((*parsed.phrases, *parsed.words)))
    return {
        "sessions": [
            {**summary_dict(summary), "snippets": snippets(summary, terms)}
            for summary in found[:limit]
        ],
        "total": len(found),
        "notices": list(parsed.notices),
    }


def snippets(summary: SessionSummary, terms: list[str]) -> list[str]:
    """Up to three lower-case excerpts of message text around the first hit of each term."""
    text = summary.search_text
    # The search text starts with the session ID and workspace; excerpt messages only.
    start_of_messages = len(summary.session_id) + len(summary.workspace) + 2
    result = []
    for term in terms[:SNIPPETS]:
        at = text.find(term, start_of_messages)
        if at < 0:
            continue
        start = max(start_of_messages, at - max(0, SNIPPET_CHARS - len(term)) // 2)
        end = min(len(text), start + SNIPPET_CHARS)
        excerpt = re.sub(r"\s+", " ", text[start:end]).strip()
        prefix = "…" if start > start_of_messages else ""
        suffix = "…" if end < len(text) else ""
        result.append(f"{prefix}{excerpt}{suffix}")
    return result
