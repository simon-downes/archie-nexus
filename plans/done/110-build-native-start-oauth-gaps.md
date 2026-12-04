# 110 — Fix native start cleanup; test gaps in OAuth, credentials and lifecycle

Status: done
Branch: build-it/110-native-start-oauth-gaps (base: main @ 132c2a6)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/110-native-start-oauth-gaps

## Objective

GitHub issue #55. A native session that fails to become ready is never stopped, because
`_run` only cleans up on `RuntimeError` while `wait_for_ready` raises `DockerError`. Fix that
for both backends, and close the mutation-testing gaps in OAuth refresh and login, the OAuth
callback page, the credential refresh sweep and the credential store. Remove the unused
`credentials/refresh.py` engine. Done when every listed mutation, re-applied by hand, fails a
test.

## Context

- The issue is the spec (Items, Scope, "How to work this issue", "Done when"). The interview
  budget is zero: every decision is `self`.
- Mutation details are in the brain: `knowledge/archie-nexus/test-review-2026-12/recheck.md`
  (P1.1, P1.3, P2.9, P3), `.../data-cli.md` (dt81, dt82) and
  `knowledge/archie-nexus/test-suite-effectiveness-review-2026-10.md` (au, cr, cs, rf tables).
- Issue line numbers are at `77c3f66`; rechecked on `132c2a6` and all still apply at the same
  lines: `lifecycle.py:288-305`, `auth.py:185-298`, `pages.py:57-64,81`,
  `credential_refresh.py:26-29`, `store.py:90-96,139`, `refresh.py:112-123`.
- #51 was replaced by open PR #64, which also touches `auth.py`, `credential_refresh.py`,
  `pages.py`, `shared/.../credentials/*` (including `refresh.py`) and their tests. Work against
  current `main` and ignore #64; a rebase conflict is expected.
- `rg` over `agent/ orchestrator/ cli/ shared/ plugins/` finds no production caller of
  `refresh_credential`, `is_expired`, `can_refresh_noninteractive()` (the function),
  `InteractiveReauthRequired` or `extract_nested`; only re-exports in
  `shared/src/archie_shared/credentials/__init__.py`. The `auth.py:425,460` hits are the
  provider attribute. `oauth.refresh_token` is called only by `refresh_credential`.
  Tests: `tests/test_refresh.py` (only this module) and the `extract_nested` tests in
  `tests/test_oauth.py:91-119`.
- `_release_scratch_dir_after_failed_start` (`lifecycle.py:369-383`) documents the current
  behaviour ("a native readiness timeout leaves the container running"); it keeps its
  `container_running` check, which still matters when `docker stop` fails.
