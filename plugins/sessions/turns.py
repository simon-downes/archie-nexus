"""Read a session as condensed turns: whole turns, paged within a token budget.

Each turn is plain text built from ``archie_shared.transcript.build``: the user's message,
the assistant's messages, one line per tool call, one line per subagent with its final
reply, and compaction and error notices. Reasoning is left out; ``sessions.events`` has it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from archie_agent.exec.plugin import tool
from archie_shared.markup import plain_text
from archie_shared.transcript import (
    CompactionNode,
    IterationNode,
    NoticeNode,
    StreamNode,
    SubagentNode,
    TextNode,
    ToolNode,
    TurnNode,
    build,
    subagent_status_text,
    tool_headline,
)

from .data import CURRENT, clip, integer, load, require, resolve
from .errors import SessionsError, SessionsInputError

DEFAULT_BUDGET_TOKENS = 8000
CHARS_PER_TOKEN = 4  # the estimate used for the budget; the log has no per-text token counts
MESSAGE_CHARS = 4000
TOOL_LINES = 40
TOOL_HEAD = 30
TOOL_TAIL = 10
ERROR_CHARS = 200
SUBAGENT_PROMPT_CHARS = 200
SUBAGENT_REPLY_CHARS = 600
NOTICE_CHARS = 500


@tool(namespace="sessions")
async def read(
    session_id: str = CURRENT, turn: int = 1, budget_tokens: int = DEFAULT_BUDGET_TOKENS
) -> dict:
    """Return whole condensed turns from ``turn`` on, as many as fit in ``budget_tokens``."""
    require()
    if isinstance(turn, bool) or not isinstance(turn, int):
        raise SessionsInputError("turn must be an integer")
    if turn == 0:
        raise SessionsInputError("turn must not be 0: turns start at 1, and -1 is the last")
    budget_tokens = integer(budget_tokens, "budget_tokens", minimum=1)
    return await asyncio.to_thread(_read, session_id, turn, budget_tokens)


def _read(session_id: Any, turn: int, budget_tokens: int) -> dict:
    path = resolve(session_id)
    events = load(path)
    sid = path.stem
    try:
        turns = build(events).turns
    except Exception as exc:  # an event sequence the builder can't follow
        raise SessionsError(
            f"can't build the transcript of {sid}: {exc}; use sessions.events instead"
        ) from exc
    result: dict = {"session_id": sid, "total_turns": len(turns), "turns": [], "next_turn": None}
    if not turns:
        return result
    if turn < 0:
        start = max(0, len(turns) + turn)
    else:
        start = next((i for i, node in enumerate(turns) if node.number >= turn), None)
        if start is None:
            raise SessionsInputError(
                f"turn {turn} is past the last turn ({turns[-1].number}) of {sid}"
            )
    budget = budget_tokens * CHARS_PER_TOKEN
    used = 0
    index = start
    while index < len(turns):
        node = turns[index]
        text = render_turn(node, sid)
        if result["turns"] and used + len(text) > budget:
            break
        cut = len(text) > budget - used
        if cut:
            omitted = len(text) - (budget - used)
            text = text[: budget - used] + (
                f"\n[… turn cut at the budget, {omitted:,} more characters. "
                f'sessions.events("{sid}", turn={node.number}) returns its events, '
                "or pass a larger budget_tokens.]"
            )
        result["turns"].append({"turn": node.number, "text": text, "cut": cut})
        used += len(text)
        index += 1
        if cut:
            break
    result["next_turn"] = turns[index].number if index < len(turns) else None
    return result


def _message(text: str) -> str:
    if len(text) <= MESSAGE_CHARS:
        return text
    omitted = len(text) - MESSAGE_CHARS
    return (
        text[:MESSAGE_CHARS]
        + f"\n[… {omitted:,} more characters; sessions.events returns the message whole]"
    )


def _one_line(text: str, limit: int) -> str:
    return clip(" ".join(text.split()), limit)


def _last_reply(sub: SubagentNode) -> str:
    for item in reversed(sub.items):
        if isinstance(item, TextNode) and item.role == "assistant" and item.content:
            return item.content
    return ""


def _subagent_lines(sub: SubagentNode, indent: str) -> list[str]:
    status = subagent_status_text(sub)
    line = f"{indent}- Subagent {sub.label}: {_one_line(status, ERROR_CHARS)}, ${sub.cost_usd:.2f}"
    if sub.prompt:
        line += f". Prompt: {_one_line(sub.prompt, SUBAGENT_PROMPT_CHARS)}"
    lines = [line]
    reply = _last_reply(sub)
    if reply:
        lines.append(f"{indent}  Reply: {clip(reply.strip(), SUBAGENT_REPLY_CHARS)}")
    return lines


def _tool_lines(node: ToolNode) -> list[str]:
    headline = plain_text(tool_headline(node)).split("\n", 1)[0].strip() or node.name
    line = f"- {headline}"
    if node.result is None:
        line += " (no result)"
    elif node.status == "error" and node.name != "exec":
        first = _one_line(node.result.strip().split("\n", 1)[0], ERROR_CHARS)
        # Some headlines already carry the error message; don't repeat it.
        if first and first.rstrip("…") not in headline:
            line += f" — error: {first}"
    lines = [line]
    for child in node.children:
        lines += _subagent_lines(child, "  ")
    return lines


def _compaction_line(node: CompactionNode) -> str:
    if node.status == "success" and node.tokens_after is not None:
        return f"[Context compacted: {node.tokens_before:,} → {node.tokens_after:,} tokens]"
    return f"[Compaction {node.status}]"


def _notice_line(node: NoticeNode) -> str:
    detail = f": {_one_line(node.detail, NOTICE_CHARS)}" if node.detail else ""
    return f"[{node.title}{detail}]"


def render_turn(node: TurnNode, session_id: str) -> str:
    """One turn as condensed plain text (``session_id`` names the log in markers)."""
    # Blocks are (is_tool, lines); tool blocks beyond TOOL_LINES are dropped from the middle.
    blocks: list[tuple[bool, list[str]]] = []
    if node.user is not None:
        blocks.append((False, ["User:", _message(node.user.content)]))
    for item in node.items:
        if isinstance(item, TextNode) and item.content:
            suffix = " (interrupted)" if item.interrupted else ""
            role = "User" if item.role == "user" else "Assistant"
            blocks.append((False, [f"{role}{suffix}:", _message(item.content)]))
        elif isinstance(item, StreamNode) and item.text.strip():
            blocks.append((False, ["Assistant (still streaming):", _message(item.text)]))
        elif isinstance(item, IterationNode):
            blocks += [(True, _tool_lines(tool_node)) for tool_node in item.tools]
        elif isinstance(item, SubagentNode):
            blocks.append((True, _subagent_lines(item, "")))
        elif isinstance(item, CompactionNode):
            blocks.append((False, [_compaction_line(item)]))
        elif isinstance(item, NoticeNode):
            blocks.append((False, [_notice_line(item)]))
    tool_positions = [i for i, (is_tool, _) in enumerate(blocks) if is_tool]
    dropped: set[int] = set()
    if len(tool_positions) > TOOL_LINES:
        dropped = set(tool_positions[TOOL_HEAD : len(tool_positions) - TOOL_TAIL])
    lines = [f"## Turn {node.number}"]
    marker_added = False
    previous_tool = False
    for i, (is_tool, block) in enumerate(blocks):
        if i in dropped:
            if not marker_added:
                lines.append(
                    f"- … {len(dropped)} more tool calls; sessions.events("
                    f'"{session_id}", turn={node.number}, type="tool_call", scope=None) lists them'
                )
                marker_added = True
            continue
        if not (is_tool and previous_tool):
            lines.append("")
        lines += block
        previous_tool = is_tool
    return "\n".join(lines) + "\n"
