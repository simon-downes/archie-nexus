"""Static checks for the work skills (refine, plan, implement, review, raise-pr).

The skills share one artefact reference and two scripts under ``persona/skills/work``. The
skill tool can't load files outside a skill's own directory, so the skills name these by
path. These tests catch a path that a rename or move left dangling.
"""

import re
from pathlib import Path

import pytest

SKILLS_DIR = Path(__file__).resolve().parents[1] / "persona" / "skills"
WORK_SKILLS = ("refine", "plan", "implement", "review", "raise-pr")
RETIRED = ("build-it", "workflow-plan", "workflow-implement", "workflow-review", "review-plan")
ARTEFACTS = "../work/references/ARTEFACTS.md"
# A path a skill names relative to its own directory, written either bare
# (`references/X.md`) or after the `<skill-dir>/` placeholder.
PATH_RE = re.compile(r"(?:<skill-dir>/)?((?:\.\./work/|references/|scripts/)[\w./-]+\.(?:md|py))")


def _named_paths(skill: str) -> set[str]:
    return set(PATH_RE.findall((SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")))


def test_every_work_skill_exists():
    present = {p.parent.name for p in SKILLS_DIR.glob("*/SKILL.md")}
    assert set(WORK_SKILLS) <= present


def test_support_directory_is_not_a_skill():
    """Discovery skips a directory without SKILL.md; item 2 adds the work skill here."""
    assert (SKILLS_DIR / "work" / "references" / "ARTEFACTS.md").is_file()
    assert not (SKILLS_DIR / "work" / "SKILL.md").exists()


@pytest.mark.parametrize("skill", WORK_SKILLS)
def test_skill_points_to_the_artefact_reference(skill: str):
    assert ARTEFACTS in _named_paths(skill)


@pytest.mark.parametrize("skill", WORK_SKILLS)
def test_every_path_a_skill_names_exists(skill: str):
    skill_dir = SKILLS_DIR / skill
    missing = sorted(p for p in _named_paths(skill) if not (skill_dir / p).resolve().is_file())
    assert not missing, f"{skill}/SKILL.md names missing files: {missing}"


def test_retired_skills_are_gone_and_unreferenced():
    """Plan 123 retired these in favour of the work skills; a stale mention misroutes."""
    repo = SKILLS_DIR.parents[1]
    retired = re.compile("|".join(map(re.escape, RETIRED)))
    assert not any((SKILLS_DIR / name / "SKILL.md").exists() for name in RETIRED)
    assert not (repo / "persona" / "agents" / "build-it-reviewer.md").exists()
    stale = [
        f"{path.relative_to(repo)}:{number}"
        for root in (repo / "persona", repo / "docs")
        for path in sorted(root.rglob("*.md"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if retired.search(line)
    ]
    assert not stale, f"mentions of retired skills: {stale}"
