"""Tests for keys removed when the config schema was settled (plan 122, GitHub #99).

The load error names each removed key and its replacement; ``archie config migrate`` drops
them with a note and leaves a file that loads.
"""

import sqlite3
from pathlib import Path

import pytest
import yaml
from archie_cli.cli import main
from archie_orchestrator.credential_store import adopt_client_ids
from archie_orchestrator.store import db_path
from archie_shared.config import ConfigError, home_dir
from archie_shared.removed_keys import find_removed, strip_removed
from archie_shared.schemas import load_nexus_config
from click.testing import CliRunner


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def _migrate(path: Path):
    return CliRunner().invoke(main, ["config", "migrate", "--path", str(path)])


# --- find_removed and strip_removed -----------------------------------------------


def test_nothing_removed_is_unchanged():
    raw = {"global": {"model": "m"}, "orchestrator": {"profiles": {}}}
    assert find_removed(raw) == []
    result = strip_removed(raw)
    assert (result.data, result.changed, result.notes) == (raw, False, [])


def test_non_mapping_sections_are_ignored():
    assert find_removed({"orchestrator": None, "plugins": ["x"]}) == []


def test_strip_does_not_modify_its_input():
    raw = {"orchestrator": {"title_model": "m", "user_session_days": 7}}
    result = strip_removed(raw)
    assert raw == {"orchestrator": {"title_model": "m", "user_session_days": 7}}
    assert result.data == {"orchestrator": {"user_session_days": 7}}
    assert result.changed


# --- orchestrator.title_model -------------------------------------------------------


def test_title_model_fails_to_load_naming_the_light_tiers(tmp_path):
    path = _write(tmp_path, "orchestrator:\n  title_model: kiro\n")
    with pytest.raises(ConfigError) as exc:
        load_nexus_config(path)
    message = str(exc.value)
    assert message.startswith(f"{path}: removed key: 'orchestrator.title_model' (")
    assert "agent.subagents.native.light or agent.subagents.kiro.light" in message
    assert message.endswith("Run `archie config migrate` to convert this file.")


@pytest.mark.parametrize(
    ("value", "note"),
    [
        ("kiro", "removed orchestrator.title_model (kiro): titles use the session backend's"),
        (None, "removed orchestrator.title_model (null): titles are always on now"),
    ],
)
def test_migrate_drops_title_model_with_a_note(tmp_path, value, note):
    path = _write(
        tmp_path,
        yaml.safe_dump({"orchestrator": {"title_model": value, "user_session_days": 7}}),
    )

    result = _migrate(path)

    assert result.exit_code == 0, result.output
    assert note in result.output
    assert yaml.safe_load(path.read_text()) == {"orchestrator": {"user_session_days": 7}}
    assert load_nexus_config(path).orchestrator.user_session_days == 7
    again = _migrate(path)
    assert f"{path} is already migrated." in again.output


# --- agent.compaction.model ---------------------------------------------------------


def test_compaction_model_fails_to_load(tmp_path):
    path = _write(tmp_path, "agent:\n  compaction:\n    model: m\n    percent: 70\n")
    with pytest.raises(
        ConfigError,
        match=r"'agent\.compaction\.model' \(compaction uses agent\.subagents\.native\.light\)",
    ):
        load_nexus_config(path)


def test_migrate_drops_compaction_model_and_keeps_its_section(tmp_path):
    path = _write(tmp_path, "agent:\n  compaction:\n    model: m\n    percent: 70\n")

    result = _migrate(path)

    assert result.exit_code == 0, result.output
    assert "removed agent.compaction.model (m): compaction uses agent.subagents.native.light" in (
        result.output
    )
    assert load_nexus_config(path).agent.compaction.percent == 70


def test_several_removed_keys_are_listed_in_one_error(tmp_path):
    path = _write(
        tmp_path, "agent:\n  compaction:\n    model: m\norchestrator:\n  title_model: t\n"
    )
    with pytest.raises(ConfigError) as exc:
        load_nexus_config(path)
    message = str(exc.value)
    assert message.startswith(f"{path}: removed keys: 'agent.compaction.model' (")
    assert "; 'orchestrator.title_model' (" in message


# --- plugins.<id>.auth --------------------------------------------------------------


def _clients(home: Path) -> dict[str, tuple[str, str | None]]:
    """The ``oauth_clients`` rows of the ``archie.db`` in ``home``."""
    db = db_path(home)
    if not db.exists():
        return {}
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT provider, client_id, secret FROM oauth_clients").fetchall()
    return {provider: (client_id, secret) for provider, client_id, secret in rows}


