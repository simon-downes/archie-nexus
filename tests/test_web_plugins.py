"""Settings › Plugins (plugins_web.py, plan 127): cards, plugin pages, saves, members."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
from archie_orchestrator import access, config_store, crypto, plugins_web
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.credential_store import CredentialsLocked
from archie_orchestrator.store import db_path, migrate
from archie_orchestrator.users import User
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.config import home_dir
from archie_shared.config_errors import FieldError
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient
from starlette.datastructures import FormData

from tests.credential_fakes import TEST_KEY, credential_store, seed_credential

HTMX = {"HX-Request": "true"}
JIRA_TOKEN = "ATATT3xFfGF0abcdefghijklmnopQ8vk"


@pytest.fixture(autouse=True)
def _imported():
    (home_dir() / "config.yaml").write_text("global:\n  workspace_root: ~/projects\n")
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


def _doc(pid: str) -> config_store.StoredDocument:
    return config_store.read_document(db_path(home_dir()), config_store.plugin_document(pid))


def _store(pid: str, value: dict) -> None:
    config_store.save_document(
        db_path(home_dir()),
        config_store.plugin_document(pid),
        value,
        revision=_doc(pid).revision,
        user_id=None,
        username=None,
    )


def _input(html: str, name: str) -> str:
    return re.search(rf'<(?:input|select|textarea)\b[^>]*\bname="{re.escape(name)}"[^>]*>', html)[0]


def _jira_form(**overrides: str) -> dict[str, str]:
    form = {
        "revision": str(_doc("jira").revision),
        "credentials.jira.email": "sam@example.com",
        "credentials.jira.token": JIRA_TOKEN,
        "credentials.jira.cloud_id": "0a1b2c3d",
        "policy.read.enabled": "on",
        "policy.read.scope": "OPS\n\n plat \n",
        "policy.write.enabled": "on",
        "policy.write.scope": "OPS",
    }
    form.update(overrides)
    return {key: value for key, value in form.items() if value is not None}


# --- the Plugins tab -----------------------------------------------------------


async def test_cards_list_enabled_plugins_first_then_disabled_by_title(act_as):
    act_as("ADMIN")
    _store("datadog", {"enabled": False})
    _store("slack", {"enabled": False})
    response = await _request("GET", "/settings/plugins")
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == VIEWER_CSP
    html = response.text
    assert 'href="/settings/plugins" aria-current="page"' in html
    titles = re.findall(
        r'<li class="plugin-card[^"]*">\s*<div class="plugin-card-head">\s*<h2>([^<]+)</h2>', html
    )
    assert titles[-2:] == ["Datadog", "Slack"]
    enabled = titles[:-2]
    assert enabled == sorted(enabled, key=str.lower) and "Jira" in enabled
    assert 'href="/settings/plugins/jira"' in html and ">Configure</a>" in html
    datadog = html[html.index("<h2>Datadog</h2>") :]
    assert datadog.index('tone-neutral">Disabled') < datadog.index("</li>")
    jira = html[html.index("<h2>Jira</h2>") :]
    assert jira.index('tone-ok">Enabled') < jira.index("</li>")


async def test_members_see_view_buttons(act_as):
    act_as("MEMBER")
    html = (await _request("GET", "/settings/plugins")).text
    assert ">View</a>" in html and ">Configure</a>" not in html


# --- the page --------------------------------------------------------------------


async def test_page_shows_status_first_then_one_form(act_as):
    act_as("ADMIN")
    response = await _request("GET", "/settings/plugins/jira")
    assert response.status_code == 200
    html = response.text
    pill = html.index('tone-ok">Enabled')
    summary = html.index("Search, read, create and update Jira issues.")
    disable = html.index("Disable…")
    assert pill < summary < disable < html.index("data-save-form")
    assert html.count("data-save-form") == 1
    assert 'action="/settings/plugins/jira"' in html and ">Back to plugins</a>" in html
    for absent in ("Remove", "Refresh", "Advanced"):
        assert absent not in html
    assert "Read when a session starts." not in html  # jira has no settings
    assert "Running sessions pick up changes within 5 minutes." in html
    assert 'name="policy.read.scope"' in html and 'name="policy.write.scope"' in html
    assert "Or run <code>archie auth login jira</code> on the host." in html


async def test_unknown_plugin_is_404(act_as):
    act_as("ADMIN")
    assert (await _request("GET", "/settings/plugins/nope")).status_code == 404
    assert (await _request("POST", "/settings/plugins/nope", data={})).status_code == 404


async def test_secrets_show_only_their_hints(act_as):
    act_as("ADMIN")
    seed_credential("jira", {"email": "sam@example.com", "token": JIRA_TOKEN, "cloud_id": "c1"})
    html = (await _request("GET", "/settings/plugins/jira")).text
    token = _input(html, "credentials.jira.token")
    assert 'placeholder="ATATT…Q8vk"' in token and "value=" not in token
    assert JIRA_TOKEN not in html
    assert 'value="sam@example.com"' in _input(html, "credentials.jira.email")


async def test_exported_environment_is_named(act_as):
    act_as("ADMIN")
    html = (await _request("GET", "/settings/plugins/scalr")).text
    assert "Sessions get SCALR_TOKEN, SCALR_HOSTNAME and SCALR_ACCOUNT in shell commands." in html
    assert "Read when a session starts." in html


# --- saving ----------------------------------------------------------------------


async def test_save_stores_policy_scope_and_credential(act_as):
    act_as("ADMIN")
    response = await _request("POST", "/settings/plugins/jira", data=_jira_form())
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/plugins/jira?saved=1"
    stored = _doc("jira").value
    assert stored["policy"] == {
        "read": {"scope": ["OPS", "plat"]},  # read enabled is the default, so not stored
        "write": {"enabled": True, "scope": ["OPS"]},
    }
    assert credential_store().get("jira") == {
        "email": "sam@example.com",
        "token": JIRA_TOKEN,
        "cloud_id": "0a1b2c3d",
    }


async def test_htmx_save_answers_with_the_saved_page(act_as):
    act_as("ADMIN")
    response = await _request("POST", "/settings/plugins/jira", data=_jira_form(), headers=HTMX)
    assert response.status_code == 200
    assert 'data-state="saved"' in response.text


async def test_settings_save_and_clearing_restores_the_default(act_as):
    act_as("ADMIN")
    form = {"revision": str(_doc("datadog").revision), "settings.site": "app.datadoghq.com"}
    form["policy.read.enabled"] = "on"
    assert (await _request("POST", "/settings/plugins/datadog", data=form)).status_code == 303
    assert _doc("datadog").value == {"enabled": True, "settings": {"site": "app.datadoghq.com"}}
    form = {"revision": str(_doc("datadog").revision), "settings.site": " "}
    form["policy.read.enabled"] = "on"
    assert (await _request("POST", "/settings/plugins/datadog", data=form)).status_code == 303
    stored = _doc("datadog")
    assert "settings" not in stored.value
    effective = config_store.effective_value(stored.document, stored.value)
    assert effective["settings"]["site"] == "app.datadoghq.eu"


async def test_saving_an_untouched_page_stores_nothing(act_as):
    act_as("ADMIN")
    before = _doc("aws")
    html = (await _request("GET", "/settings/plugins/aws")).text
    region = re.search(r'value="([^"]*)"', _input(html, "settings.region"))[1]
    form = {"revision": str(before.revision), "settings.region": region, "settings.profiles": ""}
    assert (await _request("POST", "/settings/plugins/aws", data=form)).status_code == 303
    assert _doc("aws").revision == before.revision


async def test_map_settings_save_and_reject_a_bad_line(act_as):
    act_as("ADMIN")
    form = {"revision": str(_doc("aws").revision), "settings.profiles": "stg = arn:1\nprod=arn:2"}
    assert (await _request("POST", "/settings/plugins/aws", data=form)).status_code == 303
    assert _doc("aws").value["settings"] == {"profiles": {"stg": "arn:1", "prod": "arn:2"}}
    html = (await _request("GET", "/settings/plugins/aws")).text
    assert "prod = arn:2\nstg = arn:1</textarea>" in html  # stored with sorted keys
    form = {"revision": str(_doc("aws").revision), "settings.profiles": "no equals sign"}
    response = await _request("POST", "/settings/plugins/aws", data=form)
    assert response.status_code == 422
    assert "Write each line as name = value." in response.text
    assert 'href="#field-settings.profiles">Profiles</a>' in response.text


async def test_object_scope_fields_save_per_block(act_as):
    act_as("ADMIN")
    form = {
        "revision": str(_doc("notion").revision),
        "policy.read.enabled": "on",
        "policy.write.enabled": "on",
        "policy.write.scope.pages": "abc123",
        "policy.write.scope.databases": "",
    }
    assert (await _request("POST", "/settings/plugins/notion", data=form)).status_code == 303
    assert _doc("notion").value["policy"]["write"] == {
        "enabled": True,
        "scope": {"pages": ["abc123"]},
    }


async def test_a_new_credential_needs_every_field_and_nothing_is_saved(act_as):
    act_as("ADMIN")
    before = _doc("jira").revision
    form = _jira_form(**{"credentials.jira.cloud_id": ""})
    response = await _request("POST", "/settings/plugins/jira", data=form)
    assert response.status_code == 422
    assert "Enter the cloud ID: Jira needs every field." in response.text
    assert 'href="#field-credentials.jira.cloud_id"' in response.text
    assert _doc("jira").revision == before
    assert credential_store().get("jira") is None


async def test_typing_only_the_secret_keeps_the_other_fields(act_as):
    act_as("ADMIN")
    seed_credential("jira", {"email": "sam@example.com", "token": JIRA_TOKEN, "cloud_id": "c1"})
    form = _jira_form(
        **{"credentials.jira.email": "sam@example.com", "credentials.jira.cloud_id": "c1"}
    )
    form["credentials.jira.token"] = "ATATTnewtokenvalue0000000000ZZZZ"
    assert (await _request("POST", "/settings/plugins/jira", data=form)).status_code == 303
    assert credential_store().get("jira")["token"] == "ATATTnewtokenvalue0000000000ZZZZ"


async def test_an_invalid_document_saves_nothing(act_as):
    act_as("ADMIN")
    _store("incident_io", {"settings": {}})
    before = _doc("incident_io").revision
    # incident_io has no writes: a crafted write toggle is ignored, not stored.
    form = {"revision": str(before), "policy.read.enabled": "on", "policy.write.enabled": "on"}
    assert (await _request("POST", "/settings/plugins/incident_io", data=form)).status_code == 303
    assert "write" not in _doc("incident_io").value.get("policy", {})


async def test_stale_revision_is_409(act_as):
    act_as("ADMIN")
    _store("jira", {"settings": {}})
    form = _jira_form(revision="0")
    response = await _request("POST", "/settings/plugins/jira", data=form)
    assert response.status_code == 409
    assert "These settings changed since you opened the page." in response.text
    assert credential_store().get("jira") is None


# --- members ---------------------------------------------------------------------


async def test_members_see_the_page_read_only(act_as):
    act_as("MEMBER")
    seed_credential("jira", {"email": "sam@example.com", "token": JIRA_TOKEN, "cloud_id": "c1"})
    html = (await _request("GET", "/settings/plugins/jira")).text
    for absent in ("data-save-form", "save-bar", "Disable…", "Enable</button>", "<input"):
        assert absent not in html
    assert "ATATT…Q8vk" in html and "sam@example.com" in html
    assert "<dt>Allow writes</dt><dd>Off</dd>" in html


async def test_member_posts_are_refused(act_as):
    act_as("MEMBER")
    seed_credential("jira", {"email": "sam@example.com", "token": JIRA_TOKEN, "cloud_id": "c1"})
    before = _doc("jira")
    for path in (
        "/settings/plugins/jira",
        "/settings/plugins/jira/enable",
        "/settings/plugins/jira/disable",
    ):
        response = await _request("POST", path, data=_jira_form(**{"credentials.jira.token": "x"}))
        assert response.status_code == 403, path
    assert _doc("jira") == before
    assert credential_store().get("jira")["token"] == JIRA_TOKEN


# --- parsing ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind, raw, expected, error",
    [
        ("int", "7", 7, None),
        ("int", "seven", None, "Enter a whole number."),
        ("float", "1.5", 1.5, None),
        ("float", "x", None, "Enter a number."),
        ("str", "  value ", "value", None),
        ("list[str]", "a\n\n b ", ["a", "b"], None),
    ],
)
def test_parse_form_by_type(kind, raw, expected, error):
    f = plugins_web.PageField(path="settings.x", label="X", type=kind)
    values, errors = plugins_web.parse_form(FormData({"settings.x": raw}), [f])
    if error:
        assert errors == [FieldError("settings.x", error)] and values == {}
    else:
        assert values == {"settings.x": expected} and errors == []


def test_parse_form_reads_toggles_and_empty_values():
    on = plugins_web.PageField(path="policy.read.enabled", label="R", type="bool")
    off = plugins_web.PageField(path="policy.write.enabled", label="W", type="bool")
    empty = plugins_web.PageField(path="settings.x", label="X", type="int")
    absent = plugins_web.PageField(path="settings.y", label="Y", type="str")
    form = FormData({"policy.read.enabled": "on", "settings.x": ""})
    values, errors = plugins_web.parse_form(form, [on, off, empty, absent])
    assert errors == []
    assert values["policy.read.enabled"] is True and values["policy.write.enabled"] is False
    assert values["settings.x"] is plugins_web._REMOVE and "settings.y" not in values


def test_choices_render_as_a_select_with_unlisted_values_kept():
    f = plugins_web.PageField(
        path="settings.mode", label="Mode", type="str", choices=(("fast", "Fast"),)
    )
    view = plugins_web.field_view(f, {"settings": {"mode": "odd"}}, None)
    assert view["type"] == "select"
    assert view["options"] == [
        ("", "Not set"),
        ("fast", "Fast"),
        ("odd", "odd (not a listed choice)"),
    ]


# --- enable and disable ----------------------------------------------------------

DATADOG = {"api_key": "dd-api-key-0000000000", "app_key": "dd-app-key-0000000000"}


async def test_enable_waits_for_the_credential(act_as):
    act_as("ADMIN")
    _store("datadog", {"enabled": False})
    html = (await _request("GET", "/settings/plugins/datadog")).text
    assert "Save the credential to enable it." in html
    assert "/settings/plugins/datadog/enable" not in html
    response = await _request("POST", "/settings/plugins/datadog/enable")
    assert response.status_code == 409
    assert "Save the Datadog credential first." in response.text
    assert _doc("datadog").value == {"enabled": False}


async def test_a_credential_saved_while_disabled_makes_enable_available(act_as):
    act_as("ADMIN")
    _store("datadog", {"enabled": False})
    form = {"revision": str(_doc("datadog").revision), "policy.read.enabled": "on"}
    form |= {f"credentials.datadog.{k}": v for k, v in DATADOG.items()}
    assert (await _request("POST", "/settings/plugins/datadog", data=form)).status_code == 303
    assert credential_store().get("datadog") == DATADOG
    assert _doc("datadog").value == {"enabled": False}  # saving never enables
    html = (await _request("GET", "/settings/plugins/datadog")).text
    assert 'hx-post="/settings/plugins/datadog/enable"' in html


async def test_enable_with_the_credential(act_as):
    act_as("ADMIN")
    _store("datadog", {"enabled": False, "settings": {"site": "app.datadoghq.com"}})
    seed_credential("datadog", DATADOG)
    response = await _request("POST", "/settings/plugins/datadog/enable")
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/plugins/datadog"
    assert _doc("datadog").value == {"enabled": True, "settings": {"site": "app.datadoghq.com"}}
    history = config_store.read_history(db_path(home_dir()))[0]
    assert (history.document, history.username) == ("plugin:datadog", "admin")


async def test_htmx_enable_answers_with_the_notice(act_as):
    act_as("ADMIN")
    _store("datadog", {"enabled": False})
    seed_credential("datadog", DATADOG)
    response = await _request("POST", "/settings/plugins/datadog/enable", headers=HTMX)
    assert response.status_code == 200
    assert "Datadog is enabled. New sessions get it." in response.text
    assert 'tone-ok">Enabled' in response.text


async def test_disable_is_confirmed_in_a_dialog(act_as):
    act_as("ADMIN")
    html = (await _request("GET", "/settings/plugins/jira")).text
    assert 'data-dialog-open="disable-jira"' in html
    dialog = html[html.index('<dialog id="disable-jira"') :]
    dialog = dialog[: dialog.index("</dialog>")]
    assert 'class="ui-dialog"' in dialog
    assert "This deletes the stored credential. Its settings are kept." in dialog
    assert "Running sessions lose access within 5 minutes." in dialog
    assert 'hx-post="/settings/plugins/jira/disable"' in dialog


async def test_the_tasks_plugin_is_always_enabled_and_has_no_tool_access(act_as):
    act_as("ADMIN")
    html = (await _request("GET", "/settings/plugins/tasks")).text
    assert "Always enabled: task sessions use it to finish or block." in html
    assert 'data-dialog-open="disable-tasks"' not in html and "Tool access" not in html
    response = await _request("POST", "/settings/plugins/tasks/disable", headers=HTMX)
    assert response.status_code == 409
    assert "is always enabled" in response.text
    tab = (await _request("GET", "/settings/plugins")).text
    assert 'href="/settings/plugins/tasks"' in tab


async def test_disable_deletes_the_credential_and_keeps_the_settings(act_as):
    act_as("ADMIN")
    _store("datadog", {"enabled": True, "settings": {"site": "app.datadoghq.com"}})
    seed_credential("datadog", DATADOG)
    response = await _request("POST", "/settings/plugins/datadog/disable", headers=HTMX)
    assert response.status_code == 200
    assert "Datadog is disabled and its credential deleted. Its settings are kept." in response.text
    assert credential_store().get("datadog") is None
    assert _doc("datadog").value == {"enabled": False, "settings": {"site": "app.datadoghq.com"}}


async def test_disable_keeps_the_admin_oauth_client(act_as):
    act_as("ADMIN")
    credential_store().put_oauth_client("google", "client-1", "secret-1")
    seed_credential("google", {"access_token": "tok", "refresh_token": "ref"})
    html = (await _request("GET", "/settings/plugins/google")).text
    assert "This disconnects the account and deletes its tokens." in html
    response = await _request("POST", "/settings/plugins/google/disable")
    assert response.status_code == 303
    assert credential_store().get("google") is None
    assert credential_store().oauth_client("google").client_id == "client-1"
    assert _doc("google").value["enabled"] is False


async def test_disable_with_the_store_locked_changes_nothing(act_as, monkeypatch):
    act_as("ADMIN")
    seed_credential("datadog", DATADOG)
    before = _doc("datadog")

    def locked(self, name):
        raise CredentialsLocked()

    monkeypatch.setattr(AuthService, "delete", locked)
    response = await _request("POST", "/settings/plugins/datadog/disable")
    assert response.status_code == 503
    assert "credentials key" in response.text
    assert _doc("datadog") == before
    assert credential_store().get("datadog") == DATADOG


async def test_oauth_plugins_wait_for_a_connection(act_as):
    act_as("ADMIN")
    _store("slack", {"enabled": False})
    html = (await _request("GET", "/settings/plugins/slack")).text
    assert "Connect an account to enable it." in html


# --- OAuth: the client, Connect and "Connected as" ---------------------------------

GOOGLE_SECRET = "GOCSPX-abcdefghw2Lm"


async def test_an_oauth_page_has_the_client_and_connect(act_as):
    act_as("ADMIN")
    _store("google", {"enabled": False})
    credential_store().put_oauth_client(
        "google", "123-abc.apps.googleusercontent.com", GOOGLE_SECRET
    )
    html = (await _request("GET", "/settings/plugins/google")).text
    assert 'value="123-abc.apps.googleusercontent.com"' in _input(html, "oauth_client.client_id")
    secret = _input(html, "oauth_client.client_secret")
    assert 'placeholder="…w2Lm"' in secret and "value=" not in secret
    assert GOOGLE_SECRET not in html
    assert '<dt>Redirect URI</dt><dd class="mono">http://test/auth/callback/google</dd>' in html
    assert 'data-oauth-connect="google"' in html and ">Connect Google Workspace</button>" in html
    assert '<script src="/static/settings/plugin.js" defer></script>' in html
    assert "No account connected. Connecting enables the plugin." in html
    assert "/settings/plugins/google/account" not in html  # nothing stored, nothing to look up


async def test_a_dynamic_client_plugin_has_no_client_fields(act_as):
    act_as("ADMIN")
    html = (await _request("GET", "/settings/plugins/notion")).text
    assert "oauth_client.client_id" not in html and "Redirect URI" not in html
    assert 'data-oauth-connect="notion"' in html


async def test_members_see_the_client_without_connect(act_as):
    act_as("MEMBER")
    credential_store().put_oauth_client("google", "cid", GOOGLE_SECRET)
    html = (await _request("GET", "/settings/plugins/google")).text
    assert '<dt>OAuth client ID</dt><dd class="mono">cid</dd>' in html
    assert "…w2Lm" in html
    assert "data-oauth-connect" not in html and "plugin.js" not in html


async def test_saving_the_oauth_client(act_as):
    act_as("ADMIN")
    revision = str(_doc("google").revision)
    form = {
        "revision": revision,
        "oauth_client.client_id": "cid",
        "oauth_client.client_secret": GOOGLE_SECRET,
    }
    assert (await _request("POST", "/settings/plugins/google", data=form)).status_code == 303
    assert credential_store().oauth_client("google").client_secret == GOOGLE_SECRET
    form = {
        "revision": revision,
        "oauth_client.client_id": "cid2",
        "oauth_client.client_secret": "",
    }
    assert (await _request("POST", "/settings/plugins/google", data=form)).status_code == 303
    client = credential_store().oauth_client("google")
    assert (client.client_id, client.client_secret) == ("cid2", GOOGLE_SECRET)


async def test_a_client_secret_needs_a_client_id(act_as):
    act_as("ADMIN")
    form = {
        "revision": str(_doc("slack").revision),
        "oauth_client.client_id": "",
        "oauth_client.client_secret": "shh-secret-value",
    }
    response = await _request("POST", "/settings/plugins/slack", data=form)
    assert response.status_code == 422
    assert (
        'href="#field-oauth_client.client_id">OAuth client ID</a>: Enter the OAuth client ID.'
        in response.text
    )
    assert credential_store().oauth_client("slack") is None


def _lookup_answers(monkeypatch, identity):
    from archie_orchestrator import oauth_identity

    async def found(token):
        assert token == "tok"
        return identity

    monkeypatch.setitem(oauth_identity.LOOKUPS, "google", found)


async def test_a_stored_token_loads_the_account(act_as, monkeypatch):
    from archie_orchestrator.oauth_identity import Identity

    act_as("MEMBER")
    seed_credential("google", {"access_token": "tok", "refresh_token": "ref"})
    html = (await _request("GET", "/settings/plugins/google")).text
    assert 'hx-get="/settings/plugins/google/account" hx-trigger="load"' in html
    _lookup_answers(monkeypatch, Identity(account="a@example.com"))
    response = await _request("GET", "/settings/plugins/google/account")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert "Connected as <strong>a@example.com</strong>" in response.text
    assert "tok" not in response.text


async def test_a_refused_token_asks_to_reconnect(act_as, monkeypatch):
    from archie_orchestrator.oauth_identity import REFUSED

    act_as("ADMIN")
    seed_credential("google", {"access_token": "tok"})
    _lookup_answers(monkeypatch, REFUSED)
    text = (await _request("GET", "/settings/plugins/google/account")).text
    assert "Reconnect to restore access." in text


async def test_an_expired_token_is_left_to_the_refresh_loop(act_as, monkeypatch):
    """A page load never refreshes: racing credential_refresh could spend a rotating
    refresh token twice (review)."""
    act_as("MEMBER")
    seed_credential(
        "google",
        {"access_token": "old", "refresh_token": "ref", "expires_at": "2020-01-01T00:00:00+00:00"},
    )

    async def refresh(self, name):
        raise AssertionError("the page must not refresh")

    async def lookup(token):
        raise AssertionError("an expired token isn't looked up")

    from archie_orchestrator import oauth_identity

    monkeypatch.setattr(AuthService, "refresh", refresh)
    monkeypatch.setitem(oauth_identity.LOOKUPS, "google", lookup)
    text = (await _request("GET", "/settings/plugins/google/account")).text
    assert "<p>Connected</p>" in text
    assert (
        "The access token has expired. It renews automatically while the plugin is enabled." in text
    )


async def test_notion_has_no_lookup_and_reads_connected(act_as):
    act_as("ADMIN")
    seed_credential("notion", {"access_token": "tok", "client_id": "dyn"})
    text = (await _request("GET", "/settings/plugins/notion/account")).text
    assert "<p>Connected</p>" in text and "Connected as" not in text


async def test_the_account_of_a_static_plugin_is_404(act_as):
    act_as("ADMIN")
    assert (await _request("GET", "/settings/plugins/jira/account")).status_code == 404


async def test_connecting_enables_the_plugin(act_as, monkeypatch):
    act_as("ADMIN")
    _store("google", {"enabled": False, "settings": {"timezone": "UTC"}})
    credential_store().put_oauth_client("google", "client", None)

    class Tokens:
        async def request(self, method, url, **kwargs):
            return httpx.Response(200, json={"access_token": "access", "expires_in": 3600})

    service = AuthService(NexusConfig(), transport=Tokens())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    login = await _request("POST", "/api/auth/login/google")
    assert login.status_code == 200, login.text  # a disabled plugin can connect
    flow = service.flows.flows[login.json()["flow_id"]]
    callback = await _request(
        "GET", "/auth/callback/google", params={"state": flow.state, "code": "abc"}
    )
    assert callback.status_code == 200
    assert _doc("google").value == {"enabled": True, "settings": {"timezone": "UTC"}}
    entry = config_store.read_history(db_path(home_dir()))[0]
    assert (entry.document, entry.user_id) == ("plugin:google", "admin-1")


# --- the old Credentials page ------------------------------------------------------


async def test_the_credentials_page_redirects_to_the_plugins_tab(act_as):
    act_as("MEMBER")
    response = await _request("GET", "/auth")
    assert (response.status_code, response.headers["location"]) == (303, "/settings/plugins")
    html = (await _request("GET", "/settings/plugins")).text
    assert "Credentials" not in html and 'href="/auth"' not in html


@pytest.mark.parametrize(
    "path",
    [
        "/auth/credentials/jira",
        "/auth/credentials/jira/delete",
        "/auth/clients/google",
        "/auth/clients/google/delete",
    ],
)
async def test_the_credentials_page_forms_are_gone(act_as, path):
    act_as("ADMIN")
    response = await _request("POST", path, data={"token": "x"})
    assert response.status_code in (404, 405)
    assert credential_store().get("jira") is None


# --- review fixes ---------------------------------------------------------------


async def test_connect_refreshes_the_forms_revision(act_as):
    """Connecting saves enabled: true, so plugin.js swaps the revision in with the status."""
    act_as("ADMIN")
    html = (await _request("GET", "/settings/plugins/google")).text
    assert re.search(
        r'<input type="hidden" id="plugin-revision" name="revision" value="\d+">', html
    )
    script = (Path(plugins_web.__file__).parent / "static" / "settings" / "plugin.js").read_text()
    assert '"#plugin-revision"' in script


async def test_a_locked_store_blocks_only_a_client_change(act_as, monkeypatch):
    act_as("ADMIN")

    def locked(request, name):
        raise CredentialsLocked()

    monkeypatch.setattr(plugins_web, "_stored_client", locked)
    form = {
        "revision": str(_doc("google").revision),
        "settings.timezone": "UTC",
        "policy.read.enabled": "on",
        "oauth_client.client_id": "",
        "oauth_client.client_secret": "",
    }
    assert (await _request("POST", "/settings/plugins/google", data=form)).status_code == 303
    assert _doc("google").value["settings"] == {"timezone": "UTC"}
    form |= {"revision": str(_doc("google").revision), "oauth_client.client_secret": "s3cret-value"}
    response = await _request("POST", "/settings/plugins/google", data=form)
    assert response.status_code == 422 and "credentials key" in response.text


async def test_a_failed_enable_after_connecting_still_completes_the_login(act_as, monkeypatch):
    act_as("ADMIN")
    _store("google", {"enabled": False})
    credential_store().put_oauth_client("google", "client", None)

    class Tokens:
        async def request(self, method, url, **kwargs):
            return httpx.Response(200, json={"access_token": "access"})

    def conflict(*args, **kwargs):
        raise config_store.ConfigConflict("plugin:google", 9)

    service = AuthService(NexusConfig(), transport=Tokens())
    monkeypatch.setattr(app.state, "auth_service", service, raising=False)
    monkeypatch.setattr(config_store, "set_plugin_enabled", conflict)
    login = await _request("POST", "/api/auth/login/google")
    flow = service.flows.flows[login.json()["flow_id"]]
    callback = await _request(
        "GET", "/auth/callback/google", params={"state": flow.state, "code": "abc"}
    )
    assert callback.status_code == 200 and flow.status == "succeeded"
    assert credential_store().get("google")["access_token"] == "access"
    assert _doc("google").value == {"enabled": False}


NUMERIC = """\
name: demo
title: Demo
summary: A plugin with numbers.
settings:
  limit: {type: int, min: 1, max: 10, default: 5, label: Limit}
  ratio: {type: float, label: Ratio}
  mode:
    type: str
    label: Mode
    choices: [fast, {value: slow, label: Slow and careful}]
