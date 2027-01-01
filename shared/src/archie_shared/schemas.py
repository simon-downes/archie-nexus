"""Application config schema: ``NexusConfig`` and the two documents it is assembled from.

Since plan 125 the config lives in two places:

- ``<ARCHIE_HOME_DIR>/config.yaml`` keeps the host bootstrap keys only
  (:class:`HostConfig`: ``global.workspace_root``, ``orchestrator.profiles``, ``mounts``).
- ``archie.db`` keeps everything else as JSON documents: ``core`` (:class:`CoreConfig`)
  and one ``plugin:<id>`` per plugin (``PluginConfig``).

:func:`assemble` merges them into the one :class:`NexusConfig` the rest of the code (and
the agent sync) uses. Before the first ``archie serve`` imports the file,
:func:`load_nexus_config` reads the whole file in the old format. All sections are
optional; a missing section yields its defaults.
"""

import ipaddress
from pathlib import Path
from typing import Annotated, Any, Literal

import msgspec

from archie_shared.config import (
    ConfigError,
    guard_host_files,
    home_dir,
    read_yaml,
)
from archie_shared.config_errors import FieldValueError
from archie_shared.plugins.config import PluginConfig, validate_plugins
from archie_shared.plugins.errors import PluginManifestError
from archie_shared.plugins.manifest import load_manifests
from archie_shared.removed_keys import find_removed
from archie_shared.workspaces import is_single_name

# Sections replaced by ``plugins:`` (070 M4); the import converts them (plan 125).
_REMOVED_SECTIONS = ("tools", "auth")

DEFAULT_WORKSPACE_ROOT = "~/dev"


class CoreGlobalConfig(msgspec.Struct, forbid_unknown_fields=True):
    """The ``global`` keys of the ``core`` document.

    Attributes:
        backend: The backend of a session started without one: ``native`` (Archie's own
            loop, on ``model``) or ``kiro`` (on ``kiro.default_model``).
        model: The native backend's default model, a key from the catalog.
        region: Session default AWS region (fallback for geo-inference models).
        scratch_workspace: Workspace whose sessions each get a fresh directory,
            ``<workspace>/<session_id>``, as ``/workspace``; None turns this off.
            Has no effect until that workspace directory exists.
    """

    backend: Literal["native", "kiro"] = "native"
    model: str = "bedrock-openai-gpt-5-6-luna"
    region: str = "eu-west-1"
    scratch_workspace: str | None = "chat"

    def __post_init__(self) -> None:
        name = self.scratch_workspace
        if name is not None and not is_single_name(name):
            raise FieldValueError("scratch_workspace", f"'{name}' isn't a single directory name.")


class HostGlobalConfig(msgspec.Struct, forbid_unknown_fields=True):
    """The ``global`` keys kept in ``config.yaml``.

    Attributes:
        workspace_root: Base directory containing workspace projects.
    """

    workspace_root: str = DEFAULT_WORKSPACE_ROOT


class GlobalConfig(CoreGlobalConfig):
    """Global settings shared across all modes: the core ``global`` keys and the host one.

    Attributes:
        workspace_root: Base directory containing workspace projects (``config.yaml``).
    """

    workspace_root: str = DEFAULT_WORKSPACE_ROOT


SUBAGENT_TIERS = ("light", "standard", "deep")


def _check_tiers(section: str, tiers: msgspec.Struct) -> None:
    for tier in SUBAGENT_TIERS:
        value = getattr(tiers, tier)
        if not isinstance(value, str) or not value.strip():
            raise FieldValueError(tier, f"Enter a model for the {tier} tier.")


class NativeSubagentTiers(msgspec.Struct, forbid_unknown_fields=True):
    """Catalogue model key for each subagent tier on the native backend."""

    light: str = "bedrock-openai-gpt-6-luna"
    standard: str = "bedrock-claude-sonnet-5-5"
    deep: str = "bedrock-claude-opus-5-5"

    def __post_init__(self) -> None:
        _check_tiers("native", self)


class KiroSubagentTiers(msgspec.Struct, forbid_unknown_fields=True):
    """Kiro model id for each subagent tier on the Kiro backend."""

    light: str = "gpt-5.6-luna"
    standard: str = "claude-sonnet-5.5"
    deep: str = "claude-opus-5.5"

    def __post_init__(self) -> None:
        _check_tiers("kiro", self)


class SubagentsConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Child-agent delegation: concurrency, and the model behind each tier per backend."""

    max_concurrent: Annotated[int, msgspec.Meta(ge=1, le=10)] = 5
    native: NativeSubagentTiers = msgspec.field(default_factory=NativeSubagentTiers)
    kiro: KiroSubagentTiers = msgspec.field(default_factory=KiroSubagentTiers)


class CompactionConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Settings controlling transcript compaction (its model is ``subagents.native.light``)."""

    percent: Annotated[int, msgspec.Meta(ge=50, le=95)] = 80
    tokens: Annotated[int, msgspec.Meta(ge=64_000)] | None = None
    cold_cost_threshold: Annotated[float, msgspec.Meta(ge=0)] = 0.5


class AgentConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Agent-specific settings."""

    subagents: SubagentsConfig = msgspec.field(default_factory=SubagentsConfig)
    turn_cost_limit: float = 50.0
    compaction: CompactionConfig = msgspec.field(default_factory=CompactionConfig)


class TasksConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Tasks: first prompts the orchestrator starts as sessions once approved.

    Attributes:
        max_running: Most tasks whose session is live (any status, idle included) or
            starting, at once; sessions with no task don't count. 0 starts none.
    """

    max_running: Annotated[int, msgspec.Meta(ge=0, le=25)] = 5


class OrchestratorProfile(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """A single orchestrator target (host + port)."""

    host: str = "127.0.0.1"
    port: int = 7600
    public_url: str | None = None


class CoreOrchestratorConfig(msgspec.Struct, forbid_unknown_fields=True):
    """The ``orchestrator`` keys of the ``core`` document.

    Attributes:
        user_session_days: Days a login (browser or CLI/TUI user session) lasts before
            the user must log in again (plan 100 D6); fixed at login, not sliding.
    """

    user_session_days: Annotated[int, msgspec.Meta(ge=1)] = 30


class HostOrchestratorConfig(msgspec.Struct, forbid_unknown_fields=True):
    """The ``orchestrator`` keys kept in ``config.yaml``.

    Attributes:
        profiles: Orchestrator addresses keyed by profile name.
    """

    profiles: dict[str, OrchestratorProfile] = msgspec.field(default_factory=dict)


class OrchestratorConfig(CoreOrchestratorConfig):
    """Orchestrator configuration — profiles keyed by name, and login lifetime.

    Named profiles are resolved by the CLI for multi-host addressing.
    The 'default' profile (or OrchestratorProfile() if absent) is used
    for commands that don't specify a profile.

    Attributes:
        profiles: Orchestrator addresses keyed by profile name (``config.yaml``).
    """

    profiles: dict[str, OrchestratorProfile] = msgspec.field(default_factory=dict)


def is_loopback_host(host: str) -> bool:
    """Whether a host is loopback: ``127.0.0.0/8``, ``::1`` or ``localhost``.

    Wildcards (``0.0.0.0``, ``::``) and names other than ``localhost`` are not.
    """
    host = host.strip().lower()
    if host == "localhost":
        return True
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv4Address):
        return address in ipaddress.IPv4Network("127.0.0.0/8")
    return address == ipaddress.IPv6Address("::1")


def get_profile(
    config: OrchestratorConfig | HostOrchestratorConfig, name: str = "default"
) -> OrchestratorProfile:
    """Get a named profile.

    The implicit ``default`` profile falls back to hardcoded localhost defaults
    when no ``default`` profile is configured. Any *explicitly requested* profile
    name that does not exist raises KeyError — silently returning localhost for a
    typo'd name would be a footgun.
    """
    profile = config.profiles.get(name)
    if profile is not None:
        return profile
    if name == "default":
        return OrchestratorProfile()
    raise KeyError(name)


KIRO_EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
KIRO_DEFAULT_MODELS = (
    "claude-opus-5.5",
    "claude-sonnet-5.5",
    "claude-haiku-5.5",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
)


class KiroCreditsConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Kiro subscription credits used to price each Kiro turn."""

    included: Annotated[float, msgspec.Meta(ge=0)] = 2000.0
    resets_on: Annotated[int, msgspec.Meta(ge=1, le=31)] = 1
    rate_usd: Annotated[float, msgspec.Meta(ge=0)] = 0.02
    overage_rate_usd: Annotated[float, msgspec.Meta(ge=0)] = 0.04


class KiroConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Settings for sessions started with ``archie start --kiro``."""

    default_model: str = "gpt-5.6-luna"
    models: tuple[str, ...] = KIRO_DEFAULT_MODELS
    effort: str | None = None
    credits: KiroCreditsConfig = msgspec.field(default_factory=KiroCreditsConfig)

    def __post_init__(self) -> None:
        if not self.models:
            raise FieldValueError("models", "List at least one Kiro model.")
        if any(not isinstance(m, str) or not m.strip() for m in self.models):
            raise FieldValueError("models", "Every Kiro model must be a non-empty name.")
        if self.default_model not in self.models:
            raise FieldValueError(
                "default_model", f"'{self.default_model}' isn't one of the Kiro models."
            )
        if self.effort is not None and self.effort not in KIRO_EFFORT_LEVELS:
            raise FieldValueError(
                "effort", f"Choose one of {', '.join(KIRO_EFFORT_LEVELS)}, or leave it empty."
            )


MountConfig = str | tuple[str, str]


class NexusConfig(msgspec.Struct, forbid_unknown_fields=True):
    """Top-level application configuration, as the rest of the code and the agent see it.

    Sections: global, agent, orchestrator, plugins, mounts, kiro, tasks. Assembled from
    ``config.yaml`` (:class:`HostConfig`) and the ``archie.db`` documents
    (:class:`CoreConfig`, ``plugin:<id>``) by :func:`assemble`. The `global` key is renamed
    to `global_` in Python (reserved keyword).
    """

    global_: GlobalConfig = msgspec.field(default_factory=GlobalConfig, name="global")
    agent: AgentConfig = msgspec.field(default_factory=AgentConfig)
    orchestrator: OrchestratorConfig = msgspec.field(default_factory=OrchestratorConfig)
    plugins: dict[str, PluginConfig] = msgspec.field(default_factory=dict)
    mounts: tuple[MountConfig, ...] = ()
    kiro: KiroConfig = msgspec.field(default_factory=KiroConfig)
    tasks: TasksConfig = msgspec.field(default_factory=TasksConfig)


def session_model_for_tier(config: NexusConfig, backend: str, tier: str) -> str:
    """The model key a top-level session on ``backend`` uses for ``tier``.

    Reuses the subagent tier map: ``agent.subagents.native.<tier>`` (a catalogue key) for
    ``native``, and ``kiro/`` plus ``agent.subagents.kiro.<tier>`` for ``kiro``.

    Raises:
        ValueError: An unknown backend or tier.
    """
    from archie_shared.kiro import kiro_model_key  # kiro imports this module

    if tier not in SUBAGENT_TIERS:
        raise ValueError(f"unknown tier {tier!r}")
    if backend == "native":
        return getattr(config.agent.subagents.native, tier)
    if backend == "kiro":
        return kiro_model_key(getattr(config.agent.subagents.kiro, tier))
    raise ValueError(f"unknown backend {backend!r}")


class CoreConfig(msgspec.Struct, forbid_unknown_fields=True):
    """The ``core`` document in ``archie.db``: every non-plugin key except the host ones."""

    global_: CoreGlobalConfig = msgspec.field(default_factory=CoreGlobalConfig, name="global")
    agent: AgentConfig = msgspec.field(default_factory=AgentConfig)
    orchestrator: CoreOrchestratorConfig = msgspec.field(default_factory=CoreOrchestratorConfig)
    kiro: KiroConfig = msgspec.field(default_factory=KiroConfig)
    tasks: TasksConfig = msgspec.field(default_factory=TasksConfig)


class HostConfig(msgspec.Struct, forbid_unknown_fields=True):
    """What ``config.yaml`` holds: the host bootstrap keys.

    A web admin must not be able to bind-mount host paths or move the orchestrator, so
    these stay in a file only the host user edits.
    """

    global_: HostGlobalConfig = msgspec.field(default_factory=HostGlobalConfig, name="global")
    orchestrator: HostOrchestratorConfig = msgspec.field(default_factory=HostOrchestratorConfig)
    mounts: tuple[MountConfig, ...] = ()


HOST_KEYS: tuple[tuple[str, ...], ...] = (
    ("global", "workspace_root"),
    ("orchestrator", "profiles"),
    ("mounts",),
)
"""The keys ``config.yaml`` keeps; every other key is in ``archie.db``."""

_SPLIT_SECTIONS = ("global", "orchestrator")
"""Sections with both host and core keys."""

