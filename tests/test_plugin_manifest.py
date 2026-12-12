"""Tests for plugin manifests (archie_shared.plugins) and plugins_dir()."""

from pathlib import Path

import msgspec
import pytest
from archie_shared.config import plugins_dir
from archie_shared.plugins import (
    FieldSpec,
    PluginManifestError,
    compile_struct,
    load_manifest,
    load_manifests,
    to_builtins,
    validate_value,
)


def _plugin(root: Path, name: str, body: str | None = None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "plugin.yaml").write_text(f"name: {name}\n" if body is None else body)
    return d


def _rejects(d: Path, match: str) -> None:
    with pytest.raises(PluginManifestError, match=match) as exc:
        load_manifest(d)
    assert str(d) in str(exc.value)


# --- plugins_dir ---


def test_plugins_dir_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHIE_PLUGINS_DIR", str(tmp_path / "p"))
    assert plugins_dir() == tmp_path / "p"


def test_plugins_dir_expands_user(monkeypatch):
    monkeypatch.setenv("ARCHIE_PLUGINS_DIR", "~/plug")
    assert plugins_dir() == Path("~/plug").expanduser()


def test_plugins_dir_default(monkeypatch):
    monkeypatch.delenv("ARCHIE_PLUGINS_DIR", raising=False)
    repo = Path(__file__).resolve().parents[1]
    assert plugins_dir() == repo / "plugins"


# --- valid manifests ---


def test_minimal_manifest(tmp_path):
    loaded = load_manifest(_plugin(tmp_path, "demo"))
    m = loaded.manifest
    assert m.name == "demo" and loaded.name == "demo"
    assert m.namespaces == [] and m.entry is None and m.credential is None
    assert m.policy is None and loaded.policy is None  # no entry, no policy key
    assert m.cache.max_bytes == 262144
    assert loaded.root == tmp_path / "demo"
    assert loaded.skills_dir == tmp_path / "demo" / "skills"
    assert loaded.scope_type is None
    assert to_builtins(validate_value(loaded.settings_type, {})) == {}


FULL_STATIC = """\
name: datadog
namespaces: [datadog, dd]
entry: archie_plugins.datadog
hooks: {startup: "archie_plugins.datadog.boot:run"}
credential:
  kind: static
  fields: [api_key, app_key]
  env: {api_key: DD_API_KEY}
  set_env: true
policy:
  read: {enabled: true}
  write: {enabled: false}
  scope: {type: "list[str]"}
settings:
  site: {type: str, default: app.datadoghq.eu, env: DD_SITE}
cache: {max_bytes: 1024}
context: [tools/datadog.md]
"""


def test_full_manifest_static(tmp_path):
    loaded = load_manifest(_plugin(tmp_path, "datadog", FULL_STATIC))
    m = loaded.manifest
    assert m.namespaces == ["datadog", "dd"]
    assert m.hooks.startup == "archie_plugins.datadog.boot:run"
    assert m.credential.kind == "static"
    assert m.credential.env == {"api_key": "DD_API_KEY"}
    assert m.credential.set_env is True
    assert m.policy.write.enabled is False
    assert m.settings["site"].env == "DD_SITE"
    assert m.cache.max_bytes == 1024
    assert m.context == ["tools/datadog.md"]
    assert validate_value(loaded.scope_type, ["a"]) == ["a"]
    with pytest.raises(msgspec.ValidationError):
        validate_value(loaded.scope_type, "a")
    assert validate_value(loaded.settings_type, {}).site == "app.datadoghq.eu"


def test_static_aws_login(tmp_path):
    body = "name: aws\ncredential: {kind: static, fields: [profile], login: aws_chain}\n"
    assert load_manifest(_plugin(tmp_path, "aws", body)).manifest.credential.login == "aws_chain"


@pytest.mark.parametrize("scope", ["system", "user"])
def test_credential_scope_is_an_unknown_key(tmp_path, scope):
    """``credential.scope`` is gone, rejected like any other unknown key."""
    body = f"name: demo\ncredential: {{kind: static, fields: [key], scope: {scope}}}\n"
    _rejects(_plugin(tmp_path, "demo", body), "unknown field `scope`")


def test_full_manifest_oauth(tmp_path):
    body = """\
name: notion
namespaces: [notion]
entry: archie_plugins.notion.tools
credential:
  kind: oauth
  server_url: https://mcp.notion.com
  scopes: [read]
  token_path: data.token
  extra_params: {owner: user}
"""
    cred = load_manifest(_plugin(tmp_path, "notion", body)).manifest.credential
    assert cred.kind == "oauth" and cred.server_url == "https://mcp.notion.com"
    assert cred.token_path == "data.token" and cred.refresh_token_path == "refresh_token"
    assert cred.extra_params == {"owner": "user"} and cred.fields == []


