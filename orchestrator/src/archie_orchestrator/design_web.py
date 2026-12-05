"""The design system's style guide page, GET /design.

Renders every foundation and component of the design system (``templates/ui/``,
``static/ui/``) from the same macros the pages use, with sample data, so the guide can't
drift from the pages. ``?scheme=light`` or ``?scheme=dark`` forces a colour scheme;
anything else follows the browser. Conventions are in ``docs/web-ui.md``.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import HTMLResponse

from archie_orchestrator import access
from archie_orchestrator.web import _viewer_response

SCHEMES = frozenset({"light", "dark"})


async def design_page(request: Request) -> HTMLResponse:
    """GET /design — the style guide, under the viewer Content-Security-Policy."""
    scheme = request.query_params.get("scheme")
    return _viewer_response(
        request,
        "ui/design.html",
        {
            "user": access.current_user(request),
            "scheme": scheme if scheme in SCHEMES else None,
        },
    )
