"""Tests for keys removed when the config schema was settled (plan 122, GitHub #99).

The load error names each removed key and its replacement; the import into archie.db drops
them with a note and leaves a file that loads.
"""

import sqlite3
from pathlib import Path

import pytest
import yaml
from archie_orchestrator import config_store
from archie_orchestrator.config_source import ConfigSource
from archie_orchestrator.credential_store import adopt_client_ids
from archie_orchestrator.store import db_path, migrate
from archie_shared.config import ConfigError, home_dir
from archie_shared.plugins.manifest import load_manifests
from archie_shared.removed_keys import find_removed, strip_removed
from archie_shared.schemas import load_nexus_config


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def _import(path: Path) -> config_store.ImportResult:
    """Import ``path`` into the ``archie.db`` next to it, as ``archie serve`` does."""
    migrate(db_path(path.parent))
    result = config_store.import_config(path.parent)
    assert result is not None
    return result


def _notes(result: config_store.ImportResult) -> str:
    return "\n".join(result.notes)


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
    assert message.endswith("Start `archie serve`: importing the file into archie.db converts it.")


@pytest.mark.parametrize(
    ("value", "note"),
    [
        ("kiro", "removed orchestrator.title_model (kiro): titles use the session backend's"),
        (None, "removed orchestrator.title_model (null): titles are always on now"),
    ],
)
def test_import_drops_title_model_with_a_note(tmp_path, value, note):
    path = _write(
        tmp_path,
        yaml.safe_dump({"orchestrator": {"title_model": value, "user_session_days": 7}}),
    )

    result = _import(path)

    assert note in _notes(result)
    assert ConfigSource(tmp_path).get().orchestrator.user_session_days == 7
    assert config_store.import_config(tmp_path) is None


# --- agent.compaction.model ---------------------------------------------------------


def test_compaction_model_fails_to_load(tmp_path):
    path = _write(tmp_path, "agent:\n  compaction:\n    model: m\n    percent: 70\n")
    with pytest.raises(
        ConfigError,
        match=r"'agent\.compaction\.model' \(compaction uses agent\.subagents\.native\.light\)",
    ):
        load_nexus_config(path)


def test_import_drops_compaction_model_and_keeps_its_section(tmp_path):
    path = _write(tmp_path, "agent:\n  compaction:\n    model: m\n    percent: 70\n")

    result = _import(path)

    assert "removed agent.compaction.model (m): compaction uses agent.subagents.native.light" in (
        _notes(result)
    )
    assert ConfigSource(tmp_path).get().agent.compaction.percent == 70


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


def test_import_moves_client_ids_into_oauth_clients(tmp_path):
    path = _write(
        tmp_path,
        "plugins:\n"
        "  google:\n    auth: {client_id: g-client, scopes: [s]}\n    enabled: true\n"
        "  slack:\n    auth: {client_id: s-client}\n",
    )

    result = _import(path)

    assert _clients(tmp_path) == {"google": ("g-client", None), "slack": ("s-client", None)}
    assert not db_path(home_dir()).exists()  # the given home's db, not ARCHIE_HOME_DIR's
    notes = _notes(result)
    assert "removed plugins.google.auth (scopes): credential settings come from" in notes
    assert "moved plugins.google.auth.client_id into archie.db as the google OAuth client" in notes
    assert "moved plugins.slack.auth.client_id into archie.db" in notes
    documents = config_store.read_documents(db_path(tmp_path))
    assert documents["plugin:google"].value == {"enabled": True}
    assert documents["plugin:slack"].value == {"enabled": True}
    assert yaml.safe_load(path.read_text()) is None  # only the header comment is left


def test_import_keeps_an_existing_oauth_client(tmp_path):
    from tests.credential_fakes import credential_store

    credential_store(tmp_path).put_oauth_client("google", "admin-client", "admin-secret")
    credential_store(tmp_path).put_oauth_client("slack", "s-client", None)
    path = _write(
        tmp_path,
        "plugins:\n  google:\n    auth: {client_id: g-client}\n"
        "  slack:\n    auth: {client_id: s-client}\n",
    )

    result = _import(path)

    clients = _clients(tmp_path)
    assert clients["google"][0] == "admin-client" and clients["google"][1] is not None
    assert "kept the google OAuth client in archie.db, whose client ID differs" in _notes(result)
    assert "the slack OAuth client in archie.db already has it" in _notes(result)


