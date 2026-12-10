"""Settings › Schedules (settings_web.py, schedule_forms.py, plan 130): list, create, edit."""

from __future__ import annotations

import re

import pytest
from archie_orchestrator import access, config_store, crypto, schedules
from archie_orchestrator.app import app
from archie_orchestrator.auth import AuthService
from archie_orchestrator.store import TaskStore, db_path, migrate
from archie_orchestrator.users import User
from archie_shared.config import home_dir
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.credential_fakes import TEST_KEY

HTMX = {"HX-Request": "true"}
CRON = "0 9 * * 1-5"
NIGHTLY = {"title": "Nightly review", "cron": CRON, "brief": "Review yesterday's work."}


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


@pytest.fixture
def act_as(monkeypatch):
    """Make requests act as the given role (by bearer, as the CLI does)."""

    def _act(role: str) -> None:
        user = User(
            user_id=f"{role.lower()}-1",
            username=role.lower(),
            password_hash="",
            totp_secret=None,
            role=role,
            state="ACTIVE",
            created_at="2026-01-01T00:00:00+00:00",
        )

        async def resolve(scope, policy):
            scope.setdefault("state", {})["login_via"] = "bearer"
            return user

        monkeypatch.setattr(access, "resolve_user", resolve)

    return _act


async def _request(method: str, path: str, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _stored(name: str) -> config_store.StoredDocument:
    return config_store.read_document(db_path(home_dir()), schedules.schedule_document(name))


def _store(name: str, value: dict | None = None) -> config_store.StoredDocument:
    """Save schedule ``name`` straight through the config store (as the API does)."""
    current = _stored(name)
    return config_store.save_document(
        db_path(home_dir()),
        current.document,
        {**NIGHTLY, **(value or {})},
        revision=current.revision,
        user_id="u",
        username="simon",
    )


def _form(stored: config_store.StoredDocument | None = None, **overrides: str) -> dict[str, str]:
    """A schedule form as the page submits it (enabled is a checked toggle)."""
    form = {
        "revision": str(stored.revision if stored else 0),
        **NIGHTLY,
        "timezone": "UTC",
        "enabled": "on",
        "workspace": "",
        "backend": "",
        "model": "",
    }
    form.update(overrides)
    return {key: value for key, value in form.items() if value is not None}


def _input(html: str, name: str) -> str:
    found = re.search(rf'<(?:input|select|textarea)\b[^>]*\bname="{re.escape(name)}"[^>]*>', html)
    assert found, f"no field {name}"
    return found[0]


def _value(html: str, name: str) -> str | None:
    match = re.search(r'\bvalue="([^"]*)"', _input(html, name))
    return match.group(1) if match else None


# --- the list ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_schedules_tab_is_listed_and_current():
    response = await _request("GET", "/settings/schedules")
    assert response.status_code == 200
    html = response.text
    assert '<a href="/settings/schedules" aria-current="page">Schedules</a>' in html
    assert "No schedules yet." in html
    assert 'href="/settings/schedules/_new"' in html


@pytest.mark.asyncio
async def test_the_list_shows_each_stored_schedule_and_its_last_run():
    _store("nightly", {"timezone": "Europe/London"})
    _store("weekly", {"title": "Weekly digest", "cron": "0 8 * * 1", "enabled": False})
    TaskStore(db_path(home_dir())).set_meta(
        schedules.last_run_key("nightly"), "2026-05-01T09:00:00+00:00"
    )
    html = (await _request("GET", "/settings/schedules")).text
    rows = re.findall(r"<tr>(.*?)</tr>", html.split("<tbody>")[1], re.S)
    assert len(rows) == 2
    nightly, weekly = rows
    assert '<a href="/settings/schedules/nightly">nightly</a>' in nightly
    for text in ("Nightly review", CRON, "Europe/London", "Enabled", "2026-05-01 09:00 UTC"):
        assert text in nightly
    assert '<a href="/settings/schedules/weekly">weekly</a>' in weekly
    for text in ("Weekly digest", "0 8 * * 1", "Disabled", "never"):
        assert text in weekly


@pytest.mark.asyncio
async def test_a_stored_schedule_that_no_longer_validates_is_listed_as_invalid():
    _store("nightly")
    db = db_path(home_dir())
    with config_store._transaction(db) as conn:  # as an old or hand-edited row would be
        conn.execute(
            "UPDATE config SET value = ? WHERE document = ?",
            ('{"cron": "nope"}', "schedule:nightly"),
        )
    html = (await _request("GET", "/settings/schedules")).text
    assert "Invalid" in html and "/settings/schedules/nightly" in html
    assert (await _request("GET", "/settings/schedules/nightly")).status_code == 200


# --- create --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_new_form_has_a_name_and_every_field():
    response = await _request("GET", "/settings/schedules/_new")
    assert response.status_code == 200
    html = response.text
    assert "data-save-form" in html
    assert _value(html, "revision") == "0"
    assert 'action="/settings/schedules/_new"' in html
    for name in ("name", "title", "cron", "timezone", "enabled", "workspace", "backend", "model"):
        _input(html, name)
    assert _value(html, "timezone") == "UTC"
    assert "<textarea" in _input(html, "brief")
    assert "checked" in _input(html, "enabled")


@pytest.mark.asyncio
async def test_a_plain_create_saves_and_redirects_to_the_schedule():
    response = await _request(
        "POST", "/settings/schedules/_new", data={**_form(), "name": "nightly"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/schedules/nightly?saved=1"
    stored = _stored("nightly")
    assert stored.revision == 1
    # Fields at their defaults (and empty optional ones) aren't pinned.
    assert stored.value == NIGHTLY
    page = await _request("GET", "/settings/schedules/nightly?saved=1")
    assert "Saved" in page.text
    assert _value(page.text, "cron") == CRON
    assert "Review yesterday&#39;s work.</textarea>" in page.text


@pytest.mark.asyncio
async def test_an_htmx_create_answers_the_saved_page_and_moves_the_address():
    response = await _request(
        "POST",
        "/settings/schedules/_new",
        data={**_form(backend="kiro", model="gpt-5.6-luna"), "name": "nightly"},
        headers=HTMX,
    )
    assert response.status_code == 200
    assert response.headers["hx-push-url"] == "/settings/schedules/nightly"
    assert "Saved" in response.text
    assert 'action="/settings/schedules/nightly"' in response.text
    assert _value(response.text, "revision") == "1"
    assert _stored("nightly").value == {**NIGHTLY, "backend": "kiro", "model": "gpt-5.6-luna"}
    # The same document the API reads, so the scheduler sees it.
    stored = config_store.effective_value("schedule:nightly", _stored("nightly").value)
    assert stored["timezone"] == "UTC" and stored["enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "Night ly", "_new", "-x", "a" * 64])
async def test_a_bad_name_is_a_field_error_and_saves_nothing(name):
    response = await _request("POST", "/settings/schedules/_new", data={**_form(), "name": name})
    assert response.status_code == 422
    assert '<a href="#field-name">Name</a>' in response.text
    assert "lower-case letters" in response.text or "Enter a name" in response.text
    assert (
        config_store.read_documents(db_path(home_dir()))
        .keys()
        .isdisjoint({f"schedule:{n}" for n in (name, "check")})
    )


@pytest.mark.asyncio
async def test_creating_an_existing_name_is_refused():
    _store("nightly")
    before = _stored("nightly")
    response = await _request(
        "POST", "/settings/schedules/_new", data={**_form(title="Other"), "name": "nightly"}
    )
    assert response.status_code == 422
    assert "A schedule named &#39;nightly&#39; already exists." in response.text
    assert _stored("nightly") == before


# --- edit ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_page_shows_the_stored_values():
    _store("nightly", {"timezone": "Europe/London", "backend": "kiro", "workspace": "chat"})
    response = await _request("GET", "/settings/schedules/nightly")
    assert response.status_code == 200
    html = response.text
    assert response.headers["cache-control"] == "no-store"
    assert 'action="/settings/schedules/nightly"' in html
    assert _value(html, "revision") == "1"
    assert 'name="name"' not in html
    assert _value(html, "title") == "Nightly review"
    assert _value(html, "timezone") == "Europe/London"
    assert _value(html, "workspace") == "chat"
    assert re.search(r'<option value="kiro" selected>', html)
    assert "Last run: never" in html


@pytest.mark.asyncio
async def test_an_edit_saves_every_field_and_records_history():
    stored = _store("nightly")
    response = await _request(
        "POST",
        "/settings/schedules/nightly",
        data=_form(
            stored,
            title="Morning review",
            cron="30 6 * * *",
            timezone="Europe/London",
            enabled=None,
            workspace="chat",
            backend="native",
            model="bedrock-claude-opus-5-5",
            brief="Line one\r\nLine two",
        ),
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/schedules/nightly?saved=1"
    saved = _stored("nightly")
    assert saved.revision == 2
    assert saved.value == {
        "title": "Morning review",
        "cron": "30 6 * * *",
        "brief": "Line one\nLine two",
        "timezone": "Europe/London",
        "enabled": False,
        "workspace": "chat",
        "backend": "native",
        "model": "bedrock-claude-opus-5-5",
    }
    history = (await _request("GET", "/settings/history")).text
    assert "<td>Schedule nightly</td>" in history
    assert "cron: &#34;0 9 * * 1-5&#34; → &#34;30 6 * * *&#34;" in history
    assert "enabled: default → false" in history


@pytest.mark.asyncio
async def test_emptying_an_optional_field_removes_it():
    stored = _store("nightly", {"workspace": "chat", "backend": "kiro", "model": "m"})
    response = await _request("POST", "/settings/schedules/nightly", data=_form(stored))
    assert response.status_code == 303
    assert _stored("nightly").value == NIGHTLY


@pytest.mark.asyncio
async def test_saving_unchanged_values_stores_nothing():
    stored = _store("nightly")
    response = await _request("POST", "/settings/schedules/nightly", data=_form(stored))
    assert response.status_code == 303
    assert _stored("nightly") == stored


@pytest.mark.asyncio
async def test_an_htmx_edit_answers_the_saved_page_without_moving_the_address():
    stored = _store("nightly")
    response = await _request(
        "POST", "/settings/schedules/nightly", data=_form(stored, title="New"), headers=HTMX
    )
    assert response.status_code == 200
    assert "hx-push-url" not in response.headers
    assert "Saved" in response.text and _value(response.text, "title") == "New"


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, HTMX])
@pytest.mark.parametrize(
    ("field", "value", "label", "message"),
    [
        ("cron", "every day", "Cron expression", "Not a cron expression: expected 5 fields"),
        ("cron", "61 * * * *", "Cron expression", "minute: 61 is outside 0-59"),
        ("timezone", "Mars/Base", "Time zone", "&#39;Mars/Base&#39; isn&#39;t a time zone."),
        ("brief", "  \n ", "Brief", "Enter the schedule&#39;s brief."),
        ("title", "", "Title", "Enter the schedule&#39;s title."),
        ("backend", "gemini", "Backend", ""),
    ],
)
async def test_invalid_input_saves_nothing_and_shows_the_error(
    headers, field, value, label, message
):
    stored = _store("nightly")
    response = await _request(
        "POST", "/settings/schedules/nightly", data=_form(stored, **{field: value}), headers=headers
    )
    assert response.status_code == 422
    html = response.text
    assert f'<a href="#field-{field}">{label}</a>' in html
    assert message in html
    assert 'data-dirty="true"' in html
    assert _stored("nightly") == stored
    # The page keeps what was typed and the revision it was rendered from.
    assert _value(html, "revision") == "1"
    if field in ("cron", "timezone", "title"):
        assert _value(html, field) == value


@pytest.mark.asyncio
async def test_a_failed_create_keeps_the_typed_values():
    response = await _request(
        "POST",
        "/settings/schedules/_new",
        data={**_form(cron="nope", brief="Keep me"), "name": "keeper"},
    )
    assert response.status_code == 422
    assert _value(response.text, "name") == "keeper"
    assert _value(response.text, "cron") == "nope"
    assert "Keep me</textarea>" in response.text
    assert 'action="/settings/schedules/_new"' in response.text
    assert _stored("keeper").revision == 0


@pytest.mark.asyncio
async def test_a_stale_revision_is_a_conflict():
    stale = _form(_store("nightly"), title="Mine")
    await _request(
        "POST", "/settings/schedules/nightly", data=_form(_stored("nightly"), title="Theirs")
    )
    before = _stored("nightly")
    assert before.revision == 2
    response = await _request("POST", "/settings/schedules/nightly", data=stale)
    assert response.status_code == 409
    assert "These settings changed since you opened the page" in response.text
    assert _stored("nightly") == before
    assert _value(response.text, "revision") == "2"
    assert _value(response.text, "title") == "Theirs"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/settings/schedules/ghost", "/settings/schedules/Bad%20Name"])
async def test_an_unknown_schedule_is_not_found(path):
    assert (await _request("GET", path)).status_code == 404
    assert (await _request("POST", path, data=_form())).status_code == 404


# --- members -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_member_sees_the_list_and_a_schedule_read_only(act_as):
    _store("nightly", {"backend": "kiro"})
    act_as("MEMBER")
    listing = (await _request("GET", "/settings/schedules")).text
    assert "/settings/schedules/nightly" in listing and "New schedule" not in listing
    response = await _request("GET", "/settings/schedules/nightly")
    assert response.status_code == 200
    html = response.text
    assert "data-save-form" not in html and "save-bar" not in html
    assert not re.search(r'<form\b[^>]*action="/settings', html)
    assert "<dt>Title</dt><dd>Nightly review</dd>" in html
    assert f'<dt>Cron expression</dt><dd class="mono">{CRON}</dd>' in html
    assert "<dt>Backend</dt><dd>Kiro</dd>" in html
    assert "<dt>Enabled</dt><dd>On</dd>" in html
    assert '<dt>Workspace</dt><dd class="mono">—</dd>' in html
    assert "Review yesterday&#39;s work." in html


@pytest.mark.asyncio
async def test_a_member_cannot_save_or_create(act_as):
    stored = _store("nightly")
    act_as("MEMBER")
    edit = await _request(
        "POST", "/settings/schedules/nightly", data=_form(stored, title="Hijacked")
    )
    create = await _request("POST", "/settings/schedules/_new", data={**_form(), "name": "mine"})
    form = await _request("GET", "/settings/schedules/_new")
    assert (edit.status_code, create.status_code, form.status_code) == (403, 403, 403)
    assert _stored("nightly") == stored
    assert _stored("mine").revision == 0


# --- History -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_history_labels_a_schedule_document():
    _store("nightly")
    html = (await _request("GET", "/settings/history")).text
    assert "<td>Schedule nightly</td>" in html
    assert "title: default → &#34;Nightly review&#34;" in html
