"""Server side of the editing-page form conventions (docs/web-ui.md, "Forms and saving").

An editing page's form POSTs to the page's own URL. The handler validates the whole
submission, saves it only if there are no errors, and answers with :func:`save_response`:

- errors: the re-rendered page with status 422, showing the error summary and each
  field's messages (htmx swaps a 422; ``templates/ui/base.html``);
- saved, htmx request: the re-rendered page with status 200 and "Saved" in the save bar;
  htmx swaps the page's ``swap_region`` from it with ``hx-select``;
- saved, plain request: a 303 back to the page with ``saved=1``, which the page's GET
  reads to show "Saved".

Errors are ``(path, message)`` pairs: ``path`` is the dotted field path within the
document, the same string as the form field's ``name``.
"""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from archie_orchestrator.web import _viewer_response

FieldError = tuple[str, str]
"""One validation error: the field's dotted path and a plain sentence."""


def is_htmx(request: Request) -> bool:
    """Whether htmx sent the request (``HX-Request: true``)."""
    return request.headers.get("hx-request") == "true"


def just_saved(request: Request) -> bool:
    """Whether a page's GET follows a plain save's 303 (``?saved=1``)."""
    return request.query_params.get("saved") == "1"


def saved_url(url: str) -> str:
    """``url`` with ``saved=1`` in its query, keeping its other parameters and fragment."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "saved"]
    query.append(("saved", "1"))
    return urlunsplit(parts._replace(query=urlencode(query)))


def save_response(
    request: Request,
    template: str,
    context: dict,
    *,
    errors: Sequence[FieldError],
    redirect: str,
) -> Response:
    """Answer a form save by the conventions in the module docstring.

    Args:
        request: The POST.
        template: The page's template, rendered for a 422 and for an htmx success.
        context: The page's context. With errors it should show the submitted values;
            without, the saved ones. ``errors`` and ``saved`` are set here.
        errors: The validation errors; empty when the save went through.
        redirect: Where a plain (non-htmx) success goes, normally the page's own URL.

    Returns:
        A 422 page, a 200 page (htmx), or a 303 to ``redirect`` with ``saved=1``. Pages
        render through ``_viewer_response``, so they carry the viewer CSP.
    """
    if errors:
        page = {**context, "errors": list(errors), "saved": False}
        return _viewer_response(request, template, page, status_code=422)
    if is_htmx(request):
        return _viewer_response(request, template, {**context, "errors": [], "saved": True})
    return RedirectResponse(saved_url(redirect), status_code=303)
