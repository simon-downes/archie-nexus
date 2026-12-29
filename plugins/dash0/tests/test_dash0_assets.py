"""Dash0 configuration-read tests: endpoint mapping, query parameters, validation, bounds,
malformed responses, errors, policy and the no-write / no-arbitrary-path boundary (no network)."""

import inspect

import httpx
import pytest
from archie_agent.exec.plugin import install_context, plugin_tools
from archie_plugins.dash0 import assets
from archie_plugins.dash0 import client as client_module
from archie_plugins.dash0.client import (
    ASSET_ROOTS,
    Dash0AuthorizationError,
    Dash0Client,
    Dash0ConfigurationError,
    Dash0InputError,
    Dash0NotFoundError,
    Dash0PolicyError,
    Dash0ResponseError,
    allowed,
)
from archie_plugins.dash0.formatting import MAX_STRING, TRUNCATED_MARK
from dash0_fakes import API_URL, AUTH_TOKEN, asset, dash0_context

# family -> (list tool, get tool, endpoint root)
FAMILIES = {
    "dashboards": ("list_dashboards", "get_dashboard", "/api/dashboards"),
    "check_rules": ("list_check_rules", "get_check_rule", "/api/alerting/check-rules"),
    "views": ("list_views", "get_view", "/api/views"),
    "synthetic_checks": ("list_synthetic_checks", "get_synthetic_check", "/api/synthetic-checks"),
    "slos": ("list_slos", "get_slo", "/api/slos"),
    "recording_rules": ("list_recording_rules", "get_recording_rule", "/api/recording-rules"),
    "signal_to_metrics": (
        "list_signal_to_metrics",
        "get_signal_to_metrics",
        "/api/signal-to-metrics",
    ),
}
LIST_TOOLS = [pytest.param(f, *v, id=f) for f, v in FAMILIES.items()]


def _list_response(family, items):
    """Signal-to-metrics wraps its list in an object; every other family returns an array."""
    return {"signalToMetrics": items} if family == "signal_to_metrics" else items


def _tool(name):
    return getattr(assets, name)


def _install(fake, method_path, response):
    return fake({method_path: response}, "assets")


# --- endpoint mapping and shape ------------------------------------------------------------


def test_the_seven_families_are_exactly_the_documented_roots():
    assert {family: root for family, (_, _, root) in FAMILIES.items()} == ASSET_ROOTS


@pytest.mark.parametrize(("family", "list_name", "get_name", "root"), LIST_TOOLS)
async def test_list_calls_the_family_root_with_only_the_dataset(
    fake, family, list_name, get_name, root
):
    client = _install(fake, ("GET", root), _list_response(family, [asset(1), asset(2)]))
    result = await _tool(list_name)("default")
    assert client.calls == [("GET", root, None)]
    assert client.queries == [{"dataset": "default"}]
    assert result == {
        "dataset": "default",
        "family": family,
        "assets": [asset(1), asset(2)],
        "returned": 2,
        "truncated": False,
    }


@pytest.mark.parametrize(("family", "list_name", "get_name", "root"), LIST_TOOLS)
async def test_get_calls_the_family_item_path_with_only_the_dataset(
    fake, family, list_name, get_name, root
):
    definition = asset(7, spec={"display": {"name": "x"}})
    client = _install(fake, ("GET", f"{root}/origin_7"), definition)
    result = await _tool(get_name)("default", "origin_7")
    assert client.calls == [("GET", f"{root}/origin_7", None)]
    assert client.queries == [{"dataset": "default"}]
    assert result == {
        "dataset": "default",
        "family": family,
        "asset_id": "origin_7",
        "definition": definition,
        "truncated": False,
    }


@pytest.mark.parametrize(("family", "list_name", "get_name", "root"), LIST_TOOLS)
async def test_results_are_json_serializable(fake, family, list_name, get_name, root):
    import json

    _install(fake, ("GET", root), _list_response(family, [asset(1)]))
    json.dumps(await _tool(list_name)("default"))
    _install(fake, ("GET", f"{root}/a"), asset(1))
    json.dumps(await _tool(get_name)("default", "a"))


