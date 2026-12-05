"""Tests for the orchestrator web console (GET / and static files)."""

import re
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from archie_orchestrator.app import app
from archie_orchestrator.web import STATUS_TONES, VIEWER_CSP
from archie_shared.schemas import NexusConfig
from archie_shared.session import SessionDescriptor
from archie_shared.session.descriptor import SessionRecordStatus
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import record, serve

# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _app_state():
    app.state.config = NexusConfig()
    app.state.start_time = datetime.now(UTC)
    yield


def _make_session(
    session_id: str = "myproject-01abc12345", status: str = "idle"
) -> SessionDescriptor:
    return record(session_id, status=status)


# ---------------------------------------------------------------------------
# Static file serving
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_static_css_served():
    """GET /static/style.css returns 200 with CSS content."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/static/style.css")

    assert resp.status_code == 200
    assert "text/css" in resp.headers.get("content-type", "")
    body = resp.text
    assert "--color-primary" in body
    assert "--color-bg" in body
    assert "--font-family" in body


@pytest.mark.asyncio
async def test_static_css_contains_design_tokens():
    """style.css defines all required design token variables."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/static/style.css")

    css = resp.text
    required_tokens = [
        "--color-primary",
        "--color-secondary",
        "--color-muted",
        "--color-text",
        "--color-bg",
        "--color-border",
        "--space-xs",
        "--space-sm",
        "--space-md",
        "--font-family",
        "--font-mono",
        "--radius",
        "--max-width",
        "--font-size-lg",
    ]
    for token in required_tokens:
        assert token in css, f"Missing CSS token: {token}"


# ---------------------------------------------------------------------------
# Running sessions page
# ---------------------------------------------------------------------------


async def _get_root(records=()):
    with serve(app, records=list(records)):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/")


def _rows(html: str) -> dict[str, list[str]]:
    """Each body row's cells as text (tags stripped), keyed by the first cell."""
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S).group(1)
    rows = {}
    for row in re.findall(r"<tr>(.*?)</tr>", body, re.S):
        cells = [
            re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        ]
        rows[cells[0]] = cells[1:]
    return rows


@pytest.mark.asyncio
async def test_get_root_renders_on_the_new_shell_under_the_csp():
    resp = await _get_root()
    html = resp.text

    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")
    assert resp.headers["content-security-policy"] == VIEWER_CSP
    assert '<a href="/" aria-current="page">Running</a>' in html
    assert 'href="/sessions"' in html and 'href="/insights"' in html
    assert 'href="/static/ui/ui.css"' in html
    assert "/static/style.css" not in html
    assert 'href="/ui/' not in html
    assert "<title>Running sessions — Archie</title>" in html
    assert "<h1>Running sessions</h1>" in html


@pytest.mark.asyncio
async def test_sessions_page_lists_ids_names_workspaces_status_and_activity():
    """The name shows only when user-set or titled, and the last activity in UTC (082)."""
    resp = await _get_root(
        [
            record(
                "named-01abc12345",
                name="Review PR",
                name_source="user",
                last_activity_at="2026-07-01T12:34:56+02:00",
            ),
            record("plain-01abc12345"),
            record("titled-01abc12345", name="Model title", name_source="llm"),
        ]
    )
    html = resp.text

    headers = re.findall(r'<th scope="col"[^>]*>([^<]*)</th>', html)
    assert headers == ["Session", "Name", "Workspace", "Status", "Last activity"]
    rows = _rows(html)
    assert rows["named-01abc12345"] == ["Review PR", "named", "Idle", "2026-07-01 10:34:56 UTC"]
    # An unfixed name is the session ID: it isn't repeated, and shows as an em dash, as
    # does a missing last activity.
    assert rows["plain-01abc12345"] == ["—", "plain", "Idle", "—"]
    assert rows["titled-01abc12345"][0] == "Model title"


@pytest.mark.asyncio
async def test_session_id_links_to_its_log_only_when_the_log_exists(session_logs):
    session_logs.write("logged-01abc12345", [session_logs.user("hi")])

    resp = await _get_root([record("logged-01abc12345"), record("fresh-01abc12345")])

    assert '<a class="mono" href="/sessions/logged-01abc12345">logged-01abc12345</a>' in resp.text
    assert '<span class="mono">fresh-01abc12345</span>' in resp.text
    assert 'href="/sessions/fresh-01abc12345"' not in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "badge"),
    [
        ("blocked", '<span class="badge tone-warn">Waiting for input</span>'),
        ("starting", '<span class="badge tone-neutral">Starting</span>'),
        ("working", '<span class="badge tone-info">Working</span>'),
        ("error", '<span class="badge tone-err">Error</span>'),
    ],
)
async def test_sessions_page_shows_status_as_a_badge(status, badge):
    resp = await _get_root([_make_session(status=status)])

    assert badge in resp.text


def test_every_record_status_has_a_badge():
    assert set(STATUS_TONES) == set(SessionRecordStatus.__value__.__args__)
    assert {tone for _, tone in STATUS_TONES.values()} <= {"neutral", "info", "ok", "warn", "err"}


@pytest.mark.asyncio
async def test_sessions_page_has_no_port_column():
    resp = await _get_root([_make_session(status="starting")])

    assert "Port" not in re.findall(r"<th[^>]*>([^<]*)</th>", resp.text)


@pytest.mark.asyncio
async def test_ended_sessions_are_not_listed():
    resp = await _get_root(
        [
            _make_session("live-01abc12345"),
            record("gone-01abc12345", status="exited", ended_at="2026-07-01T00:00:00+00:00"),
        ]
    )

    assert "live-01abc12345" in resp.text
    assert "gone-01abc12345" not in resp.text


@pytest.mark.asyncio
async def test_sessions_page_no_sessions_shows_empty_state():
    resp = await _get_root()

    assert resp.status_code == 200
    assert '<p class="empty-title">No running sessions</p>' in resp.text
    assert "Start one with archie start &lt;workspace&gt;." in resp.text
    assert "<table" not in resp.text


@pytest.mark.asyncio
async def test_page_contains_auto_refresh_meta():
    resp = await _get_root()

    assert '<meta http-equiv="refresh" content="5">' in resp.text


@pytest.mark.asyncio
async def test_page_contains_uptime():
    resp = await _get_root()

    assert re.search(r"the orchestrator has been up (\d+h )?\d+m\.</p>", resp.text)


@pytest.mark.asyncio
async def test_page_contains_version():
    with patch("archie_orchestrator.web._get_version", return_value="1.2.3"):
        resp = await _get_root()

    assert "v1.2.3" in resp.text


@pytest.mark.asyncio
async def test_get_version_uses_shared_product_version():
    """_get_version() returns the shared Archie product version."""
    from archie_orchestrator.web import _get_version
    from archie_shared import __version__

    assert _get_version() == __version__
