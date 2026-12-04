# 113 — GitHub Actions CI for pull requests

Status: done
Branch: build-it/113-pr-ci-workflow (base: main @ 466f597)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/113-pr-ci-workflow

## Objective

The repo has no CI. The full suite, Ruff and the format check run only when an agent
remembers to run them before a PR. When done, every pull request to `main` runs Ruff
(lint and format check), ShellCheck and the full test suite on GitHub Actions, as
parallel jobs. Dependabot keeps the pinned actions current.

## Context

The user asked for "a straightforward github actions workflow on PR creation" that runs
formatting and linting checks as well as the tests. They asked whether the checks can and
should run in parallel, and what else to add, bearing in mind the GitHub free plan. This
replaces closed issue #62 (pytest-xdist): the gain from xdist was about 2 minutes per
local full run, while CI makes the full suite a merge gate that doesn't depend on memory.

Facts found during discovery (466f597):

- The repo is public, so standard GitHub-hosted runners have no minute cap on the free
  plan. Branch protection with required checks is also available for public repos.
- A `uv` workspace (`cli`, `agent`, `shared`, `orchestrator`), Python `==3.13.*`
  (`.python-version` says 3.13), 98 locked packages. `uv lock --check` passes.
- `scripts/dev` wraps `uv`. Its ARM64 wheel workaround applies only on Linux aarch64 with
  `/opt/archie/wheels` present; on an x86_64 runner it calls plain `uv sync` / `uv run`.
  `uv.lock` has a manylinux x86_64 wheel for `tree-sitter-vb-dotnet` 0.3.0, so nothing
  compiles on x86_64.
- Checks named in `CONTRIBUTING.md`: `scripts/dev test`, `scripts/dev ruff check .`,
  `scripts/dev ruff format .`.
- Test tool needs: `tests/test_brain.py:225` asserts `rg` is on PATH (not on the Ubuntu
  runner image by default). `test_gh_wrapper.py` and the aws plugin tests skip unless
  `bash`, `git`, `curl`, `jq` (and `date`) exist; the runner image has them. `cf` and
  `aws` tests skip without those CLIs. `test_oom_tools.py` needs Linux `/proc`. Git
  commits in tests set `GIT_AUTHOR_*`/`GIT_COMMITTER_*` themselves.
- Shell scripts tracked in git (first-line `sh`/`bash` shebang): `container/bin/gh`,
  `entrypoint.sh`, `plugins/aws/bin/credential-process`, `scripts/dev`. ShellCheck is
  clean on all four today.