async def test_given_dataset_is_the_only_query_parameter(fake):
    client = _install(fake, ("GET", "/api/dashboards"), [])
    result = await assets.list_dashboards("production", limit=3)
    assert client.queries == [{"dataset": "production"}]
    assert result["dataset"] == "production"
    client = _install(fake, ("GET", "/api/dashboards/abc"), asset(1))
    assert (await assets.get_dashboard(" production ", "abc"))["dataset"] == "production"
    assert client.queries == [{"dataset": "production"}]


@pytest.mark.parametrize("bad", [None, "", "a b", "x/y", "../other", "a" * 200, 7], ids=repr)
@pytest.mark.parametrize(("family", "list_name", "get_name", "root"), LIST_TOOLS)
async def test_invalid_dataset_is_an_input_error_before_any_request(
    fake, family, list_name, get_name, root, bad
):
    client = fake({("GET", root): [], ("GET", f"{root}/a"): asset(1)}, "assets")
    with pytest.raises(Dash0InputError, match="dataset"):
        await _tool(list_name)(bad)
    with pytest.raises(Dash0InputError, match="dataset"):
        await _tool(get_name)(bad, "a")
    assert client.calls == []


async def test_get_accepts_an_origin_as_well_as_an_id(fake):
    origin = "dash0-operator_cluster-1_ns:my.rule@v1~x=y"
    client = _install(fake, ("GET", f"/api/slos/{origin}"), asset(1))
    assert (await assets.get_slo("default", origin))["asset_id"] == origin
    assert client.calls[0][1] == f"/api/slos/{origin}"


# --- limits and bounds ---------------------------------------------------------------------


async def test_list_limit_defaults_to_50_and_truncates_locally(fake):
    items = [asset(n) for n in range(80)]
    _install(fake, ("GET", "/api/views"), items)
    result = await assets.list_views("default")
    assert result["returned"] == 50
    assert result["assets"] == items[:50]
    assert result["truncated"] is True
    assert result["total"] == 80


@pytest.mark.parametrize("limit", [1, 100])
async def test_list_limit_bounds_are_inclusive(fake, limit):
    _install(fake, ("GET", "/api/slos"), [asset(n) for n in range(150)])
    assert (await assets.list_slos("default", limit))["returned"] == limit


@pytest.mark.parametrize("limit", [0, -1, 101, True, 1.5, "5", None])
async def test_invalid_limit_is_an_input_error_before_any_request(fake, limit):
    client = _install(fake, ("GET", "/api/slos"), [])
    with pytest.raises(Dash0InputError, match="limit"):
        await assets.list_slos("default", limit)
    assert client.calls == []


async def test_exact_limit_is_not_truncated(fake):
    _install(fake, ("GET", "/api/slos"), [asset(n) for n in range(5)])
    result = await assets.list_slos("default", 5)
    assert (result["returned"], result["truncated"]) == (5, False)
    assert "total" not in result


async def test_signal_to_metrics_has_more_marks_truncated(fake):
    _install(
        fake,
        ("GET", "/api/signal-to-metrics"),
        {"signalToMetrics": [asset(1)], "hasMore": True, "total": 9},
    )
    result = await assets.list_signal_to_metrics("default")
    assert (result["returned"], result["truncated"]) == (1, True)


async def test_large_list_items_are_bounded_and_flagged(fake):
    items = [asset(1, spec={"expr": "x" * (MAX_STRING + 50), "many": list(range(900))})]
    _install(fake, ("GET", "/api/recording-rules"), items)
    result = await assets.list_recording_rules("default")
    spec = result["assets"][0]["spec"]
    assert spec["expr"] == "x" * MAX_STRING + TRUNCATED_MARK
    assert len(spec["many"]) == 500
    assert result["truncated"] is True


async def test_large_definition_is_bounded_and_flagged(fake):
    deep: dict = {}
    cursor = deep
    for _ in range(30):
        cursor["a"] = {}
        cursor = cursor["a"]
    definition = asset(1, query="q" * (MAX_STRING + 1), nested=deep)
    _install(fake, ("GET", "/api/dashboards/big"), definition)
    result = await assets.get_dashboard("default", "big")
    assert result["definition"]["query"].endswith(TRUNCATED_MARK)
    assert TRUNCATED_MARK in str(result["definition"]["nested"])
    assert result["truncated"] is True
    assert result["definition"]["id"] == "asset-1"


