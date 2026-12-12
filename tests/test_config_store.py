"""Config documents in archie.db: the one-time import and the live config (plan 125)."""

import json
import os
import sqlite3
from contextlib import closing

import msgspec
import pytest
import yaml
from archie_orchestrator import config_store
from archie_orchestrator.app import app, lifespan
from archie_orchestrator.config_source import ConfigSource, config_source
from archie_orchestrator.store import db_path, migrate
from archie_shared.config import ConfigError, home_dir
from archie_shared.plugins.manifest import load_manifests
from archie_shared.schemas import CoreConfig, NexusConfig, load_host_config, load_nexus_config

from tests.session_fakes import FakeRuntime, use_runtime

FULL = """\
global:
  backend: kiro
  model: bedrock-claude-sonnet-5-5
  workspace_root: ~/projects
  region: us-east-1
  scratch_workspace: scratch
agent:
  turn_cost_limit: 12.5
  compaction: {percent: 90}
orchestrator:
  profiles:
    default: {host: 127.0.0.1, port: 7700}
  user_session_days: 7
mounts:
  - ~/.gitconfig
kiro:
  default_model: claude-sonnet-5.5
plugins:
  datadog:
    settings: {site: us5.datadoghq.com}
  scalr:
    enabled: false
"""


def _home():
    return home_dir()


def _write(text: str) -> None:
    path = _home() / "config.yaml"
    path.write_text(text)
    st = path.stat()  # a later mtime, so back-to-back writes are never seen as unchanged
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


def _migrated():
    db = db_path(_home())
    migrate(db)
    return db


def _plugins_enabled_by_default(text: str):
    """The config an old file meant: every plugin on unless it says otherwise (plan 127)."""
    raw = yaml.safe_load(text) or {}
    plugins = raw.setdefault("plugins", {})
    for pid in load_manifests():
        plugins.setdefault(pid, {}).setdefault("enabled", True)
    path = _home() / "expected.yaml"
    path.write_text(yaml.safe_dump(raw))
    return load_nexus_config(path)


def _rows(sql: str):
    with closing(sqlite3.connect(db_path(_home()))) as conn:
        return conn.execute(sql).fetchall()


# --- Migration 7 ---


def test_migration_7_adds_config_tables_and_hints_column():
    db = _migrated()
    with closing(sqlite3.connect(db)) as conn:
        config = [row[1] for row in conn.execute("PRAGMA table_info(config)")]
        history = [row[1] for row in conn.execute("PRAGMA table_info(config_history)")]
        credentials = [row[1] for row in conn.execute("PRAGMA table_info(credentials)")]
    assert config == ["document", "value", "revision", "updated_at", "updated_by"]
    assert history == [
        "history_id",
        "document",
        "revision",
        "old_value",
        "new_value",
        "user_id",
        "username",
        "changed_at",
    ]
    assert "hints" in credentials


# --- The import ---


def test_import_moves_database_keys_and_keeps_host_keys():
    _write(FULL)
    before = _plugins_enabled_by_default(FULL)
    original = (_home() / "config.yaml").read_text()
    _migrated()

    result = config_store.import_config(_home())

    assert result is not None
    assert result.documents == ("core", *(f"plugin:{pid}" for pid in sorted(load_manifests())))
    assert result.backup is not None and result.backup.read_text() == original
    host = yaml.safe_load((_home() / "config.yaml").read_text())
    assert host == {
        "global": {"workspace_root": "~/projects"},
        "orchestrator": {"profiles": {"default": {"host": "127.0.0.1", "port": 7700}}},
        "mounts": ["~/.gitconfig"],
    }
    documents = config_store.read_documents(db_path(_home()))
    assert documents["core"].value == {
        "global": {
            "backend": "kiro",
            "model": "bedrock-claude-sonnet-5-5",
            "region": "us-east-1",
            "scratch_workspace": "scratch",
        },
        "agent": {"turn_cost_limit": 12.5, "compaction": {"percent": 90}},
        "orchestrator": {"user_session_days": 7},
        "kiro": {"default_model": "claude-sonnet-5.5"},
    }
    assert documents["plugin:scalr"].value == {"enabled": False}
    assert documents["plugin:datadog"].value == {
        "enabled": True,
        "settings": {"site": "us5.datadoghq.com"},
    }
    assert documents["plugin:jira"].value == {"enabled": True}
    assert {d.revision for d in documents.values()} == {1}
    assert {d.updated_by for d in documents.values()} == {None}
    assert ConfigSource().get() == before


