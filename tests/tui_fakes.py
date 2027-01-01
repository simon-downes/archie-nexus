"""Fakes for TUI tests: an orchestrator client, its streams, a recording listener and app
helpers.

``FakeOrchestrator`` implements ``archie_cli.tui.client.OrchestratorClient`` without a
server (084 D32). Each session has an event log that ``/events`` reads from (an
``after`` the log does not hold answers 409, as the server does), or a raw NDJSON body,
and scripted bodies or errors can be queued ahead of it; with ``events_gate`` set, a
request waits for it after its body was read. ``stream()`` opens a ``FakeStream``
whose frames come from a queue and whose sends are recorded (with ``stream_gate`` set,
it waits for the gate before opening). ``feed()``
sends a snapshot of the live records on every connect, then the records ``publish``
queues, until ``drop_feed`` (``fail_feed`` makes the next connects fail, as a stopped
orchestrator does). PATCH bodies and ``session`` fetches are recorded; ``session``
answers 404 for an ID ``records`` lacks. ``create`` records its body, stores a
``starting`` record and publishes it, as the orchestrator does; ``delete`` stores and
publishes the ``stopped`` record, or raises ``delete_error``. ``workspaces`` lists
``workspace_list``, or the records' workspaces when that is None. Tasks: ``tasks`` and
``task`` read ``task_list``, ``task_counts`` returns ``counts``, and ``approve_task``
records the id and makes a pending task queued (409 once it has a session).
``RecordingListener`` records every ``SessionListener`` call.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import msgspec
from archie_cli.tui.client import (
    CursorNotFound,
    OrchestratorError,
    ProfileInfo,
    RequestRefused,
    TaskCounts,
)
from archie_shared.events import encode_event
from archie_shared.session import SessionDefaults, SessionDescriptor, split_id
from archie_shared.tasks import TaskView
from archie_shared.workspaces import Workspace
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

_CLOSE = object()
_DROP = object()

LOCAL_PROFILE = ProfileInfo(label="local", web_url="http://127.0.0.1:7600/", local=True)


def make_record(
    session_id: str = "s1",
    *,
    workspace: str | None = None,
    status: str = "idle",
    started_at: str = "2026-11-12T10:00:00+00:00",
    name: str | None = None,
    **fields,
) -> SessionDescriptor:
    """A session record; the workspace defaults to the ID's prefix (``ws`` for ``s1``)."""
    if workspace is None:
        prefix = split_id(session_id)[0] if "-" in session_id else ""
        workspace = prefix or "ws"
    return SessionDescriptor(
        session_id=session_id,
        workspace=workspace,
        backend=fields.pop("backend", "native"),
        name=name or session_id,
        status=status,
        started_at=started_at,
        **fields,
    )


def make_task(task_id: int = 1, *, state: str = "pending", **fields) -> TaskView:
    """A task view in workspace ``ws``; a started state needs ``session_id`` in ``fields``."""
    return TaskView(
        id=task_id,
        title=fields.pop("title", f"Task {task_id}"),
        prompt=fields.pop("prompt", f"Do the work of task {task_id}."),
        workspace=fields.pop("workspace", "ws"),
        created_at="2026-11-12T09:00:00+00:00",
        updated_at="2026-11-12T09:00:00+00:00",
        state=state,
        **fields,
    )


class FakeStream:
    """A connected session stream: frames from a queue, sends recorded.

    ``send_command``, ``send_message``, ``send_interrupt`` and ``disconnect`` are
    ``AsyncMock``s, so tests can assert on them or swap in failures; sends are also
    appended to ``sent`` as ``(kind, value)``.
    """

    def __init__(self, frames=()) -> None:
        self._frames: asyncio.Queue = asyncio.Queue()
        for frame in frames:
            self._frames.put_nowait(frame)
        self.connected = True
        self.sent: list[tuple[str, object]] = []
        self.send_command = AsyncMock(side_effect=lambda c: self.sent.append(("command", c)))
        self.send_message = AsyncMock(side_effect=lambda m: self.sent.append(("message", m)))
        self.send_interrupt = AsyncMock(side_effect=lambda: self.sent.append(("interrupt", None)))
        self.disconnect = AsyncMock(side_effect=self._disconnect)

    def _disconnect(self) -> None:
        self.connected = False
        self._frames.put_nowait(_CLOSE)

    def push(self, *events) -> None:
        """Deliver live frames."""
        for event in events:
            self._frames.put_nowait(event)

    def drop(self, code: int = 1006) -> None:
        """Fail the connection with a close ``code`` (as ``websockets`` does)."""
        self._frames.put_nowait(ConnectionClosedError(Close(code, ""), None))

    def close(self) -> None:
        """End the stream cleanly (the agent closed it)."""
        self._frames.put_nowait(_CLOSE)

    async def receive(self):
        while True:
            item = await self._frames.get()
            if item is _CLOSE:
                self.connected = False
                return
            if isinstance(item, Exception):
                self.connected = False
                raise item
            yield item


