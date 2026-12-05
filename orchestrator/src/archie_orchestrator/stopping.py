"""Tells long-lived responses that the orchestrator is shutting down (plan 115).

uvicorn waits for open responses before it runs the lifespan's shutdown, so a response
that never ends on its own, such as a server-sent events stream, would hold the drain
open. The lifespan installs an event on ``app.state``; the server sets it with
:func:`begin` as its shutdown starts; streams wait with :func:`wait_unless_stopping` and
end when it returns :data:`STOPPED`.

An app driven without its lifespan (most ASGI tests) has no event, and the streams run as
they always have.
"""

import asyncio
from collections.abc import Awaitable
from typing import Final

from starlette.applications import Starlette


class _Stopped:
    def __repr__(self) -> str:
        return "STOPPED"


STOPPED: Final = _Stopped()
"""What :func:`wait_unless_stopping` returns once shutdown has started."""


def install(app: Starlette) -> None:
    """Give ``app`` a fresh stop event; called by the lifespan on startup."""
    app.state.stopping = asyncio.Event()


def uninstall(app: Starlette) -> None:
    """Remove the stop event; the module-level app outlives each lifespan and its loop."""
    if hasattr(app.state, "stopping"):
        del app.state.stopping


def event(app: Starlette) -> asyncio.Event | None:
    """The app's stop event, or None for an app driven without its lifespan."""
    return getattr(app.state, "stopping", None)


def begin(app: Starlette) -> None:
    """Tell the app's streams to end; does nothing for an app with no stop event."""
    if (stopping := event(app)) is not None:
        stopping.set()


async def wait_unless_stopping[T](
    aw: Awaitable[T], stopping: asyncio.Event | None, timeout: float
) -> T | _Stopped:
    """Await ``aw`` for at most ``timeout`` seconds, unless shutdown starts first.

    Args:
        aw: What to wait for; cancelled if it hasn't finished when this returns.
        stopping: The app's stop event (see :func:`event`); None waits as
            :func:`asyncio.wait_for` does.
        timeout: Seconds to wait.

    Returns:
        The result of ``aw``, or :data:`STOPPED` once ``stopping`` is set, including when
        it is already set.

    Raises:
        TimeoutError: Neither happened within ``timeout``.
    """
    if stopping is None:
        return await asyncio.wait_for(aw, timeout)
    waiting = asyncio.ensure_future(aw)
    if stopping.is_set():
        waiting.cancel()
        return STOPPED
    watching = asyncio.ensure_future(stopping.wait())
    try:
        done, _ = await asyncio.wait(
            (waiting, watching), timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        waiting.cancel()
        watching.cancel()
    if waiting in done:
        return waiting.result()
    if watching in done:
        return STOPPED
    raise TimeoutError
