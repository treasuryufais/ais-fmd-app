"""
The semester planner (Events > Plan), still on sample history.

Suggestions come from the app's own recommender (`ais_fmd.domain.event_recommender`),
fed a small made-up history because the sample database has no past events.
The plan itself lives in memory and is never saved:
restarting the server starts it over.
"""

from __future__ import annotations

import calendar
import itertools
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

import data  # noqa: F401  (sets up ais_fmd on the path and the sample database)
from ais_fmd.domain import event_ideas
from ais_fmd.domain import event_recommender as recommender

SEMESTER = "Spring 2027"
COMMITTEE_ID = 5
COMMITTEE = "Membership"
BUDGET = 2400.0          # sample: an assumed semester budget
SHARE = 0.8              # plan events up to 80% of it, as the real page does
WINDOW = event_ideas.guess_window(SEMESTER)

# Sample costs per kind of event: the made-up history has no linked purchases.
SAMPLE_COST = {
    "Post-GBM social": 180.0,
    "Workshop": 120.0,
    "Networking Night": 350.0,
    "End of Semester Banquet": 900.0,
}

# What is already on the club calendar (read-only on the planner).
CLUB = [
    (date(2027, 1, 13), "GBM 1"),
    (date(2027, 1, 27), "GBM 2"),
    (date(2027, 2, 10), "Career Fair"),
    (date(2027, 2, 24), "GBM 3"),
    (date(2027, 3, 9), "Spring Break"),
    (date(2027, 3, 24), "GBM 4"),
    (date(2027, 4, 7), "Elections"),
]


def _history() -> pd.DataFrame:
    """Four semesters of made-up Membership events for the recommender to learn from."""
    rows, n = [], itertools.count(1)
    for start in (date(2025, 1, 13), date(2025, 8, 25), date(2026, 1, 12), date(2026, 8, 24)):
        for week, title, weekday in (
            (2, "GBM Social", 2), (5, "Resume Workshop", 1), (8, "GBM Social", 2),
            (11, "Networking Night", 3), (13, "End of Semester Banquet", 4),
        ):
            rows.append({
                "event_id": next(n), "event_date": pd.Timestamp(start + timedelta(weeks=week, days=weekday)),
                "title": title, "start_time": "18:30", "location": "Heavener Hall", "status": "confirmed",
                "committee_id": COMMITTEE_ID, "attendance": 40, "source": "sample", "term_id": None, "description": "",
            })
    return pd.DataFrame(rows)


PROFILES = recommender.build_profiles(
    _history(),
    pd.DataFrame(columns=["transaction_id", "event_id", "status", "confidence"]),
    pd.DataFrame(columns=["transactionid", "transaction_date", "amount", "details", "budget_category", "purpose"]),
    data.BACKEND.fetch_terms(),
    COMMITTEE_ID,
    today=date(2026, 12, 10),
)


@dataclass
class Planned:
    id: int
    title: str
    date: date
    cost: float
    key: str | None = None   # the suggestion it came from, if any