- Parallel builds own other files (#54 access/login/gateway/workspaces/`tests/conftest.py`,
  #56 Kiro, #60 insights/titles/CLI). Only the OAuth callback in `pages.py` is ours.

## Baseline

- Check commands: `scripts/dev test <paths>`, `scripts/dev ruff check <files>`,
  `scripts/dev ruff format --check <files>`.
- Setup: `scripts/dev sync`.
- Setup leftovers: `.venv-archie/` (gitignored).
- Failing before this work: none. Targeted rows (OAuth and credentials; Session start and
  stop, Docker and workspaces; `tests/test_orchestrator_routes.py`): 327 passed.
- Not included: the user's checkout has untracked `plans/060*` and `plans/070*`, unrelated.

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | How `_run` cleans up a failed readiness wait | One `except BaseException` that stops the container, then (Kiro + `DockerError` only) adds the recorded reason and re-raises | Add `DockerError` next to the dead `RuntimeError` branch | `wait_for_ready` raises `DockerError`, the issue asks for cleanup on *any* failure for both backends, and `run_start` already uses `except BaseException` for scratch cleanup | self |
| D2 | Whether a failed `docker run` is also cleaned up | No: cleanup starts once `run_container` returned | Stop after a `run_container` error too | `docker run -d` failing leaves no running container to stop; the issue's bug is readiness | self |
| D3 | rf3–rf5 | Delete `credentials/refresh.py`, its re-exports, `tests/test_refresh.py` and the `extract_nested` tests in `tests/test_oauth.py`; leave `oauth.py` alone | Wire `refresh_credential` into the sweep; keep `is_expired` | No production callers; `AuthService.refresh` + `credential_refresh.py` already do refresh; wiring would be new behaviour the issue doesn't ask for | self |
| D4 | Deterministic `expires_at` in auth tests | Monkeypatch `archie_orchestrator.auth.datetime` with a `datetime` subclass whose `now()` is fixed | Recompute from real `now()`; add freezegun | The issue forbids recomputed expected values; time is a true boundary; no new dependency | self |
| D5 | Where the cs4/cs6 tests live | `tests/test_credential_store.py`, against the real store; cs6 fails `os.replace` by making the store path a non-empty directory | Through the API (no static provider has optional fields, so a replace can't drop a key); mock `os.replace` | The store is the unit that owns replace and temp-file cleanup; a real filesystem failure needs no mock. Same CONTRIBUTING row as the Scope files | self |
| D6 | dt82 test shape | Real routes: log in through a client on `http://test`, call back through a client on `http://other`, with a recording transport | Call `auth_callback` with a hand-built request | Exercises the route and proves the token endpoint is never called | self |

## Requirements

- MUST stop the container (`stop_container(<container name>)`) when `wait_for_ready` raises any
  exception, for native and Kiro, and re-raise the original error (Kiro keeps its startup
  reason).
  - AC: native `DockerError` from readiness → `stop_container` called once with
    `archie-<session_id>`; the test fails on `132c2a6`.
  - AC: `RuntimeError` from readiness → `stop_container` called with the name.
- MUST pin OAuth refresh persistence and the token request (au1–au5).
  - AC: after a refresh the stored credential equals a literal dict (rotated tokens, new
    `expires_at`, `client_id`/`client_secret` kept) and the token endpoint got a literal form
    (config `client_id` override, `client_secret`).
  - AC: a non-object token response raises `ProviderUnavailableError` and leaves the store
    unchanged.
- MUST pin OAuth login persistence (au7).
  - AC: `complete()` stores a literal dict that keeps prior fields, and sends a literal form.
- MUST test the callback's redirect-URI mismatch (dt82) and error escaping (dt81).
  - AC: mismatched origin → 400 "Callback URI mismatch", flow `failed`, no token request.
  - AC: provider `error_description` `<script>…` → body escaped, exact literal.
- MUST test that an invalid stored expiry triggers a refresh (cr4).
  - AC: `expires_at="not-a-date"` with a refresh token → `refresh_expiring_credentials` returns `["google"]`.
- MUST test that `replace_credential` replaces rather than merges (cs4) and that a failed
  write removes its temp file (cs6).
  - AC: replacing `{a, b}` with `{c}` stores exactly `{c}` and keeps other services.
  - AC: a `save_store` whose rename fails raises and leaves no `.credentials-*.tmp` file.
- MUST remove `credentials/refresh.py` and its tests, with no remaining imports (rf3–rf5).
  - AC: `rg` finds no reference; the full suite passes.
- MUST: each listed mutation, re-applied by hand, fails at least one test. New tests use
  literals, no sleeps, no machine-wide state.

Out of scope: other unused helpers in `credentials/oauth.py` (`exchange_code`,
`discover_endpoints`, `register_client`), #64's credential store rewrite, files owned by
parallel issues.

## Design

### Overview

One code fix in `lifecycle._run`, one deletion in `shared/.../credentials/`, and tests at the
public seams: `start_session`/`run_start`, `AuthService`, the `/auth/callback/{provider}`
route, `refresh_expiring_credentials` and the store functions.

### Code structure

- `orchestrator/src/archie_orchestrator/lifecycle.py`: `_run` (D1), the comment above it and
  `_release_scratch_dir_after_failed_start`'s docstring.
- `shared/src/archie_shared/credentials/refresh.py`: deleted. `__init__.py`: drop its
  re-exports and docstring line.
- `CONTRIBUTING.md`: drop `tests/test_refresh.py` from the OAuth row.
- Tests: `tests/test_orchestrator_lifecycle.py`, `tests/test_orchestrator_auth_oauth.py`,
  `tests/test_orchestrator_routes.py`, `tests/test_credential_refresh.py`,
  `tests/test_credential_store.py`, `tests/test_oauth.py`; `tests/test_refresh.py` deleted.

### Error handling

- `stop_container` failing during cleanup: logged by `_cleanup_failed_start` (unchanged); the
  original error is raised; `_release_scratch_dir_after_failed_start` keeps the scratch
  directory if the container still runs.

## Milestones

### [x] M1 — Stop the container on any failed start

- **Approach:** First replace `test_start_session_native_docker_error_unchanged` with a test
  asserting `mock_stop.assert_called_once_with("archie-<id>")` (container name from the
  `wait_for_ready` call) and see it fail. Then apply D1 in `_run`. Make the Kiro tests assert
  the name too; patch `stop_container` in `test_start_session_container_crash_propagates`
  (asserting the name) and in `_fail_start`, so no test shells out to `docker stop`.
- **Test seam:** `start_session` / `run_start` with `wait_for_ready` and `stop_container`
  patched (the Docker boundary).
- **Edge cases:** `stop_container` raises → warning logged, original error raised.
- **Deliverable:** a native session that fails readiness is stopped.
- **Verify:** Lifecycle row passes; the new test failed before the fix; lc1 (restore the
  `except RuntimeError`-only form) and lc1b (drop the cleanup call) fail tests.
- **Outcome:** `_run` now has one `except BaseException` that stops the container and
  re-raises (Kiro still adds its recorded reason). Before the fix 5 tests failed, including
  `test_start_session_native_readiness_failure_stops_the_container` ("Called 0 times") and the
  scratch-cleanup tests once they asserted the stop. After: Lifecycle row 177 passed, ruff
  clean. Mutation results are in the Outcome table.

### [x] M2 — OAuth refresh and login persistence

- **Approach:** In `tests/test_orchestrator_auth_oauth.py` add a recording transport and a
  fixed-clock fixture (D4). Google refresh test: stored `{access_token, refresh_token,
  client_id: stored-client, client_secret, expires_at}`, config override `client_id`;
  assert exact form, URL and stored dict. Non-object response test. `complete()` test with
  prior endpoints and `client_secret` stored. Keep `FakeTransport` (used by routes tests).
- **Test seam:** `AuthService.refresh` / `start_login` + `complete` with the HTTP transport
  faked; the store read back with `load_store()`.
- **Deliverable:** exact refresh/login persistence tests.
- **Verify:** OAuth row passes; au1–au5 and au7 each fail a test.
- **Outcome:** Three tests (one parametrised) in `tests/test_orchestrator_auth_oauth.py`
  with `RecordingTransport` and a `fixed_clock` fixture; 10 passed, ruff clean. au1–au5 and
  au7 each re-applied and failed (see the Outcome table).

### [x] M3 — Callback page, refresh sweep and store gaps

- **Approach:** dt82 and dt81 in `tests/test_orchestrator_routes.py` (D6). cr4 in
  `tests/test_credential_refresh.py` with `expires_at="not-a-date"`. cs4/cs6 in
  `tests/test_credential_store.py` (D5).
- **Test seam:** the callback route via ASGI; `refresh_expiring_credentials`; store functions.
- **Deliverable:** tests for dt81, dt82, cr4, cs4, cs6.
- **Verify:** OAuth row and routes file pass; each mutation fails a test.
- **Outcome:** Two callback tests in `tests/test_orchestrator_routes.py`, one sweep test in
  `tests/test_credential_refresh.py`, two store tests in `tests/test_credential_store.py`;
  57 passed across the three files, ruff clean. dt81, dt82, cr4, cs4, cs6 each re-applied and
  failed.

### [x] M4 — Remove the unused refresh engine

- **Approach:** D3. Re-run `rg` for every removed name across the repo afterwards.
- **Test seam:** imports (`archie_shared.credentials` still imports); suite.
- **Deliverable:** `refresh.py` and its tests gone.
- **Verify:** `rg 'refresh_credential|is_expired\(|InteractiveReauthRequired|extract_nested|credentials\.refresh|oauth_refresh'` finds nothing outside plans; OAuth row passes.
- **Outcome:** `refresh.py` and `tests/test_refresh.py` deleted, re-exports and the
  `extract_nested` tests removed, CONTRIBUTING's OAuth row updated. `rg -w` for every removed
  name finds nothing outside `plans/`; OAuth row + `tests/test_host_file_guard.py`: 127 passed;
  ruff clean.

## Deviations

- M4: `oauth.refresh_token` is kept. It loses its only caller, but `oauth.py` holds three
  other primitives that are already unused (`discover_endpoints`, `register_client`,
  `exchange_code`); removing one of four is an arbitrary line. All four go to Follow-ups.
  Scope shrinks; no behaviour change.

## Risks

- PR #64 rewrites the same credential files; a rebase conflict is expected.

## Review

- Plan review: no subagent tool in this session, so a self-review against `PLAN-REVIEW.md` (1 pass). Fixed: the cr4 and cs4/cs6 requirements had no AC (added). Codebase claims rechecked: every named file exists; `scripts/dev` commands exist; `FakeTransport` is imported by `tests/test_orchestrator_routes.py`, so it stays unchanged. An independent review follows after delivery.
- Code review: no subagent tool in this session, so a self-review against `CODE-REVIEW.md`
  in both roles (`general`, and `risk` because the diff covers OAuth/XSS tests and removes
  public names from `archie_shared.credentials`), 1 round. No findings needed a fix. Checked:
  `except BaseException` re-raises after a best-effort stop, matching `run_start`'s own
  `except BaseException`; `run_start`'s docstring ("a container that fails to become ready
  is stopped") is now true; `rg -w` finds no consumer of any removed name; `fixed_clock`
  does not affect `_expired`, so no test asserts a clock-dependent `state`. The lifecycle
  Kiro tests (`_fail_ready` callers) changed only to assert the stopped name. An
  independent review follows after delivery.
- Merge risk: Low: the one behaviour change stops a container whose start already failed and
  was reported as failed; the deletion removes code with no callers, and the full suite
  passes.

## Outcome

Delivered: lc1 fixed (`_run` stops the container on any readiness failure, both backends),
tests for au1–au5, au7, dt81, dt82, cr4, cs4, cs6, and the unused `credentials/refresh.py`
removed. Full suite: 6317 passed (213 s); ruff check and format clean on every touched
file.

Mutations, each applied by hand on the committed code, run, then restored with
`git checkout -- <file>` (tree clean after each):

| ID | Mutation | Killing test | Result |
|----|----------|--------------|--------|
| lc1 | `except BaseException` → `except RuntimeError` | `test_orchestrator_lifecycle.py::test_start_session_native_readiness_failure_stops_the_container` (+6) | re-applied and failed |
| lc1b | drop `_cleanup_failed_start(cname)` | same, plus `test_start_session_container_crash_propagates` (8 failed) | re-applied and failed |
| au1 | drop the refresh `expires_at` update | `test_orchestrator_auth_oauth.py::test_refresh_stores_rotated_tokens_and_new_expiry_and_keeps_client_fields` | re-applied and failed |
| au2 | store only the new fields on refresh | same | re-applied and failed |
| au3 | don't send `client_secret` on refresh | same | re-applied and failed |
| au4 | ignore the config `client_id` override | same | re-applied and failed |
| au5 | drop the non-dict response check | `test_refresh_rejects_a_non_object_token_response_and_keeps_the_credential` (both params) | re-applied and failed |
| au7 | `complete()` drops existing fields | `test_login_completion_keeps_stored_fields_and_sends_the_flow_secret` | re-applied and failed |
| dt82 | `if flow.redirect_uri != expected_uri:` → `if False:` | `test_orchestrator_routes.py::test_root_callback_on_another_origin_fails_without_a_token_request` | re-applied and failed |
| dt81 | `html.escape(str(exc))` → `str(exc)` | `test_orchestrator_routes.py::test_root_callback_escapes_the_provider_error` | re-applied and failed |
| cr4 | invalid expiry → `return None` (skip) | `test_credential_refresh.py::test_refresh_sweep_refreshes_a_credential_with_an_invalid_expiry` | re-applied and failed |
| cs4 | replace merges (`setdefault(...).update`) | `test_credential_store.py::test_replace_credential_drops_fields_missing_from_the_new_entry` | re-applied and failed |
| cs6 | drop the temp-file `os.unlink` | `test_credential_store.py::test_save_store_removes_its_temp_file_when_the_rename_fails` | re-applied and failed |

Dropped: rf3, rf4, rf5 (`refresh.py:112,117-118,123`): the code is deleted (D3), so there is
nothing to mutate.

Not verified: a real Docker start that times out (the tests patch the Docker boundary).

PR: https://github.com/simon-downes/archie-nexus/pull/71
CI: pending

## Follow-ups

- `shared/src/archie_shared/credentials/oauth.py`: `discover_endpoints`, `register_client`,
  `exchange_code` and `refresh_token` have no production callers (the orchestrator's
  `AuthService` does these itself). Delete them with their tests, if any.
