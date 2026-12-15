"""Drive shared-drive coverage, file downloads and comments."""

from __future__ import annotations

import pytest
from archie_plugins.google import drive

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
