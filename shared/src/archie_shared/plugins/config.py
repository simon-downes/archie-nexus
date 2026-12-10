"""The ``plugins:`` section of ``config.yaml``: structs, validation and snapshots.

``plugins: {<id>: {enabled, policy: {read?, write?}, settings: {...}}}``
is validated against each plugin's manifest (D7, D15). This module must not import
``archie_shared.schemas`` (schemas imports it).

A plugin with no stored ``enabled`` is enabled only when its manifest declares no
credential (plan 127): a credential plugin can't work until its credential is saved, so a
newly added one starts disabled. :func:`plugin_enabled` decides for a plugin;
:func:`is_enabled` applies the same rule to a provider name without loading manifests
(every provider but the core ones is a plugin's declared credential).
"""

from __future__ import annotations

from typing import Any

import msgspec

from archie_shared.config_errors import FieldError, field_errors
from archie_shared.plugins.manifest import LoadedPlugin
from archie_shared.plugins.schema import to_builtins


class PolicyBlockConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Config override for one policy block; ``None`` keeps the manifest default."""

    enabled: bool | None = None
    scope: Any = None


class PluginPolicyConfig(msgspec.Struct, forbid_unknown_fields=True):
    read: PolicyBlockConfig | None = None
    write: PolicyBlockConfig | None = None


class PluginConfig(msgspec.Struct, forbid_unknown_fields=True):
    """One plugin's config. Credential behaviour is the manifest's alone (plan 122).

    ``enabled`` None means the default (:func:`default_enabled`).
    """

    enabled: bool | None = None
    policy: PluginPolicyConfig = msgspec.field(default_factory=PluginPolicyConfig)
    settings: dict[str, Any] = msgspec.field(default_factory=dict)


def _is_empty_scope(scope: Any) -> bool:
    return scope is None or scope == [] or scope == {}


class PluginConfigError(ValueError):
    """A plugin's config doesn't fit its manifest.

    ``str()`` names the full key (``plugins.<id>.settings: ...``), for file load errors.

    Attributes:
        plugin_id: The plugin.
        errors: The same failure as field errors with paths relative to the plugin's
            document (``settings.site``, ``policy.write``), for the save path (plan 125).
    """

    def __init__(self, plugin_id: str, message: str, errors: list[FieldError]) -> None:
        super().__init__(message)
        self.plugin_id = plugin_id
        self.errors = errors


def _validate_one(pid: str, config: PluginConfig, loaded: LoadedPlugin) -> None:
    prefix = f"plugins.{pid}"
    try:
        msgspec.convert(config.settings, loaded.settings_type)
    except msgspec.ValidationError as e:
        raise PluginConfigError(
            pid, f"{prefix}.settings: {e}", field_errors(e, "settings")
        ) from None

    policy = loaded.policy
    blocks = {"read": config.policy.read, "write": config.policy.write}
    if policy is None:
        given = [name for name, block in blocks.items() if block is not None]
        if given:
            raise PluginConfigError(
                pid,
                f"{prefix}.policy: plugin {pid!r} has no tool policy",
                [FieldError(f"policy.{given[0]}", "This plugin has no tool policy.")],
            )
    else:
        if blocks["write"] is not None and policy.write is None:
            raise PluginConfigError(
                pid,
                f"{prefix}.policy.write: plugin {pid!r} has no write tools",
                [FieldError("policy.write", "This plugin has no write tools.")],
            )
        for name, block in blocks.items():
            if block is None or _is_empty_scope(block.scope):
                continue
            path = f"policy.{name}.scope"
            if loaded.scope_type is None:
                raise PluginConfigError(
                    pid,
                    f"{prefix}.{path}: plugin {pid!r} has no scope",
                    [FieldError(path, "This plugin has no scope.")],
                )
            try:
                msgspec.convert(block.scope, loaded.scope_type)
            except msgspec.ValidationError as e:
                raise PluginConfigError(
                    pid, f"{prefix}.{path}: {e}", field_errors(e, path)
                ) from None


def validate_plugins(plugins: dict[str, PluginConfig], manifests: dict[str, LoadedPlugin]) -> None:
    """Validate a ``plugins:`` section against manifests.

    Raises:
        PluginConfigError: The first plugin that doesn't fit (a ``ValueError``).
    """
    for pid in plugins:
        if pid not in manifests:
            raise PluginConfigError(
                pid,
                f"plugins.{pid}: unknown plugin {pid!r}",
                [FieldError("", f"There is no plugin named '{pid}'.")],
            )
    for pid, config in plugins.items():
        _validate_one(pid, config, manifests[pid])


def resolved_settings(
    plugin_id: str, plugins: dict[str, PluginConfig], manifests: dict[str, LoadedPlugin]
) -> dict[str, Any]:
    """Return ``plugin_id``'s settings: manifest defaults merged with config, as builtins."""
    loaded = manifests[plugin_id]
    config = plugins.get(plugin_id)
    values = config.settings if config is not None else {}
    return to_builtins(msgspec.convert(values, loaded.settings_type))


