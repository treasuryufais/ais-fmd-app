"""
Reconciliation (`ais_fmd/views/Reconciliation.py`): does the ledger agree with
what the bank says the balance was?

  GET /reconciliation    the page; HTMX asks for it again and swaps the table

Everyone but a VP. Read-only for now: recording a statement period writes, so it
is phase 2. The table's account, status and order live in the address
(`?account=Venmo&status=out&sort=-discrepancy`).
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request

import data
import identity as who
import render
import tables
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain.money import format_currency

router = APIRouter()
_gate = who.page("reconciliation")

COLUMNS = [
    tables.Column("account", "Account"),
    tables.Column("start", "Period", "date"),
    tables.Column("opening", "Opening", "money"),
    tables.Column("transactions", "Transactions", "count"),
    tables.Column("expected", "Expected Closing", "money"),
    tables.Column("closing", "Statement Closing", "money"),
    tables.Column("discrepancy", "Discrepancy", "money"),
    tables.Column("status", "Status"),
]
STATUSES = {"": "All periods", "out": "Out of balance", "ok": "Reconciled"}
GAPS_SHOWN = 4


def _problem(result) -> dict:
    """One period that does not reconcile, as its card shows it."""
    gaps = "; ".join(f"{start:%b %d} → {end:%b %d}" for start, end in result.date_gaps[:GAPS_SHOWN])
    return {
        "account": result.account,
        "period": f"{result.period_start:%b %d, %Y} – {result.period_end:%b %d, %Y}",
        "explain": result.explain(),
        "figures": [
            ("Opening", format_currency(result.opening_balance)),
            ("Transactions", f"{result.transaction_count:,}"),
            ("Expected closing", format_currency(result.expected_closing)),
            ("Statement says", format_currency(result.closing_balance)),
        ],
        "gaps": gaps,
    }


def _row(result) -> dict:
    return {
        "account": result.account,
        "start": result.period_start,
        "period": f"{result.period_start:%Y-%m-%d} → {result.period_end:%Y-%m-%d}",
        "opening": float(result.opening_balance),
        "transactions": result.transaction_count,
        "expected": float(result.expected_closing),
        "closing": float(result.closing_balance),
        "discrepancy": float(result.discrepancy),
        "status": result.status,
        "balanced": result.balanced,
    }


@router.get("/reconciliation")
def reconciliation(request: Request, identity: Identity = Depends(_gate)):
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    context = {"read_only": identity.read_only, "can_record": identity.can_write}
    if repo.load_statement_balances().empty:
        return render.page(request, "reconciliation.html", {**context, "empty": True})

    results = repo.reconcile_all()
    unbalanced = [result for result in results if not result.balanced]

    asked = request.query_params
    accounts = sorted({result.account for result in results})
    account = asked.get("account", "") if asked.get("account") in accounts else ""
    status = asked.get("status", "") if asked.get("status") in STATUSES else ""
    rows = [
        row for row in map(_row, results)
        if (not account or row["account"] == account)
        and (not status or row["balanced"] == (status == "ok"))
    ]
    rows, sort = tables.order(rows, COLUMNS, asked.get("sort"))

    def link(**changes) -> str:
        """This page with some choices changed. A choice left at its default stays out of the address."""
        chosen = {"account": account, "status": status, "sort": sort, **changes}
        query = urlencode({key: value for key, value in chosen.items() if value})
        return "/reconciliation" + (f"?{query}" if query else "")

    page = render.page(request, "reconciliation.html", {
        **context,
        "empty": False,
        "metrics": [
            ("Periods checked", f"{len(results):,}"),
            ("Reconciled", f"{len(results) - len(unbalanced):,}"),
            ("Out of balance", f"{len(unbalanced):,}"),
            ("Total unexplained", format_currency(sum(abs(result.discrepancy) for result in unbalanced))),
        ],
        "problems": [_problem(result) for result in unbalanced],
        "accounts": accounts, "account": account,
        "statuses": STATUSES, "status": status,
        "sort": sort,
        "headers": tables.headers(COLUMNS, sort, lambda order: link(sort=order)),
        "rows": rows,
        "of": len(results),
        "total": {"transactions": sum(row["transactions"] for row in rows), "discrepancy": sum(row["discrepancy"] for row in rows)},
    })
    if request.headers.get("HX-Request") == "true":
        # The form sends its unset choices too; the address shown leaves them out.
        page.headers["HX-Push-Url"] = link()
    return page
