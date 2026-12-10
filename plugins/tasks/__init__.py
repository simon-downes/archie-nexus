"""Archie's control-plane task operations."""

from typing import Any

from archie_agent import local_api
from archie_agent.exec.plugin import tool


async def _call(operation: str, **payload: Any) -> dict:
    return local_api.request("POST", "/tasks", {"op": operation, **payload})


@tool(namespace="tasks")
async def submit(
    title: str,
    request: str,
    brief: str,
    workspace: str | None = None,
    source: str | None = None,
    backend: str | None = None,
    model: str | None = None,
) -> dict:
    """Submit one task from an interactive session."""
    return await _call(
        "submit",
        title=title,
        request=request,
        brief=brief,
        workspace=workspace,
        source=source,
        backend=backend,
        model=model,
    )


@tool(namespace="tasks")
async def list() -> list[dict]:
    """List tasks visible to the current session."""
    return await _call("list")


@tool(namespace="tasks")
async def get(id: int) -> dict:
    """Get one task by numeric ID."""
    return await _call("get", id=id)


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
    """Append one Review entry to the owning task."""
    return await _call("append_review", id=id, review=review)


@tool(namespace="tasks")
async def block(id: int, question: str) -> dict:
    """Block the owning task with a question."""
    return await _call("block", id=id, question=question)


@tool(namespace="tasks")
async def finish(id: int, result: str) -> dict:
    """Finish the owning task with a Result."""
    return await _call("finish", id=id, result=result)
