"""The Settings pages (settings_web.py, plan 126): tabs, saves, errors and members."""

from __future__ import annotations

import re

import pytest
from archie_orchestrator import access, config_store, forms, settings_web
from archie_orchestrator.app import app
from archie_orchestrator.config_source import config_source
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.users import User
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.config import home_dir
from httpx import ASGITransport, AsyncClient

HTMX = {"HX-Request": "true"}
TABS = ("general", "agents", "providers", "plugins", "host", "history")
FORM_TABS = ("general", "agents")


@pytest.fixture(autouse=True)
def _imported():
    (home_dir() / "config.yaml").write_text(
        "global:\n  workspace_root: ~/projects\nagent:\n  turn_cost_limit: 12.5\n"
    )
    migrate(db_path(home_dir()))
    config_store.import_config(home_dir())


def _user(role: str) -> User:
    return User(
        user_id=f"{role.lower()}-1",
        username=role.lower(),
        password_hash="",
        totp_secret=None,
        role=role,
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )


@pytest.fixture
def act_as(monkeypatch):
    """Make requests act as the given role (by bearer, as the CLI does)."""

    def _act(role: str) -> None:
        user = _user(role)

        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "bearer"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


async def _request(method: str, path: str, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _core() -> config_store.StoredDocument:
    return config_store.read_document(db_path(home_dir()), config_store.CORE)


def _input(html: str, name: str) -> str:
    return re.search(rf'<(?:input|select|textarea)\b[^>]*\bname="{re.escape(name)}"[^>]*>', html)[0]


def _value(html: str, name: str) -> str | None:
    match = re.search(r'\bvalue="([^"]*)"', _input(html, name))
    return match.group(1) if match else None


def _general(**overrides: str) -> dict[str, str]:
    form = {
        "revision": str(_core().revision),
        "global.scratch_workspace": "chat",
        "orchestrator.user_session_days": "30",
    }
    form.update(overrides)
    return form


# --- form_value ------------------------------------------------------------


def test_form_value_nests_dotted_names_by_kind():
    form = {
        "a.b": " 5 ",
        "a.c": "",
        "d": "one\n\n two \n",
        "e": "on",
    }
    fields = [("a.b", "text"), ("a.c", "optional"), ("d", "lines"), ("e", "toggle")]
    fields += [("f", "toggle"), ("g.h", "text")]
    assert forms.form_value(form, fields) == {
        "a": {"b": "5", "c": None},
        "d": ["one", "two"],
        "e": True,
        "f": False,
    }


def test_tab_value_leaves_out_unstored_defaults_and_keeps_stored_ones():
    stored = {"agent": {"turn_cost_limit": 12.5}, "global": {"region": "eu-west-1"}}
    submitted = {
        "agent": {"turn_cost_limit": 50.0, "compaction": {"percent": 80}},
        "global": {"region": "eu-west-1", "model": "bedrock-claude-opus-5-5"},
    }
    paths = ["agent.turn_cost_limit", "agent.compaction.percent", "global.region"]
    paths.append("global.model")
    value = settings_web.tab_value(stored, submitted, paths)
    # turn_cost_limit and region were stored: kept even at the default; percent wasn't.
    assert value == {
        "agent": {"turn_cost_limit": 50.0},
        "global": {"region": "eu-west-1", "model": "bedrock-claude-opus-5-5"},
    }


# --- the shell -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_settings_redirects_to_general():
    response = await _request("GET", "/settings")
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/general"


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", TABS)
async def test_each_tab_renders_with_its_tab_current(tab):
    response = await _request("GET", f"/settings/{tab}")
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == VIEWER_CSP
    html = response.text
    assert f'<a href="/settings/{tab}" aria-current="page">' in html
    for other in TABS:
        assert f'href="/settings/{other}"' in html
    assert '<a href="/settings" aria-current="page">Settings</a>' in html


@pytest.mark.asyncio
async def test_an_unknown_tab_is_not_found():
    response = await _request("GET", "/settings/nope")
    assert response.status_code == 404
    assert "Settings page not found" in response.text


# --- General -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_general_shows_the_effective_values():
    html = (await _request("GET", "/settings/general")).text
    assert _value(html, "global.scratch_workspace") == "chat"
    assert _value(html, "orchestrator.user_session_days") == "30"
    assert 'name="revision" value="1"' in html
    assert "data-save-form" in html
    assert 'min="1"' in _input(html, "orchestrator.user_session_days")


@pytest.mark.asyncio
async def test_a_plain_save_redirects_and_applies_without_a_restart():
    response = await _request(
        "POST", "/settings/general", data=_general(**{"orchestrator.user_session_days": "7"})
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/general?saved=1"
    assert _core().value["orchestrator"] == {"user_session_days": 7}
    assert config_source.get().orchestrator.user_session_days == 7
    page = await _request("GET", "/settings/general?saved=1")
    assert "Saved" in page.text and _value(page.text, "orchestrator.user_session_days") == "7"


@pytest.mark.asyncio
async def test_an_htmx_save_answers_the_saved_page():
    response = await _request(
        "POST", "/settings/general", data=_general(**{"global.scratch_workspace": ""}), headers=HTMX
    )
    assert response.status_code == 200
    assert "Saved" in response.text
    assert _core().value["global"] == {"scratch_workspace": None}
    assert config_source.get().global_.scratch_workspace is None
    assert _value(response.text, "global.scratch_workspace") is None


@pytest.mark.asyncio
async def test_saving_unchanged_values_stores_nothing():
    before = _core()
    response = await _request("POST", "/settings/general", data=_general())
    assert response.status_code == 303
    assert _core() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, HTMX])
