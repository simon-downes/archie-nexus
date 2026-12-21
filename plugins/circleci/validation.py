"""Local input validation. Every helper raises CircleCiInputError before any request."""

from __future__ import annotations

import re
from typing import Any

from .client import CircleCiInputError

MAX_LIMIT = 20
MAX_STEP_NUM = 10_000
MAX_EXECUTION = 1_000
MAX_OUTPUT_LINES = 1_000
MAX_OUTPUT_BYTES = 100_000
DEFAULT_OUTPUT_LINES = 200
DEFAULT_OUTPUT_BYTES = 20_000
STREAMS = ("stdout", "stderr")
_MAX_CURSOR = 2000

_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
)
# <vcs>/<org>/<repo>, e.g. gh/acme/api, github/acme/api or circleci/<org-id>/<project-id>.
_SLUG = re.compile(r"^[A-Za-z0-9_-]{1,32}/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_CURSOR = re.compile(r"^[\x21-\x7e]+$")
_WORKFLOW_JOB_CURSOR = re.compile(r"^offset:([0-9]+)$")


def limit(value: Any, maximum: int = MAX_LIMIT) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise CircleCiInputError(f"limit must be an integer 1-{maximum}")
    return value


def _integer(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise CircleCiInputError(f"{name} must be an integer {low}-{high}")
    return value


def step_num(value: Any) -> int:
    return _integer(value, "step_num", 0, MAX_STEP_NUM)


def execution(value: Any) -> int:
    return _integer(value, "execution", 0, MAX_EXECUTION)


def stream(value: Any) -> str:
    if value not in STREAMS or not isinstance(value, str):
        raise CircleCiInputError("stream must be 'stdout' or 'stderr'")
    return value


def flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise CircleCiInputError(f"{name} must be true or false")
    return value


def max_lines(value: Any) -> int:
    return _integer(value, "max_lines", 1, MAX_OUTPUT_LINES)


def max_bytes(value: Any) -> int:
    return _integer(value, "max_bytes", 1, MAX_OUTPUT_BYTES)


def uuid(value: Any, name: str) -> str:
    """Accept a UUID string and return it lower-cased."""
    if not isinstance(value, str) or not _UUID.fullmatch(value.strip().lower()):
        raise CircleCiInputError(f"{name} must be a UUID")
    return value.strip().lower()


def workflow_job_offset(value: Any) -> int:
    """Decode the local cursor used when CircleCI returns all workflow jobs at once."""
    if value is None:
        return 0
    if not isinstance(value, str) or len(value) > _MAX_CURSOR:
        raise CircleCiInputError("cursor must be a valid workflow job cursor")
    match = _WORKFLOW_JOB_CURSOR.fullmatch(value)
    if not match:
        raise CircleCiInputError("cursor must be a workflow job cursor returned by CircleCI")
    return int(match.group(1))


def project_slug(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not _SLUG.fullmatch(value.strip())
        or any(part in {".", ".."} for part in value.strip().split("/"))
    ):
        raise CircleCiInputError("project_slug must look like <vcs>/<organization>/<project>")
    return value.strip()


def cursor(value: Any) -> str | None:
    """An opaque provider cursor, passed back unchanged; None means the first page."""
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > _MAX_CURSOR:
        raise CircleCiInputError(f"cursor must be a string of 1-{_MAX_CURSOR} characters")
    if not _CURSOR.fullmatch(value):
        raise CircleCiInputError("cursor must contain only printable, non-space characters")
    return value
