"""sessions.events, and the read-only guarantee across every function."""

import pytest
from archie_plugins.sessions import events, find, read, search
from archie_plugins.sessions.errors import SessionsInputError
from sessions_fakes import CURRENT_ID


def _log(logs):
    events_ = logs.turn(1, "first", "one", tools=[("read", {"path": "a.py"}, "A" * 2000)])
    events_ += logs.turn(2, "second", "two")
    events_ += [logs.user("child", turn=2, scope="tu-sub", index=0)]
    events_ += logs.tool("shell", {"command": "ls"}, "ok", turn=2, tool_use_id="tu-ls")
    return logs.write(CURRENT_ID, events_)


async def test_events_in_log_order_with_paging(logs):
    _log(logs)

    first = await events(limit=3)

    assert first["session_id"] == CURRENT_ID
    assert [e["type"] for e in first["events"]] == ["user_message", "tool_call", "tool_result"]
    assert first["next_offset"] == 3
    rest = await events(offset=first["next_offset"], limit=500)
    assert rest["next_offset"] is None
    assert first["total"] == rest["total"] == 3 + len(rest["events"])


async def test_events_filter_by_type_turn_scope_and_tool_use_id(logs):
    _log(logs)

    users = await events(type="user_message")
    assert [e["content"] for e in users["events"]] == ["first", "second", "child"]
    root_users = await events(type="user_message", scope=None)
    assert [e["content"] for e in root_users["events"]] == ["first", "second"]
    child = await events(scope="tu-sub")
    assert [e["content"] for e in child["events"]] == ["child"]
    turn2 = await events(type=["tool_call", "tool_result"], turn=2)
    assert [e["tool_use_id"] for e in turn2["events"]] == ["tu-ls", "tu-ls"]
    pair = await events(tool_use_id="tu-ls")
    assert [e["type"] for e in pair["events"]] == ["tool_call", "tool_result"]


async def test_events_truncate_long_strings(logs):
    _log(logs)

    (result,) = (await events(type="tool_result", turn=1, content_chars=100))["events"]

    assert result["content"] == "A" * 100 + "… [1,900 more characters]"
    (whole,) = (await events(type="tool_result", turn=1, content_chars=5000))["events"]
    assert whole["content"] == "A" * 2000


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"type": "bogus"}, "unknown event type bogus"),
        ({"type": []}, "type must be"),
        ({"limit": 0}, "limit must be 1..500"),
        ({"limit": 501}, "limit must be 1..500"),
        ({"offset": -1}, "offset must be >= 0"),
        ({"content_chars": 0}, "content_chars must be >= 1"),
        ({"turn": "1"}, "turn must be an integer"),
        ({"scope": 3}, "scope must be"),
        ({"tool_use_id": 3}, "tool_use_id must be"),
    ],
)
async def test_events_reject_bad_input(logs, kwargs, message):
    _log(logs)
    with pytest.raises(SessionsInputError, match=message):
        await events(**kwargs)


def _snapshot(directory):
    return {
        path.name: (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(directory.iterdir())
    }


async def test_no_function_writes_anything(home, logs):
    _log(logs)
    logs.write("other-01kx5yc7g0", logs.turn(1, "elsewhere", "ok"))
    before = _snapshot(logs.dir)
    home_before = sorted(path.name for path in home.iterdir())

    await find()
    await find("other")
    await search("first")
    await read(turn=-1)
    await events(type="tool_result")

    assert _snapshot(logs.dir) == before
    assert sorted(path.name for path in home.iterdir()) == home_before
    assert not (home / "cache" / "sessions").exists()
    assert not (home / "archie.db").exists()
