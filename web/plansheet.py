"""
The plan as a spreadsheet: the same `planned_events` rows the calendar draws, as cells to type in.

It is a view of Events > Plan (`?as=sheet`), not a page of its own (Mason, December 2026: the calendar and the
spreadsheet change only how the plan is edited, never what is on the page around it). A save is the whole sheet or
nothing. Two VPs may have the plan open, so each row carries the cells it was drawn from, and only what this
person changed is written (`together`). Nothing here reads who is asking: the route settles the committee and
what may be saved, as it does for the calendar.
"""

from __future__ import annotations

import json
import re
from datetime import date

import pandas as pd
from starlette.datastructures import FormData

import eventplan
import identity as who
import statements
from ais_fmd.domain import event_ideas, plan_details
from ais_fmd.domain.money import format_currency

BLANK_ROWS = 4          # empty rows under the plan, for typing new events in
MOST_ROWS = 80          # rows one save may carry; a semester's plan has twenty or so
CELLS = ("id", "was", "pick", "title", "day", "start", "end", "place", "owner", "people", "cost", "stage", "room", "marketing", "note", "remove")
MOST_FIELDS = MOST_ROWS * len(CELLS) + 4
SAID = {"title": "name", "day": "date", "people": "people", "cost": "cost", "note": "note",     # a cell, in words
        "start": "start time", "end": "end time", "place": "location",
        "owner": "owner", "stage": "stage", "room": "room request", "marketing": "marketing request"}
# What a row was drawn from, in this order. Each group came later than the one before it: a page left open from
# before it sends the cells it had, and no cell for the rest.
LATER = (("start", "end", "place"), ("owner", "stage", "room", "marketing"))
SINCE = tuple(k for group in LATER for k in group)
DRAWN = ("title", "day", "people", "cost", "note", "items", *SINCE)
LENGTHS = (len(DRAWN) - len(SINCE), len(DRAWN) - len(LATER[1]), len(DRAWN))
TICKS = ("room", "marketing")           # "1" or nothing
COLUMNS = {"start": "start_time", "end": "end_time", "place": "location", "owner": "owner", "stage": "stage",
           "room": "room_requested", "marketing": "marketing_requested"}
_FIELD = re.compile(rf"^({'|'.join(CELLS)})-(\d{{1,3}})$")


def rows_of(planned: pd.DataFrame) -> list[dict]:
    """The planned events in date order, undated last, with what each cell of the spreadsheet holds."""
    rows = []
    for row in planned.to_dict("records"):
        row = {k: (None if eventplan.blank(v) else v) for k, v in row.items()}
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        cost, people = float(row.get("estimated_cost") or 0), int(row.get("expected_attendance") or 0)
        items, details = row.get("cost_items") or [], plan_details.clean(row)
        rows.append({
            "id": str(int(row["planned_event_id"])), "title": str(row.get("title") or ""),
            "date": None if pd.isna(day) else day.date(), "day": "" if pd.isna(day) else day.date().isoformat(),
            "people": str(people) if people else "", "cost": f"{cost:.2f}" if cost else "", "amount": cost,
            "note": str(row.get("note") or ""), "start": eventplan._hhmm(row.get("start_time")),  # noqa: SLF001
            "end": eventplan._hhmm(row.get("end_time")), "place": eventplan.text(row.get("location")), "kind": row.get("kind"),
            "owner": details["owner"], "stage": plan_details.stage_of(row), **{k: "1" if details[COLUMNS[k]] else "" for k in TICKS},
            # A cost made of items is the sum of its items: it is changed in the event's own form, where they are.
            "items": eventplan.plural(len(items), "item") if items else "", "remove": False, "pick": False,
            "by": str(row.get("updated_by") or ""),
        })
    return sorted(rows, key=lambda r: (r["day"] or "9999", r["title"].lower(), r["id"]))


def _was(row: dict) -> str:
    """A row's cells as they were drawn, sent back with it: what differs is what this person changed."""
    return json.dumps([row[k] for k in DRAWN]) if row["id"] else ""


def _as_drawn(said: str) -> dict | None:
    try:
        cells = json.loads(said)
    except ValueError:
        return None
    if not isinstance(cells, list) or len(cells) not in LENGTHS or not all(isinstance(c, str) for c in cells):
        return None
    return dict(zip(DRAWN, cells, strict=False))


def _empty(row: dict) -> bool:
    """Nothing typed. Every row has a stage, so an idea is not something typed."""
    return not any(row[k] for k in SAID if k != "stage") and row["stage"] in ("", plan_details.IDEA)


