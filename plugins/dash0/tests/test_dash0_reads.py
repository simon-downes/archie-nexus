"""Dash0 tool tests: request bodies, validation, normalisation and truncation (no network)."""

from datetime import UTC, datetime, timedelta

import pytest
from archie_agent.exec.plugin import plugin_tools
from archie_plugins.dash0 import validation
from archie_plugins.dash0.checks import query_failed_checks
from archie_plugins.dash0.client import (
    Dash0InputError,
    Dash0PolicyError,
    Dash0RequestRejectedError,
    Dash0ResponseError,
)
from archie_plugins.dash0.datasets import list_datasets
from archie_plugins.dash0.formatting import (
    MAX_STRING,
    TRACE_LOGS,
    TRACE_SPANS,
    TRUNCATED_MARK,
    bound,
)
from archie_plugins.dash0.logs import query_logs
from archie_plugins.dash0.metrics import query_metric_range, query_metrics
from archie_plugins.dash0.traces import get_trace, query_spans
from dash0_fakes import (
    TRACE_ID,
    issue,
    log_record,
    prom,
    resource_logs,
    resource_spans,
    sample,
    series,
    span,
)

LOGS = ("POST", "/api/logs")
SPANS = ("POST", "/api/spans")
TRACE = ("POST", "/api/trace/details")
QUERY = ("POST", "/api/prometheus/api/v1/query")
RANGE = ("POST", "/api/prometheus/api/v1/query_range")
CHECKS = ("POST", "/api/alerting/failed-checks")
DATASETS = ("GET", "/api/datasets")
WINDOW = {"from": "now-15m", "to": "now"}
STATUS_ERROR = {"key": "otel.log.severity.range", "operator": "is", "value": "ERROR"}


# --- logs ---------------------------------------------------------------------------------


async def test_query_logs_defaults_build_the_documented_body(fake):
    client = fake({LOGS: {"resourceLogs": []}}, "logs")
    result = await query_logs("default")
    assert client.calls == [
        (
            *LOGS,
            {
                "dataset": "default",
                "timeRange": WINDOW,
                "pagination": {"limit": 50},
                "sampling": {"mode": "adaptive", "timeRange": WINDOW},
            },
        )
    ]
    assert result == {
        "dataset": "default",
        "time_range": WINDOW,
        "resourceLogs": [],
        "returned": 0,
        "truncated": False,
    }


async def test_query_logs_sends_filters_precision_and_the_given_dataset(fake):
    client = fake({LOGS: {"resourceLogs": []}}, "logs")
    filters = [
        STATUS_ERROR,
        {"key": "service.name", "operator": "is_one_of", "values": ["api", "web"]},
        {"key": "trace.id", "operator": "is_set"},
    ]
    await query_logs(
        " production ", filters, start="now-1h", end="now-5m", limit=10, precision="disabled"
    )
    body = client.calls[0][2]
    assert body["dataset"] == "production"
    assert body["filter"] == filters
    assert body["timeRange"] == {"from": "now-1h", "to": "now-5m"}
    assert body["pagination"] == {"limit": 10}
    assert body["sampling"] == {
        "mode": "disabled",
        "timeRange": {"from": "now-1h", "to": "now-5m"},
    }


async def test_query_logs_keeps_otlp_resource_and_scope_records(fake):
    response = {
        "resourceLogs": [resource_logs([log_record(0), log_record(1)], service="api")],
        "cursors": {},
    }
    fake({LOGS: response}, "logs")
    result = await query_logs("default")
    [group] = result["resourceLogs"]
    assert group["resource"] == response["resourceLogs"][0]["resource"]
    [scope] = group["scopeLogs"]
    assert scope["scope"] == {"name": "scope-0", "version": "1.0"}
    assert scope["logRecords"] == [log_record(0), log_record(1)]
    assert result["returned"] == 2
    assert result["truncated"] is False