# --- rejections ---


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("name: demo\n  bad: [\n", "cannot read"),
        ("- a\n- b\n", "must be a mapping"),
        ("", "must be a mapping"),
        ("name: demo\nbogus: 1\n", "invalid plugin.yaml"),
        ("name: other\n", "must equal directory name"),
        ("name: demo\nnamespaces: [Bad]\n", "invalid namespace"),
        ("name: demo\nnamespaces: [a, a]\n", "duplicate namespaces"),
        ("name: demo\nentry: archie_plugins.demox\n", "entry"),
        ("name: demo\nentry: demo\n", "entry"),
        ("name: demo\nhooks: {startup: archie_plugins.demo.x}\n", "hooks.startup"),
        ("name: demo\nhooks: {startup: 'archie_plugins.other:f'}\n", "hooks.startup"),
        ("name: demo\ncontext: [../x.md]\n", "context entry"),
        ("name: demo\ncontext: [/abs.md]\n", "context entry"),
        ("name: demo\ncache: {max_bytes: 0}\n", "max_bytes"),
        ("name: demo\ncache: {max_bytes: 9000000}\n", "max_bytes"),
        ("name: demo\ncredential: {kind: static}\n", "at least one field"),
        ("name: demo\ncredential: {kind: static, fields: [a], env: {b: B}}\n", "env keys"),
        (
            "name: demo\ncredential: {kind: static, fields: [a], token_endpoint: x}\n",
            "cannot set token_endpoint",
        ),
        ("name: demo\ncredential: {kind: oauth, fields: [a]}\n", "cannot set fields"),
        ("name: demo\ncredential: {kind: static, fields: [a], login: sso}\n", "invalid"),
        ("name: demo\ncredential: {kind: magic}\n", "invalid"),
        ("name: demo\nsettings: {x: {type: complex}}\n", "unknown type"),
        ("name: demo\nsettings: {Bad: {type: str}}\n", "invalid field name"),
        ("name: demo\nsettings: {x: {type: str, env: lower}}\n", "invalid env var"),
        ("name: demo\nsettings: {x: {type: object}}\n", "requires 'fields'"),
        ("name: demo\nsettings: {x: {type: int, default: abc}}\n", "invalid default"),
        ("name: demo\npolicy: {scope: {type: str, env: X}}\n", "only allowed in settings"),
        ("name: demo\nsettings: {x: {type: 'list[str]', env: X}}\n", "requires a scalar type"),
        ("name: demo\nsettings: {x: {type: 'dict[str,str]', env: X}}\n", "requires a scalar type"),
        (
            "name: demo\nsettings: {x: {type: object, env: X, fields: {y: {type: str}}}}\n",
            "requires a scalar type",
        ),
        (
            "name: demo\nsettings: {x: {type: object, fields: {y: {type: str, env: Y}}}}\n",
            "inside an object",
        ),
    ],
)
def test_rejections(tmp_path, body, match):
    _rejects(_plugin(tmp_path, "demo", body), match)


@pytest.mark.parametrize("typ", ["str", "int", "float", "bool"])
def test_env_allowed_on_scalar_settings(tmp_path, typ):
    loaded = load_manifest(
        _plugin(tmp_path, "demo", f"name: demo\nsettings: {{x: {{type: {typ}, env: X}}}}\n")
    )
    assert loaded.manifest.settings["x"].env == "X"


def test_invalid_name(tmp_path):
    _rejects(_plugin(tmp_path, "Demo"), "invalid plugin name")


def test_missing_manifest_file(tmp_path):
    d = tmp_path / "demo"
    d.mkdir()
    _rejects(d, "cannot read")


# --- discovery ---


def test_load_manifests_missing_root(tmp_path):
    assert load_manifests(tmp_path / "nope") == {}


def test_load_manifests_discovery(tmp_path):
    _plugin(tmp_path, "zeta")
    _plugin(tmp_path, "alpha", "name: alpha\nnamespaces: [a]\n")
    _plugin(tmp_path, "_skip", "garbage: [")
    _plugin(tmp_path, ".hidden", "garbage: [")
    (tmp_path / "nomanifest").mkdir()
    (tmp_path / "file.txt").write_text("x")
    assert list(load_manifests(tmp_path)) == ["alpha", "zeta"]


