# 118 — Brain browser on the new shell

Status: done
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
  `Archie <span>brain</span>` (in `test_csp_and_assets`); `test_nav_links_to_brain` pins the
  log viewer's brand, which stays until #84.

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
| D1 | Shell | `brain/page.html` extends `ui/base.html` with `active_nav = "brain"`; title is the entry name, file name or "Brain" (the shell appends " — Archie"); loads `pygments.css`, `brain.css` and `brain.js`, not `viewer.css` | keep `viewer/base.html` | `viewer.css` styles through `body.viewer` and isn't layered, so it can't sit beside `ui.css` without overriding it | self |
| D2 | Rendered Markdown | a new `.prose` component in `ui.css` (`archie.components`): reading type (1rem, line-height 1.6), `max-inline-size: 52rem`, first/last child margins, code blocks, inline code, tables (sans, tabular numerals, borders like `.data-table`) with the `.align-left/right/center` classes `transcript.py` emits for column alignment, `overflow-wrap: anywhere` so long URLs and paths don't overflow, blockquotes, images; it also resets nimble's `<article>` card. Code blocks set padding, radius and size only: colour, background and line height stay with the generated, unlayered `pygments.css`, whose dark mode follows `prefers-color-scheme`. The brain body is `<article class="prose">`. `docs/web-ui.md` gets a "Classes without a macro" note under Components (a class needs no macro when it styles rendered HTML) | a brain-only rule; reuse `viewer.css` `.md` | The session log viewer (#84) renders the same Markdown and will use `.prose` | self |
| D3 | Sidebar layout | 18rem column, sticky, with its own scroll; tree text `--ui-text-sm`, rows `padding: var(--ui-space-1) var(--ui-space-2)` with `line-height: 1.5` (about 29px a row); nested lists indent `--ui-space-3` with a 1px guide line; folders have a custom chevron (summary `list-style: none` + `::before`, rotated when open) and `font-weight: 500`; files 400; every name in `--ui-text`; the current item gets `--ui-surface-3` and the strong weight; a name wraps inside its own row beside the chevron | today's native disclosure marker and dim folder colour | Fixes the cramped rows, the three folder styles and the lone triangle the user called out | self |
| D4 | Search box | sans `type="search"` input at full width with its `aria-label` and htmx attributes unchanged; the hint below in `--ui-text-sm` muted, without the `brain_search` code reference ("Matches names, tags, summaries and text, best match first.") | today's mono input and hint | Mono only for code, paths and IDs | self |
| D5 | Main pane | `_main.html` imports the macros itself (it renders standalone for htmx); landing: `h1` "Brain" and a muted line; missing: `h1` "Not found" and the existing sentence and link, sans; breadcrumbs via `ui.crumbs`, relabelling `brain_web._crumbs`' root "brain" to "Brain" in the template (Brain, folders, then the current name); file and directory headings keep `class="file-name"` but in sans (a name, not a path; the path line below is the mono one); entry header: `h1`, summary muted, then a `.cluster` of the path (mono), "Updated <date>" and the tags via `ui.tag` inside one `<span class="tags">` with no whitespace between them; directory listing a plain sans list with a trailing `/` on folders; notices via `ui.notice` (the unindexed warning as `warn`, unreadable or large files as `info`, a search failure as `err` with `role="alert"`); empty directory as `ui.empty("Empty directory")`, no results as `ui.empty("No entries match “<q>”", "Try fewer or different words.")`; results: count line muted, each hit with the name link, a muted "score 12.3" (sans, tabular), the meta cluster, the summary, and the excerpt in reading type with `<mark>` | today's markup | Shared components and the mono rule; `.dir-list`, `.hit-excerpt` and the score were all mono | self |
| D6 | Brain CSS | `static/brain/brain.css` keeps the page's layout and tree rules, rewritten inside `@layer archie.pages` with tokens only; `brain.js` unchanged | merge into `ui.css` | Page-specific rules live in the page stylesheet (`docs/web-ui.md`) | self |
| D7 | Test pins | keep the class names the tests use (`brain-tree`, `brain-main`, `a.dir`/`a.file`, `details open`, `tag`, `code`, `file-name`, `hit`, `hit-name`, `hit-excerpt`, `score`); update the brand assertion to the shell's brand, the crumbs assertion to `ui.crumbs` markup, the score regex to `score \d+\.\d`, `No entries match <code>zebra</code>.` to the new title with the escaped query, and `Empty directory.` to `Empty directory`; `test_nav_links_to_brain` keeps the log viewer's brand assertion until #84 | rename classes | Keeps the diff to the tests small and the behaviour assertions intact | self |

## Requirements

- MUST render `/brain` and `/brain/{path}` on `ui/base.html` under `VIEWER_CSP`, with Brain marked current, `ui.css`, `pygments.css`, `brain.css` and `brain.js`, and no `viewer.css`; the htmx fragment (`HX-Request`) is still only the `#brain-main` section.
  - AC: `test_csp_and_assets` asserts `<a href="/brain" aria-current="page">Brain</a>`, the four assets and no `viewer.css`; the existing fragment tests pass.
- MUST lay out the sidebar per D3 and D4.
  - AC: tree markup keeps its structure (existing tree tests pass); browser: rows at least 28px tall (`getBoundingClientRect` on a tree link's row), one folder style, the chevron beside a wrapping name, the current item highlighted, light and dark.
- MUST style rendered Markdown with `.prose` (D2).
  - AC: an entry body renders as `<article class="prose">`; `ui.css` has `.prose` in `archie.components`; `/design` has `<section id="c-prose">` and `href="#c-prose"`; `docs/web-ui.md` names `.prose`; browser: headings, lists, code, a table and inline code in light and dark; no card border around the article.
- MUST build the main pane from the shared components (D5).
  - AC: tests: crumbs as `<nav class="crumbs" aria-label="Breadcrumb">` ending in `<span aria-current="page">name</span>`; the unindexed warning as `notice tone-warn`; the empty directory and no-results states as `.empty`; a hit's score as `score 12.3` text without mono; the existing hit, excerpt and tag assertions pass.
- MUST not set the tree, search box, breadcrumbs, tags, excerpts or scores in monospace.
  - AC: `brain.css` contains no `--ui-mono` or `font-family` rule other than for `.path`, and `.file-name` gets no mono; test reads the file.

Out of scope: brain search ranking or behaviour, the tree data, the log viewer and Insights pages.

## Design

### Overview

Template and stylesheet work: the three brain templates move onto the shell and macros,
`brain.css` is rewritten as a layered page stylesheet, and `ui.css` gains `.prose` for
rendered Markdown. No Python changes.

### Code structure

- `templates/brain/page.html`, `_main.html`, `_tree.html`: rewritten on the shell and macros; same blocks, ids and data.
- `static/brain/brain.css`: rewritten under `@layer archie.pages`.
- `static/ui/ui.css`: `.prose` in `archie.components`.
- `brain_web.py`: no change expected (context already carries what the templates need; crumbs come from `main.crumbs` plus `main.name`).
- `tests/test_web_brain.py`: pins updated per D7; new assertions per the ACs.
- `docs/web-ui.md`: `.prose` in the components list.
- `templates/ui/design.html`: a `.prose` section (`#c-prose`) with sample Markdown rendered through the `markdown` global, and the test's component list.

## Milestones

### [x] M1 — Shell, sidebar and reading style

- **Approach:** `page.html` on `ui/base.html`; `_tree.html` and the sidebar rules in `brain.css` per D3/D4; `.prose` in `ui.css` and on the entry body; `/design` section; update the brand and asset tests.
- **Test seam:** `GET /brain` and `/brain/<file>` through the ASGI app (`tests/test_web_brain.py` `_get`).
- **Deliverable:** the brain page renders on the new shell with the new sidebar and Markdown body.
- **Verify:** `scripts/dev test tests/test_web_brain.py tests/test_web_design.py` passes; browser: `/brain/<an entry with headings, code and a table>` in light and dark: tree rows at least 28px, one folder style, the article without a card border. The main pane's header and lists stay unstyled until M2.
- **Outcome:** `page.html` on `ui/base.html` (Brain current, `pygments.css`, `brain.css`, `brain.js`, no `viewer.css`); the sidebar per D3/D4 in a rewritten, layered `brain.css`; `.prose` in `ui.css` with a `/design` section (`#c-prose`, sample Markdown from `design_web.PROSE_SAMPLE`; `/design` now also loads `pygments.css`) and a docs note. Browser (1440×900): visible tree rows measure 29px (50px when a long name wraps to two lines, beside its chevron); the article has no border or shadow.

### [x] M2 — Main pane components

- **Approach:** `_main.html` per D5; the remaining `brain.css` rules; test updates and new assertions; the mono check on `brain.css`.
- **Test seam:** `GET /brain`, `/brain/<dir>`, `/brain/<file>`, `/brain?q=` (full page and `HX-Request` fragment).
- **Deliverable:** every main-pane view uses the shared components.
- **Verify:** `scripts/dev test tests/test_web_brain.py tests/test_web_design.py tests/test_brain.py` passes; ruff passes; browser: a directory, a search with results and with none, and an unindexed file, in light and dark.
- **Outcome:** `_main.html` per D5 (it imports the macros and trims its own whitespace, so the htmx fragment still starts with the section); test pins updated per D7, plus tests for the prose body, the warning notice, sans file-name headings and the mono rule in `brain.css`. `scripts/dev test tests/test_web_brain.py tests/test_web_design.py`: 91 passed. Browser: an entry in light and dark, a directory, and a search typed into the box (htmx swapped the results and pushed `?q=triage%20rules`); no CSP errors.

## Deviations

- M1 and M2 landed in one commit: the templates, `brain.css` and test updates were written together, because the old `.viewer`-scoped rules stopped matching as soon as the page left `viewer/base.html`.

## Risks

- Code highlighting colours follow `prefers-color-scheme`, not `data-theme`, so `/design?scheme=dark` on a light system shows light code colours; real pages have no forced scheme.

- htmx swaps `#brain-main` on search; the shell loads htmx as `viewer/base.html` does, and also `ui.js`, which is new on this page. The browser check types a query to confirm the swap still works.

## Review

- Plan review: 1 pass (0 ❌, 5 ⚠️, 13 ℹ️); all agreed and fixed: row height maths (line-height 1.5); an Overview; the `/design` and docs ACs; file-name headings in sans; landing and missing views; alignment classes, `overflow-wrap` and the Pygments split in `.prose` (D2, Risks); D1's reason; where `.prose` goes in the docs; the full list of test assertions to change and the new empty titles; the root crumb relabel in the template; `ui.js` is new on the page; the brand-pin context; `_main.html` imports the macros itself; the search failure is an alert; tags stay in one wrapper; M1 expects the main pane unstyled.

- Code review: `general`, one round, no ❌; `risk` skipped because the change is templates and CSS with no new input handling, auth or Python, and escaping is unchanged (the excerpt is still the `Markup` from `brain_web._mark`). Fixed: tests now pin the search failure's `notice tone-err` with `role="alert"` and the binary file's `notice tone-info`; a test checks `.prose` sits in `archie.components`; the docs and the `ui.css` comment no longer claim session messages use `.prose` (that arrives with #84); the folder weight is a new `--ui-weight-medium` token, documented. Answered the ❓: `aria-describedby` on the search box is intended (the hint describes it), now pinned by a test; D4's "unchanged" referred to the existing attributes. No rejections.
- Merge risk: Low: templates and CSS for one page, with its behaviour (tree, file views, search, htmx fragment) covered by `tests/test_web_brain.py`; the only shared change is the new `.prose` class and a weight token.

## Outcome

Delivered #86: the brain browser on the shared shell with the new sidebar, shared main-pane components and the new `.prose` class. Evidence: full suite (`scripts/dev test`) 6,857 passed before the review fixes; after them, `tests/test_web_brain.py` and `tests/test_web_design.py` 92 passed; ruff clean. Browser checks as recorded under M1 and M2, plus evidence screenshots on a sample brain. Not verified: Firefox and Safari.

PR: https://github.com/simon-downes/archie-nexus/pull/94

## Follow-ups
