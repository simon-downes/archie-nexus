"""TurnTranslator on frames recorded from real Kiro ACP V3 runs (077 spike)."""

from __future__ import annotations

import json
from pathlib import Path

import msgspec
from archie_agent.kiro.translate import (
    NO_COMPLETION_ERROR,
    RootContext,
    TurnTranslator,
    context_pct,
)
from archie_shared.events import (
    AssistantMessage,
    AssistantReasoning,
    CompactionComplete,
    CompactionStart,
    IterationStart,
    LLMRequest,
    ReasoningDelta,
    TextDelta,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnError,
    TurnInterrupted,
)

FIXTURES = Path(__file__).parent / "fixtures" / "kiro"
MODEL_KEY = "kiro/gpt-5.6-luna"


def _run(name: str, *, price=lambda c: c * 0.02, error: str | None = None):
    frames = [json.loads(line) for line in (FIXTURES / f"{name}.jsonl").read_text().splitlines()]
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 3)
    events = []
    stop = None
    sent = frames[0]["t"] - 0.5
    last = sent
    for frame in frames:
        last = frame["t"]
        if "update" in frame:
            events.extend(tr.feed(frame["update"], frame["t"]))
        else:
            stop = frame["response"]["stopReason"]
    events.extend(
        tr.finish(
            stop_reason=None if error else stop, error=error, sent_at=sent, at=last, price=price
        )
    )
    return events


def _kinds(events, scope=None):
    return [type(e).__name__ for e in events if getattr(e, "scope", None) == scope]


def test_text_tool_load_text_shell_opens_iterations_with_distinct_request_ids():
    events = _run("run1_parallel_shell")
    root = [e for e in events if e.scope is None]
    starts = [e for e in root if isinstance(e, IterationStart)]
    # Kiro reports A's result before B's call, so per D12 B opens its own iteration.
    assert [s.iteration for s in starts] == [0, 1, 2, 3]
    calls = [e for e in root if isinstance(e, ToolCall)]
    assert [c.iteration for c in calls] == [1, 2]
    # tool_load is dropped: only the two Archie shell calls are logged.
    assert [c.name for c in calls] == ["shell", "shell"]
    assert calls[0].input == {"command": "sleep 5; echo A"}
    messages = [e for e in root if isinstance(e, AssistantMessage)]
    assert [m.iteration for m in messages] == [0, 1, 3]
    assert messages[0].content.startswith("I need to load the shell tool")
    # Each iteration's assistant_message precedes its tool calls.
    assert root.index(messages[1]) < root.index(calls[0])
    request_ids = {m.request_id for m in messages}
    assert len(request_ids) == len(messages) == 3
    # Text deltas carry the request key of their own segment.
    deltas = [e for e in root if isinstance(e, TextDelta)]
    assert {d.request_id for d in deltas} == request_ids


def test_parallel_shell_results_and_accounting():
    events = _run("run1_parallel_shell")
    results = [e for e in events if isinstance(e, ToolResult)]
    assert [r.content for r in results] == ["[exit: 0]\nA\n", "[exit: 0]\nB\n"]
    assert not any(r.is_error for r in results)
    assert all(r.duration_ms > 1000 for r in results)
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert request.credits == round(0.1349044320066335, 6)
    assert request.cost_usd == round(0.1349044320066335 * 0.02, 6)
    assert request.status == "completed"
    assert request.model_key == MODEL_KEY
    assert (request.input_tokens, request.output_tokens, request.iteration) == (0, 0, 0)
    assert isinstance(events[-1], TurnComplete)
    assert events[-1].stop_reason == "end_turn"
    assert events[-2] is request


def _context_frame(pct, **meta):
    return {
        "sessionUpdate": "session_info_update",
        "_meta": {"kiro": {"kind": "context_usage", "usagePercentage": pct, **meta}},
    }


