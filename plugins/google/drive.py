"""Bounded Google Drive read tools and private reference seams."""

from __future__ import annotations

import builtins
import os
import shutil
import tempfile
from typing import Any
from urllib.parse import quote

from archie_agent.exec.plugin import tool

from .common import (
    GoogleDownloadError,
    GoogleNotFoundError,
    GoogleValidationError,
    bounded_limit,
    clean,
    credential,
    drive_text_query,
    google_bytes,
    google_json,
    google_text,
    require_read,
    safe_basename,
    safe_id,
    safe_url,
    text,
)

_FIELDS = "id,name,mimeType,modifiedTime,webViewLink,trashed,parents,size"
# Without these, files.get returns 404 for shared-drive files and files.list omits them.
_SHARED_DRIVES = {"supportsAllDrives": "true"}
_ALL_DRIVES = {**_SHARED_DRIVES, "includeItemsFromAllDrives": "true", "corpora": "allDrives"}
_FILES_URL = "https://www.googleapis.com/drive/v3/files"
_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_DOWNLOAD_TIMEOUT = 120
_TOO_LARGE = "Drive file exceeds 50 MiB"
_NATIVE_PREFIX = "application/vnd.google-apps."


async def drive_request(operation: str, payload: dict[str, Any], token: str) -> Any:
    if operation in {"search", "list"}:
        params = {**payload, **_ALL_DRIVES, "fields": f"files({_FIELDS})"}
        data = await google_json(_FILES_URL, token, params=params)
        return data.get("files", [])
    url = f"{_FILES_URL}/{quote(payload['id'], safe='')}"
    if operation == "export":
        export_mime = (
            "text/csv"
            if payload.get("mime_type") == "application/vnd.google-apps.spreadsheet"
            else "text/plain"
        )
        return await google_text(f"{url}/export", token, params={"mimeType": export_mime})
    if operation == "download_text":
        return await google_text(url, token, params={"alt": "media", **_SHARED_DRIVES})
    if operation == "download":
        return await google_bytes(
            url,
            token,
            params={"alt": "media", **_SHARED_DRIVES},
            timeout=_DOWNLOAD_TIMEOUT,
            max_response_bytes=_MAX_DOWNLOAD_BYTES,
            oversize_error=GoogleDownloadError(_TOO_LARGE),
        )
    return await google_json(url, token, params={"fields": _FIELDS, **_SHARED_DRIVES})


