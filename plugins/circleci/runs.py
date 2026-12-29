"""CircleCI run reads."""

from __future__ import annotations

from archie_agent.exec.plugin import tool

from . import validation as v
from .client import API_PREFIX, CircleCiNotFoundError, CircleCiResponseError, circleci_client
from .formatting import project, run
from .policy import require_read
from .redaction import Redactor


@tool(namespace="circleci")
async def list_runs(project_slug: str, limit: int = 10, cursor: str | None = None) -> dict:
    """List one page of a project's recent runs, newest first; pass next_cursor for more."""
    slug, count, after = v.project_slug(project_slug), v.limit(limit), v.cursor(cursor)
    require_read()
    async with circleci_client() as client:
        projects, _ = await client.get_page(f"{API_PREFIX}/projects", {"filter[slug]": slug})
        if not projects:
            raise CircleCiNotFoundError("CircleCI project was not found")
        if len(projects) > 1:
            raise CircleCiResponseError("CircleCI returned more than one matching project")
        found = project(projects[0], slug)
        items, next_cursor = await client.get_page(
            f"{API_PREFIX}/runs",
            {"filter[project_id]": found["id"], "page[limit]": count, "page[cursor]": after},
        )
        redactor = Redactor(client.secret)
        return_result = {
            "project": found,
            "runs": [run(item, redactor.redact) for item in items],
            "next_cursor": next_cursor,
        }
    return return_result


@tool(namespace="circleci")
async def get_run(run_id: str) -> dict:
    """Get one run by UUID. Use get_workflow or list_workflow_jobs for its workflows."""
    key = v.uuid(run_id, "run_id")
    require_read()
    async with circleci_client() as client:
        item = await client.get_one(f"{API_PREFIX}/runs/{key}")
        redactor = Redactor(client.secret)
    return run(item, redactor.redact)
