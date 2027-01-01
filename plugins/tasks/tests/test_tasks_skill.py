"""Consumer-facing task skill contract tests.

Function coverage, frontmatter and generic leak checks live in tests/test_plugin_layout.py.
"""

from pathlib import Path

import pytest
from archie_agent.skills import _scan_directory

SKILLS = Path(__file__).resolve().parents[1] / "skills"
SKILL = SKILLS / "task" / "SKILL.md"


def _text() -> str:
    return SKILL.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("element", "terms"),
    [
        ("instruction", ["**The instruction.**", "as an instruction"]),
        ("Brief", ["**The Brief and context.**", "`refine`", "verbatim"]),
        ("skills named explicitly", ["named explicitly", "Use the build skill"]),
        ("autonomy and the question tool", ["**The autonomy level.**", "question tool"]),
        ("finished and outputs", ["What finished looks like", "where outputs go"]),
        ("settings", ["`title`", "`workspace`", "`backend`", "`tier`"]),
    ],
)
def test_skill_names_each_first_prompt_element(element, terms):
    text = _text()
    for term in terms:
        assert term in text, f"{element}: {term}"


def test_skill_has_the_build_after_refine_example():
    text = _text()
    assert "`/task build the feature` after `/refine`" in text
    assert "Build the feature the Brief below describes" in text


def test_skill_says_tasks_stay_pending_and_names_its_errors():
    text = _text()
    for term in ("**pending**", "can't approve", "TasksError", "TasksPolicyError", "T-42"):
        assert term in text, term


def test_skill_is_a_reasonable_length():
    assert 100 <= len(_text().splitlines()) <= 150


def test_skill_hides_the_transport():
    text = _text()
    for leaked in ("local_api", "/api/agent", "socket", "token"):
        assert leaked not in text, leaked


def test_skill_is_discovered():
    catalog = {}
    _scan_directory(SKILLS, catalog)
    assert "task" in catalog
    assert "tasks.create" in catalog["task"].description
