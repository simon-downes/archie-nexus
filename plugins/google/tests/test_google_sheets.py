"""Sheets tools: workbook outline, tab selection, A1 ranges and bounded cell reads."""

from __future__ import annotations

import csv
import stat
from pathlib import Path

import pytest
from archie_plugins.google import sheets
from archie_plugins.google.common import (
    GoogleAuthorizationError,
    GoogleDownloadError,
    GoogleNotFoundError,
    GoogleTransportError,
    GoogleValidationError,
)


def _sheet(title, sheet_id, index, rows=1000, columns=26, **extra):
    grid = {"rowCount": rows, "columnCount": columns}
    return {
        "properties": {
            "sheetId": sheet_id,
            "title": title,
            "index": index,
            "sheetType": "GRID",
            "gridProperties": grid,
        },
        **extra,
    }


def _outline(*sheet_list, title="Book", **extra):
    return {"properties": {"title": title}, "sheets": list(sheet_list), **extra}


TWO_TABS = _outline(
    # Listed out of index order on purpose: tabs must come back sorted by index.
    _sheet("Brand 2026 YTD", 785146063, 1, rows=3828, columns=27),
    _sheet("Buyer 2026 YTD", 0, 0),
)


def _fake(monkeypatch, outline=TWO_TABS, values=None):
    """Replace ``sheets_request``; returns the recorded (operation, payload) calls."""
    calls = []

    async def fake_request(operation, payload, token):
        calls.append((operation, payload))
        if operation in {"outline", "structure"}:
            return outline
        if operation == "values":
            return {"values": values if values is not None else [["a", "b"], ["c"]]}
        raise AssertionError(operation)

    monkeypatch.setattr(sheets, "sheets_request", fake_request)
    return calls


# --- Provider boundary ---------------------------------------------------------------------


@pytest.fixture
def json_calls(monkeypatch):
    calls = []

    async def fake_google_json(url, token, *, params=None, **kwargs):
        calls.append((url, params, kwargs))
        return {}

    monkeypatch.setattr(sheets, "google_json", fake_google_json)
    return calls


async def test_outline_requests_properties_only(json_calls):
    await sheets.sheets_request("outline", {"id": "s/1"}, "t")
    [(url, params, _)] = json_calls
    assert url == "https://sheets.googleapis.com/v4/spreadsheets/s%2F1"
    assert "data" not in params["fields"]
    assert "gridProperties" in params["fields"]


async def test_structure_mask_has_no_cell_data(json_calls):
    await sheets.sheets_request("structure", {"id": "s1"}, "t")
    [(_, params, _)] = json_calls
    assert "data" not in params["fields"].replace("basicFilter", "")
    for field in ("merges", "filterViews", "conditionalFormats", "charts", "namedRanges"):
        assert field in params["fields"]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ("formatted", {"valueRenderOption": "FORMATTED_VALUE"}),
        (
            "raw",
            {"valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "FORMATTED_STRING"},
        ),
        ("formula", {"valueRenderOption": "FORMULA"}),
    ],
)
async def test_values_request_maps_render_options(json_calls, values, expected):
    await sheets.sheets_request(
        "values", {"id": "s1", "range": "'It''s / #1'!A1:B2", "values": values}, "t"
    )
    [(url, params, kwargs)] = json_calls
    assert url == (
        "https://sheets.googleapis.com/v4/spreadsheets/s1/values/"
        "%27It%27%27s%20%2F%20%231%27%21A1%3AB2"
    )
    assert params == {**expected, "majorDimension": "ROWS"}
    assert kwargs["max_response_bytes"] == 20 * 1024 * 1024
    assert isinstance(kwargs["oversize_error"], GoogleTransportError)


# --- A1 helpers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("number", "letters"), [(1, "A"), (26, "Z"), (27, "AA"), (100, "CV"), (18278, "ZZZ")]
)
def test_column_letters_round_trip(number, letters):
    assert sheets.column_letters(number) == letters
    assert sheets.column_number(letters) == number


@pytest.mark.parametrize(
    ("value", "bounds"),
    [
        ("A1:F200", (1, 1, 200, 6)),
        ("A:C", (None, 1, None, 3)),
        ("2:10", (2, None, 10, None)),
        ("B5", (5, 2, 5, 2)),
        ("b5:d", (5, 2, None, 4)),
    ],
)
def test_parse_range_accepts_a1(value, bounds):
    assert sheets.parse_range(value) == bounds


