"""The ``/auth`` credentials page and its form routes: one section of stored
credentials, forms and writes for admins only."""

import re
from datetime import UTC, datetime

import pytest
from archie_orchestrator import access, crypto
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.users import User
from archie_shared.plugins.config import PluginConfig
from archie_shared.plugins.manifest import load_manifests
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import (
    credential_rows,
    credential_store,
    seed_credential,
    stored_credential,
)


def _user(user_id: str, role: str) -> User:
    return User(
        user_id=user_id,
        username=user_id,
        password_hash="",
        totp_secret=None,
        role=role,
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )


ADMIN = _user("root", "ADMIN")
MEMBER = _user("alice", "MEMBER")
ORIGIN = {"Origin": "http://test"}
# Plugins that declare a credential are off until enabled (plan 127).
CONFIG = NexusConfig(plugins={pid: PluginConfig(enabled=True) for pid in load_manifests()})


@pytest.fixture(autouse=True)
def _app_state(monkeypatch):
    monkeypatch.setattr(app.state, "config", CONFIG, raising=False)
    monkeypatch.setattr(app.state, "start_time", datetime.now(UTC), raising=False)
    monkeypatch.setattr(app.state, "auth_service", AuthService(CONFIG), raising=False)


@pytest.fixture
def act_as(monkeypatch):
    """Make requests act as ``user``, logged in by cookie as a browser is."""

    def _act(user: User) -> None:
        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "cookie"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _section(html: str, heading: str) -> str:
    """The page's ``<section>`` whose heading is ``heading``."""
    start = html.index(f">{heading}</h2>")
    end = html.find("</section>", start)
    return html[start:end]


def _row(html: str, row_id: str) -> str:
    start = html.index(f'id="{row_id}"')
    return html[start : html.index("</tr>", start)]


@pytest.mark.asyncio
async def test_member_sees_every_providers_state_and_no_forms(act_as):
    seed_credential("jira", {"email": "e", "token": "jira-secret", "cloud_id": "c"})
    seed_credential("google", {"access_token": "ya29-secret", "refresh_token": "1//r"})
    act_as(MEMBER)
    async with _client() as http:
        response = await http.get("/auth")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "Your credentials" not in response.text and ">System</h3>" not in response.text
    section = _section(response.text, "Providers")
    for provider in AuthService(CONFIG).provider_names():
        assert f'id="credential-{provider}"' in section
    assert ">Set</span>" in _row(section, "credential-jira")
    assert ">Valid</span>" in _row(section, "credential-google")
    assert ">Not set</span>" in _row(section, "credential-bedrock")
    assert "<form" not in section and 'action="/auth/' not in response.text
    assert "data-action=" not in response.text  # no Connect or Refresh either
    assert "Only an admin can change them" in section
    assert "OAuth clients" not in response.text
    assert "jira-secret" not in response.text and "ya29-secret" not in response.text
    assert 'href="/insights"' in response.text  # insights are open to members


@pytest.mark.asyncio
async def test_admin_sees_forms_for_every_provider(act_as):
    act_as(ADMIN)
    async with _client() as http:
        response = await http.get("/auth")

    section = _section(response.text, "Providers")
    jira = _row(section, "credential-jira")
    assert 'action="/auth/credentials/jira"' in jira
    for field in ("email", "token", "cloud_id"):
        assert f'<label for="field-jira-{field}">{field}</label>' in jira
    # Attribute order comes from the field macro; match the input by type and name.
    assert re.search(r'<input type="password"[^>]*\bname="token"', jira)
    assert re.search(r'<input type="text"[^>]*\bname="email"', jira)
    assert 'autocomplete="off"' in jira and "value=" not in jira
    google = _row(section, "credential-google")
    assert 'data-action="login"' in google and "Connect" in google
    assert 'action="/auth/credentials/bedrock"' in section
    assert 'action="/auth/credentials/openai"' in section
    assert "Only an admin can change them" not in section


@pytest.mark.asyncio
async def test_admin_post_saves_the_static_credential_encrypted(act_as):
    act_as(ADMIN)
    seed_credential("jira", {"email": "r@x", "token": "old-tok", "cloud_id": "c"})
    fields = {"email": "a@example.com", "token": "new-jira-token", "cloud_id": "cloud-1"}
    async with _client() as http:
        response = await http.post("/auth/credentials/jira", data=fields, headers=ORIGIN)
        page = await http.get(response.headers["location"])

    assert response.status_code == 303
    assert response.headers["location"] == "/auth?ok=saved&provider=jira"
    assert stored_credential("jira") == fields
    [row] = credential_rows()
    assert row["provider"] == "jira"
    assert row["secret"].startswith("v1.")
    assert not any(value in row["secret"] for value in fields.values())
    assert "Saved the jira credential." in page.text
    assert ">Set</span>" in _row(page.text, "credential-jira")
    assert "new-jira-token" not in page.text


