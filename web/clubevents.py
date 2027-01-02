"""
What Events > Calendar shows and what it lets each person do
(`ais_fmd/views/Events.py`): the club calendar next to the money.

Everyone sees every event. Money is another matter. A VP's figures are worked out
from their own committee's transactions only, and shown only on their own
committee's events; `open_book` picks those rows before anything else touches
them, so nothing further down can show another committee's. The treasurer links,
moves and unlinks purchases; a VP may add their own committee's purchases to
their own committee's events and confirm a guess; a Member and the President
change nothing.

The matching rules, the parsers for a schedule workbook or a calendar file, and
every write are the shared code's. This module turns them into what the template
draws, and reads a sync file once so it can be shown before it is stored
(`stage`, `seal`, `unseal`, as the roster upload does).
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cached_property
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pandas as pd
from itsdangerous import BadData, URLSafeTimedSerializer

import boot  # noqa: F401
import identity as who
import memo
import projected
import sentplans
import tables
import timing
import upload
from ais_fmd import settings
from ais_fmd.auth import Identity, Role
from ais_fmd.config import vp_committees
from ais_fmd.data import repositories as repo
from ais_fmd.domain import events as events_domain
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import ordered_semesters, term_id_for_semester
from freshterm import is_fresh, opens_on

ROUTE = "/events"
CAMPUS = ZoneInfo("America/New_York")
KINDS = (".xlsx", ".ics")
MOST_BYTES = 2 * 1024 * 1024
MOST_EVENTS = 1500
HOURS = 12
LEVELS = (events_domain.HIGH, events_domain.MEDIUM, events_domain.LOW)
USUAL_LEVELS = (events_domain.HIGH, events_domain.MEDIUM)
# Schedule rows that are reminders, not events: "VP Apps Close", "Dues deadline".
NOTE_WORDS = re.compile(r"\b(close|closes|due|deadline|opens?|reminder|release)\b", re.I)
# The committees that have a colour of their own (ais_fmd/ui/committee_charts.py), in its order.
COLOURED = (5, 4, 6, 7, 10, 9, 2)

LIST = [
    tables.Column("day", "Date", "date"),
    tables.Column("title", "Event"),
    tables.Column("committee", "Committee"),
    tables.Column("location", "Location"),
    tables.Column("attendance", "Attendance", "count"),
    tables.Column("projected", "Projected", "money"),
    tables.Column("spent", "Spent", "money"),
    tables.Column("each", "Per person", "money"),
    tables.Column("status", "Status"),
]


def _text(value: object) -> str:
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value).strip()


def _short(day: date) -> str:
    return f"{day:%b} {day.day:02d}"


# --- Who is looking, and at which rows ---------------------------------------------------


@dataclass(frozen=True)
class Scope:
    scoped: bool                 # a VP: every event, their own committee's money
    lines: frozenset[int]        # a VP's budget lines
    title: str                   # a VP's committee, as the page names it
    can_edit: bool               # the treasurer: sync, link, move, unlink
    can_add: bool                # link and confirm: the treasurer too (Mason, 2026-12-23: matching is not a VP's job)
    plans: tuple[int, ...] | None | bool = False     # whose projected costs they see: a VP's own, None for everyone's, False for none
    sent: bool = False           # whether they see what other committees sent from their plans: anyone from a VP up

    def is_mine(self, committee_id: object) -> bool:
        """Whether this person sees money for an event booked to `committee_id`."""
        return not self.scoped or (pd.notna(committee_id) and int(committee_id) in self.lines)

    @property
    def link_scope(self) -> tuple[int, ...] | None:
        """What the backend is told this person may link: None is the treasurer, otherwise their lines."""
        return None if self.can_edit else tuple(sorted(self.lines))


@dataclass
class Book:
    scope: Scope
    terms: pd.DataFrame
    events: pd.DataFrame
    links: pd.DataFrame
    committees: pd.DataFrame
    names: dict[int, str]
    money: pd.DataFrame          # the transactions this person may see money from
    today: date
    fresh: str = ""              # a VP between terms: the semester their pages open on (freshterm.py)

    @cached_property
    def sent(self) -> list[sentplans.Sent]:
        """Planned events committees sent to the calendar, every semester. Read when a page asks: most that open this book don't."""
        return sentplans.load(self.events) if self.scope.sent else []

    def event(self, event_id: int):
        hit = self.events[self.events["event_id"] == event_id]
        return None if hit.empty else hit.iloc[0]

    def event_name(self, event_id: int) -> str:
        row = self.event(event_id)
        return str(event_id) if row is None else f"{_short(pd.to_datetime(row['event_date']).date())} · {row['title']}"

    def purchase(self, transaction_id: int):
        hit = self.money[self.money["transactionid"] == transaction_id]
        return None if hit.empty else hit.iloc[0]

    def purchase_name(self, transaction_id: int, extra: str = "") -> str:
        row = self.purchase(transaction_id)
        amount = format_currency(-float(pd.to_numeric(row["amount"], errors="coerce")))
        label = events_domain.purchase_label(row["details"])[:40]
        return f"{_short(pd.to_datetime(row['transaction_date']).date())} · {label} · {amount}{extra}"