def _finish(tr):
    return tr.finish(stop_reason="end_turn", error=None, sent_at=0.0, at=1.0, price=lambda c: c)


def test_turn_context_fields_from_root_frames():
    """Last, max and distinct count of root frames; subagent frames don't count (089)."""
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    for pct in (2.5, 2.5, 4.0, 3.0):
        assert tr.feed(_context_frame(pct), 1.0) == []
    tr.feed(_context_frame(9.0, agentSubtaskId="sub-1"), 1.0)
    tr.feed(
        {
            "sessionUpdate": "session_info_update",
            "_meta": {
                "kiro": {
                    "kind": "turn_completion",
                    "status": "success",
                    "promptTurnSummaries": [{"unit": "credit", "usage": 0.1}],
                    "requestIds": ["a", "b", "c"],
                }
            },
        },
        1.0,
    )
    request = next(e for e in _finish(tr) if isinstance(e, LLMRequest))
    assert (
        request.context_pct,
        request.context_pct_max,
        request.context_samples,
        request.kiro_requests,
    ) == (3.0, 4.0, 3, 3)


def test_turn_without_context_frames_leaves_fields_unset():
    events = _run("run1_parallel_shell")
    request = next(e for e in events if isinstance(e, LLMRequest))
    for name in ("context_pct", "context_pct_max", "context_samples"):
        assert getattr(request, name) is msgspec.UNSET
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    tr.feed(_context_frame(5.0, agentSubtaskId="sub-1"), 1.0)
    request = next(e for e in _finish(tr) if isinstance(e, LLMRequest))
    assert request.context_pct is msgspec.UNSET and request.kiro_requests is msgspec.UNSET


def test_context_pct_reads_only_numeric_root_context_frames():
    assert context_pct(_context_frame(1.5)) == 1.5
    assert context_pct(_context_frame(2)) == 2.0
    assert context_pct(_context_frame("3")) is None
    assert context_pct(_context_frame(True)) is None
    assert context_pct(_context_frame(1.5, agentSubtaskId="s")) is None
    assert context_pct({"sessionUpdate": "agent_message_chunk"}) is None
    frame = _context_frame(1.5)
    frame["_meta"]["kiro"]["kind"] = "turn_completion"
    assert context_pct(frame) is None


def test_current_archie_tool_format_uses_direct_raw_input():
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.feed(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "r1",
            "title": "@archie/read",
            "status": "pending",
            "rawInput": {"path": "foo.py"},
        },
        1.0,
    )

    call = next(e for e in events if isinstance(e, ToolCall))
    assert (call.name, call.input) == ("read", {"path": "foo.py"})


def test_tool_call_starts_at_the_update_time_its_duration_is_measured_from():
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": "r1",
        "title": "@archie/read",
        "status": "pending",
        "rawInput": {"path": "foo.py"},
    }
    events = tr.feed(update, 1_800_000_000.25)

    call = next(e for e in events if isinstance(e, ToolCall))
    assert call.started_at == "2027-01-15T08:00:00.250000+00:00"


def test_skill_load_maps_to_skill_tool():
    events = _run("run2_skill")
    calls = [e for e in events if isinstance(e, ToolCall)]
    assert [(c.name, c.input) for c in calls] == [("skill", {"name": "canary-skill"})]
    result = next(e for e in events if isinstance(e, ToolResult))
    assert result.tool_use_id == calls[0].tool_use_id
    assert "Skill directory" in result.content


def test_image_metadata_from_data_url():
    events = _run("run2_image")
    result = next(e for e in events if isinstance(e, ToolResult))
    assert len(result.images) == 1
    image = result.images[0]
    assert (image.format, image.width, image.height) == ("png", 64, 64)
    assert image.bytes > 0


