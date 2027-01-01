"""Tell running agents to sync when the stored config or credentials change (issue #123).

Agents sync on their own every 5 minutes (``archie_agent.host_config.SYNC_INTERVAL``).
:func:`agent_notify_loop` checks a change fingerprint every :data:`NOTIFY_INTERVAL`
seconds: the config source's signature (``config.yaml``'s stat and each stored document's
revision) and each stored credential's ``updated_at``. Watching the store rather than its
callers catches every writer: logins, the Settings pages, the OAuth refresh loop, the
one-time imports and a key reset.

When the fingerprint changes, :class:`AgentNotifier` sends ``POST /sync`` with no body to
every live session's agent on ``127.0.0.1:<published port>``, the path the proxy already
uses. The nudge carries no values: the agent then syncs through the authenticated
``POST /api/agent/sync``. A nudge that fails (the agent is starting, stopping, or predates
the ``/sync`` route) is logged at debug and not retried; that agent catches up on its own
sync. Writers never wait for any of this.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Hashable
from typing import TYPE_CHECKING

import httpx
from archie_shared.config import ConfigError

from archie_orchestrator.config_source import ConfigSource, config_source
from archie_orchestrator.proxy import AgentEndpoint

if TYPE_CHECKING:
    from archie_orchestrator.credential_store import CredentialStore
    from archie_orchestrator.tracker import SessionTracker

log = logging.getLogger(__name__)

NOTIFY_INTERVAL = 10.0
"""Seconds between checks for a changed config or credential."""
NUDGE_TIMEOUT = 2.0
"""Seconds one agent may take to accept a nudge."""
SYNC_ROUTE = "/sync"
"""The agent's route that makes it sync now."""

_UNSET = object()


def change_fingerprint(
    credentials: CredentialStore, source: ConfigSource = config_source
) -> Hashable:
    """A value that changes whenever the stored config or any stored credential changes.

    Reads no secret and needs no key.

    Raises:
        ConfigError: The config documents can't be read.
        sqlite3.Error: The credentials can't be read.
        OSError: ``config.yaml`` can't be checked.
    """
    return (source.signature(), credentials.fingerprint())


def live_endpoints(tracker: SessionTracker) -> list[AgentEndpoint]:
    """Every live session whose agent has a port, from the tracker's memory."""
    endpoints = []
    for session_id in sorted(tracker.live_ids()):
        port = tracker.port(session_id)
        if port is not None:
            endpoints.append(AgentEndpoint(session_id=session_id, port=port))
    return endpoints


class AgentNotifier:
    """Nudges running agents to sync when the fingerprint changes.

    Args:
        endpoints: Returns the agents to nudge.
        fingerprint: Returns the current fingerprint (see :func:`change_fingerprint`); run
            in a thread.
        client: The HTTP client for the nudges.
        timeout: Seconds one agent may take to accept a nudge.
    """

    def __init__(
        self,
        endpoints: Callable[[], list[AgentEndpoint]],
        fingerprint: Callable[[], Hashable],
        client: httpx.AsyncClient,
        *,
        timeout: float = NUDGE_TIMEOUT,
    ) -> None:
        self._endpoints = endpoints
        self._fingerprint = fingerprint
        self._client = client
        self._timeout = timeout
        self._last: object = _UNSET
        self._warned: str | None = None

    async def check(self) -> int:
        """Compare the fingerprint with the last one and nudge every agent if it changed.

        The first fingerprint read is the baseline and nudges nobody. A read that fails is
        logged once per distinct error and keeps the last fingerprint.

        Returns:
            How many agents accepted a nudge.
        """
        try:
            current = await asyncio.to_thread(self._fingerprint)
        except (ConfigError, sqlite3.Error, OSError) as exc:
            message = str(exc) or type(exc).__name__
            if message != self._warned:
                log.warning("Can't check the config and credentials for changes: %s", message)
                self._warned = message
            return 0
        self._warned = None
        if self._last is _UNSET:
            self._last = current
            return 0
        if current == self._last:
            return 0
        self._last = current
        return await self.nudge_all()

    async def nudge_all(self) -> int:
        """Ask every agent to sync now, all at once; never raises for a failed agent.

        Returns:
            How many agents accepted the nudge.
        """
        endpoints = self._endpoints()
        if not endpoints:
            return 0
        log.info(
            "Config or credentials changed; asking %d running session(s) to sync",
            len(endpoints),
        )
        accepted = await asyncio.gather(*(self._nudge(endpoint) for endpoint in endpoints))
        return sum(accepted)

    async def _nudge(self, endpoint: AgentEndpoint) -> bool:
        url = f"http://127.0.0.1:{endpoint.port}{SYNC_ROUTE}"
        try:
            reply = await self._client.post(url, timeout=self._timeout)
        except httpx.HTTPError as exc:
            log.debug("Couldn't ask %s to sync: %s", endpoint.session_id, type(exc).__name__)
            return False
        if not reply.is_success:
            log.debug(
                "%s didn't accept the sync request: HTTP %d",
                endpoint.session_id,
                reply.status_code,
            )
            return False
        return True


async def agent_notify_loop(notifier: AgentNotifier, interval: float | None = None) -> None:
    """Run :meth:`AgentNotifier.check` every ``interval`` seconds (default
    :data:`NOTIFY_INTERVAL`) until cancelled.

    The first check runs at once, so the baseline is the fingerprint at startup. An
    unexpected error is logged and the loop carries on.
    """
    delay = NOTIFY_INTERVAL if interval is None else interval
    while True:
        try:
            await notifier.check()
        except Exception:  # noqa: BLE001 — the loop must outlive one bad check
            log.exception("Checking for config and credential changes failed")
        await asyncio.sleep(delay)
