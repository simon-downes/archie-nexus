# 120 — Session logs on the new shell, with TUI-style tool rows

Status: done
Branch: build-it/120-web-ui-session-logs (base: main @ 0904d03)
Worktree: /workspace/archie-nexus/.git/build-it-worktrees/120-web-ui-session-logs

## Objective

Move the session log pages (the `/sessions` list, the `/sessions/{id}` transcript and its
live view) onto the design system shell from #82 (GitHub #84), and replace the boxed tool
blocks with the TUI's two-line tool rows, built from the same row model
(`shared/src/archie_shared/tool_rows.py`). The transcript becomes calmer and far
shorter, and web and TUI describe a tool call the same way.

## Context

Part of the web UI redesign (#81). Foundations are merged (#90). PR #93 (branch
`build-it/117-web-ui-running-login`), PR #94 (`build-it/118-web-ui-brain`, adds `.prose` to
`static/ui/ui.css`) and PR #95 (`build-it/119-web-ui-insights`) are open; until they merge, brain and Insights
still use `templates/viewer/base.html` and `static/viewer/viewer.css` on `main`, so this
build leaves both files in place (#88 retires them).

- `templates/viewer/list.html` + `_results.html` (htmx-swapped `#results`) are the list;
  `detail.html` + `_nodes.html` the transcript. `web.render_change` renders live fragments
  from `_nodes.html` macros (`node`, `turn_footer`, `subagent_row`, `tool_head`, `usage`)
  and targets ids (`head_id`, `footer_id`, `row_id`, `session-usage`), so those macros
  and ids are the live contract.
- `static/viewer/overlay.js` opens tool and subagent detail dialogs from
  `[data-dialog]` buttons, builds breadcrumbs from `data-crumb` and the page's
  `.session-id`; `live.js` follows a running session (`#transcript`, `#live-state`,
  `#live-wrap`, `#no-messages`, `.streaming`).
- Today a tool row is a bordered button with `tool_summary` (bold mono), up to several
  `tool_preview` lines (full commands and heredocs) and `tool_extra`; every row carries
  its full detail `<dialog>`. One real 23-turn session rendered 599 rows and was
  92,570px tall.
- `tool_rows.tool_row(ToolNode) -> ToolRowParts` (glyph running/ok/error/waiting, label,
  metrics as tone-tagged spans, duration, error, target, suffix, path_like); the TUI's
  `ToolRow` lays it out with `row_lines` at a character width. Rules: `plans/tui-tool-rows.md`.
- Kiro requests record `credits` and zero tokens, so the list and the usage bar show `0`
  for tokens on Kiro sessions.
- Tests pinning markup: `tests/test_web_session_detail.py` (`tool-preview`, `tool-line`,
  `class="tool `, `class="msg`, `class="md`, `sub-row`, `notice-block`, `compaction`,
  `overlay`), `test_web_session_live.py` (`tool-head`, `usage`, `overlay`),
  `test_web_session_list.py` (`usage`), `test_web_brain.py::test_nav_links_to_brain`
  (the log viewer's old brand).

## Baseline

- Check commands: `scripts/dev test`, `scripts/dev ruff check .`, `scripts/dev ruff format --check .`
- Setup: `scripts/dev sync`
- Setup leftovers: none
- Failing before this work: none (session detail, list, live, tools, transcript and tool-row tests: 246 passed; main's CI ran the full suite green at 0904d03)
- Browser checks: `agent-browser` against `/tmp/preview-tools/restart.sh <worktree>` (login bypassed; copied real session logs in `/tmp/preview-tools/home`; generated sample logs in `/tmp/preview-tools/home-sample` for evidence), port 8765; dark mode via `agent-browser set media dark`. The preview has no running agent, so the live view is checked by tests only.
- Not included: `plans/060-spec-container-aws-profiles.md`, `plans/070-build-nexus-plugins.md` (untracked in the user's checkout, unrelated)

## Decisions

| #  | Decision | Chosen | Rejected | Why | Source |
|----|----------|--------|----------|-----|--------|
| D1 | Shell and styles | `list.html`, `detail.html` and `not_found.html` extend `ui/base.html` with `active_nav = "logs"`; their styles move to a new `static/logs/logs.css` in `archie.pages`; `viewer/base.html` and `viewer.css` stay untouched for the pages still on them until #88; `pygments.css`, `overlay.js` and `live.js` keep their paths | edit `viewer.css` in place; delete it now | Brain and Insights use `viewer.css` on `main` until #94 and #95 merge; a new file keeps this PR independent of their order | self |
| D2 | Tool row | `_nodes.html` `tool_head` renders `tool_rows.tool_row(t)` (registered as a template global): a button with a glyph (`●` ok, `✕` error, `?` waiting, a CSS spinner while running, plus visually hidden status text), line 1 = label (strong) then ` · `-separated metrics (spans tinted by tone: muted, added green, removed red), duration and the error in red; line 2 = a muted `╰` under the glyph, the target and the muted suffix. Lines are cut by CSS (`text-overflow: ellipsis`), with the full target in `title`; sans for line 1, mono for line 2 (it is a path, command or query) | keep `tool_summary`/`tool_preview` rows; width-based `row_lines` | The TUI's model gives the same words in both clients; CSS cuts to the real width | self |
| D3 | Tool detail | the dialog keeps its sections (`tool_sections`) and crumbs; its heading line becomes the same two-line row (not a button); command bodies and previews appear only in the dialog | keep previews on the row | That is what makes rows two lines; the detail is one click away, as in the TUI | self |
| D4 | Iterations | the iteration wrapper and ids stay (live contract) with no border; consecutive rows sit tight (no gap inside an iteration, `--ui-space-2` between iterations) | the dim left rule per iteration (today) | The TUI doesn't group calls; spacing alone separates provider responses | self |
| D5 | Messages | each message keeps `id` and a role label ("You", "Archie", plus "interrupted"/"streaming" as muted text) in sentence case; the body is `<div class="prose">`; the user message sits in a `--ui-surface-2` box with a radius, the assistant's text is plain | uppercase labels and coloured left borders (today) | Sentence case, `.prose` reading type, less chrome | self |
| D6 | `.prose` | copy the `.prose` CSS block from `origin/build-it/118-web-ui-brain:orchestrator/src/archie_orchestrator/static/ui/ui.css` into this branch's `ui.css` at the same place (before the stats rules), byte for byte; the `/design` section, docs sentence and test that #94 adds with it are not copied (they arrive with #94). Whichever PR merges second gets a conflict between two identical blocks, resolved by keeping one | wait for #94; a transcript-only reading style in `logs.css` | Keeps this PR independent of #94's merge order without a second reading style | self |
| D7 | Turns | a turn starts with a divider line labelled "Turn N" (muted, `--ui-text-sm`); the footer is one muted sans line: "3 requests · 1,234 in · cache 56,789 / 1,234 · 567 out · $0.1234" plus the stop reason; ids unchanged | today's uppercase label and spaced spans | Sentence case and one quiet line | self |
| D8 | Subagents | the subagent row matches a tool row's line 1: glyph by status (running: the spinner; complete: `●` ok; error: `✕` err; interrupted: `✕` in the warn colour), the label (strong), then status text and cost muted; its dialog unchanged | today's bordered row | One row style for the transcript | self |
| D9 | Compactions and notices | the `aside` blocks keep ids and classes (`notice-block`, `compaction`, variants) and gain the shared notice look via `notice tone-*` classes: `turn-error` err, `turn-interrupted` warn; a compaction by status: pending neutral, success info, failure err, interrupted warn; a compaction's summary renders as `.prose` like message bodies | new markup | Live replacement targets those ids; the tests pin the classes | self |
| D10 | Session header | `ui.crumbs` (Logs, the ID); `h1` with the mono ID (`.session-id`, which `overlay.js` reads) and the live badge (`#live-wrap`/`#live-state` kept); facts as a `.cluster` ("Workspace", "Started … UTC", with the "UTC" dropped when the start is unknown and shows `—`, models as `ui.tag(model, turns)`); usage as `<dl class="stats" id="session-usage">` of five `ui.stat`s | today's mono header and lowercase facts | Shared components; ids stay for live and overlay | self |
| D11 | Unknown tokens | a `tokens_unknown(u)` template global that reads the five figures from either a `UsageTotals` (attributes, transcript and live usage) or a list row dict (`web._row`, keys): true when cost is above 0 and input, output, cache read and cache write are all 0 (Kiro); accepted limit: with Kiro's `rate_usd` at 0 a Kiro session costs nothing and shows `0` tokens as today; the list's token cells and the usage stats then show `—` | a new summary field; show `0` | No data change; a non-Kiro session can't cost money with zero tokens | self |
| D12 | List page | `ui.page_header("Session logs", …)`; the search input full width with its hint (sans; the filter syntax stays in `<code>`); results as a hand-written `<table class="data-table sessions">` (not `ui.table`: rows keep `data-session-id`, `class="active"` and the unreadable row's `colspan`) with sentence-case headers ("Input", "Cache read", "Cache write", "Output", "Cost"); a running session gets `ui.badge("Running", "info")` in the status column; models as `ui.tag`; notices as `ui.notice`; no results as `ui.empty`; session IDs mono | today's markup | Shared components; uppercase abbreviations ("CACHE R") go | self |
| D14 | Old row helpers | the orchestrator-side `tool_summary`, `tool_extra` and `tool_preview` template globals and `transcript.tool_summary_html`/`tool_extra_html` are removed if nothing else uses them; `shared/.../transcript.py`'s `tool_preview` and its tests stay (shared contract) | keep dead globals | Dead code in the orchestrator is cheap to drop now | self |
| D15 | Glyph details | hidden status text uses nimble's `.visually-hidden` utility; the running spinner is a CSS animation in `logs.css` that stops under `prefers-reduced-motion` (a static `…` instead); the dialog's `.overlay` and `overlay.js` crumb rules (`span.crumb`, `.crumb-sep`) move to `logs.css` scoped to `.overlay .crumbs`, so they don't clash with `ui.css`'s `ol`-based `.crumbs` | glyph characters only; keep overlay rules in `viewer.css` | The page no longer loads `viewer.css` | self |
| D13 | Page weight | out of scope: each row still carries its dialog | lazy-load dialogs | Changes the live contract and needs a new endpoint; the two-line rows already cut the height; listed under Follow-ups | self |

## Requirements

- MUST render the list, transcript and not-found pages on `ui/base.html` under `VIEWER_CSP`, with Logs marked current, `ui.css`, `logs.css` and `pygments.css`, and no `viewer.css`; the htmx results fragment and live fragments keep working.
  - AC: tests: `<a href="/sessions" aria-current="page">Logs</a>`, the assets, no `viewer.css`, on all three; the existing list fragment and live tests pass.
- MUST render every tool call as a two-line row from `tool_row` (D2), and the dialog heading the same way (D3).
  - AC: tests on a session with read, shell (ok and failed) and edit calls: the row has `tool-row is-ok|is-error`, the label, a metric, the duration, `╰` and the target, no `tool-preview`; a failed shell row shows its error text; a running call renders `is-running` with hidden "Running" text; the row's label, metric texts, duration, error and full target equal `tool_rows.tool_row(node)`'s parts for the same node.
  - AC: browser: rows are two lines, a click opens the dialog, light and dark.
- MUST restyle messages, turns, subagents, compactions and notices per D5–D9, keeping every id the live view targets.
  - AC: live tests pass unchanged except for markup assertions; tests: role label "You" without `text-transform` (CSS has none), the body in `class="prose"`, the turn label "Turn 1", the footer text, a subagent row with its glyph, a compaction with `notice tone-info`.
- MUST build the session header and list page from the shared components (D10, D12), with `—` for unknown tokens (D11).
  - AC: tests: crumbs and the mono `.session-id`; `<dl class="stats" id="session-usage">`; a Kiro-style session (cost, no tokens) shows `—` for its token cells on the list and in the stats, and a normal one shows numbers; `ui.badge("Running")` for an active row; `ui.tag` models; `web.render_change` of a Kiro-style `UsageTotals` replace shows `—` for its token stats.
- MUST not set the transcript chrome in capitals or the list's numbers in mono.
  - AC: `logs.css` has no `text-transform` and uses `--ui-mono` only for tool targets, IDs and code; test reads the file.

Out of scope: lazy-loading tool dialogs (D13), the TUI, `viewer.css` and `viewer/base.html` removal (#88), live behaviour.

## Design

### Overview

Templates and a new page stylesheet, plus two template globals in `web.py` (`tool_row`,
`tokens_unknown`) and `.prose` in `ui.css`. The live view's contract (macro names, ids,
classes `live.js` and `overlay.js` use) is unchanged.

### Code structure

- `web.py`: register `tool_row=tool_rows.tool_row`, `glyphs=tool_rows.GLYPHS`, `tokens_unknown=…`.
- `templates/viewer/list.html`, `_results.html`, `detail.html`, `not_found.html`, `_nodes.html`: rewritten on the shell and macros.
- `static/logs/logs.css` (new): transcript, rows, messages, turns, header and list rules in `archie.pages`.
- `static/ui/ui.css`: `.prose` (D6).
- Tests: update pins in `test_web_session_detail.py`, `test_web_session_list.py`, `test_web_session_live.py`, `test_web_brain.py::test_nav_links_to_brain`; new assertions per the ACs.
- `docs/web-ui.md`: a short "Transcript rows" paragraph at the end of Components: tool rows come from `tool_rows.tool_row` in `viewer/_nodes.html`, styled in `logs.css`.
- `web.py`, `transcript.py`: drop the unused row globals and helpers (D14).

## Milestones

### [x] M1 — Transcript on the shell with two-line tool rows

- **Approach:** `detail.html` on `ui/base.html` with `logs.css`; `tool_head` and the dialog heading from `tool_row`; register the globals; `.prose` in `ui.css`; update the tool pins.
- **Test seam:** `GET /sessions/{id}` through the ASGI app with `session_logs` fixtures (patterns in `tests/test_web_session_detail.py`); `web.render_change` for live fragments.
- **Deliverable:** a transcript renders on the new shell with TUI-style tool rows.
- **Verify:** `scripts/dev test tests/test_web_session_detail.py tests/test_web_session_live.py tests/test_tool_rows.py` passes; browser: a real session's transcript in light and dark, rows two lines (each row's `getBoundingClientRect().height` below 3× its computed `line-height` plus padding), dialogs open.
- **Outcome:** `_nodes.html` draws tool rows and the dialog heading from `tool_row` through a `tool_lines` macro; `web.py` registers `tool_row`, `glyphs` and `tokens_unknown`, and drops the `tool_summary`, `tool_extra` and `tool_preview` globals (D14; `transcript.tool_summary_html`/`tool_extra_html` removed); `.prose` copied from #94's branch into `ui.css`; new `static/logs/logs.css`. Browser on a real 23-turn session (1440×900): every visible row is at most 44.6px against a 20.3px line height (two lines); the page is 59,518px tall instead of 92,570px; a row click opens its dialog with the row as its heading; light and dark.

### [x] M2 — Messages, turns, subagents, notices and the session header

- **Approach:** D5–D11 in `_nodes.html` and `detail.html`; `tokens_unknown`; test updates.
- **Test seam:** as M1.
- **Deliverable:** the whole transcript page uses the shared look.
- **Verify:** `scripts/dev test tests/test_web_session_detail.py tests/test_web_session_live.py` passes; browser: a session with subagents and a compaction, light and dark.
- **Outcome:** messages with sentence-case role labels and `.prose` bodies, the user's in a tinted box; "Turn N" dividers and one-line footers; subagent rows as row line 1 under a guide line; notices and compactions with tones (class order keeps the `notice-block …` pins); the header with crumbs, the mono ID, the facts cluster and the usage stats, with `—` for Kiro-style tokens. Browser: the nested subagent row and the transcript in dark mode.

### [x] M3 — List page

- **Approach:** D12 in `list.html` and `_results.html`; `not_found.html`; the brand pin in `test_web_brain.py`; test updates; the CSS checks.
- **Test seam:** `GET /sessions` (full page and `HX-Request` fragment).
- **Deliverable:** the list uses the shared look with `—` for unknown tokens.
- **Verify:** `scripts/dev test tests/test_web_*.py` passes; `scripts/dev ruff check .` and `ruff format --check .` pass; browser: the list and a search, light and dark.
- **Outcome:** the list on the shell with the page header, search and hint, a `data-table` with sentence-case headers, mono IDs, a Running badge, model tags and `—` for Kiro sessions' tokens; not found on the shell. A flex `td.models` broke the table's row alignment in the browser, so tags are inline. New `tests/test_web_logs_design.py` covers the ACs; pins updated in the detail, list and brain tests.

## Deviations

- D4: iterations are spaced by `.turn-items`' `--ui-space-3` gap (the same as messages), not `--ui-space-2`; one gap for every transcript item read better in the browser.
- Review: `live.js` changed (state labels in sentence case), which D1 had left alone.

- M1–M3 landed in one commit: `_nodes.html`, the page templates and `logs.css` were written together, since the old page left `viewer.css` all at once.
- M1: the shell row's target reads `$ ls /nope` (the shell rule's prompt), so `test_detail_tool_rows` pins that; the exec row test now checks there's no preview on the row instead of counting preview lines.

## Risks

- #94 adds the same `.prose` block to `ui.css`; the second to merge resolves an identical duplicate.
- The live view isn't checked in a browser (no running agent in the preview); its fragments are covered by `tests/test_web_session_live.py`.

## Review

- Plan review: 1 pass (1 ❌, 6 ⚠️, 8 ℹ️); all agreed and fixed: D6 now copies only the CSS block, from a named branch and place; the subagent glyph map (D8); notice and compaction tones per actual variants and statuses (D9); `tokens_unknown`'s two input shapes and the zero-rate limit (D11); a hand-written list table (D12); the old row helpers (new D14); hidden text, spinner, reduced motion and overlay crumbs (new D15); unknown start; the row AC compares with `tool_row` parts; a live usage AC; a measurable row-height check; PR-to-branch mapping; where the docs note goes. Pass 2 (0 ❌, 2 ⚠️): fixed the pending compaction tone and the compaction summary's reading style (D9).

- Code review: `general` and `risk` (risk ran because untrusted log content is rendered into the new rows, attributes and live fragments), one round, no ❌. Risk found nothing: autoescaping covers every new output, `overlay.js` reads `data-crumb` as text, and the live roots still get `hx-swap-oob`. General, fixed: the live badge lost its per-state look (now neutral when connecting or ended, ok and pulsing when live, warn when reconnecting) and its labels are sentence case (`live.js` maps states to labels; the class names and the tested state names stay); tests for the subagent glyph map and the compaction tone map; the live "not running" notice used the retired `chrome` class (now a shared notice); `tokens_unknown` is registered directly; the row test's suffix assertion is unconditional. The iteration spacing (D4) is logged as a deviation. No rejections.
- Merge risk: Medium: the transcript's markup changed throughout, and the live view, which can't run in the preview, depends on its ids and macros; the live tests pass and the ids are unchanged, and the risk review found no escaping gaps.

## Outcome

Delivered #84: the session log list, transcript and not-found pages on the shared shell, with TUI-style two-line tool rows from `tool_rows.tool_row`, the shared reading style, notices, stats, tags and badges, and `—` for Kiro-style unknown tokens. Evidence: full suite (`scripts/dev test`) 6,866 passed before the review fixes; after them, `tests/test_web_*.py` passed and ruff is clean. A last browser fix put a shell row's suffix (" · in website") straight after its target in the same mono face, where the grid had pushed it to the far right in sans. Not verified: the live view in a browser (no running agent in the preview); Firefox and Safari.

PR: https://github.com/simon-downes/archie-nexus/pull/96

## Follow-ups

- Load tool and subagent dialogs on demand to cut page weight (D13).
