"""Task-mode prompt, task skill, and plugin slash commands (plan 130 M4)."""

from pathlib import Path
from types import SimpleNamespace

import msgspec
import pytest
from archie_agent.commands import expand, parse, plugin_commands
from archie_agent.harness import AgentHarness
from archie_agent.llm._types import Done, TextDelta
from archie_agent.llm.fake import FakeLLMClient
from archie_agent.prompt import (
    SKILL_REFERENCE_RULE,
    build_kiro_prompt,
    build_system_prompt_structured,
    task_references_dir,
)
from archie_agent.session import Session
from archie_agent.skills import SkillEntry, discover_skills
from archie_orchestrator.app import app
from archie_orchestrator.tasks import TaskService
from archie_plugins import tasks as tasks_plugin
from archie_shared.agent_sync import token_hash
from archie_shared.config import persona_dir
from archie_shared.events import UserMessage, decode_event
from archie_shared.models import DEFAULT_MODELS, BedrockProvider, CostConfig, ModelEntry, Rate
from archie_shared.schemas import NativeSubagentTiers, SubagentsConfig
from starlette.testclient import TestClient

from tests.session_fakes import record, serve

REFERENCES = ("code", "document", "actions", "issues", "decision", "review", "plan")
TASK_SKILL = Path(__file__).parents[1] / "plugins" / "tasks" / "skills" / "task" / "SKILL.md"


def _flat(text: str) -> str:
    """``text`` with its line wrapping removed, so a rule is found however it wraps."""
    return " ".join(text.split())


def _task_rules() -> str:
    return _flat((persona_dir() / "prompts" / "task.md").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# The task-mode prompt
# ---------------------------------------------------------------------------


def test_the_task_rules_are_only_in_a_task_sessions_prompt():
    task = build_system_prompt_structured("m", agents_context="", task_mode=True).flatten()
    interactive = build_system_prompt_structured("m", agents_context="").flatten()
    assert "## Task mode" in task and "## Task mode" not in interactive
    # The rules replace a core rule, so they follow it and come before the rest.
    assert task.index("You are Archie") < task.index("## Task mode") < task.index("## Environment")


def test_the_kiro_prompt_carries_the_task_rules_in_task_mode():
    assert "## Task mode" in build_kiro_prompt(task_mode=True)
    assert "## Task mode" not in build_kiro_prompt()


def test_the_task_rules_point_at_references_that_exist():
    prompt = build_kiro_prompt(task_mode=True)
    assert "{{references}}" not in prompt
    assert f"`{task_references_dir()}`" in prompt
    for name in REFERENCES:
        assert f"`{name}.md`" in prompt
        assert (task_references_dir() / f"{name}.md").is_file()


@pytest.mark.parametrize(
    "phrase",
    [
        # The procedure and the task operations it uses.
        "Plan, do the work, have it reviewed by a fresh-context subagent",
        "`tasks.write_plan`",
        "`tasks.append_journal`",
        "`tasks.append_review`",
        "`tasks.finish`",
        "`tasks.block`",
        # The rules from the source design.
        "The Brief is the authority.",
        "Decide, don't ask.",
        "Done means verified.",
        "Before repeating one, check whether it already happened.",
        "three meaningfully different approaches",
        "Re-plan once, then block.",
        "A must-have is never silently relaxed",
        "Inconclusive evidence is a result.",
        "read the issue first",
        "`.env`",
        "Never submit tasks.",
    ],
)
def test_the_task_rules_hold_each_required_rule(phrase):
    assert phrase in _task_rules()


def test_the_code_reference_stacks_on_an_unmerged_predecessor():
    code = (task_references_dir() / "code.md").read_text(encoding="utf-8")
    assert "PR is still unmerged" in code and "use it as the base" in code
    assert "branch.<branch>.workbase" in code  # raise-pr targets the PR at the base
    assert "raise-pr" in code and "never delete it" in code


def test_the_review_reference_keeps_the_evidence_bar_and_verdict():
    review = (task_references_dir() / "review.md").read_text(encoding="utf-8")
    for heading in ("### Lenses", "### Scope", "### Evidence bar", "## Verdict"):
        assert heading in review
    assert "never new tasks" in review


# ---------------------------------------------------------------------------
# The task skill and the skills it uses
# ---------------------------------------------------------------------------


def test_the_task_skill_holds_the_brief_format_and_readiness_test():
    text = TASK_SKILL.read_text(encoding="utf-8")
    for section in ("Ask", "Outcome", "Done when", "Scope", "Decisions", "Assumptions", "Context"):
        assert f"## {section}\n" in text
    for scope in ("In:", "Out:", "Must:", "Prefer:"):
        assert f"- {scope}" in text
    assert "Readiness test" in text and "refine" in text
    assert "`Refined: no change needed`" in text and "submit nothing" in text
    assert "What do you want to do?" in text


def test_refine_and_raise_pr_are_persona_skills():
    catalog = discover_skills(enabled=["tasks"])
    assert {"refine", "raise-pr", "task"} <= set(catalog)
    refine = catalog["refine"].path.read_text(encoding="utf-8")
    assert "at most 10" in _flat(refine)
    assert "Refined: ready" in refine
    assert "Brief" not in refine.split("# Workflow", 1)[1].split("# Example", 1)[0]


# ---------------------------------------------------------------------------
# Slash commands and skill references
# ---------------------------------------------------------------------------

COMMANDS = {"task": "task"}


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("/task fix it", ("task", "fix it")),
        ("  /task\n  fix it  ", ("task", "fix it")),
        ("/task", ("task", "")),
        ("/tasks list", ("tasks", "list")),
        ("/task-x", None),
        ("use /datadog to look", None),
        ("plain message", None),
    ],
)
def test_parse_reads_only_a_leading_command(content, expected):
    assert parse(content) == expected


