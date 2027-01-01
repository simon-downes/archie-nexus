"""Message widgets for the conversation transcript.

``transcript_view.TranscriptView`` mounts these as rows. Each message type has
its own styling:
- UserMessage: the text beside a purple left bar, no header
- AssistantMessage: rendered Markdown, no header, lined up with the tool rows
- StreamingMessage: Markdown that updates live during generation
- ReasoningMessage: dim "Thinking" block, collapsed to its latest paragraph
- ErrorMessage: red styling for agent/server errors (recorded in the session)
- ClientErrorMessage: warning styling for client/transport errors (local only,
  NOT recorded in the session log)

The streaming flow:
1. When the model starts generating, a StreamingMessage row is mounted
2. Text fragments are written to a MarkdownStream as they arrive
3. When generation completes, the stream is flushed and the final text rendered

The activity line under the transcript (``pane.ActivityLine``) says when a reply is
streaming, so messages carry no header or spinner.
"""

import asyncio
import re

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Markdown, Static

from archie_cli.tui import theme


class TurnStatus(Static):
    """Muted client-only summary of one completed turn."""

    DEFAULT_CSS = """
    TurnStatus {
        margin: 1 0;
        padding: 0 2;
        height: auto;
    }
    """

    def __init__(
        self,
        duration_s: float,
        input_tokens: int,
        cache_read: int,
        cache_write: int,
        output_tokens: int,
        cost: float,
        credits: float | None = None,
    ) -> None:
        super().__init__()
        self._duration_s = duration_s
        self._input_tokens = input_tokens
        self._cache_read = cache_read
        self._cache_write = cache_write
        self._output_tokens = output_tokens
        self._cost = cost
        self._credits = credits

    def compose(self) -> ComposeResult:
        duration = f"{self._duration_s:.0f}s"
        input_tokens = " / ".join(
            _fmt_tokens(n) for n in (self._input_tokens, self._cache_read, self._cache_write)
        )
        output_tokens = _fmt_tokens(self._output_tokens)
        cost = format_cost(self._cost, self._credits)
        yield Static(
            Text.from_markup(
                f"[{theme.MUTED}]▸ Time: {duration} | In: {input_tokens}  Out: {output_tokens} │ {cost}[/]"
            )
        )


def format_cost(cost_usd: float, credits: float | None = None) -> str:
    """Format a USD cost, followed by Kiro credits when the requests reported them."""
    label = f"${cost_usd:.4f}"
    if credits is not None:
        label += f" · {credits:.2f} credits"
    return label


def _fmt_tokens(value: int) -> str:
    return f"{value / 1000:.1f}K" if value >= 1000 else str(value)


class UserMessage(Static):
    """A user message: its text beside a purple left bar, with no header."""

    can_focus = True

    DEFAULT_CSS = """
    UserMessage {
        margin: 1 0;
        padding: 1 2;
    }
    """

    def __init__(self, content: str) -> None:
        self._content = content
        super().__init__()

    def compose(self) -> ComposeResult:
        """The message text (the bar is the widget's left border)."""
        yield Static(Text(self._content))

    def get_copy_text(self) -> str:
        """Return the plain text content for clipboard copy."""
        return self._content


PROMPT_PREVIEW_LINES = 10
PROMPT_PREVIEW_CHARS = 1500  # also caps a long prompt written as a few huge lines


def prompt_preview(prompt: str) -> tuple[str, int]:
    """Return (collapsed text, lines hidden) for a subagent prompt.

    The preview keeps the first :data:`PROMPT_PREVIEW_LINES` lines, cut at
    :data:`PROMPT_PREVIEW_CHARS` characters. The hidden count includes the line the
    character cap cuts into, so "+N lines" is never zero for a truncated prompt.
    """
    lines = prompt.rstrip("\n").split("\n")
    shown: list[str] = []
    used = 0
    cut = False
    for line in lines[:PROMPT_PREVIEW_LINES]:
        if used + len(line) > PROMPT_PREVIEW_CHARS:
            shown.append(line[: max(0, PROMPT_PREVIEW_CHARS - used)] + "…")
            cut = True
            break
        shown.append(line)
        used += len(line) + 1
    hidden = len(lines) - len(shown) + (1 if cut else 0)
    return "\n".join(shown), hidden


class PromptToggle(Static):
    """The "… +N lines" line under a collapsed prompt. Clicking it toggles the prompt."""

    DEFAULT_CSS = """
    PromptToggle {
        height: 1;
        color: $text-muted;
        text-style: italic;
    }
    PromptToggle:hover {
        background: $boost;
    }
    """

    def on_click(self, event) -> None:
        event.stop()
        prompt = next((a for a in self.ancestors if isinstance(a, PromptMessage)), None)
        if prompt is not None:
            prompt.toggle()


