"""The design system's style guide page, GET /design, and its example form.

Renders every foundation and component of the design system (``templates/ui/``,
``static/ui/``) from the same macros the pages use, with sample data, so the guide can't
drift from the pages. ``?scheme=light`` or ``?scheme=dark`` forces a colour scheme;
anything else follows the browser. Conventions are in ``docs/web-ui.md``.

The ``#c-form`` section is a working editing form that follows the form conventions
(``forms.py``): ``POST /design`` saves it, and ``POST /design/example/reset`` (behind a
confirmation dialog) puts it back to its defaults. Its values are sample data held in
memory until the orchestrator restarts; nothing reads or changes real config.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

import msgspec
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from archie_orchestrator import access, forms
from archie_orchestrator.forms import FieldError
from archie_orchestrator.web import _viewer_response

SCHEMES = frozenset({"light", "dark"})
PROSE_SAMPLE = """\
## Deploying

Run `archie serve` on the host, then start a session:

```bash
archie start website --kiro
```

| Model | Requests | Cost |
| :--- | ---: | ---: |
| claude-opus-5.5 | 1,169 | $94.83 |
| gpt-6-luna | 97 | $15.23 |

> Sessions keep running when the TUI closes.

- One sans for interface text
- Monospace for `code` and paths such as `archie-nexus/cli/src/archie_cli/tui/app.py`
"""


# --- the example form -------------------------------------------------------


class ExampleLimits(msgspec.Struct, forbid_unknown_fields=True):
    """A nested section, so its fields have dotted paths (``limits.sessions``)."""

    sessions: Annotated[int, msgspec.Meta(ge=1, le=10)] = 4
    percent: Annotated[int, msgspec.Meta(ge=50, le=95)] = 80


class ExampleSettings(msgspec.Struct, forbid_unknown_fields=True):
    """The example form's document: sample settings with the constraints a page has.

    The API token isn't here: secrets are credentials, never part of a settings document.
    """

    display_name: Annotated[str, msgspec.Meta(min_length=1, max_length=60)] = "Archie"
    workspace: Annotated[str, msgspec.Meta(max_length=60)] = "archie"
    notify: bool = True
    limits: ExampleLimits = msgspec.field(default_factory=ExampleLimits)


EXAMPLE_URL = "/design"
EXAMPLE_REDIRECT = "/design#c-form"
EXAMPLE_WORKSPACES = ("archie", "website")
"""The workspaces the example knows: a server-only rule the browser can't check."""

EXAMPLE_LABELS = {
    "display_name": "Display name",
    "workspace": "Workspace",
    "notify": "Notify when a session finishes",
    "limits.sessions": "Sessions at once",
    "limits.percent": "Compaction threshold",
    "api_token": "API token",
}
"""Each field's label by path, in form order: the error summary links to them."""

EXAMPLE_TOKEN_PREFIX = "demo_"


def _whole_number(path: str) -> str:
    limits = forms.constraint_attrs(ExampleSettings, path)
    return f"Enter a whole number from {limits['min']} to {limits['max']}."


_STRUCT_MESSAGES = {
    "display_name": "Enter a display name of up to 60 characters.",
    "workspace": "Enter a workspace name of up to 60 characters.",
    "limits.sessions": _whole_number("limits.sessions"),
    "limits.percent": _whole_number("limits.percent"),
}
"""The sentence shown for a struct (type or constraint) error, by path: the limits come
from the same struct as the inputs' min and max."""

_ERROR_PATH = re.compile(r" - at `\$\.([^`]+)`$")

_example: dict[str, Any] = {}


def reset_example() -> None:
    """Put the example form back to its defaults."""
    _example.clear()
    _example["settings"] = ExampleSettings()
    _example["token_mask"] = None


reset_example()


def _document(form: FormData) -> dict[str, Any]:
    """The submitted fields as the document the struct validates (dotted names nest)."""
    document: dict[str, Any] = {}
    for name in ("display_name", "workspace", "limits.sessions", "limits.percent"):
        value = form.get(name, "")
        _set_path(document, name, value.strip() if isinstance(value, str) else "")
    document["notify"] = "notify" in form
    return document


def _set_path(document: dict[str, Any], path: str, value: Any) -> None:
    *parents, leaf = path.split(".")
    for part in parents:
        document = document.setdefault(part, {})
    document[leaf] = value


