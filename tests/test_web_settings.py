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
FORM_TABS = ("general",)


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
