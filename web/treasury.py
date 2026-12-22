"""
Treasury (`ais_fmd/views/Treasury.py`): what the Budgets, Terms and Export views show,
and reading the Budgets form.
"""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation

import pandas as pd

from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain.budgets import budget_vs_actual

VIEWS = (("", "Budgets"), ("terms", "Terms"), ("export", "Export"))
MOST = Decimal("1000000")            # a single committee's allocation for a term; far above any real one
EXPORTS = ("transactions", "budgets", "terms", "committees", "merchants", "audit_log")
AUDIT_ROWS = 10_000


def _money(value: object) -> float:
    number = pd.to_numeric(value, errors="coerce")
    return 0.0 if pd.isna(number) else float(number)


def term_ids(terms: pd.DataFrame) -> list[str]:
    """Newest first, as the Streamlit page lists them."""
    return terms.sort_values("start_date", ascending=False)["TermID"].tolist()


def budgets(terms: pd.DataFrame, term: str, typed: dict[int, str] | None = None) -> dict:
    """The Budgets view for one term: three figures, and a row per budgeted committee."""
    ids = term_ids(terms)
    semester = dict(zip(terms["TermID"], terms["Semester"]))
    stored = repo.load_budgets()
    current, previous = {}, {}
    if not stored.empty:
        scoped = stored[stored["termid"] == term]
        current = dict(zip(scoped["committeeid"], scoped["budget_amount"]))
        position = ids.index(term)
        if position + 1 < len(ids):
            before = stored[stored["termid"] == ids[position + 1]]
            previous = dict(zip(before["committeeid"], before["budget_amount"]))

    # Context only, as in Streamlit: a failure here never blocks budgeting.
    try:
        actuals = budget_vs_actual(repo.load_transactions(), stored, terms, semester.get(term, ""))
        spent = dict(zip(actuals["Committee_Name"], actuals["Spent"]))
    except Exception:  # noqa: BLE001
        spent = {}

    saved_total = sum(_money(v) for k, v in current.items() if k in BUDGETED_COMMITTEE_IDS)
    previous_total = sum(_money(v) for k, v in previous.items() if k in BUDGETED_COMMITTEE_IDS)
    spent_total = sum(_money(spent.get(committee_name(c))) for c in BUDGETED_COMMITTEE_IDS)
    change = saved_total - previous_total

    rows = []
    for cid in BUDGETED_COMMITTEE_IDS:
        last = previous.get(cid)
        note = f"Spent ${_money(spent.get(committee_name(cid))):,.0f}"
        if last is not None:
            note += f" · last term ${_money(last):,.0f}"
        rows.append({
            "id": cid, "name": committee_name(cid), "note": note,
            "value": typed[cid] if typed and cid in typed else f"{_money(current.get(cid)):.2f}",
        })
    return {
        "terms": [(tid, f"{tid} — {semester.get(tid, '')}") for tid in ids], "term": term,
        "semester": semester.get(term, ""),
        "figures": [
            {"label": "Total budgeted", "value": f"${saved_total:,.2f}",
             "delta": f"${abs(change):,.2f}" if previous and change else "", "up": change > 0, "good": change > 0},
            {"label": "Last term", "value": f"${previous_total if previous else 0.0:,.2f}"},
            {"label": "Spent so far", "value": f"${spent_total:,.2f}"},
        ],
        "rows": rows,
    }


def read_budgets(posted: dict[str, str]) -> tuple[dict[int, float], dict[int, str], dict[int, str]]:
    """
    The allocations the form asked for, what was typed, and what is wrong with each.
    Every budgeted committee must be there: a missing box is a problem, never a zero.
    """
    amounts: dict[int, float] = {}
    typed: dict[int, str] = {}
    problems: dict[int, str] = {}
    for cid in BUDGETED_COMMITTEE_IDS:
        raw = posted.get(f"budget-{cid}")
        if raw is None:
            problems[cid] = "This amount was not sent. Reload the page and try again."
            continue
        typed[cid] = raw
        text = raw.replace("$", "").replace(",", "").strip()
        try:
            value = Decimal(text)
        except InvalidOperation:
            problems[cid] = "Enter an amount in dollars, such as 1500 or 1500.00."
            continue
        if not value.is_finite() or math.isnan(float(value)):
            problems[cid] = "Enter an amount in dollars, such as 1500 or 1500.00."
        elif value < 0:
            problems[cid] = "A budget cannot be less than zero."
        elif value > MOST:
            problems[cid] = f"That is more than ${MOST:,.0f}. Check the figure."
        elif value != value.quantize(Decimal("0.01")):
            problems[cid] = "Use at most two decimal places."
        else:
            amounts[cid] = float(value)
    return amounts, typed, problems


def terms_table(terms: pd.DataFrame) -> list[dict]:
    """Every term, newest first, with its status and dues rates."""
    if terms.empty:
        return []
    rows = []
    for row in terms.sort_values("start_date", ascending=False).to_dict("records"):
        rates = row.get("dues_rates")
        rows.append({
            "id": row["TermID"], "semester": row["Semester"],
            "start": str(row.get("start_date") or "")[:10], "end": str(row.get("end_date") or "")[:10],
            "status": "closed" if _money(row.get("locked")) else "open",
            "rates": "—" if rates is None or pd.isna(rates) or str(rates) == "" else str(rates),
            "confirmed": "yes" if _money(row.get("dues_rates_verified")) else "no",
        })
    return rows


def exports() -> dict[str, pd.DataFrame]:
    """The six tables the Export view offers, as the Streamlit page builds them."""
    bundle = repo.load_bundle()
    return {
        "transactions": bundle.transactions, "budgets": bundle.budgets, "terms": bundle.terms,
        "committees": bundle.committees, "merchants": repo.load_merchants(), "audit_log": repo.load_audit(AUDIT_ROWS),
    }
