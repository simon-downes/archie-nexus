"""Credential refresh helpers — expiry checks and token response parsing.

This module is imported by the agent container, so it must NOT import
oauth.py (httpx is CLI-only). The orchestrator refreshes stored OAuth
credentials itself (``archie_orchestrator.credential_refresh``).
"""

from datetime import UTC, datetime, timedelta

from archie_shared.credentials.providers import PROVIDERS


class InteractiveReauthRequired(Exception):  # noqa: N818
    """Raised when a credential cannot be refreshed non-interactively.

    Callers should surface an actionable error message directing the user
    to re-authenticate on the host.
    """


def is_expired(expires_at: str | None, skew: int = 60) -> bool:
    """Check if a credential has expired (with clock skew tolerance).

    Args:
        expires_at: ISO-UTC datetime string, or None (never expires).
        skew: Seconds of tolerance before actual expiry.

    Returns:
        True if expired or within skew seconds of expiry.
        False if expires_at is None (non-expiring credential).
    """
    if expires_at is None:
        return False

    try:
        expiry = datetime.fromisoformat(expires_at)
    except (ValueError, TypeError):
        # Unparseable expiry → treat as expired (force refresh)
        return True

    now = datetime.now(UTC)
    # Only add UTC if the parsed datetime is naive; preserve existing tzinfo
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    return now >= expiry - timedelta(seconds=skew)


def can_refresh_noninteractive(service: str) -> bool:
    """Check if a service's credential can be refreshed without user interaction.

    Returns:
        True for OAuth services that may have a refresh_token.
        False for static providers and bedrock (requires interactive host auth).
    """
    provider = PROVIDERS.get(service)
    if provider is None:
        return False
    return provider.can_refresh_noninteractive


def extract_nested(data: dict, path: str) -> str | None:
    """Extract a value from a nested dict using dot-separated path.

    Args:
        data: Source dictionary.
        path: Dot-separated key path (e.g. "authed_user.access_token").

    Returns:
        String value at the path, or None if any intermediate key is missing.
    """
    for key in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(key)
        if data is None:
            return None
    return str(data) if data is not None else None
