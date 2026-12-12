"""Plugin slash commands: resolving ``commands:`` to skills and expanding messages."""

import logging
from pathlib import Path

import pytest
from archie_agent.commands import expand, parse, plugin_commands
from archie_agent.skills import SkillEntry, discover_skills
from archie_shared.plugins import load_manifest, load_manifests


def _plugin(root: Path, name: str, commands: dict[str, str], skills: list[str]) -> Path:
    plugin = root / name
    plugin.mkdir(parents=True)
    lines = [f"name: {name}"]
    if commands:
        lines.append("commands:")
        lines += [f"  {command}: {skill}" for command, skill in commands.items()]
    (plugin / "plugin.yaml").write_text("\n".join(lines) + "\n")
    for skill in skills:
        skill_dir = plugin / "skills" / skill
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: {skill}\n---\nBody\n"
        )
    return plugin


def _entry(skill: str, skills_dir: Path) -> SkillEntry:
    return SkillEntry(skill, skill, skills_dir / skill / "SKILL.md")


def _catalog(manifests, *, persona: tuple[str, ...] = ()) -> dict[str, SkillEntry]:
    """Catalog like ``discover_skills``: persona first, then each plugin's skills."""
    catalog = {name: _entry(name, Path("/persona/skills")) for name in persona}
    for plugin_id in sorted(manifests):
        loaded = manifests[plugin_id]
        for skill_md in sorted(loaded.skills_dir.glob("*/SKILL.md")):
            catalog[skill_md.parent.name] = _entry(skill_md.parent.name, loaded.skills_dir)
    return catalog


@pytest.fixture
def manifests(tmp_path):
    _plugin(tmp_path, "alpha", {"build": "build-it", "task": "task"}, ["build-it", "task"])
    return load_manifests(tmp_path)


# --- expand ---


def test_expands_a_command_with_a_request(manifests):
    commands = plugin_commands(_catalog(manifests), None, manifests)
    assert commands == {"build": "build-it", "task": "task"}
    assert expand("/build add a login page", commands) == (
        "The user ran the `/build` command. Load the `build-it` skill and follow it with "
        "this request, verbatim:\n\nadd a login page"
    )


def test_the_request_is_kept_verbatim_across_lines(manifests):
    commands = plugin_commands(_catalog(manifests), None, manifests)
    text = expand("  /task fix it\n\n- a\n- b  ", commands)
    assert text is not None and text.endswith("verbatim:\n\nfix it\n\n- a\n- b")


@pytest.mark.parametrize("typed", ["/task", "/task   ", "  /task\n"])
def test_expands_a_command_without_a_request(manifests, typed):
    commands = plugin_commands(_catalog(manifests), None, manifests)
    text = expand(typed, commands)
    assert text is not None
    assert text.startswith("The user ran the `/task` command with no request.")
    assert "load the `task` skill" in text


def test_tasks_is_not_task(manifests):
    commands = plugin_commands(_catalog(manifests), None, manifests)
    assert expand("/tasks list them", commands) is None
    assert expand("/task_x go", commands) is None
    assert parse("/tasks list") == ("tasks", "list")
    assert expand("/task\tgo", commands) is not None


@pytest.mark.parametrize("typed", ["hello", "use /task for this", "/unknown do it", "/", ""])
def test_other_messages_do_not_expand(manifests, typed):
    assert expand(typed, plugin_commands(_catalog(manifests), None, manifests)) is None


def test_compact_never_expands():
    assert expand("/compact", {"compact": "anything"}) is None
    assert expand("/compact now", {"compact": "anything"}) is None


# --- plugin_commands ---


def test_a_disabled_plugin_has_no_commands(manifests):
    catalog = _catalog(manifests)
    assert plugin_commands(catalog, [], manifests) == {}
    assert plugin_commands(catalog, ["other"], manifests) == {}
    assert set(plugin_commands(catalog, ["alpha"], manifests)) == {"build", "task"}
    assert expand("/task go", plugin_commands(catalog, [], manifests)) is None


def test_a_command_whose_skill_is_persona_owned_is_skipped(tmp_path, caplog):
    # The manifest check needs the skill file; the catalog entry then comes from persona.
    _plugin(tmp_path, "alpha", {"research": "research"}, ["research"])
    manifests = load_manifests(tmp_path)
    catalog = _catalog(manifests)
    catalog["research"] = _entry("research", Path("/persona/skills"))  # persona's wins
    with caplog.at_level(logging.WARNING):
        assert plugin_commands(catalog, None, manifests) == {}
    assert "alpha maps /research to skill research" in caplog.text


def test_a_command_whose_skill_is_another_plugins_is_skipped(tmp_path):
    _plugin(tmp_path, "alpha", {"go": "shared"}, ["shared"])
    _plugin(tmp_path, "beta", {}, ["shared"])
    manifests = load_manifests(tmp_path)
    catalog = _catalog(manifests)  # beta's skill replaces alpha's of the same name
    assert catalog["shared"].path.parent.parent == manifests["beta"].skills_dir
    assert plugin_commands(catalog, None, manifests) == {}


def test_a_command_whose_skill_is_missing_from_the_catalog_is_skipped(manifests):
    catalog = _catalog(manifests)
    del catalog["task"]
    assert plugin_commands(catalog, None, manifests) == {"build": "build-it"}


def test_the_first_plugin_wins_a_duplicate_name(tmp_path, caplog):
    _plugin(tmp_path, "alpha", {"go": "one"}, ["one"])
    _plugin(tmp_path, "beta", {"go": "two"}, ["two"])
    manifests = load_manifests(tmp_path)
    with caplog.at_level(logging.WARNING):
        commands = plugin_commands(_catalog(manifests), None, manifests)
    assert commands == {"go": "one"}
    assert "beta declares /go" in caplog.text


def test_a_disabled_plugin_does_not_shadow_a_duplicate(tmp_path):
    _plugin(tmp_path, "alpha", {"go": "one"}, ["one"])
    _plugin(tmp_path, "beta", {"go": "two"}, ["two"])
    manifests = load_manifests(tmp_path)
    assert plugin_commands(_catalog(manifests), ["beta"], manifests) == {"go": "two"}


def test_the_repository_tasks_plugin_declares_its_commands():
    manifests = {"tasks": load_manifest(Path(__file__).resolve().parents[1] / "plugins" / "tasks")}
    expected = {"build": "build", "research": "research-task", "task": "task"}
    assert manifests["tasks"].manifest.commands == expected
    catalog = discover_skills(["tasks"])
    assert plugin_commands(catalog, ["tasks"], manifests) == expected
