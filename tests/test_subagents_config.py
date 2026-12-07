from pathlib import Path

import pytest
from archie_shared.config import ConfigError
from archie_shared.schemas import load_nexus_config


def test_subagents_config_defaults():
    # Constructing through the typed top-level schema exercises default factories.
    from archie_shared.schemas import NexusConfig

    subagents = NexusConfig().agent.subagents
    assert subagents.max_concurrent == 5
    assert (subagents.native.light, subagents.native.standard, subagents.native.deep) == (
        "bedrock-openai-gpt-6-luna",
        "bedrock-claude-sonnet-5-5",
        "bedrock-claude-opus-5-5",
    )
    assert (subagents.kiro.light, subagents.kiro.standard, subagents.kiro.deep) == (
        "gpt-5.6-luna",
        "claude-sonnet-5.5",
        "claude-opus-5.5",
    )


def test_subagents_config_loads_yaml(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text("agent:\n  subagents:\n    max_concurrent: 1\n", encoding="utf-8")

    config = load_nexus_config(path)

    assert config.agent.subagents.max_concurrent == 1


@pytest.mark.parametrize("value", [1, 10])
def test_max_concurrent_accepts_one_to_ten(tmp_path: Path, value: int):
    path = tmp_path / "config.yaml"
    path.write_text(f"agent:\n  subagents:\n    max_concurrent: {value}\n", encoding="utf-8")
    assert load_nexus_config(path).agent.subagents.max_concurrent == value


@pytest.mark.parametrize("value", [0, 11])
def test_max_concurrent_rejects_values_outside_one_to_ten(tmp_path: Path, value: int):
    path = tmp_path / "config.yaml"
    path.write_text(f"agent:\n  subagents:\n    max_concurrent: {value}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"agent\.subagents\.max_concurrent"):
        load_nexus_config(path)


def test_one_tier_can_be_overridden(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "agent:\n  subagents:\n    kiro:\n      deep: gpt-5.6-sol\n    native:\n      light: x\n",
        encoding="utf-8",
    )

    subagents = load_nexus_config(path).agent.subagents

    assert (subagents.kiro.light, subagents.kiro.deep) == ("gpt-5.6-luna", "gpt-5.6-sol")
    assert (subagents.native.light, subagents.native.deep) == ("x", "bedrock-claude-opus-5-5")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("native:\n      huge: x\n", "huge"),
        (
            "native:\n      light: ''\n",
            r"light: Enter a model for the light tier.*agent\.subagents\.native",
        ),
        (
            "kiro:\n      deep: '  '\n",
            r"deep: Enter a model for the deep tier.*agent\.subagents\.kiro",
        ),
    ],
)
def test_bad_tier_maps_are_rejected(tmp_path: Path, body: str, message: str):
    path = tmp_path / "config.yaml"
    path.write_text(f"agent:\n  subagents:\n    {body}", encoding="utf-8")

    with pytest.raises(ConfigError, match=message):
        load_nexus_config(path)
