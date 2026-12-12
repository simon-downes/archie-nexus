"""KiroHarness end to end against tests/fake_kiro.py (077)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

import msgspec
import pytest
import yaml
from archie_agent import oom
from archie_agent.kiro import harness as kiro_harness
from archie_agent.kiro.harness import KiroHarness, KiroStartupError
from archie_agent.tool_policy_live import LiveToolPolicy
from archie_shared.commands import AnswerCommand
from archie_shared.events import (
    AssistantMessage,
    CompactionComplete,
    CompactionStart,
    ErrorNotice,
    LLMRequest,
    SessionStatus,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnError,
    TurnInterrupted,
    UserMessage,
    decode_event,
    encode_event,
)
from archie_shared.kiro import frame_log_path
from archie_shared.schemas import AgentConfig, KiroSubagentTiers, NexusConfig, SubagentsConfig

from tests.credential_fakes import credential_store, seed_credential

FAKE = Path(__file__).parent / "fake_kiro.py"
SECRET = "kiro-test-secret-0123456789"


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "nexus"
    (home / "sessions").mkdir(parents=True)
    seed_credential("kiro", {"api_key": SECRET}, home=home)
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(home))
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setenv("FAKE_KIRO_RECORD", str(tmp_path / "record.jsonl"))
    monkeypatch.setenv("FAKE_KIRO_HOME", str(tmp_path / "kiro"))
    (tmp_path / "gates").mkdir()
    monkeypatch.setenv("FAKE_KIRO_GATE_DIR", str(tmp_path / "gates"))
    return home


def _harness(home: Path, tmp_path: Path, **kwargs) -> KiroHarness:
    return KiroHarness(
        NexusConfig(),
        session_id="kirotest-01",
        log_dir=home / "sessions",
        tool_policy=LiveToolPolicy.static(None),
        kiro_home=tmp_path / "kiro",
        command=[sys.executable, str(FAKE)],
        workspace=str(tmp_path),
        **kwargs,
    )


def _record(tmp_path: Path) -> list[dict]:
    path = tmp_path / "record.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _log(home: Path) -> list:
    path = home / "sessions" / "kirotest-01.jsonl"
    return [decode_event(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture
async def harness(home, tmp_path):
    h = _harness(home, tmp_path)
    await h.start()
    yield h
    await h.close()


async def test_startup_sets_config_and_passes_key_only_to_kiro(harness, home, tmp_path, caplog):
    record = _record(tmp_path)
    assert record[0]["env"]["KIRO_API_KEY"] == SECRET
    assert "KIRO_API_KEY" not in os.environ
    sets = [
        (r["in"]["params"]["configId"], r["in"]["params"]["value"])
        for r in record
        if r.get("in", {}).get("method") == "session/set_config_option"
    ]
    assert sets == [
        ("contentCollection", "disabled"),
        ("autopilot", "on"),
        ("model", "gpt-5.6-luna"),
    ]
    new = next(r["in"] for r in record if r.get("in", {}).get("method") == "session/new")
    assert new["params"]["_meta"] == {"kiro": {"modeId": "archie"}}
    assert new["params"]["mcpServers"] == []
    agent = json.loads((tmp_path / "kiro" / "agents" / "archie.json").read_text())
    assert agent["mcpServers"]["archie"]["url"] == harness.mcp_url
    settings = json.loads((tmp_path / "kiro" / "settings" / "cli.json").read_text())
    assert settings["telemetry.enabled"] is False
    frames = (home / "logs" / "kiro" / "kirotest-01.acp.jsonl").read_text()
    assert SECRET not in frames
    parsed = [json.loads(line) for line in frames.splitlines()]
    # The fake echoes the key in its initialize result (kr03, kr11).
    init = next(f["msg"] for f in parsed if f["dir"] == "in" and f["msg"].get("id") == 1)
    assert init["result"]["agentInfo"] == {"name": "fake", "key": "[redacted]"}
    assert any(f["dir"] == "out" and f["msg"].get("method") == "initialize" for f in parsed)
    assert any(
        f["dir"] == "in" and (f["msg"].get("result") or {}).get("sessionId") == "sess_fake"
        for f in parsed
    )


async def test_stderr_filter(home, tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="archie_agent.kiro.acp")
    h = _harness(home, tmp_path)
    await h.start()
    await _until(lambda: "fake kiro: key" in caplog.text)
    await h.close()
    assert "fake kiro: started" in caplog.text
    assert "ExperimentalWarning" not in caplog.text
    assert "routine progress" not in caplog.text
    # The fake prints the key to stderr (kr02, kr11).
    assert "kiro-cli stderr: fake kiro: key [redacted]" in caplog.text
    assert SECRET not in caplog.text


async def test_turn_with_archie_tool(harness, home):
    await harness.handle_message("run it")
    events = _log(home)
    assert isinstance(events[0], UserMessage)
    call = next(e for e in events if isinstance(e, ToolCall))
    assert (call.name, call.input) == (
        "shell",
        {"command": "echo KIRO-OK", "description": "Say OK"},
    )
    result = next(e for e in events if isinstance(e, ToolResult))
    assert "KIRO-OK" in result.content and not result.is_error
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert request.credits == 0.5
    assert request.cost_usd == 0.01
    assert request.model_key == "kiro/gpt-5.6-luna"
    assert (
        request.context_pct,
        request.context_pct_max,
        request.context_samples,
        request.kiro_requests,
    ) == (3.1, 3.1, 2, 3)
    messages = [e.content for e in events if isinstance(e, AssistantMessage)]
    assert messages == ["Running the command.", "Done: KIRO-OK."]
    assert isinstance(events[-1], TurnComplete)
    assert not harness.turn_active


def _capture(harness: KiroHarness) -> list:
    seen: list = []
    original = harness.event_bus.emit

    async def capture(event, target=None):
        seen.append(event)
        return await original(event, target)

    harness.event_bus.emit = capture
    return seen


async def test_context_usage_reaches_session_status(harness):
    """Each new root context percentage sends a status; repeats don't (089 D7)."""
    assert harness.status_event().context_pct is msgspec.UNSET
    assert "context_pct" not in encode_event(harness.status_event())
    seen = _capture(harness)
    await harness.handle_message("run it")
    statuses = [e for e in seen if isinstance(e, SessionStatus)]
    assert [s.context_pct for s in statuses] == [2.5, 3.1, 3.1]
    assert [s.state for s in statuses] == ["working", "working", "idle"]
    assert harness.status_event().context_pct == 3.1


async def test_subagent_context_frame_is_ignored(harness):
    seen = _capture(harness)
    frame = {
        "method": "session/update",
        "params": {
            "update": {
                "sessionUpdate": "session_info_update",
                "_meta": {
                    "kiro": {
                        "kind": "context_usage",
                        "usagePercentage": 9.0,
                        "agentSubtaskId": "sub-1",
                    }
                },
            }
        },
    }
    await harness._on_notification(frame, time.time())
    assert not any(isinstance(e, SessionStatus) for e in seen)
    assert harness.status_event().context_pct is msgspec.UNSET