def _struct_error(exc: msgspec.ValidationError) -> FieldError:
    """msgspec's first error as a ``(path, message)`` pair, in the example's words."""
    match = _ERROR_PATH.search(str(exc))
    path = match.group(1) if match else ""
    return path, _STRUCT_MESSAGES.get(path, "Check this value and save again.")


def _token_mask(token: str) -> str:
    """The example's stored hint for a token: its prefix and last 4 characters."""
    return EXAMPLE_TOKEN_PREFIX + "••••" + token[-4:]


def _validate(form: FormData) -> tuple[ExampleSettings | None, list[FieldError]]:
    """Validate a submission: the struct, then the server-only rules, which always run."""
    errors: list[FieldError] = []
    document = _document(form)
    try:
        settings = msgspec.convert(document, ExampleSettings, strict=False)
    except msgspec.ValidationError as exc:
        settings = None
        errors.append(_struct_error(exc))
    failed = {path for path, _ in errors}
    workspace = document["workspace"]
    if "workspace" not in failed and workspace not in EXAMPLE_WORKSPACES:
        errors.append(("workspace", "Use a workspace that exists: archie or website."))
    token = _submitted_token(form)
    prefix = EXAMPLE_TOKEN_PREFIX
    if token and (not token.startswith(prefix) or len(token) < len(prefix) + 4):
        errors.append(
            ("api_token", f"Enter a token that starts with {prefix}, then 4 or more characters.")
        )
    order = list(EXAMPLE_LABELS)
    errors.sort(key=lambda error: order.index(error[0]) if error[0] in order else len(order))
    return (None if errors else settings), errors


def _submitted_token(form: FormData) -> str:
    token = form.get("api_token", "")
    return token.strip() if isinstance(token, str) else ""


def _stored_values() -> dict[str, Any]:
    settings: ExampleSettings = _example["settings"]
    return {
        "display_name": settings.display_name,
        "workspace": settings.workspace,
        "notify": settings.notify,
        "limits.sessions": settings.limits.sessions,
        "limits.percent": settings.limits.percent,
    }


def _submitted_values(form: FormData) -> dict[str, Any]:
    """What the user typed, to show again beside the errors."""
    return {
        "display_name": form.get("display_name", ""),
        "workspace": form.get("workspace", ""),
        "notify": "notify" in form,
        "limits.sessions": form.get("limits.sessions", ""),
        "limits.percent": form.get("limits.percent", ""),
    }


def _context(request: Request, values: dict[str, Any], **extra: Any) -> dict[str, Any]:
    scheme = request.query_params.get("scheme")
    return {
        "user": access.current_user(request),
        "scheme": scheme if scheme in SCHEMES else None,
        "prose_sample": PROSE_SAMPLE,
        "example": values,
        "example_labels": EXAMPLE_LABELS,
        "example_schema": ExampleSettings,
        "example_token_mask": _example["token_mask"],
        "errors": [],
        "saved": False,
        **extra,
    }


async def design_page(request: Request) -> HTMLResponse:
    """GET /design — the style guide, under the viewer Content-Security-Policy."""
    context = _context(request, _stored_values(), saved=forms.just_saved(request))
    return _viewer_response(request, "ui/design.html", context)


async def design_save(request: Request) -> Response:
    """POST /design — save the example form, all or nothing (``forms.save_response``)."""
    form = await request.form()
    settings, errors = _validate(form)
    if settings is not None:
        _example["settings"] = settings
        if token := _submitted_token(form):  # empty keeps the stored token
            _example["token_mask"] = _token_mask(token)
    values = _submitted_values(form) if errors else _stored_values()
    return forms.save_response(
        request,
        "ui/design.html",
        _context(request, values),
        errors=errors,
        redirect=EXAMPLE_REDIRECT,
    )


async def design_reset(request: Request) -> Response:
    """POST /design/example/reset — the example's confirmed action: back to the defaults.

    htmx swaps the example from the re-rendered page; without htmx, a 303 back to it.
    """
    reset_example()
    if forms.is_htmx(request):
        return _viewer_response(request, "ui/design.html", _context(request, _stored_values()))
    return RedirectResponse(EXAMPLE_REDIRECT, status_code=303)
