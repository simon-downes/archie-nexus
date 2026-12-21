"""Consumer-facing CircleCI skill contract tests.

Function coverage, frontmatter and generic leak checks live in tests/test_plugin_layout.py.
"""

from pathlib import Path

from archie_agent.skills import _scan_directory

SKILLS = Path(__file__).resolve().parents[1] / "skills"
SKILL = SKILLS / "circleci" / "SKILL.md"


def test_skill_documents_every_error_and_rule():
    text = SKILL.read_text(encoding="utf-8")
    for term in (
        "CircleCiConfigurationError",
        "CircleCiPolicyError",
        "CircleCiInputError",
        "CircleCiRequestRejectedError",
        "CircleCiAuthenticationError",
        "CircleCiAuthorizationError",
        "CircleCiNotFoundError",
        "CircleCiRateLimitError",
        "retry_after_seconds",
        "CircleCiTransportError",
        "CircleCiResponseError",
        "read-only",
        "CircleCI Cloud",
        "Debugging sequence",
        "untrusted data",
        "next_cursor",
        "one provider page",
        "Tail behaviour",
        "max_lines",
        "max_bytes",
        "truncated",
        "total_bytes",
        "best effort",
    ):
        assert term in text, term


def test_skill_states_the_debugging_sequence_in_order():
    text = SKILL.read_text(encoding="utf-8")
    steps = ["list_runs(", "get_run(", "get_workflow(", "get_job(", "get_job_output("]
    section = text.split("## Debugging sequence", 1)[1].split("## Shared input rules", 1)[0]
    positions = [section.index(step) for step in steps]
    assert positions == sorted(positions)


def test_skill_contains_no_credentials_or_raw_api_details():
    text = SKILL.read_text(encoding="utf-8")
    for leaked in (
        "circleci.com",
        "/api/v3",
        "Bearer",
        "CIRCLE_TOKEN",
        "CIRCLECI_TOKEN",
        "archie_agent",
    ):
        assert leaked not in text, leaked


def test_skill_does_not_offer_writes_artifacts_or_the_cli():
    text = SKILL.read_text(encoding="utf-8")
    assert "No function triggers, reruns, cancels or approves" in text
    assert "The CircleCI CLI is not used" in text
    for removed in ("circleci.trigger", "circleci.rerun", "circleci.cancel", "circleci.artifacts"):
        assert removed not in text, removed


def test_skill_is_discovered():
    catalog = {}
    _scan_directory(SKILLS, catalog)
    assert "circleci" in catalog
    assert "read-only" in catalog["circleci"].description