@pytest.mark.parametrize("value", ["Sheet1!A1", "A1:", "", "ZZZZ1", "B", "A0", ":B2", 5])
def test_parse_range_rejects_invalid(value):
    with pytest.raises(GoogleValidationError):
        sheets.parse_range(value)


@pytest.mark.parametrize(
    ("grid", "title", "expected"),
    [
        (
            {"startRowIndex": 0, "endRowIndex": 2, "startColumnIndex": 1, "endColumnIndex": 3},
            None,
            "B1:C2",
        ),
        ({"startColumnIndex": 0, "endColumnIndex": 2}, None, "A:B"),
        ({"startRowIndex": 4, "endRowIndex": 10}, None, "5:10"),
        ({"sheetId": 0}, "It's", "'It''s'"),
        (
            {"startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 1},
            "T",
            "'T'!A1:A1",
        ),
    ],
)
def test_grid_range_a1(grid, title, expected):
    assert sheets.grid_range_a1(grid, title) == expected


# --- sheets.tabs -----------------------------------------------------------------------------


async def test_tabs_projects_outline_and_structure_counts(monkeypatch):
    outline = _outline(
        _sheet(
            "Data",
            7,
            1,
            rows=500,
            columns=8,
            merges=[{"sheetId": 7}] * 2,
            basicFilter={"range": {"sheetId": 7}},
            filterViews=[{"filterViewId": 1}],
            conditionalFormats=[{}] * 3,
            protectedRanges=[{}],
            bandedRanges=[{}],
            charts=[{"chartId": 9}],
        ),
        _sheet("Summary", 0, 0),
        title="Revenue",
        namedRanges=[
            {
                "name": "Totals",
                "range": {
                    "sheetId": 7,
                    "startRowIndex": 0,
                    "endRowIndex": 10,
                    "startColumnIndex": 0,
                    "endColumnIndex": 2,
                },
            }
        ],
    )
    outline["properties"].update({"locale": "en_GB", "timeZone": "Europe/London"})
    outline["sheets"][0]["properties"]["gridProperties"]["frozenRowCount"] = 1
    calls = _fake(monkeypatch, outline=outline)
    result = await sheets.tabs("s1")
    assert [op for op, _ in calls] == ["structure"]
    assert result["title"] == "Revenue"
    assert result["locale"] == "en_GB" and result["time_zone"] == "Europe/London"
    assert result["named_ranges"] == [{"name": "Totals", "range": "'Data'!A1:B10"}]
    assert result["truncated"] is False
    assert result["provenance"] == "google.sheets"
    summary, data = result["tabs"]
    assert summary["title"] == "Summary" and summary["index"] == 0
    assert summary["has_basic_filter"] is False and summary["merges"] == 0
    assert data == {
        "title": "Data",
        "sheet_id": 7,
        "index": 1,
        "type": "GRID",
        "hidden": False,
        "grid_rows": 500,
        "grid_columns": 8,
        "frozen_rows": 1,
        "frozen_columns": 0,
        "has_basic_filter": True,
        "filter_views": 1,
        "merges": 2,
        "conditional_formats": 3,
        "protected_ranges": 1,
        "banded_ranges": 1,
        "charts": 1,
    }


async def test_tabs_caps_tab_list(monkeypatch):
    outline = _outline(*[_sheet(f"T{i}", i, i) for i in range(205)])
    _fake(monkeypatch, outline=outline)
    result = await sheets.tabs("s1")
    assert len(result["tabs"]) == 200
    assert result["truncated"] is True


@pytest.mark.parametrize(
    "call",
    [
        lambda: sheets.tabs("s1"),
        lambda: sheets.read("s1"),
        lambda: sheets.download("s1"),
        lambda: sheets.inspect("s1"),
    ],
)
async def test_reads_disabled_fail_before_provider(monkeypatch, policy, call):
    calls = _fake(monkeypatch)
    policy({"google": {"read": {"enabled": False}}})
    with pytest.raises(GoogleAuthorizationError):
        await call()
    assert calls == []


# --- sheets.read: tab selection --------------------------------------------------------------


async def test_read_defaults_to_first_tab_by_index(monkeypatch):
    calls = _fake(monkeypatch)
    result = await sheets.read("s1")
    assert calls[1][1]["range"] == "'Buyer 2026 YTD'!A1:Z1000"
    assert result["tab"] == "Buyer 2026 YTD" and result["sheet_id"] == 0
    assert result["title"] == "Book"


async def test_read_selects_tab_by_title_and_by_sheet_id(monkeypatch):
    calls = _fake(monkeypatch)
    by_title = await sheets.read("s1", tab="Brand 2026 YTD")
    by_id = await sheets.read("s1", tab=785146063)
    assert by_title["tab"] == by_id["tab"] == "Brand 2026 YTD"
    assert calls[1][1]["range"] == "'Brand 2026 YTD'!A1:AA3828"


async def test_read_quotes_titles_with_single_quotes(monkeypatch):
    calls = _fake(monkeypatch, outline=_outline(_sheet("Bob's / Q1", 3, 0, rows=5, columns=2)))
    await sheets.read("s1", tab="Bob's / Q1")
    assert calls[1][1]["range"] == "'Bob''s / Q1'!A1:B5"


@pytest.mark.parametrize("tab", ["brand 2026 ytd", "Nope", 12345])
async def test_read_unknown_tab_names_valid_tabs(monkeypatch, tab):
    calls = _fake(monkeypatch)
    with pytest.raises(
        GoogleNotFoundError,
        match=r"Buyer 2026 YTD \(sheet_id 0\), Brand 2026 YTD \(sheet_id 785146063\)",
    ):
        await sheets.read("s1", tab=tab)
    assert [op for op, _ in calls] == ["outline"]


@pytest.mark.parametrize("tab", [True, -1, 1.5, ["x"]])
async def test_read_rejects_invalid_tab_types(monkeypatch, tab):
    _fake(monkeypatch)
    with pytest.raises(GoogleValidationError):
        await sheets.read("s1", tab=tab)


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"values": "pretty"}, GoogleValidationError),
        ({"range": "Sheet1!A1"}, GoogleValidationError),
    ],
)
async def test_read_validates_before_provider(monkeypatch, kwargs, error):
    calls = _fake(monkeypatch)
    with pytest.raises(error):
        await sheets.read("s1", **kwargs)
    assert calls == []


