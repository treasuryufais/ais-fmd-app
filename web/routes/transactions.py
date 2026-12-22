"""
Transactions > All transactions.

  GET /transactions          the page
  GET /transactions/table    the table alone, swapped in by HTMX when a filter changes

The filters, the order (`sort=-amount`) and the page are all in the address.

Everyone but a VP: it lists every committee's money. A VP's own list is
/committee/transactions. Saving is phase 2; the edit controls stage changes in the
browser and are shown only to someone who could save them.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request

import data
import identity as who
import render
import tables
from ais_fmd.auth import Identity

router = APIRouter()
_gate = who.tab("transactions", "/transactions")

COLUMNS = [
    tables.Column("date", "Date", "date"),
    tables.Column("amount", "Amount", "money"),
    tables.Column("details", "Details"),
    tables.Column("committee", "Committee"),
    tables.Column("purpose", "Purpose"),
    tables.Column("event", "Event", sortable=False),
    tables.Column("match", "Match", sortable=False),
]


def _params(request: Request) -> dict:
    p = request.query_params
    page = p.get("page", "1")
    return {
        "semester": p.get("semester"),
        "status": p.get("status", "all") if p.get("status") in data.STATUSES else "all",
        "kind": p.get("kind", "all") if p.get("kind") in data.KINDS else "all",
        "q": p.get("q", ""),
        "page": int(page) if page.isdigit() else 1,
        "sort": tables.chosen(COLUMNS, p.get("sort"), data.NEWEST_FIRST),
    }


def _context(request: Request, identity: Identity) -> dict:
    raw = request.query_params.get("raw") == "1"
    r = data.query(**_params(request))

    def link(**changes) -> str:
        """This view with one thing changed. What is the page's own choice stays out of the address."""
        now = {"semester": r["semester"], "status": r["status"], "kind": r["kind"], "q": r["q"].strip(),
               "raw": "1" if raw else "", "sort": r["sort"], "page": r["page"], **changes}
        quiet = {"status": "all", "kind": "all", "q": "", "raw": "", "sort": data.NEWEST_FIRST, "page": 1}
        query = {name: value for name, value in now.items() if name not in quiet or value != quiet[name]}
        return "/transactions?" + urlencode(query)

    return {
        "r": r, "raw": raw, "can_edit": identity.can_write, "read_only": identity.read_only,
        # A new order starts again from the first page.
        "headers": tables.headers(COLUMNS, r["sort"], lambda order: link(sort=order, page=1)),
        "sort": "" if r["sort"] == data.NEWEST_FIRST else r["sort"],
        "address": link(),
    }


@router.get("/transactions")
def transactions(request: Request, identity: Identity = Depends(_gate)):
    return render.page(request, "transactions.html", _context(request, identity))


@router.get("/transactions/table")
def transactions_table(request: Request, identity: Identity = Depends(_gate)):
    context = _context(request, identity)
    response = render.page(request, "_table.html", context)
    # The view lives in the address bar, so it can be shared or refreshed.
    response.headers["HX-Push-Url"] = context["address"]
    return response
