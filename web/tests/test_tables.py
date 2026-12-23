"""Server-side table sorting: the order comes from the address and nothing in it can break the page."""

from __future__ import annotations

from datetime import date

import tables

COLUMNS = [
    tables.Column("name", "Name"),
    tables.Column("paid", "Paid", "money"),
    tables.Column("first", "First payment", "date"),
    tables.Column("note", "Note", sortable=False),
]
ROWS = [
    {"name": "maya", "paid": 50.0, "first": date(2026, 8, 14), "note": "c"},
    {"name": "Ava", "paid": 130.0, "first": None, "note": "b"},
    {"name": "Zed", "paid": 50.0, "first": date(2026, 8, 12), "note": "a"},
]


def _names(rows):
    return [row["name"] for row in rows]


def test_no_order_asked_keeps_the_order_given():
    rows, spec = tables.order(ROWS, COLUMNS, None)
    assert _names(rows) == ["maya", "Ava", "Zed"] and spec == ""


def test_names_sort_without_regard_to_case():
    assert _names(tables.order(ROWS, COLUMNS, "name")[0]) == ["Ava", "maya", "Zed"]
    assert _names(tables.order(ROWS, COLUMNS, "-name")[0]) == ["Zed", "maya", "Ava"]


def test_ties_keep_the_order_they_came_in():
    assert _names(tables.order(ROWS, COLUMNS, "paid")[0]) == ["maya", "Zed", "Ava"]
    assert _names(tables.order(ROWS, COLUMNS, "-paid")[0]) == ["Ava", "maya", "Zed"]


def test_a_blank_goes_last_whichever_way():
    assert _names(tables.order(ROWS, COLUMNS, "first")[0]) == ["Zed", "maya", "Ava"]
    assert _names(tables.order(ROWS, COLUMNS, "-first")[0]) == ["maya", "Zed", "Ava"]


def test_an_order_that_is_not_a_sortable_column_falls_back():
    for asked in ("note", "-note", "nothing", "--paid", "paid; drop table", ""):
        rows, spec = tables.order(ROWS, COLUMNS, asked, default="-paid")
        assert spec == "-paid" and _names(rows) == ["Ava", "maya", "Zed"]


def test_the_rows_given_are_not_reordered_in_place():
    before = _names(ROWS)
    tables.order(ROWS, COLUMNS, "name")
    assert _names(ROWS) == before


def test_headings_link_to_the_next_order():
    link = lambda order: f"/x?o={order}"  # noqa: E731
    name, paid, first, note = tables.headers(COLUMNS, "", link)
    # Not in use: names start A to Z, numbers and dates largest and newest first.
    assert (name["href"], paid["href"], first["href"]) == ("/x?o=name", "/x?o=-paid", "/x?o=-first")
    assert name["aria"] is None and note["href"] is None and paid["numeric"] and not first["numeric"]

    paid_down = tables.headers(COLUMNS, "-paid", link)[1]
    assert paid_down["aria"] == "descending" and paid_down["href"] == "/x?o=paid"
    paid_up = tables.headers(COLUMNS, "paid", link)[1]
    assert paid_up["aria"] == "ascending" and paid_up["href"] == "/x?o=-paid"
    assert "smallest first" in paid_down["hint"] and "largest first" in paid_up["hint"]
