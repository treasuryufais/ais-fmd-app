"""
My Plan: what a committee's VP plans to do this semester or next, and whether the budget covers it.

  GET  /committee/plan          ?view=this|next  &show=calendar|sheet  &month=2027-02
  POST /committee/plan/sheet    save the spreadsheet: every row changed, added or ticked to come off

The plan is the events, and nothing else (Mason, 2026-12-23). A planned event is one row in
`planned_events`, the same rows Events > Plan edits, and its cost is what the VP put on it. This page shows
those rows two ways: on a calendar, whose days and events open in the planner, and as a spreadsheet to type
in, which is what the VPs are used to. The figures and both charts come from the same rows, so nothing on
the page is a second plan. (The category plan the page once kept, in `committee_plan_lines`, is no longer
shown or written. What was saved there is left as it is; the Streamlit page still reads it.)

A VP's page, and only a VP's. The committee is the signed-in person's own
(`identity.committee_id`) and is never read from the address or a form: a
`committee` that names another is refused (`who.lines_for`). The semester a save
goes to is never typed either. A form says "this" or "next", and the server works
out which semester that is.

What is written is the VP's own estimate. Nothing here books, moves or reserves
money, and nothing here asks for any: the treasurer sets every budget. Every save goes through the shared
repository, which is handed the VP's own committee as the only one allowed and
refuses any other whatever the route passed it.
"""

from __future__ import annotations

import calendar
import hashlib
import re
from dataclasses import dataclass, replace
from datetime import date
from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as FormRefused

import charts as draw
import data
import eventplan
import identity as who
import memo
import nav
import render
import rough
import statements
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import event_ideas, vp_metrics
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester, ordered_semesters
from ais_fmd.ui import plan_charts
from freshterm import is_fresh, opens_on, term_over
from routes.committee import nudge

router = APIRouter()
ROUTE = "/committee/plan"
_gate = who.page("my-plan")

BLANK_ROWS = 4          # empty rows under the plan, for typing new events in
MOST_EXTRAS = 12        # past this many, "room for about N more" is left unsaid
MOST_ROWS = 80          # rows one save may carry; a semester's plan has twenty or so
NO_PLANS = "Event plans can't be saved on this site yet. The treasurer has to switch the feature on first."
CHANGED = ("This plan was changed somewhere else after you opened it. What you typed is still below. "
           "Check it, then save again.")
CELLS = ("id", "title", "day", "people", "cost", "note", "remove")
_FIELD = re.compile(r"^(id|title|day|people|cost|note|remove)-(\d{1,3})$")


@dataclass(frozen=True)
class Setting:
    """What every view of the page starts from: the terms, and the one committee it is about."""

    bundle: object
    semesters: list[str]
    current: str
    upcoming: str | None
    committee_id: int
    line_names: list[str]
    title: str
    charges: pd.DataFrame

    @property
    def own(self) -> tuple[int, ...]:
        # The only committee a save may be for. The repository checks every write against it.
        return (self.committee_id,)

    def semester(self, view: str) -> str | None:
        return self.upcoming if view == "next" else self.current


def _target(identity: Identity) -> int:
    """The committee a save is for: the signed-in VP's own, and nothing a request can change."""
    return int(identity.committee_id)


def _or_none(load, *args):
    """A loader's frame, or None when this deployment cannot store that yet (no such table)."""
    try:
        return load(*args)
    except Exception:  # noqa: BLE001 - a missing table is a deployment state, not an error
        return None


def _setting(identity: Identity, committee: int | None) -> Setting | str:
    """The page's starting point, or the name of the empty state to show instead."""
    who.lines_for(identity, committee)
    data.backend()
    bundle = repo.load_bundle()
    semesters = ordered_semesters(bundle.terms)
    current = opens_on(identity, bundle)
    if not semesters or current is None:
        return "no-terms"
    if identity.committee_id is None:
        return "unassigned"
    line_ids = vp_committees.budget_ids_for(identity.committee_id)
    charges = bundle.transactions
    charges = charges[charges["budget_category"].isin(line_ids)] if not charges.empty else charges
    return Setting(
        bundle=bundle, semesters=semesters, current=current, upcoming=plan.next_semester_name(current),
        committee_id=int(identity.committee_id), line_names=[committee_name(cid) for cid in line_ids],
        title=vp_committees.title_for(identity.committee_id), charges=charges,
    )