async def test_empty_list_is_valid(fake):
    _install(fake, ("GET", "/api/dashboards"), [])
    assert (await assets.list_dashboards("default"))["returned"] == 0


# --- identifier validation -----------------------------------------------------------------

BAD_IDS = [
    "",
    " ",
    " abc",
    "abc ",
    "a b",
    "a/b",
    "/abc",
    "abc/",
    "..",
    ".",
    "../auth-tokens",
    "a?x=1",
    "a#frag",
    "a%2Fb",
    "a\\b",
    "a\nb",
    "abc\n",
    "a\x00b",
    "a\x7fb",
    "a\tb",
    "é",
    "a" * 257,
    ".hidden",
    "-x",
    None,
    123,
    ["a"],
    {"id": "a"},
    b"abc",
]


@pytest.mark.parametrize("bad", BAD_IDS, ids=repr)
@pytest.mark.parametrize(("family", "list_name", "get_name", "root"), LIST_TOOLS)
async def test_invalid_asset_id_is_an_input_error_before_any_request(
    fake, family, list_name, get_name, root, bad
):
    client = _install(fake, ("GET", f"{root}/x"), asset(1))
    with pytest.raises(Dash0InputError, match="asset_id"):
        await _tool(get_name)("default", bad)
    assert client.calls == []


@pytest.mark.parametrize("good", ["a", "0", "_x", "a" * 256, "abc-123_x.y", "A:b@c~d=e"])
async def test_valid_asset_ids_are_sent_unchanged(fake, good):
    client = _install(fake, ("GET", f"/api/views/{good}"), asset(1))
    assert (await assets.get_view("default", good))["asset_id"] == good
    assert client.calls[0][1] == f"/api/views/{good}"


async def test_reserved_asset_routes_are_not_asset_ids(fake):
    for family, name in (
        ("synthetic_checks", "get_synthetic_check"),
        ("signal_to_metrics", "get_signal_to_metrics"),
    ):
        client = _install(fake, ("GET", f"{ASSET_ROOTS[family]}/x"), asset(1))
        with pytest.raises(Dash0InputError, match="asset_id"):
            await _tool(name)("default", "locations" if family == "synthetic_checks" else "test")
        assert client.calls == []


# --- malformed responses -------------------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [{}, {"items": []}, "x", 1, None, [1], ["a"], [None], [asset(1), "x"], [[asset(1)]]],
    ids=repr,
)
async def test_malformed_array_lists_are_response_errors(fake, response):
    _install(fake, ("GET", "/api/dashboards"), response)
    with pytest.raises(Dash0ResponseError, match="malformed dashboards list"):
        await assets.list_dashboards("default")


@pytest.mark.parametrize(
    "response",
    [[], {}, {"signalToMetrics": None}, {"signalToMetrics": {}}, {"signalToMetrics": [1]}, "x"],
    ids=repr,
)
async def test_malformed_signal_to_metrics_lists_are_response_errors(fake, response):
    _install(fake, ("GET", "/api/signal-to-metrics"), response)
    with pytest.raises(Dash0ResponseError, match="malformed signal_to_metrics list"):
        await assets.list_signal_to_metrics("default")


@pytest.mark.parametrize("response", [[], [asset(1)], "x", 1, None], ids=repr)
async def test_malformed_definitions_are_response_errors(fake, response):
    _install(fake, ("GET", "/api/slos/a"), response)
    with pytest.raises(Dash0ResponseError, match="malformed slos definition"):
        await assets.get_slo("default", "a")


# --- errors and policy ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        Dash0NotFoundError("Dash0 resource was not found"),
        Dash0AuthorizationError("Dash0 authorization denied"),
    ],
)
async def test_client_errors_pass_through_unchanged(fake, error):
    fake({("GET", "/api/views"): error, ("GET", "/api/views/a"): error}, "assets")
    with pytest.raises(type(error), match=str(error)):
        await assets.list_views("default")
    with pytest.raises(type(error), match=str(error)):
        await assets.get_view("default", "a")


