"""
The events as a spreadsheet, laid out like the club's own "AIS Event Schedule" so it can be kept in the Drive as a
backup (asked for by Mason, 2026-12-31): a sheet for each semester, the same columns in the same order, and a row for
each event under its week.

It has what is on the club calendar and what is only in a plan so far, each event once. Three columns the club's sheet
does not have come last: the committee, the attendance estimate and the estimated cost. A VP's file has their own
plan, the club calendar, and what other committees sent to the calendar (never what those cost).

Events > Calendar can read the file back (`ais_fmd/domain/events.parse_schedule_workbook`); a test holds the two together.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import boot  # noqa: F401
import attendance
import pandas as pd
import sentplans
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import events as events_domain
from ais_fmd.domain import plan_costs, plan_details
from ais_fmd.domain.terms import ordered_semesters

NAME = "AIS Event Schedule"
PLANNED = "In the plan, not on the calendar"
COLUMNS = (("Week/Date", 14), ("Event Title", 46), ("Notes", 30), ("Progress", 28), ("Location", 26), ("Start Time", 12), ("End Time", 12),
           ("Owner", 16), ("Audience", 18), ("Attendance", 12), ("Event Description", 40),
           ("Committee", 22), ("Attendance Estimate", 14), ("Estimated Cost", 14))
MONEY = '"$"#,##0.00'


@dataclass(frozen=True)
class Line:
    day: date
    title: str
    values: dict


def _blank(value: object) -> bool:
    return value is None or bool(pd.isna(value)) or not str(value).strip()


def _words(value: object) -> str | None:
    return None if _blank(value) else str(value).strip()


def _count(value: object) -> int | None:
    number = pd.to_numeric(value, errors="coerce")
    return None if pd.isna(number) else int(number)


def _clock(value: object) -> str | None:
    """ "18:00" -> "6:00 PM", as the club writes it; anything else as it stands."""
    text = _words(value)
    for shape in ("%H:%M", "%H:%M:%S"):
        try:
            return f"{datetime.strptime(text or '', shape):%I:%M %p}".lstrip("0")
        except ValueError:
            continue
    return text


def _committee(value: object) -> str | None:
    number = _count(value)
    return committee_name(number) if number is not None else None


def lines(events: pd.DataFrame, planned: pd.DataFrame | None) -> list[Line]:
    """One line for each event, in date order. An event that is on the calendar and in a plan takes the plan's costs."""
    ideas = [] if planned is None or planned.empty else planned.to_dict("records")
    by_club = {plan_costs.club_event_id(r.get("suggestion_key")): r for r in ideas if plan_costs.club_event_id(r.get("suggestion_key"))}
    # The same day and title is one event only when it is the same committee's.
    by_key = {(attendance.key_of(r), _count(r.get("committee_id"))): r for r in ideas}
    out, used = [], set()
    for row in [] if events is None or events.empty else events.to_dict("records"):
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.isna(day) or _blank(row.get("title")):
            continue
        plan = by_club.get(int(row["event_id"])) or by_key.get((row.get("external_key"), _count(row.get("committee_id"))))
        if plan is not None:
            used.add(id(plan))
        out.append(Line(day.date(), str(row["title"]).strip(), {
            "Notes": _words(plan.get("note")) if plan else None, "Progress": _words(row.get("status")) or (_progress(plan) if plan else None), "Location": _words(row.get("location")),
            "Start Time": _clock(row.get("start_time")), "End Time": _clock(row.get("end_time")), "Owner": _words(row.get("owner")) or (plan_details.clean(plan)["owner"] or None if plan else None),
            "Audience": _words(row.get("audience")), "Attendance": _count(row.get("attendance")),
            "Event Description": _words(row.get("description")), "Committee": _committee(row.get("committee_id")),
        } | (_costs(plan) if plan else {})))
    for plan in ideas:
        day = pd.to_datetime(plan.get("event_date"), errors="coerce")
        if id(plan) in used or pd.isna(day) or _blank(plan.get("title")):
            continue
        out.append(Line(day.date(), str(plan["title"]).strip(), {
            "Notes": _words(plan.get("note")), "Progress": _progress(plan), "Owner": plan_details.clean(plan)["owner"] or None, "Location": _words(plan.get("location")),
            "Start Time": _clock(plan.get("start_time")), "End Time": _clock(plan.get("end_time")),
            "Committee": _committee(plan.get("committee_id")),
        } | _costs(plan)))
    return sorted(out, key=lambda line: (line.day, line.values.get("Start Time") is None, line.title.lower()))


def _progress(plan: dict) -> str:
    """ "Finalized, room requested": the stage, then what has been asked for. """
    details, stage = plan_details.clean(plan), plan_details.stage_of(plan)
    return ", ".join([PLANNED if stage == plan_details.IDEA else plan_details.STAGES[stage],
                      *(word for on, word in ((details["room_requested"], "room requested"), (details["marketing_requested"], "marketing requested")) if on)])


