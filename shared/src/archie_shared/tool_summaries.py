"""UI summary formatters for tool calls.

Produces compact summaries with Rich markup for the TUI iteration block display.
Two phases per tool call:
- format_tool_pending: shown while tool is running (params only)
- format_tool_complete: shown after tool finishes (params + result metadata)

Shared so any presentation surface (TUI, web UI, session viewer) can derive
summaries from canonical event data. The client renders the markup directly.
"""

from archie_shared.markup import escape as _esc

ERROR = "#ff6d67"
SUCCESS = "#67c26d"


def _hi(text: str) -> str:
    """Highlight a key parameter — bold white."""
    return f"[bold]{_esc(text)}[/]"


def _dim(text: str) -> str:
    """Dim text for secondary info."""
    return f"[dim]{_esc(text)}[/]"


def _default(text: str) -> str:
    """Render a value that was NOT model-specified (a resolved default).

    Coloured distinctly (muted italic) so it's clear the model relied on the
    default rather than passing the value explicitly — handy for confirming
    which path/args are actually being used.
    """
    return f"[#676767 italic]{_esc(text)}[/]"


def _condense_lines(text: str, head: int = 3, tail: int = 3, threshold: int = 10) -> list[str]:
    """Return output lines, collapsing the middle when there are too many.

    <= `threshold` lines: returned as-is. Otherwise the first `head` and last
    `tail` lines are kept with a `… N lines hidden …` marker in between.
    """
    lines = text.rstrip("\n").split("\n")
    if len(lines) <= threshold:
        return lines
    hidden = len(lines) - head - tail
    return [*lines[:head], f"… {hidden} lines hidden …", *lines[-tail:]]


def _format_output_block(text: str, colour: str = "dim") -> str:
    """Render command/diff output as an indented, condensed multi-line block."""
    rendered = []
    for line in _condense_lines(text):
        if line.startswith("… ") and line.endswith(" …"):
            rendered.append(f"  [dim italic]{_esc(line)}[/]")
        else:
            rendered.append(f"  [{colour}]{_esc(line)}[/]")
    return "\n".join(rendered)


_DIFF_LINE_CAP = 30


def _format_diff_block(diff: str) -> str:
    """Render a unified diff in the nextgen style: line-numbered, coloured
    additions and deletions, stripped prefix chars, capped with an overflow marker.

    Line numbers are seeded from each `@@ -old +new @@` hunk header, so no
    pre/post file content is needed — the diff string carries the offsets.
    """
    lines = diff.split("\n")
    rendered: list[str] = []
    line_num_old = 0
    line_num_new = 0
    shown = 0

    for index, line in enumerate(lines):
        if shown >= _DIFF_LINE_CAP:
            remaining = sum(
                1
                for d in lines[index:]
                if d[:1] in ("+", "-", " ") and not d.startswith(("+++", "---"))
            )
            if remaining:
                rendered.append(f"  [dim italic]… {remaining} more changed lines[/]")
            break

        if line.startswith("@@"):
            try:
                parts = line.split()
                line_num_old = int(parts[1].split(",")[0].lstrip("-")) - 1
                line_num_new = int(parts[2].split(",")[0].lstrip("+")) - 1
            except (IndexError, ValueError):
                pass
            continue
        if line.startswith(("+++", "---")):
            continue

        content = _esc(line[1:])
        if line.startswith("-"):
            line_num_old += 1
            rendered.append(f"  [{ERROR}]{line_num_old:>4}- {content}[/]")
            shown += 1
        elif line.startswith("+"):
            line_num_new += 1
            rendered.append(f"  [{SUCCESS}]{line_num_new:>4}+ {content}[/]")
            shown += 1
        elif line.startswith(" "):
            line_num_old += 1
            line_num_new += 1
            rendered.append(f"  [dim]{line_num_new:>4}   {content}[/]")
            shown += 1

    return "\n".join(rendered)


def call_description(name: str, tool_input: dict) -> str:
    """The model's ``description`` of a shell or exec call, on one line (plan 086).

    Summaries show it in place of the command or source. Returns ``""`` for other tools
    and when the input has no usable description (absent, blank, not a string), so
    callers fall back to the command.
    """
    if name not in ("shell", "exec"):
        return ""
    value = tool_input.get("description")
    return " ".join(value.split()) if isinstance(value, str) else ""


