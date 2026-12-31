"""Read-only Google Sheets tools: workbook outline, any tab's cells, CSV downloads and structure.

Every call goes through ``sheets_request`` so tests can replace the provider boundary.
Tools that read cells first fetch a light outline to resolve the tab and its grid size.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from archie_agent.exec.plugin import tool

from .common import (
    GoogleDownloadError,
    GoogleNotFoundError,
    GoogleTransportError,
    GoogleValidationError,
    clean,
    credential,
    google_json,
    require_read,
    safe_id,
    text,
    write_download,
)

_SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
_PROVENANCE = "google.sheets"
_MAX_TABS = 200
_MAX_NAMED_RANGES = 200
_MAX_ERROR_TITLES = 50
_READ_MAX_CELLS = 50_000
# Grid width overstates data width (trailing empty columns are trimmed by the API), so a
# read requests more cells than it returns and then cuts to ``_READ_MAX_CELLS``.
_READ_REQUEST_CELLS = 200_000
_READ_MAX_BYTES = 20 * 1024 * 1024
_TOO_LARGE_TO_READ = "Sheet range is too large to read; pass a smaller range or use sheets.download"
_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_DOWNLOAD_TIMEOUT = 120
_TOO_LARGE_TO_DOWNLOAD = "Sheet range exceeds 50 MiB; pass a smaller range"
# Grid data (per-cell detail) is the expensive call, so inspect reads a small window.
_INSPECT_MAX_ROWS = 200
_INSPECT_MAX_CELLS = 10_000
_INSPECT_MAX_BYTES = 10 * 1024 * 1024
_TOO_LARGE_TO_INSPECT = "Sheet range is too large to inspect; pass a smaller range"
_MAX_FORMULAS = 1_000
_MAX_NOTES = 500
_MAX_LIST = 200
_MAX_VALUES = 50
_MAX_SAMPLE = 10
_MAX_TEXT = 2_000

_VALUE_OPTIONS = {
    "formatted": {"valueRenderOption": "FORMATTED_VALUE"},
    # Raw numbers for arithmetic, but dates as text rather than serial numbers.
    "raw": {"valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "FORMATTED_STRING"},
    "formula": {"valueRenderOption": "FORMULA"},
}
_TAB_PROPERTIES = "properties(sheetId,title,index,sheetType,hidden,gridProperties)"
_OUTLINE_FIELDS = f"properties(title),namedRanges(name,range),sheets({_TAB_PROPERTIES})"
_STRUCTURE_FIELDS = (
    "properties(title,locale,timeZone),namedRanges(name,range),"
    f"sheets({_TAB_PROPERTIES},merges(sheetId),basicFilter(range(sheetId)),"
    "filterViews(filterViewId),conditionalFormats(ranges(sheetId)),"
    "protectedRanges(protectedRangeId),bandedRanges(bandedRangeId),charts(chartId))"
)
_GRID_FIELDS = (
    f"sheets({_TAB_PROPERTIES},merges,basicFilter,"
    "filterViews(title,range,criteria,filterSpecs,sortSpecs),conditionalFormats,"
    "protectedRanges(range,description,warningOnly),bandedRanges(range),"
    "charts(chartId,spec(title)),"
    "data(startRow,startColumn,rowData(values(userEnteredValue,note,dataValidation,"
    "userEnteredFormat(numberFormat)))))"
)

# One side of an A1 range: column letters, row number, or both (``B5``, ``B``, ``5``).
_SIDE = r"([A-Za-z]{1,3})?([0-9]{1,7})?"
_RANGE = re.compile(rf"{_SIDE}(?::{_SIDE})?")


class _ReadTooLargeError(GoogleTransportError):
    """A ``sheets.read`` values response over the byte cap; ``read`` retries smaller once."""


async def sheets_request(operation: str, payload: dict[str, Any], token: str) -> Any:
    """Make one Sheets API call; the only provider boundary in this module."""
    url = f"{_SHEETS_URL}/{quote(payload['id'], safe='')}"
    if operation == "outline":
        return await google_json(url, token, params={"fields": _OUTLINE_FIELDS})
    if operation == "structure":
        return await google_json(url, token, params={"fields": _STRUCTURE_FIELDS})
    if operation == "values":
        download = payload.get("download") is True
        return await google_json(
            f"{url}/values/{quote(payload['range'], safe='')}",
            token,
            params={**_VALUE_OPTIONS[payload["values"]], "majorDimension": "ROWS"},
            timeout=_DOWNLOAD_TIMEOUT if download else 30,
            max_response_bytes=_MAX_DOWNLOAD_BYTES if download else _READ_MAX_BYTES,
            oversize_error=(
                GoogleDownloadError(_TOO_LARGE_TO_DOWNLOAD)
                if download
                else _ReadTooLargeError(_TOO_LARGE_TO_READ)
            ),
        )
    if operation == "grid":
        return await google_json(
            url,
            token,
            params={"ranges": payload["range"], "fields": _GRID_FIELDS},
            max_response_bytes=_INSPECT_MAX_BYTES,
            oversize_error=GoogleTransportError(_TOO_LARGE_TO_INSPECT),
        )
    raise ValueError(f"unknown Sheets operation: {operation}")


# --- A1 notation -------------------------------------------------------------------------


def column_letters(number: int) -> str:
    """Return the A1 letters for a 1-based column number (1 -> A, 27 -> AA)."""
    letters = ""
    while number > 0:
        number, remainder = divmod(number - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def column_number(letters: str) -> int:
    """Return the 1-based column number for A1 letters (A -> 1, AA -> 27)."""
    number = 0
    for char in letters.upper():
        number = number * 26 + ord(char) - ord("A") + 1
    return number


def quote_title(title: str) -> str:
    """Quote a tab title for A1 notation, doubling any single quotes."""
    return "'" + title.replace("'", "''") + "'"


def grid_range_a1(grid: Any, title: str | None = None) -> str | None:
    """Convert a Sheets ``GridRange`` (0-based, end-exclusive) to A1, optionally prefixed.

    Returns ``None`` for a range A1 can't express without the grid size, such as "row 2 to
    the end, all columns" (an axis with a start but no end, other than ``B2:C``).
    """
    if not isinstance(grid, dict):
        return None
    bounds = {}
    for key in ("startRowIndex", "endRowIndex", "startColumnIndex", "endColumnIndex"):
        value = grid.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            return None
        bounds[key] = value
    rows = bounds["startRowIndex"] is not None or bounds["endRowIndex"] is not None
    columns = bounds["startColumnIndex"] is not None or bounds["endColumnIndex"] is not None
    first_row = str((bounds["startRowIndex"] or 0) + 1)
    last_row = str(bounds["endRowIndex"]) if bounds["endRowIndex"] else None
    first_column = column_letters((bounds["startColumnIndex"] or 0) + 1)
    last_column = column_letters(bounds["endColumnIndex"]) if bounds["endColumnIndex"] else None
    if rows and columns:
        if not last_column:
            return None
        a1 = f"{first_column}{first_row}:{last_column}{last_row or ''}"
    elif columns:
        a1 = f"{first_column}:{last_column}" if last_column else None
    elif rows:
        a1 = f"{first_row}:{last_row}" if last_row else None
    else:
        return quote_title(title) if title is not None else None
    if a1 is None or title is None:
        return a1
    return f"{quote_title(title)}!{a1}"


@dataclass(frozen=True)
class Rectangle:
    """A 1-based, inclusive cell rectangle inside one tab."""

    first_row: int
    first_column: int
    last_row: int
    last_column: int

    @property
    def width(self) -> int:
        return self.last_column - self.first_column + 1

    def a1(self, last_row: int | None = None) -> str:
        end = self.last_row if last_row is None else last_row
        return (
            f"{column_letters(self.first_column)}{self.first_row}:"
            f"{column_letters(self.last_column)}{end}"
        )


def parse_range(value: Any) -> tuple[int | None, int | None, int | None, int | None] | None:
    """Validate an A1 range without a tab prefix; return (row, col, row, col) bounds.

    ``None`` means "no range". Missing bounds come back as ``None`` and are filled from the
    tab's grid later. A single side must be a cell (``B5``).
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise GoogleValidationError("range must be an A1 string such as A1:F200")
    match = _RANGE.fullmatch(value.strip())
    if not match:
        raise GoogleValidationError(
            "range must be A1 notation without a tab name, such as A1:F200, A:C, 2:10 or B5"
        )
    start_col, start_row, end_col, end_row = match.groups()
    has_end = ":" in value
    if not (start_col or start_row) or (has_end and not (end_col or end_row)):
        raise GoogleValidationError("range has an empty side")
    if not has_end and not (start_col and start_row):
        raise GoogleValidationError("a single-cell range needs a column and a row, such as B5")
    if not has_end:
        end_col, end_row = start_col, start_row
    bounds = (
        int(start_row) if start_row else None,
        column_number(start_col) if start_col else None,
        int(end_row) if end_row else None,
        column_number(end_col) if end_col else None,
    )
    if any(bound == 0 for bound in bounds):
        raise GoogleValidationError("range rows start at 1")
    return bounds