class FakeOrchestrator:
    """``OrchestratorClient`` with per-session logs, scripted replies and fake streams.

    Attributes:
        logs: session id → persisted events ``/events`` serves.
        requests: ``(session_id, after)`` for every ``events`` call.
        streams: Every stream opened, oldest first.
        deleted: Session ids passed to ``delete``.
        delete_error: Raised by ``delete`` when set (after recording the call).
        created: Bodies passed to ``create``.
        create_error: Raised by ``create`` when set (after recording the call).
        workspace_list: What ``workspaces`` returns; None lists the records' workspaces.
        workspaces_error: Raised by ``workspaces`` when set.
        default_backend: What ``defaults`` returns as the backend.
        defaults_error: Raised by ``defaults`` when set.
    """

    def __init__(
        self,
        logs: dict[str, list] | None = None,
        *,
        sessions: list[SessionDescriptor] | None = None,
    ) -> None:
        self.logs: dict[str, list] = logs or {}
        self.bodies: dict[str, str] = {}
        self.records: dict[str, SessionDescriptor] = {r.session_id: r for r in sessions or ()}
        self.requests: list[tuple[str, str | None]] = []
        self.streams: list[FakeStream] = []
        self.streams_by_session: dict[str, list[FakeStream]] = {}
        self.deleted: list[str] = []
        self.delete_error: Exception | None = None
        self.created: list[dict] = []
        self.create_error: Exception | None = None
        self.workspace_list: list[Workspace] | None = None
        self.workspaces_error: Exception | None = None
        self.default_backend: str = "native"
        self.defaults_error: Exception | None = None
        self.kiro_model_ids: tuple[str, ...] = ("gpt-5.6-luna", "claude-opus-5.5")
        self.kiro_models_error: Exception | None = None
        self.patches: list[tuple[str, dict]] = []
        self.patch_gate: asyncio.Event | None = None  # set: PATCHes wait for it
        self.events_gate: asyncio.Event | None = None  # set: /events waits after reading
        self.stream_gate: asyncio.Event | None = None  # set: stream() waits before opening
        self.stream_calls = 0  # stream() calls, including those waiting at the gate
        self.fetched: list[str] = []
        self.task_list: list = []  # TaskViews ``tasks`` lists and ``task`` finds, newest first
        self.counts = TaskCounts()  # what ``task_counts`` returns
        self.counts_reads = 0  # ``task_counts`` calls
        self.counts_error: Exception | None = None
        self.tasks_error: Exception | None = None  # raised by ``tasks``
        self.task_error: Exception | None = None  # raised by ``task``
        self.approved: list[int] = []  # ids passed to ``approve_task``
        self.approve_error: Exception | None = None
        self.feed_connects = 0
        self._feed: asyncio.Queue | None = None
        self._feed_errors: list[Exception] = []
        self._replies: list[str | Exception] = []
        self._connect_errors: list[Exception] = []
        self._next_frames: list = []

    @property
    def latest(self) -> FakeStream:
        """The most recently opened stream."""
        return self.streams[-1]

    def stream_for(self, session_id: str) -> FakeStream:
        """The most recently opened stream of one session."""
        return self.streams_by_session[session_id][-1]

    def opened(self, session_id: str) -> int:
        """How many streams were opened for a session."""
        return len(self.streams_by_session.get(session_id, ()))

    def full_loads(self, session_id: str) -> int:
        """How many ``/events`` requests asked for a session's whole log."""
        return self.requests.count((session_id, None))

    # --- Feed -----------------------------------------------------------------------

    def _queue(self) -> asyncio.Queue:
        if self._feed is None:
            self._feed = asyncio.Queue()
        return self._feed

    def publish(self, record: SessionDescriptor) -> None:
        """Store a record and send it as a ``session`` feed event."""
        self.records[record.session_id] = record
        self._queue().put_nowait(("session", record))

    def drop_feed(self) -> None:
        """Fail the current feed connection."""
        self._queue().put_nowait(_DROP)

    def fail_feed(self, *errors: Exception) -> None:
        """Make the next ``feed`` connects raise these errors, in order."""
        self._feed_errors.extend(errors)

    async def feed(self):
        self.feed_connects += 1
        if self._feed_errors:
            raise self._feed_errors.pop(0)
        live = [r for r in self.records.values() if not r.ended]
        live.sort(key=lambda r: r.started_at, reverse=True)  # newest first, as the server
        yield "snapshot", live
        queue = self._queue()
        while True:
            item = await queue.get()
            if item is _DROP:
                raise OrchestratorError("feed dropped")
            yield item

    async def patch(self, session_id: str, body: dict) -> SessionDescriptor:
        self.patches.append((session_id, body))
        if self.patch_gate is not None:
            await self.patch_gate.wait()
        record = self.records.get(session_id)
        if record is None:
            raise OrchestratorError("session update failed: 404", 404)
        changes = dict(body)
        if "name" in changes:  # as the orchestrator: null resets the name to the ID
            name = changes["name"]
            changes["name"] = session_id if name is None else name
            changes["name_source"] = "id" if name is None else "user"
        record = msgspec.structs.replace(record, **changes)
        self.records[session_id] = record
        return record

    async def session(self, session_id: str) -> SessionDescriptor:
        self.fetched.append(session_id)
        await asyncio.sleep(0)
        record = self.records.get(session_id)
        if record is None:
            raise OrchestratorError("session request failed: 404", 404)
        return record

    # --- History and streams ------------------------------------------------------------

    def reply(self, *items: str | Exception) -> None:
        """Queue ``/events`` replies (an NDJSON body or an error to raise) before the log."""
        self._replies.extend(items)

    def reject_cursor_once(self) -> None:
        """Answer the next ``/events`` request with 409."""
        self._replies.append(CursorNotFound("cursor gone", 409))

    def fail_connects(self, *errors: Exception) -> None:
        """Make the next ``stream`` calls raise these errors, in order."""
        self._connect_errors.extend(errors)

    def frames_on_connect(self, *events) -> None:
        """Frames the next opened stream delivers at once."""
        self._next_frames.extend(events)

    async def events(self, session_id: str, after: str | None) -> str:
        self.requests.append((session_id, after))
        await asyncio.sleep(0)  # a real request yields; buffered frames arrive meanwhile
        body = self._read_events(session_id, after)
        if self.events_gate is not None:
            await self.events_gate.wait()
        return body

    def _read_events(self, session_id: str, after: str | None) -> str:
        if self._replies:
            item = self._replies.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        if after is None and session_id in self.bodies:
            return self.bodies[session_id]
        log = self.logs.get(session_id, [])
        if after is not None:
            ids = [event.id for event in log]
            if after not in ids:
                raise CursorNotFound(f"event {after} is not in the log", 409)
            log = log[ids.index(after) + 1 :]
        return "".join(encode_event(event) + "\n" for event in log)

    async def stream(self, session_id: str) -> FakeStream:
        self.stream_calls += 1
        if self.stream_gate is not None:
            await self.stream_gate.wait()
        if self._connect_errors:
            raise self._connect_errors.pop(0)
        stream = FakeStream(self._next_frames)
        self._next_frames = []
        self.streams.append(stream)
        self.streams_by_session.setdefault(session_id, []).append(stream)
        return stream

    async def delete(self, session_id: str) -> SessionDescriptor:
        self.deleted.append(session_id)
        await asyncio.sleep(0)
        if self.delete_error is not None:
            raise self.delete_error
        record = self.records.get(session_id)
        if record is None:
            raise OrchestratorError(f"No session with ID '{session_id}'", 404)
        stopped = msgspec.structs.replace(record, status="stopped")
        self.publish(stopped)
        return stopped

    async def create(self, workspace: str, backend: str) -> SessionDescriptor:
        self.created.append({"workspace": workspace, "backend": backend})
        await asyncio.sleep(0)
        if self.create_error is not None:
            raise self.create_error
        record = make_record(
            f"{workspace}-new{len(self.created):02d}",
            workspace=workspace,
            backend=backend,
            status="starting",
            started_at="2026-11-12T11:00:00+00:00",
        )
        self.publish(record)
        return record

    async def workspaces(self) -> list[Workspace]:
        await asyncio.sleep(0)
        if self.workspaces_error is not None:
            raise self.workspaces_error
        if self.workspace_list is not None:
            return list(self.workspace_list)
        names = sorted({record.workspace for record in self.records.values()})
        return [Workspace(name=name) for name in names]

    async def defaults(self) -> SessionDefaults:
        await asyncio.sleep(0)
        if self.defaults_error is not None:
            raise self.defaults_error
        return SessionDefaults(backend=self.default_backend)

    async def kiro_models(self) -> tuple[str, ...]:
        await asyncio.sleep(0)
        if self.kiro_models_error is not None:
            raise self.kiro_models_error
        return self.kiro_model_ids

    # --- Tasks ----------------------------------------------------------------------

    async def tasks(self) -> list:
        await asyncio.sleep(0)
        if self.tasks_error is not None:
            raise self.tasks_error
        return list(self.task_list)

    async def task(self, task_id: int):
        await asyncio.sleep(0)
        if self.task_error is not None:
            raise self.task_error
        for found in self.task_list:
            if found.id == task_id:
                return found
        raise RequestRefused(f"No task T-{task_id}", 404)

    async def task_counts(self) -> TaskCounts:
        self.counts_reads += 1
        await asyncio.sleep(0)
        if self.counts_error is not None:
            raise self.counts_error
        return self.counts

    async def approve_task(self, task_id: int):
        """Approve as the orchestrator does: a pending task becomes queued."""
        self.approved.append(task_id)
        await asyncio.sleep(0)
        if self.approve_error is not None:
            raise self.approve_error
        found = await self.task(task_id)
        if found.session_id is not None:
            raise RequestRefused("the task has started", 409)
        approved = msgspec.structs.replace(
            found, state="queued", approved_at="2026-11-12T11:00:00+00:00", approved_by="u1"
        )
        self.task_list = [approved if t.id == task_id else t for t in self.task_list]
        if found.state == "pending":
            self.counts = TaskCounts(
                pending=max(0, self.counts.pending - 1), queued=self.counts.queued + 1
            )
        return approved


