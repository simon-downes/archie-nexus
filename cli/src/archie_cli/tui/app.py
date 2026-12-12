"""The multi-session TUI: a sidebar of live sessions beside the on-screen session's pane.

``ArchieApp`` talks to one orchestrator through an ``OrchestratorClient`` (084 D19). It
follows the sessions feed, which alone drives the sidebar (D8), and keeps a
``SessionController`` for each session visited, up to ``MAX_CONTROLLERS`` (D7). Only the
session on screen has a ``SessionPane``; switching detaches the old pane from its
controller, removes it, and mounts a new pane rendered from the target's controller.
Switches are serialised by a lock and numbered, so a switch overtaken by a newer one
does nothing (D10).

Feed rules (D9, D17, D18): the feed reconnects forever with back-off, and every
snapshot re-syncs the rows and controllers (an on-screen session missing from it is
fetched on its own). A ``session`` event for a session that is not on screen is
compared with its previous record and may post one notice in the sidebar; the
on-screen session's ``unseen`` is cleared with a PATCH. Each controller asks the app
whether its record is live, so its reconnects stop once the feed says it ended.

Login (plan 100 D33): a 401 from the feed or an app action (``NotLoggedInError``) stops
the feed and exits the app; ``run()`` returns the error and the CLI prints its message.

Actions (D3, D14, D22-D24): the palette (``commands.SessionCommands``) and keys open
dialogs (``dialogs``) and act through the orchestrator client: a new session is created
and shown at once (its pane says "Starting…" until the record leaves ``starting``);
rename and stop act on the session on screen, and their errors show as a client row in
its pane. Errors of app actions (listing workspaces, creating) show as notices.

Parity features (D20, D21): ``!command`` runs in the session's container only when the
profile is local (each controller is created with ``direct_shell=profile.local``);
ctrl+c copies the selection, else the focused block; ctrl+g writes the message in
``$EDITOR`` inside ``suspend()``, which stalls the whole event loop, so afterwards the
feed and every live controller reconnect without reporting an outage.

Threading model: Textual runs an asyncio event loop on the main thread; the feed and
the controllers' receive loops run as coroutines on the same loop, so their notifications
update widgets directly.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import tempfile
import webbrowser
from collections import OrderedDict
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import msgspec
from archie_shared.schemas import KiroConfig
from archie_shared.session import SessionBackend, SessionDescriptor, container_name
from archie_shared.tasks import TaskRecord, TaskSummary
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.command import CommandPalette
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Static
from textual.worker import Worker

from archie_cli.tui import theme
from archie_cli.tui.animation import AnimationClock
from archie_cli.tui.client import (
    FeedEvent,
    NotLoggedInError,
    OrchestratorClient,
    OrchestratorError,
    ProfileInfo,
)
from archie_cli.tui.commands import MODEL_PLACEHOLDER, ModelCommands, SessionCommands
from archie_cli.tui.dialogs import (
    KeysDialog,
    NewSessionDialog,
    QuitDialog,
    RenameDialog,
    stop_dialog,
)
from archie_cli.tui.input import MessageInput
from archie_cli.tui.notices import NOTICE_TIMEOUT, Notice, Severity
from archie_cli.tui.pane import SessionPane
from archie_cli.tui.session import SessionController
from archie_cli.tui.sidebar import SessionList, Sidebar
from archie_cli.tui.tasks import (
    COUNTED_STATUSES,
    TaskBriefDialog,
    TaskListDialog,
    count_tasks,
    task_state,
)

log = logging.getLogger(__name__)

MAX_CONTROLLERS = 5
"""Controllers of visited sessions kept connected (084 D7)."""

TASK_POLL_INTERVAL = 5.0
"""Seconds between reads of the task counts (the status bar).

The sessions feed carries only sessions, and a task changes state without one (it is
created, started or finished while no session exists), so the counts are also read on a
timer. The feed's snapshots, and the start or end of any session, trigger an extra read."""

TASK_PAGE = 100
"""Task summaries per request (the orchestrator's largest page)."""

TASK_COUNT_PAGES = 5
"""Most pages read for the counts: with more open tasks than this the counts are low."""

FEED_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0)
"""Seconds between sessions-feed reconnects; the last repeats."""

AGE_INTERVAL = 30.0
"""Seconds between redraws of the sidebar's ages."""

COPY_NOTICE_TIMEOUT = 2.0
"""Seconds the "Copied to clipboard" notice shows."""

EMPTY_TEXT = "No sessions — ctrl+n to start one"
CONNECTING_TEXT = "Connecting…"

QUESTION_CLIP = 80
"""Characters of a question shown in a "Needs an answer" notice."""

COMPACT_MESSAGE = "/compact"
"""Sent as a message to compact a session's context (084 D24; Kiro too since 091)."""

_MAIN_SCREEN_ACTIONS = frozenset(
    {
        "step_session",
        "jump_session",
        "cycle_focus",
        "new_session",
        "change_model",
        "focus_filter",
        "keys",
        "tasks",
        "quit",
        "command_palette",
        "stop_session",
    }
)
"""Key actions that act only while no dialog or palette is open."""