@pytest.mark.parametrize("values", ["formatted", "raw", "formula"])
async def test_read_passes_values_option(monkeypatch, values):
    calls = _fake(monkeypatch)
    result = await sheets.read("s1", values=values)
    assert calls[1][1]["values"] == values
    assert result["values"] == values


# --- sheets.read: shape and bounds -----------------------------------------------------------


async def test_read_pads_ragged_rows(monkeypatch):
    _fake(monkeypatch, values=[["RANK", "NAME", "GBP"], ["1", "Sprive"], []])
    result = await sheets.read("s1")
    assert result["rows"] == [["RANK", "NAME", "GBP"], ["1", "Sprive", ""], ["", "", ""]]
    assert result["row_count"] == 3 and result["column_count"] == 3
    assert result["truncated"] is False and result["next_range"] is None
    assert result["range"] == "A1:Z1000"


async def test_read_empty_tab(monkeypatch):
    _fake(monkeypatch, values=[])
    result = await sheets.read("s1")
    assert result["rows"] == [] and result["truncated"] is False


BIG = _outline(_sheet("Big", 0, 0, rows=100_000, columns=3))


async def test_read_cuts_at_cell_cap_and_continues(monkeypatch):
    calls = _fake(monkeypatch, outline=BIG, values=[["x", "y", "z"]] * 66_666)
    result = await sheets.read("s1")
    assert calls[1][1]["range"] == "'Big'!A1:C66666"
    assert result["row_count"] == 16_666
    assert result["range"] == "A1:C16666"
    assert result["truncated"] is True
    assert result["next_range"] == "A16667:C100000"


async def test_read_truncates_when_request_ends_before_rectangle(monkeypatch):
    """Fewer rows back than requested doesn't mean the tab ended: the API drops empty rows."""
    _fake(monkeypatch, outline=BIG, values=[["x", "y", "z"]] * 10)
    result = await sheets.read("s1")
    assert result["row_count"] == 10
    assert result["range"] == "A1:C66666"
    assert result["truncated"] is True
    assert result["next_range"] == "A66667:C100000"


