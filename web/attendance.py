"""
Who came: the events a committee has held, and the number each one still needs.

A VP asked for this on a phone, at the door (Mason, 2026-12-31): open it, count or type, save. So the page is a
list of the events that have already started, the ones with no number first, and today's as a counter.

An event is either on the club calendar (`events`, where attendance is stored) or only in a committee's plan
(`planned_events`, which has a guess at how many and nowhere to say how many came). Saving a number for the second
kind puts that event on the club calendar with its number: it has happened, so there is nothing left to finalize.

Whose events: a VP's own committee's, the treasurer's and the President's all of them. The President changes
nothing. `Sheet.find` is what the write route checks a request against, so only an event listed here can be saved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urlencode

import pandas as pd

import boot  # noqa: F401
import clubevents
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl
from ais_fmd.domain import events as events_domain
from ais_fmd.domain import plan_costs
from ais_fmd.domain.terms import ordered_semesters, term_id_for_semester

ROUTE = "/events/attendance"
MOST = 2000                      # more than have ever been in one room for the club; a slip of the thumb is caught
FROM_PLAN = "My Plan"            # `events.source` for an event that reached the calendar from here
NOT_HELD = re.compile(r"\b(closed|no school|no class(es)?|holiday|cancell?ed)\b", re.I)


def campus_today() -> date:
    """The host's clock is in UTC: from 8 PM in Gainesville it says tomorrow, which is when most events are."""
    return datetime.now(clubevents.CAMPUS).date()


@dataclass(frozen=True)
class Asked:
    semester: str = ""
    committee: int | None = None

    def href(self, **changes) -> str:
        now = {**self.__dict__, **changes}
        query = [(k, str(now[k])) for k in ("semester", "committee") if now[k]]
        return ROUTE + (f"?{urlencode(query)}" if query else "")


@dataclass(frozen=True)
class Held:
    """One event that has started (or, for `Sheet.next`, the next one that will)."""

    ref: str                     # "e-12": on the club calendar; "p-3": only in the plan
    title: str
    day: date
    at: str
    place: str
    committee_id: int | None
    committee: str
    came: int | None
    source: str
    expected: int | None
    row: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def number(self) -> int:
        return int(self.ref[2:])

    @property
    def planned_only(self) -> bool:
        return self.ref.startswith("p-")

    @property
    def when(self) -> str:
        return f"{self.day:%a} {self.day:%b} {self.day.day}" + (f", {self.at}" if self.at else "")


@dataclass
class Sheet:
    asked: Asked
    semesters: list[str]
    semester: str
    committees: list[dict]
    today: date
    can_record: bool
    title: str                   # a VP's committee; "" for anyone who sees them all
    held: list[Held]
    next: Held | None
    elsewhere: tuple[str, int] | None      # an earlier semester with numbers missing, and how many

    @property
    def now(self) -> list[Held]:
        return [h for h in self.held if h.day == self.today]

    @property
    def missing(self) -> list[Held]:
        return [h for h in self.held if h.day != self.today and h.came is None]

    @property
    def recorded(self) -> list[Held]:
        return [h for h in self.held if h.day != self.today and h.came is not None]

    def find(self, ref: str) -> Held | None:
        return next((h for h in self.held if h.ref == ref), None)


def may_record(identity: Identity) -> bool:
    """The treasurer for any event, a VP for their own committee's. The President and members change nothing."""
    return identity.can_write or (identity.committee_scoped and identity.committee_id is not None and not identity.read_only)


def _said(value: object) -> str:
    return clubevents._text(value)  # noqa: SLF001


def _clock(value: object) -> str:
    """ "18:00" -> "6 PM". The sheets sometimes hold words ("Never") where a time goes; those are not shown."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", _said(value))
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        return ""
    hour, minute = int(match[1]), match[2]
    return f"{hour % 12 or 12}{'' if minute == '00' else ':' + minute} {'AM' if hour < 12 else 'PM'}"


def _count(value: object) -> int | None:
    number = pd.to_numeric(value, errors="coerce")
    return None if pd.isna(number) else int(number)


def is_held(title: object) -> bool:
    """Something people come to: not a reminder ("VP Apps Close"), a break, or a day campus is shut."""
    text = _said(title)
    return bool(text) and not cl.is_calendar_note(text) and not NOT_HELD.search(text)


def reread() -> None:
    """Two VPs may be counting, and the host may answer each from its own copy of the site. Read these two again."""
    for kept in (repo._events, repo._planned_events):  # noqa: SLF001 - only these, not every table
        kept.clear()


def key_of(row: dict) -> str:
    """The club calendar's own name for an event on this day with this title, for telling a plan row is already on it."""
    day = pd.to_datetime(row.get("event_date"), errors="coerce")
    return "" if pd.isna(day) else events_domain.Event(event_date=day.date(), title=_said(row.get("title"))).key


def _from_calendar(events: pd.DataFrame, names: dict[int, str]) -> list[Held]:
    out = []
    for row in events.to_dict("records"):
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.isna(day) or not is_held(row.get("title")):
            continue
        committee = _count(row.get("committee_id"))
        out.append(Held(ref=f"e-{int(row['event_id'])}", title=_said(row["title"]), day=day.date(), at=_clock(row.get("start_time")),
                        place=_said(row.get("location")), committee_id=committee, committee=names.get(committee, ""),
                        came=_count(row.get("attendance")), source=_said(row.get("attendance_source")), expected=None, row=row))
    return out