async def test_query_logs_caps_records_across_resources_and_scopes(fake):
    response = {
        "resourceLogs": [
            resource_logs([log_record(0), log_record(1)], [log_record(2)], service="a"),
            resource_logs([log_record(3), log_record(4)], service="b"),
            resource_logs([log_record(5)], service="c"),
        ]
    }
    fake({LOGS: response}, "logs")
    result = await query_logs("default", limit=3)
    kept = [
        record["body"]["stringValue"]
        for group in result["resourceLogs"]
        for scope in group["scopeLogs"]
        for record in scope["logRecords"]
    ]
    assert kept == ["boom 0", "boom 1", "boom 2"]
    assert result["returned"] == 3
    assert result["truncated"] is True
    # Resources with no surviving records are dropped.
    assert len(result["resourceLogs"]) == 1


async def test_query_logs_marks_truncated_when_dash0_has_another_page(fake):
    response = {"resourceLogs": [resource_logs([log_record(0)])], "cursors": {"after": "abc"}}
    fake({LOGS: response}, "logs")
    assert (await query_logs("default"))["truncated"] is True


async def test_query_logs_returns_provider_warnings_bounded(fake):
    response = {"resourceLogs": None, "warnings": ["w" * 500, 3, "ok"]}
    fake({LOGS: response}, "logs")
    result = await query_logs("default")
    assert result["warnings"] == ["w" * 300, "ok"]
    assert result["resourceLogs"] == []


async def test_query_logs_bounds_huge_values(fake):
    huge = log_record(0, body="y" * 10_000)
    fake({LOGS: {"resourceLogs": [resource_logs([huge])]}}, "logs")
    result = await query_logs("default")
    text = result["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["body"]["stringValue"]
    assert len(text) == MAX_STRING + len(TRUNCATED_MARK)
    assert text.endswith(TRUNCATED_MARK)


@pytest.mark.parametrize(
    "response",
    [
        {"resourceLogs": "nope"},
        {"resourceLogs": {"a": 1}},
        {"resourceLogs": [{"scopeLogs": "x"}]},
        {"resourceLogs": [{"scopeLogs": [{"logRecords": {}}]}]},
    ],
)
async def test_query_logs_malformed_response_is_response_error(fake, response):
    fake({LOGS: response}, "logs")
    with pytest.raises(Dash0ResponseError):
        await query_logs("default")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"limit": "5"},
        {"precision": "fast"},
        {"precision": None},
        {"start": "yesterday"},
        {"start": "now-0m"},
        {"start": "now+5m"},
        {"start": "now-2d"},
        {"start": "now-25h"},
        {"start": "now", "end": "now-5m"},
        {"start": "now-5m", "end": "now-5m"},
        {"start": 5},
        {"end": None},
        {"filters": "service.name=api"},
        {"filters": ["service.name"]},
        {"filters": [{"key": "a"}]},
        {"filters": [{"key": "a", "operator": "drop", "value": "x"}]},
        {"filters": [{"key": "", "operator": "is", "value": "x"}]},
        {"filters": [{"key": "a", "operator": "is"}]},
        {"filters": [{"key": "a", "operator": "is", "value": 5}]},
        {"filters": [{"key": "a", "operator": "is", "value": "x", "extra": 1}]},
        {"filters": [{"key": "a", "operator": "is_one_of", "value": "x"}]},
        {"filters": [{"key": "a", "operator": "is_one_of", "values": []}]},
        {"filters": [{"key": "a", "operator": "is_one_of", "values": [1]}]},
        {"filters": [{"key": "a", "operator": "is", "value": "x" * 1_001}]},
        {"filters": [{"key": "a", "operator": "is", "value": "x"}] * 21},
        {"filters": [{"key": "a", "operator": "is", "value": {"x": {1, 2}}}]},
    ],
)
async def test_query_logs_rejects_invalid_input_before_any_request(fake, kwargs):
    client = fake({LOGS: {"resourceLogs": []}}, "logs")
    with pytest.raises(Dash0InputError):
        await query_logs("default", **kwargs)
    assert client.calls == []