async def test_invalid_input_saves_nothing_and_shows_the_errors(headers):
    before = _core()
    response = await _request(
        "POST",
        "/settings/general",
        data=_general(**{"orchestrator.user_session_days": "0"}),
        headers=headers,
    )
    assert response.status_code == 422
    assert _core() == before
    html = response.text
    assert '<a href="#field-orchestrator.user_session_days">A login lasts (days)</a>' in html
    assert "Enter a whole number of at least 1." in html
    assert _value(html, "orchestrator.user_session_days") == "0"
    assert 'data-dirty="true"' in html
    assert "Expected `" not in html


@pytest.mark.asyncio
async def test_a_bad_scratch_name_is_a_field_error():
    response = await _request(
        "POST", "/settings/general", data=_general(**{"global.scratch_workspace": "a/b"})
    )
    assert response.status_code == 422
    assert "isn&#39;t a single directory name" in response.text


@pytest.mark.asyncio
async def test_a_stale_revision_is_a_conflict():
    stale = _general(**{"orchestrator.user_session_days": "9"})
    await _request("POST", "/settings/general", data=_general(**{"global.scratch_workspace": "x"}))
    before = _core()
    response = await _request("POST", "/settings/general", data=stale)
    assert response.status_code == 409
    assert "These settings changed since you opened the page" in response.text
    assert _core() == before
    assert f'name="revision" value="{before.revision}"' in response.text


# --- Agents --------------------------------------------------------------------

AGENT_FIELDS = {
    "global.backend": "native",
    "global.model": "bedrock-openai-gpt-5-6-luna",
    "kiro.default_model": "gpt-5.6-luna",
    "agent.subagents.native.light": "bedrock-openai-gpt-6-luna",
    "agent.subagents.native.standard": "bedrock-claude-sonnet-5-5",
    "agent.subagents.native.deep": "bedrock-claude-opus-5-5",
    "agent.subagents.kiro.light": "gpt-5.6-luna",
    "agent.subagents.kiro.standard": "claude-sonnet-5.5",
    "agent.subagents.kiro.deep": "claude-opus-5.5",
    "kiro.models": "claude-opus-5.5\nclaude-sonnet-5.5\nclaude-haiku-5.5\ngpt-5.6-sol\n"
    "gpt-5.6-terra\ngpt-5.6-luna",
    "kiro.effort": "",
    "kiro.credits.included": "2000.0",
    "kiro.credits.resets_on": "1",
    "kiro.credits.rate_usd": "0.02",
    "kiro.credits.overage_rate_usd": "0.04",
    "agent.turn_cost_limit": "12.5",
    "agent.subagents.max_concurrent": "5",
    "agent.compaction.percent": "80",
    "agent.compaction.tokens": "",
    "agent.compaction.cold_cost_threshold": "0.5",
}


def _agents(**overrides: str) -> dict[str, str]:
    form = {"revision": str(_core().revision), **AGENT_FIELDS}
    form.update(overrides)
    return form


