"""Tests for archie_orchestrator.insights: filters and the seven views."""

from __future__ import annotations

from datetime import date

import pytest
from archie_orchestrator import insights
from archie_orchestrator.insights import InsightsError, cache_hit, parse_filters, percentile
from archie_orchestrator.metrics import MetricsIndex, connect
from archie_orchestrator.store import SessionStore, db_path

from tests.session_fakes import kiro_context_session, migrated_store, record, set_mtime

ALL = parse_filters(since="all")


def _sync(home):
    """Sync the index in ``home`` (importing its logs first) and open it."""
    MetricsIndex(home / "archie.db", home / "sessions").sync()
    return connect(home / "archie.db")


@pytest.fixture
def db(session_logs, tmp_path):
    """Two indexed sessions in two workspaces (alpha named), a ``failed`` start with no
    log; returns an open connection after a sync."""
    w = session_logs
    alpha = w.write(
        "alpha-01k0000000",
        [
            w.session_started(sent_at="2026-07-01T09:00:00+00:00"),
            w.user("Alpha session title", turn=1),
            w.llm(
                event_id="a1",
                turn=1,
                model_key="m1",
                cost_usd=1.0,
                sent_at="2026-07-01T10:00:00+00:00",
                duration_ms=1000,
                input_tokens=10,
                cache_read_tokens=80,
                cache_write_tokens=10,
                context_tokens=500,
            ),
            w.tool_call(
                "subagent",
                {
                    "tasks": [
                        {"agent": "default", "prompt": "p"},
                        {"agent": "research", "prompt": "q"},
                    ]
                },
                tool_use_id="tu-task",
                request_id="a1",
            ),
            w.tool_call("skill", {"name": "build-it"}, tool_use_id="tu-skill", request_id="a1"),
            w.tool_call("shell", {"command": "false"}, tool_use_id="tu-sh", request_id="a1"),
            w.llm(
                event_id="ac0",
                scope="tu-task",
                index=0,
                model_key="m2",
                cost_usd=0.2,
                sent_at="2026-07-01T10:00:05+00:00",
                duration_ms=3000,
                context_tokens=5000,  # a child's context is not the turn's
            ),
            w.turn_complete(scope="tu-task", index=0),
            w.llm(
                event_id="ac1",
                scope="tu-task",
                index=1,
                model_key="m2",
                cost_usd=0.3,
                status="error",
                error="Throttled",
                sent_at="2026-07-01T10:00:06+00:00",
            ),
            w.turn_error("child failed", scope="tu-task", index=1),
            w.tool_result("ok", tool_use_id="tu-task", duration_ms=9000),
            w.tool_result("body", tool_use_id="tu-skill", duration_ms=5),
            w.tool_result("[exit: 1]\nboom", tool_use_id="tu-sh", is_error=True, duration_ms=20),
            w.turn_complete(turn=1),
            w.user("second", turn=2),
            w.llm(
                event_id="a2",
                turn=2,
                model_key="m1",
                cost_usd=0.5,
                sent_at="2026-07-02T10:00:00+00:00",
                duration_ms=2000,
                context_tokens=900,
            ),
            w.turn_error("provider down", turn=2),
        ],
    )
    w.write(
        "beta-01k0000001",
        [
            w.session_started(sent_at="2026-07-03T09:00:00+00:00"),
            w.user("Beta", turn=1),
            w.llm(
                event_id="b1",
                turn=1,
                model_key="m1",
                cost_usd=2.5,
                sent_at="2026-07-03T10:00:00+00:00",
                duration_ms=4000,
                status="no_usage",
            ),
            w.tool_call("read", {"path": "x"}, tool_use_id="tu-read", request_id="b1"),
            w.tool_result("data", tool_use_id="tu-read", duration_ms=3),
            w.turn_interrupted(turn=1),
        ],
    )
    set_mtime(alpha, "2026-07-02T10:00:02+00:00")  # imported as its last activity (D7)
    store = migrated_store(tmp_path)
    store.update("alpha-01k0000000", name="Alpha session title", name_source="user")
    store.save(
        record(
            "ghost-01k0000002",
            status="failed",
            error="no image",
            started_at="2026-07-02T09:00:00+00:00",
            ended_at="2026-07-02T09:00:01+00:00",
        )
    )
    conn = _sync(tmp_path)
    yield conn
    conn.close()


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def test_since_days_counts_today():
    f = parse_filters(since="7d", today=date(2026, 10, 26))
    assert f.since == date(2026, 10, 20)


