"""Tests for `archie stats` (CLI over the local metrics index)."""

from __future__ import annotations

import json
import sqlite3

import pytest
from archie_cli import stats
from archie_cli.cli import main
from click.testing import CliRunner

from tests.session_fakes import kiro_context_session, migrated_store, record


@pytest.fixture
def home(session_logs, tmp_path):
    w = session_logs
    w.write(
        "proj-01k0000000",
        [
            w.session_started(),
            w.user("Fix the parser", turn=1),
            w.llm(
                event_id="r1",
                model_key="m1",
                cost_usd=1.25,
                sent_at="2026-07-01T10:00:00+00:00",
                input_tokens=100,
                cache_read_tokens=2000,
                cache_write_tokens=300,
            ),
            w.tool_call("shell", {"command": "ls"}, tool_use_id="tu1", request_id="r1"),
            w.tool_result("[exit: 2]\nls: nope", tool_use_id="tu1", is_error=True, duration_ms=30),
            w.turn_complete(turn=1),
        ],
    )
    w.write("other-01k0000001", [w.user("x"), w.llm(model_key="m1", cost_usd=0.5)])
    store = migrated_store(tmp_path)  # imports both logs
    store.update("proj-01k0000000", name="Fix the parser", name_source="user")
    store.update("other-01k0000001", name="unfixed-name")
    store.save(record("ghost-01k0000002", status="failed", ended_at="2026-07-01T00:00:00Z"))
    return tmp_path


def _invoke(*args):
    # A wide terminal so table cells aren't truncated in assertions.
    return CliRunner(env={"COLUMNS": "200"}).invoke(main, ["stats", *args])


def test_stats_sessions_show_model_titles(home):
    migrated_store(home).update("other-01k0000001", name="Model title", name_source="llm")
    result = _invoke("sessions", "--since", "all")
    assert result.exit_code == 0, result.output
    assert "Model title" in result.output


def test_stats_json_prints_overview(home):
    result = _invoke("--since", "all", "--json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["totals"]["cost"] == 1.75
    assert data["totals"]["requests"] == 2
    assert data["totals"]["sessions"] == 2  # not the failed start with no log (D19b)
    assert (home / "archie.db").exists()
    assert not (home / "metrics.db").exists()


def test_stats_default_table(home):
    result = _invoke("--since", "all")
    assert result.exit_code == 0, result.output
    assert "Overview" in result.output
    assert "$1.25" in result.output
    assert "m1" in result.output


def test_stats_invalid_since_exits_2(home):
    result = _invoke("--since", "bad")
    assert result.exit_code == 2
    assert "invalid since: bad" in result.output


def test_stats_session_not_found(home):
    result = _invoke("session", "nope-01k0000000")
    assert result.exit_code == 1
    assert "Session not found" in result.output


def test_stats_works_without_orchestrator(home, monkeypatch):
    import httpx

    def refuse(*args, **kwargs):
        raise AssertionError("stats must not call the orchestrator")

    monkeypatch.setattr(httpx, "get", refuse)
    monkeypatch.setattr(httpx.Client, "send", refuse)
    assert _invoke("--since", "all", "--json").exit_code == 0


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["sessions", "--since", "all"], "Fix the parser"),
        (["sessions", "--since", "all", "--sort", "cost", "--limit", "1"], "proj-01k0000000"),
        (["session", "proj-01k0000000"], "Turns"),
        (["models", "--since", "all"], "m1"),
        (["tools", "--since", "all"], "shell"),
        (["subagents", "--since", "all"], "Skills"),
        (["errors", "--since", "all"], "Request errors"),
    ],
)
def test_stats_subcommands_render(home, args, expected):
    result = _invoke(*args)
    assert result.exit_code == 0, result.output
    assert expected in result.output


def test_stats_models_prompt_tokens_include_cache(home):
    result = _invoke("models", "--since", "all")
    assert result.exit_code == 0, result.output
    row = next(line for line in result.output.splitlines() if " m1 " in line)
    cells = [cell.strip() for cell in row.split("│") if cell.strip()]
    # r1: 100 input + 2,000 cache read + 300 cache write; the other request: 10 input.
    assert cells[:5] == ["m1", "2", "$1.75", "2,410", "10"]


@pytest.mark.parametrize(
    ("func", "value", "expected"),
    [
        (stats._bytes, None, "—"),
        (stats._bytes, 512, "512B"),
        (stats._bytes, 2048, "2.0KB"),
        (stats._bytes, 5 * 1024 * 1024, "5.0MB"),
        (stats._bytes, 3 * 1024**3, "3072.0MB"),
        (stats._duration, None, "—"),
        (stats._duration, 7, "7s"),
        (stats._duration, 125, "2m05s"),
        (stats._duration, 3725, "1h02m"),
        (stats._duration, 90002, "25h00m"),
        (stats._ms, None, "—"),
        (stats._ms, 999, "999ms"),
        (stats._ms, 1500, "1.5s"),
        (stats._money, None, "—"),
        (stats._money, 1234.5, "$1,234.50"),
    ],
)
def test_stats_formatters(func, value, expected):
    assert func(value) == expected