@pytest.mark.asyncio
async def test_a_missing_field_is_refused_without_echoing_values(act_as):
    act_as(ADMIN)
    async with _client() as http:
        response = await http.post(
            "/auth/credentials/jira",
            data={"email": "a@example.com", "token": "half-typed-secret", "cloud_id": ""},
            headers=ORIGIN,
        )
        page = await http.get(response.headers["location"])

    assert response.status_code == 303
    assert "half-typed-secret" not in response.headers["location"]
    assert response.headers["location"] == "/auth?error=missing&provider=jira"
    assert stored_credential("jira") is None
    assert "Fill in every field for jira." in page.text


@pytest.mark.asyncio
async def test_the_page_never_contains_a_stored_secret(act_as):
    act_as(ADMIN)
    seed_credential("github", {"personal_token": "gh-secret-p", "work_token": "gh-secret-w"})
    seed_credential("openai", {"api_key": "sk-system-secret"})
    seed_credential("google", {"access_token": "ya29-secret", "refresh_token": "1//r"})
    credential_store().put_oauth_client("google", "g-client", "g-client-secret")
    async with _client() as http:
        response = await http.get("/auth")

    assert response.status_code == 200
    for secret in ("gh-secret-p", "gh-secret-w", "sk-system-secret", "ya29-secret", "1//r"):
        assert secret not in response.text
    assert "g-client-secret" not in response.text
    assert ">Set</span>" in _row(response.text, "credential-github")


@pytest.mark.asyncio
async def test_admin_sees_oauth_clients(act_as):
    act_as(ADMIN)
    credential_store().put_oauth_client("google", "g-client", "g-client-secret")
    async with _client() as http:
        response = await http.get("/auth")

    openai = _row(_section(response.text, "Providers"), "credential-openai")
    assert re.search(r'<input type="password"[^>]*\bname="api_key"', openai)
    clients = _section(response.text, "OAuth clients")
    google = _row(clients, "client-google")
    assert "g-client" in google and ">Set</span>" in google
    assert 'action="/auth/clients/google"' in google
    assert 'action="/auth/clients/google/delete"' in google
    slack = _row(clients, "client-slack")
    assert ">Not set</span>" in slack and "/delete" not in slack
    assert "client-notion" not in clients
    assert 'href="/insights"' in response.text


@pytest.mark.asyncio
async def test_admin_saves_a_credential_and_an_oauth_client(act_as):
    act_as(ADMIN)
    async with _client() as http:
        system = await http.post(
            "/auth/credentials/openai", data={"api_key": "sk-new"}, headers=ORIGIN
        )
        client = await http.post(
            "/auth/clients/google",
            data={"client_id": "g-id", "client_secret": "g-secret"},
            headers=ORIGIN,
        )

    assert system.status_code == 303 and client.status_code == 303
    assert client.headers["location"] == "/auth?ok=client_saved&provider=google"
    assert stored_credential("openai") == {"api_key": "sk-new"}
    assert [r["provider"] for r in credential_rows()] == ["openai"]
    stored = credential_store().oauth_client("google")
    assert (stored.client_id, stored.client_secret) == ("g-id", "g-secret")


