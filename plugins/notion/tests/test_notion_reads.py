"""Tests for Notion page/database read projections and scope."""

from unittest.mock import AsyncMock, patch

import pytest
from archie_plugins.notion.policy import NotionPolicyError
from archie_plugins.notion.reads import get_database, get_page, resource_id

ROOT = "11111111-1111-1111-1111-111111111111"
CHILD = "22222222-2222-2222-2222-222222222222"
DB = "33333333-3333-3333-3333-333333333333"
ITEM = "44444444-4444-4444-4444-444444444444"


def test_resource_id_accepts_supported_urls():
    assert resource_id(f"https://www.notion.so/Page-{ROOT}") == ROOT.replace("-", "")
    assert resource_id(f"https://team.notion.site/Page-{ROOT}?v=1") == ROOT.replace("-", "")
    assert resource_id(f"https://app.notion.com/p/{ROOT}") == ROOT.replace("-", "")


async def test_get_page_returns_bounded_projection_and_properties():
    raw = {
        "id": ROOT,
        "type": "page",
        "title": "Page",
        "content": "body",
        "properties": {"Status": "Open"},
    }
    with patch("archie_plugins.notion.reads.notion_call", new=AsyncMock(return_value=raw)):
        result = await get_page(ROOT, include_properties=True)
    assert result == {
        "id": ROOT,
        "type": "page",
        "title": "Page",
        "properties": {"Status": "Open"},
        "content": "body",
    }
    assert list(result)[-1] == "content"


async def test_get_page_denies_unrelated_resource():
    raw = {"id": CHILD, "type": "page", "title": "Hidden", "ancestors": []}
    with (
        patch(
            "archie_plugins.notion.reads.require_read",
            return_value={
                "enabled": True,
                "scope": {"pages": {ROOT.replace("-", "")}, "databases": set()},
            },
        ),
        patch("archie_plugins.notion.reads.notion_call", new=AsyncMock(return_value=raw)),
    ):
        with pytest.raises(NotionPolicyError):
            await get_page(CHILD)


async def test_database_root_authorises_its_items_but_not_pages_below_them(policy):
    """A ``databases`` root covers items, not pages nested under them (README scope rules)."""
    policy({"notion": {"read": {"scope": {"databases": [DB]}}}})
    item = {"id": ITEM, "type": "database_item", "title": "Row", "ancestors": [DB]}
    page = {"id": CHILD, "type": "page", "title": "Sub-page", "ancestors": [ITEM, DB]}
    with patch("archie_plugins.notion.reads.notion_call", new=AsyncMock(return_value=item)):
        assert await get_page(ITEM) == {"id": ITEM, "type": "database_item", "title": "Row"}
    with patch("archie_plugins.notion.reads.notion_call", new=AsyncMock(return_value=page)):
        with pytest.raises(
            NotionPolicyError, match="^Notion resource is outside the configured read scope$"
        ):
            await get_page(CHILD)


def test_normalize_fetch_preserves_data_source_and_view_urls():
    from archie_plugins.notion.normalization import normalize_fetch

    result = normalize_fetch(
        {
            "metadata": {"type": "database"},
            "text": '<data-source url="collection://source-1"><view url="view://view-1">',
        },
        ROOT,
    )
    assert result["data_sources"] == ["collection://source-1"]
    assert result["views"] == [{"url": "view://view-1"}]


async def test_get_database_returns_views():
    raw = {"id": ROOT, "type": "database", "title": "Tasks", "views": [{"name": "All"}]}
    with patch("archie_plugins.notion.reads.notion_call", new=AsyncMock(return_value=raw)):
        result = await get_database(ROOT)
    assert result["views"] == [{"name": "All"}]


async def test_get_database_returns_data_source_properties():
    properties = {"Tag": {"type": "select", "options": ["Now"]}}
    raw = {
        "id": ROOT,
        "type": "database",
        "data_sources": ["collection://source-1", "collection://source-2"],
        "schemas": {"collection://source-1": {"name": "Tasks", "properties": properties}},
    }
    with patch("archie_plugins.notion.reads.notion_call", new=AsyncMock(return_value=raw)):
        result = await get_database(ROOT)
    assert result["data_sources"] == [
        {"url": "collection://source-1", "name": "Tasks", "properties": properties},
        {"url": "collection://source-2", "properties": None},
    ]