def _from_plan(planned: pd.DataFrame | None, events: pd.DataFrame, names: dict[int, str]) -> list[Held]:
    """The planned events that are not on the club calendar, linked or by the same day and title."""
    if planned is None or planned.empty:
        return []
    known = set(events["external_key"]) if not events.empty else set()
    ids = set(events["event_id"].astype(int)) if not events.empty else set()
    out = []
    for row in planned.to_dict("records"):
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.isna(day) or not is_held(row.get("title")) or key_of(row) in known:
            continue
        if plan_costs.club_event_id(row.get("suggestion_key")) in ids:
            continue
        committee = _count(row.get("committee_id"))
        out.append(Held(ref=f"p-{int(row['planned_event_id'])}", title=_said(row["title"]), day=day.date(), at=_clock(row.get("start_time")),
                        place=_said(row.get("location")), committee_id=committee, committee=names.get(committee, ""), came=None,
                        source="", expected=_count(row.get("expected_attendance")) or None, row=row))
    return out


def _planned(committee_ids: tuple[int, ...] | None, semester: str) -> pd.DataFrame | None:
    try:
        return repo.load_planned_events(committee_ids, semester)
    except Exception:  # noqa: BLE001 - a site with no plans table still has a calendar
        return None


def open_sheet(identity: Identity, asked: Asked, today: date | None = None) -> Sheet:
    """The events this person may see numbers for, in one semester."""
    today = today or campus_today()
    book = clubevents.open_book(identity, today)
    scoped, lines = book.scope.scoped, book.scope.lines
    events = book.events
    if scoped and not events.empty:
        events = events[pd.to_numeric(events["committee_id"], errors="coerce").isin(lines)]
    plan_ids = (int(identity.committee_id),) if scoped else None

    semesters = ordered_semesters(book.terms)
    with_events = clubevents.semesters_with_events(book)
    usual = clubevents._current(book, with_events) if with_events else (semesters[-1] if semesters else "")  # noqa: SLF001
    semester = asked.semester if asked.semester in semesters else (book.fresh or usual)
    term = term_id_for_semester(book.terms, semester) if semester else None
    here = events[events["term_id"] == term] if not events.empty else events
    # Matched against every event of the club's, so an event another committee also has on is not offered twice.
    every = _from_calendar(here, book.names) + _from_plan(_planned(plan_ids, semester) if semester else None, book.events, book.names)

    present = sorted({(h.committee, h.committee_id) for h in every if h.committee_id is not None and h.committee})
    committee = asked.committee if not scoped and asked.committee in {c for _, c in present} else None
    if committee is not None:
        every = [h for h in every if h.committee_id == committee]
    held = sorted((h for h in every if h.day <= today), key=lambda h: (-h.day.toordinal(), h.title))
    coming = sorted((h for h in every if h.day > today), key=lambda h: (h.day, h.title))

    elsewhere = None
    if semester in semesters and not events.empty:
        for name in reversed(semesters[:semesters.index(semester)]):
            before = events[events["term_id"] == term_id_for_semester(book.terms, name)]
            gaps = sum(1 for h in _from_calendar(before, book.names)
                       if h.came is None and h.day <= today and committee in (None, h.committee_id))
            if gaps:
                elsewhere = (name, gaps)
                break
    return Sheet(asked=Asked(semester=semester, committee=committee), semesters=semesters, semester=semester,
                 committees=[] if scoped else [{"id": i, "name": n} for n, i in present], today=today,
                 can_record=may_record(identity), title=vp_committees.title_for(identity.committee_id) if scoped else "",
                 held=held, next=coming[0] if coming else None, elsewhere=elsewhere)


def source_of(identity: Identity) -> str:
    """How the number says where it came from ("Attendance from the ...")."""
    return f"{vp_committees.title_for(identity.committee_id)} VP" if identity.committee_scoped else "treasurer"


def as_event(held: Held, terms: pd.DataFrame, semester: str) -> dict:
    """A planned event as the club calendar stores one, without its number."""
    row = held.row
    return events_domain.Event(
        event_date=held.day, title=held.title, start_time=_said(row.get("start_time")) or None, end_time=_said(row.get("end_time")) or None,
        location=held.place or None, description=_said(row.get("note")) or None, committee_id=held.committee_id,
        term_id=term_id_for_semester(terms, semester), source=FROM_PLAN,
    ).as_row()


def is_mine(identity: Identity, committee_id: object) -> bool:
    """Whether an event booked to `committee_id` belongs to this person's own committee."""
    committee = _count(committee_id)
    return committee is not None and committee in vp_committees.budget_ids_for(identity.committee_id)


def link_for(identity: Identity, event: dict, semester: str, today: date | None = None) -> str:
    """The way from an event's panel to its number, for someone who may save it; "" for anyone else or before its day."""
    day = pd.to_datetime(event.get("event_date"), errors="coerce")
    if not may_record(identity) or pd.isna(day) or day.date() > (today or campus_today()) or not is_held(event.get("title")):
        return ""
    if identity.committee_scoped and not is_mine(identity, event.get("committee_id")):
        return ""
    return Asked(semester=semester).href() + f"#e-{int(event['event_id'])}"
