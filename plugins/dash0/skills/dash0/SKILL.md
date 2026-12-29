---
name: dash0
description: >
  Use for read-only Dash0 investigation through the exec dash0 namespace: listing datasets,
  querying logs, PromQL metrics (instant and range), spans, one trace with its logs, and failed
  checks (alerting issues), and reading a dataset's configuration (dashboards, check rules,
  views, synthetic checks, SLOs, recording rules, signal-to-metrics rules). Not for changing
  dashboards, check rules or any other configuration, notification channels, teams, members,
  sending telemetry, managing auth tokens or datasets, credentials, or raw Dash0 API calls.
---

# Dash0

## Global rules

- Call Dash0 only through `exec`, using `await dash0.<function>(...)`.
- The tools are **read-only**. No function creates, changes, deletes or sends anything. Dash0 configuration is managed with infrastructure as code, so do not try to edit it from here.
- Credentials are implicit. Never request, pass, print, or store a Dash0 token, and do not make raw HTTP calls to Dash0. Use only the `dash0.*` functions; never import the tool's internals or credential modules, or call Dash0 any other way.
- Every function except `list_datasets` takes a required `dataset` argument: the dataset slug to read. Get slugs from `dash0.list_datasets()`; call it in the same exec script as your query when you don't already know the slug, so finding it costs no extra turn. Datasets usually separate environments (for example production and staging), so pick the one the user means and ask if it's unclear. Results echo the slug as `dataset`. The token may be restricted to some datasets; reading another one raises `Dash0AuthorizationError`.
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
| Which datasets exist (the `dataset` argument for every other call) | `dash0.list_datasets` |
| Error or warning log lines for a service | `dash0.query_logs` |
| The current value of a metric or PromQL expression | `dash0.query_metrics` |
| A metric's values over time (graph, trend, rate) | `dash0.query_metric_range` |
| Slow or failing requests (spans) | `dash0.query_spans` |
| Everything in one trace, with its correlated logs | `dash0.get_trace` |
| Which alerts are firing or fired recently | `dash0.query_failed_checks` |
| How a dashboard, alert rule, view, synthetic check, SLO, recording rule or signal-to-metrics rule is configured | `dash0.list_*`, then `dash0.get_*` (see Configuration reads) |

For an investigation, pick the dataset (`list_datasets` if needed), then start with `query_failed_checks(dataset, active=True)`. Use the check's labels and summary to pick a service, then `query_metric_range` for the trend, `query_logs` and `query_spans` for the same service and window, and `get_trace` on a trace ID found in a span or log. To see how a check is defined, find its rule with `list_check_rules` and read it with `get_check_rule`.

## Shared input rules

- **Dataset:** a slug from `list_datasets`, such as `default`: 1-128 letters, digits and `. _ -`, starting with a letter or digit. It is required and comes first.
- **Time:** `start`, `end` and `time` take a relative time (`now`, `now-15m`, `now-2h`, `now-1d`; units `s`, `m`, `h`, `d`) or an ISO-8601 datetime (naive values are UTC). The window from `start` to `end` must be positive and at most **24 hours**. For a longer period, query one window at a time.
- **Limit:** an integer `1..100` (`bool` is invalid). It caps log records, spans, failed checks, metric series or listed assets. Results report `truncated: true` when more matched than you got.
- **Filters:** a list of Dash0 UI filters, or `None`. Each is a mapping `{"key": ..., "operator": ..., "value": ...}`; `is_one_of` and `is_not_one_of` use `"values": [...]` instead; `is_set`, `is_not_set` and `is_any` take no value. At most 20 filters, combined with AND. Operators: `is`, `is_not`, `is_set`, `is_not_set`, `is_one_of`, `is_not_one_of`, `gt`, `lt`, `gte`, `lte`, `matches`, `does_not_match`, `contains`, `does_not_contain`, `starts_with`, `does_not_start_with`, `ends_with`, `does_not_end_with`, `is_any`. A value is a string, or an OTLP-style value object such as `{"stringValue": "x"}`. Filters in the Dash0 UI's key/operator/value format can be passed as they are.
- **Precision:** `"adaptive"` (default) lets Dash0 sample large result sets. `"disabled"` returns every match and is slower; use it for a narrow filter when you need all matches.
- **Trace IDs:** 32 hexadecimal characters.
- Invalid input raises `Dash0InputError` before any request.

