"""POST /api/agent/tasks: sessions create (always pending), list and get tasks."""

import tempfile
from pathlib import Path

import msgspec
import pytest
from archie_orchestrator.app import app
from archie_orchestrator.store import db_path
from archie_orchestrator.tasks import TaskService, bare_tool_name
from archie_shared.agent_sync import token_hash
from archie_shared.config import ConfigError, home_dir
from archie_shared.plugins.config import PluginConfig, PluginPolicyConfig, PolicyBlockConfig
from archie_shared.plugins.manifest import load_manifests
from archie_shared.schemas import NexusConfig
from starlette.testclient import TestClient

from tests.session_fakes import record, serve

TOKEN = "agent-token-tasks-0001"
CALLER = "proj-01ktasks0001"
OWNER = "user-owner-1"


@pytest.fixture(autouse=True)
def _workspaces(monkeypatch, per_test_dirs):
    """Workspaces ``proj`` and ``w`` under the default ``workspace_root`` (``~/dev``)."""
    home = Path(tempfile.mkdtemp(prefix="user-", dir=per_test_dirs))
    for name in ("proj", "w"):
        (home / "dev" / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture
def wired(session_logs):
    """A tracker with one live session holding TOKEN, and the task service on the app.

    Depends on ``session_logs`` so the logs it writes are where the service reads them."""
    with serve(app) as tracker:
        item = record(CALLER)
        tracker.store.insert(item, agent_token_hash=token_hash(TOKEN), owner_id=OWNER)
        tracker._records[CALLER] = item
        service = TaskService(db_path(home_dir()), tracker)
        woken = []
        service.on_approved = lambda: woken.append(True)
        app.state.task_service = service
        try:
            yield service, tracker, woken
        finally:
            del app.state.task_service


def _post(body, token: str | None = TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    content = body if isinstance(body, bytes) else msgspec.json.encode(body)
    return TestClient(app).post("/api/agent/tasks", content=content, headers=headers)


CREATE = {"op": "create", "title": "Fix it", "prompt": "Fix the build."}


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------


def test_create_stores_a_pending_task_with_its_provenance(wired):
    service, _, woken = wired
    response = _post({**CREATE, "tier": "deep"})
    assert response.status_code == 200
    task = response.json()["task"]
    assert task["state"] == "pending"
    assert (task["title"], task["prompt"], task["tier"]) == ("Fix it", "Fix the build.", "deep")
    assert (task["workspace"], task["backend"], task["model"]) == ("proj", None, None)
    assert (task["created_from"], task["created_by"], task["untrusted"]) == (CALLER, OWNER, False)
    assert task["approved_at"] is None and task["approved_by"] is None
    assert woken == []
    assert service.store.queued() == []


def test_create_takes_a_workspace_and_backend(wired):
    task = _post({**CREATE, "workspace": "w", "backend": "kiro"}).json()["task"]
    assert (task["workspace"], task["backend"]) == ("w", "kiro")


def test_create_records_no_owner_when_the_session_has_none(wired):
    service, tracker, _ = wired
    other = "proj-01ktasks0002"
    tracker.store.insert(record(other), agent_token_hash=token_hash("other-token"))
    tracker._records[other] = record(other)
    task = _post(CREATE, token="other-token").json()["task"]
    assert (task["created_from"], task["created_by"]) == (other, None)


@pytest.mark.parametrize(
    ("change", "status", "message"),
    [
        ({"approve": True}, 400, "unknown field"),
        ({"approved_at": "2026-12-01T10:00:00+00:00"}, 400, "unknown field"),
        ({"approved_by": OWNER}, 400, "unknown field"),
        ({"model": "bedrock-claude-opus-5-5"}, 400, "unknown field"),
        ({"session_id": CALLER}, 400, "unknown field"),
        ({"workspace": "missing"}, 400, "no workspace named 'missing'"),
        ({"title": ""}, 400, "title"),
        ({"tier": "huge"}, 400, "tier"),
        ({"prompt": "x" * (64 * 1024 + 1)}, 413, "64 KiB"),
    ],
)
def test_create_refuses_approval_and_bad_fields(wired, change, status, message):
    service = wired[0]
    response = _post({**CREATE, **change})
    assert response.status_code == status
    assert message in response.json()["error"]
    assert service.store.list() == []


# ---------------------------------------------------------------------------
# untrusted (D9)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "tool_input", "scope", "expected"),
    [
        ("web_fetch", {"url": "https://example.com"}, None, True),
        ("web_search", {"query": "x"}, None, True),
        ("web_fetch", {"url": "https://example.com"}, "tu-sub", True),  # a subagent's
        ("shell", {"command": "agent-browser open https://example.com"}, None, True),
        ("exec", {"source": "async def main():\n    return await slack.history('C1')"}, None, True),
        ("exec", {"source": "x = await mail.search(query='in:inbox')"}, None, True),
        ("exec", {"source": "await incident_io.list_incidents()"}, None, True),
        ("exec", {"source": "await jira . get_issue('A-1')"}, None, True),
        ("@archie/web_fetch", {"url": "https://example.com"}, None, True),  # Kiro-style names
        ("archie___web_search", {"query": "x"}, None, True),
        ("@archie/exec", {"source": "await notion.search('x')"}, None, True),
        ("shell", {"command": "ls -la"}, None, False),
        ("read", {"path": "slack.md"}, None, False),
        ("exec", {"source": "await tasks.create(title='t', prompt='p')"}, None, False),
        ("exec", {"source": "my_slack.history = 1"}, None, False),
        ("exec", {"source": "await sessions.find()"}, None, False),
    ],
)
def test_untrusted_is_set_from_the_callers_log(
    wired, session_logs, name, tool_input, scope, expected
):
    session_logs.write(
        CALLER,
        [
            session_logs.user("hello"),
            session_logs.tool_call(name, tool_input, tool_use_id="tu1", scope=scope),
        ],
    )
    task = _post(CREATE).json()["task"]
    assert task["untrusted"] is expected


def test_untrusted_is_false_without_a_log_or_with_an_unreadable_one(wired, session_logs, caplog):
    assert _post(CREATE).json()["task"]["untrusted"] is False  # no log yet
    (session_logs.dir / f"{CALLER}.jsonl").mkdir()  # a directory can't be read as a log
    response = _post(CREATE)
    assert response.status_code == 200 and response.json()["task"]["untrusted"] is False
    assert "untrusted check" in caplog.text


def test_untrusted_namespaces_come_from_the_plugin_manifests(wired, session_logs):
    service = wired[0]
    session_logs.write(
        CALLER, [session_logs.tool_call("exec", {"source": "await drive.list()"}, tool_use_id="t")]
    )
    assert _post(CREATE).json()["task"]["untrusted"] is True  # google's drive namespace
    tasks_only = {"tasks": load_manifests()["tasks"]}
    service.manifests = lambda: tasks_only
    assert _post(CREATE).json()["task"]["untrusted"] is False  # no google manifest, no drive


@pytest.mark.parametrize(
    ("name", "bare"),
    [
        ("@archie/shell", "shell"),
        ("archie___exec", "exec"),
        ("archie/read", "read"),
        ("exec", "exec"),
    ],
)
def test_bare_tool_name(name, bare):
    assert bare_tool_name(name) == bare


# ---------------------------------------------------------------------------
# get and list
# ---------------------------------------------------------------------------


def test_get_and_list(wired):
    first = _post(CREATE).json()["task"]
    second = _post({**CREATE, "title": "Second"}).json()["task"]

    got = _post({"op": "get", "id": f"T-{first['id']}"})
    listed = _post({"op": "list"})
    one = _post({"op": "list", "limit": 1})

    assert got.status_code == 200 and got.json() == {"task": first}
    assert listed.status_code == 200
    tasks = listed.json()["tasks"]
    assert [t["id"] for t in tasks] == [second["id"], first["id"]]
    assert all("prompt" not in t for t in tasks)
    assert tasks[0]["state"] == "pending"
    assert [t["id"] for t in one.json()["tasks"]] == [second["id"]]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"op": "get", "id": 42}, 404),
        ({"op": "get", "id": "abc"}, 400),
        ({"op": "get"}, 400),
        ({"op": "get", "id": 1, "extra": 1}, 400),
        ({"op": "list", "limit": 0}, 400),
        ({"op": "list", "limit": 101}, 400),
        ({"op": "list", "limit": True}, 400),
        ({"op": "list", "status": "pending"}, 400),
    ],
)
def test_get_and_list_refuse_bad_bodies(wired, body, status):
    response = _post(body)
    assert response.status_code == status
    assert set(response.json()) == {"error"}