def _view(asked: str | None) -> str:
    return "next" if asked == "next" else "this"


def _opens_on(s: Setting) -> str:
    """
    The view an address that names none opens on (the My Plan tab in the bar).

    While a term runs, that term. Once its last day has passed the plan to work on is
    the next semester's, so the page opens there; "This semester" is still one click away.
    """
    return "next" if s.upcoming and term_over(s.bundle.terms, s.current) else "this"


def _month(asked: str | None) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d{4})-(\d{2})", asked or "", re.ASCII)
    return (int(match.group(1)), int(match.group(2))) if match and 1 <= int(match.group(2)) <= 12 else None


def _address(view: str, show: str = "calendar", month: tuple[int, int] | None = None, anchor: str = "") -> str:
    # The view is always named: which one a bare address opens on depends on the date (_opens_on).
    query = {"view": "next" if view == "next" else "this"}
    if show == "sheet":
        query["show"] = "sheet"
    elif month:
        query["month"] = f"{month[0]}-{month[1]:02d}"
    return f"{ROUTE}?{urlencode(query)}" + (f"#{anchor}" if anchor else "")


def _whole(amount: float | None) -> str:
    # Whole dollars, so four tiles side by side don't cut figures off.
    if amount is None:
        return "—"
    return f"{'-' if amount < 0 else ''}${abs(amount):,.0f}"


def _position(s: Setting, semester: str) -> dict:
    try:
        summary = budget_domain.budget_vs_actual(s.bundle.transactions, s.bundle.budgets, s.bundle.terms, semester)
        return vp_metrics.rollup(summary, s.line_names)
    except Exception:  # noqa: BLE001 - a semester nobody has set up yet has no budget and no spending
        return {"budget": 0.0, "spent": 0.0, "remaining": 0.0, "percent": None}


def _window(s: Setting, semester: str) -> tuple[date, date] | None:
    known = date_range_for_semester(s.bundle.terms, semester)
    return (pd.Timestamp(known[0]).date(), pd.Timestamp(known[1]).date()) if known is not None else event_ideas.guess_window(semester)


def _budget(s: Setting, semester: str) -> tuple[float, float, rough.Rough | None]:
    """(the budget, what is spent of it, the guess it stands on when the treasurer has set none)."""
    bundle, guess = rough.fill(s.bundle, s.committee_id, semester)
    position = _position(replace(s, bundle=bundle), semester)
    budget = float(position["budget"] or 0)
    if not budget and guess is None and semester == s.upcoming:
        # Next semester may not be among the terms yet. Events > Plan guesses the same way.
        found = rough.latest(s.bundle.terms, semester, lambda name: float(_position(s, name)["budget"] or 0))
        if found is not None:
            guess, budget = rough.Rough(semester, *found), float(found[1])
    return budget, float(position["spent"] or 0), guess


# --- The budget against the plan -----------------------------------------------------------


def _usual_extra(s: Setting, today: date) -> tuple[str, float] | None:
    """The cheapest-to-repeat thing a VP adds on a whim: a bar tab, else their cheapest costed kind."""
    line_ids = vp_committees.budget_ids_for(s.committee_id)
    events = repo.load_events()
    mine = events[events["committee_id"].isin(line_ids)] if not events.empty else events
    links = _or_none(repo.load_event_links)
    table = event_ideas.ideas(mine, s.charges, links if links is not None else pd.DataFrame(), today=today)
    if table.empty:
        return None
    costed = table[pd.to_numeric(table["Average cost"], errors="coerce") > 0]
    if costed.empty:
        return None
    tab = costed[costed["Kind"] == "Bar tab"]
    row = (tab if not tab.empty else costed.sort_values("Average cost")).iloc[0]
    return str(row["Kind"]), float(row["Average cost"])