async def test_context_frame_while_turn_closes_waits_for_the_closing_status(harness):
    """After the translator is gone but before the closing status, no ``working`` status."""
    seen = _capture(harness)
    harness._turn_active = True  # finish() has run; handle_message's finally hasn't
    frame = {
        "method": "session/update",
        "params": {
            "update": {
                "sessionUpdate": "session_info_update",
                "_meta": {"kiro": {"kind": "context_usage", "usagePercentage": 48.9}},
            }
        },
    }
    await harness._on_notification(frame, time.time())
    assert not any(isinstance(e, SessionStatus) for e in seen)
    harness._turn_active = False
    assert harness.status_event().context_pct == 48.9  # carried by the closing status
    await harness._on_notification(frame, time.time())
    assert not any(isinstance(e, SessionStatus) for e in seen)  # a repeat sends nothing
    frame["params"]["update"]["_meta"]["kiro"]["usagePercentage"] = 48.7
    await harness._on_notification(frame, time.time())  # between turns: sent at once
    statuses = [e for e in seen if isinstance(e, SessionStatus)]
    assert [(s.state, s.context_pct) for s in statuses] == [("idle", 48.7)]


def test_native_session_status_omits_context_pct():
    status = SessionStatus(id="s", model_key="m", git_branch="main")
    assert "context_pct" not in encode_event(status)
    kiro = SessionStatus(id="k", model_key="kiro/m", git_branch="main", context_pct=4.5)
    assert decode_event(encode_event(kiro)).context_pct == 4.5


async def test_prompt_error_is_turn_error(harness, home):
    await harness.handle_message("error")
    events = _log(home)
    assert isinstance(events[-1], TurnError)
    assert "model exploded" in events[-1].message
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert request.status == "no_usage"


async def test_interrupt_cancels_turn_and_kills_tool(harness, home, tmp_path):
    turn = asyncio.create_task(harness.handle_message("sleep"))
    pid = await _tool_pid(tmp_path)  # the shell tool is running
    started = time.monotonic()
    harness.interrupt()
    await asyncio.wait_for(turn, 5)
    assert time.monotonic() - started < 3
    await _until(lambda: _pid_gone(pid))
    events = _log(home)
    assert isinstance(events[-1], TurnInterrupted)
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert request.status == "interrupted" and request.cost_usd > 0


def _safe_log(home: Path) -> list:
    try:
        return _log(home)
    except FileNotFoundError:
        return []


async def test_permission_request_is_cancelled(harness, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    await harness.handle_message("permission")
    responses = [r["permission_response"] for r in _record(tmp_path) if "permission_response" in r]
    assert responses == [{"outcome": {"outcome": "cancelled"}}]
    assert "Run builtin shell" in caplog.text


async def _finish_restart(h: KiroHarness) -> None:
    restart = h._restart_job
    if restart is not None:
        await asyncio.wait_for(asyncio.shield(restart), 10)


def _config_sets_after_load(tmp_path: Path) -> dict[str, str]:
    sets: dict[str, str] = {}
    seen_load = False
    for r in _record(tmp_path):
        msg = r.get("in", {})
        if msg.get("method") == "session/load":
            seen_load = True
        if seen_load and msg.get("method") == "session/set_config_option":
            params = msg["params"]
            sets[params["configId"]] = params["value"]
    return sets


def _methods(tmp_path: Path) -> list[str]:
    return [r["in"]["method"] for r in _record(tmp_path) if "in" in r and r["in"].get("method")]


async def test_restart_reloads_the_session_after_an_unexpected_exit(home, tmp_path, oom_events):
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("exit")
        error = _log(home)[-1]
        assert isinstance(error, TurnError)
        assert "out-of-memory killer" in error.message and "restarting Kiro" in error.message
        await _finish_restart(h)
        assert not h.dead
        assert h._context_pct is None
        assert not any(
            isinstance(e, AssistantMessage) and "replayed" in e.content for e in _log(home)
        )
        await h.handle_message("run it")
    finally:
        await h.close()
    events = _log(home)
    assert any(isinstance(e, ToolResult) and "KIRO-OK" in e.content for e in events)
    assert isinstance(events[-1], TurnComplete)
    assert _methods(tmp_path).count("initialize") == 2
    assert any(
        r.get("in", {}).get("method") == "session/load"
        and r["in"]["params"]["sessionId"] == "sess_fake"
        for r in _record(tmp_path)
    )
    sets = _config_sets_after_load(tmp_path)
    assert sets.get("contentCollection") == "disabled"
    assert sets.get("model") == "gpt-5.6-luna"


async def test_prompt_after_restart_carries_a_resume_note(home, tmp_path):
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("exit")
        await _finish_restart(h)
        await h.handle_message("run it")
        await h.handle_message("more")
    finally:
        await h.close()
    prompts = [
        r["in"]["params"]["prompt"][0]["text"]
        for r in _record(tmp_path)
        if r.get("in", {}).get("method") == "session/prompt"
    ]
    assert prompts[0] == "exit"
    assert prompts[1].startswith("[Archie note:") and prompts[1].endswith("run it")
    assert prompts[2] == "more"
    assert [e.content for e in _log(home) if isinstance(e, UserMessage)] == [
        "exit",
        "run it",
        "more",
    ]


async def test_restart_kills_orphaned_tool_processes(home, tmp_path):
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("exit_tool")  # the fake exits once the tool is running
        pid = await _tool_pid(tmp_path)
        await _finish_restart(h)
        await _until(lambda: _pid_gone(pid))
    finally:
        await h.close()
    # kr42: the orphaned call still gets a result in the log.
    events = _log(home)
    calls = [e.tool_use_id for e in events if isinstance(e, ToolCall)]
    results = [(e.tool_use_id, e.content) for e in events if isinstance(e, ToolResult)]
    assert calls == ["tc_sleep"]
    assert results == [("tc_sleep", "Tool call ended without a result")]


def test_restarts_outside_the_window_are_forgotten(home, tmp_path, monkeypatch):
    """kr13: restarts older than RESTART_WINDOW_S no longer count towards the limit."""
    monkeypatch.setattr(kiro_harness, "RESTART_LIMIT", 1)
    h = _harness(home, tmp_path)
    now = time.monotonic()
    h._restarts.append(now - kiro_harness.RESTART_WINDOW_S - 1)
    assert h._can_restart()
    assert list(h._restarts) == []
    h._restarts.append(now - kiro_harness.RESTART_WINDOW_S + 60)
    assert not h._can_restart()


async def test_restart_reloads_the_switched_model(home, tmp_path):
    """kr87: after a switch_model, a restart sets that model again, not default_model."""
    h = _harness(home, tmp_path)
    await h.start()
    try:
        assert await h.switch_model("kiro/claude-sonnet-5.5") is None
        await h.handle_message("exit")
        await _finish_restart(h)
        assert not h.dead
    finally:
        await h.close()
    assert _config_sets_after_load(tmp_path)["model"] == "claude-sonnet-5.5"
    assert h.session.model_id == "kiro/claude-sonnet-5.5"


async def test_close_kills_kiros_whole_process_group(home, tmp_path, monkeypatch):
    """kr08: Kiro runs in its own process group, so close() also kills its children."""
    monkeypatch.setenv("FAKE_KIRO_SCENARIO", "spawn_child")
    h = _harness(home, tmp_path)
    await h.start()
    path = tmp_path / "gates" / "child.pid"
    child = int(await _until(lambda: path.exists() and path.read_text().strip()))
    try:
        assert os.getpgid(h.pid) == h.pid != os.getpgid(0)
        assert os.getpgid(child) == h.pid
    finally:
        await h.close()
    try:
        await _until(lambda: _pid_gone(child))
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)


