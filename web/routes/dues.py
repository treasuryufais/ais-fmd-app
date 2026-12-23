"""
Dues > Dues (`ais_fmd/views/Dues.py`): who has paid, what to check, and past terms.

  GET /dues    the page; HTMX asks for it again and swaps the part that changed

Everyone but a VP. Read-only: the Roster view beside it, which uploads and saves,
is phase 2. The semester and each table's order live in the address
(`?semester=Fall+2026&payers=-paid`). The name search does not: it filters the
rows already on the page, so a member's name never reaches an address or a log.
"""

from __future__ import annotations

from urllib.parse import urlencode

import pandas as pd
import plotly.graph_objects as go
from fastapi import APIRouter, Depends, Request

import charts as draw
import data
import identity as who
import memo
import nav
import render
import tables
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import dues as dues_domain
from ais_fmd.domain import dues_checks
from ais_fmd.domain import roster as roster_domain
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import default_semester, ordered_semesters, term_id_for_semester

router = APIRouter()
_gate = who.tab("dues", "/dues")
ROSTER = "/dues/roster"

PAYERS = [
    tables.Column("payer", "Payer"),
    tables.Column("paid", "Paid", "money"),
    tables.Column("payments", "Payments", "count"),
    tables.Column("first", "First payment", "date"),
]
CHECKS = [
    tables.Column("date", "Date", "date"),
    tables.Column("payer", "Payer"),
    tables.Column("amount", "Amount", "money"),
    tables.Column("check", "Check"),
    tables.Column("detail", "Detail", sortable=False),
]


def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _day(value, year: bool = False) -> str:
    """ "Aug 5" or "Aug 5, 2026": the day without a leading zero, as the Streamlit tables show it."""
    if value is None or pd.isna(value):
        return ""
    stamp = pd.Timestamp(value)
    return f"{stamp:%b} {stamp.day}" + (f", {stamp.year}" if year else "")


def _semester_figure(frame: pd.DataFrame, current: str, t) -> go.Figure:
    """Lifted from `views/Dues.py`: terms in time order, the selected one in the accent colour."""
    rows = frame.iloc[::-1]  # first term at the top
    figure = go.Figure(
        go.Bar(
            y=rows["Semester"], x=rows["Collected"], orientation="h",
            marker=dict(color=[t.ACCENT if s == current else t.LINE_EDGE for s in rows["Semester"]]),
            text=[f"${value:,.0f}" for value in rows["Collected"]],
            textposition="outside", cliponaxis=False, textfont=dict(color=t.INK_SOFT, size=12),
            hovertemplate="<b>%{y}</b><br>$%{x:,.2f}<extra></extra>",
        )
    )
    top = float(rows["Collected"].max() or 0)
    figure.update_layout(
        height=max(200, 70 + 38 * len(rows)), margin=dict(l=0, r=48, t=8, b=8), showlegend=False, bargap=0.35,
        xaxis=dict(title=None, tickprefix="$", separatethousands=True, range=[0, top * 1.15 or 1]),
        yaxis=dict(title=None),
    )
    return figure


def _headline(bundle, semester: str, summary) -> dict:
    """Collected, and who has paid against the roster stored for the term."""
    term_id = term_id_for_semester(bundle.terms, semester)
    stored = repo.load_members(term_id) if term_id else None
    counts = None
    if stored is not None and not stored.empty:
        result = roster_domain.reconcile(
            roster_domain.semester_dues_rows(bundle.transactions, bundle.terms, semester),
            roster_domain.members_from_rows(stored),
        )
        counts = result.summary()
    span = ""
    if summary.first_payment is not None:
        span = f"{summary.first_payment:%b %d} – {summary.last_payment:%b %d, %Y}"
    unmatched = ""
    if counts and counts["unmatched_payments"]:
        unmatched = (
            f"{_plural(counts['unmatched_payments'], 'payment')} "
            f"({format_currency(counts['unmatched_amount'])}) not on the roster"
        )
    return {
        "collected": format_currency(summary.total_collected), "span": span,
        "has_roster": counts is not None,
        "paid": f"{counts['paid']:,} of {counts['expected']:,}" if counts else f"{summary.unique_payers:,}",
        "unpaid": f"{counts['unpaid']:,} not paid yet" if counts else "No roster to compare against",
        "unmatched": unmatched,
        "rate": f"{counts['rate']:.0f}%" if counts else "—",
        "rate_value": min(counts["rate"], 100.0) if counts else None,
    }