def test_since_default_is_30_days():
    assert parse_filters(today=date(2026, 10, 30)).since == date(2026, 10, 1)


def test_since_all_and_date():
    assert parse_filters(since="all").since is None
    assert parse_filters(since="2026-07-02").since == date(2026, 7, 2)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"since": "2026-13-01"}, "invalid since: 2026-13-01"),
        ({"since": "0d"}, "invalid since: 0d"),
        ({"until": "soon"}, "invalid until: soon"),
        ({"scope": "children"}, "invalid scope: children"),
    ],
)
def test_invalid_filters_raise_naming_value(kwargs, message):
    with pytest.raises(InsightsError, match=message):
        parse_filters(**kwargs)


def test_percentile_nearest_rank():
    values = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 100
    assert percentile([7], 95) == 7
    assert percentile([], 50) is None


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


def test_overview_totals(db):
    data = insights.overview(db, ALL)
    t = data["totals"]
    assert t["cost"] == pytest.approx(4.5)
    assert t["requests"] == 5
    assert t["sessions"] == 2
    assert t["turns"] == 3
    assert t["errors"] == 1  # only status='error'; no_usage is separate (D26)
    assert t["no_usage_requests"] == 1
    assert t["turn_errors"] == 1
    assert t["interruptions"] == 1
    # Five requests at 10 input tokens each; a1 adds 80 cache read and 10 cache write.
    assert t["cache_hit_pct"] == 57.1  # 80 / (50 + 80 + 10)
    assert [w["workspace"] for w in data["top_workspaces"]] == ["beta", "alpha"]
    # alpha has four requests in one session.
    assert {w["workspace"]: w["sessions"] for w in data["top_workspaces"]} == {
        "beta": 1,
        "alpha": 1,
    }
    assert data["top_models"][0]["model"] == "m1"
    assert data["top_models"][0]["cache_hit_pct"] == 66.7  # 80 / (30 + 80 + 10)


def test_cache_hit_counts_cache_writes_as_prompt_tokens():
    assert cache_hit(10, 80, 10) == 80.0
    assert cache_hit(0, 0, 0) is None


def test_overview_daily_cost_one_entry_per_day(db):
    daily = insights.overview(db, ALL)["daily_cost"]
    assert daily["days"] == ["2026-07-01", "2026-07-02", "2026-07-03"]
    m1 = next(s for s in daily["series"] if s["model"] == "m1")
    assert m1["values"] == [1.0, 0.5, 2.5]


def test_overview_daily_cost_groups_models_past_the_top_five_as_other(session_logs, tmp_path):
    w = session_logs
    costs = {"ma": 7.0, "mb": 6.0, "mc": 5.0, "md": 4.0, "me": 3.0, "mf": 2.0, "mg": 1.0}
    w.write(
        "many-01k0000000",
        [
            w.llm(
                model_key=model,
                cost_usd=cost,
                sent_at="2026-07-02T10:00:00+00:00"
                if model == "mg"
                else "2026-07-01T10:00:00+00:00",
            )
            for model, cost in costs.items()
        ],
    )
    conn = _sync(tmp_path)
    try:
        data = insights.overview(conn, ALL)
    finally:
        conn.close()
    series = {s["model"]: s["values"] for s in data["daily_cost"]["series"]}
    assert list(series) == ["ma", "mb", "mc", "md", "me", "other"]
    assert series["other"] == [2.0, 1.0]  # mf on day one, mg on day two
    assert sum(sum(values) for values in series.values()) == 28.0
    assert data["totals"]["cost"] == 28.0


def test_overview_scope_root_excludes_children(db):
    root = insights.overview(db, parse_filters(since="all", scope="root"))["totals"]
    child = insights.overview(db, parse_filters(since="all", scope="subagent"))["totals"]
    assert root["cost"] == pytest.approx(4.0)
    assert child["cost"] == pytest.approx(0.5)


