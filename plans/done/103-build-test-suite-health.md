# 103 — Test suite health: no hangs, faster runs, env isolation, test-scope guidance

Status: done
Branch: build-it/103-test-suite-health (base: main @ 77c3f66)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/103-test-suite-health

## Objective

`scripts/dev test` never finishes inside an Archie session: one test hangs for ever, 26 tests
fail because the container's environment leaks in, and a serial run takes about 6 minutes.
When done, every test has a timeout, the hanging and timing-dependent tests are
deterministic, the suite ignores the container's `ARCHIE_*` variables, a serial run takes at
most 3.5 minutes, and CONTRIBUTING.md tells agents which tests to run for each kind of change.

## Context

GitHub issue #53. The user asked for tests that "run in a timely fashion, reliable (no hangs)"
and "instructions around test scopes to make it easier for future sessions to run targeted
tests rather than blindly running the entire suite for a simple change to a skill or similar".
The test-coverage gaps from the December mutation reviews are separate issues (#54–#61) that
start after this merges; pytest-xdist is #62. Brain reports:
`knowledge/archie-nexus/test-review-2026-12/{agent-kiro,tui}.md`.

Facts found during discovery (77c3f66, 4-CPU ARM64 container):

- **Hang:** `tests/fake_kiro.py` `ask_question(fail=True)` sends `tool_call_update
  status=failed` 0.5 s after starting the MCP `question` call. Its MCP client needs about
  510 ms to connect, so the failure arrives before the harness registers the question.
  `QuestionBroker.cancel()` is then a no-op, the question waits, the fake's
  `wait_for(task, 5)` raises inside its prompt task, and `session/prompt` is never answered.
  With the delay at 3 s the test passed 3/3. No per-test timeout exists (`pytest-timeout` isn't
  installed).
- **Env leak:** the container exports `ARCHIE_BACKEND=kiro`, `ARCHIE_SESSION_ID`,
  `ARCHIE_ORCHESTRATOR_URL`, `ARCHIE_AGENT_CONTAINER`, `ARCHIE_AGENT_SOCKET`,
  `ARCHIE_HOME_DIR`, `ARCHIE_PERSONA_DIR` and `ARCHIE_PLUGINS_DIR`. `conftest.py` pins
  `ARCHIE_PLUGINS_DIR`/`ARCHIE_PERSONA_DIR` to the repo at import, and fixtures reset
  `ARCHIE_HOME_DIR`, `ARCHIE_AGENT_SOCKET`, `ARCHIE_AGENT_CONTAINER` and `ARCHIE_AGENT_TOKEN`
  per test. Nothing clears `ARCHIE_BACKEND` (read at `agent/src/archie_agent/app.py:123`) or
  `ARCHIE_SESSION_ID` (read at `app.py:136,204,271`). Code also reads `KIRO_API_KEY`
  (`kiro/harness.py:127`) and `OPENAI_API_KEY` (`llm/openai_api.py:54`, `titles.py:368`) as
  fallbacks.
- **Fixture overhead:** of 351 s measured per test, 89 s is setup and 37 s teardown.
  `tmp_path_factory.mktemp()` runs three times per test (`conftest.py:47` `nexus-home`,
  `tests/conftest.py:37` `archie-home`, `tests/conftest.py:79` `xdg-config`) and scans the
  whole basetemp each call. `archie-home` duplicates `nexus-home` (both set
  `ARCHIE_HOME_DIR`). `fake_agent_socket` (`conftest.py:139-144`) pays `serve_forever`'s 0.5 s
  poll on `shutdown()`. A trial with one session-scoped base dir plus `tempfile.mkdtemp` and
  `serve_forever(0.01)` took the run from 357 s to 266 s with all tests passing.
- **Sleeps:** `cli/src/archie_cli/login.py:262` `float(grant.get("interval") or 5)` turns
  interval 0 into 5 s; four `tests/test_cli_login.py` tests spend about 35 s sleeping. No test
  covers a grant without `interval` (RFC 8628 default 5 s).
- **Slow TUI walks:** `tests/test_tui_window.py` (about 54 s): `_wheel` and `_scroll` always do 4
  `pilot.pause()`s and `_page` 3; the walk-to-the-edge tests take up to 100–200 steps.
- **Timing-dependent tests:** `test_restart_kills_orphaned_tool_processes` (fake exits 0.3 s
  after `tool_call`, below the MCP connect time; machine-wide `pgrep -af "sleep 30"`);
  `test_interrupt_cancels_turn_and_kills_tool` (waits for `ToolCall` + 0.3 s, so the shell may
  not have started); `test_a_second_question_does_not_cancel_the_first` (0.2 s gap between two
  ~0.5 s connects, so the registration order is a race); `tests/test_host_config.py:398-440`
  (three callers of `_run_loop`, which sleeps a fixed `0.01*ticks+0.05` s, then counts requests or log lines);
  `tests/test_cli_stats.py::test_waits_for_lock_with_notice` (a 0.3 s `threading.Timer`
  releases the lock whether or not the 0.05 s notice timer has fired);
  `test_tui_window.py::test_live_rows_while_following_trim_the_top_beyond_the_overscan` (flaky
  kill of mutation tu07), `test_a_grown_window_following_the_end_trims_on_append_or_resize`
  and `test_replay_mounts_only_the_latest_window` (failed under CPU contention).
- `tests/test_kiro_mcp.py:112` already uses the `echo $$ > {pid_file}; sleep 30` pattern for a
  tool pid; the shell tool runs `subprocess.run(command, shell=True)` semantics.
- Guidance today: `CONTRIBUTING.md` "Checks" lists only `scripts/dev test` (everything).
  `AGENTS.md` says "Run focused tests while iterating" with no mapping.
- Real plugin skills are validated (`tests/test_skills.py::test_repo_plugin_skills_are_discovered`,
  `tests/test_plugin_layout.py`). Real persona skills are only checked for name uniqueness
  (`tests/test_plugin_layout.py:153`), apart from the build-it scripts
  (`tests/test_build_it_worktree.py`).
- Plugins without a `tests/` dir: `github` (behaviour in `tests/test_gh_wrapper.py`), `openai`
  (`tests/test_openai_api.py`), `kiro`, `scalr`. `scripts/dev test plugins/<id>/tests` on them
  collects nothing and exits 5.
- Open PR #51 (credential store) also edits `conftest.py` (`FileSource`), `tests/conftest.py`
  (imports, a key fixture, moves `TEST_ADMIN_ID`), `tests/test_host_config.py` and
  `tests/test_kiro_harness.py`. Whichever merges second rebases; the overlaps are small.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync` in the worktree (venv `.venv-archie`, `UV_PROJECT_ENVIRONMENT` is
  relative); imports resolve to the worktree.
- Setup leftovers: `.venv-archie`
- Failing before this work: in the session container, `scripts/dev test --deselect
  tests/test_kiro_harness.py::test_question_call_failed_by_kiro_clears_it` gives 17 failed,
  9 errors, 6,228 passed in 353 s, all from `ARCHIE_BACKEND=kiro`; without the deselect the run
  hangs. `ruff format --check` would reformat `persona/skills/python/assets/output.py`
  (pre-existing, not touched here). `ruff check` passes.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md`
  (untracked in the user's checkout).

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Scope of this build | Suite health and test-scope guidance (issue #53); test gaps as issues #54–#61 | All findings in one build | User chose GitHub issues split for parallel agents | user Q1 |
| D2 | Speed strategy | Serial fixes only; xdist as issue #62 | xdist default; optional xdist | Lower risk; guidance makes full runs rare | user Q2 |
| D3 | Per-test timeout mechanism | `pytest-timeout` dev dependency, `timeout = 60` in `[tool.pytest.ini_options]`, default `signal` method | `asyncio.wait_for` wrappers per test; `faulthandler_timeout`; `timeout_method = "thread"` | One setting covers sync, async and fixture hangs; the signal method fails only the stuck test and the run continues; faulthandler only dumps; the thread method ends the whole process | self |
| D4 | Timeout value | 60 s | 30 s; 120 s | Slowest test is 15 s now and about 7 s after M6; 60 s leaves 4× headroom on a loaded box and still bounds a hang | self |
| D5 | Version spec | `pytest-timeout>=2.4,<3` in the root `dev` group, locked in `uv.lock` | `==2.4.0` | Repo style is lower-bound specs (`pytest>=9`) with `uv.lock` pinning the exact version; the upper bound blocks a breaking major | self |
| D6 | Making the question-failure test deterministic | Gate files: the fake waits for `<FAKE_KIRO_GATE_DIR>/<name>.go`, which the test writes once the harness shows the question pending | Longer fixed delay; signalling over ACP | A longer delay is still a race under load; a file needs no protocol change and the fake already reads env paths | self |
| D7 | Which env the suite strips | At root `conftest.py` import, remove every `ARCHIE_*` variable except `ARCHIE_PLUGINS_DIR`/`ARCHIE_PERSONA_DIR` (then pinned to the repo), plus `KIRO_API_KEY` and `OPENAI_API_KEY` | Per-variable `delenv`; per-test monkeypatch; also stripping cloud tokens | Two leaks so far were `ARCHIE_*`; import time also covers subprocesses; the two keys are the only non-`ARCHIE_` variables product code reads as fallbacks; no plugin reads env | self |
| D8 | Per-test temp dirs | One session-scoped base from `tmp_path_factory.mktemp("per-test")`, per-test dirs from `tempfile.mkdtemp(dir=base)`; drop the duplicate `archie-home` fixture | Keep `tmp_path_factory.mktemp` | `mktemp` is O(entries in basetemp) per call; dirs stay under basetemp so pytest's retention still applies | self |
| D9 | Proving a tool process died | The fake's shell command writes its pid to the gate dir; tests wait for the file and check that pid | `pgrep` filtered by cwd | A pid is exact and can't see other tests' or runs' processes | self |
| D10 | TUI waits | Replace fixed pause counts in `_wheel`/`_scroll`/`_page` with `_quiet`: pause until the view state is unchanged across two consecutive pauses (min 2, max 40, then raise); flaky tests wait on their target condition with `_settled` | Fewer fixed pauses; larger steps per wheel; the brain report's "settle on first change" (`!= before`) | One event per step keeps the regression the tests guard; settling on the first change can assert mid-way through a two-stage update (page-in, then anchor restore), as in the exact `view.window == (72, 92)` check after one wheel; two equal snapshots wait for both stages and still stop early | self |
| D14 | Device-flow interval | Honour the server's value, including 0; a missing or null interval means 5 s | Floor at 1 s; leave `or 5` and patch `sleep` in the CliRunner tests | RFC 8628 makes the interval the server's to set; the orchestrator always sends `DEVICE_INTERVAL` (`device.py:92`) and answers too-fast polls with `slow_down`, which adds 5 s, so a 0 can't become a tight loop against it; patching leaves the bug, and a floor keeps the tests slow | self |
| D11 | Guidance format | A "Choosing tests" section in `CONTRIBUTING.md` mapping each area to an exact `scripts/dev test …` command, plus a pointer in `AGENTS.md` | A script that maps `git diff` to tests; pytest markers per area | A table stays readable and reviewable; a mapping script needs upkeep and hides what runs | self |
| D12 | A real check for persona skill edits | Add `test_repo_persona_skills_are_discovered` in `tests/test_skills.py`, mirroring the plugin-skills test | No test; validate in a new file | Without it the guidance's "skill change" row has nothing that reads the real files; the plugin test is the pattern | self |
| D13 | Overlap with open PR #51 | Base on `main`; note the expected small conflicts in the PR | Stack on #51's branch | #51 is unreviewed; stacking ties this fix to its review | self |

## Requirements

- MUST give every test a 60 s timeout, after which that test fails with a traceback and the
  run continues.
  - AC: a temporary probe file with an async test that sleeps 120 s followed by a passing test,
    run with `-o timeout=2`, reports 1 failed ("Timeout") and 1 passed in under 15 s.
- MUST make `test_question_call_failed_by_kiro_clears_it` deterministic: the fake's
  `question_fail` path has no fixed delay before failing the call.
  - AC: the test passes 20 runs out of 20 (`for i in $(seq 20)`), each under 10 s.
- MUST stop tests, and the subprocesses they start, from seeing the session container's
  `ARCHIE_*` variables other than those the suite or a test sets, and `KIRO_API_KEY` and
  `OPENAI_API_KEY`.
  - AC: new `tests/test_test_environment.py` asserts that inside a test (and in a
    `sys.executable` subprocess) the `ARCHIE_*` names are a subset of
    `{ARCHIE_PLUGINS_DIR, ARCHIE_PERSONA_DIR, ARCHIE_HOME_DIR, ARCHIE_AGENT_SOCKET}` and neither
    key is set. Run in this container (where `ARCHIE_BACKEND=kiro` is exported), it fails before
    M2 and passes after.
  - AC: `scripts/dev test tests/test_question_tool.py tests/test_ws_integration.py
    tests/test_local_api.py tests/test_host_config.py` passes in this container without
    unsetting anything.
- MUST bring a serial `scripts/dev test` to at most 210 s on this container with nothing else
  running, with no failures.
  - AC: two consecutive full runs report 0 failed and a wall time ≤ 210 s each (M8).
- MUST honour the device-flow interval from the server: 0 means no wait, and a missing or
  null interval means 5 s.
  - AC: `tests/test_cli_login.py` has a test with `interval=0` asserting `sleeps == [0, …]`
    (fails before the fix) and one with no `interval` asserting the first sleep is 5; the file
    runs in under 5 s.
- MUST remove fixed delays and machine-wide process checks from the timing-dependent tests
  listed in Context.
  - AC: none of those tests waits a fixed time before asserting (a polling sleep inside a
    bounded wait-until loop such as `_until` is fine), nor calls `pgrep`; each passes 20 runs in
    a row, and 3 concurrent runs of
    `tests/test_kiro_harness.py tests/test_host_config.py tests/test_cli_stats.py
    tests/test_tui_window.py` all pass.
- MUST tell agents which tests to run for each kind of change, and when the full suite is
  needed.
  - AC: `CONTRIBUTING.md` has a "Choosing tests" section with an area → command table and
    rules for when to run the full suite; `AGENTS.md` points to it; every command in the table
    exits 0 when run in the worktree.
- MUST give persona skill edits a targeted test that reads the real files.
  - AC: `test_repo_persona_skills_are_discovered` fails if a persona `SKILL.md` lacks `name`
    (checked by temporarily breaking one and reverting) and passes on the real tree.

Out of scope: the coverage gaps in issues #54–#61 (including the Kiro harness race itself,
#56), pytest-xdist (#62), the pre-existing `ruff format` finding in
`persona/skills/python/assets/output.py`.

## Design

### Overview

Infrastructure first, then fixes. Add `pytest-timeout` and gate the fake Kiro's racy steps
on files the tests write. Strip the container's variables in the root conftest at import. Make
the per-test temp dirs cheap. Then fix the login interval and the timing-dependent tests,
speed up the TUI walks, and document targeted test runs.

### Stack

- `pytest-timeout` (new, dev group in the root `pyproject.toml`): see D3–D5. Add it with
  `uv add --group dev --no-sync 'pytest-timeout>=2.4,<3'`, then `scripts/dev sync`.

### Code structure

- `pyproject.toml`: the dependency, and `timeout = 60` under `[tool.pytest.ini_options]`.
- `conftest.py` (root):
  - `_strip_session_env()` runs at import, before the existing `ARCHIE_PLUGINS_DIR`/`ARCHIE_PERSONA_DIR` pins. It removes the D7 names from `os.environ`.
  - Session fixture `_per_test_dirs`.
  - `_isolated_nexus_home` uses `tempfile.mkdtemp(prefix="home-", dir=_per_test_dirs)`.
  - `fake_agent_socket` passes `poll_interval=0.01` to `serve_forever`.
- `tests/conftest.py`: delete `_isolated_archie_home`. `_login_bypass` gets `XDG_CONFIG_HOME` from `tempfile.mkdtemp(prefix="xdg-", dir=_per_test_dirs)`.
- `tests/test_test_environment.py` (new): the env assertions.
- `tests/fake_kiro.py`:
  - `GATE_DIR = os.environ.get("FAKE_KIRO_GATE_DIR")`.
  - `async def wait_gate(name)` polls for `GATE_DIR/<name>.go` every 10 ms for up to 10 s, then raises.
  - `tool_pid_command()` returns `echo $$ > GATE_DIR/tool.pid; exec sleep 30`.
  - `async def wait_tool_pid()` polls until `GATE_DIR/tool.pid` exists and is non-empty (`echo` creates the file before writing), for up to 10 s, then raises.
  - The `question_fail`, `question_twice`, `exit_tool` and `sleep` scenarios require `FAKE_KIRO_GATE_DIR`. `wait_gate`, `wait_tool_pid` and `tool_pid_command` raise `RuntimeError("FAKE_KIRO_GATE_DIR is not set")` without it. The `home` fixture always sets it.
  - `question_fail`: `wait_gate("question_fail")` replaces `sleep(0.5)`.
  - `question_twice`: `wait_gate("question_twice")` replaces `sleep(0.2)`.
  - `exit_tool`: runs `tool_pid_command()` instead of `sleep 30`, and `wait_tool_pid()` replaces `sleep(0.3)`.
  - `sleep`: runs `tool_pid_command()` instead of `sleep 30`.
  - Update the module docstring.
- `tests/test_kiro_harness.py`:
  - The `home` fixture sets `FAKE_KIRO_GATE_DIR=tmp_path/"gates"` (created).
  - New helpers: `_open_gate(tmp_path, name)`, `_tool_pid(tmp_path)` (waits via `_until` for the file to be non-empty, like `tests/test_kiro_mcp.py:115`) and `_pid_gone(pid)`. A pid counts as gone if `/proc/<pid>` is absent or its state is Z.
  - Rework the four tests named in Context to use them.
- `tests/test_host_config.py`: `_run_loop(host, until)` polls `until()` every 10 ms for up to 5 s (raising if it never holds), then cancels. Its three callers pass:
  - `test_sync_loop_brings_host_edits_in`: `len(source.requests) > 2` and the new value visible;
  - `test_sync_loop_keeps_values_and_runs_on_after_failures`: `caplog.text.count("Periodic sync failed") >= 2`;
  - `test_sync_loop_survives_an_unexpected_error` (line 432): at least one more `ScriptedSource` reply consumed after the one that raises `RuntimeError`, so the loop is shown to continue past the error.
- `cli/src/archie_cli/stats.py`:
  - Module function `_wait_notice()` echoes the notice. The timer calls `lambda: _wait_notice()`, so tests can patch it.
- `tests/test_cli_stats.py`: the holder thread sets a `held` event once it holds `index._locked`, and the test waits on `held` (5 s bound) before invoking `stats`. The test patches `_wait_notice` to echo and then set `release`. The holder waits on `release` for up to 5 s.
- `cli/src/archie_cli/login.py:262`: `raw = grant.get("interval")`. The interval is `5.0` if `raw is None`, else `max(0.0, float(raw))`.
- `tests/test_cli_login.py`:
  - `_grant`/`_device_server` accept `interval=None` to omit the field.
  - New tests for interval 0 and a missing interval, both calling `device_login` with `sleep=sleeps.append`.
- `tests/test_tui_window.py`:
  - `_quiet(pilot, view)` (new): pauses until `(view.window, view.scroll_y, view.max_scroll_y, len(_mounted_keys(view)))` is unchanged across two consecutive pauses (min 2, max 40). `_wheel`, `_scroll` and `_page` use it.
  - The three flaky tests:
    - `test_live_rows_while_following_trim_the_top_beyond_the_overscan` (tu07): assert `view.window == (OVERSCAN + 1, WINDOW + OVERSCAN + 1)` straight after `_add(view, 1)`, before any pause (`_add_row` sets the window synchronously); then replace the following pause with `_settled` on `len(_mounted_keys(view)) == WINDOW and view.is_vertical_scroll_end`, and keep the checks;
    - `test_a_grown_window_following_the_end_trims_on_append_or_resize`: replace the 4 fixed pauses with `_settled(pilot, view, lambda: view.window == (total - WINDOW, total) and len(_mounted_keys(view)) == WINDOW)`;
    - `test_replay_mounts_only_the_latest_window`: after `_filled`, `_settled(pilot, view, lambda: view.window == (80, 100) and len(_mounted_keys(view)) == WINDOW and view.is_vertical_scroll_end)`, then the existing assertions.
  - `_quiet` raises `AssertionError` with the last state if it hasn't settled after 40 pauses, like `_settled`.
- `tests/test_skills.py`: `test_repo_persona_skills_are_discovered`, following `test_repo_plugin_skills_are_discovered` (line 228).
- `CONTRIBUTING.md`: the "Choosing tests" section, plus a note on the 60 s timeout, `@pytest.mark.timeout(n)` and no fixed sleeps.
- `AGENTS.md`: a pointer in "Working rules".

### Error handling

- A gate or pid file that never appears: the fake's `wait_gate` raises after 10 s. Its prompt task then dies without answering `session/prompt`. The test's own `asyncio.wait_for(task, 10)`, or the 60 s pytest timeout, fails the test with a traceback instead of hanging.
- `_strip_session_env` only deletes names. A test that needs a variable sets it with `monkeypatch`, as today.

## Milestones

### [x] M1 — No hangs: per-test timeout and a deterministic question-failure test

- **Approach:**
  - Add `pytest-timeout` and `timeout = 60` (D3–D5).
  - Add the gate dir to the `home` fixture, plus `wait_gate` and `_open_gate`.
  - Rework `test_question_call_failed_by_kiro_clears_it`:
    1. start `handle_message("question_fail")` as a task;
    2. `await _until(lambda: harness.pending_question)`;
    3. open the `question_fail` gate;
    4. `await asyncio.wait_for(task, 10)`;
    5. keep the existing assertions.
  - ⚠️ Confirm with the probe that the `signal` method fails an asyncio test and the next test runs. If it doesn't, add a root `conftest.py` `pytest_pyfunc_call` hookwrapper that runs coroutine tests under `asyncio.wait_for(..., timeout - 5)`, keep `signal` for sync tests, and record a deviation.
- **Test seam:** pytest's outcome for the probe file; the harness's public `handle_message` and `pending_question`.
- **Deliverable:** a full run can no longer hang, and the hanging test passes.
- **Verify:**
  - the probe AC (1 failed, 1 passed, under 15 s; delete the probe afterwards);
  - `for i in $(seq 20); do scripts/dev test -q tests/test_kiro_harness.py -k question_call_failed || break; done`: 20 passes;
  - `scripts/dev test tests/test_kiro_harness.py` passes.
- **Outcome:**
  - Added `pytest-timeout>=2.4,<3` (locked at 2.4.0) and `timeout = 60`.
  - The probe (`-o timeout=2`) gave an async 120 s sleep and a sync 120 s sleep "Failed: Timeout (>2.0s)" each, and both following tests passed: 2 failed, 2 passed in 4.1 s. The probe file was deleted.
  - The fake gates `question_fail` on `FAKE_KIRO_GATE_DIR/question_fail.go`; the test opens it once `pending_question` is set.
  - `test_question_call_failed_by_kiro_clears_it` passed 20/20 (about 1.8 s each). `tests/test_kiro_harness.py tests/test_kiro_mcp.py`: 73 passed.

### [x] M2 — The suite ignores the session container's environment

- **Approach:**
  - Write `tests/test_test_environment.py` first and see it fail in this container.
  - Add `_strip_session_env()` to the root `conftest.py` (D7) above the existing pins, with a comment naming the two leaks it prevents: `ARCHIE_PLUGINS_DIR`/`ARCHIE_PERSONA_DIR` (October 2026 review; now pinned at `conftest.py:21-26`) and `ARCHIE_BACKEND` (December 2026).
- **Test seam:** `os.environ` as seen by a test and by a `sys.executable -c` subprocess.
- **Deliverable:** `scripts/dev test` in a session container no longer fails the 26 `ARCHIE_BACKEND` tests.
- **Verify:** `scripts/dev test tests/test_test_environment.py tests/test_question_tool.py tests/test_ws_integration.py tests/test_local_api.py tests/test_host_config.py` passes with `ARCHIE_BACKEND=kiro` still exported. Before the fix, `test_test_environment.py` fails.
- **Outcome:**
  - `_strip_session_env()` runs at the top of the root `conftest.py`, before the `archie_*` imports. It removes every `ARCHIE_*` variable and `KIRO_API_KEY`/`OPENAI_API_KEY`; the plugin and persona pins are set after it, as before.
  - `tests/test_test_environment.py` failed 2/2 before the change (left set: `ARCHIE_BACKEND`, `ARCHIE_SESSION_ID`, …) and passes after.
  - With `ARCHIE_BACKEND=kiro` still exported: the targeted set (environment, question tool, ws integration, local API, host config, Kiro harness, skills, plugin enabled, runner, environment) gave 252 passed.
  - Full `scripts/dev test` with no deselect: 6,257 passed in 347 s (baseline: 17 failed, 9 errors, and a hang).

### [x] M3 — Cheap per-test fixtures

- **Approach:** D8 and the `serve_forever(poll_interval=0.01)` change, as listed in Code structure.
- **Test seam:** the existing suite (behaviour unchanged); `--durations` for the cost.
- **Deliverable:** per-test setup and teardown overhead mostly gone.
- **Verify:**
  - `scripts/dev test tests/test_markup.py` finishes in under 8 s (was about 19 s);
  - `scripts/dev test tests/test_gh_wrapper.py plugins/aws/tests --durations=0` shows teardown totals under 2 s;
  - `scripts/dev test tests plugins` passes.
- **Outcome:**
  - Added a session fixture `per_test_dirs`, and switched `_isolated_nexus_home` and `_login_bypass` to `tempfile.mkdtemp` under it. Removed the duplicate `_isolated_archie_home`, and gave `fake_agent_socket` a 0.01 s `serve_forever` poll.
  - `tests/test_markup.py`: 2,037 passed in 1.6 s (was about 19 s).
  - `tests/test_gh_wrapper.py plugins/aws/tests`: teardown total 0.16 s (was about 30 s).
  - Full run: 6,256 passed and 1 failed in 259 s (was 347 s).
    - The failure was `test_tui_window.py::test_a_grown_window_following_the_end_trims_on_append_or_resize[resize]`, one of the fixed-pause tests that M5 fixes.
    - It passed 5/5 in whole-file runs afterwards, and 3/3 on the pre-change tree.

### [x] M4 — Device login honours the server's interval

- **Approach:**
  - Add the two `test_cli_login.py` tests first: interval 0 gives `sleeps[0] == 0`, which fails before the fix; a missing interval gives 5.
  - Then fix `login.py:262` as in Code structure.
- **Test seam:** `login.device_login(..., sleep=sleeps.append)`, and the existing CliRunner tests.
- **Deliverable:** the four CliRunner login tests no longer sleep 5–10 s each.
- **Verify:** `scripts/dev test tests/test_cli_login.py` passes in under 5 s.
- **Outcome:**
  - `login.py` uses the server's interval: 0 means no wait (negatives clamp to 0), and a missing or null interval means 5 s.
  - New tests `test_device_login_polls_at_once_when_the_interval_is_zero` (before the fix it got `[5.0, 5.0] == [0, 0]`, a failure) and `test_device_login_waits_five_seconds_when_the_grant_has_no_interval`. `_grant` can omit the field.
  - `tests/test_cli_login.py tests/test_device_flow.py`: 106 passed in 1.7 s (`test_cli_login.py` alone was about 36 s).

### [x] M5 — Deterministic timing-dependent tests

- **Approach:**
  - **Kiro:** in `fake_kiro.py` and `test_kiro_harness.py`, as listed in Code structure (D9).
    - The restart test waits for the pid, finishes the restart and asserts `_pid_gone(pid)` via `_until`.
    - The interrupt test waits for the pid instead of `ToolCall` + 0.3 s. After the interrupt it waits with `_until(lambda: _pid_gone(pid))` (the MCP server sends SIGTERM, then SIGKILL) and keeps the under-3 s check.
    - The two-question test opens the `question_twice` gate after the first question is pending.
  - **`test_host_config.py`:** `_run_loop(host, until=…)` with the conditions the asserts check.
  - **`stats.py`/`test_cli_stats.py`:** the `_wait_notice` hook.
  - **`test_tui_window.py`:** fix the three flaky tests as in Code structure.
- **Test seam:** the same public harness and CLI and TUI entry points the tests use now.
- **Edge cases:** if the shell tool wraps the command so that `$$` is an outer shell, the pid still identifies the process group that the harness kills. `_pid_gone` treats a zombie as gone.
- **Deliverable:** the listed tests have no fixed waits or `pgrep`, and they pass under load.
- **Verify:**
  - `for i in $(seq 20); do scripts/dev test -q -p no:cacheprovider tests/test_kiro_harness.py tests/test_host_config.py tests/test_cli_stats.py tests/test_tui_window.py -k 'restart_kills or interrupt_cancels or second_question or question_call_failed or sync_loop or waits_for_lock or trim_the_top or grown_window or replay_mounts' || break; done`: 20 passes;
  - 3 concurrent runs of `scripts/dev test tests/test_kiro_harness.py tests/test_host_config.py tests/test_cli_stats.py tests/test_tui_window.py` (started together with `&` and `wait`) all pass;
  - `rg -n 'pgrep|asyncio.sleep\(0\.3\)' tests/test_kiro_harness.py tests/fake_kiro.py` and `rg -n '0\.01 \* ticks|Timer\(0\.3' tests/test_host_config.py tests/test_cli_stats.py` find nothing.
- **Outcome:**
  - **Fake Kiro:** `tool_pid_command()` and `wait_tool_pid()` added. `exit_tool` and `sleep` write the tool pid; `exit_tool` exits only once the pid is written; `question_twice` waits for its gate.
  - **Kiro tests:** the restart and interrupt tests wait for the pid and assert `_pid_gone(pid)` through `_until`. `_pid_gone` uses `/proc`, or `ps` when there is no `/proc`. The two-question test opens its gate.
  - **`test_host_config.py`:** `_run_loop(host, until=…)` polls a condition for each of its three callers.
  - **Stats:** `stats._wait_notice()` added as a hook. The lock test waits for the holder to take the lock and releases it from the notice.
  - **TUI:** the three window tests wait with `_settled` on their asserted state, and tu07 has its synchronous window check.
  - Mutation checks: removing `cancel_all()` in `_on_exit` (kr24) fails the restart test, and making `cancel_all` kill nothing (kr56) fails the interrupt test.
  - Verify:
    - the 20-run loop over the 13 reworked tests: 20/20;
    - 3 concurrent runs of the four files: 159 passed each, in 94 s;
    - both `rg` checks find nothing.

### [x] M6 — Faster TUI window walks

- **Approach:** add `_quiet` (D10) and use it in `_wheel`, `_scroll` and `_page`. Keep every assertion as it is.
- **Test seam:** `tests/test_tui_window.py` through `App.run_test()`.
- **Deliverable:** `test_tui_window.py` takes about half as long, with the same assertions.
- **Verify:**
  - `scripts/dev test tests/test_tui_window.py` passes in at most 30 s (was about 54 s);
  - it passes 10 runs in a row and 3 concurrent runs.
  - If `_quiet` causes a failure, set its minimum to 3 pauses and record that. If it is still unstable, revert M6 and record a deviation.
- **Outcome:**
  - `_quiet()` replaces the fixed 4-pause waits in `_wheel` and `_scroll`, and the 3-pause wait in `_page`. Every assertion is unchanged.
  - `tests/test_tui_window.py` takes 44 s (was 54 s). It passed 10/10 sequential runs and 3/3 concurrent runs (38.6 s each).
  - The 30 s target was missed; see Deviations. The slowest test, `test_wheeling_down_from_the_top_reaches_the_latest_rows`, needs 338 pauses at about 30 ms each (10.1 s). Most steps now settle in the 2-pause minimum, so the remaining cost is the number of steps times Textual's per-pause cost.

### [x] M7 — Test-scope guidance and a persona skill check

- **Approach:**
  - Add `test_repo_persona_skills_are_discovered` (D12).
  - Write "Choosing tests" in `CONTRIBUTING.md`:
    - a short rule set: targeted tests while iterating; the full suite before a PR, and for any change to `shared/`, the conftests, `pyproject.toml`, `uv.lock` or `scripts/dev`;
    - a table from area to command covering persona skills (including `tests/test_build_it_worktree.py` for the build-it scripts), prompts and agents, plugins, the TUI, other CLI, the Kiro backend, the native loop and harness, exec and tools, orchestrator web and API, auth and login, lifecycle, metrics and insights, and shared contracts;
    - the plugin row is a template, `scripts/dev test plugins/<id>/tests tests/test_plugin_layout.py tests/test_skills.py tests/test_plugin_manifest.py`, with a note that `github`, `openai`, `kiro` and `scalr` have no `tests/` dir (drop that path; `github` maps to `tests/test_gh_wrapper.py`, `openai` to `tests/test_openai_api.py`);
    - notes on `-k`, `--lf`, the timeout and `@pytest.mark.timeout`.
  - Point to the section from `AGENTS.md` "Working rules" and from `CONTRIBUTING.md` "Checks".
  - Build the table from the test-to-module map gathered in discovery; every path in it must exist.
- **Test seam:** the commands in the table.
- **Deliverable:** an agent changing one area can find and run its tests in one step.
- **Verify:**
  - a script extracts every `scripts/dev test …` command from the table and runs each, expanding the plugin template once per plugin id; all exit 0;
  - the persona-skill AC: temporarily remove `name:` from one persona `SKILL.md`, see the test fail, revert.
- **Outcome:**
  - `CONTRIBUTING.md` changes:
    - a run-time note under Checks;
    - a new "Choosing tests" section: full-suite and no-test rules, a 16-row area → command table, the plugin note, and timing and narrowing advice;
    - a new "Writing reliable tests" section (timeouts, no fixed sleeps, no machine-wide state, no session env, cheap fixtures).
  - `AGENTS.md` "Working rules" points to the section.
  - `test_repo_persona_skills_are_discovered` passes on the real tree. With `name:` removed from `persona/skills/council/SKILL.md` it failed ("needs frontmatter with name and description"); the file was then restored.
  - Verify: a script extracted the 16 table commands, expanded the plugin row for all 12 plugins (27 commands), and ran each. All exited 0. The slowest were the TUI row (103 s) and the Kiro row (43 s); the rest took under 10 s.

### [x] M8 — Full-run time target

- **Approach:**
  - Run the suite twice in a row with nothing else running and time each run.
  - If a run takes more than 210 s, list the top 20 tests by `--durations=20` and fix the largest avoidable cost the same way as M3–M6. That means fixed sleeps, fixed pause counts and repeated expensive setup; never deleting or skipping a test or weakening its assertions.
  - Then re-measure.
  - Stop after two rounds of fixes. If the target is still missed, record the measured time and the remaining top offenders under Risks.
- **Test seam:** the whole suite.
- **Deliverable:** a serial run within the 210 s target, or a recorded shortfall with its causes.
- **Verify:** `for i in 1 2; do s=$(date +%s); scripts/dev test -q -p no:cacheprovider | tail -1; echo "$(( $(date +%s) - s )) s"; done`: each reports 0 failed and at most 210 s.
- **Outcome:**
  - Two consecutive serial runs in the session container, with `ARCHIE_BACKEND=kiro` exported, nothing deselected and nothing else running: 6,260 passed in 208 s (shell: 210 s) and 6,260 passed in 206 s (shell: 208 s). 0 failed.
  - The target was met with no extra fixes. The margin is small; see Risks.
  - The top costs now are the TUI walk tests (10.8 s, 7.8 s, 4.0 s) and `test_tui_app.py::test_switching_never_draws_the_widgets_of_a_pane_being_removed` (6.0 s).

## Deviations

- M6: `test_tui_window.py` is 44 s, not the planned ≤ 30 s. About 30 ms per `pilot.pause()` is Textual's cost, and the walk tests need hundreds of single-event steps by design (D10). Cutting further would mean changing the tests' geometry, which is left to M8 if the full-run target needs it. No scope change.

## Risks

- The `signal` timeout method could interact badly with Textual or asyncio internals. M1 checks this on an asyncio probe; the TUI is covered by the full runs.
- `_quiet` could stop too early under load if Textual defers work past two idle pauses. M6 has a fallback.
- PR #51 conflicts in `conftest.py`, `tests/conftest.py`, `tests/test_host_config.py` and `tests/test_kiro_harness.py`.
- The 210 s target is measured on this 4-CPU container, and M8's first run was right at it (210 s by the shell clock). A loaded or slower machine will take longer. The guidance gives "about 3.5 minutes on a 4-CPU machine", with that context. Issue #62 (xdist) is the lever for more.

## Review

- Plan review: 2 passes.
  - Pass 1: 1 ❌, 8 ⚠️, 8 ℹ️, all accepted.
    - ❌: the 210 s requirement had no milestone; added M8 with a fallback.
    - ⚠️: exact M5 commands and mechanical checks; D14 for the login interval; D10's rejected option; a concrete D3 fallback; plugins with no `tests/` dir in the M7 table; named `_run_loop` conditions for all three callers; required `FAKE_KIRO_GATE_DIR`; non-empty pid file; `_until` for `_pid_gone`.
    - ℹ️: AC wording on polling sleeps; build-it scripts in the persona row; the third `_run_loop` caller; line numbers; `_quiet` raising; the tu07 expected window; the replay test's condition; the October leak named.
  - Pass 2: 3 ⚠️, 1 ℹ️, all accepted.
    - `exit_tool` must use `tool_pid_command()`.
    - `/usr/bin/time` isn't installed; use shell timing.
    - The stats test must wait for the holder to take the lock.
    - tu07's remaining fixed pause is now `_settled`.

- Code review: 1 round, with `general` and `risk` (risk ran because `login.py` parses a server response and the conftest change touches secret env vars). No ❌ or ⚠️; all 6 ℹ️ fixed:
  - `CONTRIBUTING.md` rows no longer name `shared/` paths, which contradicted the full-suite rule. A note says a `shared/` change needs the full suite and suggests a first check.
  - `AGENTS.md` links to the rule instead of repeating its triggers (they had drifted: `scripts/dev` was missing).
  - "Run nothing for docs" now names its one exception: moving `docs/plugins.md` (`tests/test_plugin_layout.py`).
  - `tool_pid_command()` documents "one tool per turn".
  - risk: `""` or another non-numeric interval raised `ValueError`, where the old `or 5` gave 5 s. `_poll_interval()` now falls back to 5 s, tested with `""`, `"soon"`, `[1]`, `-3` and `"2"`.
  - risk: the pid path is now `shlex.quote`d.
  - ❓ answered: in `test_replay_mounts_only_the_latest_window`, waiting on exactly the asserted state is intended (D10/M5). A regression shows as "not settled: window …", which includes the state.
- Spec check:
  - timeout: `pyproject.toml` and the M1 probe;
  - deterministic question failure: M1, 20/20;
  - env isolation: `tests/test_test_environment.py` and the M2 runs;
  - run time: M8 and the final run;
  - login interval: `test_cli_login.py`, 3 new tests;
  - timing tests: M5;
  - guidance: M7, all 27 commands green;
  - persona skill check: M7 break test.
  - Every change traces to one of these. The `stats._wait_notice` hook serves the timing requirement.
- Merge risk: Low. The change is almost all test infrastructure and docs. The one product change, the CLI poll interval, matters only when the server sends 0 or garbage; the orchestrator always sends 5 and answers fast polls with `slow_down`. A test that needed a stripped variable would fail visibly, not silently.

## Outcome

The suite no longer hangs and ignores the session container's environment. A serial run takes about 3.5 minutes (was about 6 minutes plus a hang). Agents have a per-area test map.

- Final full run in this container, with `ARCHIE_BACKEND=kiro` exported and nothing deselected: 6,265 passed in 207 s. `scripts/dev ruff check .` passes. `ruff format --check` flags only the pre-existing `persona/skills/python/assets/output.py`.
- Not verified:
  - the run on a macOS host, including the `ps` fallback in `_pid_gone`;
  - run time on machines other than this 4-CPU container.

PR: https://github.com/simon-downes/archie-nexus/pull/63
CI: none (no checks configured on the repository)

## Follow-ups

- #54–#61: test gaps from the December 2026 mutation reviews.
- #62: pytest-xdist.
- #56: the Kiro harness race behind the old hang (a question failed before it registers).
