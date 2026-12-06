"""The login-family pages render on the design system's minimal shell (docs/web-ui.md).

The flows themselves are tested in test_login_web.py, test_admin_key.py and
test_device_flow.py; these tests render each template and state directly.
"""

from __future__ import annotations

import pytest
from archie_orchestrator.web import templates

PAGES = [
    ("login.html", {"next": "/", "username": ""}),
    ("setup.html", {"token": "t"}),
    ("setup.html", {"invalid_token": True}),
    ("setup.html", {"closed": True}),
    ("setup_key.html", {"key": "K", "key_ref": "r", "action": "/setup/key"}),
    ("setup_key.html", {"done": True}),
    ("setup_key.html", {"exists": True}),
    ("enrol.html", {"username": "ada", "qr": "<svg></svg>", "secret": "S", "action": "/x"}),
    ("device.html", {"code": ""}),
    ("device.html", {"grant_code": "ABCD-EFGH", "label": "laptop"}),
    ("done.html", {"approved": True, "label": "laptop"}),
    ("forbidden.html", {}),
]


def _render(name: str, **context) -> str:
    return templates.get_template(f"login/{name}").render({"version": "9.9.9", **context})


@pytest.mark.parametrize(("name", "context"), PAGES)
def test_login_pages_use_the_minimal_shell(name, context):
    html = _render(name, **context)

    assert 'href="/static/ui/ui.css"' in html
    assert "viewer.css" not in html
    assert "<nav" not in html
    assert "<script" not in html
    assert '<meta name="referrer" content="same-origin">' in html
    assert '<span class="brand">Archie</span>' in html
    assert '<div class="narrow">' in html
    assert " — Archie</title>" in html


@pytest.mark.parametrize("name", ["login.html", "setup.html", "enrol.html", "device.html"])
def test_pages_show_an_error_as_an_alert_notice(name):
    html = _render(name, error="That didn't work.", qr="", secret="S", action="/x")

    assert '<div class="notice tone-err" role="alert"><p>That didn&#39;t work.</p></div>' in html


def test_setup_key_shows_both_errors_as_alert_notices():
    form = _render("setup_key.html", error="Mismatch.", key="K", key_ref="r", action="/x")
    done = _render("setup_key.html", done=True, imported=True, removal_error="Can't delete.")

    assert '<div class="notice tone-err" role="alert"><p>Mismatch.</p></div>' in form
    assert '<div class="notice tone-err" role="alert"><p>Can&#39;t delete.</p></div>' in done


def test_login_form_keeps_its_field_ids_and_attributes():
    html = _render("login.html", next="/insights", username="ada")

    assert '<input type="hidden" name="next" value="/insights">' in html
    assert (
        '<input type="text" id="username" name="username" maxlength="64" autocomplete="username"'
        ' autocapitalize="none" spellcheck="false" value="ada" required>'
    ) in html
    assert (
        '<input type="password" id="password" name="password" maxlength="1024"'
        ' autocomplete="current-password" required>'
    ) in html
    assert 'pattern="[0-9 ]{6,7}"' in html and 'autocomplete="one-time-code"' in html


def test_device_approval_has_one_primary_action():
    html = _render("device.html", grant_code="ABCD-EFGH", label="laptop")

    assert '<button type="submit" name="action" value="approve">Approve</button>' in html
    assert (
        '<button type="submit" class="secondary outline" name="action" value="deny">Deny</button>'
    ) in html
