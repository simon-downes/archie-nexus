"""The design system's style guide page, GET /design, and its example form.

Renders every foundation and component of the design system (``templates/ui/``,
``static/ui/``) from the same macros the pages use, with sample data, so the guide can't
drift from the pages. ``?scheme=light`` or ``?scheme=dark`` forces a colour scheme;
anything else follows the browser. Conventions are in ``docs/web-ui.md``.

The ``#c-form`` section is a working editing form that follows the form conventions
(``forms.py``): ``POST /design`` saves it. Its values are sample data held in memory
until the orchestrator restarts; nothing reads or changes real config.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

import msgspec
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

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


class ExampleSettings(msgspec.Struct, forbid_unknown_fields=True):
    """The example form's document: sample settings with the constraints a page has."""

    display_name: Annotated[str, msgspec.Meta(min_length=1, max_length=60)] = "Archie"
    workspace: Annotated[str, msgspec.Meta(max_length=60)] = "archie"
    notify: bool = True


EXAMPLE_URL = "/design"
EXAMPLE_REDIRECT = "/design#c-form"
EXAMPLE_WORKSPACES = ("archie", "website")
"""The workspaces the example knows: a server-only rule the browser can't check."""

EXAMPLE_LABELS = {
    "display_name": "Display name",
    "workspace": "Workspace",
    "notify": "Notify when a session finishes",
}
"""Each field's label by path, in form order: the error summary links to them."""

_STRUCT_MESSAGES = {
    "display_name": "Enter a display name of up to 60 characters.",
    "workspace": "Enter a workspace name of up to 60 characters.",
}
"""The sentence shown for a struct (type or constraint) error, by path."""

_ERROR_PATH = re.compile(r" - at `\$\.([^`]+)`$")

_example: dict[str, Any] = {}


def reset_example() -> None:
    """Put the example form back to its defaults."""
    _example.clear()
    _example["settings"] = ExampleSettings()


reset_example()


def _document(form: FormData) -> dict[str, Any]:
    """The submitted fields as the document the struct validates (dotted names nest)."""
    document: dict[str, Any] = {}
    for name in ("display_name", "workspace"):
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
    order = list(EXAMPLE_LABELS)
    errors.sort(key=lambda error: order.index(error[0]) if error[0] in order else len(order))
    return (None if errors else settings), errors


def _stored_values() -> dict[str, Any]:
    settings: ExampleSettings = _example["settings"]
    return {
        "display_name": settings.display_name,
        "workspace": settings.workspace,
        "notify": settings.notify,
    }


def _submitted_values(form: FormData) -> dict[str, Any]:
    """What the user typed, to show again beside the errors."""
    return {
        "display_name": form.get("display_name", ""),
        "workspace": form.get("workspace", ""),
        "notify": "notify" in form,
    }


def _context(request: Request, values: dict[str, Any], **extra: Any) -> dict[str, Any]:
    scheme = request.query_params.get("scheme")
    return {
        "user": access.current_user(request),
        "scheme": scheme if scheme in SCHEMES else None,
        "prose_sample": PROSE_SAMPLE,
        "example": values,
        "example_labels": EXAMPLE_LABELS,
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
    values = _submitted_values(form) if errors else _stored_values()
    return forms.save_response(
        request,
        "ui/design.html",
        _context(request, values),
        errors=errors,
        redirect=EXAMPLE_REDIRECT,
    )
