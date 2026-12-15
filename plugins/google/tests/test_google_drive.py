"""Drive shared-drive coverage, file downloads and comments."""

from __future__ import annotations

import json
import stat
import tempfile
from pathlib import Path

import httpx
import pytest
from archie_plugins.google import drive
from archie_plugins.google.common import GoogleDownloadError

_SHARED = {"supportsAllDrives": "true"}
_ALL_DRIVES = {
    "supportsAllDrives": "true",
    "includeItemsFromAllDrives": "true",
    "corpora": "allDrives",
}


@pytest.fixture
def json_calls(monkeypatch):
    calls = []

    async def fake_google_json(url, token, *, params=None, **kwargs):
        calls.append((url, params))
        return {"files": [], "id": "f1"}

    monkeypatch.setattr(drive, "google_json", fake_google_json)
    return calls


@pytest.mark.parametrize("operation", ["search", "list"])
async def test_drive_lists_include_shared_drives(json_calls, operation):
    await drive.drive_request(operation, {"pageSize": 3}, "token")
    [(url, params)] = json_calls
    assert url == "https://www.googleapis.com/drive/v3/files"
    assert params.items() >= _ALL_DRIVES.items()


async def test_drive_metadata_supports_shared_drives(json_calls):
    await drive.drive_request("metadata", {"id": "f1", "purpose": "metadata"}, "token")
    [(url, params)] = json_calls
    assert url == "https://www.googleapis.com/drive/v3/files/f1"
    assert params.items() >= _SHARED.items()