class RecordingListener:
    """A ``SessionListener`` that records each call as ``(name, *args)``."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def names(self) -> list[str]:
        """Call names in order."""
        return [call[0] for call in self.calls]

    def of(self, name: str) -> list[tuple]:
        """Arguments of every call named ``name``."""
        return [call[1:] for call in self.calls if call[0] == name]

    def changes(self) -> list:
        """Every reported change, flattened."""
        return [change for (changes,) in self.of("changes") for change in changes]

    def on_changes(self, changes) -> None:
        self.calls.append(("changes", changes))

    def on_local(self, entry) -> None:
        self.calls.append(("local", entry))

    def on_status(self) -> None:
        self.calls.append(("status",))

    def on_turn(self) -> None:
        self.calls.append(("turn",))

    def on_question(self) -> None:
        self.calls.append(("question",))

    def on_loaded(self) -> None:
        self.calls.append(("loaded",))

    async def on_reset(self) -> None:
        self.calls.append(("reset",))

    def on_replay(self, active: bool) -> None:
        self.calls.append(("replay", active))


def make_controller(
    client: FakeOrchestrator | None = None, session_id: str = "s1", *, is_live=None
):
    """A ``SessionController`` over a fake client with a recording listener attached."""
    from archie_cli.tui.session import SessionController

    controller = SessionController(
        client or FakeOrchestrator(), session_id, f"archie-{session_id}", is_live=is_live
    )
    listener = RecordingListener()
    controller.attach(listener)
    return controller, listener


def local_texts(controller) -> list[str]:
    """Messages of the controller's client-error entries, in order."""
    return [entry.message for entry in controller.locals if entry.kind == "client_error"]


