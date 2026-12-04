# 107 — Shared persistence test gaps

Status: done
Branch: build-it/107-shared-persistence-test-gaps (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/107-shared-persistence-test-gaps

## Objective

Close the mutation-testing gaps listed in GitHub issue #59 for the shared session log,
session accounting, cost model, tool cache, brain and orchestrator session index, and clean up
the two low-value tests it names. When done, re-applying each listed mutation by hand makes at
least one test fail, and the new tests assert literal values.

## Context

Issue #59 is the spec (no interview: the user can't be reached). Mutation IDs come from the
brain reports `knowledge/archie-nexus/test-review-2026-12/recheck.md` (table, P1.2, P2.9, P3)
and `knowledge/archie-nexus/test-suite-effectiveness-review-2026-10.md`. Line numbers there are
at `77c3f66`; rechecked against `132c2a6` during discovery:

| ID | Current location | Mutation (as rebuilt from the report) |
|---|---|---|
| log4 | `shared/src/archie_shared/session/log.py:95-100` | index/events updated before the disk write |
| log3 | `session/log.py:57-58` | scan accepts lines with an empty `id` |
| acc4 | `session/log.py:119` (`session_accounting`, not `accounting.py`) | `round(..., 6)` dropped |
| cost1 | `shared/src/archie_shared/models.py:77` | `> selected_threshold` dropped: last matching tier wins |
| cost4 | `models.py:497` | `>` becomes `>=`: cached + written == input treated as inconsistent |
| cost6 | `models.py:32-38` | `or value < 0` dropped |
| cache5 | `agent/src/archie_agent/exec/tools/cache.py:96` | `> self.max_bytes + 1` |
| br3 | `shared/src/archie_shared/brain.py:347-361` | rollback removed (0 coverage) |
| br4 | `brain.py:82-85` (parse) and `:317-318` (mutate) | tags type checks dropped |
| br5 | `brain.py:457` | name/tags/summary weights all 1 |
| si1 | `orchestrator/src/archie_orchestrator/session_index.py:163` | cache stamp ignores size |
| si6 | `session_index.py:136` | undated sessions sort first |

All twelve still apply. Current code is correct for every item as read: `append` already
writes before indexing, and `CostConfig.validate` already rejects negative rates. The literal
item is `tests/test_models_catalog.py:315`, unchanged.

Constraints: stay in the issue's Scope files; parallel builds #57, #58, #61 own other areas;
PR #64 owns `shared/.../credentials/`. Tests: no fixed sleeps, no machine-wide state, no session
env, 60 s timeout (`CONTRIBUTING.md` "Writing reliable tests").

## Baseline

- Check commands: `scripts/dev test <paths>`, `scripts/dev ruff check <files>`, `scripts/dev ruff format --check <files>`; full suite `scripts/dev test`.
- Setup: `scripts/dev sync`.
- Setup leftovers: none (`git status --short` clean).
- Failing before this work: none in the targeted files (86 passed: `tests/test_session_log.py tests/test_subagent_accounting.py tests/test_models_catalog.py tests/test_tool_cache.py tests/test_brain.py tests/test_session_index.py tests/test_017_features.py`).
- Not included: none.

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | cost6: change validation? | No code change; add a test that each negative rate field is rejected | Changing `Rate`/`CostConfig` | `validate()` already rejects `< 0` (`models.py:32-38`); `load_models` validates every catalogue entry, so the data has no negative rates; no consumer changes | self |
| D2 | Where the acc4 test lives | `tests/test_session_log.py` | `test_subagent_accounting.py` | `session_accounting` is in `session/log.py`; the subagent file tests `accounting.py` scope rollups | self |
| D3 | Legacy `MessageEntry` round-trips | Collapse the six into one equality round-trip in `test_session_log.py` | Moving them to migration tests | No migration test imports `MessageEntry`; moving would touch a file outside Scope | self |
| D4 | `test_017_features.py:32` tautology | Delete the line | Replace with a wire-format check | The preceding `decode(encode(status)) == status` already covers the field | self |
| D5 | Bug handling | A test that fails on current code is a bug: keep it, fix the code | Adjusting the test | Issue's "How to work" rule | self |
| D6 | si1 determinism | Set both mtimes to a fixed value with `os.utime(ns=...)` before each `summaries()` | Relying on mtime ticks | The report saw a 1-in-4 kill rate from mtime granularity | self |
| D7 | cache5 boundary | Fixed clock; a payload of a literal 100 bytes succeeds at `max_bytes=100` and fails at 99 | Measuring the payload with `json.dumps` in the test | Literal values, not the production formula | self |

## Requirements

- MUST make each of log3, log4, acc4, cost1, cost4, cost6, cache5, br3, br4, br5, si1, si6 fail at least one test when re-applied by hand.
  - AC: for each ID, the named test fails with the mutation and passes without it (recorded in Outcome and the PR).
- MUST replace the recomputed expected value at `tests/test_models_catalog.py:315` with a literal.
  - AC: the test compares against `1.0935`.
- MUST collapse the six legacy `MessageEntry` round-trips to one, and remove the tautology at `tests/test_017_features.py:32`.
  - AC: one `MessageEntry` test remains; `status.model_key == "haiku"` is gone.
- MUST fix the code, with a test that failed first, for any item whose new test fails on current code.
  - AC: the failing run is recorded in Outcome before the fix.
- MUST keep new tests deterministic: literal expected values, no sleeps, no wall-clock ordering, no machine-wide state.
  - AC: review of the diff; si1/si6 set mtimes explicitly.
- MUST pass the targeted files, then `scripts/dev test` in full.

Out of scope: other mutation IDs in the reports; `tests/test_compaction_harness.py:650` (owned by #57); conftest changes.

## Design

### Overview

Tests only, unless a new test fails on current code (D5). Each mutation gets a test at the
public boundary of its module that asserts the exact value the mutation would change; the
mutation is then re-applied by hand, the test seen failing, and the file restored with
`git checkout`.

## Milestones

### [x] M1 — Session log, accounting and legacy-test cleanup

- **Approach:** in `tests/test_session_log.py`: add `test_failed_append_is_not_indexed_and_retry_succeeds` (monkeypatch `archie_shared.session.log._append_serialized_event` to raise once, assert `read() == []`, then the retry returns `True`, `read() == [event]` and the file has one line); `test_scan_skips_lines_with_empty_id` (a valid encoded event with `id=""`, read is `[]`, warning logged); `test_session_accounting_rounds_cost_to_six_places` (two `LLMRequest`s with `cost_usd` 0.1 and 0.2 → `0.3`; one with 0.1234567 → `0.123457`). Collapse the six legacy tests to one round-trip. Delete the tautology in `tests/test_017_features.py`.
- **Test seam:** `SessionLog.append/read`, `session_accounting(path)`.
- **Deliverable:** log3, log4, acc4 killed.
- **Verify:** `scripts/dev test tests/test_session_log.py tests/test_017_features.py tests/test_session_index.py tests/test_orchestrator_metrics.py` passes; each mutation re-applied fails its test.
- **Outcome:** done. New tests pass on current code, so no bug: `append` already writes before indexing. Verify run: 57 passed. Mutations re-applied by hand and restored with `git checkout`: log4 (index before write) fails `test_failed_append_is_not_indexed_and_a_retry_succeeds`; log3 (empty-id check removed) fails `test_scan_skips_lines_with_an_empty_id`; acc4 (`round` dropped) fails `test_session_accounting_rounds_cost_to_six_places`. Six legacy round-trips collapsed to `test_legacy_message_entry_round_trips`; tautology removed from `test_017_features.py`.

### [x] M2 — Cost and cache limits

- **Approach:** in `tests/test_models_catalog.py`: `test_rate_selection_picks_highest_threshold_regardless_of_order` (highest tier listed first); `test_responses_usage_fully_cached_input_keeps_cache_categories` (`normalize_responses_usage(100, 20, 70, 30) == (0, 20, 70, 30)`); parametrised `test_negative_rate_is_rejected` over the four fields; replace the formula at `:315` with `1.0935`. In `tests/test_tool_cache.py`: `test_cache_size_limit_includes_exactly_max_bytes` per D7.
- **Test seam:** `CostConfig.get_rate/validate`, `normalize_responses_usage`, `ToolCache.set`.
- **Deliverable:** cost1, cost4, cost6, cache5 killed.
- **Verify:** `scripts/dev test tests/test_models_catalog.py tests/test_tool_cache.py` passes; mutations fail.
- **Outcome:** done; 40 passed. No bug: negative rates were already rejected (D1). Mutations re-applied and restored: cost1 (threshold comparison dropped) fails `test_rate_selection_picks_highest_threshold_regardless_of_order`; cost4 (`>=`) fails `test_responses_usage_fully_cached_input_keeps_cache_categories`; cost6 (`value < 0` dropped) fails all four `test_negative_rate_is_rejected` cases; cache5 (`> max_bytes + 1`) and the `>=` variant both fail `test_cache_size_limit_includes_exactly_max_bytes`. The `:315` literal (`1.0935`) fails when `cache_write` is billed at the `cache_read` rate.

### [x] M3 — Brain and session index

- **Approach:** in `tests/test_brain.py`: `test_index_write_failure_rolls_back_file_and_index` (monkeypatch `archie_shared.brain._write_index` to raise `OSError`; for an existing entry the file and `index.yaml` bytes are restored; for a new file it is removed); parametrised `test_entries_whose_tags_are_not_a_list_of_strings_are_rejected` for `rebuild_index` (tags `solo` and `[1]` excluded) and `mutate` (on an existing valid entry, both raise `BrainError` and leave the file unchanged); `test_search_weights_name_over_tags_over_summary` (entries dated 2000 so recency ≈ 0; scores rounded to 6 places equal 3.0, 2.0, 1.0). In `tests/test_session_index.py`: `test_index_rereads_a_file_whose_size_changes_at_the_same_mtime` (D6) and `test_undated_sessions_sort_after_dated_ones_newest_mtime_first` (two dated, two undated IDs, explicit mtimes; order b, a, newer-undated, older-undated).
- **Test seam:** `archie_shared.brain.mutate/rebuild_index/search`, `SessionIndex.summaries`.
- **Deliverable:** br3, br4 (both sites), br5, si1, si6 killed.
- **Verify:** `scripts/dev test tests/test_brain.py tests/test_session_index.py tests/test_exec_tools.py` passes; mutations fail.
- **Outcome:** done; with `tests/test_web_session_detail.py` added, 114 passed; the new tests passed 5/5 repeated runs. No bug. Mutations re-applied and restored: br3 (rollback skipped) fails `test_index_write_failure_rolls_back_file_and_index`; br4 at parse (whole check, or only the item check) and br4b at mutate (list check, or item check) each fail a case of `test_entries_whose_tags_are_not_a_list_of_strings_are_rejected`; br5 (weights 1/1/1) fails `test_search_weights_name_over_tags_over_summary`; si1 (stamp without size) fails `test_index_rereads_a_file_whose_size_changes_at_the_same_mtime`; si6 (undated first, and the reversed-mtime variant) fails `test_undated_sessions_sort_after_dated_ones_newest_mtime_first`.

## Deviations

## Risks

- br5 relies on the recency bonus `2*exp(-age/30)` being below 5e-7 for entries dated 2000 (true for any clock after mid-2001).

## Review

- Plan review: self-review (no subagent tool available in this session), one pass against `PLAN-REVIEW.md`. ℹ️ missing Design Overview (required for every plan): added. Codebase claims checked: every named file, test file and function exists; `session_logs` fixture (`tests/conftest.py:448`) supplies `llm(cost_usd=...)` for the acc4 test. No ❌.
- Code review: self-review (no subagent tool available), `general` role against `CODE-REVIEW.md`, one round. `risk` skipped: the diff changes only test files, so no external input, interface or hot path is touched. Fixed: ℹ️ stale module docstring in `tests/test_session_log.py` ("per-message schema" after the legacy tests went). Rejected: (1) the new failed-append test overlaps the tail of `test_session_log_rejects_live_events_and_distinguishes_append_failures`; that test's subject is live-event rejection and error type, so it stays as is. (2) monkeypatching the private `_append_serialized_event` and `_write_index` looks implementation-coupled, but each is the module's single storage boundary (the log one is documented as such) and the existing tests already patch `_append_serialized_event`; a real filesystem fault can't be injected at the index write alone without one.
- Merge risk: Low: only tests change; the worst case is a new test that is flaky or wrong, which fails visibly in CI and is reverted by dropping the test.

## Outcome

All twelve mutation IDs (log3, log4, acc4, cost1, cost4, cost6, cache5, br3, br4, br5, si1, si6) are now killed: each was re-applied by hand, its test failed, and the file was restored with `git checkout` (per-milestone Outcomes). None dropped; no bugs found, so no production code changed. Literal at the old `test_models_catalog.py:315` (`1.0935`); six legacy round-trips collapsed to one; tautology removed. Full suite: `scripts/dev test` 6334 passed, 1 warning (215 s); `scripts/dev ruff check .` and `ruff format --check tests` clean.

PR: https://github.com/simon-downes/archie-nexus/pull/65
CI: none (no checks reported on the PR)

## Follow-ups

- `tests/test_compaction_harness.py:650` recomputes an expected cost with the formula (owned by #57).
