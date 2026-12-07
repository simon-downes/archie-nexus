"""Tests for the form conventions (forms.py) through the /design example form."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from archie_orchestrator import design_web, forms
from archie_orchestrator.app import app
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

BASE_URL = "http://127.0.0.1:7600"
HTMX = {"HX-Request": "true"}
VALID = {"display_name": "Robo", "workspace": "website"}


@pytest.fixture(autouse=True)
def _state():
    app.state.config = NexusConfig()
    app.state.start_time = datetime.now(UTC)
    design_web.reset_example()
    yield
    design_web.reset_example()


async def _request(method: str, path: str, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE_URL) as client:
        return await client.request(method, path, **kwargs)


def _region(html: str) -> str:
    """The example's swap region: what htmx would swap in."""
    start = html.index('<div id="design-example"')
    return html[start : html.index("</form>", start)]


def _value(html: str, name: str) -> str | None:
    tag = re.search(rf'<input\b[^>]*\bname="{re.escape(name)}"[^>]*>', html).group(0)
    match = re.search(r'\bvalue="([^"]*)"', tag)
    return match.group(1) if match else None


# --- saved_url ------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/design", "/design?saved=1"),
        ("/design#c-form", "/design?saved=1#c-form"),
        ("/settings?tab=a&saved=1#x", "/settings?tab=a&saved=1#x"),
        ("/settings?tab=a", "/settings?tab=a&saved=1"),
    ],
)
def test_saved_url_adds_saved_and_keeps_query_and_fragment(url, expected):
    assert forms.saved_url(url) == expected


# --- POST /design ---------------------------------------------------------


@pytest.mark.asyncio
async def test_plain_save_redirects_back_with_saved_and_shows_the_values():
    resp = await _request("POST", "/design", data={**VALID, "notify": "on"})

    assert resp.status_code == 303
    assert resp.headers["location"] == "/design?saved=1#c-form"
    page = await _request("GET", "/design?saved=1")
    region = _region(page.text)
    assert page.status_code == 200
    assert _value(region, "display_name") == "Robo"
    assert _value(region, "workspace") == "website"
    assert re.search(r'name="notify"[^>]*\bchecked>', region)
    assert 'data-state="saved"><span aria-hidden="true">✓</span> Saved' in region
    assert "data-dirty" not in region


@pytest.mark.asyncio
async def test_page_without_saved_shows_no_status():
    page = await _request("GET", "/design")

    assert "data-state" not in _region(page.text)


@pytest.mark.asyncio
async def test_htmx_save_answers_200_with_the_saved_page():
    resp = await _request("POST", "/design", data=VALID, headers=HTMX)
    region = _region(resp.text)

    assert resp.status_code == 200
    assert resp.headers["content-security-policy"] == VIEWER_CSP
    assert "✓</span> Saved" in region
    assert _value(region, "display_name") == "Robo"
    assert not re.search(r'name="notify"[^>]*\bchecked', region)  # toggle absent → off


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, HTMX], ids=["plain", "htmx"])
async def test_invalid_save_answers_422_and_saves_nothing(headers):
    data = {"display_name": "", "workspace": "nowhere", "notify": "on"}
    resp = await _request("POST", "/design", data=data, headers=headers)
    region = _region(resp.text)

    assert resp.status_code == 422
    assert resp.headers["content-security-policy"] == VIEWER_CSP
    assert "Nothing was saved. Fix these and save again:" in region
    summary = re.findall(r"<li>(.*?)</li>", region)
    assert summary == [
        '<a href="#field-display_name">Display name</a>: '
        "Enter a display name of up to 60 characters.",
        '<a href="#field-workspace">Workspace</a>: Use a workspace that exists: archie or website.',
    ]
    assert 'id="field-display_name-error"' in region
    assert 'id="field-workspace-error"' in region
    assert _value(region, "workspace") == "nowhere"  # the submitted value, shown again
    assert 'data-dirty="true"' in region
    assert "Expected `" not in resp.text
    assert design_web._example["settings"] == design_web.ExampleSettings()


@pytest.mark.asyncio
async def test_struct_and_rule_errors_are_reported_together():
    data = {"display_name": "x" * 61, "workspace": "nowhere"}
    resp = await _request("POST", "/design", data=data)

    assert resp.status_code == 422
    assert 'id="field-display_name-error"' in resp.text
    assert 'id="field-workspace-error"' in resp.text


@pytest.mark.asyncio
async def test_submitted_values_are_escaped():
    data = {"display_name": "<b>x</b>", "workspace": '"><script>'}
    resp = await _request("POST", "/design", data=data)

    assert resp.status_code == 422
    assert "<b>x</b>" not in resp.text
    assert '"><script>' not in resp.text
    assert "&lt;b&gt;x&lt;/b&gt;" in resp.text
