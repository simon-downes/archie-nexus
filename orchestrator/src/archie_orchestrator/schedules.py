"""Schedules: a pre-made Brief with a cron expression, one ``schedule:<name>`` config document.

Schedules live in the config store in ``archie.db`` rather than the brain, because the
brain is writable from every container and a session could otherwise create recurring
tasks by writing a file. The scheduler (:mod:`archie_orchestrator.tasks`) creates a task
for an enabled schedule when its cron expression matches; the last run time is kept in
``meta`` under ``schedule:<name>:last_run``.

Cron expressions have the five standard fields: minute, hour, day of month, month, day
of week (0-7, 0 and 7 are Sunday). Each field takes ``*``, a number, a range ``a-b``, a
step ``*/n`` or ``a-b/n``, or a comma list of those. As in cron, when both day fields are
restricted a time matches either of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import msgspec
from archie_shared.config_errors import FieldValueError

SCHEDULE_PREFIX = "schedule:"
SOURCE_PREFIX = "schedule:"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
MAX_SCAN = timedelta(days=366)
"""The longest gap scanned for a missed run (after a long outage, one run still happens)."""

_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12), ("weekday", 0, 7))


def valid_name(name: str) -> bool:
    """Whether ``name`` can name a schedule: lower-case letters, digits, ``-`` and ``_``."""
    return bool(_NAME_RE.match(name))


def schedule_document(name: str) -> str:
    """The config document of a schedule: ``schedule:<name>``."""
    return f"{SCHEDULE_PREFIX}{name}"


def document_schedule(document: str) -> str | None:
    """The schedule name of a ``schedule:<name>`` document with a valid name, else None."""
    if not document.startswith(SCHEDULE_PREFIX):
        return None
    name = document[len(SCHEDULE_PREFIX) :]
    return name if valid_name(name) else None


def last_run_key(name: str) -> str:
    """The ``meta`` key holding a schedule's last run time."""
    return f"{SCHEDULE_PREFIX}{name}:last_run"


@dataclass(frozen=True)
class Cron:
    """A parsed five-field cron expression."""

    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    any_day: bool
    any_weekday: bool

    @classmethod
    def parse(cls, text: str) -> Cron:
        """Parse ``text``.

        Raises:
            ValueError: The expression isn't five valid fields.
        """
        parts = text.split()
        if len(parts) != 5:
            raise ValueError(f"expected 5 fields (minute hour day month weekday), got {len(parts)}")
        sets = [
            _field(part, name, low, high)
            for part, (name, low, high) in zip(parts, _FIELDS, strict=True)
        ]
        weekdays = frozenset(0 if d == 7 else d for d in sets[4])
        return cls(
            minutes=sets[0],
            hours=sets[1],
            days=sets[2],
            months=sets[3],
            weekdays=weekdays,
            # As in cron, a day field starting with "*" ("*", "*/2") counts as unrestricted.
            any_day=parts[2].startswith("*"),
            any_weekday=parts[4].startswith("*"),
        )

    def matches(self, when: datetime) -> bool:
        """Whether the minute ``when`` (local time) matches."""
        if when.minute not in self.minutes or when.hour not in self.hours:
            return False
        if when.month not in self.months:
            return False
        day = when.day in self.days
        weekday = (when.isoweekday() % 7) in self.weekdays
        if self.any_day or self.any_weekday:
            return day and weekday
        return day or weekday


def _field(part: str, name: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for item in part.split(","):
        base, _, step_text = item.partition("/")
        step = 1
        if step_text:
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValueError(f"{name}: bad step {item!r}")
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            first, _, last = base.partition("-")
            start, end = _number(first, name, low, high), _number(last, name, low, high)
            if start > end:
                raise ValueError(f"{name}: range {base!r} runs backwards")
        else:
            start = _number(base, name, low, high)
            end = high if step_text else start
        values.update(range(start, end + 1, step))
    return frozenset(values)


def _number(text: str, name: str, low: int, high: int) -> int:
    if not text.isdigit():
        raise ValueError(f"{name}: {text!r} isn't a number")
    value = int(text)
    if not low <= value <= high:
        raise ValueError(f"{name}: {value} is outside {low}-{high}")
    return value


def due(cron: Cron, timezone: str, after: datetime, now: datetime) -> bool:
    """Whether ``cron`` matched a minute in ``(after, now]``, in ``timezone``.

    Only whether, not how often: a missed run happens once, with no catch-up.
    """
    zone = ZoneInfo(timezone)
    start = max(after, now - MAX_SCAN).astimezone(UTC).replace(second=0, microsecond=0)
    minute = start + timedelta(minutes=1)
    end = now.astimezone(UTC)
    while minute <= end:
        if cron.matches(minute.astimezone(zone)):
            return True
        minute += timedelta(minutes=1)
    return False


class ScheduleConfig(msgspec.Struct, forbid_unknown_fields=True):
    """A ``schedule:<name>`` document.

    Attributes:
        cron: Five-field cron expression, in ``timezone``.
        brief: The Brief every run works from; it says how to use earlier runs.
        title: The title of each run's task.
        timezone: IANA zone name for ``cron``.
        enabled: Whether ticks create runs.
        workspace: The run's workspace; None is the scratch workspace.
        backend: ``native`` or ``kiro``; None is ``global.backend``.
        model: The run's model; None is the backend's default.
    """

    cron: str
    brief: str
    title: str
    timezone: str = "UTC"
    enabled: bool = True
    workspace: str | None = None
    backend: Literal["native", "kiro"] | None = None
    model: str | None = None

    def __post_init__(self) -> None:
        try:
            Cron.parse(self.cron)
        except ValueError as exc:
            raise FieldValueError("cron", f"Not a cron expression: {exc}.") from None
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise FieldValueError("timezone", f"'{self.timezone}' isn't a time zone.") from None
        for field in ("brief", "title"):
            if not getattr(self, field).strip():
                raise FieldValueError(field, f"Enter the schedule's {field}.")