def _now(cell: str, row: dict) -> str:
    """A cell as it is stored, in words."""
    if cell == "cost":
        return format_currency(row["amount"])
    if cell == "stage":
        return plan_details.STAGES[row["stage"]]
    if cell in TICKS:
        return "ticked" if row[cell] else "not ticked"
    return row[cell] or "nothing"


def together(typed: list[dict], stored: dict[str, dict], me: str) -> tuple[list[dict], list[str]]:
    """
    What was typed, laid over the plan as it is stored now: (the rows, what to ask about).

    Two VPs may have the plan open. A cell this person left alone takes the other's change. A cell both
    changed is asked about once: the row comes back holding what was typed and what is stored now, so
    the next save means it.
    """
    rows, asked = [], []
    for row in typed:
        now, drawn = stored.get(row["id"]), _as_drawn(row["was"])
        for k in SINCE:
            if row[k] is None:                  # the page had no such cell: what is stored stays
                row[k] = now[k] if now else plan_details.IDEA if k == "stage" else ""
            if drawn and k not in drawn:
                drawn[k] = now[k] if now else ""
        mine = {k for k in SAID if drawn and not (k == "cost" and drawn["items"])
                and " ".join(row[k].split()) != " ".join(drawn[k].split())}
        if now is None:
            # Not in this plan. Drawn from it, it was taken off since; otherwise it is a new event.
            if drawn and (row["remove"] or not mine):
                continue
            if drawn:
                asked.append(f"{drawn['title']} was taken off the plan after you opened this page. What you typed is still below. "
                             "Save again to add it back, or clear its row.")
                row["cost"] = row["cost"] or drawn["cost"]
            rows.append(row | {"id": "", "was": "", "items": ""})
            continue
        if drawn:
            theirs = [k for k in SAID if now[k] != drawn[k]]
            who_by = eventplan.by_other({"updated_by": now["by"]}, me) or "You"
            clash = theirs if row["remove"] else [k for k in theirs if k in mine and row[k] != now[k]]
            if "cost" in mine and now["items"]:
                asked.append(f"{now['title']}: {who_by} listed what its cost is made of after you opened this page, so its cost is "
                             "changed in the event's own form. The cost you typed was not kept.")
                clash = [k for k in clash if k != "cost"]
            if clash:
                shown = [f"the {SAID[k]} to {_now(k, now)}" for k in clash]
                asked.append(f"{now['title']}: {who_by} changed {' and '.join(shown)} after you opened this page. "
                             + ("Save again to remove it anyway." if row["remove"] else "What you typed is still below. Save again to use it."))
            row = row | {k: now[k] for k in SAID if k not in mine}
        if now["items"]:
            row["cost"] = now["cost"]
        rows.append(row | {"was": _was(now), "items": now["items"]})
    return rows, asked


def sheet(rows: list[dict], window: tuple[date, date], href, today: date, opens: date, *, typed: list[dict] | None = None,
          problems: tuple[str, ...] = (), can_edit: bool = True, listed: dict | None = None) -> dict:
    """
    The plan as a spreadsheet to type in. After a refused save the rows are the ones that were typed. `href` opens one
    event's form. `listed` is the same plan as the calendar lists it (`eventplan._plan_list`): what is said there about
    an event, and the totals under it, are said here too.
    """
    shown = [dict(r) for r in (rows if typed is None else typed)]
    if typed is None:
        shown = [r | {"was": _was(r)} for r in shown]
        shown += [{"id": "", "was": "", "items": "", "remove": False, "pick": False} | dict.fromkeys(SAID, "") | {"stage": plan_details.IDEA}
                  for _ in range(BLANK_ROWS if can_edit else 0)]
    held = {r["id"] for r in rows if statements.waiting(r["date"], today, opens)}
    listed = listed or {}
    told = {r["id"]: r for r in listed.get("rows", ())}
    for row in shown:
        said = told.get(row["id"], {})
        row["apart"] = bool(said.get("apart"))
        row["tags"] = ", ".join(t for t in (said.get("origin", ""), "not from the budget" if row["apart"] else "") if t).capitalize()
        row["href"] = href(f"p:{row['id']}") if row["id"] else ""
        row["waiting"] = statements.WAITING if row["id"] in held else ""
        # One made from a club calendar event is on the calendar whatever its plan says.
        row["stages"] = [(k, v) for k, v in plan_details.STAGES.items() if k != plan_details.IDEA or not said.get("on_club")]
    total = sum(float(r["amount"]) for r in rows)
    return {"rows": shown, "most_rows": MOST_ROWS, "low": window[0].isoformat(), "high": window[1].isoformat(),
            "total": format_currency(total), "own": listed.get("own", ""), "away": listed.get("away", ""), "people": listed.get("people", 0), "most_title": event_ideas.MAX_TITLE, "most_note": event_ideas.MAX_NOTE, "most_place": eventplan.MOST_PLACE, "most_owner": plan_details.MAX_OWNER,
            "problems": problems}


