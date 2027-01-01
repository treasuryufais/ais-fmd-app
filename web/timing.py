"""
When a purchase can have been made for an event (Mason, 2026-12-31):

  food            the day of or the day before; a grocery shop up to three days before
  venue, bowling  the day of; posted a day or so after when the bank gives no purchase day
  bar             the night itself, or past midnight; never an event that was over by the afternoon
  paid back       a person is paid back after the event, up to three weeks
  anything else   the day of, or up to a week before

A purchase the bank dates after an event never paid for that event.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, time

import boot  # noqa: F401
import pandas as pd
from ais_fmd.domain import events as events_domain

POSTED_LATE = 3           # days a purchase with no printed day may post after its event: a Friday night posts on Monday
REACH = 45                # days either side of a charge the shared code ever looks for its event
PAID_BACK = 21            # days after an event somebody is still being paid back for it

_PERSON = re.compile(r"zelle|venmo|cash ?app|reimburs", re.I)
_GROCERY = re.compile(r"publix|costco|walmart|wal-mart|wm supercenter|sams ?club|aldi|target|instacart", re.I)
# How many days before its event each kind of purchase is still likely, and the longest it could be.
_BEFORE = {"grocery": (1, 3), "food": (1, 1), "bar": (0, 0), "drinks": (1, 3), "venue": (0, 3), "print": (7, 14), "": (1, 7)}


@dataclass(frozen=True)
class Fit:
    ok: bool                  # it can have paid for the event
    weight: float             # how well the days agree, 0 to 1
    says: str                 # in words, for the row
    how: str = ""             # "Bought", "Posted" or "Paid back"
    gap: str = ""             # "the same day", "2 days after"


def kind_of(details: str) -> str:
    """'person', 'grocery', 'food', 'bar', 'drinks', 'venue', 'print', or '' for a shop nobody has sorted."""
    if _PERSON.search(details or ""):
        return "person"
    kinds = events_domain._kind(details or "", events_domain.MERCHANT_KINDS)
    for kind in ("venue", "bar", "drinks", "print", "food"):
        if kind in kinds:
            return "grocery" if kind == "food" and _GROCERY.search(details) else kind
    return ""


def has_purchase_day(details: str) -> bool:
    """The bank printed the day it was bought ("AUTHORIZED ON 10/08"), so there is no posting delay to allow for."""
    return events_domain.AUTHORIZED_ON.search(str(details or "")) is not None


_CLOCK = re.compile(r"^(\d{2}):(\d{2})(?::\d{2})?$")
EVENING = time(17)        # an event over before this was not the night out a bar tab paid for


def over_by(start: object, end: object) -> time | None:
    """
    When a daytime event was over, or None for one that ran into the evening or has no clear time. Only "09:00" counts
    as a clock: the schedule's bare hours ("7:00", typed as 7) don't say morning or evening.
    """
    def clock(value: object) -> time | None:
        found = _CLOCK.match(str(value or "").strip())
        return time(int(found[1]), int(found[2])) if found and int(found[1]) < 24 and int(found[2]) < 60 else None

    begins, ends = clock(start), clock(end)
    if begins is None or begins < time(5):
        return None
    if ends is not None:
        return ends if begins < ends < EVENING else None
    return begins if begins < time(14) else None


def _at(t: time) -> str:
    return f"{t:%I:%M %p}".lstrip("0")


def _days(n: int, before: bool) -> str:
    return f"the day {'before' if before else 'after'}" if n == 1 else f"{n} days {'before' if before else 'after'}"


def fit(details: str, spent: date, event: date, over: time | None = None) -> Fit:
    """
    Whether a purchase on `spent` can have been for an event on `event`, and how well the days agree. `over` is when a
    daytime event ended (`over_by`): a tailgate that finished in the morning is not what a bar was for that night.
    """
    kind, gap, printed = kind_of(details), (spent - event).days, has_purchase_day(details)
    verb = "Paid back" if kind == "person" else "Bought" if printed else "Posted"
    gap_says = "the same day" if gap == 0 else _days(abs(gap), gap < 0)

    def said(ok: bool, weight: float, says: str = "") -> Fit:
        return Fit(ok, weight, says or f"{verb} {gap_says}", verb, gap_says)

    if kind == "bar" and over is not None:
        return said(False, 0.0, f"A bar tab, and this event was over by {_at(over)}")
    if gap == 0:
        return said(True, 1.0)
    if kind == "person":
        if gap > 0:
            return said(gap <= PAID_BACK, max(0.2, 0.9 - 0.035 * gap))
        return said(gap >= -3, 0.4)
    if gap < 0:
        likely, longest = _BEFORE[kind]
        if -gap <= likely:
            return said(True, 0.9)
        return said(-gap <= longest, max(0.2, 0.6 - 0.08 * (-gap - likely)))
    if printed:
        # Bought after it was over. Only a bar tab closed past midnight still counts.
        return said(kind == "bar" and gap == 1, 0.5)
    return said(gap <= POSTED_LATE, {1: 0.8, 2: 0.45}.get(gap, 0.3))


def _names(event) -> set[str]:
    """The words an event's title and place are known by."""
    return events_domain._tokens(event.get("title"), event.get("location"))


def _over(details: str, over: time | None, names: set[str]) -> time | None:
    """A brunch held at the bar itself is what that bar was paid for, whatever the hour."""
    return None if over is None or events_domain._tokens(details) & names else over


def fit_event(details: str, spent: date, event) -> Fit:
    """`fit` for a row of the club calendar."""
    over = over_by(event.get("start_time"), event.get("end_time"))
    return fit(details, spent, pd.to_datetime(event["event_date"]).date(), _over(details, over, _names(event)))


def misfits(money: pd.DataFrame, events: pd.DataFrame) -> set[tuple[int, int]]:
    """Every (charge, event) near each other in time that the days or the hour rule out, for dropping the shared code's guesses."""
    out: set[tuple[int, int]] = set()
    if money is None or money.empty or events is None or events.empty:
        return out
    near = [(int(r["event_id"]), pd.to_datetime(r["event_date"]).date(), over_by(r.get("start_time"), r.get("end_time")), _names(r))
            for r in events.to_dict("records") if pd.notna(pd.to_datetime(r["event_date"], errors="coerce"))]
    amounts = pd.to_numeric(money["amount"], errors="coerce")
    for row in money[amounts < 0].to_dict("records"):
        posted = pd.to_datetime(row.get("transaction_date"), errors="coerce")
        if pd.isna(posted) or pd.isna(row.get("transactionid")):
            continue
        details = "" if pd.isna(row.get("details")) else str(row["details"])
        spent = events_domain.spend_day(details, posted.date())
        out |= {(int(row["transactionid"]), event_id) for event_id, day, over, names in near
                if abs((spent - day).days) <= REACH and not fit(details, spent, day, _over(details, over, names)).ok}
    return out


def sensible(suggestions: list, money: pd.DataFrame, events: pd.DataFrame) -> list:
    """The shared code's suggestions, less those the days or the hour rule out."""
    if not suggestions:
        return []
    wrong = misfits(money[money["transactionid"].isin([s.transaction_id for s in suggestions])], events)
    return [s for s in suggestions if (s.transaction_id, s.event_id) not in wrong]
