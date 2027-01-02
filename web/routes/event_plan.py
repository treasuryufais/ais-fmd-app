"""
Events > Plan (`ais_fmd/views/EventPlan.py`): a committee's next semester, planned
from what it did before.

  GET  /events/plan              ?semester=Spring 2027 &committee=<id> &month=2027-02
                                 &span=semester      the whole semester, week by week (no month)
                                 &span=week &week=2027-02-07   one week (Sunday to Saturday), named by any day in it
                                 &suggest=1          draw the suggestions on the calendar (off until asked for)
                                 &budget=<dollars>   a budget to plan against when none is set (never saved)
                                 &open=p:<id>|s:<suggestion>|c:<club event>|new|new:<date>|game:<date>|game:<sport>:<date>|idea:<n>
                                       [&step=delete]   the editor
                                 &addall=1           "Add all that fit", asking first
                                 &as=sheet           the plan as a spreadsheet (`plansheet.py`) in the calendar's place;
                                                     everything around it stays as it is
  POST /events/plan/sheet        save the spreadsheet: every row changed, added or ticked to come off, or nothing
                                 Pressed as "Send to calendar", the ticked ideas go to the calendar in the same save
  POST /events/plan/send         the ticked events of the plan's list go on the calendar, for every VP to see
  POST /events/plan/save         the editor: a new event, a suggestion added with changes, a club calendar event
                                 given costs, or a planned event edited. The cost is one rough figure, or a list
                                 of items that adds itself up (`ais_fmd.domain.plan_costs`)
  POST /events/plan/delete       take a planned event off the plan
  POST /events/plan/move         a planned event, or a suggestion, to another day (a drag, or Alt+arrow)
  POST /events/plan/pick         add suggestions as they stand: one, a kind's dates, or all that fit
  POST /events/plan/skip         stop suggesting these
  POST /events/plan/restore      suggest the skipped ones again
  POST /events/plan/share        the share of the budget planned events should fill
  POST /events/plan/undo         take back the last change
  POST /events/plan/games        the treasurer types the semester's games in
  POST /events/plan/games/fetch  the treasurer fetches them with AI
  POST /events/plan/explain      why a suggestion was made, in a few sentences (AI)

Officers and up open the page (a Member does not, as on Streamlit). Who may change what:

  Treasurer, Admin   any VP committee's plan, and the game schedule
  VP                 their own committee's plan
  President          nothing ("View only")

Every write is checked three times: the role, here; the request against the plan as
this person sees it, built again from the stored rows (`eventplan.open_book`), so a
planned event or a suggestion the page did not offer is refused before anything is
written; and the shared repository, which is told which committee this person may plan
for (their own, for a VP, taken from who they are and never from the request) and
refuses any other.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import date
from urllib.parse import urlsplit

import pandas as pd
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData, QueryParams
from starlette.exceptions import HTTPException as FormRefused

import charts as draw
import data
import eventplan
import gators
import identity as who
import memo
import plancharts
import plansheet
import render
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import event_explain, event_ideas, game_schedule, plan_costs, plan_details
from ais_fmd.domain.money import format_currency

router = APIRouter()
ROUTE = eventplan.ROUTE
_gate = who.planner(ROUTE)

MOST_FIELDS = 400       # "Add all that fit" names every suggestion it was shown; the games form, every row
MOST_GAMES = 40
SPARE_ITEMS = 6         # the editor always sends a few empty cost lines along with the filled ones

_BAD_FORM = who.Refused("That is not a form from this page.", "Nothing was changed.", status=400)
_CHANGED = who.Refused(
    "The plan has changed since you opened it.",
    "Nothing was changed. That event or suggestion is no longer there. Open the page again and try once more.", status=409)
_NO_UNDO = who.Refused("There is nothing to undo.", "Nothing was changed.", status=409)


def _nothing_to_change(identity: Identity) -> who.Refused:
    if identity.read_only:
        return who.Refused("Read-only access.", f"You are signed in as {identity.role.label}, who can see everything and change nothing.")
    return who.Refused("Only the committee's VP and the treasurer edit the plan.", "Nothing was changed.")


# --- The page ------------------------------------------------------------------------------------


def _page(request: Request, identity: Identity, asked: eventplan.Asked, *, typed: dict | None = None,
          problems: tuple[str, ...] = (), explained: dict | None = None, code: int = 200,
          cells: list[dict] | None = None, refused: tuple[str, ...] = ()):
    """The page. `typed` and `problems` are the editor's, refused; `cells` and `refused` are the spreadsheet's."""
    data.backend()
    book = eventplan.open_book(identity, asked, request.session)
    context = {"state": book.state, "scope": book.scope, "plan_title": book.title, "semester": book.semester,
               "semesters": book.semesters, "problems": problems, "explained": explained or {}}
    if book.state in ("unassigned", "cannot-save"):
        return render.page(request, "event_plan.html", context, status=code)
    if book.state == "no-window":
        context["committees"] = [] if book.scope.scoped else [{"id": c, "name": n} for c, n in eventplan.committees().items()]
        context["asked"] = book.asked
        return render.page(request, "event_plan.html", context, status=code)
    seen = eventplan.view(book, typed)
    undo = eventplan.undo_for(request.session, book.owner) if book.scope.can_edit else None
    context |= {"v": seen, "asked": seen["asked"], "committees": seen["committees"], "here": seen["here"],
                "closed": seen["closed"], "undo": undo["label"] if undo else "", "plotly_src": draw.PLOTLY_SRC}
    rows = plansheet.rows_of(book.planned)
    drawn = hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest()
    # The same under either view, and the same until the plan, the data or the day changes.
    context["charts"] = memo.kept(("plan.charts", book.committee_id, book.semester, book.today, drawn),
                                  lambda: plancharts.charts(book.charges, rows, book.window, book.semester))
    context["past"] = plancharts.past(book.semester, book.terms, book.position)
    if seen["asked"].sheet:
        context["sheet"] = plansheet.sheet(
            rows, book.window, lambda ref: seen["asked"].href(open=ref, step="", addall=False), book.today, book.opens,
            typed=cells, problems=refused, can_edit=book.scope.can_edit, listed=seen["plan"])
    return render.page(request, "event_plan.html", context, status=code)


@router.get(ROUTE)
def plan(request: Request, identity: Identity = Depends(_gate)):
    if "sports" in request.query_params:        # a sport switched on or off: remembered from here on
        request.session[eventplan.SPORTS_KEY] = ",".join(gators.picked(request.query_params["sports"]))
    return _page(request, identity, eventplan.read(request.query_params, identity))


# --- Forms ---------------------------------------------------------------------------------------


async def _form(request: Request, most: int = MOST_FIELDS) -> FormData:
    try:
        return await request.form(max_files=0, max_fields=most)
    except FormRefused:
        raise _BAD_FORM from None


def _asked(form: FormData, identity: Identity) -> eventplan.Asked:
    """Where the form was sent from. Only this page's own address is read from `back`, as a visit would read it."""
    parts = urlsplit(str(form.get("back") or ""))
    own = not parts.scheme and not parts.netloc and parts.path == ROUTE
    return eventplan.read(QueryParams(parts.query), identity) if own else eventplan.Asked()


