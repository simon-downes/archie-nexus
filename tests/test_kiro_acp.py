"""AcpClient's JSON-RPC handling against a minimal inline agent."""

from __future__ import annotations

import asyncio
import os
import sys

from archie_agent.kiro.acp import AcpClient

# Reads two requests, then answers them in reverse order with their own method name.
REVERSED = """
import json, sys
first, second = (json.loads(sys.stdin.readline()) for _ in range(2))
for msg in (second, first):
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": msg["method"]}), flush=True)
sys.stdin.read()
"""


async def test_responses_are_matched_by_id_not_by_order():
    """kr01: a reply resolves the request with its id, whatever order the agent answers."""
    client = AcpClient(
        [sys.executable, "-c", REVERSED],
        env=dict(os.environ),
        cwd=None,
        frame_log=None,
        on_notification=lambda msg, received: None,
    )
    await client.start()
    try:
        results = await asyncio.wait_for(
            asyncio.gather(client.request("first", {}), client.request("second", {})), 10
        )
    finally:
        await client.close()
    assert results == ["first", "second"]