def format_tool_pending(name: str, input_dict: dict) -> str:
    """Produce the summary shown while the tool is running (Rich markup).

    Args:
        name: Tool name (e.g. 'read', 'grep', 'shell', 'exec').
        input_dict: The tool_use input parameters.

    Returns:
        Rich markup string for the pending state.
    """
    match name:
        case "read":
            path = input_dict.get("path", "")
            offset = input_dict.get("offset")
            limit = input_dict.get("limit")
            if offset and limit:
                return f"Read {_hi(path)} {_dim(f'(L{offset}–{offset + limit - 1})')}"
            elif offset:
                return f"Read {_hi(path)} {_dim(f'(L{offset}–?)')}"
            return f"Read {_hi(path)} {_default('(all lines)')}"

        case "write":
            path = input_dict.get("path", "")
            return f"Write {_hi(path)}"

        case "edit":
            path = input_dict.get("path", "")
            return f"Edit {_hi(path)}"

        case "glob":
            pattern = input_dict.get("pattern", "")
            path = input_dict.get("path")
            root = _hi(path.rstrip("/")) if path else _default("/workspace")
            return f"Glob {root}/{_hi(pattern)}"

        case "grep":
            pattern = input_dict.get("pattern", "")
            include = input_dict.get("include", "")
            path = input_dict.get("path")
            root = _hi(path.rstrip("/")) if path else _default("/workspace")
            target = f"{root}/{_hi(include)}" if include else root
            return f"Grep {_hi(pattern)} in {target}"

        case "shell":
            command = call_description(name, input_dict) or input_dict.get("command", "")
            return f"Shell {_hi(command)}"

        case "code":
            path = input_dict.get("path")
            root = _hi(path) if path else _default("/workspace")
            name_param = input_dict.get("name", "")
            if name_param:
                return f"Code search {_hi(name_param)} in {root}"
            return f"Code {root}"

        case "web_fetch":
            url = input_dict.get("url", "")
            mode = input_dict.get("mode")
            mode_tag = _hi(mode) if mode else _default("selective")
            return f"Fetch {_dim(url)} {mode_tag}"

        case "web_search":
            query = input_dict.get("query", "")
            return f"Web search {_hi(query)}"

        case "brain_search":
            query = input_dict.get("query", "")
            limit = input_dict.get("limit")
            limit_text = str(limit) if limit is not None else "10"
            return f"Brain search {_hi(query)} {_dim(f'(limit {limit_text})')}"

        case "exec":
            # For exec the TUI renders the raw source as a collapsible code block,
            # so the pending summary IS the source (not a Rich one-liner).
            return input_dict.get("source", "")

        case "subagent" | "task":
            tasks = input_dict.get("tasks", [])
            count = len(tasks) if isinstance(tasks, list) else 0
            return f"Subagent · {count} agent{'s' if count != 1 else ''}"

        case "question":
            return f"Question {_hi(str(input_dict.get('question', '')))}"

        case "skill":
            skill_name = input_dict.get("name", "")
            file = input_dict.get("file")
            if file:
                return f"Skill {_hi(skill_name + '/' + file)}"
            return f"Skill {_hi(skill_name)}"

        case _:
            return _esc(name, tag_follows=False)


# Result text of the agent's ``question`` tool; archie_agent.question writes these.
QUESTION_SELECTED_PREFIX = "User selected option "
QUESTION_ANSWERED_PREFIX = "User answered: "
QUESTION_DISMISSED_RESULT = (
    "User dismissed the question without answering. Do not assume an answer."
)


def _question_answer(result: str) -> str:
    """The user's answer from a ``question`` tool result, as Rich markup."""
    if result.startswith(QUESTION_SELECTED_PREFIX):
        _, _, label = result.partition(": ")
        return f"→ {_hi(label)}"
    if result.startswith(QUESTION_ANSWERED_PREFIX):
        return f"→ {_hi(result.removeprefix(QUESTION_ANSWERED_PREFIX))}"
    if result == QUESTION_DISMISSED_RESULT:
        return _dim("(dismissed)")
    return _dim(f"({len(result)} chars)")


def format_tool_activity(name: str, input_dict: dict) -> str:
    """Produce a compact one-line activity label for any tool."""
    if name == "exec":
        description = call_description(name, input_dict)
        if description:
            return f"Exec {_hi(description)}"
        source = input_dict.get("source", "")
        line_count = len(source.splitlines())
        return f"Exec ({line_count} lines)"
    return format_tool_pending(name, input_dict)


