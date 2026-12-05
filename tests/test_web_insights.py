"""Tests for the /insights pages."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from archie_orchestrator import insights
from archie_orchestrator.app import app
from archie_orchestrator.metrics import MetricsIndex, connect
from archie_orchestrator.web import VIEWER_CSP
from archie_shared.schemas import NexusConfig
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import kiro_context_session, migrated_store, record

PAGES = [
    "/insights",
    "/insights/sessions",
    "/insights/models",
    "/insights/tools",
    "/insights/subagents",
    "/insights/errors",
]
TEMPLATES = Path(insights.__file__).parent / "templates" / "insights"
SID = "proj-01k0000000"
GHOST = "ghost-01k0000002"  # a failed start: a record with no log


@pytest.fixture(autouse=True)
def _app_state():
    app.state.config = NexusConfig()
    app.state.start_time = datetime.now(UTC)
    yield


@pytest.fixture
def home(session_logs, tmp_path):
    w = session_logs
    w.write(
        SID,
        [
            w.session_started(sent_at="2026-07-01T09:00:00+00:00"),
            w.user("Fix <b>the</b> parser", turn=1),
            w.llm(
                event_id="r1", model_key="m1", cost_usd=1.25, sent_at="2026-07-01T10:00:00+00:00"
            ),
            w.tool_call("shell", {"command": "ls"}, tool_use_id="tu1", request_id="r1"),
            w.tool_result("[exit: 2]\nls: nope", tool_use_id="tu1", is_error=True, duration_ms=30),
            w.turn_complete(turn=1),
            w.user("again", turn=2),
            w.llm(
                event_id="r2",
                turn=2,
                model_key="m2",
                cost_usd=0.5,
                status="error",
                error="Throttled",
                sent_at="2026-07-02T10:00:00+00:00",
            ),
            w.turn_error("provider down", turn=2),
        ],
    )
    w.write("other-01k0000001", [w.llm(model_key="m1", cost_usd=0.1)])
    store = migrated_store(tmp_path)  # imports both logs
    store.update(SID, name="Fix <b>the</b> parser", name_source="user")
    store.update("other-01k0000001", name="unfixed-name")
    store.save(record(GHOST, status="failed", error="no image", ended_at="2026-07-01T00:00:00Z"))
    return tmp_path


async def _get(path: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [*PAGES, f"/insights/sessions/{SID}"])
async def test_pages_render_with_csp_and_nav(home, path):
    resp = await _get(f"{path}?since=all")
    assert resp.status_code == 200, resp.text[:500]
    assert resp.headers["content-security-policy"] == VIEWER_CSP
    for other in PAGES:
        assert f'href="{other}' in resp.text
    assert 'href="/ui/' not in resp.text
    # The design system shell: Insights current, one current view, no viewer styles.
    assert '<a href="/insights" aria-current="page">Insights</a>' in resp.text
    nav = re.search(r'<nav class="subnav" aria-label="Insights views">.*?</nav>', resp.text, re.S)
    current = re.findall(r'<a href="([^"?]*)[^"]*" aria-current="page"', nav.group(0))
    assert current == [path if path in PAGES else "/insights/sessions"]
    for asset in ("/static/ui/ui.css", "/static/insights/insights.css", "chart.umd.min.js"):
        assert asset in resp.text
    assert "/static/insights/insights.js" in resp.text
    assert "viewer.css" not in resp.text
    assert 'class="chrome' not in resp.text and 'class="dim' not in resp.text


@pytest.mark.asyncio
async def test_page_syncs_index_first(session_logs, tmp_path):
    w = session_logs
    w.write(SID, [w.llm(model_key="m1", cost_usd=1.85)])
    assert not (tmp_path / "archie.db").exists()
    resp = await _get("/insights?since=all")
    assert "$1.85" in resp.text
    assert (tmp_path / "archie.db").exists()
    assert not (tmp_path / "metrics.db").exists()


@pytest.mark.asyncio
async def test_filters_round_trip(home):
    resp = await _get("/insights?since=all&workspace=proj&model=m1&scope=root&until=2026-08-01")
    html = resp.text
    assert re.search(r'<option value="all" selected>', html)
    assert re.search(r'<option value="proj" selected>proj</option>', html)
    assert re.search(r'<option value="m1" selected>m1</option>', html)
    assert re.search(r'<option value="root" selected>', html)
    assert 'name="until" value="2026-08-01"' in html
    assert "$1.25" in html  # only m1 in proj


@pytest.mark.asyncio
async def test_from_date_overrides_since(home):
    resp = await _get("/insights?since=all&from=2026-07-02")
    assert "$0.50" in resp.text
    assert 'name="from" value="2026-07-02"' in resp.text


@pytest.mark.asyncio
async def test_invalid_filter_shows_notice_and_is_ignored(home):
    resp = await _get("/insights?since=2026-13-01&scope=nope")
    assert resp.status_code == 200
    assert "Ignored invalid since: 2026-13-01." in resp.text
    assert "Ignored invalid scope: nope." in resp.text


@pytest.mark.asyncio
async def test_invalid_sort_shows_notice(home):
    resp = await _get("/insights/sessions?since=all&sort=bogus")
    assert resp.status_code == 200
    assert "Ignored invalid sort: bogus." in resp.text


@pytest.mark.asyncio
async def test_sessions_rows_link_to_detail_and_transcript(home):
    resp = await _get("/insights/sessions?since=all")
    row = re.search(rf'<tr data-session-id="{SID}">.*?</tr>', resp.text, re.S).group(0)
    assert f'href="/insights/sessions/{SID}"' in row
    assert f'href="/sessions/{SID}"' in row
    assert "Fix &lt;b&gt;the&lt;/b&gt; parser" in row  # the fixed name, escaped


@pytest.mark.asyncio
async def test_sessions_page_names_only_fixed_and_lists_only_indexed(home):
    resp = await _get("/insights/sessions?since=all")
    assert '<th scope="col">Name</th>' in resp.text and "Title</th>" not in resp.text
    other = re.search(r'<tr data-session-id="other-01k0000001">.*?</tr>', resp.text, re.S).group(0)
    assert '<td class="title"></td>' in other
    assert "unfixed-name" not in resp.text
    assert GHOST not in resp.text
    assert "2 sessions" in resp.text
    assert '<option value="ghost"' not in resp.text


@pytest.mark.asyncio
async def test_session_page_shows_fixed_name(home):
    resp = await _get(f"/insights/sessions/{SID}")
    assert '<p class="title">Fix &lt;b&gt;the&lt;/b&gt; parser</p>' in resp.text
    other = await _get("/insights/sessions/other-01k0000001")
    assert other.status_code == 200
    assert '<p class="title">' not in other.text


@pytest.mark.asyncio
async def test_session_page_for_record_without_log_is_404(home):
    resp = await _get(f"/insights/sessions/{GHOST}")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_sessions_sort_links_keep_filters(home):
    resp = await _get("/insights/sessions?since=all&workspace=proj")
    assert 'href="/insights/sessions?since=all&amp;workspace=proj&amp;sort=cost"' in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize("sid", [".hidden", "nope-01k0000000", "bad%20id"])
async def test_unknown_or_malformed_session_is_404(home, sid):
    resp = await _get(f"/insights/sessions/{sid}")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_tools_and_errors_content(home):
    tools = await _get("/insights/tools?since=all")
    assert "[exit: 2] ls: nope" in tools.text
    errors = await _get("/insights/errors?since=all")
    assert "provider down" in errors.text
    assert "Throttled" in errors.text


@pytest.mark.asyncio
async def test_page_while_index_locked_shows_updating(home):
    index = MetricsIndex(home / "archie.db", home / "sessions")
    with index._locked(wait=True):
        resp = await _get("/insights?since=all")
    assert resp.status_code == 200
    assert "Index is updating; figures may be incomplete." in resp.text
    assert "No data yet." in resp.text


# ---------------------------------------------------------------------------
# Charts (R23)
# ---------------------------------------------------------------------------


def _chart(html: str, chart_id: str):
    match = re.search(
        rf'<script type="application/json" id="chart-{chart_id}">(.*?)</script>', html, re.S
    )
    assert match, f"no chart-{chart_id}"
    return json.loads(match.group(1))


@pytest.mark.asyncio
async def test_chart_overview_daily_cost_matches_query(home):
    resp = await _get("/insights?since=all")
    payload = _chart(resp.text, "daily-cost")
    conn = connect(home / "archie.db")
    try:
        expected = insights.overview(conn, insights.parse_filters(since="all"))["daily_cost"]
    finally:
        conn.close()
    assert payload == expected
    assert 'data-chart="daily-cost"' in resp.text


@pytest.mark.asyncio
async def test_chart_session_detail(home):
    resp = await _get(f"/insights/sessions/{SID}")
    assert _chart(resp.text, "turn-cost") == {"labels": [1, 2], "values": [1.25, 0.5]}
    assert _chart(resp.text, "context")["values"] == [100, 100]


@pytest.mark.asyncio
async def test_chart_errors_and_models(home):
    errors = await _get("/insights/errors?since=all")
    daily = _chart(errors.text, "daily-errors")
    assert daily["days"] == ["2026-07-01", "2026-07-02"]
    assert daily["request_errors"] == [0, 1]
    models = await _get("/insights/models?since=all")
    assert _chart(models.text, "model-cost")["labels"][0] == "m1"


@pytest.mark.asyncio
async def test_chart_json_cannot_break_out_of_script(session_logs, tmp_path):
    w = session_logs
    w.write("x-01k0000000", [w.llm(model_key="</script><b>x", cost_usd=1.0)])
    resp = await _get("/insights?since=all")
    payload = _chart(resp.text, "daily-cost")
    assert payload["series"][0]["model"] == "</script><b>x"
    assert "</script><b>" not in resp.text


def test_templates_have_no_inline_script_or_style():
    for path in TEMPLATES.glob("*.html"):
        text = path.read_text()
        assert "style=" not in text, path.name
        for tag in re.findall(r"<script[^>]*>", text):
            assert 'type="application/json"' in tag or "src=" in tag, (path.name, tag)


@pytest.mark.asyncio
async def test_sync_failure_shows_notice_and_renders(home, monkeypatch):
    MetricsIndex(home / "archie.db", home / "sessions").sync()

    def boom(self, *args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(MetricsIndex, "sync", boom)
    resp = await _get("/insights?since=all")
    assert resp.status_code == 200
    assert "Index sync failed: disk on fire" in resp.text
    assert "$1.85" in resp.text


@pytest.mark.asyncio
async def test_unindexed_session_while_updating_is_200_with_notice(home):
    index = MetricsIndex(home / "archie.db", home / "sessions")
    with index._locked(wait=True):
        resp = await _get(f"/insights/sessions/{SID}")
    assert resp.status_code == 200
    assert "Index is updating" in resp.text


@pytest.mark.asyncio
async def test_session_page_shows_kiro_context_pct(session_logs, tmp_path):
    """Kiro turns show the turn's max %; the chart plots each turn's last % (089 D11)."""
    w = session_logs
    w.write("kiro-01k0000003", kiro_context_session(w))
    migrated_store(tmp_path)
    resp = await _get("/insights/sessions/kiro-01k0000003")
    assert resp.status_code == 200
    html = resp.text
    assert '<td class="num">4.0%</td>' in html
    assert "Context % per main-agent turn" in html
    payload = json.loads(re.search(r'id="chart-context">(.*?)</script>', html).group(1))
    assert payload["values"] == [None, 3.0]
    assert payload["label"] == "Context %"


@pytest.mark.asyncio
async def test_session_page_native_context_unchanged(home):
    html = (await _get(f"/insights/sessions/{SID}")).text
    assert "Context tokens per main-agent request" in html
    payload = json.loads(re.search(r'id="chart-context">(.*?)</script>', html).group(1))
    assert payload["label"] == "Context tokens"
    assert payload["values"] == [100, 100]


# --- design system ---------------------------------------------------------

INSIGHTS_STATIC = Path(__file__).parents[1] / "orchestrator/src/archie_orchestrator/static/insights"


@pytest.mark.asyncio
async def test_filters_use_the_shared_filter_bar(home):
    overview = (await _get("/insights?since=45d")).text
    sessions = (await _get("/insights/sessions?sort=cost")).text

    assert (
        '<form class="filter-bar compact" method="get" action="" aria-label="Insights filters">'
        in overview
    )
    assert '<label for="field-since">Since</label>' in overview
    assert '<label for="field-from">Or from</label>' in overview
    assert '<option value="45d" selected>45d</option>' in overview
    assert '<input type="hidden" name="sort" value="cost">' in sessions


@pytest.mark.asyncio
async def test_overview_shows_stats_and_shared_tables(home):
    html = (await _get("/insights?since=all")).text

    assert '<dl class="stats">' in html
    assert "<dt>Cost</dt>" in html
    assert 'class="data-table insights"' in html


@pytest.mark.asyncio
async def test_session_page_header_and_status_badges(home):
    html = (await _get(f"/insights/sessions/{SID}?since=all")).text

    assert '<nav class="crumbs" aria-label="Breadcrumb">' in html
    assert f'<h1 class="mono session-id">{SID}</h1>' in html
    assert f'<a class="nc-button secondary outline" href="/sessions/{SID}">Transcript</a>' in html
    assert '<span class="muted">Workspace</span>' in html
    assert '<span class="muted">Started</span>' in html
    turns = re.search(r"<h2>Turns</h2>.*?</table>", html, re.S).group(0)
    first = re.search(r'<tr><td class="num">1</td><td>(.*?)</td>', turns).group(1)
    assert first == '<span class="badge tone-ok">Completed</span>'
    assert html.count("<h1") == 1


@pytest.mark.asyncio
async def test_missing_session_keeps_the_sub_nav_and_one_heading(home):
    resp = await _get("/insights/sessions/nope-01k0000009")

    assert resp.status_code == 404
    assert "<h1>Session not found</h1>" in resp.text
    assert "nope-01k0000009" in resp.text
    assert resp.text.count("<h1") == 1
    assert '<nav class="subnav" aria-label="Insights views">' in resp.text
    assert "filter-bar" not in resp.text
    assert "No data yet" not in resp.text


def test_status_macro_maps_known_statuses_to_tones():
    from archie_orchestrator.web import templates

    render = templates.env.from_string(
        '{% import "insights/_macros.html" as m %}{{ m.status(value) }}'
    ).render
    assert render(value="completed") == '<span class="badge tone-ok">Completed</span>'
    assert render(value="error") == '<span class="badge tone-err">Error</span>'
    assert render(value="interrupted") == '<span class="badge tone-warn">Interrupted</span>'
    assert render(value="running") == '<span class="badge tone-neutral">running</span>'


def test_insights_assets_use_tokens_not_mono_capitals_or_hex_colours():
    css = re.sub(r"/\*.*?\*/", "", (INSIGHTS_STATIC / "insights.css").read_text(), flags=re.S)
    js = (INSIGHTS_STATIC / "insights.js").read_text()

    assert css.strip().startswith("@layer archie.pages {")
    assert "font-family" not in css and "--ui-mono" not in css
    assert "text-transform" not in css
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b", js)
    assert 'token("--ui-chart-" + n)' in js


def test_chart_tokens_are_light_dark_pairs_shown_on_design():
    css = (
        Path(__file__).parents[1] / "orchestrator/src/archie_orchestrator/static/ui/ui.css"
    ).read_text()
    design = (
        Path(__file__).parents[1] / "orchestrator/src/archie_orchestrator/templates/ui/design.html"
    ).read_text()

    for n in range(1, 7):
        assert re.search(rf"--ui-chart-{n}: light-dark\(", css)
        assert f'"chart-{n}"' in design