def test_import_records_history_without_a_user():
    _write(FULL)
    _migrated()
    config_store.import_config(_home())
    rows = _rows(
        "SELECT document, revision, old_value, new_value, user_id, username "
        "FROM config_history ORDER BY document"
    )
    assert [(r[0], r[1], r[2], r[4], r[5]) for r in rows] == [
        (document, 1, None, None, None)
        for document in ("core", *(f"plugin:{pid}" for pid in sorted(load_manifests())))
    ]
    datadog = next(r for r in rows if r[0] == "plugin:datadog")
    assert json.loads(datadog[3]) == {"enabled": True, "settings": {"site": "us5.datadoghq.com"}}


def test_import_runs_once():
    _write(FULL)
    _migrated()
    assert config_store.import_config(_home()) is not None
    backups = sorted(_home().glob("config.yaml.bak-*"))
    assert config_store.import_config(_home()) is None
    assert sorted(_home().glob("config.yaml.bak-*")) == backups
    assert {d.revision for d in config_store.read_documents(db_path(_home())).values()} == {1}


def test_import_without_a_file_stores_an_empty_core_document():
    _migrated()
    result = config_store.import_config(_home())
    assert result is not None and result.documents == ("core",) and result.backup is None
    assert config_store.read_documents(db_path(_home()))["core"].value == {}
    assert not (_home() / "config.yaml").exists()


def test_import_of_an_empty_file():
    _write("")
    _migrated()
    result = config_store.import_config(_home())
    assert result is not None
    assert result.documents == ("core", *(f"plugin:{pid}" for pid in sorted(load_manifests())))
    assert yaml.safe_load((_home() / "config.yaml").read_text()) is None


def test_import_keeps_the_file_mode():
    _write(FULL)
    (_home() / "config.yaml").chmod(0o640)
    _migrated()
    config_store.import_config(_home())
    assert (_home() / "config.yaml").stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize(
    "text",
    ["agent: {turn_cost_limit: lots}\n", "plugins:\n  nope: {}\n", "global: [\n", "- a list\n"],
)
def test_invalid_file_fails_the_import_and_writes_nothing(text):
    _write(text)
    _migrated()
    with pytest.raises(ConfigError):
        config_store.import_config(_home())
    assert (_home() / "config.yaml").read_text() == text
    assert not list(_home().glob("config.yaml.bak-*"))
    assert config_store.read_documents(db_path(_home())) == {}


def test_normalize_types_given_keys_and_adds_no_defaults():
    from archie_shared.schemas import CoreConfig

    value = {"agent": {"turn_cost_limit": "5", "compaction": {}}, "global": {"region": "x"}}
    assert config_store.normalize(value, CoreConfig) == {
        "agent": {"turn_cost_limit": 5.0, "compaction": {}},
        "global": {"region": "x"},
    }
    with pytest.raises(msgspec.ValidationError):
        config_store.normalize({"agent": {"bogus": 1}}, CoreConfig)


# --- The live config after the import ---


def _imported(text: str = FULL) -> None:
    _write(text)
    _migrated()
    config_store.import_config(_home())


def test_before_the_import_the_whole_file_is_the_config():
    _write(FULL)
    _migrated()  # tables exist, no core row yet
    assert ConfigSource().get() == load_nexus_config()


def test_without_a_database_the_whole_file_is_the_config():
    _write(FULL)
    assert ConfigSource().get().agent.turn_cost_limit == 12.5
    assert not db_path(_home()).exists()


def test_a_stored_document_applies_on_the_next_get():
    _imported()
    source = ConfigSource()
    assert source.get().agent.turn_cost_limit == 12.5
    db = db_path(_home())
    with config_store._transaction(db) as conn:
        old = config_store.read_document(db, "core")
        value = {**old.value, "agent": {"turn_cost_limit": 3.0}}
        config_store._write(conn, "core", value, old=old, user_id=None, username=None)
    assert source.get().agent.turn_cost_limit == 3.0
    assert source.get().agent.compaction.percent == 80  # the default again


