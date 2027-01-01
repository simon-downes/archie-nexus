"""The session log pages on the design system: shell, TUI-style tool rows, header, list.

The transcript's behaviour (turns, tools, overlays, live updates) is tested in
test_web_session_detail.py, test_web_session_live.py and test_web_session_list.py; these
tests cover what #84 changed about how it looks.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from archie_orchestrator.app import app
from archie_orchestrator.web import VIEWER_CSP, render_change, tokens_unknown
from archie_shared.schemas import NexusConfig
from archie_shared.session.accounting import UsageTotals
from archie_shared.tool_rows import tool_row
from archie_shared.transcript import Change, ToolNode
from httpx import ASGITransport, AsyncClient

from tests.session_fakes import serve

SID = "proj-01kx77jkz8"
LOGS_CSS = Path(__file__).parents[1] / "orchestrator/src/archie_orchestrator/static/logs/logs.css"


@pytest.fixture(autouse=True)
def _app_state():
    app.state.config = NexusConfig()
    app.state.start_time = datetime.now(UTC)
    app.state.session_index = None


async def _get(path: str, *, running=()):
    with serve(app, dict.fromkeys(running, 32771)):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            return await c.get(path)


def _row(html: str, tool_use_id: str) -> str:
    return re.search(
        rf'<button type="button" class="tool-row[^"]*" data-dialog="tool-{tool_use_id}-dialog">'
        r".*?</button>",
        html,
        re.S,
    ).group(0)


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", fragment)).strip()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/sessions", f"/sessions/{SID}", "/sessions/none-01kx77jkz8"])
async def test_log_pages_use_the_shell(session_logs, path):
    session_logs.write(SID, [session_logs.user("hi")])

    resp = await _get(path)

    assert resp.headers["content-security-policy"] == VIEWER_CSP
    assert '<a href="/sessions" aria-current="page">Logs</a>' in resp.text
    assert 'href="/static/ui/ui.css"' in resp.text
    assert 'href="/static/logs/logs.css"' in resp.text
    assert "viewer.css" not in resp.text
    assert 'class="chrome' not in resp.text and 'class="dim' not in resp.text


@pytest.mark.asyncio
async def test_tool_rows_are_the_tui_rows(session_logs):
    w = session_logs
    w.write(
        SID,
        [
            w.user("go"),
            w.tool_call("read", {"path": "/workspace/app/main.py"}, tool_use_id="r1"),
            w.tool_result("File: main.py (12 lines)\n1| x", tool_use_id="r1", duration_ms=4),
            w.tool_call("shell", {"command": "ls /nope"}, tool_use_id="s1"),
            w.tool_result(
                "[exit: 2]\nls: cannot access", tool_use_id="s1", is_error=True, duration_ms=1500
            ),
            w.tool_call(
                "edit", {"path": "/workspace/app/a.py", "old": "a\nb", "new": "c"}, tool_use_id="e1"
            ),
            w.tool_result("@@ -1,2 +1 @@\n-a\n-b\n+c", tool_use_id="e1", duration_ms=9),
            w.tool_call("glob", {"pattern": "*.py"}, tool_use_id="g1"),
        ],
    )

    html = (await _get(f"/sessions/{SID}")).text

    for tool_use_id in ("r1", "s1", "e1"):
        row = _row(html, tool_use_id)
        assert "tool-preview" not in row
        assert '<span class="row-connector" aria-hidden="true">╰</span>' in row
    read = _row(html, "r1")
    assert 'class="tool-row is-ok"' in read
    assert '<span class="row-label">Read</span>' in read
    assert '<span class="row-target">app/main.py</span>' in read
    assert '<span class="row-muted">4ms</span>' in read
    shell = _row(html, "s1")
    assert 'class="tool-row is-error"' in shell
    assert '<span class="row-error">' in shell
    assert "Failed: " in shell
    edit = _row(html, "e1")
    assert '<span class="row-added">+1</span>' in edit
    assert '<span class="row-removed">−2</span>' in edit
    running = _row(html, "g1")
    assert 'class="tool-row is-running"' in running
    assert '<span class="visually-hidden">Running: </span>' in running


def test_a_rendered_row_carries_every_part_of_the_model():
    from archie_orchestrator.web import templates

    tool = ToolNode(
        id="tool-x",
        tool_use_id="x",
        name="shell",
        input={"command": "pytest -q", "cwd": "/workspace/app"},
        result="[exit: 1]\n3 failed",
        status="error",
        duration_ms=2300,
    )
    parts = tool_row(tool)
    html = str(templates.env.get_template("viewer/_nodes.html").module.tool_head(tool))
    row = re.search(r'<button type="button" class="tool-row.*?</button>', html, re.S).group(0)

    text = _text(row)
    assert parts.label in text and parts.duration in text and parts.error in text
    for metric in parts.metrics:
        assert "".join(span.text for span in metric) in text
    assert f'<span class="row-target">{parts.target}</span>' in row
    assert parts.suffix == " · in app"
    assert f'<span class="row-suffix">{parts.suffix}</span>' in row


def _line_two(tool: ToolNode) -> str:
    html = _render("tool_head", tool)
    return re.search(
        r'<span class="row-outcome">(.*?)</span></span>\s*</button>', html, re.S
    ).group(1)


def test_a_running_row_carries_its_start_for_the_live_ticker():
    tool = ToolNode(
        id="tool-x", tool_use_id="x", name="shell", input={"command": "make"}, started_at=1.5
    )

    assert _line_two(tool) == (
        '<span class="row-elapsed" hidden data-started-at="1500" data-live-after="2000" data-slow="10000">'
        '<span class="row-muted row-elapsed-time"></span></span>'
    )


def test_the_live_time_holds_its_separator_so_a_hidden_one_leaves_none():
    from archie_shared.transcript import SubagentNode

    child = SubagentNode(id="s0", scope="x", index=0, agent="w")
    task = ToolNode(
        id="tool-x",
        tool_use_id="x",
        name="subagent",
        input={"tasks": [{"agent": "w", "prompt": "p"}]},
        children=[child],
        started_at=1.0,
    )

    assert _line_two(task) == (
        '<span class="row-muted">0 of 1 done</span>'
        '<span class="row-elapsed" hidden data-started-at="1000" data-live-after="2000" data-slow="10000">'
        '<span class="row-sep"> · </span><span class="row-muted row-elapsed-time"></span></span>'
    )


def test_no_live_time_for_a_finished_call_a_waiting_question_or_an_old_log():
    done = ToolNode(
        id="tool-x",
        tool_use_id="x",
        name="shell",
        input={"command": "true"},
        result="[exit: 0]",
        status="ok",
        duration_ms=3,
        started_at=1.0,
    )
    question = ToolNode(
        id="tool-q", tool_use_id="q", name="question", input={"question": "?"}, started_at=1.0
    )
    old = ToolNode(id="tool-o", tool_use_id="o", name="shell", input={"command": "make"})

    slow = ToolNode(
        id="tool-s",
        tool_use_id="s",
        name="shell",
        input={"command": "make"},
        result="[exit: 0]\nok",
        status="ok",
        duration_ms=12_000,
    )
    assert '<span class="row-warning">12.0s</span>' in _line_two(slow)
    for tool in (done, question, old):
        assert "row-elapsed" not in _render("tool_head", tool)
    assert _line_two(done) == (
        '<span class="row-muted">3ms</span><span class="row-sep"> · </span>'
        '<span class="row-muted">no output</span>'
    )


@pytest.mark.asyncio
async def test_messages_turns_and_header(session_logs):
    w = session_logs
    w.write(
        SID,
        [
            w.user("first question"),
            w.assistant("first answer"),
            w.llm(input_tokens=1000, output_tokens=200, cost_usd=0.5),
            w.turn_complete(),
        ],
    )

    html = (await _get(f"/sessions/{SID}")).text

    assert '<div class="msg-role">You</div>' in html
    assert '<div class="msg-role">Archie</div>' in html
    assert re.search(r'<div class="prose"><p>first answer</p>', html)
    assert '<span class="turn-no">Turn 1</span>' in html
    footer = re.search(r'<div class="turn-foot"[^>]*>(.*?)</div>', html, re.S).group(1)
    assert footer.startswith("1 request · 1,000 in · cache 0 / 0 · 200 out · $0.5000")
    assert '<nav class="crumbs" aria-label="Breadcrumb">' in html
    assert f'<span class="session-id mono">{SID}</span>' in html
    assert '<dl class="stats usage" id="session-usage">' in html
    assert '<dd class="stat-value">1,000</dd>' in html


@pytest.mark.asyncio
async def test_kiro_style_sessions_show_unknown_tokens(session_logs):
    w = session_logs
    w.write(SID, [w.user("hi"), w.llm(input_tokens=0, output_tokens=0, cost_usd=0.25)])
    w.write("other-01kx77jkz9", [w.user("hi"), w.llm(input_tokens=7, output_tokens=3)])

    listing = (await _get("/sessions")).text
    detail = (await _get(f"/sessions/{SID}")).text

    kiro = re.search(rf'<tr data-session-id="{SID}">.*?</tr>', listing, re.S).group(0)
    other = re.search(r'<tr data-session-id="other-01kx77jkz9">.*?</tr>', listing, re.S).group(0)
    assert kiro.count('<td class="num">—</td>') == 4
    assert '<td class="num">7</td>' in other
    assert detail.count('<dd class="stat-value">—</dd>') == 4
    assert '<dd class="stat-value">$0.2500</dd>' in detail


def test_live_usage_replace_shows_unknown_tokens():
    kiro = UsageTotals(cost_usd=0.25, requests=1)
    normal = UsageTotals(input_tokens=5, cost_usd=0.25, requests=1)

    assert render_change(Change("replace", node=kiro, target_id="session-usage")).count("—") == 4
    assert "—" not in render_change(Change("replace", node=normal, target_id="session-usage"))


def test_tokens_unknown_reads_totals_and_rows():
    assert tokens_unknown(UsageTotals(cost_usd=1.0))
    assert not tokens_unknown(UsageTotals(cost_usd=1.0, output_tokens=1))
    assert not tokens_unknown(UsageTotals())
    row = {"cost_usd": 1.0, "input_tokens": 0, "output_tokens": 0}
    row |= {"cache_read_tokens": 0, "cache_write_tokens": 0}
    assert tokens_unknown(row)


@pytest.mark.asyncio
async def test_list_rows_use_badges_and_tags(session_logs):
    w = session_logs
    w.write(SID, [w.user("hi"), w.llm(model_key="model-one", input_tokens=5)])

    html = (await _get("/sessions", running=[SID])).text

    row = re.search(rf'<tr data-session-id="{SID}" class="active">.*?</tr>', html, re.S).group(0)
    assert '<span class="badge tone-info">Running</span>' in row
    assert '<span class="tag">model-one <span class="tag-count">×1</span></span>' in row
    assert f'<a class="mono" href="/sessions/{SID}">{SID}</a>' in row
    assert '<th scope="col" class="num">Cache read</th>' in html


def test_logs_css_is_layered_without_capitals_and_mono_only_where_needed():
    css = re.sub(r"/\*.*?\*/", "", LOGS_CSS.read_text(), flags=re.S)

    assert css.strip().startswith("@layer archie.pages {")
    assert "text-transform" not in css
    assert css.count("var(--ui-mono)") == 1
    assert re.search(r"\.row-suffix \{[^}]*font-family: var\(--ui-mono\)", css)
    assert re.search(r"\.row-line2 \{[^}]*font-size: 0\.9em", css)
    # Subagent rows reuse line 1 but aren't the tool row's label/target grid.
    assert re.search(r"\.sub-row > \.row-line1 \{[^}]*display: block", css)


def _render(macro: str, node) -> str:
    from archie_orchestrator.web import templates

    return str(getattr(templates.env.get_template("viewer/_nodes.html").module, macro)(node))


@pytest.mark.parametrize(
    ("status", "state", "glyph", "label"),
    [
        ("complete", "ok", "●", "Complete"),
        ("error", "error", "✕", "Failed"),
        ("interrupted", "interrupted", "✕", "Interrupted"),
        ("running", "running", "", "Running"),
    ],
)
def test_subagent_rows_show_their_status_glyph(status, state, glyph, label):
    from archie_shared.transcript import SubagentNode

    sub = SubagentNode(id="sub-x", scope="x", index=0, agent="general", status=status)
    html = _render("subagent_row", sub)

    assert f'class="tool-row sub-row is-{state}"' in html
    assert f'<span class="row-glyph" aria-hidden="true">{glyph}</span>' in html
    assert f'<span class="visually-hidden">{label}: </span>' in html


@pytest.mark.parametrize(
    ("status", "tone"),
    [("pending", "neutral"), ("success", "info"), ("failure", "err"), ("interrupted", "warn")],
)
def test_compactions_take_a_tone_from_their_status(status, tone):
    from archie_shared.transcript import CompactionNode

    node = CompactionNode(id="cp-x", request_id="r", reason="auto", status=status, tokens_before=10)
    html = _render("compaction", node)

    assert f'class="notice-block compaction is-{status} notice tone-{tone}"' in html