CALLS = [
    pytest.param(lambda n=name: _tool(n)("default"), id=name)
    for _, (name, _, _) in FAMILIES.items()
] + [
    pytest.param(lambda n=name: _tool(n)("default", "a"), id=name)
    for _, (_, name, _) in FAMILIES.items()
]


@pytest.mark.parametrize("call", CALLS)
async def test_every_asset_tool_is_gated_by_read_policy(fake, policy, call):
    client = fake(
        {("GET", root): [] for _, _, root in FAMILIES.values()}
        | {("GET", f"{root}/a"): {} for _, _, root in FAMILIES.values()},
        "assets",
    )
    policy({"dash0": {"read": {"enabled": False}}})
    with pytest.raises(Dash0PolicyError, match="reads are disabled"):
        await call()
    policy({"dash0": {"read": {"enabled": True, "scope": ["x"]}}})
    with pytest.raises(Dash0PolicyError, match="scope is not supported"):
        await call()
    assert client.calls == []


@pytest.mark.parametrize("url", ["", None, "https://evil.example"])
async def test_bad_api_url_fails_before_any_request(tmp_path, url):
    install_context(dash0_context(tmp_path, settings={"api_url": url}))
    with pytest.raises(Dash0ConfigurationError):
        await assets.list_dashboards("default")
    with pytest.raises(Dash0ConfigurationError):
        await assets.get_dashboard("default", "a")


# --- registry and signatures ---------------------------------------------------------------


def test_registered_asset_tools_are_exactly_the_fourteen_reads():
    names = {key for key in plugin_tools() if key.startswith("dash0.")}
    expected = {f"dash0.{name}" for pair in FAMILIES.values() for name in pair[:2]}
    assert len(expected) == 14
    assert expected <= names
    for key in expected:
        fn = plugin_tools()[key]
        assert fn._plugin == "dash0" and fn._namespace == "dash0"


@pytest.mark.parametrize(("family", "list_name", "get_name", "root"), LIST_TOOLS)
def test_signatures_take_a_dataset_and_no_kind_or_path_argument(family, list_name, get_name, root):
    assert (
        str(inspect.signature(_tool(list_name))) == "(dataset: 'str', limit: 'int' = 50) -> 'dict'"
    )
    assert str(inspect.signature(_tool(get_name))) == "(dataset: 'str', asset_id: 'str') -> 'dict'"


def test_no_write_or_other_resource_tools_are_registered():
    forbidden = (
        "create",
        "update",
        "delete",
        "put",
        "patch",
        "post",
        "import",
        "notification",
        "team",
        "member",
        "token",
        "raw",
        "request",
        "asset",
    )
    names = [key.removeprefix("dash0.") for key in plugin_tools() if key.startswith("dash0.")]
    # Datasets are only listed; no tool reads, creates or changes one dataset.
    assert [name for name in names if "dataset" in name] == ["list_datasets"]
    for name in names:
        assert name.split("_")[0] in {"list", "get", "query"}, name
        assert not any(word in name for word in forbidden), name


# --- client boundary: GET only, fixed roots, no arbitrary path -----------------------------


def _client(handler, seen=None):
    def record(request):
        if seen is not None:
            seen.append(request)
        return handler(request)

    return Dash0Client(AUTH_TOKEN, API_URL, transport=httpx.MockTransport(record))


ROOTS = list(ASSET_ROOTS.values())


@pytest.mark.parametrize("root", ROOTS)
async def test_client_sends_asset_gets_with_bearer_token_and_dataset_query(root):
    seen = []
    client = _client(lambda request: httpx.Response(200, json=[]), seen)
    assert await client.request("GET", root, params={"dataset": "prod"}) == []
    assert await client.request("GET", f"{root}/abc-1", params={"dataset": "prod"}) == []
    assert [str(r.url) for r in seen] == [
        f"{API_URL}{root}?dataset=prod",
        f"{API_URL}{root}/abc-1?dataset=prod",
    ]
    assert {r.method for r in seen} == {"GET"}
    assert seen[0].headers["Authorization"] == f"Bearer {AUTH_TOKEN}"
    assert seen[0].content == b""


def test_allowlist_permits_only_the_fixed_roots_and_a_valid_id():
    for root in ROOTS:
        assert allowed("GET", root)
        assert allowed("GET", f"{root}/abc")
    assert client_module._ALLOWED == {m for m in client_module._ALLOWED if m[0] == "POST"}


