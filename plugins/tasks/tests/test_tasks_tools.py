"""The tasks plugin's tools against a fake local API (plan 131 M1, M3)."""

import os
import stat

import pytest
from archie_agent.exec.plugin import ToolError
from archie_plugins import tasks as plugin
from archie_plugins.tasks import files

TASK = {"id": 42, "title": "Fix it", "status": "pending"}
BOUND = {
    "id": 42,
    "title": "Fix it",
    "status": "in_progress",
    "brief": "# Brief",
    "plan": "# Plan",
    "review": None,
    "result": None,
}


@pytest.fixture(autouse=True)
def tasks_dir(tmp_path, monkeypatch):
    """Working files go to a per-test directory, never ``/tmp/archie-tasks``."""
    folder = tmp_path / "archie-tasks"
    monkeypatch.setattr(files, "TASKS_DIR", folder)
    return folder


@pytest.fixture
def calls(monkeypatch):
    """Record each local API call and answer like the orchestrator would."""
    seen = []

    def request(method, path, payload):
        seen.append((method, path, payload))
        if payload["op"] == "list":
            return {"tasks": [TASK]}
        return {"task": BOUND if payload["op"] == "start" else TASK}

    monkeypatch.setattr(plugin.local_api, "request", request)
    return seen


async def test_create_sends_every_field_and_returns_the_task(calls):
    result = await plugin.create("Fix it", "Please fix", "Brief", skill="task", sources=["s"])
    assert result == TASK
    assert calls == [
        (
            "POST",
            "/tasks",
            {
                "op": "create",
                "title": "Fix it",
                "request": "Please fix",
                "brief": "Brief",
                "skill": "task",
                "sources": ["s"],
            },
        )
    ]


async def test_create_defaults_to_build_and_omits_no_sources(calls):
    await plugin.create("t", "r", "b")
    assert calls[0][2] == {
        "op": "create",
        "title": "t",
        "request": "r",
        "brief": "b",
        "skill": "build",
    }


@pytest.mark.parametrize("value", [42, "42", "T-42", "t-42", " T-42 "])
async def test_get_accepts_a_number_or_a_t_id(calls, value):
    assert await plugin.get(value) == TASK
    assert calls == [("POST", "/tasks", {"op": "get", "id": 42})]


@pytest.mark.parametrize(
    "value", ["T-", "abc", 0, -1, True, "T-4x", 4.0, "T-\u00b2", "1" * 20, 2**63]
)
async def test_get_rejects_a_bad_id_without_calling(calls, value):
    with pytest.raises(plugin.TasksError, match="not a task id"):
        await plugin.get(value)
    assert calls == []


async def test_list_sends_statuses_as_a_list_and_the_limit(calls):
    assert await plugin.list() == [TASK]
    assert await plugin.list(status="done", limit=5) == [TASK]
    assert await plugin.list(status=["pending", "ready"]) == [TASK]
    assert [payload for _, _, payload in calls] == [
        {"op": "list", "limit": 20},
        {"op": "list", "limit": 5, "status": ["done"]},
        {"op": "list", "limit": 20, "status": ["pending", "ready"]},
    ]


async def test_an_error_raises_a_tool_error_with_the_orchestrators_message(monkeypatch):
    def refuse(method, path, payload):
        raise plugin.local_api.LocalApiError("HTTP 404: there is no task T-9")

    monkeypatch.setattr(plugin.local_api, "request", refuse)
    with pytest.raises(plugin.TasksError, match="tasks.get failed: HTTP 404: there is no task T-9"):
        await plugin.get(9)
    assert issubclass(plugin.TasksError, ToolError)


def test_the_tools_are_registered_in_the_tasks_namespace():
    from archie_agent.exec.plugin import plugin_tools

    names = {key for key in plugin_tools() if key.startswith("tasks.")}
    assert names == {
        "tasks.create",
        "tasks.start",
        "tasks.get",
        "tasks.list",
        "tasks.save",
        "tasks.finish",
    }


# ---------------------------------------------------------------------------
# start, save, finish and the working files (M3)
# ---------------------------------------------------------------------------


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


async def test_start_by_id_writes_the_present_artefacts_with_private_modes(calls, tasks_dir):
    result = await plugin.start("T-42")
    assert calls == [("POST", "/tasks", {"op": "start", "id": 42})]
    folder = tasks_dir / "T-42"
    assert result == {
        **BOUND,
        "files": {
            name: str(folder / f"{name}.md") for name in ("brief", "plan", "review", "result")
        },
    }
    assert (folder / "brief.md").read_text() == "# Brief"
    assert (folder / "plan.md").read_text() == "# Plan"
    assert not (folder / "review.md").exists()
    assert not (folder / "result.md").exists()
    assert (_mode(tasks_dir), _mode(folder), _mode(folder / "plan.md")) == (0o700, 0o700, 0o600)


async def test_start_never_replaces_an_existing_working_file(calls, tasks_dir):
    """In one container the local file is the newest copy; only missing files are written."""
    folder = tasks_dir / "T-42"
    folder.mkdir(parents=True)
    (folder / "review.md").write_text("local review")
    (folder / "plan.md").write_text("unsaved plan edits")  # the record has "# Plan"
    os.chmod(folder, 0o755)
    await plugin.start(42)
    assert (folder / "review.md").read_text() == "local review"
    assert (folder / "plan.md").read_text() == "unsaved plan edits"
    assert (folder / "brief.md").read_text() == "# Brief"  # missing, so written
    assert _mode(folder) == 0o700
    await plugin.start(42)  # safe to call again
    assert (folder / "plan.md").read_text() == "unsaved plan edits"