async def _kill_kiro_while_idle(h: KiroHarness) -> None:
    """SIGKILL the Kiro process between turns and wait for the restart to finish."""
    pid = h.pid
    os.kill(pid, signal.SIGKILL)
    await _until(lambda: h._restart_job is not None and h.pid != pid)
    await _finish_restart(h)


async def test_an_exit_between_turns_adds_no_resume_note(home, tmp_path):
    """kr15: only a turn that Kiro's exit cut off gets the resume note."""
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await _kill_kiro_while_idle(h)
        assert not h.dead
        await h.handle_message("run it")
    finally:
        await h.close()
    prompts = [
        r["in"]["params"]["prompt"][0]["text"]
        for r in _record(tmp_path)
        if r.get("in", {}).get("method") == "session/prompt"
    ]
    assert prompts == ["run it"]


async def test_an_oom_kill_in_a_finished_turn_is_not_blamed_on_a_later_exit(
    home, tmp_path, oom_events
):
    """kr23: the OOM baseline is read again at turn end, so an idle exit counts no kills."""
    h = _harness(home, tmp_path)
    await h.start()
    seen: list = []
    original = h.event_bus.emit

    async def emit(event, target=None):
        if isinstance(event, ToolCall):  # a tool OOM during the turn; Kiro survives it
            oom_events.write_text("oom 0\noom_kill 6\n")
        seen.append(event)
        return await original(event, target)

    h.event_bus.emit = emit
    try:
        await h.handle_message("run it")
        await _kill_kiro_while_idle(h)
    finally:
        await h.close()
    exits = [f["msg"] for f in _frames(home) if f["dir"] == "exit"]
    assert exits[0] == {"code": -9, "oom_kills": 0}
    restarted = next(
        e for e in seen if isinstance(e, ErrorNotice) and e.kind == "backend_restarted"
    )
    assert restarted.message.startswith("Kiro backend stopped (exit code -9). Kiro was restarted")


async def test_a_model_switch_that_breaks_the_agent_kills_the_backend(home, tmp_path, monkeypatch):
    """kr31: switch_model checks the agent config again, like startup does."""
    monkeypatch.setenv("FAKE_KIRO_SCENARIO", "switch_collection")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        result = await h.switch_model("kiro/claude-sonnet-5.5")
        assert h.dead
    finally:
        await h.close()
    assert result == "Kiro contentCollection changed to 'enabled'; start a new session"
    assert h.session.model_id == "kiro/gpt-5.6-luna"


async def test_app_refuses_a_kiro_model_switch_during_a_turn(harness, tmp_path):
    """kr132: a switch_model command mid-turn is refused and changes nothing."""
    from archie_agent import app as app_module
    from archie_shared.commands import SwitchModelCommand

    seen = _capture(harness)
    harness._turn_active = True
    await app_module._handle_kiro_model_switch(
        harness, SwitchModelCommand(model_key="kiro/claude-sonnet-5.5"), object()
    )
    harness._turn_active = False
    assert [(e.kind, e.message) for e in seen if isinstance(e, ErrorNotice)] == [
        ("switch_during_turn", "Cannot switch model during active turn")
    ]
    assert harness.session.model_id == "kiro/gpt-5.6-luna"
    assert ("model", "claude-sonnet-5.5") not in _config_sets(tmp_path)


def test_the_stored_kiro_key_wins_over_the_environment(home, monkeypatch):
    """kr63: KIRO_API_KEY is only a fallback for a session with no stored key."""
    monkeypatch.setenv("KIRO_API_KEY", "env-key")
    assert kiro_harness.resolve_api_key() == SECRET


async def test_another_mcp_servers_status_is_ignored(harness):
    """kr68: only the archie server's status counts towards the tools being ready."""
    frame = {
        "method": "_kiro/mcp/status",
        "params": {"servers": [{"name": "other", "status": "failed"}]},
    }
    await harness._on_notification(frame, time.time())
    assert harness.mcp_status == {"name": "archie", "status": "connected"}


async def test_restart_limit_leaves_the_backend_dead(home, tmp_path, monkeypatch):
    monkeypatch.setattr(kiro_harness, "RESTART_LIMIT", 1)
    h = _harness(home, tmp_path)
    await h.start()
    seen = _capture(h)
    try:
        await h.handle_message("exit")
        await _finish_restart(h)
        assert not h.dead
        await h.handle_message("exit")
        await _until(
            lambda: any(isinstance(e, ErrorNotice) and e.kind == "backend_stopped" for e in seen)
        )
    finally:
        await h.close()
    assert h.dead and h._restart_job is not None


