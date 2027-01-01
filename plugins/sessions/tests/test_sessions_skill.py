"""Consumer-facing sessions skill contract tests.

Function coverage, frontmatter and generic leak checks live in tests/test_plugin_layout.py.
"""

from pathlib import Path

from archie_agent.skills import _scan_directory

SKILLS = Path(__file__).resolve().parents[1] / "skills"
SKILL = SKILLS / "sessions" / "SKILL.md"


def test_skill_documents_every_error_and_rule():
    text = SKILL.read_text(encoding="utf-8")
    for term in (
        "SessionsInputError",
        "SessionsNotFoundError",
        "SessionsPolicyError",
        "read-only",
        '"current"',
        "Choose the right function",
        "after:YYYY-MM-DD",
        "workspace:",
    ):
        assert term in text, term


def test_skill_hides_log_paths_and_format():
    text = SKILL.read_text(encoding="utf-8")
    for leaked in (".nexus", "~/", 'tool_use_id"', "SessionLog"):
        assert leaked not in text, leaked


def test_skill_is_discovered():
    catalog = {}
    _scan_directory(SKILLS, catalog)
    assert "sessions" in catalog
    assert "read-only" in catalog["sessions"].description.lower()
