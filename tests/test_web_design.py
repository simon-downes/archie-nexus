"""Tests for the design system: the /design style guide, the ui/ shell, ui.css and macros."""

from __future__ import annotations

import json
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
    ("/tasks", "Tasks"),
    ("/sessions", "Logs"),
    ("/insights", "Insights"),
    ("/brain", "Brain"),
    ("/settings", "Settings"),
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
        r'<button type="submit" class="secondary outline">Log out</button>',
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

    assert [current for _, _, current in _primary_nav(html)] == [
        False,
        False,
        False,
        True,
        False,
        False,
    ]
    assert '<a href="/insights" aria-current="page">Insights</a>' in html


def test_shell_without_user_has_no_logout_form():
    html = _render('{% extends "ui/base.html" %}')

    assert "/logout" not in html
    assert "username" not in html
    assert "v9.9.9" in html
    assert "<title>Archie</title>" in html
    assert '<meta name="referrer" content="same-origin">' in html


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
    # Login pages run no scripts and keep setup tokens and device codes out of referrers.
    assert "<script" not in html
    assert '<meta name="referrer" content="same-origin">' in html


def test_shell_templates_have_no_inline_styles_or_scripts():
    """The design system and every page moved onto it run under VIEWER_CSP."""
    templates_dir = UI_TEMPLATES.parent
    paths = [*UI_TEMPLATES.glob("*.html"), templates_dir / "sessions.html"]
    paths += (templates_dir / "login").glob("*.html")
    paths += (templates_dir / "settings").glob("*.html")
    paths += (templates_dir / "tasks").glob("*.html")
    for path in paths:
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


def test_ui_css_puts_prose_in_the_components_layer():
    css = re.sub(r"/\*.*?\*/", "", UI_CSS.read_text(), flags=re.S)
    components = css[css.index("@layer archie.components {") :]

    assert re.search(r"^\s*\.prose \{", components, re.M)
    assert not re.search(r"^\s*\.prose \{", css[: css.index("@layer archie.components {")], re.M)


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


# --- display components -------------------------------------------------

COMPONENTS = ["button", "page-header", "subnav", "crumbs", "table", "badge", "tag"]
COMPONENTS += ["notice", "empty", "stat", "field", "filter-bar", "dialog", "form", "prose"]


def _ui(call: str, **context) -> str:
    return _render('{% import "ui/components.html" as ui %}' + call, **context).strip()


@pytest.mark.asyncio
async def test_design_page_has_a_section_per_component():
    resp = await _get("/design")

    for name in COMPONENTS:
        assert f'<section id="c-{name}">' in resp.text, name
        assert f'href="#c-{name}"' in resp.text, name


@pytest.mark.parametrize(
    ("call", "html"),
    [
        ('{{ ui.button("Save", type="submit") }}', '<button type="submit">Save</button>'),
        (
            '{{ ui.button("Remove", "danger outline") }}',
            '<button type="button" class="danger outline">Remove</button>',
        ),
        (
            '{{ ui.button("Open", "secondary", href="/sessions") }}',
            '<a class="nc-button secondary" href="/sessions">Open</a>',
        ),
        ('{{ ui.button("Go", href="/x") }}', '<a class="nc-button" href="/x">Go</a>'),
        (
            '{{ ui.button("Edit", attrs={"data-dialog-open": "edit"}) }}',
            '<button type="button" data-dialog-open="edit">Edit</button>',
        ),
    ],
)
def test_button_variants(call, html):
    assert _ui(call) == html


def test_button_escapes_label_and_attributes():
    html = _ui('{{ ui.button(label, attrs={"title": label}) }}', label='<b>"x"</b>')

    assert "<b>" not in html
    assert "&lt;b&gt;" in html


def test_page_header_with_and_without_actions():
    bare = _ui('{{ ui.page_header("Plugins") }}')
    full = _ui(
        '{% call ui.page_header("Plugins", "What it is for.") %}<button>Go</button>{% endcall %}'
    )

    assert "<h1>Plugins</h1>" in bare
    assert "page-header-actions" not in bare
    assert "<p" not in bare
    assert '<p class="muted">What it is for.</p>' in full
    assert '<div class="page-header-actions cluster"><button>Go</button></div>' in full


