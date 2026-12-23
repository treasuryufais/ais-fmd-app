"""
My Plan (`ais_fmd/views/MyPlan.py`): a VP's basic budget for their own committee.

  GET  /committee/plan            ?view=this|next  &scale=50..200  &basis=<a past semester>
  POST /committee/plan/lines      save the category plan (this semester's or next's)
  POST /committee/plan/fill       fill planned amounts in from what a past semester spent
  POST /committee/plan/request    send or update next semester's budget request

A VP's page, and only a VP's. The committee is the signed-in person's own
(`identity.committee_id`) and is never read from the address or a form: a
`committee` that names another is refused (`who.lines_for`). The semester a save
goes to is never typed either. A form says "this" or "next", and the server works
out which semester that is.

What is written is the VP's own estimate and a message to the treasurer. Nothing
here books, moves or reserves money. Every save goes through the shared
repository, which is handed the VP's own committee as the only one allowed and
refuses any other whatever the route passed it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

import pandas as pd
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as FormRefused

import charts as draw
import data
import identity as who
import memo
import nav
import render
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import PURPOSES, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import event_ideas, vp_metrics
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester, default_semester, ordered_semesters
from ais_fmd.ui import plan_charts
from routes.committee import nudge, term_over

router = APIRouter()
ROUTE = "/committee/plan"
_gate = who.page("my-plan")

BLANK_ROWS = 3          # empty lines under the plan, for adding categories
MOST_ROWS = 40          # lines one save may carry; a plan has a dozen at most
SCALE_LOW, SCALE_HIGH, SCALE_STEP = 50, 200, 5
NO_PLANS = "Plans can't be saved on this site yet. The treasurer has to switch the feature on first."
_FIELD = re.compile(r"^(purpose|amount|note|remove)-(\d{1,3})$")
_AMOUNT = re.compile(r"^\d{1,9}(\.\d{1,2})?$")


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
    current = default_semester(bundle.transactions, bundle.terms)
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


def _scale(asked: str | None) -> int:
    """The slider's percent: one of its own steps, or 100."""
    text = asked or ""
    if text.isascii() and text.isdigit() and len(text) <= 3:
        value = int(text)
        if SCALE_LOW <= value <= SCALE_HIGH and value % SCALE_STEP == 0:
            return value
    return 100


def _address(view: str, scale: int = 100, *, basis: str = "", anchor: str = "") -> str:
    # The view is always named: which one a bare address opens on depends on the date (_opens_on).
    query = {"view": "next" if view == "next" else "this"}
    if view == "next" and scale != 100:
        query["scale"] = scale
    if basis:
        query["basis"] = basis
    return ROUTE + (f"?{urlencode(query)}" if query else "") + (f"#{anchor}" if anchor else "")


def _whole(amount: float | None) -> str:
    # Whole dollars, so four tiles side by side don't cut figures off.
    if amount is None:
        return "—"
    return f"{'-' if amount < 0 else ''}${abs(amount):,.0f}"


def _position(s: Setting, semester: str) -> dict:
    summary = budget_domain.budget_vs_actual(s.bundle.transactions, s.bundle.budgets, s.bundle.terms, semester)
    return vp_metrics.rollup(summary, s.line_names)


def _spent_in(s: Setting, semester: str) -> pd.DataFrame:
    window = date_range_for_semester(s.bundle.terms, semester)
    if window is None:
        return pd.DataFrame(columns=["Purpose", "Amount"])
    return plan.spending_by_purpose(s.charges, window[0], window[1])


# --- The projection and the events summary -------------------------------------------------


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


