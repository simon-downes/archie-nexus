# 111 — Fix the Kiro question race; close test gaps in the Kiro backend

Status: done
Branch: build-it/111-kiro-question-race (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/111-kiro-question-race

## Objective

GitHub issue #56. A Kiro `question` call that Kiro fails before the MCP call registers it
(K0) leaves an answerable but dead question, and a "blocked" status, until the turn ends.
Fix that, then add tests so that each mutation the December 2026 review found surviving in
the Kiro backend and its agent-side helpers (about 38) fails at least one test.

## Context

- Spec: issue #56 (Items, Scope, How to work this issue, Done when). Mutation details:
  brain `knowledge/archie-nexus/test-review-2026-12/agent-kiro.md`, at `77c3f66`.
- #53 (PR #63) is merged: per-test 60 s timeouts, the fake's `FAKE_KIRO_GATE_DIR` gates,
  the `tool.pid` file, and a deterministic `test_restart_kills_orphaned_tool_processes`.
- The issue says to wait for #51; #51 was replaced by open PR #64. The user chose to
  handle #64 later: this build works against `main` and expects a rebase conflict with #64
  in `kiro/harness.py`, `host_config.py` and their tests.
- K0 facts: `QuestionBroker.cancel()` is a no-op with nothing pending; the harness cancels
  only a pending question on a `failed` question result; `kiro_question_tool` mints a
  fresh ULID, so nothing links ACP's `toolCallId` to the MCP call. Real Kiro frame logs
  (`~/.nexus/logs/kiro/*.acp.jsonl`) show `tool_call` frames for `@archie/question`
  carrying the model's input as `rawInput` (`question`, `options`, `recommended`), the
  same object the MCP call gets.
- The MCP server marks only `shell` errors as `isError`, so a rejected second question
  ("another question is already waiting") comes back `completed`; only Kiro's own
  failure (timeout, interrupt) comes back `failed`.
- Parallel builds own other files: #54 (orchestrator access/login, `tests/conftest.py`
  `_login_bypass`), #55 (lifecycle, docker, auth, credentials), #60 (`kiro_titles.py` and
  its tests).
- No subagent tool is available in this session: plan and code review are self-reviews
  against the build-it reference files; the parent runs an independent review afterwards.

## Baseline

- Check commands: `scripts/dev test <paths>`, `scripts/dev ruff check <files>`,
  `scripts/dev ruff format --check <files>`.
- Setup: `scripts/dev sync`.
- Setup leftovers: none (only ignored `.venv-archie/` and caches).
- Failing before this work: none. The Kiro row, the agent-app row and
  `tests/test_oom_tools.py` together: 291 passed in 51 s.