async def test_read_ranged_continuation_keeps_columns(monkeypatch):
    wide = _outline(_sheet("Big", 0, 0, rows=100_000, columns=4))
    calls = _fake(monkeypatch, outline=wide, values=[["x", "y", "z"]] * 66_666)
    result = await sheets.read("s1", range="B5:D90000")
    assert calls[1][1]["range"] == "'Big'!B5:D66670"
    assert result["range"] == "B5:D16670"
    assert result["next_range"] == "B16671:D90000"


async def test_read_covered_rectangle_is_not_truncated(monkeypatch):
    _fake(monkeypatch, outline=BIG, values=[["x"]] * 3)
    result = await sheets.read("s1", range="A1:C3")
    assert result["truncated"] is False and result["next_range"] is None
    assert result["range"] == "A1:C3"


async def test_read_clips_range_to_grid(monkeypatch):
    calls = _fake(monkeypatch, outline=_outline(_sheet("T", 0, 0, rows=1000, columns=5)))
    await sheets.read("s1", range="B2:Z5000")
    assert calls[1][1]["range"] == "'T'!B2:E1000"


async def test_read_range_starting_outside_grid_is_rejected(monkeypatch):
    _fake(monkeypatch, outline=_outline(_sheet("T", 0, 0, rows=1000, columns=5)))
    with pytest.raises(GoogleValidationError, match="1000 rows x 5 columns"):
        await sheets.read("s1", range="A2000")


async def test_tab_titles_seam_returns_titles_in_index_order(monkeypatch):
    _fake(monkeypatch)
    assert await sheets.tab_titles("s1", "t") == ["Buyer 2026 YTD", "Brand 2026 YTD"]


# --- sheets.download -------------------------------------------------------------------------


async def test_download_writes_private_csv_of_whole_tab(monkeypatch, temp_root):
    rows = [["RANK", "NAME", "GBP", "ACTIVE"], [1, "Sprive, Ltd", 2118460.5, True], [2, "Bob's"]]
    calls = _fake(monkeypatch, values=rows)
    result = await sheets.download("s1", tab="Brand 2026 YTD")
    operation, payload = calls[1]
    assert operation == "values"
    assert payload == {
        "id": "s1",
        "range": "'Brand 2026 YTD'!A1:AA3828",
        "values": "raw",
        "download": True,
    }
    path = Path(result["path"])
    assert path.parent.parent == temp_root
    assert path.name == "Book-Brand_2026_YTD.csv"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with path.open(newline="", encoding="utf-8") as handle:
        assert list(csv.reader(handle)) == [
            ["RANK", "NAME", "GBP", "ACTIVE"],
            ["1", "Sprive, Ltd", "2118460.5", "TRUE"],
            ["2", "Bob's", "", ""],
        ]
    assert result["format"] == "file"
    assert result["mime_type"] == "text/csv"
    assert result["size"] == path.stat().st_size
    assert result["row_count"] == 3 and result["column_count"] == 4
    assert result["range"] == "A1:AA3828"
    assert result["content"] is None
    assert result["provenance"] == "google.sheets"


async def test_download_has_no_cell_cap(monkeypatch, temp_root):
    calls = _fake(monkeypatch, outline=BIG, values=[["x", "y", "z"]] * 100_000)
    result = await sheets.download("s1")
    assert calls[1][1]["range"] == "'Big'!A1:C100000"
    assert result["row_count"] == 100_000


async def test_download_oversize_raises_and_writes_nothing(monkeypatch, temp_root):
    async def fake_request(operation, payload, token):
        if operation == "outline":
            return TWO_TABS
        raise GoogleDownloadError("Sheet range exceeds 50 MiB; pass a smaller range")

    monkeypatch.setattr(sheets, "sheets_request", fake_request)
    with pytest.raises(GoogleDownloadError):
        await sheets.download("s1")
    assert list(temp_root.iterdir()) == []


async def test_download_values_request_uses_download_limits(json_calls):
    await sheets.sheets_request(
        "values", {"id": "s1", "range": "'T'!A1:B2", "values": "raw", "download": True}, "t"
    )
    [(_, _, kwargs)] = json_calls
    assert kwargs["max_response_bytes"] == 50 * 1024 * 1024
    assert kwargs["timeout"] == 120
    assert isinstance(kwargs["oversize_error"], GoogleDownloadError)