def _said(form: FormData, name: str) -> str:
    value = form.get(name, "")
    return value.strip() if isinstance(value, str) else ""


def read(form: FormData) -> list[dict]:
    """The rows as typed, in the order the page showed them."""
    indexes = sorted({int(m.group(2)) for name in form.keys() if (m := _FIELD.match(name))})
    if len(indexes) > MOST_ROWS:
        raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400)
    out = []
    for i in indexes:
        row = {cell: " ".join(_said(form, f"{cell}-{i}").split()) for cell in CELLS} | {"was": _said(form, f"was-{i}"), "items": ""}
        # A tick left empty sends nothing. The stage beside it says whether the page had the tick at all.
        here = {cell: f"{'stage' if cell in TICKS else cell}-{i}" in form for cell in SINCE}
        row |= {cell: None for cell in SINCE if not here[cell]} | {cell: "1" if f"{cell}-{i}" in form else "" for cell in TICKS if here[cell]}
        if row["stage"] is not None and row["stage"] not in plan_details.STAGES:
            raise who.Refused("That is not a form from this page.", "Nothing was saved.", status=400)
        out.append(row | {"pick": f"pick-{i}" in form, "remove": f"remove-{i}" in form})
    return out


def send(typed: list[dict]) -> None:
    """The ticked rows that are still ideas go to the calendar, with whatever else was typed."""
    for row in typed:
        if row["pick"] and not row["remove"] and row["stage"] == plan_details.IDEA and not _empty(row):
            row["stage"] = plan_details.CALENDAR


def sent(saves: list[tuple]) -> int:
    """How many of these saves put an event on the calendar that was not on it."""
    return sum(1 for was, values in saves if values.get("stage") in plan_details.SENT and (was is None or was["stage"] == plan_details.IDEA))


def checked(typed: list[dict], stored: dict[str, dict], window: tuple[date, date], semester: str) -> tuple[list[tuple], list[str], list[dict]]:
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
        if not was and _empty(row):
            continue
        start, start_ok = eventplan.clock(row["start"])
        end, end_ok = eventplan.clock(row["end"])
        # Only what was changed of these is written, so a time stored in some other form is not lost to a save of the cost.
        cells = {"start": start, "end": end} | {k: row[k] for k in COLUMNS if k not in ("start", "end")}
        placed = {COLUMNS[k]: bool(value) if k in TICKS else value or None for k, value in cells.items()
                  if not was or " ".join((value or "").split()) != " ".join(was[k].split())}
        if was and not placed and start_ok and end_ok and all(row[k] == was[k] for k in ("title", "day", "people", "note")) and (was["items"] or row["cost"] == was["cost"]):
            continue
        if not row["title"]:
            problems.append(f"Row {at}: give the event a name" + (", or tick Remove to take it off." if was else "."))
            continue
        if len(row["note"]) > event_ideas.MAX_NOTE:
            problems.append(f"{name}: keep the note under {event_ideas.MAX_NOTE} characters.")
            continue
        if not (start_ok and end_ok):
            problems.append(f"{name}: enter the times like 6:30 PM or 18:30, or leave them empty.")
            continue
        if len(row["place"]) > eventplan.MOST_PLACE and "location" in placed:
            problems.append(f"{name}: keep the location under {eventplan.MOST_PLACE} characters.")
            continue
        if len(row["owner"]) > plan_details.MAX_OWNER:
            problems.append(f"{name}: keep the owner under {plan_details.MAX_OWNER} characters.")
            continue
        if row["stage"] in plan_details.SENT and not row["day"] and ("stage" in placed or (was and was["day"])):
            problems.append(f"{name}: give it a date before it goes on the calendar.")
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
        values = cleaned[0] | placed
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


def again(typed: list[dict], rows: list[dict]) -> list[dict]:
    """A refused sheet with what somebody else has added since, so the one shown is the whole plan."""
    there = {r["id"] for r in typed}
    since = [r | {"was": _was(r)} for r in rows if r["id"] not in there]
    at = next((n for n, r in enumerate(typed) if not r["id"] and _empty(r)), len(typed))     # above the empty rows
    return typed[:at] + since + typed[at:]