class PromptMessage(Widget):
    """The task prompt a subagent was launched with, collapsed when it is long.

    Only the toggle line expands or collapses it, so dragging over the prompt text
    selects it without toggling. Copy (ctrl+c on the focused block) takes the full
    prompt either way.
    """

    can_focus = True

    DEFAULT_CSS = """
    PromptMessage {
        margin: 1 0;
        padding: 1 2;
        height: auto;
    }
    PromptMessage > Static {
        height: auto;
    }
    """

    def __init__(self, prompt: str) -> None:
        super().__init__()
        self._prompt = prompt.rstrip("\n")
        self._preview, self._hidden = prompt_preview(self._prompt)
        self.expanded = False

    def _body(self) -> Text:
        text = Text()
        text.append("▶ Prompt\n", style=Style(color=theme.SECONDARY, bold=True))
        text.append(self._prompt if self.expanded else self._preview)
        return text

    def _toggle_label(self) -> str:
        if self.expanded:
            return "▲ collapse"
        noun = "line" if self._hidden == 1 else "lines"
        return f"… +{self._hidden} {noun} (click to expand)"

    def compose(self) -> ComposeResult:
        yield Static(self._body(), classes="prompt-body")
        if self._hidden:
            yield PromptToggle(self._toggle_label(), classes="prompt-toggle")

    def toggle(self) -> None:
        """Switch between the preview and the full prompt."""
        self.expanded = not self.expanded
        self.query_one(".prompt-body", Static).update(self._body())
        self.query_one(PromptToggle).update(self._toggle_label())

    def get_copy_text(self) -> str:
        """Return the full prompt for clipboard copy, collapsed or not."""
        return self._prompt


_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")


def reasoning_paragraphs(text: str) -> list[str]:
    """Split reasoning text into its non-empty paragraphs (separated by blank lines)."""
    return [p.strip("\n") for p in _PARAGRAPH_BREAK.split(text) if p.strip()]


class ReasoningToggle(Static):
    """The line under a reasoning block. Clicking it expands or collapses the block."""

    DEFAULT_CSS = """
    ReasoningToggle {
        height: 1;
        color: $text-muted;
        text-style: italic;
    }
    ReasoningToggle:hover {
        background: $boost;
    }
    """

    def on_click(self, event) -> None:
        event.stop()
        block = next((a for a in self.ancestors if isinstance(a, ReasoningMessage)), None)
        if block is not None:
            block.toggle()


class ReasoningMessage(Widget):
    """The model's reasoning for one block, dim and collapsed to its latest paragraph.

    Collapsed, it shows the last non-empty paragraph in full, so the preview follows
    the stream as new paragraphs arrive. The toggle line appears only when there is
    more than one paragraph, and only it expands or collapses the block, so dragging
    over the text selects it without toggling. Copy takes the full text either way.
    While the block streams, ``append_text`` adds to it.
    """

    can_focus = True

    DEFAULT_CSS = """
    ReasoningMessage {
        margin: 1 0;
        padding: 0 2;
        height: auto;
        color: $text-muted;
    }
    ReasoningMessage > Static {
        height: auto;
    }
    """

    def __init__(self, text: str = "", *, interrupted: bool = False) -> None:
        super().__init__()
        self.text = text
        self.interrupted = interrupted
        self.expanded = False

    def _body(self) -> Text:
        text = Text(style=theme.MUTED)
        header = "∴ Thinking" + (" (interrupted)" if self.interrupted else "")
        text.append(header, style=Style(color=theme.MUTED, italic=True))
        paragraphs = reasoning_paragraphs(self.text)
        if self.expanded:
            body = self.text.strip("\n")
        else:
            body = paragraphs[-1] if paragraphs else ""
        if body:
            text.append("\n" + body)
        return text

    def _toggle_label(self) -> str:
        if self.expanded:
            return "▲ collapse"
        earlier = len(reasoning_paragraphs(self.text)) - 1
        noun = "paragraph" if earlier == 1 else "paragraphs"
        return f"… +{earlier} earlier {noun} (click to expand)"

    def _has_more(self) -> bool:
        return len(reasoning_paragraphs(self.text)) > 1

    def compose(self) -> ComposeResult:
        yield Static(self._body(), classes="reasoning-body")
        toggle = ReasoningToggle(self._toggle_label(), classes="reasoning-toggle")
        toggle.display = self._has_more()
        yield toggle

    def _redraw(self) -> None:
        try:
            self.query_one(".reasoning-body", Static).update(self._body())
            toggle = self.query_one(ReasoningToggle)
            toggle.update(self._toggle_label())
            toggle.display = self._has_more()
        except NoMatches:
            pass  # not composed yet; compose renders the current state

    def toggle(self) -> None:
        """Switch between the latest paragraph and the full text."""
        self.expanded = not self.expanded
        self._redraw()

    def append_text(self, chunk: str) -> None:
        """Append streamed reasoning text."""
        self.text += chunk
        self._redraw()

    def update_text(self, text: str, *, interrupted: bool = False) -> None:
        """Replace the text, keeping the expanded state (a stream became final)."""
        self.text = text
        self.interrupted = interrupted
        self._redraw()

    def get_copy_text(self) -> str:
        """Return the full reasoning text for clipboard copy, collapsed or not."""
        return self.text


