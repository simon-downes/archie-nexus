"""Two-line tool rows: every example in plans/tui-tool-rows.md (084 D11, D12)."""

from __future__ import annotations

import json

import pytest
from archie_shared.tool_rows import (
    Span,
    display_path,
    elide_path,
    format_duration,
    format_elapsed,
    outcome,
    row_lines,
    row_text,
    strip_workspace,
    tool_row,
)
from archie_shared.tool_summaries import (
    QUESTION_DISMISSED_RESULT,
    QUESTION_SELECTED_PREFIX,
)
from archie_shared.transcript import SubagentNode, ToolNode


def _tool(
    name: str,
    tool_input: dict,
    result: str | None = None,
    *,
    error: bool = False,
    ms: int = 0,
    children: tuple[SubagentNode, ...] = (),
) -> ToolNode:
    """A call as the transcript model holds it once its ``tool_result`` landed."""
    node = ToolNode(id="tool-t", tool_use_id="t", name=name, input=tool_input)
    node.children = list(children)
    if result is not None:
        node.result = result
        node.status = "error" if error else "ok"
        node.duration_ms = ms
        node.result_lines = len(result.splitlines())
        node.result_bytes = len(result.encode())
    return node


def _lines(n: int, prefix: str = "line") -> str:
    return "\n".join(f"{prefix} {i}" for i in range(n))


def _check(tool: ToolNode, expected: str, *, cut: bool = False) -> None:
    """The row is ``expected``; ``cut`` lays it out exactly as wide as its widest line."""
    width = max(len(line) for line in expected.splitlines()) if cut else 200
    assert row_text(tool, width) == expected


# --- read ---------------------------------------------------------------------------


def test_read_whole_file_under_home():
    path = "/home/archie/.nexus/brain/projects/archie/nexus-roadmap/tui-sidebar.md"
    result = f"File: {path} (80 lines)\n\n" + _lines(80)
    _check(
        _tool("read", {"path": path}, result, ms=6),
        "● Read · ~/.nexus/brain/projects/archie/nexus-roadmap/tui-sidebar.md\n╰ 6ms · 80 lines",
    )


def test_read_a_range():
    path = "/workspace/archie-nexus/shared/src/archie_shared/transcript.py"
    result = (
        f"File: {path} (880 lines)\nShowing lines 120-260 of 880\n"
        "Use offset=261 to continue reading\n\n" + _lines(141)
    )
    _check(
        _tool("read", {"path": path, "offset": 120, "limit": 141}, result, ms=4),
        "● Read · archie-nexus/shared/src/archie_shared/transcript.py:120-260\n"
        "╰ 4ms · 141 of 880 lines",
    )


def test_read_an_image_shows_its_original_size():
    result = "Image: /tmp/proto/act.png (PNG, 1568x1061, resized from 1700x1150, 312000 bytes)"
    _check(
        _tool("read", {"path": "/tmp/proto/act.png"}, result, ms=9),
        "● Read · /tmp/proto/act.png\n╰ 9ms · image 1700×1150",
    )


def test_read_error_drops_the_class_and_the_repeated_target():
    result = "ToolFileNotFoundError: File not found: /tmp/proto/02-blocked.png"
    _check(
        _tool("read", {"path": "/tmp/proto/02-blocked.png"}, result, error=True, ms=6),
        "✕ Read · /tmp/proto/02-blocked.png\n╰ 6ms · File not found",
    )


def test_read_from_an_offset_to_the_end():
    result = "File: a.py (50 lines)\n\n" + _lines(11)
    _check(
        _tool("read", {"path": "a.py", "offset": 40}, result, ms=3),
        "● Read · a.py:40-50\n╰ 3ms · 11 of 50 lines",
    )


def test_running_read_shows_the_requested_range():
    _check(
        _tool("read", {"path": "/workspace/a.py", "offset": 10, "limit": 5}),
        "⠋ Read · a.py:10-14\n╰",
    )


# --- write and edit -------------------------------------------------------------------


def test_write_counts_the_content_lines():
    path = "/workspace/archie-nexus/cli/src/archie_cli/tui/prototype/__init__.py"
    _check(
        _tool("write", {"path": path, "content": _lines(8)}, f"Written: {path} (8 lines)", ms=8),
        "● Write · archie-nexus/cli/src/archie_cli/tui/prototype/__init__.py\n╰ 8ms · 8 lines",
    )


