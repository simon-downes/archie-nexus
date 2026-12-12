"""The tasks plugin's process skills and command map (plan 131 M6)."""

import re
from pathlib import Path

import pytest
import yaml

PLUGIN = Path(__file__).resolve().parents[1]
SKILLS = PLUGIN / "skills"
REPO = PLUGIN.parents[1]
EXPECTED = ("refine", "plan", "build", "review", "raise-pr", "research-task", "task")
OPERATIONS = ("create", "start", "get", "list", "save", "finish")


def frontmatter(path: Path) -> dict:
    _, head, _ = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(head)


def skill_text(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


def prose(name: str) -> str:
    """The skill's text with line wrapping undone, for phrase checks."""
    return " ".join(skill_text(name).split())


def all_markdown() -> list[Path]:
    return sorted(SKILLS.rglob("*.md"))


@pytest.mark.parametrize("name", EXPECTED)
def test_skill_exists_with_its_name_and_a_description(name):
    data = frontmatter(SKILLS / name / "SKILL.md")
    assert data["name"] == name
    assert len(data["description"]) > 80


def test_commands_map_to_skills_the_plugin_ships():
    manifest = yaml.safe_load((PLUGIN / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["commands"] == {"build": "build", "research": "research-task", "task": "task"}
    for skill in manifest["commands"].values():
        assert frontmatter(SKILLS / skill / "SKILL.md")["name"] == skill


def test_refine_ends_by_asking_where_to_start_and_calls_both_operations():
    text = skill_text("refine")
    question = text.index("Start in this session or a new session?")
    assert text.index("## 4. Write the Brief") < question
    start = text.index("`tasks.start(", question)
    create = text.index("`tasks.create(", question)
    assert start < create
    assert "Tasks page" in text[create:]
    assert "Never create an issue" in text
    assert "Never edit an issue's" in text


def test_refine_carries_the_brief_format_and_readiness_test():
    text = skill_text("refine")
    for heading in ("## Ask", "## Outcome", "## Done when", "## Scope", "## Decisions"):
        assert heading in text
    for line in ("Fallback:", "- In:", "- Out:", "- Must:", "- Prefer:", "## Assumptions"):
        assert line in text
    assert "## 5. Readiness test" in text
    assert "two competent agents" in text


def test_build_uses_the_task_worktree_and_the_other_process_skills():
    text = skill_text("build")
    assert "worktree.py start --repo <repo> --task <id> --slug <slug>" in text
    assert "worktree.py resume --repo <repo> --task <id>" in text
    assert (SKILLS / "build" / "scripts" / "worktree.py").is_file()
    for skill in ("refine", "plan", "review", "raise-pr"):
        assert f"`{skill}` skill" in text
    assert "`tasks.start(id=<id>)`" in text
    assert "`tasks.finish(id)`" in text
    assert "--no-verify" in text
    assert len(text.splitlines()) <= 250


@pytest.mark.parametrize("name", ("build", "task", "research-task"))
def test_process_skills_carry_the_task_rules(name):
    text = prose(name)
    rules = text[text.index("# Rules") :]
    for rule in ("External writes", "Must-haves", "Inconclusive evidence", "Three failures"):
        assert rule in rules
    assert "Never create a task" in rules


def test_task_skill_lists_every_operation():
    text = skill_text("task")
    operations = text[text.index("# Operations") :]
    for name in OPERATIONS:
        assert f"`tasks.{name}(" in operations


# Patterns from build-it and the work skills that would put a plan in a repo or the
# brain, or keep the dropped Journal and temp-file outputs.
FORBIDDEN = (
    "--plans-dir",
    "plans_dir",
    "plan_path",
    "plans/done",
    "git mv",
    "Journal",
    "workbase",
    "mktemp",
    "Status: planning",
    "after_id",
)


@pytest.mark.parametrize("path", all_markdown(), ids=lambda p: str(p.relative_to(SKILLS)))
def test_no_skill_keeps_plans_in_a_repo_or_the_brain(path):
    text = path.read_text(encoding="utf-8")
    found = [needle for needle in FORBIDDEN if needle in text]
    assert not found, f"{path.relative_to(SKILLS)} mentions {found}"


def test_plan_lives_in_the_working_file():
    text = skill_text("plan")
    assert "/tmp/archie-tasks/T-<id>/plan.md" in text
    assert "Never write a plan" in text
    assert '`tasks.save(id, "plan")`' in text


@pytest.mark.parametrize("name", EXPECTED)
def test_files_a_skill_names_exist_in_it(name):
    text = skill_text(name)
    named = set(re.findall(r"((?:references|scripts)/[\w-]+\.\w+)", text))
    named -= {"references/PR-BODY.md"} if name == "build" else set()  # raise-pr's, by name
    missing = [rel for rel in sorted(named) if not (SKILLS / name / rel).is_file()]
    assert not missing, f"{name} names missing files: {missing}"


def test_skills_loaded_by_name_exist():
    roots = [REPO / "persona" / "skills", *sorted(REPO.glob("plugins/*/skills"))]
    known = {frontmatter(p)["name"] for root in roots for p in root.glob("*/SKILL.md")}
    loaded = set()
    for name in EXPECTED:
        loaded |= set(re.findall(r"`([a-z][a-z0-9-]*)` skill", skill_text(name)))
    assert loaded
    assert not loaded - known, f"unknown skills: {sorted(loaded - known)}"
