"""The Settings pages (settings_web.py, plan 126): tabs, saves, errors and members."""

from __future__ import annotations

import re

import pytest
from archie_orchestrator import (
    access,
    config_store,
    crypto,
    forms,
    provider_checks,
    settings_web,
)
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.config_source import config_source
from archie_orchestrator.credential_store import CredentialsLocked, CredentialStore
from archie_orchestrator.crypto import DecryptError
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.users import User
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.config import home_dir
from archie_shared.plugins.manifest import load_manifests
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient
from starlette.datastructures import FormData

from tests.credential_fakes import TEST_KEY, credential_store, seed_credential

HTMX = {"HX-Request": "true"}
TABS = ("general", "agents", "providers", "plugins", "schedules", "host", "history")
FORM_TABS = ("general", "agents", "providers")


@pytest.fixture(autouse=True)
def _imported():
    (home_dir() / "config.yaml").write_text(
        "global:\n  workspace_root: ~/projects\nagent:\n  turn_cost_limit: 12.5\n"
    )
    migrate(db_path(home_dir()))
    config_store.import_config(home_dir())


@pytest.fixture(autouse=True)
def _auth_service(monkeypatch):
    monkeypatch.setattr(app.state, "auth_service", AuthService(NexusConfig()), raising=False)
    yield
    crypto.set_key(TEST_KEY)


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
    assert "/static/settings/settings.css" in html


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
async def test_general_has_the_task_limit_with_its_range():
    html = (await _request("GET", "/settings/general")).text
    assert _value(html, "tasks.max_running") == "10"
    field = _input(html, "tasks.max_running")
    assert 'min="0"' in field and 'max="25"' in field


@pytest.mark.asyncio
async def test_the_task_limit_saves_and_applies_without_a_restart():
    response = await _request(
        "POST", "/settings/general", data=_general(**{"tasks.max_running": "3"})
    )
    assert response.status_code == 303
    assert _core().value["tasks"] == {"max_running": 3}
    assert config_source.get().tasks.max_running == 3
    assert _value((await _request("GET", "/settings/general")).text, "tasks.max_running") == "3"
    # 0 is a valid limit: it stops new task sessions.
    await _request(
        "POST",
        "/settings/general",
        data=_general(**{"tasks.max_running": "0", "revision": str(_core().revision)}),
    )
    assert config_source.get().tasks.max_running == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["-1", "26"])
async def test_a_task_limit_outside_0_to_25_is_a_field_error(value):
    before = _core()
    response = await _request(
        "POST", "/settings/general", data=_general(**{"tasks.max_running": value})
    )
    assert response.status_code == 422
    assert '<a href="#field-tasks.max_running">Task sessions at once</a>' in response.text
    assert _value(response.text, "tasks.max_running") == value
    assert _core() == before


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


# --- Providers -----------------------------------------------------------------

KIRO_KEY = "ksk_" + "k" * 20 + "9f3c"
AWS = {
    "aws_access_key_id": "AKIAEXAMPLE1234",
    "aws_secret_access_key": "s" * 30 + "Ky9Q",
    "aws_session_token": "t" * 30 + "wQ==",
}


def _providers(**overrides: str) -> dict[str, str]:
    hints = credential_store().hints()
    form = {
        "revision": str(_core().revision),
        "global.region": "eu-west-1",
        "credentials.bedrock.aws_access_key_id": hints.get("bedrock", {}).get(
            "aws_access_key_id", ""
        ),
        "credentials.bedrock.aws_secret_access_key": "",
        "credentials.bedrock.aws_session_token": "",
        "credentials.kiro.api_key": "",
        "credentials.openai.api_key": "",
    }
    form.update(overrides)
    return form