def test_load_manifests_default_root(monkeypatch, tmp_path):
    _plugin(tmp_path, "demo")
    monkeypatch.setenv("ARCHIE_PLUGINS_DIR", str(tmp_path))
    assert list(load_manifests()) == ["demo"]


def test_load_manifests_namespace_conflict(tmp_path):
    a = _plugin(tmp_path, "aaa", "name: aaa\nnamespaces: [shared]\n")
    b = _plugin(tmp_path, "bbb", "name: bbb\nnamespaces: [shared]\n")
    with pytest.raises(PluginManifestError, match="shared") as exc:
        load_manifests(tmp_path)
    assert str(a) in str(exc.value) and str(b) in str(exc.value)


def test_load_manifests_propagates_bad_plugin(tmp_path):
    d = _plugin(tmp_path, "bad", "name: wrong\n")
    with pytest.raises(PluginManifestError) as exc:
        load_manifests(tmp_path)
    assert str(d) in str(exc.value)


# --- settings schema ---


def _settings_type():
    fields = msgspec.convert(
        {
            "site": {"type": "str", "default": "eu"},
            "limit": {"type": "int"},
            "ratio": {"type": "float", "default": 0.5},
            "on": {"type": "bool", "default": False},
            "orgs": {"type": "list[str]", "default": ["x"]},
            "tags": {"type": "dict[str,str]"},
            "nested": {
                "type": "object",
                "fields": {"depth": {"type": "int", "default": 2}, "label": {"type": "str"}},
            },
        },
        dict[str, FieldSpec],
    )
    return compile_struct("DemoSettings", fields)


def test_settings_defaults():
    v = validate_value(_settings_type(), {})
    assert to_builtins(v) == {
        "site": "eu",
        "limit": None,
        "ratio": 0.5,
        "on": False,
        "orgs": ["x"],
        "tags": None,
        "nested": None,
    }


def test_settings_values_and_nested():
    t = _settings_type()
    v = validate_value(t, {"limit": 3, "tags": {"a": "b"}, "nested": {"label": "l"}})
    assert v.limit == 3 and v.tags == {"a": "b"}
    assert v.nested.depth == 2 and v.nested.label == "l"
    with pytest.raises(AttributeError):
        v.limit = 4  # frozen


def test_settings_mutable_default_not_shared():
    t = _settings_type()
    a, b = validate_value(t, {}), validate_value(t, {})
    assert a.orgs == b.orgs and a.orgs is not b.orgs


@pytest.mark.parametrize(
    "value",
    [
        {"limit": "three"},
        {"orgs": "x"},
        {"tags": {"a": 1}},
        {"unknown": 1},
        {"nested": {"depth": 1, "extra": 2}},
        {"nested": {"depth": "deep"}},
    ],
)
def test_settings_rejects(value):
    with pytest.raises(msgspec.ValidationError):
        validate_value(_settings_type(), value)


def test_field_spec_rejects_unknown_key():
    with pytest.raises(msgspec.ValidationError):
        msgspec.convert({"type": "str", "bogus": 1}, FieldSpec)


def test_fields_only_for_object():
    spec = msgspec.convert({"x": {"type": "str", "fields": {}}}, dict[str, FieldSpec])
    with pytest.raises(PluginManifestError, match="only allowed for type 'object'"):
        compile_struct("S", spec)


# --- page metadata and constraints (plan 127) ---

METADATA = """\
name: demo
title: Demo Service
summary: Does demo things.
entry: archie_plugins.demo
namespaces: [demo]
credential:
  kind: static
  fields:
    - {name: api_key, label: API key, hint: From the demo console.}
    - plain
policy:
  read: {enabled: true, hint: Reads things.}
  write: {enabled: false, hint: Writes things.}
  scope: {type: "list[str]", label: Projects, hint: One per line.}
settings:
  limit: {type: int, min: 1, max: 10, label: Limit, hint: How many.}
  mode:
    type: str
    label: Mode
    choices: [fast, {value: slow, label: Slow and careful}]
  site: {type: str}
"""


def test_manifest_page_metadata(tmp_path):
    loaded = load_manifest(_plugin(tmp_path, "demo", METADATA))
    m = loaded.manifest
    assert loaded.title == "Demo Service" and m.summary == "Does demo things."
    api_key, plain = m.credential.field_specs()
    assert (api_key.title, api_key.hint) == ("API key", "From the demo console.")
    assert (plain.title, plain.hint) == ("Plain", None)  # the name, capitalised
    assert m.policy.read.hint == "Reads things." and m.policy.write.hint == "Writes things."
    assert (m.policy.scope.label, m.policy.scope.hint) == ("Projects", "One per line.")
    assert m.settings["mode"].choice_items() == [("fast", "fast"), ("slow", "Slow and careful")]
    assert m.settings["site"].choice_items() == []


