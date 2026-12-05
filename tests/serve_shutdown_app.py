"""Child process for ``tests/test_serve_shutdown.py``: ``archie serve``'s two servers.

Usage: ``python -m tests.serve_shutdown_app <main-port> <gateway-port> <graceful-seconds>``

Runs :func:`archie_cli.cli._serve_servers` on 127.0.0.1 with the orchestrator app swapped
for a small one: ``/health``, and ``/stream``, a server-sent events response that sends one
``hello`` message and then never ends. Exits 130 when SIGINT ends it, as a shell would
report.
"""

import asyncio
import sys

import archie_orchestrator.app as orchestrator_app
from archie_cli import cli
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route


async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


async def stream(request: Request) -> StreamingResponse:
    async def body():
        yield "event: hello\ndata: {}\n\n"
        while True:
            await asyncio.sleep(3600)

    return StreamingResponse(body(), media_type="text/event-stream")


app = Starlette(routes=[Route("/health", health), Route("/stream", stream)])


def main(argv: list[str]) -> int:
    main_port, gateway_port, graceful = int(argv[0]), int(argv[1]), float(argv[2])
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
