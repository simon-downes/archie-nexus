"""Dataset-scoped configuration reads: list and get for each asset family.

Every function is a fixed ``GET`` of one asset root, so there is no generic kind or path
argument. Nothing here creates, changes or deletes an asset.
"""

from __future__ import annotations

from typing import Any

from archie_agent.exec.plugin import tool

from . import validation
from .client import ASSET_ROOTS, dash0_client, dataset
from .formatting import asset_list_result, asset_result
from .policy import require_read


async def _list(family: str, limit: Any) -> dict:
    require_read()
    count = validation.limit(limit)
    slug = dataset()
    async with dash0_client() as client:
        response = await client.request("GET", ASSET_ROOTS[family], params={"dataset": slug})
    return asset_list_result(response, family, count, slug)


async def _get(family: str, asset_id: Any) -> dict:
    require_read()
    ident = validation.asset_id(asset_id, family)
    slug = dataset()
    async with dash0_client() as client:
        response = await client.request(
            "GET", f"{ASSET_ROOTS[family]}/{ident}", params={"dataset": slug}
        )
    return asset_result(response, family, ident, slug)


@tool(namespace="dash0")
async def list_dashboards(limit: int = 50) -> dict:
    """List dashboards in the configured dataset; at most ``limit`` (1-100)."""
    return await _list("dashboards", limit)


@tool(namespace="dash0")
async def get_dashboard(asset_id: str) -> dict:
    """Get one dashboard definition by its ID or origin."""
    return await _get("dashboards", asset_id)


@tool(namespace="dash0")
async def list_check_rules(limit: int = 50) -> dict:
    """List check rules (alert rules) in the configured dataset; at most ``limit`` (1-100)."""
    return await _list("check_rules", limit)


@tool(namespace="dash0")
async def get_check_rule(asset_id: str) -> dict:
    """Get one check rule definition by its ID or origin."""
    return await _get("check_rules", asset_id)


@tool(namespace="dash0")
async def list_views(limit: int = 50) -> dict:
    """List saved views in the configured dataset; at most ``limit`` (1-100)."""
    return await _list("views", limit)


@tool(namespace="dash0")
async def get_view(asset_id: str) -> dict:
    """Get one saved view definition by its ID or origin."""
    return await _get("views", asset_id)


@tool(namespace="dash0")
async def list_synthetic_checks(limit: int = 50) -> dict:
    """List synthetic checks in the configured dataset; at most ``limit`` (1-100)."""
    return await _list("synthetic_checks", limit)


@tool(namespace="dash0")
async def get_synthetic_check(asset_id: str) -> dict:
    """Get one synthetic check definition by its ID or origin."""
    return await _get("synthetic_checks", asset_id)


@tool(namespace="dash0")
async def list_slos(limit: int = 50) -> dict:
    """List SLOs in the configured dataset; at most ``limit`` (1-100)."""
    return await _list("slos", limit)


@tool(namespace="dash0")
async def get_slo(asset_id: str) -> dict:
    """Get one SLO definition by its ID or origin."""
    return await _get("slos", asset_id)


@tool(namespace="dash0")
async def list_recording_rules(limit: int = 50) -> dict:
    """List recording rules in the configured dataset; at most ``limit`` (1-100)."""
    return await _list("recording_rules", limit)


@tool(namespace="dash0")
async def get_recording_rule(asset_id: str) -> dict:
    """Get one recording rule definition by its ID or origin."""
    return await _get("recording_rules", asset_id)


@tool(namespace="dash0")
async def list_signal_to_metrics(limit: int = 50) -> dict:
    """List signal-to-metrics rules in the configured dataset; at most ``limit`` (1-100)."""
    return await _list("signal_to_metrics", limit)


@tool(namespace="dash0")
async def get_signal_to_metrics(asset_id: str) -> dict:
    """Get one signal-to-metrics rule definition by its ID or origin."""
    return await _get("signal_to_metrics", asset_id)