@dataclass
class Plan:
    events: list[Planned] = field(default_factory=list)
    moved: dict[str, date] = field(default_factory=dict)   # suggestions dragged before being added
    skipped: set[str] = field(default_factory=set)
    undo: list[tuple[str, object]] = field(default_factory=list)
    said: str = ""
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1))

    # --- what the recommender still suggests --------------------------------------

    def suggestions(self) -> list[dict]:
        planned = pd.DataFrame(
            [{"event_date": pd.Timestamp(e.date), "suggestion_key": e.key} for e in self.events],
            columns=["event_date", "suggestion_key"],
        )
        club = pd.DataFrame([{"event_date": pd.Timestamp(d), "title": t} for d, t in CLUB])
        recs = recommender.recommend(
            PROFILES, SEMESTER, WINDOW, planned=planned, dismissed=frozenset(self.skipped),
            club_events=club, include_free=True,
        )
        out = []
        for r in recs:
            when = self.moved.get(r.key, r.event_date)
            out.append({
                "key": r.key, "title": r.title, "date": when.isoformat(),
                "cost": SAMPLE_COST.get(r.kind, 0.0), "people": r.expected_attendance,
                "reason": r.reason.split(" No spending")[0],
            })
        return sorted(out, key=lambda s: (s["date"], s["title"]))

    # --- changes (each one can be undone) -------------------------------------------

    def add(self, key: str) -> None:
        s = next((s for s in self.suggestions() if s["key"] == key), None)
        if not s:
            return
        event = Planned(next(self._ids), s["title"], date.fromisoformat(s["date"]), s["cost"], key)
        self.events.append(event)
        self.undo.append(("remove", event.id))
        self.said = f"Added {event.title} on {event.date:%a %b} {event.date.day}"

    def add_all(self) -> None:
        keys = [s["key"] for s in self.suggestions()]
        for key in keys:
            self.add(key)
        if keys:
            self.undo = self.undo[: len(self.undo) - len(keys)] + [("remove_many", [e.id for e in self.events[-len(keys):]])]
            self.said = f"Added {len(keys)} suggestions"

    def new(self, title: str, when: date, cost: float) -> None:
        event = Planned(next(self._ids), title.strip() or "Untitled event", when, max(cost, 0.0))
        self.events.append(event)
        self.undo.append(("remove", event.id))
        self.said = f"Added {event.title} on {when:%a %b} {when.day}"

    def move(self, ref: str, when: date) -> None:
        kind, _, ident = ref.partition(":")
        if kind == "p":
            event = next((e for e in self.events if e.id == int(ident)), None)
            if event and event.date != when:
                self.undo.append(("move", (event.id, event.date)))
                event.date = when
                self.said = f"Moved {event.title} to {when:%a %b} {when.day}"
        elif kind == "s":
            before = next((s for s in self.suggestions() if s["key"] == ident), None)
            if before:
                self.undo.append(("unmove", (ident, self.moved.get(ident))))
                self.moved[ident] = when
                self.said = f"Moved the {before['title']} suggestion. It isn't in your plan until you add it"

    def remove(self, event_id: int) -> None:
        event = next((e for e in self.events if e.id == event_id), None)
        if event:
            self.events.remove(event)
            self.undo.append(("restore", event))
            self.said = f"Removed {event.title}"

    def skip(self, key: str) -> None:
        self.skipped.add(key)
        self.undo.append(("unskip", key))
        self.said = "Skipped that suggestion"

    def undo_last(self) -> None:
        if not self.undo:
            return
        action, value = self.undo.pop()
        if action == "remove":
            self.events = [e for e in self.events if e.id != value]
        elif action == "remove_many":
            self.events = [e for e in self.events if e.id not in value]
        elif action == "move":
            event_id, before = value
            for e in self.events:
                if e.id == event_id:
                    e.date = before
        elif action == "unmove":
            key, before = value
            if before is None:
                self.moved.pop(key, None)
            else:
                self.moved[key] = before
        elif action == "restore":
            self.events.append(value)
        elif action == "unskip":
            self.skipped.discard(value)
        self.said = "Undid the last change"

    # --- everything a page needs to draw one month -----------------------------------

    def view(self, month: date | None = None) -> dict:
        first = (month or WINDOW[0]).replace(day=1)
        suggestions = self.suggestions()
        planned_cost = sum(e.cost for e in self.events)
        target = BUDGET * SHARE
        fit = sum(s["cost"] for s in suggestions)

        items: dict[str, list[dict]] = {}
        for e in self.events:
            items.setdefault(e.date.isoformat(), []).append(
                {"ref": f"p:{e.id}", "state": "planned", "title": e.title, "meta": _dollars(e.cost)})
        for s in suggestions:
            items.setdefault(s["date"], []).append(
                {"ref": f"s:{s['key']}", "state": "suggested", "title": s["title"], "meta": _dollars(s["cost"]), "key": s["key"]})
        for d, title in CLUB:
            items.setdefault(d.isoformat(), []).append({"ref": f"c:{title}", "state": "club", "title": title, "meta": ""})

        weeks = []
        for week in calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month):
            weeks.append([
                {"date": d.isoformat(), "day": d.day, "out": d.month != first.month,
                 "items": items.get(d.isoformat(), [])}
                for d in week
            ])
        prev_month = (first - timedelta(days=1)).replace(day=1)
        next_month = (first + timedelta(days=32)).replace(day=1)
        return {
            "semester": SEMESTER, "committee": COMMITTEE,
            "month": first.isoformat(), "month_name": f"{first:%B %Y}",
            "prev": prev_month.isoformat() if prev_month >= WINDOW[0].replace(day=1) else None,
            "next": next_month.isoformat() if next_month <= WINDOW[1] else None,
            "weeks": weeks,
            "suggestions": suggestions,
            "plan": [
                {"id": e.id, "title": e.title, "date": e.date.isoformat(), "cost": e.cost,
                 "when": f"{e.date:%a %b} {e.date.day}"}
                for e in sorted(self.events, key=lambda e: e.date)
            ],
            "budget": BUDGET, "target": target, "planned": planned_cost, "fits": fit,
            "room": target - planned_cost, "keep_free": BUDGET - target,
            "can_undo": bool(self.undo), "said": self.said,
        }


def _dollars(amount: float) -> str:
    return f"${amount:,.0f}" if amount else "No cost yet"


PLANS: dict[str, Plan] = {"htmx": Plan()}


def act(who: str, action: dict) -> None:
    """Apply one change to the in-memory plan."""
    plan = PLANS[who]
    kind = action.get("type")
    if kind == "add":
        plan.add(str(action["key"]))
    elif kind == "add_all":
        plan.add_all()
    elif kind == "new":
        plan.new(str(action.get("title", "")), date.fromisoformat(action["date"]), float(action.get("cost") or 0))
    elif kind == "move":
        plan.move(str(action["ref"]), date.fromisoformat(action["date"]))
    elif kind == "remove":
        plan.remove(int(action["id"]))
    elif kind == "skip":
        plan.skip(str(action["key"]))
    elif kind == "undo":
        plan.undo_last()
