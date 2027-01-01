"""sessions.find and sessions.search."""

import pytest
from archie_agent.exec.plugin import install_context
from archie_plugins.sessions import find, search
from archie_plugins.sessions.errors import (
    SessionsInputError,
    SessionsNotFoundError,
    SessionsPolicyError,
)
from archie_shared.plugins import load_manifests
from sessions_fakes import CURRENT_ID, sessions_context

# ULID suffixes: 01kx5yc7g0 (2026-07-10) < 01kx77jkz8 (2026-07-11) < 01kx9x0000 (later).
OLD = "other-01kx5yc7g0"
NEW = "proj-01kx9x0000"


def test_manifest_needs_no_credential_and_reads_by_default():
    manifest = load_manifests()["sessions"]
    assert manifest.manifest.credential is None
    assert manifest.policy.read.enabled is True
    assert manifest.policy.write is None


async def test_find_current_session(logs):
    logs.write(CURRENT_ID, logs.turn(1, "Plan the migration", "Done."))
    logs.write(OLD, logs.turn(1, "old", "ok"))

    found = await find()

    assert found["session_id"] == CURRENT_ID
    assert found["current"] is True
    assert found["workspace"] == "proj"
    assert found["turns"] == 1
    assert found["first_prompt"] == "Plan the migration"
    assert found["started_at"] == "2026-07-11T00:00:01+00:00"
    assert found["models"] == [{"model": "m1", "turns": 1}]
    assert found["log_bytes"] > 0
    assert found["error"] is None


@pytest.mark.parametrize("prefix", ["01kx5y", "OTHER-01KX5", OLD])
async def test_find_by_full_id_or_prefix(logs, prefix):
    logs.write(CURRENT_ID, logs.turn(1, "a", "b"))
    logs.write(OLD, logs.turn(1, "c", "d"))

    found = await find(prefix)

    assert found["session_id"] == OLD
    assert found["current"] is False


async def test_find_ambiguous_prefix_lists_candidates_newest_first(logs):
    logs.write(CURRENT_ID, logs.turn(1, "a", "b"))
    logs.write(NEW, logs.turn(1, "c", "d"))

    with pytest.raises(SessionsInputError) as raised:
        await find("proj")

    message = str(raised.value)
    assert "matches 2 sessions" in message
    assert message.index(NEW) < message.index(CURRENT_ID)


async def test_find_lists_at_most_ten_candidates(logs):
    for n in range(12):
        logs.write(f"proj-01kx9x{n:04d}", logs.turn(1, "a", "b"))
    # A hyphenless stem has an empty ULID suffix; sorting it with the others must not fail.
    logs.write("projx", logs.turn(1, "no ulid suffix", "b"))

    with pytest.raises(SessionsInputError) as raised:
        await find("proj")

    message = str(raised.value)
    assert "matches 13 sessions" in message
    assert "and 3 more" in message
    assert message.count("proj-01kx9x") == 10
    assert message.index("proj-01kx9x0011") < message.index("proj-01kx9x0010")


async def test_one_parse_per_log_per_exec_call(logs, monkeypatch):
    import archie_plugins.sessions.data as data
    import archie_shared.session.index as index
    from archie_plugins.sessions import events, read

    logs.write(CURRENT_ID, logs.turn(1, "a", "b"))
    parsed = []
    real_read, real_summarize = data.read_events, index.summarize_log
    monkeypatch.setattr(data, "read_events", lambda p: parsed.append(p) or real_read(p))
    monkeypatch.setattr(index, "summarize_log", lambda p: parsed.append(p) or real_summarize(p))

    await find()
    await read()
    await events()
    await search("a")
    await search("b")

    # One parse for find/read/events, one for the first search; the second search reuses it.
    assert len(parsed) == 2


async def test_find_unknown_session(logs):
    logs.write(CURRENT_ID, logs.turn(1, "a", "b"))
    with pytest.raises(SessionsNotFoundError, match="no session log matches"):
        await find("nope-01")


