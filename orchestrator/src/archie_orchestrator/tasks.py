"""Task rules over :class:`~archie_orchestrator.store.TaskStore`, and the task scheduler.

:class:`TaskService` validates requests, stores tasks and derives each task's state from
approval, ``session_id`` and the session record; :mod:`.tasks_api` calls it for a logged-in
operator and :mod:`.agent_api` for a session (create, list and get only, never approved,
within the ``tasks`` plugin's tool policy). :class:`TaskScheduler` starts a session for
each approved task that has none, oldest first, one a pass, within ``tasks.max_running``
and Docker's free memory, and sends the task's prompt as its first user message.
Store calls run in worker threads; tracker calls stay on the event loop, where the tracker's
records change.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import typing
import unicodedata
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import msgspec
from archie_shared.commands import ClientCommand, MessageCommand, SwitchModelCommand
from archie_shared.config import ConfigError
from archie_shared.events import AssistantMessage, ToolCall, UserMessage
from archie_shared.kiro import kiro_model_id
from archie_shared.models import load_models
from archie_shared.plugins.config import plugin_enabled, policy_snapshot
from archie_shared.plugins.manifest import LoadedPlugin, load_manifests
from archie_shared.schemas import NexusConfig, expand_workspace_root, session_model_for_tier
from archie_shared.session import SessionDescriptor
from archie_shared.session.log import SessionLog
from archie_shared.tasks import (
    MODEL_MAX,
    PROMPT_MAX,
    TITLE_MAX,
    TaskRecord,
    TaskState,
    TaskView,
    format_task_id,
    parse_task_id,
)

from archie_orchestrator import workspaces
from archie_orchestrator.store import TaskStore, now_iso

if TYPE_CHECKING:
    from archie_orchestrator.docker import MemoryView
    from archie_orchestrator.tracker import SessionTracker

log = logging.getLogger(__name__)

TICK_INTERVAL = 5.0
"""Seconds between scheduler passes when nothing wakes it."""
UNDELIVERED_AFTER = 120.0
"""Seconds after its session started that a task with no prompt in the log is
``undelivered`` (D7a)."""

BACKENDS = ("native", "kiro")
TIERS = ("light", "standard", "deep")
CREATE_FIELDS = frozenset({"title", "prompt", "workspace", "backend", "tier", "model", "approve"})
EDIT_FIELDS = CREATE_FIELDS
"""What a PATCH may carry: every field is optional there."""
AGENT_CREATE_FIELDS = frozenset({"title", "prompt", "workspace", "backend", "tier"})
"""What a session may set: no approval and no model (the operator's override)."""
AGENT_LIST_DEFAULT = 20
AGENT_LIST_MAX = 100
TASKS_PLUGIN = "tasks"
"""The plugin whose tool policy gates a session's task operations."""
SESSION_GATES = {"create": "write", "list": "read", "get": "read"}
"""The ``tasks`` policy block each session operation needs."""
GATE_OFF = {
    "write": "creating tasks is disabled by policy",
    "read": "reading tasks is disabled by policy",
}

UNTRUSTED_TOOLS = frozenset({"web_fetch", "web_search"})
"""Core tools whose results are outside content (D9)."""
UNTRUSTED_PLUGINS = ("google", "slack", "jira", "notion", "incident_io")
"""Plugins that read mail, chat, trackers or documents; their namespaces come from their
manifests (D9)."""
TOOL_NAME_PREFIXES = ("@archie/", "archie___", "archie/")
"""Prefixes a Kiro session's log may put on Archie's tool names; stripped before matching.
Kiro's translator already logs ``@archie/<name>`` calls as ``<name>``."""


class TaskError(Exception):
    """A task operation that can't be done; ``status`` is the HTTP status to answer with.

    ``field`` names the request field at fault (``title``, ``prompt``, ``workspace``,
    ``backend``, ``tier`` or ``model``), so a form can show the message beside it; None
    when the error isn't about one field.
    """

    def __init__(self, message: str, status: int = 400, *, field: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.field = field


def derive_state(record: TaskRecord, session: SessionDescriptor | None) -> TaskState:
    """A task's state: ``pending`` until approved, ``queued`` until it has a session, then
    the live session's status, or ``ended`` once the session has ended or has no row."""
    if record.session_id is None:
        return "queued" if record.approved_at is not None else "pending"
    if session is None or session.ended:
        return "ended"
    return typing.cast(TaskState, session.status)  # every live status is a state


def make_view(
    record: TaskRecord, session: SessionDescriptor | None, *, undelivered: bool = False
) -> TaskView:
    """The API's view of a task: the row, its derived state and its session's status."""
    return TaskView(
        **msgspec.structs.asdict(record),
        state=derive_state(record, session),
        unseen=session.unseen if session is not None else False,
        session_status=session.status if session is not None else None,
        session_error=session.error if session is not None else None,
        undelivered=undelivered,
    )


def model_error(
    model: str, backend: str, config: NexusConfig, catalog: Mapping[str, object]
) -> str | None:
    """Why a session on ``backend`` can't switch to ``model``, or None when it can (D8).

    ``native`` takes a key from the model catalogue; ``kiro`` takes ``kiro/<id>`` with an
    id from ``kiro.models``.
    """
    if backend == "kiro":
        model_id = kiro_model_id(model)
        if model_id is None or model_id not in config.kiro.models:
            return f"model '{model}' isn't a Kiro model: use kiro/<id> with an id from kiro.models"
        return None
    if model not in catalog:
        return f"model '{model}' isn't a model in the catalogue"
    return None


def resolve_model(record: TaskRecord, config: NexusConfig) -> str | None:
    """The model a task's session switches to first: its ``model``, else its tier's model on
    its backend (``global.backend`` when it has none), else None (no switch)."""
    if record.model is not None:
        return record.model
    if record.tier is None:
        return None
    return session_model_for_tier(config, record.backend or config.global_.backend, record.tier)


def _has_root_prompt(path: Path) -> bool:
    """Whether a session log holds a root ``user_message``; False when there is no log."""
    if not path.exists():
        return False
    return any(
        isinstance(event, UserMessage) and event.scope is None for event in SessionLog(path).read()
    )


def read_last_reply(path: Path) -> str | None:
    """The last non-empty root ``assistant_message`` in a session log (D10); None when
    there is none or no log."""
    if not path.exists():
        return None
    reply = None
    for event in SessionLog(path).read():
        if isinstance(event, AssistantMessage) and event.scope is None and event.content.strip():
            reply = event.content
    return reply


def trim_reply(text: str, limit: int) -> str:
    """``text`` cut to at most ``limit`` characters, ending in an ellipsis when cut."""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def bare_tool_name(name: str) -> str:
    """A logged tool name without a Kiro MCP prefix (:data:`TOOL_NAME_PREFIXES`)."""
    for prefix in TOOL_NAME_PREFIXES:
        if name.startswith(prefix):
            return name.removeprefix(prefix)
    return name


def untrusted_namespaces(manifests: Mapping[str, LoadedPlugin]) -> frozenset[str]:
    """The exec namespaces of the :data:`UNTRUSTED_PLUGINS` that have a manifest."""
    return frozenset(
        namespace
        for name in UNTRUSTED_PLUGINS
        if name in manifests
        for namespace in manifests[name].manifest.namespaces
    )


def _namespace_pattern(namespaces: frozenset[str]) -> re.Pattern[str] | None:
    """Matches a call or attribute on one of ``namespaces`` in exec source (``slack.x``)."""
    if not namespaces:
        return None
    names = "|".join(re.escape(name) for name in sorted(namespaces))
    return re.compile(rf"(?<![\w.])(?:{names})\s*\.\s*[A-Za-z_]")


def is_untrusted_call(event: ToolCall, namespaces: re.Pattern[str] | None) -> bool:
    """Whether a tool call read outside content (D9): ``web_fetch`` or ``web_search``, a
    ``shell`` command that runs ``agent-browser``, or an ``exec`` whose source uses a
    namespace that ``namespaces`` matches."""
    name = bare_tool_name(event.name)
    if name in UNTRUSTED_TOOLS:
        return True
    if name == "shell":
        command = event.input.get("command")
        return isinstance(command, str) and "agent-browser" in command
    if name == "exec" and namespaces is not None:
        source = event.input.get("source")
        return isinstance(source, str) and namespaces.search(source) is not None
    return False


def read_untrusted(path: Path, namespaces: frozenset[str]) -> bool:
    """Whether any tool call in a session log, in any scope, read outside content; False
    when there is no log."""
    if not path.exists():
        return False
    pattern = _namespace_pattern(namespaces)
    return any(
        isinstance(event, ToolCall) and is_untrusted_call(event, pattern)
        for event in SessionLog(path).read()
    )


class TaskService:
    """Validated task operations for operators: create, edit, approve, delete and Run again.

    Args:
        db: The canonical database (``archie.db``), already migrated; session logs are
            read from ``sessions/`` beside it.
        tracker: The session tracker, read for each task's session record.
        config: Returns the current config, read to check a task's model; the app passes
            the config source's ``get`` (the default, the built-in defaults, suits tests).
        catalog: Returns the native model catalogue.
        manifests: Returns the plugin manifests, read for the namespaces of the plugins
            that make a session's tasks ``untrusted``.
        now: Returns the current time as ISO 8601 (tests may pass their own clock).
    """

    def __init__(
        self,
        db: Path,
        tracker: SessionTracker,
        *,
        config: Callable[[], NexusConfig] = NexusConfig,
        catalog: Callable[[], Mapping[str, object]] = load_models,
        manifests: Callable[[], Mapping[str, LoadedPlugin]] = load_manifests,
        now: Callable[[], str] = now_iso,
    ) -> None:
        self.store = TaskStore(db)
        self.tracker = tracker
        self.config = config
        self.catalog = catalog
        self.manifests = manifests
        self.now = now
        self.on_approved: Callable[[], None] | None = None
        """Called when a task becomes approved (the app sets the scheduler's ``wake``)."""
        self._delivered: set[str] = set()  # task sessions whose log holds the prompt
        self._undelivered_logged: set[int] = set()  # tasks already logged as undelivered

    async def create(self, data: Mapping[str, Any], *, user_id: str | None) -> TaskView:
        """Store an operator's task, approved at once when ``approve`` is true.

        Raises:
            TaskError: 400 for a missing, unknown or bad field; 413 for a prompt over
                :data:`~archie_shared.tasks.PROMPT_MAX` bytes.
        """
        _check_fields(data, CREATE_FIELDS)
        approve = _approve(data)
        title = _title(data.get("title"))
        prompt = _prompt(data.get("prompt"))
        workspace = _workspace(data.get("workspace"))
        backend = _choice(data.get("backend"), "backend", BACKENDS)
        tier = _choice(data.get("tier"), "tier", TIERS)
        model = _model(data.get("model"))
        if model is not None:
            self.check_model(model, backend)
        await self.check_workspace(workspace)
        now = self.now()
        record = await asyncio.to_thread(
            self.store.insert,
            title=title,
            prompt=prompt,
            workspace=workspace,
            backend=backend,
            tier=tier,
            model=model,
            created_by=user_id,
            created_at=now,
            approved_at=now if approve else None,
            approved_by=user_id if approve else None,
        )
        log.info(
            "Task %s created%s by %s",
            format_task_id(record.id),
            " and approved" if approve else "",
            user_id or "an unknown user",
        )
        if approve:
            self._approved()
        return await self.view(record)

    async def create_for_session(self, data: Mapping[str, Any], *, session_id: str) -> TaskView:
        """Store a session's task, always pending (D9, D17).

        ``workspace`` defaults to the session's and ``backend`` to None (``global.backend``).
        ``created_from`` is the session, ``created_by`` its owner, and ``untrusted`` is set
        when the session's log shows it read web, mail, chat or tracker content.

        Args:
            data: ``title``, ``prompt`` and optionally ``workspace``, ``backend`` and
                ``tier``. Anything else, approval and ``model`` included, is refused.
            session_id: The calling session, already authenticated.

        Raises:
            TaskError: 400 for a missing, unknown or bad field, a workspace that doesn't
                exist or a caller with no record; 413 for a prompt over
                :data:`~archie_shared.tasks.PROMPT_MAX` bytes.
        """
        _check_fields(data, AGENT_CREATE_FIELDS)
        title = _title(data.get("title"))
        prompt = _prompt(data.get("prompt"))
        backend = _choice(data.get("backend"), "backend", BACKENDS)
        tier = _choice(data.get("tier"), "tier", TIERS)
        if data.get("workspace") is not None:
            workspace = _workspace(data["workspace"])
        else:
            caller = await self.tracker.get(session_id)
            if caller is None:
                raise TaskError(f"session {session_id} has no record")
            workspace = caller.workspace
        await self.check_workspace(workspace)
        owner = await asyncio.to_thread(self.tracker.store.owner_id, session_id)
        untrusted = await self.untrusted(session_id)
        record = await asyncio.to_thread(
            self.store.insert,
            title=title,
            prompt=prompt,
            workspace=workspace,
            backend=backend,
            tier=tier,
            created_by=owner,
            created_from=session_id,
            untrusted=untrusted,
            created_at=self.now(),
        )
        log.info(
            "Task %s created by session %s%s; pending approval",
            format_task_id(record.id),
            session_id,
            " (untrusted)" if untrusted else "",
        )
        return await self.view(record)

    async def untrusted(self, session_id: str) -> bool:
        """Whether a session's log shows it read outside content (D9).

        An unreadable log or manifest set is logged and counts as False: the flag is a
        warning to the operator, not a block.
        """
        try:
            namespaces = untrusted_namespaces(await asyncio.to_thread(self.manifests))
        except Exception as exc:  # noqa: BLE001 — fall back to the core tools alone
            log.warning("Cannot read the plugin manifests for the untrusted check: %s", exc)
            namespaces = frozenset()
        try:
            return await asyncio.to_thread(read_untrusted, self.log_path(session_id), namespaces)
        except Exception as exc:  # noqa: BLE001 — the flag is a heuristic warning
            log.warning("Cannot read session %s's log for the untrusted check: %s", session_id, exc)
            return False

    async def get(self, task_id: int) -> TaskView:
        """One task's view.

        Raises:
            TaskError: 404 when there is no such task.
        """
        record = await asyncio.to_thread(self.store.get, task_id)
        if record is None:
            raise _not_found(task_id)
        return await self.view(record)

    async def list(self, limit: int | None = None, offset: int = 0) -> list[TaskView]:
        """Tasks' views, newest first: ``limit`` of them (every one when None) after
        skipping ``offset``, both applied in the query."""
        records = await asyncio.to_thread(self.store.list, limit, offset)
        return [await self.view(record) for record in records]

    async def unended_and_recent(self, ended: int) -> list[TaskView]:
        """The views the web list buckets (D22): every task with no session or a live one,
        and the ``ended`` most recently started of the rest."""
        live = self.tracker.live_ids()
        records = await asyncio.to_thread(self.store.unended_and_recent, live, ended)
        return [await self.view(record) for record in records]

    async def check_session_policy(self, operation: str) -> None:
        """Refuse a session's ``create``, ``list`` or ``get`` that the ``tasks`` plugin's
        state or tool policy turns off: ``create`` needs its write block, the others its
        read block. The plugin enforces the same gates in the session; this holds for any
        caller of the agent route. Another ``operation`` is left to the caller.

        Raises:
            TaskError: 403 when the plugin is disabled or missing, the block is off, or the
                config or manifests can't be read (fail closed).
        """
        gate = SESSION_GATES.get(operation)
        if gate is None:
            return
        try:
            config = self.config()
            manifests = dict(await asyncio.to_thread(self.manifests))
        except Exception as exc:  # noqa: BLE001 — unknown policy: refuse
            log.warning("Cannot read the tasks plugin's policy: %s", exc)
            raise TaskError("cannot check the tasks plugin's policy", 403) from None
        if TASKS_PLUGIN not in manifests:
            raise TaskError("the tasks plugin isn't installed", 403)
        if not plugin_enabled(TASKS_PLUGIN, config.plugins, manifests):
            raise TaskError("the tasks plugin is disabled", 403)
        block = policy_snapshot(config.plugins, manifests).get(TASKS_PLUGIN, {}).get(gate, {})
        if not block.get("enabled"):
            raise TaskError(GATE_OFF[gate], 403)

    async def agent_get(self, data: Mapping[str, Any]) -> TaskView:
        """A session's ``get``: ``{"id": 42}`` or ``{"id": "T-42"}``.

        Raises:
            TaskError: 400 for a bad body or id; 404 when there is no such task.
        """
        _check_fields(data, frozenset({"id"}))
        return await self.get(parse_id(data.get("id")))

    async def agent_list(self, data: Mapping[str, Any]) -> list[TaskView]:
        """A session's ``list``: the newest tasks, ``{"limit": n}`` (1-100, default 20).

        Raises:
            TaskError: 400 for a bad body or limit.
        """
        _check_fields(data, frozenset({"limit"}))
        limit = data.get("limit", AGENT_LIST_DEFAULT)
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TaskError(f"limit must be an integer from 1 to {AGENT_LIST_MAX}")
        if not 1 <= limit <= AGENT_LIST_MAX:
            raise TaskError(f"limit must be an integer from 1 to {AGENT_LIST_MAX}")
        return await self.list(limit)

    async def approve(self, task_id: int, *, user_id: str | None) -> TaskView:
        """Approve a task that hasn't started; an approved one is returned unchanged.

        Raises:
            TaskError: 404 when there is no such task; 409 when it has started.
        """
        before = await asyncio.to_thread(self.store.get, task_id)
        if before is None:
            raise _not_found(task_id)
        if before.session_id is not None:
            raise _started(task_id)
        record = await asyncio.to_thread(
            self.store.approve, task_id, approved_by=user_id, now=self.now()
        )
        if record is None:
            raise _not_found(task_id)
        if record.session_id is not None:
            raise _started(task_id)  # started meanwhile
        if before.approved_at is None:
            log.info(
                "Task %s approved by %s", format_task_id(task_id), user_id or "an unknown user"
            )
        self._approved()
        return await self.view(record)

    async def update(
        self, task_id: int, data: Mapping[str, Any], *, user_id: str | None
    ) -> TaskView:
        """Edit a task that hasn't started (D13).

        Only the fields given change; ``backend``, ``tier`` and ``model`` may be None to
        clear them. A field given with its stored value is no change. Any change clears the
        approval unless ``approve`` is true, which approves the task in the same write
        ("Save & approve"); every write sets a new ``updated_at``. With no change,
        ``approve: true`` approves the task as :meth:`approve` does and otherwise the task
        is returned unchanged.

        Raises:
            TaskError: 400 for an unknown or bad field, a model the task's backend can't
                use or a workspace that doesn't exist; 404 when there is no such task; 409
                when it has started; 413 for a prompt over
                :data:`~archie_shared.tasks.PROMPT_MAX` bytes.
        """
        _check_fields(data, EDIT_FIELDS)
        approve = _approve(data)
        given = {name: parse(data[name]) for name, parse in _PARSERS.items() if name in data}
        before = await asyncio.to_thread(self.store.get, task_id)
        if before is None:
            raise _not_found(task_id)
        if before.session_id is not None:
            raise _started(task_id)
        changes = {name: value for name, value in given.items() if getattr(before, name) != value}
        model = typing.cast(str | None, changes.get("model", before.model))
        if model is not None and ("model" in changes or "backend" in changes):
            self.check_model(model, typing.cast(str | None, changes.get("backend", before.backend)))
        if "workspace" in changes:
            await self.check_workspace(typing.cast(str, changes["workspace"]))
        if not changes:
            if approve:
                return await self.approve(task_id, user_id=user_id)
            return await self.view(before)
        edited = await asyncio.to_thread(
            self.store.edit,
            task_id,
            fields=changes,
            approved_by=user_id,
            approve=approve,
            now=self.now(),
        )
        after = await asyncio.to_thread(self.store.get, task_id)
        if after is None:
            raise _not_found(task_id)  # deleted meanwhile
        if not edited:
            raise _started(task_id)  # started meanwhile
        log.info(
            "Task %s edited (%s)%s by %s",
            format_task_id(task_id),
            ", ".join(sorted(changes)),
            " and approved" if approve else "",
            user_id or "an unknown user",
        )
        if approve:
            self._approved()
        return await self.view(after)

    async def delete(self, task_id: int) -> None:
        """Delete a task in any state (D14). A live session started for it keeps running.

        Raises:
            TaskError: 404 when there is no such task.
        """
        if not await asyncio.to_thread(self.store.delete, task_id):
            raise _not_found(task_id)
        self._undelivered_logged.discard(task_id)
        log.info("Task %s deleted", format_task_id(task_id))

    async def run_again(self, task_id: int, *, user_id: str | None) -> TaskView:
        """A new task copying another's title, prompt, settings and ``untrusted`` flag,
        created and approved by ``user_id`` (D15). Its ``created_from`` is None.

        The copy isn't checked again: a workspace or model that no longer works fails
        its start, which returns it to pending with the reason in ``last_error``.

        Raises:
            TaskError: 404 when there is no such task.
        """
        source = await asyncio.to_thread(self.store.get, task_id)
        if source is None:
            raise _not_found(task_id)
        now = self.now()
        record = await asyncio.to_thread(
            self.store.insert,
            title=source.title,
            prompt=source.prompt,
            workspace=source.workspace,
            backend=source.backend,
            tier=source.tier,
            model=source.model,
            created_by=user_id,
            untrusted=source.untrusted,
            created_at=now,
            approved_at=now,
            approved_by=user_id,
        )
        log.info(
            "Task %s created from %s and approved by %s",
            format_task_id(record.id),
            format_task_id(task_id),
            user_id or "an unknown user",
        )
        self._approved()
        return await self.view(record)

    async def counts(self) -> dict[str, int]:
        """How many tasks are ``pending`` and ``queued``, from the table alone."""
        return await asyncio.to_thread(self.store.counts)

    async def check_workspace(self, name: str) -> None:
        """Check that ``name`` is a workspace under ``global.workspace_root`` (D17).

        Raises:
            TaskError: 400 when it isn't, or the config that tells can't be read.
        """
        try:
            root = expand_workspace_root(self.config())
        except ConfigError as exc:
            raise TaskError(
                f"cannot check the workspace: the config is invalid: {exc}", field="workspace"
            ) from None
        try:
            if name.startswith("."):
                raise ValueError(name)
            await asyncio.to_thread(workspaces.read_workspace, root, name)
        except (ValueError, OSError):  # OSError: a name too long for the filesystem
            raise TaskError(f"no workspace named '{name}'", field="workspace") from None

    def check_model(self, model: str, backend: str | None) -> None:
        """Check an operator's model against the backend the task will run on (D8).

        Args:
            model: The trimmed model key.
            backend: The task's backend; None means ``global.backend``.

        Raises:
            TaskError: 400 when the backend can't use the model, or the config that
                tells can't be read.
        """
        try:
            config = self.config()
        except ConfigError as exc:
            raise TaskError(
                f"cannot check the model: the config is invalid: {exc}", field="model"
            ) from None
        error = model_error(model, backend or config.global_.backend, config, self.catalog())
        if error is not None:
            raise TaskError(error, field="model")

    async def view(self, record: TaskRecord) -> TaskView:
        """A record's view, with the state read from its session's record."""
        session = None
        if record.session_id is not None:
            session = await self.tracker.get(record.session_id)
        undelivered = await self._undelivered(record, session)
        return make_view(record, session, undelivered=undelivered)

    async def with_last_reply(self, view: TaskView, *, limit: int | None = None) -> TaskView:
        """``view`` with ``last_reply`` read from its session's log (D10).

        Args:
            view: A task's view; one with no session is returned unchanged.
            limit: Trim the reply to this many characters (lists show 500).

        An unreadable log is logged and leaves ``last_reply`` None.
        """
        if view.session_id is None:
            return view
        try:
            reply = await asyncio.to_thread(read_last_reply, self.log_path(view.session_id))
        except Exception as exc:  # noqa: BLE001 — a missing reply mustn't break a page
            log.warning(
                "Task %s: cannot read session %s's log for its last reply: %s",
                format_task_id(view.id),
                view.session_id,
                exc,
            )
            return view
        if reply is not None and limit is not None:
            reply = trim_reply(reply, limit)
        return msgspec.structs.replace(view, last_reply=reply)

    def log_path(self, session_id: str) -> Path:
        """A session's event log, as the tracker keeps it: ``<home>/sessions/<id>.jsonl``."""
        return self.store.db.parent / "sessions" / f"{session_id}.jsonl"

    async def _undelivered(self, record: TaskRecord, session: SessionDescriptor | None) -> bool:
        """Whether a started task's prompt looks lost (D7a): its session is live, started
        over :data:`UNDELIVERED_AFTER` seconds ago, the tracker no longer holds its first
        messages and its log has no root user message.

        Logged with the task id the first time it is found. A log that holds the prompt is
        remembered, so it is read at most until then; an unreadable log counts as
        delivered.
        """
        session_id = record.session_id
        if session_id is None or session is None or session.ended or record.started_at is None:
            return False
        if self.tracker.has_pending_first_messages(session_id):
            return False  # not sent yet: the tracker still holds the prompt
        if session_id in self._delivered:
            return False
        try:
            started = datetime.fromisoformat(record.started_at)
            age = (datetime.fromisoformat(self.now()) - started).total_seconds()
        except ValueError:
            return False
        if age <= UNDELIVERED_AFTER:
            return False
        try:
            prompted = await asyncio.to_thread(_has_root_prompt, self.log_path(session_id))
        except Exception as exc:  # noqa: BLE001 — an unreadable log isn't a lost prompt
            log.warning(
                "Task %s: cannot read session %s's log: %s",
                format_task_id(record.id),
                session_id,
                exc,
            )
            return False
        if prompted:
            self._delivered.add(session_id)
            return False
        if record.id not in self._undelivered_logged:
            self._undelivered_logged.add(record.id)
            log.warning(
                "Task %s: prompt not delivered to session %s (started %s); run it again or "
                "send the prompt in the session",
                format_task_id(record.id),
                session_id,
                record.started_at,
            )
        return True

    def _approved(self) -> None:
        if self.on_approved is not None:
            self.on_approved()


def first_messages(record: TaskRecord, model: str | None) -> list[ClientCommand]:
    """What a task's session is sent first: a switch to ``model`` (its resolved model) when
    there is one, then the prompt, verbatim."""
    commands: list[ClientCommand] = []
    if model is not None:
        commands.append(SwitchModelCommand(model_key=model))
    commands.append(MessageCommand(content=record.prompt))
    return commands


class TaskScheduler:
    """Start a session for each approved task that has none, oldest first, one a pass.

    A pass starts nothing while ``tasks.max_running`` tasks have a live session (any
    status short of ended, idle included) or are being started (D12), or while Docker's
    free memory is less than the most a running session uses now (always enough when none
    runs); one start a pass lets the next pass measure the new session first.

    A pass creates the session with the task's first messages held, then claims the task
    (stores ``session_id`` and ``started_at`` if the task is unchanged since the pass read
    it), then releases the messages, which the tracker sends once the agent is ready. If
    the claim fails the messages are dropped and the session stopped. If the session can't
    be created, the task returns to pending with the reason in ``last_error``. It runs every
    :data:`TICK_INTERVAL` seconds and whenever :meth:`wake` is called.

    The task's model, or its tier's model on its backend, is checked before the session is
    created and sent as a ``SwitchModelCommand`` before the prompt; a model that doesn't
    resolve or isn't usable takes the start-failure path.

    Args:
        service: The task service; its tracker starts the sessions.
        config: Returns the current config; a :class:`ConfigError` skips the pass.
        memory: Returns Docker's :class:`~archie_orchestrator.docker.MemoryView` (the
            runtime's ``memory``); if it raises, the pass starts nothing and logs it.
            None skips the check (runtimes without Docker, such as test fakes).
    """

    def __init__(
        self,
        service: TaskService,
        *,
        config: Callable[[], NexusConfig],
        memory: Callable[[], MemoryView] | None = None,
    ) -> None:
        self.service = service
        self._config = config
        self._memory = memory
        self._starting: set[int] = set()  # tasks whose start is under way
        self._memory_short = False  # the last check found too little memory
        self._wakeup = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None

    def wake(self, *_: object) -> None:
        """Run a pass soon. Safe from any thread."""
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is None or running is loop:
            self._wakeup.set()
        else:
            loop.call_soon_threadsafe(self._wakeup.set)

    def on_session(self, record: SessionDescriptor) -> None:
        """Tracker listener: a session that ended may free a slot, so look again."""
        if record.ended:
            self.wake()

    async def run(self) -> None:
        """Pass after pass until cancelled; a failed pass is logged."""
        self._loop = asyncio.get_running_loop()
        while True:
            self._wakeup.clear()
            try:
                await self.start_next()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the scheduler must outlive one bad pass
                log.exception("Task scheduler pass failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), TICK_INTERVAL)

    async def start_next(self) -> TaskRecord | None:
        """One pass: start the oldest approved task with no session, if capacity and
        memory allow.

        Returns:
            The claimed task, or None when none was started.
        """
        store = self.service.store
        queued = await asyncio.to_thread(store.queued)
        if not queued:
            return None
        try:
            config = self._config()
        except ConfigError as exc:
            log.warning("Not starting tasks: the config is invalid: %s", exc)
            return None
        record = queued[0]
        running = await self.running()
        if running >= config.tasks.max_running:
            log.debug(
                "Not starting %s: %d of %d task sessions run",
                format_task_id(record.id),
                running,
                config.tasks.max_running,
            )
            return None
        if not await self._memory_allows(record):
            return None
        self._starting.add(record.id)
        try:
            return await self._start(record, config)
        finally:
            self._starting.discard(record.id)

    async def running(self) -> int:
        """Tasks whose session is live (any status short of ended), plus those being
        started."""
        live = self.service.tracker.live_ids()
        started = await asyncio.to_thread(self.service.store.with_sessions, live) if live else ()
        return len(started) + len(self._starting)

    async def _memory_allows(self, record: TaskRecord) -> bool:
        """Whether Docker has as much free memory as the largest running session uses."""
        if self._memory is None:
            return True
        try:
            view = await asyncio.to_thread(self._memory)
        except Exception as exc:  # noqa: BLE001 — unknown memory: start nothing, try later
            log.warning("Not starting tasks: cannot read Docker's memory: %s", exc)
            return False
        short = view.free < view.largest_session
        if short and not self._memory_short:
            log.info(
                "Not starting %s: Docker has %d bytes free and a running session uses %d",
                format_task_id(record.id),
                view.free,
                view.largest_session,
            )
        self._memory_short = short
        return not short

    async def _start(self, record: TaskRecord, config: NexusConfig) -> TaskRecord | None:
        service = self.service
        tracker = service.tracker
        label = format_task_id(record.id)
        backend = record.backend or config.global_.backend
        try:
            model = resolve_model(record, config)
            if model is not None:
                error = model_error(model, backend, config, service.catalog())
                if error is not None:
                    raise TaskError(error)
            session = await tracker.create(
                record.workspace,
                backend=backend,
                name=record.title,
                config=config,
                owner_id=record.approved_by,
                name_source="agent",
                first_messages=first_messages(record, model),
            )
        except Exception as exc:  # noqa: BLE001 — any failure before a session exists
            reason = str(exc) or type(exc).__name__
            log.warning("Task %s not started: %s", label, reason)
            try:
                await asyncio.to_thread(
                    service.store.clear_approval,
                    record.id,
                    last_error=reason,
                    now=service.now(),
                )
            except Exception as write_exc:  # noqa: BLE001 — logged; the next pass retries
                log.error("Task %s: cannot record the start failure: %s", label, write_exc)
            return None
        session_id = session.session_id
        try:
            claimed = await asyncio.to_thread(
                service.store.claim,
                record.id,
                session_id=session_id,
                started_at=session.started_at,
                expected_updated_at=record.updated_at,
                now=service.now(),
            )
        except Exception as exc:  # noqa: BLE001 — treated as a lost claim
            log.error("Task %s: cannot claim it for session %s: %s", label, session_id, exc)
            claimed = False
        if not claimed:
            log.warning(
                "Task %s changed while session %s started; stopping the session",
                label,
                session_id,
            )
            tracker.drop_first_messages(session_id)
            try:
                await tracker.cancel_start(session_id)
            except Exception as exc:  # noqa: BLE001 — logged; the task row is untouched
                log.warning("Task %s: cannot stop session %s: %s", label, session_id, exc)
            return None
        log.info("Task %s started in session %s", label, session_id)
        await tracker.release_first_messages(session_id)
        return await asyncio.to_thread(service.store.get, record.id)


# ---------------------------------------------------------------------------
# Field checks
# ---------------------------------------------------------------------------


def parse_id(value: object) -> int:
    """A task id such as ``42`` or ``T-42``.

    Raises:
        TaskError: 400 when it is neither.
    """
    try:
        return parse_task_id(value)
    except ValueError:
        raise TaskError("id must be a task id such as 42 or T-42") from None


def _check_fields(data: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise TaskError(f"unknown field{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}")


def _approve(data: Mapping[str, Any]) -> bool:
    approve = data.get("approve", False)
    if not isinstance(approve, bool):
        raise TaskError("approve must be true or false")
    return approve


def _not_found(task_id: int) -> TaskError:
    return TaskError(f"task {format_task_id(task_id)} not found", 404)


def _started(task_id: int) -> TaskError:
    return TaskError(f"task {format_task_id(task_id)} has already started", 409)


def _has_control(text: str) -> bool:
    return any(unicodedata.category(char) == "Cc" for char in text)


def _title(value: object) -> str:
    if not isinstance(value, str):
        raise TaskError("title must be a string", field="title")
    if _has_control(value):
        raise TaskError("title must not contain control characters such as newlines", field="title")
    title = value.strip()
    if not 1 <= len(title) <= TITLE_MAX:
        raise TaskError(f"title must be 1-{TITLE_MAX} characters", field="title")
    return title


def _prompt(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaskError("prompt must be a non-blank string", field="prompt")
    if len(value.encode("utf-8", "surrogatepass")) > PROMPT_MAX:
        raise TaskError(f"prompt must be at most {PROMPT_MAX // 1024} KiB", 413, field="prompt")
    return value


def _workspace(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or _has_control(value):
        raise TaskError("workspace must be a workspace name", field="workspace")
    return value.strip()


def _choice(value: object, name: str, allowed: tuple[str, ...]) -> str | None:
    if value is None:
        return None
    if value not in allowed:
        raise TaskError(f"{name} must be one of {', '.join(allowed)}", field=name)
    return str(value)


def _model(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _has_control(value):
        raise TaskError("model must be a model key", field="model")
    model = value.strip()
    if not 1 <= len(model) <= MODEL_MAX:
        raise TaskError(f"model must be 1-{MODEL_MAX} characters", field="model")
    return model


_PARSERS: dict[str, Callable[[object], object]] = {
    "title": _title,
    "prompt": _prompt,
    "workspace": _workspace,
    "backend": lambda value: _choice(value, "backend", BACKENDS),
    "tier": lambda value: _choice(value, "tier", TIERS),
    "model": _model,
}
"""Each editable field's check (D20), which returns the value to store."""


def field_errors(data: Mapping[str, Any]) -> list[TaskError]:
    """The format error of each field given in ``data``, for a form that shows them all at
    once; the service's own checks stop at the first. Workspace existence and the model's
    fit with the backend are the service's checks, not these."""
    errors = []
    for name, parse in _PARSERS.items():
        if name in data:
            try:
                parse(data[name])
            except TaskError as exc:
                errors.append(exc)
    return errors
