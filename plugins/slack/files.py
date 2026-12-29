"""Slack file metadata projection and Slack-hosted file downloads."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import urlsplit

from archie_agent.exec.plugin import tool

from .client import api_call, download
from .errors import (
    SlackDownloadError,
    SlackNotFoundError,
    SlackResponseError,
    SlackValidationError,
)
from .models import safe_permalink
from .policy import require_read

_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_TOO_LARGE = "Slack file exceeds 50 MiB"
_MAX_TEXT = 512
_MAX_PERMALINK = 2048
_MAX_REFERENCE = 2048
_FILE_ID = re.compile(r"F[A-Z0-9]{8,32}")
# Workspace permalink: https://<workspace>.slack.com/files/<user>/<file>/<name>
_PERMALINK_PATH = re.compile(r"/files/[A-Z0-9]+/(F[A-Z0-9]{8,32})(?:/.*)?")
# Download URL: https://files.slack.com/files-pri/<team>-<file>/<name>
_PRIVATE_PATH = re.compile(r"/files-pri/[TE][A-Z0-9]+-(F[A-Z0-9]{8,32})(?:/.*)?")
_NOT_FOUND = frozenset({"file_not_found", "file_deleted", "not_visible"})
# Downloaded files get a conservative ASCII name, because the model passes the path to
# shell commands and file names are chosen by whoever uploaded the file.
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_EXTENSION = re.compile(r"[A-Za-z0-9]{1,15}")
_MAX_NAME = 100


def _text(value: Any) -> str | None:
    return value[:_MAX_TEXT] if isinstance(value, str) and value else None


def _size(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def file_projection(raw: Any) -> dict[str, Any] | None:
    """Project a Slack file object to bounded metadata; ``None`` without a string ID.

    Download URLs are left out: files are fetched only through ``download_file``.
    """
    if not isinstance(raw, dict):
        return None
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not identifier or len(identifier) > 256:
        return None
    permalink = raw.get("permalink")
    if not isinstance(permalink, str) or len(permalink) > _MAX_PERMALINK:
        permalink = None
    return {
        "id": identifier,
        "name": _text(raw.get("name")),
        "title": _text(raw.get("title")),
        "mimetype": _text(raw.get("mimetype")),
        "filetype": _text(raw.get("filetype")),
        "size": _size(raw.get("size")),
        "mode": _text(raw.get("mode")),
        "permalink": safe_permalink(permalink) if permalink else None,
    }


def parse_file_reference(value: Any) -> str:
    """Return the file ID from an ``F…`` ID, a Slack file permalink or a download URL.

    The URL is only parsed for its ID; it is never fetched.
    """
    invalid = SlackValidationError("file must be a Slack file ID or a Slack file link")
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > _MAX_REFERENCE:
        raise invalid
    reference = value.strip()
    if _FILE_ID.fullmatch(reference):
        return reference
    try:
        parsed = urlsplit(reference)
        host = parsed.hostname
    except ValueError as exc:
        raise invalid from exc
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise invalid
    if host == "files.slack.com":
        match = _PRIVATE_PATH.fullmatch(parsed.path)
    elif host.endswith(".slack.com"):
        match = _PERMALINK_PATH.fullmatch(parsed.path)
    else:
        match = None
    if match is None:
        raise invalid
    return match.group(1)


def _download_name(name: Any, file_id: str) -> str:
    """Return a shell-safe ASCII filename from the Slack name, else the file ID.

    Same rules as ``plugins/google/drive.py``: an ASCII alphanumeric extension of up to 15
    characters is kept; in the stem, runs of other characters become ``_`` and leading or
    trailing ``.``, ``_`` and ``-`` are dropped.
    """

    def stem_of(value: str) -> str:
        return _UNSAFE_NAME.sub("_", value).strip("._-")

    raw = name.strip() if isinstance(name, str) else ""
    base, dot, suffix = raw.rpartition(".")
    if dot and _EXTENSION.fullmatch(suffix):
        extension = f".{suffix}"
    else:
        base, extension = raw, ""
    stem = stem_of(base) or stem_of(file_id) or "download"
    return stem[: _MAX_NAME - len(extension)] + extension


def _write_download(name: Any, file_id: str, content: bytes) -> str:
    """Write ``content`` into a new private temp directory and return the file's path."""
    filename = _download_name(name, file_id)
    try:
        directory = tempfile.mkdtemp(prefix="archie-slack-")
    except OSError as exc:
        raise SlackDownloadError("Slack file could not be written") from exc
    path = os.path.join(directory, filename)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    except OSError as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise SlackDownloadError("Slack file could not be written") from exc
    return path


def _is_html(content_type: str | None) -> bool:
    if not isinstance(content_type, str):
        return False
    return content_type.split(";", 1)[0].strip().lower() == "text/html"


async def _file_info(file_id: str) -> dict[str, Any]:
    envelope = await api_call("files.info", {"file": file_id})
    if envelope.get("ok") is not True:
        if envelope.get("error") in _NOT_FOUND:
            raise SlackNotFoundError("Slack file was not found")
        raise SlackResponseError("Slack rejected the file lookup")
    raw = envelope.get("file")
    if not isinstance(raw, dict) or raw.get("id") != file_id:
        raise SlackResponseError("Slack returned malformed file data")
    return raw


@tool(namespace="slack")
async def download_file(file: str) -> dict:
    """Download one Slack-hosted file, by ID or Slack file link, to a new temp directory."""
    file_id = parse_file_reference(file)
    require_read()
    raw = await _file_info(file_id)
    projected = file_projection(raw)
    if projected is None:
        raise SlackResponseError("Slack returned malformed file data")
    mode = raw.get("mode")
    if mode == "tombstone":
        raise SlackNotFoundError("Slack file was not found")
    if mode == "external" or raw.get("is_external") is True:
        raise SlackDownloadError("Slack file is hosted outside Slack and can't be downloaded")
    if mode == "hidden_by_limit":
        raise SlackDownloadError("Slack file is hidden by the workspace's plan limits")
    url = raw.get("url_private_download") or raw.get("url_private")
    if not isinstance(url, str) or not url:
        raise SlackDownloadError("Slack file has no download URL")
    declared = projected["size"]
    if declared is not None and declared > _MAX_DOWNLOAD_BYTES:
        raise SlackDownloadError(_TOO_LARGE)
    content, content_type = await download(
        url, max_bytes=_MAX_DOWNLOAD_BYTES, oversize_error=SlackDownloadError(_TOO_LARGE)
    )
    # Slack answers a download it won't serve with a 200 HTML sign-in page.
    if _is_html(content_type) and (projected["mimetype"] or "").lower() != "text/html":
        raise SlackDownloadError("Slack returned a sign-in page instead of the file")
    path = _write_download(projected["name"], file_id, content)
    return {"file": projected, "path": path, "size": len(content)}
