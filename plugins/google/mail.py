"""Bounded Gmail read and narrow label/archive tools."""

from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

from archie_agent.exec.plugin import context, tool

from .common import (
    GoogleAttachmentError,
    GoogleNotFoundError,
    GoogleTransportError,
    GoogleValidationError,
    bounded_limit,
    clean,
    credential,
    google_json,
    require_read,
    require_write,
    safe_id,
    text,
)

_MAX_ATTACHMENTS = 50
_MAX_MIME_PARTS = 1000
_MAX_MIME_DEPTH = 32
_MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
_MAX_ATTACHMENT_RESPONSE_BYTES = 14 * 1024 * 1024
_MAX_PROVIDER_ATTACHMENT_ID = 4096
_MAX_FILENAME = 255
_MAX_DIRECTORY = 4096
_MAX_PATH = 4096


def _valid_cached_labels(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {"id", "name", "type"}:
            return False
        try:
            identifier = safe_id(item["id"], "label_id")
            name = text(item["name"], "label_name", maximum=256)
        except GoogleValidationError:
            return False
        if item["type"] not in {"SYSTEM", "USER"} or identifier in seen_ids or name in seen_names:
            return False
        seen_ids.add(identifier)
        seen_names.add(name)
    return True


async def gmail_request(operation: str, payload: dict[str, Any], token: str) -> Any:
    if operation == "search":
        data = await google_json(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages", token, params=payload
        )
        return data.get("messages", [])
    if operation == "read":
        return await google_json(
            f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{quote(payload['id'], safe='')}",
            token,
            params={"format": "full"},
        )
    if operation == "attachment":
        return await google_json(
            f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{quote(payload['message_id'], safe='')}"
            f"/attachments/{quote(payload['attachment_id'], safe='')}",
            token,
            max_response_bytes=_MAX_ATTACHMENT_RESPONSE_BYTES,
        )
    if operation == "labels":
        data = await google_json("https://gmail.googleapis.com/gmail/v1/users/me/labels", token)
        return data.get("labels", [])
    if operation == "batch_modify":
        result = await google_json(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/batchModify",
            token,
            method="POST",
            json=payload,
            allow_empty=True,
        )
        if result not in (None, {}):
            raise GoogleTransportError("Gmail batch mutation returned an unexpected response")
        return None
    raise GoogleValidationError("Unsupported Gmail operation")


def _header(payload: dict[str, Any], name: str) -> str | None:
    headers = payload.get("headers", [])
    if isinstance(headers, list):
        for header in headers:
            if isinstance(header, dict) and header.get("name", "").lower() == name.lower():
                return clean(header.get("value"), 500)
    return None


def _body(payload: Any) -> str | None:
    visited = 0

    def find(part: Any, depth: int) -> str | None:
        nonlocal visited
        if visited >= _MAX_MIME_PARTS or depth > _MAX_MIME_DEPTH or not isinstance(part, dict):
            return None
        visited += 1
        mime = part.get("mimeType")
        body = part.get("body")
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, str) and (mime == "text/plain" or mime == "text/html"):
            try:
                return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(
                    "utf-8", "replace"
                )
            except (ValueError, UnicodeError):
                pass
        parts = part.get("parts", [])
        if isinstance(parts, list):
            for child in parts:
                value = find(child, depth + 1)
                if value:
                    return value
        return None

    return find(payload, 0)


