# 109 — Test gaps: orchestrator access, gateway, login and workspaces

Status: done
Branch: build-it/109-access-gateway-test-gaps (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/109-access-gateway-test-gaps

## Objective

GitHub issue #54. A mutation review at `77c3f66` found 9 surviving mutations in the
orchestrator's access layer, agent gateway, login, user sessions, agent sync and workspace
resolution, plus a test fixture (`_login_bypass`) that hides the real Host check from every
non-`real_auth` module. When done, every listed mutation, re-applied by hand, fails at least
one test, and the gateway-to-app hop is tested against the real Host policy.

## Context

- The issue is the spec (no interview: the user can't be reached). Items: P1 oa63, oa59,
  oa47; P2 oa61, oa20, oa69 and the `_login_bypass` hop coverage; P3 oa5, oa32, oa72, oa73,
  oa34. Each mutation (file, line, suggested test) is in the brain entry
  `knowledge/archie-nexus/test-review-2026-12/orchestrator-auth.md`, sections 2 and 4.
- Prerequisite #53 merged as PR #63. The issue's other dependency, #51, was replaced by
  open PR #64; the user decided to handle it later, so this works against current `main`.
  #64 touches `access.py`, `login_web.py`, `login_state.py`, `users.py`, `agent_api.py`,
  `agent_sync.py`, `tests/conftest.py`, `test_access.py`, `test_login_web.py`,
  `test_users.py` and `test_agent_sync_api.py`, so a rebase conflict is expected.
- Every mutation site was rechecked on the worktree; all still apply, and the line numbers
  are unchanged from `77c3f66` (`agent_gateway.py:55`, `agent_sync.py:69-71`,
  `login_web.py:346`, `agent_api.py:100`, `users.py:366-371`, `workspaces.py:90`,
  `access.py:313-315`, `login_state.py:213`, `workspaces.py:319`, `workspaces.py:455`,
  `login_state.py:278`).
- The only internal hop into the main listener is the agent gateway: `archie serve` builds
  `AgentGateway(upstream_url(_upstream_host(bind_host), main_port))` (`cli/src/archie_cli/cli.py:514-525`).
  The CLI and TUI are external clients and `tests/test_cli_login.py` is already `real_auth`.
- Expired device grants are kept for `DEVICE_EXPIRED_RETENTION` (`login_state.py:327-330`),
  so an expired grant is still in the store when `decide_device_grant` runs: its own expiry
  check is reachable from a direct call, which makes oa34 testable.
- Parallel builds own other files (#55 `lifecycle.py`, `docker.py`, `auth.py`, ...; #56 Kiro;
  #60 insights, titles, `test_cli_login.py`). This build stays in the Scope's test files.

## Baseline

- Check commands: `scripts/dev test <paths>`, `scripts/dev ruff check <files>`,
  `scripts/dev ruff format --check <files>`; full suite `scripts/dev test` once at review.
- Setup: `scripts/dev sync`.
- Setup leftovers: none (`git status --short` clean after sync).
- Failing before this work: none. Targeted rows (login/access/gateway row plus
  `tests/test_workspaces.py`): 433 passed.
- Not included: the user's untracked `plans/060*` and `plans/070*` files in their checkout
  (unrelated, not in the worktree).

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How to cover the `_login_bypass` gap | One `real_auth` smoke test per internal hop; the gateway is the only one, so the oa63 test is it, parametrised over the upstreams `archie serve` really builds (loopback and `::` binds) | Let the bypass keep the real `host_allowed` | 27 non-`real_auth` test files reach the app with hosts the real policy refuses (`TestClient`'s `testserver`, `http://test`, `http://main`); keeping the real check would mean editing all of them, far outside Scope and touching files other builds own. No `conftest.py` change is needed. | self |
| D2 | Where the oa63 smoke test lives | Convert `test_agent_sync_passes_through_gateway_to_existing_handler` in `tests/test_agent_gateway.py` to a function-level `real_auth` test | A new module; a test in `test_access.py` | The issue names that test; `_login_bypass` reads `get_closest_marker`, so a function mark works without marking the whole module. | self |
| D3 | Expected values for hashes | Hex literals of SHA-256 for fixed tokens | `hashlib.sha256(...)` in the test | The issue's Done-when asks for literals, not recomputed values. A fixed token needs `_TokenRuntime` to return a constant. | self |
| D4 | oa47 second-enrolment timing | Advance the login clock 30 s before submitting the second enrolment | Submit at the same instant | At the same step `accept_step` refuses the replay, so the mutation would still fail with `CODE_FAILED` and the test would pass for the wrong reason. | self |
| D5 | oa69 in lifecycle start tests | Skip; cover `resolve_workspace` and `list_workspaces` only | Add a case to `tests/test_orchestrator_lifecycle.py` | That file is outside Scope; `lifecycle.py:142` calls the same `resolve_workspace`, so the unit test guards the start path too. | self |
| D6 | Where the oa32 and oa34 unit tests live | `test_login_web.py` (oa32) and `test_device_flow.py` (oa34), next to the existing direct `LoginState` tests | A new `test_login_state.py` | Scope lists only existing files; `test_device_flow.py:323` already unit-tests `LoginState` directly. | self |
| D7 | Reviewers | Self-review against `CODE-REVIEW.md` and `PLAN-REVIEW.md` | Subagent reviewers | This session has no subagent tool; the user runs an independent review afterwards. | self |

## Requirements

- MUST make each of oa63, oa59, oa47, oa61, oa20, oa69, oa5, oa32, oa72, oa73, oa34 fail at
  least one test when re-applied by hand.
  - AC: for each ID, applying the mutation and running the named test fails; restoring the
    file with `git checkout -- <file>` makes it pass. Recorded in the PR table.
- MUST test the gateway-to-app hop with the real Host and Origin checks (D1).
  - AC: a `real_auth` test sends agent sync through `AgentGateway` with client Host
    `host.docker.internal:7601` and gets 200 for a valid token and 401 for a wrong one.
- MUST assert exact literal values and use no fixed sleeps, no `pgrep`, no fixed `/tmp`
  names and no session env (CONTRIBUTING "Writing reliable tests").
  - AC: review of the diff; the targeted rows, the full suite and
    `scripts/dev ruff check` / `ruff format --check` on the touched files pass.
- MUST fix the code if any new test fails on the current code (a bug), keeping the test.
  - AC: such a test failed before the fix and passes after it.

Out of scope: #64's changes, other issues' files, the excluded equivalent survivors oa15,
oa16, oa28 and oa50.

## Design

### Overview

Test-only change in the Scope's files. Each new or strengthened test targets one mutation
at its public seam (HTTP through the ASGI app, or the module function).

### Code structure

| ID | Test file | Test |
|---|---|---|
| oa63 | `tests/test_agent_gateway.py` | `test_agent_sync_passes_through_gateway_to_existing_handler` (now `real_auth`, parametrised `127.0.0.1`/`::` binds); plus `host == "main"` in `test_agent_prefix_forwards_all_methods_query_body_and_headers` |
| oa59 | `tests/test_agent_sync_api.py` | `test_create_stores_the_hash_of_the_prepared_token` reads the row; new `test_token_hash_is_the_sha256_hex_of_the_token` |
| oa47 | `tests/test_login_web.py` | new `test_a_second_login_enrolment_cannot_replace_an_enrolled_secret` |
| oa61 | `tests/test_agent_sync_api.py` | `Digest` case in `test_sync_without_a_valid_token_is_401` |
| oa20 | `tests/test_users.py` | new `test_an_unreadable_expiry_does_not_authenticate_and_is_deleted` |
| oa69 | `tests/test_workspaces.py` | new `test_a_link_to_the_root_itself_is_not_a_workspace` |
| oa5 | `tests/test_login_web.py` | new `test_a_non_bearer_authorization_wins_over_a_valid_cookie` |
| oa32 | `tests/test_login_web.py` | new `test_an_enrolment_is_found_only_for_its_own_kind` |
| oa72 | `tests/test_workspaces.py` | new `test_a_fifo_with_a_writer_in_place_of_head_is_not_read` |
| oa73 | `tests/test_workspaces.py` | new `test_locate_refuses_paths_that_only_start_with_the_workspace_prefix` |
| oa34 | `tests/test_device_flow.py` | new `test_decide_refuses_a_grant_at_its_expiry` |

## Milestones

### [x] M1 — Gateway and agent-sync gaps (oa63, oa59, oa61)

- **Approach:** in `tests/test_agent_gateway.py`, mark the gateway-to-app test
  `@pytest.mark.real_auth`, set `app.state.login_state = LoginState(policy=build_policy(...))`
  for port 7600 as `tests/test_access.py:38-49` does, build the upstream with
  `cli._upstream_host` and `upstream_url`, and use client `base_url`
  `http://host.docker.internal:7601`. Add the `host` assertion to the mock-upstream test. In
  `tests/test_agent_sync_api.py`, give `_TokenRuntime` a constant token, read
  `sessions.agent_token_hash` from the db and compare with a literal; add a `token_hash`
  literal unit test and the `Digest` 401 case.
- **Test seam:** HTTP through `AgentGateway` into the real app; `POST /api/agent/sync`;
  `tracker.create` and the `sessions` row.
- **Deliverable:** the three mutations fail tests.
- **Verify:** `scripts/dev test tests/test_agent_gateway.py tests/test_agent_sync_api.py`
  passes; each mutation re-applied fails its test.
- **Outcome:** `scripts/dev test tests/test_agent_gateway.py tests/test_agent_sync_api.py`:
  33 passed. Re-applied: oa63 failed both `test_agent_sync_passes_through_gateway_to_existing_handler`
  cases and `test_agent_prefix_forwards_all_methods_query_body_and_headers`; oa59 failed
  `test_token_hash_is_the_sha256_hex_of_the_token` and
  `test_create_stores_the_hash_of_the_prepared_token`; oa61 failed
  `test_sync_without_a_valid_token_is_401[digest]`. No bug: all new tests passed on the
  current code.

### [x] M2 — Login, user-session and device gaps (oa47, oa5, oa32, oa20, oa34)

- **Approach:** in `tests/test_login_web.py`, follow
  `test_a_user_without_a_secret_enrols_before_a_session_exists` (`:504`): NULL the secret,
  POST `/login` twice, complete the first, advance the clock 30 s (D4), submit the second;
  assert 400 with `LOGIN_FAILED`, one `user_sessions` row and the first secret stored. Add
  the `Basic` + cookie 401 test and a `LoginState` unit test for `enrolment()` kinds. In
  `tests/test_users.py`, set `expires_at = 'garbage'` on a session row. In
  `tests/test_device_flow.py`, unit-test `decide_device_grant` at exactly the expiry.
- **Test seam:** HTTP through the app (`real_auth` modules); `UserStore.user_for_token`;
  `LoginState` methods.
- **Deliverable:** the five mutations fail tests.
- **Verify:** `scripts/dev test tests/test_login_web.py tests/test_users.py tests/test_device_flow.py`
  passes; each mutation re-applied fails its test.
- **Outcome:** the three files: 176 passed. Re-applied: oa47 failed
  `test_a_second_login_enrolment_cannot_replace_an_enrolled_secret` (303 instead of 400:
  the second enrolment replaced the secret); oa5 failed
  `test_a_non_bearer_authorization_wins_over_a_valid_cookie`; oa32 failed
  `test_an_enrolment_is_found_only_for_its_own_kind`; oa20 failed
  `test_an_unreadable_expiry_does_not_authenticate_and_is_deleted`; oa34 failed
  `test_decide_refuses_a_grant_at_its_expiry`. No bug: all new tests passed on the current
  code.

### [x] M3 — Workspace gaps (oa69, oa72, oa73)

- **Approach:** in `tests/test_workspaces.py`, add a `root/all -> root` symlink case for
  `resolve_workspace` and `list_workspaces`; a FIFO HEAD held open `O_RDWR` with a fake ref
  written into it, scanned with the same thread-and-join guard as
  `test_a_fifo_in_place_of_head_does_not_block` (`:247`), asserting `branch is None`; and
  `locate` on `/workspacefoo` and `/workspace-x/y` with repos at `<ws>/foo` and `<ws>/-x`,
  plus a positive control for `/workspace/foo`.
- **Test seam:** `resolve_workspace`, `list_workspaces`, `scan_repos`, `locate`.
- **Deliverable:** the three mutations fail tests.
- **Verify:** `scripts/dev test tests/test_workspaces.py` passes; each mutation re-applied
  fails its test.
- **Outcome:** `tests/test_workspaces.py`: 67 passed. Re-applied: oa69 failed
  `test_a_link_to_the_root_itself_is_not_a_workspace` (did not raise); oa72 failed
  `test_a_fifo_with_a_writer_in_place_of_head_is_not_read` (branch `fake` read from the
  FIFO); oa73 failed `test_locate_refuses_paths_that_only_start_with_the_workspace_prefix`
  (`/workspacefoo` located repo `foo`). No bug.

## Deviations

## Risks

- A rebase onto PR #64 will conflict in `tests/conftest.py`'s neighbours: `test_login_web.py`,
  `test_users.py` and `test_agent_sync_api.py` (this build doesn't touch `conftest.py` or
  `test_access.py`).
- The FIFO test depends on Linux FIFO semantics (`O_RDWR` open doesn't block); the suite
  already relies on `os.mkfifo`.

## Review

- Plan review: one self-review pass against `PLAN-REVIEW.md` (no subagent tool in this
  session, D7). Findings: ℹ️ the Risks line on #64 named the wrong files (fixed); ℹ️ the
  reliability MUST had no lint AC (added ruff). No ❌, so no second pass.
- Code review: one self-review round against `CODE-REVIEW.md` in both roles (no subagent
  tool, D7). `general`: checked each new test for tautology (hash expectations are
  literals; the oa47 test advances a TOTP step so the replay check can't mask the
  mutation; the oa34 test asserts the grant is still in the store so the identity check
  can't mask it) and for order dependence (the gateway test's `LoginState` is reset by
  `_login_bypass`'s `real_auth` branch). No findings. `risk` ran because the change
  covers auth: test-only diff, no source, no secrets (the tokens are fixed test strings),
  no new dependencies. No findings.
- Spec check: every listed mutation traces to a test that failed when it was re-applied
  (M1-M3 Outcomes); the gateway hop MUST is `test_agent_sync_passes_through_gateway_to_existing_handler`;
  no source change was needed (no test failed on the current code); no fixed sleeps,
  `pgrep`, fixed `/tmp` names or session env in the diff.
- Merge risk: Low: test-only change in the Scope's files; the worst failure is a flaky
  test, and the only OS-dependent one (the FIFO writer) uses the same `os.mkfifo` the
  suite already relies on.

## Outcome

All 11 listed mutations are killed by new or strengthened tests in 7 test files; none was
dropped and no bug was found. The `_login_bypass` gap is covered by a `real_auth` smoke test
of the only internal hop (D1), so `tests/conftest.py` is unchanged. Evidence: targeted rows
(login/access/gateway row plus `tests/test_workspaces.py`) pass; full suite
`scripts/dev test`: 6334 passed in 216.79 s; `scripts/dev ruff check` and
`ruff format --check` on the 7 files pass. Not verified: CI (the repo has no workflows).

PR: https://github.com/simon-downes/archie-nexus/pull/69
CI: none

## Follow-ups

- oa69 in the lifecycle start tests (`tests/test_orchestrator_lifecycle.py`, outside this
  Scope; D5).