def test_edit_counts_added_and_removed_lines():
    path = "/workspace/archie-nexus/cli/src/archie_cli/tui/prototype/data.py"
    diff = "--- a/x\n+++ b/x\n@@ -1,3 +1,6 @@\n ctx\n-old\n+a\n+b\n+c\n+d\n ctx\n"
    tool = _tool("edit", {"path": path, "old": "old", "new": "a"}, diff, ms=7)
    _check(tool, "● Edit · archie-nexus/cli/src/archie_cli/tui/prototype/data.py\n╰ 7ms · +4 −1")
    # Green additions, red removals.
    assert tool_row(tool).metrics == [(Span("+4", "added"), Span(" "), Span("−1", "removed"))]


def test_edit_error():
    path = "/workspace/core/platform-services/waf/tests/main.tftest.hcl"
    _check(
        _tool("edit", {"path": path}, "ValueError: Text not found in file", error=True, ms=2),
        "✕ Edit · core/platform-services/waf/tests/main.tftest.hcl\n╰ 2ms · Text not found in file",
    )


# --- glob, grep, code -------------------------------------------------------------------


def test_glob_one_file():
    tool = _tool(
        "glob",
        {"pattern": "agent/src/archie_agent/**/shell*.py", "path": "/workspace/archie-nexus"},
        "1 files, most recent first\n\nagent/src/archie_agent/exec/tools/shell.py",
        ms=26,
    )
    _check(tool, "● Glob · agent/src/archie_agent/**/shell*.py in archie-nexus\n╰ 26ms · 1 file")


def test_glob_no_files():
    tool = _tool(
        "glob",
        {"pattern": "**/*.tcss", "path": "archie-nexus/orchestrator"},
        "No files found.",
        ms=12,
    )
    _check(tool, "● Glob · **/*.tcss in archie-nexus/orchestrator\n╰ 12ms · no files")


def test_glob_counts_every_file_when_the_list_is_capped():
    tool = _tool("glob", {"pattern": "*"}, "100 files shown of 340, most recent first.", ms=5)
    _check(tool, "● Glob · *\n╰ 5ms · 340 files")


def test_grep_matches_in_one_file():
    path = "/workspace/archie-nexus/shared/src/archie_shared/events.py"
    result = (
        "archie-nexus/shared/src/archie_shared/events.py:\n"
        "  10| class PendingQuestion(Struct):\n"
        "  20| class QuestionOption(Struct):\n"
        "  30| class QuestionOptionList(Struct):"
    )
    tool = _tool(
        "grep", {"pattern": "class (PendingQuestion|QuestionOption)", "path": path}, result, ms=14
    )
    _check(
        tool,
        '● Grep · "class (PendingQuestion|QuestionOption)" in archie-nexus/shared/src/archie_shared/events.py\n'
        "╰ 14ms · 3 matches in 1 file",
    )


def test_grep_with_an_include_glob():
    groups = []
    for n, count in enumerate((5, 4, 4, 4, 3, 3)):
        lines = "\n".join(f"  {i + 1}| render_tool_row()" for i in range(count))
        groups.append(f"cli/src/f{n}.py:\n{lines}")
    tool = _tool(
        "grep",
        {"pattern": "render_tool_row", "path": "archie-nexus/cli/src", "include": "*.py"},
        "\n\n".join(groups),
        ms=31,
    )
    _check(
        tool,
        '● Grep · "render_tool_row" in archie-nexus/cli/src · *.py\n╰ 31ms · 23 matches in 6 files',
    )


def test_grep_error_drops_the_repeated_path():
    root = "archie-nexus/orchestrator/src/archie_orchestrator/metrics"
    tool = _tool(
        "grep",
        {"pattern": "def default_index|def connect", "path": f"/workspace/{root}"},
        f"FileNotFoundError: Search path does not exist: /workspace/{root}",
        error=True,
        ms=9,
    )
    _check(
        tool,
        f'✕ Grep · "def default_index|def connect" in {root}\n╰ 9ms · Search path does not exist',
    )


def test_grep_no_matches():
    tool = _tool("grep", {"pattern": "zzz"}, "No matches found.", ms=4)
    _check(tool, '● Grep · "zzz"\n╰ 4ms · no matches')


def test_code_structure_counts_files():
    tool = _tool(
        "code", {"path": "archie-nexus/cli"}, "archie-nexus/cli/ (22 files, .py 20)\n src/", ms=16
    )
    _check(tool, "● Code · archie-nexus/cli\n╰ 16ms · 22 files")