def _format_tool_complete(name: str, input_dict: dict, result: str, is_error: bool) -> str:
    """Produce the completed summary with result metadata (Rich markup).

    Args:
        name: Tool name.
        input_dict: The tool_use input parameters.
        result: The tool result content string.
        is_error: Whether the tool call failed.

    Returns:
        Rich markup string for the completed state.
    """
    if is_error:
        first_line = result.splitlines()[0] if result.splitlines() else ""
        if name == "shell":
            command = call_description(name, input_dict) or input_dict.get("command", "")
            line_count = len(result.splitlines())
            status = first_line
            if first_line.startswith("[exit:"):
                try:
                    exit_code = int(first_line.removeprefix("[exit:").removesuffix("]").strip())
                    status = f"\\[exit: {exit_code}]"
                except ValueError:
                    status = _esc(first_line[:80])
            else:
                status = _esc(first_line[:80])
            header = f"Shell {_hi(command)} — [{ERROR}]{status}[/] {_dim(f'({line_count} lines)')}"
            body_text = "\n".join(result.splitlines()[1:]).strip("\n")
            body = _format_output_block(body_text, colour="red") if body_text else ""
            return f"{header}\n{body}" if body else header
        error_msg = first_line[:80]
        base = format_tool_pending(name, input_dict)
        return f"{base} — [{ERROR}]{_esc(error_msg)}[/]"

    match name:
        case "read":
            path = input_dict.get("path", "")
            # Parse total lines from header "File: ... (N lines)"
            total = ""
            for line in result.split("\n")[:3]:
                if "lines)" in line:
                    try:
                        total = line.split("(")[1].split(" lines")[0]
                    except (IndexError, ValueError):
                        pass
                    break
            if total:
                return f"Read {_hi(path)} {_dim(f'({total} lines)')}"
            return f"Read {_hi(path)}"

        case "write":
            path = input_dict.get("path", "")
            # Result is "Written: path (N lines)"
            try:
                line_count = result.split("(")[1].split(" lines")[0]
                return f"Write {_hi(path)} {_dim(f'({line_count} lines)')}"
            except (IndexError, ValueError):
                return f"Write {_hi(path)}"

        case "edit":
            path = input_dict.get("path", "")
            # Count diff lines
            added = result.count("\n+") - result.count("\n+++")
            removed = result.count("\n-") - result.count("\n---")
            header = (
                f"Edit {_hi(path)} {_dim('(' + ', '.join([p for p in (f'+{added}' if added else '', f'-{removed}' if removed else '') if p]) + ')')}"
                if (added or removed)
                else f"Edit {_hi(path)}"
            )
            diff_body = _format_diff_block(result)
            return f"{header}\n{diff_body}" if diff_body else header

        case "glob":
            pattern = input_dict.get("pattern", "")
            path = input_dict.get("path")
            root = _hi(path.rstrip("/")) if path else _default("/workspace")
            target = f"{root}/{_hi(pattern)}"
            # First line is header "N files, most recent first"
            first_line = result.split("\n")[0] if result else ""
            try:
                count = int(first_line.split()[0])
            except (IndexError, ValueError):
                count = 0
            if "No files found" in result:
                return f"Glob {target} {_dim('(no files)')}"
            return f"Glob {target} {_dim(f'({count} files)')}"

        case "grep":
            pattern = input_dict.get("pattern", "")
            include = input_dict.get("include", "")
            path = input_dict.get("path")
            root = _hi(path.rstrip("/")) if path else _default("/workspace")
            target = f"{root}/{_hi(include)}" if include else root
            if "No matches found" in result:
                return f"Grep {_hi(pattern)} in {target} {_dim('(no matches)')}"
            # Count matches (lines with |) and files (lines ending with :)
            match_count = sum(1 for x in result.split("\n") if "|" in x[:8])
            file_count = sum(
                1 for x in result.split("\n") if x.rstrip().endswith(":") and not x.startswith(" ")
            )
            return (
                f"Grep {_hi(pattern)} in {target} {_dim(f'({match_count} in {file_count} files)')}"
            )

        case "shell":
            command = call_description(name, input_dict) or input_dict.get("command", "")
            # Parse exit code from "[exit: N]"
            exit_code = None
            first_line = result.splitlines()[0] if result.splitlines() else ""
            if first_line.startswith("[exit:"):
                try:
                    exit_code = int(first_line.removeprefix("[exit:").removesuffix("]").strip())
                except ValueError:
                    pass
            if exit_code is not None and exit_code != 0:
                header = f"Shell {_hi(command)} {_dim(f'(exit {exit_code})')}"
                body_text = "\n".join(
                    ln for ln in result.split("\n") if not ln.startswith("[exit:")
                ).strip("\n")
                body = _format_output_block(body_text, colour="red") if body_text else ""
                return f"{header}\n{body}" if body else header
            return f"Shell {_hi(command)} {_dim(f'({len(result.splitlines())} lines)')}"

        case "code":
            path = input_dict.get("path")
            root = _hi(path) if path else _default("/workspace")
            name_param = input_dict.get("name", "")
            if "No symbols found" in result:
                if name_param:
                    return f"Code search {_hi(name_param)} in {root} {_dim('(no results)')}"
                return f"Code {root} {_dim('(no symbols)')}"
            # Count symbol lines. Overview mode lines end with "[{kind}, line N-M]";
            # search mode lines look like "{path}:N-M — {signature}".
            symbol_lines = [
                x
                for x in result.split("\n")
                if x.strip()
                and (("[" in x and "line " in x) or " — " in x)
                and not x.startswith(("Showing ", "…", "No symbols"))
            ]
            count = len(symbol_lines)
            if name_param:
                return f"Code search {_hi(name_param)} in {root} {_dim(f'({count} symbols)')}"
            return f"Code {root} {_dim(f'({count} symbols)')}"

        case "web_fetch":
            url = input_dict.get("url", "")
            line_count = len(result.splitlines())
            return f"Fetch {_dim(url)} {_dim(f'({line_count} lines)')}"

        case "web_search":
            query = input_dict.get("query", "")
            if "No results found" in result:
                return f"Web search {_hi(query)} {_dim('(no results)')}"
            # Count result blocks (separated by double newlines)
            count = len([b for b in result.split("\n\n") if b.strip()])
            return f"Web search {_hi(query)} {_dim(f'({count} results)')}"

        case "brain_search":
            query = input_dict.get("query", "")
            try:
                import json

                count = len(json.loads(result))
            except (json.JSONDecodeError, TypeError):
                count = 0
            return f"Brain search {_hi(query)} {_dim(f'({count} results)')}"

        case "exec":
            # Exec rows show their source preview from archie_shared.transcript.tool_headline
            return "Exec"

        case "subagent" | "task":
            tasks = input_dict.get("tasks", [])
            count = len(tasks) if isinstance(tasks, list) else 0
            return f"Subagent · {count} agent{'s' if count != 1 else ''}"

        case "question":
            return f"Question {_hi(str(input_dict.get('question', '')))} {_question_answer(result)}"

        case "skill":
            skill_name = input_dict.get("name", "")
            references = input_dict.get("references")
            target = skill_name
            if isinstance(references, list) and references:
                target += "/" + ", ".join(str(reference) for reference in references)
            if "already available in earlier tool results" in result:
                return f"Skill {_hi(target)} {_dim('(already loaded)')}"
            size = len(result.encode("utf-8"))
            return f"Skill {_hi(target)} {_dim(f'({size} bytes)')}"

        case _:
            size = len(result)
            return f"{_esc(name, tag_follows=False)} {_dim(f'({size} chars)')}"


def format_tool_complete(
    name: str, input_dict: dict, result: str, is_error: bool, duration_ms: int = 0
) -> str:
    """Format a completed tool summary and append measured execution duration."""
    summary = _format_tool_complete(name, input_dict, result, is_error)
    if duration_ms <= 0 or not summary:
        return summary
    elapsed = f"{duration_ms / 1000:.1f}s" if duration_ms >= 1000 else f"{duration_ms}ms"
    lines = summary.split("\n", 1)
    first = lines[0]
    close = first.rfind(")")
    open_ = first.rfind("(", 0, close)
    if open_ >= 0 and close > open_:
        first = f"{first[:close]}, {elapsed}{first[close:]}"
    else:
        first += f" {_dim(f'({elapsed})')}"
    lines[0] = first
    return "\n".join(lines)
