"""Normalise CircleCI API v3 resources into small model-facing dictionaries.

A v3 resource is ``{"id", "attributes", "references"}``. Unknown members, raw payloads,
provider URLs and parameter/environment values are dropped; text is capped, error and
warning lists hold at most 20 entries and other nested lists at most 50.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .client import CircleCiResponseError

MAX_NESTED = 50
MAX_MESSAGES = 20
MAX_TEXT = 2000
_MAX_COMMAND_SOURCE = 20_000
_BYTE_COUNT_KEY = re.compile(r"^[a-z][a-z_]{0,39}bytes$")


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


def _messages(
    value: Any, keys: tuple[str, ...], redact: Callable[[str], str] | None = None
) -> list[dict[str, str | None]]:
    if not isinstance(value, list):
        return []
    return [
        {
            key: (
                redact(text(entry.get(key)))
                if redact and isinstance(text(entry.get(key)), str)
                else text(entry.get(key))
            )
            for key in keys
        }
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


def run(item: Any, redact: Callable[[str], str] | None = None) -> dict[str, Any]:
    identifier, attributes, references = _parts(item)
    event = _dict(_dict(references.get("event")).get("attributes"))
    vcs = _dict(event.get("vcs"))
    result: dict[str, Any] = {
        "id": identifier,
        "number": _integer(attributes.get("number")),
        "phase": text(attributes.get("phase"), 64),
        "current_outcome": text(attributes.get("current_outcome"), 64),
        "created_at": text(attributes.get("created_at"), 64),
        "errors": _messages(attributes.get("errors"), ("type", "message"), redact),
        "warnings": _messages(
            attributes.get("warnings"), ("type", "message", "description"), redact
        ),
        "branch": _safe_text(vcs.get("branch"), 500, redact),
        "tag": _safe_text(vcs.get("tag"), 500, redact),
        "revision": _safe_text(vcs.get("revision"), 100, redact),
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


def _safe_text(value: Any, limit: int, redact: Callable[[str], str] | None) -> str | None:
    """Redact before capping so a secret cut by the cap is never left half-visible."""
    if not isinstance(value, str):
        return text(value, limit)
    cleaned = value[:_MAX_COMMAND_SOURCE]
    return (redact(cleaned) if redact else cleaned)[:limit]


def _byte_counts(data: dict[str, Any]) -> dict[str, int]:
    counts = {
        key: value
        for key, value in data.items()
        if _BYTE_COUNT_KEY.fullmatch(key) and _integer(value) is not None
    }
    return dict(list(counts.items())[:10])


def _execution(item: Any) -> dict[str, Any]:
    data = _dict(item)
    index = data.get("index", data.get("execution"))
    return {
        "index": _integer(index),
        "phase": text(data.get("phase"), 64),
        "outcome": text(data.get("outcome"), 64),
        "exit_code": _integer(data.get("exit_code")),
        "started_at": text(data.get("started_at"), 64),
        "ended_at": text(data.get("ended_at"), 64),
        **_byte_counts(data),
    }


def step(item: Any, redact: Callable[[str], str] | None = None) -> dict[str, Any]:
    """One job step. Parallel runs keep their execution indexes; provider URLs are dropped."""
    data = _dict(item)
    executions = data.get("executions")
    return {
        "name": _safe_text(data.get("name"), 500, redact),
        "type": text(data.get("type"), 64),
        "num": _integer(data.get("num", data.get("step_num"))),
        "phase": text(data.get("phase"), 64),
        "outcome": text(data.get("outcome"), 64),
        "exit_code": _integer(data.get("exit_code")),
        "started_at": text(data.get("started_at"), 64),
        "ended_at": text(data.get("ended_at"), 64),
        "command": _safe_text(data.get("command"), MAX_TEXT, redact),
        **_byte_counts(data),
        "executions": [
            _execution(entry)
            for entry in (executions[:MAX_NESTED] if isinstance(executions, list) else [])
            if isinstance(entry, dict)
        ],
    }


def job(item: Any, redact: Callable[[str], str] | None = None) -> dict[str, Any]:
    """A job summary plus up to 50 steps; ``steps_truncated`` appears only when some were cut."""
    result = job_summary(item)
    _, attributes, references = _parts(item)
    result["workflow_id"] = _ref_id(references, "workflow")
    raw = attributes.get("steps")
    raw = raw.get("items") if isinstance(raw, dict) else raw
    steps = [entry for entry in (raw if isinstance(raw, list) else []) if isinstance(entry, dict)]
    result["steps"] = [step(entry, redact) for entry in steps[:MAX_NESTED]]
    if len(steps) > MAX_NESTED:
        result["steps_truncated"] = True
    return result


def tail_text(value: str, max_lines: int, max_bytes: int) -> tuple[str, bool]:
    """Keep the last ``max_lines`` lines and then the last ``max_bytes`` UTF-8 bytes.

    Returns ``(tail, trimmed)``. A final newline does not count as an extra line. A multi-byte
    character cut by the byte bound is dropped rather than returned half-decoded.
    """
    trimmed = False
    end = len(value) - 1 if value.endswith("\n") else len(value)
    index = end
    for _ in range(max_lines):
        index = value.rfind("\n", 0, index)
        if index == -1:
            break
    else:
        value, trimmed = value[index + 1 :], True
    encoded = value.encode("utf-8")
    if len(encoded) > max_bytes:
        value, trimmed = encoded[-max_bytes:].decode("utf-8", errors="ignore"), True
    return value, trimmed


class TailBuffer:
    """Accumulates text but keeps only the bounded tail, so memory does not grow with the log."""

    def __init__(self, max_lines: int, max_bytes: int):
        self._max_lines = max_lines
        self._max_bytes = max_bytes
        self.text = ""
        self.truncated = False

    def add(self, chunk: str) -> None:
        if not chunk:
            return
        self.text, trimmed = tail_text(self.text + chunk, self._max_lines, self._max_bytes)
        self.truncated = self.truncated or trimmed