def test_stats_tools_shows_exit_header_literally(home):
    result = _invoke("tools", "--since", "all")
    assert "[exit: 2] ls: nope" in result.output


@pytest.mark.parametrize("view", ["sessions", "models", "tools", "subagents", "errors"])
def test_stats_subcommands_json(home, view):
    result = _invoke(view, "--since", "all", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["filters"]["since"] is None


def test_stats_session_json(home):
    result = _invoke("session", "proj-01k0000000", "--json")
    assert json.loads(result.output)["session"]["name"] == "Fix the parser"
    result = _invoke("session", "other-01k0000001", "--json")
    assert json.loads(result.output)["session"]["name"] is None


def test_stats_sessions_show_fixed_names_and_indexed_sessions_only(home):
    result = _invoke("sessions", "--since", "all")
    assert result.exit_code == 0, result.output
    assert "Name" in result.output and "Title" not in result.output
    assert "Fix the parser" in result.output
    assert "other-01k0000001" in result.output
    assert "unfixed-name" not in result.output
    assert "ghost-01k0000002" not in result.output
    data = json.loads(_invoke("sessions", "--since", "all", "--json").output)
    names = {s["session_id"]: s["name"] for s in data["sessions"]}
    assert names == {"proj-01k0000000": "Fix the parser", "other-01k0000001": None}


def test_stats_session_without_log_not_found(home):
    result = _invoke("session", "ghost-01k0000002")
    assert result.exit_code == 1
    assert "Session not found" in result.output


def test_stats_bad_sort_rejected(home):
    result = _invoke("sessions", "--sort", "nope")
    assert result.exit_code == 2


@pytest.mark.parametrize("args", [["--since", "all"], ["session", "proj-01k0000000"]])
def test_stats_newer_database_schema_exits_1(home, args):
    conn = sqlite3.connect(home / "archie.db")
    try:
        conn.execute("PRAGMA user_version = 99")
    finally:
        conn.close()
    result = _invoke(*args)
    assert result.exit_code == 1
    assert "schema version 99" in result.output
    assert "Update Archie" in result.output
    assert "Traceback" not in result.output


def test_group_options_apply_to_subcommand(home):
    result = _invoke("--since", "all", "--json", "tools")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["filters"]["since"] is None


def test_subcommand_option_wins_over_group(home):
    result = _invoke(
        "--workspace", "nope", "models", "--workspace", "proj", "--json", "--since", "all"
    )
    assert json.loads(result.output)["filters"]["workspace"] == "proj"


def test_session_name_with_markup_prints_literally(session_logs, tmp_path):
    w = session_logs
    w.write("mk-01k0000000", [w.user("hi"), w.llm()])
    migrated_store(tmp_path).update(
        "mk-01k0000000", name="fix [/] and [exit: 2] now", name_source="user"
    )
    result = _invoke("session", "mk-01k0000000")
    assert result.exit_code == 0, result.output
    assert "fix [/] and [exit: 2] now" in result.output


def test_filter_values_with_markup_print_literally(home):
    result = _invoke("--since", "all", "--workspace", "[/]")
    assert result.exit_code == 0, result.output
    assert "workspace [/]" in result.output


def test_waits_for_lock_with_notice(home, monkeypatch):
    import threading

    from archie_cli import stats as stats_module
    from archie_orchestrator.metrics import MetricsIndex

    monkeypatch.setattr(stats_module, "_WAIT_NOTICE_AFTER", 0.05)
    index = MetricsIndex(home / "archie.db", home / "sessions")
    held = threading.Event()
    release = threading.Event()
    notice = stats_module._wait_notice

    def notice_then_release():
        notice()
        release.set()  # the CLI is waiting and has told the user; let it through

    monkeypatch.setattr(stats_module, "_wait_notice", notice_then_release)

    def hold():
        with index._locked(wait=True):
            held.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    try:
        result = _invoke("--since", "all", "--json")
    finally:
        release.set()
        holder.join()
    assert result.exit_code == 0
    assert "Waiting for index sync" in result.stderr


def test_stats_session_shows_kiro_context_pct(session_logs, tmp_path):
    w = session_logs
    w.write("kiro-01k0000003", kiro_context_session(w))
    migrated_store(tmp_path)
    result = _invoke("session", "kiro-01k0000003")
    assert result.exit_code == 0, result.output
    assert "4.0%" in result.output
    data = json.loads(_invoke("session", "kiro-01k0000003", "--json").output)
    assert [t["context_pct"] for t in data["turns"]] == [None, 4.0]


def test_stats_session_native_context_shows_tokens(session_logs, tmp_path):
    w = session_logs
    w.write("nat-01k0000005", [w.user("x"), w.llm(context_tokens=12345)])
    migrated_store(tmp_path)
    result = _invoke("session", "nat-01k0000005")
    assert result.exit_code == 0, result.output
    assert "12,345" in result.output
