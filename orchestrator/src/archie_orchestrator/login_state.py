"""Short-lived login state kept in memory on ``app.state`` (plan 100 D26).

:class:`LoginState` holds the access policy (built on first use by
:func:`archie_orchestrator.access.policy`), the one-time setup token, pending TOTP
enrolments and the last accepted TOTP step per user (D19). None of it survives a restart:
a restart prints a new setup token and drops pending enrolments.

It is created lazily by :func:`login_state` rather than in the lifespan, so tests that
drive the app without its lifespan still work.
"""

from __future__ import annotations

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


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class PendingEnrolment:
    """A TOTP enrolment shown to the user and waiting for its first code.

    ``setup`` enrolments carry the new admin's username and password hash; ``login``
    enrolments carry the ID of a user whose ``totp_secret`` is NULL.
    """

    kind: Literal["setup", "login"]
    totp_secret: str
    expires_at: datetime
    username: str = ""
    password_hash: str = ""
    user_id: str = ""
    next_url: str = "/"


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
    """

    db: Path | None = None
    clock: Callable[[], datetime] = _utc_now
    policy: AccessPolicy | None = None
    setup_token: str | None = None
    enrolments: dict[str, PendingEnrolment] = field(default_factory=dict)
    last_steps: dict[str, int] = field(default_factory=dict)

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
        """Invalidate the setup token and every pending setup enrolment."""
        self.setup_token = None
        self.enrolments = {k: v for k, v in self.enrolments.items() if v.kind != "setup"}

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
