"""CircleCI workflow tool tests (no network)."""

import httpx
import pytest
from archie_plugins.circleci.client import (
    CircleCiInputError,
    CircleCiNotFoundError,
    CircleCiPolicyError,
    CircleCiResponseError,
)
from archie_plugins.circleci.workflows import get_workflow, list_workflow_jobs
from circleci_fakes import JOB_ID, PROJECT_ID, RUN_ID, WORKFLOW_ID, job_resource, workflow_resource


async def test_get_workflow_is_normalised(fake):
    client = fake({f"/api/v3/workflows/{WORKFLOW_ID}": workflow_resource(tag="v1")}, "workflows")
    result = await get_workflow(WORKFLOW_ID)
    assert client.calls == [("one", f"/api/v3/workflows/{WORKFLOW_ID}", {})]
    assert result == {
        "id": WORKFLOW_ID,
        "name": "build",
        "tag": "v1",
        "phase": "ended",
        "outcome": "failed",
        "current_outcome": "failed",
        "created_at": "2026-10-01T10:00:01Z",
        "ended_at": "2026-10-01T10:05:00Z",
        "run_id": RUN_ID,
        "project_id": PROJECT_ID,
    }


async def test_get_workflow_drops_unknown_members(fake):
    resource = workflow_resource()
    resource["attributes"]["auto_rerun"] = {"number": 1, "max_reruns": 2}
    resource["attributes"]["secret_blob"] = {"token": "hunter2"}
    resource["references"]["user"] = {"id": "u1"}
    fake({f"/api/v3/workflows/{WORKFLOW_ID}": resource}, "workflows")
    result = await get_workflow(WORKFLOW_ID)
    assert "hunter2" not in str(result)
    assert set(result) == {
        "id",
        "name",
        "tag",
        "phase",
        "outcome",
        "current_outcome",
        "created_at",
        "ended_at",
        "run_id",
        "project_id",
    }


async def test_get_workflow_without_an_id_is_a_response_error(fake):
    fake({f"/api/v3/workflows/{WORKFLOW_ID}": {"attributes": {}}}, "workflows")
    with pytest.raises(CircleCiResponseError):
        await get_workflow(WORKFLOW_ID)


async def test_list_workflow_jobs_reads_one_page_and_keeps_the_cursor(fake):
    client = fake({"/api/v3/jobs": ([job_resource()], "next-9")}, "workflows")
    result = await list_workflow_jobs(WORKFLOW_ID, limit=5, cursor="offset:0")
    assert client.calls == [
        (
            "page",
            "/api/v3/jobs",
            {"filter[workflow_id]": WORKFLOW_ID, "page[limit]": 5},
        )
    ]
    assert result == {
        "workflow_id": WORKFLOW_ID,
        "jobs": [
            {
                "id": JOB_ID,
                "number": 3,
                "name": "test",
                "type": "build",
                "phase": "ended",
                "outcome": "failed",
                "started_at": "2026-10-01T10:00:05Z",
                "ended_at": "2026-10-01T10:04:00Z",
                "run_id": RUN_ID,
                "project_id": PROJECT_ID,
            }
        ],
        "next_cursor": None,
    }


async def test_list_workflow_jobs_makes_exactly_one_request(api):
    def handler(request):
        assert request.url.path == "/api/v3/jobs"
        assert dict(request.url.params) == {
            "filter[workflow_id]": WORKFLOW_ID,
            "page[limit]": "20",
        }
        return httpx.Response(
            200, json={"data": [job_resource()], "page": {"next": "more", "prev": None}}
        )

    requests = api(handler)
    result = await list_workflow_jobs(WORKFLOW_ID)
    assert len(requests) == 1
    assert result["next_cursor"] is None


async def test_list_workflow_jobs_empty_collection_is_distinct_from_failure(api):
    api(lambda request: httpx.Response(200, json={"data": [], "page": {"next": None}}))
    assert await list_workflow_jobs(WORKFLOW_ID) == {
        "workflow_id": WORKFLOW_ID,
        "jobs": [],
        "next_cursor": None,
    }


async def test_list_workflow_jobs_bounds_an_oversized_provider_response(fake):
    items = [job_resource(job_id=f"job-{i}") for i in range(130)]
    fake({"/api/v3/jobs": (items, None)}, "workflows")
    result = await list_workflow_jobs(WORKFLOW_ID)
    assert len(result["jobs"]) == 20
    assert result["jobs_truncated"] is True
    assert result["next_cursor"] == "offset:20"


async def test_list_workflow_jobs_uses_local_cursor_to_reach_later_jobs(fake):
    items = [job_resource(job_id=f"job-{i}") for i in range(45)]
    client = fake({"/api/v3/jobs": (items, "provider-cursor-ignored")}, "workflows")

    result = await list_workflow_jobs(WORKFLOW_ID, limit=20, cursor="offset:20")

    assert client.calls == [
        ("page", "/api/v3/jobs", {"filter[workflow_id]": WORKFLOW_ID, "page[limit]": 20})
    ]
    assert [item["id"] for item in result["jobs"]] == [f"job-{i}" for i in range(20, 40)]
    assert result["next_cursor"] == "offset:40"


async def test_list_workflow_jobs_job_without_an_id_is_a_response_error(fake):
    fake({"/api/v3/jobs": ([{"attributes": {"name": "x"}}], None)}, "workflows")
    with pytest.raises(CircleCiResponseError):
        await list_workflow_jobs(WORKFLOW_ID)


@pytest.mark.parametrize(
    ("fn", "kwargs"),
    [
        (get_workflow, {"workflow_id": ""}),
        (get_workflow, {"workflow_id": "not-a-uuid"}),
        (get_workflow, {"workflow_id": f"{WORKFLOW_ID}/cancel"}),
        (get_workflow, {"workflow_id": None}),
        (list_workflow_jobs, {"workflow_id": ""}),
        (list_workflow_jobs, {"workflow_id": WORKFLOW_ID, "limit": 0}),
        (list_workflow_jobs, {"workflow_id": WORKFLOW_ID, "limit": 21}),
        (list_workflow_jobs, {"workflow_id": WORKFLOW_ID, "limit": 2.5}),
        (list_workflow_jobs, {"workflow_id": WORKFLOW_ID, "cursor": ""}),
        (list_workflow_jobs, {"workflow_id": WORKFLOW_ID, "cursor": "a b"}),
    ],
)
async def test_invalid_input_makes_no_request(fake, fn, kwargs):
    client = fake({}, "workflows")
    with pytest.raises(CircleCiInputError):
        await fn(**kwargs)
    assert client.calls == []


async def test_disabled_policy_blocks_both_tools_before_any_request(fake, policy):
    client = fake({}, "workflows")
    policy({"circleci": {"read": {"enabled": False}}})
    with pytest.raises(CircleCiPolicyError):
        await get_workflow(WORKFLOW_ID)
    with pytest.raises(CircleCiPolicyError):
        await list_workflow_jobs(WORKFLOW_ID)
    assert client.calls == []


async def test_missing_workflow_is_not_found(api):
    api(lambda request: httpx.Response(404, json={"error": {"detail": "nope"}}))
    with pytest.raises(CircleCiNotFoundError):
        await get_workflow(WORKFLOW_ID)
