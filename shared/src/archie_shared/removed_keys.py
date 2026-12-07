"""Config keys removed when the schema was settled (plan 122, GitHub #99), and the
``kiro`` and ``openai`` plugins, which became core providers (plan 126).

One table drives two consumers: :func:`find_removed` names each removed key present in a
parsed ``config.yaml`` mapping, for ``load_nexus_config``'s error, and
:func:`strip_removed` drops them when ``archie serve`` imports the file into ``archie.db``
(plan 125). Both are pure. This
module must not import ``archie_shared.schemas`` (schemas imports it).
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

WILDCARD = "*"
"""A path segment that matches every key of a mapping (a plugin id)."""

_LIGHT_TIERS = "agent.subagents.native.light or agent.subagents.kiro.light"


def _auth_note(key: str, value: Any) -> str | None:
    """The note for a plugin's ``auth`` block; its ``client_id`` gets its own, from the CLI."""
    fields = [str(name) for name in value if name != "client_id"] if isinstance(value, dict) else []
    if isinstance(value, dict) and not fields and "client_id" in value:
        return None
    listed = f" ({', '.join(fields)})" if fields else ""
    return f"removed {key}{listed}: credential settings come from the plugin's manifest"


def _title_note(key: str, value: Any) -> str:
    if value is None:
        return (
            f"removed {key} (null): titles are always on now, on the session backend's light tier"
        )
    return f"removed {key} ({value}): titles use the session backend's light tier ({_LIGHT_TIERS})"


@dataclass(frozen=True)
class RemovedKey:
    """A key that is no longer config.

    Attributes:
        path: The key's path; a :data:`WILDCARD` segment matches any key.
        replacement: What replaced it, for the load error.
        note: Returns the migrate note for a concrete dotted key and its value, or None
            when the caller reports it.
    """

    path: tuple[str, ...]
    replacement: str
    note: Callable[[str, Any], str | None]


PLUGIN_AUTH = ("plugins", WILDCARD, "auth")
"""``plugins.<id>.auth``: manifest-only now; its ``client_id`` moves to ``oauth_clients``."""


REMOVED_KEYS: tuple[RemovedKey, ...] = (
    *(
        RemovedKey((section,), "it had no settings", lambda key, value: f"removed {key}")
        for section in ("cli", "web")
    ),
    RemovedKey(
        ("agent", "compaction", "model"),
        "compaction uses agent.subagents.native.light",
        lambda key, value: f"removed {key} ({value}): compaction uses agent.subagents.native.light",
    ),
    RemovedKey(
        ("orchestrator", "title_model"),
        f"titles use the session backend's light tier, {_LIGHT_TIERS}",
        _title_note,
    ),
    RemovedKey(
        PLUGIN_AUTH,
        "credential settings come from the plugin's manifest; an OAuth client ID is set on "
        "the plugin's page in Settings › Plugins",
        _auth_note,
    ),
    # After PLUGIN_AUTH: strip_removed pops in this order, so plugins.<id>.auth goes first.
    *(
        RemovedKey(
            ("plugins", provider),
            f"{provider} is a core provider, not a plugin (plan 126): its key is set on "
            "Settings › Providers",
            lambda key, value: (
                f"removed {key}: it is a core provider now, set on Settings › Providers"
            ),
        )
        for provider in ("kiro", "openai")
    ),
)


@dataclass(frozen=True)
class StripResult:
    """What :func:`strip_removed` did.

    Attributes:
        data: The mapping without removed keys.
        changed: Whether any key was removed.
        notes: One line per removed key, for the user.
        client_ids: Each non-empty ``plugins.<id>.auth.client_id`` string, by plugin id,
            for the caller to store in ``oauth_clients``.
    """

    data: dict
    changed: bool
    notes: list[str] = field(default_factory=list)
    client_ids: dict[str, str] = field(default_factory=dict)


def _matches(
    node: Any, path: tuple[str, ...], prefix: tuple[str, ...]
) -> Iterator[tuple[str, ...]]:
    """Concrete paths under ``node`` that match ``path``, in mapping order."""
    if not isinstance(node, dict):
        return
    head, rest = path[0], path[1:]
    keys = [k for k in node if isinstance(k, str)] if head == WILDCARD else [head]
    for key in keys:
        if key not in node:
            continue
        if rest:
            yield from _matches(node[key], rest, (*prefix, key))
        else:
            yield (*prefix, key)


def _present(raw: Any) -> Iterator[tuple[RemovedKey, tuple[str, ...]]]:
    for entry in REMOVED_KEYS:
        for concrete in _matches(raw, entry.path, ()):
            yield entry, concrete


def find_removed(raw: Any) -> list[tuple[str, str]]:
    """``(dotted key, replacement)`` for each removed key in a parsed config mapping."""
    return [(".".join(concrete), entry.replacement) for entry, concrete in _present(raw)]


def strip_removed(raw: dict) -> StripResult:
    """Return ``raw`` without removed keys, with a note for each one dropped.

    The input is not modified. A section left empty stays, as an empty mapping.
    """
    found = list(_present(raw))
    if not found:
        return StripResult(data=raw, changed=False)
    data = copy.deepcopy(raw)
    notes: list[str] = []
    client_ids: dict[str, str] = {}
    for entry, concrete in found:
        parent = data
        for part in concrete[:-1]:
            parent = parent[part]
        value = parent.pop(concrete[-1])
        note = entry.note(".".join(concrete), value)
        if note is not None:
            notes.append(note)
        if entry.path == PLUGIN_AUTH and isinstance(value, dict):
            client_id = value.get("client_id")
            if isinstance(client_id, str) and client_id:
                client_ids[concrete[1]] = client_id
            elif client_id is not None:
                notes.append(f"removed {'.'.join(concrete)}.client_id: not a client ID")
    return StripResult(data=data, changed=True, notes=notes, client_ids=client_ids)
