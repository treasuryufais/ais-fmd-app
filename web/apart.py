"""
Costs that stand apart from a committee's budget (Mason, 2026-12-26).

Members buy formal tickets and merch, and the ISOM department is meant to pay for Passport.
So their costs, spent or planned, are listed by themselves on My Committee and both My Plan
tabs, and never count against the budget. The rules are `ais_fmd/domain/member_payments.py`;
this module only says them on a page.
"""

from __future__ import annotations

import pandas as pd

import boot  # noqa: F401

from ais_fmd.config.categories import OWN_LINES, PAID_BY_MEMBERS  # noqa: E402
from ais_fmd.domain import event_ideas, member_payments  # noqa: E402
from ais_fmd.domain.money import format_currency  # noqa: E402
from ais_fmd.domain.terms import attach_semester  # noqa: E402

COVERS = {"Formal": "Tickets", "Merch": "Sales"}


def of(row: dict, committee_id: int) -> str | None:
    """The purpose a planned event is paid for under, when it is not this committee's budget; else None."""
    purpose = event_ideas.paid_apart(row.get("kind"), row.get("title"))
    if purpose in OWN_LINES and OWN_LINES[purpose].committee_id != int(committee_id):
        return None
    return purpose


def name(purpose: str) -> str:
    return OWN_LINES[purpose].name if purpose in OWN_LINES else purpose


def split(planned: pd.DataFrame, committee_id: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The planned events the budget pays for, and the ones it doesn't."""
    if planned is None or planned.empty or "title" not in planned.columns:
        return planned, pd.DataFrame(columns=["title", "kind", "event_date", "estimated_cost"])
    away = pd.Series([of(row, committee_id) is not None for row in planned.to_dict("records")], index=planned.index, dtype=bool)
    return planned[~away], planned[away]


def charges(bundle, line_ids, semester: str) -> pd.DataFrame:
    """One committee's rows for one semester."""
    rows = bundle.transactions
    rows = rows if rows.empty else rows[rows["budget_category"].isin(line_ids)]
    rows = attach_semester(rows, bundle.terms)
    return rows[rows["Semester"] == semester] if "Semester" in rows.columns else rows.iloc[0:0]


def _own_budget(bundle, purpose: str, semester: str) -> float:
    budgets, terms = bundle.budgets, bundle.terms
    if budgets.empty or terms.empty:
        return 0.0
    term = dict(zip(terms["Semester"], terms["TermID"])).get(semester)
    rows = budgets[(budgets["termid"] == term) & (budgets["committeeid"] == OWN_LINES[purpose].line_id)]
    return float(pd.to_numeric(rows["budget_amount"], errors="coerce").fillna(0).sum())


def extra(scoped: pd.DataFrame) -> str:
    """Said beside a budget that holds money left over from formal or merch; "" when it holds none."""
    rows = member_payments.surplus(scoped)
    if rows.empty:
        return ""
    total = format_currency(float(rows["surplus"].sum()))
    return f"The budget includes {total} left over from {' and '.join(sorted(rows['purpose'].unique()))}. It can be used for other events."


def _members_say(purpose: str, scoped: pd.DataFrame, cost: float, paid: float) -> str:
    if not cost and not paid:
        return f"{COVERS[purpose]} should cover it. Anything they don't cover counts against the budget."
    if not cost:
        return "No bill has posted yet."
    if paid - cost >= 0.005:
        rows = member_payments.surplus(scoped, settled_only=False)
        day = rows.loc[rows["purpose"] == purpose, "from"].max()
        over = format_currency(paid - cost)
        if day <= pd.Timestamp.today():
            return f"{over} left over, added to the budget."
        return f"{over} left over so far. It joins the budget on {day:%b} {day.day} if nothing more posts."
    if cost - paid >= 0.005:
        return f"{format_currency(cost - paid)} not covered, so it counts as Spent."
    return "Covered in full."


def _own_say(budget: float, cost: float, paid: float, planned: float) -> str:
    if not budget:
        return "No budget is set for it this semester."
    left = budget - max(cost - paid, 0.0) - planned
    after = " after what is planned" if planned else ""
    return (f"{format_currency(left)} left of its {format_currency(budget)} budget{after}." if left >= 0
            else f"{format_currency(-left)} over its {format_currency(budget)} budget{after}.")


def table(bundle, line_ids, committee_id: int, semester: str, planned: pd.DataFrame | None = None) -> dict | None:
    """
    A row for each cost of this committee's that its budget does not pay for, or None when there are none.
    `planned` is the planned events still to be paid for; without it (My Committee) there is no Planned column.
    """
    scoped = charges(bundle, line_ids, semester)
    ahead: dict[str, float] = {}
    counts: dict[str, int] = {}
    for row in (planned.to_dict("records") if planned is not None and not planned.empty else []):
        purpose = of(row, committee_id)
        if purpose:
            cost = pd.to_numeric(row.get("estimated_cost"), errors="coerce")
            ahead[purpose] = ahead.get(purpose, 0.0) + (0.0 if pd.isna(cost) else float(cost))
            counts[purpose] = counts.get(purpose, 0) + 1
    names = scoped["purpose"].astype("string").str.strip() if not scoped.empty else pd.Series(dtype="string")
    amounts = pd.to_numeric(scoped["amount"], errors="coerce").fillna(0) if not scoped.empty else pd.Series(dtype=float)
    rows = []
    for purpose in (*PAID_BY_MEMBERS, *OWN_LINES):
        own = OWN_LINES.get(purpose)
        if own and own.committee_id != int(committee_id):
            continue
        mine = amounts[(names == purpose).fillna(False).astype(bool)]
        cost, paid = float(-mine[mine < 0].sum()), float(mine[mine > 0].sum())
        budget = _own_budget(bundle, purpose, semester) if own else 0.0
        if not (cost or paid or budget or counts.get(purpose)):
            continue
        plan = ahead.get(purpose, 0.0)
        rows.append({
            "name": name(purpose), "purpose": purpose, "payer": own.payer if own else "members",
            "planned": format_currency(plan) if plan else "", "cost": format_currency(cost) if cost else "",
            "paid": format_currency(paid) if paid else "",
            "say": _own_say(budget, cost, paid, plan) if own else _members_say(purpose, scoped, cost, paid),
        })
    if not rows:
        return None
    by_members = [r["name"].lower() for r in rows if r["payer"] == "members"]
    why = []
    if by_members:
        why.append(f"Members pay for {' and '.join(by_members)} when they buy {'it' if by_members == ['merch'] else 'tickets' if len(by_members) == 1 else 'them'}.")
    why += [f"{r['name']} has its own budget and is meant to be paid for by {r['payer']}." for r in rows if r["payer"] != "members"]
    return {"rows": rows, "why": " ".join(why), "planned": planned is not None, "total": sum(ahead.values())}
