# 128 — Retire legacy web shell

Status: planning
Branch: build-it/128-retire-legacy-web (base: main @ cca6968)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/128-retire-legacy-web

## Objective

Remove the obsolete web shell and stylesheet assets after the orchestrator pages have moved to the shared design-system shell. The running, logs, insights, brain, credentials, settings and login pages must continue to render through the current `ui` templates and the page-specific styles that still have live consumers.

## Context

GitHub issue #88 is the final sub-issue of parent issue #81, “Redesign the web UI on a shared design system.” The issue asks to delete `templates/base.html` and `static/style.css`, remove replaced rules/assets from the old viewer and page stylesheets, update tests that assert the old `--color-*` tokens, and update the architecture documentation. Current code inspection shows that no page extends `templates/base.html` or `templates/viewer/base.html`; no template links `static/style.css` or `static/viewer/viewer.css`. The current insights and brain templates still link their page-specific stylesheets, whose layout rules are not provided by the shared components and must remain. The remaining `static/viewer/` files are live assets: `live.js` and `overlay.js` are used by session-log detail pages, and `pygments.css` is used by log and Brain rendering.

## Baseline

- Check commands: `scripts/dev test`; `scripts/dev ruff check .`; `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none in the build worktree
- Failing before this work: none — 7,172 tests passed; Ruff check and format check passed
- Not included: the user's uncommitted `mock-shots/`, `plans/060-spec-container-aws-profiles.md`, and `plans/070-build-nexus-plugins.md` remain outside this worktree

## Decisions

| # | Decision | Chosen | Rejected | Why | Source |
|---|---|---|---|---|---|
| D1 | Which unused shell and stylesheet files are retired? | Delete `templates/base.html`, `templates/viewer/base.html`, `static/style.css`, and `static/viewer/viewer.css` | Keep the unused viewer shell/assets for compatibility | Repository search found no live template consumer; retaining them contradicts the parent issue's one-shell outcome and leaves publicly served dead assets | self |
| D2 | What happens to page stylesheets after the shared-shell migration? | Keep `insights.css`, `brain.css`, `logs.css`, `settings.css` and `auth.css` and their current selectors as-is; prune no selector-level rules in this cleanup | Delete or merge page CSS into `ui.css` | The linked files contain page-specific layout or behavior styling; the migrations already put shared components in `ui.css`, and this issue does not require a second CSS redesign | self |
| D3 | How should tests represent retired assets? | Replace token-content tests with 404 checks for the retired URLs; repoint public-static middleware checks to `/static/ui/ui.css` | Keep expecting the old files to return 200 | A deleted asset must not remain part of the public contract, while `ui.css` is the current shared asset | self |
| D4 | Which documentation records the removal? | Update the `/static/*` asset inventory in `docs/architecture.md` and the stale migration statement in `docs/web-ui.md` | Update only architecture.md | Both documents describe the old templates; leaving the web UI guide unchanged would document a shell that no longer exists | self |

## Requirements

- MUST remove the unused legacy shell templates and stylesheets from the orchestrator package.
  - AC: `templates/base.html`, `templates/viewer/base.html`, `static/style.css`, and `static/viewer/viewer.css` do not exist; no runtime source or documentation reference points to them.
- MUST make retired static URLs unavailable while keeping the shared static asset public.
  - AC: requests to `/static/style.css` and `/static/viewer/viewer.css` return 404 without authentication, while `/static/ui/ui.css` returns 200.
- MUST preserve the page-specific CSS still used by Insights and Brain.
  - AC: Insights and Brain page tests still find their own stylesheets and the focused web test suite passes.
- MUST replace the old `--color-*` token contract in `tests/test_web_console.py` with assertions for the retired assets and current shell.
  - AC: the console tests no longer request or assert `--color-*` tokens from `/static/style.css`, and running-page tests continue to assert `/static/ui/ui.css` with no legacy stylesheet link.
- MUST document the current static asset layout and the removal of the old shells.
  - AC: the `/static/*` row in `docs/architecture.md` and the shell description in `docs/web-ui.md` name the current shared/vendor/page-specific assets and contain no claim that pages still use the retired shells.

Out of scope: changing page behavior, migrating remaining page-specific layout rules into `ui.css`, changing the authentication/public-path policy, changing generated Pygments CSS, or changing historical plans.

## Design

### Overview

The change is a cleanup slice: remove dead templates/assets, update the tests at the ASGI static-file and page-render boundaries, and align the two web UI documents. No runtime Python code or public route is changed.

### Code structure

- Remove the dead files under `orchestrator/src/archie_orchestrator/templates/` and `static/`.
- Keep `templates/ui/base.html` as the sole full shell and keep `static/ui/ui.css` as its shared stylesheet.
- Keep `static/insights/insights.css` and `static/brain/brain.css` because `templates/insights/base.html` and `templates/brain/page.html` link them for page-specific layout. Keep `static/logs/logs.css`, `static/settings/settings.css`, `static/auth/auth.css`, and the live JavaScript/Pygments files under `static/viewer/` for the same reason.
- Update web asset assertions in `tests/test_web_console.py`, `tests/test_access.py`, `tests/test_login_web.py`, `tests/test_logout.py`, `tests/test_web_auth_status.py`, and any stale shell comments or references found by the source search.

### Data flow

A browser request for a retired URL reaches the existing static mount and receives its normal missing-file 404. Current pages continue to render `ui/base.html`, which loads vendored Nimble CSS and `ui/ui.css`, then any page stylesheet requested by the page template.

## Milestones

### [ ] M1 — Remove dead web assets and align coverage/docs

- **Approach:** Delete the unused legacy shells and assets identified in D1. Update tests to assert missing retired URLs and the current public shared stylesheet, while preserving Insights and Brain page stylesheet assertions. Update the `/static/*` asset inventory in `docs/architecture.md` and the shell statement in `docs/web-ui.md`. Follow the current shell and page-asset patterns in `templates/ui/base.html`, `templates/insights/base.html`, `templates/brain/page.html`, and the focused web tests.
- **Test seam:** ASGI HTTP requests for static files and rendered page HTML through the existing `AsyncClient`/test fixtures.
- **Edge cases:** unauthenticated access to a retired URL → 404, not an auth redirect; Insights/Brain pages → continue linking their retained page CSS; running/login/public static pages → use current `ui` assets and contain no legacy shell link.
- **Deliverable:** The repository contains only live web shells/assets, tests cover the retirement and retained assets, and documentation matches the resulting layout.
- **Verify:** `scripts/dev test tests/test_web_console.py tests/test_access.py tests/test_login_web.py tests/test_logout.py tests/test_web_auth_status.py tests/test_web_login_pages.py tests/test_web_design.py tests/test_web_insights.py tests/test_web_brain.py tests/test_web_logs_design.py tests/test_web_session_list.py tests/test_web_session_detail.py tests/test_web_session_live.py tests/test_web_settings.py` passes; `scripts/dev test` passes; `scripts/dev ruff check .` passes; `scripts/dev ruff format --check .` passes; `rg -n --glob '!plans/**' '(templates/base\.html|templates/viewer/base\.html|static/style\.css|static/viewer/viewer\.css|--color-)' orchestrator/src docs` returns no matches.
- **Outcome:** pending

## Deviations

- none

## Risks

- The static mount's missing-file behavior is relied on for the retired-URL 404 assertion; this is already established by `/static/*` being public in `orchestrator/src/archie_orchestrator/access.py` and missing files using the normal response path in `orchestrator/src/archie_orchestrator/app.py`. No route or middleware change is planned.

## Review

- Plan review: first pass found one verification contradiction and scope clarifications; fixed in this plan before implementation; second pass pending
- Code review: pending
- Merge risk: pending

## Outcome

Pending implementation and verification.

PR: pending

## Follow-ups

- none
