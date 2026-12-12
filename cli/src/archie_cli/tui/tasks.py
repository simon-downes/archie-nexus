"""The task views: the task list (ctrl+t) and a task's Brief or Result (plan 131).

``TaskListDialog`` lists tasks newest first. Each row shows ``T-<id>``, the title and the
status; an ``in_progress`` task with no live session shows as ``stalled``. Choosing a row
returns that task's summary; the app then opens the task's live session, or a
``TaskBriefDialog`` with its Brief (its Result once done) and, for a pending task, Start, or
for a stalled one, Resume. The TUI does not delete tasks (the web page confirms that).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from archie_shared.tasks import TaskRecord, TaskSummary
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Markdown, OptionList, Static
from textual.widgets.option_list import Option

from archie_cli.tui import theme
from archie_cli.tui.dialogs import Dialog

TITLE_CLIP = 60
"""Characters of a task title shown in a list row."""

COUNTED_STATUSES = ("pending", "ready", "in_progress")
"""The statuses the status bar counts (``done`` is history); read in one request."""

STATUS_LABELS: dict[str, tuple[str, str]] = {
    "pending": ("pending", theme.MUTED),
    "ready": ("ready", theme.PRIMARY),
    "in_progress": ("in progress", theme.SUCCESS),
    "stalled": ("stalled", theme.ERROR),
    "done": ("done", theme.MUTED),
}
"""``(label, colour)`` of each task state."""

TaskAction = Literal["start", "resume"]
"""What the Brief dialog asks the app to do."""


def _clip(text: str, limit: int) -> str:
    """``text`` on one line, cut to ``limit`` characters with an ellipsis."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def task_state(task: TaskSummary | TaskRecord) -> str:
    """The state shown for a task: its status, or ``stalled`` for a stalled ``in_progress`` one."""
    return "stalled" if task.stalled and task.status == "in_progress" else task.status


def count_tasks(tasks: Iterable[TaskSummary]) -> dict[str, int]:
    """Tasks per state for the status bar: pending, ready, in progress and stalled.

    A stalled task counts only as stalled, never also as in progress; ``done`` isn't counted.
    """
    counts: dict[str, int] = {}
    for task in tasks:
        state = task_state(task)
        if state != "done":
            counts[state] = counts.get(state, 0) + 1
    return counts


def task_detail(task: TaskSummary | TaskRecord) -> Text:
    """The coloured state of a task: ``pending``, ``in progress``, ``stalled``."""
    label, colour = STATUS_LABELS.get(task_state(task), (task.status, theme.MUTED))
    return Text(label, style=colour)


def task_row(task: TaskSummary) -> Text:
    """One list row: ``T-12  Title  stalled``."""
    row = Text(no_wrap=True, overflow="ellipsis")
    row.append(f"T-{task.id:<5}", style=f"bold {theme.PRIMARY}")
    row.append(_clip(task.title, TITLE_CLIP))
    row.append("  ")
    row.append_text(task_detail(task))
    return row


class TaskListDialog(Dialog[TaskSummary]):
    """Tasks, one row each in the order given; the result is the chosen task's summary."""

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

    def __init__(self, tasks: list[TaskSummary]) -> None:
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


class TaskBriefDialog(Dialog[TaskAction]):
    """A task's Brief (its Result once it is done), with Start or Resume where they apply.

    The result is ``start`` for a pending task and ``resume`` for a stalled one, when the
    button is pressed; Close or esc gives None.
    """

    hint = "↑↓ scroll · tab buttons · esc close"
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
            task: The task to show.
        """
        super().__init__()
        self.record = task
        self.dialog_title = f"T-{task.id} · {_clip(task.title, TITLE_CLIP)}"
        self.offer: TaskAction | None = (
            "start"
            if task.status == "pending"
            else "resume"
            if task_state(task) == "stalled"
            else None
        )
        done = task.status == "done" and bool((task.result or "").strip())
        self.section = "Result" if done else "Brief"
        source = (task.result if done else task.brief) or ""
        self.scroll = VerticalScroll()
        self.markdown = Markdown(source.strip() or f"*No {self.section}.*")

    def compose_body(self) -> ComposeResult:
        """The state line, the Brief or Result as Markdown, and the buttons."""
        status = task_detail(self.record)
        status.append(f" · {self.section}", style=theme.MUTED)
        yield Static(status, classes="dialog-body")
        with self.scroll:
            yield self.markdown
        buttons = [Button("Close", id="close", flat=True)]
        if self.offer is not None:
            buttons.append(
                Button(self.offer.capitalize(), id=self.offer, variant="primary", flat=True)
            )
        yield Horizontal(*buttons, classes="dialog-buttons")

    def on_mount(self) -> None:
        """Focus the text so the arrow keys scroll it."""
        self.scroll.focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Close, with the action when its button was pressed."""
        event.stop()
        self.dismiss(self.offer if event.button.id == self.offer else None)
