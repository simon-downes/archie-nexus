---
name: sessions
description: >
  Use to find, search and read Archie session logs (this session's or any other in the
  Nexus home) through the exec sessions namespace: look up a session by ID or prefix,
  search what users and agents said across sessions, read a session as condensed turns,
  and fetch raw events. Use when asked to "read the session log for ...", to recover
  earlier decisions or context, or to check what another session did. Read-only. Not for
  live sessions' state, messaging other sessions, or cost analysis.
---

# Sessions

## Global rules

- Call these functions only through `exec`, as `await sessions.<function>(...)`. Don't
  look for log files or parse the JSONL yourself: the functions know where the logs are
  and how to read them.
- The tools are **read-only**. Nothing here changes a log or a session.
- Every session in this home is visible, from every workspace.
- Reads are enabled by default. An admin can turn them off on the plugin's Settings page;
  every call then raises `SessionsPolicyError`.
- The exec result shown to you is capped at 32,000 characters, but data inside the script
  is not. Reduce results in the script and return only what you need.

## Naming a session

Every function that takes `session_id` accepts:

- `"current"` (the default): this session. Outside a session this raises
  `SessionsInputError`.
- A full session ID, such as `archie-01m8v0xqr9`.
- A prefix of the full ID (`archie-01m8v0`) or of the part after the last hyphen
  (`01m8v0`), in any case. A prefix that matches several sessions raises
  `SessionsInputError` listing up to 10 of them, newest first. Pick one, or ask the user.

## Choose the right function

| Need | Function |
|---|---|
| Check that a session exists, and get its workspace, start, turns, models and cost | `sessions.find` |
| Find the sessions that discussed something | `sessions.search` |
| Read what was asked, said and done, turn by turn | `sessions.read` |
| Exact text, a tool's full input or result, reasoning, or anything `read` leaves out | `sessions.events` |

## `sessions.find(session_id="current")`

Returns one session's summary:

```json
{"session_id": "archie-01m8v0xqr9", "workspace": "archie",
 "started_at": "2026-11-20T09:14:02+00:00", "turns": 12,
 "first_prompt": "first 300 characters of the first prompt",
 "models": [{"model": "bedrock/claude-sonnet", "turns": 12}], "cost_usd": 3.21,
 "error": null, "current": false, "log_bytes": 1843311}
```

`turns` counts the user's messages. `models` counts turns per model, most used first.
`started_at` is `null` when the ID has no timestamp.

## `sessions.search(query="", limit=20)`

Searches every session log in this home, newest first. It uses the same syntax as the web
session log viewer. Terms combine with AND and match case-insensitively:

- `word` or `"quoted phrase"`: a substring of a user or assistant message, the session ID,
  or the workspace. Tool calls and their results are not searched.
- `after:YYYY-MM-DD`: sessions that started on or after that UTC day.
- `before:YYYY-MM-DD`: sessions that started before that UTC day.
- `workspace:name`: the workspace equals or starts with `name`.

`limit` is 1..200. An empty query lists the newest sessions. The result is:

```json
{"sessions": [{"session_id": "...", "...": "the find() fields except current and log_bytes",
               "snippets": ["…lower-case text around the first match of a term…"]}],
 "total": 37, "notices": []}
```

- `total` counts every match before `limit`.
- `snippets` holds up to three 160-character excerpts, one per search term, in lower case.
- `notices` explains terms that were ignored, such as a malformed date.
- A log that can't be read is still listed, with `error` set.

Each search reads every log, which takes a few seconds. Search once with enough terms, and
reuse the result in the same script instead of searching in a loop.

## `sessions.read(session_id="current", turn=1, budget_tokens=8000)`

Returns whole turns, starting at `turn`, as many as fit in `budget_tokens`:

```json
{"session_id": "archie-01m8v0xqr9", "total_turns": 12,
 "turns": [{"turn": 1, "text": "## Turn 1\n\nUser:\n...", "cut": false}],
 "next_turn": 4}
```

- `turn` is a turn number (they start at 1), or a negative number counting back from the
  end: `turn=-1` is the last turn, and `turn=-3` is the last three. Pass `next_turn` back as
  `turn` to read the next page. `next_turn` is `null` after the last turn.
- `budget_tokens` is estimated as 4 characters per token. A page always holds at least one
  turn. If that turn alone is bigger than the budget, it is cut at the budget, `cut` is
  `true`, and a marker says how to get the rest.
- Each turn's text holds the user's message, the assistant's messages, one line per tool
  call (what it did, and the error if it failed), and one line per subagent with its
  status, cost, prompt and final reply. It also shows compaction and failure notices.
  Reasoning and tool results are left out.
- Caps: a message over 4,000 characters is cut with a marker. A turn with more than 40 tool
  calls shows the first 30 and last 10, with a line counting the rest.

Start with `sessions.read(id, turn=-3)` for how a session ended, or page from turn 1 for the
whole story. Use `sessions.search` first when you don't know which session to read.

## `sessions.events(session_id="current", type=None, turn=None, scope="any", tool_use_id=None, limit=50, offset=0, content_chars=500)`

Returns a session's raw events in log order:

```json
{"session_id": "archie-01m8v0xqr9",
 "events": [{"type": "tool_call", "turn": 3, "scope": null, "tool_use_id": "tooluse_1",
             "name": "shell", "input": {"command": "make test"}, "...": "..."}],
 "total": 42, "next_offset": 50}
```

- `type`: one event type or a list of them. The common ones are `user_message`,
  `assistant_message`, `assistant_reasoning`, `tool_call`, `tool_result`, `llm_request`,
  `turn_complete`, `turn_error` and `compaction_complete`. An unknown type raises
  `SessionsInputError` listing every valid one.
- `turn`: only events of that turn number (the numbers `sessions.read` shows).
- `scope`: `"any"` (the default) for every event, `None` for the main conversation only, or a
  subagent's scope. A subagent's scope is the `tool_use_id` of the `subagent` call that
  started it.
- `tool_use_id`: one tool call and its result.
- `limit` is 1..500 and `offset` is 0 or more. `total` counts every match, and
  `next_offset` is `null` on the last page.
- `content_chars` (1 or more): every string longer than this is cut and marked with the
  number of characters left out. Raise it to get a whole tool result or message.

## Errors

Every function raises a typed error instead of returning one:

- `SessionsInputError`: an invalid argument, an ambiguous prefix, or `"current"` outside a
  session.
- `SessionsNotFoundError`: no session matches, or its log can't be read.
- `SessionsPolicyError`: reads are disabled by policy.

## Examples

Find the sessions about a topic:

```python
async def main():
    found = await sessions.search('"rate limit" workspace:tillo after:2026-10-01', limit=5)
    return [(s["session_id"], s["first_prompt"][:80], s["snippets"]) for s in found["sessions"]]
```

Read how another session ended, then get one command's full output:

```python
async def main():
    page = await sessions.read("01m8v0", turn=-2)
    calls = await sessions.events("01m8v0", type="tool_call", turn=page["turns"][-1]["turn"])
    shell = [e for e in calls["events"] if e["name"] == "shell"][-1]
    result = await sessions.events("01m8v0", type="tool_result",
                                   tool_use_id=shell["tool_use_id"], content_chars=20000)
    return page["turns"][-1]["text"], result["events"][0]["content"]
```
