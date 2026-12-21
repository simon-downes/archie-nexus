"""Local input validation. Every helper raises CircleCiInputError before any request."""

from __future__ import annotations

import re
from typing import Any

from .client import CircleCiInputError

MAX_LIMIT = 20
_MAX_CURSOR = 2000

_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
)
# <vcs>/<org>/<repo>, e.g. gh/acme/api, github/acme/api or circleci/<org-id>/<project-id>.
_SLUG = re.compile(r"^[A-Za-z0-9_-]{1,32}/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_CURSOR = re.compile(r"^[\x21-\x7e]+$")


def limit(value: Any, maximum: int = MAX_LIMIT) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise CircleCiInputError(f"limit must be an integer 1-{maximum}")
    return value


def uuid(value: Any, name: str) -> str:
    """Accept a UUID string and return it lower-cased."""
    if not isinstance(value, str) or not _UUID.fullmatch(value.strip().lower()):
        raise CircleCiInputError(f"{name} must be a UUID")
    return value.strip().lower()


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