def test_adopt_client_ids_skips_dynamic_and_unknown_providers():
    db = db_path(home_dir())
    outcomes = adopt_client_ids(db, {"notion": "n", "datadog": "d", "nosuch": "x"})
    assert outcomes == {"notion": "dynamic", "datadog": "static", "nosuch": "unknown"}
    assert not db.exists()  # nothing to store, so the database isn't created


def test_import_drops_a_dynamic_providers_client_id_with_a_note(tmp_path):
    path = _write(tmp_path, "plugins:\n  notion:\n    auth: {client_id: n}\n")
    result = _import(path)
    assert "removed plugins.notion.auth.client_id: notion registers its OAuth client itself" in (
        _notes(result)
    )
    assert _clients(tmp_path) == {}


def test_import_moves_a_070_era_auth_provider_client_id(tmp_path):
    """The 070 step writes plugins.<id>.auth; the 122 step then moves its client_id."""
    path = _write(tmp_path, "auth:\n  providers:\n    slack: {client_id: '111.222'}\n")
    _import(path)
    assert _clients(tmp_path) == {"slack": ("111.222", None)}
    assert config_store.read_documents(db_path(tmp_path))["plugin:slack"].value == {"enabled": True}


def test_a_client_id_failure_stores_no_documents(tmp_path, monkeypatch):
    def broken(db, client_ids):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(config_store, "adopt_client_ids", broken)
    path = _write(tmp_path, "plugins:\n  slack:\n    auth: {client_id: s}\n")
    original = path.read_bytes()
    migrate(db_path(tmp_path))

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        config_store.import_config(tmp_path)

    assert path.read_bytes() == original
    assert config_store.read_documents(db_path(tmp_path)) == {}


# --- cli and web --------------------------------------------------------------------


@pytest.mark.parametrize("section", ["cli", "web"])
def test_empty_sections_fail_to_load_and_the_import_removes_them(tmp_path, section):
    path = _write(tmp_path, f"{section}: {{}}\nglobal:\n  region: eu-west-2\n")
    with pytest.raises(ConfigError, match=rf"removed key: '{section}' \(it had no settings\)"):
        load_nexus_config(path)

    result = _import(path)

    assert f"removed {section}" in _notes(result)
    assert ConfigSource(tmp_path).get().global_.region == "eu-west-2"


# --- plugins.kiro and plugins.openai (core providers since plan 126) ---------------


@pytest.mark.parametrize("provider", ["kiro", "openai"])
def test_a_kiro_or_openai_plugin_section_fails_to_load(tmp_path, provider):
    path = _write(tmp_path, f"plugins:\n  {provider}:\n    enabled: false\n")
    with pytest.raises(
        ConfigError, match=rf"'plugins\.{provider}' \({provider} is a core provider"
    ):
        load_nexus_config(path)


def test_import_drops_the_kiro_and_openai_plugins_with_a_note(tmp_path):
    path = _write(
        tmp_path,
        "plugins:\n  openai:\n    enabled: false\n  kiro: {}\n"
        "  datadog:\n    settings: {site: us5.datadoghq.com}\n",
    )

    result = _import(path)

    notes = _notes(result)
    assert "removed plugins.openai: it is a core provider now, set on Settings › Providers" in notes
    assert "removed plugins.kiro: it is a core provider now" in notes
    assert result.documents == ("core", *(f"plugin:{pid}" for pid in sorted(load_manifests())))
    assert "plugin:kiro" not in result.documents and "plugin:openai" not in result.documents
    assert ConfigSource(tmp_path).get().plugins["datadog"].settings == {"site": "us5.datadoghq.com"}


def test_import_drops_a_070_era_openai_auth_provider(tmp_path):
    path = _write(tmp_path, "auth:\n  providers:\n    openai:\n      enabled: true\n")

    result = _import(path)

    assert "plugin:openai" not in result.documents