def _projection(s: Setting, budget: float, spent: float, planned: pd.DataFrame, semester: str) -> dict:
    """Spent (reported) + planned events still ahead (estimate) = projected; the rest is room for extras."""
    today = date.today()
    figures = event_ideas.projection(budget, spent, planned, today=today)
    room = figures["room"]
    out: dict = {
        "tiles": [
            {"label": "Budget", "value": _whole(budget), "tone": ""},
            {"label": "Spent so far", "value": _whole(spent), "tone": ""},
            {"label": "Planned events ahead", "value": _whole(figures["ahead"]), "tone": ""},
            {"label": "Over the budget" if room is not None and room < 0 else "Room for extras",
             "value": _whole(abs(room) if room is not None else None),
             "tone": {"over": "over", "tight": "warn", "room": "ok"}.get(figures["status"], "")},
        ],
        "none": None, "bar": None, "over": None, "line": None, "notes": "",
    }
    if not budget:
        out["none"] = f"{s.title} has no budget for {semester}, so there's nothing to project against."
        return out

    ahead = figures["ahead"]
    scale = max(float(budget), spent + ahead, 0.01)
    out["bar"] = {
        "spent": max(spent, 0) / scale * 100, "ahead": max(ahead, 0) / scale * 100,
        "mark": float(budget) / scale * 100 if spent + ahead > budget > 0 else None,
        "committee": s.committee_id,
        "key": [("spent", "Spent (reported)", _whole(spent)), ("ahead", "Planned events ahead (estimate)", _whole(ahead)),
                ("room", "Room for extras", _whole(max(float(budget) - spent - ahead, 0.0)))],
    }
    count = figures["ahead_count"]
    events_word = f"{count} planned event{'s' if count != 1 else ''}"
    if figures["status"] == "over":
        out["over"] = (f"What's been spent plus your {events_word} comes to {_whole(figures['projected'])}, "
                       f"{_whole(-room)} over {s.title}'s budget. Trim an event or its estimate, or talk to the treasurer.")
    else:
        tail = ""
        extra = _usual_extra(s, today)
        if extra and extra[1] > 0 and room >= extra[1]:
            fits = int(room // extra[1])
            tail = f": room for about {fits} more {extra[0].lower()}{'s' if fits != 1 else ''} at your usual {_whole(extra[1])}"
        tail += "."
        if figures["status"] == "tight":
            tail += " That's under a tenth of the budget, so keep spontaneous spending small."
        out["line"] = {
            "lead": f"If your {events_word} cost what you estimated, {s.title} ends {semester} having spent "
                    f"about {_whole(figures['projected'])}, leaving ",
            "bold": f"{_whole(room)} for extras", "tail": tail,
        }
    out["notes"] = ("Spent is what the bank has reported. Planned events are only your estimates, and an event "
                    "drops out of them once its date passes, because its real cost is in Spent by then.")
    if figures["passed_count"]:
        out["notes"] += f" {figures['passed_count']} planned event(s) have passed and no longer count."
    return out


def _events(identity: Identity, s: Setting, semester: str, planned: pd.DataFrame | None, estimate: float | None = None) -> dict:
    """The read-only summary of the events planned on Events > Plan, and their cost."""
    out: dict = {"stored": planned is not None, "rows": [], "none": None, "lead": None, "tail": "",
                 "planner": nav.way_to(identity, "events", "/events/plan")}
    if planned is None:
        return out
    if planned.empty:
        out["none"] = f"No events planned for {semester} yet. The planner suggests them from what {s.title} did before."
        return out
    total = float(pd.to_numeric(planned["estimated_cost"], errors="coerce").sum())
    out["lead"] = f"{len(planned)} event{'s' if len(planned) != 1 else ''} planned"
    out["tail"] = f", about {format_currency(total)}"
    if estimate:
        left = estimate - total
        out["tail"] += (f", leaving {format_currency(left)} of the rough {format_currency(estimate)} estimate for extras"
                        if left >= 0 else f", {format_currency(-left)} more than the rough {format_currency(estimate)} estimate")
    out["tail"] += "."
    days = pd.to_datetime(planned["event_date"], errors="coerce")
    shown = planned.assign(_day=days).sort_values("_day", na_position="last")
    for record in shown.to_dict("records"):
        day, people = record["_day"], pd.to_numeric(record.get("expected_attendance"), errors="coerce")
        cost = pd.to_numeric(record.get("estimated_cost"), errors="coerce")
        out["rows"].append({
            "date": "" if pd.isna(day) else f"{day:%a} {day:%b} {day.day}",
            "event": "" if pd.isna(record.get("title")) else str(record["title"]),
            "people": "" if pd.isna(people) else f"{int(people)}",
            "cost": None if pd.isna(cost) else float(cost),
        })
    return out


# --- The category plan --------------------------------------------------------------------


def _editor(saved: pd.DataFrame, sheet: pd.DataFrame, compare: str, typed: list[dict] | None) -> dict:
    """
    The budget sheet as a form: Category and Planned are typed; `compare` (this
    term's Spent, or what the same season cost last time) and Left fill in.
    After a refused save the rows are the ones that were typed.
    """
    notes = dict(zip(saved["purpose"], saved["note"])) if not saved.empty else {}
    other = dict(zip(sheet["Category"], sheet[compare])) if not sheet.empty else {}
    if typed is None:
        rows = [{
            "purpose": str(r["Category"]), "amount": f"{float(r['Planned']):.2f}", "remove": False,
            "note": "" if pd.isna(notes.get(r["Category"])) else str(notes.get(r["Category"])),
            "left": float(r["Planned"]) - float(r[compare]),
        } for r in sheet.to_dict("records")]
        rows += [{"purpose": "", "amount": "", "note": "", "remove": False, "left": None} for _ in range(BLANK_ROWS)]
    else:
        rows = [{**row, "left": None} for row in typed]
    for row in rows:
        row["compare"] = float(other[row["purpose"]]) if row["purpose"] in other else None
    customs = plan.custom_categories(saved)
    total = None
    if typed is None and not sheet.empty:
        planned, against = float(sheet["Planned"].sum()), float(sheet[compare].sum())
        total = {"planned": planned, "compare": against, "left": planned - against}
    return {
        "rows": rows, "compare": compare, "with_left": compare == "Spent", "total": total,
        "options": [*PURPOSES, *customs], "customs": bool(customs) and compare == "Spent",
        "most_note": plan.MAX_NOTE_LENGTH, "most_name": plan.MAX_CATEGORY_LENGTH, "next_row": len(rows),
        "most_rows": MOST_ROWS,
    }


def _charts(sheet: pd.DataFrame, compare: str, label: str) -> dict | None:
    if sheet.empty:
        return None
    return {
        "bars_title": f"Planned vs {label.lower()}",
        # Only this term's real spending can be "over plan"; last season's can't.
        "bars": draw.draw(lambda t: plan_charts.plan_vs_actual(sheet, actual=compare, actual_label=label, flag_over=compare == "Spent")),
        "donut": draw.draw(lambda t: plan_charts.plan_donut(plan.donut_slices(sheet))),
    }


def _bases(s: Setting, view: str) -> dict[str, str]:
    """The earlier semesters a plan can be filled in from, by the label the page gives each."""
    earlier = [n for n in s.semesters if n != s.current and s.semesters.index(n) < s.semesters.index(s.current)]
    if view == "this":
        last = earlier[-1] if earlier else None
        same = next((n for n in reversed(earlier) if plan.season_of(n) == plan.season_of(s.current)), None)
        return {f"Last semester ({n})" if n == last else f"Last {plan.season_of(n)} ({n})": n
                for n in dict.fromkeys(filter(None, [last, same]))}
    season = plan.season_of(s.upcoming)
    last_same = _last_same_season(s)
    return {f"Last semester ({n})" if n == s.current else f"Last {season} ({n})": n
            for n in dict.fromkeys(filter(None, [s.current, last_same]))}


def _season_history(s: Setting) -> pd.DataFrame:
    """Term | Budget | Spent for the earlier terms of next semester's season."""
    season = plan.season_of(s.upcoming)
    spent_by, budget_by = {}, {}
    for name in s.semesters:
        if plan.season_of(name) == season:
            figures = _position(s, name)
            spent_by[name], budget_by[name] = figures["spent"], figures["budget"]
    return plan.season_history(s.semesters, spent_by, budget_by, s.upcoming)


def _last_same_season(s: Setting) -> str | None:
    history = _season_history(s)
    return None if history.empty else str(history["Term"].iloc[-1])


def _fill(s: Setting, view: str, scale: int, asked: str, ticked: set[str] | None) -> dict | None:
    """ "Fill in from past spending": the semester it would copy, and what each category would be set to."""
    bases = _bases(s, view)
    if not bases:
        return None
    chosen = asked if asked in bases.values() else next(iter(bases.values()))
    by_purpose = _spent_in(s, chosen)
    rows = [{"category": str(r.Purpose), "spent": float(r.Amount), "plan": plan.round_up(float(r.Amount)),
             "ticked": ticked is None or str(r.Purpose) in ticked} for r in by_purpose.itertuples(index=False)]
    return {
        "bases": [{"label": label, "semester": name, "current": name == chosen,
                   "href": _address(view, scale, basis=name, anchor="fill")} for label, name in bases.items()],
        "past": chosen, "rows": rows, "total": sum(row["plan"] for row in rows),
        "none": f"{s.title} has no spending recorded in {chosen}, so there's nothing to copy." if not rows else None,
        "says": f"What {s.title} spent in {chosen}, by category, rounded up to $5. Using it sets those categories' "
                "planned amounts and keeps the rest of your plan.",
    }


# --- The page ------------------------------------------------------------------------------


def _page(request: Request, identity: Identity, committee: int | None, *, view: str, scale: int = 100,
          basis: str = "", failed: dict | None = None, code: int = 200):
    """
    The page. `failed` is a refused save: {"form": lines|fill|request, "problems": [...],
    and what was typed}, shown at its own form with everything else as it is stored.
    """
    s = _setting(identity, committee)
    if isinstance(s, str):
        return render.page(request, "my_plan.html", {"state": s}, status=code)
    view = view or _opens_on(s)
    failed = failed or {}
    context: dict = {
        "state": "plan", "title": s.title, "view": view, "scale": scale, "failed": failed,
        "views": [{"label": f"This semester · {s.current}", "href": _address("this"), "current": view == "this"},
                  {"label": f"Next semester · {s.upcoming or '?'}", "href": _address("next"), "current": view == "next"}],
        "nudge": nudge(identity, s.committee_id, s.bundle.transactions),
        "plotly_src": draw.PLOTLY_SRC, "b": None,
    }
    build = _next if view == "next" else _this
    if failed:
        # A refused save is shown with what was typed, which is nobody else's and is never kept.
        context["b"] = build(identity, s, scale, basis, failed)
    else:
        # Two charts and a term's history, the same until the data changes: kept by whose page it is and
        # the three things in its address (`memo`). The role is in the key for the link to Events > Plan.
        context["b"] = memo.kept(("my-plan.body", identity.role, identity.committee_id, s.committee_id, view, scale, basis),
                                 lambda: build(identity, s, scale, basis, failed))
    return render.page(request, "my_plan.html", context, status=code)


def _this(identity: Identity, s: Setting, scale: int, basis: str, failed: dict) -> dict:
    saved = _or_none(repo.load_plan_lines, s.own, s.current)
    if saved is None:
        return {"unstored": NO_PLANS}
    sheet = plan.budget_sheet(saved, _spent_in(s, s.current))
    position = _position(s, s.current)
    totals = plan.sheet_totals(sheet, position["budget"])
    planned = _or_none(repo.load_planned_events, s.own, s.current)

    fit = None
    if totals["status"] == "over":
        fit = ("warn", f"The category plan is {format_currency(-totals['unplanned'])} more than {s.title}'s budget. "
                       "Trim it, or talk to the treasurer.")
    elif totals["status"] == "tight":
        fit = ("caption", f"Tight: {format_currency(totals['unplanned'])} of the budget is left unplanned by category.")
    elif totals["status"] == "fits" and totals["planned"]:
        fit = ("caption", f"The category plan fits, with {format_currency(totals['unplanned'])} of the budget not given to a category.")
    return {
        "semester": s.current,
        "projection": _projection(s, position["budget"], float(position["spent"]),
                                  planned if planned is not None else pd.DataFrame(), s.current),
        "events": _events(identity, s, s.current, planned),
        "fit": fit,
        "editor": _editor(saved, sheet, "Spent", failed.get("rows") if failed.get("form") == "lines" else None),
        "charts": _charts(sheet, "Spent", "Spent"),
        "fill": _fill(s, "this", scale, failed.get("basis") or basis, failed.get("ticked") if failed.get("form") == "fill" else None),
        "fill_open": bool(basis) or failed.get("form") == "fill",
    }


def _next(identity: Identity, s: Setting, scale: int, basis: str, failed: dict) -> dict:
    if s.upcoming is None:
        return {"unnamed": f"'{s.current}' isn't named like 'Fall 2026'."}
    season = plan.season_of(s.upcoming)
    history = _season_history(s)
    guess = plan.suggestion(history)
    last_same = None if history.empty else str(history["Term"].iloc[-1])
    estimate = plan.scaled_estimate(guess["typical"], scale) if guess else 0.0
    out: dict = {
        "semester": s.upcoming, "season": season,
        "history": [{"term": r["Term"], "budget": float(r["Budget"]), "spent": float(r["Spent"])} for r in history.to_dict("records")],
        "guess": None if guess is None else {
            "says": f"A typical {season} cost {format_currency(guess['typical'])} (lowest {format_currency(guess['low'])}, "
                    f"highest {format_currency(guess['high'])}, across {guess['terms']} term(s)).",
            "estimate": f"Rough estimate of what {s.upcoming} will cost: {format_currency(estimate)}. This is a forecast "
                        "of spending, not a budget; the treasurer sets the budget, and Events → Plan plans against it.",
            "low": SCALE_LOW, "high": SCALE_HIGH, "step": SCALE_STEP,
        },
    }
    saved = _or_none(repo.load_plan_lines, s.own, s.upcoming)
    if saved is None:
        return out | {"unstored": NO_PLANS}

    compare = f"Last {season}" if last_same else "Last time"
    reference = _spent_in(s, last_same) if last_same else pd.DataFrame(columns=["Purpose", "Amount"])
    sheet = plan.budget_sheet(saved, reference).rename(columns={"Spent": compare})
    planned_next = float(sheet["Planned"].sum()) if not sheet.empty else 0.0

    requests = _or_none(repo.load_budget_requests, s.own, s.upcoming)
    request_box = None
    if requests is not None:
        sent = None if requests.empty else requests.iloc[0]
        when = None if sent is None else pd.to_datetime(sent["requested_at"], errors="coerce")
        typed = failed if failed.get("form") == "request" else {}
        request_box = {
            "sent": None if sent is None else (
                f"Sent {'' if pd.isna(when) else when.strftime('%b %d, %Y') + ' '}"
                f"for {format_currency(float(sent['amount']))}: {sent['reason']}"),
            "amount": typed.get("amount", f"{float(sent['amount']) if sent is not None else plan.default_request(planned_next, estimate):.2f}"),
            "reason": typed.get("reason", "" if sent is None else str(sent["reason"])),
            "label": "Update request" if sent is not None else "Send to the treasurer",
            "most": plan.MAX_REASON_LENGTH, "least": plan.MIN_REASON_LENGTH,
        }
    return out | {
        "events": _events(identity, s, s.upcoming, _or_none(repo.load_planned_events, s.own, s.upcoming), estimate or None),
        "so_far": f"Planned so far: {format_currency(planned_next)}." if planned_next else None,
        "editor": _editor(saved, sheet, compare, failed.get("rows") if failed.get("form") == "lines" else None),
        "charts": _charts(sheet, compare, compare),
        "fill": _fill(s, "next", scale, failed.get("basis") or basis, failed.get("ticked") if failed.get("form") == "fill" else None),
        "fill_open": bool(basis) or failed.get("form") == "fill",
        "request": request_box, "requests_stored": requests is not None,
    }


@router.get(ROUTE)
def my_plan(request: Request, committee: int | None = Query(None), identity: Identity = Depends(_gate)):
    p = request.query_params
    asked = p.get("view")
    return _page(request, identity, committee, view=asked if asked in ("this", "next") else "", scale=_scale(p.get("scale")),
                 basis=p.get("basis", "")[:40])


# --- Saving --------------------------------------------------------------------------------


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


def _money(raw: str) -> float | None:
    """An amount as typed ("$1,250.50"), or None when it is not a plain amount of dollars and cents."""
    text = raw.replace("$", "").replace(",", "").strip()
    return float(text) if text.isascii() and _AMOUNT.match(text) else None


def _ready(identity: Identity, committee: int | None, view: str) -> tuple[Setting, str]:
    """The setting and the semester a save is for, or a refusal when there is nothing to save to."""
    s = _setting(identity, committee)
    if isinstance(s, str):
        raise who.Refused("There is no plan to save to yet.",
                          "No committee is assigned to your account." if s == "unassigned" else "No terms are defined yet.", status=409)
    semester = s.semester(view)
    if semester is None:
        raise who.Refused("Can't tell which semester comes next.", f"'{s.current}' isn't named like 'Fall 2026'.", status=409)
    return s, semester


def _store(request: Request, identity: Identity, committee: int | None, s: Setting, *, view: str, scale: int,
           semester: str, lines: list[dict], message: str, failed: dict):
    """Replace the semester's plan with `lines`, then go back to the page; or show why it was not saved."""
    result = repo.replace_plan_lines(_target(identity), semester, lines, s.own, identity.email)
    if result.error:
        refused = result.error == repo.READ_ONLY_MESSAGE or "your own committee" in result.error
        return _page(request, identity, committee, view=view, scale=scale, code=403 if refused else 502,
                     failed=failed | {"problems": [result.error]})
    data.forget()
    render.flash(request, "good", message)
    return RedirectResponse(_address(view, scale, anchor="plan"), status_code=303)


def read_lines(form: FormData) -> tuple[list[dict], list[str], list[dict]]:
    """
    (lines ready to save, problems, the rows as typed) from the plan form.

    A row ticked Remove is dropped. A row with no planned amount, or $0, is a
    category the VP isn't planning (one that only has spending, or the empty rows
    at the bottom): it isn't saved, and isn't an error. Row numbers in a problem
    are the rows as the page shows them.
    """
    indexes = sorted({int(m.group(2)) for name in form.keys() if (m := _FIELD.match(name))})
    if len(indexes) > MOST_ROWS:
        raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400)
    typed = [{"purpose": " ".join(_said(form, f"purpose-{i}").split()), "amount": _said(form, f"amount-{i}"),
              "note": _said(form, f"note-{i}"), "remove": f"remove-{i}" in form} for i in indexes]
    blank = {"purpose": None, "amount": None, "note": None}
    records, problems = [], []
    for position, row in enumerate(typed, start=1):
        if row["remove"] or not row["amount"]:
            records.append(blank)
            continue
        amount = _money(row["amount"])
        if amount is None:
            problems.append(f"{row['purpose'] or f'Row {position}'}: enter the planned amount as a number, such as 150 or 150.00.")
            records.append(blank)
        elif amount == 0:
            records.append(blank)
        else:
            records.append({"purpose": row["purpose"] or None, "amount": amount, "note": row["note"] or None})
    lines, more = plan.clean_lines(records)
    return lines, problems + more, typed


