"""Failed-check (alerting issue) queries."""

from __future__ import annotations

from archie_agent.exec.plugin import tool

from . import validation
from .client import dash0_client
from .formatting import checks_result
from .policy import require_read

# Issues that are still open have no end time.
_ACTIVE_FILTER = {"key": "dash0.issue.end_time", "operator": "is_not_set"}


@tool(namespace="dash0")
async def query_failed_checks(
    dataset: str,
    filters: list | None = None,
    start: str = "now-15m",
    end: str = "now",
    active: bool = False,
    limit: int = 50,
) -> dict:
    """Query failed checks (alerting issues) in ``dataset``.

    ``active=True`` keeps only issues that have not resolved. ``filters`` are Dash0 UI filters,
    for example on ``dash0.issue.status`` or an issue label such as ``priority``.
    """
    require_read()
    slug = validation.dataset(dataset)
    criteria = validation.filters(filters)
    window, _ = validation.time_range(start, end)
    only_active = validation.include_flag(active, "active")
    count = validation.limit(limit)
    if only_active:
        criteria = [*criteria, dict(_ACTIVE_FILTER)]
    body: dict = {"dataset": slug}
    if criteria:
        body["filter"] = criteria
    body["timeRange"] = window
    body["pagination"] = {"limit": count}
    async with dash0_client() as client:
        response = await client.request("POST", "/api/alerting/failed-checks", json=body)
    return checks_result(response, count, slug, window, only_active)
