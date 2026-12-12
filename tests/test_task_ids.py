"""``parse_task_id``: the one task id parser for the APIs, the web pages and the plugin."""

import pytest
from archie_shared.tasks import TASK_ID_MAX_DIGITS, parse_task_id


@pytest.mark.parametrize(
    ("value", "expected"),
    [(42, 42), ("42", 42), ("T-42", 42), ("t-42", 42), (" T-7 ", 7), ("9" * 18, 10**18 - 1)],
)
def test_accepts_an_int_a_number_or_a_t_id(value, expected):
    assert parse_task_id(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "T-\u00b2",
        "\u00b2",
        "\u0664\u0662",
        "1" * 20,
        "9" * 19,
        10**18,
        2**63,
        0,
        -1,
        "0",
        "-1",
        True,
        False,
        4.0,
        None,
        "",
        "T-",
        "4x",
        "+4",
        "T-T-4",
    ],
)
def test_rejects_anything_else_with_a_value_error(value):
    with pytest.raises(ValueError, match="not a task id"):
        parse_task_id(value)


def test_the_longest_id_fits_sqlite():
    assert 10**TASK_ID_MAX_DIGITS - 1 < 2**63
