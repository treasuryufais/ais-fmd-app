"""
When a purchase can have been made for an event (Mason, 2026-12-31):

  food            the day of or the day before; a grocery shop up to three days before
  venue, bowling  the day of; posted a day or so after when the bank gives no purchase day
  bar             the night itself, or past midnight
  paid back       a person is paid back after the event, up to three weeks
  anything else   the day of, or up to a week before

A purchase the bank dates after an event never paid for that event.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

import boot  # noqa: F401
from ais_fmd.domain import events as events_domain

POSTED_LATE = 3           # days a purchase with no printed day may post after its event: a Friday night posts on Monday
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


def _days(n: int, before: bool) -> str:
    return f"the day {'before' if before else 'after'}" if n == 1 else f"{n} days {'before' if before else 'after'}"


def fit(details: str, spent: date, event: date) -> Fit:
    """Whether a purchase on `spent` can have been for an event on `event`, and how well the days agree."""
    kind, gap, printed = kind_of(details), (spent - event).days, has_purchase_day(details)
    verb = "Paid back" if kind == "person" else "Bought" if printed else "Posted"
    if gap == 0:
        return Fit(True, 1.0, f"{verb} the same day")
    says = f"{verb} {_days(abs(gap), gap < 0)}"
    if kind == "person":
        if gap > 0:
            return Fit(gap <= PAID_BACK, max(0.2, 0.9 - 0.035 * gap), says)
        return Fit(gap >= -3, 0.4, says)
    if gap < 0:
        likely, longest = _BEFORE[kind]
        if -gap <= likely:
            return Fit(True, 0.9, says)
        return Fit(-gap <= longest, max(0.2, 0.6 - 0.08 * (-gap - likely)), says)
    if printed:
        # Bought after it was over. Only a bar tab closed past midnight still counts.
        return Fit(kind == "bar" and gap == 1, 0.5, says)
    return Fit(gap <= POSTED_LATE, {1: 0.8, 2: 0.45}.get(gap, 0.3), says)