def test_subnav_marks_current_item():
    html = _ui('{{ ui.subnav([("One", "/a"), ("Two", "/b")], "/b", label="Insights views") }}')

    assert '<nav class="subnav" aria-label="Insights views">' in html
    assert '<a href="/a">One</a>' in html
    assert '<a href="/b" aria-current="page">Two</a>' in html


def test_crumbs_last_item_is_current_and_not_a_link():
    html = _ui('{{ ui.crumbs([("Brain", "/brain"), ("notes.md", none)]) }}')

    assert '<nav class="crumbs" aria-label="Breadcrumb">' in html
    assert '<a href="/brain">Brain</a>' in html
    assert '<span aria-current="page">notes.md</span>' in html


def test_table_renders_headers_rows_and_numeric_columns():
    html = _ui(
        "{% call(row) ui.table(columns, rows, caption='Sessions') %}"
        '<td>{{ row.name }}</td><td class="num">{{ row.n | dash }}</td>{% endcall %}',
        columns=[{"label": "Name"}, {"label": "Count", "num": True}],
        rows=[{"name": "a", "n": 3}, {"name": "b", "n": None}],
    )

    assert "<caption>Sessions</caption>" in html
    assert '<th scope="col">Name</th>' in html
    assert '<th scope="col" class="num">Count</th>' in html
    assert '<tr><td>a</td><td class="num">3</td></tr>' in html
    assert '<tr><td>b</td><td class="num">—</td></tr>' in html


def test_table_without_rows_shows_empty_message_across_columns():
    html = _ui(
        "{% call(row) ui.table(columns, [], empty='Nothing here.') %}{% endcall %}",
        columns=[{"label": "A"}, {"label": "B"}, {"label": "C"}],
    )

    assert '<td class="muted" colspan="3">Nothing here.</td>' in html


def test_badge_tag_and_stat():
    assert _ui('{{ ui.badge("Connected", "ok") }}') == (
        '<span class="badge tone-ok">Connected</span>'
    )
    assert _ui('{{ ui.badge("Not set") }}') == '<span class="badge tone-neutral">Not set</span>'
    assert _ui('{{ ui.tag("model", 3) }}') == (
        '<span class="tag">model <span class="tag-count">×3</span></span>'
    )
    assert _ui('{{ ui.tag("email") }}') == '<span class="tag">email</span>'
    stat = _ui('{{ ui.stat("Credits", none, "Not reported") }}')
    assert '<dd class="stat-value">—</dd>' in stat
    assert '<dd class="stat-hint muted">Not reported</dd>' in stat
    assert '<dd class="stat-value">0</dd>' in _ui('{{ ui.stat("Errors", 0) }}')


def test_notice_text_call_and_role():
    plain = _ui('{{ ui.notice("Saved.", "ok", role="status") }}')
    rich = _ui('{% call ui.notice(tone="err") %}<p>Broken <a href="/x">fix</a></p>{% endcall %}')

    assert plain == '<div class="notice tone-ok" role="status"><p>Saved.</p></div>'
    assert rich == '<div class="notice tone-err"><p>Broken <a href="/x">fix</a></p></div>'


def test_empty_state_with_hint():
    html = _ui('{{ ui.empty("No running sessions", "Start one.") }}')

    assert '<p class="empty-title">No running sessions</p>' in html
    assert '<p class="muted">Start one.</p>' in html
    assert "muted" not in _ui('{{ ui.empty("Nothing") }}')


# --- forms, filter bar and dialog ---------------------------------------


def _attrs(html: str, tag: str) -> str:
    return re.search(rf"<{tag}\b[^>]*>", html).group(0)


def test_field_links_label_hint_and_error_to_the_control():
    html = _ui(
        '{{ ui.field("email", "Email", type="email", value="x", hint="Work address.",'
        ' error="Enter a valid address.", required=true) }}'
    )
    control = _attrs(html, "input")

    assert '<label for="field-email">Email</label>' in html
    assert 'id="field-email"' in control
    assert 'name="email"' in control
    assert 'type="email"' in control
    assert 'value="x"' in control
    assert "required" in control
    assert 'aria-describedby="field-email-hint field-email-error"' in control
    assert 'aria-invalid="true"' in control
    assert '<p class="field-hint" id="field-email-hint">Work address.</p>' in html
    assert '<p class="field-error" id="field-email-error">Enter a valid address.</p>' in html
    assert "has-error" in html