def resolve_rectangle(bounds: tuple | None, tab: dict[str, Any]) -> Rectangle | None:
    """Fill missing bounds from the tab's grid and clip to it; None for an empty grid."""
    grid_rows, grid_columns = tab["grid_rows"], tab["grid_columns"]
    first_row, first_column, last_row, last_column = bounds or (None, None, None, None)
    first_row, first_column = first_row or 1, first_column or 1
    last_row = min(last_row or grid_rows, grid_rows)
    last_column = min(last_column or grid_columns, grid_columns)
    if bounds is None and (grid_rows < 1 or grid_columns < 1):
        return None
    if first_row > grid_rows or first_column > grid_columns:
        raise GoogleValidationError(
            f"range starts outside the tab ({grid_rows} rows x {grid_columns} columns)"
        )
    if first_row > last_row or first_column > last_column:
        raise GoogleValidationError("range must run from top-left to bottom-right")
    return Rectangle(first_row, first_column, last_row, last_column)


# --- Outline and tabs --------------------------------------------------------------------


def _count(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def _int(value: Any, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _tab(raw: Any) -> dict[str, Any] | None:
    properties = raw.get("properties") if isinstance(raw, dict) else None
    if not isinstance(properties, dict):
        return None
    title = properties.get("title")
    if not isinstance(title, str):
        return None
    grid = properties.get("gridProperties")
    grid = grid if isinstance(grid, dict) else {}
    return {
        "title": title,
        "sheet_id": _int(properties.get("sheetId")),
        "index": _int(properties.get("index")),
        "type": clean(properties.get("sheetType"), 32) or "GRID",
        "hidden": properties.get("hidden") is True,
        "grid_rows": _int(grid.get("rowCount")),
        "grid_columns": _int(grid.get("columnCount")),
        "frozen_rows": _int(grid.get("frozenRowCount")),
        "frozen_columns": _int(grid.get("frozenColumnCount")),
    }


def _tabs(raw: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Return (projected tab, raw sheet) pairs in index order."""
    sheets = raw.get("sheets") if isinstance(raw, dict) else None
    pairs = [(tab, sheet) for sheet in sheets or [] if (tab := _tab(sheet))]
    return sorted(pairs, key=lambda pair: pair[0]["index"])


def _title(raw: Any) -> str | None:
    properties = raw.get("properties") if isinstance(raw, dict) else None
    return clean(properties.get("title"), 500) if isinstance(properties, dict) else None


def _named_ranges(raw: Any, titles: dict[int, str], sheet_id: int | None = None) -> list:
    """Project named ranges to ``{name, range}``; ``sheet_id`` keeps one tab's only."""
    named = raw.get("namedRanges") if isinstance(raw, dict) else None
    result = []
    for item in named if isinstance(named, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("range"), dict):
            continue
        owner = _int(item["range"].get("sheetId"))
        if sheet_id is not None and owner != sheet_id:
            continue
        name = clean(item.get("name"), 256)
        if name:
            result.append({"name": name, "range": grid_range_a1(item["range"], titles.get(owner))})
    return result


def _select_tab(tabs: list[dict[str, Any]], tab: Any) -> dict[str, Any]:
    if not tabs:
        raise GoogleNotFoundError("Spreadsheet has no tabs")
    if tab is None:
        # Skip chart (OBJECT) tabs, which have no cells.
        return next((item for item in tabs if item["type"] == "GRID"), tabs[0])
    if isinstance(tab, bool) or not isinstance(tab, (str, int)):
        raise GoogleValidationError("tab must be a tab title or a sheet_id")
    if isinstance(tab, int):
        if tab < 0:
            raise GoogleValidationError("sheet_id must not be negative")
        found = next((item for item in tabs if item["sheet_id"] == tab), None)
    else:
        text(tab, "tab", maximum=256)  # validate; titles are matched exactly, unstripped
        found = next((item for item in tabs if item["title"] == tab), None)
    if found is None:
        names = ", ".join(
            f"{item['title']} (sheet_id {item['sheet_id']})" for item in tabs[:_MAX_ERROR_TITLES]
        )
        raise GoogleNotFoundError(
            f"Tab not found; tab is a title or a sheet_id, not an index: {names}"
        )
    return found


async def _outline(file_id: str, token: str) -> dict[str, Any]:
    raw = await sheets_request("outline", {"id": file_id}, token)
    return raw if isinstance(raw, dict) else {}


async def tab_titles(file_id: str, token: str) -> list[str]:
    """Private seam for ``drive.read``: tab titles in index order, at most 200."""
    return [tab["title"] for tab, _ in _tabs(await _outline(file_id, token))][:_MAX_TABS]


@tool(namespace="sheets")
async def tabs(file_id: str) -> dict[str, Any]:
    """Return the workbook outline: tabs, grid sizes and structure counts; no cell data."""
    file_id = safe_id(file_id, "file_id")
    require_read()
    raw = await sheets_request("structure", {"id": file_id}, credential().access_token or "")
    raw = raw if isinstance(raw, dict) else {}
    pairs = _tabs(raw)
    projected = [
        {
            **tab,
            "has_basic_filter": isinstance(sheet.get("basicFilter"), dict),
            "filter_views": _count(sheet.get("filterViews")),
            "merges": _count(sheet.get("merges")),
            "conditional_formats": _count(sheet.get("conditionalFormats")),
            "protected_ranges": _count(sheet.get("protectedRanges")),
            "banded_ranges": _count(sheet.get("bandedRanges")),
            "charts": _count(sheet.get("charts")),
        }
        for tab, sheet in pairs
    ]
    titles = {tab["sheet_id"]: tab["title"] for tab, _ in pairs}
    named = _named_ranges(raw, titles)
    properties = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
    return {
        "file_id": file_id,
        "title": _title(raw),
        "locale": clean(properties.get("locale"), 32),
        "time_zone": clean(properties.get("timeZone"), 64),
        "named_ranges": named[:_MAX_NAMED_RANGES],
        "tabs": projected[:_MAX_TABS],
        "truncated": len(projected) > _MAX_TABS or len(named) > _MAX_NAMED_RANGES,
        "provenance": _PROVENANCE,
    }


# --- Cell values -------------------------------------------------------------------------


def _values_option(values: Any) -> str:
    if not isinstance(values, str) or values not in _VALUE_OPTIONS:
        raise GoogleValidationError("values must be formatted, raw or formula")
    return values


def _rows(raw: Any, limit: int) -> list[list[Any]]:
    """Return the response rows, at most ``limit``, padded to a common width with ``""``."""
    values = raw.get("values") if isinstance(raw, dict) else None
    rows = [list(row) if isinstance(row, list) else [] for row in values or []][:limit]
    width = max((len(row) for row in rows), default=0)
    return [row + [""] * (width - len(row)) for row in rows]


async def _selection(
    file_id: str, tab: Any, range: Any, token: str
) -> tuple[dict[str, Any], dict[str, Any], Rectangle | None]:
    """Fetch the outline and resolve (outline, tab, rectangle) for a cell read."""
    outline = await _outline(file_id, token)
    selected = _select_tab([item for item, _ in _tabs(outline)], tab)
    return outline, selected, resolve_rectangle(parse_range(range), selected)


def _envelope(file_id: str, outline: dict, selected: dict) -> dict[str, Any]:
    return {
        "file_id": file_id,
        "title": _title(outline),
        "tab": selected["title"],
        "sheet_id": selected["sheet_id"],
    }


async def _read_values(
    file_id: str, selected: dict, rectangle: Rectangle, rows: int, values: str, token: str
) -> Any:
    end = rectangle.first_row + rows - 1
    return await sheets_request(
        "values",
        {
            "id": file_id,
            "range": f"{quote_title(selected['title'])}!{rectangle.a1(end)}",
            "values": values,
        },
        token,
    )


@tool(namespace="sheets")
async def read(
    file_id: str, tab: str | int | None = None, range: str | None = None, values: str = "formatted"
) -> dict[str, Any]:
    """Read one tab's cells, at most 50,000 per call, with a continuation range."""
    file_id = safe_id(file_id, "file_id")
    values = _values_option(values)
    parse_range(range)  # validate before any provider call
    require_read()
    token = credential().access_token or ""
    outline, selected, rectangle = await _selection(file_id, tab, range, token)
    result = _envelope(file_id, outline, selected)
    if rectangle is None:
        return {
            **result,
            "range": None,
            "values": values,
            "rows": [],
            "row_count": 0,
            "column_count": 0,
            "truncated": False,
            "next_range": None,
            "provenance": _PROVENANCE,
        }
    requested = min(
        rectangle.last_row - rectangle.first_row + 1,
        max(1, _READ_REQUEST_CELLS // rectangle.width),
    )
    try:
        raw = await _read_values(file_id, selected, rectangle, requested, values, token)
    except _ReadTooLargeError:
        # Long text cells: 200,000 requested cells can exceed the byte cap when the
        # 50,000 kept would not. Ask for only the rows that can be kept.
        smaller = min(requested, max(1, _READ_MAX_CELLS // rectangle.width))
        if smaller == requested:
            raise
        requested = smaller
        raw = await _read_values(file_id, selected, rectangle, requested, values, token)
    requested_end = rectangle.first_row + requested - 1
    rows = _rows(raw, requested)
    width = len(rows[0]) if rows else 0
    keep = max(1, _READ_MAX_CELLS // width) if width else len(rows)
    cut = len(rows) > keep
    rows = rows[:keep]
    covered_end = rectangle.first_row + len(rows) - 1 if cut else requested_end
    # The API trims trailing empty rows, so only the requested end tells whether rows remain.
    truncated = cut or requested_end < rectangle.last_row
    return {
        **result,
        "range": rectangle.a1(covered_end),
        "values": values,
        "rows": rows,
        "row_count": len(rows),
        "column_count": width,
        "truncated": truncated,
        "next_range": (
            Rectangle(
                covered_end + 1, rectangle.first_column, rectangle.last_row, rectangle.last_column
            ).a1()
            if truncated
            else None
        ),
        "provenance": _PROVENANCE,
    }


def _csv_cell(value: Any) -> Any:
    """Write booleans as Sheets shows them, not as Python's ``True``/``False``."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return value


@tool(namespace="sheets")
async def download(
    file_id: str, tab: str | int | None = None, range: str | None = None, values: str = "raw"
) -> dict[str, Any]:
    """Write one tab (or a range of it) as UTF-8 CSV to a private temp file."""
    file_id = safe_id(file_id, "file_id")
    values = _values_option(values)
    parse_range(range)  # validate before any provider call
    require_read()
    token = credential().access_token or ""
    outline, selected, rectangle = await _selection(file_id, tab, range, token)
    rows: list[list[Any]] = []
    if rectangle is not None:
        raw = await sheets_request(
            "values",
            {
                "id": file_id,
                "range": f"{quote_title(selected['title'])}!{rectangle.a1()}",
                "values": values,
                "download": True,
            },
            token,
        )
        rows = _rows(raw, rectangle.last_row - rectangle.first_row + 1)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerows([_csv_cell(cell) for cell in row] for row in rows)
    content = buffer.getvalue().encode("utf-8")
    envelope = _envelope(file_id, outline, selected)
    path = write_download(
        f"{envelope['title'] or file_id}-{selected['title']}.csv", file_id, content
    )
    return {
        **envelope,
        "range": rectangle.a1() if rectangle else None,
        "values": values,
        "format": "file",
        "path": path,
        "mime_type": "text/csv",
        "size": len(content),
        "row_count": len(rows),
        "column_count": len(rows[0]) if rows else 0,
        "provenance": _PROVENANCE,
        "content": None,
    }


# --- Structure -----------------------------------------------------------------------------


def _condition(raw: Any) -> tuple[str | None, list[str]]:
    """Project a ``BooleanCondition`` to (type, values)."""
    if not isinstance(raw, dict):
        return None, []
    values = []
    for item in raw.get("values") if isinstance(raw.get("values"), list) else []:
        if isinstance(item, dict):
            value = item.get("userEnteredValue", item.get("relativeDate"))
            if isinstance(value, str):
                values.append(value[:_MAX_TEXT])
    return clean(raw.get("type"), 64), values[:_MAX_VALUES]


def _criteria(column_index: Any, raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or isinstance(column_index, bool):
        return None
    try:
        column = column_letters(int(column_index) + 1)
    except (TypeError, ValueError):
        return None
    condition, values = _condition(raw.get("condition"))
    hidden = raw.get("hiddenValues")
    return {
        "column": column,
        "condition": condition,
        "values": values,
        "hidden_values": [value[:_MAX_TEXT] for value in hidden if isinstance(value, str)][
            :_MAX_VALUES
        ]
        if isinstance(hidden, list)
        else [],
    }


def _filter(raw: Any, *, view: bool = False) -> dict[str, Any] | None:
    """Project a basic filter, or with ``view`` a filter view, to ``{range, criteria, sort}``.

    A filter view also gets ``title`` (``None`` when Google omits it).
    """
    if not isinstance(raw, dict):
        return None
    criteria = []
    specs = raw.get("filterSpecs")
    for spec in specs if isinstance(specs, list) else []:
        if isinstance(spec, dict):
            criteria.append(_criteria(spec.get("columnIndex"), spec.get("filterCriteria")))
    legacy = raw.get("criteria")
    if not criteria and isinstance(legacy, dict):
        criteria = [_criteria(index, value) for index, value in legacy.items()]
    sort = []
    sort_specs = raw.get("sortSpecs")
    for spec in sort_specs if isinstance(sort_specs, list) else []:
        index = spec.get("dimensionIndex") if isinstance(spec, dict) else None
        if isinstance(index, int) and not isinstance(index, bool):
            sort.append(
                {"column": column_letters(index + 1), "order": clean(spec.get("sortOrder"), 32)}
            )
    result = {
        "range": grid_range_a1(raw.get("range")),
        "criteria": [item for item in criteria if item][:_MAX_LIST],
        "sort": sort[:_MAX_LIST],
    }
    if view:
        result = {"title": clean(raw.get("title"), 256), **result}
    return result


def _conditional_format(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    ranges = raw.get("ranges") if isinstance(raw.get("ranges"), list) else []
    a1 = [value for value in (grid_range_a1(item) for item in ranges) if value][:_MAX_VALUES]
    if isinstance(raw.get("gradientRule"), dict):
        return {"ranges": a1, "kind": "gradient", "condition": None, "values": []}
    rule = raw.get("booleanRule")
    condition, values = _condition(rule.get("condition") if isinstance(rule, dict) else None)
    return {"ranges": a1, "kind": "boolean", "condition": condition, "values": values}


def _protected_range(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "range": grid_range_a1(raw.get("range")),
        "description": clean(raw.get("description"), _MAX_TEXT),
        "warning_only": raw.get("warningOnly") is True,
    }


def _chart(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    spec = raw.get("spec") if isinstance(raw.get("spec"), dict) else {}
    return {"chart_id": _int(raw.get("chartId")), "title": clean(spec.get("title"), 256)}


def _cells(sheet: dict[str, Any]):
    """Yield (A1 cell, CellData) for every cell in the grid response."""
    data = sheet.get("data") if isinstance(sheet.get("data"), list) else []
    for grid in data:
        if not isinstance(grid, dict):
            continue
        start_row, start_column = _int(grid.get("startRow")), _int(grid.get("startColumn"))
        rows = grid.get("rowData") if isinstance(grid.get("rowData"), list) else []
        for row_offset, row in enumerate(rows):
            values = row.get("values") if isinstance(row, dict) else None
            for column_offset, cell in enumerate(values if isinstance(values, list) else []):
                if isinstance(cell, dict) and cell:
                    column = start_column + column_offset + 1
                    yield column, f"{column_letters(column)}{start_row + row_offset + 1}", cell


def _cell_details(sheet: dict[str, Any]) -> dict[str, list]:
    """Collect formulas and notes per cell; group validation rules and number formats."""
    formulas, notes = [], []
    validation: dict[str, dict[str, Any]] = {}
    formats: dict[str, dict[tuple, int]] = {}
    for column, cell, data in _cells(sheet):
        entered = data.get("userEnteredValue")
        formula = entered.get("formulaValue") if isinstance(entered, dict) else None
        if isinstance(formula, str):
            formulas.append({"cell": cell, "formula": formula[:_MAX_TEXT]})
        note = data.get("note")
        if isinstance(note, str) and note.strip():
            notes.append({"cell": cell, "note": note[:_MAX_TEXT]})
        rule = data.get("dataValidation")
        if isinstance(rule, dict):
            condition, values = _condition(rule.get("condition"))
            strict = rule.get("strict") is True
            key = json.dumps([condition, values, strict])
            group = validation.setdefault(
                key,
                {
                    "condition": condition,
                    "values": values,
                    "strict": strict,
                    "cells": 0,
                    "sample": [],
                },
            )
            group["cells"] += 1
            if len(group["sample"]) < _MAX_SAMPLE:
                group["sample"].append(cell)
        entered_format = data.get("userEnteredFormat")
        number = entered_format.get("numberFormat") if isinstance(entered_format, dict) else None
        if isinstance(number, dict):
            shape = (clean(number.get("type"), 32), clean(number.get("pattern"), 256))
            counts = formats.setdefault(column_letters(column), {})
            counts[shape] = counts.get(shape, 0) + 1
    number_formats = []
    for column, counts in formats.items():
        (kind, pattern), cells = max(counts.items(), key=lambda item: item[1])
        number_formats.append({"column": column, "type": kind, "pattern": pattern, "cells": cells})
    number_formats.sort(key=lambda item: column_number(item["column"]))
    return {
        "formulas": formulas,
        "notes": notes,
        "data_validation": list(validation.values()),
        "number_formats": number_formats,
    }


def _projected(raw: Any, project) -> list:
    return (
        [item for item in (project(value) for value in raw or []) if item]
        if isinstance(raw, list)
        else []
    )


@tool(namespace="sheets")
async def inspect(
    file_id: str, tab: str | int | None = None, range: str | None = None
) -> dict[str, Any]:
    """Describe a tab's structure: formulas, notes, validation, formats, filters and more."""
    file_id = safe_id(file_id, "file_id")
    parse_range(range)  # validate before any provider call
    require_read()
    token = credential().access_token or ""
    outline, selected, rectangle = await _selection(file_id, tab, range, token)
    titles = {item["sheet_id"]: item["title"] for item, _ in _tabs(outline)}
    named = _named_ranges(outline, titles, selected["sheet_id"])
    sheet: dict[str, Any] = {}
    covered = truncated = None
    if rectangle is not None:
        rows = min(
            rectangle.last_row - rectangle.first_row + 1,
            _INSPECT_MAX_ROWS,
            max(1, _INSPECT_MAX_CELLS // rectangle.width),
        )
        covered = rectangle.first_row + rows - 1
        truncated = covered < rectangle.last_row
        raw = await sheets_request(
            "grid",
            {"id": file_id, "range": f"{quote_title(selected['title'])}!{rectangle.a1(covered)}"},
            token,
        )
        found = _tabs(raw if isinstance(raw, dict) else {})
        sheet = next((s for t, s in found if t["sheet_id"] == selected["sheet_id"]), {})
    lists = {
        **_cell_details(sheet),
        "merges": [value for value in map(grid_range_a1, sheet.get("merges") or []) if value],
        "filter_views": _projected(sheet.get("filterViews"), lambda item: _filter(item, view=True)),
        "conditional_formats": _projected(sheet.get("conditionalFormats"), _conditional_format),
        "protected_ranges": _projected(sheet.get("protectedRanges"), _protected_range),
        "banded_ranges": [
            value
            for value in (
                grid_range_a1(item.get("range")) if isinstance(item, dict) else None
                for item in sheet.get("bandedRanges") or []
            )
            if value
        ],
        "charts": _projected(sheet.get("charts"), _chart),
        "named_ranges": named,
    }
    caps = {"formulas": _MAX_FORMULAS, "notes": _MAX_NOTES}
    capped = {name: items[: caps.get(name, _MAX_LIST)] for name, items in lists.items()}
    return {
        **_envelope(file_id, outline, selected),
        "range": rectangle.a1(covered) if rectangle else None,
        "truncated": bool(truncated),
        "next_range": (
            Rectangle(
                covered + 1, rectangle.first_column, rectangle.last_row, rectangle.last_column
            ).a1()
            if truncated
            else None
        ),
        "basic_filter": _filter(sheet.get("basicFilter")),
        **capped,
        "list_truncated": {
            name: len(items) > caps.get(name, _MAX_LIST) for name, items in lists.items()
        },
        "provenance": _PROVENANCE,
    }


__all__ = ["tabs", "read", "download", "inspect"]
