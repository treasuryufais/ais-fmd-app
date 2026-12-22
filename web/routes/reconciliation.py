"""
Reconciliation (`ais_fmd/views/Reconciliation.py`): does the ledger agree with
what the bank says the balance was?

  GET  /reconciliation    the page; HTMX asks for it again and swaps the table
  POST /reconciliation    record a statement period, then check the ledger against it

Everyone but a VP reads it. Recording a period is the Treasurer's (and Admin's):
the President, who reads everything, is refused in the route like anyone else who
cannot write. The table's account, status and order live in the address
(`?account=Venmo&status=out&sort=-discrepancy`).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

import data
import identity as who
import render
import tables
from ais_fmd.auth import Identity
from ais_fmd.config.categories import ACCOUNTS
from ais_fmd.data import repositories as repo
from ais_fmd.domain import reconcile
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


BLANK = {"account": ACCOUNTS[0], "period_start": "", "period_end": "", "opening_balance": "", "closing_balance": ""}
LARGEST = Decimal("100000000")   # a balance past this is a typing slip, not a club's bank account


def _amount(text: str) -> Decimal | None:
    """A balance as typed off a statement ("$1,234.56", "-40", "300"), or None if it is not one."""
    cleaned = text.strip().replace("$", "").replace(",", "").replace(" ", "")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not value.is_finite() or abs(value) >= LARGEST or value != value.quantize(Decimal("0.01")):
        return None
    return value


def _day_typed(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        return None


def _checked(form: dict) -> tuple[dict, dict]:
    """What was typed, as values the backend takes, and what is wrong with it by field."""
    errors, values = {}, {}
    if form["account"] in ACCOUNTS:
        values["account"] = form["account"]
    else:
        errors["account"] = "Choose one of the accounts listed."
    for name, label in (("period_start", "start"), ("period_end", "end")):
        values[name] = _day_typed(form[name])
        if values[name] is None:
            errors[name] = f"Give the period's {label} as a date."
    if not errors.keys() & {"period_start", "period_end"} and values["period_end"] <= values["period_start"]:
        errors["period_end"] = "Period end must be after the period start."
    for name, label in (("opening_balance", "opening"), ("closing_balance", "closing")):
        values[name] = _amount(form[name])
        if values[name] is None:
            errors[name] = f"Give the {label} balance in dollars and cents, like 1,234.56."
    return values, errors


def _page(request: Request, identity: Identity, form: dict | None = None, errors: dict | None = None, code: int = 200):
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    context = {
        "read_only": identity.read_only, "can_record": identity.can_write,
        "record_accounts": ACCOUNTS, "form": form or BLANK, "errors": errors or {},
    }
    if repo.load_statement_balances().empty:
        return render.page(request, "reconciliation.html", {**context, "empty": True}, status=code)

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
    }, status=code)
    if request.headers.get("HX-Request") == "true":
        # The form sends its unset choices too; the address shown leaves them out.
        page.headers["HX-Push-Url"] = link()
    return page


@router.get("/reconciliation")
def reconciliation(request: Request, identity: Identity = Depends(_gate)):
    return _page(request, identity)


@router.post("/reconciliation")
def record(
    request: Request,
    account: str = Form(""),
    period_start: str = Form(""),
    period_end: str = Form(""),
    opening_balance: str = Form(""),
    closing_balance: str = Form(""),
    _reader: Identity = Depends(_gate),          # first: is this page theirs at all (a VP's is not)
    identity: Identity = Depends(who.writer),    # then: may they change anything (the President may not)
):
    """
    Record a statement period, or correct one: the same account and dates again
    replace the balances recorded for them. Nothing is written unless every field
    reads cleanly, and what was typed comes back with what is wrong.
    """
    form = {"account": account, "period_start": period_start.strip(), "period_end": period_end.strip(),
            "opening_balance": opening_balance.strip(), "closing_balance": closing_balance.strip()}
    values, errors = _checked(form)
    if errors:
        return _page(request, identity, form, errors, code=422)

    data.backend()
    result = repo.record_statement_balance(
        {
            "account": values["account"],
            "period_start": values["period_start"].isoformat(),
            "period_end": values["period_end"].isoformat(),
            "opening_balance": float(values["opening_balance"]),
            "closing_balance": float(values["closing_balance"]),
            "source_file": None,
        },
        identity.email,
    )
    if result.error:
        return _page(request, identity, form, {"save": result.error}, code=502)

    check = reconcile.reconcile_period(
        repo.load_transactions(),
        account=values["account"],
        period_start=values["period_start"],
        period_end=values["period_end"],
        opening_balance=values["opening_balance"],
        closing_balance=values["closing_balance"],
    )
    render.flash(request, "good" if check.balanced else "warn", check.explain())
    # Back to the top of the page, where the result is said; the form's own address ends in #record.
    return RedirectResponse("/reconciliation#main", status_code=303)
