"""CircleCI project resolution and run tool tests (no network)."""

import contextvars
import json
import sys
from contextlib import asynccontextmanager

import httpx
import pytest
from archie_agent.exec.envelope import Envelope
from archie_agent.exec.plugin import plugin_tools
from archie_agent.exec.runner import run
from archie_agent.exec.tools import get_all_tools
from archie_plugins.circleci.client import (
    CircleCiAuthenticationError,
    CircleCiInputError,
    CircleCiNotFoundError,
    CircleCiRateLimitError,
    CircleCiResponseError,
)
from archie_plugins.circleci.runs import get_run, list_runs
from circleci_fakes import API_TOKEN, PROJECT_ID, RUN_ID, run_resource

SLUG = "gh/acme/api"
PUBLIC = {
    "get_job",
    "get_job_output",
    "get_run",
    "get_workflow",
    "list_runs",
    "list_workflow_jobs",
}
PROJECT = {"id": PROJECT_ID, "attributes": {"name": "api", "is_followed": True}}


async def test_list_runs_resolves_the_slug_then_reads_one_page(fake):
    client = fake(
        {
            "/api/v3/projects": ([PROJECT], None),
            "/api/v3/runs": ([run_resource()], "next-1"),
        },
        "runs",
    )
    result = await list_runs(SLUG, limit=5, cursor="cur-0")
    assert client.calls == [
        ("page", "/api/v3/projects", {"filter[slug]": SLUG}),
        (
            "page",
            "/api/v3/runs",
            {"filter[project_id]": PROJECT_ID, "page[limit]": 5, "page[cursor]": "cur-0"},
        ),
    ]
    assert result["project"] == {"id": PROJECT_ID, "slug": SLUG, "name": "api"}
    assert result["next_cursor"] == "next-1"
    assert result["runs"] == [
        {
            "id": RUN_ID,
            "number": 7,
            "phase": "ended",
            "current_outcome": "failed",
            "created_at": "2026-10-01T10:00:00Z",
            "errors": [],
            "warnings": [],
            "branch": "main",
            "tag": None,
            "revision": "abc123",
            "event_type": "push",
            "pipeline_id": "55555555-5555-4555-8555-555555555555",
        }
    ]


async def test_list_runs_defaults_to_ten_and_omits_the_cursor_on_the_first_page(api):
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        if request.url.path == "/api/v3/projects":
            return httpx.Response(200, json={"data": [PROJECT], "page": {"next": None}})
        return httpx.Response(200, json={"data": [], "page": {"next": None}})

    requests = api(handler)
    result = await list_runs(SLUG)
    assert result["runs"] == []
    assert result["next_cursor"] is None
    assert [r.url.path for r in requests] == ["/api/v3/projects", "/api/v3/runs"]
    assert seen == [
        {"filter[slug]": SLUG},
        {"filter[project_id]": PROJECT_ID, "page[limit]": "10"},
    ]


async def test_list_runs_never_follows_the_provider_cursor(api):
    def handler(request):
        if request.url.path == "/api/v3/projects":
            return httpx.Response(200, json={"data": [PROJECT]})
        return httpx.Response(
            200, json={"data": [run_resource()], "page": {"next": "more", "prev": None}}
        )

    requests = api(handler)
    result = await list_runs(SLUG, limit=20)
    assert result["next_cursor"] == "more"
    assert len(requests) == 2  # project resolution plus exactly one collection request


async def test_list_runs_bounds_nested_records(fake):
    workflows = [{"id": f"w{i}", "name": f"n{i}", "phase": "ended"} for i in range(70)]
    noisy = run_resource(
        errors=[{"type": "config", "message": f"m{i}", "extra": "x"} for i in range(30)],
        warnings=[{"type": "w", "message": "m", "url": "https://u"}] * 25,
        workflows={"items": workflows, "total_count": 70, "is_truncated": True},
        parameters={"deploy_token": "hunter2"},
    )
    noisy["references"]["event"]["attributes"]["vcs"]["commit"] = {"subject": "s" * 5000}
    fake({"/api/v3/projects": ([PROJECT], None), "/api/v3/runs": ([noisy], None)}, "runs")
    (result,) = (await list_runs(SLUG))["runs"]
    assert len(result["errors"]) == 20
    assert result["errors"][0] == {"type": "config", "message": "m0"}
    assert len(result["warnings"]) == 20
    assert "url" not in result["warnings"][0]
    assert len(result["workflows"]["items"]) == 50
    assert result["workflows"]["total_count"] == 70
    assert result["workflows"]["is_truncated"] is True
    assert "hunter2" not in json.dumps(result)
    assert "parameters" not in result


async def test_list_runs_redacts_error_and_vcs_text(fake):
    noisy = run_resource(errors=[{"type": "config", "message": f"token {API_TOKEN}"}])
    noisy["references"]["event"]["attributes"]["vcs"]["branch"] = API_TOKEN
    fake({"/api/v3/projects": ([PROJECT], None), "/api/v3/runs": ([noisy], None)}, "runs")

    result = (await list_runs(SLUG))["runs"][0]

    assert API_TOKEN not in json.dumps(result)
    assert result["errors"][0]["message"] == "token [REDACTED]"
    assert result["branch"] == "[REDACTED]"