# ---------------------------------------------------------------------------
# No agent path approves, edits, starts or deletes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "op", ["approve", "update", "edit", "start", "delete", "run_again", "run-again", None, 1]
)
def test_other_ops_are_400_and_change_nothing(wired, op):
    service = wired[0]
    task = _post(CREATE).json()["task"]
    body = {"id": task["id"], "title": "changed", "approve": True}
    if op is not None:
        body["op"] = op
    response = _post(body)
    assert response.status_code == 400
    assert "unknown op" in response.json()["error"]
    stored = service.store.get(task["id"])
    assert (stored.title, stored.approved_at, stored.session_id) == ("Fix it", None, None)
    assert service.store.list()[0].id == task["id"] and len(service.store.list()) == 1


@pytest.mark.parametrize("body", [b"not json", b"[1]", b""])
def test_a_body_that_is_not_an_object_is_400(wired, body):
    response = _post(body)
    assert response.status_code == 400
    assert wired[0].store.list() == []


@pytest.mark.parametrize("token", [None, "", "wrong-token"])
def test_without_a_live_sessions_token_it_is_401(wired, token):
    response = _post(CREATE, token=token)
    assert response.status_code == 401
    assert wired[0].store.list() == []


def test_a_stopped_sessions_token_is_401(wired):
    service, tracker, _ = wired
    stopped = "proj-01ktasks0003"
    tracker.store.insert(
        record(stopped, status="stopped", ended_at="x"), agent_token_hash=token_hash("old-token")
    )
    assert _post(CREATE, token="old-token").status_code == 401
    assert service.store.list() == []