def test_field_without_hint_or_error_has_no_aria_links():
    control = _attrs(_ui('{{ ui.field("name", "Name", id="n1") }}'), "input")

    assert 'id="n1"' in control
    assert "aria-describedby" not in control
    assert "aria-invalid" not in control
    assert "value=" not in control


def test_select_field_marks_the_chosen_option():
    html = _ui(
        '{{ ui.field("model", "Model", type="select", value="b",'
        ' options=[("a", "Alpha"), ("b", "Beta")]) }}'
    )

    assert '<label for="field-model">Model</label>' in html
    assert '<option value="a">Alpha</option>' in html
    assert '<option value="b" selected>Beta</option>' in html
    assert '<label for="field-model">Model</label>\n    </div>\n    <select' in html


def test_textarea_and_toggle_fields():
    textarea = _ui('{{ ui.field("notes", "Notes", type="textarea", value="<hi>") }}')
    toggle = _ui('{{ ui.field("on", "Enabled", type="toggle", checked=true) }}')
    off = _ui('{{ ui.field("on", "Enabled", type="toggle") }}')

    assert re.search(
        r'<textarea rows="4"[^>]*id="field-notes"[^>]*>&lt;hi&gt;</textarea>', textarea
    )
    assert 'type="checkbox" role="switch"' in toggle
    assert re.search(r'<label for="field-on"><input [^>]*\bchecked>', toggle)
    assert "checked" not in off


@pytest.mark.parametrize("is_set", [True, False])
def test_secret_field_never_renders_a_value(is_set):
    html = _ui(
        '{{ ui.field("token", "Token", type="secret", value="hunter2", is_set=is_set,'
        " required=true) }}",
        is_set=is_set,
    )
    control = _attrs(html, "input")

    assert "hunter2" not in html
    assert "value=" not in control
    assert 'type="password"' in control
    assert 'autocomplete="new-password"' in control
    if is_set:
        assert '<span class="badge tone-ok">Set</span>' in html
        assert "Leave it empty to keep the current value." in html
        assert "required" not in control
    else:
        assert '<span class="badge tone-neutral">Not set</span>' in html
        assert "Leave it empty" not in html
        assert "required" in control


def test_filter_bar_is_a_compact_get_form_with_apply_and_reset():
    html = _ui(
        '{% call ui.filter_bar(action="/insights", reset_href="/insights") %}'
        '{{ ui.field("q", "Search") }}{% endcall %}'
    )

    assert _attrs(html, "form") == (
        '<form class="filter-bar compact" method="get" action="/insights" aria-label="Filters">'
    )
    assert 'name="q"' in html
    assert '<button type="submit">Apply</button>' in html
    assert '<a href="/insights">Reset</a>' in html


def test_form_dialog_saves_on_enter_and_cancels_without_validating():
    html = _ui(
        '{% call ui.dialog("edit", "Configure", "Why.", action="/save") %}'
        '{{ ui.field("user", "User", required=true) }}{% endcall %}'
    )

    assert _attrs(html, "dialog") == (
        '<dialog id="edit" class="ui-dialog" aria-labelledby="edit-title"'
        ' aria-describedby="edit-desc">'
    )
    assert '<h2 id="edit-title">Configure</h2>' in html
    assert '<p class="muted" id="edit-desc">Why.</p>' in html
    assert '<form method="post" action="/save" autocomplete="off">' in html
    assert html.count("<form") == 1
    save = html.index('<button type="submit">Save</button>')
    cancel = html.index(
        '<button type="submit" class="secondary outline" formmethod="dialog" formnovalidate>'
        "Cancel</button>"
    )
    assert html.index('name="user"') < save < cancel < html.index("</form>")