async def test_query_logs_rejects_time_overflow_before_any_request(fake):
    client = fake({LOGS: {"resourceLogs": []}}, "logs")
    with pytest.raises(Dash0InputError):
        await query_logs("default", start="now-999999d")
    assert client.calls == []


async def test_query_logs_accepts_iso_times_and_is_normalised_to_utc(fake):
    client = fake({LOGS: {"resourceLogs": []}}, "logs")
    await query_logs("default", start="2026-01-01T10:00:00+01:00", end="2026-01-01T12:00:00Z")
    assert client.calls[0][2]["timeRange"] == {
        "from": "2026-01-01T09:00:00Z",
        "to": "2026-01-01T12:00:00Z",
    }


async def test_query_logs_allows_exactly_24_hours_and_no_more(fake):
    client = fake({LOGS: {"resourceLogs": []}}, "logs")
    await query_logs("default", start="now-24h", end="now")
    await query_logs("default", start="now-1d", end="now")
    with pytest.raises(Dash0InputError, match="24 hours"):
        await query_logs("default", start="now-1441m", end="now")
    with pytest.raises(Dash0InputError, match="24 hours"):
        await query_logs("default", start="2026-01-01T00:00:00Z", end="2026-01-02T00:00:01Z")
    assert len(client.calls) == 2


async def test_query_logs_requires_a_dataset(fake):
    client = fake({LOGS: {"resourceLogs": []}}, "logs")
    with pytest.raises(TypeError):
        await query_logs()
    assert client.calls == []


@pytest.mark.parametrize(
    ("module", "key", "response", "call"),
    [
        ("logs", LOGS, {"resourceLogs": []}, lambda d: query_logs(d)),
        ("traces", SPANS, {"resourceSpans": []}, lambda d: query_spans(d)),
        ("traces", TRACE, {}, lambda d: get_trace(d, TRACE_ID)),
        ("checks", CHECKS, {"issues": []}, lambda d: query_failed_checks(d)),
        ("metrics", QUERY, prom("vector", []), lambda d: query_metrics(d, "up")),
        (
            "metrics",
            RANGE,
            prom("matrix", []),
            lambda d: query_metric_range(d, "up", "now-1h", "now"),
        ),
    ],
)
async def test_every_telemetry_tool_sends_and_echoes_the_given_dataset(
    fake, module, key, response, call
):
    client = fake({key: response}, module)
    result = await call("staging")
    assert client.calls[0][2]["dataset"] == "staging"
    assert result["dataset"] == "staging"
    with pytest.raises(Dash0InputError, match="dataset"):
        await call("not a slug")
    assert len(client.calls) == 1


# --- spans --------------------------------------------------------------------------------


async def test_query_spans_builds_body_and_keeps_otlp_groups(fake):
    response = {"resourceSpans": [resource_spans([span(0), span(1)])]}
    client = fake({SPANS: response}, "traces")
    flt = {"key": "otel.span.status.code", "operator": "is", "value": "ERROR"}
    result = await query_spans("default", [flt], start="now-30m", limit=7)
    assert client.calls == [
        (
            *SPANS,
            {
                "dataset": "default",
                "filter": [flt],
                "timeRange": {"from": "now-30m", "to": "now"},
                "pagination": {"limit": 7},
                "sampling": {"mode": "adaptive", "timeRange": {"from": "now-30m", "to": "now"}},
            },
        )
    ]
    [scope] = result["resourceSpans"][0]["scopeSpans"]
    assert scope["spans"] == [span(0), span(1)]
    assert scope["scope"] == {"name": "scope-0"}
    assert result["returned"] == 2
    assert result["truncated"] is False


async def test_query_spans_caps_to_limit(fake):
    response = {"resourceSpans": [resource_spans([span(i) for i in range(10)])]}
    fake({SPANS: response}, "traces")
    result = await query_spans("default", limit=4)
    assert len(result["resourceSpans"][0]["scopeSpans"][0]["spans"]) == 4
    assert result["returned"] == 4
    assert result["truncated"] is True