def test_a_host_key_edit_applies_on_the_next_get():
    _imported()
    source = ConfigSource()
    assert source.get().global_.workspace_root == "~/projects"
    _write("global:\n  workspace_root: ~/elsewhere\n")
    config = source.get()
    assert config.global_.workspace_root == "~/elsewhere"
    assert config.global_.model == "bedrock-claude-sonnet-5-5"  # still from the database


@pytest.mark.parametrize(
    ("text", "key", "page"),
    [
        ("agent: {turn_cost_limit: 5}\n", "'agent'", "Settings › Agents"),
        ("global: {model: x}\n", "'global.model'", "Settings › Agents"),
        ("global: {region: x}\n", "'global.region'", "Settings › Providers"),
        ("orchestrator: {user_session_days: 2}\n", "'orchestrator.user_session_days'", "General"),
        ("kiro: {}\n", "'kiro'", "Settings › Agents"),
        ("tasks: {max_running: 3}\n", "'tasks'", "Settings › General"),
        ("plugins:\n  jira: {}\n", "'plugins.jira'", "Settings › Plugins › jira"),
    ],
)
def test_a_database_key_in_the_file_is_a_load_error_naming_its_page(text, key, page):
    _imported()
    source = ConfigSource()
    good = source.get()
    _write(text)
    with pytest.raises(ConfigError) as exc:
        source.get()
    assert key in str(exc.value) and page in str(exc.value)
    assert source.latest() == good


def test_an_unknown_key_in_the_file_after_the_import_is_an_error():
    _imported()
    _write("tools: {}\n")
    with pytest.raises(ConfigError, match="tools"):
        ConfigSource().get()


def test_stored_config_for_an_unknown_plugin_is_ignored(caplog):
    _imported()
    db = db_path(_home())
    with config_store._transaction(db) as conn:
        config_store._write(conn, "plugin:gone", {}, old=None, user_id=None, username=None)
    config = ConfigSource().get()
    assert "gone" not in config.plugins
    assert "datadog" in config.plugins
    assert any("unknown plugins: gone" in r.getMessage() for r in caplog.records)


def test_the_cli_reads_only_host_keys_before_and_after_the_import():
    _write(FULL)
    before = load_host_config()
    assert before.global_.workspace_root == "~/projects"
    assert before.orchestrator.profiles["default"].port == 7700
    _migrated()
    config_store.import_config(_home())
    assert load_host_config() == before


# --- The lifespan ---


@pytest.mark.asyncio
async def test_lifespan_imports_and_sessions_see_the_same_config():
    _write(FULL)
    before = _plugins_enabled_by_default(FULL)
    with use_runtime(app, FakeRuntime()):
        async with lifespan(app):
            assert config_source.get() == before
    assert yaml.safe_load((_home() / "config.yaml").read_text())["mounts"] == ["~/.gitconfig"]
    assert "agent" not in yaml.safe_load((_home() / "config.yaml").read_text())
    assert len(list(_home().glob("config.yaml.bak-*"))) == 1


@pytest.mark.asyncio
async def test_lifespan_fails_on_an_invalid_file_and_writes_nothing():
    _write("plugins:\n  nope: {}\n")
    with use_runtime(app, FakeRuntime()), pytest.raises(ConfigError, match="nope"):
        async with lifespan(app):
            pass
    assert (_home() / "config.yaml").read_text() == "plugins:\n  nope: {}\n"
    assert not list(_home().glob("config.yaml.bak-*"))


# --- Validation and the save path ---

from archie_shared.config_errors import ConfigValidationError, FieldError  # noqa: E402