def _options(html: str, name: str) -> str:
    start = html.index(_input(html, name))
    return html[start : html.index("</select>", start)]


@pytest.mark.asyncio
async def test_agents_groups_native_models_by_provider_and_name():
    html = (await _request("GET", "/settings/agents")).text
    select = _options(html, "global.model")
    groups = re.findall(r'<optgroup label="([^"]+)">', select)
    assert groups == ["Bedrock", "OpenAI", "Ollama"]
    bedrock = select[select.index('label="Bedrock"') : select.index('label="OpenAI"')]
    labels = re.findall(r">([^<]+)</option>", bedrock)
    assert labels == sorted(labels, key=str.lower)
    assert "Claude Opus 5.5 (Bedrock)" in labels and "GPT-6 Luna (Bedrock)" in labels
    assert "GPT-6 Luna (OpenAI)</option>" in select
    assert "(OpenAI) (OpenAI)" not in select
    assert '<option value="bedrock-openai-gpt-5-6-luna" selected>' in select


@pytest.mark.asyncio
async def test_agents_has_the_tier_grid_and_kiro_selects():
    html = (await _request("GET", "/settings/agents")).text
    for backend in ("native", "kiro"):
        for tier in ("light", "standard", "deep"):
            assert f'name="agent.subagents.{backend}.{tier}"' in html
    kiro = _options(html, "agent.subagents.kiro.deep")
    assert '<option value="claude-opus-5.5" selected>claude-opus-5.5</option>' in kiro
    assert "<optgroup" not in kiro
    assert _value(html, "agent.turn_cost_limit") == "12.5"
    assert 'step="any"' in _input(html, "agent.turn_cost_limit")
    percent = _input(html, "agent.compaction.percent")
    assert 'min="50"' in percent and 'max="95"' in percent
    assert "claude-haiku-5.5\ngpt-5.6-sol" in html  # kiro.models, one per line, as stored
    effort = _options(html, "kiro.effort")
    assert '<option value="">Model default</option>' in effort


@pytest.mark.asyncio
async def test_saving_agents_unchanged_stores_nothing():
    before = _core()
    response = await _request("POST", "/settings/agents", data=_agents())
    assert response.status_code == 303
    assert _core() == before


@pytest.mark.asyncio
async def test_agents_saves_every_key():
    changed = {
        "global.backend": "kiro",
        "global.model": "bedrock-claude-opus-5-5",
        "kiro.models": "claude-opus-5.5\ngpt-5.6-sol",
        "kiro.default_model": "gpt-5.6-sol",
        "agent.subagents.native.light": "bedrock-claude-haiku-4-5",
        "agent.subagents.native.standard": "bedrock-claude-opus-5-5",
        "agent.subagents.native.deep": "bedrock-claude-sonnet-5-5",
        "agent.subagents.kiro.light": "gpt-5.6-sol",
        "agent.subagents.kiro.standard": "gpt-5.6-sol",
        "agent.subagents.kiro.deep": "gpt-5.6-sol",
        "kiro.effort": "high",
        "kiro.credits.included": "1000",
        "kiro.credits.resets_on": "15",
        "kiro.credits.rate_usd": "0.03",
        "kiro.credits.overage_rate_usd": "0.05",
        "agent.turn_cost_limit": "20",
        "agent.subagents.max_concurrent": "3",
        "agent.compaction.percent": "70",
        "agent.compaction.tokens": "100000",
        "agent.compaction.cold_cost_threshold": "1.25",
    }
    response = await _request("POST", "/settings/agents", data=_agents(**changed), headers=HTMX)
    assert response.status_code == 200, response.text
    assert "Saved" in response.text
    config = config_source.get()
    assert (config.global_.backend, config.global_.model) == ("kiro", "bedrock-claude-opus-5-5")
    assert config.kiro.models == ("claude-opus-5.5", "gpt-5.6-sol")
    assert (config.kiro.default_model, config.kiro.effort) == ("gpt-5.6-sol", "high")
    assert config.kiro.credits.included == 1000 and config.kiro.credits.resets_on == 15
    assert (config.kiro.credits.rate_usd, config.kiro.credits.overage_rate_usd) == (0.03, 0.05)
    tiers = config.agent.subagents
    assert (tiers.native.light, tiers.native.standard, tiers.native.deep) == (
        "bedrock-claude-haiku-4-5",
        "bedrock-claude-opus-5-5",
        "bedrock-claude-sonnet-5-5",
    )
    assert (tiers.kiro.light, tiers.kiro.standard, tiers.kiro.deep) == ("gpt-5.6-sol",) * 3
    assert tiers.max_concurrent == 3 and config.agent.turn_cost_limit == 20
    compaction = config.agent.compaction
    assert (compaction.percent, compaction.tokens, compaction.cold_cost_threshold) == (
        70,
        100000,
        1.25,
    )


