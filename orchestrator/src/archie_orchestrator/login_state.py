"""Short-lived login state kept in memory on ``app.state`` (plan 100 D26).

:class:`LoginState` holds the access policy (built on first use by
:func:`archie_orchestrator.access.policy`), the one-time setup token, pending TOTP
enrolments, device grants (D23, D24, D38), the last accepted TOTP step per user (D19) and
generated credentials keys waiting to be confirmed (plan 101). None of it survives a
restart: a restart prints a new setup token and drops pending enrolments, device grants
and keys.

It is created lazily by :func:`login_state` rather than in the lifespan, so tests that
drive the app without its lifespan still work.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from archie_shared.config import home_dir

from archie_orchestrator.store import db_path
from archie_orchestrator.users import UserStore

if TYPE_CHECKING:
    from starlette.applications import Starlette

    from archie_orchestrator.access import AccessPolicy

ENROLMENT_TTL = timedelta(minutes=10)
KEY_TTL = timedelta(minutes=10)
"""How long a generated credentials key can be confirmed (plan 101)."""

DEVICE_TTL = timedelta(seconds=600)
"""How long a device grant can be approved and polled (D23)."""
DEVICE_INTERVAL = 5
"""Seconds a client waits between polls; ``slow_down`` adds this much again (D23)."""
DEVICE_MAX_PENDING = 100
"""Pending device grants kept at most; creating one more drops the oldest (D38)."""
DEVICE_EXPIRED_RETENTION = DEVICE_TTL
"""How long an expired grant is kept so its poll can say ``expired_token``."""
DEVICE_LABEL_MAX = 80
DEVICE_DEFAULT_LABEL = "CLI"
USER_CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"
"""Letters for user codes: RFC 8628 §6.1's set, with no vowels so no words form (D24)."""
USER_CODE_LENGTH = 8