# --- sheets.inspect --------------------------------------------------------------------------


def _gr(r0, r1, c0, c1, sheet_id=0):
    return {
        "sheetId": sheet_id,
        "startRowIndex": r0,
        "endRowIndex": r1,
        "startColumnIndex": c0,
        "endColumnIndex": c1,
    }


def _grid_sheet(cells=None, **extra):
    """A grid response for tab 'Buyer 2026 YTD' (sheet 0) with rowData starting at A1."""
    sheet = _sheet("Buyer 2026 YTD", 0, 0)
    sheet["data"] = [{"rowData": [{"values": row} for row in (cells or [])]}]
    sheet.update(extra)
    return {"sheets": [sheet]}


def _fake_grid(monkeypatch, grid, outline=TWO_TABS):
    calls = []

    async def fake_request(operation, payload, token):
        calls.append((operation, payload))
        if operation == "outline":
            return outline
        if operation == "grid":
            return grid
        raise AssertionError(operation)

    monkeypatch.setattr(sheets, "sheets_request", fake_request)
    return calls


CURRENCY = {"numberFormat": {"type": "CURRENCY", "pattern": "£#,##0"}}
LIST_RULE = {
    "condition": {
        "type": "ONE_OF_LIST",
        "values": [{"userEnteredValue": "Yes"}, {"userEnteredValue": "No"}],
    },
    "strict": True,
}


async def test_inspect_projects_structure(monkeypatch):
    cells = [
        [{"userEnteredValue": {"stringValue": "Name"}, "note": "From the warehouse"}, {}, {}],
        [
            {"userEnteredValue": {"stringValue": "Sprive"}},
            {"userEnteredValue": {"numberValue": 2118460}, "userEnteredFormat": CURRENCY},
            {"userEnteredValue": {"stringValue": "Yes"}, "dataValidation": LIST_RULE},
        ],
        [
            {},
            {"userEnteredValue": {"formulaValue": "=SUM(B2:B2)"}, "userEnteredFormat": CURRENCY},
            {"dataValidation": LIST_RULE},
        ],
    ]
    grid = _grid_sheet(
        cells,
        merges=[_gr(0, 1, 1, 3)],
        basicFilter={
            "range": _gr(0, 3, 0, 3),
            "filterSpecs": [
                {
                    "columnIndex": 1,
                    "filterCriteria": {
                        "condition": {
                            "type": "NUMBER_GREATER",
                            "values": [{"userEnteredValue": "0"}],
                        },
                        "hiddenValues": ["n/a"],
                    },
                }
            ],
            "sortSpecs": [{"dimensionIndex": 1, "sortOrder": "DESCENDING"}],
        },
        filterViews=[{"title": "Big buyers", "range": _gr(0, 3, 0, 3), "criteria": {}}],
        conditionalFormats=[
            {
                "ranges": [_gr(1, 3, 1, 2)],
                "booleanRule": {
                    "condition": {"type": "NUMBER_LESS", "values": [{"userEnteredValue": "0"}]},
                    "format": {"backgroundColor": {"red": 1}},
                },
            },
            {"ranges": [_gr(1, 3, 1, 2)], "gradientRule": {"minpoint": {"type": "MIN"}}},
        ],
        protectedRanges=[{"range": _gr(0, 1, 0, 3), "description": "Header", "warningOnly": True}],
        bandedRanges=[{"range": _gr(0, 3, 0, 3)}],
        charts=[{"chartId": 42, "spec": {"title": "Revenue"}}],
    )
    outline = {
        **TWO_TABS,
        "namedRanges": [
            {"name": "Totals", "range": _gr(1, 3, 1, 2)},
            {"name": "Elsewhere", "range": _gr(0, 1, 0, 1, sheet_id=785146063)},
        ],
    }
    calls = _fake_grid(monkeypatch, grid, outline=outline)
    result = await sheets.inspect("s1")
    assert calls[1] == ("grid", {"id": "s1", "range": "'Buyer 2026 YTD'!A1:Z200"})
    assert result["tab"] == "Buyer 2026 YTD"
    assert result["range"] == "A1:Z200"
    assert result["truncated"] is True and result["next_range"] == "A201:Z1000"
    assert result["formulas"] == [{"cell": "B3", "formula": "=SUM(B2:B2)"}]
    assert result["notes"] == [{"cell": "A1", "note": "From the warehouse"}]
    assert result["data_validation"] == [
        {
            "condition": "ONE_OF_LIST",
            "values": ["Yes", "No"],
            "strict": True,
            "cells": 2,
            "sample": ["C2", "C3"],
        }
    ]
    assert result["number_formats"] == [
        {"column": "B", "type": "CURRENCY", "pattern": "£#,##0", "cells": 2}
    ]
    assert result["merges"] == ["B1:C1"]
    assert result["basic_filter"] == {
        "range": "A1:C3",
        "criteria": [
            {
                "column": "B",
                "condition": "NUMBER_GREATER",
                "values": ["0"],
                "hidden_values": ["n/a"],
            }
        ],
        "sort": [{"column": "B", "order": "DESCENDING"}],
    }
    assert result["filter_views"] == [
        {"title": "Big buyers", "range": "A1:C3", "criteria": [], "sort": []}
    ]
    assert result["conditional_formats"] == [
        {"ranges": ["B2:B3"], "kind": "boolean", "condition": "NUMBER_LESS", "values": ["0"]},
        {"ranges": ["B2:B3"], "kind": "gradient", "condition": None, "values": []},
    ]
    assert result["protected_ranges"] == [
        {"range": "A1:C1", "description": "Header", "warning_only": True}
    ]
    assert result["banded_ranges"] == ["A1:C3"]
    assert result["charts"] == [{"chart_id": 42, "title": "Revenue"}]
    assert result["named_ranges"] == [{"name": "Totals", "range": "'Buyer 2026 YTD'!B2:B3"}]
    assert not any(result["list_truncated"].values())
    assert result["provenance"] == "google.sheets"