- Not included: the user's untracked `plans/060*` and `plans/070*` (other checkout).

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | K0: what an `ask` that arrives after Kiro failed its call does | The harness keeps a per-turn tombstone keyed by the question text; an `ask` with that text consumes it and returns `Error: Kiro ended the question tool call before an answer` at once, without registering | Turn-end backstop only (stale "blocked" status for the rest of the turn); an unkeyed tombstone (would abandon a later, legitimate question) | MCP never sees `toolCallId`; `rawInput` on the ACP frame equals the MCP arguments, and the question text is the field `_parse` keeps verbatim (stripped) | self |
| D2 | A `failed` question result while a *different* question is pending | Leave the pending one; tombstone the failed call's text | Cancel whatever is pending (current) | With two calls in flight, the failed one may be the unregistered second; cancelling the first loses the user's question | self |
| D3 | A `failed` question result whose input is unknown | Cancel the pending question as before; no tombstone | Tombstone that matches any text | Keeps today's behaviour for the registered case without risking a wrong match | self |
| D4 | Where the tombstone lives | `KiroHarness` (question wrapper becomes a bound closure); `QuestionBroker` unchanged | In `QuestionBroker` | The native backend cancels its own tool calls and never needs it; keeps `question.py` a shared contract | self |
| D5 | Tombstone lifetime | Cleared at turn end (`handle_message`'s `finally`) and on an unexpected Kiro exit; not on interrupt, because Kiro fails the open call after the interrupt and the late `ask` must still end at once | Kept across turns | A failed call from turn N must never abandon a question in turn N+1 | self |
| D6 | How tests exercise new fake behaviour | New fake turns/scenarios in `tests/fake_kiro.py` (`question_early_fail`, `question_end`, `secret`, `no_archie_tools`, `spawn_child`; `sessionId` checks) | Mocking `AcpClient` | Existing tests drive the real subprocess fake; keeps one pattern | self |
| D7 | Fake's response to an unknown `sessionId` | `session/prompt`: JSON-RPC error `-32602 unknown session`; `session/cancel`: ignored and recorded | Accept silently (current) | Matches real Kiro rejecting unknown sessions; existing tests then kill kr29/kr34 | self |
| D8 | A security test that fails on current code | Treat as a bug: fix the code with the failing test first | Record only | Issue and parent instructions | user (parent) |

## Requirements

- MUST end a question that Kiro fails before the MCP call registers it without waiting for
  the turn to end.
  - AC: a direct `_on_notification` test (question `tool_call`, then `failed`, then the
    MCP handler) gets the abandoned error at once, `pending_question` stays `None`, and the
    test fails on `main`.
  - AC: an e2e fake turn (`question_early_fail`) where Kiro fails the call before the MCP
    request starts finishes with `question_after_fail` = the abandoned error and no
    "blocked" status.
- MUST NOT abandon or cancel a different question because of a failed call.
  - AC: unit test: question A pending, failed update for B (different text) leaves A
    pending and answerable; B's later `ask` gets the abandoned error.
  - AC: a tombstone left in turn N does not affect a question in turn N+1.
  - AC: `test_a_second_question_does_not_cancel_the_first` still passes.
- MUST make each listed mutation (K0/kr25/kr26, 9 P1, 14 P2, 15 P3 IDs) fail at least one
  test, or record why it is dropped (obsolete or equivalent).
  - AC: the PR's mutation table: ID, test, "re-applied and failed".
- MUST fix, with a test that failed first, any item whose new test fails on current code.
- MUST follow CONTRIBUTING's "Writing reliable tests": 60 s timeout, no fixed sleeps,
  no `pgrep` or fixed `/tmp` names, no session env; exact literal assertions.
- MUST keep every touched area's test row passing, then the full suite.

Out of scope: #64's credential changes; `kiro_titles.py` (#60); orchestrator files;
`tests/conftest.py`.

## Design

### Overview

K0: the harness remembers, for the current turn, the text of each question call Kiro
failed with no matching question pending. The MCP question wrapper checks that list before
asking the broker. Everything else is tests, plus small fake extensions.

### Code structure

- `agent/src/archie_agent/kiro/harness.py`: new `question_text(arguments)` and
  `AbandonedQuestions` (tombstone texts for the turn, plus `asking`: question id → text
  for the ask waiting in the broker); `kiro_question_tool(broker, abandoned)` consumes a
  tombstone before asking; `KiroHarness._question_failed` implements D1–D3;
  `handle_message`'s `finally` and `_on_exit` clear the tombstones.
- `agent/src/archie_agent/kiro/translate.py`: `TurnTranslator.tool_input(call_id)`.
- `tests/fake_kiro.py`: new turns and scenarios (D6, D7).
- Tests: `tests/test_kiro_harness.py`, `test_kiro_translate.py`, `test_kiro_mcp.py`,
  `test_kiro_agent_files.py`, `test_kiro_acp.py` (new, kr01), `test_question_tool.py`,
  `test_oom_tools.py`, `test_host_config.py`, `test_local_api.py`,
  `test_runtime_env_live.py` (the existing `_runtime_env.py` tests; not in the issue's
  test list but in the agent-app row), `test_agent_shutdown.py`.

### Data flow (K0)

- Registered first (today's path): MCP `ask` registers A → `failed` for A → texts match →
  `cancel(QUESTION_ABANDONED)`.
- Failed first (K0): `failed` for A, nothing pending → tombstone A's text → MCP `ask(A)`
  consumes it and returns the abandoned error; nothing is published.
- Two in flight: A pending, `failed` for B (other text) → tombstone B; A stays. Same text:
  A is cancelled (ambiguous; same question to the user), no tombstone.
- Turn end / unexpected exit: pending cancelled (existing), tombstones cleared.

## Milestones

### [x] M1 — Fix the Kiro question race (K0, kr25, kr26)

- **Approach:** write the failing `_on_notification` unit test first (pattern:
  `test_subagent_context_frame_is_ignored`), then implement D1–D5. Add fake turns
  `question_early_fail` (fails `tc_q` before starting the MCP call, then calls it and
  records `question_after_fail`) and `question_end` (starts the MCP question, returns
  `end_turn` once the test opens a gate, without awaiting it) for kr25.
- **Test seam:** `KiroHarness._on_notification` + the MCP question handler via
  `harness._mcp.call`; `handle_message` against the fake.
- **Edge cases:** failed update without `rawInput` → translator's stored input; unknown
  input → D3.
- **Deliverable:** K0 fixed; K0, kr25, kr26 killed.
- **Verify:** `scripts/dev test tests/test_kiro_harness.py tests/test_question_tool.py` passes;
  new K0 test fails on `main`'s harness.
- **Outcome:** `AbandonedQuestions` and `question_text` in `harness.py`,
  `KiroHarness._question_failed`, `TurnTranslator.tool_input`; fake turns
  `question_early_fail` and `question_end`; docs/kiro.md updated. Before the fix, 3 of the
  6 new tests failed: `test_question_failed_before_it_registers_ends_at_once` (timed out
  waiting), `test_question_failed_by_kiro_before_the_mcp_call`, and
  `test_a_failed_call_for_another_question_leaves_the_pending_one`, which shows a second
  bug: a failed call cancelled a *different* pending question. After: Kiro row + agent-app
  row + `test_oom_tools.py` 297 passed in 55 s; ruff clean.

### [x] M2 — Cover the P1 gaps (kr02, kr03, kr11, kr55, kr54, kr42, kr52, kr24)

- **Approach:** fake `secret` turn prints `KIRO_API_KEY` to stderr and puts it in one
  frame; assert `[redacted]` in caplog and the frame log. MCP tests for the loopback bind
  (URL host and socket address), a POST with `Host: evil.example:<port>` (expect 421 or
  403), and the latch (`cancel_all()` then a `shell sleep 30` that ends in error within
  3 s, then `reset()` and a successful call). Translator test for `finish()` with an open
  tool (error and cancelled). kr24: run the restart-orphan test with the mutation 5 times.
- **Test seam:** `KiroHarness`/`AcpClient` with the fake; `ArchieMcpServer` over HTTP;
  `TurnTranslator`.
- **Deliverable:** P1 mutations killed, or fixed if a test shows a bug.
- **Verify:** Kiro row passes.
- **Outcome:** the fake prints the key to stderr and echoes it in its `initialize` result;
  `test_stderr_filter`, `test_startup_sets_config_…` and `test_kiro_stderr_goes_to_the_frame_log`
  assert `[redacted]`. New `test_serves_on_loopback_only`, `test_rejects_another_host_or_origin`
  (421 / 403; the current code was already correct), `test_a_call_after_cancel_all_dies_until_reset`,
  `test_finish_closes_tool_calls_that_never_got_a_result`; the restart-orphan test now
  checks call/result pairing. Mutations kr02, kr03, kr11, kr55, kr54, kr42, kr52 each
  re-applied and failed; kr24 re-applied and failed 5 of 5 runs. Three rows: 301 passed
  in 53 s.

### [x] M3 — Cover the P2 gaps

- **Approach:** one test per ID per the brain report's "Fix" lines: kr13, kr87, kr29/kr34
  (fake `sessionId` check, D7), kr08 (fake `spawn_child` writes a child pid; dead after
  `close()`), kr20 (`no_archie_tools`), kr60, kr48, kr43, kr73, kr70, kr80, kr111, kr110,
  kr131 (Kiro shutdown via `_end_active_turn`).
- **Test seam:** as named per ID.
- **Deliverable:** P2 mutations killed.
- **Verify:** Kiro row, agent-app row and `tests/test_oom_tools.py` pass.
- **Outcome:** fake: `sessionId` checks on prompt and cancel (D7), `no_archie_tools` and
  `spawn_child` scenarios. Tests per ID in harness, translator, agent-files, question,
  OOM (both fixtures now start at 5 kills) and runtime-env files. All 14 P2 mutations
  re-applied and failed. kr70 first failed only by the 60 s timeout through the WebSocket
  test, so a direct broker test was added; it fails at once. Three rows: 311 passed in
  57 s. No P2 test found a bug in the current code.

### [x] M4 — Cover the P3 gaps

- **Approach:** kr01 (new `tests/test_kiro_acp.py`: a tiny inline ACP agent answering two
  requests in reverse order), kr15, kr23, kr31, kr132, kr63, kr68, kr40, kr47, kr72
  (deterministic interleave via a blocking `on_change`), kr74, kr76, kr92, kr93, kr100
  (pre-existing 0755 dir).
- **Test seam:** as named per ID.
- **Deliverable:** P3 mutations killed or recorded as dropped/equivalent.
- **Verify:** the three rows pass.
- **Outcome:** new `tests/test_kiro_acp.py` (inline agent answering in reverse order);
  fake `switch_collection` scenario; tests per ID in the harness, translator, question,
  local-API and host-config files. All 15 P3 mutations re-applied and failed; kr100 is not
  equivalent once the socket directory already exists as 0755, so it is tested, not
  dropped. No P3 test found a bug. Three rows: 326 passed in 60 s.

## Deviations

## Risks

- If real Kiro passes MCP arguments that differ from `rawInput` in the question text, a
  registered question failed by Kiro is no longer cancelled at once (D2) and falls back to
  the turn-end backstop. The real frame logs show identical objects; not verified against
  Kiro's MCP traffic.
- Kiro tests spawn subprocesses and share 4 CPUs with three other builds; timing flakes
  are fixed by gating, not sleeps.

## Review

- Plan review: one self-review pass against PLAN-REVIEW.md (no subagent tool in this
  session). Fixed: D5 no longer clears tombstones on interrupt (Kiro fails the call after
  the interrupt, so clearing then would reopen K0); `_runtime_env.py` tests named
  (`test_runtime_env_live.py`); `test_kiro_acp.py` marked new.
- Code review: self-review in the `general` and `risk` roles against CODE-REVIEW.md (no
  subagent tool in this session; the parent runs an independent review). `risk` ran
  because the change handles external input (ACP frames, MCP tool arguments). Fixed:
  `kiro_question_tool`'s optional `abandoned` argument had one caller, so it is now
  required; the plan's Code structure now names `AbandonedQuestions`. Accepted, not
  changed: `test_question_failed_by_kiro_before_the_mcp_call` waits on the private
  `harness._abandoned` as its sync point, because the only public signal (the logged
  `tool_result`) is written before the tombstone is recorded; `test_restarts_outside_the_
  window_are_forgotten` drives `_can_restart` directly, since the window can't be
  waited out without patching `time.monotonic`, which asyncio also uses. Risk: tombstones
  are bounded by the question calls in one turn and cleared at turn end; no new input
  reaches a shell or the log unredacted; the MCP server's exposure is unchanged and now
  tested.
- Merge risk: Low: the only production change is the Kiro question path; a wrong match
  falls back to the existing turn-end clear, and the rest of the diff is tests.

## Outcome

K0 fixed: a question call Kiro fails before its MCP request arrives now ends at once
with the abandoned error, matched by question text and scoped to the turn; a failed call
no longer cancels a different pending question (a second bug, found by
`test_a_failed_call_for_another_question_leaves_the_pending_one`). Every listed mutation
(K0, kr25, kr26, 8 P1, 15 P2, 15 P3: 41 IDs) was re-applied by hand and failed at least one test;
none was dropped. kr24 failed 5 of 5 runs. Evidence: the three targeted rows 326 passed;
full suite 6358 passed in 222 s; ruff check and format clean on every changed file.
Not verified: that real Kiro passes MCP arguments identical to the frame's `rawInput`
(frame logs show identical objects; MCP traffic not captured).

PR: https://github.com/simon-downes/archie-nexus/pull/72
CI: none (the repository has no CI checks on this PR)

## Follow-ups

- Rebase on PR #64 when it merges: it touches `kiro/harness.py`, `host_config.py`,
  `tests/test_kiro_harness.py`, `test_host_config.py`, `test_local_api.py` and
  `test_kiro_credits.py`.