def _errors(document, value):
    with pytest.raises(ConfigValidationError) as exc:
        config_store.validate_document(document, value)
    return exc.value.errors


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            {"agent": {"compaction": {"percent": 40}}},
            FieldError("agent.compaction.percent", "Enter a whole number of at least 50."),
        ),
        (
            {"agent": {"compaction": {"percent": 99}}},
            FieldError("agent.compaction.percent", "Enter a whole number of at most 95."),
        ),
        (
            {"agent": {"turn_cost_limit": "lots"}},
            FieldError("agent.turn_cost_limit", "Enter a number."),
        ),
        ({"agent": {"bogus": 1}}, FieldError("agent.bogus", "This isn't a known setting.")),
        ({"nope": {}}, FieldError("nope", "This isn't a known setting.")),
        (
            {"global": {"workspace_root": "~/x"}},
            FieldError("global.workspace_root", "This is a host setting: set it in config.yaml."),
        ),
        (
            {"global": {"backend": "other"}},
            FieldError("global.backend", "Choose one of the allowed values."),
        ),
        (
            {"kiro": {"default_model": "nope"}},
            FieldError("kiro.default_model", "'nope' isn't one of the Kiro models."),
        ),
        (
            {"global": {"scratch_workspace": "a/b"}},
            FieldError("global.scratch_workspace", "'a/b' isn't a single directory name."),
        ),
        (
            {"agent": {"subagents": {"native": {"light": " "}}}},
            FieldError("agent.subagents.native.light", "Enter a model for the light tier."),
        ),
        (
            {"kiro": {"models": ["gpt-5.6-luna", 3]}},
            FieldError("kiro.models[1]", "Enter text."),
        ),
        (
            {"tasks": {"max_running": 26}},
            FieldError("tasks.max_running", "Enter a whole number of at most 25."),
        ),
        (
            {"tasks": {"max_running": -1}},
            FieldError("tasks.max_running", "Enter a whole number of at least 0."),
        ),
    ],
)
def test_core_errors_carry_field_paths_and_plain_sentences(value, expected):
    assert _errors("core", value) == [expected]


def test_tasks_max_running_defaults_to_10_and_takes_0_to_25():
    """Plan 131 D21: ``tasks.max_running`` is in the core document."""
    assert NexusConfig().tasks.max_running == 10
    assert CoreConfig().tasks.max_running == 10
    for value in (0, 25):
        config_store.validate_document("core", {"tasks": {"max_running": value}})


def test_core_context_checks():
    errors = _errors(
        "core",
        {
            "global": {"model": "no-such-model"},
            "agent": {
                "subagents": {"native": {"deep": "also-missing"}},
                "compaction": {"tokens": 50_000_000},
            },
        },
    )
    assert [e.path for e in errors] == [
        "global.model",
        "agent.subagents.native.deep",
        "agent.compaction.tokens",
    ]
    assert errors[0].message == "'no-such-model' isn't a model in the catalogue."
    assert errors[2].message.startswith("Enter at most ")
    assert "native Light tier's model" in errors[2].message


def test_compaction_tokens_within_the_light_context_are_fine():
    assert config_store.validate_document("core", {"agent": {"compaction": {"tokens": 100_000}}})


@pytest.mark.parametrize(
    ("pid", "value", "expected"),
    [
        ("datadog", {"settings": {"site": 5}}, FieldError("settings.site", "Enter text.")),
        (
            "datadog",
            {"settings": {"region": "x"}},
            FieldError("settings.region", "This isn't a known setting."),
        ),
        ("datadog", {"enabled": "maybe"}, FieldError("enabled", "Enter true or false.")),
        (
            "incident_io",
            {"policy": {"write": {"enabled": True}}},
            FieldError("policy.write", "This plugin has no write tools."),
        ),
        (
            "datadog",
            {"policy": {"read": {"scope": ["x"]}}},
            FieldError("policy.read.scope", "This plugin has no scope."),
        ),
        (
            "github",
            {"policy": {"read": {"enabled": True}}},
            FieldError("policy.read", "This plugin has no tool policy."),
        ),
        (
            "jira",
            {"policy": {"read": {"scope": [1]}}},
            FieldError("policy.read.scope[0]", "Enter text."),
        ),
    ],
)
def test_plugin_errors_carry_document_paths(pid, value, expected):
    assert _errors(f"plugin:{pid}", value) == [expected]


def test_unknown_documents_are_refused():
    for name in ("plugin:nope", "other", "plugin:"):
        with pytest.raises(config_store.UnknownDocumentError):
            config_store.validate_document(name, {})