def test_subagent_dispatch_maps_to_scoped_subagent_call():
    events = _run("run2_subagent")
    dispatch = next(e for e in events if isinstance(e, ToolCall) and e.scope is None)
    assert dispatch.name == "subagent"
    assert dispatch.input["tasks"][0]["agent"] == "archie-worker"
    assert "tier" not in dispatch.input["tasks"][0]  # not a tier worker's name
    assert "SUBAGENT-OK-5512" in dispatch.input["tasks"][0]["prompt"]
    scope = dispatch.tool_use_id
    child = [e for e in events if e.scope == scope]
    child_calls = [e for e in child if isinstance(e, ToolCall)]
    assert [c.name for c in child_calls] == ["shell"]
    assert all(e.subagent_index == 0 for e in child)
    # Subagent Response and tool_load are dropped; the child ends with its terminal.
    assert isinstance(child[-1], TurnComplete)
    child_results = [e for e in child if isinstance(e, ToolResult)]
    assert "SUBAGENT-OK-5512" in child_results[0].content
    parent_result = next(e for e in events if isinstance(e, ToolResult) and e.tool_use_id == scope)
    assert "SUBAGENT-OK-5512" in parent_result.content
    # The child terminal precedes the parent's result for the dispatch.
    assert events.index(child[-1]) < events.index(parent_result)
    child_text = [e for e in child if isinstance(e, AssistantMessage)]
    assert [m.iteration for m in child_text] == [0, 2]
    assert child_calls[0].iteration == 1


def test_cancelled_turn_is_interrupted_and_charged():
    events = _run("run2_cancel")
    result = next(e for e in events if isinstance(e, ToolResult))
    assert result.is_error
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert request.status == "interrupted"
    assert request.cost_usd > 0
    assert isinstance(events[-1], TurnInterrupted)


def test_error_without_completion_is_no_usage_turn_error():
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.feed(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}}, 1.0
    )
    events += tr.finish(stop_reason=None, error="boom", sent_at=0.0, at=2.0, price=lambda c: 1.0)
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert (request.status, request.credits, request.cost_usd) == ("no_usage", 0.0, 0.0)
    assert request.error == "boom"
    assert request.duration_ms == 2000
    assert isinstance(events[-1], TurnError)
    assert events[-1].message == "boom"
    assert any(isinstance(e, AssistantMessage) and e.content == "hi" for e in events)


def _shell_call(call_id: str = "tc1", **meta) -> dict:
    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": "@archie/shell",
        "kind": "other",
        "status": "pending",
        "rawInput": {"command": "sleep 30"},
    }
    if meta:
        update["_meta"] = {"kiro": meta}
    return update


def test_finish_closes_tool_calls_that_never_got_a_result():
    """kr42: Kiro exiting or cancelling mid-call still pairs every tool_call with a result."""
    for stop, error, reason in (
        (None, "Kiro backend stopped (exit code 3)", "Tool call ended without a result"),
        ("cancelled", None, "Tool call was cancelled"),
    ):
        tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
        events = tr.feed(_shell_call(), 1.0)
        events += tr.finish(stop_reason=stop, error=error, sent_at=0.0, at=2.0, price=lambda c: c)
        results = [e for e in events if isinstance(e, ToolResult)]
        assert [(r.tool_use_id, r.content, r.is_error) for r in results] == [("tc1", reason, True)]


def _dispatch(status: str = "pending", subtask: str = "sub-1") -> dict:
    update = {
        "sessionUpdate": "tool_call" if status == "pending" else "tool_call_update",
        "toolCallId": "disp1",
        "title": "Sub-agent: archie-worker-light",
        "kind": "other",
        "status": status,
        "rawInput": {"name": "archie-worker-light", "prompt": "Do it."},
        "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": subtask}},
    }
    if status == "failed":
        update["rawOutput"] = "Subagent failed"
    return update


def _completion(credits: float, status: str = "success", **meta) -> dict:
    return {
        "sessionUpdate": "session_info_update",
        "_meta": {
            "kiro": {
                "kind": "turn_completion",
                "status": status,
                "elapsedTime": 1000,
                "promptTurnSummaries": [{"unit": "credit", "usage": credits}],
                **meta,
            }
        },
    }