@pytest.mark.parametrize("root", ROOTS)
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "get"])
async def test_asset_roots_refuse_every_non_get_method(root, method):
    seen = []
    client = _client(lambda request: httpx.Response(200, json={}), seen)
    for path in (root, f"{root}/abc"):
        with pytest.raises(Dash0PolicyError):
            await client.request(method, path, params={"dataset": "d"})
    assert seen == []


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/api",
        "/api/",
        "/api/dashboards/",
        "/api/dashboards//",
        "/api/dashboards/a/b",
        "/api/dashboards/..",
        "/api/dashboards/.",
        "/api/dashboards/%2e%2e",
        "/api/dashboards/a%2Fb",
        "/api/dashboards/a?x=1",
        "/api/dashboards/a#f",
        "/api/dashboards/a b",
        "/api/dashboards/a\n",
        "/api/dashboards/" + "a" * 257,
        "/api/synthetic-checks/locations",
        "/api/signal-to-metrics/test",
        "/api/slos/a/reset",
        "/api/dashboardsx",
        "/api/dashboards.json",
        "/api/alerting",
        "/api/alerting/check-rules/a/b",
        "/api/alerting/failed-checks",
        "/api/alerting/notification-channels",
        "/api/notification-channels",
        "/api/teams",
        "/api/members",
        "/api/datasets/",
        "/api/datasets/default",
        "/api/auth-tokens",
        "/api/auth-tokens/a",
        "/api/logs",
        "/api/prometheus/api/v1/query",
        "/v1/dashboards",
        "api/dashboards",
        "https://evil.example/api/dashboards",
        "//evil.example/api/dashboards",
    ],
)
async def test_get_outside_the_fixed_roots_is_refused_without_sending(path):
    seen = []
    client = _client(lambda request: httpx.Response(200, json={}), seen)
    with pytest.raises(Dash0PolicyError):
        await client.request("GET", path, params={"dataset": "d"})
    assert seen == []


@pytest.mark.parametrize(
    "params",
    [
        None,
        {},
        {"dataset": ""},
        {"dataset": "a b"},
        {"dataset": 1},
        {"dataset": "d", "limit": "5"},
        {"dataset": "d", "originPrefix": "x"},
        {"limit": "5"},
    ],
    ids=repr,
)
async def test_get_requires_exactly_the_dataset_query_parameter(params):
    seen = []
    client = _client(lambda request: httpx.Response(200, json={}), seen)
    with pytest.raises(Dash0PolicyError):
        await client.request("GET", "/api/dashboards", params=params)
    assert seen == []


async def test_get_takes_no_body_and_post_takes_no_query():
    seen = []
    client = _client(lambda request: httpx.Response(200, json={}), seen)
    with pytest.raises(Dash0PolicyError):
        await client.request("GET", "/api/views", json={"x": 1}, params={"dataset": "d"})
    with pytest.raises(Dash0PolicyError):
        await client.request("POST", "/api/logs", json={}, params={"dataset": "d"})
    assert seen == []


async def test_get_accepts_an_array_or_object_but_never_a_scalar():
    ok = _client(lambda request: httpx.Response(200, json={"a": 1}))
    assert await ok.request("GET", "/api/views", params={"dataset": "d"}) == {"a": 1}
    for response in (
        httpx.Response(200, json="x"),
        httpx.Response(200, json=None),
        httpx.Response(200, json=3),
        httpx.Response(200, text="<html>"),
    ):
        with pytest.raises(Dash0ResponseError):
            await _client(lambda request, r=response: r).request(
                "GET", "/api/views", params={"dataset": "d"}
            )


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (404, Dash0NotFoundError),
        (403, Dash0AuthorizationError),
        (500, Dash0ResponseError),
    ],
)
async def test_asset_get_http_errors_are_typed_and_never_leak_the_token(status, error):
    client = _client(lambda request: httpx.Response(status, json={"error": f"bad {AUTH_TOKEN}"}))
    with pytest.raises(error) as caught:
        await client.request("GET", "/api/slos/missing", params={"dataset": "d"})
    assert AUTH_TOKEN not in str(caught.value)
