"""Rules for which reasoning blocks are passed back to the model.

A reasoning block belongs to the model and wire format that wrote it. Each catalog
entry's ``reasoning_replay`` policy says how far back blocks are sent again:

- ``"current_turn"``: blocks on assistant turns after the latest user text turn
  (the tool loop that is still running);
- ``"all_turns"``: blocks on every assistant turn;
- ``"none"``: never.

The current-turn boundary is the same as compaction's rounds: a user turn with a
``TextBlock`` starts a turn, tool-result turns do not.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Literal

from archie_shared.types import ReasoningBlock, TextBlock

from archie_agent.session import Turn

type ReplayPolicy = Literal["current_turn", "all_turns", "none"]
type ReasoningSource = Literal["converse", "responses"]


def _current_turn_start(turns: list[Turn]) -> int:
    """Index of the latest user turn that carries text, or 0 when there is none."""
    for index in range(len(turns) - 1, -1, -1):
        turn = turns[index]
        if turn.role == "user" and any(isinstance(block, TextBlock) for block in turn.content):
            return index
    return 0


def _without_reasoning(turn: Turn, keep: Callable[[ReasoningBlock], bool]) -> Turn:
    """Return ``turn`` with the reasoning blocks ``keep`` rejects removed."""
    if not any(isinstance(block, ReasoningBlock) for block in turn.content):
        return turn
    content = [
        block for block in turn.content if not isinstance(block, ReasoningBlock) or keep(block)
    ]
    if len(content) == len(turn.content):
        return turn
    return replace(turn, content=content)


def replayable(
    turns: list[Turn], policy: ReplayPolicy, source: ReasoningSource, model_id: str
) -> list[Turn]:
    """Return ``turns`` holding only the reasoning blocks a client may send back.

    A block may be replayed when the policy covers its turn, it came from the same
    wire format (``source``) and it was written by the same model (``model_id``).
    Turns that change are copies; the input list and its turns are not modified.

    Args:
        turns: Conversation history as passed to the client.
        policy: The model's ``reasoning_replay`` catalog value.
        source: The client's wire format.
        model_id: The client's provider model id.

    Returns:
        A new list of turns, with non-replayable ``ReasoningBlock``s removed.
    """
    if policy == "none":
        return [_without_reasoning(turn, lambda _block: False) for turn in turns]
    start = _current_turn_start(turns) if policy == "current_turn" else 0

    def matches(block: ReasoningBlock) -> bool:
        return block.source == source and block.model_id == model_id

    return [
        _without_reasoning(turn, matches if index >= start else lambda _block: False)
        for index, turn in enumerate(turns)
    ]


def prune_reasoning(turns: list[Turn], policy: ReplayPolicy, model_id: str) -> None:
    """Drop reasoning blocks that will never be sent again, in place.

    Called between user turns, so every block in ``turns`` is from an earlier turn:
    under ``"current_turn"`` and ``"none"`` all of them go. Under ``"all_turns"``
    only blocks written by a model other than ``model_id`` go (after a model switch).

    Args:
        turns: The session history, modified in place.
        policy: The active model's ``reasoning_replay`` catalog value.
        model_id: The active client's provider model id.
    """
    for turn in turns:
        if policy == "all_turns":
            turn.content = _without_reasoning(
                turn, lambda block: block.model_id == model_id
            ).content
        else:
            turn.content = _without_reasoning(turn, lambda _block: False).content