def test_a_subagents_turn_completion_does_not_replace_the_roots():
    """kr48: the root llm_request carries the root's credits and status, not a worker's."""
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.feed(_dispatch(), 1.0)
    events += tr.feed(_completion(0.5), 2.0)
    events += tr.feed(_completion(9.0, "error", agentSubtaskId="sub-1"), 3.0)
    events += _finish(tr)
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert (request.credits, request.status) == (0.5, "completed")


def test_a_failed_dispatch_interrupts_its_child_scope():
    """kr43: a dispatch Kiro fails ends the worker's scope as interrupted, not end_turn."""
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.feed(_dispatch(), 1.0)
    events += tr.feed(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Working"},
            "_meta": {"kiro": {"agentSubtaskId": "sub-1"}},
        },
        1.5,
    )
    events += tr.feed(_dispatch("failed"), 2.0)
    child = [e for e in events if e.scope == "disp1"]
    assert [type(e) for e in child if isinstance(e, TurnComplete | TurnInterrupted)] == [
        TurnInterrupted
    ]
    assert next(e for e in child if isinstance(e, AssistantMessage)).interrupted is True
    result = next(e for e in events if isinstance(e, ToolResult))
    assert (result.tool_use_id, result.content, result.is_error) == (
        "disp1",
        "Subagent failed",
        True,
    )


def test_only_credit_units_count_as_credits():
    """kr40: other units in the turn summary are not added to the credits."""
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    completion = _completion(0.5)
    completion["_meta"]["kiro"]["promptTurnSummaries"].append({"unit": "token", "usage": 1200})
    tr.feed(completion, 1.0)
    request = next(e for e in _finish(tr) if isinstance(e, LLMRequest))
    assert (request.credits, request.cost_usd) == (0.5, 0.5)


def test_frames_from_an_unknown_subagent_are_logged_at_root():
    """kr47: a subtask id with no dispatch maps to the root scope, not a scope of its own."""
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.feed(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "stray"},
            "_meta": {"kiro": {"agentSubtaskId": "ghost"}},
        },
        1.0,
    )
    events += _finish(tr)
    assert {e.scope for e in events} == {None}
    assert [e.content for e in events if isinstance(e, AssistantMessage)] == ["stray"]


def test_missing_completion_on_success_records_reason():
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.finish(stop_reason="end_turn", error=None, sent_at=0.0, at=1.0, price=lambda c: 0)
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert request.error == NO_COMPLETION_ERROR
    assert isinstance(events[-1], TurnComplete)


def test_unmapped_tool_is_logged_under_its_tool_id():
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.feed(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "w1",
            "title": "Searching the web",
            "status": "pending",
            "rawInput": {"query": "x"},
            "_meta": {"kiro": {"toolId": "web_search"}},
        },
        1.0,
    )
    events += tr.feed(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "w1",
            "status": "completed",
            "rawOutput": "found",
        },
        2.0,
    )
    call = next(e for e in events if isinstance(e, ToolCall))
    assert (call.name, call.input) == ("web_search", {"query": "x"})
    result = next(e for e in events if isinstance(e, ToolResult))
    assert (result.content, result.duration_ms) == ("found", 1000)


def test_tui_streams_both_text_segments_live():
    """The TUI streams text after a tool call because each segment has its own request id."""
    from tests.tui_fakes import make_controller

    controller, listener = make_controller(session_id="p-01")
    events = [e for e in _run("run1_parallel_shell") if e.scope is None]
    for event in events:
        controller.apply(event)
    # Each assistant segment streamed into its own row (one first-delta append per
    # segment) and the final messages replaced those streams in the transcript.
    builder = controller.builder
    texts = [
        item.content
        for item in [*builder.preamble, *(i for turn in builder.turns for i in turn.items)]
        if getattr(item, "role", "") == "assistant"
    ]
    stream_ids = [
        change.node.id
        for change in listener.changes()
        if change.kind == "append" and getattr(change.node, "kind", "") == "stream"
    ]
    messages = [e.content for e in events if isinstance(e, AssistantMessage)]
    assert texts == messages
    assert len(stream_ids) == len(messages)
    assert len(messages) == 3


