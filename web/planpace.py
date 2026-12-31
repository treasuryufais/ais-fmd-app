"""
Where the term ends if the planned events cost what their plans say: the dashed line on Home's and
My Committee's pace charts (asked for by Mason, 2026-12-31).

It is worked out from the saved plans each time a page is built, so adding an event, changing a cost or
uploading a statement moves it. An event counts until the statements holding its charges are in the books
(`statements.open_from`): before that its cost is only in the plan, after it only in what was spent, never
in both. Formal, merch and Passport are left out, as they are from a committee's budget (`apart.py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

import boot  # noqa: F401
import apart
import statements
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain.money import format_currency

BLUE = {"light": "#0064E0", "dark": "#8AB4FF"}       # --action and --action-ink: a plan is something you can still change
PLAN = "With what's planned"


@dataclass(frozen=True)
class Plan:
    costs: tuple[tuple[date, float], ...]      # each counted event's day and cost, in order
    unpriced: int                              # events that count but have no cost typed yet
    committees: frozenset[int]                 # who has planned anything this semester, past or ahead

    @property
    def total(self) -> float:
        return sum(cost for _, cost in self.costs)

    @property
    def events(self) -> int:
        return len(self.costs) + self.unpriced

    def line(self, spent: float, today: date, start: date, end: date) -> list[tuple[date, float]]:
        """From what is spent today, up by each event's cost on its day, to the end of the term."""
        at = min(max(today, start), end)
        points, value = [(at, spent)], spent
        for day, cost in self.costs:
            value += cost
            points.append((min(max(day, at), end), value))      # one still waiting for its statement is added now
        if points[-1][0] < end:
            points.append((end, value))
        return points


def read(planned: pd.DataFrame | None, today: date, opens: date) -> Plan:
    costs, unpriced, committees = [], 0, set()
    for row in ([] if planned is None or planned.empty or "event_date" not in planned.columns else planned.to_dict("records")):
        committee = pd.to_numeric(row.get("committee_id"), errors="coerce")
        if pd.isna(committee):
            continue
        committees.add(int(committee))
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.isna(day) or day.date() < min(opens, today) or apart.of(row, int(committee)) is not None:
            continue
        cost = pd.to_numeric(row.get("estimated_cost"), errors="coerce")
        if pd.isna(cost) or cost <= 0:
            unpriced += 1
        else:
            costs.append((day.date(), float(cost)))
    return Plan(tuple(sorted(costs)), unpriced, frozenset(committees))


def load(own: tuple[int, ...] | None, semester: str, today: date) -> Plan | None:
    """The plan for one committee's lines, or for all of them. None where plans can't be read: the chart goes without."""
    try:
        return read(repo.load_planned_events(own, semester), today, statements.open_from(today))
    except Exception:  # noqa: BLE001 - the pace chart stands without it
        return None


def draw_on(figure, points: list[tuple], tokens) -> None:
    """Add the stepped line to a pace chart. `points` are in the chart's own x: day numbers on Home, dates on My Committee."""
    import plotly.graph_objects as go
    from ais_fmd.ui import theme

    blue = BLUE["light" if tokens == theme.LIGHT else "dark"]
    dated = not isinstance(points[0][0], int)
    figure.add_trace(go.Scatter(
        x=[x for x, _ in points], y=[y for _, y in points], mode="lines", name=PLAN,
        line=dict(color=blue, width=2.5, dash="6px,4px", shape="hv"),
        hovertemplate=("%{x|%b %d}" if dated else "Day %{x}") + "<br>$%{y:,.0f}<extra>" + PLAN + "</extra>",
    ))
    figure.add_trace(go.Scatter(
        x=[points[-1][0]], y=[points[-1][1]], mode="markers+text", showlegend=False,
        marker=dict(color=blue, size=9, line=dict(color=tokens.CARD, width=2)), cliponaxis=False,
        text=[f"${points[-1][1]:,.0f}"], textposition="top left", textfont=dict(color=tokens.INK, size=13), hoverinfo="skip",
    ))


def _names(ids: list[int]) -> str:
    names = [committee_name(i) for i in ids]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def says(plan: Plan | None, spent: float, budget: float, *, budgeted: list[int] | None = None) -> str:
    """
    The line in words. `budgeted` is the committees with a budget, on Home: the ones with no plan are said,
    because the line can't include what nobody has planned.
    """
    if plan is None:
        return ""
    if not plan.total:
        if plan.unpriced:
            return (f"{plan.unpriced} planned {'event has' if plan.unpriced == 1 else 'events have'} no cost yet. Add costs in "
                    f"{'My Plan' if budgeted is None else 'the plans'} to see where the term will end.")
        return "No planned costs are left to add, so there is no projection."
    end = spent + plan.total
    text = f"Spent so far is {format_currency(spent)}. Planned events add {format_currency(plan.total)}, so the term ends near {format_currency(end)}"
    if budget > 0:
        gap = budget - end
        text += f", {format_currency(abs(gap))} {'under' if gap >= 0 else 'over'} the {format_currency(budget)} budget"
    text += "."
    if plan.unpriced:
        text += f" {plan.unpriced} planned {'event has' if plan.unpriced == 1 else 'events have'} no cost yet."
    missing = [i for i in budgeted or [] if i not in plan.committees]
    if missing:
        who = _names(missing) if len(missing) <= 3 else f"{len(missing)} committees"
        text += f" {who} {'has' if len(missing) == 1 else 'have'} no plan yet, so {'it isn' if len(missing) == 1 else 'they aren'}'t in this."
    return text