async def test_query_spans_rejects_bad_input_and_malformed_response(fake):
    fake({SPANS: {"resourceSpans": 3}}, "traces")
    with pytest.raises(Dash0ResponseError):
        await query_spans("default")
    with pytest.raises(Dash0InputError):
        await query_spans("default", precision="x")
    with pytest.raises(Dash0InputError):
        await query_spans("default", limit=500)


# --- trace --------------------------------------------------------------------------------


async def test_get_trace_default_body_has_no_time_range(fake):
    response = {
        "resourceSpans": [resource_spans([span(0), span(1)])],
        "resourceLogs": [resource_logs([log_record(0)])],
        "webEvents": [],
    }
    client = fake({TRACE: response}, "traces")
    result = await get_trace("default", TRACE_ID.upper())
    assert client.calls == [
        (*TRACE, {"traceId": TRACE_ID, "dataset": "default", "includeLinkedTraces": False})
    ]
    assert result["trace_id"] == TRACE_ID
    assert result["returned"] == {"spans": 2, "logs": 1, "web_events": 0}
    assert result["truncated"] is False
    assert "additionalResourceSpans" not in result
    assert "time_range" not in result


async def test_get_trace_with_window_and_linked_traces(fake):
    response = {
        "resourceSpans": [resource_spans([span(0)])],
        "resourceLogs": [],
        "webEvents": [],
        "additionalResourceSpans": [resource_spans([span(5), span(6)], service="other")],
        "syntheticCheckAttemptDetails": {"attempt": 1},
    }
    client = fake({TRACE: response}, "traces")
    result = await get_trace(
        "default", TRACE_ID, start="now-1h", end="now-30m", include_linked=True
    )
    assert client.calls[0][2] == {
        "traceId": TRACE_ID,
        "dataset": "default",
        "timeRange": {"from": "now-1h", "to": "now-30m"},
        "includeLinkedTraces": True,
    }
    assert result["time_range"] == {"from": "now-1h", "to": "now-30m"}
    assert result["returned"]["linked_spans"] == 2
    assert len(result["additionalResourceSpans"]) == 1
    assert result["syntheticCheckAttemptDetails"] == {"attempt": 1}


async def test_get_trace_caps_spans_and_logs(fake):
    response = {
        "resourceSpans": [resource_spans([span(i) for i in range(TRACE_SPANS + 5)])],
        "resourceLogs": [resource_logs([log_record(i) for i in range(TRACE_LOGS + 1)])],
    }
    fake({TRACE: response}, "traces")
    result = await get_trace("default", TRACE_ID)
    assert result["returned"]["spans"] == TRACE_SPANS
    assert result["returned"]["logs"] == TRACE_LOGS
    assert result["truncated"] is True
    assert result["webEvents"] == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"trace_id": ""},
        {"trace_id": "abc"},
        {"trace_id": "g" * 32},
        {"trace_id": TRACE_ID + "0"},
        {"trace_id": None},
        {"trace_id": TRACE_ID, "start": "now-1h"},
        {"trace_id": TRACE_ID, "end": "now"},
        {"trace_id": TRACE_ID, "start": "now-3d", "end": "now"},
        {"trace_id": TRACE_ID, "include_linked": "yes"},
    ],
)
async def test_get_trace_rejects_invalid_input_before_any_request(fake, kwargs):
    client = fake({TRACE: {}}, "traces")
    with pytest.raises(Dash0InputError):
        await get_trace("default", **kwargs)
    assert client.calls == []


async def test_get_trace_malformed_response(fake):
    fake({TRACE: {"resourceSpans": "x"}}, "traces")
    with pytest.raises(Dash0ResponseError):
        await get_trace("default", TRACE_ID)


# --- failed checks ------------------------------------------------------------------------


async def test_failed_checks_default_body_has_no_filter(fake):
    client = fake({CHECKS: {"issues": [issue(0)]}}, "checks")
    result = await query_failed_checks("default")
    assert client.calls == [
        (*CHECKS, {"dataset": "default", "timeRange": WINDOW, "pagination": {"limit": 50}})
    ]
    assert result == {
        "dataset": "default",
        "time_range": WINDOW,
        "active": False,
        "issues": [issue(0)],
        "returned": 1,
        "truncated": False,
    }


