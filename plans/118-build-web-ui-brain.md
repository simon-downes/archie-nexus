# 118 — Brain browser on the new shell

Status: planning
Branch: build-it/118-web-ui-brain (base: main @ 0904d03)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/118-web-ui-brain

## Objective

Move the brain browser (`/brain`, `/brain/{path}`) onto the design system shell from #82
(GitHub #86) and fix its cramped sidebar. The page gets the shared shell, components and
conventions. Rendered Markdown gets a shared reading style that the session log viewer
(#84) will reuse.

## Context

Part of the web UI redesign (#81). Foundations are merged (#90): `templates/ui/base.html`,
`ui/components.html`, `static/ui/ui.css`, `docs/web-ui.md`. #93 (Running and login) is
open and touches other files.

- `templates/brain/page.html` extends `viewer/base.html` and loads `viewer.css`,
  `pygments.css`, `brain.css` and `brain.js`. `_main.html` is the htmx-swapped main pane
  (landing, file, dir, results, missing). `_tree.html` is the sidebar tree macro.
- `brain_web._page` renders through `web._render_viewer` in a worker thread and
  `_response` adds `VIEWER_CSP`. The context is `tree`, `main`, `q`, `root`, `user`.
- Rendered Markdown is styled by `viewer.css` `.viewer .md` (1rem, line-height 1.6,
  52rem max width, code blocks, tables). nimble draws `<article>` as a card, which
  `brain.css` resets.
- The user's complaints (#81): the sidebar is cramped and "looks naff"; too much
  monospace. From the screenshots: 20px rows, 0.85rem indents, three folder styles, long
  folder names wrapping under a lone disclosure triangle, and mono in breadcrumbs, paths,
  tags, the search box and excerpts.
- `tests/test_web_brain.py` pins markup: `<nav class="brain-tree"`, `<section
  id="brain-main"`, `<a class="dir|file" href=…>`, `<details open>` + `<summary><a
  class="dir"`, `<span class="tag">`, `<pre class="highlight">`, `<div class="code">`,
  `<h1 class="file-name">`, `<p class="crumbs chrome">`, `<li class="hit"
  data-path=…>`, `hit-name`, `hit-excerpt`, `score`, and the brand
  `Archie <span>brain</span>` (twice, including `test_nav_links_to_brain`, which also pins
  the log viewer's brand until #84).

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (web and brain rows: 335 passed; main's CI ran the full suite green at 0904d03)
- Browser checks: `agent-browser` against `/tmp/preview-tools/restart.sh <worktree>` (outside the repo; login bypassed, copied brain in `/tmp/preview-tools/home/brain`), port 8765; dark mode with `agent-browser set media dark`.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Shell | `brain/page.html` extends `ui/base.html` with `active_nav = "brain"`; title is the entry name, file name or "Brain" (the shell appends " — Archie"); loads `pygments.css`, `brain.css` and `brain.js`, not `viewer.css` | keep `viewer/base.html` | The point of #86 | self |
| D2 | Rendered Markdown | a new `.prose` component in `ui.css` (`archie.components`): reading type (1rem, line-height 1.6), `max-inline-size: 52rem`, first/last child margins, code blocks, inline code, tables (sans, tabular numerals, borders like `.data-table`), blockquotes, images; it also resets nimble's `<article>` card. The brain body is `<article class="prose">`. `docs/web-ui.md` lists it | a brain-only rule; reuse `viewer.css` `.md` | The session log viewer (#84) renders the same Markdown and will use `.prose` | self |
| D3 | Sidebar layout | 18rem column, sticky, with its own scroll; tree text `--ui-text-sm`, rows `padding: var(--ui-space-1) var(--ui-space-2)` with `line-height: 1.4`; nested lists indent `--ui-space-3` with a 1px guide line; folders have a custom chevron (summary `list-style: none` + `::before`, rotated when open) and `font-weight: 500`; files 400; every name in `--ui-text`; the current item gets `--ui-surface-3` and the strong weight; a name wraps inside its own row beside the chevron | today's native disclosure marker and dim folder colour | Fixes the cramped rows, the three folder styles and the lone triangle the user called out | self |
| D4 | Search box | sans `type="search"` input at full width with its `aria-label` and htmx attributes unchanged; the hint below in `--ui-text-sm` muted, without the `brain_search` code reference ("Matches names, tags, summaries and text, best match first.") | today's mono input and hint | Mono only for code, paths and IDs | self |
| D5 | Main pane | breadcrumbs via `ui.crumbs` (Brain, folders, then the current name); entry header: `h1`, summary muted, then a `.cluster` of the path (mono), "Updated <date>" and tags via `ui.tag`; directory listing a plain sans list with a trailing `/` on folders; notices via `ui.notice` (the unindexed warning as `warn`, unreadable or large files as `info`, a search failure as `err`); empty directory and no results via `ui.empty`; results: count line muted, each hit with the name link, a muted "score 12.3" (sans, tabular), the meta cluster, the summary, and the excerpt in reading type with `<mark>` | today's markup | Shared components and the mono rule; `.dir-list`, `.hit-excerpt` and the score were all mono | self |
| D6 | Brain CSS | `static/brain/brain.css` keeps the page's layout and tree rules, rewritten inside `@layer archie.pages` with tokens only; `brain.js` unchanged | merge into `ui.css` | Page-specific rules live in the page stylesheet (`docs/web-ui.md`) | self |
| D7 | Test pins | keep the class names the tests use (`brain-tree`, `brain-main`, `a.dir`/`a.file`, `details open`, `tag`, `code`, `file-name`, `hit`, `hit-name`, `hit-excerpt`, `score`); update the brand assertions to the shell's brand and the crumbs assertion to `ui.crumbs` markup; `test_nav_links_to_brain` keeps the log viewer's brand assertion until #84 | rename classes | Keeps the diff to the tests small and the behaviour assertions intact | self |

## Requirements

- MUST render `/brain` and `/brain/{path}` on `ui/base.html` under `VIEWER_CSP`, with Brain marked current, `ui.css`, `pygments.css`, `brain.css` and `brain.js`, and no `viewer.css`; the htmx fragment (`HX-Request`) is still only the `#brain-main` section.
  - AC: `test_csp_and_assets` asserts `<a href="/brain" aria-current="page">Brain</a>`, the four assets and no `viewer.css`; the existing fragment tests pass.
- MUST lay out the sidebar per D3 and D4.
  - AC: tree markup keeps its structure (existing tree tests pass); browser: rows at least 28px tall, one folder style, the chevron beside a wrapping name, the current item highlighted, light and dark.
- MUST style rendered Markdown with `.prose` (D2).
  - AC: an entry body renders as `<article class="prose">`; `ui.css` has `.prose` in `archie.components`; browser: headings, lists, code, a table and inline code in light and dark; no card border around the article.
- MUST build the main pane from the shared components (D5).
  - AC: tests: crumbs as `<nav class="crumbs" aria-label="Breadcrumb">` ending in `<span aria-current="page">name</span>`; the unindexed warning as `notice tone-warn`; the empty directory and no-results states as `.empty`; a hit's score as `score 12.3` text without mono; the existing hit, excerpt and tag assertions pass.
- MUST not set the tree, search box, breadcrumbs, tags, excerpts or scores in monospace.
  - AC: `brain.css` contains no `--ui-mono` or `font-family` rule other than for `.path`; test reads the file.

Out of scope: brain search ranking or behaviour, the tree data, the log viewer and Insights pages.

## Design

### Code structure

- `templates/brain/page.html`, `_main.html`, `_tree.html`: rewritten on the shell and macros; same blocks, ids and data.
- `static/brain/brain.css`: rewritten under `@layer archie.pages`.
- `static/ui/ui.css`: `.prose` in `archie.components`.
- `brain_web.py`: no change expected (context already carries what the templates need; crumbs come from `main.crumbs` plus `main.name`).
- `tests/test_web_brain.py`: pins updated per D7; new assertions per the ACs.
- `docs/web-ui.md`: `.prose` in the components list.
- `templates/ui/design.html`: a `.prose` section (`#c-prose`) with sample Markdown rendered through the `markdown` global, and the test's component list.

## Milestones

### [ ] M1 — Shell, sidebar and reading style

- **Approach:** `page.html` on `ui/base.html`; `_tree.html` and the sidebar rules in `brain.css` per D3/D4; `.prose` in `ui.css` and on the entry body; `/design` section; update the brand and asset tests.
- **Test seam:** `GET /brain` and `/brain/<file>` through the ASGI app (`tests/test_web_brain.py` `_get`).
- **Deliverable:** the brain page renders on the new shell with the new sidebar and Markdown body.
- **Verify:** `scripts/dev test tests/test_web_brain.py tests/test_web_design.py` passes; browser: `/brain/<an entry with headings, code and a table>` in light and dark, measuring a tree row's height.
- **Outcome:**

### [ ] M2 — Main pane components

- **Approach:** `_main.html` per D5; the remaining `brain.css` rules; test updates and new assertions; the mono check on `brain.css`.
- **Test seam:** `GET /brain`, `/brain/<dir>`, `/brain/<file>`, `/brain?q=` (full page and `HX-Request` fragment).
- **Deliverable:** every main-pane view uses the shared components.
- **Verify:** `scripts/dev test tests/test_web_brain.py tests/test_web_design.py tests/test_brain.py` passes; ruff passes; browser: a directory, a search with results and with none, and an unindexed file, in light and dark.
- **Outcome:**

## Deviations

## Risks

- htmx swaps `#brain-main` on search; the shell's `ui.js` and htmx both load, as on `viewer/base.html` today. The browser check types a query to confirm the swap still works.

## Review

## Outcome

PR: pending

## Follow-ups