def _money(s: Setting, semester: str, planned: pd.DataFrame) -> dict:
    """
    One card: the budget, less what is spent, less the planned events not in the books yet, is what is left.

    The same figures as Events > Plan, from the same rows. A past event counts as planned until the treasurer
    uploads a statement made after it (`statements.py`).
    """
    today = date.today()
    opens = statements.open_from(today)
    budget, spent, guess = _budget(s, semester)
    word = "rough budget" if guess else "budget"
    figures = event_ideas.projection(budget, spent, planned, today=opens)
    ahead, room = float(figures["ahead"]), figures["room"]
    out: dict = {
        "rough": rough.says(guess, s.title) if guess else "", "word": word,
        "none": f"{s.title} has no budget for {semester} yet, so there is nothing to set the plan against." if not budget else "",
        "label": f"Over the {word}" if room is not None and room < 0 else "Left after your plan",
        "left": _whole(abs(room) if room is not None else None),
        "tone": {"over": "over", "tight": "warn", "room": "ok"}.get(figures["status"], ""),
        "budget": _whole(budget), "spent": _whole(spent), "ahead": _whole(ahead),
        "bar": None, "over": "", "say": "",
        "tip": "What your planned events should cost, from the cost on each one. After an event's day it stays here until "
               "the treasurer uploads the statements that hold its charges. Then those are in Spent, and it drops out.",
        "waiting": _waiting(planned, today, opens),
    }
    if figures["passed_count"]:
        n = figures["passed_count"]
        out["tip"] += f" {n} of your events {'has' if n == 1 else 'have'} passed and {'is' if n == 1 else 'are'} in the statements."
    if not budget:
        return out
    scale = max(budget, spent + ahead, 0.01)
    out["bar"] = {
        "spent": max(spent, 0) / scale * 100, "ahead": max(ahead, 0) / scale * 100,
        "mark": budget / scale * 100 if spent + ahead > budget else None,
        "says": f"Of a {_whole(budget)} {word}: {_whole(spent)} spent, {_whole(ahead)} in planned events, "
                + (f"{_whole(room)} left." if room >= 0 else f"over by {_whole(-room)}."),
    }
    if figures["status"] == "over":
        out["over"] = (f"Your spending and planned events come to {_whole(figures['projected'])}, {_whole(-room)} over "
                       f"{s.title}'s {word}. Trim an event or its cost, or talk to the treasurer.")
    elif figures["status"] == "tight":
        out["say"] = f"Under a tenth of the {word} is left, so keep spontaneous spending small."
    else:
        extra = _usual_extra(s, today)
        fits = int(room // extra[1]) if extra and extra[1] > 0 else 0
        if 1 <= fits <= MOST_EXTRAS:            # "room for 61 more study nights" helps nobody
            out["say"] = f"That is room for about {fits} more {extra[0].lower()}{'s' if fits != 1 else ''} at your usual {_whole(extra[1])}."
    return out


def _waiting(planned: pd.DataFrame, today: date, opens: date) -> str:
    """The line under the figures for events that are over and not in the books yet. Empty when there are none."""
    held = [r for r in _rows(planned) if statements.waiting(r["date"], today, opens)] if "planned_event_id" in planned else []
    if not held:
        return ""
    n, cost = len(held), sum(r["amount"] for r in held)
    return (f"{eventplan.plural(n, 'past event')}{f' ({_whole(cost)})' if cost else ''} {'is' if n == 1 else 'are'} waiting for the "
            f"treasurer's transaction log, so {'it still counts' if n == 1 else 'they still count'} as planned. "
            "Statements are uploaded at the start of each week.")


# --- The events, two ways ------------------------------------------------------------------


def _rows(planned: pd.DataFrame) -> list[dict]:
    """The planned events in date order, undated last, with what each cell of the spreadsheet holds."""
    rows = []
    for row in planned.to_dict("records"):
        row = {k: (None if eventplan.blank(v) else v) for k, v in row.items()}
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        cost, people = float(row.get("estimated_cost") or 0), int(row.get("expected_attendance") or 0)
        items = row.get("cost_items") or []
        rows.append({
            "id": str(int(row["planned_event_id"])), "title": str(row.get("title") or ""),
            "date": None if pd.isna(day) else day.date(), "day": "" if pd.isna(day) else day.date().isoformat(),
            "people": str(people) if people else "", "cost": f"{cost:.2f}" if cost else "", "amount": cost,
            "note": str(row.get("note") or ""), "kind": row.get("kind"),
            # A cost made of items is the sum of its items: it is changed in the planner, where they are.
            "items": eventplan.plural(len(items), "item") if items else "", "remove": False,
        })
    return sorted(rows, key=lambda r: (r["day"] or "9999", r["title"].lower(), r["id"]))


def _seen(rows: list[dict]) -> str:
    """A fingerprint of the plan as it was drawn, so a save over somebody else's change is noticed."""
    said = "\x1e".join("\x1f".join(str(r[k]) for k in ("id", "title", "day", "people", "cost", "note", "items")) for r in rows)
    return hashlib.sha256(said.encode()).hexdigest()[:16]


def _calendar(rows: list[dict], window: tuple[date, date], view: str, asked: tuple[int, int] | None, planner) -> dict:
    """One month of the plan. An event opens in the planner; so does an empty day, ready for a new one."""
    today, (low, high) = date.today(), window
    opens = statements.open_from(today)
    dated = [r["date"] for r in rows if r["date"]]
    coming = [d for d in dated if d >= today]
    start = min(coming) if coming else min(max(today, low), high)
    year, month = min(max(asked or (start.year, start.month), (low.year, low.month)), (high.year, high.month))
    by_day: dict[date, list[dict]] = {}
    for r in rows:
        if r["date"]:
            by_day.setdefault(r["date"], []).append({
                "title": r["title"], "href": planner(f"p:{r['id']}"),
                "meta": " · ".join(filter(None, [_whole(r["amount"]) if r["amount"] else "No cost yet",
                                                 f"~{r['people']} people" if r["people"] else ""])),
                "costed": bool(r["amount"]),
                "waiting": statements.WAITING if statements.waiting(r["date"], today, opens) else "",
            })
    weeks = [[{
        "number": day.day, "inside": day.month == month, "today": day == today, "weekend": day.weekday() >= 5,
        "name": f"{day:%A}, {day:%B} {day.day}", "events": by_day.get(day, []) if day.month == month else [],
        "add": planner(f"new:{day.isoformat()}") if low <= day <= high and day.month == month else "",
    } for day in week] for week in calendar.Calendar(firstweekday=calendar.SUNDAY).monthdatescalendar(year, month)]

    def step(delta: int) -> tuple[int, int]:
        index = year * 12 + month - 1 + delta
        return index // 12, index % 12 + 1

    return {
        "name": f"{date(year, month, 1):%B %Y}", "weeks": weeks,
        "agenda": [{"dow": f"{d:%a}", "number": d.day, "name": f"{d:%A}, {d:%B} {d.day}", "today": d == today, "events": by_day[d]}
                   for d in sorted(by_day) if (d.year, d.month) == (year, month)],
        "earlier": _address(view, month=step(-1), anchor="events") if (year, month) > (low.year, low.month) else "",
        "later": _address(view, month=step(1), anchor="events") if (year, month) < (high.year, high.month) else "",
        "undated": [{"title": r["title"], "href": planner(f"p:{r['id']}")} for r in rows if not r["date"]],
    }


def _sheet(rows: list[dict], window: tuple[date, date], planner, typed: list[dict] | None) -> dict:
    """The plan as a spreadsheet to type in. After a refused save the rows are the ones that were typed."""
    shown = [dict(r) for r in (rows if typed is None else typed)]
    if typed is None:
        shown += [{"id": "", "title": "", "day": "", "people": "", "cost": "", "note": "", "items": "", "remove": False}
                  for _ in range(BLANK_ROWS)]
    today = date.today()
    opens = statements.open_from(today)
    held = {r["id"] for r in rows if statements.waiting(r["date"], today, opens)}
    for row in shown:
        row["href"] = planner(f"p:{row['id']}") if row["id"] else ""
        row["waiting"] = statements.WAITING if row["id"] in held else ""
    total = sum(float(r["amount"]) for r in rows)
    return {"rows": shown, "seen": _seen(rows), "most_rows": MOST_ROWS, "low": window[0].isoformat(), "high": window[1].isoformat(),
            "total": format_currency(total), "most_title": event_ideas.MAX_TITLE, "most_note": event_ideas.MAX_NOTE,
            "itemized": any(r.get("items") for r in shown)}


# --- The charts ----------------------------------------------------------------------------


def _by_month(s: Setting, rows: list[dict], window: tuple[date, date]) -> pd.DataFrame:
    """Category (a month) | Planned | Spent for the semester on the page: its own plan against its own charges."""
    low, high = window
    charges = s.charges[~budget_domain.is_transfer(s.charges)] if not s.charges.empty else s.charges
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


def _charts(s: Setting, rows: list[dict], window: tuple[date, date], semester: str) -> dict | None:
    """What was planned and what was spent, month by month; and what kind of event the planned money goes to."""
    months = _by_month(s, rows, window)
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


# --- What the same season cost before ------------------------------------------------------


def _season_history(s: Setting) -> pd.DataFrame:
    """Term | Budget | Spent for the earlier terms of next semester's season."""
    season = plan.season_of(s.upcoming)
    spent_by, budget_by = {}, {}
    for name in s.semesters:
        if plan.season_of(name) == season:
            figures = _position(s, name)
            spent_by[name], budget_by[name] = figures["spent"], figures["budget"]
    return plan.season_history(s.semesters, spent_by, budget_by, s.upcoming)


def _past(s: Setting) -> dict | None:
    """What this season has cost before, for whoever is planning the next one."""
    history = _season_history(s)
    guess = plan.suggestion(history)
    if guess is None:
        return None
    season = plan.season_of(s.upcoming)
    return {
        "season": season,
        "rows": [{"term": r["Term"], "budget": float(r["Budget"]), "spent": float(r["Spent"])} for r in history.to_dict("records")],
        "says": f"A typical {season} cost {format_currency(guess['typical'])} (lowest {format_currency(guess['low'])}, "
                f"highest {format_currency(guess['high'])}, across {eventplan.plural(guess['terms'], 'term')}).",
    }


# --- The page ------------------------------------------------------------------------------


def _page(request: Request, identity: Identity, committee: int | None, *, view: str, show: str = "calendar",
          month: tuple[int, int] | None = None, typed: list[dict] | None = None, problems: tuple[str, ...] = (), code: int = 200):
    """The page. `typed` and `problems` are a refused spreadsheet, shown again as it was typed."""
    s = _setting(identity, committee)
    if isinstance(s, str):
        return render.page(request, "my_plan.html", {"state": s}, status=code)
    view = view or _opens_on(s)
    context: dict = {
        "state": "plan", "title": s.title, "view": view, "show": show, "problems": problems,
        "views": [{"label": f"This semester · {s.current}", "href": _address("this", show), "current": view == "this"},
                  {"label": f"Next semester · {s.upcoming or '?'}", "href": _address("next", show), "current": view == "next"}],
        "shows": [{"label": "Calendar", "icon": "calendar_month", "href": _address(view, anchor="events"), "current": show == "calendar"},
                  {"label": "Spreadsheet", "icon": "table", "href": _address(view, "sheet", anchor="events"), "current": show == "sheet"}],
        "nudge": None if is_fresh(identity, s.bundle, s.current) else nudge(identity, s.committee_id, s.bundle.transactions),
        "plotly_src": draw.PLOTLY_SRC, "b": None,
    }
    if typed is not None:
        # A refused save is shown with what was typed, which is nobody else's and is never kept.
        context["b"] = _body(identity, s, view, show, month, typed)
    else:
        # Two charts and a term's figures, the same until the data or the day changes: kept by whose page it is and
        # what its address names (`memo`). The role is in the key for the links to Events > Plan.
        context["b"] = memo.kept(
            ("my-plan.body", identity.role, identity.committee_id, s.committee_id, view, show, month, date.today()),
            lambda: _body(identity, s, view, show, month, None))
    return render.page(request, "my_plan.html", context, status=code)


def _body(identity: Identity, s: Setting, view: str, show: str, month: tuple[int, int] | None, typed: list[dict] | None) -> dict:
    semester = s.semester(view)
    window = _window(s, semester) if semester else None
    if window is None:
        return {"unnamed": f"'{s.current}' isn't named like 'Fall 2026'."}
    planned = _or_none(repo.load_planned_events, s.own, semester)
    stored = planned if planned is not None else pd.DataFrame(columns=["event_date", "estimated_cost"])
    to_plan = nav.way_to(identity, "events", eventplan.ROUTE)

    def planner(opens: str = "") -> str:
        return eventplan.Asked(semester=semester, open=opens).href() if to_plan else ""

    rows = _rows(stored) if planned is not None else []
    total = sum(r["amount"] for r in rows)
    return {
        "semester": semester, "money": _money(s, semester, stored), "unstored": NO_PLANS if planned is None else "",
        "count": eventplan.plural(len(rows), "event"), "total": format_currency(total), "any": bool(rows),
        "uncosted": sum(1 for r in rows if not r["amount"]),
        "planner": planner(), "new": planner("new"),
        "calendar": _calendar(rows, window, view, month, planner) if show == "calendar" and planned is not None else None,
        "sheet": _sheet(rows, window, planner, typed) if show == "sheet" and planned is not None else None,
        "charts": _charts(s, rows, window, semester),
        "past": _past(s) if view == "next" else None,
    }


@router.get(ROUTE)
def my_plan(request: Request, committee: int | None = Query(None), identity: Identity = Depends(_gate)):
    p = request.query_params
    asked = p.get("view")
    return _page(request, identity, committee, view=asked if asked in ("this", "next") else "",
                 show="sheet" if p.get("show") == "sheet" else "calendar", month=_month(p.get("month")))


# --- Saving the spreadsheet ----------------------------------------------------------------


def _form(most: int):
    async def fields(request: Request) -> FormData:
        try:
            return await request.form(max_fields=most, max_files=0)
        except FormRefused:
            raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400) from None
    return fields


