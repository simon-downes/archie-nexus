"""Tests for the form conventions (forms.py) through the /design example form."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated

import msgspec
import pytest
from archie_orchestrator import design_web, forms
from archie_orchestrator.app import app
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

BASE_URL = "http://127.0.0.1:7600"
HTMX = {"HX-Request": "true"}
VALID = {
    "display_name": "Robo",
    "workspace": "website",
    "limits.sessions": "6",
    "limits.percent": "90",
}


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
    form = html.index('<form class="edit-form"', start)
    return html[start : html.index("</form>", form)]


def _token(html: str) -> str:
    return re.search(r'<input\b[^>]*name="api_token"[^>]*>', html).group(0)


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
    assert _value(region, "limits.sessions") == "6"
    assert _value(region, "limits.percent") == "90"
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
    stored = _region((await _request("GET", "/design")).text)
    assert _value(stored, "display_name") == "Archie"
    assert _value(stored, "workspace") == "archie"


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


# --- constraint_attrs -----------------------------------------------------


class _Inner(msgspec.Struct):
    count: Annotated[int, msgspec.Meta(gt=0, lt=11)] = 1
    even: Annotated[int, msgspec.Meta(ge=0, multiple_of=2)] = 0
    ratio: Annotated[float, msgspec.Meta(ge=0, le=1)] = 0.5
    half: Annotated[float, msgspec.Meta(gt=0, multiple_of=0.5)] = 1.0
    name: Annotated[str, msgspec.Meta(min_length=2, max_length=8)] = "ab"
    plain: str = ""


class _Outer(msgspec.Struct):
    inner: _Inner = msgspec.field(default_factory=_Inner)
    maybe: _Inner | None = None
    tokens: Annotated[int, msgspec.Meta(ge=64_000)] | None = None


@pytest.mark.parametrize(
    ("path", "attrs"),
    [
        ("inner.count", {"min": "1", "max": "10", "step": "1"}),
        ("inner.even", {"min": "0", "step": "2"}),
        ("inner.ratio", {"min": "0", "max": "1", "step": "any"}),
        ("inner.half", {"step": "0.5"}),
        ("inner.name", {"minlength": "2", "maxlength": "8"}),
        ("inner.plain", {}),
        ("maybe.count", {"min": "1", "max": "10", "step": "1"}),
        ("tokens", {"min": "64000", "step": "1"}),
        ("inner", {}),
    ],
)
def test_constraint_attrs_from_struct_meta(path, attrs):
    assert forms.constraint_attrs(_Outer, path) == attrs


@pytest.mark.parametrize("path", ["missing", "inner.missing", "inner.count.deeper", ""])
def test_constraint_attrs_rejects_unknown_paths(path):
    with pytest.raises(KeyError):
        forms.constraint_attrs(_Outer, path)


def test_constraint_attrs_reads_the_real_config_schema():
    assert forms.constraint_attrs(NexusConfig, "agent.compaction.percent") == {
        "min": "50",
        "max": "95",
        "step": "1",
    }
    assert forms.constraint_attrs(NexusConfig, "agent.subagents.max_concurrent") == {
        "min": "1",
        "max": "10",
        "step": "1",
    }


# --- the example's limits and secret --------------------------------------


@pytest.mark.asyncio
async def test_example_numbers_carry_the_struct_limits():
    page = await _request("GET", "/design")
    sessions = re.search(r'<input\b[^>]*name="limits.sessions"[^>]*>', page.text).group(0)

    assert 'min="1"' in sessions
    assert 'max="10"' in sessions
    assert 'value="4"' in sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["11", "0", "", "4.5", "many"])
async def test_out_of_range_number_is_a_422_on_its_path(value):
    resp = await _request("POST", "/design", data={**VALID, "limits.sessions": value})

    assert resp.status_code == 422
    assert (
        '<p class="field-error" id="field-limits.sessions-error">'
        "Enter a whole number from 1 to 10.</p>" in resp.text
    )
    assert "Expected `" not in resp.text


@pytest.mark.asyncio
async def test_saved_token_shows_only_its_mask_and_empty_keeps_it():
    secret = "demo_supersecret1234"
    await _request("POST", "/design", data={**VALID, "api_token": secret})
    kept = await _request("POST", "/design", data={**VALID, "api_token": ""}, headers=HTMX)
    token = re.search(r'<input\b[^>]*name="api_token"[^>]*>', kept.text).group(0)

    assert kept.status_code == 200
    assert secret not in kept.text
    assert 'placeholder="demo_••••1234"' in token
    assert "value=" not in token
    assert "hx-preserve" not in token


@pytest.mark.asyncio
async def test_bad_token_is_a_422_that_keeps_the_mask_and_preserves_the_input():
    await _request("POST", "/design", data={**VALID, "api_token": "demo_good1234"})
    resp = await _request("POST", "/design", data={**VALID, "api_token": "nope"}, headers=HTMX)
    token = re.search(r'<input\b[^>]*name="api_token"[^>]*>', resp.text).group(0)

    assert resp.status_code == 422
    assert "Enter a token that starts with demo_, then 4 or more characters." in resp.text
    assert 'placeholder="demo_••••1234"' in token  # the stored mask, unchanged
    assert "nope" not in resp.text
    assert "hx-preserve" in token


@pytest.mark.asyncio
async def test_valid_token_is_not_stored_when_another_field_fails():
    data = {**VALID, "workspace": "nowhere", "api_token": "demo_fresh9999"}
    resp = await _request("POST", "/design", data=data)

    assert resp.status_code == 422
    stored = _region((await _request("GET", "/design")).text)
    assert "placeholder=" not in _token(stored)


# --- the reset confirmation ------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, HTMX], ids=["plain", "htmx"])
async def test_reset_puts_the_example_back_to_its_defaults(headers):
    await _request("POST", "/design", data={**VALID, "api_token": "demo_good1234"})
    resp = await _request("POST", "/design/example/reset", headers=headers)

    if headers:
        assert resp.status_code == 200
        assert resp.headers["content-security-policy"] == VIEWER_CSP
        assert "data-state" not in _region(resp.text)
    else:
        assert resp.status_code == 303
        assert resp.headers["location"] == "/design#c-form"
    region = _region((await _request("GET", "/design")).text)
    assert _value(region, "display_name") == "Archie"
    assert _value(region, "limits.sessions") == "4"
    assert "placeholder=" not in _token(region)