def _save(document, value, revision, user="u1"):
    return config_store.save_document(
        db_path(_home()), document, value, revision=revision, user_id=user, username=f"{user}-name"
    )


def test_save_bumps_the_revision_and_records_history():
    _imported()
    saved = _save("core", {"agent": {"turn_cost_limit": 4}}, revision=1)
    assert (saved.revision, saved.value, saved.updated_by) == (
        2,
        {"agent": {"turn_cost_limit": 4.0}},
        "u1",
    )
    row = _rows(
        "SELECT revision, old_value, new_value, user_id, username FROM config_history "
        "WHERE document = 'core' ORDER BY revision DESC LIMIT 1"
    )[0]
    assert row[0] == 2 and row[3:] == ("u1", "u1-name")
    assert json.loads(row[1])["agent"] == {"turn_cost_limit": 12.5, "compaction": {"percent": 90}}
    assert json.loads(row[2]) == {"agent": {"turn_cost_limit": 4.0}}
    assert config_source.get().agent.turn_cost_limit == 4.0


def test_a_stale_revision_conflicts_and_saves_nothing():
    _imported()
    _save("core", {"agent": {"turn_cost_limit": 4}}, revision=1)
    with pytest.raises(config_store.ConfigConflict) as exc:
        _save("core", {"agent": {"turn_cost_limit": 9}}, revision=1)
    assert exc.value.revision == 2
    assert config_store.read_document(db_path(_home()), "core").value == {
        "agent": {"turn_cost_limit": 4.0}
    }


def test_an_invalid_value_saves_nothing():
    _imported()
    with pytest.raises(ConfigValidationError):
        _save("core", {"agent": {"turn_cost_limit": "x"}}, revision=1)
    assert config_store.read_document(db_path(_home()), "core").revision == 1
    assert len(_rows("SELECT * FROM config_history WHERE document = 'core'")) == 1


def test_saving_the_stored_value_again_changes_nothing():
    _imported()
    first = _save("plugin:jira", {"settings": {}}, revision=1)
    assert first.revision == 2
    again = _save("plugin:jira", {"settings": {}}, revision=2)
    assert again == first
    assert len(_rows("SELECT * FROM config_history WHERE document = 'plugin:jira'")) == 2


def test_a_new_plugin_document_needs_revision_0():
    _migrated()
    config_store.import_config(_home())  # no file: only core, so no plugin has a document
    with pytest.raises(config_store.ConfigConflict) as exc:
        _save("plugin:jira", {"enabled": False}, revision=1)
    assert exc.value.revision == 0
    assert _save("plugin:jira", {"enabled": False}, revision=0).revision == 1
    assert config_source.get().plugins["jira"].enabled is False


def test_effective_values_fill_defaults():
    effective = config_store.effective_value("core", {"agent": {"turn_cost_limit": 4.0}})
    assert effective["agent"]["turn_cost_limit"] == 4.0
    assert effective["kiro"]["models"][0] == "claude-opus-5.5"
    plugin = config_store.effective_value("plugin:datadog", {})
    assert plugin == {
        "enabled": False,  # datadog declares a credential, so it is off until enabled
        "policy": {"read": None, "write": None},
        "settings": {"site": "app.datadoghq.eu"},
    }
    enabled = config_store.effective_value("plugin:datadog", {"enabled": True})
    assert enabled is not None and enabled["enabled"] is True
    assert config_store.effective_value("plugin:datadog", {"settings": {"x": 1}}) is None


def test_agent_sync_follows_a_save():
    from archie_orchestrator.agent_api import answer_sync
    from archie_shared.agent_sync import SyncRequest

    _imported()
    first = answer_sync(SyncRequest(), load_config=config_source.get, lookup=lambda _: None)
    _save("core", {"agent": {"turn_cost_limit": 4}}, revision=1)
    second = answer_sync(
        SyncRequest(config=first.config.version),
        load_config=config_source.get,
        lookup=lambda _: None,
    )
    assert second.config is not None and second.config.version != first.config.version
    assert second.config.value["agent"]["turn_cost_limit"] == 4.0