@router.post(ROUTE + "/lines")
def save_lines(request: Request, form: FormData = Depends(_form(MOST_ROWS * 4 + 4)), committee: int | None = Query(None),
               identity: Identity = Depends(_gate)):
    view, scale = _view(_said(form, "view")), _scale(_said(form, "scale"))
    s, semester = _ready(identity, committee, view)
    lines, problems, typed = read_lines(form)
    failed = {"form": "lines", "rows": typed}
    if problems:
        return _page(request, identity, committee, view=view, scale=scale, code=422, failed=failed | {"problems": problems})
    total = sum(line["amount"] for line in lines)
    return _store(
        request, identity, committee, s, view=view, scale=scale, semester=semester, lines=lines, failed=failed,
        message=f"Saved {len(lines)} categor{'y' if len(lines) == 1 else 'ies'} ({format_currency(total)}) for {semester}.",
    )


@router.post(ROUTE + "/fill")
def fill_from_history(request: Request, form: FormData = Depends(_form(len(PURPOSES) + 8)), committee: int | None = Query(None),
                      identity: Identity = Depends(_gate)):
    view, scale = _view(_said(form, "view")), _scale(_said(form, "scale"))
    s, semester = _ready(identity, committee, view)
    past = _said(form, "basis")
    ticked = {value for value in form.getlist("use") if isinstance(value, str)}
    failed = {"form": "fill", "basis": past, "ticked": ticked}

    def refused(why: str, status: int = 422):
        return _page(request, identity, committee, view=view, scale=scale, code=status, failed=failed | {"problems": [why]})

    if past not in _bases(s, view).values():
        return refused("Choose which semester to copy from.")
    saved = _or_none(repo.load_plan_lines, s.own, semester)
    if saved is None:
        return refused(NO_PLANS, 409)
    by_purpose = _spent_in(s, past)
    if by_purpose.empty:
        return refused(f"{s.title} has no spending recorded in {past}, so there's nothing to copy.")
    picked = by_purpose[by_purpose["Purpose"].isin(ticked)]
    if picked.empty:
        return refused("Tick at least one category to fill in.")
    existing, _ = plan.clean_lines(saved) if not saved.empty else ([], [])
    lines = plan.merge_lines(existing, plan.lines_from_history(picked))
    what = ("all categories" if len(picked) == len(by_purpose)
            else str(picked["Purpose"].iloc[0]) if len(picked) == 1 else f"{len(picked)} categories")
    return _store(request, identity, committee, s, view=view, scale=scale, semester=semester, lines=lines, failed=failed,
                  message=f"Filled in {what} from {past}. Change any you like.")


