"""Tests for prompt.py — dynamic system prompt builder."""

from pathlib import Path

from archie_agent.prompt import (
    SKILL_REFERENCE_RULE,
    _build_environment,
    _build_identity,
    _build_project_context,
    _build_skills_catalog,
    _build_soul,
    _build_tools,
    build_kiro_prompt,
    build_subagent_prompt,
    build_system_prompt,
)
from archie_agent.skills import SkillEntry


def test_identity_section_content():
    """Identity section holds the core Archie rules, not voice guidance."""
    identity = _build_identity()
    assert identity.startswith("You are Archie")
    assert "Investigate before answering" in identity
    assert "Progress updates" not in identity
    assert "When you have the\n  `question` tool, use it for each question" in identity


def test_soul_omitted_when_absent(monkeypatch, tmp_path):
    """No brain SOUL.md → no soul section or framing in the prompt."""
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    assert _build_soul() == ""
    assert "<soul.md>" not in build_system_prompt("test-model")


def test_soul_omitted_when_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "SOUL.md").write_text("  \n\n", encoding="utf-8")
    assert _build_soul() == ""


def test_soul_follows_identity_and_precedes_environment(monkeypatch, tmp_path):
    """Soul sits between core identity and the environment section."""
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "SOUL.md").write_text("Speak like a pirate.", encoding="utf-8")
    prompt = build_system_prompt("test-model")
    identity_pos = prompt.index("You are Archie")
    soul_pos = prompt.index("<soul.md>\nSpeak like a pirate.\n</soul.md>")
    env_pos = prompt.index("## Environment")
    assert identity_pos < soul_pos < env_pos
    assert prompt.index("## Soul") < soul_pos


def test_soul_refreshes_between_prompts(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "SOUL.md").write_text("Voice v1", encoding="utf-8")
    first = build_system_prompt("test-model")
    (tmp_path / "SOUL.md").write_text("Voice v2", encoding="utf-8")
    second = build_system_prompt("test-model")
    assert "Voice v1" in first
    assert "Voice v2" in second


def test_soul_unreadable_is_omitted(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "SOUL.md").write_bytes(b"\xff\xfe\xfa")
    assert _build_soul() == ""


def test_subagent_prompt_excludes_soul(monkeypatch, tmp_path):
    """Children report to the parent, so they do not receive SOUL.md."""
    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "SOUL.md").write_text("Speak like a pirate.", encoding="utf-8")
    child = build_subagent_prompt("test-model", "You are a researcher.").flatten()
    assert "Speak like a pirate." not in child
    assert "<soul.md>" not in child


def test_delegation_guidance_is_root_only():
    """Children have no subagent tool, so only the root prompt carries delegation guidance."""
    root = build_system_prompt("test-model")
    child = build_subagent_prompt("test-model", "You are a researcher.").flatten()
    assert "### Delegating with subagent" in root
    assert "### Delegating with subagent" not in child
    assert "`subagent`" not in child


def test_build_environment_contains_workspace_without_model():
    """Environment section includes workspace but not the active model."""
    env = _build_environment("test-model-v1", "/workspace")
    assert "test-model-v1" not in env
    assert "/workspace" in env


def test_build_environment_custom_workspace():
    """Environment section respects custom workspace dir."""
    env = _build_environment("model", "/custom/path")
    assert "/custom/path" in env


def test_build_tools_contains_strategy():
    """Tools section includes strategy patterns."""
    tools = _build_tools()
    assert "async def main()" in tools
    assert "grep" in tools
    assert "asyncio.gather" in tools
    assert "shell" in tools


def test_build_tools_contains_native_guidance():
    """Tools section makes native tools the default and scopes exec to reduction."""
    tools = _build_tools()
    assert "Native tools" in tools or "native tools" in tools
    assert "read" in tools
    assert "web_fetch" in tools
    assert "exec" in tools
    assert "parallel" in tools
    assert "Don't use `exec`" in tools


def test_build_tools_contains_guidelines():
    """Tools section includes de-duplicated tool guidelines."""
    tools = _build_tools()
    assert "### Guidelines" in tools
    guidelines = tools.split("### Guidelines", 1)[1]
    assert guidelines.count("Pass `timeout`") == 1


def test_system_prompt_has_no_jira_lines():
    """Jira rules moved into the Jira skill; none reach the system prompt (070 M9)."""
    prompt = build_system_prompt("test-model")
    jira_lines = [line for line in prompt.splitlines() if "jira" in line.lower()]
    assert jira_lines == []
    assert "never provide credentials" not in _build_tools()


def test_build_system_prompt_assembles_all_sections():
    """build_system_prompt returns a single string with all sections."""
    prompt = build_system_prompt("claude-sonnet-4-20250514")

    # Identity
    assert "Archie" in prompt
    # Environment (its Docker line depends on /.dockerenv, so don't assert on it here)
    assert "## Environment" in prompt
    # The active model is deliberately excluded from cacheable prompt text.
    assert "claude-sonnet-4-20250514" not in prompt
    # Tools
    assert "async def main()" in prompt
    assert "### Guidelines" in prompt


def test_build_system_prompt_is_single_string():
    """Prompt is a non-empty string (suitable for Bedrock system field)."""
    prompt = build_system_prompt("test-model")
    assert isinstance(prompt, str)
    assert len(prompt) > 100


def test_build_system_prompt_ignores_model_name():
    """Model name remains accepted for compatibility but is not rendered."""
    prompt = build_system_prompt("my-custom-model-7b")
    assert "my-custom-model-7b" not in prompt


# ---------------------------------------------------------------------------
# Skills section tests
# ---------------------------------------------------------------------------