@pytest.mark.asyncio
async def test_providers_shows_hints_never_secrets():
    seed_credential("kiro", {"api_key": KIRO_KEY})
    seed_credential("bedrock", AWS)
    html = (await _request("GET", "/settings/providers")).text
    kiro = _input(html, "credentials.kiro.api_key")
    assert 'type="password"' in kiro and 'placeholder="ksk_…9f3c"' in kiro
    assert "value=" not in kiro
    assert KIRO_KEY not in html and AWS["aws_secret_access_key"] not in html
    assert _value(html, "credentials.bedrock.aws_access_key_id") == "AKIAEXAMPLE1234"
    assert _value(html, "global.region") == "eu-west-1"
    assert "Or run <code>archie auth login kiro</code> on the host." in html
    # OpenAI has no row: Disabled with no check; the others can be removed.
    openai = html[html.index('id="provider-openai-heading"') :]
    assert "Disabled" in openai[: openai.index("</section>")]
    assert (
        'data-dialog-open="remove-kiro"' in html and 'data-dialog-open="remove-openai"' not in html
    )
    assert '<dialog id="remove-bedrock"' in html


@pytest.mark.asyncio
async def test_a_typed_key_is_saved_and_shown_as_its_hint():
    response = await _request(
        "POST", "/settings/providers", data=_providers(**{"credentials.kiro.api_key": KIRO_KEY})
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/providers?saved=1"
    assert credential_store().get("kiro") == {"api_key": KIRO_KEY}
    page = (await _request("GET", "/settings/providers")).text
    assert 'placeholder="ksk_…9f3c"' in _input(page, "credentials.kiro.api_key")


@pytest.mark.asyncio
async def test_typing_one_secret_keeps_the_other_stored_fields():
    seed_credential("bedrock", AWS)
    new_secret = "n" * 30 + "NEW1"
    response = await _request(
        "POST",
        "/settings/providers",
        data=_providers(**{"credentials.bedrock.aws_secret_access_key": new_secret}),
        headers=HTMX,
    )
    assert response.status_code == 200 and "Saved" in response.text
    assert credential_store().get("bedrock") == {**AWS, "aws_secret_access_key": new_secret}


@pytest.mark.asyncio
async def test_nothing_typed_leaves_credentials_and_core_alone():
    seed_credential("bedrock", AWS)
    before = (_core(), credential_store().get("bedrock"))
    response = await _request("POST", "/settings/providers", data=_providers())
    assert response.status_code == 303
    assert (_core(), credential_store().get("bedrock")) == before


@pytest.mark.asyncio
async def test_the_region_saves_from_providers():
    response = await _request(
        "POST", "/settings/providers", data=_providers(**{"global.region": "us-east-1"})
    )
    assert response.status_code == 303
    assert config_source.get().global_.region == "us-east-1"


@pytest.mark.asyncio
async def test_a_new_provider_with_a_missing_field_saves_nothing():
    before = _core()
    response = await _request(
        "POST",
        "/settings/providers",
        data=_providers(
            **{
                "global.region": "us-east-1",
                "credentials.bedrock.aws_access_key_id": "AKIAEXAMPLE1234",
                "credentials.bedrock.aws_secret_access_key": "typed-secret-value-1234",
                "credentials.kiro.api_key": KIRO_KEY,
            }
        ),
        headers=HTMX,
    )
    assert response.status_code == 422
    html = response.text
    assert (
        '<a href="#field-credentials.bedrock.aws_session_token">Amazon Bedrock session token</a>'
        in html
    )
    assert "Enter the session token: Amazon Bedrock needs every field." in html
    assert _core() == before
    assert credential_store().get("bedrock") is None and credential_store().get("kiro") is None
    # Typed secrets survive the 422 through hx-preserve; the access key ID is echoed.
    assert "hx-preserve" in _input(html, "credentials.kiro.api_key")
    assert "typed-secret-value-1234" not in html and KIRO_KEY not in html
    assert _value(html, "credentials.bedrock.aws_access_key_id") == "AKIAEXAMPLE1234"


@pytest.mark.asyncio
async def test_a_core_error_stops_the_credential_write():
    _store_core('{"global":{"model":"gone-model"}}')
    response = await _request(
        "POST",
        "/settings/providers",
        data=_providers(**{"credentials.openai.api_key": "sk-" + "o" * 30}),
    )
    assert response.status_code == 422
    assert "Agents › Native default model" in response.text
    assert credential_store().get("openai") is None


def test_a_locked_store_refuses_a_typed_secret():
    # The access middleware sends admins to /admin/key while no key is loaded, so this
    # only guards a key unloaded mid-request; the store is tested directly.
    locked = CredentialStore(db_path(home_dir()), box_source=lambda: None)
    form = FormData({"credentials.kiro.api_key": KIRO_KEY})
    changes, errors = settings_web.credential_changes(locked, form, {})
    assert changes == []
    assert [e.path for e in errors] == [""]
    assert errors[0].message == settings_web.LOCKED_NOTICE


def test_credential_changes_replace_only_typed_fields():
    seed_credential("bedrock", AWS)
    form = FormData(
        {
            "credentials.bedrock.aws_access_key_id": "AKIAOTHER9999",
            "credentials.bedrock.aws_secret_access_key": "",
            "credentials.kiro.api_key": "",
        }
    )
    changes, errors = settings_web.credential_changes(
        credential_store(), form, credential_store().hints()
    )
    assert errors == []
    assert changes == [("bedrock", {**AWS, "aws_access_key_id": "AKIAOTHER9999"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, HTMX])
async def test_remove_deletes_the_credential(headers):
    seed_credential("openai", {"api_key": "sk-" + "o" * 30})
    response = await _request("POST", "/settings/providers/openai/remove", headers=headers)
    if headers:
        assert response.status_code == 200
        html = response.text
    else:
        assert response.status_code == 303
        assert response.headers["location"] == "/settings/providers"
        html = (await _request("GET", "/settings/providers")).text
    assert credential_store().get("openai") is None
    assert 'data-dialog-open="remove-openai"' not in html
    openai = html[html.index('id="provider-openai-heading"') :]
    assert (
        '<span class="badge tone-neutral">Disabled</span>' in openai[: openai.index("</section>")]
    )


@pytest.mark.asyncio
async def test_remove_with_a_locked_store_deletes_nothing(monkeypatch):
    seed_credential("openai", {"api_key": "sk-" + "o" * 30})

    def locked(provider):
        raise CredentialsLocked()

    monkeypatch.setattr(app.state.auth_service.credentials, "delete", locked)
    response = await _request("POST", "/settings/providers/openai/remove")
    assert response.status_code == 503
    assert "The credentials key isn&#39;t set up yet" in response.text
    assert credential_store().get("openai") is not None


@pytest.mark.asyncio
async def test_remove_of_an_unknown_provider_is_not_found():
    response = await _request("POST", "/settings/providers/jira/remove")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_a_member_sees_provider_hints_without_controls(act_as):
    seed_credential("kiro", {"api_key": KIRO_KEY})
    act_as("MEMBER")
    html = (await _request("GET", "/settings/providers")).text
    assert '<dt>API key</dt><dd class="mono">ksk_…9f3c</dd>' in html
    assert "Remove…" not in html and "<dialog" not in html and "archie auth login" not in html


@pytest.mark.asyncio
async def test_a_member_cannot_remove(act_as):
    seed_credential("openai", {"api_key": "sk-" + "o" * 30})
    act_as("MEMBER")
    response = await _request("POST", "/settings/providers/openai/remove")
    assert response.status_code == 403
    assert credential_store().get("openai") is not None


@pytest.fixture
def checks(monkeypatch):
    """Stub the provider checks: ``checks[name] = CheckResult(...)`` sets the outcome."""
    results: dict[str, provider_checks.CheckResult] = {}
    seen: list[tuple[str, object]] = []

    def stub(name):
        async def check(credential, config):
            seen.append((name, credential))
            return results.get(name, provider_checks.CheckResult(True))

        return check

    for name in ("bedrock", "kiro", "openai"):
        monkeypatch.setitem(provider_checks.CHECKS, name, stub(name))
    results["seen"] = seen  # type: ignore[assignment]
    return results


@pytest.mark.asyncio
async def test_a_stored_provider_is_checked_when_the_tab_loads():
    seed_credential("kiro", {"api_key": KIRO_KEY})
    html = (await _request("GET", "/settings/providers")).text
    cell = re.search(
        r'<span class="provider-status[^"]*"[^>]*hx-get="/settings/providers/kiro/status"[^>]*>',
        html,
    )
    assert cell and 'hx-trigger="load"' in cell[0] and 'hx-select=".provider-status"' in cell[0]
    assert 'hx-disabled-elt="this"' in cell[0]
    assert "/settings/providers/openai/status" not in html


@pytest.mark.asyncio
async def test_the_status_is_enabled_when_the_check_passes(checks):
    seed_credential("kiro", {"api_key": KIRO_KEY})
    response = await _request("GET", "/settings/providers/kiro/status")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert 'data-state="enabled"' in response.text and "Enabled" in response.text
    assert "<html" not in response.text
    assert checks["seen"][0][1].api_key == KIRO_KEY


@pytest.mark.asyncio
async def test_the_status_is_expired_with_the_reason_when_the_check_fails(checks):
    seed_credential("openai", {"api_key": "sk-" + "o" * 30})
    checks["openai"] = provider_checks.CheckResult(False, "OpenAI refused the API key (HTTP 401).")
    html = (await _request("GET", "/settings/providers/openai/status")).text
    assert 'data-state="expired"' in html and "Expired" in html
    assert "OpenAI refused the API key (HTTP 401)." in html


@pytest.mark.asyncio
async def test_the_status_is_disabled_without_values(checks):
    html = (await _request("GET", "/settings/providers/bedrock/status")).text
    assert 'data-state="disabled"' in html
    assert checks["seen"] == []


@pytest.mark.asyncio
async def test_the_status_is_unavailable_with_a_locked_store(checks, monkeypatch):
    seed_credential("kiro", {"api_key": KIRO_KEY})

    def locked(provider):
        raise CredentialsLocked()

    monkeypatch.setattr(app.state.auth_service.credentials, "typed", locked)
    html = (await _request("GET", "/settings/providers/kiro/status")).text
    assert 'data-state="unavailable"' in html and checks["seen"] == []


@pytest.mark.asyncio
async def test_a_member_sees_the_status(checks, act_as):
    seed_credential("kiro", {"api_key": KIRO_KEY})
    act_as("MEMBER")
    response = await _request("GET", "/settings/providers/kiro/status")
    assert response.status_code == 200 and "Enabled" in response.text


@pytest.mark.asyncio
async def test_the_status_of_an_unknown_provider_is_not_found():
    response = await _request("GET", "/settings/providers/jira/status")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_an_unreadable_credential_reads_expired(checks, monkeypatch):
    seed_credential("kiro", {"api_key": KIRO_KEY})

    def unreadable(provider):
        raise DecryptError("wrong key")

    monkeypatch.setattr(app.state.auth_service.credentials, "typed", unreadable)
    html = (await _request("GET", "/settings/providers/kiro/status")).text
    assert 'data-state="expired"' in html
    assert "The stored credential can&#39;t be read. Enter it again." in html
    assert checks["seen"] == []


def test_an_unreadable_row_needs_every_field_again(monkeypatch):
    seed_credential("bedrock", AWS)
    store = credential_store()

    def unreadable(provider):
        raise DecryptError("wrong key")

    monkeypatch.setattr(store, "get", unreadable)
    form = FormData({"credentials.bedrock.aws_secret_access_key": "n" * 30})
    changes, errors = settings_web.credential_changes(store, form, store.hints())
    assert changes == []
    assert [e.path for e in errors] == [
        "credentials.bedrock.aws_access_key_id",
        "credentials.bedrock.aws_session_token",
    ]


@pytest.mark.asyncio
async def test_a_credential_write_failure_after_the_core_save_says_what_was_kept(monkeypatch):
    def fail(name, body):
        raise CredentialsLocked()

    monkeypatch.setattr(app.state.auth_service, "replace_static", fail)
    response = await _request(
        "POST",
        "/settings/providers",
        data=_providers(**{"global.region": "us-east-1", "credentials.kiro.api_key": KIRO_KEY}),
        headers=HTMX,
    )
    assert response.status_code == 422
    assert "The Kiro credential wasn&#39;t saved" in response.text
    assert "Other changes on this page were saved." in response.text
    assert config_source.get().global_.region == "us-east-1"
    assert f'name="revision" value="{_core().revision}"' in response.text


# --- Host and History -------------------------------------------------------------


@pytest.mark.asyncio
async def test_host_lists_the_host_keys_read_only():
    (home_dir() / "config.yaml").write_text(
        "global:\n  workspace_root: ~/projects\n"
        "orchestrator:\n  profiles:\n    default: {host: 0.0.0.0, port: 7700, public_url: https://archie.example}\n"
        "mounts:\n  - ~/.gitconfig\n  - [~/.ssh/id_ed25519, /home/archie/.ssh/id_ed25519]\n"
    )
    html = (await _request("GET", "/settings/host")).text
    assert f'<dd class="mono">{home_dir() / "config.yaml"}</dd>' in html
    assert '<dd class="mono">~/projects</dd>' in html
    assert '<li class="mono">~/.gitconfig</li>' in html
    assert '<li class="mono">~/.ssh/id_ed25519 → /home/archie/.ssh/id_ed25519</li>' in html
    assert (
        '<td>default</td><td class="mono">0.0.0.0:7700</td><td class="mono">https://archie.example</td>'
        in html
    )
    assert "<form" not in html.split("<main>")[1]


@pytest.mark.asyncio
async def test_history_lists_saves_newest_first():
    await _request("POST", "/settings/agents", data=_agents(**{"agent.turn_cost_limit": "20"}))
    html = (await _request("GET", "/settings/history")).text
    rows = re.findall(
        r"<tr>\s*<td>([^<]*)</td><td>([^<]*)</td><td>([^<]*)</td>\s*<td>(.*?)</td>", html, re.S
    )
    assert [(who, document) for _, who, document, _ in rows[:1]] == [("test-admin", "Core")]
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC", rows[0][0])
    assert "agent.turn_cost_limit: 12.5 → 20.0" in rows[0][3]
    # The import stored core and one document per plugin, each recorded with no user (plan 127).
    imported = rows[1:]
    assert {who for _, who, _, _ in imported} == {"—"}
    assert sorted(document for _, _, document, _ in imported) == sorted(["Core", *load_manifests()])
    assert all("Imported from config.yaml" in changes for *_, changes in imported)


def test_history_changes_describe_each_leaf():
    entry = config_store.HistoryEntry(
        document="core",
        revision=3,
        old_value={"agent": {"turn_cost_limit": 5.0}, "kiro": {"models": ["a"]}},
        new_value={"global": {"model": "m"}, "kiro": {"models": ["a", "b" * 100]}},
        user_id="u",
        username="simon",
        changed_at="2026-01-01T10:00:00+00:00",
    )
    changes = settings_web.history_changes(entry)
    assert changes[0] == "agent.turn_cost_limit: 5.0 → default"
    assert changes[1] == 'global.model: default → "m"'
    assert changes[2].startswith('kiro.models: ["a"] → ["a","bbb') and changes[2].endswith("…")
    assert len(changes[2].split(" → ")[1]) == settings_web.CHANGE_WIDTH


def test_history_of_an_import_without_a_file():
    entry = config_store.HistoryEntry("core", 1, None, {}, None, None, "2026-01-01T10:00:00+00:00")
    assert settings_web.history_changes(entry) == ["Started with the default settings"]


def test_read_history_is_newest_first_and_limited():
    db = db_path(home_dir())
    for days in (1, 2, 3):
        current = _core()
        config_store.save_document(
            db,
            "core",
            {"orchestrator": {"user_session_days": days}},
            revision=current.revision,
            user_id="u",
            username="simon",
        )
    entries = config_store.read_history(db, limit=2)
    assert [e.revision for e in entries] == [4, 3]
    assert entries[0].old_value == {"orchestrator": {"user_session_days": 2}}
    assert entries[0].username == "simon"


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
