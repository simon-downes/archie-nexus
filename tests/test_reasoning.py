"""Tests for the reasoning replay and pruning rules in ``llm/_reasoning.py``."""

from archie_agent.llm._reasoning import prune_reasoning, replayable
from archie_agent.session import Turn
from archie_shared.types import ReasoningBlock, TextBlock, ToolResultBlock, ToolUseBlock

MODEL = "model-a"


def _block(text: str, *, model_id: str = MODEL, source="converse") -> ReasoningBlock:
    return ReasoningBlock(source=source, text=text, signature=f"sig-{text}", model_id=model_id)


def _history() -> list[Turn]:
    """Two user turns; each runs one tool call and ends with a text answer."""
    return [
        Turn("user", [TextBlock("first")]),
        Turn("assistant", [_block("r1"), ToolUseBlock("tu_1", "exec", {})]),
        Turn("user", [ToolResultBlock("tu_1", "ok")]),
        Turn("assistant", [_block("r2"), TextBlock("answer one")]),
        Turn("user", [TextBlock("second")]),
        Turn("assistant", [_block("r3"), ToolUseBlock("tu_2", "exec", {})]),
        Turn("user", [ToolResultBlock("tu_2", "ok")]),
    ]


def _reasoning_texts(turns: list[Turn]) -> list[str]:
    return [b.text for t in turns for b in t.content if isinstance(b, ReasoningBlock)]


def test_current_turn_keeps_only_blocks_after_the_latest_user_text():
    result = replayable(_history(), "current_turn", "converse", MODEL)
    assert _reasoning_texts(result) == ["r3"]
    # Non-reasoning content is untouched and in order.
    assert result[1].content == [ToolUseBlock("tu_1", "exec", {})]
    assert result[3].content == [TextBlock("answer one")]


def test_all_turns_keeps_every_matching_block():
    assert _reasoning_texts(replayable(_history(), "all_turns", "converse", MODEL)) == [
        "r1",
        "r2",
        "r3",
    ]


def test_none_keeps_no_blocks():
    assert _reasoning_texts(replayable(_history(), "none", "converse", MODEL)) == []


def test_blocks_from_another_model_or_source_are_never_replayed():
    turns = [
        Turn("user", [TextBlock("q")]),
        Turn(
            "assistant",
            [
                _block("other-model", model_id="model-b"),
                _block("other-source", source="responses"),
                _block("mine"),
                TextBlock("a"),
            ],
        ),
    ]
    assert _reasoning_texts(replayable(turns, "all_turns", "converse", MODEL)) == ["mine"]
    assert _reasoning_texts(replayable(turns, "current_turn", "converse", MODEL)) == ["mine"]


def test_without_user_text_every_turn_is_current():
    turns = [
        Turn("user", [ToolResultBlock("tu_1", "ok")]),
        Turn("assistant", [_block("r"), TextBlock("a")]),
    ]
    assert _reasoning_texts(replayable(turns, "current_turn", "converse", MODEL)) == ["r"]


def test_replayable_does_not_modify_its_input():
    turns = _history()
    before = [list(t.content) for t in turns]
    result = replayable(turns, "none", "converse", MODEL)
    assert [t.content for t in turns] == before
    # Turns without reasoning are passed through, changed turns are copies.
    assert result[0] is turns[0]
    assert result[1] is not turns[1]


def test_prune_current_turn_and_none_drop_every_block():
    for policy in ("current_turn", "none"):
        turns = _history()
        prune_reasoning(turns, policy, MODEL)
        assert _reasoning_texts(turns) == [], policy
        assert turns[1].content == [ToolUseBlock("tu_1", "exec", {})]


def test_prune_all_turns_drops_only_other_models():
    turns = [
        Turn("user", [TextBlock("q")]),
        Turn("assistant", [_block("old", model_id="model-b"), _block("mine"), TextBlock("a")]),
    ]
    prune_reasoning(turns, "all_turns", MODEL)
    assert _reasoning_texts(turns) == ["mine"]
    assert turns[1].content[-1] == TextBlock("a")
