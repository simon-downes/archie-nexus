"""Tests for web_fetch and web_search exec tools."""

import io
from unittest.mock import MagicMock, patch

import httpx
import pytest
from archie_agent.exec.tools import ContentTypeError, get_all_tools
from archie_agent.exec.tools.images import MAX_LONG_EDGE, ImageError, ToolImage
from archie_agent.exec.tools.web import (
    _classify_content_type,
    _extract_selective,
    _html_to_text,
    web_fetch,
    web_search,
)
from PIL import Image


def _png(size=(32, 16)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (255, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


class _MockHttp:
    """A fake server for ``web_fetch``: records each request; ``handler`` builds the response."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.handler = lambda request: httpx.Response(200)

    def reply(self, content: bytes, content_type: str | None) -> None:
        """Answer every request with 200, ``content`` and ``content_type`` (None: no header)."""
        headers = {} if content_type is None else {"content-type": content_type}
        self.handler = lambda request: httpx.Response(200, headers=headers, content=content)

    def fail(self, error: Exception) -> None:
        """Raise ``error`` from the transport, as a network failure would."""

        def handler(request):
            raise error

        self.handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


@pytest.fixture
def mock_http(monkeypatch):
    """Route ``web_fetch``'s real ``httpx.AsyncClient`` through ``httpx.MockTransport``.

    ``web_fetch`` builds its client inside the call, so the class is swapped for a subclass
    that adds the transport; redirects, status checks, headers and timeouts stay real.
    """
    server = _MockHttp()
    transport = httpx.MockTransport(server)

    class Client(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return server


# ---------------------------------------------------------------------------
# Registration tests
# ---------------------------------------------------------------------------


class TestRegistration:
    """Tests for tool registration and guidelines."""

    def test_web_fetch_registered(self):
        tools = get_all_tools()
        assert "web_fetch" in tools

    def test_web_search_registered(self):
        tools = get_all_tools()
        assert "web_search" in tools

    def test_web_tools_are_native(self):
        # Tool choice guidance lives in tools-strategy.md; no per-tool guideline needed.
        from archie_agent.exec.native import make_native_specs

        names = {spec.name for spec in make_native_specs()}
        assert {"web_fetch", "web_search"} <= names


# ---------------------------------------------------------------------------
# _is_binary_content_type tests
# ---------------------------------------------------------------------------


class TestClassifyContentType:
    """Tests for content type classification."""

    @pytest.mark.parametrize(
        "ct",
        [
            "text/html",
            "text/plain",
            "text/css",
            "text/html; charset=utf-8",
            "application/json",
            "application/json; charset=utf-8",
            "application/xml",
            "application/javascript",
            "application/x-javascript",
            "application/xhtml+xml",
            "application/rss+xml",
            "application/atom+xml",
            "application/ld+json",
            "application/problem+json",
            "application/vnd.api+json",
            "image/svg+xml",
            "application/x-yaml",
            "application/yaml",
            "application/toml",
            "application/x-ndjson",
            "application/x-sh",
            "application/sql",
            "APPLICATION/TOML",
        ],
    )
    def test_text_types(self, ct):
        assert _classify_content_type(ct) == "text"

    @pytest.mark.parametrize(
        "ct",
        [
            "image/png",
            "image/jpeg",
            "application/pdf",
            "application/zip",
            "audio/mpeg",
            "video/mp4",
        ],
    )
    def test_binary_types(self, ct):
        assert _classify_content_type(ct) == "binary"

    @pytest.mark.parametrize(
        "ct", ["", "application/octet-stream", "binary/octet-stream", "application/unknown"]
    )
    def test_generic_types(self, ct):
        assert _classify_content_type(ct) == "generic"


# ---------------------------------------------------------------------------
# _html_to_text tests
# ---------------------------------------------------------------------------


class TestHtmlToText:
    """Tests for HTML to text conversion."""

    def test_strips_script_tags(self):
        html = "<p>Hello</p><script>alert('x')</script><p>World</p>"
        result = _html_to_text(html)
        assert "Hello" in result
        assert "World" in result
        assert "alert" not in result

    def test_strips_style_tags(self):
        html = "<style>.x { color: red; }</style><p>Content</p>"
        result = _html_to_text(html)
        assert "Content" in result
        assert "color" not in result

    def test_strips_nav_header_footer(self):
        html = "<nav>Menu</nav><main><p>Body</p></main><footer>Foot</footer>"
        result = _html_to_text(html)
        assert "Body" in result
        assert "Menu" not in result
        assert "Foot" not in result

    def test_decodes_entities(self):
        html = "<p>a &amp; b &lt; c</p>"
        result = _html_to_text(html)
        assert "a & b < c" in result

    def test_collapses_blank_lines(self):
        html = "<p>Line 1</p><p></p><p>Line 2</p>"
        result = _html_to_text(html)
        lines = result.splitlines()
        assert "" not in lines

    def test_block_elements_to_newlines(self):
        html = "<div>A</div><div>B</div>"
        result = _html_to_text(html)
        assert "A" in result
        assert "B" in result
        # Should be on separate lines
        lines = result.splitlines()
        assert len(lines) >= 2


# ---------------------------------------------------------------------------
# _extract_selective tests
# ---------------------------------------------------------------------------


class TestExtractSelective:
    """Tests for selective extraction."""

    def test_extracts_around_match(self):
        lines = [f"line {i}" for i in range(30)]
        lines[15] = "the target keyword here"
        text = "\n".join(lines)
        result = _extract_selective(text, "target")
        assert "target keyword" in result
        # Should include context lines
        assert "line 5" in result or "line 6" in result
        assert "line 25" in result or "line 24" in result

    def test_no_match_returns_truncated(self):
        text = "a" * 10000
        result = _extract_selective(text, "nonexistent")
        assert len(result) == 8000

    def test_empty_terms_returns_truncated(self):
        text = "content " * 2000
        result = _extract_selective(text, "")
        assert len(result) <= 8000

    def test_section_markers_between_gaps(self):
        lines = [f"line {i}" for i in range(100)]
        lines[10] = "first match"
        lines[90] = "second match"
        text = "\n".join(lines)
        result = _extract_selective(text, "match")
        assert "..." in result

    def test_case_insensitive(self):
        text = "Line with TARGET here\nother line"
        result = _extract_selective(text, "target")
        assert "TARGET" in result


# ---------------------------------------------------------------------------
# web_fetch tests
# ---------------------------------------------------------------------------


class TestWebFetch:
    """Tests for web_fetch: the real httpx client over httpx.MockTransport."""

    @pytest.mark.asyncio
    async def test_successful_fetch_html(self, mock_http):
        """Fetches HTML and returns cleaned text."""
        mock_http.reply(b"<html><body><p>Hello World</p></body></html>", "text/html; charset=utf-8")
        result = await web_fetch("https://example.com")
        assert result == "URL: https://example.com\nType: text/html · 11 chars\n\nHello World"

    @pytest.mark.asyncio
    async def test_successful_fetch_json(self, mock_http):
        """Fetches JSON and returns raw text (no HTML cleaning)."""
        mock_http.reply(b'{"key": "value"}', "application/json")
        result = await web_fetch("https://api.example.com/data", mode="full")
        assert result == (
            'URL: https://api.example.com/data\nType: application/json · 16 chars\n\n{"key": "value"}'
        )

    @pytest.mark.asyncio
    async def test_sends_user_agent_and_30s_timeout(self, mock_http):
        mock_http.reply(b"ok", "text/plain")
        await web_fetch("https://example.com/page")
        (request,) = mock_http.requests
        assert request.method == "GET"
        assert str(request.url) == "https://example.com/page"
        assert request.headers["user-agent"] == "Mozilla/5.0 (compatible; Archie/1.0)"
        assert request.extensions["timeout"] == {
            "connect": 30.0,
            "read": 30.0,
            "write": 30.0,
            "pool": 30.0,
        }

    @pytest.mark.asyncio
    async def test_mode_truncated(self, mock_http):
        """Truncated mode returns exactly the first 8000 chars, and the header says 8000."""
        mock_http.reply(b"x" * 20000, "text/plain")
        result = await web_fetch("https://example.com", mode="truncated")
        assert result == "URL: https://example.com\nType: text/plain · 8000 chars\n\n" + "x" * 8000

    @pytest.mark.asyncio
    async def test_mode_full(self, mock_http):
        """Full mode returns all content."""
        mock_http.reply(b"x" * 20000, "text/plain")
        result = await web_fetch("https://example.com", mode="full")
        assert (
            result == "URL: https://example.com\nType: text/plain · 20000 chars\n\n" + "x" * 20000
        )

    @pytest.mark.asyncio
    async def test_mode_selective_with_terms(self, mock_http):
        """Selective mode with terms extracts 10 lines either side of the match."""
        lines = [f"line {i}" for i in range(50)]
        lines[25] = "important keyword here"
        mock_http.reply("\n".join(lines).encode(), "text/plain")
        result = await web_fetch("https://example.com", search_terms="keyword")
        body = (
            "\n".join(f"line {i}" for i in range(15, 25))
            + "\nimportant keyword here\n"
            + "\n".join(f"line {i}" for i in range(26, 36))
        )
        assert len(body) == 182
        assert result == "URL: https://example.com\nType: text/plain · 182 chars\n\n" + body

    @pytest.mark.asyncio
    async def test_mode_selective_no_terms_falls_back(self, mock_http):
        """Selective mode without terms returns exactly the first 8000 chars."""
        mock_http.reply(b"y" * 20000, "text/plain")
        result = await web_fetch("https://example.com")
        assert result == "URL: https://example.com\nType: text/plain · 8000 chars\n\n" + "y" * 8000

    @pytest.mark.asyncio
    async def test_follows_redirects(self, mock_http):
        def handler(request):
            if request.url.path == "/old":
                return httpx.Response(302, headers={"location": "https://example.com/new"})
            return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"moved")

        mock_http.handler = handler
        result = await web_fetch("https://example.com/old")
        assert result == "URL: https://example.com/old\nType: text/plain · 5 chars\n\nmoved"
        assert [r.url.path for r in mock_http.requests] == ["/old", "/new"]

    @pytest.mark.asyncio
    async def test_empty_url_raises(self):
        with pytest.raises(ConnectionError, match="empty"):
            await web_fetch("")

    @pytest.mark.asyncio
    async def test_non_http_url_raises(self):
        with pytest.raises(ConnectionError, match="Unsupported URL scheme"):
            await web_fetch("ftp://example.com/file")

    @pytest.mark.asyncio
    async def test_binary_content_type_raises(self, mock_http):
        """Binary content that is not a supported image raises ContentTypeError."""
        mock_http.reply(b"%PDF-1.7\n\x00\x01binary", "application/pdf")
        with pytest.raises(ContentTypeError, match="Non-text"):
            await web_fetch("https://example.com/doc.pdf")

    @pytest.mark.asyncio
    async def test_image_content_type_with_non_image_body_raises(self, mock_http):
        mock_http.reply(b"not really a png", "image/png")
        with pytest.raises(ContentTypeError, match="Non-text"):
            await web_fetch("https://example.com/image.png")

    @pytest.mark.asyncio
    async def test_svg_returned_as_text(self, mock_http):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"/></svg>'
        mock_http.reply(svg, "image/svg+xml")
        result = await web_fetch("https://example.com/logo.svg", mode="full")
        # XML is kept, not stripped like HTML
        assert result == (
            "URL: https://example.com/logo.svg\nType: image/svg+xml · 61 chars\n\n" + svg.decode()
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ct", ["application/octet-stream", None])
    async def test_generic_type_text_body_returned_as_text(self, mock_http, ct):
        mock_http.reply(b"[tool.ruff]\nline-length = 100\n", ct)
        result = await web_fetch("https://example.com/pyproject.toml", mode="full")
        shown = "application/octet-stream" if ct else "unknown"
        assert result == (
            f"URL: https://example.com/pyproject.toml\nType: {shown} · 30 chars\n\n"
            "[tool.ruff]\nline-length = 100\n"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ct", ["application/octet-stream", None])
    async def test_generic_type_binary_body_raises(self, mock_http, ct):
        mock_http.reply(b"PK\x03\x04\x00\x00binary zip", ct)
        with pytest.raises(ContentTypeError, match="Non-text"):
            await web_fetch("https://example.com/archive.zip")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ct", ["image/png", "application/octet-stream", None])
    async def test_image_returns_tool_image(self, mock_http, ct):
        """Image bytes come back as a ToolImage, whatever binary type the server sends."""
        data = _png()
        url = "https://example.com/a.png"
        mock_http.reply(data, ct)
        result = await web_fetch(url, mode="full", search_terms="ignored")
        assert isinstance(result, ToolImage)
        assert result.image.data == data
        assert result.image.format == "png"
        assert result.image.source == url
        assert result.caption.startswith(f"Image: {url} (PNG, 32x16")

    @pytest.mark.asyncio
    async def test_large_image_is_downscaled(self, mock_http):
        mock_http.reply(_png(size=(4000, 2000)), "image/png")
        result = await web_fetch("https://example.com/big.png")
        assert isinstance(result, ToolImage)
        assert max(result.image.width, result.image.height) <= MAX_LONG_EDGE
        assert "resized from 4000x2000" in result.caption

    @pytest.mark.asyncio
    async def test_corrupt_image_raises(self, mock_http):
        mock_http.reply(b"\x89PNG\r\n\x1a\n" + b"\x00garbage" * 10, "image/png")
        with pytest.raises(ImageError):
            await web_fetch("https://example.com/bad.png")

    @pytest.mark.asyncio
    async def test_image_inside_exec_returns_caption_text(self, mock_http):
        from archie_agent.exec.runner import _wrap_for_audit

        calls = []
        mock_http.reply(_png(), "image/png")
        result = await _wrap_for_audit(web_fetch, "web_fetch", calls)("https://example.com/a.png")
        assert isinstance(result, str)
        assert "Image: https://example.com/a.png" in result
        assert "native `web_fetch`" in result

    @pytest.mark.asyncio
    async def test_timeout_raises(self, mock_http):
        """Timeout raises TimeoutError."""
        mock_http.fail(httpx.ReadTimeout("timed out"))
        with pytest.raises(TimeoutError, match="^Request timed out after 30s: timed out$"):
            await web_fetch("https://example.com")

    @pytest.mark.asyncio
    async def test_connect_error_raises(self, mock_http):
        """Connection errors raise ConnectionError."""
        mock_http.fail(httpx.ConnectError("DNS failed"))
        with pytest.raises(ConnectionError, match="^Connection failed: DNS failed$"):
            await web_fetch("https://unreachable.example.com")

    @pytest.mark.asyncio
    async def test_http_status_error_raises(self, mock_http):
        """Non-2xx status raises ConnectionError."""
        mock_http.handler = lambda request: httpx.Response(404, content=b"gone")
        with pytest.raises(ConnectionError, match="^HTTP 404: Client error '404 Not Found'"):
            await web_fetch("https://example.com/missing")

    @pytest.mark.asyncio
    async def test_other_http_error_raises_connection_error(self, mock_http):
        """Any other httpx error (here a dropped read) maps to ConnectionError."""
        mock_http.fail(httpx.ReadError("connection reset"))
        with pytest.raises(ConnectionError, match="^HTTP error: connection reset$") as info:
            await web_fetch("https://example.com")
        assert isinstance(info.value.__cause__, httpx.ReadError)


# ---------------------------------------------------------------------------
# web_search tests
# ---------------------------------------------------------------------------


class TestWebSearch:
    """Tests for web_search (mocked DDGS)."""

    @pytest.mark.asyncio
    async def test_successful_search(self):
        """Returns formatted results from DDGS."""
        mock_results = [
            {"title": "Result 1", "href": "https://a.com", "body": "First result"},
            {"title": "Result 2", "href": "https://b.com", "body": "Second result"},
        ]
        mock_ddgs = MagicMock()
        mock_ddgs.return_value.text.return_value = mock_results

        with patch("ddgs.DDGS", mock_ddgs):
            results = await web_search("test query")

        assert "1. Result 1" in results
        assert "https://a.com" in results
        assert "First result" in results
        assert "2. Result 2" in results
        assert "https://b.com" in results
        assert "Second result" in results

    @pytest.mark.asyncio
    async def test_empty_query_returns_empty(self):
        result = await web_search("")
        assert result == "No results found."

    @pytest.mark.asyncio
    async def test_whitespace_query_returns_empty(self):
        result = await web_search("   ")
        assert result == "No results found."

    @pytest.mark.asyncio
    async def test_strips_query_whitespace(self):
        """Query is stripped before searching."""
        mock_ddgs = MagicMock()
        mock_ddgs.return_value.text.return_value = []

        with patch("ddgs.DDGS", mock_ddgs):
            await web_search("  hello  ")

        mock_ddgs.return_value.text.assert_called_once_with(
            "hello", safesearch="off", backend="auto", max_results=8
        )

    @pytest.mark.asyncio
    async def test_exception_returns_empty(self):
        """Any exception from DDGS returns no results message."""
        mock_ddgs = MagicMock()
        mock_ddgs.return_value.text.side_effect = RuntimeError("API down")

        with patch("ddgs.DDGS", mock_ddgs):
            result = await web_search("test")
        assert result == "No results found."

    @pytest.mark.asyncio
    async def test_none_results_returns_empty(self):
        """DDGS returning None yields no results message."""
        mock_ddgs = MagicMock()
        mock_ddgs.return_value.text.return_value = None

        with patch("ddgs.DDGS", mock_ddgs):
            result = await web_search("test")
        assert result == "No results found."
