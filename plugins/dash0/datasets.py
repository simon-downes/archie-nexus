"""The organization's datasets, so the model can find the ``dataset`` argument for other calls."""

from __future__ import annotations

from archie_agent.exec.plugin import tool

from .client import DATASETS_PATH, dash0_client
from .formatting import datasets_result
from .policy import require_read


@tool(namespace="dash0")
async def list_datasets() -> dict:
    """List the organization's datasets: each one's ``slug`` (the ``dataset`` argument) and name."""
    require_read()
    async with dash0_client() as client:
        response = await client.request("GET", DATASETS_PATH)
    return datasets_result(response)
