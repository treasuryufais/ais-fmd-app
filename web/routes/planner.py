"""
Planner (`ais_fmd/views/Planner.py`): model next term against what a past term actually did.

  GET /planner   ?base=<semester> &rate= &members= &income= &all= &c<committee id>= &expenses=

A calculator. It reads the books and writes nothing, so there is no save and the
whole scenario lives in the address: a treasurer can bookmark one or send it to
the President, who can open this page too. A value the page would not offer (a
rate past $150, a committee that spent nothing in the baseline term) falls back
to the page's own starting figure.

"Adjust every committee" sets every committee's percentage. A committee given
its own percentage under "Adjust individually" keeps that one instead.
"""

from __future__ import annotations

import math
from urllib.parse import urlencode

import plotly.graph_objects as go
from fastapi import APIRouter, Depends, Request

import charts as draw
import data
import identity as who
import memo
import render
from ais_fmd.auth import Identity
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import scenarios
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import default_semester_index, ordered_semesters
from ais_fmd.ui import theme

router = APIRouter()
ROUTE = "/planner"
_gate = who.page("planner")

MOST_RATE, RATE_STEP = 150.0, 2.5
MOST_MEMBERS, MEMBERS_STEP = 300, 5
MOST_PERCENT, PERCENT_STEP = 200, 5
MOST_CHANGE = 1_000_000.0      # either way, for the two "change in other…" boxes
HEADLINE = ("Total income", "Total expenses", "Net")


def _amount(raw: str | None, low: float, high: float) -> float | None:
    """A plain amount within the range the page offers, or None."""
    text = (raw or "").replace("$", "").replace(",", "").strip()
    if not text or not text.isascii() or len(text) > 14:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value) or "e" in text.lower() or not low <= value <= high:
        return None
    return round(value, 2)


def _whole(raw: str | None, low: int, high: int) -> int | None:
    text = (raw or "").strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 4):
        return None
    value = int(text)
    return value if low <= value <= high else None


def _cents(value: float) -> float:
    return round(float(value) + 0.0, 2)


def _row(label: str, name: str, baseline: float, scenario: float) -> dict:
    """
    One row of a table. The change is worked out from the two figures as shown, so a
    reader who subtracts one from the other gets the third. (Subtracting first and
    rounding after can land a cent away: 2,583.01 at 150% is 3,874.515.)
    """
    before, after = _cents(baseline), _cents(scenario)
    return {label: name, "baseline": before, "scenario": after, "change": _cents(after - before)}


def _delta(change: float, *, more_is_good: bool = True) -> dict:
    """The change under a figure: its sign, and whether that direction is the good one."""
    if abs(change) < 0.005:
        return {"text": format_currency(0.0), "tone": "", "up": None}
    return {"text": format_currency(change, signed=True), "up": change > 0,
            "tone": "good" if (change > 0) == more_is_good else "bad"}


def _compare_chart(comparison) -> dict[str, str]:
    """Baseline against scenario for the three headline lines, as the Streamlit page draws it."""
    headline = comparison[comparison["Line"].isin(HEADLINE)]
    names = list(headline["Line"])
    before, after = ([round(float(v), 2) for v in headline[column]] for column in ("Baseline", "Scenario"))

    def build(_tokens):
        palette = theme.active()
        figure = go.Figure()
        figure.add_trace(go.Bar(name="Baseline", x=names, y=before,
                                marker=dict(color=palette.unbudgeted), hovertemplate="Baseline: $%{y:,.2f}<extra></extra>"))
        figure.add_trace(go.Bar(name="Scenario", x=names, y=after,
                                marker=dict(color=palette.accent), hovertemplate="Scenario: $%{y:,.2f}<extra></extra>"))
        figure.update_layout(barmode="group", height=340, xaxis=dict(title=None),
                             yaxis=dict(title="Dollars", tickprefix="$", separatethousands=True))
        return figure

    return draw.draw(build)