def _said(form: FormData, name: str) -> str:
    value = form.get(name, "")
    return value.strip() if isinstance(value, str) else ""


def read_sheet(form: FormData) -> list[dict]:
    """The rows as typed, in the order the page showed them."""
    indexes = sorted({int(m.group(2)) for name in form.keys() if (m := _FIELD.match(name))})
    if len(indexes) > MOST_ROWS:
        raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400)
    return [{**{cell: _said(form, f"{cell}-{i}") for cell in CELLS if cell != "remove"},
             "title": " ".join(_said(form, f"title-{i}").split()), "note": " ".join(_said(form, f"note-{i}").split()),
             "remove": f"remove-{i}" in form, "items": ""} for i in indexes]


def _checked(typed: list[dict], stored: dict[str, dict], window: tuple[date, date], semester: str) -> tuple[list[tuple], list[str], list[dict]]:
    """
    ([(the stored row or None, the values to save)], problems, the stored rows to take off).

    A row nobody touched is not written. An empty row is not an event. A row of the plan emptied out is asked
    about, since taking an event off is what the Remove box is for.
    """
    saves, problems, gone = [], [], []
    for at, row in enumerate(typed, start=1):
        was = stored.get(row["id"])
        name = row["title"] or f"Row {at}"
        if row["remove"]:
            if was:
                gone.append(was)
            continue
        filled = any(row[k] for k in ("title", "day", "people", "cost", "note"))
        if not filled and not was:
            continue
        if was and all(row[k] == was[k] for k in ("title", "day", "people", "note")) and (was["items"] or row["cost"] == was["cost"]):
            continue
        if not row["title"]:
            problems.append(f"Row {at}: give the event a name" + (", or tick Remove to take it off." if was else "."))
            continue
        if len(row["note"]) > event_ideas.MAX_NOTE:
            problems.append(f"{name}: keep the note under {event_ideas.MAX_NOTE} characters.")
            continue
        people = eventplan._whole_number(row["people"].replace(",", "") or "0")  # noqa: SLF001
        if people is None or people > eventplan.MOST_PEOPLE:
            problems.append(f"{name}: people has to be a whole number, up to {eventplan.MOST_PEOPLE:,}.")
            continue
        itemized = bool(was and was["items"])
        cost = was["amount"] if itemized else eventplan._amount(  # noqa: SLF001
            row["cost"].replace("$", "").replace(",", "") or "0", event_ideas.MAX_COST)
        if cost is None:
            problems.append(f"{name}: enter the cost as a number from 0 to {event_ideas.MAX_COST:,.0f}, such as 150 or 150.00.")
            continue
        try:
            day = date.fromisoformat(row["day"]) if row["day"] else None
        except ValueError:
            problems.append(f"{name}: enter the date as a day in the semester.")
            continue
        kind = was["kind"] if was and was["title"] == row["title"] else event_ideas.event_kind(row["title"])[0]
        cleaned, found = event_ideas.clean_planned_events(pd.DataFrame([{
            "title": row["title"], "event_date": day, "estimated_cost": cost, "expected_attendance": people, "note": row["note"],
            "kind": kind}]), window, semester)
        if found or not cleaned:
            problems += found
            continue
        values = cleaned[0]
        if itemized:
            values.pop("estimated_cost")            # its items say what it costs, and they are not on this page
        else:
            values |= {"fixed_cost": values["estimated_cost"], "per_head_cost": 0.0}
        if was:
            values["planned_event_id"] = int(was["id"])
        else:
            values |= {"source": "manual", "cost_items": [], "suggestion_key": None}
        saves.append((was, values))
    return saves, problems, gone


