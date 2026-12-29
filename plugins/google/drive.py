"""Bounded Google Drive read tools and private reference seams."""

from __future__ import annotations

import builtins
from typing import Any
from urllib.parse import quote

from archie_agent.exec.plugin import tool

from .common import (
    DRIVE_ALL_DRIVES,
    DRIVE_SHARED_DRIVES,
    GoogleDownloadError,
    GoogleError,
    GoogleNotFoundError,
    GoogleTransportError,
    GoogleValidationError,
    bounded_limit,
    clean,
    credential,
    drive_text_query,
    google_bytes,
    google_json,
    google_text,
    require_read,
    safe_id,
    safe_text,
    safe_url,
    text,
    write_download,
)

_FIELDS = "id,name,mimeType,modifiedTime,webViewLink,trashed,parents,size"
_FILES_URL = "https://www.googleapis.com/drive/v3/files"
_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_DOWNLOAD_TIMEOUT = 120
_TOO_LARGE = "Drive file exceeds 50 MiB"
_NATIVE_PREFIX = "application/vnd.google-apps."
_SHEET = "application/vnd.google-apps.spreadsheet"
_PDF = "application/pdf"
# Whole-file conversions per native type. CSV/TSV are left out: Drive exports only the first
# tab of a Sheet, and sheets.download covers any tab.
_EXPORT_FORMATS = {
    "application/vnd.google-apps.document": {
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "odt": "application/vnd.oasis.opendocument.text",
        "pdf": _PDF,
        "md": "text/markdown",
        "txt": "text/plain",
    },
    _SHEET: {
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "ods": "application/vnd.oasis.opendocument.spreadsheet",
        "pdf": _PDF,
    },
    "application/vnd.google-apps.presentation": {
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "odp": "application/vnd.oasis.opendocument.presentation",
        "pdf": _PDF,
        "txt": "text/plain",
    },
}
_EXPORT_KINDS = {
    "application/vnd.google-apps.document": "Google Doc",
    _SHEET: "Google Sheet",
    "application/vnd.google-apps.presentation": "Google Slides deck",
}
_ALL_EXPORT_FORMATS = sorted({name for formats in _EXPORT_FORMATS.values() for name in formats})
_MAX_COMMENTS = 500
_COMMENT_PAGE_SIZE = 100
_MAX_COMMENT_PAGES = 5
_MAX_REPLIES = 200
_MAX_MENTIONS = 50
_MAX_COMMENT_TEXT = 20_000
_MAX_QUOTED_TEXT = 5_000
_COMMENT_FIELDS = (
    "nextPageToken,comments(id,author(displayName),content,quotedFileContent(value),"
    "resolved,deleted,createdTime,modifiedTime,mentionedEmailAddresses,assigneeEmailAddress,"
    "replies(id,author(displayName),content,action,deleted,createdTime,"
    "mentionedEmailAddresses,assigneeEmailAddress))"
)


async def drive_request(operation: str, payload: dict[str, Any], token: str) -> Any:
    if operation in {"search", "list"}:
        params = {**payload, **DRIVE_ALL_DRIVES, "fields": f"files({_FIELDS})"}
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
    if operation == "export_file":
        return await google_bytes(
            f"{url}/export",
            token,
            params={"mimeType": payload["mime_type"]},
            timeout=_DOWNLOAD_TIMEOUT,
            max_response_bytes=_MAX_DOWNLOAD_BYTES,
            oversize_error=GoogleDownloadError(_TOO_LARGE),
        )
    if operation == "comments":
        params = {"pageSize": payload["pageSize"], "fields": _COMMENT_FIELDS}
        if payload.get("pageToken"):
            params["pageToken"] = payload["pageToken"]
        return await google_json(f"{url}/comments", token, params=params)
    if operation == "download_text":
        return await google_text(url, token, params={"alt": "media", **DRIVE_SHARED_DRIVES})
    if operation == "download":
        return await google_bytes(
            url,
            token,
            params={"alt": "media", **DRIVE_SHARED_DRIVES},
            timeout=_DOWNLOAD_TIMEOUT,
            max_response_bytes=_MAX_DOWNLOAD_BYTES,
            oversize_error=GoogleDownloadError(_TOO_LARGE),
        )
    return await google_json(url, token, params={"fields": _FIELDS, **DRIVE_SHARED_DRIVES})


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


async def _download(envelope: dict[str, Any], file_id: str) -> dict[str, Any]:
    file_result = envelope["file"]
    declared = file_result.get("size")
    if declared is not None and declared > _MAX_DOWNLOAD_BYTES:
        raise GoogleDownloadError(_TOO_LARGE)
    content = await drive_request("download", {"id": file_id}, credential().access_token or "")
    if not isinstance(content, bytes):
        raise GoogleDownloadError("Google returned an invalid file")
    path = write_download(file_result.get("name"), file_id, content)
    # Re-insert ``content`` so it stays the last key, as in text results.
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
    # Re-insert ``content`` after the new keys so it stays the last key.
    envelope.pop("content")
    envelope["format"] = "csv" if mime_type == _SHEET else "text"
    if mime_type == _SHEET:
        envelope.update(await _sheet_hint(file_id, token))
    envelope["content"] = content
    return envelope


