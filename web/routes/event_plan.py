"""
Events > Plan (`ais_fmd/views/EventPlan.py`): a committee's next semester, planned
from what it did before.

  GET  /events/plan              ?semester=Spring 2027 &committee=<id> &month=2027-02
                                 &span=semester      the whole semester, week by week (no month)
                                 &span=week &week=2027-02-08   one week, named by any day in it
                                 &tier=reliable|occasional|rare &one_offs=1 &free=1
                                 &budget=<dollars>   a budget to plan against when none is set (never saved)
                                 &open=p:<id>|s:<suggestion>|new|new:<date>|idea:<n> [&step=delete]   the editor
                                 &addall=1           "Add all that fit", asking first
  POST /events/plan/save         the editor: a new event, a suggestion added with changes, or a planned event edited
  POST /events/plan/delete       take a planned event off the plan
  POST /events/plan/move         a planned event, or a suggestion, to another day (a drag, or Alt+arrow)
  POST /events/plan/pick         add suggestions as they stand: one, a kind's dates, or all that fit
  POST /events/plan/skip         stop suggesting these
  POST /events/plan/restore      suggest the skipped ones again
  POST /events/plan/tune         people and costs typed into a suggestion before adding it (kept for this visit)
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
from datetime import date, timedelta
from urllib.parse import urlsplit

import pandas as pd
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData, QueryParams
from starlette.exceptions import HTTPException as FormRefused

import data
import eventplan
import identity as who
import render
from ais_fmd.auth import Identity
from ais_fmd.data import repositories as repo
from ais_fmd.domain import event_explain, event_ideas, game_schedule
from ais_fmd.domain.money import format_currency

router = APIRouter()
ROUTE = eventplan.ROUTE
_gate = who.tab("events", ROUTE)

MOST_FIELDS = 400       # "Add all that fit" names every suggestion it was shown; the games form, every row
MOST_GAMES = 40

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
          problems: tuple[str, ...] = (), explained: dict | None = None, code: int = 200):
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
                "closed": seen["closed"], "undo": undo["label"] if undo else ""}
    return render.page(request, "event_plan.html", context, status=code)


@router.get(ROUTE)
def plan(request: Request, identity: Identity = Depends(_gate)):
    return _page(request, identity, eventplan.read(request.query_params, identity))


# --- Forms ---------------------------------------------------------------------------------------


async def _form(request: Request) -> FormData:
    try:
        return await request.form(max_files=0, max_fields=MOST_FIELDS)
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
    if focus or anchor == "yourplan":
        asked = dataclasses.replace(asked, view="calendar")     # on a narrow screen, the half that holds what changed
    if day is not None:
        # The month, or the week, that now holds what changed.
        asked = dataclasses.replace(asked, month=(day.year, day.month), week=day - timedelta(days=day.weekday()))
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


@router.post(ROUTE + "/save")
async def save(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    ref = str(form.get("ref") or "")
    asked = eventplan.read(QueryParams({"open": ref}), identity)
    if not asked.open:
        raise _BAD_FORM
    book.asked = dataclasses.replace(book.asked, open=asked.open, step="")
    mode, _, key = asked.open.partition(":")
    row = book.row(int(key)) if mode == "p" else None
    rec = book.by_wk.get(key) if mode == "s" else None
    if (mode == "p" and row is None) or (mode == "s" and rec is None):
        raise _CHANGED

    typed = {k: str(form.get(k) or "") for k in ("title", "day", "start", "end", "place", "people", "head", "fixed", "note")}
    problems: list[str] = []
    start, start_ok = eventplan.clock(typed["start"])
    end, end_ok = eventplan.clock(typed["end"])
    if not (start_ok and end_ok):
        problems.append("Times need to look like 18:30, or be left empty.")
    people = eventplan._whole_number(typed["people"] or "0")  # noqa: SLF001
    if people is None or people > eventplan.MOST_PEOPLE:
        problems.append(f"People expected has to be a whole number from 0 to {eventplan.MOST_PEOPLE:,}.")
    exact = (eventplan.editor(book, book.asked) or {}).get("exact") or {"head": 0.0, "fixed": 0.0}
    head = eventplan.kept(eventplan._amount(typed["head"] or "0", eventplan.MOST_PER_HEAD), exact["head"])  # noqa: SLF001
    if head is None:
        problems.append(f"$ per person has to be between $0 and ${eventplan.MOST_PER_HEAD:,.0f}.")
    fixed = eventplan.kept(eventplan._amount(typed["fixed"] or "0", event_ideas.MAX_COST), exact["fixed"])  # noqa: SLF001
    if fixed is None:
        problems.append(f"Fixed $ has to be between $0 and ${event_ideas.MAX_COST:,.0f}.")
    try:
        day = date.fromisoformat(typed["day"].strip())
    except ValueError:
        day = None
        problems.append("Pick a date for the event.")
    if len(typed["place"].strip()) > eventplan.MOST_PLACE:
        problems.append(f"Keep the location under {eventplan.MOST_PLACE} characters.")
    if len(typed["note"]) > event_ideas.MAX_NOTE * 2:
        problems.append(f"Keep the note under {event_ideas.MAX_NOTE} characters.")
    cleaned: list[dict] = []
    if not problems:
        total = round(fixed + head * people, 2)
        frame = pd.DataFrame([{
            "title": typed["title"], "event_date": day, "estimated_cost": total, "expected_attendance": people,
            "note": typed["note"], "kind": row.get("kind") if row else (rec.kind if rec else None),
        }])
        cleaned, found = event_ideas.clean_planned_events(frame, book.window, book.semester)
        problems = list(dict.fromkeys(found)) if found else ([] if cleaned else ["Every event needs a name."])
    if problems:
        return _page(request, identity, book.asked, typed=typed, problems=tuple(problems), code=422)

    values = {**cleaned[0], "start_time": start, "end_time": end, "location": typed["place"].strip() or None,
              "fixed_cost": round(fixed, 2), "per_head_cost": round(head, 2)}
    if row is not None:
        values["planned_event_id"] = int(row["planned_event_id"])
    elif rec is not None:
        values = {**rec.as_planned_event(), **values}
    else:
        values["source"] = "manual"
    result, new_id = repo.save_planned_event(book.committee_id, book.semester, values, book.allowed, identity.email)
    _settle(result)
    name = cleaned[0]["title"]
    if row is not None:
        kept = eventplan.keep_undo(
            request.session, book.owner, "revert", f"edited {row['title']}", pid=int(row["planned_event_id"]),
            fields={k: v for k, v in _snapshot(row).items() if k not in ("source", "suggestion_key", "kind")})
    else:
        edit = {key: book.edits[key]} if rec is not None and key in book.edits else {}
        kept = eventplan.keep_undo(request.session, book.owner, "added", f"added {name}", pids=[int(new_id)], edits=edit)
    if rec is not None:
        eventplan.keep_edits(request.session, book.owner, {k: v for k, v in book.edits.items() if k != key})
    render.flash(request, "good", f"{'Saved' if row is not None else 'Added'} {name}.{_undo_note(kept)}")
    return _back(book, focus=f"p:{int(new_id)}", day=day)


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
    return _back(book, anchor="yourplan")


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
    return _back(book, anchor="yourplan")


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
                                                         else " Restore skipped brings it back."))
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


@router.post(ROUTE + "/tune")
async def tune(request: Request, identity: Identity = Depends(_gate)):
    form = await _form(request)
    book = _editing(request, form, identity)
    (rec,) = _keys(form, book) if len(form.getlist("key")) == 1 else (None,)
    if rec is None:
        raise _BAD_FORM
    people = eventplan._whole_number(form.get("people"))  # noqa: SLF001
    head = eventplan.kept(eventplan._amount(form.get("head"), eventplan.MOST_PER_HEAD), rec.per_head_cost)  # noqa: SLF001
    fixed = eventplan.kept(eventplan._amount(form.get("fixed"), event_ideas.MAX_COST), rec.fixed_cost)  # noqa: SLF001
    short = eventplan.wk(rec.key)
    if people is None or people > eventplan.MOST_PEOPLE or head is None or fixed is None:
        raise who.Refused(
            "Those figures could not be read.",
            f"Nothing was changed. People is a whole number up to {eventplan.MOST_PEOPLE:,}; $ per person goes up to "
            f"${eventplan.MOST_PER_HEAD:,.0f} and Fixed $ up to ${event_ideas.MAX_COST:,.0f}.", status=422)
    edit = dict(book.edits.get(short, {}))
    for name, value, now in (("a", people, int(rec.expected_attendance or 0)), ("h", head, float(rec.per_head_cost)),
                             ("f", fixed, float(rec.fixed_cost))):
        if name in edit or float(value) != float(now):
            edit[name] = value
    eventplan.keep_edits(request.session, book.owner, {**{k: v for k, v in book.edits.items() if k != short}, short: edit})
    cost = round(fixed + head * people, 2)
    if cost > 0 and eventplan.stays_out(rec):
        render.flash(request, "info", f"{rec.title}: {format_currency(cost)} noted. It still shows as no cost yet and stays "
                                      "out of the totals; adding it to your plan counts it.")
    else:
        render.flash(request, "info", f"{rec.title}: " + (f"about {format_currency(cost)}" if cost > 0 else "no cost yet")
                     + ". Not in your plan until you add it.")
    return _back(book, anchor=f"sg-{short}")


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
    return _page(request, identity, book.asked,
                 explained={eventplan.wk(rec.key): str(said) if said else "No explanation is available right now."})
