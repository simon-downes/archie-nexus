"""tasks.create, tasks.list and tasks.get against a recording local API."""

import pytest
from archie_agent.exec.plugin import install_context
from archie_agent.local_api import LocalApiError
from archie_plugins import tasks
from archie_plugins.tasks import TasksError, TasksPolicyError
from archie_shared.plugins import load_manifests
from tasks_fakes import tasks_context


def test_manifest_needs_no_credential_and_gates_reads_and_writes_on_by_default():
    manifest = load_manifests()["tasks"]
    assert manifest.manifest.credential is None
    assert manifest.manifest.namespaces == ["tasks"]
    assert manifest.policy.read.enabled is True
    assert manifest.policy.write is not None and manifest.policy.write.enabled is True


async def test_create_sends_the_fields_given_and_says_it_is_pending(fake_api):
    result = await tasks.create("Fix it", "Fix the build.", tier="deep")
    assert fake_api.calls == [
        (
            "POST",
            "/tasks",
            {"op": "create", "title": "Fix it", "prompt": "Fix the build.", "tier": "deep"},
        )
    ]
    assert result["task"]["state"] == "pending"
    assert "T-42 is pending" in result["message"]
    assert "approve" in result["message"]


async def test_create_passes_workspace_and_backend(fake_api):
    await tasks.create("t", "p", workspace="other", backend="kiro")
    assert fake_api.calls[0][2] == {
        "op": "create",
        "title": "t",
        "prompt": "p",
        "workspace": "other",
        "backend": "kiro",
    }


async def test_get_accepts_t_ids_and_list_sends_the_limit(fake_api):
    got = await tasks.get("T-42")
    found = await tasks.list(limit=5)
    assert [call[2] for call in fake_api.calls] == [
        {"op": "get", "id": 42},
        {"op": "list", "limit": 5},
    ]
    assert got["prompt"] == "Fix the build."
    assert "prompt" not in found[0]


@pytest.mark.parametrize("bad", ["abc", "T-", 0, -1])
async def test_get_refuses_a_bad_id_without_calling(fake_api, bad):
    with pytest.raises(TasksError, match="not a task id"):
        await tasks.get(bad)
    assert fake_api.calls == []


async def test_the_orchestrators_reason_is_raised(fake_api):
    fake_api.answers["create"] = LocalApiError("HTTP 400: no workspace named 'x'", 400)
    with pytest.raises(TasksError, match="no workspace named 'x'") as caught:
        await tasks.create("t", "p", workspace="x")
    assert "unknown" not in str(caught.value)


@pytest.mark.parametrize("status", [None, 503])
async def test_a_create_with_no_answer_has_an_unknown_outcome(fake_api, status):
    fake_api.answers["create"] = LocalApiError("can't reach the agent", status)
    with pytest.raises(TasksError, match="outcome is unknown"):
        await tasks.create("t", "p")


async def test_a_get_with_no_answer_is_a_plain_failure(fake_api):
    fake_api.answers["get"] = LocalApiError("can't reach the agent", None)
    with pytest.raises(TasksError) as caught:
        await tasks.get(1)
    assert "unknown" not in str(caught.value)


async def test_write_policy_off_blocks_create_only(fake_api, tmp_path):
    install_context(tasks_context(tmp_path, write=False))
    with pytest.raises(TasksPolicyError, match="creating tasks is disabled"):
        await tasks.create("t", "p")
    assert (await tasks.get(42))["id"] == 42
    assert [call[2]["op"] for call in fake_api.calls] == ["get"]


async def test_read_policy_off_blocks_list_and_get(fake_api, tmp_path):
    install_context(tasks_context(tmp_path, read=False))
    with pytest.raises(TasksPolicyError):
        await tasks.get(42)
    with pytest.raises(TasksPolicyError):
        await tasks.list()
    assert fake_api.calls == []


def test_no_function_approves_edits_starts_or_deletes():
    public = {name for name in dir(tasks) if not name.startswith("_")}
    for verb in ("approve", "edit", "update", "start", "delete", "run_again"):
        assert verb not in public