async def test_inspect_offsets_cells_by_grid_start(monkeypatch):
    grid = _grid_sheet()
    grid["sheets"][0]["data"] = [
        {
            "startRow": 4,
            "startColumn": 2,
            "rowData": [{"values": [{"userEnteredValue": {"formulaValue": "=1"}}]}],
        }
    ]
    _fake_grid(monkeypatch, grid)
    result = await sheets.inspect("s1", range="C5:D6")
    assert result["formulas"] == [{"cell": "C5", "formula": "=1"}]
    assert result["truncated"] is False and result["next_range"] is None


@pytest.mark.parametrize(
    ("outline", "kwargs", "requested", "next_range"),
    [
        (_outline(_sheet("T", 0, 0, rows=1000, columns=100)), {}, "A1:CV100", "A101:CV1000"),
        (
            _outline(_sheet("T", 0, 0, rows=10000, columns=26)),
            {"range": "A1:Z5000"},
            "A1:Z200",
            "A201:Z5000",
        ),
        (_outline(_sheet("T", 0, 0, rows=50, columns=26)), {}, "A1:Z50", None),
        (_outline(_sheet("T", 0, 0, rows=10, columns=18278)), {}, "A1:ZZZ1", "A2:ZZZ10"),
    ],
)
async def test_inspect_bounds_the_grid_window(monkeypatch, outline, kwargs, requested, next_range):
    calls = _fake_grid(monkeypatch, {"sheets": []}, outline=outline)
    result = await sheets.inspect("s1", **kwargs)
    assert calls[1][1]["range"] == f"'T'!{requested}"
    assert result["next_range"] == next_range


async def test_inspect_caps_lists(monkeypatch):
    row = [{"userEnteredValue": {"formulaValue": "=1"}}] * 26
    _fake_grid(monkeypatch, _grid_sheet([row] * 39))  # 1,014 formula cells
    result = await sheets.inspect("s1")
    assert len(result["formulas"]) == 1_000
    assert result["list_truncated"]["formulas"] is True
    assert result["list_truncated"]["notes"] is False


