"""Config CLI commands.

Commands:
- archie config migrate: rewrite old ``tools:``/``auth:`` sections into ``plugins:`` (070)
  and drop the keys removed when the schema was settled (122)
"""

import os
import shutil
import sqlite3
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import click
import yaml
from archie_shared.config import ConfigError, home_dir
from archie_shared.plugins.migrate import MigrationError, migrate_config
from archie_shared.removed_keys import strip_removed


@click.group()
def config():
    """Manage the Nexus config file."""


def _backup_path(path: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = path.with_name(f"{path.name}.bak-{stamp}")
    candidate = base
    n = 0
    while candidate.exists():
        n += 1
        candidate = base.with_name(f"{base.name}-{n}")
    return candidate


_ADOPTION_NOTES = {
    "stored": "moved {key} into {db} as the {pid} OAuth client",
    "same": "removed {key}: the {pid} OAuth client in {db} already has it",
    "kept": "removed {key}: kept the {pid} OAuth client in {db}, whose client ID differs",
    "dynamic": "removed {key}: {pid} registers its OAuth client itself",
    "static": "removed {key}: {pid} doesn't use OAuth",
    "unknown": "removed {key}: there is no {pid} provider",
}


def _adopt_client_ids(home: Path, client_ids: dict[str, str]) -> list[str]:
    """Store dropped ``plugins.<id>.auth.client_id`` values in ``oauth_clients`` (plan 122).

    The database is the ``archie.db`` next to the config file, as in an Archie home.

    Returns:
        One note per client ID.

    Raises:
        click.ClickException: ``archie.db`` can't be written; the caller writes nothing.
    """
    if not client_ids:
        return []
    from archie_orchestrator.credential_store import adopt_client_ids
    from archie_orchestrator.store import db_path

    db = db_path(home)
    try:
        outcomes = adopt_client_ids(db, client_ids)
    except (sqlite3.Error, OSError, RuntimeError) as e:
        raise click.ClickException(
            f"Cannot store the OAuth client IDs in {db}, nothing written: {e}"
        ) from None
    return [
        _ADOPTION_NOTES[outcome].format(key=f"plugins.{pid}.auth.client_id", pid=pid, db=db)
        for pid, outcome in outcomes.items()
    ]


@config.command()
@click.option(
    "--path",
    "path_opt",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Config file to migrate (default: <ARCHIE_HOME_DIR>/config.yaml).",
)
def migrate(path_opt: Path | None):
    """Convert an old config file to the current schema.

    Moves old 'tools' and 'auth' sections into 'plugins', then removes keys that are no
    longer config, printing a note for each. Writes a timestamped backup next to the
    file. Running it again is a no-op.
    """
    path = path_opt if path_opt is not None else home_dir() / "config.yaml"
    if not path.exists():
        click.echo(f"No config file at {path}; nothing to migrate.")
        return

    original = path.read_bytes()
    try:
        raw = yaml.safe_load(original)
    except yaml.YAMLError as e:
        raise click.ClickException(f"Invalid YAML in {path}: {e}") from None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise click.ClickException(f"{path}: top level must be a mapping")

    try:
        result = migrate_config(raw)
    except MigrationError as e:
        raise click.ClickException(f"{path}: {e}") from None
    stripped = strip_removed(result.data)
    if not result.changed and not stripped.changed:
        click.echo(f"{path} is already migrated.")
        return

    text = yaml.safe_dump(stripped.data, sort_keys=False, default_flow_style=False)
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        from archie_shared.schemas import load_nexus_config

        try:
            load_nexus_config(tmp)
        except ConfigError as e:
            detail = str(e).replace(str(tmp), str(path))
            raise click.ClickException(
                f"Migrated config for {path} is invalid, nothing written: {detail}"
            ) from None
        adopted = _adopt_client_ids(path.parent, stripped.client_ids)
        os.chmod(tmp, mode)
        backup = _backup_path(path)
        shutil.copy2(path, backup)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

    for note in [*result.notes, *stripped.notes, *adopted]:
        click.echo(note)
    click.echo(f"Migrated {path}; backup at {backup}.")