async def test_failed_checks_active_adds_open_issue_filter_after_caller_filters(fake):
    client = fake({CHECKS: {"issues": []}}, "checks")
    caller = {"key": "priority", "operator": "is", "value": "p1"}
    result = await query_failed_checks("default", [caller], active=True, limit=5)
    assert client.calls[0][2]["filter"] == [
        caller,
        {"key": "dash0.issue.end_time", "operator": "is_not_set"},
    ]
    assert client.calls[0][2]["pagination"] == {"limit": 5}
    assert result["active"] is True


async def test_failed_checks_does_not_mutate_the_callers_filters(fake):
    fake({CHECKS: {"issues": []}}, "checks")
    filters = [{"key": "priority", "operator": "is", "value": "p1"}]
    await query_failed_checks("default", filters, active=True)
    assert filters == [{"key": "priority", "operator": "is", "value": "p1"}]


async def test_failed_checks_caps_to_limit(fake):
    fake({CHECKS: {"issues": [issue(i) for i in range(8)]}}, "checks")
    result = await query_failed_checks("default", limit=3)
    assert [item["id"] for item in result["issues"]] == ["issue-0", "issue-1", "issue-2"]
    assert result["returned"] == 3
    assert result["truncated"] is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"active": "true"},
        {"active": 1},
        {"limit": 0},
        {"start": "now-2d"},
        {"filters": [{"key": "a", "operator": "nope", "value": "x"}]},
    ],
)
async def test_failed_checks_reject_invalid_input(fake, kwargs):
    client = fake({CHECKS: {"issues": []}}, "checks")
    with pytest.raises(Dash0InputError):
        await query_failed_checks("default", **kwargs)
    assert client.calls == []


async def test_failed_checks_malformed_response(fake):
    fake({CHECKS: {"issues": {"a": 1}}}, "checks")
    with pytest.raises(Dash0ResponseError):
        await query_failed_checks("default")


# --- PromQL -------------------------------------------------------------------------------


async def test_query_metrics_instant_body_and_result(fake):
    response = prom("vector", [sample(0), sample(1)], warnings=["careful"])
    client = fake({QUERY: response}, "metrics")
    result = await query_metrics("default", "  up == 1  ", time="now-5m")
    assert client.calls == [
        (*QUERY, {"dataset": "default", "query": "up == 1", "time": "now-5m", "limit": 51})
    ]
    assert result == {
        "dataset": "default",
        "status": "success",
        "data": {"resultType": "vector", "result": [sample(0), sample(1)]},
        "warnings": ["careful"],
        "truncated": False,
    }


async def test_query_metrics_omits_time_by_default(fake):
    client = fake({QUERY: prom("scalar", [1_700_000_000, "3"])}, "metrics")
    result = await query_metrics("default", "vector(3)")
    assert client.calls[0][2] == {"dataset": "default", "query": "vector(3)", "limit": 51}
    assert result["data"] == {"resultType": "scalar", "result": [1_700_000_000, "3"]}
    assert result["truncated"] is False


async def test_query_metrics_truncates_series_beyond_limit(fake):
    fake({QUERY: prom("vector", [sample(i) for i in range(6)])}, "metrics")
    result = await query_metrics("default", "up", limit=2)
    assert result["data"]["result"] == [sample(0), sample(1)]
    assert result["truncated"] is True
    assert result["total_series"] == 6


