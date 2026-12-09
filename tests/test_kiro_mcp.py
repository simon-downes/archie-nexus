"""ArchieMcpServer over real streamable HTTP MCP (077)."""

from __future__ import annotations

import asyncio
import io
import os
import time
from urllib.parse import urlparse

import httpx
import pytest
from archie_agent.exec.tool import create_registry
from archie_agent.kiro.mcp_server import KIRO_RESULT_CHARS, ArchieMcpServer
from archie_agent.tools import ToolSpec
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image


async def _context() -> dict:
    return {"policy": {}, "settings": {}, "enabled": []}


@pytest.fixture
async def server():
    registry = create_registry()

    async def big(**_):
        return "x" * 40_000

    registry.register(
        ToolSpec(
            name="big",
            description="big",
            schema={"type": "object", "properties": {}},
            handler=big,
        )
    )
    srv = ArchieMcpServer(registry, _context)
    await srv.start()
    yield srv
    await srv.stop()


async def _call(url: str, name: str, args: dict):
    async with streamable_http_client(url) as (read, write, _), ClientSession(read, write) as s:
        await s.initialize()
        return await s.call_tool(name, args)


async def test_lists_registry_tools_without_skill_or_subagent(server):
    async with (
        streamable_http_client(server.url) as (read, write, _),
        ClientSession(read, write) as s,
    ):
        await s.initialize()
        tools = (await s.list_tools()).tools
    names = {t.name for t in tools}
    expected = {t["name"] for t in create_registry().to_tool_config()} | {"big"}
    assert names == expected - {"skill", "subagent"}
    assert "question" not in names
    shell = next(t for t in tools if t.name == "shell")
    assert "command" in shell.inputSchema["properties"]
    for tool in (shell, next(t for t in tools if t.name == "exec")):
        assert "description" in tool.inputSchema["required"]


async def test_shell_without_a_description_is_rejected(server):
    """The MCP server validates the schema, so Kiro gets the miss back and retries (086 D1)."""
    result = await _call(server.url, "shell", {"command": "echo hi"})
    assert result.isError is True
    assert "description" in result.content[0].text


async def test_read_png_returns_image_content(server, tmp_path):
    path = tmp_path / "x.png"
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(buf, "PNG")
    path.write_bytes(buf.getvalue())
    result = await _call(server.url, "read", {"path": str(path)})
    kinds = [c.type for c in result.content]
    assert "image" in kinds
    image = next(c for c in result.content if c.type == "image")
    assert image.mimeType == "image/png"


async def test_shell_nonzero_exit_is_error(server):
    result = await _call(server.url, "shell", {"command": "exit 3", "description": "Exit with 3"})
    assert result.isError is True
    assert result.content[0].text.startswith("[exit: 3]")


async def test_shell_success_is_not_error(server):
    result = await _call(server.url, "shell", {"command": "echo hi", "description": "Say hi"})
    assert result.isError is False
    assert "hi" in result.content[0].text


async def test_large_result_is_capped(server):
    result = await _call(server.url, "big", {})
    text = result.content[0].text
    assert text.startswith("x" * KIRO_RESULT_CHARS)
    assert len(text) < KIRO_RESULT_CHARS + 200
    assert "truncated: showed 29,000 of 40,000" in text


async def test_cancel_all_kills_running_shell(server, tmp_path):
    pid_file = tmp_path / "pid"
    call = asyncio.create_task(
        _call(
            server.url,
            "shell",
            {"command": f"echo $$ > {pid_file}; sleep 30", "description": "Sleep"},
        )
    )
    deadline = time.monotonic() + 10
    while not pid_file.exists() or not pid_file.read_text().strip():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.05)
    pid = int(pid_file.read_text())
    server.cancel_all()
    result = await asyncio.wait_for(call, 5)
    assert result.isError is True
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_serves_on_loopback_only(server):
    """kr55: the server runs shell and exec without auth, so it must never leave 127.0.0.1."""
    assert urlparse(server.url).hostname == "127.0.0.1"
    sockets = [s for srv in server._server.servers for s in srv.sockets]
    assert [s.getsockname()[0] for s in sockets] == ["127.0.0.1"]


_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
_MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


async def test_rejects_another_host_or_origin(server):
    """kr54: DNS-rebinding protection turns away a page that resolved its name to 127.0.0.1."""
    port = urlparse(server.url).port
    async with httpx.AsyncClient() as client:
        evil_host = await client.post(
            server.url, json=_INITIALIZE, headers={**_MCP_HEADERS, "Host": f"evil.example:{port}"}
        )
        evil_origin = await client.post(
            server.url, json=_INITIALIZE, headers={**_MCP_HEADERS, "Origin": "http://evil.example"}
        )
        own = await client.post(server.url, json=_INITIALIZE, headers=_MCP_HEADERS)
    assert (evil_host.status_code, evil_host.text) == (421, "Invalid Host header")
    assert (evil_origin.status_code, evil_origin.text) == (403, "Invalid Origin header")
    assert own.status_code == 200


async def test_a_call_after_cancel_all_dies_until_reset(server):
    """kr52: a tool that starts after an interrupt is killed at once, until the next turn."""
    server.cancel_all()
    args = {"command": "exec sleep 30", "description": "Sleep"}
    result = await asyncio.wait_for(_call(server.url, "shell", args), 5)
    assert result.isError is True
    assert result.content[0].text.startswith("[exit: -15]")
    server.reset()
    result = await _call(server.url, "shell", {"command": "echo back", "description": "Echo"})
    assert (result.isError, result.content[0].text) == (False, "[exit: 0]\nback")


async def test_stop_closes_port():
    srv = ArchieMcpServer(create_registry(), _context)
    url = await srv.start()
    port = int(url.rsplit(":", 1)[1].split("/")[0])
    await srv.stop()
    with pytest.raises(OSError):
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
