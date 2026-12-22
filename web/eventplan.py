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

  * what someone typed into a suggestion before adding it (people, costs, a day it was
    dragged to): at most `MOST_EDITS` suggestions, the oldest dropped;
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
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pandas as pd

import boot  # noqa: F401
import identity as who
from ais_fmd.auth import Identity
from ais_fmd.config import vp_committees
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import budgets as budget_domain
from ais_fmd.domain import committee_plan as plan
from ais_fmd.domain import event_explain, event_ideas, game_schedule, vp_metrics
from ais_fmd.domain import event_recommender as recommender
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import date_range_for_semester, ordered_semesters

ROUTE = "/events/plan"
EDITS = "plan_edits"        # session: {"for": "<email>|<committee>|<semester>", "e": {<suggestion>: {"a", "h", "f", "d"}}}
UNDO = "plan_undo"          # session: {"for": the same, "kind", "label", ...}
MOST_EDITS = 8
MOST_UNDO = 900             # characters of JSON; a bigger undo is not kept (the cookie holds four thousand in all)
DEFAULT_SHARE = recommender.DEFAULT_BUDGET_SHARE
SPANS = (("month", "Month"), ("semester", "Semester"), ("week", "Week"))
CAMPUS = ZoneInfo("America/New_York")
TIERS = (("reliable", "Staples"), ("occasional", "Occasional"), ("rare", "Tried once or twice"))
PLANNED, SUGGESTED, SUGGESTED_OVER, CLUB = "planned", "suggested", "suggested_over_budget", "club"
_ORDER = {PLANNED: 0, SUGGESTED: 1, SUGGESTED_OVER: 2, CLUB: 3}
_LEAD = {PLANNED: "Planned", SUGGESTED: "Suggested", SUGGESTED_OVER: "Suggested, over budget", CLUB: "Club calendar (read only)"}
MOST_PEOPLE, MOST_PER_HEAD, MOST_PLACE = 5000, 1000.0, 120
ROW_FIELDS = ("event_date", "title", "kind", "estimated_cost", "expected_attendance", "start_time", "end_time",
              "location", "fixed_cost", "per_head_cost", "source", "suggestion_key", "note")
