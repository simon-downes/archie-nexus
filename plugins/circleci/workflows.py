"""CircleCI workflow reads."""

from __future__ import annotations

from archie_agent.exec.plugin import tool

from . import validation as v
from .client import API_PREFIX, circleci_client
from .formatting import job_summary, workflow
from .policy import require_read


@tool(namespace="circleci")
async def get_workflow(workflow_id: str) -> dict:
    """Get one workflow by UUID: status, timestamps, and its run and project IDs."""
    key = v.uuid(workflow_id, "workflow_id")
    require_read()
    async with circleci_client() as client:
        item = await client.get_one(f"{API_PREFIX}/workflows/{key}")
    return workflow(item)


@tool(namespace="circleci")
async def list_workflow_jobs(workflow_id: str, limit: int = 20, cursor: str | None = None) -> dict:
    """List one page of a workflow's jobs; pass next_cursor for more."""
    key, count, after = v.uuid(workflow_id, "workflow_id"), v.limit(limit), v.cursor(cursor)
    require_read()
    async with circleci_client() as client:
        items, next_cursor = await client.get_page(
            f"{API_PREFIX}/jobs",
            {"filter[workflow_id]": key, "page[limit]": count, "page[cursor]": after},
        )
    result = {
        "workflow_id": key,
        "jobs": [job_summary(item) for item in items[:count]],
        "next_cursor": next_cursor,
    }
    if len(items) > count:
        result["jobs_truncated"] = True
    return result