def test_code_name_search_counts_symbols():
    result = "\n".join(
        f"cli/src/archie_cli/tui/m{i}.py:{i}-{i + 9} — class SessionList{i}:" for i in range(4)
    )
    tool = _tool("code", {"path": "archie-nexus/cli", "name": "SessionList"}, result, ms=9)
    _check(tool, '● Code · "SessionList" in archie-nexus/cli\n╰ 9ms · 4 symbols')


def test_code_file_outline_counts_symbols():
    result = "a.py (python, 40 lines)\nclass A [class, line 1-20]\n  def f(self) [method, line 2-5]"
    tool = _tool("code", {"path": "a.py"}, result, ms=3)
    _check(tool, "● Code · a.py\n╰ 3ms · 2 symbols")


def test_code_error_cuts_the_path_in_the_middle():
    path = "/workspace/archie-nexus/.git/build-it-worktrees/079-question-tool/shared/src/archie_shared/transcript"
    tool = _tool(
        "code", {"path": path}, f"FileNotFoundError: Path not found: {path}", error=True, ms=1
    )
    _check(
        tool,
        "✕ Code · archie-nexus/…/079-question-tool/shared/src/archie_shared/transcript\n"
        "╰ 1ms · Path not found",
        cut=True,
    )


# --- shell and exec --------------------------------------------------------------------


def test_shell_cut_keeps_the_working_directory():
    command = (
        "git status --short | head; git log --oneline -5; git branch --show-current; "
        "wc -l cli/src/archie_cli/tui/*.py"
    )
    tool = _tool(
        "shell",
        {"command": command, "cwd": "/workspace/archie-nexus"},
        "[exit: 0]\n" + _lines(45),
        ms=123,
    )
    _check(
        tool,
        "● Shell · $ git status --short | head; git log --oneline -5; git branch --show-cur… · in archie-nexus\n"
        "╰ 123ms · 45 lines",
        cut=True,
    )


def test_shell_strips_the_workspace_from_the_command():
    tool = _tool(
        "shell",
        {"command": "cd /workspace/archie-nexus && git log --oneline -3\necho done"},
        "[exit: 0]\na\nb\nc",
        ms=41,
    )
    _check(tool, "● Shell · $ cd archie-nexus && git log --oneline -3\n╰ 41ms · 3 lines")


def test_running_shell_shows_the_spinner_and_no_elapsed_time():
    tool = _tool(
        "shell",
        {"command": "scripts/dev test tests/test_tui_prototype.py", "cwd": "archie-nexus"},
    )
    assert tool_row(tool).glyph == "running"
    _check(tool, "⠋ Shell · $ scripts/dev test tests/test_tui_prototype.py · in archie-nexus\n╰")
    first, _ = row_lines(tool_row(tool), 80, spinner="⠙")
    assert first[0] == ("⠙", "glyph")


def test_failed_shell_shows_exit_code_and_last_output_line():
    tool = _tool(
        "shell",
        {
            "command": "scripts/dev test tests/test_tui_prototype.py",
            "cwd": "/workspace/archie-nexus",
        },
        "[exit: 1]\n" + _lines(30) + "\nFAILED tests/x.py::t\n1 failed, 10 passed in 8.91s\n",
        error=True,
        ms=9200,
    )
    _check(
        tool,
        "✕ Shell · $ scripts/dev test tests/test_tui_prototype.py · in archie-nexus\n"
        "╰ 9.2s · exit 1 · 1 failed, 10 passed in 8.91s",
    )


def test_failed_shell_is_failed_without_the_error_flag():
    tool = _tool("shell", {"command": "false"}, "[exit: 2]\nboom", ms=5)
    assert tool_row(tool).glyph == "error"
    _check(tool, "✕ Shell · $ false\n╰ 5ms · exit 2 · boom")


def test_shell_timeout():
    tool = _tool(
        "shell",
        {"command": "archie serve"},
        "$ archie serve\n[error: command timed out after 30s and was killed]",
        error=True,
        ms=30_012,
    )
    _check(tool, "✕ Shell · $ archie serve\n╰ timed out after 30s")


