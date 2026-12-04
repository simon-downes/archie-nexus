# 112 — Data views test gaps (issue #60)

Status: done
Branch: build-it/112-data-views-test-gaps (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/112-data-views-test-gaps

## Objective

Close the mutation-testing gaps that issue #60 lists in the orchestrator's data views,
title generation, the shared transcript model, `archie stats`, the CLI token store and the
Datadog log-config filter. When done, every listed mutation, re-applied by hand, makes at
least one test fail; any item whose new test fails on current code is fixed as a bug.

## Context

- Issue #60 ("Test gaps: insights, metrics, titles, transcript, stats and CLI login") is
  the spec. The interview budget is zero; every decision below is `self`.
- The findings and suggested test fixes are in the brain report
  `knowledge/archie-nexus/test-review-2026-12/data-cli.md` (section 2 and the mutation
  table), written at `77c3f66`. dt81/dt82 belong to #55; dt88 and the `login.py`
  interval bug were fixed by #53 (`test_device_login_waits_five_seconds_when_the_grant_has_no_interval`).
- Rechecked at `132c2a6`: every mutation site still exists with the same code
  (`brain_web.py:242`, `transcript.py:78-83,784`, `insights.py:207,317,341-345,466-467`,
  `stats.py:46-63,394`, `metrics.py:444-448`, `titles.py:215`, `kiro_titles.py:174-175`,
  `login.py:110,132-133`, `datadog/log_config.py:31`). No item is dropped as obsolete.
- PR #64 (open, `build-it/104-shared-home-credentials`) touches `kiro_titles.py`,
  `titles.py`, `insights_web.py`, `tests/test_kiro_titles.py`, `test_session_titles.py`
  and `test_orchestrator_metrics.py`; a rebase conflict is expected. Work is against
  current `main`.
- Parallel builds own other files: #54 (orchestrator access, `login_web.py`, `users.py`),
  #55 (lifecycle, auth, credentials, `pages.py`), #56 (`agent/src/archie_agent/kiro/`).
- Test rules from `CONTRIBUTING.md`: 60 s timeout, no fixed sleeps, no `pgrep` or fixed
  `/tmp` names, no session env; literal expected values.

## Baseline

- Check commands: `scripts/dev test <paths>` (CONTRIBUTING rows: metrics/insights/titles,
  other CLI code, orchestrator pages for `test_web_brain.py`, the datadog plugin row),
  `scripts/dev ruff check <files>`, `scripts/dev ruff format --check <files>`; full
  `scripts/dev test` at stage 4.
- Setup: `scripts/dev sync`.
- Setup leftovers: none (`git status --short` clean after sync).
- Failing before this work: none. Targeted rows (metrics/insights/titles row plus
  `test_web_brain.py`, `test_transcript_model.py`, `test_cli_login.py`,
  `plugins/datadog/tests`): 815 passed in 18 s.
- Not included: none (the user's untracked `plans/060*`/`070*` files are in their checkout,
  not this worktree).

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Where new tests go | Extend the existing test file for each module (Scope list) | New test files | The issue's Scope names these files; keeps the parallel-issue file split clean | self |
| D2 | Production code changes | None unless a new test fails on current code (then fix as a bug) | Refactors for testability | Issue: current code is believed correct; only bugs warrant a code change | self |
| D3 | dt03/dt04/dt12 fixture | Assert on the existing `db` fixture for dt03/dt12; a dedicated seven-model fixture inside the dt04 test | Grow the shared `db` fixture to seven models | Growing `db` would change many existing literal totals | self |
| D4 | dt16/dt17 seam | Parametrised unit tests on the private `_bytes`, `_duration`, `_ms`, `_money` helpers | Only through CLI output | The fixture has no byte/duration values large enough; the report recommends unit tests | self |
| D5 | dt18 seam | `archie stats models` table output, with a fixture request carrying input/cache tokens | Unit-test `render_models` with a dict | CLI output is the user-visible contract | self |
| D6 | dt07 fixture | Add `context_tokens=5000` to child request `ac0` in the shared `db` fixture | New fixture | Only `context_tokens` assertions on root rows read it; turn 1 must stay 500 | self |
| D7 | dt23 seam | New `test_orchestrator_metrics.py` test: Kiro session where a child native request (scope, model `m2`) precedes a tool call that resolves to it; after the root Kiro `llm_request`, that row keeps its own timestamp/model | Extend the existing backfill test | Keeps the existing literal-row test readable | self |
| D8 | dt85/dt87 seam | `login.save_token`/`load_token` with `XDG_CONFIG_HOME` per test (existing conftest) | Calling `_expired` directly | Public token-store functions are what the CLI uses | self |
| D9 | dt99 seam | Add a mixed-case name/lowercase query case (and the reverse) to the existing parametrised pipeline filter test | New test function | Existing parametrised test already exercises `_matches` | self |
| D10 | Reviewers | Self-review against `PLAN-REVIEW.md`/`CODE-REVIEW.md` | Subagent reviewers | No subagent tool in this run; the caller runs an independent review afterwards | self |

## Requirements

- MUST: each of dt03, dt04, dt07, dt12, dt16, dt17, dt18, dt23, dt48, dt56, dt59, dt70,
  dt74, dt77, dt85, dt87, dt99, re-applied by hand, makes at least one test fail.
  - AC: per-ID mutation run in the worktree fails its named test; `git checkout -- <file>`
    restores; recorded in the PR table.
- MUST: a new test that fails on current code is kept and the code fixed (bug).
  - AC: the test failed before and passes after the fix (none expected).
- MUST: new tests assert literals, use no fixed sleeps, no machine-wide state, no session env.
  - AC: review of the diff; tests pass under the 60 s timeout.
- MUST: targeted rows pass, then `scripts/dev test` passes in full; ruff check and format
  pass on touched files.

Out of scope: dt81, dt82 (#55); dt88 and the `login.py` interval (fixed in #53); the
equivalent mutants dt01, dt42, dt63; `insights_web.py` filter parsing.

## Design

### Overview

Tests only. Each mutation gets a literal-valued test at its module's existing test seam,
in the test file the issue's Scope names.

### Code structure

- `tests/test_web_brain.py`: dt77 search for `<b>bold</b>`.
- `tests/test_transcript_model.py`: dt70 two child requests; dt74 `dom_id`.
- `tests/test_insights.py`: dt03, dt04, dt07, dt12.
- `tests/test_cli_stats.py`: dt16, dt17, dt18 (and `_ms`, `_money`).
- `tests/test_orchestrator_metrics.py`: dt23.
- `tests/test_session_titles.py`: dt48.
- `tests/test_kiro_titles.py`: dt56, dt59.
- `tests/test_cli_login.py`: dt85, dt87.
- `plugins/datadog/tests/test_datadog_log_config.py`: dt99.

## Milestones

### [x] M1 — Escaping, subagent cost and DOM id guards

- **Approach:** dt77: `_write(brain, "x.md", _entry("X", body="see <b>bold</b> here"))`, GET
  `/brain?q=<b>bold</b>` (URL-encoded); assert `<mark>&lt;b&gt;bold&lt;/b&gt;</mark>` in the
  main section and no `<b>bold</b>`. dt70: extend the subagent test pattern in
  `test_transcript_model.py:167` with a new test sending two child `llm` events (0.25,
  context 900; then 0.5, context 1200); assert `sub.cost_usd == 0.75` and
  `sub.context_tokens == 1200`. dt74: `dom_id("tool", "a.b:c d") == "tool-a_b_c_d"` and
  `None` parts skipped.
- **Test seam:** `/brain` HTTP page via ASGI; `TranscriptBuilder.apply`; `dom_id`.
- **Deliverable:** three tests that pass on current code and fail under dt70/dt74/dt77.
- **Verify:** `scripts/dev test tests/test_web_brain.py tests/test_transcript_model.py` passes.
- **Outcome:** Added `test_search_excerpt_escapes_the_marked_text`,
  `test_subagent_cost_sums_its_requests_and_context_is_the_latest`,
  `test_dom_id_replaces_unsafe_characters_and_skips_none`. All pass on current code (no
  bug: dt70 sums and dt77 escapes correctly). Mutations dt77, dt70, dt74 re-applied: each
  test failed (1 failed), files restored with `git checkout`. Both files: 65 passed; ruff
  check and format clean.

### [x] M2 — Insights and stats figures

- **Approach:** dt03: `cache_hit(10, 80, 10) == 80.0`; overview totals for the `db` fixture
  give a literal cache-hit worked by hand from the fixture (the `llm` helper defaults to
  10 input tokens, so every request adds input: 80 / (50 + 80 + 10) = 57.1), and the `m1`
  top-model row 80 / (30 + 80 + 10) = 66.7. dt12: top-workspace
  sessions `{"beta": 1, "alpha": 1}` in `test_overview_totals`. dt07: `ac0` gets
  `context_tokens=5000`; `test_session_detail_turn_cost_includes_children` already asserts
  turn 1 `context_tokens == 500`. dt04: seven models with distinct costs (7.0 .. 1.0) in one session over two days
  (the two cheapest on different days); assert series names are the five dearest plus
  `other`, `other` is `[2.0, 1.0]`, and the series sum equals `totals["cost"]` (28.0). dt16/dt17: parametrised
  literals for `_bytes`, `_duration`, `_ms`, `_money`. dt18: give the stats `home`
  fixture's `r1` input 100 / cache read 2000 / cache write 300; assert the models row shows
  `2,400` for prompt tokens.
- **Test seam:** `insights.overview`/`session_detail` on a synced index; `archie stats`
  via `CliRunner`; stats formatter functions.
- **Deliverable:** tests that fail under dt03, dt04, dt07, dt12, dt16, dt17, dt18.
- **Verify:** `scripts/dev test tests/test_insights.py tests/test_cli_stats.py tests/test_web_insights.py` passes.
- **Outcome:** `test_overview_totals` now asserts cache-hit 57.1, `m1` 66.7 and
  workspace sessions; added `test_cache_hit_counts_cache_writes_as_prompt_tokens`,
  `test_overview_daily_cost_groups_models_past_the_top_five_as_other`,
  `test_stats_models_prompt_tokens_include_cache`, parametrised `test_stats_formatters`;
  `ac0` got `context_tokens=5000`; the stats `home` fixture's `r1` got input 100 / cache
  read 2000 / cache write 300. All pass on current code. Mutations dt03, dt04, dt07,
  dt12, dt16, dt17, dt18 re-applied: each run failed, files restored. Verify: 118 passed;
  ruff clean.

### [x] M3 — Metrics backfill and title edges

- **Approach:** dt23 per D7. dt48: `clean_title("x"*43 + " abcd more words")` →
  `"x"*43 + " abcd"` (48 chars). dt56: `parse_stream` with two `_completion` records (0.1,
  0.2) → credits 0.3. dt59: `_chunk("draft")` plus `runFinished.finalText` "Final" → "Final".
- **Test seam:** `MetricsIndex.sync` + `metrics_tool_calls` rows; `clean_title`; `parse_stream`.
- **Deliverable:** tests that fail under dt23, dt48, dt56, dt59.
- **Verify:** `scripts/dev test tests/test_orchestrator_metrics.py tests/test_session_titles.py tests/test_kiro_titles.py` passes.
- **Outcome:** Added `test_kiro_backfill_leaves_tool_calls_that_resolved_to_a_request`,
  a `clean_title` case for a word ending at character 48,
  `test_parse_sums_credits_over_turn_completions` and
  `test_parse_prefers_the_final_text_over_chunks`. All pass on current code. Mutations
  dt23, dt48, dt56, dt59 re-applied: each named test failed, files restored. Verify:
  122 passed; ruff clean.

### [x] M4 — CLI token store and Datadog filter

- **Approach:** dt85: `save_token(BASE, TOKEN, "2999-01-01T00:00:00")` then
  `load_token(BASE) == TOKEN`, plus a naive past value → None. dt87: create
  `$XDG_CONFIG_HOME/archie` at 0o755, `save_token`, assert the directory mode is 0o700.
  dt99: add `("wrappr app", ["bbb"])` (lowercase query, name "Wrappr app") and
  `("WRAPPR App", ["bbb"])` to the parametrised filter test. The existing `APACHE` case
  survives dt99 because the filter `source:apache` is already lowercase.
- **Test seam:** `login.save_token`/`load_token`; `list_log_pipelines(query)` with `dd_fake`.
- **Deliverable:** tests that fail under dt85, dt87, dt99.
- **Verify:** `scripts/dev test tests/test_cli_login.py plugins/datadog/tests` passes.
- **Outcome:** Added `test_an_expiry_without_an_offset_is_utc`,
  `test_saving_a_token_makes_an_existing_directory_private` (directory 0700, file 0600)
  and two pipeline-filter cases (`wrappr app`, `WRAPPR App`). All pass on current code.
  Mutations dt85 (TypeError), dt87, dt99 (both new cases) re-applied: tests failed,
  files restored. Verify: 382 passed; "Other CLI code" and datadog plugin rows: 717
  passed; ruff clean.

## Deviations

## Risks

- PR #64 conflicts in `test_kiro_titles.py`, `test_session_titles.py`,
  `test_orchestrator_metrics.py` on rebase.
- dt87 depends on the umask/permissions model; a privileged runner could ignore modes for
  reads, but `stat` of the mode is unaffected.

## Review

- Plan review: one self-review pass against `PLAN-REVIEW.md` (no subagent tool in this
  run, D10). Findings fixed: ⚠️ M2 dt03 literal assumed only `a1` has prompt tokens, but
  the `llm` helper defaults to 10 input tokens (now worked by hand); ℹ️ M2 dt04 named no
  concrete costs (now 7.0..1.0 over two days); ⚠️ M4 dt99 "Apache" case would not kill
  the mutant because the filter text is lowercase (now `Wrappr app`). No ❌, so one pass.
- Code review: self-review against `CODE-REVIEW.md` in the `general` role (no subagent
  tool, D10); `risk` skipped because the diff is tests only: no external input, auth,
  shell/SQL construction or public interface changes. One round. Fixed: ℹ️ the two new
  token-store tests sat under the `auth_headers` section comment in `test_cli_login.py`
  (moved into the token-store section). Considered and kept: the formatter tests call
  private `stats._bytes`/`_duration`/`_ms`/`_money` (D4; the CLI fixture can't reach
  those values); `sub.cost_usd == 0.75` is exact in binary floating point.
- Merge risk: Low: test-only change; the worst outcome is a flaky or wrong test, and the
  new tests are deterministic (no sleeps, per-test dirs) and passed in the full suite.

## Outcome

Tests only, no production code changed. 17 mutations (dt03, dt04, dt07, dt12, dt16,
dt17, dt18, dt23, dt48, dt56, dt59, dt70, dt74, dt77, dt85, dt87, dt99) each re-applied by
hand and each made its new test fail; none dropped; no bugs found (every new test passed
on current code). Full suite `scripts/dev test`: 6352 passed in 214 s; `scripts/dev ruff
check .` clean. Not verified: behaviour on a host other than this Linux container.

PR: https://github.com/simon-downes/archie-nexus/pull/70
CI: none (the PR reports no CI checks)

## Follow-ups
