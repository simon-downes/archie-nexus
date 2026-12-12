"""Declarative ``plugins/<id>/plugin.yaml`` manifests: structs, validation, discovery."""

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import msgspec
import yaml

from archie_shared.config import plugins_dir
from archie_shared.plugins.errors import PluginManifestError
from archie_shared.plugins.schema import FieldSpec, compile_struct, compile_type, label_for

PLUGIN_PACKAGE = "archie_plugins"
MANIFEST_FILE = "plugin.yaml"
MAX_CACHE_BYTES = 8 * 1024 * 1024
RESERVED_COMMANDS = frozenset({"compact"})
"""Slash commands the agent handles itself; a plugin can't declare these."""

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_HOOK_RE = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
_OAUTH_FIELDS = (
    "server_url",
    "authorization_endpoint",
    "token_endpoint",
    "registration_endpoint",
    "scopes",
    "extra_params",
    "client_hint",
)
_OAUTH_PATH_DEFAULTS = {
    "token_path": "access_token",
    "refresh_token_path": "refresh_token",
    "expires_in_path": "expires_in",
}


class CredentialField(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """One static credential field (plan 125).

    Attributes:
        name: The field name.
        secret: Whether the value is a secret: prompted with hidden input, shown masked
            (its last 4 characters). A non-secret value, such as an account email, is shown
            in full.
        prefix: A fixed type prefix the value starts with (``github_pat_``); a masked hint
            shows it, since it reveals nothing.
        label: The field's label on the plugin page (plan 127); None uses the name.
        hint: A line under the field: what the value is and where to get it.
    """

    name: str
    secret: bool = True
    prefix: str | None = None
    label: str | None = None
    hint: str | None = None

    @property
    def title(self) -> str:
        """The visible label: ``label``, else the name."""
        return label_for(self.name, self.label)


class CredentialSpec(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """Credential provider declaration (provider id == plugin name).

    A static ``fields`` entry is a field name (a secret with no prefix) or a
    :class:`CredentialField` mapping; :meth:`field_names` and :meth:`field_specs` read both.
    ``client_hint`` (OAuth with an admin-managed client) says where to create the client.
    """

    kind: Literal["static", "oauth"]
    # static
    fields: list[str | CredentialField] = []
    env: dict[str, str] = {}
    set_env: bool = False
    login: Literal["aws_chain"] | None = None
    # oauth
    server_url: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    registration_endpoint: str | None = None
    scopes: list[str] | None = None
    token_path: str = "access_token"
    refresh_token_path: str = "refresh_token"
    expires_in_path: str = "expires_in"
    extra_params: dict[str, str] | None = None
    client_hint: str | None = None

    def field_specs(self) -> list[CredentialField]:
        """Every static field as a :class:`CredentialField`, in order."""
        return [CredentialField(f) if isinstance(f, str) else f for f in self.fields]

    def field_names(self) -> list[str]:
        """Every static field's name, in order."""
        return [spec.name for spec in self.field_specs()]

    def __post_init__(self) -> None:
        if self.kind == "static":
            set_oauth = [f for f in _OAUTH_FIELDS if getattr(self, f) is not None]
            set_oauth += [f for f, d in _OAUTH_PATH_DEFAULTS.items() if getattr(self, f) != d]
            if set_oauth:
                raise ValueError(f"static credential cannot set {', '.join(set_oauth)}")
            if not self.fields:
                raise ValueError("static credential needs at least one field")
            names = self.field_names()
            if len(set(names)) != len(names):
                raise ValueError("credential fields must have unique names")
            unknown = sorted(set(self.env) - set(names))
            if unknown:
                raise ValueError(f"credential env keys not in fields: {', '.join(unknown)}")
        else:
            set_static = [
                name
                for name, bad in (
                    ("fields", bool(self.fields)),
                    ("env", bool(self.env)),
                    ("set_env", self.set_env),
                    ("login", self.login is not None),
                )
                if bad
            ]
            if set_static:
                raise ValueError(f"oauth credential cannot set {', '.join(set_static)}")


class PolicyBlockSpec(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """A policy block's default; ``hint`` says what the block's tools do (plan 127)."""

    enabled: bool
    hint: str | None = None


class PolicySpec(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """Policy defaults; ``write=None`` means no writes, ``scope=None`` no scopes."""

    read: PolicyBlockSpec = PolicyBlockSpec(enabled=True)
    write: PolicyBlockSpec | None = None
    scope: FieldSpec | None = None


class HooksSpec(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    startup: str | None = None  # "module:function"


class CacheSpec(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    max_bytes: int = 262144

    def __post_init__(self) -> None:
        if not 0 < self.max_bytes <= MAX_CACHE_BYTES:
            raise ValueError(f"cache.max_bytes must be in 1..{MAX_CACHE_BYTES}")


class PluginManifest(msgspec.Struct, forbid_unknown_fields=True, frozen=True):
    """A ``plugin.yaml``. ``title`` and ``summary`` are the plugin page's copy (plan 127)."""

    name: str
    title: str | None = None
    summary: str | None = None
    namespaces: list[str] = []
    entry: str | None = None
    hooks: HooksSpec = HooksSpec()
    credential: CredentialSpec | None = None
    # None = no ``policy:`` key; see ``LoadedPlugin.policy`` for the effective value.
    policy: PolicySpec | None = None
    settings: dict[str, FieldSpec] = {}
    cache: CacheSpec = CacheSpec()
    context: list[str] = []
    # Slash command name -> a skill the plugin ships (plans/131 D9).
    commands: dict[str, str] = {}


@dataclass(frozen=True)
class LoadedPlugin:
    """A validated manifest plus its directory and compiled config types."""

    manifest: PluginManifest
    root: Path
    settings_type: type
    scope_type: Any | None  # bare scope type; None = scopes unsupported

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def title(self) -> str:
        """The plugin's visible name: the manifest ``title``, else its name."""
        return label_for(self.name, self.manifest.title)

    @property
    def policy(self) -> PolicySpec | None:
        """Effective tool policy defaults; None = the plugin has no tool policy.

        A manifest without a ``policy:`` key gets the read-only default when it
        has an ``entry`` (it registers tools), and no tool policy otherwise.
        """
        if self.manifest.policy is not None:
            return self.manifest.policy
        return PolicySpec() if self.manifest.entry is not None else None

    @property
    def skills_dir(self) -> Path:
        return self.root / "skills"


def _check(manifest: PluginManifest, plugin_dir: Path) -> None:
    def fail(msg: str) -> None:
        raise PluginManifestError(f"{plugin_dir}: {msg}")

    name = manifest.name
    if not _NAME_RE.match(name):
        fail(f"invalid plugin name {name!r}")
    if name != plugin_dir.name:
        fail(f"name {name!r} must equal directory name {plugin_dir.name!r}")
    for ns in manifest.namespaces:
        if not _NAME_RE.match(ns):
            fail(f"invalid namespace {ns!r}")
    if len(set(manifest.namespaces)) != len(manifest.namespaces):
        fail("duplicate namespaces")
    for command, skill in manifest.commands.items():
        if not _NAME_RE.match(command):
            fail(f"invalid command {command!r}")
        if command in RESERVED_COMMANDS:
            fail(f"command {command!r} is built in and can't be declared")
        skill_path = PurePosixPath(skill)
        if not skill or len(skill_path.parts) != 1 or skill in (".", "..") or "\\" in skill:
            fail(f"command {command!r} must name a skill, not {skill!r}")
        if not (plugin_dir / "skills" / skill / "SKILL.md").is_file():
            fail(f"command {command!r} names skill {skill!r}, which skills/{skill}/SKILL.md lacks")
    prefix = f"{PLUGIN_PACKAGE}.{name}"

    def in_package(module: str) -> bool:
        return module == prefix or module.startswith(prefix + ".")

    if manifest.entry is not None and not in_package(manifest.entry):
        fail(f"entry {manifest.entry!r} must be {prefix!r} or start with '{prefix}.'")
    hook = manifest.hooks.startup
    if hook is not None and not (_HOOK_RE.match(hook) and in_package(hook.split(":")[0])):
        fail(f"hooks.startup {hook!r} must be 'module:function' with module under {prefix!r}")
    for entry in manifest.context:
        path = PurePosixPath(entry)
        if not entry or path.is_absolute() or ".." in path.parts or "\\" in entry:
            fail(f"context entry {entry!r} must be a relative path without '..'")


def load_manifest(plugin_dir: Path) -> LoadedPlugin:
    """Load and validate ``<plugin_dir>/plugin.yaml``."""
    plugin_dir = Path(plugin_dir)
    path = plugin_dir / MANIFEST_FILE
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise PluginManifestError(f"{plugin_dir}: cannot read {MANIFEST_FILE}: {e}") from None
    if not isinstance(data, dict):
        raise PluginManifestError(f"{plugin_dir}: {MANIFEST_FILE} must be a mapping")
    try:
        manifest = msgspec.convert(data, PluginManifest)
    except msgspec.ValidationError as e:
        raise PluginManifestError(f"{plugin_dir}: invalid {MANIFEST_FILE}: {e}") from None
    _check(manifest, plugin_dir)
    base = "".join(p.capitalize() for p in manifest.name.split("_"))
    try:
        settings_type = compile_struct(f"{base}Settings", manifest.settings)
        scope = None if manifest.policy is None else manifest.policy.scope
        scope_type = None if scope is None else compile_type(scope, f"{base}Scope", allow_env=False)
    except PluginManifestError as e:
        raise PluginManifestError(f"{plugin_dir}: {e}") from None
    return LoadedPlugin(manifest, plugin_dir, settings_type, scope_type)


def load_manifests(root: Path | None = None) -> dict[str, LoadedPlugin]:
    """Discover and load every plugin under ``root`` (default ``plugins_dir()``)."""
    root = plugins_dir() if root is None else Path(root)
    if not root.is_dir():
        return {}
    plugins: dict[str, LoadedPlugin] = {}
    owners: dict[str, Path] = {}
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if child.name.startswith((".", "_")) or not (child / MANIFEST_FILE).is_file():
            continue
        loaded = load_manifest(child)
        for ns in loaded.manifest.namespaces:
            if ns in owners:
                raise PluginManifestError(
                    f"namespace {ns!r} declared by both {owners[ns]} and {child}"
                )
            owners[ns] = child
        plugins[loaded.name] = loaded
    return plugins
