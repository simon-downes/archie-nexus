# 116 — Web UI foundations

Status: planning
Branch: build-it/116-web-ui-foundations (base: main @ cf6a2c2)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/116-web-ui-foundations

## Objective

The orchestrator's web pages have two shells, two token systems, heavy monospace, mixed
casing and misaligned controls (GitHub #81). This build lays the foundations every page
will move onto (GitHub #82): design tokens, our CSS layered over the full nimble.css, one
base template, the component macros, a living style guide at `/design`, and written
conventions. No existing page changes.

## Context

The user wants to "design with purpose and nail the foundations before rolling out
updates to the pages", keep nimble.css (the full build, not `nimble-core`) and no
framework. Later sub-issues move each area onto the system: plugin configuration
replacing Credentials (#83), session logs with TUI-style tool rows (#84), Insights (#85),
Brain (#86), Running and login (#87), then retiring `base.html` and `style.css` (#88).

Findings from running the pages against real data (December 2026):

- `templates/base.html` + `static/style.css` (Running, Credentials) have no dark mode and
  a different header; `templates/viewer/base.html` + nimble + `static/viewer/viewer.css`
  serve Logs, Insights and Brain; `templates/login/base.html` serves the login pages.
- The Insights filter select draws its chevron under the value and moves it when opened.
  Cause, reproduced with nimble alone: nimble's `label > select { display: block }`
  combined with its `appearance: base-select`. Bare selects and `<label for>` selects are
  fine. `display: flex` on the select fixes it (checked in the browser).
- In dark mode nimble's select chevron is near-black on the dark surface.
- Pages serve under `VIEWER_CSP` (`web.py`): `style-src 'self'` and `script-src 'self'`,
  so no inline styles or scripts.
- nimble 0.24.1 ships its rules in `nimble.reset`, `nimble.base` and `nimble.utilities`
  layers, exposes `--nc-*` custom properties, and provides `.secondary`, `.outline`,
  `.nc-button`, `.nc-join`, `role="switch"` checkboxes, `<dialog>` styling and
  `.visually-hidden`.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (6,785 passed; ruff clean)
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)
