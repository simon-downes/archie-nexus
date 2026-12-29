"""Log record queries."""

from __future__ import annotations

from archie_agent.exec.plugin import tool

from . import validation
from .client import dash0_client
from .formatting import logs_result
from .policy import require_read


@tool(namespace="dash0")
async def query_logs(
    dataset: str,
    filters: list | None = None,
    start: str = "now-15m",
    end: str = "now",
    limit: int = 50,
    precision: str = "adaptive",
) -> dict:
    """Query log records in ``dataset``, as OTLP resource/scope/log-record groups.

    ``filters`` is a list of Dash0 UI filters such as
    ``{"key": "service.name", "operator": "is", "value": "api"}``.
    """
    require_read()
    slug = validation.dataset(dataset)
    criteria = validation.filters(filters)
    window, _ = validation.time_range(start, end)
    count = validation.limit(limit)
    mode = validation.precision(precision)
    body: dict = {"dataset": slug}
    if criteria:
        body["filter"] = criteria
    body["timeRange"] = window
    body["pagination"] = {"limit": count}
    body["sampling"] = {"mode": mode, "timeRange": window}
    async with dash0_client() as client:
        response = await client.request("POST", "/api/logs", json=body)
    return logs_result(response, count, slug, window)