def scope_of(identity: Identity) -> Scope:
    scoped = identity.committee_scoped
    lines = frozenset(vp_committees.budget_ids_for(identity.committee_id)) if scoped else frozenset()
    can_edit = identity.can_write
    return Scope(
        scoped=scoped, lines=lines, title=vp_committees.title_for(identity.committee_id) if scoped else "",
        can_edit=can_edit, can_add=can_edit,
        plans=tuple(sorted(lines)) if scoped else None if identity.can(Role.TREASURER) else False,
        sent=identity.can(Role.OFFICER),
    )


def open_book(identity: Identity, today: date | None = None) -> Book:
    scope = scope_of(identity)
    bundle = repo.load_bundle()
    events = repo.load_events()
    committees = repo.load_committees()
    money = bundle.transactions
    if scope.scoped:
        money = money[pd.to_numeric(money["budget_category"], errors="coerce").isin(scope.lines)]
    opens = opens_on(identity, bundle)
    return Book(
        scope=scope, fresh=opens if is_fresh(identity, bundle, opens) else "", terms=bundle.terms, events=events, links=repo.load_event_links(), committees=committees,
        names=dict(zip(committees["CommitteeID"].astype(int), committees["Committee_Name"])),
        money=money, today=today or date.today(),
    )


# --- What the address asks for -----------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    semester: str = ""
    committee: int | None = None     # one committee's events (anyone but a VP)
    mine: bool = False               # a VP: only their own committee's events
    view: str = "month"
    month: str = ""                  # "2026-10"
    levels: tuple[str, ...] = USUAL_LEVELS
    order: str = ""
    event: int | None = None
    plan: int | None = None          # an event sent from a plan, open

    def href(self, **changes) -> str:
        """This view's address with some of it changed. Only what differs from the page's own start is written."""
        now = {**self.__dict__, **changes}
        query: list[tuple[str, str]] = []
        if now["semester"]:
            query.append(("semester", now["semester"]))
        if now["committee"] is not None:
            query.append(("committee", str(now["committee"])))
        if now["mine"]:
            query.append(("show", "mine"))
        if now["view"] == "list":
            query.append(("view", "list"))
        if now["month"] and now["view"] != "list":
            query.append(("month", now["month"]))
        if tuple(now["levels"]) != USUAL_LEVELS:
            query.append(("conf", ",".join(now["levels"]) or "none"))
        if now["order"] and now["view"] == "list":
            query.append(("sort", now["order"]))
        if now["event"] is not None:
            query.append(("event", str(now["event"])))
        elif now["plan"] is not None:
            query.append(("plan", str(now["plan"])))
        return ROUTE + (f"?{urlencode(query)}" if query else "")


