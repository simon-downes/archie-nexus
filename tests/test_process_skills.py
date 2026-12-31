"""Static checks for the generic process skills: refine, build and raise-pr.

The skills know nothing about tasks or a pipeline: each takes whatever input it is given and
persists its output as instructed, otherwise in its reply (tasks design, 2026-12-12). These
tests keep that contract and catch a path that a rename or move left dangling.
"""

import re
from pathlib import Path

import pytest
from archie_agent.skills import _parse_skill_file

SKILLS_DIR = Path(__file__).resolve().parents[1] / "persona" / "skills"
PROCESS_SKILLS = ("build", "raise-pr", "refine")
# The natural phrases for "build this"; build owns them, and build-it fires only when named.
BUILD_PHRASES = ("build it", "build this end to end", "run with it")
# Wording that only makes sense inside a task or pipeline the skills must not know about.
FORBIDDEN_TERMS = (
    "tasks.",
    "task record",
    "work skill",
    "Journal",
    "artefact",
    "mktemp /tmp/",
    "Output: <path>",
)
FORBIDDEN_PATTERNS = (re.compile(r"\bT-\d+"), re.compile(r"\buse work\b"))
# A path a skill names relative to its own directory, written either bare
# (`references/X.md`) or after the `<skill-dir>/` placeholder.
PATH_RE = re.compile(r"(?:<skill-dir>/)?((?:\.\./|references/|scripts/)[\w./-]+\.(?:md|py))")


def _skill_md(skill: str) -> str:
    return (SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")


def _all_text(skill: str) -> str:
    files = sorted((SKILLS_DIR / skill).rglob("*"))
    return "\n".join(
        p.read_text(encoding="utf-8") for p in files if p.suffix in (".md", ".py") and p.is_file()
    )


@pytest.mark.parametrize("skill", PROCESS_SKILLS)
def test_skill_is_in_the_catalog(skill: str):
    entry = _parse_skill_file(SKILLS_DIR / skill / "SKILL.md")
    assert entry is not None and entry.name == skill


@pytest.mark.parametrize("skill", PROCESS_SKILLS)
def test_skill_knows_nothing_of_tasks_or_a_pipeline(skill: str):
    text = _all_text(skill)
    assert not [t for t in FORBIDDEN_TERMS if t in text]
    assert not [p.pattern for p in FORBIDDEN_PATTERNS if p.search(text)]


@pytest.mark.parametrize("skill", PROCESS_SKILLS)
def test_skill_persists_its_output_as_instructed(skill: str):
    output = _skill_md(skill).partition("\n# Output\n")[2].partition("\n# ")[0]
    assert "as instructed" in output


@pytest.mark.parametrize("skill", PROCESS_SKILLS)
def test_every_path_a_skill_names_exists_in_the_skill(skill: str):
    named = set(PATH_RE.findall(_skill_md(skill)))
    assert not [p for p in named if p.startswith("../")], "skills must not reach into others"
    missing = sorted(p for p in named if not (SKILLS_DIR / skill / p).is_file())
    assert not missing, f"{skill}/SKILL.md names missing files: {missing}"


def _use_when_phrases(skill: str) -> list[str]:
    description = _parse_skill_file(SKILLS_DIR / skill / "SKILL.md").description
    return re.findall(r'"([^"]*)"', description.partition("Not for")[0].lower())


def test_build_owns_the_build_phrases():
    quoted = _use_when_phrases("build")
    assert all(any(p in q for q in quoted) for p in BUILD_PHRASES)


def test_build_it_fires_only_when_named():
    """build-it stays available as a fallback, but only when the user names it."""
    quoted = _use_when_phrases("build-it")
    assert quoted and all("build-it" in q for q in quoted)


@pytest.mark.parametrize("skill", ["raise-pr", "refine"])
def test_other_skills_leave_the_build_phrases_alone(skill: str):
    assert not [q for q in _use_when_phrases(skill) for p in BUILD_PHRASES if p in q]


def test_pr_body_puts_risk_before_testing_and_plans_in_artifacts():
    body = (SKILLS_DIR / "raise-pr" / "references" / "PR-BODY.md").read_text(encoding="utf-8")
    template = body.partition("```markdown\n")[2].partition("\n```")[0]
    headings = re.findall(r"^## (.+)$", template, re.M)
    assert headings == ["Risk", "Testing", "Worth a second look", "Screenshots"]
    flat = " ".join(body.split())
    assert "go in the Artifacts tab, not the body" in flat
    assert "Never link a local file or a brain path" in flat


def test_raise_pr_publishes_artifacts_through_its_script():
    text = _skill_md("raise-pr")
    assert "scripts/pr.py artifact" in text
    assert "Artifacts:" in text.partition("\n# Output\n")[2]


def test_build_reviews_its_plan_and_code_with_fresh_subagents():
    """Reviews never self-check: only a clean context catches what the author can't."""
    text = _skill_md("build")
    named = set(PATH_RE.findall(text))
    assert {"references/PLAN-REVIEW.md", "references/CODE-REVIEW.md"} <= named
    assert "Spawn one reviewer" in text and "Spawn reviewers in parallel" in text
    assert "self-check" not in text.lower()


def test_build_keeps_its_plan_in_the_brain_and_delivers_through_raise_pr():
    text = _skill_md("build")
    assert "plan_path" in text and "Never stage or commit the plan file" in text
    assert "<brain>/plans/<repo>/" in text and "Keep the plan file" in text
    assert "Load the raise-pr skill" in text and "`Plan` artifact" in text
    assert "pr.py" not in text, "only raise-pr runs pr.py"


def test_refine_publishes_only_when_told_and_keeps_issue_descriptions():
    output = _skill_md("refine").partition("\n# Output\n")[2].partition("\n# ")[0]
    assert "Publish nothing unless told to" in output
    assert "never rewrite an existing issue's" in output
