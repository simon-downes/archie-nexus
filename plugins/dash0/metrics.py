"""PromQL instant and range queries."""

from __future__ import annotations

from archie_agent.exec.plugin import tool

from . import validation
from .client import dash0_client
from .formatting import prometheus_result
from .policy import require_read


@tool(namespace="dash0")
async def query_metrics(
    dataset: str, promql: str, time: str | None = None, limit: int = 50
) -> dict:
    """Run an instant PromQL query in ``dataset`` at ``time`` (default: now); at most ``limit`` series."""
    require_read()
    slug = validation.dataset(dataset)
    query = validation.promql(promql)
    at = None if time is None else validation.instant(time, "time")
    count = validation.limit(limit)
    body: dict = {"dataset": slug, "query": query, "limit": count + 1}
    if at is not None:
        body["time"] = at
    async with dash0_client() as client:
        response = await client.request("POST", "/api/prometheus/api/v1/query", json=body)
    return prometheus_result(response, count, slug)


@tool(namespace="dash0")
async def query_metric_range(
    dataset: str, promql: str, start: str, end: str, step: str = "1m", limit: int = 50
) -> dict:
    """Run a PromQL range query in ``dataset`` over at most 24 hours; at most ``limit`` series."""
    require_read()
    slug = validation.dataset(dataset)
    query = validation.promql(promql)
    window, length = validation.time_range(start, end)
    interval = validation.step(step, length)
    count = validation.limit(limit)
    body = {
        "dataset": slug,
        "query": query,
        "start": window["from"],
        "end": window["to"],
        "step": interval,
        "limit": count + 1,
    }
    async with dash0_client() as client:
        response = await client.request("POST", "/api/prometheus/api/v1/query_range", json=body)
    return prometheus_result(response, count, slug)
