"""Dash0 dataset-list tests: request shape, normalisation, malformed responses and the client
boundary for the one org-level read (no network)."""

import json

import httpx
import pytest
from archie_plugins.dash0.client import (
    DATASETS_PATH,
    Dash0AuthorizationError,
    Dash0Client,
    Dash0PolicyError,
    Dash0ResponseError,
    allowed,
)
from archie_plugins.dash0.datasets import list_datasets
from archie_plugins.dash0.formatting import MAX_DATASETS
from dash0_fakes import API_URL, AUTH_TOKEN

DATASETS = ("GET", "/api/datasets")


def dataset(slug, name=None, *, label=None):
    """A dataset as Dash0 lists it; ``label`` sets the older ``dash0.com/id`` label."""
    metadata: dict = {"name": name or slug.title()}
    if label is not None:
        metadata["labels"] = {"dash0.com/id": label, "dash0.com/origin": f"api-{label}"}
    spec = {} if slug is None else {"slug": slug, "retention": {"logs": {"days": 30}}}
    return {
        "apiVersion": "dash0.com/v1alpha1",
        "kind": "Dash0Dataset",
        "metadata": metadata,
        "spec": spec,
    }


async def test_list_datasets_sends_a_bare_get_and_keeps_slug_and_name(fake):
    client = fake({DATASETS: [dataset("default", "Default"), dataset("staging")]}, "datasets")
    result = await list_datasets()
    assert client.calls == [("GET", "/api/datasets", None)]
    assert client.queries == [None]
    assert result == {
        "datasets": [
            {"slug": "default", "name": "Default"},
            {"slug": "staging", "name": "Staging"},
        ],
        "returned": 2,
        "truncated": False,
    }
    json.dumps(result)


async def test_slug_falls_back_to_the_id_label_and_items_without_one_are_left_out(fake):
    legacy = dataset(None, "Legacy", label="legacy")
    nameless = {"metadata": {}, "spec": {"slug": "x"}}
    unusable = {"metadata": {"name": "No slug"}, "spec": {}}
    fake({DATASETS: [legacy, nameless, unusable]}, "datasets")
    result = await list_datasets()
    assert result["datasets"] == [{"slug": "legacy", "name": "Legacy"}, {"slug": "x", "name": None}]


async def test_long_dataset_lists_are_capped(fake):
    fake({DATASETS: [dataset(f"d{n}") for n in range(MAX_DATASETS + 3)]}, "datasets")
    result = await list_datasets()
    assert (result["returned"], result["truncated"]) == (MAX_DATASETS, True)


@pytest.mark.parametrize(
    "response", [{}, {"datasets": []}, "x", None, [1], [dataset("a"), "b"]], ids=repr
)
async def test_malformed_dataset_lists_are_response_errors(fake, response):
    fake({DATASETS: response}, "datasets")
    with pytest.raises(Dash0ResponseError, match="malformed dataset list"):
        await list_datasets()


async def test_authorization_errors_pass_through(fake):
    fake({DATASETS: Dash0AuthorizationError("Dash0 authorization denied")}, "datasets")
    with pytest.raises(Dash0AuthorizationError):
        await list_datasets()


# --- client boundary -----------------------------------------------------------------------


def _client(seen):
    def record(request):
        seen.append(request)
        return httpx.Response(200, json=[])

    return Dash0Client(AUTH_TOKEN, API_URL, transport=httpx.MockTransport(record))


async def test_client_sends_the_dataset_list_without_query_or_body():
    seen = []
    assert await _client(seen).request("GET", DATASETS_PATH) == []
    assert str(seen[0].url) == f"{API_URL}/api/datasets"
    assert seen[0].headers["Authorization"] == f"Bearer {AUTH_TOKEN}"
    assert seen[0].content == b""


@pytest.mark.parametrize(
    ("params", "body"),
    [({"dataset": "default"}, None), ({}, None), (None, {"x": 1})],
    ids=repr,
)
async def test_dataset_list_refuses_parameters_and_bodies(params, body):
    seen = []
    with pytest.raises(Dash0PolicyError, match="take no parameters"):
        await _client(seen).request("GET", DATASETS_PATH, json=body, params=params)
    assert seen == []


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "get"])
def test_dataset_list_is_get_only(method):
    assert allowed("GET", DATASETS_PATH)
    assert not allowed(method, DATASETS_PATH)
    assert not allowed("GET", f"{DATASETS_PATH}/default")