async def test_drive_text_download_supports_shared_drives(monkeypatch):
    calls = []

    async def fake_google_text(url, token, *, params=None):
        calls.append((url, params))
        return "hello"

    monkeypatch.setattr(drive, "google_text", fake_google_text)
    await drive.drive_request("download_text", {"id": "f1", "mime_type": "text/plain"}, "t")
    assert calls == [
        ("https://www.googleapis.com/drive/v3/files/f1", {"alt": "media", **_SHARED}),
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("78390", 78390), ("0", 0), (None, None), ("-1", None), ("big", None), (True, None)],
)
async def test_drive_metadata_projects_size(monkeypatch, raw, expected):
    async def fake_request(operation, payload, token):
        item = {"id": "f1", "name": "a.docx", "mimeType": "application/pdf"}
        if raw is not None:
            item["size"] = raw
        return item

    monkeypatch.setattr(drive, "drive_request", fake_request)
    result = await drive.metadata("f1")
    assert result["file"]["size"] == expected


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture
def temp_root(monkeypatch, tmp_path):
    """Point ``tempfile`` at a per-test directory so downloads can be inspected."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def _fake_drive(monkeypatch, *, mime=DOCX, name="Assessment.docx", size=None, body=b"PK\x03\x04"):
    calls = []

    async def fake_request(operation, payload, token):
        calls.append(operation)
        if operation == "metadata":
            item = {"id": "f1", "name": name, "mimeType": mime}
            if size is not None:
                item["size"] = str(size)
            return item
        if operation == "download":
            return body
        raise AssertionError(operation)

    monkeypatch.setattr(drive, "drive_request", fake_request)
    return calls


@pytest.mark.parametrize(
    "mime", [DOCX, "image/png", "application/pdf", "text/html", "application/octet-stream"]
)
async def test_drive_read_downloads_binary_file_to_temp(monkeypatch, temp_root, mime):
    body = b"\x00binary\xffbytes"
    calls = _fake_drive(monkeypatch, mime=mime, size=len(body), body=body)
    result = await drive.read("f1")
    assert calls == ["metadata", "download"]
    path = Path(result["path"])
    assert path.is_absolute()
    assert path.parent.parent == temp_root
    assert path.parent.name.startswith("archie-drive-")
    assert path.name == "Assessment.docx"
    assert path.read_bytes() == body
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert result["format"] == "file"
    assert result["mime_type"] == mime
    assert result["size"] == len(body)
    assert result["content"] is None
    assert result["file"]["id"] == "f1"
    assert result["provenance"] == "google.drive"


async def test_drive_read_downloads_each_call_to_a_new_directory(monkeypatch, temp_root):
    _fake_drive(monkeypatch)
    first = await drive.read("f1")
    second = await drive.read("f1")
    assert first["path"] != second["path"]


@pytest.mark.parametrize("name", ["../x", "a/b", "a\\b", "..", "   ", None, "bad\nname"])
async def test_drive_download_unsafe_name_falls_back_to_file_id(monkeypatch, temp_root, name):
    _fake_drive(monkeypatch, name=name)
    result = await drive.read("f1")
    assert Path(result["path"]).name == "f1"
    assert Path(result["path"]).parent.parent == temp_root


async def test_drive_download_refuses_declared_oversize_before_request(monkeypatch, temp_root):
    calls = _fake_drive(monkeypatch, size=drive._MAX_DOWNLOAD_BYTES + 1)
    with pytest.raises(GoogleDownloadError, match="^Drive file exceeds 50 MiB$"):
        await drive.read("f1")
    assert calls == ["metadata"]
    assert list(temp_root.iterdir()) == []


async def test_drive_download_refuses_streamed_oversize(monkeypatch, temp_root):
    monkeypatch.setattr(drive, "_MAX_DOWNLOAD_BYTES", 16)
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.params.get("alt") == "media":
            return httpx.Response(200, content=b"x" * 64)
        body = {"id": "f1", "name": "big.pdf", "mimeType": "application/pdf"}
        return httpx.Response(200, content=json.dumps(body).encode())

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    with pytest.raises(GoogleDownloadError, match="^Drive file exceeds 50 MiB$"):
        await drive.read("f1")
    assert [r.url.params.get("supportsAllDrives") for r in requests] == ["true", "true"]
    assert list(temp_root.iterdir()) == []


async def test_drive_download_write_failure_leaves_nothing(monkeypatch, temp_root):
    _fake_drive(monkeypatch)

    real_open = drive.os.open

    def broken_open(path, *args, **kwargs):
        # Fail only the download file, so rmtree's own os.open calls still work.
        if str(path).endswith("Assessment.docx"):
            raise OSError("disk full")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(drive.os, "open", broken_open)
    with pytest.raises(GoogleDownloadError, match="^Drive file could not be written$"):
        await drive.read("f1")
    assert list(temp_root.iterdir()) == []


async def test_drive_download_rejects_non_bytes_response(monkeypatch, temp_root):
    _fake_drive(monkeypatch, body="text")
    with pytest.raises(GoogleDownloadError):
        await drive.read("f1")
    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize("format", ["reference", "text"])
async def test_drive_read_without_auto_never_downloads(monkeypatch, temp_root, format):
    calls = _fake_drive(monkeypatch)
    result = await drive.read("f1", format=format)
    assert calls == ["metadata"]
    assert result["format"] == "reference"
    assert result["content"] is None
    assert "path" not in result


@pytest.mark.parametrize(
    "mime",
    ["application/vnd.google-apps.form", "application/vnd.google-apps.folder", None],
)
async def test_drive_read_keeps_reference_for_native_and_unknown_types(
    monkeypatch, temp_root, mime
):
    calls = _fake_drive(monkeypatch, mime=mime)
    result = await drive.read("f1")
    assert calls == ["metadata"]
    assert result["format"] == "reference"


async def test_private_read_seam_never_downloads(monkeypatch, temp_root):
    """Meet calls ``read_reference(id, "read")``; it must stay reference-only."""
    calls = _fake_drive(monkeypatch)
    result = await drive.read_reference("f1", "read")
    assert calls == ["metadata"]
    assert result["format"] == "reference"


async def test_drive_read_text_file_stays_inline(monkeypatch, temp_root):
    async def fake_request(operation, payload, token):
        if operation == "metadata":
            return {"id": "f1", "name": "a.txt", "mimeType": "text/plain"}
        assert operation == "download_text"
        return "hello"

    monkeypatch.setattr(drive, "drive_request", fake_request)
    result = await drive.read("f1")
    assert result["format"] == "text"
    assert result["content"] == "hello"
    assert list(temp_root.iterdir()) == []


async def test_drive_download_request_is_bounded(monkeypatch):
    calls = []

    async def fake_google_bytes(url, token, **kwargs):
        calls.append((url, kwargs))
        return b""

    monkeypatch.setattr(drive, "google_bytes", fake_google_bytes)
    await drive.drive_request("download", {"id": "a/b"}, "t")
    [(url, kwargs)] = calls
    assert url == "https://www.googleapis.com/drive/v3/files/a%2Fb"
    assert kwargs["params"] == {"alt": "media", **_SHARED}
    assert kwargs["timeout"] == 120
    assert kwargs["max_response_bytes"] == 50 * 1024 * 1024
    assert isinstance(kwargs["oversize_error"], GoogleDownloadError)
