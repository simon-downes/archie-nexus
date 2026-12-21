"""Slack file projection and download tests (no network: httpx.MockTransport)."""

import stat
import tempfile
from pathlib import Path

import httpx
import pytest
from archie_plugins.slack import client, files
from archie_plugins.slack.errors import (
    SlackAuthenticationError,
    SlackDownloadError,
    SlackNotFoundError,
    SlackPolicyError,
    SlackRateLimitError,
    SlackReauthorizationRequiredError,
    SlackResponseError,
    SlackValidationError,
)
from archie_plugins.slack.files import download_file, file_projection, parse_file_reference
from slack_fakes import ACCESS_TOKEN

FILE_ID = "F0123ABCDE"
DOWNLOAD_URL = f"https://files.slack.com/files-pri/T0123ABCD-{FILE_ID}/download/report.pdf"


@pytest.fixture
def temp_root(monkeypatch, tmp_path):
    """Point ``tempfile`` at a per-test directory so downloads can be inspected."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def _info(**overrides):
    raw = {
        "id": FILE_ID,
        "name": "report.pdf",
        "title": "Q3 report",
        "mimetype": "application/pdf",
        "filetype": "pdf",
        "size": 4,
        "mode": "hosted",
        "is_external": False,
        "url_private": f"https://files.slack.com/files-pri/T0123ABCD-{FILE_ID}/report.pdf",
        "url_private_download": DOWNLOAD_URL,
        "permalink": f"https://acme.slack.com/files/U012AB/{FILE_ID}/report.pdf",
    }
    raw.update(overrides)
    return {key: value for key, value in raw.items() if value is not None}


@pytest.fixture
def slack_http(monkeypatch):
    """Route every httpx client through one handler; returns the recorded requests.

    Set ``state["info"]`` to the files.info body and ``state["download"]`` to a
    ``httpx.Response`` (or a callable returning one) for the download.
    """
    state = {
        "requests": [],
        "info": {"ok": True, "file": _info()},
        "download": httpx.Response(
            200, content=b"%PDF", headers={"content-type": "application/pdf"}
        ),
        "client_kwargs": [],
    }

    def handler(request):
        state["requests"].append(request)
        if request.url.host == "slack.com":
            return httpx.Response(200, json=state["info"])
        download = state["download"]
        return download(request) if callable(download) else download

    real_client = httpx.AsyncClient

    def make_client(**kwargs):
        state["client_kwargs"].append(kwargs)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    return state


def _downloads(state):
    return [r for r in state["requests"] if r.url.host != "slack.com"]


# --- references ---


@pytest.mark.parametrize(
    "reference",
    [
        FILE_ID,
        f"  {FILE_ID}  ",
        f"https://acme.slack.com/files/U012AB/{FILE_ID}/report.pdf",
        f"https://acme.enterprise.slack.com/files/U012AB/{FILE_ID}/report.pdf?origin_team=T1",
        f"https://acme.slack.com/files/U012AB/{FILE_ID}",
        DOWNLOAD_URL,
        f"https://files.slack.com/files-pri/E0123ABCD-{FILE_ID}/report.pdf",
    ],
)
def test_parse_file_reference_accepts_ids_and_slack_links(reference):
    assert parse_file_reference(reference) == FILE_ID


@pytest.mark.parametrize(
    "reference",
    [
        "",
        "   ",
        None,
        42,
        "f0123abcde",
        "F012",
        "C0123ABCDE",
        f"http://acme.slack.com/files/U012AB/{FILE_ID}/report.pdf",
        f"https://evil.example/files/U012AB/{FILE_ID}/report.pdf",
        f"https://slack.com.evil.example/files/U012AB/{FILE_ID}/x",
        f"https://user:pw@acme.slack.com/files/U012AB/{FILE_ID}/x",
        f"https://acme.slack.com/archives/C1/p1712345678000001?file={FILE_ID}",
        f"https://files.slack.com/files/U012AB/{FILE_ID}/x",
        "https://acme.slack.com/files/U012AB/" + "F" * 3000,
    ],
)
def test_parse_file_reference_rejects_other_values(reference):
    with pytest.raises(SlackValidationError):
        parse_file_reference(reference)


async def test_invalid_reference_makes_no_request(slack_http):
    with pytest.raises(SlackValidationError):
        await download_file("https://evil.example/report.pdf")
    assert slack_http["requests"] == []


# --- projection ---


def test_file_projection_keeps_only_metadata():
    projected = file_projection(_info())
    assert projected == {
        "id": FILE_ID,
        "name": "report.pdf",
        "title": "Q3 report",
        "mimetype": "application/pdf",
        "filetype": "pdf",
        "size": 4,
        "mode": "hosted",
        "permalink": f"https://acme.slack.com/files/U012AB/{FILE_ID}/report.pdf",
    }
    assert "url_private" not in str(projected)


def test_file_projection_bounds_values():
    projected = file_projection(
        _info(name="n" * 600, size=True, permalink="http://acme.slack.com/files/x")
    )
    assert projected["name"] == "n" * 512
    assert projected["size"] is None
    assert projected["permalink"] is None
    long_link = "https://acme.slack.com/files/" + "x" * 2100
    assert file_projection(_info(permalink=long_link))["permalink"] is None


@pytest.mark.parametrize("raw", [None, "F1", {}, {"id": 5}, {"id": ""}, {"id": "F" * 300}])
def test_file_projection_drops_records_without_an_id(raw):
    assert file_projection(raw) is None


def test_file_projection_keeps_tombstones():
    assert file_projection({"id": FILE_ID, "mode": "tombstone"}) == {
        "id": FILE_ID,
        "name": None,
        "title": None,
        "mimetype": None,
        "filetype": None,
        "size": None,
        "mode": "tombstone",
        "permalink": None,
    }


# --- download ---


@pytest.mark.parametrize(
    "reference", [FILE_ID, f"https://acme.slack.com/files/U012AB/{FILE_ID}/x.pdf", DOWNLOAD_URL]
)
async def test_download_file_writes_private_temp_file(slack_http, temp_root, reference):
    result = await download_file(reference)
    info, fetched = slack_http["requests"]
    assert info.url.path == "/api/files.info"
    assert info.method == "GET"
    assert dict(info.url.params) == {"file": FILE_ID}
    assert str(fetched.url) == DOWNLOAD_URL
    assert fetched.headers["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    path = Path(result["path"])
    assert path.read_bytes() == b"%PDF"
    assert path.name == "report.pdf"
    assert path.parent.parent == temp_root
    assert path.parent.name.startswith("archie-slack-")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert result["size"] == 4
    assert result["file"] == file_projection(_info())


async def test_download_uses_url_private_when_no_download_url(slack_http, temp_root):
    slack_http["info"] = {"ok": True, "file": _info(url_private_download=None)}
    await download_file(FILE_ID)
    assert _downloads(slack_http)[0].url.path.endswith("/report.pdf")
    assert "/download/" not in _downloads(slack_http)[0].url.path


async def test_download_does_not_follow_redirects(slack_http, temp_root):
    slack_http["download"] = httpx.Response(302, headers={"location": "https://evil.example/x"})
    with pytest.raises(SlackDownloadError, match="redirected"):
        await download_file(FILE_ID)
    assert len(_downloads(slack_http)) == 1
    assert all(
        kwargs.get("follow_redirects") is False for kwargs in slack_http["client_kwargs"][1:]
    )
    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"mode": "tombstone"}, SlackNotFoundError),
        ({"mode": "external", "url_private": "https://docs.example/x"}, SlackDownloadError),
        ({"is_external": True}, SlackDownloadError),
        ({"mode": "hidden_by_limit"}, SlackDownloadError),
        ({"url_private": None, "url_private_download": None}, SlackDownloadError),
        ({"url_private_download": "https://evil.example/x"}, SlackDownloadError),
        ({"url_private_download": "https://files.slack.com.evil.example/x"}, SlackDownloadError),
        ({"url_private_download": "http://files.slack.com/x"}, SlackDownloadError),
        ({"size": 50 * 1024 * 1024 + 1}, SlackDownloadError),
    ],
)
async def test_unavailable_files_make_no_download_request(slack_http, temp_root, overrides, error):
    slack_http["info"] = {"ok": True, "file": _info(**overrides)}
    with pytest.raises(error):
        await download_file(FILE_ID)
    assert _downloads(slack_http) == []
    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"ok": False, "error": "file_not_found"}, SlackNotFoundError),
        ({"ok": False, "error": "file_deleted"}, SlackNotFoundError),
        ({"ok": False, "error": "not_visible"}, SlackNotFoundError),
        (
            {"ok": False, "error": "missing_scope", "needed": "files:read"},
            SlackReauthorizationRequiredError,
        ),
        ({"ok": False, "error": "internal_error"}, SlackResponseError),
        ({"ok": True}, SlackResponseError),
        ({"ok": True, "file": {"id": "F9999999999"}}, SlackResponseError),
    ],
)
async def test_lookup_failures_are_typed(slack_http, temp_root, body, error):
    slack_http["info"] = body
    with pytest.raises(error) as raised:
        await download_file(FILE_ID)
    if error is SlackReauthorizationRequiredError:
        assert raised.value.scopes == ("files:read",)
    assert _downloads(slack_http) == []


async def test_disabled_reads_make_no_request(slack_http, policy):
    policy({"slack": {"read": {"enabled": False}}})
    with pytest.raises(SlackPolicyError):
        await download_file(FILE_ID)
    assert slack_http["requests"] == []


async def test_streamed_oversize_leaves_nothing(slack_http, temp_root, monkeypatch):
    monkeypatch.setattr(files, "_MAX_DOWNLOAD_BYTES", 16)
    slack_http["info"] = {"ok": True, "file": _info(size=None)}
    slack_http["download"] = httpx.Response(200, content=b"x" * 64)
    with pytest.raises(SlackDownloadError, match="^Slack file exceeds 50 MiB$"):
        await download_file(FILE_ID)
    assert list(temp_root.iterdir()) == []


async def test_non_int_size_relies_on_streamed_cap(slack_http, temp_root, monkeypatch):
    monkeypatch.setattr(files, "_MAX_DOWNLOAD_BYTES", 16)
    slack_http["info"] = {"ok": True, "file": _info(size="999999999999")}
    slack_http["download"] = httpx.Response(200, content=b"x" * 8)
    result = await download_file(FILE_ID)
    assert result["size"] == 8
    assert result["file"]["size"] is None
    assert len(_downloads(slack_http)) == 1


@pytest.mark.parametrize("mimetype", ["image/png", None])
async def test_html_sign_in_page_is_refused(slack_http, temp_root, mimetype):
    slack_http["info"] = {"ok": True, "file": _info(mimetype=mimetype)}
    slack_http["download"] = httpx.Response(
        200, content=b"<html>sign in</html>", headers={"content-type": "text/html; charset=utf-8"}
    )
    with pytest.raises(SlackDownloadError, match="sign-in page"):
        await download_file(FILE_ID)
    assert list(temp_root.iterdir()) == []


async def test_html_file_downloads(slack_http, temp_root):
    slack_http["info"] = {"ok": True, "file": _info(name="page.html", mimetype="text/html")}
    slack_http["download"] = httpx.Response(
        200, content=b"<html></html>", headers={"content-type": "text/html"}
    )
    result = await download_file(FILE_ID)
    assert Path(result["path"]).read_bytes() == b"<html></html>"


async def test_empty_body_writes_empty_file(slack_http, temp_root):
    slack_http["info"] = {"ok": True, "file": _info(size=0)}
    slack_http["download"] = httpx.Response(200, content=b"")
    result = await download_file(FILE_ID)
    assert Path(result["path"]).read_bytes() == b""
    assert result["size"] == 0


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, SlackAuthenticationError),
        (403, SlackAuthenticationError),
        (404, SlackNotFoundError),
        (429, SlackRateLimitError),
        (500, client.SlackTransportError),
    ],
)
async def test_download_http_errors_are_typed(slack_http, temp_root, status, error):
    slack_http["download"] = httpx.Response(status, headers={"Retry-After": "7"})
    with pytest.raises(error) as raised:
        await download_file(FILE_ID)
    if error is SlackRateLimitError:
        assert raised.value.retry_after_seconds == 7
    assert list(temp_root.iterdir()) == []


async def test_download_network_error_is_transport_error(slack_http, temp_root):
    def fail(request):
        raise httpx.ConnectError("boom", request=request)

    slack_http["download"] = fail
    with pytest.raises(client.SlackTransportError):
        await download_file(FILE_ID)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("$(id) report.pdf", "id_report.pdf"),
        ("../../etc/passwd", "etc_passwd"),
        ("-rf.pdf", "rf.pdf"),
        ("報告書.pdf", f"{FILE_ID}.pdf"),
        (None, FILE_ID),
    ],
)
async def test_download_name_is_shell_safe(slack_http, temp_root, name, expected):
    slack_http["info"] = {"ok": True, "file": _info(name=name)}
    result = await download_file(FILE_ID)
    assert Path(result["path"]).name == expected


async def test_write_failure_leaves_nothing(slack_http, temp_root, monkeypatch):
    real_open = files.os.open

    def broken_open(path, *args, **kwargs):
        if str(path).endswith("report.pdf"):
            raise OSError("disk full")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(files.os, "open", broken_open)
    with pytest.raises(SlackDownloadError, match="could not be written"):
        await download_file(FILE_ID)
    assert list(temp_root.iterdir()) == []


# --- client.download host guard ---


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/x",
        "http://files.slack.com/x",
        "https://files.slack.com.evil.example/x",
        "https://evil.example@files.slack.com/x",
        "https://files.slack.com:8443/x",
        "https://files.slack.com/x y",
        None,
    ],
)
async def test_client_download_refuses_other_hosts(slack_http, url):
    with pytest.raises(SlackDownloadError):
        await client.download(url, max_bytes=1024, oversize_error=SlackDownloadError("big"))
    assert slack_http["requests"] == []


async def test_client_download_accepts_explicit_https_port(slack_http):
    body, content_type = await client.download(
        "https://files.slack.com:443/files-pri/T1-F0123ABCDE/x",
        max_bytes=1024,
        oversize_error=SlackDownloadError("big"),
    )
    assert body == b"%PDF"
    assert content_type == "application/pdf"