def test_overview_date_and_workspace_filters(db):
    f = parse_filters(since="2026-07-02", until="2026-07-03")
    t = insights.overview(db, f)["totals"]
    assert t["cost"] == pytest.approx(0.5)
    assert t["turn_errors"] == 1
    assert t["sessions"] == 0  # no session started on 2026-07-02
    w = insights.overview(db, parse_filters(since="all", workspace="beta"))["totals"]
    assert w["cost"] == pytest.approx(2.5) and w["sessions"] == 1


def test_overview_model_filter(db):
    t = insights.overview(db, parse_filters(since="all", model="m2"))["totals"]
    assert t["requests"] == 2


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


def test_sessions_default_sort_newest_first(db):
    data = insights.sessions(db, ALL)
    assert data["total"] == 2
    assert [s["session_id"] for s in data["sessions"]] == ["beta-01k0000001", "alpha-01k0000000"]
    beta, alpha = data["sessions"]
    assert alpha["name"] == "Alpha session title"
    assert beta["name"] is None  # not fixed: the ID isn't repeated (D1)
    assert "initial_model" not in alpha
    assert alpha["turns"] == 2
    assert alpha["requests"] == 4
    assert alpha["cost"] == pytest.approx(2.0)
    assert alpha["errors"] == 2  # one error request + one root turn error
    assert alpha["duration_s"] == 90002  # started 09:00 day 1 -> last activity 10:00:02 day 2


def test_sessions_sort_by_cost(db):
    data = insights.sessions(db, ALL, sort="cost")
    assert [s["session_id"] for s in data["sessions"]] == ["beta-01k0000001", "alpha-01k0000000"]
    data = insights.sessions(db, ALL, sort="turns")
    assert data["sessions"][0]["session_id"] == "alpha-01k0000000"


def test_sessions_unknown_sort_raises(db):
    with pytest.raises(InsightsError, match="invalid sort: nope"):
        insights.sessions(db, ALL, sort="nope")


def test_sessions_limit_and_total(db):
    data = insights.sessions(db, ALL, limit=1)
    assert data["total"] == 2 and len(data["sessions"]) == 1


def test_sessions_model_filter_drops_sessions_without_matches(db):
    data = insights.sessions(db, parse_filters(since="all", model="m2"))
    assert [s["session_id"] for s in data["sessions"]] == ["alpha-01k0000000"]
    assert data["sessions"][0]["cost"] == pytest.approx(0.5)


def test_sessions_date_filter_uses_session_start(db):
    data = insights.sessions(db, parse_filters(since="2026-07-03"))
    assert [s["session_id"] for s in data["sessions"]] == ["beta-01k0000001"]


def test_sessions_cap_is_200(session_logs, tmp_path):
    w = session_logs
    for n in range(201):
        w.write(f"bulk-01k{n:07d}", [w.llm(cost_usd=0.01)])
    conn = _sync(tmp_path)
    try:
        data = insights.sessions(conn, ALL, limit=500)
    finally:
        conn.close()
    assert data["total"] == 201 and len(data["sessions"]) == 200


# ---------------------------------------------------------------------------
# Session detail
# ---------------------------------------------------------------------------


def test_session_detail_turn_cost_includes_children(db):
    data = insights.session_detail(db, "alpha-01k0000000")
    turn1, turn2 = data["turns"]
    assert turn1["cost"] == pytest.approx(1.5)  # root 1.0 + children 0.2 + 0.3 (D13)
    assert turn1["requests"] == 3
    assert turn1["tool_calls"] == 3
    assert turn1["context_tokens"] == 500
    assert turn1["errors"] == 2  # child error request + shell error
    assert turn2["status"] == "error" and turn2["error"] == "provider down"
    assert [r["context_tokens"] for r in data["requests"] if r["scope"] is None] == [500, 900]
    assert {t["name"] for t in data["tools"]} == {"subagent", "skill", "shell"}
    agents = {(a["agent"], a["status"]): a["cost"] for a in data["subagents"]}
    assert agents == {("default", "completed"): 0.2, ("research", "error"): 0.3}