async def test_inspect_grid_request(json_calls):
    await sheets.sheets_request("grid", {"id": "s1", "range": "'T'!A1:B2"}, "t")
    [(url, params, kwargs)] = json_calls
    assert url == "https://sheets.googleapis.com/v4/spreadsheets/s1"
    assert params["ranges"] == "'T'!A1:B2"
    assert "rowData(values(userEnteredValue,note,dataValidation" in params["fields"]
    assert kwargs["max_response_bytes"] == 10 * 1024 * 1024
    assert isinstance(kwargs["oversize_error"], GoogleTransportError)


# --- Review fixes ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("grid", "expected"),
    [
        ({"startRowIndex": 1}, None),
        ({"startColumnIndex": 1, "startRowIndex": 0, "endRowIndex": 10}, None),
        ({"startRowIndex": 1, "startColumnIndex": 1, "endColumnIndex": 3}, "B2:C"),
        ({"startColumnIndex": 2}, None),
    ],
)
def test_grid_range_a1_open_ended(grid, expected):
    assert sheets.grid_range_a1(grid) == expected


async def test_tab_titles_seam_caps_at_200(monkeypatch):
    _fake(monkeypatch, outline=_outline(*[_sheet(f"T{i}", i, i) for i in range(205)]))
    titles = await sheets.tab_titles("s1", "t")
    assert len(titles) == 200 and titles[0] == "T0"


CHART_FIRST = _outline(
    {"properties": {"sheetId": 5, "title": "Chart1", "index": 0, "sheetType": "OBJECT"}},
    _sheet("Data", 0, 1, rows=10, columns=2),
)


async def test_default_tab_skips_chart_sheets(monkeypatch):
    calls = _fake(monkeypatch, outline=CHART_FIRST)
    result = await sheets.read("s1")
    assert result["tab"] == "Data"
    assert calls[1][1]["range"] == "'Data'!A1:B10"


async def test_chart_sheet_has_no_cells(monkeypatch, temp_root):
    calls = _fake(monkeypatch, outline=CHART_FIRST)
    read = await sheets.read("s1", tab="Chart1")
    assert read["rows"] == [] and read["range"] is None and read["truncated"] is False
    download = await sheets.download("s1", tab="Chart1")
    assert Path(download["path"]).read_bytes() == b""
    assert download["row_count"] == 0 and download["range"] is None
    inspect = await sheets.inspect("s1", tab=5)
    assert inspect["range"] is None and inspect["formulas"] == []
    assert [op for op, _ in calls] == ["outline", "outline", "outline"]


async def test_tab_title_match_is_exact(monkeypatch):
    _fake(monkeypatch, outline=_outline(_sheet("Data ", 0, 0), _sheet("Data", 1, 1)))
    assert (await sheets.read("s1", tab="Data"))["sheet_id"] == 1
    assert (await sheets.read("s1", tab="Data "))["sheet_id"] == 0


async def test_inspect_filter_view_without_title(monkeypatch):
    grid = _grid_sheet(filterViews=[{"range": _gr(0, 2, 0, 2)}])
    _fake_grid(monkeypatch, grid)
    result = await sheets.inspect("s1")
    assert result["filter_views"] == [{"title": None, "range": "A1:B2", "criteria": [], "sort": []}]
    assert result["basic_filter"] is None


async def test_read_retries_smaller_when_response_too_large(monkeypatch):
    calls = []
    wide = _outline(_sheet("T", 0, 0, rows=30_000, columns=8))

    async def fake_request(operation, payload, token):
        calls.append((operation, payload))
        if operation == "outline":
            return wide
        if len(calls) == 2:
            raise sheets._ReadTooLargeError("too large")
        return {"values": [["long text"] * 8] * 6_250}

    monkeypatch.setattr(sheets, "sheets_request", fake_request)
    result = await sheets.read("s1")
    assert [payload["range"] for op, payload in calls[1:]] == ["'T'!A1:H25000", "'T'!A1:H6250"]
    assert result["row_count"] == 6_250
    assert result["range"] == "A1:H6250"
    assert result["next_range"] == "A6251:H30000"


async def test_read_too_large_single_row_window_raises(monkeypatch):
    async def fake_request(operation, payload, token):
        if operation == "outline":
            return _outline(_sheet("T", 0, 0, rows=1, columns=8))
        raise sheets._ReadTooLargeError("too large")

    monkeypatch.setattr(sheets, "sheets_request", fake_request)
    with pytest.raises(GoogleTransportError):
        await sheets.read("s1")
