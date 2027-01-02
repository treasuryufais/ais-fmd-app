"""
What each committee wrote down as an event's cost, beside the event on Events > Calendar (Mason, 2027-01-01).

The figures are the plan's own (`planned_events`, edited on Events > Plan); nothing here is stored or changed. A plan
row belongs to an event on the club calendar when it was made from it, or is the same committee's on the same day
under the same title, as in the spreadsheet download (`schedulebook.lines`). A VP is given their own committee's rows
only, and a member none: `Scope.plans` says whose, before anything is read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd

import attendance
import eventplan
from ais_fmd.data import repositories as repo
from ais_fmd.domain import plan_costs, plan_details


@dataclass
class Projected:
    rows: list[dict] = field(default_factory=list)          # every plan row: day, title, committee, cost, people, event (on the calendar) and its address
    by_event: dict[int, float] = field(default_factory=dict)     # calendar event -> what its plan says; 0.0 when no cost was put down


def _number(value: object) -> float:
    number = pd.to_numeric(value, errors="coerce")
    return 0.0 if pd.isna(number) else float(number)


def plan_href(semester: str, committee: int, planned_id: int, *, scoped: bool) -> str:
    """A planned event's own form. A VP's address names no committee: theirs is the only one they have."""
    return eventplan.Asked(semester=semester, committee=None if scoped else committee).href(open=f"p:{planned_id}")


def of_term(plans: tuple[int, ...] | None | bool, events: pd.DataFrame, semester: str, names: dict[int, str], *, scoped: bool) -> Projected:
    """`plans` is whose: a VP's own lines, None for every committee, False for nobody's."""
    if plans is False or not semester:
        return Projected()
    try:
        planned = repo.load_planned_events(plans, semester)
    except Exception:  # noqa: BLE001 - a site with no plans table still has a calendar
        return Projected()
    if planned is None or planned.empty:
        return Projected()
    stored = events.to_dict("records") if not events.empty else []
    ids = {int(e["event_id"]) for e in stored}
    keyed = {(e.get("external_key"), int(e["committee_id"])): int(e["event_id"]) for e in stored if pd.notna(e.get("committee_id"))}
    out = Projected()
    for row in planned.to_dict("records"):
        committee, day = int(row["committee_id"]), pd.to_datetime(row.get("event_date"), errors="coerce")
        made_from = plan_costs.club_event_id(row.get("suggestion_key"))
        event = made_from if made_from in ids else keyed.get((attendance.key_of(row), committee)) if pd.notna(day) else None
        cost = max(0.0, _number(row.get("estimated_cost")))
        if event is not None:
            out.by_event[event] = out.by_event.get(event, 0.0) + cost
        out.rows.append({
            "day": None if pd.isna(day) else day.date(), "title": str(row.get("title") or ""), "committee_id": committee,
            "committee": names.get(committee, ""), "cost": cost, "people": int(_number(row.get("expected_attendance"))) or None, "event": event,
            "id": int(row["planned_event_id"]), "sent": event is None and pd.notna(day) and plan_details.clean(row)["stage"] in plan_details.SENT,
            "href": plan_href(semester, committee, int(row["planned_event_id"]), scoped=scoped),
        })
    out.rows.sort(key=lambda r: (r["day"] or date.max, r["title"].lower()))
    return out