# --- automatic compaction (091) -------------------------------------------------------


def _info(kind: str, **meta) -> dict:
    return {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **meta}}}


def _started() -> dict:
    return _info("summarization_started", summarization={"status": "running"})


def _completed(summary: str = "## Overview\nAuto.") -> dict:
    return _info(
        "summarization_completed",
        summarization={"status": "success", "summary": {"conversationSummary": summary}},
        conversationSummary=summary,
        truncated=False,
    )


def _failed(reason: str) -> dict:
    return _info("summarization_failed", summarization={"status": reason}, reason=reason)


def _ctx(pct: float) -> dict:
    return _info("context_usage", usagePercentage=pct)


def _say(text: str) -> dict:
    return {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}


def _feed(updates, *, stop="end_turn", finish_at=20.0):
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 2)
    events = []
    for at, update in enumerate(updates, start=10):
        events.extend(tr.feed(update, float(at)))
    events.extend(
        tr.finish(stop_reason=stop, error=None, sent_at=9.0, at=finish_at, price=lambda c: c)
    )
    return events


def test_automatic_compaction_maps_to_a_threshold_compaction():
    events = _feed([_say("Answer."), _started(), _completed(), _ctx(20), _ctx(20), _ctx(4.2)])
    start = next(e for e in events if isinstance(e, CompactionStart))
    complete = next(e for e in events if isinstance(e, CompactionComplete))
    assert (start.reason, start.tokens_before, start.model_key, start.scope) == (
        "threshold",
        0,
        MODEL_KEY,
        None,
    )
    assert (complete.status, complete.summary, complete.request_id) == (
        "success",
        "## Overview\nAuto.",
        start.request_id,
    )
    assert (complete.tokens_after, complete.duration_ms) == (None, 1000)
    # The text before the compaction is flushed first.
    names = [type(e).__name__ for e in events]
    assert names.index("AssistantMessage") < names.index("CompactionStart")
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert (request.context_pct, request.context_pct_max, request.context_samples) == (4.2, 4.2, 1)


def test_text_after_a_compaction_opens_a_new_iteration():
    events = _feed([_say("Answer."), _started(), _completed(), _say("Ready.")])
    deltas = [e for e in events if isinstance(e, TextDelta)]
    assert [d.iteration for d in deltas] == [0, 1]
    assert deltas[0].request_id != deltas[1].request_id


def test_completed_without_started_synthesises_the_start():
    events = _feed([_completed()])
    start, complete = [e for e in events if isinstance(e, CompactionStart | CompactionComplete)]
    assert complete.request_id == start.request_id and complete.duration_ms == 0


def test_failed_and_cancelled_compactions():
    failed = _feed([_started(), _failed("error")])
    (complete,) = [e for e in failed if isinstance(e, CompactionComplete)]
    assert (complete.status, complete.error) == ("failure", "Kiro compaction failed: error")
    cancelled = _feed([_started(), _failed("canceled")])
    (complete,) = [e for e in cancelled if isinstance(e, CompactionComplete)]
    assert complete.status == "interrupted"


def test_turn_ending_mid_compaction_interrupts_it_before_the_terminal():
    events = _feed([_started()], stop="cancelled")
    names = [type(e).__name__ for e in events]
    assert names.index("CompactionComplete") < names.index("TurnInterrupted")
    (complete,) = [e for e in events if isinstance(e, CompactionComplete)]
    assert complete.status == "interrupted" and complete.duration_ms == 10_000


