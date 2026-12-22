"""
Tables sorted on the server, with the order held in the address.

A page lists its columns once. `order` sorts the rows by what the address asks
for (`?payers=-paid`: by `paid`, largest first) and `headers` builds the column
headings, each a link to the next order for that column. The links work without
JavaScript; with it, HTMX swaps just the table (`templates/_tablekit.html`).

Anything the address asks for that is not a sortable column falls back to the
page's own order, so a hand-typed address never fails.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable

NUMERIC = {"money", "count", "percent"}


@dataclass(frozen=True)
class Column:
    key: str               # the row's field, and the name used in the address
    label: str
    kind: str = "text"     # text | money | count | percent | date
    sortable: bool = True

    @property
    def numeric(self) -> bool:
        return self.kind in NUMERIC


def _blank(value: object) -> bool:
    return value is None or value == "" or (isinstance(value, float) and math.isnan(value))


def _rank(value: object, kind: str):
    if kind == "text":
        return str(value).casefold()
    return value


def chosen(columns: Iterable[Column], asked: str | None, default: str = "") -> str:
    """The order to use: `asked` if it names a sortable column, otherwise `default`."""
    keys = {column.key for column in columns if column.sortable}
    return asked if asked and asked.removeprefix("-") in keys else default


def order(rows: list[dict], columns: Iterable[Column], asked: str | None, default: str = "") -> tuple[list[dict], str]:
    """
    `rows` in the order the address asks for, and that order ("paid", "-paid", or ""
    for the order they came in). Rows with nothing in the column go last either way,
    and rows that tie keep the order they came in.
    """
    columns = list(columns)
    spec = chosen(columns, asked, default)
    if not spec:
        return list(rows), ""
    key, descending = spec.removeprefix("-"), spec.startswith("-")
    kind = next(column.kind for column in columns if column.key == key)
    present = [row for row in rows if not _blank(row.get(key))]
    absent = [row for row in rows if _blank(row.get(key))]
    present.sort(key=lambda row: _rank(row[key], kind), reverse=descending)
    return present + absent, spec


def headers(columns: Iterable[Column], spec: str, link: Callable[[str], str]) -> list[dict]:
    """
    One heading per column. `link(order)` gives the address for an order; the
    heading of the column in use points at the opposite direction, and any other
    starts where a reader expects: names A to Z, numbers and dates largest first.
    """
    current, descending = spec.removeprefix("-"), spec.startswith("-")
    out = []
    for column in columns:
        heading = {"key": column.key, "label": column.label, "kind": column.kind, "numeric": column.numeric,
                   "href": None, "aria": None, "hint": ""}
        if column.sortable:
            first = column.key if column.kind == "text" else f"-{column.key}"
            if column.key == current:
                following = column.key if descending else f"-{column.key}"
                heading["aria"] = "descending" if descending else "ascending"
            else:
                following = first
            heading["href"] = link(following)
            way = "largest first" if column.numeric else "newest first" if column.kind == "date" else "Z to A"
            other = "smallest first" if column.numeric else "oldest first" if column.kind == "date" else "A to Z"
            heading["hint"] = f"Sort by {column.label.lower()}, {way if following.startswith('-') else other}"
        out.append(heading)
    return out