DeviceStatus = Literal["pending", "approved", "denied"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def device_code_key(device_code: str) -> str:
    """The key a grant is stored under: the hex SHA-256 of its device code."""
    return hashlib.sha256(device_code.encode("utf-8")).hexdigest()


def normalise_user_code(text: str) -> str | None:
    """The 8 upper-case letters of a typed user code, or None when it can't be one.

    Case, dashes and whitespace are ignored (D24), so ``bcdf-ghjk`` and ``BCDF GHJK``
    both give ``BCDFGHJK``.
    """
    letters = "".join(text.replace("-", "").split()).upper()
    if len(letters) != USER_CODE_LENGTH or any(c not in USER_CODE_ALPHABET for c in letters):
        return None
    return letters


def format_user_code(letters: str) -> str:
    """A normalised user code as shown to people: ``XXXX-XXXX``."""
    half = USER_CODE_LENGTH // 2
    return f"{letters[:half]}-{letters[half:]}"


def _new_user_code() -> str:
    return "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(USER_CODE_LENGTH))


def device_label(label: str | None) -> str:
    """A client's label trimmed to 80 characters; a missing or blank one becomes ``CLI``."""
    text = (label or "").strip()[:DEVICE_LABEL_MAX].strip()
    return text or DEVICE_DEFAULT_LABEL


@dataclass
class DeviceGrant:
    """One device flow login, keyed in :attr:`LoginState.device_grants` by code hash.

    Attributes:
        user_code: The normalised user code (8 letters, no dash).
        label: The client's label, stored on the user session it gets.
        expires_at: When the grant can no longer be approved or polled.
        interval: Seconds the client must wait between polls.
        status: ``pending`` until a user approves or denies it.
        token: The issued login token, held only until the client's next poll takes it.
            None while ``approved`` means the user session is still being created.
        token_expires_at: The issued token's expiry, ISO 8601 UTC.
        user_id: The approving (or denying) user's ID.
        last_poll: When the client last polled, or None before its first poll.
    """

    user_code: str
    label: str
    expires_at: datetime
    interval: int = DEVICE_INTERVAL
    status: DeviceStatus = "pending"
    token: str | None = None
    token_expires_at: str | None = None
    user_id: str | None = None
    last_poll: datetime | None = None


@dataclass
class PendingEnrolment:
    """A TOTP enrolment shown to the user and waiting for its first code.

    ``setup`` enrolments carry the new admin's username and password hash, and on a fresh
    install the reference of the confirmed credentials key (plan 101); ``login``
    enrolments carry the ID of a user whose ``totp_secret`` is NULL.
    """

    kind: Literal["setup", "login"]
    totp_secret: str
    expires_at: datetime
    username: str = ""
    password_hash: str = ""
    user_id: str = ""
    next_url: str = "/"
    key_ref: str = ""


@dataclass
class PendingKey:
    """A generated credentials key shown to the user and waiting to be pasted back (plan 101).

    Attributes:
        key: The key bytes.
        expires_at: When the key can no longer be confirmed (10 minutes after it is shown).
        user_id: The admin it was shown to; only they can confirm it. Empty for a key
            shown during fresh-install setup, before any user exists.
        confirmed: Whether it has been pasted back (setup: the admin step needs this).
    """

    key: bytes
    expires_at: datetime
    user_id: str = ""
    confirmed: bool = False


@dataclass
class LoginState:
    """In-memory login state for one orchestrator process.

    Attributes:
        db: The database holding the users; None means ``archie.db`` under the current
            ``ARCHIE_HOME_DIR``, resolved on each use.
        clock: Returns the current time; tests inject one to control TOTP steps.
        policy: The access policy, set on first use by ``access.policy``.
        setup_token: The current setup token, or None before one is generated and
            after setup completes.
        device_grants: Device flow grants keyed by the SHA-256 of their device code.
        pending_keys: Generated credentials keys waiting to be confirmed, by reference.
    """

    db: Path | None = None
    clock: Callable[[], datetime] = _utc_now
    policy: AccessPolicy | None = None
    setup_token: str | None = None
    enrolments: dict[str, PendingEnrolment] = field(default_factory=dict)
    device_grants: dict[str, DeviceGrant] = field(default_factory=dict)
    last_steps: dict[str, int] = field(default_factory=dict)
    pending_keys: dict[str, PendingKey] = field(default_factory=dict)

    @property
    def users(self) -> UserStore:
        """The user store."""
        return UserStore(self.db if self.db is not None else db_path(home_dir()))

    def now(self) -> datetime:
        """The current time from :attr:`clock`."""
        return self.clock()

    # -- setup token ---------------------------------------------------------

    def announce_setup(self, origin: str) -> None:
        """Generate and print a setup URL when no active admin exists and none is current.

        The URL goes to stderr, never to a log (D27): logs are readable from containers.
        Blocking (a database read); call it from a worker thread in async code.
        """
        if self.setup_token is not None or self.users.has_active_admin():
            return
        self.setup_token = secrets.token_urlsafe(32)
        print(
            f"Setup required: open {origin}/setup?token={self.setup_token}",
            file=sys.stderr,
            flush=True,
        )

    def setup_token_valid(self, token: str) -> bool:
        """Whether ``token`` is the current setup token (constant-time)."""
        current = self.setup_token
        if current is None or not token:
            return False
        return hmac.compare_digest(current.encode("utf-8"), token.encode("utf-8"))

    def close_setup(self) -> None:
        """Invalidate the setup token, every pending setup enrolment and setup key."""
        self.setup_token = None
        self.enrolments = {k: v for k, v in self.enrolments.items() if v.kind != "setup"}
        # Setup keys are shown before any user exists, so they belong to no user.
        self.pending_keys = {k: v for k, v in self.pending_keys.items() if v.user_id}

    # -- enrolments ----------------------------------------------------------

    def add_enrolment(self, enrolment_kind: Literal["setup", "login"], **fields) -> str:
        """Store a pending enrolment that expires in 10 minutes and return its ID."""
        self._purge()
        enrolment_id = secrets.token_urlsafe(32)
        self.enrolments[enrolment_id] = PendingEnrolment(
            kind=enrolment_kind, expires_at=self.now() + ENROLMENT_TTL, **fields
        )
        return enrolment_id

    def enrolment(
        self, enrolment_id: str, enrolment_kind: Literal["setup", "login"]
    ) -> PendingEnrolment | None:
        """A pending enrolment of that kind that hasn't expired, or None."""
        self._purge()
        pending = self.enrolments.get(enrolment_id)
        if pending is None or pending.kind != enrolment_kind:
            return None
        return pending

    def drop_enrolment(self, enrolment_id: str) -> None:
        """Forget a pending enrolment; a missing one is fine."""
        self.enrolments.pop(enrolment_id, None)

    def _purge(self) -> None:
        now = self.now()
        self.enrolments = {k: v for k, v in self.enrolments.items() if v.expires_at > now}

    # -- pending credentials keys (plan 101) ---------------------------------

    def add_pending_key(self, key: bytes, user_id: str = "") -> str:
        """Hold a generated key for 10 minutes and return its reference."""
        self._purge_pending_keys()
        key_ref = secrets.token_urlsafe(32)
        self.pending_keys[key_ref] = PendingKey(
            key=key, expires_at=self.now() + KEY_TTL, user_id=user_id
        )
        return key_ref

    def pending_key(self, key_ref: str, user_id: str = "") -> PendingKey | None:
        """The unexpired pending key with this reference shown to ``user_id``, or None."""
        self._purge_pending_keys()
        pending = self.pending_keys.get(key_ref)
        if pending is None or not hmac.compare_digest(pending.user_id, user_id):
            return None
        return pending

    def confirm_pending_key(self, key_ref: str) -> None:
        """Mark a pending key pasted back, with another 10 minutes for the steps after it."""
        pending = self.pending_keys.get(key_ref)
        if pending is not None:
            pending.confirmed = True
            pending.expires_at = self.now() + KEY_TTL

    def drop_pending_key(self, key_ref: str) -> None:
        """Forget a pending key; a missing one is fine."""
        self.pending_keys.pop(key_ref, None)

    def _purge_pending_keys(self) -> None:
        now = self.now()
        self.pending_keys = {k: v for k, v in self.pending_keys.items() if v.expires_at > now}

    # -- device grants (D23, D24, D38) ---------------------------------------

    def create_device_grant(self, label: str | None) -> tuple[str, str]:
        """Start a device flow login and return ``(device_code, user_code)``.

        The grant expires in 600 s and is polled every 5 s. Only the device code's hash is
        kept. When 100 grants are already pending, the oldest pending one is dropped (D38).

        Returns:
            The device code (``secrets.token_urlsafe(32)``) for the client, and the
            normalised 8-letter user code for the person (format it with
            :func:`format_user_code`).
        """
        self._purge_device_grants()
        pending = [k for k, g in self.device_grants.items() if g.status == "pending"]
        # Dicts keep insertion order, so the first pending keys are the oldest.
        for key in pending[: max(0, len(pending) - DEVICE_MAX_PENDING + 1)]:
            del self.device_grants[key]
        in_use = {g.user_code for g in self.device_grants.values()}
        user_code = _new_user_code()
        while user_code in in_use:
            user_code = _new_user_code()
        device_code = secrets.token_urlsafe(32)
        self.device_grants[device_code_key(device_code)] = DeviceGrant(
            user_code=user_code,
            label=device_label(label),
            expires_at=self.now() + DEVICE_TTL,
        )
        return device_code, user_code

    def device_grant_for_user_code(self, user_code: str) -> DeviceGrant | None:
        """The unexpired grant with this user code (as typed), in any status, or None."""
        self._purge_device_grants()
        letters = normalise_user_code(user_code)
        if letters is None:
            return None
        now = self.now()
        for grant in self.device_grants.values():
            if grant.expires_at > now and hmac.compare_digest(grant.user_code, letters):
                return grant
        return None

    def decide_device_grant(self, grant: DeviceGrant, user_id: str, *, approve: bool) -> bool:
        """Approve or deny a pending, unexpired grant on behalf of ``user_id``.

        Runs without awaiting, so two concurrent decisions can't both succeed. An approved
        grant has no token until :meth:`issue_device_token` stores it; until then its
        polls answer ``authorization_pending``.

        Returns:
            False when the grant isn't pending, has expired or was dropped.
        """
        self._purge_device_grants()
        if grant.status != "pending" or grant.expires_at <= self.now():
            return False
        if not any(g is grant for g in self.device_grants.values()):
            return False
        grant.status = "approved" if approve else "denied"
        grant.user_id = user_id
        return True

    def issue_device_token(self, grant: DeviceGrant, token: str, expires_at: str) -> None:
        """Store the token created for an approved grant until the client's next poll."""
        grant.token = token
        grant.token_expires_at = expires_at

    def reopen_device_grant(self, grant: DeviceGrant) -> None:
        """Put an approved grant whose user session couldn't be created back to pending."""
        if grant.status == "approved" and grant.token is None:
            grant.status = "pending"
            grant.user_id = None

    def poll_device_grant(self, device_code: str) -> DeviceGrant | str:
        """Answer a client's poll for ``device_code`` (D23).

        Returns:
            The grant, removed from the store, when its token is ready: the client gets
            the token exactly once. Otherwise the RFC 8628 error name:
            ``invalid_grant`` (unknown code, or the token was already delivered),
            ``expired_token``, ``access_denied``, ``slow_down`` (polled sooner than the
            interval after the last poll; the interval grows by 5 s) or
            ``authorization_pending``.
        """
        self._purge_device_grants()
        key = device_code_key(device_code)
        grant = self.device_grants.get(key)
        if grant is None:
            return "invalid_grant"
        now = self.now()
        if grant.expires_at <= now:
            return "expired_token"
        if grant.status == "denied":
            return "access_denied"
        if grant.status == "approved" and grant.token is not None:
            del self.device_grants[key]
            return grant
        last, grant.last_poll = grant.last_poll, now
        if last is not None and now - last < timedelta(seconds=grant.interval):
            grant.interval += DEVICE_INTERVAL
            return "slow_down"
        return "authorization_pending"

    def _purge_device_grants(self) -> None:
        # Expired grants stay a while so their polls get expired_token, not invalid_grant.
        cutoff = self.now() - DEVICE_EXPIRED_RETENTION
        self.device_grants = {k: g for k, g in self.device_grants.items() if g.expires_at > cutoff}

    # -- TOTP replay ---------------------------------------------------------

    def accept_step(self, user_id: str, step: int) -> bool:
        """Record ``step`` as the user's last accepted TOTP step if it is later (D19).

        Returns:
            False when the step isn't later than the last accepted one (a replay).
        """
        last = self.last_steps.get(user_id)
        if last is not None and step <= last:
            return False
        self.last_steps[user_id] = step
        return True


def login_state(app: Starlette) -> LoginState:
    """The app's :class:`LoginState`, created on first use (pattern: ``web._session_index``)."""
    state = getattr(app.state, "login_state", None)
    if state is None:
        state = LoginState()
        app.state.login_state = state
    return state