def _seen(request: Request, form: FormData, identity: Identity) -> eventplan.Book:
    """The plan the form was sent from, as this person sees it now."""
    data.backend()
    book = eventplan.open_book(identity, _asked(form, identity), request.session)
    if book.state != "plan":
        raise _CHANGED
    return book


def _editing(request: Request, form: FormData, identity: Identity) -> eventplan.Book:
    """The same, for someone about to change the plan."""
    if not eventplan.scope_of(identity).can_edit:
        raise _nothing_to_change(identity)
    return _seen(request, form, identity)


def _settle(result) -> None:
    """Stop when the repository refused or failed; otherwise drop the cached reads."""
    error = getattr(result, "error", None)
    if error:
        refused = error == repo.READ_ONLY_MESSAGE or "your own committee" in error or "not in your committee" in error
        raise who.Refused("That could not be changed." if refused else "The plan could not be saved.",
                          f"Nothing was changed. {error}", status=403 if refused else 502)
    data.forget()


def _back(book: eventplan.Book, *, focus: str = "", day: date | None = None, anchor: str = "") -> RedirectResponse:
    asked = dataclasses.replace(book.asked, open="", step="", addall=False)
    if day is not None:
        # The month, or the week, that now holds what changed.
        asked = dataclasses.replace(asked, month=(day.year, day.month), week=eventplan.week_start(day))
    mark = f"#ev-{focus}" if focus else (f"#{anchor}" if anchor else "")
    return RedirectResponse(asked.href() + mark, status_code=303)


