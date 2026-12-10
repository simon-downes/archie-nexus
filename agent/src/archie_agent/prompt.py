"""Provider-neutral structured system prompt builder.

The prompt has two logical sections: a static session prefix and an optional
dynamic provider-specific section.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from archie_shared.brain import brain_root
from archie_shared.config import persona_dir

from archie_agent.exec.tool import PYTHON
from archie_agent.exec.tools import get_tool_guidelines
from archie_agent.exec.tools.fs import WORKSPACE

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from archie_agent.skills import SkillEntry


@dataclass(frozen=True)
class PromptSection:
    """One logical prompt section rendered as text."""

    text: str


@dataclass(frozen=True)
class SystemPrompt:
    """Structured system prompt passed through the provider-neutral boundary."""

    static_system: PromptSection
    dynamic_system: PromptSection | None = None

    def flatten(self) -> str:
        """Render the structured prompt using the existing string format."""
        sections = [self.static_system.text]
        if self.dynamic_system is not None and self.dynamic_system.text:
            sections.append(self.dynamic_system.text)
        return "\n\n".join(section for section in sections if section)


def flatten_system_prompt(system: SystemPrompt | str) -> str:
    """Flatten a structured prompt or return a legacy string unchanged."""
    if isinstance(system, SystemPrompt):
        return system.flatten()
    return system


# ---------------------------------------------------------------------------
# Prompt fragment loading
# ---------------------------------------------------------------------------


def _load_prompt(name: str) -> str:
    """Load a static prompt fragment from ``persona/prompts/<name>``."""
    path = persona_dir() / "prompts" / name
    return path.read_text(encoding="utf-8").strip()


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def _load_brain_file(name: str) -> str:
    """Load an optional user-owned guidance file from the brain root."""
    try:
        return (brain_root() / name).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as e:
        if not isinstance(e, FileNotFoundError):
            log.warning("Unable to load brain %s: %s", name, e)
        return ""


def _build_identity() -> str:
    """Load the identity section from persona/prompts/identity.md."""
    return _load_prompt("identity.md")


TASK_REFERENCES_TOKEN = "{{references}}"


def task_references_dir() -> Path:
    """Directory of the task-mode references (code, document, review and the rest)."""
    return persona_dir() / "prompts" / "task-references"


def _build_task_mode() -> str:
    """Task-mode rules (persona/prompts/task.md) with the references directory filled in.

    They follow the core rules because they replace one of them for task sessions: a
    task acts on its Brief without asking.
    """
    return _load_prompt("task.md").replace(TASK_REFERENCES_TOKEN, str(task_references_dir()))


def _build_soul() -> str:
    """Build the soul section: persona framing + user-owned brain ``SOUL.md``.

    Returns an empty string when ``SOUL.md`` is absent or empty so the framing
    never references a file that is not present.
    """
    soul = _load_brain_file("SOUL.md")
    if not soul:
        return ""
    return f"{_load_prompt('soul.md')}\n\n<soul.md>\n{soul}\n</soul.md>"


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------


def _build_environment(model_name: str, workspace_dir: str) -> str:
    """Build environment context without model-specific cacheable content."""
    # ``model_name`` remains in the compatibility signature for callers that
    # supplied it, but the active model must not affect cacheable prompt text.
    from archie_agent import environment

    return environment.render(_load_prompt("environment.md"), workspace_dir, PYTHON)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def _build_brain_guidance() -> str:
    parts = [_load_prompt("brain.md")]
    user = _load_brain_file("BRAIN.md")
    if user:
        parts.append(user)
    return "\n\n".join(parts)


def _build_tools(*, delegation: bool = True) -> str:
    """Build the tools section: strategy (from persona) + aggregated guidelines.

    ``delegation`` adds the ``subagent`` guidance. Child agents have no ``subagent``
    tool, so their prompts omit it.
    """
    guidelines = get_tool_guidelines()

    parts = [_load_prompt("tools-strategy.md")]
    if delegation:
        parts.append("\n\n" + _load_prompt("delegation.md"))

    if guidelines:
        bullet_list = "\n".join(f"- {g}" for g in guidelines)
        parts.append(f"\n\n### Guidelines\n\n{bullet_list}")

    return "".join(parts)


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------


SKILL_REFERENCE_RULE = (
    'When the user writes `/name` and `name` is a skill here, they mean "use that skill": '
    'load it ("use /datadog to investigate X", "/research topic").'
)


def _build_skills_catalog(catalog: dict[str, SkillEntry]) -> str:
    lines = ["<skills>", "Available skills (use the `skill` tool to load):"]
    for name in sorted(catalog):
        entry = catalog[name]
        lines.append(f"- {name}: {entry.description}")
    lines.append(SKILL_REFERENCE_RULE)
    lines.append("</skills>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Project context (AGENTS.md)
# ---------------------------------------------------------------------------


def read_agents_context(workspace_dir: str = str(WORKSPACE)) -> str:
    """Read AGENTS.md once and return its normalized content without a wrapper."""
    try:
        agents_md = (Path(workspace_dir) / "AGENTS.md").read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return ""
    return agents_md.strip()


def _format_project_context(agents_context: str) -> str:
    """Wrap a non-empty AGENTS.md snapshot for inclusion in the prompt."""
    if not agents_context:
        return ""
    return f"<agents.md>\n{agents_context}\n</agents.md>"


def _build_project_context(workspace_dir: str) -> str:
    """Build project context by reading AGENTS.md at call time.

    This compatibility helper remains dynamic; the harness uses
    :func:`read_agents_context` during construction to create a session snapshot.
    """
    return _format_project_context(read_agents_context(workspace_dir))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_system_prompt_structured(
    model_name: str,
    workspace_dir: str = str(WORKSPACE),
    *,
    catalog: dict[str, SkillEntry] | None = None,
    agents_context: str | None = None,
    dynamic_content: str | None = None,
    task_mode: bool = False,
) -> SystemPrompt:
    """Assemble the static and dynamic system prompt sections.

    ``model_name`` is retained for source compatibility but deliberately does
    not appear in either section. When ``agents_context`` is omitted, the
    compatibility builder reads AGENTS.md for this call; the harness passes an
    explicit session snapshot instead.

    Order: identity (core rules) → task mode (task sessions only) → soul (voice)
    → environment → tools → brain → skills → AGENTS.md. Who Archie is and how
    it speaks lead the prompt; workspace-specific project context comes last.
    """
    static_sections = [
        _build_identity(),
        _build_task_mode() if task_mode else "",
        _build_soul(),
        _build_environment(model_name, workspace_dir),
        _build_tools(),
        _build_brain_guidance(),
    ]
    static_sections = [section for section in static_sections if section]

    if catalog:
        static_sections.append(_build_skills_catalog(catalog))

    if agents_context is None:
        project_context = _build_project_context(workspace_dir)
    else:
        project_context = _format_project_context(agents_context)
    if project_context:
        static_sections.append(project_context)

    dynamic_sections: list[str] = []
    if dynamic_content:
        dynamic_sections.append(dynamic_content)

    return SystemPrompt(
        static_system=PromptSection("\n\n".join(static_sections)),
        dynamic_system=PromptSection("\n\n".join(dynamic_sections)) if dynamic_sections else None,
    )


def build_subagent_prompt(
    model_name: str,
    body: str,
    workspace_dir: str = str(WORKSPACE),
    *,
    catalog: dict[str, SkillEntry] | None = None,
    agents_context: str | None = None,
) -> SystemPrompt:
    """Build a focused child prompt without the primary identity or soul.

    Children report to the parent agent, not the user, so ``SOUL.md`` voice
    guidance is deliberately omitted.

    The returned structured prompt preserves the provider boundary introduced by
    the prompt-caching work: static content remains separate from dynamic loaded
    skill bodies. ``agents_context`` is expected to be the harness snapshot.
    """
    static_sections = [
        body.strip(),
        _build_environment(model_name, workspace_dir),
        _build_tools(delegation=False),
        _build_brain_guidance(),
    ]
    if catalog:
        static_sections.append(_build_skills_catalog(catalog))
    if agents_context is None:
        project_context = _build_project_context(workspace_dir)
    else:
        project_context = _format_project_context(agents_context)
    if project_context:
        static_sections.append(project_context)

    return SystemPrompt(
        static_system=PromptSection("\n\n".join(section for section in static_sections if section)),
        dynamic_system=None,
    )


def build_system_prompt(
    model_name: str,
    workspace_dir: str = str(WORKSPACE),
    *,
    catalog: dict[str, SkillEntry] | None = None,
    agents_context: str | None = None,
) -> str:
    """Flatten the structured prompt for legacy string callers."""
    return build_system_prompt_structured(
        model_name,
        workspace_dir,
        catalog=catalog,
        agents_context=agents_context,
    ).flatten()


# ---------------------------------------------------------------------------
# Kiro backend (077)
# ---------------------------------------------------------------------------

KIRO_RESULT_CAP_TEXT = "29,000 characters"


def _build_kiro_tools() -> str:
    """Tools section for Kiro: no ``subagent`` guidance, and Kiro's result cap."""
    return _build_tools(delegation=False).replace("32,000 characters", KIRO_RESULT_CAP_TEXT)


def build_kiro_prompt(workspace_dir: str = str(WORKSPACE), *, task_mode: bool = False) -> str:
    """Root prompt for the Kiro ``archie`` agent; ``task_mode`` adds the task-mode rules.

    Kiro injects ``AGENTS.md`` and lists skills itself, so neither the skills catalog
    nor ``<agents.md>`` is included; Kiro's own subagent tool replaces the native ``subagent``.
    """
    sections = [
        _build_identity(),
        _build_task_mode() if task_mode else "",
        _build_soul(),
        _build_environment("", workspace_dir),
        _build_kiro_tools(),
        _build_brain_guidance(),
        _load_prompt("kiro.md"),
    ]
    return "\n\n".join(section for section in sections if section)


def build_kiro_worker_prompt(body: str, workspace_dir: str = str(WORKSPACE)) -> str:
    """Prompt shared by the Kiro ``archie-worker-<tier>`` subagents (no identity or soul)."""
    sections = [
        body.strip(),
        _build_environment("", workspace_dir),
        _build_kiro_tools(),
        _build_brain_guidance(),
        _load_prompt("kiro.md"),
    ]
    return "\n\n".join(section for section in sections if section)
