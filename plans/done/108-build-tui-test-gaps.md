# 108 — TUI test gaps: stream recovery, questions, input and display

Status: done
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

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Where the new tests live | In the existing file for each area: app, sidebar, notices, dialogs, status bar and animation in `test_tui_app.py`; controller logic and `TurnStatus` in `test_tui_canonical.py`; questions and double Esc in `test_tui_question.py`; subagent rows in `test_tui_subagents.py`; tool views in `test_tui_detail.py`; models in `test_tui_commands.py`; windowing in `test_tui_window.py`; the input in `test_tui_input.py` | One new file per mutation group | The existing files are already organised by area, with the fixtures each needs (`_record_notices`, `fast_retries`, `_blocked`, `_Host`); issue scope is `tests/test_tui_*.py` | self |
| D2 | How the double-Esc tests control time | `monkeypatch.setattr(pane, "time", SimpleNamespace(monotonic=...))`, replacing only `pane.py`'s reference | Patching `time.monotonic` globally; real waits of 0.5 s | A global patch also moves Textual's own timers; real waits are fixed sleeps, which CONTRIBUTING forbids | self |
| D3 | How the feed back-off (tu56) is observed | Replace `app.py`'s `asyncio` name with a proxy whose `sleep` records the delay and yields, delegating everything else to `asyncio` | Patching `asyncio.sleep` globally (as `test_orchestrator_bounce.py` does for a bare controller); measuring real delays | A global patch would also stall Textual inside `run_test`; real-time measurements are flaky under load. `app.py` has one `asyncio.sleep` call (the feed loop) | self |
| D4 | Exact mutation where the report's wording is loose | tu145: drop `band.refresh()` (`sidebar.py:320`); tu09: drop `self._end -= 1` in the above-window branch (`transcript_view.py:959`); tu151: check control characters in `value.strip()`; tu90: drop `self._last_esc_time = 0` after `pop_view` | Other readings of the same one-line description | Each matches the report's "bug let through" text; the IDs and lines are unchanged since `77c3f66` | self |
| D5 | Seam for `MessageInput` tests | A small host `App` that mounts a real `MessageInput`, driven by `pilot.press`, asserting `text`, `sent_history` and posted `Submitted` messages | Calling `_history_up`/`_at_start` on the real widget | Key presses are how users reach the logic; the cursor-boundary cases become "Up in the middle of a multi-line draft moves the cursor, not history" | self |
| D6 | "Nothing was sent" checks | Assert the synchronous state the mutation changes (notice posted, `thinking`, record status) and, where a send is async, wait on a later positive event as a barrier | Fixed `asyncio.sleep` before asserting absence | CONTRIBUTING: wait on conditions, no fixed sleeps | self |
| D7 | Items handled elsewhere or equivalent | tu07 (handled by #53) and the 12 equivalents in the report (tu01, tu04, tu15, tu19, tu24, tu42, tu113, tu122, tu123, tu124, tu143, tu183) get no new test and are listed as dropped | Writing tests that pin equivalent behaviour | An equivalent mutant can't be killed by a behaviour test; #53 already fixed tu07 | self |
| D8 | Source changes | None unless a new test fails on current code; then keep the test and fix `cli/src/archie_cli/tui/` | Refactoring source for testability | Issue scope: source only for bugs | self |
| D9 | Up on a recalled single-line message moves the cursor to its start before recalling the next older one (seen once the tests ran on the real widget) | Treat it as intended and test it as is | Call it a bug and make every Up recall | The module and `_on_key` docstrings define Up as cycling "at start" (or on an empty input), and the same rule keeps Up usable inside a multi-line draft; changing it is a UX change, outside this test-only issue | self |

## Requirements

- MUST make at least one test fail when each listed mutation is re-applied by hand: tu65; tu62, tu100, tu103, tu104, tu82, tu29, tu90, tu40, tu69, tu157, tu16; tu17, tu177, tu173, tu170, tu171, tu130, tu132, tu10, tu18, tu176, tu185, tu114, tu134, tu136, tu142, tu145, tu159, tu165, tu166, tu126, tu187, tu27, tu50, tu56, tu70, tu43, tu44, tu35, tu30, tu53, tu66, tu63, tu64, tu158, tu150, tu151, tu09, tu125.
  - AC: the `/tmp` mutation script applies each mutation from the table in brain section 5 (exact edit per D4), runs the named test, records a failure, and restores the file; `git diff` is empty afterwards. Results go into the PR table.
- MUST replace `MockMessageInput` in `tests/test_tui_input.py` with tests on a mounted `archie_cli.tui.input.MessageInput` covering the same 13 cases, and delete the mirror and `FakeDocument`.
  - AC: `rg -n "MockMessageInput|FakeDocument" tests` finds nothing; breaking `_history_up` (`self._history_idx -= 1` -> `pass`) or `_at_end` (`return False` -> `return True` on the row check) makes `tests/test_tui_input.py` fail.
- MUST keep new tests free of fixed sleeps, machine-wide state and session env, asserting literal values.
  - AC: no new `asyncio.sleep(<non-zero>)`, `time.sleep`, `pgrep`, fixed `/tmp` names or `ARCHIE_*` reads in the diff (`git diff main -- tests | rg '^\+.*(time\.sleep|asyncio\.sleep\(0\.|pgrep|/tmp/)'` is empty).
- MUST pass the TUI row and then the full suite.
  - AC: `scripts/dev test tests/test_tui_*.py tests/test_markup.py tests/test_cli_attach.py tests/test_model_switch.py tests/test_orchestrator_bounce.py` and `scripts/dev test` pass; `scripts/dev ruff check` and `ruff format --check` on touched files are clean.
- MUST fix any TUI bug a new test exposes, keeping the test that failed first.
  - AC: each fix has a test seen failing before it (recorded in the milestone Outcome).

Out of scope: speed and flakiness work in `test_tui_window.py` (#53); `conftest.py`; non-TUI tests; source refactors.

## Design

### Overview

Add focused tests next to the existing ones for each area (D1), one per gap or a parametrized case where a gap is a numeric edge, using the existing fakes in `tests/tui_fakes.py` and waits (`settle`, `attached`, `_until`, `_settled`, `_quiet`). Prove each with a scripted apply/test/revert loop kept in `/tmp/b108-mut/`.

### Code structure

- Tests only, in the files named in D1. No new helpers in `tests/tui_fakes.py` unless two files need the same one.
- Mutation script (new, outside the worktree): `/tmp/b108-mut/run.py` with a spec list `(id, file, old, new, test node id)`; for each: assert `old` occurs once, write `new`, run `scripts/dev test <node> -x -q -p no:cacheprovider` with `PYTHONDONTWRITEBYTECODE=1`, record pass/fail, `git checkout -- <file>`, then check `git status --short` shows no source change. Deleted at the end.

## Milestones

### [x] M1 — A feed resync restarts a stopped stream (tu65)

- **Approach:** extend `test_reconnect_stops_on_a_4004_close` in `tests/test_tui_app.py`: after the 4004 assertions, `client.drop_feed()`; wait (`_until`) for `client.opened("s1") == 2`; push an `AssistantMessage`/`UserMessage` on `client.latest` and `settle` until its row key (`msg-...`) is in `pane.conversation.rows`.
- **Test seam:** `ArchieApp` over `FakeOrchestrator` (feed + streams).
- **Deliverable:** removing `controller.resume()` in `_on_snapshot` fails the test.
- **Verify:** `scripts/dev test tests/test_tui_app.py -k 4004` passes; the tu65 mutation makes it fail.
- **Outcome:** `test_reconnect_stops_on_a_4004_close` now drops the feed after the 4004 and waits for a second stream and a live user row. Passes (0.8 s); with tu65 applied it fails (`_until` times out). TUI row: 2366 passed in 92 s.

### [x] M2 — P2 gaps: questions, double Esc, compaction, fetch errors, backend list, subagent cost

- **Approach:**
  - `test_tui_question.py`: tu62 (blocked session, `app.action_compact()`; assert a "Not compacted" notice via the sidebar's `notices` and that the question is still shown; then press `1` and wait for `AnswerCommand(option=0)` as the only command); tu100/tu103 (`recommended=1`: `"❯ 2. SQLite (recommended)"`, `"  1. Postgres"` without badge; Enter sends `option=1`); tu104 (Down twice, re-apply `blocked` with the same question and a new event id; `panel.selected == 2`; Enter sends `option=2`); tu82/tu29/tu90 double Esc on an idle pane with `pane.time` replaced (D2): quick double Esc clears the draft and sends no interrupt; slow double Esc keeps it; Esc, open a tool view (`pane.open_tool`), Esc (closes it), Esc keeps it.
  - `test_tui_canonical.py`: tu40 — joined `working` status, then `CompactionStart(manual)` + `CompactionComplete(manual)`; `turn_active` and `input_locked` False, `turns_ended == 1`.
  - `test_tui_app.py`: tu69 — next to `test_reconnect_fetches_an_on_screen_session_missing_from_a_snapshot`, `client.session` raises `OrchestratorError("...", 503)`; after the fetch, the record is still `idle` and the input enabled. tu157 — open the new-session dialog, focus the backend `Select`, `space` opens it, `down`, `enter`: dialog still open, value `kiro`; `enter` again posts `backend="kiro"`.
  - `test_tui_subagents.py`: tu16 — `render_subagent_row(sub with cost_usd=0.0042).plain` contains `$0.0042`.
- **Test seam:** app over the fake client; `SessionController.apply`; `render_subagent_row`.
- **Deliverable:** each P2 mutation fails a test.
- **Verify:** the touched files pass; the mutation script reports all 11 killed.
- **Outcome:** 11 new tests (question panel x3, double Esc x3, manual compaction, 503 fetch, backend list, subagent cost) plus tu27 and tu30 from M3/M4, written here because they share the `_joined_working` helper in `test_tui_canonical.py`. `_blocked` in `test_tui_question.py` now waits for the options to render instead of one pause. Mutation script: tu62, tu100, tu103, tu104, tu82, tu29, tu90, tu40, tu69, tu157, tu16, tu27, tu30 all killed; source status clean after. TUI row: 2378 passed in 105 s. No source bug found.

### [x] M3 — P3 display: numeric edges, plurals, colours, badges, panels

- **Approach:** parametrized edge cases with literal expectations:
  - tu17 `render_subagent_row` tokens 999/1000 (`999`, `1.0k`) in `test_tui_subagents.py`; tu185 `SubagentCard.render()` shows `1,234 context tokens` and no "context tokens" at 0.
  - tu177/tu176 `TurnStatus` mounted in a host app (`test_tui_canonical.py`): `Time: 12s` for 12.3, `999` / `1.0K` tokens.
  - tu173/tu170/tu171 `StatusBar` (`test_tui_app.py`): `_fmt_context` via the bar's text `Ctx: 1.0k` at 1000 and `999` at 999; percentage style at 59/60/85/86 (`theme.BRIGHT`, `bold WARNING`, `bold WARNING`, `bold ERROR`), read from the rendered spans of `StatusBar.fit()` on an unmounted bar.
  - tu130/tu132 `age` at 9/10 s, 59/60 s, 3599/3600 s, 86399/86400 s.
  - tu134 `state_badge` of `blocked`+`unseen` and `error`+`unseen` (not NEW REPLY); tu136 `repo_name` of `group/lib/` is `lib`; tu142 `SessionRow(stopping).animating`; tu145 a band's rendered count after a session joins its workspace (`_sidebar_items` plus the band's `render().plain`).
  - tu114 `Notice("Copied", "", ...)` content is `Copied`; tu126 the clock's timer interval is 0.125 (fake app recording `set_interval`); tu125 a registered widget that is no longer attached is dropped on the next tick and the timer pauses (fake app and timer).
  - tu159 `ConfirmDialog(over=Region(10, 0, 50, 30))` frame width 46, in a host app; tu165 `model_choices` sorted by key from an unsorted catalog; tu166 `model_price` of a 0-input/1-output rate is ` $0.00 /  $1.00`.
  - tu10 window with 21 rows: earlier boundary text `··· 1 earlier row · scroll up to show` (`test_tui_window.py`, `_Host`); tu18 `status_glyph("interrupted")` style `bold #ff6d67` (theme.ERROR); tu187 tool view with a result shows SOURCE+RESULT, then `tool.result = None`, `tool.status = "running"`, `view.draw()`: panels settle to `["SOURCE"]`.
  - tu27 two `LLMRequest`s with `duration_ms=1500` on a joined turn: `turn.duration_s == 3.0`.
- **Test seam:** module-level formatters and widgets rendered unmounted or in a host app; `SessionController.apply`.
- **Deliverable:** each listed P3 display mutation fails a test.
- **Verify:** the touched files pass; the mutation script reports these killed.
- **Outcome:** Tests added in `test_tui_app.py` (age boundaries, badges, row animation, band redraw read from `render_lines` so a stale cache shows, notice body, clock interval and detached widgets with a fake timer, context colour and token edges on an unmounted `StatusBar`, dialog width over a narrow region), `test_tui_subagents.py`, `test_tui_canonical.py` (`TurnStatus` in a host app), `test_tui_commands.py`, `test_tui_window.py` (singular boundary, and tu09 pulled forward from M4) and `test_tui_detail.py`. The dialog test must build `ConfirmDialog` inside the running `ArchieApp`: a bare `App` lacks the `$muted` CSS variable. Mutation script: tu17, tu177, tu173, tu170, tu171, tu130, tu132, tu10, tu18, tu176, tu185, tu114, tu134, tu136, tu142, tu145, tu159, tu165, tu166, tu126, tu125, tu187, tu09 all killed; source clean after. TUI row: 2416 passed in 104 s.

### [x] M4 — P3 behaviour: notices, feed back-off, outages, input and navigation

- **Approach:**
  - `test_tui_app.py`: tu50 add a second `blocked` record (new location) to `test_notice_per_transition_...` with the expected list unchanged; tu56 feed fails 4 times then connects, with `app.py`'s `asyncio` proxied (D3): delays `[0.5, 1.0, 2.0, 4.0]`, then after a drop the next delay is `0.5`; tu70 a `create` fake that publishes `starting` then `idle` and waits for the app to hold `idle` before returning `starting`; after `create_session`, the record is `idle`; tu53 no session on screen, two published, `alt+up` shows the last in sidebar order; tu66 an ended session on screen: Tab from the transcript goes to the filter; tu63 `switch_model(current key)` then `switch_model(other)`: only the second command is sent (barrier, D6); tu64 change `ws-b` in the quit test to `blocked` and expect `2 of them mid-turn`; tu158 clicking the rename dialog's input keeps the dialog; tu150/tu151 `name_error` of 80 chars is None, of `"\tname"` and `"name\n"` is the control-character error.
  - `test_tui_canonical.py`: tu43/tu44 first `/events` fails (`client.reply(OrchestratorError(...))`), reconnect succeeds (`RECONNECT_DELAYS` patched): locals are exactly `["Initial event replay failed; retrying connection."]`, and `[]` with `quiet`; tu35 a detached controller in an outage, `end()`, then `attach`: `outage` False and no local entry; tu30 joined `working` turn, `submit("again")`: `thinking` stays False, `turn` is the same object, nothing sent.
  - `test_tui_window.py`: tu09 100 rows, page earlier, remove a row above the window through `apply_changes` with a `remove` change: window and both boundary counts shift by exactly one.
- **Test seam:** app over the fake client; `SessionController`; `TranscriptView.apply_changes`.
- **Deliverable:** each listed P3 behaviour mutation fails a test.
- **Verify:** the touched files pass; the mutation script reports these killed.
- **Outcome:** `test_tui_app.py`: a second `blocked` step in the notice test; feed back-off with `app.py`'s `asyncio` proxied (`_SleepRecorder`): 6 failed connects wait `[0.5, 1.0, 2.0, 4.0, 8.0, 8.0]`, then a drop waits `0.5`; a `create` fake that lets the feed's `idle` land first; alt+up/alt+down with nothing on screen (parametrized); Tab on an ended session; re-picking the current model; `ws-b` now `blocked` in the quit test (`2 of them`); click inside vs outside the rename dialog; `name_error` limits. `test_tui_canonical.py`: failed first replay shown/quiet (parametrized), an ended session leaves its outage. tu30 and tu09 were done in M2 and M3. Mutation script: tu50, tu56, tu70, tu43, tu44, tu35, tu53, tu66, tu63, tu64, tu158, tu150, tu151 killed, plus tu07 (#53's fix) re-checked and killed. TUI row: 2427 passed in 107 s.

### [x] M5 — `MessageInput` history tested on the real widget

- **Approach:** rewrite `tests/test_tui_input.py`: a host `App` composing one `MessageInput` that records `Submitted` messages; the 13 cases by key presses (type + Enter to send, Up/Down to cycle, the draft restored, clamping at the oldest, empty history no-ops, single entry, Enter resets the index so Up shows the newest, Up/Down in the middle of a multi-line draft move the cursor instead of cycling, empty and end-of-line boundary cases). Keep the 3 numpad tests. Delete `MockMessageInput` and `FakeDocument`.
- **Test seam:** mounted `MessageInput` via `pilot.press`.
- **Deliverable:** history regressions in `input.py` fail `tests/test_tui_input.py`.
- **Verify:** `scripts/dev test tests/test_tui_input.py` passes; the two input mutations in Requirements make it fail.
- **Outcome:** `tests/test_tui_input.py` rewritten around a host `App` with one focused `MessageInput`: 14 history and sending tests (one parametrized), plus the 3 numpad tests. `MockMessageInput` and `FakeDocument` are gone (`rg` finds nothing). The real widget showed one thing the mirror hid: Up on a recalled single-line message first moves the cursor to its start, so stepping back is Up twice (D9). Mutation script on `input.py`: 9 mutations (history index, `_at_start`, both `_at_end` checks, draft save and restore, index reset on send, blank send, oldest clamp) all killed. TUI row: 2428 passed in 118 s.

## Deviations

- M5: the input tests press Up twice to step back past a recalled message, where the mirror called `_history_up` once per step (D9). Behaviour and scope unchanged.

## Risks

- A test that needs several pauses may flake under the 4-CPU contention of parallel builds; every wait is a condition with a deadline.
- tu126 and tu145 are cosmetic; their tests pin a constant interval and a redraw, which is the most a behaviour test can say about them.

## Review

- Plan review: self-review (this run had no subagent tool, so no `archie-worker-deep` reviewer could be spawned), one pass against `PLAN-REVIEW.md`. Checked every named file, fixture and helper exists (`settle`, `attached`, `_until`, `fast_retries`, `_record_notices`, `_settled`, `_quiet`, `_Host`, `client.reply`, `fail_feed`, `pane.open_tool`, `TranscriptView.apply_changes`) and that each mutation line is unchanged since `77c3f66` (`git diff 77c3f66 HEAD -- cli/src/archie_cli/tui` is empty). Findings fixed: tu157 must open the list with `space`, because a plain Enter on a closed list starts the session (`NewSessionDialog` hint and `check_action`); tu53 relies on the app not switching by itself when a session appears with none on screen (confirmed by `test_no_live_sessions_shows_the_empty_pane`); `WindowBoundary.set_count` needs a running app, so tu10 goes through `_Host` rather than a bare widget. No open findings.
- Code review: self-review in the `general` role against `CODE-REVIEW.md` (no subagent tool in this run, so no independent `archie-worker-deep` reviewer). `risk` skipped: the diff is tests and a plan only, with no external input, auth, shell/SQL construction, public interface or per-request code. One round. Fixed: ℹ️ the alt-arrow test reached the fake through `app._client`; it now keeps its own `client`. Checked and kept: the `_snapshot_seen` waits (the existing tests' pattern for "first snapshot handled"); `render_lines` in the band test (a fresh `render()` would hide a missing refresh); the tu187 test editing the live node (`ToolDetailView.draw` reads it; no event shrinks a call's sections today); the dialog-width test reading `styles.width` (the value `compose` sets). Scan of added test lines for `time.sleep`, `asyncio.sleep(0.`, `pgrep`, `/tmp/`, `ARCHIE_`: none. No source files changed.
- Merge risk: Low: only tests and a plan change; the worst case is a timing-sensitive TUI test flaking under load, and every new wait is a condition with a deadline.

## Outcome

Tests only; no TUI source bug found, so `cli/src/archie_cli/tui/` is unchanged. Every listed mutation (tu65; the ten P2 IDs and tu90; the 38 P3 IDs) was re-applied by `/tmp/b108-mut/run.py` and failed its named test, with the source tree clean after each run; tu07 (fixed by #53) was re-checked and fails too. `tests/test_tui_input.py` now drives a mounted `MessageInput`; 9 `input.py` mutations fail it. Dropped as equivalent per the report: tu01, tu04, tu15, tu19, tu24, tu42, tu113, tu122, tu123, tu124, tu143, tu183. Final checks: TUI row 2428 passed; full suite `scripts/dev test` 6385 passed in 229 s; ruff check and format clean on the touched files. Not verified: an independent reviewer (self-review only).

PR: https://github.com/simon-downes/archie-nexus/pull/68
CI: none (no checks are configured on the PR)

## Follow-ups

- D9: decide whether Up on a recalled single-line message should recall the next older one at once (today it first moves the cursor to the start).
