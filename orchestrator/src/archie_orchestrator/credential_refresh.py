"""Periodic proactive refresh of the home's stored OAuth credentials (plan 101 D20)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from archie_shared.credentials.providers import PROVIDERS, OAuthProvider
from archie_shared.plugins.config import is_enabled

from archie_orchestrator.auth import AuthError, AuthService
from archie_orchestrator.credential_store import CredentialsLocked

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 60.0
DEFAULT_REFRESH_WINDOW = timedelta(minutes=5)


async def refresh_expiring_credentials(
    auth_service: AuthService,
    *,
    now: datetime | None = None,
    refresh_window: timedelta = DEFAULT_REFRESH_WINDOW,
) -> list[str]:
    """Refresh OAuth credentials with a refresh token that expire within ``refresh_window``.

    Every provider is refreshed on its own: each refresh writes in its own transaction, and a
    failed one doesn't stop the others and leaves its credential as it was. Providers of
    plugins disabled in ``auth_service.config`` are skipped, and so is the whole cycle
    while no credentials key is loaded.

    Returns:
        The providers refreshed.
    """
    current_time = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        due = await asyncio.to_thread(
            auth_service.credentials.refreshable, current_time + refresh_window
        )
    except CredentialsLocked:
        log.debug("Skipping credential refresh: no credentials key is loaded")
        return []
    except Exception as exc:  # noqa: BLE001 — the loop must survive a failed read
        log.warning("Skipping credential refresh: cannot read credentials: %s", exc)
        return []
    refreshed: list[str] = []
    config = auth_service.config
    for name in due:
        if not isinstance(PROVIDERS.get(name), OAuthProvider) or not is_enabled(name, config):
            continue
        try:
            await auth_service.refresh(name)
        except AuthError as exc:
            log.error("Could not refresh %s credentials: %s", name, exc)
        except Exception as exc:  # noqa: BLE001 — one failure must not stop the others
            log.error("Unexpected error refreshing %s credentials: %s", name, exc)
        else:
            log.info("Refreshed %s credentials", name)
            refreshed.append(name)
    return refreshed


async def credential_refresh_loop(
    auth_service: AuthService,
    *,
    interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
    refresh_window: timedelta = DEFAULT_REFRESH_WINDOW,
) -> None:
    """Run periodic OAuth credential refreshes until cancelled."""
    while True:
        await refresh_expiring_credentials(auth_service, refresh_window=refresh_window)
        await asyncio.sleep(interval_seconds)
