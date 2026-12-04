# 113 — GitHub Actions CI for pull requests

Status: planning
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
| D3 | Job layout | Three parallel jobs: `lint`, `shellcheck`, `test` | One sequential job; sharding tests across a matrix | Lint feedback arrives in seconds instead of after the 4-minute suite; sharding would need pytest-split or xdist, which #62 rejected | self |
| D4 | Runner | `ubuntu-24.04`, x86_64 | `ubuntu-latest`; `ubuntu-24.04-arm` | A fixed image doesn't change under us; x86_64 has the locked `tree-sitter-vb-dotnet` wheel, while ARM64 would compile it from source | self |
| D5 | How CI invokes the tools | The documented `scripts/dev` commands, with `scripts/dev sync --locked` first | Raw `uv`/`uvx` commands | One entry point for agents, humans and CI; `--locked` fails on a stale `uv.lock` | self |
| D6 | Python and uv install | `astral-sh/setup-uv` with its cache keyed on `uv.lock`; uv installs Python 3.13 from `.python-version` | `actions/setup-python` + pip | The project is uv-native; one action provides both tools and the cache | self |
| D7 | Which files ShellCheck checks | Every tracked file whose first line is a `sh`/`bash`/`dash` shebang, found at run time; fail if none are found | A fixed list in the workflow | A fixed list silently misses new scripts | self |
| D8 | The baseline format failure | Wrap the palette block in `output.py` in `# fmt: off` / `# fmt: on` | Reformat it; exclude the file in `pyproject.toml` | The aligned comments are deliberate in a starter asset that gets copied into projects; the markers travel with the copy, an exclude wouldn't | self |
| D9 | Local guidance | Keep "run the full suite once before a PR" and add that CI runs the same checks | Drop the local full run | Changing agents' local workflow wasn't asked for; it can be revisited once CI has a track record | self |
| D10 | Dependabot scope | `github-actions` only, weekly, all updates grouped into one PR | Also `uv` | Python dependency bumps are a separate decision with more churn; the user chose Actions only | user Q1 |

## Requirements

- MUST run on every pull request targeting `main`, on open, push and reopen.
  - AC: the PR for this build shows the three checks running.
- MUST fail when `ruff check .` or `ruff format --check .` fails.
  - AC: the `lint` job runs both commands, and both pass on this branch.
- MUST fail when any tracked shell script has a ShellCheck finding, and when no shell
  scripts are found.
  - AC: running the job's script locally checks exactly the four scripts and passes;
    with a deliberate SC2086 added to a copy it fails (checked locally, not committed).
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
- MUST make `ruff format --check .` pass on `main`'s tree.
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
    shebang on line 1, fails if there are none, and runs `shellcheck` on them.
  - `test`: checkout, `apt-get install ripgrep`, setup-uv (cache on), `scripts/dev sync
    --locked`, `scripts/dev test`.
- `.github/dependabot.yml` (new).
- `persona/skills/python/assets/output.py`: `# fmt: off` / `# fmt: on` around the palette.
- `CONTRIBUTING.md`: the Checks section says CI runs these on every PR, uses `ruff format
  --check`, and notes the `rg` dependency.

### Config / infra

- No secrets. The `pull_request` trigger gives fork PRs a read-only token and no secrets,
  which is what these jobs need.

## Milestones

### [ ] M1 — Lint and test jobs run on pull requests

- **Approach:** add `ci.yml` with the `lint` and `test` jobs, the triggers, permissions,
  concurrency and timeouts from Design. Apply D8 to `output.py`. Validate with
  `actionlint` (installed with `go install github.com/rhysd/actionlint/cmd/actionlint@latest`
  into `/tmp`, not the repo).
- **Test seam:** the workflow file (actionlint) and the commands it runs, run locally.
- **Deliverable:** a valid workflow whose two jobs' commands pass locally.
- **Verify:** `actionlint .github/workflows/ci.yml` prints nothing;
  `scripts/dev ruff format --check .` reports all files formatted;
  `scripts/dev test tests/test_skills.py tests/test_plugin_layout.py tests/test_build_it_worktree.py`
  passes.
- **Outcome:**

### [ ] M2 — ShellCheck job, Dependabot and docs

- **Approach:** add the `shellcheck` job (D7) and `.github/dependabot.yml` (D10); update
  `CONTRIBUTING.md`'s Checks section.
- **Test seam:** the shellcheck step's script, run locally; actionlint for the workflow
  (it also runs ShellCheck on `run:` blocks).
- **Edge cases:** no shell scripts found → the step fails with a message; a file whose
  shebang is `zsh` or `python` → not checked.
- **Deliverable:** three parallel jobs and a Dependabot config.
- **Verify:** `actionlint` prints nothing; the step's script run locally lists the four
  scripts and exits 0; with a copy carrying an unquoted `$var` it exits non-zero;
  `yq . .github/dependabot.yml` parses.
- **Outcome:**

## Deviations

## Risks

- The runner image may lack a tool some test expects without a skip guard, or a test may
  depend on the session container in a way discovery missed. The PR's first CI run is
  the real check; a failure there gets fixed in this build (a deviation if it changes a
  test).
- Timing-sensitive Kiro and TUI tests could behave differently on a 4-vCPU runner than
  in the container.

## Review

- Plan review:
- Code review:
- Merge risk:

## Outcome

PR: pending
CI: pending

## Follow-ups

- Mark the three checks as required in a branch protection rule for `main` (repo
  settings).