# --- App helpers ----------------------------------------------------------------------


def make_app(
    client: FakeOrchestrator | None = None,
    *,
    focus: str | None = "s1",
    profile: ProfileInfo = LOCAL_PROFILE,
):
    """An ``ArchieApp`` over a fake client; by default one idle session ``s1``."""
    from archie_cli.tui.app import ArchieApp

    if client is None:
        client = FakeOrchestrator(sessions=[make_record("s1")])
    return ArchieApp(client, profile=profile, focus=focus)


async def settle(pilot, predicate=None, *, tries: int = 50) -> None:
    """Let the app run until ``predicate()`` holds (or a few frames without one)."""
    for _ in range(tries if predicate is not None else 3):
        if predicate is not None and predicate():
            return
        await pilot.pause()
    if predicate is not None:
        assert predicate(), "condition not reached"


async def attached(app, pilot, session_id: str | None = None):
    """Wait until the pane shows ``session_id`` (or any session) and it has loaded."""

    def ready() -> bool:
        pane = app.pane
        return (
            pane is not None
            and pane.controller is not None
            and (session_id is None or app.current == session_id)
            and pane.controller.loaded
        )

    await settle(pilot, ready)
    return app.pane


async def apply_events(app, pilot, *events) -> None:
    """Apply events to the on-screen controller, then let the widgets update."""
    for event in events:
        app.controller.apply(event)
    await pilot.pause()
