"""Slash commands that plugins declare (plans/131 D9).

There are two kinds of slash command: built-in (``/compact``, handled by the stream
before a turn starts) and plugin-defined (``commands:`` in ``plugin.yaml``, a mapping
from the command to a skill the same plugin ships). A message that starts with a plugin
command runs that skill on the rest of the message. A plugin can't override a built-in.

Expansion changes only what the model receives. The logged ``user_message`` stays as
the user typed it, so the TUI and the web client show the same thing.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from archie_shared.plugins import RESERVED_COMMANDS, PluginManifestError, load_manifests

if TYPE_CHECKING:
    from archie_shared.plugins.manifest import LoadedPlugin

    from archie_agent.skills import SkillEntry

log = logging.getLogger(__name__)

_LEADING = re.compile(r"/([a-z][a-z0-9_]*)(?=\s|$)")  # manifest command names


def parse(content: str) -> tuple[str, str] | None:
    """Split a message that starts with ``/name`` into the name and the rest.

    Leading whitespace is ignored; ``/name`` must end at whitespace or the message's
    end, so ``/tasks`` is not ``/task``.
    """
    text = content.lstrip()
    match = _LEADING.match(text)
    if match is None:
        return None
    return match.group(1), text[match.end() :].strip()


def plugin_commands(
    catalog: Mapping[str, SkillEntry],
    enabled: Iterable[str] | None = None,
    manifests: Mapping[str, LoadedPlugin] | None = None,
) -> dict[str, str]:
    """Each usable plugin command, mapped to the skill that handles it.

    A command is usable when its plugin is enabled (``None`` = every plugin) and the
    skill catalog's entry for the mapped skill name is that plugin's own skill (not a
    persona, user or other plugin's skill of the same name). Built-in names, commands
    without their skill and a name another plugin already declared are skipped with a
    warning; the first plugin (by id) wins.
    """
    if manifests is None:
        try:
            manifests = load_manifests()
        except PluginManifestError as error:
            log.warning("Failed to load plugin manifests for commands: %s", error)
            return {}
    allowed = None if enabled is None else set(enabled)
    commands: dict[str, str] = {}
    for plugin_id in sorted(manifests):
        if allowed is not None and plugin_id not in allowed:
            continue
        loaded = manifests[plugin_id]
        for name, skill in loaded.manifest.commands.items():
            if name in RESERVED_COMMANDS:
                log.warning("Plugin %s can't override the built-in /%s", plugin_id, name)
                continue
            if name in commands:
                log.warning("Plugin %s declares /%s, which another plugin has", plugin_id, name)
                continue
            entry = catalog.get(skill)
            if entry is None or entry.path.parent.parent != loaded.skills_dir:
                log.warning(
                    "Plugin %s maps /%s to skill %s, which it doesn't provide",
                    plugin_id,
                    name,
                    skill,
                )
                continue
            commands[name] = skill
    return commands


def expand(content: str, commands: Mapping[str, str]) -> str | None:
    """The model's text for a message that starts with a plugin command, else None.

    ``/task do something`` becomes an instruction to load the command's skill and run
    it on "do something". ``/task`` alone asks the user what they want to do first.
    """
    parsed = parse(content)
    if parsed is None:
        return None
    name, rest = parsed
    if name in RESERVED_COMMANDS or name not in commands:
        return None
    skill = commands[name]
    if not rest:
        return (
            f"The user ran the `/{name}` command with no request. Reply with exactly "
            f'"What do you want to do?" and nothing else. When they answer, load the '
            f"`{skill}` skill and follow it with their answer as the request."
        )
    return (
        f"The user ran the `/{name}` command. Load the `{skill}` skill and follow it "
        f"with this request, verbatim:\n\n{rest}"
    )
