"""The legacy credential file, read only to import it into ``archie.db`` (plan 101 D18, D19).

Credentials live encrypted in ``archie.db`` (``archie_orchestrator.credential_store``).
An install from before that keeps them in ``<ARCHIE_HOME_DIR>/credentials.yaml``: a YAML
dict keyed by service name, each value a flat field dict. Setting up the credentials key
imports the file and deletes it; nothing writes it any more.
"""

import stat
import sys
from pathlib import Path

import yaml

from archie_shared.config import guard_host_files, home_dir


def store_path() -> Path:
    """Resolve the legacy credential file's path.

    Raises:
        HostFileAccessError: In an agent container (plan 090), so every store read and
            write fails loudly there.
    """
    guard_host_files("store_path")
    return home_dir() / "credentials.yaml"


def load_store() -> dict[str, dict]:
    """Load the legacy credential file from disk.

    Returns:
        Dict mapping service names to their field dicts.
        Missing file or empty YAML → empty dict.

    Warns to stderr if file permissions are broader than 0600.
    """
    path = store_path()
    if not path.exists():
        return {}

    # Check permissions
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(
            f"Warning: {path} has permissions {oct(mode)} — expected 0600",
            file=sys.stderr,
        )

    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        raise ValueError(f"Invalid YAML in {path}: {e}") from None

    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(
            f"Credential store {path} must be a YAML mapping, got {type(raw).__name__}"
        )

    return raw