@pytest.mark.asyncio
async def test_the_client_form_without_a_secret_keeps_the_stored_one(act_as):
    act_as(ADMIN)
    credential_store().put_oauth_client("google", "g-old", "g-secret")
    async with _client() as http:
        changed = await http.post(
            "/auth/clients/google", data={"client_id": "g-new", "client_secret": ""}, headers=ORIGIN
        )
        new = await http.post("/auth/clients/slack", data={"client_id": "s-id"}, headers=ORIGIN)
        page = await http.get("/auth")

    assert changed.headers["location"] == "/auth?ok=client_saved&provider=google"
    assert new.headers["location"] == "/auth?ok=client_saved&provider=slack"
    stored = credential_store().oauth_client("google")
    assert (stored.client_id, stored.client_secret) == ("g-new", "g-secret")
    assert credential_store().oauth_client("slack").client_secret is None  # a public client
    clients = _section(page.text, "OAuth clients")
    assert ">Set</span>" in _row(clients, "client-google")
    assert "leave the secret empty to keep the current secret" in clients.lower()
    assert "Remove the client to clear it" in clients


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/auth/credentials/jira", {"email": "m", "token": "member-tok", "cloud_id": "c"}),
        ("/auth/credentials/jira/delete", {}),
        ("/auth/credentials/openai", {"api_key": "sk-member"}),
        ("/auth/credentials/bedrock/delete", {}),
        ("/auth/credentials/nope", {"x": "y"}),
        ("/auth/clients/google", {"client_id": "g-id", "client_secret": "s"}),
        ("/auth/clients/google/delete", {}),
    ],
)
async def test_member_writes_are_forbidden(act_as, path, data):
    """Every credential or client write by a member is the 403 page."""
    jira = {"email": "e", "token": "t", "cloud_id": "c"}
    seed_credential("jira", jira)
    seed_credential("bedrock", {"aws_access_key_id": "a"})
    credential_store().put_oauth_client("google", "kept", None)
    act_as(MEMBER)
    async with _client() as http:
        response = await http.post(path, data=data, headers=ORIGIN)

    assert response.status_code == 403
    assert "Admin required" in response.text
    assert stored_credential("jira") == jira
    assert stored_credential("openai") is None
    assert stored_credential("bedrock") == {"aws_access_key_id": "a"}
    assert credential_store().oauth_client("google").client_id == "kept"


@pytest.mark.asyncio
async def test_admin_removes_a_credential_and_a_client(act_as):
    seed_credential("jira", {"email": "e", "token": "t", "cloud_id": "c"})
    seed_credential("github", {"personal_token": "p", "work_token": "w"})
    credential_store().put_oauth_client("google", "g-id", "g-secret")
    act_as(ADMIN)
    async with _client() as http:
        page = await http.get("/auth")
        removed = await http.post("/auth/credentials/jira/delete", headers=ORIGIN)
        client = await http.post("/auth/clients/google/delete", headers=ORIGIN)

    assert 'action="/auth/credentials/jira/delete"' in _row(page.text, "credential-jira")
    assert removed.headers["location"] == "/auth?ok=removed&provider=jira"
    assert stored_credential("jira") is None
    assert stored_credential("github") is not None
    assert client.headers["location"] == "/auth?ok=client_removed&provider=google"
    assert credential_store().oauth_client("google") is None


@pytest.mark.asyncio
async def test_unknown_provider_and_crafted_notices(act_as):
    act_as(ADMIN)
    async with _client() as http:
        unknown = await http.post("/auth/credentials/nope", data={"x": "y"}, headers=ORIGIN)
        crafted = await http.get("/auth?error=<b>evil</b>&provider=<script>")
        known = await http.get("/auth?error=unknown&provider=<script>")

    assert unknown.headers["location"] == "/auth?error=unknown&provider=nope"
    assert "evil" not in crafted.text
    assert "<script>" not in known.text.split("<script>\nconst message")[0]
    assert "Unknown or disabled provider." in known.text


@pytest.mark.asyncio
async def test_without_a_key_the_page_says_so_and_writes_are_refused(act_as):
    act_as(MEMBER)
    crypto.set_key(None)
    async with _client() as http:
        page = await http.get("/auth")
        member = await http.post(
            "/auth/credentials/jira",
            data={"email": "e", "token": "t", "cloud_id": "c"},
            headers=ORIGIN,
        )
        act_as(ADMIN)
        admin = await http.post(
            "/auth/credentials/jira",
            data={"email": "e", "token": "t", "cloud_id": "c"},
            headers=ORIGIN,
        )

    assert page.status_code == 200
    assert "credentials key is not set up" in page.text
    assert 'action="/auth/credentials/jira"' not in page.text
    assert member.status_code == 403
    # An admin is sent to set the key up first.
    assert (admin.status_code, admin.headers["location"]) == (303, "/admin/key")


@pytest.mark.asyncio
async def test_auth_status_endpoint_remains_json(act_as):
    act_as(MEMBER)
    async with _client() as http:
        response = await http.get("/api/auth/status")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert {item["provider"] for item in response.json()} >= {"bedrock", "jira"}


# --- the design system page (#92) ------------------------------------------


def _main(html: str) -> str:
    return html[html.index("<main>") : html.index("</main>")]


def _dialog(html: str, dialog_id: str) -> str:
    return re.search(rf'<dialog id="{dialog_id}".*?</dialog>', html, re.S).group(0)


