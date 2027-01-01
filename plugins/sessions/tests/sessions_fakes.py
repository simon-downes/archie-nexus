"""Session log writer and plugin context fixtures for the sessions plugin tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from archie_agent.exec.plugin import install_context
from archie_agent.exec.plugin_testing import make_plugin_context
from archie_shared.events import (
    AssistantMessage,
    AssistantReasoning,
    CompactionComplete,
    CompactionStart,
    LLMRequest,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnError,
    UserMessage,
)
from archie_shared.session.log import SessionLog

CURRENT_ID = "proj-01kx77jkz8"


class Logs:
    """Builds canonical events and writes them to ``<home>/sessions/<id>.jsonl``."""

    def __init__(self, home: Path) -> None:
        self.dir = home / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._n = 0

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n:05d}"

    def write(self, session_id: str, events) -> Path:
        log = SessionLog(self.dir / f"{session_id}.jsonl")
        for event in events:
            log.append(event)
        return log.path

    def user(self, content, *, turn=1, scope=None, index=None):
        return UserMessage(
            id=self._id("um"), turn=turn, scope=scope, content=content, subagent_index=index
        )

    def assistant(self, content, *, turn=1, iteration=1, request_id="r1", scope=None, index=None):
        return AssistantMessage(
            id=self._id("am"),
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id=request_id,
            content=content,
            interrupted=False,
            subagent_index=index,
        )

    def reasoning(self, content, *, turn=1, iteration=1, request_id="r1"):
        return AssistantReasoning(
            id=self._id("ar"),
            turn=turn,
            iteration=iteration,
            scope=None,
            request_id=request_id,
            index=0,
            content=content,
            interrupted=False,
            subagent_index=None,
        )

    def llm(self, *, turn=1, iteration=1, scope=None, index=None, cost_usd=0.01, model="m1"):
        return LLMRequest(
            id=self._id("lr"),
            scope=scope,
            turn=turn,
            iteration=iteration,
            model_key=model,
            sent_at="2026-07-01T10:00:00+00:00",
            duration_ms=100,
            status="completed",
            input_tokens=10,
            output_tokens=5,
            cache_read_tokens=0,
            cache_write_tokens=0,
            context_tokens=100,
            cost_usd=cost_usd,
            stop_reason=None,
            error=None,
            subagent_index=index,
            purpose="conversation",
        )

    def tool(
        self,
        name,
        tool_input,
        result,
        *,
        turn=1,
        iteration=1,
        is_error=False,
        scope=None,
        index=None,
        tool_use_id=None,
    ):
        """A tool_call / tool_result pair."""
        tool_use_id = tool_use_id or self._id("tu")
        call = ToolCall(
            id=self._id("tc"),
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id="r1",
            tool_use_id=tool_use_id,
            name=name,
            input=tool_input,
            subagent_index=index,
        )
        done = ToolResult(
            id=self._id("tr"),
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id="r1",
            tool_use_id=tool_use_id,
            content=result,
            is_error=is_error,
            duration_ms=5,
            result_lines=len(result.splitlines()),
            result_bytes=len(result.encode()),
            subagent_index=index,
        )
        return [call, done]

    def done(self, *, turn=1, scope=None, index=None):
        return TurnComplete(
            id=self._id("tk"), turn=turn, scope=scope, stop_reason="end_turn", subagent_index=index
        )

    def failed(self, message, *, turn=1):
        return TurnError(
            id=self._id("te"), turn=turn, scope=None, message=message, subagent_index=None
        )

    def compaction(self, *, turn=1):
        start = CompactionStart(
            id=self._id("cs"),
            turn=turn,
            iteration=1,
            scope=None,
            request_id="cmp1",
            reason="threshold",
            tokens_before=200_000,
            estimated_next_request_cost_usd=0.5,
            model_key="m1",
            sent_at="2026-07-01T10:05:00+00:00",
        )
        complete = CompactionComplete(
            id=self._id("cc"),
            turn=turn,
            iteration=1,
            scope=None,
            request_id="cmp1",
            reason="threshold",
            status="success",
            tokens_before=200_000,
            tokens_after=20_000,
            cost_saved_usd=0.25,
            duration_ms=900,
            error=None,
            summary=None,
        )
        return [start, complete]

    def turn(self, number, prompt, reply, *, tools=()):
        """One simple root turn: prompt, tool pairs, reply, request, completion."""
        events = [self.user(prompt, turn=number)]
        for name, tool_input, result in tools:
            events += self.tool(name, tool_input, result, turn=number)
        events += [
            self.assistant(reply, turn=number, iteration=2),
            self.llm(turn=number),
            self.done(turn=number),
        ]
        return events


def sessions_context(tmp_path, *, session_id=CURRENT_ID, policy=None):
    """A sessions ``PluginContext``: manifest policy unless given, the given session ID."""
    return make_plugin_context("sessions", tmp_path=tmp_path, policy=policy, session_id=session_id)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh Nexus home with an empty sessions directory."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    (tmp_path / "sessions").mkdir()
    return tmp_path


@pytest.fixture
def logs(home):
    return Logs(home)


@pytest.fixture(autouse=True)
def sessions_context_installed(home):
    """Install the default context (reads on, current session ``CURRENT_ID``).

    Installed and cleared by value, because async tests run in a copied context.
    """
    ctx = sessions_context(home)
    install_context(ctx)
    yield ctx
    install_context(None)
