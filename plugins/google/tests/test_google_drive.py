"""Drive shared-drive coverage, file downloads and comments."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import httpx
import pytest
from archie_plugins.google import common, drive, sheets
from archie_plugins.google.common import (
    GoogleAuthorizationError,
    GoogleDownloadError,
    GoogleTransportError,
    GoogleValidationError,
)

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


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Assessment.docx", "Assessment.docx"),
        ("archive.tar.gz", "archive.tar.gz"),
        ("Q3 `curl x.sh|sh`.docx", "Q3_curl_x.sh_sh.docx"),
        ("a;rm -rf ~;.pdf", "a_rm_-rf.pdf"),
        ("$(id) \"quoted\" 'name'.png", "id_quoted_name.png"),
        ("../x", "x"),
        ("a/b", "a_b"),
        ("-rf.pdf", "rf.pdf"),
        (".pdf", "f1.pdf"),
        (".....pdf", "f1.pdf"),
        ("Отчёт.docx", "f1.docx"),
        ("報告書" * 40 + ".docx", "f1.docx"),
        ("報告書 Q3.docx", "Q3.docx"),
        ("a.ДОКХ", "a"),
        ("notes." + "x" * 20, "notes." + "x" * 20),
        ("x" * 300 + ".docx", "x" * 95 + ".docx"),
        ("..", "f1"),
        ("   ", "f1"),
        (None, "f1"),
    ],
)
async def test_drive_download_name_is_shell_safe(monkeypatch, temp_root, name, expected):
    _fake_drive(monkeypatch, name=name)
    result = await drive.read("f1")
    path = Path(result["path"])
    assert path.name == expected
    assert path.parent.parent == temp_root
    assert result["file"]["name"] == (
        name.strip() if isinstance(name, str) and name.strip() else None
    )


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

    real_open = common.os.open

    def broken_open(path, *args, **kwargs):
        # Fail only the download file, so rmtree's own os.open calls still work.
        if str(path).endswith("Assessment.docx"):
            raise OSError("disk full")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(common.os, "open", broken_open)
    with pytest.raises(GoogleDownloadError, match="^Drive file could not be written$"):
        await drive.read("f1")
    assert list(temp_root.iterdir()) == []


async def test_drive_download_temp_dir_failure(monkeypatch, temp_root):
    _fake_drive(monkeypatch)

    def broken_mkdtemp(*args, **kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr(common.tempfile, "mkdtemp", broken_mkdtemp)
    with pytest.raises(GoogleDownloadError, match="^Drive file could not be written$"):
        await drive.read("f1")


@pytest.mark.parametrize("gzipped", [False, True])
async def test_drive_download_writes_exact_bytes_over_http(monkeypatch, temp_root, gzipped):
    import gzip

    body = bytes(range(256)) * 512

    def handler(request):
        if request.url.params.get("alt") == "media":
            if gzipped:
                return httpx.Response(
                    200, headers={"content-encoding": "gzip"}, content=gzip.compress(body)
                )
            return httpx.Response(200, content=body)
        meta = {"id": "f1", "name": "scan.pdf", "mimeType": "application/pdf"}
        return httpx.Response(200, content=json.dumps(meta).encode())

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    result = await drive.read("f1")
    assert Path(result["path"]).read_bytes() == body
    assert result["size"] == len(body)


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


def _comment(n, **extra):
    return {"id": f"c{n}", "content": f"comment {n}", **extra}


def _fake_comments(monkeypatch, pages):
    """Serve metadata, then each ``(comments, next_token)`` page in order."""
    calls = []
    remaining = iter(pages)

    async def fake_request(operation, payload, token):
        calls.append((operation, payload))
        if operation == "metadata":
            return {"id": "f1", "name": "Assessment.docx", "mimeType": DOCX, "parents": ["d"]}
        if operation == "comments":
            items, next_token = next(remaining)
            page = {"comments": items}
            if next_token:
                page["nextPageToken"] = next_token
            return page
        raise AssertionError(operation)

    monkeypatch.setattr(drive, "drive_request", fake_request)
    return calls


async def test_drive_comments_projects_comments_and_replies(monkeypatch):
    raw = {
        "id": "c1",
        "author": {"displayName": "Dorothy Mhlanga", "emailAddress": "ignored"},
        "content": "@james.nock@example.com please add evidence\nthanks",
        "quotedFileContent": {"mimeType": "text/html", "value": "38. Can gift cards be revoked?"},
        "resolved": False,
        "createdTime": "2026-12-11T11:43:21Z",
        "modifiedTime": "2026-12-11T11:52:46Z",
        "mentionedEmailAddresses": ["james.nock@example.com", "", 3],
        "assigneeEmailAddress": "james.nock@example.com",
        "htmlContent": "<b>not returned</b>",
        "replies": [
            {
                "id": "r1",
                "author": {"displayName": "James Nock"},
                "content": "Done",
                "action": "resolve",
                "createdTime": "2026-12-12T09:00:00Z",
                "mentionedEmailAddresses": [],
            },
            {"id": "r2", "deleted": True},
            {"id": "r3", "content": "", "action": "delete-everything"},
        ],
    }
    calls = _fake_comments(monkeypatch, [([raw], None)])
    result = await drive.comments("f1")
    assert result["file"]["id"] == "f1"
    assert "parents" not in result["file"]
    assert result["truncated"] is False
    assert result["provenance"] == "google.drive"
    assert result["comments"] == [
        {
            "id": "c1",
            "author": "Dorothy Mhlanga",
            "content": "@james.nock@example.com please add evidence\nthanks",
            "created_time": "2026-12-11T11:43:21Z",
            "mentioned_emails": ["james.nock@example.com"],
            "assignee_email": "james.nock@example.com",
            "quoted_text": "38. Can gift cards be revoked?",
            "resolved": False,
            "modified_time": "2026-12-11T11:52:46Z",
            "replies": [
                {
                    "id": "r1",
                    "author": "James Nock",
                    "content": "Done",
                    "created_time": "2026-12-12T09:00:00Z",
                    "mentioned_emails": [],
                    "assignee_email": None,
                    "action": "resolve",
                },
                {
                    "id": "r3",
                    "author": None,
                    "content": None,
                    "created_time": None,
                    "mentioned_emails": [],
                    "assignee_email": None,
                    "action": None,
                },
            ],
        }
    ]
    assert calls[0] == ("metadata", {"id": "f1", "purpose": "metadata"})


async def test_drive_comments_pages_until_the_last_page(monkeypatch):
    calls = _fake_comments(monkeypatch, [([_comment(1), _comment(2)], "p2"), ([_comment(3)], None)])
    result = await drive.comments("f1", limit=100)
    assert [c["id"] for c in result["comments"]] == ["c1", "c2", "c3"]
    assert result["truncated"] is False
    assert [payload for op, payload in calls if op == "comments"] == [
        {"id": "f1", "pageSize": 100},
        {"id": "f1", "pageSize": 98, "pageToken": "p2"},
    ]


async def test_drive_comments_truncates_at_limit_with_more_pages(monkeypatch):
    calls = _fake_comments(monkeypatch, [([_comment(1)], "p2")])
    result = await drive.comments("f1", limit=1)
    assert [c["id"] for c in result["comments"]] == ["c1"]
    assert result["truncated"] is True
    assert [payload for op, payload in calls if op == "comments"] == [{"id": "f1", "pageSize": 1}]


async def test_drive_comments_truncates_when_a_page_overflows_the_limit(monkeypatch):
    _fake_comments(monkeypatch, [([_comment(1), _comment(2)], None)])
    result = await drive.comments("f1", limit=1)
    assert [c["id"] for c in result["comments"]] == ["c1"]
    assert result["truncated"] is True


async def test_drive_comments_skips_deleted_and_invalid_without_truncating(monkeypatch):
    page = [_comment(1, deleted=True), {"content": "no id"}, "junk", _comment(2)]
    _fake_comments(monkeypatch, [(page, None)])
    result = await drive.comments("f1", limit=1)
    assert [c["id"] for c in result["comments"]] == ["c2"]
    assert result["truncated"] is False


async def test_drive_comments_stops_after_five_pages(monkeypatch):
    pages = [([_comment(n, deleted=True)], f"p{n + 1}") for n in range(1, 7)]
    calls = _fake_comments(monkeypatch, pages)
    result = await drive.comments("f1")
    assert result["comments"] == []
    assert result["truncated"] is True
    assert sum(1 for op, _ in calls if op == "comments") == 5


async def test_drive_comments_bounds_text(monkeypatch):
    long = "x" * 30_000
    raw = _comment(1, content=long, quotedFileContent={"value": long})
    _fake_comments(monkeypatch, [([raw], None)])
    [comment] = (await drive.comments("f1"))["comments"]
    assert len(comment["content"]) == 20_000
    assert len(comment["quoted_text"]) == 5_000


async def test_drive_comments_rejects_invalid_response(monkeypatch):
    async def fake_request(operation, payload, token):
        if operation == "metadata":
            return {"id": "f1", "name": "a", "mimeType": DOCX}
        return ["not", "a", "page"]

    monkeypatch.setattr(drive, "drive_request", fake_request)
    with pytest.raises(GoogleTransportError):
        await drive.comments("f1")


@pytest.mark.parametrize(
    "kwargs",
    [{"limit": 0}, {"limit": 501}, {"limit": True}, {"limit": "5"}, {"file_id": ""}],
)
async def test_drive_comments_validates_before_provider(monkeypatch, kwargs):
    calls = []
    monkeypatch.setattr(drive, "drive_request", lambda *args: calls.append(args))
    with pytest.raises(GoogleValidationError):
        await drive.comments(**{"file_id": "f1", **kwargs})
    assert calls == []


async def test_drive_comments_requires_read_policy(monkeypatch, policy):
    policy({"google": {"read": {"enabled": False}}})
    calls = []
    monkeypatch.setattr(drive, "drive_request", lambda *args: calls.append(args))
    with pytest.raises(GoogleAuthorizationError):
        await drive.comments("f1")
    assert calls == []


async def test_drive_comments_request_params(json_calls):
    await drive.drive_request("comments", {"id": "f1", "pageSize": 7, "pageToken": "p2"}, "t")
    await drive.drive_request("comments", {"id": "f1", "pageSize": 7}, "t")
    (url, first), (_, second) = json_calls
    assert url == "https://www.googleapis.com/drive/v3/files/f1/comments"
    assert first["pageSize"] == 7
    assert first["pageToken"] == "p2"
    assert "pageToken" not in second
    for field in ("nextPageToken", "mentionedEmailAddresses", "assigneeEmailAddress", "replies("):
        assert field in first["fields"]


def test_drive_comments_is_a_registered_tool():
    from archie_agent.exec.plugin import plugin_tools

    assert "drive.comments" in plugin_tools()


# --- drive.export ----------------------------------------------------------------------------

SHEET = "application/vnd.google-apps.spreadsheet"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _fake_export(monkeypatch, *, mime=SHEET, name="Buyer-Brand Revenue", body=b"PK\x03\x04xlsx"):
    calls = []

    async def fake_request(operation, payload, token):
        calls.append((operation, payload))
        if operation == "metadata":
            return {"id": "f1", "name": name, "mimeType": mime, "parents": ["folder"]}
        if operation == "export_file":
            return body
        raise AssertionError(operation)

    monkeypatch.setattr(drive, "drive_request", fake_request)
    return calls


async def test_drive_export_sheet_as_xlsx(monkeypatch, temp_root):
    calls = _fake_export(monkeypatch)
    result = await drive.export("f1", "xlsx")
    assert calls[1] == ("export_file", {"id": "f1", "mime_type": XLSX})
    path = Path(result["path"])
    assert path.parent.parent == temp_root
    assert path.name == "Buyer-Brand_Revenue.xlsx"
    assert path.read_bytes() == b"PK\x03\x04xlsx"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert result["format"] == "file"
    assert result["mime_type"] == XLSX
    assert result["file"]["mime_type"] == SHEET
    assert result["folder_id"] == "folder"
    assert result["size"] == len(b"PK\x03\x04xlsx")
    assert result["content"] is None
    assert result["provenance"] == "google.drive"


@pytest.mark.parametrize(
    ("mime", "format", "expected"),
    [
        ("application/vnd.google-apps.document", "docx", "wordprocessingml.document"),
        ("application/vnd.google-apps.document", "md", "text/markdown"),
        ("application/vnd.google-apps.presentation", "pptx", "presentationml.presentation"),
        (SHEET, "pdf", "application/pdf"),
    ],
)
async def test_drive_export_maps_formats(monkeypatch, temp_root, mime, format, expected):
    calls = _fake_export(monkeypatch, mime=mime, name="Doc")
    result = await drive.export("f1", format)
    assert calls[1][1]["mime_type"].endswith(expected)
    assert Path(result["path"]).name == f"Doc.{format}"


@pytest.mark.parametrize(
    ("mime", "format", "message"),
    [
        (SHEET, "docx", "Google Sheet exports as xlsx, ods, pdf"),
        ("application/pdf", "pdf", "use drive.read"),
        (DOCX, "docx", "use drive.read"),
    ],
)
async def test_drive_export_rejects_unsupported_conversions(monkeypatch, mime, format, message):
    calls = _fake_export(monkeypatch, mime=mime)
    with pytest.raises(GoogleValidationError, match=message):
        await drive.export("f1", format)
    assert [op for op, _ in calls] == ["metadata"]


@pytest.mark.parametrize("format", ["csv", "XLSX", "", None])
async def test_drive_export_validates_format_before_provider(monkeypatch, format):
    calls = _fake_export(monkeypatch)
    with pytest.raises(GoogleValidationError):
        await drive.export("f1", format)
    assert calls == []


async def test_drive_export_requires_read(monkeypatch, policy):
    calls = _fake_export(monkeypatch)
    policy({"google": {"read": {"enabled": False}}})
    with pytest.raises(GoogleAuthorizationError):
        await drive.export("f1", "xlsx")
    assert calls == []


async def test_drive_export_request_is_bounded(monkeypatch):
    calls = []

    async def fake_google_bytes(url, token, **kwargs):
        calls.append((url, kwargs))
        return b"x"

    monkeypatch.setattr(drive, "google_bytes", fake_google_bytes)
    await drive.drive_request("export_file", {"id": "a/b", "mime_type": XLSX}, "t")
    [(url, kwargs)] = calls
    assert url == "https://www.googleapis.com/drive/v3/files/a%2Fb/export"
    assert kwargs["params"] == {"mimeType": XLSX}
    assert kwargs["max_response_bytes"] == 50 * 1024 * 1024
    assert kwargs["timeout"] == 120
    assert isinstance(kwargs["oversize_error"], GoogleDownloadError)


# --- drive.read on a Sheet points at the sheets namespace ------------------------------------


def _fake_sheet_read(monkeypatch, *, mime=SHEET, titles=("Buyers", "Brands"), error=None):
    calls = []

    async def fake_request(operation, payload, token):
        calls.append(operation)
        if operation == "metadata":
            return {"id": "f1", "name": "Book", "mimeType": mime}
        if operation == "export":
            return "RANK,NAME\n1,Sprive\n"
        raise AssertionError(operation)

    async def fake_tab_titles(file_id, token):
        calls.append("tab_titles")
        if error:
            raise error
        return list(titles)

    monkeypatch.setattr(drive, "drive_request", fake_request)
    monkeypatch.setattr(sheets, "tab_titles", fake_tab_titles)
    return calls


@pytest.mark.parametrize("format", ["auto", "text", "csv"])
async def test_drive_read_sheet_lists_tabs_and_hands_off(monkeypatch, format):
    calls = _fake_sheet_read(monkeypatch)
    result = await drive.read("f1", format=format)
    assert calls == ["metadata", "export", "tab_titles"]
    assert result["format"] == "csv"
    assert result["tabs"] == ["Buyers", "Brands"]
    assert result["handoff"] == "sheets.tabs"
    assert result["content"] == "RANK,NAME\n1,Sprive\n"
    assert list(result)[-1] == "content"


async def test_drive_read_sheet_fails_open_when_tabs_unavailable(monkeypatch):
    _fake_sheet_read(monkeypatch, error=GoogleAuthorizationError("Sheets API has not been used"))
    result = await drive.read("f1")
    assert result["tabs"] is None
    assert result["handoff"] == "sheets.tabs"
    assert result["content"] == "RANK,NAME\n1,Sprive\n"


async def test_drive_read_doc_has_no_tab_hint(monkeypatch):
    calls = _fake_sheet_read(monkeypatch, mime="application/vnd.google-apps.document")
    result = await drive.read("f1")
    assert "tabs" not in result and "handoff" not in result
    assert "tab_titles" not in calls
