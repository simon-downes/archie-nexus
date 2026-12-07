"""Configuration framework — generic YAML loader with msgspec validation.

Provides:
- home_dir(): resolve ARCHIE_HOME_DIR (default ~/.nexus)
- persona_dir(): resolve ARCHIE_PERSONA_DIR (repo-tracked skills + prompts)
- plugins_dir(): resolve ARCHIE_PLUGINS_DIR (repo-tracked plugins)
- read_yaml(): parse a YAML file (empty is ``{}``)
- load_config(): load YAML file and validate against a msgspec Struct schema
- ConfigError: custom exception for all config-related failures
- guard_host_files(): fail loudly when an agent container reads the host's config or
  credential files (plan 090)
"""

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import msgspec
import yaml

# Repo root, computed relative to this file:
# shared/src/archie_shared/config.py -> parents[3] == repo root.
_REPO_ROOT = Path(__file__).resolve().parents[3]

AGENT_CONTAINER_ENV = "ARCHIE_AGENT_CONTAINER"
"""Set to ``1`` by the orchestrator in every agent container (plan 090). Agent containers
get config and credentials from the orchestrator, never from the host files."""


class ConfigError(Exception):
    """Raised on config load failures (missing file, bad YAML, validation)."""


class HostFileAccessError(RuntimeError):
    """A host config or credential file was read inside an agent container (plan 090)."""


_SHARED_DIR = str(Path(__file__).resolve().parent)


def _caller() -> str:
    """``file:line`` of the first frame outside ``archie_shared``."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename.startswith(_SHARED_DIR):
        frame = frame.f_back
    return "unknown" if frame is None else f"{frame.f_code.co_filename}:{frame.f_lineno}"


def guard_host_files(reader: str) -> None:
    """Raise if this process is in an agent container (``ARCHIE_AGENT_CONTAINER=1``).

    Agent containers get config and credentials from the orchestrator through
    ``archie_agent.host_config``; the host files may still be mounted, so a missed call
    site would otherwise keep working silently.

    Args:
        reader: The guarded function, named in the error.

    Raises:
        HostFileAccessError: Naming ``reader``, its first caller outside ``archie_shared``
            and the replacement.
    """
    if os.environ.get(AGENT_CONTAINER_ENV) != "1":
        return
    raise HostFileAccessError(
        f"{reader}() reads the host's files, which agent containers must not use "
        f"(called from {_caller()}); use archie_agent.host_config instead"
    )


def home_dir() -> Path:
    """Resolve the archie home directory (user data: config, creds, sessions, brain).

    Reads ARCHIE_HOME_DIR env var, defaults to ~/.nexus. Expands user home.
    """
    raw = os.environ.get("ARCHIE_HOME_DIR", "~/.nexus")
    return Path(raw).expanduser()


def persona_dir() -> Path:
    """Resolve the persona directory (repo-tracked skills + prompt files).

    Reads ARCHIE_PERSONA_DIR env var. On the host this defaults to
    ``<repo_root>/persona``; inside the container the orchestrator sets the env
    var to the mounted path (``/opt/archie/persona``). The directory is mounted
    read-write so agent sessions can evolve skills and prompts, with git as the
    review/rollback mechanism. Distinct from home_dir() — persona is shipped,
    evolvable content, not per-user data.
    """
    raw = os.environ.get("ARCHIE_PERSONA_DIR")
    if raw:
        return Path(raw).expanduser()
    return _REPO_ROOT / "persona"


def plugins_dir() -> Path:
    """Resolve the plugins directory (repo-tracked ``plugins/<id>/`` packages).

    Reads ARCHIE_PLUGINS_DIR env var. On the host this defaults to
    ``<repo_root>/plugins``; inside the container the orchestrator sets the env
    var to the mounted path (``/opt/archie/plugins``).
    """
    raw = os.environ.get("ARCHIE_PLUGINS_DIR")
    if raw:
        return Path(raw).expanduser()
    return _REPO_ROOT / "plugins"


def read_yaml(path: str | Path) -> Any:
    """Parse a YAML file; an empty file is ``{}``.

    Raises:
        ConfigError: On a missing or unreadable file, or malformed YAML.
    """
    path = Path(path)
    try:
        raw_text = path.read_text()
    except FileNotFoundError:
        raise ConfigError(f"Config file not found: {path}") from None
    except OSError as e:
        raise ConfigError(f"Cannot read config file {path}: {e}") from None

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}") from None

    # Empty file (YAML loads as None) → treat as empty mapping
    return {} if data is None else data


def load_config[T](
    path: str | Path, schema: type[T], *, raw_check: Callable[[Any], None] | None = None
) -> T:
    """Load a YAML file and validate against a msgspec Struct schema.

    Args:
        path: Path to the YAML file.
        schema: A msgspec Struct type (or dict type) to validate against.
        raw_check: Optional callback run on the parsed YAML before conversion;
            it may raise ConfigError to reject the file.

    Returns:
        A validated instance of the schema type.

    Raises:
        ConfigError: On missing file, malformed YAML, or validation failure.
    """
    path = Path(path)
    data = read_yaml(path)

    if raw_check is not None:
        raw_check(data)

    try:
        return msgspec.convert(data, schema, strict=False)
    except msgspec.ValidationError as e:
        raise ConfigError(f"Validation error in {path}: {e}") from None