_TIME = re.compile(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*$")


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
    """(normalised 'HH:MM' or None, valid)."""
    if not typed.strip():
        return None, True
    match = _TIME.match(typed)
    return (f"{int(match.group(1)):02d}:{match.group(2)}", True) if match else (None, False)


def _season_year(name: str) -> tuple[int, int]:
    match = re.match(r"^\s*(spring|summer|fall|winter)\s+(\d{4})", name or "", re.I)
    if not match:
        return (9999, 0)
    return int(match.group(2)), {"spring": 1, "summer": 2, "fall": 3, "winter": 0}[match.group(1).lower()]


def _clock12(typed: str | None) -> str | None:
    match = re.match(r"^\s*(\d{1,2}):(\d{2})", typed or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


# --- What a suggestion knows about itself ------------------------------------------------------


def _prof(rec, name: str, default=None):
    value = getattr(rec, name, None)
    if value is None:
        value = getattr(getattr(rec, "profile", None), name, None)
    return default if value is None else value


def no_cost(rec) -> bool:
    return rec.estimated_cost <= 0 or bool(getattr(rec, "excluded_from_total", False))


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


def _cost_level(rec) -> str:
    level = _prof(rec, "cost_level")
    if level in ("solid", "rough", "none"):
        return level
    return "none" if no_cost(rec) else "rough"


def _when(rec) -> str:
    said = _prof(rec, "when_text")
    if said:
        return str(said)
    at = _clock12(rec.start_time)
    return f"usually {rec.event_date:%A}s" + (f" around {at}" if at else "")


def _cost_line(rec) -> str:
    level = _cost_level(rec)
    if level == "none":
        return "Cost: not known yet — set one"
    low, high = _prof(rec, "cost_low"), _prof(rec, "cost_high")
    count = _prof(rec, "costed_events")
    span = (f"usually {whole(float(low))}–{whole(float(high))}" if low and high and float(high) > 0
            else f"about {whole(rec.estimated_cost)}")
    return f"Cost: {level} · {span}" + (f" (from {plural(int(count), 'past event')})" if count else "")


def _evidence(rec) -> list[str]:
    lines = []
    for row in _prof(rec, "evidence_rows", ()) or ():
        try:
            when, name, people, linked, confirmed = row
        except (TypeError, ValueError):
            continue
        day = pd.to_datetime(when, errors="coerce")
        bits = [fmt(day.date()) if pd.notna(day) else str(when), str(name)]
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
    week: date | None = None         # the Monday of the week showing, when it is a week
    tier: str = "reliable"           # which group of suggestions is showing
    view: str = "calendar"           # on a narrow screen: the calendar or the suggestions
    open: str = ""                   # "p:<id>", "s:<suggestion>", "new", "new:<date>", "idea:<n>": the editor
    step: str = ""                   # "delete": the open planned event, asking first
    one_offs: bool = False
    free: bool = False
    budget: float | None = None      # a budget to plan against when none is set (never saved)
    addall: bool = False             # "Add all that fit", asking first

    def href(self, **changes) -> str:
        now = {**self.__dict__, **changes}
        query: list[tuple[str, str]] = []
        if now["semester"]:
            query.append(("semester", now["semester"]))
        if now["committee"] is not None:
            query.append(("committee", str(now["committee"])))
        if now["span"] != "month":
            query.append(("span", now["span"]))
        if now["month"] and now["span"] == "month":
            query.append(("month", f"{now['month'][0]}-{now['month'][1]:02d}"))
        if now["week"] and now["span"] == "week":
            query.append(("week", now["week"].isoformat()))
        if now["tier"] != "reliable":
            query.append(("tier", now["tier"]))
        if now["view"] != "calendar":
            query.append(("view", now["view"]))
        if now["one_offs"]:
            query.append(("one_offs", "1"))
        if now["free"]:
            query.append(("free", "1"))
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


def _monday_of(raw: object) -> date | None:
    try:
        day = date.fromisoformat(str(raw or "").strip())
    except ValueError:
        return None
    return day - timedelta(days=day.weekday())


def kept(shown: float | None, exact: float) -> float | None:
    """
    A figure the form showed to the cent and got back untouched keeps its full value, as
    Streamlit's number box does: a suggestion at $4.0881 a head, shown as 4.09, still
    costs what the card said.
    """
    if shown is None:
        return None
    return float(exact) if abs(shown - round(float(exact), 2)) < 0.005 else shown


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
    tier = str(params.get("tier") or "reliable")
    view = str(params.get("view") or "calendar")
    span = str(params.get("span") or "month")
    opened = str(params.get("open") or "")[:60]
    if not re.fullmatch(r"p:\d{1,9}|s:[0-9a-f]{10}|new|new:\d{4}-\d{2}-\d{2}|idea:\d{1,3}", opened):
        opened = ""
    budget = _amount(params.get("budget"), 1_000_000.0) if params.get("budget") not in (None, "") else None
    return Asked(
        semester=str(params.get("semester") or "")[:40], committee=committee, month=_month_of(params.get("month")),
        span=span if span in dict(SPANS) else "month", week=_monday_of(params.get("week")),
        tier=tier if tier in dict(TIERS) else "reliable", view=view if view in ("calendar", "suggestions") else "calendar",
        open=opened, step="delete" if params.get("step") == "delete" and opened.startswith("p:") else "",
        one_offs=params.get("one_offs") == "1", free=params.get("free") == "1", budget=budget,
        addall=params.get("addall") == "1",
    )


# --- Everything the page is built from -----------------------------------------------------------


def semester_options(today: date, terms: pd.DataFrame) -> tuple[list[str], str]:
    """Semesters worth planning: this one, the next few, and any the treasurer set up that haven't ended."""
    season = "Spring" if today.month <= 4 else "Summer" if today.month <= 7 else "Fall"
    this = f"{season} {today.year}"
    first = plan.next_semester_name(this) or this
    names = [this, first]
    for _ in range(2):
        names.append(plan.next_semester_name(names[-1]) or names[-1])
    for name in ordered_semesters(terms):
        window = date_range_for_semester(terms, name)
        if window is not None and pd.Timestamp(window[1]).date() >= today:
            names.append(name)
    return sorted(dict.fromkeys(names), key=_season_year), first


@dataclass
class Book:
    scope: Scope
    asked: Asked                     # as asked, with the semester and committee settled
    state: str                       # "unassigned", "no-window", "cannot-save" or "plan"
    today: date
    owner: str = ""                  # whose session things (edits, undo) these are: "<email>|<committee>|<semester>"
    semesters: list[str] = field(default_factory=list)
    semester: str = ""
    committee_id: int = 0
    title: str = ""
    allowed: tuple[int, ...] = ()
    window: tuple[date, date] | None = None
    budget: float = 0.0              # the committee's own budget for the semester (0: none set)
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
    ideas: list[str] = field(default_factory=list)
    edits: dict = field(default_factory=dict)            # this person's unsaved changes to suggestions, by short name
    explainer: bool = False

    def row(self, planned_id: int) -> dict | None:
        return next((r for r in self.rows if int(r["planned_event_id"]) == int(planned_id)), None)

    def in_window(self, day: date) -> bool:
        return self.window is not None and self.window[0] <= day <= self.window[1]


def _load(loader, *args):
    """Saved rows, or None where this deployment can't store them yet."""
    try:
        return loader(*args)
    except Exception:  # noqa: BLE001 - a missing table is a deployment state, not an error
        return None


def _edited(rec, edit: dict, window: tuple[date, date]):
    """A suggestion with what this person typed into it, or dragged it to, before adding it."""
    changes: dict = {}
    if "a" in edit:
        changes["expected_attendance"] = int(edit["a"])
    if "h" in edit:
        changes["per_head_cost"] = float(edit["h"])
    if "f" in edit:
        changes["fixed_cost"] = float(edit["f"])
    if edit.get("d"):
        try:
            moved = date.fromisoformat(str(edit["d"]))
        except ValueError:
            moved = None
        if moved is not None and window[0] <= moved <= window[1]:
            changes["event_date"] = moved
    if not changes:
        return rec
    new = dataclasses.replace(rec, **changes)
    if any(k in edit for k in ("a", "h", "f")) and new.estimated_cost > 0:
        new = dataclasses.replace(new, excluded_from_total=False)      # they gave it a cost
    return new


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
    book.profiles = recommender.build_profiles(mine, links, money, bundle.terms, committee_id, today=today)
    if not all_events.empty:
        days = pd.to_datetime(all_events["event_date"], errors="coerce").dt.date
        inside = days.map(lambda d: d is not None and not pd.isna(d) and book.window[0] <= d <= book.window[1])
        book.club = all_events[inside].copy()
        book.club["day"] = days[book.club.index]

    def budget_for(name: str) -> float:
        try:
            summary = budget_domain.budget_vs_actual(bundle.transactions, bundle.budgets, bundle.terms, name)
            return float(vp_metrics.rollup(summary, line_names)["budget"] or 0.0)
        except Exception:  # noqa: BLE001 - a semester with no terms row has no budget
            return 0.0

    book.budget = budget_for(semester)
    if book.budget <= 0:
        # The committee's latest budget for the same season, else its latest of any earlier term.
        year, season = _season_year(semester)
        earlier = [n for n in ordered_semesters(bundle.terms) if _season_year(n) < (year, season)]
        figures = [(n, budget_for(n)) for n in sorted(earlier, key=_season_year, reverse=True)]
        figures = [(n, b) for n, b in figures if b > 0]
        same = [f for f in figures if _season_year(f[0])[1] == season]
        book.fallback = (same or figures or [None])[0]

    book.planned = planned
    book.rows = [] if planned.empty else [{k: (None if blank(v) else v) for k, v in row.items()} for row in planned.to_dict("records")]
    book.planned_cost = float(sum(float(r.get("estimated_cost") or 0) for r in book.rows))
    settings = _load(repo.load_event_plan_settings, committee_id, semester) or {}
    book.saved_share = float(settings.get("budget_share", DEFAULT_SHARE))
    book.dismissed = {str(k) for k in settings.get("dismissed_keys") or []}
    if book.budget > 0:
        book.planning_budget = book.budget
    else:
        book.planning_budget = asked.budget if asked.budget is not None else float(book.fallback[1]) if book.fallback else 0.0
    games = _load(repo.load_game_schedule, semester)
    book.games = games if games is not None else pd.DataFrame()
    game_list = []
    for row in book.games.to_dict("records"):
        when = pd.to_datetime(row.get("game_date"), errors="coerce")
        game_list.append({"date": when.date() if pd.notna(when) else None, "opponent": row.get("opponent"), "venue": row.get("venue")})

    accepted = inspect.signature(recommender.recommend).parameters
    extra: dict = {}
    if "include_one_offs" in accepted:
        extra["include_one_offs"] = asked.one_offs
    if "include_free" in accepted:
        extra["include_free"] = asked.free
    if "games" in accepted:
        extra["games"] = game_list
    recs: list = []
    if book.profiles:
        recs = recommender.recommend(
            book.profiles, semester, book.window, planned=planned if not planned.empty else None,
            dismissed=frozenset(book.dismissed), club_events=book.club if not book.club.empty else None, **extra)
    book.edits = edits_for(session or {}, book.owner)
    recs = [_edited(r, book.edits.get(wk(r.key), {}), book.window) for r in recs]
    book.fit = recommender.fit_to_budget(recs, book.planning_budget, book.saved_share, planned_cost=book.planned_cost)
    book.recs = sorted(book.fit.recommendations or recs, key=lambda r: (r.event_date, r.title))
    book.by_wk = {wk(r.key): r for r in book.recs}
    book.explainer = event_explain.available()

    if committee_id == 5:
        ideas = _load(repo.load_event_ideas, committee_id, semester.split(" ")[0].title())
        if ideas is not None and not ideas.empty:
            book.ideas = [str(i) for i in ideas[~ideas["done"].astype(bool)]["idea"].tolist()]
    return book


# --- The top: one sentence, one bar --------------------------------------------------------------


def _top(book: Book) -> dict:
    fit, scope = book.fit, book.scope
    assumed = book.budget <= 0
    lead = f"We suggested {book.semester} from {'your committee' if scope.scoped else book.title}'s past semesters. Add, move or skip each one."
    if book.planning_budget > 0:
        lead += f" {whole(fit.planned)} of {'your' if scope.scoped else 'the'} {whole(fit.target)} planned so far" + (
            f", against an assumed budget of {whole(book.planning_budget)}." if assumed else ".")
    else:
        lead += " Open Budget settings and type a budget to see how much fits."
    bar = None
    if book.planning_budget > 0:
        planned, target, total = fit.planned, fit.target, fit.budget
        over_target, over_budget = planned > target + 0.005, planned > total + 0.005
        scale = max(total, planned, 1.0)
        room = max(target - planned, 0.0)
        keep = max(total - max(target, planned), 0.0)
        pct = lambda amount: max(0.0, min(100.0, amount / scale * 100))  # noqa: E731
        tick = pct(target)
        words = (f"Over the whole budget by {whole(planned - total)}." if over_budget
                 else f"Over target by {whole(planned - target)}." if over_target else "")
        if not assumed:
            where = f"Budget {whole(fit.budget)} for {book.semester}"
        elif book.fallback and abs(book.planning_budget - float(book.fallback[1])) < 0.005:
            where = f"Budget {whole(fit.budget)}, assumed from {book.fallback[0]} (not set for {book.semester} yet)"
        else:
            where = f"Budget {whole(fit.budget)}, assumed (the figure you typed, not saved)"
        bar = {
            "segments": [s for s in (
                {"kind": "planned", "width": f"{pct(planned):.2f}", "text": f"Planned {whole(planned)}", "fits": ""},
                {"kind": "room", "width": f"{pct(room):.2f}", "text": f"Room to add {whole(room)}",
                 "fits": f"{min(fit.suggested / room, 1.0) * 100:.1f}" if fit.suggested > 0 and room > 0 else ""},
                {"kind": "keep", "width": f"{pct(keep):.2f}", "text": f"Keep free {whole(keep)}", "fits": ""},
            ) if float(s["width"]) > 0],
            # Shifted by as much of its own width as the tick is along the bar, the label never leaves the bar.
            "tick": f"{tick:.2f}", "shift": f"-{tick:.2f}%",
            "tick_label": f"Target {fit.share:.0%}" + (" · budget assumed" if assumed else ""),
            "over": words,
            "says": (f"Budget bar{', budget assumed' if assumed else ''}. Planned {whole(planned)}, room to add {whole(room)}, "
                     f"keep free {whole(keep)}, of a {whole(total)} budget. Target {fit.share:.0%} is {whole(target)}. "
                     f"Suggestions that fit: {whole(fit.suggested)}. {words}").strip(),
            "figures": (f"{where} · Target {fit.share:.0%} = {whole(fit.target)} · Planned {whole(fit.planned)} · "
                        f"Suggestions that fit {whole(fit.suggested)} · "
                        + ("Over target by " + whole(fit.planned - fit.target) if fit.planned > fit.target + 0.005
                           else "Still to plan " + whole(max(fit.remaining, 0)))),
        }
    planned_missing = sum(1 for r in book.rows if float(r.get("estimated_cost") or 0) <= 0)
    suggested_missing = sum(1 for r in book.recs if no_cost(r))
    notes = []
    if planned_missing:
        notes.append(f"{plural(planned_missing, 'planned event')} {'has' if planned_missing == 1 else 'have'} no cost yet, "
                     "so the planned total is low.")
    if suggested_missing:
        notes.append(f"{plural(suggested_missing, 'suggestion')} with no cost yet {'is' if suggested_missing == 1 else 'are'} "
                     "left out of these figures.")
    share = book.saved_share
    return {
        "lead": lead, "bar": bar, "notes": " ".join(notes),
        "settings_open": book.planning_budget <= 0 and book.budget <= 0,
        "budget_set": (f"{book.title}'s budget for {book.semester} is {format_currency(book.budget)}, set by the treasurer."
                       if book.budget > 0 else ""),
        "assumed": f"{book.planning_budget:.2f}" if assumed else "",
        "share": int(round(share * 100)),
        "share_says": f"Share: {share:.0%}" + (" (default)" if abs(share - DEFAULT_SHARE) < 0.001 else f" (the default is {DEFAULT_SHARE:.0%})"),
    }


# --- The calendar --------------------------------------------------------------------------------


def _meta(cost_text: str, people, over: bool = False) -> str:
    return " · ".join((["Over budget"] if over else []) + [cost_text] + ([f"~{int(people)} people"] if people else []))


def _detail(cost_text: str, people) -> str:
    return cost_text + (f", about {int(people)} people" if people else "")


def _items(book: Book) -> list[dict]:
    """Everything on the semester's calendar: the plan, the suggestions, and what the club already has on."""
    items = []
    for row in book.rows:
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        if pd.isna(day):
            continue
        cost = float(row.get("estimated_cost") or 0)
        said = whole(cost) if cost > 0 else "No cost yet"
        people = row.get("expected_attendance")
        items.append({"id": f"p:{int(row['planned_event_id'])}", "day": day.date(), "title": str(row["title"]),
                      "at": _clock12(text(row.get("start_time"))) or "", "place": text(row.get("location")),
                      "meta": _meta(said, people), "state": PLANNED, "warn": cost <= 0,
                      "detail": _detail(said.lower() if cost <= 0 else said, people),
                      "tip": f"Planned: {row['title']}. Drag to move, click to edit."})
    for rec in book.recs:
        nocost = no_cost(rec)
        said = "No cost yet" if nocost else whole(rec.estimated_cost)
        items.append({"id": f"s:{wk(rec.key)}", "day": rec.event_date, "title": rec.title,
                      "at": _clock12(text(rec.start_time)) or "", "place": text(rec.location),
                      "meta": _meta(said, rec.expected_attendance, not rec.within_budget), "warn": nocost,
                      "detail": _detail(said.lower() if nocost else said, rec.expected_attendance),
                      "state": SUGGESTED if rec.within_budget else SUGGESTED_OVER,
                      "tip": f"Suggestion, not planned yet: {rec.reason}"})
    for event in book.club.itertuples():
        items.append({"id": f"c:{event.event_id}", "day": event.day, "title": str(event.title),
                      "at": _clock12(text(getattr(event, "start_time", ""))) or "", "place": text(getattr(event, "location", "")),
                      "meta": str(event.start_time) if isinstance(event.start_time, str) else "", "state": CLUB,
                      "warn": False, "detail": "", "tip": f"On the club calendar: {event.title}"})
    return items


def _chip(item: dict, book: Book, asked: Asked) -> dict:
    state, editable = item["state"], book.scope.can_edit
    bits = [item["title"], fmt(item["day"])] + ([item["detail"] or item["meta"]] if (item["detail"] or item["meta"]).strip() else [])
    keys = {PLANNED: " Enter to edit. Alt plus arrow keys move it." if editable else " Enter to view.",
            SUGGESTED: " Enter to edit, plus adds it." if editable else " Enter to view.",
            SUGGESTED_OVER: " Enter to edit, plus adds it." if editable else " Enter to view.", CLUB: ""}[state]
    return {
        "id": item["id"], "state": state, "title": item["title"], "meta": item["meta"], "warn": item["warn"],
        # The semester's chips show the title only, so the rest is in the tooltip there.
        "tip": item["tip"] + (f" ({item['detail'] or item['meta']})" if asked.span == "semester" and (item["detail"] or item["meta"]).strip() else ""),
        "more": " · ".join(bit for bit in (item["at"], item["place"]) if bit),
        "says": f"{_LEAD[state]}: {', '.join(bits)}.{keys}", "href": "" if state == CLUB else asked.href(open=item["id"], step="", addall=False),
        "draggable": editable and state != CLUB, "pick": editable and state in (SUGGESTED, SUGGESTED_OVER),
        "key": item["id"][2:] if state in (SUGGESTED, SUGGESTED_OVER) else "",
        "committee": book.committee_id if state == PLANNED else None,
    }


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _calendar(book: Book, asked: Asked) -> tuple[dict, Asked]:
    """
    The calendar at the span the address asks for: one month, the whole semester as
    one run of weeks, or a single week with room for each event's time and place.
    Every span is the same grid of days, so dragging and the keyboard work alike in
    all three, and in the semester a drag crosses months.
    """
    scope, low, high = book.scope, book.window[0], book.window[1]
    items = _items(book)
    dated = [pd.to_datetime(r.get("event_date"), errors="coerce") for r in book.rows]
    firsts = [d.date() for d in dated if pd.notna(d)] + [r.event_date for r in book.recs]
    start = min(firsts) if firsts else (book.today if low <= book.today <= high else low)
    month = asked.month or (start.year, start.month)
    month = min(max(month, (low.year, low.month)), (high.year, high.month))
    week = min(max(asked.week or _monday(start), _monday(low)), _monday(high))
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
        rows = [[_monday(low) + timedelta(days=7 * n + d) for d in range(7)] for n in range((_monday(high) - _monday(low)).days // 7 + 1)]
        shown = lambda day: low <= day <= high  # noqa: E731
    elif span == "week":
        rows = [[week + timedelta(days=d) for d in range(7)]]
        shown = lambda day: low <= day <= high  # noqa: E731
    else:
        rows = calendar.Calendar().monthdatescalendar(*month)
        shown = lambda day: day.month == month[1]  # noqa: E731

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
                "weekend": day.weekday() >= 5, "empty": inside and not chips, "chips": chips,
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
    for day in sorted(by_day):
        if not listed(day):
            continue
        agenda.append({"dow": f"{day:%a}", "number": day.day, "date": day.isoformat(), "today": day == book.today,
                       "name": f"{day:%A}, {day:%B} {day.day}", "chips": [_chip(i, book, asked) for i in by_day[day]],
                       "heading": f"{day:%B %Y}" if span == "semester" and (day.year, day.month) != last else ""})
        last = (day.year, day.month)

    today_month = min(max((book.today.year, book.today.month), (low.year, low.month)), (high.year, high.month))
    today_week = min(max(_monday(book.today), _monday(low)), _monday(high))
    sunday = week + timedelta(days=6)
    if span == "semester":
        name, earlier, later, today, says = f"{book.semester} · {fmt(low)} to {fmt(high)}", "", "", "", f"{book.semester} calendar, week by week"
    elif span == "week":
        name = f"{week:%b} {week.day} to {sunday:%b} {sunday.day}, {sunday.year}" if week.month != sunday.month else f"{week:%B} {week.day} to {sunday.day}, {sunday.year}"
        earlier = asked.href(week=week - timedelta(days=7), open="", addall=False) if week > _monday(low) else ""
        later = asked.href(week=week + timedelta(days=7), open="", addall=False) if week < _monday(high) else ""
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
                                 week=_monday(max(first, low)) if span == "month" else week)}
             for key, label in SPANS]
    return {
        "name": name, "weeks": weeks, "agenda": agenda, "editable": scope.can_edit, "span": span, "spans": spans,
        "earlier": earlier, "later": later, "today": today, "step": "week" if span == "week" else "month",
        "says": says + (": drag a chip to move it, or use the arrow keys to move between days and Alt plus arrow to move an event"
                        if scope.can_edit else ""),
        "low": low.isoformat(), "high": high.isoformat(),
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


def _plan_list(book: Book, asked: Asked) -> dict:
    rows = []
    for row in sorted(book.rows, key=lambda r: (text(r.get("event_date")) or "9999", str(r["title"]))):
        day = pd.to_datetime(row.get("event_date"), errors="coerce")
        cost = float(row.get("estimated_cost") or 0)
        rows.append({
            "title": str(row["title"]), "suggested": row.get("source") == "suggested",
            "day": fmt(day.date()) if pd.notna(day) else "Not dated yet",
            "people": f"~{int(row['expected_attendance'])} people" if row.get("expected_attendance") else "",
            "cost": format_currency(cost) if cost > 0 else "",
            "href": asked.href(open=f"p:{int(row['planned_event_id'])}", step="", addall=False),
        })
    missing = sum(1 for r in book.rows if float(r.get("estimated_cost") or 0) <= 0)
    return {
        "count": plural(len(book.rows), "event"), "total": format_currency(book.planned_cost), "rows": rows,
        "missing": f"{plural(missing, 'event')} {'has' if missing == 1 else 'have'} no cost yet, so this total is low." if missing else "",
        "new": asked.href(open="new", step="", addall=False) if book.scope.can_edit else "",
        "people": sum(int(r.get("expected_attendance") or 0) for r in book.rows),
        # One saved plan per committee and semester: its VP and the treasurer open the same one.
        "shared": f"This is {book.title}'s one plan for {book.semester}. Its VP and the treasurer both see it and change it.",
        "changed": _last_change(book),
    }


# --- The suggestions -----------------------------------------------------------------------------


def _instance(rec, tba_names: bool) -> dict:
    tba = bool(getattr(rec, "date_tba", False))
    head = (f"{rec.title} · " if tba_names else "") + ("Date TBA" if tba else fmt(rec.event_date))
    return {
        "key": wk(rec.key), "title": rec.title, "head": head,
        "where": "".join([f" · {rec.start_time}" if rec.start_time else "", f" · {rec.location}" if rec.location else ""]),
        "reason": rec.reason, "people": int(rec.expected_attendance or 0), "per_head": f"{float(rec.per_head_cost):.2f}",
        "fixed": f"{float(rec.fixed_cost):.2f}",
        "about": "No cost yet" if no_cost(rec) else f"About {format_currency(rec.estimated_cost)}",
    }


def _card(kind: str, group: list, tier: str, over: bool, book: Book) -> dict:
    group = sorted(group, key=lambda r: r.event_date)
    lead = group[0]
    costed = [r for r in group if not no_cost(r)]
    total = sum(r.estimated_cost for r in costed)
    left_out = len(group) - len(costed)
    check = next((str(_prof(r, "check_reason")) for r in group if _prof(r, "check_reason")), "")
    single = len(group) == 1
    return {
        "kind": kind, "count": len(group), "single": single, "fits": all(r.within_budget for r in group),
        "dates": ["Date TBA" if getattr(r, "date_tba", False) else f"{r.event_date:%b} {r.event_date.day}" for r in group],
        "happens": f"Happens: {happens(lead)} · {_when(lead)}", "cost": _cost_line(lead), "check": check,
        "about": ("" if not costed else f"About {format_currency(total)}" + (" in all" if not single else "")
                  + (f" · {plural(left_out, 'date')} with no cost yet left out" if left_out else "")),
        "ids": [wk(r.key) for r in group], "lead": wk(lead.key), "lead_title": lead.title,
        "add_all": not single and tier != "rare", "over": over,
        "fold": "Dates, people and costs" if not no_cost(lead) else "Set a cost", "fold_open": no_cost(lead) and single,
        "instances": [_instance(r, r.kind in event_ideas.GAME_KINDS) for r in group],
        "evidence": _evidence(lead), "explain": book.explainer,
    }


def _by_kind(rows: list) -> list[tuple[str, list]]:
    groups: dict[str, list] = {}
    for rec in rows:
        groups.setdefault(rec.kind or rec.title, []).append(rec)
    return sorted(groups.items(), key=lambda kv: (-max(r.priority for r in kv[1]), kv[0]))


def addable(book: Book) -> tuple[list, str]:
    """What "Add all that fit" adds, and one honest sentence about what it leaves out."""
    fitting = [r for r in book.recs if r.within_budget]
    take, without_cost, to_check, rare = [], 0, 0, 0
    for r in fitting:
        if no_cost(r):
            without_cost += 1
        elif _prof(r, "check_reason"):
            to_check += 1
        elif happens(r) == "rare":
            rare += 1
        else:
            take.append(r)
    left = ([f"{without_cost} with no cost"] if without_cost else []) + ([f"{to_check} to check"] if to_check else []) \
        + ([f"{rare} tried once or twice"] if rare else [])
    return take, ("Leaves out " + " and ".join([", ".join(left[:-1]), left[-1]] if len(left) > 1 else left) + "." if left else "")


def _games(book: Book) -> dict:
    frame, football = book.games, game_schedule.is_football_semester(book.semester)
    rows, sources, fetched = [], "", ""
    if not frame.empty:
        where = {"home": "Home", "away": "Away", "neutral": "Neutral site"}
        for row in frame.to_dict("records"):
            when = pd.to_datetime(row.get("game_date"), errors="coerce")
            venue = str(row.get("venue") or "home")
            rows.append({"day": fmt(when.date()) if pd.notna(when) else "Date TBA", "date": when.date().isoformat() if pd.notna(when) else "",
                         "opponent": text(row.get("opponent")), "where": where.get(venue, "Home"), "venue": venue if venue in where else "home"})
        how = {"ai": "fetched with AI", "seed": "loaded with the sandbox data", "manual": "typed in"}
        sources = " and ".join(sorted({how.get(str(s), str(s)) for s in frame["source"]}))
        latest = pd.to_datetime(frame["fetched_at"], errors="coerce").max() if "fetched_at" in frame else pd.NaT
        fetched = f", {latest:%b} {latest.day}" if pd.notna(latest) else ""
    return {
        "label": f"Game days · {len(rows)}" if rows else "Game days", "football": football, "open": football and not rows,
        "rows": rows, "blank": range(3), "can_edit": book.scope.can_games,
        "none": ("No game schedule yet — ask the treasurer to fetch it." if not book.scope.can_games
                 else "No game schedule yet. Fetch it once with AI, or type the games in below."),
        "caption": f"Tailgates go on home games and watch parties on away games. Schedule {sources}{fetched}." if rows else "",
    }


def _suggestions(book: Book, asked: Asked) -> dict:
    recs = book.recs
    take, left_out = addable(book)
    bulk_total = sum(r.estimated_cost for r in take)
    tiers = []
    for tier, label in TIERS:
        rows = [r for r in recs if happens(r) == tier]
        tiers.append({"key": tier, "label": label, "count": len(rows), "on": tier == asked.tier,
                      "href": asked.href(tier=tier, open="", addall=False) + "#suggestions"})
    shown = [r for r in recs if happens(r) == asked.tier]
    free_count = sum(1 for p in book.profiles if getattr(p, "free_event", False))
    if not book.profiles:
        lede = (f"{book.title} has no past events with a date to learn from yet, so there's nothing to suggest. "
                "You can still add events by hand: click a day on the calendar, or use Add event.")
    elif not recs:
        lede = "Every suggestion for this semester is planned or skipped."
    else:
        lede = ("From what this committee held before. Add or skip each one; open a card to change people or costs "
                "and the budget follows.")
    return {
        "count": len(recs), "lede": lede, "games": _games(book), "tiers": tiers,
        "one_offs": {"on": asked.one_offs, "href": asked.href(one_offs=not asked.one_offs, open="", addall=False) + "#suggestions"},
        "free": {"on": asked.free, "count": free_count,
                 "href": asked.href(free=not asked.free, open="", addall=False) + "#suggestions"} if free_count else None,
        "ideas": [{"idea": idea, "href": asked.href(open=f"idea:{n}", step="", addall=False)} for n, idea in enumerate(book.ideas)],
        "bulk": {"count": len(take), "total": format_currency(bulk_total), "ids": [wk(r.key) for r in take],
                 "asking": asked.addall and bool(take), "href": asked.href(addall=True, open="") + "#suggestions",
                 "question": f"Adds {plural(len(take), 'event')}, {format_currency(bulk_total)}. {left_out} Add them?".replace("  ", " ")},
        "skipped": len(book.dismissed),
        "tier_says": plural(len(shown), "suggestion") + (" · no bulk add: these happened once or twice" if asked.tier == "rare" else ""),
        "fit": [_card(kind, group, asked.tier, False, book) for kind, group in _by_kind([r for r in shown if r.within_budget])],
        "over": [_card(kind, group, asked.tier, True, book) for kind, group in _by_kind([r for r in shown if not r.within_budget])],
        "any": bool(shown),
    }


# --- The editor ----------------------------------------------------------------------------------


def editor(book: Book, asked: Asked, typed: dict | None = None) -> dict | None:
    """One form for every field of a planned event, a suggestion, or a new event."""
    if not asked.open:
        return None
    mode, _, ref = asked.open.partition(":")
    mode = {"p": "planned", "s": "suggested", "new": "new", "idea": "new"}[mode]
    locked = not book.scope.can_edit
    titles = {"planned": "Event" if locked else "Edit event", "suggested": "Suggested event", "new": "Add an event"}
    out = {"mode": mode, "ref": asked.open, "heading": titles[mode], "locked": locked, "missing": False, "suggestion": "",
           "low": book.window[0].isoformat(), "high": book.window[1].isoformat(), "asking": False, "no_date": False,
           "label": {"planned": "Save changes", "suggested": "Add to plan", "new": "Add to plan"}[mode]}
    row = rec = None
    if mode == "planned":
        row = book.row(int(ref))
    elif mode == "suggested":
        rec = book.by_wk.get(ref)
    if (mode == "planned" and row is None) or (mode == "suggested" and rec is None) or (mode == "new" and locked):
        return out | {"missing": True}
    if row is not None:
        start = pd.to_datetime(row.get("event_date"), errors="coerce")
        base = {"title": str(row["title"]), "day": start.date() if pd.notna(start) else None, "start": text(row.get("start_time")),
                "end": text(row.get("end_time")), "place": text(row.get("location")), "people": int(row.get("expected_attendance") or 0),
                "fixed": float(row.get("fixed_cost") or 0), "head": float(row.get("per_head_cost") or 0), "note": text(row.get("note"))}
        if not base["fixed"] and not base["head"] and row.get("estimated_cost"):
            base["fixed"] = float(row["estimated_cost"])        # an older row with only a total keeps that total
        out["asking"] = asked.step == "delete" and not locked
        out["delete_says"] = (f"Delete {row['title']}? It was planned at {format_currency(float(row.get('estimated_cost') or 0))}. "
                              "Undo last change brings it back right after.")
    elif rec is not None:
        base = {"title": rec.title, "day": rec.event_date, "start": rec.start_time or "", "end": "", "place": rec.location or "",
                "people": int(rec.expected_attendance or 0), "fixed": float(rec.fixed_cost), "head": float(rec.per_head_cost),
                "note": rec.reason[:event_ideas.MAX_NOTE]}
        out["suggestion"] = "A suggestion: it isn't in your plan until you add it. " + rec.reason
    else:
        idea, day = "", None
        if asked.open.startswith("idea:"):
            n = int(ref)
            idea = book.ideas[n] if n < len(book.ideas) else ""
        elif ref:
            try:
                day = date.fromisoformat(ref)
            except ValueError:
                day = None
        base = {"title": idea[:event_ideas.MAX_TITLE], "day": day or max(book.window[0], min(book.today, book.window[1])),
                "start": "", "end": "", "place": "", "people": 0, "fixed": 0.0, "head": 0.0, "note": ""}
    out["no_date"] = base["day"] is None
    day = base["day"] if base["day"] and book.in_window(base["day"]) else book.window[0]
    values = {"title": base["title"], "day": day.isoformat(), "start": base["start"], "end": base["end"], "place": base["place"],
              "people": str(base["people"]), "head": f"{base['head']:.2f}", "fixed": f"{base['fixed']:.2f}", "note": base["note"]}
    if typed:
        values |= {k: str(v) for k, v in typed.items() if k in values}
    people = _whole_number(values["people"]) or 0
    head = kept(_amount(values["head"], MOST_PER_HEAD), base["head"]) or 0.0
    fixed = kept(_amount(values["fixed"], event_ideas.MAX_COST), base["fixed"]) or 0.0
    out["v"] = values
    out["exact"] = {"head": base["head"], "fixed": base["fixed"]}
    out["total"] = (f"Estimated cost: {format_currency(round(fixed + head * people, 2))}", f"({format_currency(fixed)} fixed + "
                    f"{format_currency(head)} x {people} people)")
    out["title"] = base["title"] or "this event"
    return out


# --- The page ------------------------------------------------------------------------------------


def view(book: Book, typed: dict | None = None) -> dict:
    """The page as the template draws it. `book.asked` comes back with the month settled, for the page's own links."""
    month, asked = _calendar(book, book.asked)
    book.asked = asked
    return {
        "asked": asked, "top": _top(book), "cal": month, "plan": _plan_list(book, asked), "side": _suggestions(book, asked),
        "editor": editor(book, asked, typed), "semesters": book.semesters, "committees": [] if book.scope.scoped else
        [{"id": cid, "name": name} for cid, name in committees().items()],
        "here": asked.href(), "closed": asked.closed(),
        "views": [{"key": "calendar", "label": "Calendar", "on": asked.view == "calendar", "href": asked.href(view="calendar", open="")},
                  {"key": "suggestions", "label": f"Suggestions ({len(book.recs)})", "on": asked.view == "suggestions",
                   "href": asked.href(view="suggestions", open="")}],
    }
