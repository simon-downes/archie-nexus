"""Dataset-scoped configuration reads: list and get for each asset family.

Every function is a fixed ``GET`` of one asset root, so there is no generic kind or path
argument. Nothing here creates, changes or deletes an asset.
"""

from __future__ import annotations

from typing import Any

from archie_agent.exec.plugin import tool

from . import validation
from .client import ASSET_ROOTS, dash0_client
from .formatting import asset_list_result, asset_result
from .policy import require_read


async def _list(family: str, dataset: Any, limit: Any) -> dict:
    require_read()
    slug = validation.dataset(dataset)
    count = validation.limit(limit)
    async with dash0_client() as client:
        response = await client.request("GET", ASSET_ROOTS[family], params={"dataset": slug})
    return asset_list_result(response, family, count, slug)


async def _get(family: str, dataset: Any, asset_id: Any) -> dict:
    require_read()
    slug = validation.dataset(dataset)
    ident = validation.asset_id(asset_id, family)
    async with dash0_client() as client:
        response = await client.request(
            "GET", f"{ASSET_ROOTS[family]}/{ident}", params={"dataset": slug}
        )
    return asset_result(response, family, ident, slug)


@tool(namespace="dash0")
async def list_dashboards(dataset: str, limit: int = 50) -> dict:
    """List dashboards in ``dataset``; at most ``limit`` (1-100)."""
    return await _list("dashboards", dataset, limit)


@tool(namespace="dash0")
async def get_dashboard(dataset: str, asset_id: str) -> dict:
    """Get one dashboard definition in ``dataset`` by its ID or origin."""
    return await _get("dashboards", dataset, asset_id)


@tool(namespace="dash0")
async def list_check_rules(dataset: str, limit: int = 50) -> dict:
    """List check rules (alert rules) in ``dataset``; at most ``limit`` (1-100)."""
    return await _list("check_rules", dataset, limit)


@tool(namespace="dash0")
async def get_check_rule(dataset: str, asset_id: str) -> dict:
    """Get one check rule definition in ``dataset`` by its ID or origin."""
    return await _get("check_rules", dataset, asset_id)


@tool(namespace="dash0")
async def list_views(dataset: str, limit: int = 50) -> dict:
    """List saved views in ``dataset``; at most ``limit`` (1-100)."""
    return await _list("views", dataset, limit)


@tool(namespace="dash0")
async def get_view(dataset: str, asset_id: str) -> dict:
    """Get one saved view definition in ``dataset`` by its ID or origin."""
    return await _get("views", dataset, asset_id)


@tool(namespace="dash0")
async def list_synthetic_checks(dataset: str, limit: int = 50) -> dict:
    """List synthetic checks in ``dataset``; at most ``limit`` (1-100)."""
    return await _list("synthetic_checks", dataset, limit)


@tool(namespace="dash0")
async def get_synthetic_check(dataset: str, asset_id: str) -> dict:
    """Get one synthetic check definition in ``dataset`` by its ID or origin."""
    return await _get("synthetic_checks", dataset, asset_id)


@tool(namespace="dash0")
async def list_slos(dataset: str, limit: int = 50) -> dict:
    """List SLOs in ``dataset``; at most ``limit`` (1-100)."""
    return await _list("slos", dataset, limit)


@tool(namespace="dash0")
async def get_slo(dataset: str, asset_id: str) -> dict:
    """Get one SLO definition in ``dataset`` by its ID or origin."""
    return await _get("slos", dataset, asset_id)


@tool(namespace="dash0")
async def list_recording_rules(dataset: str, limit: int = 50) -> dict:
    """List recording rules in ``dataset``; at most ``limit`` (1-100)."""
    return await _list("recording_rules", dataset, limit)


@tool(namespace="dash0")
async def get_recording_rule(dataset: str, asset_id: str) -> dict:
    """Get one recording rule definition in ``dataset`` by its ID or origin."""
    return await _get("recording_rules", dataset, asset_id)


@tool(namespace="dash0")
async def list_signal_to_metrics(dataset: str, limit: int = 50) -> dict:
    """List signal-to-metrics rules in ``dataset``; at most ``limit`` (1-100)."""
    return await _list("signal_to_metrics", dataset, limit)


@tool(namespace="dash0")
async def get_signal_to_metrics(dataset: str, asset_id: str) -> dict:
    """Get one signal-to-metrics rule definition in ``dataset`` by its ID or origin."""
    return await _get("signal_to_metrics", dataset, asset_id)