async def test_list_runs_unknown_project_is_not_found_before_runs(fake):
    client = fake({"/api/v3/projects": ([], None)}, "runs")
    with pytest.raises(CircleCiNotFoundError):
        await list_runs(SLUG)
    assert [call[1] for call in client.calls] == ["/api/v3/projects"]


async def test_list_runs_multiple_projects_is_a_response_error(fake):
    client = fake(
        {"/api/v3/projects": ([PROJECT, {**PROJECT, "id": "other"}], None)},
        "runs",
    )
    with pytest.raises(CircleCiResponseError):
        await list_runs(SLUG)
    assert len(client.calls) == 1


async def test_list_runs_project_without_an_id_is_a_response_error(fake):
    fake({"/api/v3/projects": ([{"attributes": {"name": "api"}}], None)}, "runs")
    with pytest.raises(CircleCiResponseError):
        await list_runs(SLUG)


async def test_list_runs_run_without_an_id_is_a_response_error(fake):
    fake(
        {"/api/v3/projects": ([PROJECT], None), "/api/v3/runs": ([{"attributes": {}}], None)},
        "runs",
    )
    with pytest.raises(CircleCiResponseError):
        await list_runs(SLUG)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"project_slug": ""},
        {"project_slug": "acme/api"},
        {"project_slug": "gh/acme"},
        {"project_slug": "gh/acme/api/extra"},
        {"project_slug": "gh/../api"},
        {"project_slug": "gh/acme/api?x=1"},
        {"project_slug": "gh/ac me/api"},
        {"project_slug": None},
        {"project_slug": 5},
        {"project_slug": SLUG, "limit": 0},
        {"project_slug": SLUG, "limit": 21},
        {"project_slug": SLUG, "limit": True},
        {"project_slug": SLUG, "limit": "5"},
        {"project_slug": SLUG, "cursor": ""},
        {"project_slug": SLUG, "cursor": "has space"},
        {"project_slug": SLUG, "cursor": "x" * 2001},
        {"project_slug": SLUG, "cursor": 5},
    ],
)
async def test_list_runs_rejects_invalid_input_before_any_request(fake, kwargs):
    client = fake({}, "runs")
    with pytest.raises(CircleCiInputError):
        await list_runs(**kwargs)
    assert client.calls == []


async def test_get_run_returns_one_normalised_run_without_follow_ups(fake):
    client = fake({f"/api/v3/runs/{RUN_ID}": run_resource()}, "runs")
    result = await get_run(RUN_ID.upper())
    assert client.calls == [("one", f"/api/v3/runs/{RUN_ID}", {})]
    assert result["id"] == RUN_ID
    assert result["branch"] == "main"
    assert "workflows" not in result


@pytest.mark.parametrize("value", ["", "  ", "abc", "../runs", f"{RUN_ID}/rerun", None, 7])
async def test_get_run_rejects_non_uuid_ids_before_any_request(fake, value):
    client = fake({}, "runs")
    with pytest.raises(CircleCiInputError):
        await get_run(value)
    assert client.calls == []


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, CircleCiAuthenticationError),
        (404, CircleCiNotFoundError),
        (429, CircleCiRateLimitError),
    ],
)
async def test_get_run_maps_provider_failures_without_leaking_the_token(api, status, error):
    api(lambda request: httpx.Response(status, json={"error": {"detail": API_TOKEN}}))
    with pytest.raises(error) as caught:
        await get_run(RUN_ID)
    assert API_TOKEN not in str(caught.value)


async def test_get_run_with_a_malformed_envelope_is_a_response_error(api):
    api(lambda request: httpx.Response(200, json={"data": [run_resource()]}))
    with pytest.raises(CircleCiResponseError):
        await get_run(RUN_ID)


def test_registration_exposes_exactly_the_circleci_surface():
    tools = plugin_tools()
    names = {key.split(".", 1)[1] for key in tools if key.startswith("circleci.")}
    assert names == PUBLIC
    core = get_all_tools()
    for name in PUBLIC:
        fn = tools[f"circleci.{name}"]
        assert fn._plugin == "circleci" and fn._namespace == "circleci"
        assert f"circleci.{name}" not in core


def test_runner_exposes_circleci_namespace(tmp_path, monkeypatch):
    seen = []

    class Client:
        secret = ""

        async def get_one(self, path, params=None):
            seen.append(path)
            return run_resource()

    @asynccontextmanager
    async def factory():
        yield Client()

    monkeypatch.setattr(sys.modules[get_run.__module__], "circleci_client", factory)
    (tmp_path / "main.py").write_text(
        f"async def main():\n    return await circleci.get_run('{RUN_ID}')\n"
    )
    (tmp_path / "context.json").write_text(
        json.dumps(
            {
                "policy": {"circleci": {"read": {"enabled": True}}},
                "settings": {},
                "enabled": ["circleci"],
            }
        )
    )
    # run() installs contextvars without resetting them; isolate them from later tests.
    contextvars.copy_context().run(run, tmp_path)
    envelope = Envelope.read(tmp_path)
    assert envelope.ok is True, envelope.error
    assert envelope.return_value["id"] == RUN_ID
    assert seen == [f"/api/v3/runs/{RUN_ID}"]