def _costs(plan: dict) -> dict:
    cost, people = pd.to_numeric(plan.get("estimated_cost"), errors="coerce"), _count(plan.get("expected_attendance"))
    return {"Estimated Cost": None if pd.isna(cost) or cost <= 0 else round(float(cost), 2), "Attendance Estimate": people or None}


def _sheet(book, semester: str, rows: list[Line]) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    sheet = book.create_sheet(semester)
    # Column A is left empty and the headings are on row 2, as on the club's sheet.
    sheet.column_dimensions["A"].width = 2
    last = get_column_letter(len(COLUMNS) + 1)
    sheet.merge_cells(f"B1:{last}1")
    sheet["B1"], sheet["B1"].font, sheet["B1"].alignment = f"{semester} {NAME}", Font(bold=True, size=14), Alignment(horizontal="left")
    band = PatternFill("solid", fgColor="D9E4F7")
    where = {}
    for n, (name, width) in enumerate(COLUMNS, start=2):
        where[name] = n
        cell = sheet.cell(2, n, name)
        cell.font, cell.fill = Font(bold=True), band
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.column_dimensions[get_column_letter(n)].width = width

    at, week = 3, None
    for line in rows:
        sunday = line.day - timedelta(days=(line.day.weekday() + 1) % 7)
        if sunday != week:
            week = sunday
            sheet.cell(at, 2, f"Week of {sunday:%b} {sunday.day}").font = Font(bold=True)
            for n in range(2, len(COLUMNS) + 2):
                sheet.cell(at, n).fill = PatternFill("solid", fgColor="F0F0F3")
            at += 1
        for name, value in ({"Week/Date": f"{line.day:%a, %b} {line.day.day}", "Event Title": line.title} | line.values).items():
            if value is None:
                continue
            cell = sheet.cell(at, where[name])
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"            # a title that starts with "=" is words, never a formula
            if name == "Estimated Cost":
                cell.number_format = MONEY
            cell.alignment = Alignment(wrap_text=name in ("Event Title", "Notes", "Location", "Event Description"), vertical="top")
        at += 1
    sheet.freeze_panes = "D3"
    sheet.page_setup.orientation, sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = "landscape", 1, 0


def _others(own: tuple[int, ...], events: pd.DataFrame) -> pd.DataFrame:
    """What the other committees sent to the calendar: there is no cost, note or owner to give (`sentplans.py`)."""
    return pd.DataFrame([{"semester": s.semester, "committee_id": s.committee_id, "event_date": s.day.isoformat(), "title": s.title,
                          "start_time": s.start, "end_time": s.end, "location": s.place,
                          "stage": plan_details.FINAL if s.final else plan_details.CALENDAR}
                         for s in sentplans.load(events) if s.committee_id not in own])


def build(own: tuple[int, ...] | None, *, plans: bool, opens_on: str) -> bytes | None:
    """
    The workbook: every semester that has an event, oldest first, opened on `opens_on`. None when there is no event at all.

    `own` is a VP's committee lines, whose plan is the only one read; None is every committee's. `plans` is off for
    someone who can't open the plan.
    """
    from openpyxl import Workbook
    from openpyxl.worksheet.properties import PageSetupProperties

    bundle, events = repo.load_bundle(), repo.load_events()
    planned = pd.DataFrame()
    if plans:
        try:
            planned = repo.load_planned_events(own, None)
        except Exception:  # noqa: BLE001 - a site that can't store plans still has a calendar to back up
            planned = pd.DataFrame()
        if own is not None and not (shared := _others(own, events)).empty:
            planned = pd.concat([planned, shared], ignore_index=True) if not planned.empty else shared
    book = Workbook()
    book.remove(book.active)
    windows = dict(zip(bundle.terms["Semester"], bundle.terms["TermID"])) if not bundle.terms.empty else {}
    names = set(windows) | (set(planned["semester"].dropna()) if "semester" in planned.columns else set())
    order = [s for s in ordered_semesters(bundle.terms) if s in names]
    order += sorted(names - set(order), key=lambda s: (s.split()[-1], {"Spring": 0, "Summer": 1, "Fall": 2}.get(s.split()[0], 3)))
    for semester in order:
        if not events_domain.SEMESTER_SHEET.match(str(semester)):
            continue
        here = events[events["term_id"] == windows[semester]] if semester in windows and not events.empty else events.iloc[0:0]
        ideas = planned[planned["semester"] == semester] if "semester" in planned.columns else planned
        rows = lines(here, ideas)
        if rows:
            _sheet(book, semester, rows)
    if not book.sheetnames:
        return None
    for sheet in book.worksheets:
        sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    book.active = book.sheetnames.index(opens_on) if opens_on in book.sheetnames else len(book.sheetnames) - 1
    for sheet in book.worksheets:
        sheet.sheet_view.tabSelected = sheet is book.active
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