@router.get(ROUTE)
def planner(request: Request, identity: Identity = Depends(_gate)):
    data.backend()
    bundle = repo.load_bundle()
    semesters = ordered_semesters(bundle.terms)
    if not semesters:
        return render.page(request, "planner.html", {"state": "no-terms"})

    p = request.query_params
    usual = semesters[default_semester_index(bundle.transactions, bundle.terms)]
    base = p.get("base") if p.get("base") in semesters else usual
    # The term's own figures and the starting guess do not depend on the sliders, so they are kept
    # by the term while the data is the same (`memo`); only the projection is worked out per visit.
    baseline = memo.kept(("planner.baseline", base),
                         lambda: scenarios.build_baseline(bundle.transactions, bundle.budgets, bundle.terms, base))
    context: dict = {"state": "plan", "semesters": semesters, "base": base, "plotly_src": draw.PLOTLY_SRC}
    if baseline.income == 0 and baseline.expenses == 0:
        return render.page(request, "planner.html", context | {"state": "quiet"})

    suggestion = memo.kept(("planner.suggestion", base),
                           lambda: scenarios.suggest_from_history(bundle.transactions, bundle.budgets, bundle.terms, base))
    start_rate = min(float(suggestion["dues_rate"]), MOST_RATE)
    start_members = min(int(suggestion["expected_members"]), MOST_MEMBERS)

    rate = _amount(p.get("rate"), 0.0, MOST_RATE)
    members = _whole(p.get("members"), 0, MOST_MEMBERS)
    income_change = _amount(p.get("income"), -MOST_CHANGE, MOST_CHANGE)
    expense_change = _amount(p.get("expenses"), -MOST_CHANGE, MOST_CHANGE)
    every = _whole(p.get("all"), 0, MOST_PERCENT)
    rate = start_rate if rate is None else rate
    members = start_members if members is None else members
    income_change, expense_change = income_change or 0.0, expense_change or 0.0
    every = 100 if every is None else every

    # Only committees that spent something in the baseline term can be scaled.
    active = [cid for cid in BUDGETED_COMMITTEE_IDS if baseline.committee_spend.get(cid, 0.0) > 0]
    own = {cid: _whole(p.get(f"c{cid}"), 0, MOST_PERCENT) for cid in active}
    multipliers = {cid: (every if own[cid] is None else own[cid]) / 100 for cid in active}

    scenario = scenarios.Scenario(
        dues_rate=rate, expected_members=members, committee_multipliers=multipliers,
        other_income_change=income_change, other_expense_change=expense_change,
    )
    projection = scenarios.project(baseline, scenario)
    break_even = scenarios.break_even_members(baseline, scenario)
    comparison = scenarios.comparison_frame(projection)
    committees = scenarios.committee_frame(projection)

    if projection.projected_net < 0:
        verdict = ("warn", f"This scenario runs a deficit of {format_currency(abs(projection.projected_net))}."
                   + (f" It would take {break_even:,} paying members at {format_currency(rate)} to break even." if break_even else ""))
    else:
        verdict = ("good", f"This scenario finishes with a surplus of {format_currency(projection.projected_net)}.")

    lines = [_row("line", r["Line"], r["Baseline"], r["Scenario"]) | {"total": r["Line"] in HEADLINE} for r in comparison.to_dict("records")]
    change = {r["line"]: r["change"] for r in lines}
    by_committee = [_row("committee", r["Committee"], r["Baseline"], r["Scenario"]) for r in committees.to_dict("records")]

    member_word = "member" if baseline.dues_payers == 1 else "members"
    changed = any(name in p for name in ("rate", "members", "income", "expenses", "all")) or any(v is not None for v in own.values())
    return render.page(request, "planner.html", context | {
        "says": (f"Baseline: {format_currency(baseline.income)} in, {format_currency(baseline.expenses)} out, net "
                 f"{format_currency(baseline.net)} — {baseline.dues_payers} {member_word} paid an average of "
                 f"{format_currency(baseline.dues_rate)}."
                 + (f" Membership moved {suggestion['growth']:.2f}× against {suggestion['reference']}." if suggestion.get("reference") else "")),
        "rate": f"{rate:.2f}", "members": members, "income": f"{income_change:.2f}", "expenses": f"{expense_change:.2f}",
        "every": every,
        "limits": {"rate": MOST_RATE, "rate_step": RATE_STEP, "members": MOST_MEMBERS, "members_step": MEMBERS_STEP,
                   "percent": MOST_PERCENT, "percent_step": PERCENT_STEP},
        "committees": [{"id": cid, "label": f"{committee_name(cid)} ({format_currency(baseline.committee_spend[cid])})",
                        "own": "" if own[cid] is None else own[cid]} for cid in active],
        "own_open": any(v is not None for v in own.values()),
        "start_again": f"{ROUTE}?{urlencode({'base': base})}" if changed else None,
        "tiles": [
            {"label": "Income", "value": format_currency(projection.projected_income), "delta": _delta(change["Total income"])},
            {"label": "Expenses", "value": format_currency(projection.projected_expenses),
             "delta": _delta(change["Total expenses"], more_is_good=False)},
            {"label": "Net", "value": format_currency(projection.projected_net), "delta": _delta(change["Net"])},
            {"label": "Break-even members", "value": "—" if break_even is None else f"{break_even:,}", "delta": None,
             "help": "Paying members needed to cover projected expenses at this dues rate."},
        ],
        "verdict": verdict,
        "lines": lines,
        "compare": _compare_chart(comparison),
        "by_committee": by_committee,
        "committee_total": {key: _cents(sum(r[key] for r in by_committee)) for key in ("baseline", "scenario", "change")},
    })