def _make_catalog() -> dict[str, SkillEntry]:
    """Create a test skill catalog."""
    return {
        "python-style": SkillEntry(
            name="python-style",
            description="Python coding standards",
            path=Path("/fake/python-style/SKILL.md"),
        ),
        "terraform": SkillEntry(
            name="terraform",
            description="Terraform best practices",
            path=Path("/fake/terraform/SKILL.md"),
        ),
    }


def test_build_skills_catalog_lists_skills():
    """Catalog section lists all skills with descriptions."""
    catalog = _make_catalog()
    section = _build_skills_catalog(catalog)
    assert "<skills>" in section
    assert "</skills>" in section
    assert "python-style: Python coding standards" in section
    assert "terraform: Terraform best practices" in section


def test_build_skills_catalog_is_stable():
    """The catalog is constant and independent of loaded tool-result state."""
    catalog = _make_catalog()
    assert _build_skills_catalog(catalog) == _build_skills_catalog(catalog)


def test_build_skills_catalog_no_loaded():
    """No [loaded] markers when nothing is loaded."""
    catalog = _make_catalog()
    section = _build_skills_catalog(catalog)
    assert "[loaded]" not in section


def test_build_system_prompt_with_catalog():
    """Prompt includes skills section when catalog is provided."""
    catalog = _make_catalog()
    prompt = build_system_prompt("test-model", catalog=catalog)
    assert "<skills>" in prompt
    assert "python-style" in prompt
    assert "terraform" in prompt


def test_build_system_prompt_with_catalog_has_no_loaded_body():
    """The static catalog never renders mutable skill bodies."""
    catalog = _make_catalog()
    prompt = build_system_prompt("test-model", catalog=catalog)
    assert '<skill name="python-style">' not in prompt
    assert "Use type hints everywhere." not in prompt


def test_build_system_prompt_no_skills_section_without_catalog():
    """Prompt omits skills section when no catalog provided."""
    prompt = build_system_prompt("test-model")
    assert "<skills>" not in prompt


def test_build_system_prompt_no_skills_section_with_empty_catalog():
    """Prompt omits skills section when catalog is empty."""
    prompt = build_system_prompt("test-model", catalog={})
    assert "<skills>" not in prompt


def test_build_system_prompt_backward_compatible():
    """build_system_prompt works without new params (backward compat)."""
    # Original call signature still works
    prompt = build_system_prompt("model-v1")
    assert isinstance(prompt, str)
    assert len(prompt) > 100
    assert "model-v1" not in prompt


# ---------------------------------------------------------------------------
# Project context (AGENTS.md) tests
# ---------------------------------------------------------------------------


def test_build_project_context_reads_agents_md(tmp_path):
    """AGENTS.md contents are wrapped in an <agents.md> block."""
    (tmp_path / "AGENTS.md").write_text("# Project rules\nUse tabs.", encoding="utf-8")
    section = _build_project_context(str(tmp_path))
    assert section == "<agents.md>\n# Project rules\nUse tabs.\n</agents.md>"


def test_build_project_context_absent_returns_empty(tmp_path):
    """No AGENTS.md → empty string."""
    assert _build_project_context(str(tmp_path)) == ""


def test_build_project_context_empty_file_returns_empty(tmp_path):
    """Empty/whitespace-only AGENTS.md → empty string."""
    (tmp_path / "AGENTS.md").write_text("   \n\n", encoding="utf-8")
    assert _build_project_context(str(tmp_path)) == ""


def test_brain_guidance_precedes_user_guidance_and_refreshes(monkeypatch, tmp_path):
    from archie_agent.prompt import build_system_prompt

    monkeypatch.setenv("ARCHIE_BRAIN_DIR", str(tmp_path))
    (tmp_path / "BRAIN.md").write_text("User brain rules v1")
    first = build_system_prompt("test-model")
    (tmp_path / "BRAIN.md").write_text("User brain rules v2")
    second = build_system_prompt("test-model")
    persona_pos = first.index("The brain is a curated")
    user_pos = first.index("User brain rules v1")
    assert persona_pos < user_pos
    assert "User brain rules v2" in second


def test_build_system_prompt_includes_agents_md(tmp_path):
    """Prompt includes AGENTS.md content when present in the workspace."""
    (tmp_path / "AGENTS.md").write_text("Always run ruff.", encoding="utf-8")
    prompt = build_system_prompt("test-model", str(tmp_path))
    assert "<agents.md>" in prompt
    assert "Always run ruff." in prompt


def test_build_system_prompt_omits_agents_md_when_absent(tmp_path):
    """Prompt omits the <agents.md> block when no AGENTS.md exists."""
    prompt = build_system_prompt("test-model", str(tmp_path))
    assert "<agents.md>" not in prompt


def test_agents_md_after_skills_catalog(tmp_path):
    """Project context follows static skill guidance and the catalog."""
    (tmp_path / "AGENTS.md").write_text("Project context here.", encoding="utf-8")
    catalog = _make_catalog()
    prompt = build_system_prompt("test-model", str(tmp_path), catalog=catalog)
    skills_pos = prompt.index("<skills>")
    agents_pos = prompt.index("<agents.md>")
    assert skills_pos < agents_pos
    assert '<skill name="python-style">' not in prompt


def test_build_skills_catalog_explains_slash_names():
    """`/name` in a user message means the skill of that name."""
    section = _build_skills_catalog(_make_catalog())
    assert SKILL_REFERENCE_RULE in section
    assert "When the user writes `/name` and `name` is a skill here" in section
    assert section.index(SKILL_REFERENCE_RULE) < section.index("</skills>")


def test_kiro_prompt_explains_slash_names():
    assert "When the user writes `/name` and `name` is a skill" in build_kiro_prompt()
