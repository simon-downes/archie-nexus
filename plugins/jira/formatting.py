"""Provider-to-model Jira formatting helpers.

Read-side text is returned whole; the exec result cap bounds what reaches the model.
Explicit limits remain only for short metadata fields.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .adf import adf_to_markdown


def text(value: Any, limit: int | None = None) -> str | None:
    if value is None:
        return None
    value = value if isinstance(value, str) else str(value)
    return value if limit is None else value[:limit]


def gmt(value: Any) -> str | None:
    if not value:
        return None
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    parsed = parsed.astimezone(UTC)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def issue_fields(item: dict[str, Any]) -> dict[str, Any]:
    fields = item.get("fields") or {}
    status = fields.get("status") or {}
    assignee = fields.get("assignee") or {}
    parent = fields.get("parent") or {}
    parent_fields = parent.get("fields") or {}
    priority = fields.get("priority") or {}
    issue_type = fields.get("issuetype") or {}
    return {
        "key": text(item.get("key")),
        "summary": text(fields.get("summary")),
        "status": text(status.get("name")),
        "assignee": text(assignee.get("displayName")),
        "parent": (
            {"key": text(parent.get("key")), "summary": text(parent_fields.get("summary"))}
            if parent.get("key")
            else None
        ),
        "priority": text(priority.get("name")),
        "type": text(issue_type.get("name")),
        "labels": [text(label) for label in fields.get("labels", []) if text(label) is not None],
        "created": gmt(fields.get("created")),
        "updated": gmt(fields.get("updated")),
    }


def comment(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": text(item.get("id")),
        "author": text((item.get("author") or {}).get("displayName")),
        "body": adf_to_markdown(item.get("body")),
        "created": gmt(item.get("created")),
    }


def link(item: Any) -> dict[str, Any] | None:
    """An ``issuelinks`` entry as read from the issue it is on, or ``None`` when malformed.

    The entry names the issue at the other end in ``outwardIssue`` or ``inwardIssue``; the
    relation is the type's phrase for that end, so it reads "<this issue> <relation> <key>".
    """
    if not isinstance(item, dict) or not isinstance(item.get("type"), dict):
        return None
    link_type = item["type"]
    ends = [
        (item[side], phrase)
        for side, phrase in (("outwardIssue", "outward"), ("inwardIssue", "inward"))
        if isinstance(item.get(side), dict) and item[side].get("key")
    ]
    if not ends:
        return None
    other, phrase = ends[0]
    fields = other.get("fields") if isinstance(other.get("fields"), dict) else {}
    status = fields.get("status") if isinstance(fields.get("status"), dict) else {}
    return {
        "id": text(item.get("id")),
        "type": text(link_type.get("name")),
        "relation": text(link_type.get(phrase)),
        "key": text(other.get("key")),
        "summary": text(fields.get("summary")),
        "status": text(status.get("name")),
    }


def attachment(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "filename": text(item.get("filename"), 512),
        "size": item.get("size"),
        "content_url": text(item.get("content"), 2000),
    }