def test_shell_with_no_output_and_a_bad_working_directory():
    _check(
        _tool("shell", {"command": "true"}, "[exit: 0]", ms=3),
        "● Shell · $ true\n╰ 3ms · no output",
    )
    tool = _tool(
        "shell",
        {"command": "ls", "cwd": "/workspace/gone"},
        "ToolFileNotFoundError: Working directory not found: /workspace/gone",
        error=True,
        ms=1,
    )
    _check(tool, "✕ Shell · $ ls · in gone\n╰ 1ms · Working directory not found: gone")


def test_exec_counts_returned_lines_and_source_lines():
    tool = _tool("exec", {"source": _lines(9)}, "42", ms=273)
    _check(tool, "● Exec · python · 9 lines\n╰ 273ms · returned 1 line")


def test_exec_error_keeps_the_exception_class():
    result = "error: KeyError: 'team'\n\ntraceback:\nTraceback (most recent call last):\n  ..."
    tool = _tool("exec", {"source": _lines(14)}, result, error=True, ms=1100)
    _check(tool, "✕ Exec · python · 14 lines\n╰ 1.1s · KeyError: 'team'")


# --- shell and exec descriptions (086) --------------------------------------------------


def test_shell_description_replaces_the_command_and_keeps_the_directory():
    tool = _tool(
        "shell",
        {
            "description": "Run the CLI tests",
            "command": "scripts/dev test cli",
            "cwd": "/workspace/archie-nexus",
        },
        "[exit: 0]\na\nb\nc",
        ms=41,
    )
    _check(tool, "● Shell · Run the CLI tests · in archie-nexus\n╰ 41ms · 3 lines")


def test_exec_description_replaces_the_source_size():
    tool = _tool(
        "exec", {"description": "Count failed requests per host", "source": _lines(9)}, "42", ms=273
    )
    _check(tool, "● Exec · Count failed requests per host\n╰ 273ms · returned 1 line")


def test_running_and_failed_rows_show_the_description():
    running = _tool("shell", {"description": "Start the server", "command": "archie serve"})
    _check(running, "⠋ Shell · Start the server\n╰")
    failed = _tool(
        "shell", {"description": "Check it fails", "command": "false"}, "[exit: 2]\nboom", ms=5
    )
    _check(failed, "✕ Shell · Check it fails\n╰ 5ms · exit 2 · boom")


def test_description_is_one_line_and_shown_as_written():
    tool = _tool("shell", {"description": "Check  disk use\n  in /workspace", "command": "du"})
    _check(tool, "⠋ Shell · Check disk use in /workspace\n╰")


@pytest.mark.parametrize("description", ["", "   ", None, 3, ["x"]])
def test_unusable_description_falls_back(description):
    shell = _tool("shell", {"description": description, "command": "true"}, "[exit: 0]", ms=3)
    _check(shell, "● Shell · $ true\n╰ 3ms · no output")
    exec_tool = _tool("exec", {"description": description, "source": _lines(9)}, "42", ms=273)
    _check(exec_tool, "● Exec · python · 9 lines\n╰ 273ms · returned 1 line")


def test_long_description_is_cut_before_the_directory():
    tool = _tool(
        "shell",
        {"description": "Run every test in the repository", "command": "x", "cwd": "app"},
    )
    assert row_text(tool, 30).split("\n")[0] == "⠋ Shell · Run every … · in app"


# --- web, brain, skill -----------------------------------------------------------------

URL = "https://kubernetes-sigs.github.io/aws-load-balancer-controller/latest/guide/ingress/ingress_class/"


def test_fetch_counts_lines():
    tool = _tool("web_fetch", {"url": URL}, _lines(97), ms=229)
    _check(tool, f"● Fetch · {URL.removeprefix('https://')}\n╰ 229ms · 97 lines")


def test_fetch_with_search_terms_keeps_them_when_the_url_is_cut():
    tool = _tool(
        "web_fetch",
        {"url": URL, "search_terms": "loadBalancerAttributes"},
        _lines(41),
        ms=229,
    )
    _check(
        tool,
        '● Fetch · kubernetes-sigs.github.io/…/guide/ingress/ingress_class/ · "loadBalancerAttributes"\n'
        "╰ 229ms · 41 lines",
        cut=True,
    )


def test_fetch_error_cuts_the_url_in_the_middle():
    url = "https://cdn.paralect.com/files/nx7d2f9a0c4e4b1f8e/1791486821317-herdr-agents-sidebar.jpg"
    tool = _tool(
        "web_fetch",
        {"url": url},
        "ValueError: Non-text content type: image/jpeg",
        error=True,
        ms=204,
    )
    _check(
        tool,
        "✕ Fetch · cdn.paralect.com/…/1791486821317-herdr-agents-sidebar.jpg\n"
        "╰ 204ms · Non-text content type: image/jpeg",
        cut=True,
    )