def test_import_logs_context_problems_without_failing(caplog):
    _write("global:\n  model: retired-model\n")
    _migrated()
    assert config_store.import_config(_home()) is not None
    assert any("global.model" in r.getMessage() for r in caplog.records)


# --- Review fixes: a broken stored document, a symlinked config.yaml ---


def _store_raw(document: str, value: dict) -> None:
    """Store a value without validation, as an older release's save would have."""
    db = db_path(_home())
    with config_store._transaction(db) as conn:
        old = config_store.read_documents(db).get(document)
        config_store._write(conn, document, value, old=old, user_id=None, username=None)


def test_a_broken_plugin_document_degrades_instead_of_failing():
    from archie_orchestrator.config_source import StoredConfigError

    _imported()
    _store_raw("plugin:datadog", {"settings": {"renamed_away": 1}})
    source = ConfigSource()
    with pytest.raises(StoredConfigError) as exc:
        source.get()
    assert exc.value.documents == ["plugin:datadog"]
    assert "PUT /api/config" in str(exc.value)
    degraded = source.latest()
    assert degraded.plugins["datadog"].enabled is False
    assert degraded.plugins["scalr"].enabled is False  # as stored
    assert degraded.agent.turn_cost_limit == 12.5  # core still applies


def test_a_broken_core_document_falls_back_to_defaults():
    _imported()
    _store_raw("core", {"agent": {"gone_key": True}, "global": {"region": "x"}})
    degraded = ConfigSource().latest()
    assert degraded.global_.region == "eu-west-1"
    assert degraded.global_.workspace_root == "~/projects"  # the host keys still apply


def test_the_last_valid_config_wins_over_the_degraded_one():
    _imported()
    source = ConfigSource()
    good = source.get()
    _store_raw("plugin:datadog", {"settings": {"renamed_away": 1}})
    assert source.latest() == good


