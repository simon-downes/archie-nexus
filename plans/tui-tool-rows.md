# TUI tool rows

The two-line tool rows of the multi-session TUI (plan 084, D11 and D12). Brought from the
`prototype/tui-workbench` branch's reviewed draft, with D12's corrections applied: a
running row shows the spinner and no elapsed time, a failed shell row shows the exit
code and the last output line, and metrics are left-aligned. Plan 086 added the
`description` input that shell and exec rows show as their target. Issue #130 swapped the
lines: the target moved to line 1 and the outcome to line 2.

The row model is `shared/src/archie_shared/tool_rows.py`; `cli/src/archie_cli/tui/transcript_view.py`
`ToolRow` draws it. `tests/test_tool_rows.py` checks every example below. Most inputs,
results and timings come from real calls in `~/.nexus/sessions`; the image read, the
shell timeout, the exec error, the skill references, the web search with results and
the fetch with search terms and the described shell and exec calls are made up.

## Layout

```
<glyph> <Tool> · <target>
╰ <duration> · <metrics> · <error>
```

Every row is exactly two lines.

- **Line 1:** glyph, the tool name in bold, then ` · ` and what the call acted on
  (the target), muted. It comes from the input, so it's there while the call runs. A
  tool with no target shows only its name.
- **Line 2:** the outcome, after a muted `╰` under the glyph, so it lines up with the
  tool name: the duration, then the metrics, then a failed call's error in red. Task and
  question rows put their status (progress, the answer) before the duration. A running
  call with nothing to report shows the `╰` alone, so the row doesn't change height when
  it finishes.

No grouping of consecutive calls for now.

## General rules

- **Glyphs:** the animated spinner while running, green `●` on success, red `✕` on
  failure, yellow `?` while a question waits.
