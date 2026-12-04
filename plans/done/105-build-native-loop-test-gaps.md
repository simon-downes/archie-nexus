# 105 — Test gaps: native agent loop, harness and compaction

Status: done
Branch: build-it/105-native-loop-test-gaps (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/105-native-loop-test-gaps

## Objective

GitHub issue #57: mutation testing at `77c3f66` found mutations in the native agent loop, harness,
compaction and session bus that no test catches, plus two pieces of dead code and one test that
recomputes its expected value with the production formula. When done, each listed mutation
re-applied by hand fails at least one test, the dead code is gone, and the literal is fixed.

## Context

- The issue is the spec (no interview: the builder can't reach the user). Mutation details come
  from the brain entries `knowledge/archie-nexus/test-review-2026-12/recheck.md` and
  `knowledge/archie-nexus/test-suite-effectiveness-review-2026-10.md`.
- Prerequisite #53 merged as PR #63 (`74cb8d1`). None of the Scope files changed between
  `77c3f66` and `132c2a6` (`git diff 77c3f66 --stat` on them is empty), so every line number in
  the issue still holds and no item is obsolete.
- Scope: `agent/src/archie_agent/{loop,harness,compaction,session_bus}.py` and
  `tests/test_{loop,harness,compaction,compaction_harness,session_bus}.py`. Parallel issues #58,
  #59 and #61 own exec/tools, shared session/models/brain, and the TUI.
- Test rules from `CONTRIBUTING.md` ("Writing reliable tests"): 60 s timeout, no fixed sleeps, no
  machine-wide state, no session env.

Item locations (verified in the worktree):

| ID | Location | Mutation |
|---|---|---|
| loop8 | `loop.py:221-229` | failed request reported as `completed` |
| loop9 | `loop.py:271` | tools run when `stop_reason != "tool_use"` |
| loop6 | `loop.py:257-260` | repair turns appended to a local list then dropped (dead) |
| h2 | `harness.py:380` | `_over_limit` `>=` → `>` |
| h3 | `harness.py:369` | output reserve not capped at 16,384 |
| h4 | `harness.py:393` | cold-cache TTL `>` → `>=` |
| h8 | `harness.py:978` | `task` result starting `Error:` not flagged |
| h9 | `harness.py:1023` | `result_bytes` counts characters |
| h15 | `harness.py:1050` | SIGKILL fallback never scheduled |
| cmp1 | `compaction.py:67-73` | 95% clamp never changes the result (dead) |
| cmp2 | `compaction.py:224` | `fit_rounds` `<=` → `<` |
| cmp3 | `compaction.py:151` | result budget iterated oldest-first |
| bus2 | `session_bus.py:56-57` | targeted persisted events accepted |
| lit | `tests/test_compaction_harness.py:650` | expected cost recomputed with the formula |

## Baseline

- Check commands: `scripts/dev test <paths>` (targeted row: `tests/test_loop.py
  tests/test_harness.py tests/test_compaction.py tests/test_compaction_harness.py
  tests/test_session_bus.py tests/test_native_dispatch.py tests/test_task_tool.py
  tests/test_subagent_interrupt.py tests/test_prompt_caching.py tests/test_bedrock.py
  tests/test_bedrock_openai.py tests/test_openai_api.py tests/test_ollama.py`),
  `scripts/dev ruff check <files>`, full `scripts/dev test` once at review.
- Setup: `scripts/dev sync`.
- Setup leftovers: none (`git status --short` clean after sync).
- Failing before this work: none (targeted row: 216 passed).
- Not included: none.

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | loop6 dead repair appends | Remove the two `working_messages.append` calls and their import; keep the yielded cancelled `ToolResult` events | Return the repaired history from `run_loop` | The harness already rebuilds history from the yielded events (`harness.py:907-910`); returning it would change the generator contract for one dead path | self |
| D2 | cmp1 redundant 95% clamp | Remove the clamp and its warning: `limit = min(limit, cfg.tokens)` | Keep the warning only; raise the percent cap | `CompactionConfig.percent` is capped at 95 (`schemas.py:92`), so the percent limit already bounds the result; a warning saying "clamping" when nothing clamps is misleading. Config validation is #59/shared scope | self |
| D3 | Seam for h2/h3 limits | Call `AgentHarness._over_limit` directly at the exact boundary | Drive `handle_message` to an exact estimate | The estimate includes the system prompt and baseline, so hitting an exact token count end to end is brittle; existing tests already call `_before_request` directly | self |
| D4 | Seam for h8/h9 | Full harness turn with a replaced `task` / generic tool spec in `harness._registry`, asserting the persisted `ToolResult` event | Call `_execute_tool` directly | The persisted event is the observable contract; `tests/test_harness.py` already swaps registry specs | self |
| D5 | h15 SIGKILL test | Real child Python process that ignores SIGTERM, registered via `_on_proc_start`, then `interrupt()`; await `proc.wait()` with a 10 s deadline and assert `-SIGKILL` | Mock `call_later` / `kill_process_group` | A real process proves the fallback fires; the child prints `ready` after installing the handler, so there is no race and no sleep. Costs the fixed 2 s grace | self |

## Requirements

- MUST make each of loop8, loop9, h2, h3, h4, h8, h9, h15, cmp2, cmp3, bus2 fail at least one test
  when re-applied by hand.
  - AC: for each ID, the named test fails with the mutation and passes without it (PR table).
- MUST remove the dead code of loop6 and cmp1 without changing the compaction limit or the
  events `run_loop` yields. The cmp1 "clamping" warning goes with the clamp (D2).
  - AC: targeted row passes; `effective_limit(percent=95, tokens=990_000)` on a 1,000,000 context
    is still 950,000; the existing interrupt tests in `tests/test_loop.py` still pass unchanged.
- MUST replace the recomputed expectation at `tests/test_compaction_harness.py:650` with literals.
  - AC: the test asserts literal `tokens_before` and cost values.
- MUST keep new tests free of fixed sleeps, machine-wide state and session env.
  - AC: review of the diff; no `sleep(` with a constant, no `pgrep`, no fixed `/tmp` paths.

Out of scope: exec/tool mutations (t3, t5, t7: #58), shared session/models/brain (#59), the TUI (#61),
h14 (excluded by the review), `conftest.py`.

## Design

### Overview

Tests only, plus two dead-code removals. Each test asserts the exact boundary or ordering the
mutation breaks.

### Code structure

- `tests/test_loop.py`: RequestFinished status per outcome (loop8); tool_use with `max_tokens`
  doesn't execute tools (loop9).
- `tests/test_harness.py`: `task` `Error:` → `is_error` (h8); UTF-8 `result_bytes` (h9); SIGKILL
  fallback after SIGTERM is ignored (h15).
- `tests/test_compaction_harness.py`: `_over_limit` boundary and reserve cap (h2, h3); TTL exactly
  equal does not compact (h4); literal estimate (lit).
- `tests/test_compaction.py`: unequal results keep newest (cmp3); `fit_rounds` exact budget (cmp2);
  `effective_limit` test without the clamp warning (cmp1).
- `tests/test_session_bus.py`: targeted persisted event rejected, nothing appended or sent (bus2).

## Milestones

### [x] M1 — Loop and session bus gaps

- **Approach:** Add tests to `tests/test_loop.py` using `FakeLLMClient` and `_collect`, with a
  `request_context_factory` returning fixed `RequestContext`s. Add a bus test following
  `test_live_event_is_queued_without_persistence`. Remove the loop6 appends and update the harness
  comment at `harness.py:907-909` that refers to them.
- **Test seam:** `run_loop` events; `SessionEventBus.emit`.
- **Deliverable:** loop8, loop9, bus2 killed; loop6 removed.
- **Verify:** targeted row passes; each mutation re-applied fails its test.
- **Outcome:** Added `test_request_finished_status_per_outcome` (completed, no_usage, error after
  usage, interrupted) and `test_tool_use_without_tool_use_stop_reason_runs_no_tools` to
  `tests/test_loop.py`, and `test_persisted_event_cannot_be_targeted` to
  `tests/test_session_bus.py`. loop6: the two dead appends and their import are gone; the
  cancelled `ToolResult` events are still yielded; harness comment updated. `scripts/dev test
  tests/test_loop.py tests/test_session_bus.py`: 39 passed. Mutations re-applied by hand (script
  restores the file and checks it is byte-identical): loop8, loop9, bus2 each failed its test.

### [x] M2 — Harness gaps

- **Approach:** `tests/test_harness.py` with `_make_harness`; register a `ToolSpec` over `task`
  and a generic tool; FakeLLM issues the tool call. h15 per D5. `tests/test_compaction_harness.py`
  for h2/h3 (D3, with a `max_output_tokens` parameter on `_session_model`), h4 (`_cold_harness`,
  `clock.now += 300`) and the literal.
- **Test seam:** persisted `ToolResult` events; `AgentHarness.interrupt`; `_over_limit`;
  `handle_message` with the injected clock.
- **Deliverable:** h2, h3, h4, h8, h9, h15 killed; literal fixed.
- **Verify:** targeted row passes; each mutation re-applied fails its test.
- **Outcome:** `tests/test_harness.py`: `test_task_error_result_is_flagged` (both an `Error:`
  result and one that only contains it), `test_tool_result_bytes_count_utf8_bytes` (7 chars,
  10 bytes), `test_interrupt_kills_tool_process_that_ignores_sigterm` (2.0 s, the grace period).
  `tests/test_compaction_harness.py`: `test_over_limit_includes_the_boundary`,
  `test_output_reserve_is_capped_at_16384`, `test_cold_at_exactly_ttl_does_not_compact`, and
  `test_cold_cache_start_carries_next_request_estimate` now asserts `tokens_before == 200_006`
  and `$1.2500375`. `scripts/dev test tests/test_harness.py tests/test_compaction_harness.py`:
  69 passed. Re-applied and failed: h2, h3, h4, h8, h9, h15; dropping the cache-write rate from
  the estimate also fails the literal test.

### [x] M3 — Compaction gaps

- **Approach:** `tests/test_compaction.py`: two 40,000-byte results (sum over 65,536) keep only
  the newest; one-round transcript of exactly 36 bytes fits a 9-token budget and not 8. Remove the
  cmp1 clamp per D2 and update `test_effective_limit_uses_percent_and_clamped_tokens`.
- **Test seam:** `build_transcript`, `fit_rounds`, `effective_limit`.
- **Deliverable:** cmp2, cmp3 killed; cmp1 removed.
- **Verify:** targeted row passes; each mutation re-applied fails its test.
- **Outcome:** `tests/test_compaction.py`:
  `test_transcript_result_budget_prefers_newest_when_both_do_not_fit` and
  `test_fit_rounds_keeps_a_transcript_exactly_at_the_budget`; the effective-limit test is renamed
  `test_effective_limit_is_the_lower_of_percent_and_tokens` and keeps the 950,000 assertion.
  `effective_limit` is now `min(percent limit, tokens)`; the unused `logging` import and `log`
  went with the warning. Re-applied and failed: cmp3, cmp2. Targeted row: 227 passed; ruff
  check and format clean.

## Deviations

## Risks

- h15 test waits the real 2 s grace period; under CPU contention the 10 s deadline leaves margin.

## Review

- Plan review: self-review (no subagent tool in this session), one pass against
  `PLAN-REVIEW.md`. Fixed: ⚠️ the loop6/cmp1 requirement claimed "no observable change" although
  D2 drops a log warning; reworded to name what stays the same. Verified: `run_loop` copies
  `messages` into a local `working_messages` (`loop.py:183`) and returns right after
  `TurnInterrupted`, so the loop6 appends are unread; the harness rebuilds history from events
  (`harness.py:907-910`). No ❌, so no second pass.
- Code review: self-review in the `general` role against `CODE-REVIEW.md` (no subagent tool in
  this session), one round. `risk` skipped: the diff touches no external input, auth, secrets,
  shell or SQL construction, or public interface; the only non-test change removes dead code and
  a log warning. Findings: none ❌/⚠️. Checked: new tests use no timed sleeps in the test (the
  h15 child's `time.sleep(60)` is the process being killed, and `finally` kills it),
  `asyncio.sleep(0)` only yields to the bus sender as the existing bus tests do, no `pgrep`, no
  fixed `/tmp` paths, no env. Accepted coupling: `_over_limit`, `_on_proc_start` and
  `_registry` are private, per D3/D4 and existing tests. Not changed: the redundant local
  `ToolUseEvent, ToolUseStart` import inside the pre-existing
  `test_tool_round_trip_persists_and_broadcasts` (pre-existing, out of scope).
- Merge risk: Low: test-only apart from removing two unread appends and an always-redundant
  clamp; the full suite passes (6,334) and the compaction limit is unchanged for every valid
  config.

## Outcome

All 11 listed mutations (loop8, loop9, h2, h3, h4, h8, h9, h15, cmp2, cmp3, bus2) were re-applied
by hand and each failed its new test; loop6 and cmp1 dead code was removed; the
`test_compaction_harness.py` estimate uses literals. Nothing dropped: no Scope file changed
between `77c3f66` and `132c2a6`. Full `scripts/dev test`: 6,334 passed, 1 warning (216 s), no
flakes. Not verified: nothing.

PR: https://github.com/simon-downes/archie-nexus/pull/66
CI: none (no checks reported on the PR)

## Follow-ups
