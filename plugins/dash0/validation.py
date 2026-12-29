"""Local input validation. Every helper raises Dash0InputError before any request."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from .client import ASSET_ID, ASSET_RESERVED_IDS, DATASET, MAX_ASSET_ID, Dash0InputError

MAX_LIMIT = 100
MAX_PROMQL = 4_000
MAX_FILTERS = 20
MAX_FILTER_VALUES = 100
MAX_FILTER_KEY = 256
MAX_FILTER_JSON = 16_000
MAX_WINDOW = timedelta(hours=24)
MAX_STEP_POINTS = 1_500
PRECISIONS = frozenset({"adaptive", "disabled"})

FILTER_OPERATORS = frozenset(
    {
        "is",
        "is_not",
        "is_set",
        "is_not_set",
        "is_one_of",
        "is_not_one_of",
        "gt",
        "lt",
        "gte",
        "lte",
        "matches",
        "does_not_match",
        "contains",
        "does_not_contain",
        "starts_with",
        "does_not_start_with",
        "ends_with",
        "does_not_end_with",
        "is_any",
    }
)
_NO_VALUE = frozenset({"is_set", "is_not_set", "is_any"})
_MULTI_VALUE = frozenset({"is_one_of", "is_not_one_of"})
_FILTER_KEYS = frozenset({"key", "operator", "value", "values"})

_RELATIVE = re.compile(r"now(?:-([1-9][0-9]{0,5})([smhd]))?")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}
_STEP = re.compile(r"([1-9][0-9]{0,5})([smhd])")
_TRACE_ID = re.compile(r"[0-9a-f]{32}")


def limit(value: Any, maximum: int = MAX_LIMIT, name: str = "limit") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise Dash0InputError(f"{name} must be an integer 1-{maximum}")
    return value


def precision(value: Any) -> str:
    if not isinstance(value, str) or value not in PRECISIONS:
        raise Dash0InputError(f"precision must be one of: {', '.join(sorted(PRECISIONS))}")
    return value


def include_flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise Dash0InputError(f"{name} must be true or false")
    return value


def promql(value: Any) -> str:
    """A required PromQL expression: non-empty after trimming, at most 4,000 characters."""
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_PROMQL:
        raise Dash0InputError(f"promql must be 1-{MAX_PROMQL} characters")
    return value.strip()


def asset_id(value: Any, family: str | None = None) -> str:
    """An asset ID or origin: one path-safe segment of at most 256 characters, as given.

    Surrounding whitespace, slashes, ``%``, query and fragment characters and control
    characters are rejected rather than stripped or encoded. API sub-routes that share an
    asset root are rejected for the affected families.
    """
    if (
        not isinstance(value, str)
        or not ASSET_ID.fullmatch(value)
        or value in ASSET_RESERVED_IDS.get(family, ())
    ):
        raise Dash0InputError(
            f"asset_id must be 1-{MAX_ASSET_ID} characters: letters, digits and . _ : ~ @ = -, "
            "starting with a letter, digit or underscore"
        )
    return value


def dataset(value: Any) -> str:
    """A dataset slug, as ``dash0.list_datasets()`` returns it; surrounding whitespace is removed."""
    text = value.strip() if isinstance(value, str) else ""
    if not DATASET.fullmatch(text):
        raise Dash0InputError(
            "dataset must be a dataset slug of 1-128 letters, digits and . _ -, starting with "
            "a letter or digit; dash0.list_datasets() lists them"
        )
    return text


def trace_id(value: Any) -> str:
    """A trace ID: 32 hexadecimal characters (case-insensitive); returned in lower case."""
    text = value.strip().lower() if isinstance(value, str) else ""
    if not _TRACE_ID.fullmatch(text):
        raise Dash0InputError("trace_id must be 32 hexadecimal characters")
    return text


def _instant(value: Any, name: str, now: datetime) -> tuple[str, datetime]:
    """Return ``(wire text, resolved datetime)`` for ``now``, ``now-15m`` or an ISO-8601 time."""
    if isinstance(value, str):
        text = value.strip()
        match = _RELATIVE.fullmatch(text.lower())
        if match:
            if match.group(1) is None:
                return "now", now
            seconds = int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
            try:
                return (
                    f"now-{match.group(1)}{match.group(2)}",
                    now - timedelta(seconds=seconds),
                )
            except OverflowError:
                raise Dash0InputError(f"{name} is outside the supported time range") from None
        try:
            parsed = datetime.fromisoformat(text)
        except (ValueError, OverflowError):
            pass
        else:
            try:
                parsed = parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
            except OverflowError:
                raise Dash0InputError(f"{name} is outside the supported time range") from None
            return parsed.isoformat().replace("+00:00", "Z"), parsed
    raise Dash0InputError(
        f"{name} must be an ISO-8601 datetime or a relative time such as now, now-15m or now-1h"
    )


def instant(value: Any, name: str = "time", *, now: datetime | None = None) -> str:
    """One point in time as the text Dash0 accepts."""
    return _instant(value, name, now or datetime.now(UTC))[0]


def time_range(
    start: Any, end: Any, *, now: datetime | None = None
) -> tuple[dict[str, str], timedelta]:
    """Resolve ``start``/``end`` to a Dash0 ``timeRange`` and its length; at most 24 hours."""
    current = now or datetime.now(UTC)
    begin_text, begin = _instant(start, "start", current)
    end_text, finish = _instant(end, "end", current)
    if finish <= begin:
        raise Dash0InputError("end must be after start")
    if finish - begin > MAX_WINDOW:
        raise Dash0InputError("time window must be at most 24 hours")
    return {"from": begin_text, "to": end_text}, finish - begin


def optional_time_range(
    start: Any, end: Any, *, now: datetime | None = None
) -> dict[str, str] | None:
    """``None`` when neither bound is given; both are required together."""
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise Dash0InputError("start and end must be given together")
    return time_range(start, end, now=now)[0]


def step(value: Any, window: timedelta) -> str:
    """A query_range step such as ``30s`` or ``1m``; at most 1,500 points per series."""
    match = _STEP.fullmatch(value.strip().lower()) if isinstance(value, str) else None
    if not match:
        raise Dash0InputError("step must be a duration such as 30s, 1m, 5m or 1h")
    seconds = int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
    if window.total_seconds() / seconds > MAX_STEP_POINTS:
        raise Dash0InputError(f"step is too small: at most {MAX_STEP_POINTS} points per series")
    return f"{match.group(1)}{match.group(2)}"


def _json_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError):
        raise Dash0InputError("filters must contain only JSON values") from None


def _filter_value(value: Any, name: str) -> Any:
    """A filter value: a string, or an OTLP-style value object such as ``{"stringValue": "x"}``."""
    if isinstance(value, str):
        if len(value) > 1_000:
            raise Dash0InputError(f"filter {name} must be at most 1,000 characters")
        return value
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return dict(value)
    raise Dash0InputError(f"filter {name} must be a string or a value object")


def filters(value: Any) -> list[dict[str, Any]]:
    """Dash0 UI filters: a list of ``{key, operator, value | values}`` mappings, or ``None``."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_FILTERS:
        raise Dash0InputError(f"filters must be a list of at most {MAX_FILTERS} mappings")
    result: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict) or not _FILTER_KEYS.issuperset(item):
            raise Dash0InputError(
                "each filter must be a mapping with key, operator and value or values"
            )
        key = item.get("key")
        if not isinstance(key, str) or not key.strip() or len(key) > MAX_FILTER_KEY:
            raise Dash0InputError(f"filter key must be 1-{MAX_FILTER_KEY} characters")
        operator = item.get("operator")
        if not isinstance(operator, str) or operator not in FILTER_OPERATORS:
            raise Dash0InputError(
                f"filter operator must be one of: {', '.join(sorted(FILTER_OPERATORS))}"
            )
        entry: dict[str, Any] = {"key": key.strip(), "operator": operator}
        if operator in _MULTI_VALUE:
            values = item.get("values")
            if not isinstance(values, list) or not 1 <= len(values) <= MAX_FILTER_VALUES:
                raise Dash0InputError(
                    f"filter values must be a list of 1-{MAX_FILTER_VALUES} items for {operator}"
                )
            entry["values"] = [_filter_value(v, "values item") for v in values]
        elif operator not in _NO_VALUE:
            if item.get("value") is None:
                raise Dash0InputError(f"filter value is required for {operator}")
            entry["value"] = _filter_value(item["value"], "value")
        result.append(entry)
    if _json_size(result) > MAX_FILTER_JSON:
        raise Dash0InputError(f"filters must be at most {MAX_FILTER_JSON} characters as JSON")
    return result