- **Running rows** show their elapsed time in place of the duration once they have run
  2 seconds (`LIVE_AFTER_S`), in whole seconds (`12s`, `2m35s`), updated once a second. It
  comes from the `started_at` the `tool_call` event records (#130), so it is right after
  reattaching. Logs written before #130 have no start, and their running rows show no
  time. A waiting question shows none. The TUI redraws a running row on every animation
  tick with the time now; the web viewer's `live.js` ticks a hidden `row-elapsed` span on
  active-session pages. Line 2 also shows any progress the tool reports (a task's
  finished subagents, a question waiting).
- **Metrics:** after the duration, at most two counts.
- **Durations:** `6ms` under a second, `1.7s` under a minute, `2m35s` above.
- **Slow and large calls** (#130) are in the warning colour so they stand out: a duration
  or live time from 10 seconds (`SLOW_MS`), and a size from 500 lines (`LARGE_LINES`) or,
  for a tool counted in characters, 50,000 characters (`LARGE_CHARS`). The sizes are the
  line counts of read (the lines returned, so `141 of 880 lines` counts 141), write,
  shell, exec, fetch and skill, and the other tools' characters. Match, file and symbol
  counts are never tinted.
- **Counts** come from the result event's fields where it has one (`result_lines`,
  `duration_ms`, the status) and from the input where it says (a write's content, an
  exec's source); the result text is read only for what no field carries (match and
  file counts, a shell's exit code).
- **Errors:** last on line 2, in red, cut with `…` to fit; the full text is in the tool
  detail view.
  - The exception class prefix is dropped (`FileNotFoundError: File not found: x` →
    `File not found: x`), except for exec, where the class is often the message
    (`KeyError: 'team'`).
  - If the message ends with the target already on line 1, that part is dropped
    (`File not found: /tmp/a.png` → `File not found`).
  - A shell command that exits non-zero shows `exit N` and the last non-empty line of
    its output, which is usually the useful one (pytest summary, traceback tail), and no
    line count.
  - A call interrupted before it finished (the result `cancelled`) shows `cancelled`
    and no duration.
- **`/workspace`:** stripped everywhere on the row except a shell or exec description,
  even when the model included it: in paths, working directories, commands and error
  text. `/workspace/archie-nexus/cli` shows as `archie-nexus/cli`; `/workspace` on its own
  isn't shown. The detail view keeps the exact input.
- **Other paths:** `~` for the session container's home directory. A path that doesn't
  fit loses its middle (`archie-nexus/…/prototype/data.py`) so the filename stays.
- **Shell working directory:** shown as `· in <dir>` at the end of line 1 when it isn't
  the workspace root. The command or description is cut to make room, so the directory
  is never the part that's lost.
- **Shell and exec targets:** the call's `description` input (plan 086), on one line with
  runs of whitespace collapsed and otherwise as written (`/workspace` isn't stripped from
  it). A shell row keeps its `· in <dir>` suffix. Without a usable description (absent,
  blank, not a string, as in logs from before 086), shell shows the command's first line
  after `$` and exec shows `python · N lines` (the source's size).

## Examples

### read

```
● Read · ~/.nexus/brain/projects/archie/nexus-roadmap/tui-sidebar.md
╰ 6ms · 80 lines

● Read · archie-nexus/shared/src/archie_shared/transcript.py:120-260
╰ 4ms · 141 of 880 lines

● Read · /tmp/proto/act.png
╰ 9ms · image 1700×1150

✕ Read · /tmp/proto/02-blocked.png
╰ 6ms · File not found
```

An image's size is the original's, before any resizing for the model.

### write

```
● Write · archie-nexus/cli/src/archie_cli/tui/prototype/__init__.py
╰ 8ms · 8 lines
```

### edit

```
● Edit · archie-nexus/cli/src/archie_cli/tui/prototype/data.py
╰ 7ms · +4 −1

✕ Edit · core/platform-services/waf/tests/main.tftest.hcl
╰ 2ms · Text not found in file
```

`+N` is green and `−N` red. The diff moves to the tool detail view. The edit result
doesn't say how many places a `replace_all` edit changed, so there's no count.

### glob

```
● Glob · agent/src/archie_agent/**/shell*.py in archie-nexus
╰ 26ms · 1 file

● Glob · **/*.tcss in archie-nexus/orchestrator
╰ 12ms · no files
```

### grep

```
● Grep · "class (PendingQuestion|QuestionOption)" in archie-nexus/shared/src/archie_shared/events.py
╰ 14ms · 3 matches in 1 file

● Grep · "render_tool_row" in archie-nexus/cli/src · *.py
╰ 31ms · 23 matches in 6 files

✕ Grep · "def default_index|def connect" in archie-nexus/orchestrator/src/archie_orchestrator/metrics
╰ 9ms · Search path does not exist
```

### code

```
● Code · archie-nexus/cli
╰ 16ms · 22 files

● Code · "SessionList" in archie-nexus/cli
╰ 9ms · 4 symbols

✕ Code · archie-nexus/…/079-question-tool/shared/src/archie_shared/transcript
╰ 1ms · Path not found
```

### shell

```
● Shell · $ git status --short | head; git log --oneline -5; git branch --show-cur… · in archie-nexus
╰ 123ms · 45 lines

● Shell · $ cd archie-nexus && git log --oneline -3
╰ 41ms · 3 lines

⠋ Shell · $ scripts/dev test tests/test_tui_prototype.py · in archie-nexus
╰

✕ Shell · $ scripts/dev test tests/test_tui_prototype.py · in archie-nexus
╰ 9.2s · exit 1 · 1 failed, 10 passed in 8.91s

✕ Shell · $ archie serve
╰ timed out after 30s

● Shell · Run the CLI tests · in archie-nexus
╰ 41ms · 3 lines
```

The target is the description, or without one the command's first line after `$`; the whole
command is in the detail view. The second example shows `/workspace` stripped from a
command the model wrote as `cd /workspace/archie-nexus && …`.

### exec

```
● Exec · python · 9 lines
╰ 273ms · returned 1 line

✕ Exec · python · 14 lines
╰ 1.1s · KeyError: 'team'

● Exec · Count failed requests per host
╰ 273ms · returned 1 line
```

### web_fetch

```
● Fetch · kubernetes-sigs.github.io/aws-load-balancer-controller/latest/guide/ingress/ingress_class/
╰ 229ms · 97 lines

● Fetch · kubernetes-sigs.github.io/…/guide/ingress/ingress_class/ · "loadBalancerAttributes"
╰ 229ms · 41 lines

✕ Fetch · cdn.paralect.com/…/1791486821317-herdr-agents-sidebar.jpg
╰ 204ms · Non-text content type: image/jpeg
```

The URL drops `https://` and is cut like a path, keeping the host and the last parts.
Search terms go at the end of line 1 and are kept when the URL is cut; the fetch result
doesn't count its matches, so line 2 counts lines.

### web_search

```
● Web search · "textual command palette providers"
╰ 1.4s · 8 results

● Web search · "kiro cli changelog ACP tool_call rawInput MCP deferred tools"
╰ 2.7s · no results
```

### brain_search

```
● Brain search · "tui sidebar"
╰ 108ms · 10 results
```

### skill

```
● Skill · notion
╰ 23ms · 316 lines

● Skill · build-it · references/plan-template.md, references/review.md
╰ 41ms · 2 references

● Skill · notion
╰ 2ms · already loaded
```

### question

```
? Question · What kind of demonstration would you prefer?
╰ waiting for you

● Question · What kind of demonstration would you prefer?
╰ → A coding choice · 15.0s

● Question · What kind of demonstration would you prefer?
╰ dismissed · 15.0s
```

The answer goes on line 2 in place of metrics, before the duration.

### task

```
⠋ Task · 2 × archie-worker
╰ 1 of 2 done
    ● archie-worker #0        61.1k     $1.3368 - Completed
    ⠋ archie-worker #1        56.8k     $1.2602 - Reading codex-rs/tui/src/exec_cell/render.rs

● Task · 4 × archie-worker
╰ 4 agents · 2m35s
    ● archie-worker #0 …

✕ Task · 2 × default
╰ cancelled
```

Subagent rows under the task stay as they are today.

### Other tools (plugins, MCP)

```
● notion_search · query="roadmap", limit=10
╰ 80ms · 1,204 chars
```

The fallback: the tool name, the result size and duration, and the first few scalar
inputs as `key=value`.

## Resolved

- Metrics are left-aligned after the duration, not in a right-aligned
  column (D12): a column leaves a wide gap on most rows and moves when the pane resizes.
