"""Static checks for the work skill and the independent stage skills it runs.

The stage skills (refine, plan, implement, review, raise-pr) take inputs and write one temp
file; they know nothing about the pipeline. The work skill owns the brain layout, statuses
and delivery, and calls the stages and raise-pr's ``pr.py``. These tests keep that split and
catch a path that a rename or move left dangling.
"""

import re
from pathlib import Path

import pytest
from archie_agent.skills import _parse_skill_file

SKILLS_DIR = Path(__file__).resolve().parents[1] / "persona" / "skills"
STAGE_SKILLS = ("refine", "plan", "implement", "review", "raise-pr")
RETIRED = ("workflow-plan", "workflow-implement", "workflow-review", "review-plan")
# build-it stays unchanged until work items ship, including its pointers to retired skills.
UNCHANGED = SKILLS_DIR / "build-it"
BUILD_IT_PHRASES = ("build it", "build-it", "build this end to end", "run with it")
# Words that only make sense inside the pipeline the work skill owns.
PIPELINE_TERMS = (
    "item.md",
    "status_reason",
    "status: ",
    "projects/*/work",
    "../work/",
    "ARTEFACTS",
    "work skill",
    "work/<slug>",
    "fix round",
    "brief.md",
    "plan.md",
    "journal.md",
    "review.md",
    "result.md",
)
# A path a skill names relative to its own directory, written either bare
# (`references/X.md`) or after the `<skill-dir>/` placeholder.
PATH_RE = re.compile(r"(?:<skill-dir>/)?((?:\.\./[\w-]+/|references/|scripts/)[\w./-]+\.(?:md|py))")


def _text(skill: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in (SKILLS_DIR / skill).rglob("*.md"))


def _named_paths(skill: str) -> set[str]:
    return set(PATH_RE.findall((SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")))


def test_every_skill_exists():
    present = {p.parent.name for p in SKILLS_DIR.glob("*/SKILL.md")}
    assert {*STAGE_SKILLS, "work", "build-it"} <= present


@pytest.mark.parametrize("skill", STAGE_SKILLS)
def test_stage_skill_knows_nothing_of_the_pipeline(skill: str):
    """A stage takes inputs and writes one output; the caller does the rest."""
    text = _text(skill)
    assert not [t for t in PIPELINE_TERMS if t in text]
    assert not [p for p in _named_paths(skill) if p.startswith("../")]


@pytest.mark.parametrize("skill", STAGE_SKILLS)
def test_stage_skill_writes_one_temp_file(skill: str):
    text = (SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")
    assert "mktemp /tmp/" in text
    assert "Output: <path>" in text
    # The output format the skill defines starts with its Outcome line.
    assert "```markdown\nOutcome: " in _text(skill)


@pytest.mark.parametrize("skill", [*STAGE_SKILLS, "work"])
def test_every_path_a_skill_names_exists(skill: str):
    skill_dir = SKILLS_DIR / skill
    missing = sorted(p for p in _named_paths(skill) if not (skill_dir / p).resolve().is_file())
    assert not missing, f"{skill}/SKILL.md names missing files: {missing}"


def test_work_skill_owns_the_pipeline_files():
    assert {"references/ARTEFACTS.md", "scripts/worktree.py"} <= _named_paths("work")


@pytest.mark.parametrize("skill", [*STAGE_SKILLS, "work"])
def test_build_it_keeps_its_triggers(skill: str):
    """build-it stays the primary workflow while the work skills are on trial."""
    description = _parse_skill_file(SKILLS_DIR / skill / "SKILL.md").description
    use_when = description.partition("Not for")[0].lower()
    quoted = re.findall(r'"([^"]*)"', use_when)
    assert not [q for q in quoted for p in BUILD_IT_PHRASES if p in q]


def test_plan_is_reviewed_by_a_subagent_not_by_itself():
    """A plan review is critical, and only a clean context can do it (plan 123)."""
    text = (SKILLS_DIR / "plan" / "SKILL.md").read_text(encoding="utf-8")
    assert "references/PLAN-REVIEW.md" in _named_paths("plan")
    assert "Spawn one reviewer" in text
    assert "self-check" not in text.lower()


def test_retired_skills_are_gone_and_unreferenced():
    """Plan 123 retired these in favour of the work skills; a stale mention misroutes."""
    repo = SKILLS_DIR.parents[1]
    retired = re.compile("|".join(map(re.escape, RETIRED)))
    assert not any((SKILLS_DIR / name / "SKILL.md").exists() for name in RETIRED)
    stale = [
        f"{path.relative_to(repo)}:{number}"
        for root in (repo / "persona", repo / "docs")
        for path in sorted(root.rglob("*.md"))
        if not path.is_relative_to(UNCHANGED)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if retired.search(line)
    ]
    assert not stale, f"mentions of retired skills: {stale}"
