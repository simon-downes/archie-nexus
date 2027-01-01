"""The task views: the task list (ctrl+t) and one task's prompt and facts (plan 270101).

``TaskListDialog`` lists the tasks in the order given (the orchestrator's, newest first).
Each row shows ``T-<id>``, the title and the derived state. Choosing a row returns that
task; the app then shows its live session, or a ``TaskDialog``: the full prompt and
settings, with Approve for a pending task, or the facts of one whose session has ended.
The TUI neither edits nor deletes tasks (the web pages do).

Task text comes from agents, so it is always shown as plain ``Text``, never as markup.
"""

from __future__ import annotations

from typing import Literal

from archie_shared.tasks import TaskView, format_task_id
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

from archie_cli.tui import theme
from archie_cli.tui.dialogs import Dialog

TITLE_CLIP = 60
"""Characters of a task title shown in a list row."""

UNSTARTED_STATES = frozenset({"pending", "queued"})
"""States of a task that has no session yet."""

STATE_COLOURS: dict[str, str] = {
    "pending": theme.WARNING,
    "queued": theme.PRIMARY,
    "starting": theme.SUCCESS,
    "working": theme.SUCCESS,
    "blocked": theme.WARNING,
    "idle": theme.TARGET,
    "error": theme.ERROR,
    "stopping": theme.MUTED,
    "ended": theme.MUTED,
}
"""The colour of each task state."""

UNDELIVERED_TEXT = "prompt not delivered; Run again or send it in the session"
"""Shown for a task whose prompt was most likely lost (``TaskView.undelivered``)."""

TaskAction = Literal["approve"]
"""What the task dialog asks the app to do."""


def _clip(text: str, limit: int) -> str:
    """``text`` on one line, cut to ``limit`` characters with an ellipsis."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def task_state_text(task: TaskView) -> Text:
    """The coloured state: ``pending``, ``working``, ``idle · new reply``, ``ended``."""
    text = Text(task.state, style=STATE_COLOURS.get(task.state, theme.MUTED))
    if task.state == "idle" and task.unseen:
        text.append(" · new reply", style=theme.WARNING)
    if task.undelivered:
        text.append(" · prompt not delivered", style=theme.ERROR)
    return text


def task_row(task: TaskView) -> Text:
    """One list row: ``T-12    Title  pending``."""
    row = Text(no_wrap=True, overflow="ellipsis")
    row.append(f"{format_task_id(task.id):<8}", style=f"bold {theme.PRIMARY}")
    row.append(_clip(task.title, TITLE_CLIP))
    row.append("  ")
    row.append_text(task_state_text(task))
    return row


def task_facts(task: TaskView) -> Text:
    """The task's settings and history, one ``label  value`` line each."""
    if task.model:
        model = task.model
    elif task.tier:
        model = f"{task.tier} tier"
    else:
        model = "default"
    lines: list[tuple[str, str]] = [
        ("workspace", task.workspace),
        ("backend", task.backend or "default"),
        ("model", model),
        ("created", task.created_at),
        ("created by", task.created_by or "—"),
    ]
    if task.created_from:
        lines.append(("from session", task.created_from))
    if task.approved_at:
        lines.append(("approved", f"{task.approved_at} by {task.approved_by or '—'}"))
    if task.session_id:
        lines.append(("session", task.session_id))
    if task.started_at:
        lines.append(("started", task.started_at))
    if task.session_status:
        lines.append(("session status", task.session_status))
    text = Text()
    for label, value in lines:
        text.append(f"{label:<16}", style=theme.MUTED)
        text.append(f"{value}\n")
    text.rstrip()
    return text


def task_warnings(task: TaskView) -> Text:
    """The provenance warning and any errors, one per line; empty when there are none."""
    text = Text()
    if task.untrusted:
        text.append(
            "The creating session read web, mail or chat content: "
            "the prompt may carry injected instructions.\n",
            style=theme.WARNING,
        )
    if task.last_error:
        text.append(f"failed to start: {task.last_error}\n", style=theme.ERROR)
    if task.session_error:
        text.append(f"session error: {task.session_error}\n", style=theme.ERROR)
    if task.undelivered:
        text.append(f"{UNDELIVERED_TEXT}\n", style=theme.ERROR)
    text.rstrip()
    return text


class TaskListDialog(Dialog[TaskView]):
    """Tasks, one row each in the order given; the result is the chosen task."""

    dialog_title = "Tasks"
    hint = "↑↓ move · enter open · esc close"
    frame_width = 110

    DEFAULT_CSS = """
    TaskListDialog > .dialog-frame {
        max-width: 100%;
    }
    TaskListDialog OptionList {
        height: auto;
        max-height: 24;
        margin-bottom: 1;
        border: none;
        padding: 0;
        background: $surface;
    }
    """

    def __init__(self, tasks: list[TaskView]) -> None:
        """Create the dialog.

        Args:
            tasks: The tasks to list, newest first.
        """
        super().__init__()
        self.entries = list(tasks)
        self.options = OptionList(
            *(Option(task_row(entry), id=str(entry.id)) for entry in self.entries), id="tasks"
        )

    def compose_body(self) -> ComposeResult:
        """The list, or a line saying there are no tasks."""
        if self.entries:
            yield self.options
        else:
            yield Static(Text("No tasks yet.", style=theme.MUTED), classes="dialog-body")

    def on_mount(self) -> None:
        """Focus the list on its first task."""
        if self.entries:
            self.options.focus()
            self.options.highlighted = 0

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Close with the chosen task."""
        event.stop()
        index = event.option_index
        if 0 <= index < len(self.entries):
            self.dismiss(self.entries[index])


class TaskDialog(Dialog[TaskAction]):
    """One task: its state, warnings, settings and full prompt, with Close and, for a
    pending task, Approve.

    The result is ``approve`` when Approve is pressed; Close or esc gives None.
    """

    hint = "↑↓ scroll · tab buttons · esc close"
    frame_width = 100

    DEFAULT_CSS = """
    TaskDialog > .dialog-frame {
        max-width: 100%;
    }
    TaskDialog VerticalScroll {
        height: auto;
        max-height: 20;
        margin-bottom: 1;
    }
    TaskDialog .task-prompt {
        padding: 0 1;
        background: $panel;
    }
    """

    def __init__(self, task: TaskView) -> None:
        """Create the dialog.

        Args:
            task: The task to show.
        """
        super().__init__()
        self.shown = task
        self.dialog_title = f"{format_task_id(task.id)} · {_clip(task.title, TITLE_CLIP)}"
        self.can_approve = task.state == "pending"
        self.scroll = VerticalScroll()

    def compose_body(self) -> ComposeResult:
        """The state, warnings, facts, prompt and buttons."""
        yield Static(task_state_text(self.shown), classes="dialog-body", id="task-state")
        warnings = task_warnings(self.shown)
        if warnings:
            yield Static(warnings, classes="dialog-body", id="task-warnings")
        yield Static(task_facts(self.shown), classes="dialog-body", id="task-facts")
        with self.scroll:
            yield Static(Text(self.shown.prompt), classes="task-prompt", id="task-prompt")
        buttons = [Button("Close", id="close", flat=True)]
        if self.can_approve:
            buttons.append(Button("Approve", id="approve", variant="primary", flat=True))
        yield Horizontal(*buttons, classes="dialog-buttons")

    def on_mount(self) -> None:
        """Focus the prompt so the arrow keys scroll it."""
        self.scroll.focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Close, with ``approve`` when Approve was pressed."""
        event.stop()
        self.dismiss("approve" if event.button.id == "approve" and self.can_approve else None)
