---
name: dash0
description: >
  Use for read-only Dash0 investigation through the exec dash0 namespace: querying logs,
  PromQL metrics (instant and range), spans, one trace with its logs, and failed checks
  (alerting issues) in one configured dataset. Not for changing dashboards, check rules or
  any other configuration, sending telemetry, managing auth tokens, other datasets,
  credentials, or raw Dash0 API calls.
---

# Dash0

## Global rules

- Call Dash0 only through `exec`, using `await dash0.<function>(...)`.
- The tools are **read-only**. No function creates, changes, deletes or sends anything. Dash0 configuration is managed with infrastructure as code, so do not try to edit it from here.
- Credentials are implicit. Never request, pass, print, or store a Dash0 token, and do not make raw HTTP calls to Dash0. Use only the `dash0.*` functions; never import the tool's internals or credential modules, or call Dash0 any other way.
- There is a fixed dataset. Every call reads the one dataset set in the plugin settings; no function accepts a dataset argument and you cannot query another one. Results echo it as `dataset`.
- Reads are enabled by default. Policy can disable them:

  ```yaml
  plugins:
    dash0:
      policy:
        read:
          enabled: false
  ```

  A `read.scope` is not supported; setting one makes every call fail with `Dash0PolicyError`.
- Calls return JSON-serializable values or raise typed errors; they do not return error objects.
- Logs, spans and traces can contain customer data, tokens and personal data. Query narrowly (service, severity, a short window), and don't copy raw log bodies, attributes or trace contents into Slack, Jira or other external places without need.
- Results are bounded. The exec result shown to you is capped at 32,000 characters, but data inside the script is not. If a result may exceed the cap, process it in the script and return only the part you need, or write it to a file under `/tmp` and read it in chunks with `read(path, offset, limit)`. Keep `limit`s small.
- Results are a point-in-time snapshot of a live system. Say when data was read if timing matters.

## Choose the right function

| Need | Function |
|---|---|
| Error or warning log lines for a service | `dash0.query_logs` |
| The current value of a metric or PromQL expression | `dash0.query_metrics` |
| A metric's values over time (graph, trend, rate) | `dash0.query_metric_range` |
| Slow or failing requests (spans) | `dash0.query_spans` |
| Everything in one trace, with its correlated logs | `dash0.get_trace` |
| Which alerts are firing or fired recently | `dash0.query_failed_checks` |

For an investigation, start with `query_failed_checks(active=True)`. Use the check's labels and summary to pick a service, then `query_metric_range` for the trend, `query_logs` and `query_spans` for the same service and window, and `get_trace` on a trace ID found in a span or log.

## Shared input rules

- **Time:** `start`, `end` and `time` take a relative time (`now`, `now-15m`, `now-2h`, `now-1d`; units `s`, `m`, `h`, `d`) or an ISO-8601 datetime (naive values are UTC). The window from `start` to `end` must be positive and at most **24 hours**. For a longer period, query one window at a time.
- **Limit:** an integer `1..100` (`bool` is invalid). It caps log records, spans, failed checks or metric series. Results report `truncated: true` when more matched than you got.
- **Filters:** a list of Dash0 UI filters, or `None`. Each is a mapping `{"key": ..., "operator": ..., "value": ...}`; `is_one_of` and `is_not_one_of` use `"values": [...]` instead; `is_set`, `is_not_set` and `is_any` take no value. At most 20 filters, combined with AND. Operators: `is`, `is_not`, `is_set`, `is_not_set`, `is_one_of`, `is_not_one_of`, `gt`, `lt`, `gte`, `lte`, `matches`, `does_not_match`, `contains`, `does_not_contain`, `starts_with`, `does_not_start_with`, `ends_with`, `does_not_end_with`, `is_any`. A value is a string, or an OTLP-style value object such as `{"stringValue": "x"}`. Filters in the Dash0 UI's key/operator/value format can be passed as they are.
- **Precision:** `"adaptive"` (default) lets Dash0 sample large result sets. `"disabled"` returns every match and is slower; use it for a narrow filter when you need all matches.
- **Trace IDs:** 32 hexadecimal characters.
- Invalid input raises `Dash0InputError` before any request.

Common attribute keys: `service.name`, `otel.log.severity.range` (for example `ERROR`), `otel.trace.id`, `otel.span.name`, `otel.span.status.code`, `dash0.issue.status`.

## Errors

All errors are subclasses of `Dash0Error`.

| Error | Meaning |
|---|---|
| `Dash0ConfigurationError` | The API URL, dataset or token is missing or invalid. Ask the user to fix the plugin settings or credential; don't retry. |
| `Dash0PolicyError` | Reads are disabled by policy or a scope is set. Don't work around it. |
| `Dash0InputError` | An argument failed local validation. Fix it and retry. |
| `Dash0AuthenticationError` | Dash0 rejected the token (401). |
| `Dash0AuthorizationError` | The token may not read this (403), often a dataset or permission restriction. |
| `Dash0NotFoundError` | Dash0 found nothing at the endpoint (404). |
| `Dash0RateLimitError` | Too many requests (429). `retry_after_seconds` is set when Dash0 says how long to wait. Wait, then retry once. |
| `Dash0RequestRejectedError` | Dash0 rejected the query (400 or 422), for example invalid PromQL or filter. The message carries Dash0's reason. Fix the query. |
| `Dash0ResponseError` | Dash0 failed (5xx) or returned an unexpected body. |
| `Dash0TransportError` | The request failed or timed out. `transmitted` is `False` when it never reached Dash0 and `True` when it may have. Queries are reads, so retrying is safe. |

