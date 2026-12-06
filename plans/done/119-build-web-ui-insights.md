# 119 — Insights on the new shell

Status: done
Branch: build-it/119-web-ui-insights (base: main @ 0904d03)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/119-web-ui-insights

## Objective

Move the Insights pages (overview, sessions, session, models, tools, subagents and
skills, errors, not found) onto the design system shell from #82 (GitHub #85). The views
use the shell's sub-nav, the filter bar gets one control height with the chevron fixed,
stat tiles and tables use the shared components with sans tabular numerals, and the
charts take their colours from tokens in both colour schemes.

## Context

Part of the web UI redesign (#81). Foundations are merged (#90). #93 (Running and login)
and #94 (brain) are open and touch other templates; #94 adds `.prose` and
`--ui-weight-medium` to `ui.css`, #93 adds `.narrow`, `.facts` and a `head` block.

- `templates/insights/base.html` extends `viewer/base.html` and loads `insights.css`,
  `chart.umd.min.js` and `insights.js`; it includes `_nav.html` (views), `_filters.html`
  (the filter form), notices and a "No data yet." empty state. Each view extends it.
  `not_found.html` extends `viewer/base.html` directly.
- `insights_web._page` renders through `_viewer_response` (CSP) with `view`, `views`
  (`VIEWS`: key, path, label), `raw` (filters), `since_presets`, `notices`, `link(path,
  **extra)`, `user`, `data`, `options`.
- `_macros.html` formats numbers (`money`, `num`, `pct`, `ms`, `size`, `duration`,
  `when`), draws a chart figure (`<canvas data-chart>` plus a JSON `<script
  type="application/json">`), and links sessions.
- `insights.js` draws Chart.js charts with a fixed 7-colour `PALETTE`, the body's computed
  text colour and a fixed grid colour.
- The user's complaints (#81): the filter has four control heights and the select chevron
  moves when opened; mono in table columns; uppercase headers and tile labels. The
  screenshots also showed the brand reading "session logs" on Insights.
- `tests/test_web_insights.py` pins: `<option value="…" selected>`, `<tr
  data-session-id=…>`, `<th>Name</th>`, `<td class="title">`, `<p class="title">`,
  `<td class="num">4.0%</td>`, chart JSON escaping and `<script>` tags.

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (`tests/test_web_insights.py`, `tests/test_insights.py` and `tests/test_web_design.py`: 121 passed; main's CI ran the full suite green at 0904d03)
- Browser checks: `agent-browser` against `/tmp/preview-tools/restart.sh <worktree>` (outside the repo; login bypassed; copied sessions and `metrics.db` in `/tmp/preview-tools/home`), port 8765; dark mode via `agent-browser set media dark`. Evidence screenshots use a sample home, not real usage data.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Shell | `insights/base.html` and `not_found.html` extend `ui/base.html` with `active_nav = "insights"`. Order: page header (`ui.page_header("Insights", …)`, in a `page_head` block that the session and not-found pages override with their own heading, so the heading shows even when `data` is `None`), the sub-nav, the filter bar, notices, then the view. The sub-nav is `ui.subnav(items, current, label="Insights views")` with items `(label, link(path))` and `current = link(<path of the item whose key is view>)`; `not_found.html` renders it too (but no filter bar), so `insights_web._not_found` passes `link` and `raw` (a small Python change); titles keep today's text ("Sessions — Insights") and the shell appends " — Archie" | keep `viewer/base.html` | `viewer.css` is unlayered and styles through `body.viewer`, so it can't sit beside `ui.css` | self |
| D2 | Filter bar | `ui.filter_bar` with `ui.field` selects for "Since" (presets plus the custom value when it isn't one), "Workspace" and "Model" (each with "All" for `""`) and "Scope" (the existing labels: Main + subagents, Main agent, Subagents), and date fields "Or from" and "Until"; the hidden `sort` input stays; ids are the macro's `field-<name>` | today's label-wrapped controls | The shared bar gives one control height and the select fix (both measured on `/design`) | self |
| D3 | Stats and tables | tiles become `<dl class="stats">` of `ui.stat(label, value)` with the formatted values; tables keep their markup and gain `class="data-table insights"` inside `.table-wrap`, so `ui.css` styles them and the tests' cell pins hold; session IDs get `class="mono"` on the ID link in `m.session_links` (today the mono comes from `td.id` in `insights.css`); dates, numbers, errors and names are sans; `chrome` and `dim` (from `viewer.css`) go everywhere, `dim` becoming `muted`; empty-table rows become `<td colspan=… class="muted">` with today's text; error counts keep their highlight through a `td.err` rule in `insights.css` using `--ui-err` | rebuild every table through `ui.table` | The tables carry per-cell classes (`num`, `err`, `title`) and links; the class swap gets the shared look with far less churn | self |
| D4 | Statuses | turn and subagent status cells become `ui.badge` through a `status(value)` macro in `_macros.html` with a label and tone map: completed "Completed" ok, error "Error" err, interrupted "Interrupted" warn, anything else its own text, neutral; a subagent's error stays as the `<td>`'s `title` | coloured text (today) | Badges are the shared status display | self |
| D5 | Chart colours | six categorical tokens `--ui-chart-1` … `--ui-chart-6` (light-dark pairs) in `ui.css` `archie.tokens`; `insights.js` resolves each to an rgb value: a hidden probe element gets `style.color = "var(--ui-chart-N)"`, `getComputedStyle` gives the resolved colour (which may serialise as `oklch()`/`oklab()`), and painting that onto a 1×1 canvas and reading the pixel back gives `rgba(r, g, b, a)` with the alpha kept (`--ui-muted` is semi-transparent), which Chart.js parses; series past the sixth reuse the colours from the start; tick text comes from `--ui-muted` and grid lines from `--ui-border` the same way; colours are read once on load (a scheme change while the page is open keeps the old colours until reload); the errors chart uses err, warn and neutral tone tokens for request errors, turn errors and interruptions | the fixed `PALETTE` and grid colour | Chart.js can't parse `light-dark()` values; a probe resolves them in the current scheme; CSSOM writes are allowed under the CSP | self |
| D6 | Session page header | in the session page's `page_head` block: `ui.crumbs` (Insights, Sessions, the ID), then a `.page-header`-style row with the `h1` (the session ID in mono) and, beside it rather than inside it, a "Transcript" link button (`ui.button(…, "secondary outline", href=…)`); in the view block, the title as `<p class="title">`, then a `.cluster` of facts ("Workspace x", "Started … UTC", …) in sentence case | today's lowercase facts | Sentence case and shared components | self |
| D8 | Notices and empty state | notices as `ui.notice(text, "info")` (they are index status and ignored-filter messages); "No data yet." as `ui.empty("No data yet", "Figures appear once sessions record requests.")` | today's `p.notice`/`p.empty` | The shared components; without `viewer.css` the old classes render half-styled | self |
| D7 | Page CSS | `static/insights/insights.css` rewritten in `@layer archie.pages` with tokens only: chart figure, two-column grid, the sessions table's title truncation, error text wrapping, the session header | merge into `ui.css` | Page rules live in the page stylesheet | self |

## Requirements

- MUST render every Insights page on `ui/base.html` under `VIEWER_CSP`, with Insights marked current, a sub-nav marking the current view, `ui.css`, `insights.css`, Chart.js and `insights.js`, and no `viewer.css`.
  - AC: test over the seven view URLs and a missing session: `<a href="/insights" aria-current="page">Insights</a>`, `<nav class="subnav" aria-label="Insights views">` with exactly one `aria-current="page"` link and it is the view's, the assets, and no `viewer.css`.
- MUST render the filters as `ui.filter_bar` with the five fields and the hidden sort (D2), keeping today's values and options.
  - AC: existing option tests pass; new test: `<form class="filter-bar compact"`, `<label for="field-since">Since</label>`, the custom since value as a selected option, and `<input type="hidden" name="sort"` on the sessions view; browser: all filter controls the same height, chevron right of the value closed and open, light and dark.
- MUST show totals as `.stats` of `ui.stat` and tables as `.data-table` with sans tabular numbers (D3), statuses as badges (D4).
  - AC: tests: the overview has `<dl class="stats">` and `<dt>Cost</dt>`; a table has `class="data-table insights"`; a turn status renders `<span class="badge tone-ok">Completed</span>`; existing cell pins pass.
  - AC: `insights.css` has no `--ui-mono` or `font-family`, and no `text-transform`; test reads the file.
- MUST draw charts with token colours (D5).
  - AC: `ui.css` defines `--ui-chart-1` … `--ui-chart-6` as `light-dark(` values and `/design`'s colour section shows them; `insights.js` has no hex colour literals (test reads the file); browser: the overview chart renders in light and dark with bar colours that differ between the schemes, readable ticks and no console errors.
- MUST build the session page header from the shared components (D6).
  - AC: test: the session page has `<nav class="crumbs"`, the ID in `class="mono"`, a link to `/sessions/<id>` labelled "Transcript", and `Workspace`/`Started` facts in sentence case; the `<p class="title">` pins pass.

Out of scope: insights queries and figures, the session log viewer (#84), filter behaviour.

## Design

### Overview

Template, stylesheet and chart-script work on the Insights pages; the only Python change
is `_not_found` passing `link` and `raw`. `ui.css` gains the six chart tokens.

### Code structure

- `templates/insights/base.html`, `_filters.html`, `_nav.html` (now a `ui.subnav` call), `_macros.html` (chart figure and session links), `_tool_table.html`, the seven view templates and `not_found.html`.
- `static/insights/insights.css` (rewritten), `static/insights/insights.js` (colour resolution).
- `static/ui/ui.css`: `--ui-chart-1` … `--ui-chart-6`; `templates/ui/design.html` and `static/ui/design.css`: chart swatches; `docs/web-ui.md`: the chart tokens under Colour.
- `insights_web.py`: `_not_found` passes `link` and `raw`.
- `tests/test_web_insights.py`: new assertions per the ACs.

## Milestones

### [x] M1 — Shell, sub-nav, filter bar and overview

- **Approach:** base, nav and filters on the shell and macros; overview stats and tables; chart tokens and `insights.js` colours; `insights.css` rewrite (it restyles every view, so the other views look unfinished until M2; both land in one PR); tests for the shell, filter bar, stats and JS/CSS checks.
- **Test seam:** the Insights routes through the ASGI app (patterns in `tests/test_web_insights.py`).
- **Deliverable:** `/insights` renders on the new shell with the shared filter bar, stats and token-coloured chart.
- **Verify:** `scripts/dev test tests/test_web_insights.py tests/test_web_design.py` passes; browser: `/insights` in light and dark, filter control heights equal, chevron right of the value closed and open, chart bars coloured from the tokens, no console errors.
- **Outcome:** `insights/base.html` on `ui/base.html` with a `page_head` block, `_nav.html` as `ui.subnav`, `_filters.html` as `ui.filter_bar`, overview stats as `ui.stat`; `--ui-chart-1`…`6` tokens with `/design` swatches and a docs line; `insights.js` resolves tokens through a probe and a 1×1 canvas; `insights.css` rewritten in `archie.pages`. Browser fixes to shared CSS on the way: filter fields now size to their content (a long scope label pushed Apply onto a second row, then hid its own chevron); selects don't wrap their value; `.mono` no longer shrinks headings (the session ID `h1` was 14px). Browser (1440×900): the filter bar is one row with every control 33.5px; the chevron stays right of the value closed and open in light and dark; the chart uses different token colours per scheme; no console errors.

### [x] M2 — The other views

- **Approach:** sessions, session (header per D6, status badges), models, tools, subagents, errors and not found on the shared classes; remaining tests.
- **Test seam:** as M1.
- **Deliverable:** every Insights view uses the shell and shared components.
- **Verify:** `scripts/dev test tests/test_web_insights.py tests/test_insights.py tests/test_web_design.py` passes; `scripts/dev ruff check .` and `ruff format --check .` pass; browser: each view in light and dark with no console errors and no leftover `chrome`/`dim` classes (`document.querySelectorAll('.chrome, .dim').length === 0`).
- **Outcome:** sessions, session (crumbs, mono `h1`, Transcript button, sentence-case facts, status badges via `m.status`), models, tools, subagents, errors and not found (`_not_found` passes `link`, `raw` and `notices`; the page overrides `page_head` and a new `body` block) on the shared classes. `scripts/dev test tests/test_web_insights.py tests/test_insights.py tests/test_web_design.py` passes. Browser: all eight pages have no `.chrome`/`.dim` left and exactly one `h1`.

## Deviations

- M1 and M2 landed in one commit, because the shared `insights.css` rewrite restyles every view at once.
- M1: three shared `ui.css` fixes found in the browser (filter fields sized to content, selects on one line, `.mono` not shrinking headings). They change `/design`'s filter bar the same way; its controls still measure 33.5px in one row.
- M2: header cells gained `scope="col"`, so `test_sessions_page_names_only_fixed_and_lists_only_indexed`'s `<th>Name</th>` pin became `<th scope="col">Name</th>`; `test_pages_render_with_csp_and_nav`'s `"/ui/" not in` became `'href="/ui/' not in`, since `/static/ui/` is now linked; `tests/test_session_access.py::test_member_sees_the_insights_link` accepts the `aria-current` the shell adds on `/insights`.

## Risks

- #94 and #93 also edit `ui.css`; whichever merges later may need a rebase of the token block.

## Review

- Plan review: 1 pass (3 ❌, 6 ⚠️, 4 ℹ️); all agreed and fixed: the not-found sub-nav (`_not_found` passes `link` and `raw`); one `h1` per page through a `page_head` block, and the order of header, sub-nav, filters and notices (D1); `subnav`'s `current` href and label; notices and the empty state (new D8); mono on the ID link, `chrome`/`dim` removal and the error highlight (D3); the subagent error title and where the status map lives (D4); colour resolution through a canvas pixel, since computed colours may be oklch (D5); the field labels and options (D2); the baseline's files; chart swatches on `/design`; M1's restyle of every view; concrete pass conditions for the browser checks. A second pass ran for the ❌s (0 ❌, 1 ⚠️, 4 ℹ️); all fixed: the canvas readback keeps alpha; series past six reuse colours; the Transcript button sits beside the `h1`; the session and not-found headings live in `page_head` so they show without data; not found has no filter bar.

- Code review: `general`, one round, no ❌; `risk` skipped because the change is templates, CSS and chart colours with no new input handling or auth, and the one Python change only adds context to the not-found page. Fixed: the page-wide `.title` rule enlarged the sessions table's Name cells (now `p.title`); the session page test now checks the first turn's badge label and tone; the stale grid-colour comment and a double blank line in `insights.js`; `scope="col"` on the sortable headers; unused `ui` imports; a test that the six chart tokens are `light-dark()` pairs shown on `/design`. Answered the ❓: not found now uses `ui.page_header` like the other pages. No rejections.
- Merge risk: Low: templates, CSS and chart colours on read-only report pages covered by `tests/test_web_insights.py`; the shared `ui.css` changes (filter field sizing, one-line selects, `.mono` on headings, chart tokens) only affect pages already on the new shell and `/design`.

## Outcome

Delivered #85: every Insights page on the shared shell with the sub-nav, the shared filter bar, stats, tables, badges and token-coloured charts. Evidence: full suite (`scripts/dev test`) 6,860 passed with one failure, `tests/test_session_access.py::test_member_sees_the_insights_link`, fixed by accepting the current-page marker; after the review fixes, the insights, session access and design rows passed (120), ruff clean. Browser checks as recorded under M1 and M2, and evidence on generated sample sessions. Not verified: Firefox and Safari; charts redrawing after an OS scheme change while the page is open (they keep the colours read at load).

PR: https://github.com/simon-downes/archie-nexus/pull/95

## Follow-ups