"""


@pytest.fixture
def demo_plugin(monkeypatch, tmp_path):
    """Only a credential-free plugin with constrained settings (manifests load per call)."""
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "plugin.yaml").write_text(NUMERIC)
    monkeypatch.setenv("ARCHIE_PLUGINS_DIR", str(tmp_path))


async def test_constrained_settings_render_and_validate(act_as, demo_plugin):
    act_as("ADMIN")
    html = (await _request("GET", "/settings/plugins/demo")).text
    limit = _input(html, "settings.limit")
    assert 'min="1"' in limit and 'max="10"' in limit and 'step="1"' in limit
    assert 'step="any"' in _input(html, "settings.ratio")
    assert '<option value="slow">Slow and careful</option>' in html
    assert 'tone-ok">Enabled' in html  # no credential: enabled by default
    form = {"revision": "0", "settings.limit": "11", "settings.ratio": "", "settings.mode": ""}
    response = await _request("POST", "/settings/plugins/demo", data=form)
    assert response.status_code == 422
    assert 'href="#field-settings.limit">Limit</a>' in response.text
    form = {
        "revision": "0",
        "settings.limit": "x",
        "settings.ratio": "0.5",
        "settings.mode": "slow",
    }
    response = await _request("POST", "/settings/plugins/demo", data=form)
    assert response.status_code == 422 and "Enter a whole number." in response.text
    form["settings.limit"] = "7"
    assert (await _request("POST", "/settings/plugins/demo", data=form)).status_code == 303
    assert _doc("demo").value == {"settings": {"limit": 7, "ratio": 0.5, "mode": "slow"}}


async def test_a_plugin_without_a_credential_enables_and_disables_directly(act_as, demo_plugin):
    act_as("ADMIN")
    response = await _request("POST", "/settings/plugins/demo/disable", headers=HTMX)
    assert "Demo is disabled. Its settings are kept." in response.text
    assert 'hx-post="/settings/plugins/demo/enable"' in response.text
    assert (await _request("POST", "/settings/plugins/demo/enable")).status_code == 303
    assert _doc("demo").value == {"enabled": True}
