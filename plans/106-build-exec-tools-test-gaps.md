# 106 — Test gaps: exec runner, file and web tools, and plugin policy

Status: planning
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
