"""Normalise CircleCI API v3 resources into small model-facing dictionaries.

A v3 resource is ``{"id", "attributes", "references"}``. Unknown members, raw payloads,
provider URLs and parameter/environment values are dropped; text is capped, error and
warning lists hold at most 20 entries and other nested lists at most 50.
"""

from __future__ import annotations

from typing import Any

from .client import CircleCiResponseError

MAX_NESTED = 50
MAX_MESSAGES = 20
MAX_TEXT = 2000


def text(value: Any, limit: int = MAX_TEXT) -> str | None:
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    return str(value)[:limit]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _integer(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parts(item: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Return ``(id, attributes, references)``; a resource without an ID is malformed."""
    data = _dict(item)
    identifier = text(data.get("id"), 100)
    if not identifier:
        raise CircleCiResponseError("CircleCI returned a malformed resource")
    return identifier, _dict(data.get("attributes")), _dict(data.get("references"))


def _ref_id(references: dict[str, Any], key: str) -> str | None:
    return text(_dict(references.get(key)).get("id"), 100)


def _messages(value: Any, keys: tuple[str, ...]) -> list[dict[str, str | None]]:
    if not isinstance(value, list):
        return []
    return [
        {key: text(entry.get(key)) for key in keys}
        for entry in value[:MAX_MESSAGES]
        if isinstance(entry, dict)
    ]


def project(item: Any, slug: str) -> dict[str, Any]:
    identifier, attributes, _ = _parts(item)
    return {"id": identifier, "slug": slug, "name": text(attributes.get("name"), 500)}


def _workflow_summary(item: Any) -> dict[str, Any] | None:
    data = _dict(item)
    if not data.get("id"):
        return None
    return {
        "id": text(data.get("id"), 100),
        "name": text(data.get("name"), 500),
        "tag": text(data.get("tag"), 500),
        "phase": text(data.get("phase"), 64),
        "outcome": text(data.get("outcome"), 64),
        "current_outcome": text(data.get("current_outcome"), 64),
        "created_at": text(data.get("created_at"), 64),
        "ended_at": text(data.get("ended_at"), 64),
    }


def run(item: Any) -> dict[str, Any]:
    identifier, attributes, references = _parts(item)
    event = _dict(_dict(references.get("event")).get("attributes"))
    vcs = _dict(event.get("vcs"))
    result: dict[str, Any] = {
        "id": identifier,
        "number": _integer(attributes.get("number")),
        "phase": text(attributes.get("phase"), 64),
        "current_outcome": text(attributes.get("current_outcome"), 64),
        "created_at": text(attributes.get("created_at"), 64),
        "errors": _messages(attributes.get("errors"), ("type", "message")),
        "warnings": _messages(attributes.get("warnings"), ("type", "message", "description")),
        "branch": text(vcs.get("branch"), 500),
        "tag": text(vcs.get("tag"), 500),
        "revision": text(vcs.get("revision"), 100),
        "event_type": text(event.get("type"), 100),
        "pipeline_id": _ref_id(references, "pipeline"),
    }
    workflows = _dict(attributes.get("workflows"))
    if workflows:
        items = workflows.get("items")
        summaries = [
            summary
            for summary in (
                _workflow_summary(w) for w in (items if isinstance(items, list) else [])
            )
            if summary
        ]
        result["workflows"] = {
            "items": summaries[:MAX_NESTED],
            "total_count": _integer(workflows.get("total_count")),
            "is_truncated": bool(workflows.get("is_truncated")) or len(summaries) > MAX_NESTED,
        }
    return result


def workflow(item: Any) -> dict[str, Any]:
    identifier, attributes, references = _parts(item)
    return {
        "id": identifier,
        "name": text(attributes.get("name"), 500),
        "tag": text(attributes.get("tag"), 500),
        "phase": text(attributes.get("phase"), 64),
        "outcome": text(attributes.get("outcome"), 64),
        "current_outcome": text(attributes.get("current_outcome"), 64),
        "created_at": text(attributes.get("created_at"), 64),
        "ended_at": text(attributes.get("ended_at"), 64),
        "run_id": _ref_id(references, "run"),
        "project_id": _ref_id(references, "project"),
    }


def job_summary(item: Any) -> dict[str, Any]:
    identifier, attributes, references = _parts(item)
    return {
        "id": identifier,
        "number": _integer(attributes.get("number")),
        "name": text(attributes.get("name"), 500),
        "type": text(attributes.get("type"), 64),
        "phase": text(attributes.get("phase"), 64),
        "outcome": text(attributes.get("outcome"), 64),
        "started_at": text(attributes.get("started_at"), 64),
        "ended_at": text(attributes.get("ended_at"), 64),
        "run_id": _ref_id(references, "run"),
        "project_id": _ref_id(references, "project"),
    }