def _keys(form: FormData, book: eventplan.Book) -> list:
    """The suggestions a form names, each one still on the page."""
    named = [str(k) for k in form.getlist("key")]
    if not named or len(set(named)) != len(named):
        raise _BAD_FORM
    recs = [book.by_wk.get(k) for k in named]
    if any(r is None for r in recs):
        raise _CHANGED
    return recs


def _day(raw: object) -> date:
    try:
        return date.fromisoformat(str(raw or "").strip())
    except ValueError:
        raise _BAD_FORM from None


def _outside(book: eventplan.Book) -> str:
    return f"That day isn't in {book.semester} ({eventplan.fmt(book.window[0])} to {eventplan.fmt(book.window[1])})."


def _snapshot(row: dict) -> dict:
    snap = {k: row.get(k) for k in eventplan.ROW_FIELDS}
    if snap.get("event_date") is not None:
        snap["event_date"] = str(snap["event_date"])[:10]
    return {k: (v.item() if hasattr(v, "item") else v) for k, v in snap.items()}


def _undo_note(kept: bool) -> str:
    return "" if kept else " (Too big a change to undo from here.)"


# --- The editor ----------------------------------------------------------------------------------


def _items(form: FormData) -> tuple[list[dict], list[dict], bool]:
    """The cost lines as typed (to show again), the same lines read, and whether every one could be read."""
    names, eaches, counts = form.getlist("item_name"), form.getlist("item_each"), form.getlist("item_count")
    if not (len(names) == len(eaches) == len(counts)) or len(names) > plan_costs.MAX_ITEMS + SPARE_ITEMS:
        raise _BAD_FORM
    typed, read, fine = [], [], True
    for name, each, count in zip(names, eaches, counts):
        name, each, count = " ".join(str(name or "").split()), str(each or "").strip(), str(count or "").strip()
        if not name and not each:
            continue                    # an empty line: one of the spare rows, or one cleared to take it off
        typed.append({"name": name, "each": each, "count": count})
        price = eventplan._amount(each or "0", plan_costs.MAX_EACH)  # noqa: SLF001
        many = eventplan._whole_number(count or "1")  # noqa: SLF001
        if len(name) > plan_costs.MAX_NAME or price is None or many is None or many > plan_costs.MAX_COUNT:
            fine = False
            continue
        read.append({"name": name, "each": price, "count": many})
    if len(read) > plan_costs.MAX_ITEMS:
        fine = False
    return typed, plan_costs.clean_items(read), fine


def _changed_since(row: dict, identity: Identity) -> str:
    """What the event in the editor says now, when it is not what the editor was opened on."""
    day = pd.to_datetime(row.get("event_date"), errors="coerce")
    now = [str(row["title"]), eventplan.fmt(day.date()) if pd.notna(day) else "no date",
           format_currency(float(row.get("estimated_cost") or 0))]
    return (f"Not saved yet. {eventplan.by_other(row, identity.email) or 'You'} changed this event after you opened it. "
            f"It now says {', '.join(now)}. What you typed is still below. Save again to use it.")


