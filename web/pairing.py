"""
Events > Charges > Pair one at a time: every open charge of a semester (or since the
first club calendar on file), one after another, with the events it could have paid for.

The guesses are the shared code's (`charge_links.build`, `runner_ups`). What this module
adds is when a purchase can have been made for an event (`timing.py`).
A purchase the bank dates after an event never paid for that event, so it is not offered
as a match. Such events stay under "Another event", marked as already over, because the
treasurer may still know better.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlencode

import pandas as pd

import boot  # noqa: F401
import chargemap
import memo
from ais_fmd.config import categories
from ais_fmd.domain import charge_links as cl
from timing import fit_event, has_purchase_day, kind_of

ROUTE = chargemap.ROUTE + "/pair"
MOST = 3                  # events offered with a number key
WIDEST = 21               # days the strip can show before it stops being readable
LATEST = 90               # days after an event somebody can still be paid back for it, when the treasurer says so


# --- What the address asks for ------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    semester: str = ""            # "" is every semester with a club calendar
    charge: int | None = None
    bulk: bool = False            # the strong matches, waiting for "Yes"

    def href(self, **changes) -> str:
        now = {**self.__dict__, **changes}
        query = [(k, str(now[k])) for k in ("semester", "charge") if now[k]] + ([("bulk", "1")] if now["bulk"] else [])
        return ROUTE + (f"?{urlencode(query)}" if query else "")


def read(params) -> Asked:
    return Asked(semester=str(params.get("semester") or "")[:40], charge=chargemap._whole(params.get("charge")),
                 bulk=params.get("bulk") == "1")


# --- The charges --------------------------------------------------------------------------


@dataclass
class Pile:
    asked: Asked
    full: cl.ViewModel
    queue: list[int]              # still to settle, clearest first
    semesters: list[str]
    since: str                    # the first semester with a club calendar
    off: set[int]                 # open charges whose guessed event was on the wrong day for them


def _spans(book: chargemap.Book, terms: pd.DataFrame) -> list[tuple[str, date, date]]:
    """The semesters that have club events, oldest first. Without events there is nothing to pair with."""
    if book.events.empty or terms.empty:
        return []
    days = pd.to_datetime(book.events["event_date"], errors="coerce").dropna().dt.date
    spans = []
    for row in terms.to_dict("records"):
        start, end = pd.to_datetime(row.get("start_date"), errors="coerce"), pd.to_datetime(row.get("end_date"), errors="coerce")
        if pd.isna(start) or pd.isna(end) or start.date() > book.today:
            continue
        if ((days >= start.date()) & (days <= end.date())).any():
            spans.append((str(row["Semester"]), start.date(), end.date()))
    return sorted(spans, key=lambda s: s[1])


def open_pile(book: chargemap.Book, terms: pd.DataFrame, asked: Asked) -> Pile | None:
    spans = _spans(book, terms)
    if not spans:
        return None
    names = [name for name, _, _ in spans]
    if asked.semester not in names:
        asked = Asked(**{**asked.__dict__, "semester": ""})
    start, end = next(((s, e) for name, s, e in spans if name == asked.semester), (spans[0][1], book.today))
    full = memo.kept(("charges.pair", start, end), lambda: chargemap.built(book, start, end))
    queue = cl.review_queue(full)
    # A guess whose days don't agree is no head start: those wait with the charges that have none.
    off = {i for i in queue if (c := full.charges[i]).event_id is not None
           and (book.event(c.event_id) is None or not fit_event(c.details, c.day, book.event(c.event_id)).ok)}
    return Pile(asked=asked, full=full, queue=[i for i in queue if i not in off and full.charges[i].event_id is not None]
                + [i for i in queue if i in off or full.charges[i].event_id is None], semesters=names, since=names[0], off=off)


def state_of(charge: cl.ChargeItem) -> str:
    """What the page showed for this charge, sent back with the answer: a charge somebody settled since is not written over."""
    return f"{charge.state}:{charge.event_id if charge.event_id is not None else ''}"


# --- The events one charge could be for -----------------------------------------------------


def _real(book: chargemap.Book, event_id: int) -> bool:
    return not cl.is_calendar_note(book.event_title(event_id))


def candidates(book: chargemap.Book, charge: cl.ChargeItem) -> list[dict]:
    """Up to three events this charge can have paid for, likeliest first. One it was bought after is never among them."""
    scores = dict(cl.runner_ups(book.money, charge.id, book.events, book.committees, rejected=book.rejections, limit=60, minimum=0.01))
    refused = set()
    if book.rejections is not None and not book.rejections.empty:
        mine = book.rejections[book.rejections["transaction_id"] == charge.id]
        refused = {int(e) for e in mine["event_id"]}
    guess = charge.event_id if charge.state in (cl.INFERRED, cl.SUGGESTED, cl.CONFIRMED) else None
    found = []
    for event_id in {*chargemap.link_choices(book, charge), *scores, *([guess] if guess is not None else [])}:
        if event_id in refused or book.event(event_id) is None or not (event_id == guess or _real(book, event_id)):
            continue
        fits = fit_event(charge.details, charge.day, book.event(event_id))
        if not fits.ok:
            continue
        score = scores.get(event_id, 0.0)
        if event_id == guess:
            score = max(score, 0.75)
        elif not score and kind_of(charge.details) == "person" and abs((charge.day - book.event_day(event_id)).days) > 7:
            continue              # a payment to a person says nothing about an event weeks away
        found.append((score + fits.weight, score, event_id, fits))
    found.sort(key=lambda f: (-f[0], abs((charge.day - book.event_day(f[2])).days), f[2]))
    lead = found[0][0] - found[1][0] if len(found) > 1 else 1.0
    return [{"id": event_id, "fits": fits, "guess": event_id == guess,
             # "Best match" is said only when something besides the date agrees and no other event is as good.
             "best": n == 0 and score >= 0.75 and fits.weight >= 0.45 and lead >= 0.1}
            for n, (_, score, event_id, fits) in enumerate(found[:MOST])]


def late(book: chargemap.Book, charge: cl.ChargeItem) -> list[int]:
    """
    For a payment to a person, the events one to three months before it, latest first: driving and the like gets paid back
    when somebody files the form. Never a guess of the site's, only there to be picked.
    """
    if kind_of(charge.details) != "person":
        return []
    days = pd.to_datetime(book.events["event_date"], errors="coerce").dt.date
    old = book.events[(days >= charge.day - timedelta(days=LATEST)) & (days < charge.day - timedelta(days=30))]
    found = [int(e) for e in old["event_id"] if book.money_ok(int(e)) and _real(book, int(e)) and int(e) != charge.event_id]
    return sorted(found, key=lambda e: (charge.day - book.event_day(e), e))


def others(book: chargemap.Book, charge: cl.ChargeItem, shown: set[int]) -> list[dict]:
    """
    Every other event within a month, in two groups: those it can have been for, and those already over when it was bought.
    A payment to a person also gets the events it may be paying back late.
    """
    groups = {True: [], False: []}
    for event_id in chargemap.link_choices(book, charge) + ([charge.event_id] if charge.event_id is not None else []):
        if event_id in shown or book.event(event_id) is None:
            continue
        day = book.event_day(event_id)
        ahead = day >= charge.day or fit_event(charge.details, charge.day, book.event(event_id)).ok
        groups[ahead].append((abs((day - charge.day).days), event_id))
    person = kind_of(charge.details) == "person"
    named = {True: "Around this payment" if person else "On or after this purchase", False: "Already over by then"}
    listed = [(named[ahead], [e for _, e in sorted(groups[ahead])]) for ahead in (True, False)]
    listed.append(("More than a month before", [e for e in late(book, charge) if e not in shown]))
    return [{"label": label, "events": [{"id": e, "name": book.event_name(e)} for e in events]} for label, events in listed if events]


def offered(book: chargemap.Book, charge: cl.ChargeItem) -> set[int]:
    """Every event the page offers for this charge; an answer naming any other is refused."""
    found = {*chargemap.link_choices(book, charge), *late(book, charge), *(c["id"] for c in candidates(book, charge))}
    return found | ({charge.event_id} if charge.event_id is not None else set())


def strong(book: chargemap.Book, pile: Pile) -> list[int]:
    """Strong matches of the site's own, in any month, whose days also agree. The others wait to be looked at."""
    ids = []
    for charge_id in pile.queue:
        charge = pile.full.charges[charge_id]
        if charge.tier == cl.T_STRONG and book.event(charge.event_id) is not None:
            fits = fit_event(charge.details, charge.day, book.event(charge.event_id))
            if fits.ok and fits.weight >= 0.45:
                ids.append(charge_id)
    return ids