def test_a_plugin_command_runs_its_skill_on_the_request():
    text = expand("/task add --json to archie ls", COMMANDS)
    assert "Load the `task` skill" in text
    assert text.endswith("\n\nadd --json to archie ls")


def test_a_bare_plugin_command_asks_what_to_do():
    text = expand("/task", COMMANDS)
    assert '"What do you want to do?"' in text and "`task` skill" in text


@pytest.mark.parametrize(
    "content", ["/compact", "/datadog check X", "use /task for this", "/tasks", "hello"]
)
def test_other_messages_are_not_expanded(content):
    assert expand(content, {**COMMANDS, "compact": "compact"}) is None


def _plugin(root: Path, name: str, commands: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        manifest=SimpleNamespace(commands=commands), skills_dir=root / name / "skills"
    )


def _skill(root: Path, plugin: str, name: str) -> SkillEntry:
    return SkillEntry(name, "d", root / plugin / "skills" / name / "SKILL.md")


def test_plugin_commands_need_the_plugins_own_skill_and_no_builtin_name(tmp_path):
    manifests = {
        "alpha": _plugin(tmp_path, "alpha", ["go", "compact", "missing"]),
        "beta": _plugin(tmp_path, "beta", ["go", "ride"]),
        "off": _plugin(tmp_path, "off", ["stop"]),
    }
    catalog = {
        "go": _skill(tmp_path, "alpha", "go"),
        "compact": _skill(tmp_path, "alpha", "compact"),
        "ride": _skill(tmp_path, "other", "ride"),  # not beta's own skill
        "stop": _skill(tmp_path, "off", "stop"),
    }
    found = plugin_commands(catalog, ["alpha", "beta"], manifests)
    assert found == {"go": "go"}


def test_the_tasks_plugin_declares_task():
    catalog = discover_skills(enabled=["tasks"])
    assert plugin_commands(catalog, ["tasks"]) == {"task": "task"}


def test_the_skill_reference_rule_is_in_both_prompts():
    catalog = {"datadog": SkillEntry("datadog", "Datadog", Path("/x/SKILL.md"))}
    native = build_system_prompt_structured("m", catalog=catalog, agents_context="").flatten()
    assert SKILL_REFERENCE_RULE in native
    assert 'they mean "use that skill"' in _flat(build_kiro_prompt())