async def test_start_without_id_sends_the_new_tasks_fields(calls):
    await plugin.start(title="Fix it", request="Please", brief="B", sources=["s"])
    assert calls[0][2] == {
        "op": "start",
        "title": "Fix it",
        "request": "Please",
        "brief": "B",
        "skill": "build",
        "sources": ["s"],
    }


async def test_start_with_an_id_and_new_task_fields_is_refused(calls):
    with pytest.raises(plugin.TasksError, match="id alone"):
        await plugin.start(42, title="Fix it")
    assert calls == []


async def test_start_refuses_a_symlink_at_a_working_file_path(calls, tasks_dir, tmp_path):
    folder = tasks_dir / "T-42"
    folder.mkdir(parents=True, mode=0o700)
    target = tmp_path / "elsewhere.md"
    target.write_text("keep me")
    (folder / "plan.md").symlink_to(target)
    with pytest.raises(ToolError, match="cannot write the working files"):
        await plugin.start(42)
    assert target.read_text() == "keep me"


async def test_start_refuses_a_symlinked_task_directory(calls, tasks_dir, tmp_path):
    tasks_dir.mkdir(mode=0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tasks_dir / "T-42").symlink_to(elsewhere)
    with pytest.raises(ToolError, match="not a directory of this user's"):
        await plugin.start(42)
    assert list(elsewhere.iterdir()) == []


def _working(tasks_dir, **texts):
    folder = tasks_dir / "T-42"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, text in texts.items():
        (folder / f"{name}.md").write_text(text)
    return folder


async def test_save_sends_the_working_files_text(calls, tasks_dir):
    _working(tasks_dir, plan="## Milestones\n\n- one")
    assert await plugin.save("T-42", "plan") == TASK
    assert calls == [
        (
            "POST",
            "/tasks",
            {"op": "save", "id": 42, "artefact": "plan", "text": "## Milestones\n\n- one"},
        )
    ]


async def test_save_without_the_file_names_its_path(calls, tasks_dir):
    with pytest.raises(plugin.TasksError, match=str(tasks_dir / "T-42" / "review.md")):
        await plugin.save(42, "review")
    with pytest.raises(plugin.TasksError, match="artefact must be one of"):
        await plugin.save(42, "notes")
    assert calls == []


async def test_save_refuses_a_symlink_and_an_oversized_file(calls, tasks_dir, tmp_path):
    folder = _working(tasks_dir, review="x" * (1024 * 1024 + 1))
    secret = tmp_path / "secret"
    secret.write_text("secret")
    (folder / "plan.md").symlink_to(secret)
    with pytest.raises(ToolError, match="cannot read"):
        await plugin.save(42, "plan")
    with pytest.raises(ToolError, match="over 1 MiB"):
        await plugin.save(42, "review")
    assert calls == []


async def test_finish_sends_every_present_file(calls, tasks_dir):
    _working(tasks_dir, brief="B", plan="P", result="R")
    assert await plugin.finish("T-42") == TASK
    assert calls == [
        ("POST", "/tasks", {"op": "finish", "id": 42, "brief": "B", "plan": "P", "result": "R"})
    ]


async def test_finish_requires_result_md(calls, tasks_dir):
    _working(tasks_dir, plan="P")
    with pytest.raises(plugin.TasksError, match=str(tasks_dir / "T-42" / "result.md")):
        await plugin.finish(42)
    assert calls == []


async def test_finish_skips_blank_optional_files(calls, tasks_dir):
    """The orchestrator refuses a blank artefact (400), so an empty brief, plan or review
    isn't sent."""
    _working(tasks_dir, brief="", plan="  \n", review="Round 1", result="R")
    await plugin.finish(42)
    assert calls == [
        ("POST", "/tasks", {"op": "finish", "id": 42, "review": "Round 1", "result": "R"})
    ]


async def test_finish_refuses_a_blank_result_naming_its_path(calls, tasks_dir):
    _working(tasks_dir, plan="P", result=" \n")
    with pytest.raises(plugin.TasksError, match="missing or blank") as raised:
        await plugin.finish(42)
    assert str(tasks_dir / "T-42" / "result.md") in str(raised.value)
    assert calls == []


@pytest.mark.parametrize("status", [None, 503])
@pytest.mark.parametrize("operation", ["create", "start"])
async def test_a_create_or_start_without_an_answer_says_the_outcome_is_unknown(
    monkeypatch, operation, status
):
    """A timeout, no socket or the agent's 503: the write may have committed upstream."""

    def lost(method, path, payload):
        raise plugin.local_api.LocalApiError("timed out", status)

    monkeypatch.setattr(plugin.local_api, "request", lost)
    call = plugin.create("t", "r", "b") if operation == "create" else plugin.start(42)
    with pytest.raises(plugin.TasksError, match="outcome is unknown") as raised:
        await call
    assert "tasks.list" in str(raised.value) and "tasks.get" in str(raised.value)


@pytest.mark.parametrize(("operation", "status"), [("create", 400), ("start", 409), ("get", 503)])
async def test_other_failures_dont_claim_an_unknown_outcome(monkeypatch, operation, status):
    def refuse(method, path, payload):
        raise plugin.local_api.LocalApiError(f"HTTP {status}: no", status)

    monkeypatch.setattr(plugin.local_api, "request", refuse)
    calls = {
        "create": lambda: plugin.create("t", "r", "b"),
        "start": lambda: plugin.start(42),
        "get": lambda: plugin.get(1),
    }
    with pytest.raises(plugin.TasksError) as raised:
        await calls[operation]()
    assert "outcome is unknown" not in str(raised.value)