def test_web_search_results_and_none():
    results = "\n\n".join(f"{i}. Title {i}\n   https://x/{i}\n   snippet" for i in range(1, 9))
    tool = _tool("web_search", {"query": "textual command palette providers"}, results, ms=1400)
    _check(tool, '● Web search · "textual command palette providers"\n╰ 1.4s · 8 results')
    query = "kiro cli changelog ACP tool_call rawInput MCP deferred tools"
    tool = _tool("web_search", {"query": query}, "No results found.", ms=2700)
    _check(tool, f'● Web search · "{query}"\n╰ 2.7s · no results')


def test_brain_search_counts_entries():
    result = json.dumps([{"path": f"e{i}.md"} for i in range(10)])
    tool = _tool("brain_search", {"query": "tui sidebar"}, result, ms=108)
    _check(tool, '● Brain search · "tui sidebar"\n╰ 108ms · 10 results')


def test_skill_body_references_and_already_loaded():
    _check(
        _tool("skill", {"name": "notion"}, _lines(316), ms=23),
        "● Skill · notion\n╰ 23ms · 316 lines",
    )
    refs = ["references/plan-template.md", "references/review.md"]
    _check(
        _tool("skill", {"name": "build-it", "references": refs}, "<reference>…", ms=41),
        "● Skill · build-it · references/plan-template.md, references/review.md\n"
        "╰ 41ms · 2 references",
    )
    already = "Skill 'notion' content is already available in earlier tool results. Use it."
    _check(
        _tool("skill", {"name": "notion"}, already, ms=2),
        "● Skill · notion\n╰ 2ms · already loaded",
    )


# --- question and subagent -------------------------------------------------------------

QUESTION = {"question": "What kind of demonstration would you prefer?", "options": []}


def test_question_waiting_answered_and_dismissed():
    waiting = _tool("question", QUESTION)
    assert tool_row(waiting).glyph == "waiting"
    _check(waiting, f"? Question · {QUESTION['question']}\n╰ waiting for you")
    answered = _tool(
        "question", QUESTION, f"{QUESTION_SELECTED_PREFIX}1: A coding choice", ms=15_000
    )
    _check(answered, f"● Question · {QUESTION['question']}\n╰ → A coding choice · 15.0s")
    dismissed = _tool("question", QUESTION, QUESTION_DISMISSED_RESULT, ms=15_000)
    _check(dismissed, f"● Question · {QUESTION['question']}\n╰ dismissed · 15.0s")


def _tasks(n: int, agent: str) -> dict:
    return {"tasks": [{"agent": agent, "prompt": f"p{i}"} for i in range(n)]}


# "task" is the name in logs written before the tool was renamed; both render the same.
LAUNCH_NAMES = pytest.mark.parametrize("name", ["subagent", "task"])


@LAUNCH_NAMES
def test_running_subagent_counts_finished_children(name):
    children = (
        SubagentNode(id="s0", scope="t", index=0, agent="archie-worker", status="complete"),
        SubagentNode(id="s1", scope="t", index=1, agent="archie-worker"),
    )
    tool = _tool(name, _tasks(2, "archie-worker"), children=children)
    _check(tool, "⠋ Subagent · 2 × archie-worker\n╰ 1 of 2 done")


@LAUNCH_NAMES
def test_finished_and_cancelled_subagents(name):
    _check(
        _tool(name, _tasks(4, "archie-worker"), "all done", ms=155_000),
        "● Subagent · 4 × archie-worker\n╰ 4 agents · 2m35s",
    )
    _check(
        _tool(name, _tasks(2, "default"), "cancelled", error=True, ms=900),
        "✕ Subagent · 2 × default\n╰ cancelled",
    )


def test_any_interrupted_call_shows_cancelled():
    _check(
        _tool("read", {"path": "a.py"}, "cancelled", error=True, ms=4),
        "✕ Read · a.py\n╰ cancelled",
    )


# --- live elapsed time (#130) --------------------------------------------------------------

START = 1_800_000_000.0


def _running(name: str = "shell", tool_input: dict | None = None, **kwargs) -> ToolNode:
    tool = _tool(name, tool_input or {"command": "make"}, **kwargs)
    tool.started_at = START
    return tool