def test_session_detail_unknown_raises_key_error(db):
    with pytest.raises(KeyError):
        insights.session_detail(db, "nope-01k0000000")


def test_session_detail_name_only_when_fixed(db):
    assert insights.session_detail(db, "alpha-01k0000000")["session"]["name"] == (
        "Alpha session title"
    )
    assert insights.session_detail(db, "beta-01k0000001")["session"]["name"] is None


def test_a_model_title_is_shown_like_a_user_name(db, tmp_path):
    SessionStore(db_path(tmp_path)).update(
        "beta-01k0000001", name="Beta model title", name_source="llm"
    )
    assert insights.session_detail(db, "beta-01k0000001")["session"]["name"] == ("Beta model title")
    names = {s["session_id"]: s["name"] for s in insights.sessions(db, ALL)["sessions"]}
    assert names["beta-01k0000001"] == "Beta model title"


# ---------------------------------------------------------------------------
# Listed sessions (082 D19b)
# ---------------------------------------------------------------------------


def test_session_without_indexed_log_is_not_listed(db):
    """The ``failed`` start has a record but no log: no list, count, workspace or page."""
    assert "ghost-01k0000002" not in [
        s["session_id"] for s in insights.sessions(db, ALL)["sessions"]
    ]
    assert insights.overview(db, ALL)["totals"]["sessions"] == 2
    assert "ghost" not in insights.filter_options(db)["workspaces"]
    assert insights.sessions(db, parse_filters(since="all", workspace="ghost"))["total"] == 0
    with pytest.raises(KeyError):
        insights.session_detail(db, "ghost-01k0000002")


def test_session_whose_log_failed_to_index_is_not_listed(session_logs, tmp_path):
    w = session_logs
    w.write("ok-01k0000000", [w.llm(cost_usd=0.01)])
    (w.dir / "bad-01k0000001.jsonl").mkdir()  # reading it fails
    migrated_store(tmp_path).save(record("bad-01k0000001", status="stopped"))
    conn = _sync(tmp_path)
    try:
        listed = [s["session_id"] for s in insights.sessions(conn, ALL)["sessions"]]
        assert listed == ["ok-01k0000000"]
        assert insights.overview(conn, ALL)["totals"]["sessions"] == 1
        assert insights.filter_options(conn)["workspaces"] == ["ok"]
        with pytest.raises(KeyError):
            insights.session_detail(conn, "bad-01k0000001")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


def test_models_usage_latency_and_errors(db):
    data = {m["model"]: m for m in insights.models(db, ALL)["models"]}
    m1, m2 = data["m1"], data["m2"]
    assert m1["requests"] == 3 and m1["cost"] == pytest.approx(4.0)
    assert m1["p50_ms"] == 1000 and m1["p95_ms"] == 2000  # completed only; no_usage excluded
    assert m1["no_usage"] == 1 and m1["errors"] == 0
    assert m2["errors"] == 1 and m2["error_pct"] == 50.0
    assert m2["p50_ms"] == 3000


def test_models_percentiles_known_set(session_logs, tmp_path):
    w = session_logs
    w.write("p-01k0000000", [w.llm(duration_ms=d) for d in range(100, 1100, 100)])
    conn = _sync(tmp_path)
    try:
        (row,) = insights.models(conn, ALL)["models"]
    finally:
        conn.close()
    assert (row["p50_ms"], row["p95_ms"]) == (500, 1000)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def test_tools_stats_and_top_errors(db):
    data = insights.tools(db, ALL)
    rows = {t["name"]: t for t in data["tools"]}
    assert rows["shell"]["errors"] == 1 and rows["shell"]["error_pct"] == 100.0
    assert rows["subagent"]["p50_ms"] == 9000
    assert rows["read"]["calls"] == 1
    assert data["top_errors"] == [{"name": "shell", "error": "[exit: 1] boom", "count": 1}]


def test_tools_filters(db):
    beta = insights.tools(db, parse_filters(since="all", workspace="beta"))
    assert [t["name"] for t in beta["tools"]] == ["read"]
    sub = insights.tools(db, parse_filters(since="all", scope="subagent"))
    assert sub["tools"] == []