def _checks(bundle, semester: str, asked: str | None, link) -> dict:
    """Each payment against the price for its date (`domain/dues_checks.py`)."""
    prices = dues_checks.prices_for(bundle.terms, semester)
    if prices is None or not prices.configured:
        return {"configured": False}
    flagged = dues_checks.check_payments(bundle.transactions, bundle.terms, semester)
    to_check = flagged[flagged["Check"] != dues_checks.OK]
    cutoff = f", late after {prices.late_cutoff:%b %d}" if prices.late_cutoff else ""
    rows = [
        {
            "date": pd.Timestamp(row["Date"]), "date_text": _day(row["Date"]), "payer": row["Payer"],
            "amount": float(row["Amount"]), "check": row["Check"], "detail": row["Detail"],
        }
        for row in to_check.to_dict("records")
    ]
    # The page's own order is the domain's: money owed first.
    rows, spec = tables.order(rows, CHECKS, asked)
    return {
        "configured": True, "count": len(rows), "rows": rows,
        "headers": tables.headers(CHECKS, spec, lambda order: link(checks=order)),
        "total": sum(row["amount"] for row in rows),
        "note": (
            f"${prices.early:,.2f} through {prices.increase_date:%b %d}, then ${prices.late:,.2f}{cutoff}. "
            f"{len(flagged) - len(to_check)} of {len(flagged)} payments match the price for their date."
        ),
    }


def _payers(bundle, semester: str, asked: str | None, link) -> dict:
    frame = dues_domain.payer_roster(bundle.transactions, bundle.terms, semester)
    rows = [
        {
            "payer": row["Payer"], "paid": float(row["Paid"]), "payments": int(row["Payments"]),
            "first": None if pd.isna(row["First payment"]) else pd.Timestamp(row["First payment"]),
            "first_text": _day(row["First payment"], year=True),
        }
        for row in frame.to_dict("records")
    ]
    rows, spec = tables.order(rows, PAYERS, asked)  # the domain's order: most paid first
    return {
        "rows": rows, "headers": tables.headers(PAYERS, spec, lambda order: link(payers=order)),
        "count": _plural(len(rows), "member"),
        "total_paid": sum(row["paid"] for row in rows), "total_payments": sum(row["payments"] for row in rows),
    }


@router.get("/dues")
def dues(request: Request, identity: Identity = Depends(_gate)):
    data.backend()  # sample mode: makes sure the sample database exists before the first read
    bundle = repo.load_bundle()
    semesters = ordered_semesters(bundle.terms)
    if not semesters:
        return render.page(request, "dues.html", {"empty": ("No terms defined", "Add an academic term first.")})

    asked = request.query_params
    semester = asked.get("semester")
    if semester not in semesters:
        semester = default_semester(bundle.transactions, bundle.terms)
    kept = {"semester": semester, "payers": tables.chosen(PAYERS, asked.get("payers")),
            "checks": tables.chosen(CHECKS, asked.get("checks"))}

    def link(**changes: str) -> str:
        """This page with one thing changed; an order that is the page's own is left out."""
        query = {name: value for name, value in {**kept, **changes}.items() if value}
        return "/dues?" + urlencode(query)

    context = {"semesters": semesters, "semester": semester}
    summary = memo.kept(("dues.summary", semester), lambda: dues_domain.summarize(bundle.transactions, bundle.terms, semester))
    if summary.payment_count == 0:
        return render.page(request, "dues.html", {**context, "no_dues": True})

    can_open_roster = any(tab.route == ROSTER for tab in nav.tabs_for(identity, nav.BY_KEY["dues"]))

    def body() -> dict:
        comparison = dues_domain.compare_semesters(bundle.transactions, bundle.terms, semesters)
        return dict(
            h=_headline(bundle, semester, summary),
            checks=_checks(bundle, semester, kept["checks"], link),
            rates=[{"amount": float(amount), "payments": int(count)} for amount, count in sorted(summary.rates.items())],
            rates_total=summary.payment_count,
            payers=_payers(bundle, semester, kept["payers"], link),
            terms=[
                {"semester": row["Semester"], "collected": float(row["Collected"]), "payments": int(row["Payments"]),
                 "payers": int(row["Unique payers"]), "average": float(row["Average"]), "current": row["Semester"] == semester}
                for row in comparison.to_dict("records")
            ],
            terms_chart=None if comparison.empty else draw.draw(lambda t: _semester_figure(comparison, semester, t)),
        )

    # The page is the same for everyone who may open it, but for the link to the Roster. What it works
    # out is kept by the three things that are in its address, until the data changes (`memo`).
    context.update(
        memo.kept(("dues.body", semester, kept["payers"], kept["checks"]), body),
        roster_href=f"{ROSTER}?{urlencode({'semester': semester})}" if can_open_roster else None,
        plotly_src=draw.PLOTLY_SRC,
    )
    return render.page(request, "dues.html", context)
