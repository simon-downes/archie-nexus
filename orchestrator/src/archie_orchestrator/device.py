"""API routes for user sessions from non-browser clients (plan 100): logout, and later the
device flow. Paths are relative to the ``/api`` mount:

  POST /logout — delete the caller's user session (204); the token stops working

The access middleware has already authenticated the caller (``/logout`` is not a public
path), so the handler only deletes the row the middleware matched. Database calls run in
a worker thread.
"""

from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from archie_orchestrator import access
from archie_orchestrator.login_state import login_state


async def logout(request: Request) -> Response:
    """POST /api/logout — delete the user session behind the caller's bearer token.

    Returns:
        204 with no body. A repeated call can't reach this handler: the deleted token is
        refused with 401 by the middleware.
    """
    user_session_id = access.current_user_session_id(request)
    if user_session_id is not None:
        await asyncio.to_thread(login_state(request.app).users.delete_session, user_session_id)
    return Response(status_code=204)


routes = [
    Route("/logout", logout, methods=["POST"]),
]