# ---------------------------------------------------------------------------
# Subagents and skills
# ---------------------------------------------------------------------------


def test_subagents_and_skills(db):
    data = insights.subagents(db, ALL)
    agents = {a["agent"]: a for a in data["agents"]}
    assert agents["default"]["launches"] == 1
    assert agents["default"]["cost"] == pytest.approx(0.2)
    assert agents["research"]["errors"] == 1
    assert agents["research"]["cost_per_launch"] == pytest.approx(0.3)
    assert data["skills"] == [{"skill": "build-it", "loads": 1, "sessions": 1}]


def test_subagents_date_filter(db):
    data = insights.subagents(db, parse_filters(since="2026-07-02"))
    assert data["agents"] == [] and data["skills"] == []


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def test_errors_view(db):
    data = insights.errors(db, ALL)
    assert data["totals"] == {
        "request_errors": 1,
        "interrupted_requests": 0,
        "no_usage_requests": 1,
        "turn_errors": 1,
        "subagent_errors": 1,
    }
    assert data["by_model"] == [{"model": "m2", "errors": 1}]
    assert data["top_messages"][0]["error"] == "Throttled"
    assert data["turn_errors"][0]["error"] == "provider down"
    assert data["subagent_errors"][0]["agent"] == "research"
    daily = data["daily"]
    assert daily["days"] == ["2026-07-01", "2026-07-02", "2026-07-03"]
    assert daily["request_errors"] == [1, 0, 0]
    assert daily["turn_errors"] == [0, 1, 0]
    assert daily["interruptions"] == [0, 0, 1]


def test_turn_error_without_requests_uses_session_start(session_logs, tmp_path):
    w = session_logs
    w.write(
        "e-01k0000000",
        [w.session_started(sent_at="2026-07-05T08:00:00+00:00"), w.user("x"), w.turn_error("auth")],
    )
    conn = _sync(tmp_path)
    try:
        data = insights.errors(conn, parse_filters(since="2026-07-05"))
    finally:
        conn.close()
    assert [e["error"] for e in data["turn_errors"]] == ["auth"]


def test_filter_options(db):
    opts = insights.filter_options(db)
    assert opts["workspaces"] == ["alpha", "beta"]
    assert opts["models"] == ["m1", "m2"]


def test_daily_series_fill_gaps(session_logs, tmp_path):
    w = session_logs
    w.write(
        "g-01k0000000",
        [
            w.llm(cost_usd=1.0, sent_at="2026-07-01T10:00:00+00:00"),
            w.llm(cost_usd=2.0, sent_at="2026-07-04T10:00:00+00:00", status="error", error="x"),
        ],
    )
    conn = _sync(tmp_path)
    try:
        daily = insights.overview(conn, ALL)["daily_cost"]
        errs = insights.errors(conn, ALL)["daily"]
    finally:
        conn.close()
    assert daily["days"] == ["2026-07-01", "2026-07-02", "2026-07-03", "2026-07-04"]
    assert daily["series"][0]["values"] == [1.0, 0.0, 0.0, 2.0]
    assert errs["days"] == daily["days"]
    assert errs["request_errors"] == [0, 0, 0, 1]


def test_session_detail_kiro_context_pct(session_logs, tmp_path):
    w = session_logs
    w.write("kiro-01k0000003", kiro_context_session(w))
    w.write("native-01k0000004", [w.user("x"), w.llm(event_id="n1", context_tokens=700)])
    migrated_store(tmp_path)
    conn = _sync(tmp_path)
    try:
        data = insights.session_detail(conn, "kiro-01k0000003")
        assert [t["context_pct"] for t in data["turns"]] == [None, 4.0]  # the turn's max
        assert [r["context_pct"] for r in data["requests"]] == [None, 3.0]  # its last figure
        native = insights.session_detail(conn, "native-01k0000004")
        assert native["turns"][0]["context_pct"] is None
        assert native["turns"][0]["context_tokens"] == 700
        assert native["requests"][0]["context_pct"] is None
    finally:
        conn.close()