@pytest.mark.asyncio
async def test_page_is_on_the_shell_under_the_csp(act_as):
    from archie_orchestrator.web import VIEWER_CSP

    act_as(ADMIN)
    async with _client() as http:
        response = await http.get("/auth")

    html = response.text
    assert response.headers["content-security-policy"] == VIEWER_CSP
    assert response.headers["cache-control"] == "no-store"
    assert '<a href="/auth" aria-current="page">Credentials</a>' in html
    assert '<script src="/static/auth/auth.js" defer></script>' in html
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    assert "/static/style.css" not in html
    assert '<div id="auth-message" class="notice" role="status" hidden><p></p></div>' in html


@pytest.mark.asyncio
async def test_static_provider_has_one_button_opening_its_dialog(act_as):
    seed_credential("jira", {"email": "e", "token": "jira-secret", "cloud_id": "c"})
    act_as(ADMIN)
    async with _client() as http:
        html = (await http.get("/auth")).text

    jira, bedrock = _row(html, "credential-jira"), _row(html, "credential-bedrock")
    assert jira.count("data-dialog-open=") == 1
    assert 'data-dialog-open="cred-jira">Configure</button>' in jira
    assert 'data-dialog-open="cred-bedrock">Set up</button>' in bedrock
    dialog = _dialog(html, "cred-jira")
    assert '<form method="post" action="/auth/credentials/jira"' in dialog
    assert 'formaction="/auth/credentials/jira/delete"' in dialog
    assert "value=" not in re.search(r'<input[^>]*name="token"[^>]*>', dialog).group(0)
    assert "jira-secret" not in html
    assert "formaction=" not in _dialog(html, "cred-bedrock")  # nothing to remove


@pytest.mark.asyncio
async def test_oauth_provider_has_connect_refresh_and_a_confirmed_remove(act_as):
    seed_credential("google", {"access_token": "ya29-secret", "refresh_token": "1//r"})
    act_as(ADMIN)
    async with _client() as http:
        html = (await http.get("/auth")).text

    google, slack = _row(html, "credential-google"), _row(html, "credential-slack")
    assert re.search(r'data-action="login"[^>]*>Reconnect</button>', google)
    assert 'data-action="refresh"' in google
    assert re.search(r'data-action="login"[^>]*>Connect</button>', slack)
    assert 'data-action="refresh"' not in slack and "remove-slack" not in slack
    confirm = _dialog(html, "remove-google")
    assert '<form method="post" action="/auth/credentials/google/delete"' in confirm
    assert '<button type="submit" class="danger">Remove</button>' in confirm


@pytest.mark.asyncio
async def test_oauth_client_dialog_has_a_write_only_secret(act_as):
    from tests.credential_fakes import credential_store

    credential_store().put_oauth_client("google", "g-client", "g-secret")
    act_as(ADMIN)
    async with _client() as http:
        html = (await http.get("/auth")).text

    dialog = _dialog(html, "client-dialog-google")
    assert '<form method="post" action="/auth/clients/google"' in dialog
    assert re.search(r'<input type="text"[^>]*name="client_id"[^>]*value="g-client"', dialog)
    secret = re.search(r'<input type="password"[^>]*name="client_secret"[^>]*>', dialog).group(0)
    assert "value=" not in secret and "g-secret" not in html
    assert "Leave it empty to keep the current value." in dialog
    assert 'formaction="/auth/clients/google/delete"' in dialog
    assert '<span class="badge tone-ok">Set</span>' in _row(html, "client-google")


@pytest.mark.asyncio
async def test_member_view_is_read_only_inside_main(act_as):
    act_as(MEMBER)
    async with _client() as http:
        main = _main((await http.get("/auth")).text)

    assert '<span class="badge tone-neutral">Not set</span>' in main
    for absent in ("<form", "<dialog", "data-action", "data-dialog-open", "OAuth clients"):
        assert absent not in main


@pytest.mark.asyncio
async def test_every_dialog_opener_names_a_unique_dialog(act_as):
    seed_credential("google", {"access_token": "ya29-secret", "refresh_token": "1//r"})
    act_as(ADMIN)
    async with _client() as http:
        html = (await http.get("/auth")).text

    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    for target in re.findall(r'data-dialog-open="([^"]+)"', html):
        assert f'<dialog id="{target}"' in html


def test_every_credential_state_has_a_badge():
    from archie_orchestrator.credentials_web import STATE_BADGES

    assert STATE_BADGES == {
        "valid": ("Valid", "ok"),
        "configured": ("Set", "ok"),
        "expired": ("Expired", "warn"),
        "needs_reauthentication": ("Needs login", "err"),
        "missing": ("Not set", "neutral"),
        "unavailable": ("Unavailable", "err"),
    }