@router.post(ROUTE + "/save")
async def save(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    ref = str(form.get("ref") or "")
    asked = eventplan.read(QueryParams({"open": ref}), identity)
    if not asked.open:
        raise _BAD_FORM
    book.asked = dataclasses.replace(book.asked, open=asked.open, step="")
    mode, row, rec, club, game = eventplan.target(book, asked.open)
    if ((mode == "planned" and row is None) or (mode == "suggested" and rec is None) or (mode == "club" and club is None)
            or (mode == "game" and game is None)):
        raise _CHANGED

    typed = {k: str(form.get(k) or "") for k in ("title", "day", "start", "end", "place", "people", "rough", "note")}
    typed["items"], items, items_ok = _items(form)
    details: dict = {}
    if "stage" in form:                 # a page left open from before these fields sends none of them, and what is stored stays
        typed |= {"owner": " ".join(str(form.get("owner") or "").split()), "stage": str(form.get("stage")),
                  **{k: "1" if form.get(k) else "" for k in ("room", "marketing")}}
        if typed["stage"] not in plan_details.STAGES:
            raise _BAD_FORM
        details = {"owner": typed["owner"], "stage": typed["stage"], "room_requested": bool(typed["room"]),
                   "marketing_requested": bool(typed["marketing"])}
    problems: list[str] = []
    start, start_ok = eventplan.clock(typed["start"])
    end, end_ok = eventplan.clock(typed["end"])
    if not (start_ok and end_ok):
        problems.append("Times need to look like 6:30 PM or 18:30, or be left empty.")
    people = eventplan._whole_number(typed["people"] or "0")  # noqa: SLF001
    if people is None or people > eventplan.MOST_PEOPLE:
        problems.append(f"People expected has to be a whole number from 0 to {eventplan.MOST_PEOPLE:,}.")
    if not items_ok:
        problems.append(f"Each item needs a name under {plan_costs.MAX_NAME} characters, a price from $0 to "
                        f"${plan_costs.MAX_EACH:,.0f} and a whole number for how many (up to {plan_costs.MAX_COUNT:,}). "
                        f"A list holds {plan_costs.MAX_ITEMS} items.")
    # With items, their total is the cost and the rough figure is not read, as on the page.
    rough = 0.0 if items else eventplan._amount(typed["rough"] or "0", event_ideas.MAX_COST)  # noqa: SLF001
    if rough is None:
        problems.append(f"Cost has to be between $0 and ${event_ideas.MAX_COST:,.0f}.")
    try:
        day = date.fromisoformat(typed["day"].strip())
    except ValueError:
        day = None
        problems.append("Pick a date for the event.")
    if len(typed["place"].strip()) > eventplan.MOST_PLACE:
        problems.append(f"Keep the location under {eventplan.MOST_PLACE} characters.")
    if len(typed.get("owner", "")) > plan_details.MAX_OWNER:
        problems.append(f"Keep the owner under {plan_details.MAX_OWNER} characters.")
    if len(typed["note"]) > event_ideas.MAX_NOTE * 2:
        problems.append(f"Keep the note under {event_ideas.MAX_NOTE} characters.")
    cleaned: list[dict] = []
    total = 0.0
    if not problems:
        total = plan_costs.estimate(items, rough)
        kind = (row.get("kind") if row else (rec.kind if rec else None)) or event_ideas.event_kind(typed["title"])[0]
        frame = pd.DataFrame([{
            "title": typed["title"], "event_date": day, "estimated_cost": total, "expected_attendance": people,
            "note": typed["note"], "kind": kind,
        }])
        cleaned, found = event_ideas.clean_planned_events(frame, book.window, book.semester)
        problems = list(dict.fromkeys(found)) if found else ([] if cleaned else ["Every event needs a name."])
    if problems:
        return _page(request, identity, book.asked, typed=typed, problems=tuple(problems), code=422)

    if "seen" in form and str(form.get("seen")) != eventplan.stamp(row):
        # Two VPs may have the same event open. Shown again with the plan's own stamp, so a second save is meant.
        return _page(request, identity, book.asked, typed=typed, problems=(_changed_since(row, identity),), code=409)

    values = {**cleaned[0], "start_time": start, "end_time": end, "location": typed["place"].strip() or None,
              "cost_items": items, "fixed_cost": total, "per_head_cost": 0.0, **details}
    if row is not None:
        values["planned_event_id"] = int(row["planned_event_id"])
    elif rec is not None:
        values = {**rec.as_planned_event(), **values}
    else:
        values["source"] = "manual"
        # What the plan row was made from, so the calendar shows one chip for it and a second save edits it.
        values["suggestion_key"] = (plan_costs.club_key(int(club["event_id"])) if club is not None
                                    else asked.open if game is not None else None)
    result, new_id = repo.save_planned_event(book.committee_id, book.semester, values, book.allowed, identity.email)
    _settle(result)
    name = cleaned[0]["title"]
    if row is not None:
        kept = eventplan.keep_undo(
            request.session, book.owner, "revert", f"edited {row['title']}", pid=int(row["planned_event_id"]),
            # Of who and how far along, only what changed: the whole has to fit in a cookie.
            fields={k: v for k, v in _snapshot(row).items() if k not in ("source", "suggestion_key", "kind")
                    and (k not in plan_details.FIELDS or (k in details and v != details[k]))})
    else:
        key = eventplan.wk(rec.key) if rec is not None else ""
        edit = {key: book.edits[key]} if key in book.edits else {}
        kept = eventplan.keep_undo(request.session, book.owner, "added", f"added {name}", pids=[int(new_id)], edits=edit)
        if rec is not None:
            eventplan.keep_edits(request.session, book.owner, {k: v for k, v in book.edits.items() if k != key})
    render.flash(request, "good", f"{'Saved' if row is not None else 'Added'} {name}."
                 f"{' Other VPs can see it in Events.' if details.get('stage') in plan_details.SENT else ''}{_undo_note(kept)}")
    return _back(book, focus=f"p:{int(new_id)}", day=day)


@router.post(ROUTE + "/sheet")
async def save_sheet(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request, plansheet.MOST_FIELDS)
    typed = plansheet.read(form)
    book = _editing(request, form, identity)
    if _asked(form, identity).semester != book.semester:
        raise _CHANGED                  # its semester is over, or was never one to plan: never save it into another
    book.asked = dataclasses.replace(book.asked, sheet=True, open="", step="", addall=False)
    rows = plansheet.rows_of(book.planned)
    stored = {r["id"]: r for r in rows}
    sending = form.get("send") == "1"
    if sending:
        plansheet.send(typed)
    # Only a row of this committee's own plan for this semester keeps its number. Any other is a new event.
    typed, unclear = plansheet.together(typed, stored, identity.email)
    saves, problems, gone = ([], [], []) if unclear else plansheet.checked(typed, stored, book.window, book.semester)
    if unclear or problems:
        return _page(request, identity, book.asked, cells=plansheet.again(typed, rows), refused=tuple(unclear or problems),
                     code=409 if unclear else 422)
    if not saves and not gone:
        render.flash(request, "info", "Tick the events that are ready for the other VPs to see. Nothing was changed." if sending
                     else "Nothing was changed, so nothing was saved.")
        return _back(book, anchor="view")

    done = 0
    for values, row in [*[(values, None) for _, values in saves], *[(None, row) for row in gone]]:
        if row is None:
            result, _ = repo.save_planned_event(book.committee_id, book.semester, values, book.allowed, identity.email)
        else:
            result = repo.delete_planned_event(int(row["id"]), book.allowed, identity.email)
        if result.error and done:
            data.forget()
            render.flash(request, "warn", f"Saved {eventplan.plural(done, 'change')}, then stopped: {result.error} "
                                          "The spreadsheet shows what is saved now.")
            return _back(book, anchor="view")
        if result.error:
            _settle(result)
        done += 1
    data.forget()
    # "Undo last change" is about the change before this one, and would put back a row this save moved on.
    request.session.pop(eventplan.UNDO, None)
    added = sum(1 for was, _ in saves if was is None)
    said = ", ".join(f"{word} {eventplan.plural(n, 'event')}" for word, n in
                     (("added", added), ("changed", len(saves) - added), ("removed", len(gone))) if n)
    out = plansheet.sent(saves)
    render.flash(request, "good", f"Saved the plan for {book.semester}: {said}." + (f" {_on_calendar(out)}" if out else ""))
    return _back(book, anchor="view")


def _on_calendar(n: int) -> str:
    return f"{eventplan.plural(n, 'event')} {'is' if n == 1 else 'are'} on the Events calendar for every VP."


@router.post(ROUTE + "/send")
async def send(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    named = [eventplan._whole_number(raw) for raw in form.getlist("pick")]  # noqa: SLF001
    if None in named or len(set(named)) != len(named):
        raise _BAD_FORM
    rows = [book.row(pid) for pid in named]
    if any(r is None for r in rows):
        raise _CHANGED
    ready = [r for r in rows if plan_details.stage_of(r) == plan_details.IDEA]
    undated = [r["title"] for r in ready if eventplan.blank(r.get("event_date"))]
    if undated or not ready:
        render.flash(request, "warn" if undated else "info", f"Give {undated[0]} a date before it goes on the calendar. Nothing was sent." if undated
                     else "Those events are on the calendar already." if rows else "Tick the events that are ready for the other VPs to see.")
        return _back(book, anchor="yourplan")
    done, failed = [], None
    for row in ready:
        result, _ = repo.save_planned_event(book.committee_id, book.semester,
                                            {"planned_event_id": int(row["planned_event_id"]), "stage": plan_details.CALENDAR}, book.allowed, identity.email)
        if result.error:
            failed = result
            break
        done.append(int(row["planned_event_id"]))
    if not done:
        _settle(failed)
    data.forget()
    label = f"sent {ready[0]['title']} to the calendar" if len(done) == 1 else f"sent {eventplan.plural(len(done), 'event')} to the calendar"
    kept = eventplan.keep_undo(request.session, book.owner, "sent", label, pids=done)
    render.flash(request, "warn" if failed else "good", _on_calendar(len(done)) + (f" Then it stopped: {failed.error}" if failed else _undo_note(kept)))
    return _back(book, anchor="yourplan")


@router.post(ROUTE + "/delete")
async def delete(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    ref = str(form.get("ref") or "")
    if not ref.startswith("p:") or eventplan._whole_number(ref[2:]) is None:  # noqa: SLF001
        raise _BAD_FORM
    row = book.row(int(ref[2:]))
    if row is None:
        raise _CHANGED
    _settle(repo.delete_planned_event(int(row["planned_event_id"]), book.allowed, identity.email))
    kept = eventplan.keep_undo(request.session, book.owner, "deleted", f"deleted {row['title']}", row=_snapshot(row))
    render.flash(request, "good", f"Deleted {row['title']}.{_undo_note(kept)}")
    return _back(book, anchor="view")


# --- The calendar --------------------------------------------------------------------------------


@router.post(ROUTE + "/move")
async def move(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    kind, _, ref = str(form.get("id") or "").partition(":")
    if kind not in ("p", "s") or not ref:
        raise _BAD_FORM
    day = _day(form.get("date"))
    book = _editing(request, form, identity)
    row = book.row(int(ref)) if kind == "p" and eventplan._whole_number(ref) is not None else None  # noqa: SLF001
    rec = book.by_wk.get(ref) if kind == "s" else None
    if row is None and rec is None:
        raise _CHANGED
    here = f"{kind}:{ref}"
    if not book.in_window(day):
        render.flash(request, "warn", _outside(book))
        return _back(book, focus=here)
    if rec is not None:
        if rec.event_date == day:
            return _back(book, focus=here)
        before = book.edits.get(ref, {}).get("d")
        eventplan.keep_edits(request.session, book.owner, {**{k: v for k, v in book.edits.items() if k != ref},
                                                           ref: {**book.edits.get(ref, {}), "d": day.isoformat()}})
        eventplan.keep_undo(request.session, book.owner, "ghost", f"moved the {rec.title} suggestion", key=ref, prev=before)
        render.flash(request, "info", f"Moved the suggestion to {eventplan.fmt(day)} — not in your plan until you add it.")
        return _back(book, focus=here, day=day)
    was = str(row.get("event_date") or "")[:10]
    if was == day.isoformat():
        return _back(book, focus=here)
    result, _ = repo.save_planned_event(book.committee_id, book.semester,
                                        {"planned_event_id": int(ref), "event_date": day.isoformat()}, book.allowed, identity.email)
    _settle(result)
    eventplan.keep_undo(request.session, book.owner, "revert", f"moved {row['title']}", pid=int(ref),
                        fields={"event_date": was or None})
    render.flash(request, "good", f"Moved {row['title']} to {eventplan.fmt(day)}.")
    return _back(book, focus=here, day=day)


# --- The suggestions -----------------------------------------------------------------------------


def _many(recs: list) -> str:
    """'3 Workshop events', when the suggestions are one kind's dates."""
    kinds = {r.kind or r.title for r in recs}
    return f"{len(recs)} {next(iter(kinds))} events" if len(kinds) == 1 else eventplan.plural(len(recs), "suggestion")


@router.post(ROUTE + "/pick")
async def pick(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    recs = _keys(form, book)
    bulk = form.get("bulk") == "1"
    if bulk:
        offered = {r.key for r in eventplan.addable(book)[0]}
        if any(r.key not in offered for r in recs):
            raise _CHANGED          # something stopped fitting, or its cost went, since the page was drawn
    added, edits, failed = [], {}, None
    for rec in recs:
        result, pid = repo.save_planned_event(book.committee_id, book.semester, rec.as_planned_event(), book.allowed, identity.email)
        if result.error:
            failed = result
            break
        added.append(int(pid))
        short = eventplan.wk(rec.key)
        if short in book.edits:
            edits[short] = book.edits[short]
    if not added:
        _settle(failed)
    data.forget()
    label = (f"added {len(recs)} suggestions" if bulk else f"added {recs[0].title}" if len(recs) == 1 else f"added {_many(recs)}")
    kept = eventplan.keep_undo(request.session, book.owner, "added", label, pids=added, edits=edits)
    if not kept:
        kept = eventplan.keep_undo(request.session, book.owner, "added", label, pids=added, edits={})
    eventplan.keep_edits(request.session, book.owner, {k: v for k, v in book.edits.items() if k not in edits})
    if failed is not None:
        render.flash(request, "warn", f"Added {eventplan.plural(len(added), 'event')} to your plan, then stopped: {failed.error}")
    elif bulk:
        render.flash(request, "good", f"Added {eventplan.plural(len(added), 'event')} to your plan.{_undo_note(kept)}")
    elif len(recs) == 1:
        render.flash(request, "good", f"Added {recs[0].title} to your plan.")
    else:
        render.flash(request, "good", f"Added {_many(recs)} to your plan.{_undo_note(kept)}")
    if len(recs) == 1 and not bulk:
        return _back(book, focus=f"p:{added[0]}", day=recs[0].event_date)
    return _back(book, anchor="view")


def _save_dismissed(book: eventplan.Book, identity: Identity, keys: set[str]) -> None:
    _settle(repo.save_event_plan_settings(
        book.committee_id, book.semester, {"budget_share": book.saved_share, "dismissed_keys": sorted(keys)},
        book.allowed, identity.email))


@router.post(ROUTE + "/skip")
async def skip(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    recs = _keys(form, book)
    _save_dismissed(book, identity, book.dismissed | {r.key for r in recs})
    what = recs[0].title if len(recs) == 1 else _many(recs)
    kept = eventplan.keep_undo(request.session, book.owner, "skipped", f"skipped {what}", unskip=[r.key for r in recs])
    render.flash(request, "good", f"Skipped {what}." + (" Undo last change brings it back." if kept
                                                         else " It can be brought back from Suggestions, under More."))
    return _back(book, anchor="suggestions")


@router.post(ROUTE + "/restore")
async def restore(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    if not book.dismissed:
        raise who.Refused("Nothing is skipped.", "Nothing was changed.", status=409)
    before = sorted(book.dismissed)
    _save_dismissed(book, identity, set())
    eventplan.keep_undo(request.session, book.owner, "skipped", "restored the skipped suggestions", reskip=before)
    render.flash(request, "good", f"Restored {eventplan.plural(len(before), 'skipped suggestion')}.")
    return _back(book, anchor="suggestions")


@router.post(ROUTE + "/share")
async def share(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    percent = eventplan._whole_number(form.get("share"))  # noqa: SLF001
    if percent is None or percent > 100:
        raise who.Refused("The share has to be between 0% and 100%.", "Nothing was changed.", status=422)
    fresh = eventplan._load(repo.load_event_plan_settings, book.committee_id, book.semester) or {}  # noqa: SLF001
    _settle(repo.save_event_plan_settings(
        book.committee_id, book.semester,
        {"budget_share": percent / 100, "dismissed_keys": list(fresh.get("dismissed_keys") or [])}, book.allowed, identity.email))
    render.flash(request, "good", f"Planned events now aim for {percent}% of the budget.")
    return _back(book)


# --- Undo ----------------------------------------------------------------------------------------


@router.post(ROUTE + "/undo")
async def undo(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    slot = eventplan.undo_for(request.session, book.owner)
    if slot is None:
        raise _NO_UNDO
    request.session.pop(eventplan.UNDO, None)
    touched = {"revert": [slot.get("pid")], "added": slot.get("pids") or [], "sent": slot.get("pids") or []}.get(slot["kind"], [])
    for row in book.rows:
        other = eventplan.by_other(row, identity.email) if row["planned_event_id"] in touched else ""
        if other:
            render.flash(request, "warn", f"{other} has changed {row['title']} since, so it was left as it is.")
            return _back(book, focus=f"p:{int(row['planned_event_id'])}")
    kind, ok, focus, day = slot["kind"], True, "", None
    edits = dict(book.edits)
    try:
        if kind == "revert":
            fields = dict(slot["fields"])
            result, _ = repo.save_planned_event(book.committee_id, book.semester,
                                                {"planned_event_id": int(slot["pid"]), **fields}, book.allowed, identity.email)
            ok, focus = not result.error, f"p:{int(slot['pid'])}"
            day = date.fromisoformat(fields["event_date"]) if fields.get("event_date") else None
        elif kind == "ghost":
            key = str(slot["key"])
            edit = dict(edits.get(key, {}))
            if slot.get("prev"):
                edit["d"] = slot["prev"]
            else:
                edit.pop("d", None)
            edits[key] = edit
            focus = f"s:{key}"
        elif kind == "added":
            for pid in slot["pids"]:
                ok = not repo.delete_planned_event(int(pid), book.allowed, identity.email).error and ok
            edits.update({str(k): dict(v) for k, v in (slot.get("edits") or {}).items()})
        elif kind == "sent":
            for pid in slot["pids"]:
                ok = not repo.save_planned_event(book.committee_id, book.semester, {"planned_event_id": int(pid), "stage": plan_details.IDEA},
                                                 book.allowed, identity.email)[0].error and ok
        elif kind == "deleted":
            result, pid = repo.save_planned_event(book.committee_id, book.semester, dict(slot["row"]), book.allowed, identity.email)
            ok = not result.error
            focus = f"p:{int(pid)}" if ok and pid is not None else ""
            day = date.fromisoformat(slot["row"]["event_date"]) if slot["row"].get("event_date") else None
        elif kind == "skipped":
            keys = (book.dismissed - set(slot.get("unskip") or [])) | set(slot.get("reskip") or [])
            ok = not repo.save_event_plan_settings(
                book.committee_id, book.semester, {"budget_share": book.saved_share, "dismissed_keys": sorted(keys)},
                book.allowed, identity.email).error
        else:
            ok = False
    except (KeyError, TypeError, ValueError):
        ok = False
    data.forget()
    eventplan.keep_edits(request.session, book.owner, edits)
    if ok:
        render.flash(request, "good", f"Undid: {slot['label']}.")
    else:
        render.flash(request, "warn", "Couldn't undo that.")
    return _back(book, focus=focus, day=day)


# --- Game days -----------------------------------------------------------------------------------


def _football(book: eventplan.Book) -> None:
    if not game_schedule.is_football_semester(book.semester):
        raise who.Refused(f"There is no football in {book.semester}.", "Nothing was changed.", status=409)


def _save_games(request: Request, book: eventplan.Book, identity: Identity, rows: list[dict]) -> RedirectResponse:
    _settle(repo.save_game_schedule(book.semester, rows, identity.email))
    render.flash(request, "good", f"Saved {eventplan.plural(len(rows), 'game')} for {book.semester}.")
    return _back(book, anchor="games")


@router.post(ROUTE + "/games")
async def games(request: Request, identity: Identity = Depends(_gate), _: Identity = Depends(who.writer)):
    form = await _form(request)
    book = _seen(request, form, identity)
    _football(book)
    days, opponents, venues = form.getlist("date"), form.getlist("opponent"), form.getlist("venue")
    if not (len(days) == len(opponents) == len(venues)) or len(days) > MOST_GAMES:
        raise _BAD_FORM
    rows = []
    for raw_day, opponent, venue in zip(days, opponents, venues):
        name = " ".join(str(opponent or "").split())
        if not name:
            continue                    # an empty row, or one cleared to take a game off
        if venue not in game_schedule.VENUES:
            raise _BAD_FORM
        day = _day(raw_day) if str(raw_day or "").strip() else None
        if day is not None and not book.in_window(day):
            raise who.Refused("A game's date has to be inside the semester.", f"Nothing was changed. {name}: {_outside(book)}", status=422)
        rows.append({"game_date": day.isoformat() if day else None, "opponent": name[:60], "venue": venue,
                     "sport": "football", "source": "manual"})
    return _save_games(request, book, identity, rows)


@router.post(ROUTE + "/games/fetch")
async def fetch_games(request: Request, identity: Identity = Depends(_gate), _: Identity = Depends(who.writer)):
    form = await _form(request)
    book = _seen(request, form, identity)
    _football(book)
    found = game_schedule.fetch_schedule(book.semester, actor=identity.email, backend=repo.backend())
    if not found:
        render.flash(request, "info", "The AI schedule lookup isn't available here (or found nothing). Type the games in below instead.")
        return _back(book, anchor="games")
    return _save_games(request, book, identity, [
        {"game_date": g["date"].isoformat() if g["date"] else None, "opponent": g["opponent"], "venue": g["venue"],
         "sport": "football", "source": "ai"} for g in found])


# --- Explain this --------------------------------------------------------------------------------


@router.post(ROUTE + "/explain")
async def explain(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _seen(request, form, identity)
    (rec,) = _keys(form, book) if len(form.getlist("key")) == 1 else (None,)
    if rec is None:
        raise _BAD_FORM
    try:
        said = event_explain.explain(rec, actor=identity.email, backend=repo.backend())
    except Exception:  # noqa: BLE001 - an explanation is a nicety, never an error page
        said = None
    # The words are shown in the suggestion's own editor.
    return _page(request, identity, dataclasses.replace(book.asked, open=f"s:{eventplan.wk(rec.key)}", step=""),
                 explained={eventplan.wk(rec.key): str(said) if said else "No explanation is available right now."})
