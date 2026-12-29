"""Bounded normalisers for Dash0 responses.

The response schemas are only partly known, so these keep Dash0's own OTLP and Prometheus
shapes. They check the top-level JSON types, cap the number of records, and bound the size of
what is kept. They do not rename or reinterpret fields.
"""

from __future__ import annotations

from typing import Any

from .client import Dash0ResponseError

MAX_STRING = 4_000
MAX_ITEMS = 500
MAX_DEPTH = 12
MAX_SAMPLES = 2_000  # per series; ``query_metric_range`` allows at most 1,500 points
MAX_WARNINGS = 20
MAX_WARNING = 300
TRUNCATED_MARK = "...[truncated]"

# Fixed caps for ``get_trace``, which has no ``limit`` argument.
TRACE_SPANS = 500
TRACE_LOGS = 200
TRACE_WEB_EVENTS = 100


def bound(value: Any, depth: int = 0, items: int = MAX_ITEMS) -> Any:
    """Return ``value`` with long strings, long lists and deep nesting cut down."""
    if isinstance(value, str):
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + TRUNCATED_MARK
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= MAX_DEPTH:
        return TRUNCATED_MARK
    if isinstance(value, list):
        return [bound(item, depth + 1, items) for item in value[:items]]
    if isinstance(value, dict):
        return {
            str(key)[:MAX_STRING]: bound(item, depth + 1, items)
            for key, item in list(value.items())[:items]
        }
    return str(value)[:MAX_STRING]


def _list(value: Any, what: str) -> list:
    """A response collection: absent or null is empty, anything but a list is malformed."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise Dash0ResponseError(f"Dash0 returned a malformed {what}")
    return value


def has_more(response: dict) -> bool:
    """Whether Dash0 reported another page of results."""
    cursors = response.get("cursors")
    after = cursors.get("after") if isinstance(cursors, dict) else None
    return isinstance(after, str) and bool(after)


def warnings(response: dict) -> list[str]:
    """Provider warnings as a short list of short strings."""
    values = response.get("warnings")
    if not isinstance(values, list):
        return []
    return [item[:MAX_WARNING] for item in values if isinstance(item, str)][:MAX_WARNINGS]


def cap_otlp(
    resources: Any, scope_key: str, record_key: str, limit: int, what: str
) -> tuple[list[dict], int, int]:
    """Keep the first ``limit`` records of an OTLP ``resource*`` list.

    Resource and scope records are kept (bounded) around the records that survive; resources
    and scopes left with no records are dropped. Returns ``(kept, kept_count, total_count)``.
    """
    kept: list[dict] = []
    remaining = limit
    total = 0
    for resource in _list(resources, what):
        if not isinstance(resource, dict):
            continue
        kept_scopes: list[dict] = []
        for scope in _list(resource.get(scope_key), what):
            if not isinstance(scope, dict):
                continue
            records = [r for r in _list(scope.get(record_key), what) if isinstance(r, dict)]
            total += len(records)
            taken = records[:remaining]
            remaining -= len(taken)
            if taken:
                kept_scopes.append(
                    {
                        **{k: bound(v) for k, v in scope.items() if k != record_key},
                        record_key: [bound(r) for r in taken],
                    }
                )
        if kept_scopes:
            kept.append(
                {
                    **{k: bound(v) for k, v in resource.items() if k != scope_key},
                    scope_key: kept_scopes,
                }
            )
    return kept, limit - remaining, total


def logs_result(response: dict, limit: int, dataset: str, window: dict[str, str]) -> dict:
    kept, count, total = cap_otlp(
        response.get("resourceLogs"), "scopeLogs", "logRecords", limit, "log response"
    )
    return _telemetry("resourceLogs", kept, count, total, response, dataset, window)


def spans_result(response: dict, limit: int, dataset: str, window: dict[str, str]) -> dict:
    kept, count, total = cap_otlp(
        response.get("resourceSpans"), "scopeSpans", "spans", limit, "span response"
    )
    return _telemetry("resourceSpans", kept, count, total, response, dataset, window)


def _telemetry(
    key: str,
    kept: list[dict],
    count: int,
    total: int,
    response: dict,
    dataset: str,
    window: dict[str, str],
) -> dict:
    result: dict[str, Any] = {
        "dataset": dataset,
        "time_range": window,
        key: kept,
        "returned": count,
        "truncated": total > count or has_more(response),
    }
    notes = warnings(response)
    if notes:
        result["warnings"] = notes
    return result


def trace_result(
    response: dict,
    trace_id: str,
    dataset: str,
    window: dict[str, str] | None,
    include_linked: bool,
) -> dict:
    spans, span_count, span_total = cap_otlp(
        response.get("resourceSpans"), "scopeSpans", "spans", TRACE_SPANS, "trace response"
    )
    logs, log_count, log_total = cap_otlp(
        response.get("resourceLogs"), "scopeLogs", "logRecords", TRACE_LOGS, "trace response"
    )
    events, event_count, event_total = cap_otlp(
        response.get("webEvents"), "scopeLogs", "logRecords", TRACE_WEB_EVENTS, "trace response"
    )
    returned = {"spans": span_count, "logs": log_count, "web_events": event_count}
    truncated = span_total > span_count or log_total > log_count or event_total > event_count
    result: dict[str, Any] = {
        "dataset": dataset,
        "trace_id": trace_id,
        "resourceSpans": spans,
        "resourceLogs": logs,
        "webEvents": events,
    }
    if window is not None:
        result["time_range"] = window
    if include_linked:
        linked, linked_count, linked_total = cap_otlp(
            response.get("additionalResourceSpans"),
            "scopeSpans",
            "spans",
            TRACE_SPANS,
            "trace response",
        )
        result["additionalResourceSpans"] = linked
        returned["linked_spans"] = linked_count
        truncated = truncated or linked_total > linked_count
    details = response.get("syntheticCheckAttemptDetails")
    if isinstance(details, dict):
        result["syntheticCheckAttemptDetails"] = bound(details)
    result["returned"] = returned
    result["truncated"] = truncated
    return result


def checks_result(
    response: dict, limit: int, dataset: str, window: dict[str, str], active: bool
) -> dict:
    issues = [
        item
        for item in _list(response.get("issues"), "failed-check response")
        if isinstance(item, dict)
    ]
    kept = [bound(item) for item in issues[:limit]]
    result: dict[str, Any] = {
        "dataset": dataset,
        "time_range": window,
        "active": active,
        "issues": kept,
        "returned": len(kept),
        "truncated": len(issues) > limit or has_more(response),
    }
    notes = warnings(response)
    if notes:
        result["warnings"] = notes
    return result


def prometheus_result(response: dict, limit: int, dataset: str) -> dict:
    """Keep Prometheus's ``status``/``data``/``warnings`` shape; cap vector and matrix series."""
    status = response.get("status")
    if status != "success":
        raise Dash0ResponseError("Dash0 returned an unsuccessful Prometheus response")
    data = response.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("resultType"), str):
        raise Dash0ResponseError("Dash0 returned a malformed Prometheus response")
    result_type = data["resultType"][:32]
    series = data.get("result")
    if not isinstance(series, list):
        raise Dash0ResponseError("Dash0 returned a malformed Prometheus response")
    capped = result_type in {"vector", "matrix"}
    kept = series[:limit] if capped else series
    result: dict[str, Any] = {
        "dataset": dataset,
        "status": status,
        "data": {"resultType": result_type, "result": bound(kept, items=MAX_SAMPLES)},
        "warnings": warnings(response),
        "truncated": capped and len(series) > limit,
    }
    if result["truncated"]:
        result["total_series"] = len(series)
    infos = response.get("infos")
    if isinstance(infos, list):
        result["infos"] = [i[:MAX_WARNING] for i in infos if isinstance(i, str)][:MAX_WARNINGS]
    return result