def _metadata(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        file_id = safe_id(raw.get("id"), "file_id")
    except Exception:
        return None
    return {
        "id": file_id,
        "name": clean(raw.get("name"), 500),
        "mime_type": clean(raw.get("mimeType"), 256),
        "modified_time": clean(raw.get("modifiedTime"), 64),
        "web_url": safe_url(raw.get("webViewLink")),
        "parents": [clean(value, 256) for value in raw.get("parents", []) if clean(value, 256)][:10]
        if isinstance(raw.get("parents"), builtins.list)
        else [],
        "trashed": bool(raw.get("trashed", False)),
        "size": _size(raw.get("size")),
        "provenance": "google.drive",
    }


def _size(value: Any) -> int | None:
    """Project Drive's int64-as-string ``size`` to a non-negative int, else None."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    try:
        size = int(value)
    except ValueError:
        return None
    return size if size >= 0 else None


def _normalize(raw: Any, limit: int) -> list[dict[str, Any]]:
    return [
        item
        for item in (_metadata(value) for value in (raw if isinstance(raw, builtins.list) else []))
        if item
    ][:limit]


async def search_references(query: str, limit: int) -> list[dict[str, Any]]:
    query = text(query, "query")
    limit = bounded_limit(limit, maximum=50)
    require_read()
    raw = await drive_request(
        "search",
        {"q": drive_text_query(query), "pageSize": limit},
        credential().access_token or "",
    )
    return _normalize(raw, limit)


def _write_download(name: Any, file_id: str, content: bytes) -> str:
    """Write ``content`` into a new private temp directory and return the file's path."""
    filename = safe_basename(name) or safe_basename(file_id) or "download"
    try:
        directory = tempfile.mkdtemp(prefix="archie-drive-")
    except OSError as exc:
        raise GoogleDownloadError("Drive file could not be written") from exc
    path = os.path.join(directory, filename)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    except OSError as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise GoogleDownloadError("Drive file could not be written") from exc
    return path


async def _download(envelope: dict[str, Any], file_id: str) -> dict[str, Any]:
    file_result = envelope["file"]
    declared = file_result.get("size")
    if declared is not None and declared > _MAX_DOWNLOAD_BYTES:
        raise GoogleDownloadError(_TOO_LARGE)
    content = await drive_request("download", {"id": file_id}, credential().access_token or "")
    if not isinstance(content, bytes):
        raise GoogleDownloadError("Google returned an invalid file")
    path = _write_download(file_result.get("name"), file_id, content)
    envelope.pop("content")
    envelope.update(
        {
            "format": "file",
            "path": path,
            "mime_type": file_result.get("mime_type"),
            "size": len(content),
            "content": None,
        }
    )
    return envelope


async def read_reference(file_id: str, purpose: str, *, download: bool = False) -> dict[str, Any]:
    """Read metadata, then text content where approved.

    With ``download``, a ``read`` of a file that is neither textual nor a native Google
    type is downloaded to a temp file instead of returning a reference. Only the public
    ``drive.read`` sets it; private callers such as Meet never download.
    """
    file_id = safe_id(file_id, "file_id")
    purpose = text(purpose, "purpose", maximum=128)
    require_read()
    result = _metadata(
        await drive_request(
            "metadata", {"id": file_id, "purpose": purpose}, credential().access_token or ""
        )
    )
    if result is None:
        raise GoogleNotFoundError("Drive file was not found")
    mime_type = result.get("mime_type")
    exportable = {
        "application/vnd.google-apps.document",
        "application/vnd.google-apps.presentation",
        "application/vnd.google-apps.spreadsheet",
    }
    textual = {"text/plain", "text/markdown", "text/csv", "application/json", "application/xml"}
    file_result = {key: value for key, value in result.items() if key != "parents"}
    envelope = {
        "file": file_result,
        "folder_id": result.get("parents", [None])[0] if result.get("parents") else None,
        "format": "reference",
        "provenance": "google.drive",
        "content": None,
    }
    if (
        download
        and purpose == "read"
        and isinstance(mime_type, str)
        and mime_type not in textual
        and not mime_type.startswith(_NATIVE_PREFIX)
    ):
        return await _download(envelope, file_id)
    if not purpose.startswith("read") or mime_type not in exportable | textual:
        return envelope
    requested = purpose.partition(":")[2] or "auto"
    if requested == "auto" and mime_type not in exportable | textual:
        return envelope
    if requested == "csv" and mime_type != "application/vnd.google-apps.spreadsheet":
        raise GoogleValidationError("CSV format requires a Google Sheet")
    token = credential().access_token or ""
    operation = "export" if mime_type in exportable else "download_text"
    content = await drive_request(operation, {"id": file_id, "mime_type": mime_type}, token)
    if not isinstance(content, str):
        return envelope
    envelope.update(
        {
            "format": "csv" if mime_type == "application/vnd.google-apps.spreadsheet" else "text",
            "content": content,
        }
    )
    return envelope


@tool(namespace="drive")
async def search(query: str, limit: int = 20) -> list[dict[str, Any]]:
    return await search_references(query, limit)


@tool(namespace="drive")
async def list(limit: int = 100) -> list[dict[str, Any]]:
    limit = bounded_limit(limit, maximum=100)
    require_read()
    raw = await drive_request("list", {"pageSize": limit}, credential().access_token or "")
    return _normalize(raw, limit)


@tool(namespace="drive")
async def metadata(file_id: str) -> dict[str, Any]:
    return await read_reference(file_id, "metadata")


async def read_content(
    file_id: str,
    format: str = "auto",
) -> dict[str, Any]:
    if format not in {"auto", "text", "csv", "reference"}:
        raise ValueError("Unsupported Drive format")
    purpose = "read" if format in {"auto", "text"} else f"read:{format}"
    return await read_reference(file_id, purpose, download=format == "auto")


@tool(namespace="drive")
async def read(file_id: str, format: str = "auto") -> dict[str, Any]:
    return await read_content(file_id, format)


__all__ = ["search", "list", "metadata", "read"]
