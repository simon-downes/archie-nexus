"""Shared offline-testable boundaries for Google Workspace tools."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import urlparse

import httpx
from archie_agent.exec import plugin as sdk
from archie_agent.exec.plugin import ToolError
from archie_shared.credentials.models import OAuthCredential


class GoogleError(ToolError):
    """Base class for sanitized Google tool failures."""


class GoogleValidationError(GoogleError):
    pass


class GoogleConfigurationError(GoogleError):
    pass


class GoogleAuthenticationError(GoogleError):
    pass


class GoogleAuthorizationError(GoogleError):
    pass


class GoogleNotFoundError(GoogleError):
    pass


class GoogleRateLimitError(GoogleError):
    pass


class GoogleTransportError(GoogleError):
    pass


class GoogleAttachmentError(GoogleError):
    pass


class GoogleDownloadError(GoogleError):
    pass


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Downloaded files get a conservative ASCII name, because the model passes the path to
# shell commands and Drive names are chosen by whoever shared the file.
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_EXTENSION = re.compile(r"[A-Za-z0-9]{1,15}")
_MAX_NAME = 100
# Without these, Drive files.get returns 404 for shared-drive files and files.list omits them.
DRIVE_SHARED_DRIVES = {"supportsAllDrives": "true"}
DRIVE_ALL_DRIVES = {
    **DRIVE_SHARED_DRIVES,
    "includeItemsFromAllDrives": "true",
    "corpora": "allDrives",
}


def text(value: Any, name: str, *, maximum: int = 500) -> str:
    if not isinstance(value, str):
        raise GoogleValidationError(f"{name} must be a string")
    value = value.strip()
    if not value or len(value) > maximum or _CONTROL.search(value):
        raise GoogleValidationError(f"{name} must be 1-{maximum} safe characters")
    return value


def bounded_limit(value: Any, *, maximum: int, name: str = "limit") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise GoogleValidationError(f"{name} must be 1-{maximum}")
    return value


def safe_id(value: Any, name: str = "id", maximum: int = 256) -> str:
    return text(value, name, maximum=maximum)


def drive_text_query(value: str) -> str:
    """Build a Drive ``q`` expression that matches plain text in names or content."""
    literal = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"(name contains '{literal}' or fullText contains '{literal}') and trashed = false"


def require_read() -> None:
    sdk.require_read(GoogleAuthorizationError, "Google reads are disabled by policy")


def require_write() -> None:
    sdk.require_write(GoogleAuthorizationError, "Google writes are disabled by policy")


def credential() -> OAuthCredential:
    credentials = sdk.context().credentials  # no context fails closed with PluginContextError
    try:
        value = credentials.get()
    except Exception as exc:
        raise GoogleConfigurationError("Google credentials are unavailable or invalid") from exc
    if not isinstance(value, OAuthCredential) or not value.access_token:
        raise GoogleConfigurationError("Google credentials are incomplete")
    return value


def clean(value: Any, maximum: int | None = 500) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or _CONTROL.search(value):
        return None
    return value if maximum is None else value[:maximum]


def safe_url(value: Any) -> str | None:
    value = clean(value, 2000)
    if value is None:
        return None
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.username or parsed.password or not parsed.netloc:
        return None
    return value


def safe_text(value: Any, maximum: int) -> str | None:
    if not isinstance(value, str):
        return None
    return value[:maximum]


def _diagnostic(value: Any, maximum: int = 240) -> str | None:
    """Return bounded, single-line diagnostic text without control characters."""
    if not isinstance(value, str):
        return None
    value = _CONTROL.sub(" ", value).strip()
    return value[:maximum] or None


def _provider_error_detail(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    reasons: list[str] = []
    for item in error.get("errors", []) if isinstance(error.get("errors"), list) else []:
        if isinstance(item, dict):
            reason = _diagnostic(item.get("reason"), 80)
            if reason and reason not in reasons:
                reasons.append(reason)
    for item in error.get("details", []) if isinstance(error.get("details"), list) else []:
        if isinstance(item, dict):
            reason = _diagnostic(item.get("reason"), 80)
            if reason and reason not in reasons:
                reasons.append(reason)
    message = _diagnostic(error.get("message"))
    detail = ", ".join(reasons)
    if message:
        detail = f"{detail}: {message}" if detail else message
    return detail or None


async def _google_get(
    url: str,
    token: str,
    *,
    params: dict[str, Any] | None = None,
    method: str = "GET",
    json: dict[str, Any] | None = None,
    timeout: float = 30,
    max_response_bytes: int | None = None,
    oversize_error: GoogleError | None = None,
) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            request_kwargs = {
                "params": params,
                "json": json,
                "headers": {"Authorization": f"Bearer {token}"},
            }
            if max_response_bytes is None:
                response = await client.request(method, url, **request_kwargs)
            else:
                async with client.stream(method, url, **request_kwargs) as streamed:
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in streamed.aiter_bytes(chunk_size=64 * 1024):
                        total += len(chunk)
                        if total > max_response_bytes:
                            raise oversize_error or GoogleTransportError(
                                "Google response exceeded the allowed size"
                            )
                        chunks.append(chunk)
                    # aiter_bytes() has already decoded any Content-Encoding. Drop the
                    # encoding headers so httpx does not try to decompress the bytes again.
                    headers = streamed.headers.copy()
                    headers.pop("content-encoding", None)
                    headers.pop("content-length", None)
                    response = httpx.Response(
                        streamed.status_code,
                        headers=headers,
                        content=b"".join(chunks),
                        request=streamed.request,
                        extensions=streamed.extensions,
                    )
    except httpx.TimeoutException as exc:
        raise GoogleTransportError(f"Google request timed out ({type(exc).__name__})") from exc
    except httpx.HTTPError as exc:
        detail = _diagnostic(str(exc))
        suffix = f": {detail}" if detail else ""
        raise GoogleTransportError(f"Google request failed ({type(exc).__name__}){suffix}") from exc
    if response.status_code == 401:
        raise GoogleAuthenticationError("Google authentication failed")
    if response.status_code == 403:
        detail = "Google authorization failed"
        try:
            payload = response.json()
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            message = error.get("message") if isinstance(error, dict) else None
            reason = None
            details = error.get("details", []) if isinstance(error, dict) else []
            if isinstance(details, list):
                for item in details:
                    if isinstance(item, dict) and isinstance(item.get("reason"), str):
                        reason = item["reason"]
                        break
            if isinstance(message, str) and message.strip():
                detail = message.strip()
            if reason:
                detail = f"{detail} ({reason})"
        except (ValueError, TypeError):
            pass
        raise GoogleAuthorizationError(detail)
    if response.status_code == 404:
        raise GoogleNotFoundError("Google resource was not found")
    if response.status_code == 429:
        raise GoogleRateLimitError("Google rate limit exceeded")
    if response.status_code >= 400:
        detail = _provider_error_detail(response)
        suffix = f": {detail}" if detail else ""
        raise GoogleTransportError(f"Google request failed (HTTP {response.status_code}){suffix}")
    if max_response_bytes is not None and len(response.content) > max_response_bytes:
        raise oversize_error or GoogleTransportError("Google response exceeded the allowed size")
    return response


async def google_json(
    url: str,
    token: str,
    *,
    params: dict[str, Any] | None = None,
    method: str = "GET",
    json: dict[str, Any] | None = None,
    timeout: float = 30,
    allow_empty: bool = False,
    max_response_bytes: int | None = None,
    oversize_error: GoogleError | None = None,
) -> Any:
    """Fetch one bounded Google JSON response without exposing credentials.

    ``oversize_error`` replaces the default transport error when the body exceeds
    ``max_response_bytes``.
    """
    response = await _google_get(
        url,
        token,
        params=params,
        method=method,
        json=json,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        oversize_error=oversize_error,
    )
    if allow_empty and not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise GoogleTransportError("Google returned an invalid response") from exc


async def google_text(url: str, token: str, *, params: dict[str, Any] | None = None) -> str:
    """Fetch bounded textual Google content without exposing credentials."""
    response = await _google_get(url, token, params=params)
    return response.text


async def google_bytes(
    url: str,
    token: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: float = 30,
    max_response_bytes: int,
    oversize_error: GoogleError | None = None,
) -> bytes:
    """Fetch bounded binary Google content without exposing credentials.

    ``oversize_error`` replaces the default transport error when the body exceeds
    ``max_response_bytes``.
    """
    response = await _google_get(
        url,
        token,
        params=params,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        oversize_error=oversize_error,
    )
    return response.content


def download_name(name: Any, file_id: str) -> str:
    """Return a shell-safe ASCII filename from the Drive name, else the file ID.

    An ASCII alphanumeric extension of up to 15 characters is kept. In the stem, runs of
    other characters become ``_`` and leading or trailing ``.``, ``_`` and ``-`` are dropped
    (no hidden files or option-like names). A stem with nothing left falls back to the file
    ID, still with the extension, so tools that pick a reader by extension keep working.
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


def write_download(name: Any, file_id: str, content: bytes) -> str:
    """Write ``content`` into a new private temp directory and return the file's path."""
    filename = download_name(name, file_id)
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