async def _sheet_hint(file_id: str, token: str) -> dict[str, Any]:
    """Name every tab of a Sheet, because Drive's CSV export holds only the first one.

    Fails open: the CSV already succeeded, and the tab list is only a pointer to ``sheets``.
    """
    from .sheets import tab_titles

    try:
        tabs = await tab_titles(file_id, token)
    except GoogleError:
        tabs = None
    return {"tabs": tabs, "handoff": "sheets.tabs"}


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


@tool(namespace="drive")
async def export(file_id: str, format: str) -> dict[str, Any]:
    """Convert a native Google Doc, Sheet or Slides deck to another format in a temp file."""
    file_id = safe_id(file_id, "file_id")
    if not isinstance(format, str) or format not in _ALL_EXPORT_FORMATS:
        raise GoogleValidationError(f"format must be one of {', '.join(_ALL_EXPORT_FORMATS)}")
    require_read()
    envelope = await read_reference(file_id, "metadata")
    source = envelope["file"].get("mime_type")
    formats = _EXPORT_FORMATS.get(source)
    if formats is None:
        raise GoogleValidationError(
            "drive.export converts only native Google Docs, Sheets and Slides; "
            "use drive.read to download other files"
        )
    if format not in formats:
        raise GoogleValidationError(
            f"A {_EXPORT_KINDS[source]} exports as {', '.join(formats)}, not {format}"
        )
    content = await drive_request(
        "export_file",
        {"id": file_id, "mime_type": formats[format]},
        credential().access_token or "",
    )
    if not isinstance(content, bytes):
        raise GoogleDownloadError("Google returned an invalid file")
    name = envelope["file"].get("name") or file_id
    path = write_download(f"{name}.{format}", file_id, content)
    envelope.pop("content")
    envelope.update(
        {
            "format": "file",
            "path": path,
            "mime_type": formats[format],
            "size": len(content),
            "content": None,
        }
    )
    return envelope


def _author(raw: Any) -> str | None:
    return clean(raw.get("displayName"), 200) if isinstance(raw, dict) else None


def _emails(raw: Any) -> builtins.list[str]:
    if not isinstance(raw, builtins.list):
        return []
    return [email for email in (clean(value, 320) for value in raw) if email][:_MAX_MENTIONS]


def _discussion_item(raw: Any) -> dict[str, Any] | None:
    """Project the fields comments and replies share; None for deleted or invalid items."""
    if not isinstance(raw, dict) or raw.get("deleted") is True:
        return None
    try:
        item_id = safe_id(raw.get("id"), "comment_id")
    except GoogleValidationError:
        return None
    return {
        "id": item_id,
        "author": _author(raw.get("author")),
        "content": safe_text(raw.get("content"), _MAX_COMMENT_TEXT) or None,
        "created_time": clean(raw.get("createdTime"), 64),
        "mentioned_emails": _emails(raw.get("mentionedEmailAddresses")),
        "assignee_email": clean(raw.get("assigneeEmailAddress"), 320),
    }


def _reply(raw: Any) -> dict[str, Any] | None:
    item = _discussion_item(raw)
    if item is None:
        return None
    action = raw.get("action")
    item["action"] = action if action in {"resolve", "reopen"} else None
    return item


def _comment(raw: Any) -> dict[str, Any] | None:
    item = _discussion_item(raw)
    if item is None:
        return None
    quoted = raw.get("quotedFileContent")
    replies = raw.get("replies")
    item.update(
        {
            "quoted_text": (
                safe_text(quoted.get("value"), _MAX_QUOTED_TEXT) or None
                if isinstance(quoted, dict)
                else None
            ),
            "resolved": raw.get("resolved") is True,
            "modified_time": clean(raw.get("modifiedTime"), 64),
            "replies": [
                reply
                for reply in (
                    _reply(value)
                    for value in (replies if isinstance(replies, builtins.list) else [])
                )
                if reply
            ][:_MAX_REPLIES],
        }
    )
    return item


@tool(namespace="drive")
async def comments(file_id: str, limit: int = 100) -> dict[str, Any]:
    """List a file's non-deleted comments with their replies, mentions and assignees."""
    file_id = safe_id(file_id, "file_id")
    limit = bounded_limit(limit, maximum=_MAX_COMMENTS)
    require_read()
    reference = await read_reference(file_id, "metadata")
    token = credential().access_token or ""
    collected: builtins.list[dict[str, Any]] = []
    page_token: str | None = None
    truncated = False
    for _ in range(_MAX_COMMENT_PAGES):
        payload: dict[str, Any] = {
            "id": file_id,
            "pageSize": min(_COMMENT_PAGE_SIZE, limit - len(collected)),
        }
        if page_token:
            payload["pageToken"] = page_token
        raw = await drive_request("comments", payload, token)
        if not isinstance(raw, dict):
            raise GoogleTransportError("Google returned an invalid response")
        items = raw.get("comments")
        page = [
            item
            for item in (
                _comment(value) for value in (items if isinstance(items, builtins.list) else [])
            )
            if item
        ]
        room = limit - len(collected)
        truncated = len(page) > room
        collected.extend(page[:room])
        next_token = raw.get("nextPageToken")
        page_token = next_token if isinstance(next_token, str) and next_token else None
        if page_token is None or len(collected) >= limit:
            break
    # A remaining token means Google has more comments than were returned.
    truncated = truncated or page_token is not None
    return {
        "file": reference["file"],
        "comments": collected,
        "truncated": truncated,
        "provenance": "google.drive",
    }


__all__ = ["search", "list", "metadata", "read", "export", "comments"]