- Latest action releases: `actions/checkout` v7.0.1
  (`3d3c42e5aac5ba805825da76410c181273ba90b1`), `astral-sh/setup-uv` v10.4.2
  (`36300bab3f61b84e19f32b6bd26b7897f3c7e951`).

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`,
  `scripts/dev ruff format --check .`, `shellcheck <the four scripts>`
- Setup: `scripts/dev sync`
- Setup leftovers: none (`.venv` is gitignored)
- Failing before this work: `ruff format --check .` reports
  `persona/skills/python/assets/output.py` (its palette comments are hand-aligned).
  Everything else passes: 6494 tests in 245 s, `ruff check .` clean, ShellCheck clean.
- Not included: the user's untracked `plans/060-spec-container-aws-profiles.md` and
  `plans/070-build-nexus-plugins.md` (unrelated).

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Extras beyond Ruff and pytest | ShellCheck job, Dependabot for GitHub Actions, and hygiene (cancel superseded runs, read-only token, job timeouts, SHA-pinned actions) | PRs-only without Dependabot; minimal lint + test | The four shell scripts are already clean, so ShellCheck is free to add; SHA pins go stale without Dependabot | user Q1 |
| D2 | Triggers | `pull_request` to `main` only (opened, synchronize, reopened) | also `push` to `main` | Rapid back-to-back merges are rare; a push run per merge would mostly be wasted | user Q1 |
| D3 | Job layout | Three parallel jobs: `lint`, `shellcheck`, `test` | One sequential job; sharding tests across a matrix | Lint and ShellCheck results arrive in about a minute (the lint job still syncs the workspace) instead of after the 4-minute suite; sharding would need pytest-split or xdist, which #62 rejected | self |
| D4 | Runner | `ubuntu-24.04`, x86_64 | `ubuntu-latest`; `ubuntu-24.04-arm` | A fixed image doesn't change under us; x86_64 has the locked `tree-sitter-vb-dotnet` wheel, while ARM64 would compile it from source | self |
| D5 | How CI invokes the tools | `scripts/dev` commands, with `scripts/dev sync --locked` first. CI variants of the documented ones: `ruff check --output-format=github .` (inline annotations) and `ruff format --check .` (report, don't rewrite) | Raw `uv`/`uvx` commands | One entry point for agents, humans and CI; `--locked` fails on a stale `uv.lock` | self |
| D6 | Python and uv install | `astral-sh/setup-uv` with its cache keyed on `uv.lock`; uv installs Python 3.13 from `.python-version`. Accept that each PR's first run is cold: Actions caches are scoped per ref, and with no run on `main` (D2) nothing seeds a cache other PRs can read. Later pushes to the same PR hit the cache | `actions/setup-python` + pip; a `push: main` or scheduled run to warm the cache | uv installs 98 locked packages in well under a minute cold, which is small next to the 4-minute suite; a warming run is what D2 declined | self |
| D7 | Which files ShellCheck checks | Every tracked file whose first line is a shebang naming `sh`, `bash` or `dash`, directly (`#!/bin/sh`) or through `env` (`#!/usr/bin/env bash`); found at run time; fail if none are found | A fixed list in the workflow | A fixed list silently misses new scripts | self |
| D12 | uv version in CI | Pin `UV_VERSION` (0.13.13, the latest release) in the workflow env, passed to setup-uv's `version` | setup-uv's default (latest uv on every run); `required-version` in `pyproject.toml` | Without a pin, a uv release could change `sync --locked` results under an unchanged PR, and Dependabot only bumps the action SHA. A `required-version` would also constrain every local uv (the container has 0.13.7) | self (code review) |
| D11 | ShellCheck version | The runner image's preinstalled ShellCheck (0.9.0 on ubuntu-24.04) | Download a pinned 0.10.0 release | No install step or extra pin; the scripts are clean on 0.10.0, and 0.9.0 has a subset of its checks. A version mismatch can only make CI more lenient than the container, not stricter | self |
| D8 | The baseline format failure | Wrap the palette block in `output.py` in `# fmt: off` / `# fmt: on` | Reformat it; exclude the file in `pyproject.toml` | The aligned comments are deliberate in a starter asset that gets copied into projects; the markers travel with the copy, an exclude wouldn't | self |
| D9 | Local guidance | Keep the local commands as they are (`ruff format .` still rewrites locally; "run the full suite once before a PR" stays) and add a paragraph saying what CI runs; add `ruff format --check .` to the Review checklist line | Switch local guidance to `--check`; drop the local full run | Changing agents' local workflow wasn't asked for; the checklist must name every check CI enforces | self |
| D10 | Dependabot scope | `github-actions` only, weekly, all updates grouped into one PR | Also `uv` | Python dependency bumps are a separate decision with more churn; the user chose Actions only | user Q1 |

## Requirements

- MUST run on every pull request targeting `main`, on open, push and reopen.
  - AC: the PR for this build shows the three checks running.
- MUST fail when `ruff check .` or `ruff format --check .` fails.
  - AC: the `lint` job runs both commands, and both pass on this branch.
- MUST fail when any tracked shell script has a ShellCheck finding, and when no shell
  scripts are found.
  - AC: the job's script, run locally in the worktree, checks the four current scripts
    and passes; run in a throwaway git repo under `/tmp` holding a committed script with
    an unquoted `$var`, it fails; run in an empty throwaway repo, it fails.
- MUST run the full test suite and fail on any test failure, with a stale `uv.lock`
  also failing.
  - AC: the `test` job runs `scripts/dev sync --locked` then `scripts/dev test`, and passes
    on this PR.
- MUST run lint, ShellCheck and tests as separate jobs with no dependency between them.
  - AC: the workflow has no `needs:`; the PR shows three checks.
- MUST cancel an in-progress run for the same PR when a new commit is pushed.
  - AC: a `concurrency` group keyed on the PR number with `cancel-in-progress: true`.
- MUST give the workflow token read-only contents permission, pin every action by full
  commit SHA, and cap each job's run time (lint 10 min, shellcheck 5 min, test 20 min).
  - AC: `actionlint` passes; every `uses:` has a 40-character SHA.
- MUST configure Dependabot to open a weekly, grouped PR for GitHub Actions updates.
  - AC: `.github/dependabot.yml` parses; GitHub shows no config error on the PR.
- MUST make `ruff format --check .` pass on this branch, so it passes on `main` after merge.
  - AC: `scripts/dev ruff format --check .` reports all files formatted.
- MUST document the CI checks in `CONTRIBUTING.md`.
  - AC: the Checks section names the workflow and its three jobs.

