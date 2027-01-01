"""
The two charts under the plan, and what the same season cost before: the same on the calendar and the spreadsheet.

Planned is the cost on each event of the plan, in the month it is on; spent is what was charged to the committee
that month. Both come from the rows and charges the rest of the page is drawn from (`eventplan.open_book`).
"""

from __future__ import annotations

from datetime import date

import pandas as pd

import charts as draw
import eventplan
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain.money import format_currency
from ais_fmd.ui import plan_charts


def _by_month(charges: pd.DataFrame, rows: list[dict], window: tuple[date, date]) -> pd.DataFrame:
    """Category (a month) | Planned | Spent for the semester on the page: its own plan against its own charges."""
    low, high = window
    charges = charges[~budget_domain.is_transfer(charges)] if not charges.empty else charges
    spent: dict[tuple[int, int], float] = {}
    if not charges.empty:
        days = pd.to_datetime(charges["transaction_date"], errors="coerce")
        amounts = pd.to_numeric(charges["amount"], errors="coerce").fillna(0)
        inside = (days >= pd.Timestamp(low)) & (days < pd.Timestamp(high) + pd.Timedelta(days=1)) & (amounts < 0)
        for (year, month), amount in (-amounts[inside]).groupby([days[inside].dt.year, days[inside].dt.month]).sum().items():
            spent[int(year), int(month)] = float(amount)
    planned: dict[tuple[int, int], float] = {}
    for r in rows:
        if r["date"]:
            planned[r["date"].year, r["date"].month] = planned.get((r["date"].year, r["date"].month), 0.0) + r["amount"]
    months = [(low.year * 12 + low.month - 1 + n) for n in range((high.year - low.year) * 12 + high.month - low.month + 1)]
    out = [{"Category": f"{date(m // 12, m % 12 + 1, 1):%B}", "Planned": planned.get((m // 12, m % 12 + 1), 0.0),
            "Spent": spent.get((m // 12, m % 12 + 1), 0.0)} for m in months]
    undated = sum(r["amount"] for r in rows if not r["date"])
    if undated:
        out.append({"Category": "No date yet", "Planned": undated, "Spent": 0.0})
    return pd.DataFrame(out)


def _bars(months: pd.DataFrame):
    """Planned beside spent for each month. A month with none of one draws no "$0" for it."""
    figure = plan_charts.plan_vs_actual(months, actual="Spent", actual_label="Spent", flag_over=False)
    for trace in figure.data:
        trace.text = ["" if text == "$0" else text for text in trace.text]
    return figure


def charts(charges: pd.DataFrame, rows: list[dict], window: tuple[date, date], semester: str) -> dict | None:
    """What was planned and what was spent, month by month; and what kind of event the planned money goes to."""
    months = _by_month(charges, rows, window)
    if not months["Planned"].sum() and not months["Spent"].sum():
        return None
    kinds = pd.DataFrame([{"Category": str(r["kind"] or r["title"]), "Planned": r["amount"]} for r in rows if r["amount"] > 0],
                         columns=["Category", "Planned"])
    if not kinds.empty:
        kinds = kinds.groupby("Category", as_index=False)["Planned"].sum()
    return {
        "bars_title": f"{semester}: planned and spent",
        "bars": draw.draw(lambda t: _bars(months)),
        "donut": draw.draw(lambda t: plan_charts.plan_donut(plan.donut_slices(kinds))) if not kinds.empty else None,
    }


def past(semester: str, names: list[str], position) -> dict | None:
    """What this semester's season has cost before. `position(name)` is (budget, spent, ...) for a semester."""
    season = plan.season_of(semester)
    if season is None:
        return None
    found = {name: position(name) for name in names if plan.season_of(name) == season}
    history = plan.season_history(names, {n: p[1] for n, p in found.items()}, {n: p[0] for n, p in found.items()}, semester)
    guess = plan.suggestion(history)
    if guess is None:
        return None
    return {
        "season": season,
        "rows": [{"term": r["Term"], "budget": float(r["Budget"]), "spent": float(r["Spent"])} for r in history.to_dict("records")],
        "says": f"A typical {season} cost {format_currency(guess['typical'])} (lowest {format_currency(guess['low'])}, "
                f"highest {format_currency(guess['high'])}, across {eventplan.plural(guess['terms'], 'term')}).",
    }
