"""Settings › Plugins (plugins_web.py, plan 127): cards, plugin pages, saves, members."""

from __future__ import annotations

import re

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
