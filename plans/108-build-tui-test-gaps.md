# 108 — TUI test gaps: stream recovery, questions, input and display

Status: planning
Branch: build-it/108-tui-test-gaps (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/108-tui-test-gaps

## Objective

Close the TUI test gaps found by the December 2026 mutation review (GitHub issue #61): one P1
(a feed resync never restarting a stopped stream), ten P2s and the P3 list, and replace the
mirror class in `tests/test_tui_input.py` with tests against the real `MessageInput`. Done
when re-applying each listed mutation by hand makes at least one test fail.

## Context

- Issue #61 is the spec. The findings, mutations and suggested tests are in the brain entry
  `knowledge/archie-nexus/test-review-2026-12/tui.md` (section 2: P1/P2 and P3; section 3:
  test style; section 5: mutation table). Line numbers there are at `77c3f66`.
- `git diff 77c3f66 132c2a6 -- cli/src/archie_cli/tui` is empty, so every mutation's line
  still applies. Only `tests/test_tui_window.py` changed since (#53, which also fixed the
  flaky tu07 kill; not redone here).
- Scope: tests in `tests/test_tui_*.py`; source under `cli/src/archie_cli/tui/` only when a
  test exposes a bug (keep the failing test, then fix).
- Test rules from `CONTRIBUTING.md` ("Writing reliable tests"): 60 s timeout, no fixed
  sleeps (wait on conditions like `_settled`/`_quiet` in `tests/test_tui_window.py`), no
  machine-wide state, no session env. Assert literal values.
- Interview budget was zero (autonomous run): every decision is `self`.

## Baseline

- Check commands: `scripts/dev test tests/test_tui_*.py tests/test_markup.py tests/test_cli_attach.py tests/test_model_switch.py tests/test_orchestrator_bounce.py` (TUI row); `scripts/dev ruff check <files>`; `scripts/dev ruff format --check <files>`; full `scripts/dev test` once at review.
- Setup: `scripts/dev sync`.
- Setup leftovers: none (`git status --short` clean after sync).
- Failing before this work: none (TUI row: 2366 passed in 96.88s).
- Not included: none.