def test_turn_error_mid_compaction_keeps_the_turn_error_text():
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 2)
    tr.feed(_started(), 10.0)
    events = tr.finish(
        stop_reason=None, error="Kiro backend stopped", sent_at=9.0, at=11.0, price=lambda c: c
    )
    request = next(e for e in events if isinstance(e, LLMRequest))
    assert request.error == "Kiro backend stopped"
    assert next(e for e in events if isinstance(e, TurnError)).message == "Kiro backend stopped"
    cancelled = _feed([_started()], stop="cancelled")
    # No turn_completion came, so the usual error, not the compaction's.
    assert next(e for e in cancelled if isinstance(e, LLMRequest)).error == NO_COMPLETION_ERROR


def test_root_context_drops_the_placeholder_after_a_summary():
    ctx = RootContext()
    assert ctx.feed(_ctx(20)) == 20.0  # not armed: a real 20 passes
    assert ctx.feed(_completed()) is None
    assert [ctx.feed(_ctx(20)), ctx.feed(_ctx(20)), ctx.feed(_ctx(4.2))] == [None, None, 4.2]
    assert ctx.feed(_ctx(20)) == 20.0  # disarmed by the real figure
    sub = _completed()
    sub["_meta"]["kiro"]["agentSubtaskId"] = "sub1"
    assert ctx.feed(sub) is None
    assert ctx.feed(_ctx(20)) == 20.0  # a subagent's compaction doesn't arm it


def test_dispatch_to_a_tier_worker_logs_its_tier(tmp_path):
    """095 D12: a Kiro dispatch logs the same {agent, prompt, tier} input as native."""
    fixture = (FIXTURES / "run2_subagent.jsonl").read_text()
    assert '"name": "archie-worker"' in fixture
    renamed = fixture.replace('"name": "archie-worker"', '"name": "archie-worker-deep"')
    frames = [json.loads(line) for line in renamed.splitlines()]
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 3)
    events = [e for f in frames if "update" in f for e in tr.feed(f["update"], f["t"])]
    dispatch = next(e for e in events if isinstance(e, ToolCall) and e.scope is None)
    assert dispatch.input["tasks"][0]["agent"] == "archie-worker-deep"
    assert dispatch.input["tasks"][0]["tier"] == "deep"


# --- thought chunks (139) -------------------------------------------------------------


def _think(text: str, subtask: str | None = None) -> dict:
    update = {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": text}}
    if subtask:
        update["_meta"] = {"kiro": {"agentSubtaskId": subtask}}
    return update


def _done(call_id: str = "tc1") -> dict:
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "status": "completed",
        "rawOutput": "ok",
    }


def _segments(events, scope=None):
    """(kind, iteration, index or content) for reasoning, messages and tool calls."""
    out = []
    for e in events:
        if getattr(e, "scope", None) != scope:
            continue
        if isinstance(e, AssistantReasoning):
            out.append(("reasoning", e.iteration, e.index, e.content))
        elif isinstance(e, AssistantMessage):
            out.append(("message", e.iteration, e.content))
        elif isinstance(e, ToolCall):
            out.append(("tool", e.iteration, e.tool_use_id))
    return out


def test_thought_then_text_share_one_iteration():
    events = _feed([_think("Let me "), _think("check."), _say("Done.")])
    assert _segments(events) == [
        ("reasoning", 0, 0, "Let me check."),
        ("message", 0, "Done."),
    ]
    reasoning = next(e for e in events if isinstance(e, AssistantReasoning))
    message = next(e for e in events if isinstance(e, AssistantMessage))
    assert reasoning.request_id == message.request_id
    assert reasoning.interrupted is False
    assert len([e for e in events if isinstance(e, IterationStart)]) == 1


def test_thought_after_text_splits_the_message_into_the_next_iteration():
    """D17: thought, text A, thought, text B."""
    events = _feed([_think("T0"), _say("A"), _think("T1"), _say("B")])
    assert _segments(events) == [
        ("reasoning", 0, 0, "T0"),
        ("message", 0, "A"),
        ("reasoning", 0, 1, "T1"),
        ("message", 1, "B"),
    ]


