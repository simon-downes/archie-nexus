"""Archie's autonomous tasks: submit and manage them, and report on the current one.

Every call goes through the agent's local API to the orchestrator, which decides what the
calling session may do: an interactive session submits, resumes and cancels; a task
session reads tasks and writes only its own.
"""

# Annotations stay strings: this module's ``list`` tool shadows the builtin.
from __future__ import annotations

import asyncio
from typing import Any

from archie_agent import local_api
from archie_agent.exec.plugin import tool


async def _call(operation: str, **payload: Any) -> Any:
    return await asyncio.to_thread(
        local_api.request, "POST", "/tasks", {"op": operation, **payload}
    )


@tool(namespace="tasks")
async def submit(
    title: str,
    request: str,
    brief: str,
    workspace: str | None = None,
    source: str | None = None,
    backend: str | None = None,
    model: str | None = None,
    after_id: int | None = None,
) -> dict:
    """Submit one task (interactive sessions only); ``after_id`` makes it wait on a task."""
    payload = {
        "title": title,
        "request": request,
        "brief": brief,
        "workspace": workspace,
        "source": source,
        "backend": backend,
        "model": model,
    }
    if after_id is not None:
        payload["after_id"] = after_id
    return await _call("submit", **payload)


@tool(namespace="tasks")
async def submit_chain(chain: list[dict]) -> list[dict]:
    """Submit tasks that each wait on the one before (interactive sessions only)."""
    return await _call("submit", chain=chain)


@tool(namespace="tasks")
async def list() -> list[dict]:
    """The 50 newest tasks; ``query`` filters and pages through the rest."""
    return await _call("list")


@tool(namespace="tasks")
async def query(
    status: str | list[str] | None = None,
    source: str | None = None,
    text: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """Tasks newest first, filtered by status, exact source and a text search."""
    payload: dict[str, Any] = {"limit": limit, "offset": offset}
    for key, value in (("status", status), ("source", source), ("text", text)):
        if value is not None:
            payload[key] = value
    return await _call("query", **payload)


@tool(namespace="tasks")
async def get(id: int) -> dict:
    """One task by numeric ID (T-42 is 42)."""
    return await _call("get", id=id)


@tool(namespace="tasks")
async def resume(id: int, brief: str | None = None) -> dict:
    """Resume a blocked task, with a revised Brief (interactive sessions only)."""
    payload: dict[str, Any] = {"id": id}
    if brief is not None:
        payload["brief"] = brief
    return await _call("resume", **payload)


@tool(namespace="tasks")
async def cancel(id: int) -> dict:
    """Cancel a task that hasn't ended (interactive sessions only)."""
    return await _call("cancel", id=id)


@tool(namespace="tasks")
async def write_plan(id: int, plan: str) -> dict:
    """Replace the owning task's Plan."""
    return await _call("write_plan", id=id, plan=plan)


@tool(namespace="tasks")
async def append_journal(id: int, journal: str) -> dict:
    """Append one Journal entry to the owning task."""
    return await _call("append_journal", id=id, journal=journal)


@tool(namespace="tasks")
async def append_review(id: int, review: str) -> dict:
    """Append one review round to the owning task."""
    return await _call("append_review", id=id, review=review)


@tool(namespace="tasks")
async def block(id: int, question: str) -> dict:
    """Block the owning task with the question only the user can answer."""
    return await _call("block", id=id, question=question)


@tool(namespace="tasks")
async def finish(id: int, result: str) -> dict:
    """Finish the owning task with its Result."""
    return await _call("finish", id=id, result=result)
