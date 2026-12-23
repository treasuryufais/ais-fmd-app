"""
Alerts & Data Quality > Data Quality (`ais_fmd/views/DataQuality.py`).

  GET /alerts/data-quality         everything the integrity checks found, worst first
  GET /alerts/data-quality/rows    one finding's affected rows, sorted on the server

Treasurer and above (the President reads it; nothing here writes). The rows of a
finding are fetched when it is opened, so a ledger with many findings stays a light
page, and each table's order is in its own address (`?issue=…&sort=-c2`).
"""

from __future__ import annotations

from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Request

import data
import identity as who
import render
import tables
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import quality

router = APIRouter()
_gate = who.tab("alerts", "/alerts/data-quality")

PILLS = {"critical": "over", "high": "over", "medium": "approaching", "low": "muted", "info": "muted"}
LEVELS = ("critical", "high", "medium", "low")
SHOWN = 200          # rows of a finding listed at most, as in the Streamlit page


def _issues() -> list:
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    return repo.run_quality_checks()


def _rows_href(code: str, **more) -> str:
    return "/alerts/data-quality/rows?" + urlencode({"issue": code, **more})


def _kind(name: str, series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "text"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "date"
    if pd.api.types.is_float_dtype(series):
        return "money" if any(word in name.lower() for word in ("amount", "total", "balance")) else "count"
    if pd.api.types.is_integer_dtype(series):
        return "count"
    return "text"


def _cell(value, kind: str):
    """A value as the table sorts it: a blank is None, a date a Timestamp, a number a number."""
    if value is None or (not isinstance(value, (list, tuple, dict)) and pd.isna(value)):
        return None
    if kind == "date":
        return pd.Timestamp(value)
    if kind in tables.NUMERIC:
        return float(value)
    return str(value)


def _shown(value, kind: str, name: str) -> str:
    if value is None:
        return ""
    if kind == "date":
        return f"{value:%Y-%m-%d}" if value == value.normalize() else f"{value:%Y-%m-%d %H:%M}"
    if kind == "money":
        return f"{'-' if value < 0 else ''}${abs(value):,.2f}"
    if kind == "count":
        # An id or a year is a label, not a quantity: no thousands separator.
        whole = float(value).is_integer()
        return (f"{int(value)}" if "id" in name.lower() or "year" in name.lower() else f"{int(value):,}") if whole else f"{value:,.2f}"
    return value


def _table(issue, asked: str | None) -> dict:
    """One finding's rows as a sortable table. Columns are addressed by position: their names are free text."""
    frame = issue.rows.head(SHOWN)
    names = [str(name) for name in frame.columns]
    columns = [tables.Column(f"c{i}", name, _kind(name, frame.iloc[:, i])) for i, name in enumerate(names)]
    rows = [
        {column.key: _cell(value, column.kind) for column, value in zip(columns, record)}
        for record in frame.itertuples(index=False, name=None)
    ]
    rows, spec = tables.order(rows, columns, asked)
    return {
        "code": issue.code,
        "headers": tables.headers(columns, spec, lambda order: _rows_href(issue.code, sort=order)),
        "rows": [[{"text": _shown(row[c.key], c.kind, c.label), "numeric": c.numeric, "label": c.label} for c in columns] for row in rows],
    }


@router.get("/alerts/data-quality")
def data_quality(request: Request, identity: Identity = Depends(_gate)):
    issues = _issues()
    disputed = quality.disputed_mapping_report(repo.load_bundle().transactions)
    return render.page(request, "quality.html", {
        "counts": [(level.title(), sum(1 for issue in issues if issue.severity == level)) for level in LEVELS],
        "issues": [
            {
                "code": issue.code, "severity": issue.severity, "pill": PILLS.get(issue.severity, "muted"),
                "title": issue.title, "detail": issue.detail, "count": issue.count,
                "shown": 0 if issue.rows is None or issue.rows.empty else min(len(issue.rows), SHOWN),
                "rows_href": _rows_href(issue.code),
            }
            for issue in issues
        ],
        "disputed": [
            {"purpose": row["Purpose"], "mapped": row["Currently mapped to"], "transactions": int(row["Transactions"]), "total": float(row["Total amount"])}
            for _, row in disputed.iterrows()
        ],
        "disputed_total": {"transactions": int(disputed["Transactions"].sum()), "total": float(disputed["Total amount"].sum())} if not disputed.empty else None,
    })


@router.get("/alerts/data-quality/rows")
def rows(request: Request, identity: Identity = Depends(_gate)):
    """
    A finding's rows. HTMX asks for it when the finding is opened and when a
    heading is clicked, and gets just the table; opened directly it is a page.
    """
    code = request.query_params.get("issue", "")
    issue = next((found for found in _issues() if found.code == code), None)
    if issue is None or issue.rows is None or issue.rows.empty:
        raise who.Refused("No such finding.", "It may have been fixed since the page was drawn. Open Data Quality again.", status=404)
    partial = request.headers.get("HX-Request") == "true"
    context = {
        "t": _table(issue, request.query_params.get("sort")), "issue": {"title": issue.title, "detail": issue.detail},
        # Inside Data Quality the address stays that page's; on its own page a new order is a new address.
        "own_page": not partial or request.url.path in request.headers.get("HX-Current-URL", ""),
    }
    return render.page(request, "_quality_rows.html" if partial else "quality_rows.html", context)