@pytest.mark.asyncio
async def test_changing_one_agents_field_stores_only_it():
    response = await _request(
        "POST", "/settings/agents", data=_agents(**{"agent.turn_cost_limit": "7"})
    )
    assert response.status_code == 303
    assert _core().value == {"agent": {"turn_cost_limit": 7.0}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("agent.compaction.percent", "120", "Enter a whole number of at most 95."),
        ("agent.subagents.max_concurrent", "x", "Enter a whole number."),
        ("global.model", "nope", "&#39;nope&#39; isn&#39;t a model in the catalogue."),
        ("agent.compaction.tokens", "2000000", "Enter at most 1,000,000"),
        ("kiro.default_model", "claude-haiku-9", "isn&#39;t one of the Kiro models."),
    ],
)
async def test_agents_errors_land_on_their_field(field, value, message):
    before = _core()
    response = await _request("POST", "/settings/agents", data=_agents(**{field: value}))
    assert response.status_code == 422
    assert _core() == before
    assert f'<a href="#field-{field}">' in response.text
    error = re.search(rf'id="field-{re.escape(field)}-error">([^<]*)<', response.text)
    assert error and message in error.group(1)


@pytest.mark.asyncio
async def test_a_stored_model_missing_from_the_catalogue_still_shows():
    _store_core('{"global":{"model":"gone-model"}}')
    html = (await _request("GET", "/settings/agents")).text
    assert '<option value="gone-model" selected>gone-model (not in the catalogue)</option>' in html


def _store_core(value: str) -> None:
    with config_store._transaction(db_path(home_dir())) as conn:
        conn.execute("UPDATE config SET value = ? WHERE document = 'core'", (value,))


@pytest.mark.asyncio
async def test_an_error_on_another_tab_names_that_tab():
    # A model that has left the catalogue fails every core save, whichever tab saves.
    _store_core('{"global":{"model":"gone-model"}}')
    response = await _request("POST", "/settings/general", data=_general())
    assert response.status_code == 422
    assert "<li>Agents › Native default model: &#39;gone-model&#39;" in response.text


@pytest.mark.asyncio
async def test_a_member_sees_the_agents_values(act_as):
    act_as("MEMBER")
    html = (await _request("GET", "/settings/agents")).text
    assert "<dt>Native default model</dt><dd>GPT-5.6 Luna (Bedrock)</dd>" in html
    assert "<dt>Reasoning effort</dt><dd>Model default</dd>" in html
    assert "Light tier, Kiro: </span>gpt-5.6-luna" in html


# --- members -------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", TABS)
async def test_a_member_sees_every_tab_read_only(act_as, tab):
    act_as("MEMBER")
    response = await _request("GET", f"/settings/{tab}")
    assert response.status_code == 200
    html = response.text
    assert "data-save-form" not in html and "save-bar" not in html
    assert not re.search(r'<form\b[^>]*action="/settings', html)


@pytest.mark.asyncio
async def test_a_member_sees_general_values(act_as):
    act_as("MEMBER")
    html = (await _request("GET", "/settings/general")).text
    assert '<dt>Workspace name</dt><dd class="mono">chat</dd>' in html
    assert "<dt>A login lasts (days)</dt><dd>30</dd>" in html


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", FORM_TABS)
async def test_a_member_cannot_save(act_as, tab):
    act_as("MEMBER")
    before = _core()
    response = await _request("POST", f"/settings/{tab}", data=_general())
    assert response.status_code == 403
    assert _core() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", ("plugins", "host", "history"))
async def test_read_only_tabs_take_no_post(tab):
    response = await _request("POST", f"/settings/{tab}", data={})
    assert response.status_code == 405