def test_reasoning_deltas_carry_the_request_id_and_index_of_their_block():
    events = _feed([_think("a"), _think("b"), _say("A"), _think("c"), _say("B")])
    deltas = [e for e in events if isinstance(e, ReasoningDelta)]
    blocks = [e for e in events if isinstance(e, AssistantReasoning)]
    assert [(d.text, d.index) for d in deltas] == [("a", 0), ("b", 0), ("c", 1)]
    by_index = {b.index: b for b in blocks}
    for delta in deltas:
        block = by_index[delta.index]
        assert (delta.request_id, delta.iteration) == (block.request_id, block.iteration)
    assert all(events.index(d) < events.index(by_index[d.index]) for d in deltas)


def test_thought_before_a_tool_call_is_flushed_first():
    events = _feed([_think("Run it."), _shell_call(), _done()])
    assert _segments(events) == [("reasoning", 0, 0, "Run it."), ("tool", 0, "tc1")]
    reasoning = next(e for e in events if isinstance(e, AssistantReasoning))
    call = next(e for e in events if isinstance(e, ToolCall))
    assert reasoning.request_id == call.request_id


def test_thought_after_a_tool_result_opens_a_new_iteration():
    events = _feed([_shell_call(), _done(), _think("Next."), _say("Answer.")])
    assert _segments(events) == [
        ("tool", 0, "tc1"),
        ("reasoning", 1, 0, "Next."),
        ("message", 1, "Answer."),
    ]
    reasoning = next(e for e in events if isinstance(e, AssistantReasoning))
    call = next(e for e in events if isinstance(e, ToolCall))
    assert reasoning.request_id != call.request_id


def test_thought_at_turn_end_is_flushed():
    events = _feed([_say("A"), _think("Trailing.")])
    assert _segments(events) == [("message", 0, "A"), ("reasoning", 0, 0, "Trailing.")]
    names = [type(e).__name__ for e in events]
    assert names.index("AssistantReasoning") < names.index("LLMRequest")
    assert next(e for e in events if isinstance(e, AssistantReasoning)).interrupted is False


def test_cancelled_turn_persists_partial_reasoning_as_interrupted():
    """D13: a cancelled turn end keeps the thought, marked interrupted."""
    events = _feed([_think("Half a th")], stop="cancelled")
    (reasoning,) = [e for e in events if isinstance(e, AssistantReasoning)]
    assert (reasoning.content, reasoning.interrupted) == ("Half a th", True)
    assert isinstance(events[-1], TurnInterrupted)


def test_compaction_start_flushes_reasoning():
    events = _feed([_think("Thinking."), _started(), _completed()])
    names = [type(e).__name__ for e in events]
    assert names.index("AssistantReasoning") < names.index("CompactionStart")


def test_subagent_thought_is_scoped_to_its_dispatch():
    tr = TurnTranslator(Path("/tmp/x.jsonl"), MODEL_KEY, 1)
    events = tr.feed(_dispatch(), 1.0)
    events += tr.feed(_think("Worker thinks.", subtask="sub-1"), 1.5)
    events += tr.feed(_dispatch("completed"), 2.0)
    events += _finish(tr)
    delta = next(e for e in events if isinstance(e, ReasoningDelta))
    (reasoning,) = [e for e in events if isinstance(e, AssistantReasoning)]
    assert (delta.scope, delta.subagent_index) == ("disp1", 0)
    assert (reasoning.scope, reasoning.subagent_index, reasoning.content) == (
        "disp1",
        0,
        "Worker thinks.",
    )
    assert reasoning.request_id == delta.request_id
    child_end = next(e for e in events if isinstance(e, TurnComplete) and e.scope == "disp1")
    assert events.index(reasoning) < events.index(child_end)
