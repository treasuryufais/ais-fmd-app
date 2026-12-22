"""
Transactions > All transactions.

  GET /transactions          the page
  GET /transactions/table    the table alone, swapped in by HTMX when a filter changes

Everyone but a VP: it lists every committee's money. A VP's own list is
/committee/transactions. Saving is phase 2; the edit controls stage changes in the
browser and are shown only to someone who could save them.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

import data
import identity as who
import render
from ais_fmd.auth import Identity

router = APIRouter()
_gate = who.tab("transactions", "/transactions")


def _params(request: Request) -> dict:
    p = request.query_params
    page = p.get("page", "1")
    return {
        "semester": p.get("semester"),
        "status": p.get("status", "all") if p.get("status") in data.STATUSES else "all",
        "kind": p.get("kind", "all") if p.get("kind") in data.KINDS else "all",
        "q": p.get("q", ""),
        "page": int(page) if page.isdigit() else 1,
    }


def _context(request: Request, identity: Identity) -> dict:
    return {
        "r": data.query(**_params(request)),
        "raw": request.query_params.get("raw") == "1",
        "can_edit": identity.can_write,
    }


@router.get("/transactions")
def transactions(request: Request, identity: Identity = Depends(_gate)):
    return render.page(request, "transactions.html", _context(request, identity))


@router.get("/transactions/table")
def transactions_table(request: Request, identity: Identity = Depends(_gate)):
    response = render.page(request, "_table.html", _context(request, identity))
    # Filters live in the address bar, so a filtered view can be shared or refreshed.
    query = request.url.query
    response.headers["HX-Push-Url"] = "/transactions?" + query if query else "/transactions"
    return response
