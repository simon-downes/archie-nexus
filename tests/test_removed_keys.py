"""Tests for keys removed when the config schema was settled (plan 122, GitHub #99).

The load error names each removed key and its replacement; ``archie config migrate`` drops
them with a note and leaves a file that loads.
"""

from pathlib import Path

import pytest
import yaml
from archie_cli.cli import main
from archie_shared.config import ConfigError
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
