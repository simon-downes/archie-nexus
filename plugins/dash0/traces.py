"""Span queries and trace details."""

from __future__ import annotations

from archie_agent.exec.plugin import tool

from . import validation
from .client import dash0_client
from .formatting import spans_result, trace_result
from .policy import require_read


@tool(namespace="dash0")
async def query_spans(
    dataset: str,
    filters: list | None = None,
    start: str = "now-15m",
    end: str = "now",
    limit: int = 50,
    precision: str = "adaptive",
) -> dict:
    """Query spans in ``dataset``, as OTLP resource/scope/span groups.

    ``filters`` is a list of Dash0 UI filters such as
    ``{"key": "otel.span.status.code", "operator": "is", "value": "ERROR"}``.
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
        response = await client.request("POST", "/api/spans", json=body)
    return spans_result(response, count, slug, window)


@tool(namespace="dash0")
async def get_trace(
    dataset: str,
    trace_id: str,
    start: str | None = None,
    end: str | None = None,
    include_linked: bool = False,
) -> dict:
    """Fetch one trace's spans and correlated logs; pass ``start`` and ``end`` to bound the lookup."""
    require_read()
    slug = validation.dataset(dataset)
    trace = validation.trace_id(trace_id)
    window = validation.optional_time_range(start, end)
    linked = validation.include_flag(include_linked, "include_linked")
    body: dict = {"traceId": trace, "dataset": slug}
    if window is not None:
        body["timeRange"] = window
    body["includeLinkedTraces"] = linked
    async with dash0_client() as client:
        response = await client.request("POST", "/api/trace/details", json=body)
    return trace_result(response, trace, slug, window, linked)
