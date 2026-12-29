"""Shared pytest fixtures and helpers for canonical session event streams.

These factories build canonical events (`archie_shared.events`) with
sensible defaults so tests can construct scoped request/tool streams concisely.
See the subagent scope contract in
`shared/src/archie_shared/session/accounting.py`.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable

import pytest
from archie_shared.events import (
    AssistantMessage,
    AssistantReasoning,
    CompactionComplete,
    CompactionStart,
    IterationStart,
    LLMRequest,
    SessionStarted,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnError,
    TurnInterrupted,
    UserMessage,
)

from tests.credential_fakes import TEST_ADMIN_ID, TEST_KEY


@pytest.fixture(autouse=True)
def _no_title_model_calls(request, monkeypatch):
    """Fail every session-title model call unless a test is marked ``title_calls``.

    The orchestrator lifespan titles sessions with the configured model (plan 083); no
    test may reach a real provider or start a Kiro title container (plan 099). Tests
    marked ``title_calls`` patch the SDK clients or ``kiro_titles._run_docker``.
    """
    if request.node.get_closest_marker("title_calls") is not None:
        return

    def _blocked(*args, **kwargs):
        raise RuntimeError("title model calls are disabled in tests")

    monkeypatch.setattr("archie_orchestrator.titles._complete", _blocked)
    monkeypatch.setattr("archie_orchestrator.kiro_titles._run_docker", _blocked)


@pytest.fixture(autouse=True)
def _test_credentials_key():
    """Run every test with :data:`TEST_KEY` loaded, and clear it after.

    ``archie serve`` and the key setup pages load the key into a process-wide holder;
    resetting it around each test keeps one test's key out of the next. Tests of the
    no-key state call ``crypto.set_key(None)`` themselves.
    """
    from archie_orchestrator import crypto

    crypto.set_key(TEST_KEY)
    yield
    crypto.set_key(None)


@pytest.fixture(autouse=True)
def _login_bypass(request, monkeypatch, per_test_dirs):
    """Let every request through the orchestrator's access middleware as a test admin.

    The suite tests behaviour behind login (plan 100 D34): ``access.resolve_user`` (the
    setup gate and token lookup) returns a test admin authenticated as if by a bearer
    token, and the Host and Origin checks pass. On the client side
    ``archie_cli.login.auth_headers`` returns no headers and ``ensure_login`` and
    ``check_unauthorized`` do nothing. Modules marked ``real_auth`` keep the real checks;
    for them the app's ``LoginState`` is reset before and after each test so no policy,
    setup token or pending enrolment leaks between tests. Every test gets its own
    ``XDG_CONFIG_HOME``, so none reads or writes the real CLI token store.
    """
    from archie_cli import login
    from archie_orchestrator import access
    from archie_orchestrator.app import app
    from archie_orchestrator.users import User

    monkeypatch.setenv("XDG_CONFIG_HOME", tempfile.mkdtemp(prefix="xdg-", dir=per_test_dirs))
    if request.node.get_closest_marker("real_auth") is not None:
        app.state.login_state = None
        yield
        app.state.login_state = None
        return

    admin = User(
        user_id=TEST_ADMIN_ID,
        username="test-admin",
        password_hash="",
        totp_secret=None,
        role="ADMIN",
        state="ACTIVE",
        created_at="2026-01-01T00:00:00+00:00",
    )

    async def _resolve_user(scope, policy):
        # As if a bearer authenticated, so writes without an Origin pass the CSRF rule.
        scope.setdefault("state", {})["login_via"] = "bearer"
        return admin

    monkeypatch.setattr(access, "resolve_user", _resolve_user)
    monkeypatch.setattr(access, "host_allowed", lambda policy, host: True)
    monkeypatch.setattr(access, "origin_allowed", lambda policy, origin: True)
    monkeypatch.setattr(login, "auth_headers", lambda url: {})
    monkeypatch.setattr(login, "ensure_login", lambda url: None)
    monkeypatch.setattr(login, "check_unauthorized", lambda response, url: None)
    yield


@pytest.fixture
def make_llm_request() -> Callable[..., LLMRequest]:
    """Factory for `LLMRequest` events with defaults.

    Usage: ``make_llm_request(scope="tc-1", cost_usd=0.01)``.
    """

    def _make(
        scope: str | None = None,
        *,
        cost_usd: float = 0.0,
        request_id: str = "r1",
        turn: int = 1,
        iteration: int = 1,
        model_key: str = "bedrock-anthropic.claude-sonnet-4-6",
        status: str = "completed",
        input_tokens: int = 10,
        output_tokens: int = 5,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        context_tokens: int = 100,
        error: str | None = None,
    ) -> LLMRequest:
        return LLMRequest(
            id=f"req-{scope}-{request_id}",
            scope=scope,
            turn=turn,
            iteration=iteration,
            model_key=model_key,
            sent_at="2026-07-01T10:00:00+00:00",
            duration_ms=100,
            status=status,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            context_tokens=context_tokens,
            cost_usd=cost_usd,
            error=error,
        )

    return _make


@pytest.fixture
def make_launch_tool_call() -> Callable[..., ToolCall]:
    """Factory for a `subagent` `ToolCall` issued by ``parent_scope`` that launches
    ``child_scope`` (the child's ``tool_use_id``)."""

    def _make(
        parent_scope: str | None,
        child_scope: str,
        *,
        turn: int = 1,
        iteration: int = 1,
        request_id: str = "r1",
    ) -> ToolCall:
        return ToolCall(
            id=f"tc-{child_scope}",
            turn=turn,
            iteration=iteration,
            scope=parent_scope,
            request_id=request_id,
            tool_use_id=child_scope,
            name="subagent",
            input={},
        )

    return _make


@pytest.fixture
def make_tool_call() -> Callable[..., ToolCall]:
    """Factory for a generic (non-launching) `ToolCall` event."""

    def _make(
        scope: str | None = None,
        *,
        name: str = "read",
        tool_use_id: str = "tu1",
        request_id: str = "r1",
        turn: int = 1,
        iteration: int = 1,
        tool_input: dict | None = None,
    ) -> ToolCall:
        return ToolCall(
            id=f"tc-{tool_use_id}",
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id=request_id,
            tool_use_id=tool_use_id,
            name=name,
            input=tool_input or {},
        )

    return _make


@pytest.fixture
def make_event_stream(make_llm_request, make_launch_tool_call):
    """Build a simple root→child→nested scoped stream for accounting tests.

    Returns a list of canonical events: a root request, a launch tool_call and
    request for one child, and a launch tool_call and request for a nested child.
    """

    def _make(
        *,
        root_cost: float = 0.01,
        child_cost: float = 0.02,
        nested_cost: float = 0.04,
        child_scope: str = "tc-child",
        nested_scope: str = "tc-nested",
    ):
        return [
            make_llm_request(None, cost_usd=root_cost),
            make_launch_tool_call(None, child_scope),
            make_llm_request(child_scope, cost_usd=child_cost, request_id="r2"),
            make_launch_tool_call(child_scope, nested_scope),
            make_llm_request(nested_scope, cost_usd=nested_cost, request_id="r3"),
        ]

    return _make


class SessionLogWriter:
    """Write canonical session logs under a temporary ARCHIE_HOME_DIR."""

    def __init__(self, home) -> None:
        self.dir = home / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._n = 0

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n:04d}"

    def write(self, session_id: str, events) -> object:
        from archie_shared.session.log import SessionLog

        log = SessionLog(self.dir / f"{session_id}.jsonl")
        for event in events:
            log.append(event)
        return log.path

    def user(self, content: str, *, turn: int = 1, scope=None, index=None) -> UserMessage:
        return UserMessage(
            id=self._id("um"), turn=turn, scope=scope, content=content, subagent_index=index
        )

    def iteration(self, *, turn: int = 1, iteration: int = 1, scope=None, index=None):
        return IterationStart(
            id=self._id("it"), turn=turn, iteration=iteration, scope=scope, subagent_index=index
        )

    def assistant(
        self,
        content: str,
        *,
        turn: int = 1,
        iteration: int = 1,
        request_id: str = "r1",
        scope=None,
        index=None,
        interrupted: bool = False,
    ) -> AssistantMessage:
        return AssistantMessage(
            id=self._id("am"),
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id=request_id,
            content=content,
            interrupted=interrupted,
            subagent_index=index,
        )

    def reasoning(
        self,
        content: str,
        *,
        turn: int = 1,
        iteration: int = 1,
        request_id: str = "r1",
        block: int = 0,
        scope=None,
        index=None,
        interrupted: bool = False,
    ) -> AssistantReasoning:
        return AssistantReasoning(
            id=self._id("ar"),
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id=request_id,
            index=block,
            content=content,
            interrupted=interrupted,
            subagent_index=index,
        )

    def llm(
        self,
        *,
        model_key: str = "m1",
        turn: int = 1,
        iteration: int = 1,
        scope=None,
        index=None,
        purpose: str = "conversation",
        input_tokens: int = 10,
        output_tokens: int = 5,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        cost_usd: float = 0.0,
        status: str = "completed",
        error: str | None = None,
        sent_at: str = "2026-07-01T10:00:00+00:00",
        duration_ms: int = 100,
        context_tokens: int = 100,
        event_id: str | None = None,
        stop_reason: str | None = None,
        credits: float | None = None,
        context_pct: float | None = None,
        context_pct_max: float | None = None,
        context_samples: int | None = None,
        kiro_requests: int | None = None,
    ) -> LLMRequest:
        import msgspec

        def unset(value):
            return msgspec.UNSET if value is None else value

        return LLMRequest(
            id=event_id or self._id("lr"),
            scope=scope,
            turn=turn,
            iteration=iteration,
            model_key=model_key,
            sent_at=sent_at,
            duration_ms=duration_ms,
            status=status,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            context_tokens=context_tokens,
            cost_usd=cost_usd,
            stop_reason=stop_reason,
            error=error,
            subagent_index=index,
            purpose=purpose,
            credits=unset(credits),
            context_pct=unset(context_pct),
            context_pct_max=unset(context_pct_max),
            context_samples=unset(context_samples),
            kiro_requests=unset(kiro_requests),
        )

    def tool_call(
        self,
        name: str,
        tool_input: dict,
        *,
        tool_use_id: str,
        turn: int = 1,
        iteration: int = 1,
        scope=None,
        index=None,
        request_id: str = "r1",
    ) -> ToolCall:
        return ToolCall(
            id=self._id("tc"),
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id=request_id,
            tool_use_id=tool_use_id,
            name=name,
            input=tool_input,
            subagent_index=index,
        )

    def tool_result(
        self,
        content: str,
        *,
        tool_use_id: str,
        is_error: bool = False,
        turn: int = 1,
        iteration: int = 1,
        scope=None,
        index=None,
        duration_ms: int = 0,
    ) -> ToolResult:
        return ToolResult(
            id=self._id("tr"),
            turn=turn,
            iteration=iteration,
            scope=scope,
            request_id="r1",
            tool_use_id=tool_use_id,
            content=content,
            is_error=is_error,
            duration_ms=duration_ms,
            result_lines=len(content.splitlines()),
            result_bytes=len(content.encode()),
            subagent_index=index,
        )

    def session_started(self, *, model_key: str = "m1", sent_at: str = "2026-07-01T09:59:00+00:00"):
        return SessionStarted(
            id=self._id("ss"), schema_version=2, sent_at=sent_at, model_key=model_key
        )

    def turn_complete(self, *, turn: int = 1, scope=None, index=None, stop_reason="end_turn"):
        return TurnComplete(
            id=self._id("tk"), turn=turn, scope=scope, stop_reason=stop_reason, subagent_index=index
        )

    def turn_error(self, message: str, *, turn: int = 1, scope=None, index=None):
        return TurnError(
            id=self._id("te"), turn=turn, scope=scope, message=message, subagent_index=index
        )

    def turn_interrupted(self, *, turn: int = 1, scope=None, index=None):
        return TurnInterrupted(id=self._id("ti"), turn=turn, scope=scope, subagent_index=index)

    def compaction(
        self,
        *,
        turn: int = 1,
        request_id: str = "cmp1",
        tokens_before=1000,
        tokens_after=100,
        status="success",
        sent_at="2026-07-01T10:05:00+00:00",
    ):
        """A compaction_start / compaction_complete pair."""
        start = CompactionStart(
            id=self._id("cs"),
            turn=turn,
            iteration=1,
            scope=None,
            request_id=request_id,
            reason="threshold",
            tokens_before=tokens_before,
            estimated_next_request_cost_usd=0.5,
            model_key="m1",
            sent_at=sent_at,
        )
        done = CompactionComplete(
            id=self._id("cc"),
            turn=turn,
            iteration=1,
            scope=None,
            request_id=request_id,
            reason="threshold",
            status=status,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            cost_saved_usd=0.25,
            duration_ms=900,
            error=None if status == "success" else "boom",
            summary=None,
        )
        return [start, done]


@pytest.fixture
def session_logs(tmp_path, monkeypatch) -> SessionLogWriter:
    """A SessionLogWriter rooted at a temporary ARCHIE_HOME_DIR."""
    monkeypatch.setenv("ARCHIE_HOME_DIR", str(tmp_path))
    return SessionLogWriter(tmp_path)


@pytest.fixture
def canonical_events():
    """Expose canonical event classes for tests that build ad-hoc streams."""

    return {
        "UserMessage": UserMessage,
        "AssistantMessage": AssistantMessage,
        "AssistantReasoning": AssistantReasoning,
        "IterationStart": IterationStart,
        "LLMRequest": LLMRequest,
        "ToolCall": ToolCall,
        "ToolResult": ToolResult,
    }