Out of scope: runs on push to `main`, branch protection settings (a repo setting the user
changes), Dependabot for Python dependencies, test sharding or xdist, coverage, and the
ARM64 runner.

## Design

### Overview

One workflow, `.github/workflows/ci.yml`, with three independent jobs that call the same
`scripts/dev` commands an agent runs locally, plus `.github/dependabot.yml`.

### Code structure

- `.github/workflows/ci.yml` (new): `on: pull_request: branches: [main]`;
  `permissions: contents: read`; `concurrency: ci-${{ github.event.pull_request.number }}`
  with `cancel-in-progress: true`. Jobs, each on `ubuntu-24.04`:
  - `lint`: checkout (`persist-credentials: false`), setup-uv (cache on), `scripts/dev
    sync --locked`, `scripts/dev ruff check --output-format=github .`, `scripts/dev ruff
    format --check .`.
  - `shellcheck`: checkout, then a bash step that collects tracked files with a shell
    shebang on line 1 (D7), fails if there are none, prints `shellcheck --version`, and
    runs the preinstalled `shellcheck` on them (D11).
  - `test`: checkout, `apt-get install ripgrep`, setup-uv (cache on), `scripts/dev sync
    --locked`, `scripts/dev test`.
- `.github/dependabot.yml` (new).
- `persona/skills/python/assets/output.py`: `# fmt: off` / `# fmt: on` around the palette.
- `CONTRIBUTING.md`: a paragraph after the Checks block names `.github/workflows/ci.yml`,
  its three jobs and the CI command variants (D5), and notes that the suite needs `rg`
  on PATH. The local commands in the block stay as they are (D9). The Review checklist's
  last line adds `scripts/dev ruff format --check .`.

### Config / infra

- No secrets. The `pull_request` trigger gives fork PRs a read-only token and no secrets,
  which is what these jobs need.

## Milestones

### [x] M1 — Lint and test jobs run on pull requests

- **Approach:** add `ci.yml` with the `lint` and `test` jobs, the triggers, permissions,
  concurrency and timeouts from Design. Apply D8 to `output.py`. Validate with
  `actionlint` (installed with `go install github.com/rhysd/actionlint/cmd/actionlint@latest`
  into `/tmp`, not the repo).