def test_title_falls_back_to_the_name(tmp_path):
    assert load_manifest(_plugin(tmp_path, "incident_io")).title == "Incident io"


def test_min_max_and_choices_constrain_settings(tmp_path):
    settings = load_manifest(_plugin(tmp_path, "demo", METADATA)).settings_type
    assert validate_value(settings, {"limit": 1, "mode": "slow"}).limit == 1
    for bad in ({"limit": 0}, {"limit": 11}, {"mode": "medium"}):
        with pytest.raises(msgspec.ValidationError):
            validate_value(settings, bad)


def test_constraints_reach_constraint_attrs(tmp_path):
    from archie_orchestrator.forms import constraint_attrs

    settings = load_manifest(_plugin(tmp_path, "demo", METADATA)).settings_type
    assert constraint_attrs(settings, "limit") == {"min": "1", "max": "10", "step": "1"}


@pytest.mark.parametrize(
    "field, match",
    [
        ("{type: str, min: 1}", "'min'/'max' need type int or float"),
        ("{type: int, min: 5, max: 1}", "'min' is greater than 'max'"),
        ("{type: int, min: 1, choices: [1, 2]}", "not both"),
        ("{type: bool, choices: [1]}", "'choices' need type str or int"),
        ("{type: float, choices: [1]}", "'choices' need type str or int"),
        ("{type: int, choices: [one]}", "choice 'one' isn't a int"),
        ("{type: int, choices: []}", "'choices' is empty"),
        ("{type: int, min: 1, default: 0}", "invalid default"),
        (
            "{type: object, fields: {a: {type: int}}, min: 1}",
            "can't have 'min', 'max' or 'choices'",
        ),
    ],
)
def test_constraint_rejections(tmp_path, field, match):
    _rejects(_plugin(tmp_path, "demo", f"name: demo\nsettings:\n  x: {field}\n"), match)


def test_client_hint_is_oauth_only(tmp_path):
    body = "name: demo\ncredential: {kind: static, fields: [k], client_hint: nope}\n"
    _rejects(_plugin(tmp_path, "demo", body), "cannot set client_hint")


# --- commands ---


def _with_skills(tmp_path, body: str, *skills: str) -> Path:
    d = _plugin(tmp_path, "demo", body)
    for skill in skills:
        (d / "skills" / skill).mkdir(parents=True)
        (d / "skills" / skill / "SKILL.md").write_text("---\nname: x\ndescription: x\n---\n")
    return d


def test_commands_map_a_name_to_a_skill_of_the_plugin(tmp_path):
    body = "name: demo\ncommands: {build: build-it, research_2: research-task}\n"
    d = _with_skills(tmp_path, body, "build-it", "research-task")
    assert load_manifest(d).manifest.commands == {
        "build": "build-it",
        "research_2": "research-task",
    }


def test_commands_default_to_none(tmp_path):
    assert load_manifest(_plugin(tmp_path, "demo")).manifest.commands == {}


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("name: demo\ncommands: {Bad: one}\n", "invalid command"),
        ("name: demo\ncommands: {1up: one}\n", "invalid command"),
        ("name: demo\ncommands: {bad-name: one}\n", "invalid command"),
        ("name: demo\ncommands: {compact: one}\n", "built in"),
        ("name: demo\ncommands: {go: missing}\n", "names skill 'missing'"),
        ("name: demo\ncommands: {go: ../one}\n", "must name a skill"),
        ("name: demo\ncommands: {go: a/b}\n", "must name a skill"),
        ("name: demo\ncommands: {go: ''}\n", "must name a skill"),
        ("name: demo\ncommands: [go]\n", "invalid plugin.yaml"),
        ("name: demo\ncommands: {go: 1}\n", "invalid plugin.yaml"),
    ],
)
def test_command_rejections(tmp_path, body, match):
    _rejects(_with_skills(tmp_path, body, "one"), match)


def test_a_command_needs_the_skill_file_not_just_the_directory(tmp_path):
    d = _plugin(tmp_path, "demo", "name: demo\ncommands: {go: one}\n")
    (d / "skills" / "one").mkdir(parents=True)
    _rejects(d, "names skill 'one'")


def test_unknown_fields_are_still_rejected_next_to_commands(tmp_path):
    body = "name: demo\ncommands: {go: one}\nbogus: 1\n"
    _rejects(_with_skills(tmp_path, body, "one"), "invalid plugin.yaml")