async def test_find_current_outside_a_session(home, logs):
    logs.write(CURRENT_ID, logs.turn(1, "a", "b"))
    install_context(sessions_context(home, session_id=None))
    with pytest.raises(SessionsInputError, match="needs a running session"):
        await find()
    assert (await find(CURRENT_ID))["current"] is False


@pytest.mark.parametrize("bad", ["", "   ", None, 5])
async def test_find_rejects_blank_or_non_string(bad):
    with pytest.raises(SessionsInputError):
        await find(bad)


async def test_find_in_missing_directory(home):
    (home / "sessions").rmdir()
    with pytest.raises(SessionsNotFoundError):
        await find(CURRENT_ID)


async def test_find_unreadable_log(logs):
    (logs.dir / f"{OLD}.jsonl").write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(SessionsNotFoundError, match="can't be read"):
        await find(OLD)


async def test_search_matches_messages_newest_first(logs):
    logs.write(OLD, logs.turn(1, "Deploy the WAF rules", "ok"))
    logs.write(CURRENT_ID, logs.turn(1, "Tune the waf rate limit", "done"))
    logs.write(NEW, logs.turn(1, "unrelated", "nothing"))
    (logs.dir / "notes.txt").write_text("waf")

    result = await search("waf")

    assert [s["session_id"] for s in result["sessions"]] == [CURRENT_ID, OLD]
    assert result["total"] == 2
    assert result["notices"] == []
    assert result["sessions"][0]["snippets"] == ["tune the waf rate limit done"]


async def test_search_syntax_phrases_dates_and_workspace(logs):
    logs.write(OLD, logs.turn(1, "rate limit for gift links", "ok"))
    logs.write(CURRENT_ID, logs.turn(1, "limit the rate of gift links", "ok"))

    assert [s["session_id"] for s in (await search('"rate limit"'))["sessions"]] == [OLD]
    assert [s["session_id"] for s in (await search("gift after:2026-07-11"))["sessions"]] == [
        CURRENT_ID
    ]
    assert [s["session_id"] for s in (await search("gift before:2026-07-11"))["sessions"]] == [OLD]
    assert [s["session_id"] for s in (await search("workspace:oth"))["sessions"]] == [OLD]


async def test_search_limit_keeps_total_and_reports_bad_dates(logs):
    logs.write(OLD, logs.turn(1, "gift", "ok"))
    logs.write(CURRENT_ID, logs.turn(1, "gift", "ok"))

    result = await search("gift after:2026-13-01", limit=1)

    assert [s["session_id"] for s in result["sessions"]] == [CURRENT_ID]
    assert result["total"] == 2
    assert result["notices"] == ["Ignored after:2026-13-01: dates must be YYYY-MM-DD."]


async def test_search_snippet_is_bounded_and_marked(logs):
    prompt = ("x" * 300) + " needle " + ("y" * 300)
    logs.write(OLD, logs.turn(1, prompt, "ok"))

    (snippet,) = (await search("needle"))["sessions"][0]["snippets"]

    assert "needle" in snippet
    assert snippet.startswith("…") and snippet.endswith("…")
    assert len(snippet) <= 162


async def test_search_reports_unreadable_logs(logs):
    (logs.dir / f"{OLD}.jsonl").write_bytes(b"\xff\xfe")
    result = await search()
    assert result["sessions"][0]["session_id"] == OLD
    assert result["sessions"][0]["error"]


async def test_search_empty_or_missing_directory(home):
    assert await search() == {"sessions": [], "total": 0, "notices": []}
    (home / "sessions").rmdir()
    assert await search("x") == {"sessions": [], "total": 0, "notices": []}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"limit": 0}, "limit must be 1..200"),
        ({"limit": 201}, "limit must be 1..200"),
        ({"limit": True}, "limit must be an integer"),
        ({"query": 3}, "query must be a string"),
    ],
)
async def test_search_rejects_bad_input(kwargs, message):
    with pytest.raises(SessionsInputError, match=message):
        await search(**kwargs)


async def test_reads_disabled_by_policy(home):
    install_context(sessions_context(home, policy={"sessions": {"read": {"enabled": False}}}))
    with pytest.raises(SessionsPolicyError):
        await search()
    with pytest.raises(SessionsPolicyError):
        await find()