# --- What the template draws ----------------------------------------------------------------


def _day(day: date) -> str:
    return f"{day:%a} {day:%b} {day.day}"


def _strip(charge: cl.ChargeItem, rows: list[dict], book: chargemap.Book) -> list[dict]:
    """The days around the charge, with each offered event on its day. Empty when they are too far apart to draw."""
    marks: dict[date, list[int]] = {}
    for n, row in enumerate(rows, start=1):
        marks.setdefault(book.event_day(row["id"]), []).append(n)
    if not marks:
        return []
    first, last = min([*marks, charge.day]), max([*marks, charge.day])
    while (last - first).days < 8:
        first, last = first - timedelta(days=1), last + timedelta(days=1)
    if (last - first).days >= WIDEST:
        return []
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [{"letter": f"{d:%a}"[:1], "number": d.day, "events": marks.get(d, []), "charge": d == charge.day, "full": _day(d)} for d in days]


def meter(pile: Pile) -> dict:
    done = cl.progress(pile.full)
    off = sum(pile.full.charges[i].state == cl.SUGGESTED for i in pile.off)
    parts = [("confirmed", "Matched", done["confirmed"]), ("filed", "No event needed", done["filed"]),
             ("unconfirmed", "Matched by the site, not checked", done["inferred"]),
             ("suggestion", "Has a likely event", done["suggested"] - off), ("none", "No likely event", done["unlinked"] + off)]
    return {"total": done["total"], "done": done["done"], "left": len(pile.queue),
            "parts": [{"key": key, "name": name, "count": count} for key, name, count in parts if count]}