async def test_query_metrics_time_accepts_iso(fake):
    client = fake({QUERY: prom("vector", [])}, "metrics")
    await query_metrics("default", "up", time="2026-01-01T00:00:00Z")
    assert client.calls[0][2]["time"] == "2026-01-01T00:00:00Z"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"promql": ""},
        {"promql": "   "},
        {"promql": None},
        {"promql": 5},
        {"promql": "up" * 3_000},
        {"promql": "up", "time": "soon"},
        {"promql": "up", "time": 5},
        {"promql": "up", "limit": 0},
        {"promql": "up", "limit": 101},
    ],
)
async def test_query_metrics_rejects_invalid_input(fake, kwargs):
    client = fake({QUERY: prom("vector", [])}, "metrics")
    with pytest.raises(Dash0InputError):
        await query_metrics("default", **kwargs)
    assert client.calls == []


async def test_query_metric_range_body_and_matrix_result(fake):
    response = prom("matrix", [series(0, points=3)], warnings=[])
    client = fake({RANGE: response}, "metrics")
    result = await query_metric_range(
        "default", "rate(x[5m])", "now-1h", "now", step="5m", limit=10
    )
    assert client.calls == [
        (
            *RANGE,
            {
                "dataset": "default",
                "query": "rate(x[5m])",
                "start": "now-1h",
                "end": "now",
                "step": "5m",
                "limit": 11,
            },
        )
    ]
    assert result["data"] == {"resultType": "matrix", "result": [series(0, points=3)]}
    assert result["truncated"] is False


async def test_query_metric_range_default_step_is_one_minute(fake):
    client = fake({RANGE: prom("matrix", [])}, "metrics")
    await query_metric_range("default", "up", "now-1h", "now")
    assert client.calls[0][2]["step"] == "1m"
    assert client.calls[0][2]["limit"] == 51


async def test_query_metric_range_keeps_every_point_of_a_full_day(fake):
    points = 1_441
    fake({RANGE: prom("matrix", [series(0, points=points)])}, "metrics")
    result = await query_metric_range("default", "up", "now-24h", "now")
    assert len(result["data"]["result"][0]["values"]) == points


async def test_query_metric_range_truncates_series(fake):
    fake({RANGE: prom("matrix", [series(i) for i in range(5)])}, "metrics")
    result = await query_metric_range("default", "up", "now-1h", "now", limit=2)
    assert len(result["data"]["result"]) == 2
    assert result["truncated"] is True
    assert result["total_series"] == 5


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start": "now", "end": "now-1h"},
        {"start": "now-25h", "end": "now"},
        {"start": "now-1h", "end": "now", "step": "1"},
        {"start": "now-1h", "end": "now", "step": "0s"},
        {"start": "now-1h", "end": "now", "step": "fast"},
        {"start": "now-1h", "end": "now", "step": 60},
        {"start": "now-24h", "end": "now", "step": "1s"},
        {"start": "now-1h", "end": "now", "limit": 0},
        {"start": "later", "end": "now"},
    ],
)
async def test_query_metric_range_rejects_invalid_input(fake, kwargs):
    client = fake({RANGE: prom("matrix", [])}, "metrics")
    with pytest.raises(Dash0InputError):
        await query_metric_range("default", "up", **kwargs)
    assert client.calls == []


@pytest.mark.parametrize(
    "response",
    [
        {"status": "error", "error": "bad"},
        {"status": "success"},
        {"status": "success", "data": []},
        {"status": "success", "data": {"result": []}},
        {"status": "success", "data": {"resultType": "vector", "result": "x"}},
        {},
    ],
)
async def test_prometheus_malformed_or_unsuccessful_is_response_error(fake, response):
    fake({QUERY: response}, "metrics")
    with pytest.raises(Dash0ResponseError):
        await query_metrics("default", "up")


async def test_prometheus_errors_from_the_client_pass_through(fake):
    fake({QUERY: Dash0RequestRejectedError("Dash0 rejected the request: parse error")}, "metrics")
    with pytest.raises(Dash0RequestRejectedError, match="parse error"):
        await query_metrics("default", "up{")