def test_plain_dialog_closes_through_a_dialog_form():
    html = _ui('{% call ui.dialog("about", "About") %}<p>Hi</p>{% endcall %}')

    assert "aria-describedby" not in _attrs(html, "dialog")
    assert '<form class="dialog-footer" method="dialog">' in html
    assert '<button type="submit" class="secondary outline">Close</button>' in html
    assert "<p>Hi</p>" in html


@pytest.mark.asyncio
async def test_design_page_dialog_buttons_name_their_dialogs():
    resp = await _get("/design")

    for target in re.findall(r'data-dialog-open="([^"]+)"', resp.text):
        assert f'<dialog id="{target}"' in resp.text


@pytest.mark.asyncio
async def test_ui_assets_are_served():
    for path in ("/static/ui/ui.css", "/static/ui/ui.js", "/static/ui/design.css"):
        resp = await _get(path)
        assert resp.status_code == 200, path


def test_field_attrs_cannot_override_wiring_or_give_a_secret_a_value():
    secret = _ui(
        '{{ ui.field("s", "S", type="secret", is_set=true, hint="h",'
        ' attrs={"value": "SECRET", "id": "other", "class": "mono"}) }}'
    )
    control = _attrs(secret, "input")

    assert "SECRET" not in secret
    assert 'id="field-s"' in control
    assert 'class="mono"' in control
    assert 'aria-describedby="field-s-hint"' in control


def test_select_field_matches_values_as_strings():
    html = _ui(
        '{{ ui.field("n", "N", type="select", value=2, options=[("1", "One"), ("2", "Two")]) }}'
    )
    none = _ui('{{ ui.field("n", "N", type="select", options=[("", "All"), ("a", "A")]) }}')

    assert '<option value="2" selected>Two</option>' in html
    assert "selected" not in none


def test_select_field_renders_option_groups_after_options():
    html = _ui(
        '{{ ui.field("m", "M", type="select", value="b", options=[("x", "Gone (x)")],'
        ' groups=[("First", [("a", "A")]), ("Second", [("b", "B")])]) }}'
    )

    assert re.search(
        r'<option value="x">Gone \(x\)</option>\s*<optgroup label="First">\s*'
        r'<option value="a">A</option>\s*</optgroup>\s*<optgroup label="Second">\s*'
        r'<option value="b" selected>B</option>\s*</optgroup>',
        html,
    )


def test_toggle_field_honours_value_and_required():
    control = _attrs(
        _ui('{{ ui.field("t", "T", type="toggle", value="yes", required=true) }}'), "input"
    )

    assert 'value="yes"' in control
    assert "required" in control


def test_dialog_danger_action_comes_after_save_in_the_footer():
    html = _ui(
        '{% call ui.dialog("edit", "Configure", action="/save", danger_action="/remove") %}'
        '{{ ui.field("user", "User") }}{% endcall %}'
    )
    submits = re.findall(r'<button type="submit"[^>]*>[^<]*</button>', html)

    assert submits[0] == '<button type="submit">Save</button>'
    assert submits[-1] == (
        '<button type="submit" class="danger outline dialog-extra" formaction="/remove"'
        " formnovalidate>Remove</button>"
    )
    assert html.count("<form") == 1
    assert "dialog-extra" not in _ui('{% call ui.dialog("e", "C", action="/s") %}{% endcall %}')


def test_dialog_submit_variant_styles_only_when_asked():
    plain = _ui('{% call ui.dialog("a", "A", action="/x") %}{% endcall %}')
    danger = _ui(
        '{% call ui.dialog("b", "B", action="/y", submit_label="Remove", submit_variant="danger") %}{% endcall %}'
    )

    assert '<button type="submit">Save</button>' in plain
    assert '<button type="submit" class="danger">Remove</button>' in danger


@pytest.mark.asyncio
async def test_static_assets_must_be_revalidated():
    """An upgrade's stylesheets reach browsers that cached the old ones (unversioned URLs)."""
    first = await _get("/static/ui/ui.css")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:7600") as c:
        again = await c.get("/static/ui/ui.css", headers={"If-None-Match": first.headers["etag"]})

    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-cache"
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"


# --- forms and saving -----------------------------------------------------