- **Test seam:** the workflow file (actionlint) and the commands it runs, run locally.
- **Deliverable:** a valid workflow whose two jobs' commands pass locally.
- **Verify:** `actionlint .github/workflows/ci.yml` prints nothing;
  `scripts/dev sync --locked` exits 0; `scripts/dev ruff check --output-format=github .`
  and `scripts/dev ruff format --check .` pass; the full `scripts/dev test` passes (the
  `test` job's command). The run on GitHub happens when the PR opens (stage 4); see Risks.
- **Outcome:** `.github/workflows/ci.yml` has the `lint` (Ruff) and `test` (Tests) jobs,
  and `output.py`'s palette is wrapped in `# fmt: off`/`# fmt: on`. actionlint 1.7.12
  printed nothing; `scripts/dev sync --locked` exit 0; `ruff check --output-format=github .`
  exit 0; `ruff format --check .`: 436 files already formatted; `scripts/dev test`:
  6494 passed in 245 s. That covers the persona-skill row too.

### [x] M2 — ShellCheck job, Dependabot and docs

- **Approach:** add the `shellcheck` job (D7) and `.github/dependabot.yml` (D10); update
  `CONTRIBUTING.md`'s Checks section.
- **Test seam:** the shellcheck step's script, run locally; actionlint for the workflow
  (it also runs ShellCheck on `run:` blocks).
- **Edge cases:** no shell scripts found → the step fails with a message; a file whose
  shebang is `zsh` or `python` → not checked.
- **Deliverable:** three parallel jobs and a Dependabot config.
- **Verify:** `actionlint` prints nothing; the step's script, extracted to `/tmp`, run in
  the worktree lists the four scripts and exits 0; run in a `/tmp` git repo with a
  committed bad script (unquoted `$var`) and in an empty `/tmp` repo, it exits non-zero;
  `yq . .github/dependabot.yml` parses.
- **Outcome:** the `shellcheck` job, `.github/dependabot.yml` and the CONTRIBUTING
  paragraph plus checklist line are in. actionlint printed nothing (it also lints the
  `run:` blocks). The step's `run:` text, extracted with `yq`, exited 0 in the worktree
  and listed exactly `container/bin/gh`, `entrypoint.sh`,
  `plugins/aws/bin/credential-process` and `scripts/dev`. In a `/tmp` repo holding a bash
  script with `echo $x`, a zsh script and a python script, it checked only the bash one
  and exited 1 with SC2086. In an empty repo it printed
  `::error::no tracked shell scripts found` and exited 1. The Dependabot file parses.

## Deviations

- Review: D9 now also adds a local `shellcheck <each shell script you changed>` line to the
  Checks block and to the Review checklist, because CI enforces ShellCheck and the
  checklist must name every CI check. New D12 pins uv in CI. `cache-dependency-glob` was
  dropped (the action's default glob already covers `uv.lock` and `pyproject.toml`).
- CI round 1 (run 47446806825): Ruff and ShellCheck passed, and Tests failed 3 of 6,494
  tests, each a hidden dependency on the dev container. This changes two test files outside
  the plan's file list.
  - `tests/test_prompt.py`: two tests asserted `"Docker"`, which the environment
    section prints only when `/.dockerenv` exists. They now assert the section's
    unconditional `## Environment` heading.
  - `tests/test_session_location.py::test_huge_commands_are_parsed_within_a_bound`: its
    0.1 s wall-clock bound failed at 0.18 s on the runner. It is now 0.5 s. In the
    container, bounded parsing takes at most 0.07 s, and with the `MAX_COMMAND_CHARS` cut
    removed the 400 KB case takes 1.4 s, so the bound still catches that regression.
  - The test step now passes `-rs`, so skips that happen only on the runner show their
    reasons. Round 1 reported 54 skips, against none in the container.

## Risks

- The runner image may lack a tool some test expects without a skip guard, or a test may
  depend on the session container in a way discovery missed. The PR's first CI run is
  the real check; a failure there gets fixed in this build (a deviation if it changes a
  test).
- Timing-sensitive Kiro and TUI tests could behave differently on a 4-vCPU runner than
  in the container.
- The workflow itself can only be proven on GitHub. M1 is not a full tracer bullet: the
  first real run is the PR's. Because the workflow is the change, CI failures caused by
  the runner environment are fixed in up to three rounds (the skill's default is one),
  each with local checks before `pr.py push`.

## Review

- Plan review: one pass, 0 ❌, 4 ⚠️, 6 ℹ️. Fixed: the cold-cache interaction of D2 and D6 (accepted
  explicitly in D6), the ShellCheck version (new D11), the CONTRIBUTING wording (D9 and
  Code structure), M1 Verify (now `sync --locked`, both ruff variants and the full suite),
  D3 and D5 wording, the shebang rule, the requirement wording and the negative ShellCheck
  test (a `/tmp` repo). Rejected: opening the PR during M1. `pr.py open` belongs to
  stage 4, and the CI-fix allowance under Risks covers the late first run.
- Code review: one round, `general` and `risk` (run because the diff adds shell code and
  sets the token permissions that fork PRs run under). 0 ❌. Fixed: ⚠️ the checklist
  missed ShellCheck (deviation above, which also answers the ❓); ℹ️ the CONTRIBUTING
  "same checks" wording, the workflow header's parity claim, `sync --locked` being listed
  for one job only, the unpinned uv binary (both reviewers; D12), and the narrowed cache
  glob. Rejected: caching Python (`cache-python`). It saves a few seconds a run but adds a
  second cache that D6's cold first run would miss anyway. The risk reviewer found the
  token, `persist-credentials`, cache scoping, pins and the ShellCheck `run:` block clean.
- Merge risk: Low: the change adds CI and docs only, and cannot affect the product. The
  worst case is a failing or flaky check that blocks nothing until it's made required.

## Outcome

Delivered `.github/workflows/ci.yml` (Ruff, ShellCheck and Tests jobs, in parallel, on
PRs to `main`), `.github/dependabot.yml`, the `output.py` format markers, and the
CONTRIBUTING updates. Local evidence: actionlint clean; `sync --locked` exit 0; Ruff check
clean and 436 files formatted; full suite 6494 passed; the ShellCheck step passed in the
worktree and failed on a bad script and on an empty repo. Not verified locally: the run on
GitHub's runner (see CI below).

PR: https://github.com/simon-downes/archie-nexus/pull/73
CI: passed (run 47447746443: Ruff 18 s, ShellCheck 6 s, Tests 4 m 48 s; 6440 passed, 54 skipped, all cf-CLI skips in test_cloudflare_skill.py). Round 1 failed 3 environment-dependent tests; see Deviations.

## Follow-ups

- Mark the three checks as required in a branch protection rule for `main` (repo
  settings).