def _safe_basename(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if (
        not value
        or len(value) > _MAX_FILENAME
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        return None
    return value


def _attachment(part: Any) -> tuple[dict[str, Any], str] | None:
    """Return the public projection and the provider attachment ID for one MIME part.

    The public ``attachment_id`` is the part's MIME ``partId``. Gmail's own
    ``attachmentId`` is several hundred characters long and changes on every message
    read, so it cannot identify an attachment between ``mail.read`` and
    ``mail.download_attachment``; it is used only for the immediate download request.
    """
    if not isinstance(part, dict):
        return None
    body = part.get("body")
    if not isinstance(body, dict):
        return None
    try:
        provider_id = text(
            body.get("attachmentId"), "attachment_id", maximum=_MAX_PROVIDER_ATTACHMENT_ID
        )
        part_id = safe_id(part.get("partId"), "attachment_id")
    except GoogleValidationError:
        return None
    size = body.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        size = None
    item = {
        "attachment_id": part_id,
        "filename": _safe_basename(part.get("filename")),
        "mime_type": clean(part.get("mimeType"), 256),
        "size": size,
    }
    return item, provider_id


def _attachment_parts(payload: Any) -> list[tuple[dict[str, Any], str]]:
    result: list[tuple[dict[str, Any], str]] = []
    seen: set[str] = set()
    visited = 0

    def visit(part: Any, depth: int) -> None:
        nonlocal visited
        if (
            len(result) >= _MAX_ATTACHMENTS
            or visited >= _MAX_MIME_PARTS
            or depth > _MAX_MIME_DEPTH
            or not isinstance(part, dict)
        ):
            return
        visited += 1
        found = _attachment(part)
        if found and found[0]["attachment_id"] not in seen:
            result.append(found)
            seen.add(found[0]["attachment_id"])
        parts = part.get("parts")
        if isinstance(parts, list):
            for child in parts:
                visit(child, depth + 1)
                if len(result) >= _MAX_ATTACHMENTS or visited >= _MAX_MIME_PARTS:
                    break

    visit(payload, 0)
    return result


def _attachments(payload: Any) -> list[dict[str, Any]]:
    return [item for item, _ in _attachment_parts(payload)]


def _find_attachment(raw: Any, attachment_id: str) -> tuple[dict[str, Any], str] | None:
    if not isinstance(raw, dict):
        return None
    payload = raw.get("payload")
    return next(
        (
            (item, provider_id)
            for item, provider_id in _attachment_parts(payload)
            if item["attachment_id"] == attachment_id
        ),
        None,
    )


def _message(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        message_id = safe_id(raw.get("id"), "message_id")
    except GoogleValidationError:
        return None
    payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    return {
        "id": message_id,
        "thread_id": clean(raw.get("threadId"), 256),
        "subject": clean(raw.get("subject"), 500) or _header(payload, "Subject"),
        "from": clean(raw.get("from"), 500) or _header(payload, "From"),
        "to": clean(raw.get("to"), 500) or _header(payload, "To"),
        "date": clean(raw.get("date"), 64) or _header(payload, "Date"),
        "snippet": clean(raw.get("snippet"), 1000),
        "label_ids": [x for x in raw.get("labelIds", []) if isinstance(x, str)][:100],
        "body": clean(raw.get("body"), None) or _body(payload),
        "attachments": _attachments(payload),
    }


@tool(namespace="mail")
async def search(query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Search bounded Gmail message metadata and body text."""
    query = text(query, "query")
    limit = bounded_limit(limit, maximum=100)
    require_read()
    raw = await gmail_request(
        "search", {"q": query, "maxResults": limit}, credential().access_token or ""
    )
    return [
        item
        for item in (_message(value) for value in (raw if isinstance(raw, list) else []))
        if item
    ][:limit]


@tool(namespace="mail")
async def read(message_id: str) -> dict[str, Any]:
    """Read one bounded Gmail message."""
    message_id = safe_id(message_id, "message_id")
    require_read()
    result = _message(
        await gmail_request("read", {"id": message_id}, credential().access_token or "")
    )
    if result is None:
        raise ValueError("Gmail message was not found")
    return result


def _explicit_filename(value: Any) -> str:
    if not isinstance(value, str):
        raise GoogleValidationError("filename must be a string")
    filename = text(value, "filename", maximum=_MAX_FILENAME)
    if _safe_basename(filename) != filename:
        raise GoogleValidationError("filename must be a safe basename")
    return filename


def _open_workspace_directory(workspace: Path, directory: str) -> tuple[int, Path]:
    candidate = Path(directory)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    candidate = Path(os.path.normpath(str(candidate)))
    try:
        relative = candidate.relative_to(workspace)
    except ValueError as exc:
        raise GoogleAttachmentError("Attachment directory is not allowed") from exc
    current: int | None = None
    try:
        current = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for component in relative.parts:
            next_fd = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=current,
            )
            os.close(current)
            current = next_fd
        return current, relative
    except (OSError, ValueError) as exc:
        if current is not None:
            try:
                os.close(current)
            except OSError:
                pass
        raise GoogleAttachmentError("Attachment directory is unavailable") from exc


def _write_attachment(workspace: Path, directory: str, filename: str, content: bytes) -> str:
    try:
        directory_fd, relative = _open_workspace_directory(workspace, directory)
    except GoogleAttachmentError:
        raise
    relative_path = (relative / filename).as_posix() if relative.parts else filename
    if len(relative_path) > _MAX_PATH:
        os.close(directory_fd)
        raise GoogleAttachmentError("Attachment path is too long")
    file_fd: int | None = None
    try:
        try:
            file_fd = os.open(
                filename,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o644,
                dir_fd=directory_fd,
            )
        except FileExistsError as exc:
            raise GoogleAttachmentError("Attachment destination already exists") from exc
        with os.fdopen(file_fd, "wb") as handle:
            file_fd = None
            handle.write(content)
    except GoogleAttachmentError:
        raise
    except (OSError, ValueError) as exc:
        if file_fd is not None:
            try:
                os.close(file_fd)
            except OSError:
                pass
        try:
            os.unlink(filename, dir_fd=directory_fd)
        except OSError:
            pass
        raise GoogleAttachmentError("Attachment file could not be written") from exc
    finally:
        try:
            os.close(directory_fd)
        except OSError:
            pass
    return relative_path


def _decode_attachment(raw: Any, expected_size: int | None) -> bytes:
    if not isinstance(raw, dict) or not isinstance(raw.get("data"), str):
        raise GoogleTransportError("Google returned an invalid attachment")
    response_size = raw.get("size")
    if response_size is not None and (
        isinstance(response_size, bool) or not isinstance(response_size, int) or response_size < 0
    ):
        raise GoogleTransportError("Google returned an invalid attachment size")
    if response_size is not None and response_size > _MAX_ATTACHMENT_BYTES:
        raise GoogleAttachmentError("Attachment exceeds 10 MiB")
    if expected_size is not None and response_size is not None and response_size != expected_size:
        raise GoogleTransportError("Google returned an attachment with the wrong size")
    encoded = raw["data"]
    try:
        content = base64.b64decode(
            encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
    except (binascii.Error, ValueError) as exc:
        raise GoogleTransportError("Google returned invalid attachment data") from exc
    if len(content) > _MAX_ATTACHMENT_BYTES:
        raise GoogleAttachmentError("Attachment exceeds 10 MiB")
    if expected_size is not None and len(content) != expected_size:
        raise GoogleTransportError("Google returned an attachment with the wrong size")
    if response_size is not None and len(content) != response_size:
        raise GoogleTransportError("Google returned an attachment with the wrong size")
    return content


@tool(namespace="mail")
async def download_attachment(
    message_id: str,
    attachment_id: str,
    directory: str,
    filename: str | None = None,
) -> dict[str, Any]:
    """Download one bounded Gmail attachment into an existing workspace directory."""
    message_id = safe_id(message_id, "message_id")
    attachment_id = safe_id(attachment_id, "attachment_id")
    directory = text(directory, "directory", maximum=_MAX_DIRECTORY)
    requested_filename = None if filename is None else _explicit_filename(filename)
    require_read()
    root = context().workspace
    if root is None:
        raise GoogleAttachmentError("Attachment directory is not allowed")
    workspace = Path(root).resolve()
    directory_fd, _ = _open_workspace_directory(workspace, directory)
    os.close(directory_fd)
    token = credential().access_token or ""
    raw = await gmail_request("read", {"id": message_id}, token)
    found = _find_attachment(raw, attachment_id)
    if found is None:
        raise GoogleNotFoundError("Gmail attachment was not found")
    attachment, provider_id = found
    declared_size = attachment["size"]
    if declared_size is not None and declared_size > _MAX_ATTACHMENT_BYTES:
        raise GoogleAttachmentError("Attachment exceeds 10 MiB")
    actual_filename = requested_filename or attachment["filename"]
    if actual_filename is None:
        raise GoogleAttachmentError("Attachment needs an explicit safe filename")
    response = await gmail_request(
        "attachment",
        {"message_id": message_id, "attachment_id": provider_id},
        token,
    )
    content = _decode_attachment(response, declared_size)
    path = _write_attachment(workspace, directory, actual_filename, content)
    return {
        "message_id": message_id,
        "attachment_id": attachment_id,
        "path": path,
        "filename": actual_filename,
        "mime_type": attachment["mime_type"],
        "size": len(content),
        "provenance": "google.gmail",
    }


async def _load_labels() -> list[dict[str, str]]:
    cache = context().cache
    cached = cache.get("google.labels")
    if cached is not None and _valid_cached_labels(cached.get("labels")):
        return cached["labels"]
    require_read()
    raw = await gmail_request("labels", {}, credential().access_token or "")
    labels = [
        {
            "id": safe_id(item["id"], "label_id"),
            "name": text(item["name"], "label_name", maximum=256),
            "type": item.get("type") if item.get("type") in {"SYSTEM", "USER"} else "USER",
        }
        for item in (raw if isinstance(raw, list) else [])
        if isinstance(item, dict) and item.get("id") and item.get("name")
    ]
    cache.set("google.labels", {"labels": labels}, 24 * 60 * 60)
    return labels


@tool(namespace="mail")
async def list_labels() -> list[dict[str, str]]:
    """List normalized Gmail label names and types without exposing IDs."""
    return [{"name": item["name"], "type": item["type"]} for item in await _load_labels()]


_MAX_MUTATION_IDS = 500
_MAX_LABELS = 50
_MAX_BATCH_BYTES = 64 * 1024


def _message_ids(value: Any) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= _MAX_MUTATION_IDS:
        raise GoogleValidationError("message_ids must contain 1-500 IDs")
    if any(not isinstance(item, str) for item in value):
        raise GoogleValidationError("message_ids must contain strings")
    result = [safe_id(item, "message_id") for item in value]
    if len(set(result)) != len(result):
        raise GoogleValidationError("message_ids must be duplicate-free")
    return result


def _label_names(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > _MAX_LABELS:
        raise GoogleValidationError(f"{name} must contain 0-50 names")
    result = [text(item, "label_name", maximum=256) for item in value]
    if len(set(result)) != len(result):
        raise GoogleValidationError(f"{name} must be duplicate-free")
    return result


async def _batch_modify(
    message_ids: list[str], *, add: list[str], remove: list[str]
) -> dict[str, Any]:
    payload = {"ids": message_ids, "addLabelIds": add, "removeLabelIds": remove}
    encoded = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > _MAX_BATCH_BYTES:
        raise GoogleValidationError("Gmail mutation request is too large")
    require_write()
    await gmail_request("batch_modify", payload, credential().access_token or "")
    return {"count": len(message_ids), "complete": True}


def _resolve_user_labels(names: list[str], labels: list[dict[str, str]]) -> list[str]:
    by_name = {item["name"]: item for item in labels if item["type"] == "USER"}
    system_names = {item["name"] for item in labels if item["type"] == "SYSTEM"}
    if any(value in system_names for value in names):
        raise GoogleValidationError("System labels require a dedicated mail operation")
    if any(value not in by_name for value in names):
        raise GoogleValidationError("Unknown Gmail user label")
    return [by_name[value]["id"] for value in names]


@tool(namespace="mail")
async def label(
    message_ids: list[str], add: list[str] | None = None, remove: list[str] | None = None
) -> dict[str, Any]:
    """Apply or remove USER labels on up to 500 Gmail messages."""
    ids = _message_ids(message_ids)
    additions = _label_names(add, "add")
    removals = _label_names(remove, "remove")
    if not additions and not removals:
        raise GoogleValidationError("label requires add or remove names")
    labels = await _load_labels()
    resolved_add = _resolve_user_labels(additions, labels)
    resolved_remove = _resolve_user_labels(removals, labels)
    if set(resolved_add) & set(resolved_remove):
        raise GoogleValidationError("Gmail label cannot be added and removed")
    return await _batch_modify(ids, add=resolved_add, remove=resolved_remove)


async def _system(
    message_ids: list[str], *, add: str | None = None, remove: str | None = None
) -> dict[str, Any]:
    ids = _message_ids(message_ids)
    return await _batch_modify(ids, add=[add] if add else [], remove=[remove] if remove else [])


@tool(namespace="mail")
async def archive(message_ids: list[str]) -> dict[str, Any]:
    """Archive up to 500 Gmail messages."""
    return await _system(message_ids, remove="INBOX")


@tool(namespace="mail")
async def unarchive(message_ids: list[str]) -> dict[str, Any]:
    """Unarchive up to 500 Gmail messages."""
    return await _system(message_ids, add="INBOX")


@tool(namespace="mail")
async def mark_read(message_ids: list[str]) -> dict[str, Any]:
    """Mark up to 500 Gmail messages read."""
    return await _system(message_ids, remove="UNREAD")


@tool(namespace="mail")
async def mark_unread(message_ids: list[str]) -> dict[str, Any]:
    """Mark up to 500 Gmail messages unread."""
    return await _system(message_ids, add="UNREAD")


@tool(namespace="mail")
async def star(message_ids: list[str]) -> dict[str, Any]:
    """Star up to 500 Gmail messages."""
    return await _system(message_ids, add="STARRED")


@tool(namespace="mail")
async def unstar(message_ids: list[str]) -> dict[str, Any]:
    """Unstar up to 500 Gmail messages."""
    return await _system(message_ids, remove="STARRED")


__all__ = [
    "search",
    "read",
    "download_attachment",
    "list_labels",
    "label",
    "archive",
    "unarchive",
    "mark_read",
    "mark_unread",
    "star",
    "unstar",
]