def test_list_applies_its_limit_in_the_query(wired):
    service = wired[0]
    for n in range(3):
        _post({**CREATE, "title": f"t{n}"})
    seen = []
    real = service.store.list

    def recorded(limit=None, offset=0):
        seen.append((limit, offset))
        return real(limit, offset)

    service.store.list = recorded
    assert len(_post({"op": "list", "limit": 2}).json()["tasks"]) == 2
    assert len(_post({"op": "list"}).json()["tasks"]) == 3
    assert seen == [(2, 0), (20, 0)]


# ---------------------------------------------------------------------------
# The tasks plugin's state and tool policy, enforced here too
# ---------------------------------------------------------------------------


def _tasks_config(**tasks) -> NexusConfig:
    return NexusConfig(plugins={"tasks": PluginConfig(**tasks)})


def _gate_off(block: str) -> NexusConfig:
    return _tasks_config(policy=PluginPolicyConfig(**{block: PolicyBlockConfig(enabled=False)}))


OPS = [CREATE, {"op": "list"}, {"op": "get", "id": 1}]


@pytest.mark.parametrize("body", OPS)
def test_a_disabled_tasks_plugin_refuses_every_op(wired, body):
    service = wired[0]
    service.store.insert(title="t", prompt="p", workspace="proj", created_at="2026-12-01")
    service.config = lambda: _tasks_config(enabled=False)
    response = _post(body)
    assert response.status_code == 403
    assert response.json() == {"error": "the tasks plugin is disabled"}
    assert len(service.store.list()) == 1


@pytest.mark.parametrize(
    ("block", "body", "allowed"),
    [
        ("write", CREATE, False),
        ("write", {"op": "list"}, True),
        ("write", {"op": "get", "id": 1}, True),
        ("read", CREATE, True),
        ("read", {"op": "list"}, False),
        ("read", {"op": "get", "id": 1}, False),
    ],
)
def test_each_policy_gate_refuses_only_its_ops(wired, block, body, allowed):
    service = wired[0]
    service.store.insert(title="t", prompt="p", workspace="proj", created_at="2026-12-01")
    service.config = lambda: _gate_off(block)
    response = _post(body)
    if allowed:
        assert response.status_code == 200
    else:
        assert response.status_code == 403
        verb = "creating" if block == "write" else "reading"
        assert response.json() == {"error": f"{verb} tasks is disabled by policy"}
        assert len(service.store.list()) == 1  # nothing created


def test_policy_fails_closed_without_a_manifest_or_a_readable_config(wired):
    service = wired[0]
    service.manifests = dict
    assert _post({"op": "list"}).status_code == 403

    def broken():
        raise ConfigError("bad config")

    service.manifests = load_manifests
    service.config = broken
    response = _post({"op": "list"})
    assert response.status_code == 403 and "policy" in response.json()["error"]


def test_an_unknown_op_is_still_400_when_the_plugin_is_disabled(wired):
    wired[0].config = lambda: _tasks_config(enabled=False)
    assert _post({"op": "approve", "id": 1}).status_code == 400
