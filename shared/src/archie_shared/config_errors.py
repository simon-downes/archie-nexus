"""The validation error contract for config documents (plan 125).

A save is all-or-nothing, and its errors are a list of :class:`FieldError`: the dotted
field path within the document (``agent.compaction.percent``, ``settings.site``), the
same form msgspec reports without its ``$.`` root, and one plain sentence. Editing pages
use the path as the form field's ``name`` to place each message.

Struct ``__post_init__`` checks raise :class:`FieldValueError`, which names the field it
is about, so :func:`field_errors` can map it to a path like any msgspec error.

This module must not import ``archie_shared.schemas`` (schemas imports it).
"""

from __future__ import annotations

import re
from typing import NamedTuple

import msgspec


class FieldError(NamedTuple):
    """One validation error: the field's dotted path and a plain sentence."""

    path: str
    message: str


class FieldValueError(ValueError):
    """A ``__post_init__`` check failed for one field of the struct.

    ``str()`` is ``"<field>: <message>"`` so a file load error still names the field;
    :attr:`message` alone is the plain sentence for the page.

    Attributes:
        field: The field's encoded name within the struct that raised it.
        message: One plain sentence.
    """

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


class ConfigValidationError(Exception):
    """A document failed validation; nothing was saved.

    Attributes:
        errors: One or more field errors, in the order found.
    """

    def __init__(self, errors: list[FieldError]) -> None:
        noun = "error" if len(errors) == 1 else "errors"
        super().__init__(
            f"{len(errors)} validation {noun}: "
            + "; ".join(f"{e.path or '(document)'}: {e.message}" for e in errors)
        )
        self.errors = errors


_AT = re.compile(r"^(?P<detail>.*?)(?: - at `\$(?P<path>[^`]*)`)?$", re.DOTALL)
_TYPE_WORDS = {
    "int": "a whole number",
    "float": "a number",
    "str": "text",
    "bool": "true or false",
    "array": "a list",
    "object": "a group of settings",
    "null": "empty",
}


def join_path(*parts: str) -> str:
    """Dotted path from parts, skipping empty ones (``join_path("", "a") == "a"``)."""
    joined = ""
    for part in parts:
        if not part:
            continue
        if not joined or part.startswith("["):
            joined += part
        else:
            joined += f".{part}"
    return joined


def _type_words(spec: str) -> str:
    """Plain words for a msgspec type spec; ``null`` is left out of a union (it is optional)."""
    names = [name.strip().strip("`") for name in spec.split("|")]
    names = [name for name in names if name != "null"] or names
    words = [_TYPE_WORDS.get(name, name) for name in names]
    return " or ".join(dict.fromkeys(words))


def _sentence(detail: str) -> tuple[str, str]:
    """``(extra path part, plain sentence)`` for one msgspec error detail."""
    if match := re.fullmatch(r"Object contains unknown field `([^`]*)`", detail):
        return match.group(1), "This isn't a known setting."
    if match := re.fullmatch(r"Object missing required field `([^`]*)`", detail):
        return match.group(1), "This is required."
    if match := re.fullmatch(r"Expected `([^`]*)` >= (\S+)", detail):
        return "", f"Enter {_type_words(match.group(1))} of at least {match.group(2)}."
    if match := re.fullmatch(r"Expected `([^`]*)` > (\S+)", detail):
        return "", f"Enter {_type_words(match.group(1))} greater than {match.group(2)}."
    if match := re.fullmatch(r"Expected `([^`]*)` <= (\S+)", detail):
        return "", f"Enter {_type_words(match.group(1))} of at most {match.group(2)}."
    if match := re.fullmatch(r"Expected `([^`]*)` < (\S+)", detail):
        return "", f"Enter {_type_words(match.group(1))} less than {match.group(2)}."
    if match := re.fullmatch(r"Expected `([^`]*)` of length >= (\d+)", detail):
        return "", f"Enter at least {match.group(2)} characters."
    if match := re.fullmatch(r"Expected `([^`]*)` of length <= (\d+)", detail):
        return "", f"Enter at most {match.group(2)} characters."
    if match := re.fullmatch(r"Expected `([^`]*)`, got `([^`]*)`", detail):
        return "", f"Enter {_type_words(match.group(1))}."
    if re.fullmatch(r"Invalid enum value .*", detail):
        return "", "Choose one of the allowed values."
    text = detail.strip().rstrip(".")
    return "", (text[:1].upper() + text[1:] + ".") if text else "This value isn't valid."


def field_errors(exc: msgspec.ValidationError, prefix: str = "") -> list[FieldError]:
    """The field errors for one msgspec validation error.

    msgspec reports one error per conversion. A :class:`FieldValueError` from a
    ``__post_init__`` (its ``__cause__``) adds its field to the struct's path and keeps its
    message; other messages are rewritten as plain sentences.

    Args:
        exc: The error from ``msgspec.convert``.
        prefix: Path of the converted value within the document (``"settings"``).

    Returns:
        One error.
    """
    match = _AT.match(str(exc))
    detail = match.group("detail") if match else str(exc)
    path = (match.group("path") or "").lstrip(".") if match else ""
    cause = exc.__cause__
    if isinstance(cause, FieldValueError):
        return [FieldError(join_path(prefix, path, cause.field), cause.message)]
    extra, message = _sentence(detail)
    return [FieldError(join_path(prefix, path, extra), message)]