@router.post(ROUTE + "/request")
def send_request(request: Request, form: FormData = Depends(_form(6)), committee: int | None = Query(None),
                 identity: Identity = Depends(_gate)):
    scale = _scale(_said(form, "scale"))
    s, semester = _ready(identity, committee, "next")
    typed = {"form": "request", "amount": _said(form, "amount"), "reason": _said(form, "reason")}

    def refused(why: str, status: int = 422):
        return _page(request, identity, committee, view="next", scale=scale, code=status, failed=typed | {"problems": [why]})

    if _or_none(repo.load_budget_requests, s.own, semester) is None:
        return refused("Budget requests can't be sent from this site yet.", 409)
    amount = _money(typed["amount"])
    if typed["amount"] and amount is None:
        return refused("Enter the amount as a number, such as 2500 or 2500.00.")
    value, text, problem = plan.clean_request(amount, typed["reason"])
    if problem:
        return refused(problem)
    result = repo.save_budget_request(_target(identity), semester, value, text, s.own, identity.email)
    if result.error:
        own = result.error == repo.READ_ONLY_MESSAGE or "your own committee" in result.error
        return refused(result.error, 403 if own else 502)
    data.forget()
    render.flash(request, "good", f"Budget request for {semester} sent to the treasurer.")
    return RedirectResponse(_address("next", scale, anchor="request"), status_code=303)