# --- policy -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        lambda: query_logs("default"),
        lambda: query_spans("default"),
        lambda: get_trace("default", TRACE_ID),
        lambda: query_failed_checks("default"),
        lambda: query_metrics("default", "up"),
        lambda: query_metric_range("default", "up", "now-1h", "now"),
        lambda: list_datasets(),
    ],
)
async def test_every_tool_is_gated_by_read_policy(fake, policy, call):
    client = fake(
        {key: {} for key in (LOGS, SPANS, TRACE, QUERY, RANGE, CHECKS, DATASETS)},
        "logs",
        "traces",
        "checks",
        "metrics",
        "datasets",
    )
    policy({"dash0": {"read": {"enabled": False}}})
    with pytest.raises(Dash0PolicyError, match="reads are disabled"):
        await call()
    policy({"dash0": {"read": {"enabled": True, "scope": ["x"]}}})
    with pytest.raises(Dash0PolicyError, match="scope is not supported"):
        await call()
    assert client.calls == []


# --- registry and validation helpers ------------------------------------------------------


def test_registered_tools_are_the_dataset_list_telemetry_reads_and_asset_list_get_pairs():
    names = {key for key in plugin_tools() if key.startswith("dash0.")}
    assets = (
        ("dashboards", "dashboard"),
        ("check_rules", "check_rule"),
        ("views", "view"),
        ("synthetic_checks", "synthetic_check"),
        ("slos", "slo"),
        ("recording_rules", "recording_rule"),
        ("signal_to_metrics", "signal_to_metrics"),
    )
    assert names == {
        "dash0.list_datasets",
        "dash0.query_logs",
        "dash0.query_metrics",
        "dash0.query_metric_range",
        "dash0.query_spans",
        "dash0.get_trace",
        "dash0.query_failed_checks",
        *(f"dash0.list_{plural}" for plural, _ in assets),
        *(f"dash0.get_{singular}" for _, singular in assets),
    }
    for key in names:
        fn = plugin_tools()[key]
        assert fn._plugin == "dash0" and fn._namespace == "dash0"


def test_tool_signatures_match_the_contract():
    import inspect

    expected = {
        "list_datasets": "() -> 'dict'",
        "query_logs": "(dataset: 'str', filters: 'list | None' = None, start: 'str' = 'now-15m', end: 'str' = 'now', limit: 'int' = 50, precision: 'str' = 'adaptive') -> 'dict'",
        "query_metrics": "(dataset: 'str', promql: 'str', time: 'str | None' = None, limit: 'int' = 50) -> 'dict'",
        "query_metric_range": "(dataset: 'str', promql: 'str', start: 'str', end: 'str', step: 'str' = '1m', limit: 'int' = 50) -> 'dict'",
        "query_spans": "(dataset: 'str', filters: 'list | None' = None, start: 'str' = 'now-15m', end: 'str' = 'now', limit: 'int' = 50, precision: 'str' = 'adaptive') -> 'dict'",
        "get_trace": "(dataset: 'str', trace_id: 'str', start: 'str | None' = None, end: 'str | None' = None, include_linked: 'bool' = False) -> 'dict'",
        "query_failed_checks": "(dataset: 'str', filters: 'list | None' = None, start: 'str' = 'now-15m', end: 'str' = 'now', active: 'bool' = False, limit: 'int' = 50) -> 'dict'",
    }
    for name, signature in expected.items():
        assert str(inspect.signature(plugin_tools()[f"dash0.{name}"])) == signature


def test_relative_times_resolve_against_a_supplied_clock():
    now = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    window, length = validation.time_range("NOW-90m", "now", now=now)
    assert window == {"from": "now-90m", "to": "now"}
    assert length == timedelta(minutes=90)
    window, length = validation.time_range("2026-05-01T00:00:00", "now", now=now)
    assert window["from"] == "2026-05-01T00:00:00Z"
    assert length == timedelta(hours=12)


def test_bound_cuts_depth_lists_and_strings():
    deep: dict = {}
    cursor = deep
    for _ in range(30):
        cursor["a"] = {}
        cursor = cursor["a"]
    assert TRUNCATED_MARK in str(bound(deep))
    assert len(bound(list(range(5_000)))) == 500
    assert bound({"k": None, "n": 1.5, "b": True}) == {"k": None, "n": 1.5, "b": True}