_AGENTS = "Settings › Agents"
_PROVIDERS = "Settings › Providers"
_GENERAL = "Settings › General"
_SETTINGS_PAGES: dict[tuple[str, ...], str] = {
    ("global", "backend"): _AGENTS,
    ("global", "model"): _AGENTS,
    ("global", "region"): _PROVIDERS,
    ("global", "scratch_workspace"): _GENERAL,
    ("orchestrator", "user_session_days"): _GENERAL,
    ("agent",): _AGENTS,
    ("kiro",): _AGENTS,
    ("tasks",): _AGENTS,
}
"""The web UI page that sets each database-owned key (plan 125 D16; ``kiro`` moved to
Agents in plan 126)."""


def split_raw(raw: dict) -> tuple[dict, dict, dict]:
    """Split a parsed whole-file mapping into ``(host, core, plugins)`` mappings.

    Values are kept as given. Keys that belong to neither the host nor ``plugins`` go to
    ``core``, where :class:`CoreConfig` validation reports any unknown one. Empty parts
    of ``global`` and ``orchestrator`` are left out.
    """
    host: dict[str, Any] = {}
    core: dict[str, Any] = {}
    plugins: dict[str, Any] = {}
    for key, value in raw.items():
        if key == "mounts":
            host[key] = value
        elif key == "plugins":
            plugins = dict(value) if isinstance(value, dict) else {}
        elif key in _SPLIT_SECTIONS and isinstance(value, dict):
            host_part = {k: v for k, v in value.items() if (key, k) in HOST_KEYS}
            core_part = {k: v for k, v in value.items() if (key, k) not in HOST_KEYS}
            if host_part:
                host[key] = host_part
            if core_part:
                core[key] = core_part
        else:
            core[key] = value
    return host, core, plugins


def stray_keys(raw: object) -> list[tuple[str, str]]:
    """``(dotted key, settings page)`` for each database-owned key in ``config.yaml``.

    Keys that are neither host nor database keys aren't listed; :class:`HostConfig`
    validation reports them as unknown.
    """
    if not isinstance(raw, dict):
        return []
    found: list[tuple[str, str]] = []
    for key, value in raw.items():
        if key == "plugins":
            ids = [pid for pid in value if isinstance(pid, str)] if isinstance(value, dict) else []
            found += [(f"plugins.{pid}", f"Settings › Plugins › {pid}") for pid in ids]
            if not ids:
                found.append(("plugins", "Settings › Plugins"))
        elif (key,) in _SETTINGS_PAGES:
            found.append((key, _SETTINGS_PAGES[(key,)]))
        elif key in _SPLIT_SECTIONS and isinstance(value, dict):
            found += [
                (f"{key}.{sub}", _SETTINGS_PAGES[(key, sub)])
                for sub in value
                if (key, sub) in _SETTINGS_PAGES
            ]
    return found


def _stray_error(path: Path, found: list[tuple[str, str]]) -> ConfigError:
    listed = ", ".join(f"'{key}' ({page})" for key, page in found)
    verb = "is" if len(found) == 1 else "are"
    return ConfigError(
        f"{path}: {listed} {verb} no longer read from config.yaml. The config is stored "
        "in archie.db: change it on that page of the web UI (a plugin's settings, until its "
        "page exists, with PUT /api/config/plugins/<id>), and remove it from this file. "
        "config.yaml keeps only global.workspace_root, orchestrator.profiles and mounts."
    )


def load_host_raw(path: Path, *, strays: Literal["ignore", "error"]) -> dict:
    """The host keys of ``path`` as a validated mapping; a missing file is ``{}``.

    Args:
        path: The ``config.yaml`` path.
        strays: ``ignore`` takes only the host keys and skips the rest, as the CLI does
            whether or not the import has run. ``error`` (the orchestrator, after the
            import) rejects any database-owned key with the page that sets it, and any
            other key as unknown.

    Raises:
        ConfigError: Unreadable or malformed file, a stray key, or invalid host keys.
    """
    if not path.exists():
        return {}
    raw = read_yaml(path)
    if not isinstance(raw, dict):
        raise ConfigError(f"Validation error in {path}: the top level must be a mapping")
    if strays == "error":
        found = stray_keys(raw)
        if found:
            raise _stray_error(path, found)
        host = raw
    else:
        host = split_raw(raw)[0]
    try:
        msgspec.convert(host, HostConfig, strict=False)
    except msgspec.ValidationError as e:
        raise ConfigError(f"Validation error in {path}: {e}") from None
    return host