def test_shell_htmx_config_swaps_2xx_and_422_only():
    html = _render('{% extends "ui/base.html" %}')
    meta = re.search(r"<meta name=\"htmx-config\" content='([^']*)'>", html).group(1)
    config = json.loads(meta)

    assert config["allowEval"] is False
    assert config["responseHandling"] == [
        {"code": "204", "swap": False},
        {"code": "[23]..", "swap": True},
        {"code": "422", "swap": True},
        {"code": "[45]..", "swap": False, "error": True},
        {"code": "...", "swap": False},
    ]


FORM_ERRORS = [("limits.sessions", "Enter a whole number from 1 to 10."), ("", "Reload the page.")]


def test_field_shows_only_its_own_errors_from_the_form():
    mine = _ui('{{ ui.field("limits.sessions", "Sessions", errors=errors) }}', errors=FORM_ERRORS)
    other = _ui('{{ ui.field("workspace", "Workspace", errors=errors) }}', errors=FORM_ERRORS)
    control = _attrs(mine, "input")

    assert (
        '<p class="field-error" id="field-limits.sessions-error">'
        "Enter a whole number from 1 to 10.</p>" in mine
    )
    assert 'aria-describedby="field-limits.sessions-error"' in control
    assert 'aria-invalid="true"' in control
    assert "has-error" in mine
    assert "field-error" not in other
    assert "aria-invalid" not in other
    assert "has-error" not in other


def test_field_lists_several_errors_after_its_own_error():
    html = _ui(
        '{{ ui.field("n", "N", error="First.", errors=[("n", "Second."), ("n", "Third.")]) }}'
    )

    assert re.search(
        r'<ul class="field-error" id="field-n-error">\s*<li>First\.</li>\s*<li>Second\.</li>'
        r"\s*<li>Third\.</li>\s*</ul>",
        html,
    )
    assert html.count("field-n-error") == 2  # the list's id and aria-describedby


def test_swap_region_swaps_itself_from_the_response():
    html = _ui('{% call ui.swap_region("settings") %}<p>Body</p>{% endcall %}')

    assert _attrs(html, "div") == (
        '<div id="settings" class="swap-region" hx-target="this" hx-select="#settings"'
        ' hx-swap="outerHTML">'
    )
    assert "<p>Body</p>" in html


def test_error_summary_links_labelled_errors_to_their_fields():
    none = _ui("{{ ui.error_summary([]) }}")
    html = _ui(
        "{{ ui.error_summary(errors, labels) }}",
        errors=FORM_ERRORS,
        labels={"limits.sessions": "Session limit"},
    )
    one = _ui('{{ ui.error_summary([("a", "Wrong.")]) }}')

    assert none == ""
    assert _attrs(html, "div") == (
        '<div class="notice tone-err error-summary" role="alert" tabindex="-1" data-error-summary>'
    )
    assert "<p>Nothing was saved. Fix these and save again:</p>" in html
    assert (
        '<li><a href="#field-limits.sessions">Session limit</a>: '
        "Enter a whole number from 1 to 10.</li>" in html
    )
    assert "<li>Reload the page.</li>" in html
    assert "Fix this and save again:" in one
    assert "<li>Wrong.</li>" in one  # no label, so no link


def _status(html: str) -> str:
    return re.search(r'<span class="save-status"[^>]*>.*?</span>\s*</div>', html, re.S).group(0)


def test_save_bar_states():
    clean = _ui("{{ ui.save_bar() }}")
    saved = _ui("{{ ui.save_bar(saved=true) }}")
    dirty = _ui("{{ ui.save_bar(saved=true, dirty=true) }}")
    back = _ui('{{ ui.save_bar(back=("Back to plugins", "/plugins"), submit_label="Save") }}')

    assert '<button type="submit">Save changes</button>' in clean
    assert re.search(r'role="status" data-save-status>\s*</span>', clean)
    assert 'data-state="saved"><span aria-hidden="true">✓</span> Saved</span>' in _status(saved)
    assert 'data-state="dirty">Unsaved changes</span>' in _status(dirty)
    assert '<button type="submit">Save</button>' in back
    assert '<a href="/plugins">Back to plugins</a>' in back


