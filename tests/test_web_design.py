"""Tests for the design system: the /design style guide, the ui/ shell, ui.css and macros."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from archie_orchestrator.app import app
from archie_orchestrator.web import VIEWER_CSP, templates
from archie_shared import __version__
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import serve

PACKAGE = Path(__file__).parents[1] / "orchestrator" / "src" / "archie_orchestrator"
UI_CSS = PACKAGE / "static" / "ui" / "ui.css"
UI_TEMPLATES = PACKAGE / "templates" / "ui"
NAV = [
    ("/", "Running"),
    ("/sessions", "Logs"),
    ("/insights", "Insights"),
    ("/brain", "Brain"),
    ("/auth", "Credentials"),
]


@pytest.fixture(autouse=True)
def _app_state():
    app.state.config = NexusConfig()
    app.state.start_time = datetime.now(UTC)


async def _get(path: str):
    # The default profile's loopback origin, so the real Host check passes too.
    base_url = "http://127.0.0.1:7600"
    async with AsyncClient(transport=ASGITransport(app=app), base_url=base_url) as client:
        return await client.get(path)


def _render(source: str, **context) -> str:
    context.setdefault("version", "9.9.9")
    context.setdefault("user", None)
    return templates.env.from_string(source).render(context)


def _primary_nav(html: str) -> list[tuple[str, str, bool]]:
    nav = re.search(r'<nav aria-label="Primary">(.*?)</nav>', html, re.S).group(1)
    return [
        (href, label, "aria-current" in attrs)
        for href, attrs, label in re.findall(r'<a href="([^"]*)"([^>]*)>([^<]*)</a>', nav)
    ]


# --- /design page ---------------------------------------------------------


@pytest.mark.asyncio
async def test_design_page_renders_under_viewer_csp():
    resp = await _get("/design")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["content-security-policy"] == VIEWER_CSP
    nimble = resp.text.index('href="/static/vendor/nimble.min.css"')
    assert nimble < resp.text.index('href="/static/ui/ui.css"')
    assert '<script src="/static/ui/ui.js" defer>' in resp.text
    assert "<title>Design system — Archie</title>" in resp.text


@pytest.mark.asyncio
async def test_design_page_shell_has_nav_account_and_version():
    resp = await _get("/design")
    html = resp.text

    assert '<a class="brand" href="/">Archie</a>' in html
    assert _primary_nav(html) == [(href, label, False) for href, label in NAV]
    assert f"v{__version__}" in html
    assert '<span class="username">test-admin</span>' in html
    assert re.search(
        r'<form class="logout" method="post" action="/logout">\s*'
        r'<button type="submit" class="secondary">Log out</button>',
        html,
    )


@pytest.mark.asyncio
async def test_design_page_shows_foundation_sections():
    resp = await _get("/design")

    for section in ("f-type", "f-colour", "f-spacing"):
        assert f'<section id="{section}">' in resp.text
    assert "<code>--ui-text-xl</code>" in resp.text
    assert '<span class="chip chip-err"></span>' in resp.text
    assert '<span class="bar space-8"></span>' in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "theme"),
    [("?scheme=dark", "dark"), ("?scheme=light", "light"), ("?scheme=x", None), ("", None)],
)
async def test_design_scheme_param_sets_nimble_data_theme(query, theme):
    resp = await _get(f"/design{query}")

    html_tag = re.search(r"<html[^>]*>", resp.text).group(0)
    if theme is None:
        assert "data-theme" not in html_tag
    else:
        assert html_tag == f'<html lang="en" data-theme="{theme}">'


@pytest.mark.asyncio
@pytest.mark.real_auth
async def test_design_page_needs_login_like_other_pages():
    with serve(app):  # a migrated archie.db, which the real login check reads
        design = await _get("/design")
        insights = await _get("/insights")

    assert design.status_code == insights.status_code == 303
    assert design.headers["location"] == insights.headers["location"].replace("insights", "design")


# --- shell templates ------------------------------------------------------


def test_active_nav_marks_only_that_link_current():
    html = _render('{% extends "ui/base.html" %}{% set active_nav = "insights" %}')

    assert [current for _, _, current in _primary_nav(html)] == [False, False, True, False, False]
    assert '<a href="/insights" aria-current="page">Insights</a>' in html


def test_shell_without_user_has_no_logout_form():
    html = _render('{% extends "ui/base.html" %}')

    assert "/logout" not in html
    assert "username" not in html
    assert "v9.9.9" in html
    assert "<title>Archie</title>" in html


def test_shell_with_user_has_logout_form():
    html = _render('{% extends "ui/base.html" %}', user=SimpleNamespace(username="ada"))

    assert '<span class="username">ada</span>' in html
    assert 'action="/logout"' in html


def test_minimal_shell_has_brand_and_version_only():
    html = _render('{% extends "ui/minimal.html" %}', user=SimpleNamespace(username="ada"))

    assert '<span class="brand">Archie</span>' in html
    assert "v9.9.9" in html
    assert "<nav" not in html
    assert "/logout" not in html


def test_ui_templates_have_no_inline_styles_or_scripts():
    for path in UI_TEMPLATES.glob("*.html"):
        text = path.read_text()
        assert "style=" not in text, path.name
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", text), path.name


# --- ui.css ---------------------------------------------------------------


def _top_level_statements(css: str) -> list[str]:
    """Return each depth-0 statement's prelude (text before its ``{`` or ``;``)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    statements, depth, start = [], 0, 0
    for i, char in enumerate(css):
        if char == "{":
            if depth == 0:
                statements.append(css[start:i].strip())
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                start = i + 1
        elif char == ";" and depth == 0:
            statements.append(css[start:i].strip())
            start = i + 1
    assert depth == 0
    return statements


def test_ui_css_declares_layer_order_first_and_layers_every_rule():
    statements = _top_level_statements(UI_CSS.read_text())

    assert statements[0] == "@layer archie.tokens, archie.base, archie.components, archie.pages"
    assert statements[1:] and all(
        re.fullmatch(r"@layer archie\.(tokens|base|components)", s) for s in statements[1:]
    )


def test_ui_css_sets_nothing_in_capitals():
    assert "uppercase" not in UI_CSS.read_text()


def test_ui_css_defines_the_tokens():
    css = UI_CSS.read_text()
    sizes = {"xs": "0.75rem", "sm": "0.875rem", "md": "1rem", "lg": "1.25rem", "xl": "1.5rem"}
    for name, size in sizes.items():
        assert f"--ui-text-{name}: {size};" in css
    for n in range(1, 9):
        assert f"--ui-space-{n}:" in css
    for token in ("radius", "muted", "neutral", "info", "ok", "warn", "err"):
        assert f"--ui-{token}:" in css
    for tone in ("info", "ok", "warn", "err"):
        assert re.search(rf"--ui-{tone}: light-dark\(", css)


# --- filters --------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "shown"), [(None, "—"), ("", "—"), (0, "0"), ("x", "x"), (1.5, "1.5")]
)
def test_dash_filter_marks_only_unknown_values(value, shown):
    assert _render("{{ value | dash }}", value=value) == shown
