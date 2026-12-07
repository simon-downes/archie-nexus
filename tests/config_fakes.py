"""Fakes for CLI code that reads plugin config documents from the orchestrator (plan 125)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from archie_orchestrator.config_store import effective_value, plugin_document
from archie_shared.plugins.manifest import load_manifests


def plugin_documents(
    plugins: dict[str, dict[str, Any]] | None = None,
) -> Callable[[str], dict[str, Any] | None]:
    """A stand-in for ``archie_cli.auth._plugin_config`` answering from ``plugins``.

    Each plugin's document is what ``GET /api/config/plugins/<id>`` would return with
    ``plugins[<id>]`` stored (revision 1), or nothing stored (revision 0). A provider
    without a manifest gets None, as in the real function.
    """
    stored = plugins or {}

    def document(service: str) -> dict[str, Any] | None:
        if service not in load_manifests():
            return None
        name = plugin_document(service)
        value = stored.get(service, {})
        return {
            "document": name,
            "revision": 1 if service in stored else 0,
            "value": value,
            "effective": effective_value(name, value),
            "updated_at": None,
            "updated_by": None,
        }

    return document