def load_host_config(path: Path | None = None) -> HostConfig:
    """Load the host keys of ``config.yaml``, ignoring every other key (plan 125 D17).

    Args:
        path: Explicit file; None resolves ``<ARCHIE_HOME_DIR>/config.yaml``. A missing
            file yields the defaults.

    Raises:
        ConfigError: Unreadable or malformed file, or invalid host keys.
    """
    if path is None:
        guard_host_files("load_host_config")
        path = home_dir() / "config.yaml"
    return msgspec.convert(load_host_raw(Path(path), strays="ignore"), HostConfig, strict=False)


def assemble(host: dict, core: dict, plugins: dict[str, Any]) -> NexusConfig:
    """Merge the host mapping, the ``core`` document and the plugin documents.

    The host and core keys are disjoint, so ``global`` and ``orchestrator`` merge key by
    key. Plugin documents are checked against their manifests too.

    Args:
        host: The validated host keys from ``config.yaml``.
        core: The ``core`` document's value.
        plugins: Plugin id to its document's value.

    Raises:
        ConfigError: The merged config doesn't validate.
    """
    merged: dict[str, Any] = dict(core)
    for key, value in host.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = {**current, **value}
        else:
            merged[key] = value
    if plugins:
        merged["plugins"] = plugins
    try:
        config = msgspec.convert(merged, NexusConfig, strict=False)
        validate_plugins(config.plugins, load_manifests())
    except msgspec.ValidationError as e:
        raise ConfigError(f"Validation error in the stored config: {e}") from None
    except (ValueError, PluginManifestError) as e:
        raise ConfigError(f"Validation error in the stored config: {e}") from None
    return config


def _reject_removed_sections(path: Path, data: object) -> None:
    """Fail on the 070 ``tools``/``auth`` sections, then on any key in ``REMOVED_KEYS``."""
    if not isinstance(data, dict):
        return
    present = [name for name in _REMOVED_SECTIONS if name in data]
    if present:
        names = " and ".join(f"'{name}'" for name in present)
        noun = "sections were" if len(present) > 1 else "section was"
        raise ConfigError(
            f"{path}: the {names} {noun} replaced by 'plugins'. "
            "Start `archie serve`: importing the file into archie.db converts it."
        )
    removed = find_removed(data)
    if removed:
        noun = "removed keys" if len(removed) > 1 else "removed key"
        listed = "; ".join(f"'{key}' ({replacement})" for key, replacement in removed)
        raise ConfigError(
            f"{path}: {noun}: {listed}. Start `archie serve`: importing the file into "
            "archie.db converts it."
        )


def parse_nexus_config(raw: object, path: Path) -> NexusConfig:
    """Validate a parsed whole-file mapping (the pre-import format) as ``NexusConfig``.

    Raises:
        ConfigError: A removed section or key, or a validation error, naming ``path``.
    """
    _reject_removed_sections(path, raw)
    try:
        config = msgspec.convert(raw, NexusConfig, strict=False)
    except msgspec.ValidationError as e:
        raise ConfigError(f"Validation error in {path}: {e}") from None
    try:
        validate_plugins(config.plugins, load_manifests())
    except (ValueError, PluginManifestError) as e:
        raise ConfigError(f"Validation error in {path}: {e}") from None
    return config


def _load(path: Path) -> NexusConfig:
    return parse_nexus_config(read_yaml(path), path)


def load_nexus_config(path: Path | None = None) -> NexusConfig:
    """Load the application config.

    Args:
        path: Explicit config file path. If given and missing, raises ConfigError.
            If None, resolves to <ARCHIE_HOME_DIR>/config.yaml. If that file
            doesn't exist, returns all defaults (no error).

    Returns:
        Validated NexusConfig instance.

    Raises:
        ConfigError: On explicit path missing, malformed YAML, validation failure,
            a removed ``tools``/``auth`` section, or a key in ``REMOVED_KEYS``.
    """
    if path is not None:
        return _load(Path(path))

    guard_host_files("load_nexus_config")
    default_path = home_dir() / "config.yaml"
    if not default_path.exists():
        return NexusConfig()

    return _load(default_path)


def expand_workspace_root(config: NexusConfig | HostConfig) -> Path:
    """Expand the workspace_root path (tilde expansion)."""
    return Path(config.global_.workspace_root).expanduser()
