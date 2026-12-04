# 106 — Test gaps: exec runner, file and web tools, and plugin policy

Status: done
Branch: build-it/106-exec-tools-test-gaps (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/106-exec-tools-test-gaps

## Objective

Mutation testing at `77c3f66` found mutations in the exec tool, the `read`/`write` file tools,
`web_fetch`, the plugin policy gate, the runner's audit record and the Notion scope check that
no test kills (GitHub issue #58). When done, re-applying each listed mutation by hand makes at
least one test fail, and the `web_fetch` tests run the real `httpx` client over
`httpx.MockTransport` with exact-length assertions.

## Context

- Spec: GitHub issue #58 (Items, Scope, "How to work this issue", "Done when"). Mutation
  details: brain `knowledge/archie-nexus/test-review-2026-12/recheck.md` (P2.7, P2.8, P2.9,
  table) and `knowledge/archie-nexus/test-suite-effectiveness-review-2026-10.md`.
- Prerequisite #53 merged as PR #63 (`74cb8d1`); `CONTRIBUTING.md` "Choosing tests" and
  "Writing reliable tests" apply: 60 s pytest-timeout, no fixed sleeps, no `pgrep`, no fixed
  `/tmp` names, no session env.
- Rechecked at `132c2a6`: every cited line still matches the issue (`exec/tool.py:115-122`,
  `:141-144`, `:178-179`; `fs.py:143-144`, `:153`, `:399`; `web.py:59`, `:71-72`, `:98-99`,
  `:106-108`, `:111`; `plugin.py:251-252`; `runner.py:194-196`; Notion `policy.py:94`).
- np1: the README (`plugins/notion/README.md:61-64`) says pages match only `pages` roots. The
  current `in_scope` already refuses a `page` whose ancestors include a scoped database (line 94
  only extends page roots to database resources), so np1 is a missing pin, not a bug.
- Parallel builds own other files: #57 (loop, harness, compaction, session_bus), #59
  (`shared/.../session/`, `models.py`, `brain.py`, `exec/tools/cache.py`), #61 (TUI). Open PR #64
  changes `tests/test_plugin_enabled.py` and `tests/test_plugin_manifest.py`.

## Baseline

- Check commands: `scripts/dev test <paths>`, `scripts/dev ruff check <files>`,
  `scripts/dev ruff format --check <files>`
- Setup: `scripts/dev sync`
- Setup leftovers: none (`.venv-archie` is gitignored; `git status --short` clean)
- Failing before this work: none. Targeted rows (exec/core tools, plugin SDK/runner/policy,
  notion plugin): 731 passed in 20.6 s.
- Not included: none
## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How `web_fetch` tests reach a fake server | Monkeypatch `httpx.AsyncClient` with a subclass that passes `transport=httpx.MockTransport(handler)` to the real client | Add a `transport` argument or module hook to `web.py`; keep `MagicMock` clients | `web_fetch` builds its client inside the function and its signature is model-facing, so a test seam would change production; the subclass runs the real redirect, status, header and timeout logic, which the `MagicMock`s skipped | self |
| D2 | Which `web_fetch` tests move | Every test in `TestWebFetch`, and the `_client_returning` helper is replaced | Only the two weak mode tests | The issue names global `MagicMock` patching as the defect; one transport helper avoids two styles in one class | self |
| D3 | np1: bug or pin | Pin: current `in_scope` refuses a `page` under a scoped database | Change `policy.py` | Line 94 grants page roots to database resources only; the README contract is already met | self |
| D4 | Where np1 is tested | `plugins/notion/tests/test_notion_reads.py`, through `get_page` with a scoped read policy, plus the database item under the same root allowed | A bare `in_scope` unit test | The public tool is the boundary users hit; the paired allowed case proves the denial is about type, not ancestry parsing | self |
| D5 | Where gate2/gate5 tests live | `tests/test_plugin_sdk.py`, through `build_context` | `tests/test_plugin_enabled.py`, `tests/test_plugin_manifest.py` | Open PR #64 edits those two files; `test_plugin_sdk.py` already tests `build_context` | self |
| D6 | How t7 cancels exec | Cancel a `run_exec` task once `on_start` has fired, then assert the runner's return code is `-SIGKILL`; a test `finally` kills the process if it is still alive | Drive cancellation through the harness | `run_exec` is the unit that owns the kill; the harness is #57's file | self |

## Requirements

- MUST kill each mutation listed in the issue: t7, t5, t3, web1, web2, web4, web5, web6, fs2, fs7,
  fs5, gate2, gate5, run3, np1.
  - AC: re-applying each mutation by hand makes at least one named test fail (table in the PR).
- MUST run the `web_fetch` tests through `httpx.MockTransport`, with exact-length assertions, and
  cover redirects, the size header and the generic `HTTPError` mapping.
  - AC: `tests/test_web_tools.py` has no `patch("httpx.AsyncClient", return_value=...)`; a
    redirect test, an exact `· 8000 chars` header test and an `httpx.ReadError` test pass.
- MUST assert literal values (no values recomputed with the production formula), use no fixed
  sleeps, and depend on no machine-wide state.
  - AC: review of the diff; targeted rows pass.
- MUST NOT change production code unless a test exposes a bug.
  - AC: `git diff main --stat` lists only tests and the plan (np1 is a pin, D3).

Out of scope: other mutation IDs (#57, #59, #61 own them), `exec/tools/cache.py`,
`conftest.py`, `tests/test_plugin_enabled.py`, `tests/test_plugin_manifest.py`.

## Design

### Overview

Test-only change. Each mutation gets an exact assertion at the public seam that executes the
mutated line: `run_exec`/`format_result`, the runner's `run()` envelope, the `read`/`write` tools,
`web_fetch`, `build_context`, and Notion `get_page`.

### Code structure

- `tests/test_exec_tool.py`: t7 (cancel kills runner), t3 (run root empty after success), t5
  (exact `format_result` with stderr).
- `tests/test_runner.py`: run3 (failing tool call recorded with `ok=False`), following
  `test_tool_error_surfaces`.
- `tests/test_exec_tools.py`: fs2 (exact paged `read` output), fs7 (exact 500-char cap), fs5
  (exact `write` line counts with and without a trailing newline).
- `tests/test_web_tools.py`: a `mock_http` fixture installing the D1 subclass; `TestWebFetch`
  rewritten on it; new redirect, generic-error and request-shape tests.
- `tests/test_plugin_sdk.py`: gate2 and gate5 via `build_context`, using its `_manifest` helper.
- `plugins/notion/tests/test_notion_reads.py`: np1 via `get_page`, following
  `test_get_page_denies_unrelated_resource`.

## Milestones

### [x] M1 — Exec, runner and file tool tests

- **Approach:** add the tests listed for `test_exec_tool.py`, `test_runner.py` and
  `test_exec_tools.py`. t7: start `run_exec` (with `python=sys.executable`, `run_root` in
  `tmp_path`) on `await asyncio.sleep(60)`, wait on an `asyncio.Event` set by `on_start`, cancel,
  await with `asyncio.wait_for(..., 10)`, assert `proc.returncode == -signal.SIGKILL`. ⚠️
  `argv_wrapper` runs `sh -c '...; exec "$@"'`, so the pid becomes Python and the code is -9.
- **Test seam:** `run_exec`, `format_result`, `run(run_dir)`, the `read` and `write` tools.
- **Deliverable:** t7, t5, t3, run3, fs2, fs7, fs5 each killed.
- **Verify:** `scripts/dev test tests/test_exec_tool.py tests/test_runner.py tests/test_exec_tools.py`
  passes; each mutation re-applied fails a new test.
- **Outcome:** Added `test_cancelled_run_exec_kills_the_runner`,
  `test_run_exec_removes_the_run_directory`, `test_format_result_includes_stderr`,
  `test_format_result_error_includes_stderr` (test_exec_tool.py);
  `test_failed_tool_call_is_recorded_as_not_ok` (test_runner.py; `main()` catches the error so
  the envelope is ok and only the audit record shows the failure);
  `test_read_page_header_names_the_next_offset`, `test_read_truncates_long_lines_at_500_characters`,
  `test_write_reports_the_line_count` (test_exec_tools.py). The three files: 101 passed in 5.8 s.
  Mutations re-applied with `/tmp/build106-mutate.py` (edit, run the named test, `git checkout`):
  t7 (kill and wait replaced by `pass`; fails `assert None == -SIGKILL`), t5, t3, run3, fs2, fs7,
  fs5 all failed; `git status` showed only test files afterwards.

### [x] M2 — web_fetch on httpx.MockTransport

- **Approach:** per D1/D2. Handlers return `httpx.Response`; errors are raised from the handler
  (`httpx.ReadTimeout`, `httpx.ConnectError`, `httpx.ReadError`). Assert whole results for text
  modes, e.g. `"URL: https://example.com\nType: text/plain · 8000 chars\n\n" + "x" * 8000`.
  Redirect: `302` with `Location` to a second path that returns the body. Request shape: the
  handler records the `User-Agent` and `request.extensions["timeout"]`.
- **Test seam:** `web_fetch` with the real `httpx.AsyncClient` over a mock transport.
- **Deliverable:** web1, web2, web4, web5, web6 killed; no `MagicMock` HTTP clients remain.
- **Verify:** `scripts/dev test tests/test_web_tools.py` passes; mutations re-applied fail.
- **Outcome:** `tests/test_web_tools.py` gained a `mock_http` fixture (`_MockHttp` handler plus
  an `httpx.AsyncClient` subclass over `httpx.MockTransport`); every `TestWebFetch` test uses it
  and `_client_returning` and `AsyncMock` are gone (`rg 'AsyncMock|_client_returning|patch("httpx'`
  finds nothing). Text-mode tests assert the whole result, e.g. `· 8000 chars` plus
  `"x" * 8000`. New: `test_sends_user_agent_and_30s_timeout`, `test_follows_redirects`,
  `test_other_http_error_raises_connection_error`. 80 passed in 0.5 s. Re-applied web1, web2,
  web4 (fails with the real `HTTPStatusError` for the 302), web5 and web6 (fails with the raw
  `httpx.ReadError`): all failed.

### [x] M3 — Plugin gate and Notion scope pins

- **Approach:** gate2: manifest `write: {enabled: false}`, snapshot write block with a scope and
  no `enabled` → `PolicyBlock(False, scope)`. gate5: mutate the snapshot's nested scope after
  `build_context`; the context's scope keeps the original literal. np1: read scope
  `databases: [DB]` set with the `policy` fixture (`plugins/notion/tests/notion_fakes.py`); `get_page` on a `page` whose ancestors are `[ITEM, DB]` raises
  `NotionPolicyError`; a `database_item` with ancestors `[DB]` is returned.
- **Test seam:** `build_context`; Notion `get_page`.
- **Deliverable:** gate2, gate5, np1 killed.
- **Verify:** `scripts/dev test tests/test_plugin_sdk.py plugins/notion/tests` passes; mutations
  re-applied fail.
- **Outcome:** Added `test_build_context_block_without_enabled_keeps_the_manifest_default` and
  `test_build_context_scope_is_a_copy_of_the_snapshot` (`tests/test_plugin_sdk.py`), and
  `test_database_root_authorises_its_items_but_not_pages_below_them`
  (`plugins/notion/tests/test_notion_reads.py`). np1 passed on unchanged code, confirming D3 (no
  bug). 120 passed in 2.4 s. Re-applied gate2 (`True if enabled is None`), gate5 (no
  `deepcopy`) and np1 (`policy.py:94` also matching `databases` roots for pages): all failed
  (np1 with `DID NOT RAISE NotionPolicyError`).

## Deviations

## Risks

- t7 spawns a real runner process; a test-level `finally` kills it so a mutation can't leak it.

## Review

- Plan review: self-review (no subagent tool in this session), one pass against
  `PLAN-REVIEW.md`, codebase claims checked by reading the named files.
  - ℹ️ Milestones are grouped by test area, not vertical slices: accepted, the change is
    test-only and each milestone has its own observable kill set and Verify.
  - ⚠️ D1 still patches `httpx.AsyncClient`: accepted and recorded. The patch is
    test-scoped (`monkeypatch`) and installs a real client subclass, so the defect the issue
    names (MagicMocks skipping redirect, status and header logic) is gone.
  - ℹ️ M3 np1 should use the Notion `policy` fixture rather than patching `require_read`, so
    scope parsing runs too: fixed in M3 Approach.
  - No ❌, so no second pass.
- Code review: self-review (no subagent tool in this session), `general` role against
  `CODE-REVIEW.md` over `132c2a6...HEAD` (7 files). `risk` skipped: the diff is tests and the
  plan only, with no external input, shell or SQL construction, public interface or hot path.
  One round, no ❌ or ⚠️. Checked: each new test asserts literals at a public seam
  (`run_exec`, `format_result`, `run()`, `read`/`write`, `web_fetch`, `build_context`,
  `get_page`); deadlines are condition waits (`asyncio.wait_for` on an `Event` and on the task),
  not sleeps; the t7 test kills a leaked runner in `finally`; `mock_http` is undone by
  `monkeypatch`. The run3 test pins the audit `args` summary (`path='missing.txt'`), which is
  the record's format, not private state: kept.
- Merge risk: Low: only tests change; the worst case is a flaky new test, and the one that
  spawns a process waits on conditions with 10 s deadlines and cleans up after itself.

## Outcome

Tests now kill all 15 listed mutations; no production code changed (np1 was already correct,
D3). Evidence: each mutation re-applied by hand failed its named test (Outcome lines in M1-M3);
targeted rows passed after each milestone; `scripts/dev test` 6341 passed, 1 warning in
212 s; `scripts/dev ruff check .` clean. Dropped items: none, every cited line still matched at
`132c2a6`. Not verified: nothing.

PR: https://github.com/simon-downes/archie-nexus/pull/67
CI: none (no checks reported on the PR)

## Follow-ups