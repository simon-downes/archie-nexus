"""sessions.read: condensed turns, paging and caps."""

import pytest
from archie_plugins.sessions import read
from archie_plugins.sessions.errors import SessionsInputError
from sessions_fakes import CURRENT_ID


def _three_turns(logs):
    events = []
    for n in (1, 2, 3):
        events += logs.turn(
            n,
            f"prompt {n} " + "p" * 400,
            f"reply {n} " + "r" * 400,
            tools=[("read", {"path": f"src/mod{n}.py"}, "line\n" * 12)],
        )
    logs.write(CURRENT_ID, events)


async def test_read_renders_a_condensed_turn(logs):
    events = [logs.user("Fix the flaky test"), logs.reasoning("secret chain of thought")]
    events += logs.tool("read", {"path": "tests/test_x.py"}, "a\nb\nc\n")
    events += logs.tool("grep", {"pattern": "boom"}, "No such file", is_error=True)
    events += logs.compaction()
    events += [logs.assistant("Fixed it.", iteration=2), logs.llm(), logs.done()]
    logs.write(CURRENT_ID, events)

    result = await read()

    assert result["session_id"] == CURRENT_ID
    assert result["total_turns"] == 1
    assert result["next_turn"] is None
    (turn,) = result["turns"]
    assert turn["turn"] == 1 and turn["cut"] is False
    text = turn["text"]
    assert text.startswith("## Turn 1\n\nUser:\nFix the flaky test\n")
    assert "- Read tests/test_x.py" in text
    # The grep headline already names the error, so it isn't repeated.
    assert text.count("No such file") == 1
    assert "[Context compacted: 200,000 → 20,000 tokens]" in text
    assert "Assistant:\nFixed it." in text
    assert "secret chain of thought" not in text
    assert "[" not in text.split("\n")[4]  # tool lines carry no Rich markup


async def test_read_adds_the_error_when_the_headline_lacks_it(logs):
    events = [logs.user("go")]
    events += logs.tool(
        "write", {"path": "x.py", "content": ""}, "Permission denied", is_error=True
    )
    events += [logs.done()]
    logs.write(CURRENT_ID, events)
    text = (await read())["turns"][0]["text"]
    assert text.count("Permission denied") == 1


async def test_read_pages_whole_turns_within_the_budget(logs):
    _three_turns(logs)

    first = await read(budget_tokens=300)

    assert [t["turn"] for t in first["turns"]] == [1]
    assert first["next_turn"] == 2
    assert first["total_turns"] == 3
    second = await read(turn=first["next_turn"], budget_tokens=600)
    assert [t["turn"] for t in second["turns"]] == [2, 3]
    assert second["next_turn"] is None
    assert all(not t["cut"] for t in first["turns"] + second["turns"])


async def test_read_negative_turn_counts_from_the_end(logs):
    _three_turns(logs)
    assert [t["turn"] for t in (await read(turn=-1))["turns"]] == [3]
    assert [t["turn"] for t in (await read(turn=-2))["turns"]] == [2, 3]
    assert [t["turn"] for t in (await read(turn=-9))["turns"]] == [1, 2, 3]


async def test_read_cuts_one_oversized_turn_and_points_at_events(logs):
    _three_turns(logs)

    result = await read(budget_tokens=50)

    (turn,) = result["turns"]
    assert turn["cut"] is True
    assert 'sessions.events("proj-01kx77jkz8", turn=1)' in turn["text"]
    assert len(turn["text"].split("\n[… turn cut")[0]) == 200
    assert result["next_turn"] == 2


async def test_read_caps_tool_heavy_turns(logs):
    tools = [("read", {"path": f"f{i}.py"}, "x") for i in range(60)]
    logs.write(CURRENT_ID, logs.turn(1, "scan", "done", tools=tools))

    text = (await read(budget_tokens=100_000))["turns"][0]["text"]

    tool_lines = [line for line in text.splitlines() if line.startswith("- Read")]
    assert len(tool_lines) == 40
    assert "f29.py" in text and "f50.py" in text
    assert "f30.py" not in text and "f49.py" not in text
    assert (
        '- … 20 more tool calls; sessions.events("proj-01kx77jkz8", turn=1, type="tool_call", scope=None)'
        in text
    )


