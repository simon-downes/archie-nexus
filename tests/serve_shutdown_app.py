"""Child process for ``tests/test_serve_shutdown.py``: ``archie serve``'s two servers.

Usage: ``python -m tests.serve_shutdown_app <main-port> <gateway-port> <graceful-seconds>``

Runs :func:`archie_cli.cli._serve_servers` on 127.0.0.1 with the orchestrator app swapped
for a small one: ``/health``, and ``/stream``, a server-sent events response that sends one
``hello`` message and then never ends. With ``?honour=1`` the stream waits as the
orchestrator's streams do, and ends when shutdown starts. Like the orchestrator's, the
app's lifespan installs the stop event. Exits 130 when SIGINT ends it, as a shell would
report.
"""

import asyncio
import signal
import sys
from contextlib import asynccontextmanager

import archie_orchestrator.app as orchestrator_app
from archie_cli import cli
from archie_orchestrator import stopping
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route


async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


async def stream(request: Request) -> StreamingResponse:
    stop = stopping.event(request.app) if request.query_params.get("honour") else None

    async def body():
        yield "event: hello\ndata: {}\n\n"
        while True:
            try:
                result = await stopping.wait_unless_stopping(asyncio.Event().wait(), stop, 3600)
            except TimeoutError:
                continue
            if result is stopping.STOPPED:
                return

    return StreamingResponse(body(), media_type="text/event-stream")


@asynccontextmanager
async def lifespan(app: Starlette):
    stopping.install(app)
    try:
        yield
    finally:
        stopping.uninstall(app)


app = Starlette(routes=[Route("/health", health), Route("/stream", stream)], lifespan=lifespan)


def main(argv: list[str]) -> int:
    main_port, gateway_port, graceful = int(argv[0]), int(argv[1]), float(argv[2])
    # As in a terminal: a parent started in the background may pass SIGINT on ignored, and
    # then uvicorn's re-raised SIGINT would be dropped.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    # _serve_servers imports the app when it runs, so this swap reaches it.
    orchestrator_app.app = app
    cli.GRACEFUL_SHUTDOWN_SECONDS = graceful
    try:
        asyncio.run(
            cli._serve_servers(
                main_host="127.0.0.1",
                main_port=main_port,
                gateway_host="127.0.0.1",
                gateway_port=gateway_port,
                upstream_host="127.0.0.1",
            )
        )
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