def test_edit_form_wires_htmx_summary_fields_and_save_bar():
    html = _ui(
        '{% call ui.edit_form("/settings/general", saved=true) %}'
        '{{ ui.field("name", "Name") }}{% endcall %}'
    )
    form = _attrs(html, "form")

    assert form == (
        '<form class="edit-form" method="post" action="/settings/general"'
        ' hx-post="/settings/general" hx-disabled-elt="find .save-bar button"'
        ' autocomplete="off" data-save-form>'
    )
    assert html.count("<form") == 1
    assert "data-error-summary" not in html
    assert html.index('name="name"') < html.index('class="save-bar"') < html.index("</form>")
    assert "✓</span> Saved" in html


def test_edit_form_with_errors_starts_dirty_and_shows_the_summary_first():
    html = _ui(
        '{% call ui.edit_form("/s", errors=errors, labels={"a": "A"}, saved=true) %}'
        '{{ ui.field("a", "A", errors=errors) }}{% endcall %}',
        errors=[("a", "Wrong.")],
    )

    assert 'data-save-form data-dirty="true">' in _attrs(html, "form")
    assert html.index("data-error-summary") < html.index('name="a"')
    assert 'data-state="dirty">Unsaved changes' in html
    assert "✓" not in html


def test_field_limits_go_on_the_control_over_attrs():
    control = _attrs(
        _ui(
            '{{ ui.field("n", "N", type="number", min=1, max=10, step="any",'
            ' attrs={"min": "0", "max": "99", "class": "x"}) }}'
        ),
        "input",
    )
    plain = _attrs(_ui('{{ ui.field("n", "N", type="number") }}'), "input")

    assert 'min="1"' in control
    assert 'max="10"' in control
    assert 'step="any"' in control
    assert 'class="x"' in control
    assert not re.search(r"\b(min|max|step)=", plain)


def test_secret_mask_is_the_placeholder_and_means_set():
    html = _ui(
        '{{ ui.field("token", "Token", type="secret", mask="ATATT••••Q8vk", required=true) }}'
    )
    control = _attrs(html, "input")

    assert 'placeholder="ATATT••••Q8vk"' in control
    assert "value=" not in control
    assert "required" not in control
    assert '<span class="badge tone-ok">Set</span>' in html
    assert "Leave it empty to keep the current value." in html


def test_secret_is_preserved_by_htmx_only_when_the_form_has_errors():
    call = '{{ ui.field("token", "Token", type="secret", errors=errors) }}'
    failed = _attrs(_ui(call, errors=[("workspace", "Wrong.")]), "input")
    clean = _attrs(_ui(call, errors=[]), "input")
    text = _attrs(_ui('{{ ui.field("w", "W", errors=errors) }}', errors=[("w", "x")]), "input")

    assert "hx-preserve" in failed
    assert "hx-preserve" not in clean
    assert "hx-preserve" not in text


def test_dialog_submit_attrs_go_on_save_only():
    html = _ui(
        '{% call ui.dialog("d", "Disable?", action="/x/disable", submit_variant="danger",'
        ' submit_attrs={"hx-post": "/x/disable"}) %}{% endcall %}'
    )

    assert '<button type="submit" class="danger" hx-post="/x/disable">Save</button>' in html
    assert html.count("hx-post") == 1


def test_ui_css_centres_open_dialogs():
    css = re.sub(r"/\*.*?\*/", "", UI_CSS.read_text(), flags=re.S)
    components = css[css.index("@layer archie.components {") :]

    assert re.search(r"\.ui-dialog\[open\] \{\s*margin: auto;\s*\}", components)


@pytest.mark.asyncio
async def test_design_example_reset_dialog_sits_in_the_region_outside_the_form():
    html = (await _get("/design")).text
    region = html[html.index('<div id="design-example"') :]
    dialog = region.index('<dialog id="design-reset"')
    form = region.index('<form class="edit-form"')

    assert 'data-dialog-open="design-reset"' in region[:dialog]
    assert dialog < region.index("</dialog>") < form
    assert '<form method="post" action="/design/example/reset" autocomplete="off">' in region
    assert 'class="danger" hx-post="/design/example/reset">Reset example</button>' in region