Common attribute keys: `service.name`, `otel.log.severity.range` (for example `ERROR`), `otel.trace.id`, `otel.span.name`, `otel.span.status.code`, `dash0.issue.status`.

## Errors

All errors are subclasses of `Dash0Error`.

| Error | Meaning |
|---|---|
| `Dash0ConfigurationError` | The API URL or token is missing or invalid. Ask the user to fix the plugin settings or credential; don't retry. |
| `Dash0PolicyError` | Reads are disabled by policy or a scope is set. Don't work around it. |
| `Dash0InputError` | An argument failed local validation. Fix it and retry. |
| `Dash0AuthenticationError` | Dash0 rejected the token (401). |
| `Dash0AuthorizationError` | The token may not read this (403), usually because it is restricted to other datasets. Check the slug with `list_datasets`; if it is right, tell the user the token can't read that dataset. |
| `Dash0NotFoundError` | Dash0 found nothing at the endpoint (404). |
| `Dash0RateLimitError` | Too many requests (429). `retry_after_seconds` is set when Dash0 says how long to wait. Wait, then retry once. |
| `Dash0RequestRejectedError` | Dash0 rejected the query (400 or 422), for example invalid PromQL or filter. The message carries Dash0's reason. Fix the query. |
| `Dash0ResponseError` | Dash0 failed (5xx) or returned an unexpected body. |
| `Dash0TransportError` | The request failed or timed out. `transmitted` is `False` when it never reached Dash0 and `True` when it may have. Queries are reads, so retrying is safe. |

There are no automatic retries.

## Functions

Every function is `async`; await it.

### `dash0.list_datasets()`

List the organization's datasets. Takes no arguments.

```json
{
  "datasets": [
    {"slug": "default", "name": "Default"},
    {"slug": "staging", "name": "Staging"}
  ],
  "returned": 2,
  "truncated": false
}
```

Pass `slug` as the `dataset` argument of other functions; `name` is the display name shown in Dash0 and may be `null`. A token restricted to some datasets may still list others, and may not be allowed to list datasets at all (`Dash0AuthorizationError`); if so, ask the user for the slug.

```python
async def main():
    names = {d["slug"] for d in (await dash0.list_datasets())["datasets"]}
    dataset = "production" if "production" in names else "default"
    return await dash0.query_failed_checks(dataset, active=True, start="now-6h")
```

### `dash0.query_logs(dataset, filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`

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
        "default",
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

### `dash0.query_metrics(dataset, promql, time=None, limit=50)`

Run an instant PromQL query at `time` (default now). `promql` is 1-4,000 characters. Returns the Prometheus shape:

```json
{
  "dataset": "default",
  "status": "success",
  "data": {"resultType": "vector", "result": [{"metric": {"service_name": "api"}, "value": [1700000000, "0.02"]}]},
  "warnings": [],
  "truncated": false
}
```

`resultType` is `vector`, `matrix`, `scalar` or `string`. A vector or matrix with more than `limit` series is cut to `limit` and gets `truncated: true` and `total_series`. Sample values are strings.

### `dash0.query_metric_range(dataset, promql, start, end, step="1m", limit=50)`

Run a PromQL range query. `start` and `end` are required. `step` is a duration such as `30s`, `1m`, `5m` or `1h`; the window divided by `step` must be at most 1,500 points, so a 24-hour window needs `step` of `1m` or more. Returns the same shape as `query_metrics` with `resultType` `matrix`; each series has `values` as `[timestamp, "value"]` pairs.

```python
async def main():
    r = await dash0.query_metric_range(
        "default",
        'sum by (service_name) (rate(http_server_request_duration_seconds_count[5m]))',
        "now-6h", "now", step="5m", limit=10,
    )
    return {s["metric"].get("service_name"): s["values"][-1] for s in r["data"]["result"]}
```

### `dash0.query_spans(dataset, filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`