def _whole(raw: object) -> int | None:
    text = str(raw or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 else None


def read(params, identity: Identity) -> Asked:
    """
    What a query string asks for. A VP naming a committee that is not theirs is
    refused here (`who.lines_for`); their own is read as "only my committee's events".
    """
    scope = scope_of(identity)
    committee = _whole(params.get("committee"))
    mine = params.get("show") == "mine"
    if scope.scoped:
        if committee is not None:
            who.lines_for(identity, committee)
            mine = True
        committee = None
    else:
        mine = False
    if "conf" in params:
        named = {part.strip().title() for part in str(params.get("conf")).split(",")}
        levels = tuple(level for level in LEVELS if level in named)
    else:
        levels = USUAL_LEVELS
    return Asked(
        semester=str(params.get("semester") or ""), committee=committee, mine=mine,
        view="list" if params.get("view") == "list" else "month",
        month=str(params.get("month") or ""), levels=levels,
        order=str(params.get("sort") or ""), event=_whole(params.get("event")), plan=_whole(params.get("plan")),
    )


# --- The page ----------------------------------------------------------------------------


def sync_status(book: Book) -> dict:
    """The two cards at the top: the calendar that is not connected, and where the events came from."""
    events = book.events
    calendar_id = None
    if not events.empty and events["calendar_id"].notna().any():
        calendar_id = str(events["calendar_id"].dropna().iloc[0])
    sources = []
    if not events.empty:
        grouped = events.groupby("source").agg(events=("event_id", "size"), synced=("synced_at", "max"))
        for source, row in grouped.iterrows():
            # Stored in UTC; shown in the club's own time.
            synced = pd.to_datetime(row["synced"], errors="coerce", utc=True)
            when = ""
            if not pd.isna(synced):
                local = synced.tz_convert(CAMPUS)
                when = f"{local:%b %d}, {local:%I:%M %p}".replace(", 0", ", ")
            sources.append({"name": str(source).split(": ", 1)[-1], "events": int(row["events"]), "when": when})
    sandbox = settings.is_sandbox()
    return {
        "calendar": f"{calendar_id[:14]}…{calendar_id.split('@')[-1]}" if calendar_id else "not found yet",
        "why_not": "The sandbox has no network" if sandbox else "Calendar sync isn't set up yet",
        "connect_help": ("Needs Google sign-in, which isn't available in the sandbox." if sandbox
                         else "Google Calendar sync isn't set up yet."),
        "count": len(events), "sources": sources,
    }


def semesters_with_events(book: Book, sent: list | tuple = ()) -> list[str]:
    stored = set(book.events["term_id"].dropna()) if not book.events.empty else set()
    planned, known = {s.semester for s in sent}, ordered_semesters(book.terms)
    # A plan can be for a semester the treasurer hasn't added yet, which comes after the ones there are.
    ahead = [s.semester for s in sorted(sent, key=lambda s: s.day) if s.semester not in known]
    return [s for s in known if term_id_for_semester(book.terms, s) in stored or s in planned] + list(dict.fromkeys(ahead))


def _current(book: Book, semesters: list[str]) -> str:
    """The latest semester that has an event on or before today; with none, the last one. A VP between terms: the next one."""
    if book.fresh in semesters:
        return book.fresh
    days = pd.to_datetime(book.events["event_date"]).dt.date
    started = set(book.events.loc[days <= book.today, "term_id"].dropna())
    return next((s for s in reversed(semesters) if term_id_for_semester(book.terms, s) in started), semesters[-1])


def _chip(book: Book, event, asked: Asked) -> dict:
    meta = []
    start = event["start_time"]
    if isinstance(start, str) and start:
        meta.append({"text": _clock(start)})
    if pd.notna(event["attendance"]):
        meta.append({"text": f"{int(event['attendance'])} came"})
    if event["Projected"] > 0:
        meta.append({"text": f"${event['Projected']:,.0f} projected", "tip": "What the committee put down for it in its plan"})
    if event["Spent"] > 0:
        meta.append({"text": f"${event['Spent']:,.0f}", "spent": True})
    if event["Inferred"] > 0:
        meta.append({"text": f"~${event['Inferred']:,.0f} unconfirmed", "tip": "Linked by the rules; not confirmed yet"})
    committee = int(event["committee_id"]) if pd.notna(event["committee_id"]) else None
    owner = book.names.get(committee, "") if committee is not None else ""
    location = event["location"] if isinstance(event["location"], str) else ""
    return {
        "id": int(event["event_id"]), "title": str(event["title"]), "meta": meta, "committee": committee,
        "tip": " · ".join(part for part in (str(event["title"]), location, owner) if part),
        "href": asked.href(event=int(event["event_id"]), plan=None),
        "note": not meta and not location.strip() and NOTE_WORDS.search(str(event["title"])) is not None,
        "past": event["day"] < book.today,
    }


def _sent_chip(book: Book, s: sentplans.Sent, asked: Asked) -> dict:
    """An event sent from a plan. What it costs is not known here, so it cannot be shown."""
    owner = book.names.get(s.committee_id, "")
    return {
        "id": f"plan-{s.id}", "title": s.title, "committee": s.committee_id, "href": asked.href(event=None, plan=s.id),
        "meta": ([{"text": _clock(s.start)}] if s.start else []) + [{"text": s.status}],
        "tip": " · ".join(part for part in (s.title, s.place, owner) if part), "note": False, "past": s.day < book.today, "tentative": not s.final,
    }


def _month(book: Book, rows: pd.DataFrame, asked: Asked, sent: list) -> dict | None:
    months = sorted({(day.year, day.month) for day in [*rows["day"], *(s.day for s in sent)]})
    if not months:
        return None
    keys = [f"{year}-{month:02d}" for year, month in months]
    usual = f"{book.today.year}-{book.today.month:02d}"
    # This month, else the next one with an event, else the last.
    chosen = asked.month if asked.month in keys else next((key for key in keys if key >= usual), keys[-1])
    year, month = months[keys.index(chosen)]
    chips: dict[date, list[dict]] = {}
    for _, event in rows.sort_values(["day", "start_time"], na_position="last").iterrows():
        chips.setdefault(event["day"], []).append(_chip(book, event, asked))
    for s in sent:
        chips.setdefault(s.day, []).append(_sent_chip(book, s, asked))
    weeks = []
    for week in calendar.Calendar(firstweekday=calendar.SUNDAY).monthdatescalendar(year, month):     # weeks start on Sunday, as on Plan
        days = []
        for day in week:
            inside = day.month == month
            drawn = chips.get(day, []) if inside else []
            days.append({"number": day.day if inside else "", "inside": inside, "today": day == book.today,
                         "weekend": day.weekday() >= 5, "chips": drawn})
        weeks.append(days)
    agenda = [{"weekday": f"{day:%a}", "number": day.day, "today": day == book.today, "chips": chips[day]}
              for day in sorted(chips) if (day.year, day.month) == (year, month)]
    present = set(rows["committee_id"].dropna().astype(int)) | {s.committee_id for s in sent}
    return {
        "tentative": any(not s.final for s in sent),
        "tabs": [{"label": f"{calendar.month_abbr[m]} {y}", "href": asked.href(month=key, event=None, plan=None), "on": key == chosen}
                 for (y, m), key in zip(months, keys)],
        "label": f"{calendar.month_name[month]} {year}", "weeks": weeks, "agenda": agenda,
        "legend": [{"committee": c, "name": book.names.get(c, "")} for c in COLOURED if c in present],
    }


def _list(book: Book, rows: pd.DataFrame, asked: Asked, sent: list) -> dict:
    drawn = []
    for _, event in rows.sort_values("day").iterrows():
        attendance = pd.to_numeric(event["attendance"], errors="coerce")
        spent = float(event["Spent"]) if event["Spent"] > 0 else None
        drawn.append({
            "id": int(event["event_id"]), "day": event["day"], "date": f"{event['day']:%a %b} {event['day'].day}",
            "title": str(event["title"]), "href": asked.href(event=int(event["event_id"]), plan=None),
            "committee": book.names.get(int(event["committee_id"]), "") if pd.notna(event["committee_id"]) else "",
            "location": _text(event["location"]),
            "attendance": None if pd.isna(attendance) else int(attendance),
            "spent": spent, "projected": float(event["Projected"]) if event["Projected"] > 0 else None,
            "each": spent / float(attendance) if spent and not pd.isna(attendance) and attendance else None,
            "status": _text(event["status"]),
        })
    drawn += [{"id": f"plan-{s.id}", "day": s.day, "date": f"{s.day:%a %b} {s.day.day}", "title": s.title, "href": asked.href(event=None, plan=s.id),
               "committee": book.names.get(s.committee_id, ""), "location": s.place, "attendance": None, "spent": None, "projected": None,
               "each": None, "status": s.status} for s in sent]
    drawn.sort(key=lambda row: row["day"])
    columns = [c for c in LIST if c.key != "projected" or book.scope.plans is not False]
    ordered, spec = tables.order(drawn, columns, asked.order)
    return {
        "projected": sum(row["projected"] or 0.0 for row in drawn) if book.scope.plans is not False else None,
        "rows": ordered, "headers": tables.headers(columns, spec, lambda order: asked.href(order=order, event=None, plan=None)),
        "spent": sum(row["spent"] or 0.0 for row in drawn),
        "came": sum(row["attendance"] or 0 for row in drawn),
    }


def _projected(plans: list[dict], rows: pd.DataFrame, asked: Asked) -> dict:
    """Every event in the plans, on the club calendar or not yet: what it was expected to cost, and what it has."""
    spent = dict(zip(rows["event_id"].astype(int), rows["Spent"]))
    drawn = [row | {"date": f"{row['day']:%a %b} {row['day'].day}" if row["day"] else "No date yet",
                    "spent": float(spent.get(row["event"], 0.0)) or None,
                    "panel": asked.href(event=row["event"]) if row["event"] in spent else asked.href(event=None, plan=row["id"]) if row["sent"] else ""} for row in plans]
    missing, n = sum(1 for row in drawn if not row["cost"]), len(drawn)
    return {
        "rows": drawn, "total": sum(row["cost"] for row in drawn), "spent": sum(row["spent"] or 0.0 for row in {r["event"] or id(r): r for r in drawn}.values()),
        "says": ("No events in the plan yet" if not n else f"{n:,} planned {'event' if n == 1 else 'events'}" + (f", {missing:,} with no cost yet" if missing else "")),
    }


def _matches(book: Book, suggestions: list, choices: list[int], asked: Asked) -> dict:
    """The table of purchases that may belong to an event, at the confidence levels asked for."""
    scope = book.scope
    shown = [s for s in suggestions if s.confidence in asked.levels]
    rows = []
    transactions = book.money.set_index("transactionid")
    for s in sorted(shown, key=lambda s: (-s.score, s.transaction_id)):
        charge = transactions.loc[s.transaction_id]
        rows.append({
            "charge": s.transaction_id, "event": s.event_id, "event_name": book.event_name(s.event_id),
            "ticked": s.confidence == events_domain.HIGH,
            "date": f"{pd.to_datetime(charge['transaction_date']):%b} {pd.to_datetime(charge['transaction_date']).day}",
            "purchase": events_domain.purchase_label(charge["details"])[:48],
            "amount": -float(charge["amount"]), "confidence": s.confidence, "why": s.reason,
        })
    return {
        "rows": rows,
        "levels": [{"label": level, "on": level in asked.levels,
                    "href": asked.href(levels=tuple(l for l in LEVELS if (l in asked.levels) != (l == level)), event=None, plan=None)}
                   for level in LEVELS],
        "choices": [{"id": event_id, "name": book.event_name(event_id)} for event_id in choices],
        "can_add": scope.can_add,
        "says": ("Tick Link to accept a match. If the event is wrong, pick the right one in the Event column; "
                 "changing it counts as accepting. To move or unlink a purchase later, open its event above."
                 if scope.can_add else "The treasurer links these."),
    }


def term_view(book: Book, asked: Asked) -> dict:
    """
    One semester's events as the page shows them, and what may be linked from it:
    `suggested` (purchase -> the event the rules chose) and `choices` (the events
    this person may book a purchase to). The link route checks against both.
    """
    scope = book.scope
    semesters = semesters_with_events(book, book.sent)
    if not semesters:
        return {"semesters": [], "suggested": {}, "choices": []}
    semester = asked.semester if asked.semester in semesters else _current(book, semesters)
    term_id = term_id_for_semester(book.terms, semester)
    rows = book.events[book.events["term_id"] == term_id].copy()
    rows["day"] = pd.to_datetime(rows["event_date"]).dt.date
    plans = projected.of_term(scope.plans, book.events, semester, book.names, scoped=scope.scoped)
    sent = [s for s in book.sent if s.semester == semester]
    present = sorted({int(c) for c in rows["committee_id"].dropna()} | {r["committee_id"] for r in plans.rows} | {s.committee_id for s in sent}, key=lambda c: book.names.get(c, ""))
    committee = asked.committee if asked.committee in present else None
    if scope.scoped:
        if asked.mine:
            rows = rows[rows["committee_id"].map(scope.is_mine).astype(bool)]
            sent = [s for s in sent if scope.is_mine(s.committee_id)]
    elif committee is not None:
        rows = rows[rows["committee_id"] == committee]
        sent = [s for s in sent if s.committee_id == committee]
    asked = Asked(**{**asked.__dict__, "semester": semester, "committee": committee})

    spending = events_domain.event_spending(book.money, book.links)
    rows = rows.merge(spending, on="event_id", how="left")
    rows["Projected"] = [plans.by_event.get(int(e), 0.0) for e in rows["event_id"]]
    rows["Spent"] = rows["Spent"].fillna(0.0)
    rows["Purchases"] = rows["Purchases"].fillna(0).astype(int)
    # `Spent` is confirmed links only; what the rules inferred is reported apart, so a guess never reads as a cost.
    rows["Inferred"] = rows["Inferred"].fillna(0.0)
    rows["InferredPurchases"] = rows["InferredPurchases"].fillna(0).astype(int)
    # Another committee's event shows no money to a VP, even one of their own purchases linked to it.
    mine = rows["committee_id"].map(scope.is_mine).astype(bool) if len(rows) else pd.Series(dtype=bool)
    rows.loc[~mine, ["Spent", "Purchases", "Inferred", "InferredPurchases"]] = 0

    # Minus the pairs somebody turned down on Charges, and charges filed there as needing no event.
    # Scoring every charge against every event is the slow part of this page (a fifth of a second on the sample
    # data, more on the real books), and its answer only changes when the data does, so it is kept (memo.py).
    # Matching is the treasurer's job, so a VP's page has no matches on it and none are worked out.
    suggestions = [] if scope.scoped else repo.open_suggestions(memo.kept(
        ("events.suggestions",), lambda: timing.sensible(
            events_domain.suggest_links(book.money, book.events, book.links, book.committees), book.money, book.events)))
    own_events = set(rows.loc[mine, "event_id"])
    term_suggestions = [s for s in suggestions if s.event_id in own_events]
    choices = [int(e) for e in rows.loc[mine].sort_values("day")["event_id"]]

    held = rows[rows["day"] <= book.today]
    attended = held["attendance"].dropna()
    total, past = len(rows) + len(sent), len(held) + sum(1 for s in sent if s.day <= book.today)
    costed = rows[rows["Spent"] > 0]
    to_review = [s for s in term_suggestions if s.confidence != events_domain.LOW]
    guessed = float(rows["Inferred"].sum())
    tiles = [
        {"label": "Events", "value": f"{total:,}", "note": f"{past:,} so far, {total - past:,} to come"},
        {"label": "Your spending linked" if scope.scoped else "Spending linked",
         "value": format_currency(float(costed["Spent"].sum())),
         "note": f"across {len(costed):,} events" + (f" · {format_currency(guessed)} not yet confirmed" if guessed > 0 else "")},
        {"label": "Average attendance", "value": f"{attended.mean():.0f}" if len(attended) else "—",
         "note": f"{len(attended):,} events with a count"},
    ]
    costs = None
    if scope.plans is not False:
        costs = _projected([r for r in plans.rows if committee is None or r["committee_id"] == committee], rows, asked)
        tiles.insert(1, {"label": "Your projected cost" if scope.scoped else "Projected cost", "value": format_currency(costs["total"]), "note": costs["says"]})
    if not scope.scoped:
        tiles.append({"label": "Purchases to match", "value": f"{len(to_review):,}", "note": "likely belong to an event"})
    return {
        "semesters": semesters, "semester": semester, "asked": asked,
        "committees": [{"id": c, "name": book.names.get(c, str(c))} for c in present], "committee": committee,
        "tiles": tiles, "projected": costs, "to_review": len(to_review),
        "month": _month(book, rows, asked, sent) if asked.view == "month" else None,
        "list": _list(book, rows, asked, sent) if asked.view == "list" else None,
        "matches": None if scope.scoped else _matches(book, term_suggestions, choices, asked),
        "suggested": {s.transaction_id: s.event_id for s in term_suggestions}, "choices": choices,
    }


# --- One event ---------------------------------------------------------------------------


def events_near(book: Book, day: date, *, exclude: int | None = None) -> list[int]:
    """Events this person may book money to, within a month of `day`, closest first."""
    days = pd.to_datetime(book.events["event_date"]).dt.date
    near = book.events[(days >= day - timedelta(days=30)) & (days <= day + timedelta(days=30))
                       & book.events["committee_id"].map(book.scope.is_mine).astype(bool)]
    near = near.assign(_gap=[abs((d - day).days) for d in days[near.index]]).sort_values(["_gap", "event_date"])
    return [int(e) for e in near["event_id"] if int(e) != exclude]


def money_near(book: Book, day: date) -> pd.DataFrame:
    """Spending posted from 10 days before an event to 30 after (cards post late)."""
    posted = pd.to_datetime(book.money["transaction_date"], errors="coerce").dt.date
    amount = pd.to_numeric(book.money["amount"], errors="coerce")
    window = book.money[(posted >= day - timedelta(days=10)) & (posted <= day + timedelta(days=30)) & (amount < 0)].copy()
    window["_gap"] = [abs((d - day).days) for d in posted[window.index]]
    return window.sort_values(["_gap", "transactionid"])


def _clock(value: object) -> str:
    """ "21:00" -> "9:00 PM". A bare hour ("7:00", typed as 7 on the sheet) doesn't say which half of the day, so it stays. """
    text = str(value).strip()
    try:
        return datetime.strptime(text, "%H:%M").strftime("%I:%M %p").lstrip("0") if len(text) == 5 else text
    except ValueError:
        return text


def _charge_row(row, event) -> dict:
    """
    One charge beside an event, in words: the day it was bought when the bank says so, and the day it posted only
    when that is another day, since the two being mixed up is what makes a match look wrong.
    """
    get = row.get if isinstance(row, pd.Series) else lambda name: getattr(row, name)
    details = "" if pd.isna(get("details")) else str(get("details"))
    posted = pd.to_datetime(get("transaction_date")).date()
    bought = events_domain.spend_day(details, posted)
    fits = timing.fit_event(details, bought, event)
    when = f"{fits.how} {bought:%a}, {bought:%b} {bought.day}, {fits.gap}"
    return {
        "charge": int(get("transactionid")), "label": events_domain.purchase_label(details)[:60],
        "amount": -float(pd.to_numeric(get("amount"), errors="coerce")), "when": when, "fits": fits.ok, "kind": timing.kind_of(details),
        "why": "" if fits.ok else fits.says, "posted": f"{posted:%a}, {posted:%b} {posted.day}" if posted != bought else "", "targets": [],
    }


def panel(book: Book, event_id: int) -> dict:
    """
    One event: what, when, who came, the purchases linked to it, and what this
    person may do to each. The four write routes check a request against the same
    answer (`linked`, `inferred`, `suggested`, `candidates`, `targets`), so a
    request can only name what the panel offered.
    """
    scope = book.scope
    event = book.event(event_id)
    if event is None:
        return {"missing": True, "id": event_id, "title": "Event"}
    day = pd.to_datetime(event["event_date"]).date()
    committee_id = event["committee_id"]
    owner = book.names.get(int(committee_id), "") if pd.notna(committee_id) else ""
    # The schedule sheets sometimes hold words ("Never", "TBD") in the time columns; only show what reads as a time.
    start, end = (_clock(event[k]) if pd.notna(event[k]) and any(ch.isdigit() for ch in str(event[k])) else None
                  for k in ("start_time", "end_time"))
    facts = [("When", f"{day:%A, %b} {day.day}" + (f", {start}" if start else "") + (f" to {end}" if start and end else ""))]
    if pd.notna(event["location"]):
        facts.append(("Where", str(event["location"])))
    if pd.notna(event["attendance"]):
        source = f" (from the {event['attendance_source']})" if pd.notna(event["attendance_source"]) else ""
        facts.append(("Who came", f"{int(event['attendance'])} people{source}"))
    named = dict(zip(book.terms["TermID"], book.terms["Semester"]))
    plans = projected.of_term(scope.plans, book.events, str(named.get(event["term_id"]) or ""), book.names, scoped=scope.scoped)
    if event_id in plans.by_event:
        facts.append(("Projected cost", format_currency(plans.by_event[event_id]) if plans.by_event[event_id] else "None put down yet"))
    facts += [(label, str(event[key])) for label, key in (("Run by", "owner"), ("For", "audience"), ("Progress", "status")) if pd.notna(event[key])]
    out = {
        "missing": False, "id": event_id, "title": str(event["title"]), "owner": owner or "No committee",
        "facts": facts,
        "description": str(event["description"]) if pd.notna(event["description"]) else "",
        "mine": scope.is_mine(committee_id), "can_add": scope.can_add, "can_edit": scope.can_edit,
        "linked": set(), "inferred": set(), "suggested": set(), "candidates": set(), "targets": {},
    }
    if not out["mine"]:
        out["hidden"] = f"What this event cost is visible to the {owner or 'committee'} VP and the treasurer."
        return out

    links = repo.load_event_links()
    here = links[links["event_id"] == event_id] if not links.empty else links
    link_rows = {int(r.transaction_id): r for r in here.itertuples()} if not links.empty else {}
    purchases = book.money[book.money["transactionid"].isin(list(link_rows))].sort_values("transaction_date")
    # A link the rules inferred is a guess until someone confirms it: the total counts confirmed purchases only.
    state = {tid: events_domain.INFERRED if str(getattr(r, "status", "confirmed")) not in ("confirmed", "nan", "None")
             else events_domain.CONFIRMED for tid, r in link_rows.items()}
    done, check, doubt, total = [], [], [], 0.0
    for row in purchases.itertuples():
        tid = int(row.transactionid)
        entry = _charge_row(row, event)
        if state.get(tid) == events_domain.INFERRED:
            (check if entry["fits"] else doubt).append(entry)
            out["inferred"].add(tid)
        else:
            total += entry["amount"]
            done.append(entry)
        if scope.can_edit:
            targets = events_near(book, pd.to_datetime(row.transaction_date).date(), exclude=event_id)
            entry["targets"] = [{"id": t, "name": book.event_name(t)} for t in targets]
            out["targets"][tid] = set(targets)
        out["linked"].add(tid)

    nearby = money_near(book, day)
    suggested = [] if scope.scoped else [
        s for s in repo.open_suggestions(timing.sensible(
            events_domain.suggest_links(nearby, book.events, links, book.committees), nearby, book.events))
        if s.event_id == event_id]
    for s in sorted(suggested, key=lambda s: -s.score):
        check.append(_charge_row(book.purchase(s.transaction_id), event))
        out["suggested"].add(s.transaction_id)
    per_person = (f", {format_currency(total / event['attendance'])} per person"
                  if total and pd.notna(event["attendance"]) and event["attendance"] else "")
    out.update(done=done, check=check, doubt=doubt, total=f"{format_currency(total)} confirmed{per_person}",
               # A night out the calendar doesn't have is the usual reason a bar tab has no event.
               social=bool(doubt) and all(r["kind"] == "bar" for r in doubt))

    if scope.can_add:
        elsewhere = dict(zip(links["transaction_id"].astype(int), links["event_id"].astype(int))) if not links.empty else {}
        candidates = [int(t) for t in nearby["transactionid"] if int(t) not in out["linked"]]
        first, last = day - timedelta(days=10), day + timedelta(days=30)
        out["candidates"] = set(candidates)
        out["add"] = {
            "options": [{"id": t, "name": book.purchase_name(t, f" (now on {book.event_name(elsewhere[t])})" if t in elsewhere else "")}
                        for t in candidates],
            "window": f"{_short(first)} to {_short(last)}",
            "help": ("Spending posted from 10 days before the event to 30 after. A purchase already on "
                     "another event moves here."),
        }
    return out


def sent_panel(book: Book, plan_id: int) -> dict:
    """An event a committee sent from its plan: what every VP may know of it, and a way to the plan for whoever may open it."""
    s = next((s for s in book.sent if s.id == plan_id), None)
    if s is None:
        return {"missing": True, "id": plan_id, "title": "Event"}
    start, end, owner = _clock(s.start) if s.start else "", _clock(s.end) if s.end else "", book.names.get(s.committee_id, "")
    facts = [("When", f"{s.day:%A, %b} {s.day.day}" + (f", {start}" if start else "") + (f" to {end}" if start and end else ""))]
    if s.place:
        facts.append(("Where", s.place))
    facts.append(("Stage", "Finalized" if s.final else "On calendar. Details may still change."))
    return {"missing": False, "id": plan_id, "title": s.title, "owner": owner or "No committee", "facts": facts, "description": "", "sent": True,
            "plan_href": projected.plan_href(s.semester, s.committee_id, s.id, scoped=book.scope.scoped) if book.scope.is_mine(s.committee_id) else ""}


# --- Reading a file to sync --------------------------------------------------------------


class Unreadable(Exception):
    def __init__(self, headline: str, detail: str = ""):
        super().__init__(headline)
        self.headline, self.detail = headline, detail


def stage(file_name: str, content: bytes, book: Book, email: str) -> dict:
    """Read a schedule workbook or a calendar file. Nothing is stored; the answer is what would be."""
    if not file_name.lower().endswith(KINDS):
        raise Unreadable("Could not read the file", "Choose an event schedule workbook (.xlsx) or a calendar export (.ics).")
    try:
        parsed = events_domain.parse_upload(content, file_name, book.terms)
    except Exception as problem:  # noqa: BLE001 - whatever the reader made of it, the person is told
        raise Unreadable("Could not read the file", f"{type(problem).__name__}: {problem}"[:300]) from problem
    if len(parsed.events) > MOST_EVENTS:
        raise Unreadable("That file has too many events", f"It lists {len(parsed.events):,}; the most taken at once is {MOST_EVENTS:,}.")
    known = set(book.events["external_key"]) if not book.events.empty else set()
    rows = [event.as_row() for event in parsed.events]
    new = sum(1 for row in rows if row["external_key"] not in known)
    return {
        "by": email, "file": file_name, "events": rows, "new": new, "known": len(rows) - new,
        "sheets": ", ".join(parsed.sheets_read) or "the file",
        "skipped": [f"{sheet}: skipped {count} rows dated outside that semester." for sheet, count in parsed.skipped_outside_term.items()],
        "notes": list(parsed.notes),
    }


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(who.signing_key(), salt="fmd-events-sync")


def seal(staged: dict) -> str:
    return _signer().dumps(staged)


def unseal(text: object, email: str) -> dict | None:
    """The events this text holds, if this site signed them for this person and they have not expired."""
    try:
        staged = _signer().loads(str(text or ""), max_age=HOURS * 3600)
    except BadData:
        return None
    if not isinstance(staged, dict) or staged.get("by") != email or not isinstance(staged.get("events"), list):
        return None
    return staged


name_of = upload.name_of
