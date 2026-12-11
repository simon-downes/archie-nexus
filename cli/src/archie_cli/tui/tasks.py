"""The task views: the task list (ctrl+t) and a task's Brief.

``TaskListDialog`` lists the board in the orchestrator's order: blocked, in progress and
pending tasks, then the recent done and cancelled ones. Each row shows ``T-<id>``, the
title and the status, with a blocked task's reason and the task a pending one follows.
Choosing a row closes the dialog with that task's ID; the app then opens the task's newest
session read-only, or, for a task that has none yet, a ``TaskBriefDialog``.
"""

from __future__ import annotations

from archie_shared.tasks import TaskBoard, TaskRecord
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Markdown, OptionList, Static
from textual.widgets.option_list import Option

from archie_cli.tui import theme
from archie_cli.tui.dialogs import Dialog

TITLE_CLIP = 60
"""Characters of a task title shown in a list row."""

REASON_CLIP = 60
"""Characters of a blocked task's reason shown in a list row."""

STATUS_LABELS: dict[str, tuple[str, str]] = {
    "blocked": ("blocked", theme.ERROR),
    "in_progress": ("in progress", theme.SUCCESS),
    "pending": ("pending", theme.MUTED),
    "done": ("done", theme.MUTED),
    "cancelled": ("cancelled", theme.MUTED),
}
"""``(label, colour)`` of each task status."""


def _clip(text: str, limit: int) -> str:
    """``text`` on one line, cut to ``limit`` characters with an ellipsis."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def board_order(board: TaskBoard) -> list[TaskRecord]:
    """The board's tasks in list order: blocked, in progress, pending, then recent."""
    return [*board.blocked, *board.in_progress, *board.pending, *board.recent]


def task_detail(task: TaskRecord) -> Text:
    """The status of a task, with the reason when it is blocked or the task it follows
    when it is pending: ``blocked · needs the API key``, ``pending · after T-3``.
    """
    label, colour = STATUS_LABELS.get(task.status, (task.status, theme.MUTED))
    text = Text(label, style=colour)
    if task.status == "blocked" and task.status_reason:
        text.append(f" · {_clip(task.status_reason, REASON_CLIP)}", style=theme.MUTED)
    elif task.status == "pending" and task.after_id is not None:
        text.append(f" · after T-{task.after_id}", style=theme.MUTED)
    return text


def task_row(task: TaskRecord) -> Text:
    """One list row: ``T-12  Title  blocked · reason``."""
    row = Text(no_wrap=True, overflow="ellipsis")
    row.append(f"T-{task.id:<5}", style=f"bold {theme.PRIMARY}")
    row.append(_clip(task.title, TITLE_CLIP))
    row.append("  ")
    row.append_text(task_detail(task))
    return row


class TaskListDialog(Dialog[int]):
    """The tasks of the board, one row each; the result is the chosen task's ID."""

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

    def __init__(self, board: TaskBoard) -> None:
        """Create the dialog.

        Args:
            board: The tasks to list.
        """
        super().__init__()
        self.tasks = board_order(board)
        self.options = OptionList(
            *(Option(task_row(task), id=str(task.id)) for task in self.tasks), id="tasks"
        )

    def compose_body(self) -> ComposeResult:
        """The list, or a line saying there are no tasks."""
        if self.tasks:
            yield self.options
        else:
            yield Static(Text("No tasks yet.", style=theme.MUTED), classes="dialog-body")

    def on_mount(self) -> None:
        """Focus the list on its first task."""
        if self.tasks:
            self.options.focus()
            self.options.highlighted = 0

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Close with the chosen task's ID."""
        event.stop()
        if event.option.id is not None:
            self.dismiss(int(event.option.id))


class TaskBriefDialog(Dialog[None]):
    """A task's Brief, for a task that has no session yet."""

    hint = "↑↓ scroll · esc close"
    frame_width = 100

    DEFAULT_CSS = """
    TaskBriefDialog > .dialog-frame {
        max-width: 100%;
    }
    TaskBriefDialog VerticalScroll {
        height: auto;
        max-height: 24;
        margin-bottom: 1;
    }
    """

    def __init__(self, task: TaskRecord) -> None:
        """Create the dialog.

        Args:
            task: The task whose Brief to show.
        """
        super().__init__()
        self.record = task
        self.dialog_title = f"T-{task.id} · {_clip(task.title, TITLE_CLIP)}"
        self.scroll = VerticalScroll()
        self.markdown = Markdown(task.brief.strip() or "*No Brief.*")

    def compose_body(self) -> ComposeResult:
        """The status line and the Brief as Markdown."""
        yield Static(task_detail(self.record), classes="dialog-body")
        with self.scroll:
            yield self.markdown

    def on_mount(self) -> None:
        """Focus the Brief so the arrow keys scroll it."""
        self.scroll.focus()