There are no automatic retries.

## Functions

Every function is `async`; await it.

### `dash0.query_logs(filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`

Query log records. Returns the OTLP grouping Dash0 uses: resources, each with scopes, each with log records.

```json
{
  "dataset": "default",
  "time_range": {"from": "now-15m", "to": "now"},
  "resourceLogs": [
    {
      "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "api"}}]},
      "scopeLogs": [
        {
          "scope": {"name": "app.logger"},
          "logRecords": [
            {
              "timeUnixNano": "1700000000000000000",
              "severityText": "ERROR",
              "body": {"stringValue": "payment failed"},
              "attributes": [{"key": "http.status", "value": {"intValue": "500"}}]
            }
          ]
        }
      ]
    }
  ],
  "returned": 1,
  "truncated": false
}
```

`returned` counts log records. Records are not guaranteed to be sorted. Attribute values are OTLP values (`stringValue`, `intValue`, `doubleValue`, `boolValue`, `arrayValue`, `kvlistValue`). `warnings` is present only when Dash0 sent some.

```python
async def main():
    r = await dash0.query_logs(
        [
            {"key": "service.name", "operator": "is", "value": "checkout"},
            {"key": "otel.log.severity.range", "operator": "is_one_of", "values": ["ERROR", "FATAL"]},
        ],
        start="now-1h",
        limit=20,
    )
    return [
        rec["body"].get("stringValue")
        for res in r["resourceLogs"]
        for scope in res["scopeLogs"]
        for rec in scope["logRecords"]
    ]
```

### `dash0.query_metrics(promql, time=None, limit=50)`

Run an instant PromQL query at `time` (default now). `promql` is 1-4,000 characters. Returns the Prometheus shape:

```json
{
  "status": "success",
  "data": {"resultType": "vector", "result": [{"metric": {"service_name": "api"}, "value": [1700000000, "0.02"]}]},
  "warnings": [],
  "truncated": false
}
```

`resultType` is `vector`, `matrix`, `scalar` or `string`. A vector or matrix with more than `limit` series is cut to `limit` and gets `truncated: true` and `total_series`. Sample values are strings.

### `dash0.query_metric_range(promql, start, end, step="1m", limit=50)`

Run a PromQL range query. `start` and `end` are required. `step` is a duration such as `30s`, `1m`, `5m` or `1h`; the window divided by `step` must be at most 1,500 points, so a 24-hour window needs `step` of `1m` or more. Returns the same shape as `query_metrics` with `resultType` `matrix`; each series has `values` as `[timestamp, "value"]` pairs.

```python
async def main():
    r = await dash0.query_metric_range(
        'sum by (service_name) (rate(http_server_request_duration_seconds_count[5m]))',
        "now-6h", "now", step="5m", limit=10,
    )
    return {s["metric"].get("service_name"): s["values"][-1] for s in r["data"]["result"]}
```

### `dash0.query_spans(filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`

Query spans. Same arguments and conventions as `query_logs`; returns `resourceSpans` (resources, each with `scopeSpans`, each with `spans`) and `returned` (the span count). Span IDs, parent IDs and `traceId` are in each span; use `traceId` with `get_trace`.

### `dash0.get_trace(trace_id, start=None, end=None, include_linked=False)`

Fetch one trace. Pass `start` and `end` together when you know roughly when the trace happened; a window makes the lookup faster and cheaper (at most 24 hours). `include_linked=True` also returns spans of traces linked from this one in `additionalResourceSpans`.

```json
{
  "dataset": "default",
  "trace_id": "0123456789abcdef0123456789abcdef",
  "resourceSpans": [],
  "resourceLogs": [],
  "webEvents": [],
  "returned": {"spans": 0, "logs": 0, "web_events": 0},
  "truncated": false
}
```

There is no `limit`: the result keeps at most 500 spans, 200 correlated logs and 100 web events (and 500 linked spans), and sets `truncated: true` when it cuts any of them. `time_range` is echoed when you pass one.

### `dash0.query_failed_checks(filters=None, start="now-15m", end="now", active=False, limit=50)`

Query failed checks: the alerting issues raised by check rules. `active=True` keeps only issues that have not resolved. Use `filters` for `dash0.issue.status` (`critical`, `degraded`, `healthy`, `inactive`, `pending`) or any issue label such as `priority`.

```json
{
  "dataset": "default",
  "time_range": {"from": "now-15m", "to": "now"},
  "active": true,
  "issues": [
    {
      "id": "...",
      "checkRule": {"id": "...", "name": "High error rate"},
      "instanceStatus": "critical",
      "summary": "...",
      "start": "2026-01-01T00:00:00Z",
      "end": "1970-01-01T00:00:00Z",
      "labels": []
    }
  ],
  "returned": 1,
  "truncated": false
}
```

An `end` of `1970-01-01T00:00:00Z` means the issue is still open. Failed checks are selected by time range, so widen `start` (for example `start="now-24h"`) when you expect issues that began earlier than the last 15 minutes.