def card(book: chargemap.Book, pile: Pile, charge_id: int) -> dict:
    charge = pile.full.charges[charge_id]
    rows = candidates(book, charge)
    for row in rows:
        event = book.event(row["id"])
        committee = pd.to_numeric(event["committee_id"], errors="coerce")
        said = row["fits"].says
        if row["guess"] and charge.reason:
            # The reason leads with its own reading of the days; what else agreed follows the plain sentence about them.
            extra = [part.strip() for part in charge.reason.rstrip(".").split(";")[1:] if "also close" not in part]
            said += "".join(f". {part[:1].upper()}{part[1:]}" for part in extra[:1])
        row |= {"title": str(event["title"]), "day": _day(book.event_day(row["id"])), "says": said,
                "committee": categories.committee_name(int(committee)) if pd.notna(committee) else ""}
    following = cl.next_to_review(pile.queue, charge.id)
    settled = ""
    if charge.state == cl.CONFIRMED:
        settled = f"Matched to {book.event_title(charge.event_id)}. Pick another event to move it."
    elif charge.state == cl.FILED:
        settled = f"Saved as {(charge.filed_label or 'no event needed').lower()}. Pick an event to change that."
    return {
        "id": charge.id, "label": charge.label, "amount": f"${charge.amount:,.2f}", "state": state_of(charge),
        "day": f"{'Bought' if has_purchase_day(charge.details) else 'Posted'} {_day(charge.day)}, {charge.day.year}",
        "category": charge.category, "details": charge.details, "events": rows, "strip": _strip(charge, rows, book),
        "others": others(book, charge, {r["id"] for r in rows}), "settled": settled,
        "labels": list(cl.NO_EVENT_LABELS), "label_first": charge.filed_label or cl.likely_label(charge.details), "note": charge.filed_note,
        "skip": pile.asked.href(charge=following, bulk=False) if following is not None and following != charge.id else "",
    }


def bulk_rows(book: chargemap.Book, pile: Pile, ids: list[int]) -> list[dict]:
    rows = []
    for charge_id in sorted(ids, key=lambda i: (pile.full.charges[i].day, i)):
        charge = pile.full.charges[charge_id]
        rows.append({"id": charge.id, "label": charge.label, "amount": f"${charge.amount:,.2f}", "day": _day(charge.day),
                     "event_id": charge.event_id, "event": book.event_title(charge.event_id), "event_day": _day(book.event_day(charge.event_id)),
                     "says": fit_event(charge.details, charge.day, book.event(charge.event_id)).says})
    return rows