def _model() -> ModelEntry:
    return ModelEntry(
        name="Test Model",
        provider=BedrockProvider(model_id="test-model-id", region="us-east-1"),
        cost=CostConfig(rates=[Rate(input=3.0, output=15.0)]),
        context=200000,
        max_output_tokens=4096,
    )


@pytest.mark.asyncio
async def test_a_native_turn_logs_the_command_as_typed_and_sends_its_expansion(tmp_path):
    model = _model()
    llm = FakeLLMClient(responses=[[TextDelta(text="ok"), Done(stop_reason="end_turn")]])
    harness = AgentHarness(
        session=Session(model_id="test-model", model=model, session_id="cmd-session"),
        llm_client=llm,
        model_name="Test Model",
        log_dir=tmp_path,
        model_catalog={**DEFAULT_MODELS, "test-model": model},
        subagents=SubagentsConfig(native=NativeSubagentTiers(*["test-model"] * 3)),
    )
    await harness.handle_message("/task write the report")
    logged = [
        decode_event(line, persisted=True)
        for line in (tmp_path / "cmd-session.jsonl").read_bytes().splitlines()
    ]
    users = [event for event in logged if isinstance(event, UserMessage)]
    assert [event.content for event in users] == ["/task write the report"]
    sent = "".join(block.text for block in llm.calls[0]["messages"][0].content)
    assert "Load the `task` skill" in sent and sent.endswith("write the report")


# ---------------------------------------------------------------------------
# A representative task, through the tasks plugin and the agent API
# ---------------------------------------------------------------------------

INTERACTIVE_TOKEN = "interactive-token"
TASK_TOKEN = "task-session-token"


def _forward(token: str):
    """A stand-in for the agent's local proxy: the plugin's request, with ``token``."""
    client = TestClient(app)

    def request(method, path, payload):
        assert (method, path) == ("POST", "/tasks")
        reply = client.post(
            "/api/agent/tasks", json=payload, headers={"Authorization": f"Bearer {token}"}
        )
        if reply.status_code != 200:
            raise RuntimeError(f"HTTP {reply.status_code}: {reply.json().get('error')}")
        return msgspec.json.decode(reply.content)

    return request


@pytest.mark.asyncio
async def test_a_task_records_its_plan_review_and_result_before_it_finishes(monkeypatch):
    with serve(app) as tracker:
        for session, token in (
            ("proj-01interactive", INTERACTIVE_TOKEN),
            ("proj-01tasksess", TASK_TOKEN),
        ):
            item = record(session)
            tracker.store.insert(item, agent_token_hash=token_hash(token))
            tracker._records[session] = item
        service = TaskService(tracker.store.db)
        app.state.task_service = service
        try:
            monkeypatch.setattr(tasks_plugin.local_api, "request", _forward(INTERACTIVE_TOKEN))
            task = await tasks_plugin.submit(
                "archie ls --json", "add --json to archie ls", "## Ask\n\nJSON output"
            )
            # The scheduler's claim: the task session now owns the task.
            service.store.set_session_task("proj-01tasksess", task["id"])
            service.store.transition(task["id"], ("pending",), status="in_progress")

            monkeypatch.setattr(tasks_plugin.local_api, "request", _forward(TASK_TOKEN))
            with pytest.raises(RuntimeError, match="HTTP 403"):
                await tasks_plugin.submit("spawn", "x", "y")  # tasks never submit tasks
            await tasks_plugin.write_plan(task["id"], "# Plan: ls --json")
            await tasks_plugin.append_journal(task["id"], "decision: worktree T-1")
            await tasks_plugin.append_review(task["id"], "round 1: 1 fixed")
            done = await tasks_plugin.finish(task["id"], "Outcome: PR open")
            with pytest.raises(RuntimeError, match="HTTP 409"):
                await tasks_plugin.finish(task["id"], "again")  # the Result is written once
        finally:
            del app.state.task_service
    assert done["status"] == "done" and done["result"] == "Outcome: PR open"
    assert done["plan"] == "# Plan: ls --json"
    assert "decision: worktree T-1" in done["journal"] and "round 1: 1 fixed" in done["review"]
    assert done["request"] == "add --json to archie ls"
