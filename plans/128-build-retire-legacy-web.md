# 128 — Retire legacy web shell

Status: planning
Branch: build-it/128-retire-legacy-web (base: main @ cca6968)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/128-retire-legacy-web

## Objective

Remove the obsolete web shell and stylesheet assets after the orchestrator pages have moved to the shared design-system shell. The running, logs, insights, brain, credentials, settings and login pages must continue to render through the current `ui` templates and the page-specific styles that still have live consumers.

## Context

GitHub issue #88 is the final sub-issue of parent issue #81, “Redesign the web UI on a shared design system.” The issue asks to delete `templates/base.html` and `static/style.css`, remove replaced rules/assets from the old viewer and page stylesheets, update tests that assert the old `--color-*` tokens, and update the architecture documentation. Current code inspection shows that no page extends `templates/base.html` or `templates/viewer/base.html`; no template links `static/style.css` or `static/viewer/viewer.css`. The current insights and brain templates still link their page-specific stylesheets, whose layout rules are not provided by the shared components and must remain.

## Baseline

- Check commands: `scripts/dev test`; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none in the build worktree
- Failing before this work: none — 7,172 tests passed; Ruff check and format check passed
- Not included: the user's uncommitted `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, and `plans/070-build-nexus-plugins.md` remain outside this worktree