async def test_read_caps_long_messages(logs):
    logs.write(CURRENT_ID, logs.turn(1, "L" * 5000, "ok"))
    text = (await read(budget_tokens=100_000))["turns"][0]["text"]
    assert "L" * 4000 + "\n[… 1,000 more characters" in text
    assert "L" * 4001 not in text


async def test_read_shows_subagents_with_prompt_and_final_reply(logs):
    call = {"tasks": [{"agent": "reviewer", "prompt": "Review the diff in /tmp/x"}]}
    events = [logs.user("review it")]
    pair = logs.tool("subagent", call, "All good", tool_use_id="tu-sub")
    events += [pair[0]]
    events += [
        logs.user("Review the diff in /tmp/x", scope="tu-sub", index=0),
        logs.assistant("working", scope="tu-sub", index=0),
        logs.assistant("Verdict: approve. No findings.", scope="tu-sub", index=0, iteration=2),
        logs.llm(scope="tu-sub", index=0, cost_usd=0.42),
        logs.done(scope="tu-sub", index=0),
    ]
    events += [pair[1], logs.assistant("Reviewed.", iteration=2), logs.done()]
    logs.write(CURRENT_ID, events)

    text = (await read())["turns"][0]["text"]

    assert "  - Subagent reviewer #0: Completed, $0.42. Prompt: Review the diff in /tmp/x" in text
    assert "    Reply: Verdict: approve. No findings." in text
    assert "working" not in text


async def test_read_in_progress_turn_and_failures(logs):
    events = logs.turn(1, "first", "ok")
    events += [logs.user("second", turn=2), logs.failed("Bedrock timed out", turn=2)]
    events += [logs.user("third", turn=3)]
    events += logs.tool("shell", {"command": "make"}, "", turn=3)[:1]
    logs.write(CURRENT_ID, events)

    turns = (await read(turn=2))["turns"]

    assert "[Turn failed: Bedrock timed out]" in turns[0]["text"]
    assert "(no result)" in turns[1]["text"]


async def test_read_wraps_transcript_failures(logs, monkeypatch):
    import archie_plugins.sessions.turns as turns
    from archie_plugins.sessions.errors import SessionsError

    logs.write(CURRENT_ID, logs.turn(1, "a", "b"))

    def broken(events):
        raise KeyError("odd sequence")

    monkeypatch.setattr(turns, "build", broken)
    with pytest.raises(SessionsError, match="can't build the transcript of proj-01kx77jkz8") as e:
        await read()
    assert "sessions.events" in str(e.value)


async def test_read_log_deleted_after_resolving(logs, monkeypatch):
    import archie_plugins.sessions.turns as turns
    from archie_plugins.sessions.errors import SessionsNotFoundError

    gone = logs.dir / "gone-01kx77jkz8.jsonl"
    monkeypatch.setattr(turns, "resolve", lambda session_id: gone)
    with pytest.raises(SessionsNotFoundError, match="gone-01kx77jkz8 can't be read"):
        await read("gone")


async def test_read_session_without_turns(logs):
    logs.write(CURRENT_ID, [logs.llm()])
    assert await read() == {
        "session_id": CURRENT_ID,
        "total_turns": 0,
        "turns": [],
        "next_turn": None,
    }


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"turn": 0}, "turn must not be 0"),
        ({"turn": 4}, "turn 4 is past the last turn"),
        ({"turn": "1"}, "turn must be an integer"),
        ({"budget_tokens": 0}, "budget_tokens must be >= 1"),
        ({"budget_tokens": 1.5}, "budget_tokens must be an integer"),
    ],
)
async def test_read_rejects_bad_input(logs, kwargs, message):
    _three_turns(logs)
    with pytest.raises(SessionsInputError, match=message):
        await read(**kwargs)