@router.post(ROUTE + "/sheet")
def save_sheet(request: Request, form: FormData = Depends(_form(MOST_ROWS * len(CELLS) + 4)), committee: int | None = Query(None),
               identity: Identity = Depends(_gate)):
    s = _setting(identity, committee)
    if isinstance(s, str):
        raise who.Refused("There is no plan to save to yet.",
                          "No committee is assigned to your account." if s == "unassigned" else "No terms are defined yet.", status=409)
    view = _view(_said(form, "view"))
    semester = s.semester(view)
    window = _window(s, semester) if semester else None
    if window is None:
        raise who.Refused("Can't tell which semester comes next.", f"'{s.current}' isn't named like 'Fall 2026'.", status=409)
    typed = read_sheet(form)
    planned = _or_none(repo.load_planned_events, s.own, semester)
    if planned is None:
        raise who.Refused("This plan can't be saved.", NO_PLANS, status=409)
    rows = _rows(planned)
    stored = {r["id"]: r for r in rows}
    for row in typed:
        # Only a row of this committee's own plan for this semester keeps its number. Any other is a new event.
        row["id"] = row["id"] if row["id"] in stored else ""
        if row["id"]:
            row["items"] = stored[row["id"]]["items"]
            row["cost"] = stored[row["id"]]["cost"] if row["items"] else row["cost"]

    def again(problems: list[str], code: int):
        return _page(request, identity, committee, view=view, show="sheet", typed=typed, problems=tuple(problems), code=code)

    if _said(form, "seen") != _seen(rows):
        return again([CHANGED], 409)
    saves, problems, gone = _checked(typed, stored, window, semester)
    if problems:
        return again(problems, 422)
    if not saves and not gone:
        render.flash(request, "info", "Nothing was changed, so nothing was saved.")
        return RedirectResponse(_address(view, "sheet", anchor="events"), status_code=303)

    own, done = (_target(identity),), 0
    for step in [*[("save", values) for _, values in saves], *[("remove", row) for row in gone]]:
        if step[0] == "save":
            result, _ = repo.save_planned_event(own[0], semester, step[1], s.own, identity.email)
        else:
            result = repo.delete_planned_event(int(step[1]["id"]), s.own, identity.email)
        if result.error:
            refused = result.error == repo.READ_ONLY_MESSAGE or "your own committee" in result.error or "not in your committee" in result.error
            if not done:
                raise who.Refused("That could not be changed." if refused else "The plan could not be saved.",
                                  f"Nothing was changed. {result.error}", status=403 if refused else 502)
            data.forget()
            render.flash(request, "warn", f"Saved {eventplan.plural(done, 'change')}, then stopped: {result.error} "
                                          "The spreadsheet shows what is saved now.")
            return RedirectResponse(_address(view, "sheet", anchor="events"), status_code=303)
        done += 1
    data.forget()
    # The planner's "Undo last change" is about the change before this one, and would put back a row this save moved on.
    request.session.pop(eventplan.UNDO, None)
    added = sum(1 for was, _ in saves if was is None)
    said = [f"{word} {eventplan.plural(n, 'event')}" for word, n in
            (("added", added), ("changed", len(saves) - added), ("removed", len(gone))) if n]
    text = ", ".join(said)
    render.flash(request, "good", f"Saved the plan for {semester}: {text}.")
    return RedirectResponse(_address(view, "sheet", anchor="events"), status_code=303)