async def test_failed_restart_is_dead_and_later_messages_say_so(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_LOAD", "error")
    h = _harness(home, tmp_path)
    await h.start()
    seen = _capture(h)
    try:
        await h.handle_message("exit")
        await _finish_restart(h)
        assert h.dead
        stopped = next(
            e for e in seen if isinstance(e, ErrorNotice) and e.kind == "backend_stopped"
        )
        assert "restart failed" in stopped.message
        seen.clear()
        assert h.try_begin_turn()
        await h.handle_message("again")
    finally:
        await h.close()
    dead = next(e for e in seen if isinstance(e, ErrorNotice) and e.kind == "turn_error")
    assert "start a new session" in dead.message


async def test_dead_backend_reports_error_state(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_LOAD", "error")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        assert h.status_event().state == "idle"
        await h.handle_message("exit")
        await _finish_restart(h)
        assert h.dead
        assert h.status_event().state == "error"
    finally:
        await h.close()


async def test_message_during_restart_waits_then_runs(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_LOAD", "slow")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("exit")
        assert h._restart_job is not None and not h._restart_job.done()
        await h.handle_message("run it")  # parks in _await_restart, then runs
    finally:
        await h.close()
    events = _log(home)
    assert isinstance(events[-1], TurnComplete)
    assert any(isinstance(e, ToolResult) and "KIRO-OK" in e.content for e in events)


async def test_switch_model_during_restart_waits_then_switches(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_LOAD", "slow")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("exit")
        assert not h._restart_job.done()
        result = await h.switch_model("kiro/claude-sonnet-5.5")
    finally:
        await h.close()
    assert result is None
    assert h.session.model_id == "kiro/claude-sonnet-5.5"
    assert _config_sets_after_load(tmp_path).get("model") == "claude-sonnet-5.5"


async def test_interrupt_during_restart_wait_drops_the_message(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_LOAD", "slow")
    h = _harness(home, tmp_path)
    await h.start()
    seen = _capture(h)
    try:
        await h.handle_message("exit")
        turn = asyncio.create_task(h.handle_message("run it"))
        await _until(
            lambda: h.turn_active and h._restart_job is not None and not h._restart_job.done()
        )
        h.interrupt()
        await asyncio.wait_for(turn, 5)
    finally:
        await h.close()
    dropped = next(e for e in seen if isinstance(e, ErrorNotice) and e.kind == "turn_error")
    assert "wasn't sent" in dropped.message
    records = _record(tmp_path)
    prompts = [
        r["in"]["params"]["prompt"][0]["text"]
        for r in records
        if r.get("in", {}).get("method") == "session/prompt"
    ]
    assert prompts == ["exit"]
    assert not any(r.get("in", {}).get("method") == "session/cancel" for r in records)


async def test_fail_closed_does_not_restart(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_SCENARIO", "late_builtin")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("run it")
        await _until(lambda: h.dead)
    finally:
        await h.close()
    assert _methods(tmp_path).count("initialize") == 1


def _frames(home: Path) -> list[dict]:
    path = frame_log_path(home, "kirotest-01")
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def oom_events(tmp_path, monkeypatch) -> Path:
    """A ``memory.events`` stand-in that the fake's ``exit`` turn bumps (094).

    It starts at 5 kills, so only kills after the baseline count (kr80).
    """
    path = tmp_path / "memory.events"
    path.write_text("oom 0\noom_kill 5\n")
    monkeypatch.setattr(oom, "MEMORY_EVENTS", path)
    monkeypatch.setenv("FAKE_KIRO_OOM_FILE", str(path))
    return path


async def test_kiro_exit_during_oom_names_the_oom_killer(home, tmp_path, oom_events):
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("exit")
    finally:
        await h.close()
    error = _log(home)[-1]
    assert isinstance(error, TurnError)
    assert "Kiro backend stopped (exit code 3; the out-of-memory killer killed 1 process(es)" in (
        error.message
    )
    exits = [f["msg"] for f in _frames(home) if f["dir"] == "exit"]
    assert exits == [{"code": 3, "oom_kills": 1}]


async def test_kiro_exit_without_oom_kill_keeps_the_plain_reason(harness, home):
    await harness.handle_message("exit")
    error = _log(home)[-1]
    assert "exit code 3" in error.message and "out-of-memory" not in error.message
    exits = [f["msg"] for f in _frames(home) if f["dir"] == "exit"]
    assert exits == [{"code": 3, "oom_kills": 0}]


async def test_kiro_stderr_goes_to_the_frame_log(home, tmp_path):
    h = _harness(home, tmp_path)
    await h.start()
    await _until(lambda: "fake kiro: key [redacted]" in [f["msg"] for f in _frames(home)])
    await h.close()
    errs = [f["msg"] for f in _frames(home) if f["dir"] == "err"]
    assert "fake kiro: started" in errs and "[INFO] routine progress" in errs
    assert SECRET not in json.dumps(_frames(home))
    assert not any("ExperimentalWarning" in line for line in errs)


async def _compact(harness: KiroHarness) -> list:
    """Run ``/compact`` as ``app.py`` does and return every emitted event."""
    seen = _capture(harness)
    assert harness.try_begin_turn()
    await harness.run_manual_compaction()
    assert not harness.turn_active
    return seen


def _compact_requests(tmp_path: Path) -> list[dict]:
    return [
        r["in"]["params"]
        for r in _record(tmp_path)
        if r.get("in", {}).get("method") == "_kiro/session/compact"
    ]


async def test_compact_calls_kiro_and_records_a_manual_compaction(harness, home, tmp_path):
    """091 D4: /compact runs _kiro/session/compact and logs a manual compaction."""
    await harness.handle_message("run it")
    seen = await _compact(harness)
    assert _compact_requests(tmp_path) == [{"sessionId": "sess_fake"}]
    start, complete = [e for e in _log(home) if isinstance(e, CompactionStart | CompactionComplete)]
    assert (start.reason, start.tokens_before, start.model_key, start.turn) == (
        "manual",
        0,
        "kiro/gpt-5.6-luna",
        1,
    )
    assert (complete.status, complete.request_id, complete.error) == (
        "success",
        start.request_id,
        None,
    )
    assert (complete.tokens_after, complete.cost_saved_usd) == (None, 0.0)
    assert complete.summary == "## Overview\nFake Kiro summary."
    states = [e.state for e in seen if isinstance(e, SessionStatus)]
    assert states[0] == "working" and states[-1] == "idle"


@pytest.mark.parametrize(
    ("variant", "error"),
    [
        ("busy", "Kiro did not compact: a turn or compaction is in progress"),
        ("error", "Kiro compaction failed: no summary"),
    ],
)
async def test_compact_failures_end_as_failed_compactions(
    home, tmp_path, monkeypatch, variant, error
):
    monkeypatch.setenv("FAKE_KIRO_COMPACT", variant)
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("run it")
        await _compact(h)
    finally:
        await h.close()
    (complete,) = [e for e in _log(home) if isinstance(e, CompactionComplete)]
    assert (complete.status, complete.error, complete.summary) == ("failure", error, None)


async def test_compact_before_any_turn_sends_nothing(harness, home, tmp_path):
    seen = await _compact(harness)
    assert [(e.kind, e.message) for e in seen if isinstance(e, ErrorNotice)] == [
        ("manual_compaction_failed", "Nothing to compact")
    ]
    assert _compact_requests(tmp_path) == []
    assert not any(isinstance(e, CompactionStart) for e in _safe_log(home))


async def test_compact_on_a_dead_backend_is_refused(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_LOAD", "error")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("exit")  # the restart fails to reload → dead
        await _finish_restart(h)
        assert h.dead
        seen = await _compact(h)
    finally:
        await h.close()
    notice = next(e for e in seen if isinstance(e, ErrorNotice))
    assert notice.kind == "manual_compaction_failed" and "start a new session" in notice.message
    assert _compact_requests(tmp_path) == []


async def test_interrupt_during_compaction_sends_no_cancel(home, tmp_path, monkeypatch):
    """091 D5: Kiro can't cancel a compaction, so interrupt only says so."""
    monkeypatch.setenv("FAKE_KIRO_COMPACT", "slow")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("run it")
        seen = _capture(h)
        assert h.try_begin_turn()
        turn = asyncio.create_task(h.run_manual_compaction())
        deadline = time.monotonic() + 5
        while not _compact_requests(tmp_path) and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        h.interrupt()
        await turn
    finally:
        await h.close()
    methods = [r.get("in", {}).get("method") for r in _record(tmp_path)]
    assert "session/cancel" not in methods
    assert [e.kind for e in seen if isinstance(e, ErrorNotice)] == ["compaction_not_cancellable"]
    (complete,) = [e for e in _log(home) if isinstance(e, CompactionComplete)]
    assert complete.status == "success"


async def test_automatic_compaction_is_logged_and_hides_the_placeholder(harness, home):
    """091 D7/D8: a mid-turn Kiro compaction is a threshold compaction; 20 % never shows."""
    seen = _capture(harness)
    await harness.handle_message("autocompact")
    events = _log(home)
    (start,) = [e for e in events if isinstance(e, CompactionStart)]
    (complete,) = [e for e in events if isinstance(e, CompactionComplete)]
    assert (start.reason, complete.status, complete.summary) == (
        "threshold",
        "success",
        "## Overview\nAuto summary.",
    )
    assert [e.content for e in events if isinstance(e, AssistantMessage)] == ["Answer.", "Ready."]
    pcts = [e.context_pct for e in seen if isinstance(e, SessionStatus)]
    assert 20.0 not in pcts and 4.2 in pcts
    assert isinstance(events[-1], TurnComplete)


async def test_failed_automatic_compaction_is_logged(harness, home):
    await harness.handle_message("autocompact_fail")
    (complete,) = [e for e in _log(home) if isinstance(e, CompactionComplete)]
    assert (complete.status, complete.error) == ("failure", "Kiro compaction failed: error")


async def _until(predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met in time")


def _open_gate(tmp_path: Path, name: str) -> None:
    """Let the fake run a step it holds until the test says so (``wait_gate``)."""
    (tmp_path / "gates" / f"{name}.go").touch()


async def _tool_pid(tmp_path: Path) -> int:
    """The pid the fake's ``sleep 30`` tool wrote, once it has (``tool_pid_command``)."""
    path = tmp_path / "gates" / "tool.pid"
    text = await _until(lambda: path.exists() and path.read_text().strip())
    return int(text)


def _pid_gone(pid: int) -> bool:
    """True once ``pid`` has exited (a zombie counts as gone)."""
    proc = Path(f"/proc/{pid}/stat")
    if Path("/proc/self").exists():
        try:
            return proc.read_text().rsplit(")", 1)[1].split()[0] == "Z"
        except FileNotFoundError:
            return True
    import subprocess

    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()
    return not state or state.startswith("Z")


def _recorded(tmp_path: Path, key: str):
    return next((r[key] for r in _record(tmp_path) if key in r), None)


async def _served_tools(url: str) -> set[str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(url) as (read, write, _), ClientSession(read, write) as s:
        await s.initialize()
        return {t.name for t in (await s.list_tools()).tools}


async def test_question_tool_is_root_only(harness, tmp_path):
    """091 D11: the root agent gets every Archie tool; the worker lists all but question."""
    served = await _served_tools(harness.mcp_url)
    assert {"question", "shell", "exec"} <= served and not served & {"skill", "subagent"}
    agents = tmp_path / "kiro" / "agents"
    root = json.loads((agents / "archie.json").read_text())
    assert "@archie" in root["tools"]
    for tier in ("light", "standard", "deep"):
        worker = json.loads((agents / f"archie-worker-{tier}.json").read_text())
        assert "@archie/question" not in worker["tools"]
        assert set(worker["tools"]) == {f"@archie/{n}" for n in served - {"question"}}


async def test_tier_workers_are_pinned_to_the_configured_models(harness, tmp_path):
    """095 D10: one worker per tier, each with the agent.subagents.kiro model."""
    agents = tmp_path / "kiro" / "agents"
    models = {
        tier: json.loads((agents / f"archie-worker-{tier}.json").read_text())["model"]
        for tier in ("light", "standard", "deep")
    }
    assert models == {
        "light": "gpt-5.6-luna",
        "standard": "claude-sonnet-5.5",
        "deep": "claude-opus-5.5",
    }
    assert not (agents / "archie-worker.json").exists()


async def test_startup_fails_when_kiro_does_not_offer_a_tier_model(home, tmp_path):
    """095 D11: a tier model Kiro doesn't offer stops the session, like default_model."""
    config = NexusConfig(
        agent=AgentConfig(subagents=SubagentsConfig(kiro=KiroSubagentTiers(light="gpt-9")))
    )
    h = KiroHarness(
        config,
        session_id="kirotest-01",
        log_dir=home / "sessions",
        tool_policy=LiveToolPolicy.static(None),
        kiro_home=tmp_path / "kiro",
        command=[sys.executable, str(FAKE)],
        workspace=str(tmp_path),
        startup_timeout=5.0,
    )
    with pytest.raises(KiroStartupError, match="does not offer agent.subagents.kiro.light 'gpt-9'"):
        await h.start()
    await h.close()


async def test_question_blocks_until_answered(harness, home):
    """091 D9: a Kiro question waits for the answer and shows as live state."""
    seen = _capture(harness)
    turn = asyncio.create_task(harness.handle_message("question"))
    pending = await _until(lambda: harness.pending_question)
    assert [o.label for o in pending.options] == ["Blue", "Red"]  # recommended first
    status = harness.status_event()
    assert (status.state, status.question) == ("blocked", pending)
    wrong = harness.answer_question(AnswerCommand(question_id="nope", option=0))
    assert wrong.kind == "question_not_pending"
    assert harness.answer_question(AnswerCommand(question_id=pending.id, option=0)) is None
    await turn
    events = _log(home)
    call = next(e for e in events if isinstance(e, ToolCall))
    result = next(e for e in events if isinstance(e, ToolResult))
    assert call.name == "question" and result.content == "User selected option 1: Blue"
    assert isinstance(events[-1], TurnComplete)
    statuses = [e for e in seen if isinstance(e, SessionStatus)]
    assert any(s.state == "blocked" and s.question == pending for s in statuses)
    assert (statuses[-1].state, statuses[-1].question) == ("idle", None)


async def test_interrupt_clears_a_pending_question(harness, home, tmp_path):
    """091 D10: Kiro doesn't cancel the MCP call, so the harness ends the wait."""
    seen = _capture(harness)
    turn = asyncio.create_task(harness.handle_message("question"))
    await _until(lambda: harness.pending_question)
    harness.interrupt()
    await turn
    assert isinstance(_log(home)[-1], TurnInterrupted)
    assert harness.pending_question is None
    last = [e for e in seen if isinstance(e, SessionStatus)][-1]
    assert (last.state, last.question) == ("idle", None)
    late = await _until(lambda: _recorded(tmp_path, "question_after_cancel"))
    assert late == "Error: the turn ended before an answer"
    await harness.handle_message("run it")
    assert isinstance(_log(home)[-1], TurnComplete)


async def test_a_second_question_does_not_cancel_the_first(harness, home, tmp_path):
    """Only a failed question call clears the wait; a rejected second call doesn't."""
    turn = asyncio.create_task(harness.handle_message("question_twice"))
    first = await _until(lambda: harness.pending_question)
    _open_gate(tmp_path, "question_twice")  # the second call starts only now
    await _until(lambda: sum(isinstance(e, ToolResult) for e in _safe_log(home)) == 1)
    assert harness.pending_question == first
    assert harness.answer_question(AnswerCommand(question_id=first.id, option=0)) is None
    await turn
    results = sorted(e.content for e in _log(home) if isinstance(e, ToolResult))
    assert results == ["Error: another question is already waiting", "User selected option 1: Blue"]


async def test_each_kiro_question_gets_a_new_id(harness):
    """kr73: a stale answer to an earlier question can't resolve a later one."""
    first = asyncio.create_task(_mcp_text(harness, QUESTION_A))
    one = await _until(lambda: harness.pending_question)
    assert harness.answer_question(AnswerCommand(question_id=one.id, option=0)) is None
    assert await asyncio.wait_for(first, 5) == "User selected option 1: Red"
    second = asyncio.create_task(_mcp_text(harness, QUESTION_A))
    two = await _until(lambda: harness.pending_question)
    assert two.id != one.id
    stale = harness.answer_question(AnswerCommand(question_id=one.id, option=1))
    assert stale.kind == "question_not_pending"
    assert harness.pending_question == two
    assert harness.answer_question(AnswerCommand(question_id=two.id, option=1)) is None
    assert await asyncio.wait_for(second, 5) == "User selected option 2: Blue"


async def test_question_call_failed_by_kiro_clears_it(harness, home, tmp_path):
    """091 D10: a question tool call Kiro ends (a timeout) doesn't leave a stale question."""
    turn = asyncio.create_task(harness.handle_message("question_fail"))
    await _until(lambda: harness.pending_question)
    _open_gate(tmp_path, "question_fail")
    await asyncio.wait_for(turn, 10)
    assert harness.pending_question is None
    late = _recorded(tmp_path, "question_after_fail")
    assert late == "Error: Kiro ended the question tool call before an answer"
    result = next(e for e in _log(home) if isinstance(e, ToolResult))
    assert result.is_error


ABANDONED = "Error: Kiro ended the question tool call before an answer"
QUESTION_A = {"question": "Which colour?", "options": [{"label": "Red"}, {"label": "Blue"}]}
QUESTION_B = {"question": "Which size?", "options": [{"label": "S"}, {"label": "L"}]}


def _question_update(call_id: str, status: str, raw: dict | None = None) -> dict:
    """A ``tool_call`` (with ``raw``) or a bare ``failed`` update for ``@archie/question``."""
    update: dict = {
        "sessionUpdate": "tool_call" if status == "pending" else "tool_call_update",
        "toolCallId": call_id,
        "status": status,
    }
    if status == "pending":
        update.update(title="@archie/question", kind="other", rawInput=raw)
    else:
        update["rawOutput"] = "This tool was interrupted before it reported a result."
    return {"method": "session/update", "params": {"sessionId": "sess_fake", "update": update}}


def _in_turn(harness: KiroHarness) -> None:
    """Put the harness in a turn, as ``_run_turn`` does, so frames reach a translator."""
    from archie_agent.kiro.translate import TurnTranslator

    harness._turn_active = True
    harness._translator = TurnTranslator(harness.log_path, harness.session.model_id, 1)


async def _mcp_text(harness: KiroHarness, arguments: dict) -> str:
    result = await harness._mcp.call("question", dict(arguments))
    return result.content[0].text


async def test_question_failed_before_it_registers_ends_at_once(harness):
    """K0: Kiro fails the call before the MCP request arrives; the late ask doesn't wait."""
    _in_turn(harness)
    await harness._on_notification(_question_update("tc_q", "pending", QUESTION_A), time.time())
    await harness._on_notification(_question_update("tc_q", "failed"), time.time())
    assert harness.pending_question is None
    assert await asyncio.wait_for(_mcp_text(harness, QUESTION_A), 5) == ABANDONED
    assert harness.pending_question is None
    # The tombstone is used up: the next identical question waits for an answer.
    call = asyncio.create_task(_mcp_text(harness, QUESTION_A))
    pending = await _until(lambda: harness.pending_question)
    assert harness.answer_question(AnswerCommand(question_id=pending.id, option=1)) is None
    assert await asyncio.wait_for(call, 5) == "User selected option 2: Blue"


async def test_a_failed_call_for_another_question_leaves_the_pending_one(harness):
    """K0: with question A waiting, Kiro failing B (not yet registered) only abandons B."""
    _in_turn(harness)
    await harness._on_notification(_question_update("tc_a", "pending", QUESTION_A), time.time())
    first = asyncio.create_task(_mcp_text(harness, QUESTION_A))
    pending = await _until(lambda: harness.pending_question)
    await harness._on_notification(_question_update("tc_b", "pending", QUESTION_B), time.time())
    await harness._on_notification(_question_update("tc_b", "failed"), time.time())
    assert harness.pending_question == pending
    assert await asyncio.wait_for(_mcp_text(harness, QUESTION_B), 5) == ABANDONED
    assert harness.pending_question == pending
    assert harness.answer_question(AnswerCommand(question_id=pending.id, option=0)) is None
    assert await asyncio.wait_for(first, 5) == "User selected option 1: Red"


async def test_a_failed_registered_question_is_cancelled(harness):
    """kr26: Kiro failing the call of the waiting question ends the wait at once."""
    _in_turn(harness)
    await harness._on_notification(_question_update("tc_q", "pending", QUESTION_A), time.time())
    call = asyncio.create_task(_mcp_text(harness, QUESTION_A))
    await _until(lambda: harness.pending_question)
    await harness._on_notification(_question_update("tc_q", "failed"), time.time())
    assert harness.pending_question is None
    assert await asyncio.wait_for(call, 5) == ABANDONED


async def test_an_abandoned_question_does_not_reach_the_next_turn(harness):
    """K0: a tombstone left at turn end never abandons a later turn's question."""
    _in_turn(harness)
    await harness._on_notification(_question_update("tc_q", "pending", QUESTION_A), time.time())
    await harness._on_notification(_question_update("tc_q", "failed"), time.time())
    harness._turn_active = False
    await asyncio.wait_for(harness.handle_message("run it"), 10)
    call = asyncio.create_task(_mcp_text(harness, QUESTION_A))
    pending = await _until(lambda: harness.pending_question)
    assert harness.answer_question(AnswerCommand(question_id=pending.id, text="Green")) is None
    assert await asyncio.wait_for(call, 5) == "User answered: Green"


async def test_question_failed_by_kiro_before_the_mcp_call(harness, home, tmp_path):
    """K0 end to end: Kiro fails the call, then its MCP request arrives."""
    seen = _capture(harness)
    turn = asyncio.create_task(harness.handle_message("question_early_fail"))
    await _until(lambda: harness._abandoned)  # the harness has seen the failure
    _open_gate(tmp_path, "question_early_fail")  # only now does the MCP call start
    await asyncio.wait_for(turn, 10)
    assert _recorded(tmp_path, "question_after_fail") == ABANDONED
    assert not any(isinstance(e, SessionStatus) and e.state == "blocked" for e in seen)
    assert isinstance(_log(home)[-1], TurnComplete)
    assert not harness._abandoned


async def test_question_left_open_at_turn_end_is_cleared(harness, tmp_path):
    """kr25: Kiro ends the turn without the MCP result; the turn end clears the question."""
    seen = _capture(harness)
    turn = asyncio.create_task(harness.handle_message("question_end"))
    await _until(lambda: harness.pending_question)
    _open_gate(tmp_path, "question_end")
    await asyncio.wait_for(turn, 10)
    assert harness.pending_question is None
    last = [e for e in seen if isinstance(e, SessionStatus)][-1]
    assert (last.state, last.question) == ("idle", None)
    late = await _until(lambda: _recorded(tmp_path, "question_after_end"))
    assert late == "Error: the turn ended before an answer"


async def test_compaction_cancelled_by_shutdown_still_completes(home, tmp_path, monkeypatch):
    """Every compaction_start gets a compaction_complete, even when the turn is cancelled."""
    monkeypatch.setenv("FAKE_KIRO_COMPACT", "slow")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("run it")
        assert h.try_begin_turn()
        turn = asyncio.create_task(h.run_manual_compaction())
        await _until(lambda: _compact_requests(tmp_path))
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
    finally:
        await h.close()
    (complete,) = [e for e in _log(home) if isinstance(e, CompactionComplete)]
    assert (complete.status, complete.error) == (
        "interrupted",
        "The session stopped during the compaction",
    )
    assert not h.turn_active


async def test_switch_model(harness, tmp_path):
    assert await harness.switch_model("bedrock-anthropic.claude-sonnet-4-6") is not None
    assert await harness.switch_model("kiro/claude-sonnet-5.5") is None
    assert harness.session.model_id == "kiro/claude-sonnet-5.5"
    sets = [
        r["in"]["params"]
        for r in _record(tmp_path)
        if r.get("in", {}).get("method") == "session/set_config_option"
    ]
    assert sets[-1]["configId"] == "model" and sets[-1]["value"] == "claude-sonnet-5.5"


async def test_close_kills_kiro_and_mcp(home, tmp_path):
    h = _harness(home, tmp_path)
    await h.start()
    pid = h.pid
    url = h.mcp_url
    await h.close()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    port = int(url.rsplit(":", 1)[1].split("/")[0])
    with pytest.raises(OSError):
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()


async def test_missing_key_fails_startup(home, tmp_path):
    credential_store(home).delete("kiro")
    h = _harness(home, tmp_path)
    with pytest.raises(KiroStartupError, match="No Kiro API key") as raised:
        await h.start()
    assert "Settings › Providers" in str(raised.value)
    assert "credentials.yaml" not in str(raised.value)
    await h.close()


async def test_app_lifespan_on_kiro(home, tmp_path, monkeypatch):
    """D19: invalid global.model doesn't block Kiro; hooks run; model_key is kiro/<default>."""
    from unittest.mock import patch

    from archie_agent import app as app_module

    (home / "config.yaml").write_text(yaml.safe_dump({"global": {"model": "no-such-model"}}))
    monkeypatch.setenv("ARCHIE_BACKEND", "kiro")
    monkeypatch.setenv("ARCHIE_SESSION_ID", "kirotest-01")
    hooks: list = []
    real = app_module.KiroHarness

    def make(config, **kwargs):
        kwargs.update(kiro_home=tmp_path / "kiro", command=[sys.executable, str(FAKE)])
        kwargs["workspace"] = str(tmp_path)
        return real(config, **kwargs)

    with (
        patch.object(app_module, "run_startup_hooks", lambda *a, **k: hooks.append(k)),
        patch.object(app_module, "KiroHarness", make),
    ):
        async with app_module.lifespan(app_module.app):
            agent = app_module._agent
            assert isinstance(agent, real)
            pid = agent.pid
    assert len(hooks) == 1
    first = _log(home)[0]
    assert first.model_key == "kiro/gpt-5.6-luna"
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    app_module._agent = None


async def test_app_shutdown_on_kiro_interrupts_the_turn(home, tmp_path, monkeypatch):
    """kr131: a turn running at shutdown is interrupted and logs its end before Kiro stops."""
    from unittest.mock import patch

    from archie_agent import app as app_module

    monkeypatch.setenv("ARCHIE_BACKEND", "kiro")
    monkeypatch.setenv("ARCHIE_SESSION_ID", "kirotest-01")
    real = app_module.KiroHarness

    def make(config, **kwargs):
        kwargs.update(kiro_home=tmp_path / "kiro", command=[sys.executable, str(FAKE)])
        kwargs["workspace"] = str(tmp_path)
        return real(config, **kwargs)

    with (
        patch.object(app_module, "run_startup_hooks", lambda *a, **k: None),
        patch.object(app_module, "KiroHarness", make),
    ):
        async with app_module.lifespan(app_module.app):
            agent = app_module._agent
            assert agent.try_begin_turn()
            turn = asyncio.create_task(agent.handle_message("sleep"))
            monkeypatch.setattr(app_module, "_active_turns", {turn})
            await _tool_pid(tmp_path)  # the turn is running a tool
        await asyncio.wait_for(turn, 5)
    app_module._agent = None
    terminal = [e for e in _log(home) if isinstance(e, TurnComplete | TurnError | TurnInterrupted)]
    assert [type(e) for e in terminal] == [TurnInterrupted]


async def test_app_lifespan_unknown_backend_exits(monkeypatch):
    from archie_agent import app as app_module

    monkeypatch.setenv("ARCHIE_BACKEND", "bogus")
    with pytest.raises(SystemExit) as exc:
        async with app_module.lifespan(app_module.app):
            pass
    assert exc.value.code == 1


async def test_app_lifespan_startup_failure_writes_error_file(home, tmp_path, monkeypatch):
    from archie_agent import app as app_module

    credential_store(home).delete("kiro")
    monkeypatch.setenv("ARCHIE_BACKEND", "kiro")
    monkeypatch.setenv("ARCHIE_SESSION_ID", "kirotest-01")
    from unittest.mock import patch

    real = app_module.KiroHarness

    def make(config, **kwargs):
        kwargs.update(kiro_home=tmp_path / "kiro", command=[sys.executable, str(FAKE)])
        return real(config, **kwargs)

    with (
        patch.object(app_module, "run_startup_hooks", lambda *a, **k: None),
        patch.object(app_module, "KiroHarness", make),
        pytest.raises(SystemExit) as exc,
    ):
        async with app_module.lifespan(app_module.app):
            pass
    assert exc.value.code == 1
    reason = (home / "logs" / "kiro" / "kirotest-01.startup-error").read_text()
    assert "No Kiro API key" in reason


@pytest.mark.parametrize(
    ("scenario", "reason"),
    [
        ("config_error", "agent config error"),
        ("wrong_mode", "Kiro mode is 'vibe'"),
        ("builtin_tag", "built-in tools shell"),
        ("sticky_collection", "contentCollection is 'enabled'"),
        ("autopilot_off", "autopilot is 'off'"),
        ("no_model", "does not offer model 'gpt-5.6-luna'"),
        ("mcp_failed", "archie MCP server is connecting"),
        ("no_archie_tools", "archie MCP server is connected; no Archie tools advertised"),
        ("exit_on_start", "Kiro backend stopped (exit code 7)"),
        ("hang", "timed out"),
    ],
)
async def test_startup_check_fails_closed(home, tmp_path, monkeypatch, scenario, reason):
    monkeypatch.setenv("FAKE_KIRO_SCENARIO", scenario)
    h = _harness(home, tmp_path, startup_timeout=2.0)
    started = time.monotonic()
    with pytest.raises(KiroStartupError) as exc:
        await h.start()
    assert time.monotonic() - started < 4
    assert reason in str(exc.value)
    await h.close()


async def test_builtin_tag_after_startup_kills_backend(home, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KIRO_SCENARIO", "late_builtin")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await asyncio.wait_for(h.handle_message("run it"), 10)
        assert h.dead
        events = _log(home)
        assert isinstance(events[-1], TurnError)
        assert "Kiro backend stopped" in events[-1].message
    finally:
        await h.close()


def _skill(root: Path, name: str) -> Path:
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: {name}\ndescription: {name} skill\n---\nBody\n")
    return path


async def test_agent_file_lists_skills_of_enabled_plugins_only(home, tmp_path, monkeypatch):
    plugins = tmp_path / "plugins"
    for plugin in ("enabledp", "disabledp"):
        (plugins / plugin).mkdir(parents=True)
        (plugins / plugin / "plugin.yaml").write_text(f"name: {plugin}\n")
        _skill(plugins / plugin / "skills", f"{plugin}-skill")
    persona = tmp_path / "persona"
    persona_skill = _skill(persona / "skills", "persona-skill")
    (persona / "prompts").mkdir()
    from archie_shared.config import persona_dir

    for prompt in (persona_dir() / "prompts").glob("*.md"):
        (persona / "prompts" / prompt.name).write_text(prompt.read_text())
    monkeypatch.setenv("ARCHIE_PLUGINS_DIR", str(plugins))
    monkeypatch.setenv("ARCHIE_PERSONA_DIR", str(persona))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    # No kiro credential is stored here; the env fallback supplies the key.
    monkeypatch.setenv("KIRO_API_KEY", SECRET)
    h = KiroHarness(
        NexusConfig(),
        session_id="kirotest-01",
        log_dir=home / "sessions",
        tool_policy=LiveToolPolicy({}, loader=None, enabled=["enabledp"]),
        kiro_home=tmp_path / "kiro",
        command=[sys.executable, str(FAKE)],
        workspace=str(tmp_path),
    )
    await h.start()
    await h.close()
    agent = json.loads((tmp_path / "kiro" / "agents" / "archie.json").read_text())
    assert sorted(agent["resources"]) == sorted(
        [
            f"skill://{persona_skill}",
            f"skill://{plugins / 'enabledp' / 'skills' / 'enabledp-skill' / 'SKILL.md'}",
        ]
    )


def _config_sets(tmp_path: Path) -> list[tuple[str, str]]:
    return [
        (r["in"]["params"]["configId"], r["in"]["params"]["value"])
        for r in _record(tmp_path)
        if r.get("in", {}).get("method") == "session/set_config_option"
    ]


def _kiro_config(**kiro) -> NexusConfig:
    import msgspec

    return msgspec.convert({"kiro": kiro}, NexusConfig)


async def test_effort_applied_when_model_offers_it(home, tmp_path):
    h = _harness(home, tmp_path)
    h._kiro = _kiro_config(default_model="claude-sonnet-5.5", effort="low").kiro
    h.session.model_id = "kiro/claude-sonnet-5.5"
    await h.start()
    await h.close()
    assert _config_sets(tmp_path)[-2:] == [("model", "claude-sonnet-5.5"), ("effortLevel", "low")]


async def test_effort_unsupported_level_warns_and_keeps_default(home, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    h = _harness(home, tmp_path)
    h._kiro = _kiro_config(effort="max").kiro  # gpt-5.6-luna offers no effort in the fake
    await h.start()
    await h.close()
    assert "effortLevel" not in [c for c, _ in _config_sets(tmp_path)]
    assert "does not offer effort 'max'" in caplog.text


async def test_effort_unset_sends_nothing(harness, tmp_path):
    assert "effortLevel" not in [c for c, _ in _config_sets(tmp_path)]


async def test_switch_model_reapplies_effort(home, tmp_path):
    h = _harness(home, tmp_path)
    h._kiro = _kiro_config(effort="high").kiro
    await h.start()
    try:
        assert await h.switch_model("kiro/claude-opus-5.5") is None
    finally:
        await h.close()
    assert _config_sets(tmp_path)[-2:] == [("model", "claude-opus-5.5"), ("effortLevel", "high")]


async def test_switch_model_rejects_model_outside_allowlist(home, tmp_path):
    h = _harness(home, tmp_path)
    h._kiro = _kiro_config(models=["gpt-5.6-luna"]).kiro
    await h.start()
    try:
        assert await h.switch_model("kiro/claude-opus-5.5") == "Unknown model: kiro/claude-opus-5.5"
        assert h.session.model_id == "kiro/gpt-5.6-luna"
    finally:
        await h.close()


async def test_app_model_switch_routes_to_kiro(harness, monkeypatch):
    from archie_agent import app as app_module
    from archie_shared.commands import SwitchModelCommand
    from archie_shared.events import SessionStatus

    seen: list = []
    original = harness.event_bus.emit

    async def capture(event, target=None):
        seen.append(event)
        return await original(event, target)

    harness.event_bus.emit = capture
    monkeypatch.setattr(app_module, "_agent", harness)
    monkeypatch.setattr(app_module, "_catalog", {})
    monkeypatch.setattr(app_module, "_config", NexusConfig())
    websocket = object()
    await app_module._handle_model_switch(SwitchModelCommand(model_key="bedrock-x"), websocket)
    assert [(e.kind, e.message) for e in seen if isinstance(e, ErrorNotice)] == [
        ("unknown_model", "Unknown model: bedrock-x")
    ]
    await app_module._handle_model_switch(
        SwitchModelCommand(model_key="kiro/claude-sonnet-5.5"), websocket
    )
    assert seen[-1].__class__ is SessionStatus
    assert seen[-1].model_key == "kiro/claude-sonnet-5.5"


async def test_content_collection_reenabled_after_startup_kills_backend(
    home, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_KIRO_SCENARIO", "late_collection")
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await asyncio.wait_for(h.handle_message("run it"), 10)
        assert h.dead
        assert isinstance(_log(home)[-1], TurnError)
    finally:
        await h.close()


async def test_close_during_exit_still_fails_pending_request(home, tmp_path):
    """close() racing the reader's EOF handling must still fail outstanding requests."""
    h = _harness(home, tmp_path)
    await h.start()
    pending = asyncio.ensure_future(
        h._acp.request(
            "session/prompt",
            {"sessionId": "sess_fake", "prompt": [{"type": "text", "text": "hang"}]},
        )
    )
    await asyncio.sleep(0.05)
    await h._acp.close()
    with pytest.raises(Exception, match="Kiro backend stopped"):
        await asyncio.wait_for(pending, 2)
    assert h._exit_reason is not None  # the reader's EOF ran _on_exit
    await _finish_restart(h)
    await h.close()


async def test_lifespan_reports_unexpected_startup_error(home, tmp_path, monkeypatch):
    from unittest.mock import patch

    from archie_agent import app as app_module

    monkeypatch.setenv("ARCHIE_BACKEND", "kiro")
    monkeypatch.setenv("ARCHIE_SESSION_ID", "kirotest-01")
    real = app_module.KiroHarness

    def make(config, **kwargs):
        kwargs.update(kiro_home=tmp_path / "kiro", command=[sys.executable, str(FAKE)])
        harness = real(config, **kwargs)

        async def boom():
            harness._api_key = SECRET
            raise OSError(f"disk full near {SECRET}")

        harness.start = boom
        return harness

    with (
        patch.object(app_module, "run_startup_hooks", lambda *a, **k: None),
        patch.object(app_module, "KiroHarness", make),
        pytest.raises(SystemExit),
    ):
        async with app_module.lifespan(app_module.app):
            pass
    reason = (home / "logs" / "kiro" / "kirotest-01.startup-error").read_text()
    assert reason.startswith("OSError: disk full near [redacted]")
    assert SECRET not in reason


async def test_a_plugin_command_reaches_kiro_expanded_and_is_logged_as_typed(home, tmp_path):
    h = _harness(home, tmp_path)
    await h.start()
    try:
        await h.handle_message("/task write the report")
        await h.handle_message("/tasks write the report")
    finally:
        await h.close()
    prompts = [
        r["in"]["params"]["prompt"][0]["text"]
        for r in _record(tmp_path)
        if r.get("in", {}).get("method") == "session/prompt"
    ]
    assert prompts == [
        "The user ran the `/task` command. Load the `task` skill and follow it with this "
        "request, verbatim:\n\nwrite the report",
        "/tasks write the report",
    ]
    assert [e.content for e in _log(home) if isinstance(e, UserMessage)] == [
        "/task write the report",
        "/tasks write the report",
    ]
