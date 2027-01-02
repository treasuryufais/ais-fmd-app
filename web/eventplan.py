"""
What Events > Plan shows and what it lets each person do (`ais_fmd/views/EventPlan.py`):
next semester's events, planned from what the committee did before.

The suggestions are the shared recommender's (`ais_fmd.domain.event_recommender`), fed
the committee's own past events and its own transactions, as the Streamlit page feeds
it. The plan is the saved `planned_events` rows. This module reads both the way that
page does and turns them into what the template draws: the budget bar, the calendar (a
month, the whole semester or one week), the plan's table, the suggestion cards and the
editor.

There is one saved plan for a committee and a semester. Its VP and the treasurer open
the same rows and either may change them; nothing about the plan is kept per person
except the two things below.

Two things the Streamlit page keeps in its browser session are kept here in the signed
session cookie, for the same person and the same committee and semester only:

  * a day a suggestion was dragged to before it was added: at most `MOST_EDITS`
    suggestions, the oldest dropped;
  * the one change "Undo last change" would take back.

Who plans what: a VP plans their own committee only, and the money behind the
suggestions is their own committee's. The treasurer picks any VP committee. The
President looks and changes nothing.
"""

from __future__ import annotations

import calendar
import dataclasses
import hashlib
import inspect
import json
import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Callable
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pandas as pd

import apart
import attendance
import boot  # noqa: F401
import clubevents
import gators
import identity as who
import memo
import rough
import sentplans
import statements
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import event_explain, event_ideas, game_schedule, plan_costs, plan_details, vp_metrics
from ais_fmd.domain import event_recommender as recommender
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester, ordered_semesters

ROUTE = "/events/plan"
EDITS = "plan_edits"        # session: {"for": "<email>|<committee>|<semester>", "e": {<suggestion>: {"d": <day>}}}
UNDO = "plan_undo"          # session: {"for": the same, "kind", "label", ...}
MOST_EDITS = 8
MOST_UNDO = 900             # characters of JSON; a bigger undo is not kept (the cookie holds four thousand in all)
DEFAULT_SHARE = recommender.DEFAULT_BUDGET_SHARE
SPANS = (("month", "Month"), ("semester", "Semester"), ("week", "Week"))
CAMPUS = ZoneInfo("America/New_York")
PLANNED, SUGGESTED, SUGGESTED_OVER, CLUB, SENT = "planned", "suggested", "suggested_over_budget", "club", "sent"
SPORTS_KEY = "plan_sports"     # which games this person has switched on, kept in their session
_ORDER = {PLANNED: 0, SUGGESTED: 1, SUGGESTED_OVER: 2, CLUB: 3, SENT: 4}
_LEAD = {PLANNED: "Planned", SUGGESTED: "Suggested", SUGGESTED_OVER: "Suggested, over budget", CLUB: "On the club calendar", SENT: "Another committee's"}
MOST_PEOPLE, MOST_PER_HEAD, MOST_PLACE = 5000, 1000.0, 120
ROW_FIELDS = ("event_date", "title", "kind", "estimated_cost", "expected_attendance", "start_time", "end_time",
              "location", "fixed_cost", "per_head_cost", "source", "suggestion_key", "note", "cost_items", *plan_details.FIELDS)
_TIME = re.compile(r"^\s*(\d{1,2})(?::([0-5]\d))?\s*(?:([ap])\.?m\.?)?\s*$", re.I)


# --- Small words -----------------------------------------------------------------------------


def wk(key: str) -> str:
    """A suggestion's short name in an address or a form: ten characters of its key's hash."""
    return hashlib.md5(key.encode("utf-8")).hexdigest()[:10]  # noqa: S324 - a label, not a secret


def whole(amount: float) -> str:
    return f"{'-' if amount < 0 else ''}${abs(amount):,.0f}"


