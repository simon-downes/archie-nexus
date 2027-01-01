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

## Errors

Every function raises a typed error instead of returning one:

- `SessionsInputError`: an invalid argument, an ambiguous prefix, or `"current"` outside a
  session.
- `SessionsNotFoundError`: no session matches, or its log can't be read.
- `SessionsPolicyError`: reads are disabled by policy.

## Example

```python
async def main():
    found = await sessions.search('"rate limit" workspace:tillo after:2026-10-01', limit=5)
    return [(s["session_id"], s["first_prompt"][:80], s["snippets"]) for s in found["sessions"]]
```