@pytest.mark.asyncio
async def test_the_orchestrator_starts_with_a_broken_document_and_a_save_fixes_it(caplog):
    from httpx import ASGITransport, AsyncClient

    _imported()
    _store_raw("plugin:datadog", {"settings": {"renamed_away": 1}})
    with use_runtime(app, FakeRuntime()):
        async with lifespan(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as http:
                start = await http.post("/api/sessions", json={"workspace": "ws"})
                fixed = await http.put(
                    "/api/config/plugins/datadog",
                    json={"revision": 2, "value": {"enabled": True}},
                )
            assert config_source.get().plugins["datadog"].enabled is True
    assert start.status_code == 500 and "plugin:datadog" in start.json()["error"]
    assert fixed.status_code == 200
    assert any("Invalid stored config" in r.getMessage() for r in caplog.records)


def test_import_rewrites_the_target_of_a_symlinked_file(tmp_path):
    target = tmp_path / "dotfiles-config.yaml"
    target.write_text(FULL)
    link = _home() / "config.yaml"
    link.symlink_to(target)
    _migrated()
    result = config_store.import_config(_home())
    assert link.is_symlink()
    assert "agent" not in yaml.safe_load(target.read_text())
    assert result is not None and result.backup is not None
    assert result.backup.read_text() == FULL


# --- Migration 8 and the import: each plugin's enabled state is pinned (plan 127) ---


def test_import_writes_every_plugins_enabled_state():
    _write(
        "plugins:\n  jira:\n    enabled: false\n  datadog:\n    settings: {site: x.datadoghq.com}\n"
    )
    _migrated()
    config_store.import_config(_home())
    documents = config_store.read_documents(db_path(_home()))
    for pid in load_manifests():
        assert documents[config_store.plugin_document(pid)].value["enabled"] is (pid != "jira")
    assert documents["plugin:datadog"].value == {
        "enabled": True,
        "settings": {"site": "x.datadoghq.com"},
    }


def test_a_fresh_install_without_a_file_leaves_credential_plugins_disabled():
    _migrated()
    config_store.import_config(_home())
    assert set(config_store.read_documents(db_path(_home()))) == {"core"}
    assert config_source.get().plugins == {}
    from archie_shared.plugins.config import enabled_plugins

    # Only plugins with no credential (tasks) are on without a stored ``enabled``.
    assert enabled_plugins(config_source.get().plugins, load_manifests()) == {"tasks"}


def _unpin(*pids: str) -> None:
    """Make the stored documents look as #100's import left them: no ``enabled``."""
    with closing(sqlite3.connect(db_path(_home()))) as conn:
        conn.execute("DELETE FROM config WHERE document LIKE 'plugin:%'")
        conn.execute("DELETE FROM config_history")
        for pid in pids:
            conn.execute(
                "INSERT INTO config VALUES (?, ?, 1, '2026-01-01T00:00:00+00:00', NULL)",
                (
                    f"plugin:{pid}",
                    json.dumps({"settings": {}} if pid != "scalr" else {"enabled": False}),
                ),
            )
        conn.commit()


def test_migration_8_pins_enabled_where_it_isnt_stored():
    from archie_orchestrator import settings_web, store

    _write("global:\n  workspace_root: ~/w\n")
    _migrated()
    config_store.import_config(_home())
    _unpin("datadog", "scalr")
    with closing(store.connect(db_path(_home()))) as conn:
        store._migration_8(conn, _home())
        conn.commit()
    documents = config_store.read_documents(db_path(_home()))
    assert documents["plugin:datadog"].value == {"enabled": True, "settings": {}}
    assert documents["plugin:datadog"].revision == 2
    assert documents["plugin:scalr"].value == {"enabled": False}  # kept
    assert documents["plugin:jira"].value == {"enabled": True}
    assert documents["plugin:jira"].revision == 1
    history = {e.document: e for e in config_store.read_history(db_path(_home()))}
    assert "plugin:scalr" not in history
    jira = history["plugin:jira"]
    assert (jira.user_id, jira.username, jira.old_value) == (None, "Upgrade", None)
    assert settings_web.history_changes(jira) == ["enabled: default → true"]
    assert settings_web.history_changes(history["plugin:datadog"]) == ["enabled: default → true"]


def test_migration_8_before_the_import_pins_nothing():
    from archie_orchestrator import store

    db = _migrated()
    with closing(store.connect(db)) as conn:
        store._migration_8(conn, _home())
    assert config_store.read_documents(db) == {}


def test_set_plugin_enabled_keeps_the_rest_and_records_who():
    _migrated()
    config_store.import_config(_home())
    db = db_path(_home())
    config_store.save_document(
        db, "plugin:datadog", {"settings": {"site": "a"}}, revision=0, user_id=None, username=None
    )
    saved = config_store.set_plugin_enabled(db, "datadog", True, user_id="u1", username="sam")
    assert saved.value == {"enabled": True, "settings": {"site": "a"}}
    assert config_store.read_history(db)[0].username == "sam"


def test_set_plugin_enabled_retries_a_lost_race(monkeypatch):
    _migrated()
    config_store.import_config(_home())
    db = db_path(_home())
    real = config_store.save_document
    calls = []

    def racing(*args, **kwargs):
        calls.append(kwargs["revision"])
        if len(calls) == 1:
            raise config_store.ConfigConflict("plugin:datadog", 1)
        return real(*args, **kwargs)

    monkeypatch.setattr(config_store, "save_document", racing)
    config_store.set_plugin_enabled(db, "datadog", False, user_id=None, username=None)
    assert len(calls) == 2
    assert config_store.read_document(db, "plugin:datadog").value == {"enabled": False}


@pytest.mark.parametrize("broken", ["missing", "bad manifest"])
def test_migration_8_refuses_without_readable_manifests(monkeypatch, tmp_path, broken):
    """Pinning runs once, so it must not commit without the plugins (review)."""
    from archie_orchestrator import store

    _write("global:\n  workspace_root: ~/w\n")
    _migrated()
    config_store.import_config(_home())
    root = tmp_path / "plugins"
    if broken == "bad manifest":
        (root / "demo").mkdir(parents=True)
        (root / "demo" / "plugin.yaml").write_text("name: other\n")
    monkeypatch.setenv("ARCHIE_PLUGINS_DIR", str(root))
    with closing(store.connect(db_path(_home()))) as conn:
        with pytest.raises(RuntimeError, match="Can't upgrade archie.db"):
            store._migration_8(conn, _home())