def default_enabled(loaded: LoadedPlugin) -> bool:
    """Whether a plugin with no stored ``enabled`` is enabled: when it needs no credential."""
    return loaded.manifest.credential is None


ALWAYS_ENABLED = frozenset({"tasks"})
"""Plugins that can't be disabled and have no tool policy: ``tasks`` is how a task session
finishes or blocks, and the orchestrator authorizes every task operation itself."""


def always_enabled(plugin_id: str) -> bool:
    """Whether ``plugin_id`` is always enabled (:data:`ALWAYS_ENABLED`)."""
    return plugin_id in ALWAYS_ENABLED


def plugin_enabled(
    plugin_id: str, plugins: dict[str, PluginConfig], manifests: dict[str, LoadedPlugin]
) -> bool:
    """Whether ``plugin_id`` is enabled; an :data:`ALWAYS_ENABLED` plugin always is."""
    if always_enabled(plugin_id):
        return True
    config = plugins.get(plugin_id)
    if config is not None and config.enabled is not None:
        return config.enabled
    loaded = manifests.get(plugin_id)
    return True if loaded is None else default_enabled(loaded)


def enabled_plugins(
    plugins: dict[str, PluginConfig], manifests: dict[str, LoadedPlugin]
) -> set[str]:
    """Ids of the enabled manifests (:func:`plugin_enabled`; startup-only in the agent)."""
    return {pid for pid in manifests if plugin_enabled(pid, plugins, manifests)}


def is_enabled(name: str, config: Any) -> bool:
    """Whether provider ``name`` is enabled in ``config`` (a ``NexusConfig``).

    A core provider (``bedrock``, ``kiro``, ``openai``) always is. Every other provider is
    a plugin's credential, so without a stored ``enabled`` it is disabled
    (:func:`default_enabled`); a name that is no provider at all counts as enabled.
    """
    plugin = config.plugins.get(name)
    if plugin is not None and plugin.enabled is not None:
        return plugin.enabled
    # Imported here: credentials.providers loads the manifests through this package.
    from archie_shared.credentials.providers import CORE_PROVIDERS, PROVIDERS

    return name in CORE_PROVIDERS or name not in PROVIDERS


def _block(override: PolicyBlockConfig | None, default_enabled: bool) -> dict[str, Any]:
    if override is None:
        return {"enabled": default_enabled, "scope": None}
    enabled = default_enabled if override.enabled is None else override.enabled
    return {"enabled": enabled, "scope": override.scope}


def policy_snapshot(
    plugins: dict[str, PluginConfig], manifests: dict[str, LoadedPlugin]
) -> dict[str, dict[str, dict[str, Any]]]:
    """Detached non-secret policy snapshot for every plugin with a tool policy.

    A disabled plugin gets both blocks disabled: callers that fall back to the
    read-enabled default for a missing entry must not see it as allowed.
    """
    snapshot: dict[str, dict[str, dict[str, Any]]] = {}
    for pid in sorted(manifests):
        loaded = manifests[pid]
        if always_enabled(pid):
            continue
        spec = loaded.policy
        config = plugins.get(pid) or PluginConfig()
        if spec is None:
            continue
        if not plugin_enabled(pid, plugins, manifests):
            off = {"enabled": False, "scope": None}
            snapshot[pid] = {"read": dict(off), "write": dict(off)}
            continue
        read = _block(config.policy.read, spec.read.enabled)
        if spec.write is None:
            write = {"enabled": False, "scope": None}
        else:
            write = _block(config.policy.write, spec.write.enabled)
        snapshot[pid] = {"read": read, "write": write}
    return snapshot