def fmt(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def blank(value) -> bool:
    return value is None or (isinstance(value, float) and pd.isna(value))


def text(value) -> str:
    return "" if blank(value) else str(value)


def clock(typed: str) -> tuple[str | None, bool]:
    """(normalised 'HH:MM' or None, valid). Takes 18:30, 6:30 PM and 7pm."""
    if not typed.strip():
        return None, True
    match = _TIME.match(typed)
    if not match or not (match.group(2) or match.group(3)):
        return None, False
    hour, half = int(match.group(1)), (match.group(3) or "").lower()
    if not (1 <= hour <= 12 if half else hour <= 23):
        return None, False
    if half:
        hour = hour % 12 + (12 if half == "p" else 0)
    return f"{hour:02d}:{match.group(2) or '00'}", True


def _clock12(typed: str | None) -> str | None:
    match = re.match(r"^\s*(\d{1,2}):(\d{2})", typed or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _short12(typed: str | None) -> str:
    """ "19:00" -> "7 PM", for a calendar's narrow days."""
    return (_clock12(typed) or "").replace(":00 ", " ")


# --- What a suggestion knows about itself ------------------------------------------------------


def _prof(rec, name: str, default=None):
    value = getattr(rec, name, None)
    if value is None:
        value = getattr(getattr(rec, "profile", None), name, None)
    return default if value is None else value


def no_cost(rec) -> bool:
    return rec.estimated_cost <= 0 or bool(getattr(rec, "excluded_from_total", False))


def _apart(rec, committee_id: int) -> bool:
    """Whether a suggestion is for something the budget does not pay for (apart.py)."""
    return apart.of({"kind": rec.kind, "title": rec.title}, committee_id) is not None


def to_come(planned: pd.DataFrame, opens: date) -> pd.DataFrame:
    """The planned events whose charges are not in the books yet, undated ones included."""
    if planned.empty:
        return planned
    days = pd.to_datetime(planned["event_date"], errors="coerce")
    return planned[days.isna() | (days >= pd.Timestamp(opens))]


def stays_out(rec) -> bool:
    """
    A suggestion the shared fit leaves out of the totals whatever is typed into it: one
    with no cost on record, or with a cost to check (`event_recommender.fit_to_budget`
    excludes by the kind's history, as it does for the Streamlit page).
    """
    return _prof(rec, "cost_level") == "none" or bool(_prof(rec, "check_reason"))


def happens(rec) -> str:
    level = _prof(rec, "happens_level")
    if level in ("reliable", "occasional", "rare"):
        return level
    seen = getattr(getattr(rec, "profile", None), "occurrences", None)
    if seen is None:
        return "reliable"
    return "reliable" if seen >= 5 else "occasional" if seen >= 3 else "rare"


def _evidence(rec) -> list[str]:
    lines = []
    for row in _prof(rec, "evidence_rows", ()) or ():
        try:
            when, name, people, linked, confirmed = row
        except (TypeError, ValueError):
            continue
        day = pd.to_datetime(when, errors="coerce")
        bits = [f"{fmt(day.date())}, {day.year}" if pd.notna(day) else str(when), str(name)]
        if people:
            bits.append(f"{int(people)} people")
        bits.append(f"{whole(float(confirmed))} confirmed" if confirmed
                    else f"{whole(float(linked))} linked, not confirmed" if linked else "no spending linked")
        lines.append(" · ".join(bits))
    return lines


# --- Who is looking ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Scope:
    scoped: bool                 # a VP: their own committee, always
    committee_id: int | None     # a VP's own
    can_edit: bool               # the treasurer, or a VP for their own committee
    can_games: bool              # the treasurer keeps the game schedule
    read_only: bool


def scope_of(identity: Identity) -> Scope:
    scoped = identity.committee_scoped
    return Scope(scoped=scoped, committee_id=identity.committee_id if scoped else None,
                 can_edit=identity.can_write or (scoped and not identity.read_only),
                 can_games=identity.can_write, read_only=identity.read_only)


def allowed_for(identity: Identity, committee_id: int) -> tuple[int, ...]:
    """
    The committees this person may plan for, as the repository is told: a VP's own, from
    who they are and never from the request, so the backend refuses another committee's
    plan even if a route let one through.
    """
    if identity.committee_scoped:
        return () if identity.committee_id is None else (int(identity.committee_id),)
    return (int(committee_id),)


def committees() -> dict[int, str]:
    """The committees that have a VP, by the budget line a plan is saved under."""
    return {int(c.budget_ids[0]): c.title for c in vp_committees.VP_COMMITTEES}


# --- What the address asks for -------------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    semester: str = ""
    committee: int | None = None
    month: tuple[int, int] | None = None
    span: str = "month"              # how much the calendar shows: a month, the whole semester, or one week
    week: date | None = None         # the Sunday the week showing starts on, when it is a week
    open: str = ""                   # "p:<id>", "s:<suggestion>", "c:<club event>", "new", "new:<date>",
                                     # "game:<date>", "game:<sport>:<date>", "idea:<n>": the editor
    suggest: bool = False            # the suggestions drawn on the calendar; off until asked for
    step: str = ""                   # "delete": the open planned event, asking first
    budget: float | None = None      # a budget to plan against when none is set (never saved)
    addall: bool = False             # "Add all that fit", asking first
    sheet: bool = False              # the plan as a spreadsheet, in the calendar's place

    def href(self, **changes) -> str:
        now = {**self.__dict__, **changes}
        query: list[tuple[str, str]] = []
        if now["semester"]:
            query.append(("semester", now["semester"]))
        if now["committee"] is not None:
            query.append(("committee", str(now["committee"])))
        if now["sheet"]:
            query.append(("as", "sheet"))
        if now["span"] != "month":
            query.append(("span", now["span"]))
        if now["month"] and now["span"] == "month":
            query.append(("month", f"{now['month'][0]}-{now['month'][1]:02d}"))
        if now["week"] and now["span"] == "week":
            query.append(("week", now["week"].isoformat()))
        if now["suggest"]:
            query.append(("suggest", "1"))
        if now["budget"] is not None:
            query.append(("budget", f"{now['budget']:.2f}".rstrip("0").rstrip(".")))
        if now["open"]:
            query.append(("open", now["open"]))
            if now["step"]:
                query.append(("step", now["step"]))
        elif now["addall"]:
            query.append(("addall", "1"))
        return ROUTE + (f"?{urlencode(query)}" if query else "")

    def closed(self) -> str:
        return self.href(open="", step="", addall=False)


def _whole_number(raw: object) -> int | None:
    typed = str(raw or "").strip()
    return int(typed) if typed.isascii() and typed.isdigit() and len(typed) <= 9 else None


def _month_of(raw: object) -> tuple[int, int] | None:
    typed = str(raw or "")
    if len(typed) == 7 and typed[4] == "-" and typed[:4].isdigit() and typed[5:].isdigit() and 1 <= int(typed[5:]) <= 12:
        return int(typed[:4]), int(typed[5:])
    return None


def week_start(day: date) -> date:
    """The Sunday a day's week starts on: the calendar's weeks run Sunday to Saturday."""
    return day - timedelta(days=(day.weekday() + 1) % 7)


def _week_of(raw: object) -> date | None:
    try:
        day = date.fromisoformat(str(raw or "").strip())
    except ValueError:
        return None
    return week_start(day)


def _amount(raw: object, most: float) -> float | None:
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return round(value, 2) if value == value and 0 <= value <= most else None  # NaN is not equal to itself


def read(params, identity: Identity) -> Asked:
    """
    What a query string asks for. A VP's committee is always their own: naming any
    other is refused here (`who.lines_for`), on the server, whatever the page showed.
    """
    committee = _whole_number(params.get("committee"))
    if identity.committee_scoped:
        if committee is not None:
            who.lines_for(identity, committee)
        committee = None
    elif committee not in committees():
        committee = None
    span = str(params.get("span") or "month")
    opened = str(params.get("open") or "")[:60]
    if not re.fullmatch(r"p:\d{1,9}|s:[0-9a-f]{10}|c:\d{1,9}|new|new:\d{4}-\d{2}-\d{2}|idea:\d{1,3}|" + gators.REF, opened):
        opened = ""
    budget = _amount(params.get("budget"), 1_000_000.0) if params.get("budget") not in (None, "") else None
    return Asked(
        semester=str(params.get("semester") or "")[:40], committee=committee, month=_month_of(params.get("month")),
        span=span if span in dict(SPANS) else "month", week=_week_of(params.get("week")),
        open=opened, step="delete" if params.get("step") == "delete" and opened.startswith("p:") else "",
        suggest=params.get("suggest") == "1", budget=budget, addall=params.get("addall") == "1", sheet=params.get("as") == "sheet",
    )


# --- Everything the page is built from -----------------------------------------------------------


def semester_options(today: date, terms: pd.DataFrame) -> tuple[list[str], str]:
    """Semesters worth planning: this one, the next few, and any the treasurer set up that haven't ended."""
    season = "Spring" if today.month <= 4 else "Summer" if today.month <= 7 else "Fall"
    this = f"{season} {today.year}"
    following = plan.next_semester_name(this) or this
    # In the month a term starts, the term in hand is still the one being planned.
    first = this if today.month in (1, 5, 8) else following
    names = [this, following]
    for _ in range(2):
        names.append(plan.next_semester_name(names[-1]) or names[-1])
    for name in ordered_semesters(terms):
        window = date_range_for_semester(terms, name)
        if window is not None and pd.Timestamp(window[1]).date() >= today:
            names.append(name)
    return sorted(dict.fromkeys(names), key=rough.season_year), first


@dataclass
class Book:
    scope: Scope
    asked: Asked                     # as asked, with the semester and committee settled
    state: str                       # "unassigned", "no-window", "cannot-save" or "plan"
    today: date
    opens: date = date.min           # the first day the statement uploads have not caught up with (statements.py)
    owner: str = ""                  # whose session things (edits, undo) these are: "<email>|<committee>|<semester>"
    semesters: list[str] = field(default_factory=list)
    semester: str = ""
    committee_id: int = 0
    title: str = ""
    allowed: tuple[int, ...] = ()
    window: tuple[date, date] | None = None
    budget: float = 0.0              # the committee's own budget for the semester (0: none set)
    spent: float = 0.0               # what is already booked to the committee in the semester
    ahead: float = 0.0               # what the planned events not in the books yet should cost, of the budget's own
    allotted: float = 0.0            # the budget as the treasurer set it, before money left over from formal or merch
    extra: str = ""                  # the sentence about that money
    apart: dict | None = None        # formal, merch and Passport, which the budget does not pay for (apart.py)
    fallback: tuple[str, float] | None = None
    planning_budget: float = 0.0
    saved_share: float = DEFAULT_SHARE
    dismissed: set[str] = field(default_factory=set)
    rows: list[dict] = field(default_factory=list)       # the plan
    planned: pd.DataFrame = field(default_factory=pd.DataFrame)
    planned_cost: float = 0.0
    profiles: list = field(default_factory=list)
    recs: list = field(default_factory=list)
    by_wk: dict = field(default_factory=dict)
    fit: object = None
    club: pd.DataFrame = field(default_factory=pd.DataFrame)
    games: pd.DataFrame = field(default_factory=pd.DataFrame)
    sent: list = field(default_factory=list)             # what other committees sent to the calendar (sentplans.py)
    schedule: gators.Schedule = field(default_factory=gators.Schedule)     # every sport's games inside the semester
    sports: tuple[str, ...] = gators.USUAL               # which of them this person has switched on
    ideas: list[str] = field(default_factory=list)
    edits: dict = field(default_factory=dict)            # where this person dragged suggestions to, by short name
    explainer: bool = False
    charges: pd.DataFrame = field(default_factory=pd.DataFrame)      # everything booked to the committee, every semester
    terms: list[str] = field(default_factory=list)       # every semester on record, oldest first
    position: Callable[[str], tuple[float, float, float]] | None = None      # a semester's (budget, spent, set by the treasurer)

    def row(self, planned_id: int) -> dict | None:
        return next((r for r in self.rows if int(r["planned_event_id"]) == int(planned_id)), None)

    def club_row(self, event_id: int) -> dict | None:
        """An event on the club calendar inside the semester, any committee's."""
        if self.club.empty:
            return None
        match = self.club[self.club["event_id"].astype(int) == int(event_id)]
        return None if match.empty else match.iloc[0].to_dict()

    def planned_for(self, suggestion_key: str) -> dict | None:
        """The planned event made from a game day or a club calendar event, if there is one."""
        return next((r for r in self.rows if r.get("suggestion_key") == suggestion_key), None)

    def in_window(self, day: date) -> bool:
        return self.window is not None and self.window[0] <= day <= self.window[1]


def _load(loader, *args):
    """Saved rows, or None where this deployment can't store them yet."""
    try:
        return loader(*args)
    except Exception:  # noqa: BLE001 - a missing table is a deployment state, not an error
        return None


def _edited(rec, edit: dict, window: tuple[date, date]):
    """A suggestion on the day this person dragged it to, before adding it."""
    if not edit.get("d"):
        return rec
    try:
        moved = date.fromisoformat(str(edit["d"]))
    except ValueError:
        return rec
    return dataclasses.replace(rec, event_date=moved) if window[0] <= moved <= window[1] else rec


def edits_for(session: dict, owner: str) -> dict:
    held = session.get(EDITS)
    if not isinstance(held, dict) or held.get("for") != owner or not isinstance(held.get("e"), dict):
        return {}
    return {str(k): dict(v) for k, v in held["e"].items() if isinstance(v, dict)}


def keep_edits(session: dict, owner: str, edits: dict) -> None:
    """Store what was typed into suggestions; the oldest go once there are more than `MOST_EDITS`."""
    kept = {k: v for k, v in edits.items() if v}
    while len(kept) > MOST_EDITS:
        kept.pop(next(iter(kept)))
    if kept:
        session[EDITS] = {"for": owner, "e": kept}
    else:
        session.pop(EDITS, None)


def undo_for(session: dict, owner: str) -> dict | None:
    held = session.get(UNDO)
    return held if isinstance(held, dict) and held.get("for") == owner and held.get("kind") else None


def keep_undo(session: dict, owner: str, kind: str, label: str, **more) -> bool:
    """Remember how to take the last change back. False when it is too big to carry, and then nothing is offered."""
    slot = {"for": owner, "kind": kind, "label": label[:160], **more}
    if len(json.dumps(slot, default=str)) > MOST_UNDO:
        session.pop(UNDO, None)
        return False
    session[UNDO] = slot
    return True


def reread() -> None:
    """
    Read the plan from the database the next time it is asked for. Two VPs may share a plan, and the
    host may answer each from its own copy of the site, whose memory of the plan can be a minute old.
    """
    for kept in (repo._planned_events, repo._event_plan_settings):  # noqa: SLF001 - only the plan, not every table
        kept.clear()


def stamp(row: dict | None) -> str:
    """A fingerprint of a planned event as it was drawn, so a save over somebody else's change is noticed."""
    if row is None:
        return ""
    said = {k: row.get(k) for k in ROW_FIELDS} | {"event_date": text(row.get("event_date"))[:10]}
    # A whole number reads as 20 or 20.0 by what the other rows hold.
    said |= plan_details.clean(row)
    said |= {k: float(said[k] or 0) for k in ("estimated_cost", "expected_attendance", "fixed_cost", "per_head_cost")}
    return hashlib.sha256(json.dumps(said, default=str, sort_keys=True).encode()).hexdigest()[:16]


def by_other(row: dict, email: str) -> str:
    """Who last changed this event, when that is not the person asking."""
    by = text(row.get("updated_by"))
    return "" if by and by == email else (by or "Someone else")


def open_book(identity: Identity, asked: Asked, session: dict | None = None, today: date | None = None) -> Book:
    today = today or date.today()
    scope = scope_of(identity)
    if scope.scoped and scope.committee_id is None:
        return Book(scope=scope, asked=asked, state="unassigned", today=today)
    bundle = repo.load_bundle()
    options, first = semester_options(today, bundle.terms)
    semester = asked.semester if asked.semester in options else first
    if scope.scoped:
        committee_id = int(scope.committee_id)
        title = vp_committees.title_for(committee_id)
    else:
        choices = committees()
        committee_id = asked.committee if asked.committee in choices else (5 if 5 in choices else next(iter(choices)))
        title = choices[committee_id]
    asked = dataclasses.replace(asked, semester=semester, committee=None if scope.scoped else committee_id)
    book = Book(scope=scope, asked=asked, state="plan", today=today, semesters=options, semester=semester,
                committee_id=committee_id, title=title, allowed=allowed_for(identity, committee_id),
                owner=f"{identity.email}|{committee_id}|{semester}")

    known = date_range_for_semester(bundle.terms, semester)
    book.window = ((pd.Timestamp(known[0]).date(), pd.Timestamp(known[1]).date()) if known is not None
                   else event_ideas.guess_window(semester))
    if book.window is None:
        book.state = "no-window"
        return book
    reread()
    planned = _load(repo.load_planned_events, (committee_id,), semester)
    if planned is None:
        book.state = "cannot-save"
        return book

    line_ids = vp_committees.budget_ids_for(committee_id)
    line_names = [committee_name(c) for c in line_ids]
    all_events = repo.load_events()
    links = _load(repo.load_event_links)
    if links is None:
        links = pd.DataFrame(columns=["transaction_id", "event_id", "status", "confidence"])
    money = bundle.transactions
    if money is not None and not money.empty:
        money = money[pd.to_numeric(money["budget_category"], errors="coerce").isin(line_ids)]
    mine = all_events[all_events["committee_id"].isin(line_ids)] if not all_events.empty else all_events
    # What this committee has held before, and what each kind cost: read from the whole history each time, and the
    # same until the data changes, so it is kept (memo.py), one committee at a time. This page is drawn again on
    # every Add, Edit and Skip, so the saving is felt on each of them.
    book.profiles = memo.kept(("plan.profiles", committee_id, today),
                              lambda: recommender.build_profiles(mine, links, money, bundle.terms, committee_id, today=today))
    if not all_events.empty:
        days = pd.to_datetime(all_events["event_date"], errors="coerce").dt.date
        inside = days.map(lambda d: d is not None and not pd.isna(d) and book.window[0] <= d <= book.window[1])
        book.club = all_events[inside].copy()
        book.club["day"] = days[book.club.index]

    # Read again with the plan, above: another committee may have just sent something.
    book.sent = [s for s in sentplans.load(all_events, semester)
                 if s.committee_id != committee_id and book.window[0] <= s.day <= book.window[1]]

    def position(name: str) -> tuple[float, float, float]:
        """The committee's budget for a semester, what it has already spent of it, and what the treasurer set."""
        return memo.kept(("plan.position", committee_id, name, today), lambda: worked_out(name))

    def worked_out(name: str) -> tuple[float, float, float]:
        try:
            summary = budget_domain.budget_vs_actual(bundle.transactions, bundle.budgets, bundle.terms, name)
            found = vp_metrics.rollup(summary, line_names)
            return float(found["budget"] or 0.0), float(found["spent"] or 0.0), float(found["allotted"] or 0.0)
        except Exception:  # noqa: BLE001 - a semester with no terms row has no budget
            return 0.0, 0.0, 0.0

    def budget_for(name: str) -> float:
        return position(name)[2]        # a rough budget is what was set, not what a past formal made

    book.budget, book.spent, book.allotted = position(semester)
    book.charges, book.terms, book.position = money if money is not None else pd.DataFrame(), ordered_semesters(bundle.terms), position
    if book.budget <= 0:
        book.fallback = rough.latest(bundle.terms, semester, budget_for)

    book.planned = planned
    book.rows = [] if planned.empty else [{k: (None if blank(v) else v) for k, v in row.items()} for row in planned.to_dict("records")]
    book.planned_cost = float(sum(float(r.get("estimated_cost") or 0) for r in book.rows))
    # Events still to come, and past ones until the treasurer uploads the statements holding their charges.
    book.opens = statements.open_from(today)
    ours, away = apart.split(planned, committee_id)
    book.ahead = float(event_ideas.projection(book.budget, book.spent, ours, today=book.opens)["ahead"])
    book.apart = apart.table(bundle, line_ids, committee_id, semester, to_come(away, book.opens))
    book.extra = apart.extra(apart.charges(bundle, line_ids, semester)) if book.budget > book.allotted else ""
    settings = _load(repo.load_event_plan_settings, committee_id, semester) or {}
    book.saved_share = float(settings.get("budget_share", DEFAULT_SHARE))
    book.dismissed = {str(k) for k in settings.get("dismissed_keys") or []}
    if book.budget > 0:
        book.planning_budget = book.budget
    else:
        book.planning_budget = asked.budget if asked.budget is not None else float(book.fallback[1]) if book.fallback else 0.0
    games = _load(repo.load_game_schedule, semester)
    book.games = games if games is not None else pd.DataFrame()
    book.schedule = gators.schedule(book.window, semester, book.games)
    book.sports = gators.picked((session or {}).get(SPORTS_KEY))
    # Tailgates and watch parties are football's.
    game_list = [{"date": g.day, "opponent": g.opponent, "venue": g.venue} for g in book.schedule.of("football")]

    accepted = inspect.signature(recommender.recommend).parameters
    # One searchable list, so it holds everything the committee has held: one-offs and free outings too.
    extra: dict = {name: True for name in ("include_one_offs", "include_free") if name in accepted}
    if "games" in accepted:
        extra["games"] = game_list
    recs: list = []
    if book.profiles:
        recs = recommender.recommend(
            book.profiles, semester, book.window, planned=planned if not planned.empty else None,
            dismissed=frozenset(book.dismissed), club_events=book.club if not book.club.empty else None, **extra)
    book.edits = edits_for(session or {}, book.owner)
    recs = [_edited(r, book.edits.get(wk(r.key), {}), book.window) for r in recs]
    # Suggestions for the formal, merch or Passport are not the budget's to fit.
    away_recs = [r for r in recs if _apart(r, committee_id)]
    recs = [r for r in recs if not _apart(r, committee_id)]
    book.fit = recommender.fit_to_budget(recs, book.planning_budget, book.saved_share, planned_cost=book.spent + book.ahead)
    away_recs = [replace(r, within_budget=True) for r in away_recs]
    book.recs = sorted([*(book.fit.recommendations or recs), *away_recs], key=lambda r: (r.event_date, r.title))
    book.by_wk = {wk(r.key): r for r in book.recs}
    book.explainer = event_explain.available()

    if committee_id == 5:
        ideas = _load(repo.load_event_ideas, committee_id, semester.split(" ")[0].title())
        if ideas is not None and not ideas.empty:
            book.ideas = [str(i) for i in ideas[~ideas["done"].astype(bool)]["idea"].tolist()]
    return book


# --- The top: budget, spent, planned, left -------------------------------------------------------


def _top(book: Book) -> dict:
    """Four figures and one bar the length of the budget: spent (solid), planned (striped), left (empty)."""
    fit, scope = book.fit, book.scope
    total, spent, ahead, target, share = book.planning_budget, book.spent, book.ahead, fit.target, book.saved_share
    assumed = book.budget <= 0
    left, room = total - spent - ahead, target - spent - ahead
    word = "rough budget" if assumed else "budget"
    whose = "your" if scope.scoped else f"{book.title}'s"
    if not assumed:
        source = f"Set by the treasurer for {book.semester}."
    elif book.fallback and abs(total - float(book.fallback[1])) < 0.005:
        source = rough.says(rough.Rough(book.semester, *book.fallback), book.title)
    else:
        source = "The figure you typed under Budget settings. It isn't saved as a budget."
    figures, bar, say = [], None, ""
    if total > 0:
        figures = [
            {"label": "Rough budget" if assumed else "Budget", "amount": whole(total), "swatch": "", "tip": source},
            {"label": "Spent", "amount": whole(spent), "swatch": "spent",
             "tip": f"Charges already booked to {book.title} in {book.semester}."},
            {"label": "Planned", "amount": whole(ahead), "swatch": "ahead",
             "tip": "What the planned events should cost, without formal, merch and Passport. A past event stays here until the treasurer uploads the "
                    "statements that hold its charges. Then those count under Spent instead."},
            {"label": "Left" if left >= 0 else "Over budget", "amount": whole(abs(left)), "swatch": "left", "big": True,
             "warn": left < 0, "tip": "Budget, less what is spent and what is planned."},
        ]
        scale = max(total, spent + ahead, 1.0)
        pct = lambda amount: max(0.0, min(100.0, amount / scale * 100))  # noqa: E731
        tick = pct(target)
        bar = {
            "spent": f"{pct(spent):.2f}", "ahead": f"{pct(ahead):.2f}", "tick": f"{tick:.2f}",
            # Shifted by as much of its own width as the tick is along the bar, the label never leaves the bar.
            "shift": f"-{tick:.2f}%", "tick_label": f"Plan up to here ({share:.0%})",
            "says": (f"Of a {whole(total)} {word}: {whole(spent)} spent, {whole(ahead)} planned, "
                     + (f"{whole(left)} left." if left >= 0 else f"over by {whole(-left)}.")),
        }
        if left < 0:
            say = f"{'Your' if scope.scoped else 'This'} plan costs more than the budget. Move, trim or remove something."
        elif room < 0:
            say = f"{whole(-room)} past the {share:.0%} mark. It still fits the budget, with less kept for surprises."
        else:
            say = f"{'You' if scope.can_edit else 'The committee'} can plan about {whole(room)} more."
    missing = sum(1 for r in book.rows if float(r.get("estimated_cost") or 0) <= 0)
    held = [r for r in book.rows if apart.of(r, book.committee_id) is None and pd.notna(day := pd.to_datetime(r.get("event_date"), errors="coerce"))
            and statements.waiting(day.date(), book.today, book.opens)]
    owed = sum(float(r.get("estimated_cost") or 0) for r in held)
    return {
        "waiting": (f"{plural(len(held), 'past event')} ({whole(owed)}) {'is' if len(held) == 1 else 'are'} waiting for the treasurer's transaction log, "
                    f"so {'it still counts' if len(held) == 1 else 'they still count'} as planned.") if held else "",
        "heading": f"{whose[0].upper()}{whose[1:]} {word} for {book.semester}", "figures": figures, "bar": bar, "say": say,
        "source": source if total > 0 else "", "extra": book.extra,
        "kept": f"Plans stop at {share:.0%} of the budget, so {1 - share:.0%} is kept for charges nobody planned.",
        "empty": "" if total > 0 else "Type a budget under Budget settings to see how much you can plan.",
        "notes": (f"{plural(missing, 'planned event')} {'has' if missing == 1 else 'have'} no cost yet, so Planned is low."
                  if missing else ""),
        "settings_open": total <= 0 and assumed,
        "budget_set": (f"{book.title}'s budget for {book.semester} is {format_currency(book.allotted)}, set by the treasurer. {book.extra}".strip()
                       if book.budget > 0 else ""),
        "assumed": f"{total:.2f}" if assumed else "",
        "share": int(round(share * 100)),
        "share_says": f"Share: {share:.0%}" + (" (default)" if abs(share - DEFAULT_SHARE) < 0.001 else f" (the default is {DEFAULT_SHARE:.0%})"),
    }


# --- The calendar --------------------------------------------------------------------------------


def _meta(cost_text: str, people, over: bool = False) -> str:
    return " · ".join((["Over budget"] if over else []) + [cost_text] + ([f"~{int(people)} people"] if people else []))


def _detail(cost_text: str, people) -> str:
    return cost_text + (f", about {int(people)} people" if people else "")


def _items(book: Book, asked: Asked) -> list[dict]:
    """Everything on the semester's calendar: the plan, the suggestions once asked for, and what the club already has on."""
    items = []
    linked = {plan_costs.club_event_id(r.get("suggestion_key")) for r in book.rows}
    # An event held from the plan goes on the club calendar when its attendance is saved (attendance.py), unlinked.
    own = {attendance.key_of(r) for r in book.rows}
    for row in book.rows:
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.isna(day):
            continue
        cost = float(row.get("estimated_cost") or 0)
        said = whole(cost) if cost > 0 else "No cost yet"
        people, details = row.get("expected_attendance"), plan_details.clean(row)
        waits = statements.waiting(day.date(), book.today, book.opens)
        stage = plan_details.stage_of(row)
        asks = [word for on, word in ((details["room_requested"], "room requested"), (details["marketing_requested"], "marketing requested")) if on]
        items.append({"id": f"p:{int(row['planned_event_id'])}", "day": day.date(), "title": str(row["title"]),
                      "at": "", "place": " · ".join(t for t in (text(row.get("location")), f"~{int(people)} people" if people else "") if t),
                      "meta": ", ".join(t for t in (_short12(text(row.get("start_time"))), said) if t), "state": PLANNED, "warn": False,
                      "stage": stage, "owner": details["owner"], "room": details["room_requested"], "marketing": details["marketing_requested"],
                      "detail": ", ".join([_detail(said.lower() if cost <= 0 else said, people), *asks,
                                           *([f"owner {details['owner']}"] if details["owner"] else [])]),
                      "waiting": statements.WAITING if waits else "",
                      "tip": f"{plan_details.STAGES[stage]}: {row['title']}. " + (f"{statements.WAITING_LONG} " if waits else "")
                             + ("Drag to move, click to edit." if book.scope.can_edit else "Click to view.")})
    for rec in book.recs if asked.suggest else []:
        nocost = no_cost(rec)
        said = "No cost yet" if nocost else whole(rec.estimated_cost)
        items.append({"id": f"s:{wk(rec.key)}", "day": rec.event_date, "title": rec.title,
                      "at": _clock12(text(rec.start_time)) or "", "place": text(rec.location),
                      "meta": _meta(said, rec.expected_attendance, not rec.within_budget), "warn": nocost,
                      "detail": _detail(said.lower() if nocost else said, rec.expected_attendance),
                      "state": SUGGESTED if rec.within_budget else SUGGESTED_OVER,
                      "tip": f"Suggestion, not planned yet: {rec.reason}"})
    for event in book.club.itertuples():
        if int(event.event_id) in linked or getattr(event, "external_key", None) in own:
            continue                    # it is in the plan: one chip, not two
        starts = text(getattr(event, "start_time", ""))
        items.append({"id": f"c:{int(event.event_id)}", "day": event.day, "title": str(event.title),
                      "at": _clock12(starts) or "", "place": text(getattr(event, "location", "")),
                      "meta": _clock12(starts) or starts, "state": CLUB, "warn": False, "detail": "",
                      "tip": f"On the club calendar: {event.title}." + (" Click to add costs." if book.scope.can_edit else "")})
    for s in book.sent:
        whose = committees().get(s.committee_id) or committee_name(s.committee_id)
        items.append({"id": f"x:{s.id}", "day": s.day, "title": s.title, "at": "", "place": s.place, "meta": ", ".join(t for t in (_short12(s.start), whose) if t),
                      "state": SENT, "warn": False, "detail": "", "tip": f"{whose}: {s.title}. {s.status}.",
                      "href": clubevents.Asked(semester=book.semester, month=f"{s.day:%Y-%m}", plan=s.id).href()})
    return items


def _chip(item: dict, book: Book, asked: Asked) -> dict:
    state, editable = item["state"], book.scope.can_edit
    bits = [item["title"], fmt(item["day"])] + ([item["detail"] or item["meta"]] if (item["detail"] or item["meta"]).strip() else []) \
        + ([item["waiting"].lower()] if item.get("waiting") else [])
    keys = {PLANNED: " Enter to edit. Alt plus arrow keys move it." if editable else " Enter to view.",
            SUGGESTED: " Enter or plus opens it filled in, ready to add." if editable else " Enter to view.",
            SUGGESTED_OVER: " Enter or plus opens it filled in, ready to add." if editable else " Enter to view.",
            CLUB: " Enter to add costs." if editable else " Enter to view.", SENT: " Enter to see it in Events."}[state]
    href = item.get("href") or asked.href(open=item["id"], step="", addall=False)
    return {
        "id": item["id"], "state": state, "title": item["title"], "meta": item["meta"], "warn": item["warn"],
        "waiting": item.get("waiting", ""), "away": state == SENT,
        "stage": item.get("stage", ""), "owner": item.get("owner", ""), "room": item.get("room", False), "marketing": item.get("marketing", False),
        # The semester's chips show the title only, so the rest is in the tooltip there.
        "tip": item["tip"] + (f" ({item['detail'] or item['meta']})" if asked.span == "semester" and (item["detail"] or item["meta"]).strip() else ""),
        # A club event's own line is its time, so the wider line does not say the time again.
        "more": " · ".join(bit for bit in (item["at"] if item["at"] != item["meta"] else "", item["place"]) if bit),
        "says": f"{plan_details.STAGES[item['stage']] if state == PLANNED else _LEAD[state]}: {', '.join(bits)}.{keys}", "href": href,
        "draggable": editable and state not in (CLUB, SENT),
        # The + on a suggestion opens it filled in, ready to change before it is added.
        "pick": href if editable and state in (SUGGESTED, SUGGESTED_OVER) else "",
    }


def _calendar(book: Book, asked: Asked) -> tuple[dict, Asked]:
    """
    The calendar at the span the address asks for: one month, the whole semester as
    one run of weeks, or a single week with room for each event's time and place.
    Every span is the same grid of days, so dragging and the keyboard work alike in
    all three, and in the semester a drag crosses months.
    """
    scope, low, high = book.scope, book.window[0], book.window[1]
    items = _items(book, asked)
    dated = [pd.to_datetime(r.get("event_date"), errors="coerce") for r in book.rows]
    firsts = [d.date() for d in dated if pd.notna(d)] + [r.event_date for r in book.recs] + (
        [] if book.club.empty else [d for d in book.club["day"] if d >= book.today])
    start = min(firsts) if firsts else (book.today if low <= book.today <= high else low)
    month = asked.month or (start.year, start.month)
    month = min(max(month, (low.year, low.month)), (high.year, high.month))
    week = min(max(asked.week or week_start(start), week_start(low)), week_start(high))
    asked = dataclasses.replace(asked, month=month, week=week)
    first = date(month[0], month[1], 1)
    span = asked.span

    def step(delta: int) -> tuple[int, int]:
        index = month[0] * 12 + (month[1] - 1) + delta
        return index // 12, index % 12 + 1

    by_day: dict[date, list[dict]] = {}
    for item in sorted(items, key=lambda i: (_ORDER[i["state"]], i["title"].lower(), i["id"])):
        by_day.setdefault(item["day"], []).append(item)

    if span == "semester":
        rows = [[week_start(low) + timedelta(days=7 * n + d) for d in range(7)]
                for n in range((week_start(high) - week_start(low)).days // 7 + 1)]
        shown = lambda day: low <= day <= high  # noqa: E731
    elif span == "week":
        rows = [[week + timedelta(days=d) for d in range(7)]]
        shown = lambda day: low <= day <= high  # noqa: E731
    else:
        rows = calendar.Calendar(firstweekday=calendar.SUNDAY).monthdatescalendar(*month)
        shown = lambda day: day.month == month[1]  # noqa: E731

    # A game already in the plan has its own chip, so its line would say it twice.
    games: dict[date, list[dict]] = {}
    for game in book.schedule.shown(book.sports):
        line = _game_line(book, asked, game)
        if not line["planned"]:
            games.setdefault(game.day, []).append(line)

    weeks, labelled = [], set()
    for row in rows:
        cells = []
        for day in row:
            inside = shown(day)
            chips = [_chip(i, book, asked) for i in by_day.get(day, [])] if inside else []
            # In the semester, the first day shown of each month carries the month's name.
            starts_month = span == "semester" and inside and (day.year, day.month) not in labelled
            if starts_month:
                labelled.add((day.year, day.month))
            cells.append({
                "date": day.isoformat(), "inside": inside, "today": day == book.today,
                "weekend": day.weekday() >= 5, "empty": inside and not chips, "chips": chips, "games": games.get(day, []) if inside else [],
                "name": f"{day:%A}, {day:%B} {day.day}" + (", today" if day == book.today else ""),
                "month": f"{day:%b}" if starts_month or (span == "week" and inside) else "",
                "odd": span == "semester" and (day.year * 12 + day.month) % 2 == 1,
                # A day of the neighbouring month that is still in the semester takes a dropped event.
                "near": (near := span == "month" and not inside and book.in_window(day) and scope.can_edit),
                "number": day.day if inside or near else "",
                "drop": scope.can_edit and book.in_window(day) and (inside or near),
                "add": asked.href(open=f"new:{day.isoformat()}", step="", addall=False)
                if inside and scope.can_edit and book.in_window(day) else "",
            })
        weeks.append(cells)

    listed = {"semester": lambda day: True, "week": lambda day: week <= day <= week + timedelta(days=6),
              "month": lambda day: (day.year, day.month) == month}[span]
    agenda, last = [], None
    for day in sorted({*by_day, *games}):
        if not listed(day):
            continue
        agenda.append({"dow": f"{day:%a}", "number": day.day, "date": day.isoformat(), "today": day == book.today,
                       "name": f"{day:%A}, {day:%B} {day.day}", "chips": [_chip(i, book, asked) for i in by_day.get(day, [])], "games": games.get(day, []),
                       "heading": f"{day:%B %Y}" if span == "semester" and (day.year, day.month) != last else ""})
        last = (day.year, day.month)

    today_month = min(max((book.today.year, book.today.month), (low.year, low.month)), (high.year, high.month))
    today_week = min(max(week_start(book.today), week_start(low)), week_start(high))
    last = week + timedelta(days=6)
    if span == "semester":
        name, earlier, later, today, says = f"{book.semester} · {fmt(low)} to {fmt(high)}", "", "", "", f"{book.semester} calendar, week by week"
    elif span == "week":
        name = f"{week:%b} {week.day} to {last:%b} {last.day}, {last.year}" if week.month != last.month else f"{week:%B} {week.day} to {last.day}, {last.year}"
        earlier = asked.href(week=week - timedelta(days=7), open="", addall=False) if week > week_start(low) else ""
        later = asked.href(week=week + timedelta(days=7), open="", addall=False) if week < week_start(high) else ""
        today, says = asked.href(week=today_week, open="", addall=False), f"The week of {week:%B} {week.day}"
    else:
        name = f"{first:%B %Y}"
        earlier = asked.href(month=step(-1), open="", addall=False) if month > (low.year, low.month) else ""
        later = asked.href(month=step(1), open="", addall=False) if month < (high.year, high.month) else ""
        today, says = asked.href(month=today_month, open="", addall=False), f"{first:%B %Y} calendar"
    # Changing the span keeps the reader near where they were looking.
    spans = [{"key": key, "label": label, "current": key == span,
              "href": asked.href(span=key, open="", addall=False,
                                 month=(week.year, week.month) if span == "week" else month,
                                 week=week_start(max(first, low)) if span == "month" else week)}
             for key, label in SPANS]
    return {
        "name": name, "weeks": weeks, "agenda": agenda, "editable": scope.can_edit, "span": span, "spans": spans,
        "earlier": earlier, "later": later, "today": today, "step": "week" if span == "week" else "month",
        "says": says + (": drag a chip to move it, or use the arrow keys to move between days and Alt plus arrow to move an event"
                        if scope.can_edit else ""),
        "club": any(i["state"] in (CLUB, SENT) for i in items),
        "low": low.isoformat(), "high": high.isoformat(), "sports": _switches(book, asked),
        "suggest": {"on": asked.suggest, "count": len(book.recs),
                    "href": asked.href(suggest=not asked.suggest, open="", addall=False) if book.recs or asked.suggest else ""},
        "nothing": {"semester": f"Nothing on {book.semester} yet.", "week": "Nothing on this week.", "month": "Nothing on this month."}[span],
    }, asked


def _last_change(book: Book) -> str:
    """Who last changed an event on the plan, and when: two people edit the one plan."""
    stamped = [(text(r.get("updated_at")), text(r.get("updated_by"))) for r in book.rows if text(r.get("updated_at"))]
    if not stamped:
        return ""
    at, by = max(stamped)
    when = pd.to_datetime(at, errors="coerce", utc=True)       # stored in UTC; said in campus time
    name = "you" if by and by == book.owner.split("|")[0] else (by or "someone")
    return f"Last changed by {name}" + (f" on {fmt(when.tz_convert(CAMPUS).date())}" if pd.notna(when) else "") + "."


def owners(book: Book) -> list[str]:
    """The names already given to this plan's events, to pick from."""
    return sorted({name for r in book.rows if (name := plan_details.clean(r)["owner"])}, key=str.lower)


def _plan_list(book: Book, asked: Asked) -> dict:
    rows = []
    for row in sorted(book.rows, key=lambda r: (text(r.get("event_date")) or "9999", str(r["title"]))):
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        cost, details, stage = float(row.get("estimated_cost") or 0), plan_details.clean(row), plan_details.stage_of(row)
        rows.append({
            "owner": details["owner"], "stage": stage, "stage_name": plan_details.STAGES[stage],
            "room": details["room_requested"], "marketing": details["marketing_requested"],
            "on_club": plan_costs.club_event_id(row.get("suggestion_key")) is not None,
            "can_send": book.scope.can_edit and stage == plan_details.IDEA and pd.notna(day), "pid": int(row["planned_event_id"]),
            "id": str(int(row["planned_event_id"])), "title": str(row["title"]), "origin": ("from the club calendar" if plan_costs.club_event_id(row.get("suggestion_key"))
                                                  else "from suggestions" if row.get("source") == "suggested" else ""),
            "itemized": plural(len(row.get("cost_items") or []), "item") if row.get("cost_items") else "",
            "day": fmt(day.date()) if pd.notna(day) else "Not dated yet",
            "waiting": statements.WAITING if pd.notna(day) and statements.waiting(day.date(), book.today, book.opens) else "",
            "at": " to ".join(t for t in (_clock12(text(row.get(k))) for k in ("start_time", "end_time")) if t),
            "place": text(row.get("location")), "note": text(row.get("note")),
            "people": f"{int(row['expected_attendance']):,}" if row.get("expected_attendance") else "",
            "cost": format_currency(cost) if cost > 0 else "",
            "apart": apart.of(row, book.committee_id) is not None,
            "href": asked.href(open=f"p:{int(row['planned_event_id'])}", step="", addall=False),
        })
    missing = sum(1 for r in book.rows if float(r.get("estimated_cost") or 0) <= 0)
    away = sum(float(r.get("estimated_cost") or 0) for r in book.rows if apart.of(r, book.committee_id))
    return {
        "own": format_currency(book.planned_cost - away), "away": format_currency(away) if away else "",
        "can_send": any(r["can_send"] for r in rows), "owners": owners(book), "count": plural(len(book.rows), "event"), "total": format_currency(book.planned_cost), "rows": rows,
        "missing": f"{plural(missing, 'event')} {'has' if missing == 1 else 'have'} no cost yet, so this total is low." if missing else "",
        "new": asked.href(open="new", step="", addall=False) if book.scope.can_edit else "",
        "people": sum(int(r.get("expected_attendance") or 0) for r in book.rows),
        # One saved plan per committee and semester: its VP and the treasurer open the same one.
        "shared": f"This is {book.title}'s one plan for {book.semester}. Its VP and the treasurer both see it and change it. "
                  "It is an estimate, and doesn't move or reserve any money.",
        "changed": _last_change(book),
    }


# --- The suggestions -----------------------------------------------------------------------------


def _past(rec) -> list[tuple[date, float]]:
    """The past events behind a suggestion, newest first: the day, and the charges linked to it (0 when none are)."""
    out = []
    for row in _prof(rec, "evidence_rows", ()) or ():
        try:
            when, _name, _people, linked, confirmed = row
        except (TypeError, ValueError):
            continue
        day = pd.to_datetime(when, errors="coerce")
        if pd.notna(day):
            out.append((day.date(), float(linked or confirmed or 0)))
    return sorted(out, key=lambda row: row[0], reverse=True)


def _average(rec) -> float:
    """What this kind cost on average, over the past events with a charge linked. 0 when none has one."""
    costs = [cost for _, cost in _past(rec) if cost > 0]
    return round(sum(costs) / len(costs), 2) if costs else 0.0


def _row(kind: str, group: list, asked: Asked) -> dict:
    """One line of the suggestions list: what it is, when it was last held and what it cost. It opens the next date, filled in."""
    lead = min(group, key=lambda r: (bool(getattr(r, "date_tba", False)), r.event_date))
    past = _past(lead)
    average = _average(lead)
    held = _prof(lead, "last_held") or (past[0][0] if past else None)
    last = past[0][1] if past else 0.0
    # No charge linked is not the same as free: nobody may have matched it yet.
    if average:
        cost = f"Last {whole(last)}" if last > 0 else "Last: none linked"
        also = f"Average {whole(average)}"
    else:
        cost, also = "No charges linked", "" if no_cost(lead) else f"Usually about {whole(lead.estimated_cost)}"
    more = len(group) - 1
    return {
        "key": wk(lead.key), "title": kind if more else lead.title, "held": f"Last held {held:%b} {held.day}, {held.year}" if held else "Not held before",
        "more": f"{len(group)} dates to add" if more else "", "cost": cost, "also": also,
        "over": not all(r.within_budget for r in group), "href": asked.href(open=f"s:{wk(lead.key)}", step="", addall=False),
    }


def _by_kind(rows: list) -> list[tuple[str, list]]:
    groups: dict[str, list] = {}
    for rec in rows:
        groups.setdefault(rec.kind or rec.title, []).append(rec)
    return sorted(groups.items(), key=lambda kv: (-max(r.priority for r in kv[1]), kv[0]))


def addable(book: Book) -> tuple[list, str]:
    """What "Add all that fit" adds, and one honest sentence about what it leaves out."""
    fitting = [r for r in book.recs if r.within_budget]
    take, without_cost, to_check, rare, away = [], 0, 0, 0, 0
    for r in fitting:
        if _apart(r, book.committee_id):
            away += 1
        elif no_cost(r):
            without_cost += 1
        elif _prof(r, "check_reason"):
            to_check += 1
        elif happens(r) == "rare":
            rare += 1
        else:
            take.append(r)
    left = ([f"{without_cost} with no cost"] if without_cost else []) + ([f"{to_check} to check"] if to_check else []) \
        + ([f"{rare} tried once or twice"] if rare else []) + ([f"{away} the budget doesn't pay for"] if away else [])
    return take, ("Leaves out " + " and ".join([", ".join(left[:-1]), left[-1]] if len(left) > 1 else left) + "." if left else "")


def _game_line(book: Book, asked: Asked, game: gators.Game) -> dict:
    """One game: a link that starts an event on that day, or opens the one already planned around it."""
    planned = book.planned_for(game.ref) if game.day else None
    if planned is not None:
        href = asked.href(open=f"p:{int(planned['planned_event_id'])}", step="", addall=False)
    else:
        href = asked.href(open=game.ref, step="", addall=False) if book.scope.can_edit and game.day else ""
    side = "at " if game.venue == "away" else ""
    return {"day": fmt(game.day) if game.day else "Date TBA", "rank": f"No. {game.rank}" if game.rank else "", "side": side,
            "opponent": game.opponent, "at": _clock12(game.time) or "", "planned": planned is not None, "href": href,
            "sport": game.sport, "title": game.title, "where": {"home": "Home", "away": "Away"}.get(game.venue, "Neutral site"),
            "says": "In your plan. Open it to edit." if planned is not None else "Plan something around this game."}


def _switches(book: Book, asked: Asked) -> list[dict]:
    """A switch for each kind of game. What is on is remembered for this person (`SPORTS_KEY`), not kept in every address."""
    out = []
    for key, label in gators.SWITCHES:
        after = [k for k, _ in gators.SWITCHES if (k in book.sports) != (k == key)]
        count = sum(1 for g in book.schedule.games if g.switch == key)
        if not count:
            continue                    # football in a spring: nothing to switch
        way = asked.href(open="", step="", addall=False)
        out.append({"label": label, "on": key in book.sports, "count": count,
                    "href": way + ("&" if "?" in way else "?") + "sports=" + (",".join(after) or "none")})
    return out


def _games(book: Book, asked: Asked) -> dict:
    """The semester's games. Football ones decide where tailgates and watch parties go; the treasurer can correct those."""
    frame, football = book.games, game_schedule.is_football_semester(book.semester)
    listed = book.schedule.of("football") if football else []
    rows = [_game_line(book, asked, g) | {"date": g.day.isoformat() if g.day else "", "venue": g.venue} for g in listed]
    caption = ""
    if rows and book.schedule.football_saved:
        how = {"ai": "fetched with AI", "seed": "loaded with the sandbox data", "manual": "typed in"}
        sources = " and ".join(sorted({how.get(str(s), str(s)) for s in frame["source"]}))
        latest = pd.to_datetime(frame["fetched_at"], errors="coerce").max() if "fetched_at" in frame else pd.NaT
        caption = f"Schedule {sources}{f', {latest:%b} {latest.day}' if pd.notna(latest) else ''}."
    elif rows:
        caption = "Schedule from floridagators.com."
    on, groups = [g for g in book.schedule.games if g.switch in book.sports], []
    for sport, label in (("football", "Football"), ("basketball", "Men's basketball"), ("baseball", "Baseball")):
        lines = [_game_line(book, asked, g) for g in on if g.sport == sport]
        if lines:
            groups.append({"name": label, "lines": lines})
    coming = next((g for g in sorted((g for g in on if g.day), key=lambda g: g.day) if g.day >= book.today), None)
    return {
        "label": f"Game days · {len(on)}" if on else "Game days", "football": football,
        "next": (f"Next: {coming.title}, {fmt(coming.day)}" + (f", {_clock12(coming.time)}" if coming.time else ", time not announced")) if coming else "",
        "open": football and not rows, "groups": groups,
        "rows": rows, "blank": range(3), "can_edit": book.scope.can_games, "live": book.schedule.live,
        "source": ("Dates and times are from floridagators.com and update as they are announced." if book.schedule.live
                   else "floridagators.com couldn't be read just now, so this is the site's own list. " + game_schedule.basketball_note()),
        "none": ("No games to show. Switch a sport on above the calendar." if book.schedule.games
                 else "No games listed for this semester yet." if not football
                 else "No game schedule yet. Ask the treasurer to fetch it." if not book.scope.can_games
                 else "No game schedule yet. Fetch it once with AI, or type the games in below."),
        "caption": f"Tailgates go on home games and watch parties on away games. {caption}" if rows else "",
    }


def _suggestions(book: Book, asked: Asked) -> dict:
    recs = book.recs
    take, left_out = addable(book)
    bulk_total = sum(r.estimated_cost for r in take)
    if not book.profiles:
        lede = (f"{book.title} has no past events with a date to learn from yet, so there's nothing to suggest. "
                "You can still add events by hand: click a day on the calendar, or use Add event.")
    elif not recs:
        lede = "Every suggestion for this semester is planned or skipped."
    else:
        lede = ""
    rows = [_row(kind, group, asked) for kind, group in _by_kind(recs)]
    return {
        "count": len(rows) + len(book.ideas), "lede": lede, "games": _games(book, asked), "rows": rows,
        "ideas": [{"idea": idea, "href": asked.href(open=f"idea:{n}", step="", addall=False)} for n, idea in enumerate(book.ideas)],
        "bulk": {"count": len(take), "total": format_currency(bulk_total), "ids": [wk(r.key) for r in take],
                 "asking": asked.addall and bool(take), "href": asked.href(addall=True, open="") + "#suggestions",
                 "question": f"Adds {plural(len(take), 'event')}, {format_currency(bulk_total)}. {left_out} Add them?".replace("  ", " ")},
        "skipped": len(book.dismissed),
    }


# --- The editor ----------------------------------------------------------------------------------


def past_costs(book: Book, kind: str | None) -> list[tuple[str, float]]:
    """What this kind of event cost before: the usual figure, then the last few, newest first."""
    profile = next((p for p in book.profiles if kind and getattr(p, "kind", None) == kind), None)
    if profile is None:
        return []
    out = []
    usual = float(profile.fixed_cost or 0) + float(profile.per_head_cost or 0) * int(profile.median_attendance or 0)
    if usual > 0:
        out.append(("Usual", round(usual, 2)))
    seen = []
    for row in getattr(profile, "evidence_rows", ()) or ():
        when, _, _, linked, confirmed = row
        day, cost = pd.to_datetime(when, errors="coerce"), float(linked or confirmed or 0)
        if pd.notna(day) and cost > 0:
            seen.append((day, cost))
    return out + [(f"{day:%b %Y}", round(cost, 2)) for day, cost in sorted(seen, reverse=True)[:3]]


def _hhmm(value: object) -> str:
    """A stored time as the form takes it ('18:30'), or nothing when it is written some other way."""
    found, ok = clock(text(value)[:5])
    return found or "" if ok else ""


def target(book: Book, ref: str) -> tuple[str, dict | None, object, dict | None, dict | None]:
    """
    What an editor address points at: (mode, planned row, suggestion, club event, game).
    A club calendar event or a game day that is already in the plan opens that planned
    event, so saving twice never makes two.
    """
    head, _, key = ref.partition(":")
    row = rec = club = game = None
    if head == "p":
        row = book.row(int(key))
        return "planned", row, None, None, None
    if head == "s":
        return "suggested", None, book.by_wk.get(key), None, None
    if head == "c":
        row = book.planned_for(plan_costs.club_key(int(key)))
        club = None if row is not None else book.club_row(int(key))
        return ("planned" if row is not None else "club"), row, None, club, None
    if head == "game":
        row = book.planned_for(ref)
        game = None if row is not None else book.schedule.find(ref)
        return ("planned" if row is not None else "game"), row, None, None, game
    return "new", None, None, None, None


def editor(book: Book, asked: Asked, typed: dict | None = None) -> dict | None:
    """One form for every field of a planned event, a suggestion, a club calendar event, or a new event."""
    if not asked.open:
        return None
    mode, row, rec, club, game = target(book, asked.open)
    locked = not book.scope.can_edit
    titles = {"planned": "Event" if locked else "Edit event", "suggested": "Suggested event", "new": "Add an event",
              "game": "Add an event", "club": "Event" if locked else "Add costs to this event"}
    ref = f"p:{int(row['planned_event_id'])}" if row is not None else asked.open
    out = {"mode": mode, "ref": ref, "heading": titles[mode], "locked": locked, "missing": False, "suggestion": "", "club": "",
           "low": book.window[0].isoformat(), "high": book.window[1].isoformat(), "asking": False, "no_date": False, "seen": stamp(row),
           "label": "Save event" if mode == "planned" else "Add to plan", "owners": owners(book), "most_owner": plan_details.MAX_OWNER}
    if ((mode == "planned" and row is None) or (mode == "suggested" and rec is None) or (mode == "club" and club is None)
            or (mode == "game" and game is None) or (mode in ("new", "game") and locked)):
        return out | {"missing": True}
    if row is not None:
        start = pd.to_datetime(row.get("event_date"), errors="coerce")
        base = {"title": str(row["title"]), "day": start.date() if pd.notna(start) else None, "start": _hhmm(row.get("start_time")),
                "end": _hhmm(row.get("end_time")), "place": text(row.get("location")), "people": int(row.get("expected_attendance") or 0),
                "cost": float(row.get("estimated_cost") or 0), "items": row.get("cost_items") or [], "note": text(row.get("note"))}
        out["asking"] = asked.step == "delete" and not locked
        out["delete_says"] = (f"Delete {row['title']}? It was planned at {format_currency(float(row.get('estimated_cost') or 0))}. "
                              "Undo last change brings it back right after.")
        if plan_costs.club_event_id(row.get("suggestion_key")):
            out["club"] = "Already on the club calendar. What you save here stays in your plan; the club calendar isn't changed."
    elif rec is not None:
        base = {"title": rec.title, "day": rec.event_date, "start": _hhmm(rec.start_time), "end": "", "place": rec.location or "",
                "people": int(rec.expected_attendance or 0), # An estimate the page doubts is left out of the totals, but the form still starts from the average the list showed.
                "cost": _average(rec) if no_cost(rec) else round(float(rec.estimated_cost), 2),
                "items": [], "note": ""}
        out["suggestion"] = "A suggestion: it isn't in your plan until you add it. " + rec.reason
        # Every date this kind is suggested on, so a monthly meeting can be added, or dropped, in one go.
        kind = rec.kind or rec.title
        dates = [r for r in book.recs if (r.kind or r.title) == kind]
        out |= {"wk": wk(rec.key), "dates": [wk(r.key) for r in dates], "kind_name": kind if len(dates) > 1 else rec.title, "evidence": _evidence(rec), "explain": book.explainer, "check": str(_prof(rec, "check_reason") or "")}
    elif club is not None:
        people = club.get("attendance")
        base = {"title": str(club["title"])[:event_ideas.MAX_TITLE], "day": club["day"], "start": _hhmm(club.get("start_time")),
                "end": _hhmm(club.get("end_time")), "place": text(club.get("location"))[:MOST_PLACE],
                "people": 0 if blank(people) or pd.isna(pd.to_numeric(people, errors="coerce")) else int(float(people)),
                "cost": 0.0, "items": [], "note": ""}
        out["club"] = "Already on the club calendar. What you save here stays in your plan; the club calendar isn't changed."
    elif game is not None:
        rank = f"No. {game.rank} " if game.rank else ""
        # An away game is watched from here, so its place is left to fill in.
        base = {"title": game.title[:event_ideas.MAX_TITLE], "day": game.day, "start": _hhmm(game.time), "end": "",
                "place": game.place[:MOST_PLACE], "people": 0, "cost": 0.0, "items": [],
                "note": {"home": "Home game against", "away": "Away game at"}.get(game.venue, "Neutral-site game against")
                + f" {rank}{game.opponent}" + (f", on {game.tv}" if game.tv else "")}
    else:
        idea, day = "", None
        head, _, key = asked.open.partition(":")
        if head == "idea":
            n = int(key)
            idea = book.ideas[n] if n < len(book.ideas) else ""
        elif key:
            try:
                day = date.fromisoformat(key)
            except ValueError:
                day = None
        base = {"title": idea[:event_ideas.MAX_TITLE], "day": day or max(book.window[0], min(book.today, book.window[1])),
                "start": "", "end": "", "place": "", "people": 0, "cost": 0.0, "items": [], "note": ""}
    out["no_date"] = base["day"] is None
    day = base["day"] if base["day"] and book.in_window(base["day"]) else book.window[0]
    made_from = row.get("suggestion_key") if row is not None else plan_costs.club_key(int(club["event_id"])) if club is not None else None
    details = plan_details.clean(row) | {"stage": plan_details.stage_of({"suggestion_key": made_from, "stage": (row or {}).get("stage")})}
    # What is on the club calendar already is not an idea.
    out["stages"] = [(k, v) for k, v in plan_details.STAGES.items() if k != plan_details.IDEA or plan_costs.club_event_id(made_from) is None]
    values = {"owner": details["owner"], "stage": details["stage"], "room": "1" if details["room_requested"] else "",
              "marketing": "1" if details["marketing_requested"] else "", "title": base["title"], "day": day.isoformat(), "start": base["start"], "end": base["end"], "place": base["place"],
              "people": str(base["people"] or ""), "rough": f"{base['cost']:.2f}" if base["cost"] else "", "note": base["note"]}
    lines = [{"name": i["name"], "each": f"{i['each']:.2f}", "count": str(i["count"])} for i in plan_costs.clean_items(base["items"])]
    if typed:
        values |= {k: str(v) for k, v in typed.items() if k in values}
        if isinstance(typed.get("items"), list):
            lines = [{k: str(i.get(k) or "") for k in ("name", "each", "count")} for i in typed["items"]
                     if any(str(i.get(k) or "").strip() for k in ("name", "each"))]
    items = plan_costs.clean_items(lines)
    for line in lines:
        each, count = pd.to_numeric(line["each"], errors="coerce"), pd.to_numeric(line["count"] or "1", errors="coerce")
        line["sum"] = "" if pd.isna(each) or pd.isna(count) else whole(float(each) * float(count))
    kind = (row.get("kind") if row else rec.kind if rec else None) or event_ideas.event_kind(values["title"])[0]
    total = plan_costs.estimate(items, _amount(values["rough"] or "0", event_ideas.MAX_COST) or 0.0)
    out["v"] = values
    out["lines"] = lines
    # Without the page's script nothing adds a row, so a few empty ones are always there to fill in.
    out["spare"] = 0 if locked else min(3, plan_costs.MAX_ITEMS - len(lines))
    out["most_items"] = plan_costs.MAX_ITEMS
    out["past"] = [] if locked or lines else [{"label": f"{label} {whole(amount)}", "amount": f"{amount:.2f}"}
                                              for label, amount in past_costs(book, kind)]
    out["kind"] = kind or ""
    out["total"] = {"label": "Total of your items" if items else "Estimated cost", "amount": format_currency(total)}
    out["title"] = base["title"] or "this event"
    return out


# --- The page ------------------------------------------------------------------------------------


def view(book: Book, typed: dict | None = None) -> dict:
    """The page as the template draws it. `book.asked` comes back with the month settled, for the page's own links."""
    month, asked = _calendar(book, book.asked)
    book.asked = asked
    return {
        "asked": asked, "top": _top(book), "apart": book.apart, "cal": month, "plan": _plan_list(book, asked), "side": _suggestions(book, asked),
        "editor": editor(book, asked, typed), "semesters": book.semesters, "committees": [] if book.scope.scoped else
        [{"id": cid, "name": name} for cid, name in committees().items()],
        "here": asked.href(), "closed": asked.closed(), "committee": book.committee_id,
        "views": [{"label": label, "icon": icon, "href": asked.href(sheet=sheet, open="", step="", addall=False), "current": asked.sheet == sheet}
                  for label, icon, sheet in (("Calendar", "calendar_month", False), ("Spreadsheet", "table_rows", True))],
    }