Query spans. Same arguments and conventions as `query_logs`; returns `resourceSpans` (resources, each with `scopeSpans`, each with `spans`) and `returned` (the span count). Span IDs, parent IDs and `traceId` are in each span; use `traceId` with `get_trace`.

### `dash0.get_trace(dataset, trace_id, start=None, end=None, include_linked=False)`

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

### `dash0.query_failed_checks(dataset, filters=None, start="now-15m", end="now", active=False, limit=50)`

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

## Configuration reads

Read the live configuration of one dataset: seven asset families, each with one list and one get function. They only read. Dash0 configuration is managed with infrastructure as code, so use these to see what is deployed, not to change it.

| Family | List | Get |
|---|---|---|
| Dashboards | `dash0.list_dashboards` | `dash0.get_dashboard` |
| Check rules (alert rules) | `dash0.list_check_rules` | `dash0.get_check_rule` |
| Views | `dash0.list_views` | `dash0.get_view` |
| Synthetic checks | `dash0.list_synthetic_checks` | `dash0.get_synthetic_check` |
| SLOs | `dash0.list_slos` | `dash0.get_slo` |
| Recording rules | `dash0.list_recording_rules` | `dash0.get_recording_rule` |
| Signal-to-metrics rules | `dash0.list_signal_to_metrics` | `dash0.get_signal_to_metrics` |

No function reads notification channels, teams, members, one dataset's settings or auth tokens.

### `dash0.list_dashboards(dataset, limit=50)`

The other six list functions take the same arguments and return the same shape: `dash0.list_check_rules(dataset, limit=50)`, `dash0.list_views(dataset, limit=50)`, `dash0.list_synthetic_checks(dataset, limit=50)`, `dash0.list_slos(dataset, limit=50)`, `dash0.list_recording_rules(dataset, limit=50)` and `dash0.list_signal_to_metrics(dataset, limit=50)`. `limit` is an integer `1..100`.

```json
{
  "dataset": "default",
  "family": "dashboards",
  "assets": [{"id": "...", "name": "...", "origin": "..."}],
  "returned": 1,
  "truncated": false
}
```

`family` is `dashboards`, `check_rules`, `views`, `synthetic_checks`, `slos`, `recording_rules` or `signal_to_metrics`. `assets` keeps Dash0's own item shape: dashboards, check rules, views and synthetic checks list as summaries (`id`, `name`, `origin`), while SLOs, recording rules and signal-to-metrics rules list as full definitions. `truncated` is `true` when assets were left out (`total` then gives how many Dash0 returned), when Dash0 reports more results, or when a long string, deep nesting or a long list inside an asset was cut; a cut string ends in `...[truncated]`. Lists are not sorted or filtered; to find an asset by name, filter `assets` in the script.

### `dash0.get_dashboard(dataset, asset_id)`

The other six get functions take the same arguments and return the same shape: `dash0.get_check_rule(dataset, asset_id)`, `dash0.get_view(dataset, asset_id)`, `dash0.get_synthetic_check(dataset, asset_id)`, `dash0.get_slo(dataset, asset_id)`, `dash0.get_recording_rule(dataset, asset_id)` and `dash0.get_signal_to_metrics(dataset, asset_id)`. Read an asset from the dataset you listed it in.

`asset_id` is the asset's ID or origin as shown in the list (`id` or `origin`). It must be 1-256 characters: letters, digits and `. _ : ~ @ = -`, starting with a letter, digit or underscore. Anything else, including a slash, space, `?`, `#` or `%`, raises `Dash0InputError` before any request. An unknown ID raises `Dash0NotFoundError`.

```json
{
  "dataset": "default",
  "family": "check_rules",
  "asset_id": "...",
  "definition": {},
  "truncated": false
}
```

`definition` is Dash0's JSON for the asset, bounded the same way as list items, and `truncated` is `true` when any part was cut.

```python
async def main():
    rules = await dash0.list_check_rules("default", limit=100)
    ids = [r["id"] for r in rules["assets"] if "error" in (r.get("name") or "").lower()]
    return [(await dash0.get_check_rule("default", i))["definition"] for i in ids[:3]]
```