class AssistantMessage(Widget):
    """A finalised assistant message with full Markdown rendering and no header.

    Its transparent left border lines the text up with the tool rows.
    """

    can_focus = True

    DEFAULT_CSS = """
    AssistantMessage {
        margin: 1 0;
        padding: 0 2;
        height: auto;
    }
    AssistantMessage > Markdown {
        margin: 0;
        padding: 0;
        height: auto;
    }
    AssistantMessage > Markdown > MarkdownFence {
        background: #252535;
    }
    """

    def __init__(self, content: str = "") -> None:
        super().__init__()
        self._content = content

    def compose(self) -> ComposeResult:
        """The reply as Markdown."""
        yield Markdown(self._content)

    def get_copy_text(self) -> str:
        """Return the markdown source text for clipboard copy."""
        return self._content

    def update_content(self, content: str) -> None:
        """Update the markdown content after initial render."""
        self._content = content
        try:
            md = self.query_one(Markdown)
            md.update(content)
        except Exception:  # noqa: BLE001 — widget may not be mounted yet
            pass


class StreamingMessage(Widget):
    """A message that's actively being streamed from the model.

    Text fragments are written to a ``MarkdownStream``, which appends them to the
    Markdown document and re-parses only its last block, so the cost of a tick
    does not grow with the length of the reply.
    """

    DEFAULT_CSS = """
    StreamingMessage {
        margin: 1 0;
        padding: 0 2;
        height: auto;
    }
    StreamingMessage > Markdown {
        margin: 0;
        padding: 0;
        height: auto;
    }
    StreamingMessage > Markdown > MarkdownFence {
        background: #252535;
    }
    """

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self.text = text
        self._written = 0  # length of ``text`` already in the Markdown document
        self._wake = asyncio.Event()
        self._finished = False

    def compose(self) -> ComposeResult:
        """The reply so far as Markdown (the activity line says it is streaming)."""
        # Start empty and write the text so far through the stream: a Markdown
        # built with text records its last parsed line past a trailing blank line,
        # and the first ``append`` would then overwrite the last block.
        yield Markdown("", classes="content")

    def on_mount(self) -> None:
        self._wake.set()  # write the text so far
        self.run_worker(self._feed(), group="markdown-stream", exit_on_error=False)

    async def _feed(self) -> None:
        """Write new text to the Markdown stream until ``finish``."""
        markdown = self.query_one(Markdown)
        stream = Markdown.get_stream(markdown)
        try:
            while True:
                await self._wake.wait()
                self._wake.clear()
                chunk = self.text[self._written :]
                self._written = len(self.text)
                await stream.write(chunk)
                if self._finished:
                    break
        finally:
            await stream.stop()
        final = self.text.rstrip("\n")
        if markdown.source.rstrip("\n") != final:
            await markdown.update(final)

    def append(self, chunk: str) -> None:
        """Append a text fragment; the stream renders it on its next pass."""
        self.text += chunk
        self._wake.set()

    def finish(self) -> None:
        """Flush the stream and render the final text."""
        self._finished = True
        self._wake.set()


class CancelledMessage(Static):
    """A compact cancellation status message."""

    DEFAULT_CSS = """
    CancelledMessage {
        padding: 1 2;
        margin: 1 0;
        color: $error;
    }
    """

    can_focus = True

    def __init__(self) -> None:
        super().__init__("Cancelled")

    def get_copy_text(self) -> str:
        """Return the cancellation text for clipboard copy."""
        return "Cancelled"


class ErrorMessage(Static):
    """An error message block with red styling.

    Represents an agent/server error — these are recorded in the session log.
    """

    DEFAULT_CSS = """
    ErrorMessage {
        padding: 1 2;
        margin: 1 0;
    }
    """

    can_focus = True

    def __init__(self, content: str) -> None:
        # Text, not markup: error text is arbitrary and must never be parsed.
        super().__init__(Text.assemble(("✗ Error", f"bold {theme.ERROR}"), "\n", content))
        self._content = content

    def get_copy_text(self) -> str:
        """Return the error text for clipboard copy."""
        return self._content


