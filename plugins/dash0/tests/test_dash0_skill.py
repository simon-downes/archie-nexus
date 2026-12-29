"""Consumer-facing Dash0 skill contract tests.

Function coverage, frontmatter and generic leak checks live in tests/test_plugin_layout.py.
"""

import inspect
from pathlib import Path

from archie_agent.exec.plugin import plugin_tools
from archie_agent.skills import _scan_directory
from archie_plugins.dash0 import client as client_module
from archie_plugins.dash0.client import Dash0Error

SKILLS = Path(__file__).resolve().parents[1] / "skills"
SKILL = SKILLS / "dash0" / "SKILL.md"
README = SKILLS.parent / "README.md"


def _text() -> str:
    return SKILL.read_text(encoding="utf-8")


def test_skill_documents_every_error_class():
    text = _text()
    errors = [
        name
        for name, value in inspect.getmembers(client_module, inspect.isclass)
        if issubclass(value, Dash0Error) and value is not Dash0Error
    ]
    assert len(errors) == 10
    for name in errors:
        assert f"`{name}`" in text, name
    assert "retry_after_seconds" in text
    assert "transmitted" in text


def test_skill_states_the_safety_rules():
    text = _text()
    for term in (
        "read-only",
        "Credentials are implicit",
        "raw HTTP",
        "required `dataset` argument",
        "list_datasets",
        "Choose the right function",
        "customer data",
        "24 hours",
    ):
        assert term in text, term


def test_skill_shows_every_tool_signature():
    text = _text()
    for signature in (
        "`dash0.list_datasets()`",
        '`dash0.query_logs(dataset, filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`',
        "`dash0.query_metrics(dataset, promql, time=None, limit=50)`",
        '`dash0.query_metric_range(dataset, promql, start, end, step="1m", limit=50)`',
        '`dash0.query_spans(dataset, filters=None, start="now-15m", end="now", limit=50, precision="adaptive")`',
        "`dash0.get_trace(dataset, trace_id, start=None, end=None, include_linked=False)`",
        '`dash0.query_failed_checks(dataset, filters=None, start="now-15m", end="now", active=False, limit=50)`',
    ):
        assert signature in text, signature


ASSET_SIGNATURES = (
    "list_dashboards(dataset, limit=50)",
    "get_dashboard(dataset, asset_id)",
    "list_check_rules(dataset, limit=50)",
    "get_check_rule(dataset, asset_id)",
    "list_views(dataset, limit=50)",
    "get_view(dataset, asset_id)",
    "list_synthetic_checks(dataset, limit=50)",
    "get_synthetic_check(dataset, asset_id)",
    "list_slos(dataset, limit=50)",
    "get_slo(dataset, asset_id)",
    "list_recording_rules(dataset, limit=50)",
    "get_recording_rule(dataset, asset_id)",
    "list_signal_to_metrics(dataset, limit=50)",
    "get_signal_to_metrics(dataset, asset_id)",
)


def test_skill_shows_every_configuration_read_signature():
    text = _text()
    for signature in ASSET_SIGNATURES:
        assert f"`dash0.{signature}`" in text, signature


def test_skill_has_a_configuration_read_section_that_excludes_writes_and_other_resources():
    text = _text()
    assert "## Configuration reads" in text
    section = text.split("## Configuration reads", 1)[1]
    for term in (
        "asset_id",
        "256",
        "notification channels",
        "infrastructure as code",
        "truncated",
    ):
        assert term in section, term


def test_skill_names_every_registered_function():
    names = sorted(key for key in plugin_tools() if key.startswith("dash0."))
    text = _text()
    missing = [name for name in names if f"`{name}(" not in text]
    assert not missing, missing


def test_skill_contains_no_credentials_or_raw_api_details():
    text = _text()
    for leaked in ("Bearer", "/api/", "dash0_sk_", "auth_token", "Authorization:"):
        assert leaked not in text, leaked


def test_skill_is_discovered():
    catalog = {}
    _scan_directory(SKILLS, catalog)
    assert "dash0" in catalog
    assert "read-only" in catalog["dash0"].description


def test_readme_names_every_registered_function():
    readme = README.read_text(encoding="utf-8")
    names = sorted(key for key in plugin_tools() if key.startswith("dash0."))
    assert len(names) == 21
    missing = [name for name in names if f"`{name}`" not in readme]
    assert not missing, missing