# Families whose list response is an object holding the array, by family; every other list
# response is a bare JSON array.
_LIST_KEYS = {"signal_to_metrics": "signalToMetrics"}
MAX_DATASETS = 500


def _dataset_slug(item: dict) -> Any:
    """``spec.slug``, else the older ``metadata.labels["dash0.com/id"]`` (as Dash0's client does)."""
    spec = item.get("spec")
    slug = spec.get("slug") if isinstance(spec, dict) else None
    if isinstance(slug, str) and slug:
        return slug
    metadata = item.get("metadata")
    labels = metadata.get("labels") if isinstance(metadata, dict) else None
    return labels.get("dash0.com/id") if isinstance(labels, dict) else None


def datasets_result(response: Any) -> dict:
    """Reduce the dataset list to each dataset's ``slug`` and ``name``.

    Items without a slug cannot be queried, so they are left out.
    """
    if not isinstance(response, list) or not all(isinstance(item, dict) for item in response):
        raise Dash0ResponseError("Dash0 returned a malformed dataset list")
    datasets = []
    for item in response:
        slug = _dataset_slug(item)
        if not isinstance(slug, str) or not slug:
            continue
        metadata = item.get("metadata")
        name = metadata.get("name") if isinstance(metadata, dict) else None
        datasets.append(
            {"slug": bound(slug), "name": bound(name) if isinstance(name, str) else None}
        )
    kept = datasets[:MAX_DATASETS]
    return {"datasets": kept, "returned": len(kept), "truncated": len(datasets) > len(kept)}


def asset_list_result(response: Any, family: str, limit: int, dataset: str) -> dict:
    """Keep the first ``limit`` assets of a list response, each bounded.

    ``truncated`` is true when assets were left out (or Dash0 reports another page) or when any
    returned asset had to be cut down.
    """
    key = _LIST_KEYS.get(family)
    items = response
    if key is not None:
        items = response.get(key) if isinstance(response, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise Dash0ResponseError(f"Dash0 returned a malformed {family} list")
    kept = [bound(item) for item in items[:limit]]
    more = isinstance(response, dict) and response.get("hasMore") is True
    result: dict[str, Any] = {
        "dataset": dataset,
        "family": family,
        "assets": kept,
        "returned": len(kept),
        "truncated": len(items) > limit or more or kept != items[:limit],
    }
    if len(items) > limit:
        result["total"] = len(items)
    return result


def asset_result(response: Any, family: str, asset_id: str, dataset: str) -> dict:
    """Wrap one bounded asset definition; ``truncated`` is true when it had to be cut down."""
    if not isinstance(response, dict):
        raise Dash0ResponseError(f"Dash0 returned a malformed {family} definition")
    definition = bound(response)
    return {
        "dataset": dataset,
        "family": family,
        "asset_id": asset_id,
        "definition": definition,
        "truncated": definition != response,
    }