@pytest.mark.parametrize(
    ("seconds", "line_two"),
    [(0, "╰"), (1.9, "╰"), (2, "╰ 2s"), (12.4, "╰ 12s"), (155, "╰ 2m35s")],
)
def test_a_running_call_shows_its_elapsed_time_after_two_seconds(seconds, line_two):
    assert row_text(_running(), now=START + seconds) == f"⠋ Shell · $ make\n{line_two}"


def test_no_live_time_without_a_clock_a_start_or_while_a_question_waits():
    assert row_text(_running()) == "⠋ Shell · $ make\n╰"
    assert row_text(_tool("shell", {"command": "make"}), now=START + 30) == "⠋ Shell · $ make\n╰"
    waiting = _running("question", QUESTION)
    assert row_text(waiting, now=START + 30).endswith("\n╰ waiting for you")
    assert tool_row(waiting).started_at is None


def test_a_start_in_the_future_shows_no_time():
    assert row_text(_running(), now=START - 50) == "⠋ Shell · $ make\n╰"


def test_a_finished_call_shows_its_duration_not_the_clock():
    tool = _running("shell", {"command": "true"}, result="[exit: 0]", ms=3)
    assert row_text(tool, now=START + 100) == "● Shell · $ true\n╰ 3ms · no output"
    assert tool_row(tool).started_at is None


def test_a_running_task_puts_its_progress_before_the_time():
    children = (
        SubagentNode(id="s0", scope="t", index=0, agent="archie-worker", status="complete"),
        SubagentNode(id="s1", scope="t", index=1, agent="archie-worker"),
    )
    tool = _running("subagent", _tasks(2, "archie-worker"), children=children)
    assert row_text(tool, now=START + 12) == "⠋ Subagent · 2 × archie-worker\n╰ 1 of 2 done · 12s"


def test_outcome_marks_where_a_live_time_goes():
    kinds = [item.kind for item in outcome(tool_row(_running()), live=True)]
    assert kinds == ["live"]
    children = (SubagentNode(id="s0", scope="t", index=0, agent="w"),)
    task = _running("subagent", _tasks(1, "w"), children=children)
    assert [item.kind for item in outcome(tool_row(task), live=True)] == ["metric", "live"]
    # Without live, or once the duration shows, there is no marker.
    assert outcome(tool_row(_running())) == []
    assert [item.kind for item in outcome(tool_row(_running(), START + 5), live=True)] == [
        "duration"
    ]


@pytest.mark.parametrize(
    ("seconds", "text"), [(0, "0s"), (12.9, "12s"), (59.99, "59s"), (60, "1m00s"), (155, "2m35s")]
)
def test_format_elapsed(seconds: float, text: str):
    assert format_elapsed(seconds) == text


# --- other tools (plugins, MCP) -----------------------------------------------------------


def test_other_tools_show_scalar_inputs_and_result_size():
    tool = _tool(
        "notion_search",
        {"query": "roadmap", "limit": 10, "filter": {"a": 1}, "sort": "recent", "x": 1},
        "x" * 1204,
        ms=80,
    )
    _check(tool, '● notion_search · query="roadmap", limit=10, sort="recent"\n╰ 80ms · 1,204 chars')


def test_an_orphan_result_is_a_generic_tool():
    _check(_tool("tool", {}, "ok", ms=2), "● Tool\n╰ 2ms · 2 chars")


# --- slow and large calls (#130) -----------------------------------------------------------


def _tones(parts) -> list[str]:
    return [span.tone for metric in parts.metrics for span in metric]


@pytest.mark.parametrize(
    ("ms", "tone"), [(9_999, "muted"), (10_000, "warning"), (155_000, "warning")]
)
def test_a_slow_call_has_its_duration_in_warning(ms, tone):
    parts = tool_row(_tool("shell", {"command": "make"}, "[exit: 0]\nok", ms=ms))
    assert parts.duration_tone == tone
    _, second = row_lines(parts, 80)
    assert second[1] == (format_duration(ms), tone)


def test_a_long_running_call_has_its_live_time_in_warning():
    assert tool_row(_running(), START + 9.9).duration_tone == "muted"
    assert tool_row(_running(), START + 10).duration_tone == "warning"