class ClientErrorMessage(Static):
    """A client/transport error block, visually distinct from agent errors.

    These originate in the TUI or the WebSocket transport (e.g. connection
    lost, send failed). They are NOT recorded in the session log, so they are
    explicitly marked as local to the client to avoid confusion when comparing
    the on-screen conversation against the persisted session.
    """

    DEFAULT_CSS = """
    ClientErrorMessage {
        padding: 1 2;
        margin: 1 0;
        border-left: thick $warning;
    }
    """

    can_focus = True

    def __init__(self, content: str) -> None:
        super().__init__(
            f"[bold {theme.WARNING}]⚠ Client error[/] "
            f"[dim](local — not saved to session)[/]\n{content}"
        )
        self._content = content

    def get_copy_text(self) -> str:
        """Return the error text for clipboard copy."""
        return self._content


class ShellOutput(Widget):
    """Direct shell command output (! prefix), not involving the LLM.

    Shows the command with a $ prefix and dimmed output. Visually distinct
    from both user messages and assistant responses.
    """

    can_focus = True

    DEFAULT_CSS = """
    ShellOutput {
        margin: 1 0;
        padding: 1 2;
        height: auto;
    }
    ShellOutput > .shell-header {
        height: auto;
    }
    ShellOutput > .shell-output {
        height: auto;
        margin: 0 0 0 2;
    }
    """

    def __init__(self, command: str, output: str, exit_code: int = 0) -> None:
        super().__init__()
        self._command = command
        self._output = output
        self._exit_code = exit_code

    def compose(self) -> ComposeResult:
        """Build the shell output with command header and output body."""
        # Header: status bullet, then $ command (exit N) if non-zero.
        status_colour = theme.ERROR if self._exit_code else theme.SUCCESS
        header = Text.assemble(
            ("●", f"bold {status_colour}"),
            " ",
            ("$", f"bold {theme.MUTED}"),
            " ",
            (self._command, "bold"),
        )
        if self._exit_code:
            header.append(f" (exit {self._exit_code})", style="dim red")
        yield Static(header, classes="shell-header")
        if self._output:
            yield Static(Text(self._output, style="dim"), classes="shell-output")

    def get_copy_text(self) -> str:
        """Return command + output for clipboard."""
        return f"$ {self._command}\n{self._output}"


class CompactionEntry(Widget):
    """A compaction operation with the same pending/terminal indicator as tools."""

    DEFAULT_CSS = """
    CompactionEntry {
        height: auto;
        margin: 1 0;
        padding: 0 2;
    }
    CompactionEntry > .tool-header {
        height: auto;
    }
    """

    def __init__(self, reason: str, before: int, *, kiro: bool = False) -> None:
        super().__init__()
        self._reason = reason
        self._before = before
        self._kiro = kiro  # Kiro reports no tokens or cost (091 D3)
        # Text, not markup: the reason and error are arbitrary and must never be parsed.
        pending = (
            f" Compaction {reason} (Kiro)" if kiro else f" Compaction {reason} ({before} tokens)"
        )
        self._header = Text.assemble(("○", f"bold {theme.PRIMARY}"), pending)

    def compose(self) -> ComposeResult:
        yield Static(self._header, classes="tool-header")

    def complete(
        self, after: int | None, display_cost: float, duration_ms: int, error: str | None
    ) -> None:
        """Replace the pending header with the terminal success or failure line.

        The terminal header is kept on the entry so a header composed after this
        call (an entry mounted and completed in the same tick) still shows it.
        """
        colour = theme.ERROR if error else theme.SUCCESS
        reason = self._reason
        if self._kiro:
            text = f"Compaction {reason} (Kiro, {duration_ms}ms)"
            if error:
                text += f" Failed: {error}"
        elif error:
            text = f"Compaction {reason} ({self._before} tokens, {duration_ms}ms) Failed: {error}"
        else:
            text = f"Compaction {reason} ({self._before} → {after}, ${display_cost:.2f}, {duration_ms}ms)"
        self._header = Text.assemble(("●", f"bold {colour}"), f" {text}")
        try:
            self.query_one(".tool-header", Static).update(self._header)
        except NoMatches:
            pass  # compose() renders self._header once mounted


class CompactionMarker(Widget):
    """Inline marker and Markdown summary for a compacted context."""

    DEFAULT_CSS = """
    CompactionMarker {
        margin: 1 0;
        padding: 1 2;
        height: auto;
    }
    CompactionMarker > Markdown {
        margin: 1 0 0 0;
    }
    """

    def __init__(self, reason: str, before: int, after: int, summary: str) -> None:
        super().__init__()
        self._header = f"Context compacted ({reason} · {before} → {after} tokens)"
        self._summary = summary

    def compose(self) -> ComposeResult:
        yield Static(self._header)
        yield Markdown(self._summary)
