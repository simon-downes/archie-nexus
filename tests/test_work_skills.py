"""Static checks for the work skills (work, refine, plan, implement, review) and raise-pr.

The stage skills share the work skill's artefact reference and worktree script under
``persona/skills/work``, and review calls raise-pr's ``pr.py``. The skill tool can't load
files outside a skill's own directory, so the skills name these by path. These tests catch a
path that a rename or move left dangling.
"""

import re
from pathlib import Path

import pytest
from archie_agent.skills import _parse_skill_file

SKILLS_DIR = Path(__file__).resolve().parents[1] / "persona" / "skills"
WORK_SKILLS = ("refine", "plan", "implement", "review")
RETIRED = ("workflow-plan", "workflow-implement", "workflow-review", "review-plan")
# build-it stays unchanged until work items ship, including its pointers to retired skills.
UNCHANGED = SKILLS_DIR / "build-it"
ARTEFACTS = "../work/references/ARTEFACTS.md"
# A path a skill names relative to its own directory, written either bare
# (`references/X.md`) or after the `<skill-dir>/` placeholder.
PATH_RE = re.compile(r"(?:<skill-dir>/)?((?:\.\./[\w-]+/|references/|scripts/)[\w./-]+\.(?:md|py))")


def _named_paths(skill: str) -> set[str]:
    return set(PATH_RE.findall((SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")))


def test_every_work_skill_exists():
    present = {p.parent.name for p in SKILLS_DIR.glob("*/SKILL.md")}
    assert {*WORK_SKILLS, "work", "raise-pr", "build-it"} <= present


def test_work_skill_owns_the_shared_files():
    """The front door's directory holds what every stage skill reads."""
    paths = _named_paths("work")
    assert {"references/ARTEFACTS.md", "scripts/worktree.py"} <= paths


BUILD_IT_PHRASES = ("build it", "build-it", "build this end to end", "run with it")


@pytest.mark.parametrize("skill", [*WORK_SKILLS, "work", "raise-pr"])
def test_build_it_keeps_its_triggers(skill: str):
    """build-it stays the primary workflow while the work skills are on trial."""
    description = _parse_skill_file(SKILLS_DIR / skill / "SKILL.md").description
    use_when = description.partition("Not for")[0].lower()
    quoted = re.findall(r'"([^"]*)"', use_when)
    assert not [q for q in quoted for p in BUILD_IT_PHRASES if p in q]


@pytest.mark.parametrize("skill", WORK_SKILLS)
def test_skill_points_to_the_artefact_reference(skill: str):
    assert ARTEFACTS in _named_paths(skill)


@pytest.mark.parametrize("skill", [*WORK_SKILLS, "work", "raise-pr"])
def test_every_path_a_skill_names_exists(skill: str):
    skill_dir = SKILLS_DIR / skill
    missing = sorted(p for p in _named_paths(skill) if not (skill_dir / p).resolve().is_file())
    assert not missing, f"{skill}/SKILL.md names missing files: {missing}"


def test_raise_pr_stands_alone():
    """raise-pr is usable in any session: it needs nothing outside its own directory."""
    skill_dir = SKILLS_DIR / "raise-pr"
    outside = sorted(p for p in _named_paths("raise-pr") if p.startswith("../"))
    assert not outside, f"raise-pr depends on other skills' files: {outside}"
    text = "\n".join(p.read_text(encoding="utf-8") for p in skill_dir.rglob("*.md"))
    for artefact_write in ("result.md", "status: done", "status: implement"):
        assert artefact_write not in text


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