def test_plugin_auth_fails_to_load(tmp_path):
    path = _write(tmp_path, "plugins:\n  google:\n    auth: {client_id: c}\n")
    with pytest.raises(ConfigError) as exc:
        load_nexus_config(path)
    assert "'plugins.google.auth' (credential settings come from the plugin's manifest" in str(
        exc.value
    )


def test_migrate_moves_client_ids_into_oauth_clients(tmp_path):
    path = _write(
        tmp_path,
        "plugins:\n"
        "  google:\n    auth: {client_id: g-client, scopes: [s]}\n    enabled: true\n"
        "  slack:\n    auth: {client_id: s-client}\n",
    )

    result = _migrate(path)

    assert result.exit_code == 0, result.output
    assert _clients(tmp_path) == {"google": ("g-client", None), "slack": ("s-client", None)}
    assert not db_path(home_dir()).exists()  # the db next to the file, not ARCHIE_HOME_DIR's
    assert "removed plugins.google.auth (scopes): credential settings come from" in result.output
    db = db_path(tmp_path)
    assert f"moved plugins.google.auth.client_id into {db} as the google OAuth client" in (
        result.output
    )
    assert f"moved plugins.slack.auth.client_id into {db}" in result.output
    assert yaml.safe_load(path.read_text()) == {
        "plugins": {"google": {"enabled": True}, "slack": {}}
    }
    load_nexus_config(path)
    again = _migrate(path)
    assert f"{path} is already migrated." in again.output


def test_migrate_keeps_an_existing_oauth_client(tmp_path):
    from tests.credential_fakes import credential_store

    credential_store(tmp_path).put_oauth_client("google", "admin-client", "admin-secret")
    credential_store(tmp_path).put_oauth_client("slack", "s-client", None)
    path = _write(
        tmp_path,
        "plugins:\n  google:\n    auth: {client_id: g-client}\n"
        "  slack:\n    auth: {client_id: s-client}\n",
    )

    result = _migrate(path)

    assert result.exit_code == 0, result.output
    clients = _clients(tmp_path)
    assert clients["google"][0] == "admin-client" and clients["google"][1] is not None
    assert (
        f"kept the google OAuth client in {db_path(tmp_path)}, whose client ID differs"
        in result.output
    )
    assert f"the slack OAuth client in {db_path(tmp_path)} already has it" in result.output


def test_adopt_client_ids_skips_dynamic_and_unknown_providers():
    db = db_path(home_dir())
    outcomes = adopt_client_ids(db, {"notion": "n", "datadog": "d", "nosuch": "x"})
    assert outcomes == {"notion": "dynamic", "datadog": "static", "nosuch": "unknown"}
    assert not db.exists()  # nothing to store, so the database isn't created


def test_migrate_drops_a_dynamic_providers_client_id_with_a_note(tmp_path):
    path = _write(tmp_path, "plugins:\n  notion:\n    auth: {client_id: n}\n")
    result = _migrate(path)
    assert result.exit_code == 0, result.output
    assert "removed plugins.notion.auth.client_id: notion registers its OAuth client itself" in (
        result.output
    )
    assert _clients(tmp_path) == {}


def test_migrate_moves_a_070_era_auth_provider_client_id(tmp_path):
    """The 070 step writes plugins.<id>.auth; the 122 step then moves its client_id."""
    path = _write(tmp_path, "auth:\n  providers:\n    slack: {client_id: '111.222'}\n")
    result = _migrate(path)
    assert result.exit_code == 0, result.output
    assert _clients(tmp_path) == {"slack": ("111.222", None)}
    assert yaml.safe_load(path.read_text()) == {"plugins": {"slack": {}}}


def test_a_database_failure_writes_nothing(tmp_path, monkeypatch):
    import archie_orchestrator.credential_store as credential_store_module

    def broken(db, client_ids):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(credential_store_module, "adopt_client_ids", broken)
    path = _write(tmp_path, "plugins:\n  slack:\n    auth: {client_id: s}\n")
    original = path.read_bytes()

    result = _migrate(path)

    assert result.exit_code == 1
    assert "Cannot store the OAuth client IDs in" in result.output
    assert "database is locked" in result.output
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


# --- cli and web --------------------------------------------------------------------


@pytest.mark.parametrize("section", ["cli", "web"])
def test_empty_sections_fail_to_load_and_migrate_removes_them(tmp_path, section):
    path = _write(tmp_path, f"{section}: {{}}\nglobal:\n  region: eu-west-2\n")
    with pytest.raises(ConfigError, match=rf"removed key: '{section}' \(it had no settings\)"):
        load_nexus_config(path)

    result = _migrate(path)

    assert result.exit_code == 0, result.output
    assert f"removed {section}" in result.output
    assert load_nexus_config(path).global_.region == "eu-west-2"
