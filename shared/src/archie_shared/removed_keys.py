"""Config keys removed when the schema was settled (plan 122, GitHub #99).

One table drives two consumers: :func:`find_removed` names each removed key present in a
parsed ``config.yaml`` mapping, for ``load_nexus_config``'s error, and
:func:`strip_removed` drops them for ``archie config migrate``. Both are pure. This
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
        note: Returns the migrate note for a concrete dotted key and its value.
    """

    path: tuple[str, ...]
    replacement: str
    note: Callable[[str, Any], str]


REMOVED_KEYS: tuple[RemovedKey, ...] = (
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
)


@dataclass(frozen=True)
class StripResult:
    """What :func:`strip_removed` did.

    Attributes:
        data: The mapping without removed keys.
        changed: Whether any key was removed.
        notes: One line per removed key, for the user.
    """

    data: dict
    changed: bool
    notes: list[str] = field(default_factory=list)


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
    for entry, concrete in found:
        parent = data
        for part in concrete[:-1]:
            parent = parent[part]
        value = parent.pop(concrete[-1])
        notes.append(entry.note(".".join(concrete), value))
    return StripResult(data=data, changed=True, notes=notes)