@pytest.mark.parametrize(
    ("tool", "tone"),
    [
        (_tool("read", {"path": "a.py"}, "File: a.py (499 lines)\n", ms=1), "muted"),
        (_tool("read", {"path": "a.py"}, "File: a.py (900 lines)\n", ms=1), "warning"),
        # A partial read counts the lines it returned, not the file's.
        (
            _tool(
                "read", {"path": "a.py"}, "File: a.py (900 lines)\nShowing lines 1-141 of 900", ms=1
            ),
            "muted",
        ),
        (
            _tool(
                "read", {"path": "a.py"}, "File: a.py (900 lines)\nShowing lines 1-500 of 900", ms=1
            ),
            "warning",
        ),
        (_tool("write", {"path": "a", "content": _lines(600)}, "Written", ms=1), "warning"),
        (_tool("shell", {"command": "x"}, "[exit: 0]\n" + _lines(500), ms=1), "warning"),
        (_tool("exec", {"source": "x"}, _lines(700), ms=1), "warning"),
        (_tool("web_fetch", {"url": URL}, _lines(800), ms=1), "warning"),
        (_tool("skill", {"name": "notion"}, _lines(520), ms=1), "warning"),
        (_tool("notion_search", {}, "x" * 49_999, ms=1), "muted"),
        (_tool("notion_search", {}, "x" * 50_000, ms=1), "warning"),
    ],
)
def test_a_large_result_has_its_size_in_warning(tool, tone):
    assert _tones(tool_row(tool)) == [tone]


def test_counts_that_are_not_sizes_are_never_tinted():
    result = "a.py:\n" + "\n".join(f"  {i}| x" for i in range(900))
    grep = _tool("grep", {"pattern": "x"}, result, ms=1)
    glob = _tool("glob", {"pattern": "*"}, "100 files shown of 9000, most recent first.", ms=1)
    assert _tones(tool_row(grep)) == ["muted"]
    assert _tones(tool_row(glob)) == ["muted"]


# --- layout and helpers ------------------------------------------------------------------


def test_every_row_is_two_lines_at_any_width():
    tool = _tool(
        "shell",
        {"command": "x" * 300, "cwd": "/workspace/archie-nexus"},
        "[exit: 1]\n" + "y" * 300,
        ms=5,
    )
    for width in (1, 5, 20, 60, 400):
        first, second = row_text(tool, width).split("\n")
        assert len(first) <= width and len(second) <= width


def test_line_two_is_cut_at_the_error():
    tool = _tool("shell", {"command": "make"}, "[exit: 2]\n" + "e" * 100, ms=5)
    second = row_text(tool, 40).split("\n")[1]
    assert second == "╰ 5ms · exit 2 · " + "e" * 22 + "…"
    assert len(second) == 40


def test_a_long_target_gives_way_and_the_label_stays():
    tool = _tool("read", {"path": "archie-nexus/cli/src/archie_cli/tui/prototype/data.py"})
    assert row_text(tool, 30).split("\n")[0] == "⠋ Read · …/data.py"


@pytest.mark.parametrize(
    ("ms", "text"),
    [(6, "6ms"), (999, "999ms"), (1_700, "1.7s"), (59_000, "59.0s"), (155_000, "2m35s")],
)
def test_format_duration(ms: int, text: str):
    assert format_duration(ms) == text


def test_strip_workspace_matches_whole_components():
    assert (
        strip_workspace("cd /workspace/archie-nexus && ls /workspace") == "cd archie-nexus && ls ."
    )
    assert (
        strip_workspace("/srv/workspace/x and /workspaces/y")
        == "/srv/workspace/x and /workspaces/y"
    )


def test_display_path():
    assert display_path("/workspace") == ""
    assert display_path("/workspace/") == ""
    assert display_path("/workspace/archie-nexus/cli/") == "archie-nexus/cli"
    assert display_path("/home/archie/.nexus/x.md") == "~/.nexus/x.md"
    assert display_path("/home/archie") == "~"
    assert display_path("/tmp/a") == "/tmp/a"
    assert display_path(None) == ""


def test_elide_path_keeps_the_file_name():
    path = "archie-nexus/cli/src/archie_cli/tui/prototype/data.py"
    assert elide_path(path, 100) == path
    assert elide_path(path, 32) == "archie-nexus/…/prototype/data.py"
    assert elide_path(path, 12) == "…/data.py"
    assert elide_path(path, 6) == "ar….py"
    assert len(elide_path(path, 6)) == 6
