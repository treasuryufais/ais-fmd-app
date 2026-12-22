"""
Settings > Audit Log (`ais_fmd/views/AuditLog.py`): who changed what, and when.

  GET /settings/audit    the page; HTMX asks for it again and swaps the table

Treasurer and above. Read-only by nature: the data layer writes the log, nothing
edits it. The filters, order and page live in the address
(`?action=budget&txn=412&sort=actor&page=2`). The actor filter is carried as a
short digest of the address, so nobody's email reaches an address bar or a log.
"""

from __future__ import annotations

import hashlib
from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Request

import data
import identity as who
import render
import tables
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo

router = APIRouter()
_gate = who.tab("settings", "/settings/audit")

LOADED = 2000        # the newest entries read, as in the Streamlit page
PAGE_SIZE = 100
COLUMNS = [
    tables.Column("when", "When", "date"),
    tables.Column("actor", "Actor"),
    tables.Column("action", "Action"),
    tables.Column("txn", "Txn", "count"),
    tables.Column("field", "Field"),
    tables.Column("old", "From"),
    tables.Column("new", "To"),
]


def _token(actor: str) -> str:
    """What stands for an actor in the address."""
    return hashlib.blake2s(actor.encode(), digest_size=5).hexdigest()


def _text(value) -> str:
    return "" if value is None or pd.isna(value) else str(value)


def _when(value) -> tuple[pd.Timestamp | None, str]:
    """The moment for sorting, and as shown: to the second, in the zone it was stored in."""
    raw = _text(value)
    moment = pd.to_datetime(raw, errors="coerce", utc=True) if raw else pd.NaT
    if pd.isna(moment):
        return None, raw
    return moment, f"{moment:%Y-%m-%d %H:%M:%S}"


def _rows(audit: pd.DataFrame) -> list[dict]:
    rows = []
    for record in audit.to_dict("records"):
        moment, shown = _when(record.get("changed_at"))
        txn = record.get("transaction_id")
        rows.append({
            "when": moment, "when_shown": shown,
            "actor": _text(record.get("actor")),
            "action": _text(record.get("action")),
            "txn": None if txn is None or pd.isna(txn) else int(txn),
            "field": _text(record.get("field")),
            "old": _text(record.get("old_value")),
            "new": _text(record.get("new_value")),
        })
    return rows


@router.get("/settings/audit")
def audit_log(request: Request, identity: Identity = Depends(_gate)):
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    audit = repo.load_audit(LOADED)
    if audit.empty:
        return render.page(request, "audit.html", {"empty": True})

    everything = _rows(audit)
    actions = sorted({row["action"] for row in everything if row["action"]})
    actors = {_token(actor): actor for actor in sorted({row["actor"] for row in everything if row["actor"]})}

    asked = request.query_params
    action = asked.get("action", "") if asked.get("action") in actions else ""
    actor = asked.get("actor", "") if asked.get("actor") in actors else ""
    txn = "".join(ch for ch in asked.get("txn", "").strip() if ch.isdigit())[:12]
    rows = [
        row for row in everything
        if (not action or row["action"] == action)
        and (not actor or row["actor"] == actors[actor])
        and (not txn or (row["txn"] is not None and txn in str(row["txn"])))
    ]
    rows, sort = tables.order(rows, COLUMNS, asked.get("sort"))

    pages = max(1, (len(rows) - 1) // PAGE_SIZE + 1)
    raw_page = asked.get("page", "1")
    page = min(max(1, int(raw_page) if raw_page.isdigit() else 1), pages)

    def link(**changes) -> str:
        """This page with some choices changed. A choice left at its default stays out of the address."""
        chosen = {"action": action, "actor": actor, "txn": txn, "sort": sort, "page": page, **changes}
        if chosen["page"] == 1:
            chosen["page"] = ""
        query = urlencode({key: value for key, value in chosen.items() if value})
        return "/settings/audit" + (f"?{query}" if query else "")

    response = render.page(request, "audit.html", {
        "empty": False,
        "metrics": [
            ("Entries", f"{len(everything):,}"),
            ("Actors", f"{len(actors):,}"),
            ("Edits", f"{sum(1 for row in everything if row['action'] == 'update'):,}"),
            ("Imports", f"{sum(1 for row in everything if row['action'] == 'insert'):,}"),
        ],
        "actions": actions, "action": action,
        "actors": actors, "actor": actor,
        "txn": txn, "sort": sort,
        "matching": len(rows), "of": len(everything), "at_limit": len(everything) >= LOADED,
        # A new order or filter starts again from the first page.
        "headers": tables.headers(COLUMNS, sort, lambda order: link(sort=order, page=1)),
        "rows": rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE],
        "page": page, "pages": pages, "size": PAGE_SIZE,
        "previous": link(page=page - 1) if page > 1 else None,
        "following": link(page=page + 1) if page < pages else None,
    })
    if request.headers.get("HX-Request") == "true":
        # The form sends its unset choices too; the address shown leaves them out.
        response.headers["HX-Push-Url"] = link()
    return response