def _clip(text: str, limit: int) -> str:
    """``text`` on one line, cut to ``limit`` characters with an ellipsis."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def transition_notice(
    old: SessionDescriptor, new: SessionDescriptor
) -> tuple[str, Severity] | None:
    """The notice text and severity for a session's record change, or None (084 D17).

    At most one per change, the most important first: the session ended ("Failed to
    start" with its error for ``failed``), it asks a question (``blocked``), a turn
    failed (``error``), or a root turn ended with a reply (``unseen`` became set).
    """
    if new.ended and not old.ended:
        if new.status == "failed":
            detail = f": {_clip(new.error, QUESTION_CLIP)}" if new.error else ""
            return f"Failed to start{detail}", "error"
        return "Session ended", "information"
    if new.status == "blocked" and old.status != "blocked":
        question = new.question.question if new.question is not None else ""
        detail = f": {_clip(question, QUESTION_CLIP)}" if question else ""
        return f"Needs an answer{detail}", "warning"
    if new.status == "error" and old.status != "error":
        return "Turn failed", "error"
    if new.unseen and not old.unseen:
        return "New reply", "information"
    return None


class Body(Horizontal):
    """The window: sidebar and main area side by side."""

    DEFAULT_CSS = """
    Body {
        height: 1fr;
    }
    """


class Main(Vertical):
    """The area right of the sidebar: one ``SessionPane`` or an ``EmptyPane``."""

    DEFAULT_CSS = """
    Main {
        width: 1fr;
        height: 1fr;
    }
    """


class EmptyPane(Static):
    """Shown in place of a session pane: before the feed's snapshot, or with no sessions."""

    DEFAULT_CSS = """
    EmptyPane {
        width: 1fr;
        height: 1fr;
        padding: 1 2;
    }
    """


class ArchieApp(App):
    """TUI client for every session of one orchestrator.

    Attributes:
        profile: The orchestrator profile this window talks to.
        records: Session records from the feed, by session ID.
        current: ID of the session on screen, or None.
        sidebar: The sidebar widget.
        animation: The one animation clock (084 D16); animated widgets register with it.
    """

    TITLE = "Archie"
    CSS_PATH = "archie.tcss"
    COMMANDS = {SessionCommands}  # our actions only: no Textual system commands

    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", show=False, priority=True),
        Binding("ctrl+n", "new_session", "New session", show=False, priority=True),
        Binding("alt+m", "change_model", "Change model", show=False, priority=True),
        Binding("ctrl+f", "focus_filter", "Filter sessions", show=False, priority=True),
        Binding("f1", "keys", "Keys", show=False, priority=True),
        Binding("ctrl+t", "tasks", "Tasks", show=False, priority=True),
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+c", "copy_block", "Copy Block", show=False),
        Binding("ctrl+g", "editor", "Editor", show=False),
        # Priority, so it reaches the app while the input has focus.
        Binding("ctrl+x", "stop_session", "Stop session", show=False, priority=True),
        Binding("alt+up", "step_session(-1)", "Previous session", show=False, priority=True),
        Binding("alt+down", "step_session(1)", "Next session", show=False, priority=True),
        *(
            Binding(f"alt+{n}", f"jump_session({n})", show=False, priority=True)
            for n in range(1, 10)
        ),
        Binding("tab", "cycle_focus(1)", show=False, priority=True),
        Binding("shift+tab", "cycle_focus(-1)", show=False, priority=True),
    ]

    def __init__(
        self, client: OrchestratorClient, *, profile: ProfileInfo, focus: str | None = None
    ) -> None:
        """Create the window.

        Args:
            client: Access to the orchestrator.
            profile: The orchestrator's profile (sidebar label, web link, local rule).
            focus: Session to show first; None shows the newest live session.
        """
        super().__init__()
        self.register_theme(theme.THEME)
        self.theme = "archie"

        self._client = client
        self.profile = profile
        self._focus = focus
        self.records: dict[str, SessionDescriptor] = {}
        self.current: str | None = None
        self.sidebar = Sidebar(profile)
        self._main = Main()
        self._placeholder: EmptyPane | None = EmptyPane(CONNECTING_TEXT)
        self._pane: SessionPane | None = None
        self._controllers: OrderedDict[str, SessionController] = OrderedDict()
        self._starts: dict[str, asyncio.Task] = {}
        self._background: set[asyncio.Task] = set()
        self._switch_lock = asyncio.Lock()
        self._generation = 0
        self._snapshot_seen = False
        self._shutting_down = False
        self._feed_worker: Worker | None = None
        self.not_logged_in: NotLoggedInError | None = None
        self._fetching: set[str] = set()  # sessions being fetched (missing from a snapshot)
        self._seen_inflight: set[str] = set()  # sessions with an ``unseen`` PATCH running
        self._seen_sent: dict[str, SessionDescriptor] = {}  # the record each was sent for
        self.animation = AnimationClock()
        self.task_counts: dict[str, int] = {}  # empty: no tasks to show (or unreadable)
        self._counts_reading = False
        self._counts_again = False

    # --- Layout -----------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        """The sidebar and the main area."""
        with Body():
            yield self.sidebar
            with self._main:
                assert self._placeholder is not None
                yield self._placeholder

    def on_mount(self) -> None:
        """Start the animation and age timers and follow the sessions feed."""
        self.animation.start(self)
        self.set_interval(AGE_INTERVAL, self.sidebar.sessions.refresh_rows)
        self.set_interval(TASK_POLL_INTERVAL, self.refresh_tasks)
        self.refresh_tasks()
        self._feed_worker = self.run_worker(self._follow_feed(), group="feed", exit_on_error=False)

    async def on_unmount(self) -> None:
        """Stop the feed and close every controller."""
        await self._close_sessions()

    @property
    def pane(self) -> SessionPane | None:
        """The mounted session pane, or None."""
        return self._pane

    @property
    def on_screen(self) -> SessionDescriptor | None:
        """The record of the session on screen, or None."""
        return self.records.get(self.current) if self.current is not None else None

    @property
    def controller(self) -> SessionController | None:
        """The on-screen session's controller, or None."""
        return self._controllers.get(self.current) if self.current is not None else None

    @property
    def controllers(self) -> dict[str, SessionController]:
        """Controllers kept, least recently shown first."""
        return dict(self._controllers)

    @property
    def switching(self) -> bool:
        """True while a switch runs (others may wait for it, D10)."""
        return self._switch_lock.locked()

    # --- Feed -------------------------------------------------------------------------

    async def _follow_feed(self) -> None:
        """Follow the sessions feed, reconnecting with back-off when it drops."""
        attempt = 0
        while not self._shutting_down:
            try:
                async for event in self._client.feed():
                    attempt = 0
                    await self._on_feed(event)
            except asyncio.CancelledError:
                raise
            except NotLoggedInError as exc:
                self._logged_out(exc)
                return
            except Exception as exc:  # noqa: BLE001 — any failure means reconnect
                log.warning("Sessions feed lost: %s", exc)
            if self._shutting_down:
                return
            delay = FEED_RETRY_DELAYS[min(attempt, len(FEED_RETRY_DELAYS) - 1)]
            attempt += 1
            await asyncio.sleep(delay)

    def _logged_out(self, exc: NotLoggedInError) -> None:
        """The orchestrator refused the login (plan 100 D33): stop and exit with it.

        ``run()`` returns the error, so the CLI prints its message after the app closes;
        unmounting stops the feed and closes the controllers.
        """
        if self.not_logged_in is not None:
            return
        log.warning("Not logged in: %s", exc)
        self.not_logged_in = exc
        self.exit(exc, return_code=1)

    async def _on_feed(self, event: FeedEvent) -> None:
        if event[0] == "snapshot":
            await self._on_snapshot(event[1])
            self.refresh_tasks()
        else:
            old = self.records.get(event[1].session_id)
            self._on_record(event[1])
            if old is None or old.ended != event[1].ended:
                self.refresh_tasks()  # a session started or ended: a task may have stalled

    async def _on_snapshot(self, sessions: list[SessionDescriptor]) -> None:
        """Replace every record and re-sync the controllers (no notices).

        The on-screen session keeps its record when the snapshot lacks it (it ended
        while the feed was down) and is fetched on its own. Controllers of live
        sessions whose stream is down reconnect; those of sessions no longer listed
        stop. On the first snapshot, show the initial session.
        """
        records = {record.session_id: record for record in sessions}
        current = self.current
        if current is not None and current not in records and current in self.records:
            records[current] = self.records[current]
            self._fetch_record(current)
        self.records = records
        self._records_changed()
        for controller in self._controllers.values():
            controller.resume()
        if not self._snapshot_seen:
            self._snapshot_seen = True
            target = self._initial_session()
            if target is None:
                if self._placeholder is not None:
                    self._placeholder.update(EMPTY_TEXT)
            else:
                await self.switch_to(target)

    def _on_record(self, record: SessionDescriptor) -> None:
        """Update one session's row (and the pane when it is on screen).

        A change to a session that is not on screen may post a notice; clicking it
        shows the session.
        """
        session_id = record.session_id
        old = self.records.get(session_id)
        self.records[session_id] = record
        if old is not None and session_id != self.current:
            change = transition_notice(old, record)
            if change is not None:
                text, severity = change
                self.notice(record.name, text, severity, session_id=session_id)
        self._records_changed()

    def _records_changed(self) -> None:
        self.sidebar.show(self.records, self.current)
        pane = self._pane
        if pane is not None and self.current in self.records:
            pane.update_record(self.records[self.current])
        for session_id, controller in self._controllers.items():
            self._maybe_start(session_id, controller)
            if controller.started and not self._record_live(session_id):
                controller.end()
        self._clear_unseen()

    def _record_live(self, session_id: str) -> bool:
        """True while the feed has a record of the session that has not ended."""
        record = self.records.get(session_id)
        return record is not None and not record.ended

    def _fetch_record(self, session_id: str) -> None:
        """Fetch a record the snapshot lacks (084 D9); one fetch per session at a time."""
        if session_id in self._fetching or self._shutting_down:
            return
        self._fetching.add(session_id)
        self._spawn(self._fetch(session_id))

    async def _fetch(self, session_id: str) -> None:
        before = self.records.get(session_id)
        try:
            try:
                record = await self._client.session(session_id)
            except NotLoggedInError as exc:
                self._logged_out(exc)
                return
            except OrchestratorError as exc:
                if exc.status_code != 404 or before is None:
                    log.warning("Could not fetch session %s: %s", session_id, exc)
                    return
                # The orchestrator no longer knows it: show it as ended.
                record = (
                    before if before.ended else msgspec.structs.replace(before, status="exited")
                )
            if self._shutting_down or self.records.get(session_id) is not before:
                return  # the feed sent something newer meanwhile
            self.records[session_id] = record
            self._records_changed()
        except Exception as exc:  # noqa: BLE001 — a failed fetch only waits for the next snapshot
            log.warning("Could not fetch session %s: %s", session_id, exc)
        finally:
            self._fetching.discard(session_id)

    def _clear_unseen(self) -> None:
        """PATCH ``unseen: false`` for the on-screen session when its record has it (D18).

        Sent once per record from the feed, one PATCH at a time per session. A record
        with ``unseen`` that arrives while a PATCH runs may come from a turn that ended
        after the server applied it, so once the PATCH is answered the on-screen record
        is checked again: if it is newer than the one the PATCH was sent for and still
        has ``unseen``, one more PATCH goes. Failures are logged, not shown.
        """
        session_id = self.current
        record = self.records.get(session_id) if session_id is not None else None
        if session_id is None or record is None or not record.unseen or self._shutting_down:
            return
        if self._seen_sent.get(session_id) is record or session_id in self._seen_inflight:
            return  # sent for this record, or re-checked when the running PATCH returns
        self._seen_inflight.add(session_id)
        self._seen_sent[session_id] = record
        self._spawn(self._mark_seen(session_id))

    async def _mark_seen(self, session_id: str) -> None:
        try:
            await self._client.patch(session_id, {"unseen": False})
        except Exception as exc:  # noqa: BLE001 — logged, not shown (D18)
            log.warning("Could not mark session %s seen: %s", session_id, exc)
        finally:
            self._seen_inflight.discard(session_id)
        self._clear_unseen()  # a record that arrived meanwhile may need one more

    def _initial_session(self) -> str | None:
        """``focus`` when the feed knows it, else the newest live session."""
        if self._focus is not None and self._focus in self.records:
            return self._focus
        live = [record for record in self.records.values() if not record.ended]
        if not live:
            return None
        return max(live, key=lambda record: (record.started_at, record.session_id)).session_id

    # --- Controllers ------------------------------------------------------------------

    def _controller_for(self, record: SessionDescriptor) -> SessionController:
        """The session's controller, created on first visit, marked most recent."""
        session_id = record.session_id
        controller = self._controllers.get(session_id)
        if controller is None:
            name = record.container_name or container_name(session_id)
            controller = SessionController(
                self._client,
                session_id,
                name,
                is_live=lambda: self._record_live(session_id),
                direct_shell=self.profile.local,
            )
            self._controllers[session_id] = controller
        else:
            self._controllers.move_to_end(session_id)
        return controller

    def _maybe_start(self, session_id: str, controller: SessionController) -> None:
        """Start a controller once its record is known and has left ``starting``.

        A ``failed`` session never ran, so there is nothing to load; its pane shows the
        start error.
        """
        record = self.records.get(session_id)
        if controller.started or record is None or record.status in ("starting", "failed"):
            return
        if self._shutting_down:
            return
        starting = controller.start_soon(live=not record.ended)
        self._starts[session_id] = starting

        def done(finished: asyncio.Task) -> None:
            if self._starts.get(session_id) is finished:
                del self._starts[session_id]

        starting.add_done_callback(done)

    def _evict(self) -> None:
        """Close the least recently shown evictable controllers beyond the limit (D7)."""
        while len(self._controllers) > MAX_CONTROLLERS:
            victim = next(
                (
                    session_id
                    for session_id, controller in self._controllers.items()
                    if session_id != self.current and controller.evictable
                ),
                None,
            )
            if victim is None:
                return
            controller = self._controllers.pop(victim)
            self._spawn(self._close_controller(victim, controller))

    async def _close_controller(self, session_id: str, controller: SessionController) -> None:
        starting = self._starts.pop(session_id, None)
        if starting is not None and not starting.done():
            starting.cancel()
            try:
                await starting
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001 — closing must continue
                log.debug("Session %s start ended during close: %s", session_id, exc)
        controller.detach()
        await controller.close()

    async def _close_sessions(self) -> None:
        """Stop following the feed and close every controller (sessions keep running)."""
        if self._shutting_down:
            return
        self._shutting_down = True
        if self._feed_worker is not None:
            self._feed_worker.cancel()
        if self._pane is not None:
            self._pane.detach()
        controllers = list(self._controllers.items())
        self._controllers.clear()
        await asyncio.gather(
            *(self._close_controller(sid, c) for sid, c in controllers),
            return_exceptions=True,
        )

    def _spawn(self, coro) -> asyncio.Task:
        job = asyncio.create_task(coro)
        self._background.add(job)
        job.add_done_callback(self._background.discard)
        return job

    # --- Switching --------------------------------------------------------------------

    async def switch_to(self, session_id: str) -> None:
        """Show ``session_id`` in the pane (084 D10).

        Switches run one at a time; one that a newer switch overtook while it waited
        for its turn does nothing.
        """
        self._generation += 1
        generation = self._generation
        async with self._switch_lock:
            if generation != self._generation or self._shutting_down:
                return
            await self._show(session_id)

    async def _show(self, session_id: str) -> None:
        record = self.records.get(session_id)
        if record is None or (session_id == self.current and self._pane is not None):
            return
        old = self._pane
        # No frame may be drawn from the old pane's removal until the new pane is in.
        # Textual prunes a removed widget's descendants one by one but drops them from
        # the screen's layout only after the whole subtree is gone, so a repaint in
        # between (moving focus off the input requests one) draws pruned widgets: a
        # pruned TextArea (the input) has lost its component styles and raises
        # KeyError 'text-area--gutter'. The layout refresh makes the next frame drop
        # the removed widgets before it draws anything.
        with self.batch_update():
            if old is not None:
                old.detach()
                self._pane = None
                await old.remove()
            if self._placeholder is not None:
                await self._placeholder.remove()
                self._placeholder = None

            self.current = session_id
            controller = self._controller_for(record)
            pane = SessionPane(record)
            await self._main.mount(pane)
            pane.attach(controller)
            pane.status.task_counts = self.task_counts
            self._pane = pane
            self._maybe_start(session_id, controller)
            self._evict()
            self._records_changed()
            pane.focus_input()
            self._main.screen.refresh(layout=True)

    def _request_switch(self, session_id: str) -> None:
        self.run_worker(self.switch_to(session_id), group="switch", exit_on_error=False)

    def on_session_list_chosen(self, message: SessionList.Chosen) -> None:
        """A sidebar row was clicked."""
        message.stop()
        self._request_switch(message.session_id)

    def on_notice_chosen(self, message: Notice.Chosen) -> None:
        """A notice about a session was clicked: show that session."""
        message.stop()
        self._request_switch(message.session_id)

    # --- Notices ----------------------------------------------------------------------

    def notice(
        self,
        title: str,
        text: str = "",
        severity: Severity = "information",
        *,
        timeout: float = NOTICE_TIMEOUT,
        session_id: str | None = None,
    ) -> None:
        """Show a notice in the sidebar (084 D17).

        Args:
            title: The bold first line.
            text: The text under it.
            severity: The colour of its bar.
            timeout: Seconds until it goes.
            session_id: The session it is about; clicking it shows that session.
        """
        self.sidebar.notices.add(title, text, severity, timeout=timeout, session_id=session_id)

    def action_step_session(self, step: int) -> None:
        """alt+↑/↓: show the previous or next session in sidebar order (wrapping)."""
        order = self.sidebar.sessions.order
        if not order:
            return
        if self.current in order:
            index = (order.index(self.current) + step) % len(order)
        else:
            index = 0 if step > 0 else len(order) - 1
        self._request_switch(order[index])

    def action_jump_session(self, number: int) -> None:
        """alt+1…9: show the n-th session in sidebar order."""
        order = self.sidebar.sessions.order
        if 1 <= number <= len(order):
            self._request_switch(order[number - 1])

    def action_cycle_focus(self, step: int) -> None:
        """tab/shift+tab: move focus between the filter, session list, transcript and input."""
        targets: list[Widget] = [self.sidebar.filter, self.sidebar.sessions]
        if self._pane is not None:
            targets.append(self._pane.transcript)  # the open detail view's, if any
            if not self._pane.input.disabled:
                targets.append(self._pane.input)
        focused = self.focused
        chain = list(focused.ancestors_with_self) if focused is not None else []
        index = next((i for i, target in enumerate(targets) if target in chain), -1)
        targets[(index + step) % len(targets)].focus()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Switching, focus and dialog keys act only on the main screen (a dialog or the
        palette gets them otherwise)."""
        if action in _MAIN_SCREEN_ACTIONS:
            return self._on_main_screen()
        return True

    # --- Actions ----------------------------------------------------------------------

    def action_cancel(self) -> None:
        """Esc: forwarded to the on-screen session."""
        if self._pane is not None:
            self._pane.cancel()

    def action_open_web(self) -> None:
        """Open the orchestrator's web interface in the browser (084 D34)."""
        webbrowser.open(self.profile.web_url)

    def action_copy_block(self) -> None:
        """Copy the current text selection, or the focused message block."""
        selected = self.screen.get_selected_text()
        if selected is not None:
            self.copy_to_clipboard(selected)
            self.notice("Copied to clipboard", timeout=COPY_NOTICE_TIMEOUT)
            return

        focused = self.focused
        if focused is None:
            return

        for widget in focused.ancestors_with_self:
            get_copy_text = getattr(widget, "get_copy_text", None)
            if get_copy_text is None:
                continue
            text = get_copy_text()
            if text:
                self.copy_to_clipboard(text)
                self.notice("Copied to clipboard", timeout=COPY_NOTICE_TIMEOUT)
                return

    def action_focus_filter(self) -> None:
        """ctrl+f: focus the sidebar's filter."""
        self.sidebar.filter.focus()

    def _on_main_screen(self) -> bool:
        try:
            return self.screen is self.screen_stack[0]
        except Exception:  # noqa: BLE001 — no screen yet
            return False

    def _acting_on(self) -> SessionDescriptor | None:
        """The on-screen session's record when session actions apply (it has not ended)."""
        record = self.on_screen
        return record if record is not None and not record.ended else None

    def _dialog(self, flow: Coroutine[Any, Any, None]) -> None:
        """Run a dialog flow (it waits for the dialog) in a worker."""
        self.run_worker(flow, group="dialog", exit_on_error=False)

    async def _session_dialog[T](self, dialog: Screen[T]) -> T:
        """Show a session dialog over the pane, dimming the pane, and wait for it (D14)."""
        self._main.add_class("-dimmed")
        try:
            return await self.push_screen_wait(dialog)
        finally:
            self._main.remove_class("-dimmed")

    def _session_error(self, session_id: str, message: str) -> None:
        """Report a failed session action as a client row in its pane, else a notice."""
        controller = self._controllers.get(session_id)
        if controller is not None:
            controller.client_error(message)
        else:
            record = self.records.get(session_id)
            self.notice(record.name if record else session_id, message, "error")

    def _apply_record(self, record: SessionDescriptor) -> None:
        """Take a record an action returned (the feed sends the same change too)."""
        if record.session_id in self.records:
            self.records[record.session_id] = record
            self._records_changed()

    # New session (D3)

    def action_new_session(self) -> None:
        """ctrl+n: list the workspaces, ask for a workspace and backend, start it."""
        self._dialog(self._new_session())

    async def _new_session(self) -> None:
        try:
            workspaces = await self._client.workspaces()
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            self.notice("Could not list workspaces", str(exc), "error")
            return
        names = sorted(workspace.name for workspace in workspaces)
        if not names:
            self.notice("No workspaces", "Add a directory under the workspace root.", "warning")
            return
        record = self.on_screen
        workspace = record.workspace if record is not None else names[0]
        backend = record.backend if record is not None else await self._default_backend()
        request = await self.push_screen_wait(NewSessionDialog(names, workspace, backend))
        if request is not None:
            await self.create_session(request.workspace, request.backend)

    async def _default_backend(self) -> SessionBackend:
        """The orchestrator's ``global.backend`` (122), else ``native`` when it can't say."""
        try:
            return (await self._client.defaults()).backend
        except OrchestratorError as exc:
            log.debug("No session defaults: %s", exc)
            return "native"

    async def create_session(self, workspace: str, backend: SessionBackend) -> None:
        """Start a session and show it (its pane says "Starting…" until it has started).

        Args:
            workspace: The workspace to start it in.
            backend: ``native`` (Archie) or ``kiro``.
        """
        try:
            record = await self._client.create(workspace, backend)
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            self.notice("Session not started", str(exc), "error")
            return
        if record.session_id not in self.records:  # the feed may have sent it already
            self.records[record.session_id] = record
            self._records_changed()
        await self.switch_to(record.session_id)

    # Rename and stop

    def action_rename_session(self) -> None:
        """Palette: rename the session on screen (an empty name resets it)."""
        record = self._acting_on()
        if record is not None:
            self._dialog(self._rename(record.session_id))

    async def _rename(self, session_id: str) -> None:
        record = self.records[session_id]
        result = await self._session_dialog(RenameDialog(record, over=self._main.region))
        if result is None:
            return
        try:
            updated = await self._client.patch(session_id, {"name": result.name})
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            self._session_error(session_id, f"Rename failed: {exc}")
            return
        self._apply_record(updated)

    def action_stop_session(self) -> None:
        """ctrl+x and the palette: stop the session on screen, after confirming."""
        record = self._acting_on()
        if record is not None:
            self._dialog(self._stop(record.session_id))

    async def _stop(self, session_id: str) -> None:
        record = self.records[session_id]
        if not await self._session_dialog(stop_dialog(record, over=self._main.region)):
            return
        try:
            stopped = await self._client.delete(session_id)
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            self._session_error(session_id, f"Could not stop the session: {exc}")
            return
        self._apply_record(stopped)

    # Model and compaction (D24)

    @property
    def session_model_key(self) -> str:
        """The on-screen session's model key (the model picker), or ``""``."""
        controller = self.controller
        if controller is not None and controller.model_key:
            return controller.model_key
        record = self.on_screen
        return (record.model_key or "") if record is not None else ""

    async def kiro_models(self) -> tuple[str, ...]:
        """The orchestrator's ``kiro.models`` (the model picker); defaults if unreadable."""
        try:
            return await self._client.kiro_models()
        except OrchestratorError as exc:
            log.info("Using the default Kiro models: %s", exc)
            return KiroConfig().models

    def action_change_model(self) -> None:
        """alt+m: the palette with only the session's models."""
        record = self._acting_on()
        if record is None or record.status == "starting" or CommandPalette.is_open(self):
            return
        self.push_screen(CommandPalette(providers=[ModelCommands], placeholder=MODEL_PLACEHOLDER))

    def switch_model(self, model_key: str) -> None:
        """Ask the on-screen session to switch model (the model picker's choice)."""
        controller = self.controller
        if controller is None or self._acting_on() is None or model_key == controller.model_key:
            return
        if not controller.switch_model(model_key):
            self.notice(
                "Model not switched", "Cannot switch model during an active turn", "warning"
            )

    def action_compact(self) -> None:
        """Palette: compact the session's context by sending ``/compact`` (D24, 091 D12)."""
        record = self._acting_on()
        controller = self.controller
        if record is None or controller is None:
            return
        if controller.turn_active:
            self.notice("Not compacted", "Wait for the turn to finish.", "warning")
            return
        controller.submit(COMPACT_MESSAGE)

    # Tasks (plan 131 D20)

    def refresh_tasks(self) -> None:
        """Read the task counts and show them in the status bar.

        One read runs at a time; a request made while one runs makes it read again when
        it ends, so the last answer is never older than the last request.
        """
        if self._shutting_down:
            return
        if self._counts_reading:
            self._counts_again = True
            return
        self._counts_reading = True
        self._spawn(self._read_counts())

    async def _read_counts(self) -> None:
        try:
            while True:
                self._counts_again = False
                counts = await self._counts()
                if self._shutting_down:
                    return
                self._show_counts(counts)
                if not self._counts_again:
                    return
        finally:
            self._counts_reading = False

    async def _counts(self) -> dict[str, int]:
        """Counts of the pending, ready, in progress and stalled tasks; empty when unreadable.

        An orchestrator without tasks answers 404, and a failed or unreadable reply must
        not disturb the window either, so every failure but a refused login only means
        "no counts".
        """
        try:
            found: list[TaskSummary] = []
            for _ in range(TASK_COUNT_PAGES):
                page = await self._client.tasks(
                    COUNTED_STATUSES, limit=TASK_PAGE, offset=len(found)
                )
                found += page
                if len(page) < TASK_PAGE:
                    break
            return count_tasks(found)
        except NotLoggedInError as exc:
            self._logged_out(exc)
        except Exception as exc:  # noqa: BLE001 — the counts are optional
            log.debug("No task counts: %s", exc)
        return {}

    def _show_counts(self, counts: dict[str, int]) -> None:
        self.task_counts = counts
        if self._pane is not None:
            self._pane.status.task_counts = counts

    def action_tasks(self) -> None:
        """ctrl+t: list the tasks; choosing one opens its session or its Brief."""
        self._dialog(self._task_list())

    async def _task_list(self) -> None:
        try:
            found = await self._client.tasks(limit=TASK_PAGE)
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            if exc.status_code == 404:
                self.notice("No tasks", "This orchestrator has no tasks.", "warning")
            else:
                self.notice("Could not list tasks", str(exc), "error")
            return
        chosen = await self.push_screen_wait(TaskListDialog(found))
        if chosen is not None:
            await self.open_task(chosen)

    async def open_task(self, summary: TaskSummary) -> None:
        """Open a task: its session when it has a live one (or a done one still listed),
        else its Brief or Result with Start (pending) or Resume (stalled).

        Args:
            summary: The task to open.
        """
        state = task_state(summary)
        session_id = summary.session_id
        if session_id is not None and (
            state == "in_progress" or (state == "done" and session_id in self.records)
        ):
            await self._show_session(session_id)
            return
        try:
            record = await self._client.task(summary.id)
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            self.notice(f"Could not open T-{summary.id}", str(exc), "error")
            return
        action = await self.push_screen_wait(TaskBriefDialog(record))
        if action == "start":
            await self._start_task(record)
        elif action == "resume":
            await self._resume_task(record)

    async def _show_session(self, session_id: str) -> None:
        """Show a session, fetching its record when the feed doesn't list it yet."""
        if session_id not in self.records:
            try:
                self.records[session_id] = await self._client.session(session_id)
            except NotLoggedInError as exc:
                self._logged_out(exc)
                return
            except OrchestratorError as exc:
                self.notice("Could not open the session", str(exc), "error")
                return
            self._records_changed()
        await self.switch_to(session_id)

    async def _start_task(self, record: TaskRecord) -> None:
        try:
            await self._client.start_task(record.id)
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            self.notice(f"T-{record.id} not started", str(exc), "error")
            return
        self.notice(f"T-{record.id} started", "It will run when capacity allows.")
        self.refresh_tasks()

    async def _resume_task(self, record: TaskRecord) -> None:
        try:
            resumed = await self._client.resume_task(record.id)
        except NotLoggedInError as exc:
            self._logged_out(exc)
            return
        except OrchestratorError as exc:
            self.notice(f"T-{record.id} not resumed", str(exc), "error")
            return
        self.refresh_tasks()
        if resumed.session_id is None:
            self.notice(f"T-{record.id} resumed", "Its session will appear in the sidebar.")
            return
        await self._show_session(resumed.session_id)

    # Keys and quit

    def action_keys(self) -> None:
        """f1: the keyboard shortcuts."""
        self.push_screen(KeysDialog())

    async def action_quit(self) -> None:
        """ctrl+q: confirm, then close the window; the sessions keep running (D22)."""
        self._dialog(self._quit())

    async def _quit(self) -> None:
        live = [record for record in self.records.values() if not record.ended]
        busy = sum(1 for record in live if record.status in ("working", "blocked"))
        if await self.push_screen_wait(QuitDialog(len(live), busy)):
            await self._close_sessions()
            self.exit()

    # --- External editor --------------------------------------------------------------

    def action_editor(self) -> None:
        """ctrl+g: write the message in ``$EDITOR``; saving sends it (084 D21).

        The input's text opens in the editor (``nano`` when ``EDITOR`` is unset) while
        the app is suspended. Saved text is sent as if typed and joins the input's
        history; an empty save clears the input; quitting without saving changes
        nothing. Nothing opens while a turn runs or the input is disabled.

        The suspended event loop stalls every connection, so afterwards the feed and
        every live controller reconnect (``_recover_after_editor``).
        """
        pane = self._pane
        controller = self.controller
        if pane is None or controller is None or controller.turn_active or pane.input.disabled:
            return
        try:
            command = shlex.split(os.environ.get("EDITOR", "")) or ["nano"]
        except ValueError as exc:  # an unbalanced quote
            self.notice("Editor", f"Can't read EDITOR: {exc}", "error")
            return
        original = pane.input.text
        with tempfile.NamedTemporaryFile(
            "w", suffix=".md", prefix="archie-", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write(original)
        path = Path(tmp.name)
        # Expected stalls: no outage rows or connection errors while they recover.
        stalled = [c for c in self._controllers.values() if c.started and c.following]
        for stalled_controller in stalled:
            stalled_controller.quiet = True
        suspended = False
        error: str | None = None
        content: str | None = None
        try:
            before = path.stat().st_mtime_ns
            try:
                with self.suspend():
                    suspended = True
                    try:
                        subprocess.run([*command, str(path)], check=False)
                    except OSError as exc:
                        error = f"Could not run {command[0]}: {exc.strerror or exc}"
            except SuspendNotSupported:
                error = "This terminal can't hand over to an editor."
            if error is None:
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    error = "The saved message is not UTF-8 text; nothing was sent."
                except OSError as exc:
                    error = f"Could not read the saved message: {exc.strerror or exc}"
                else:
                    if path.stat().st_mtime_ns != before or text != original:
                        content = text.strip()  # saved
        finally:
            path.unlink(missing_ok=True)
            if suspended:
                self._recover_after_editor(stalled)
            else:
                for stalled_controller in stalled:
                    stalled_controller.quiet = False

        if error is not None:
            self.notice("Editor", error, "error")
            return
        if content is None:
            return  # quit without saving
        inp = pane.input
        inp.clear()
        if content:
            inp.add_sent(content)
            inp.post_message(MessageInput.Submitted(content))

    def _recover_after_editor(self, controllers: list[SessionController]) -> None:
        """Reconnect what the suspended event loop stalled (084 D21).

        The feed is dropped and followed again, so its snapshot re-syncs the sidebar
        and every controller; each stalled controller replaces its stream at once (a
        send made meanwhile waits for the new one). They stay ``quiet`` until
        reconnected or ``SEND_WAIT`` passes; a reconnect still running then reports
        its outage as usual.

        Args:
            controllers: The controllers that were following a stream, set ``quiet``.
        """
        self._restart_feed()
        for controller in controllers:
            controller.force_reconnect()

        async def unquiet() -> None:
            try:
                await asyncio.gather(
                    *(controller.wait_connected() for controller in controllers),
                    return_exceptions=True,
                )
            finally:
                for controller in controllers:
                    controller.quiet = False

        self._spawn(unquiet())

    def _restart_feed(self) -> None:
        """Drop the sessions feed's connection and follow it again."""
        if self._shutting_down:
            return
        if self._feed_worker is not None:
            self._feed_worker.cancel()
        self._feed_worker = self.run_worker(self._follow_feed(), group="feed", exit_on_error=False)
