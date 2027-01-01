"""
What Events > Charges shows and what it lets each person do
(`ais_fmd/views/EventCharges.py`): a month of charges drawn beside the events they
paid for, a line from each charge to its event.

The picture itself is the shared code's (`ais_fmd.domain.charge_links.build`): weeks,
charge items, event items, and how sure each link is. This module asks for it the way
the Streamlit page does and turns it into what the template draws, and into the sets
the write routes check a request against.

Who sees what is decided before the picture is built. A VP's picture is built from
their own committee's transactions only (`open_book`), so another committee's charge
is not in it at all, and an event's totals are filled in only for their own
committee's events. The treasurer and the President see everything; the President
changes nothing.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, replace
from datetime import date, timedelta
from urllib.parse import urlencode

import pandas as pd

import boot  # noqa: F401
import clubevents
import identity as who
import memo
import timing
from ais_fmd.auth import Identity
from ais_fmd.config import categories, vp_committees
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl
from ais_fmd.domain import events as events_domain
from ais_fmd.ui import charge_map as words     # only its text: labels, tooltips and how a status reads

ROUTE = "/events/charges"
# "confirmed" keeps its name in the address; it shows what is settled: confirmed, or filed as needing no event.
SHOWS = {"review": ("Needs review", cl.FILTER_REVIEW), "confirmed": ("Done", cl.FILTER_CONFIRMED),
         "all": ("All", cl.FILTER_ALL)}
STEPS = ("dispute", "unlink")
UNDO = "charges_undo"            # the one reversible last change, in the session: {"tid", "event_id", "text", "by"[, "filed"]}
LAST = "charges_last"            # the answer just given in the panel, shown once above the next charge: {"tid", "text", "by", "next"}
MOST_REASON = 200           # what the backend keeps of an unlink's reason
EVENT_REACH = 21            # an event's panel looks this many days either side of it for charges


def _dow(day: date) -> str:
    return f"{day:%a} {day:%b} {day.day}"


def _money(amount: float, cents: bool = True) -> str:
    return f"${amount:,.2f}" if cents else f"${amount:,.0f}"


# --- Who is looking ------------------------------------------------------------------------


@dataclass(frozen=True)
class Scope:
    scoped: bool                 # a VP: their own committee's charges, and money on their own committee's events
    lines: frozenset[int]        # a VP's budget lines
    title: str
    is_treasurer: bool           # links anything, moves, unlinks
    can_act: bool                # the treasurer, or a VP for their own committee

    @property
    def my_ids(self) -> set[int] | None:
        return set(self.lines) if self.scoped else None

    @property
    def link_scope(self) -> tuple[int, ...] | None:
        """What the backend is told this person may link: None is the treasurer, otherwise their lines."""
        return None if self.is_treasurer else tuple(sorted(self.lines))


def scope_of(identity: Identity) -> Scope:
    scoped = identity.committee_scoped
    lines = frozenset(vp_committees.budget_ids_for(identity.committee_id)) if scoped else frozenset()
    return Scope(scoped=scoped, lines=lines, title=vp_committees.title_for(identity.committee_id) if scoped else "",
                 is_treasurer=identity.can_write, can_act=identity.can_write or (scoped and not identity.read_only))


@dataclass
class Book:
    scope: Scope
    money: pd.DataFrame          # the transactions this person may see
    events: pd.DataFrame
    links: pd.DataFrame
    committees: pd.DataFrame
    rejections: pd.DataFrame | None
    semesters: dict              # term id -> its semester's name, for a link to the calendar
    today: date

    def event(self, event_id: int):
        hit = self.events[self.events["event_id"] == event_id]
        return None if hit.empty else hit.iloc[0]

    def event_day(self, event_id: int) -> date:
        return pd.to_datetime(self.event(event_id)["event_date"]).date()

    def event_title(self, event_id: int | None) -> str:
        row = self.event(event_id) if event_id is not None else None
        return "that event" if row is None else str(row["title"])

    def event_name(self, event_id: int) -> str:
        row = self.event(event_id)
        return str(event_id) if row is None else f"{_dow(pd.to_datetime(row['event_date']).date())} · {row['title']}"

    def money_ok(self, event_id: int | None) -> bool:
        """May this person book a charge to this event: it exists, and for a VP it is their own committee's."""
        row = self.event(event_id) if event_id is not None else None
        if row is None:
            return False
        if not self.scope.scoped:
            return True
        committee = pd.to_numeric(row["committee_id"], errors="coerce")
        return bool(pd.notna(committee) and int(committee) in self.scope.lines)

    def has_charge(self, transaction_id: int) -> bool:
        """Whether this purchase is among the rows this person may see at all."""
        return bool((self.money["transactionid"] == transaction_id).any())

    def calendar_href(self, event_id: int) -> str:
        row = self.event(event_id)
        day = pd.to_datetime(row["event_date"]).date()
        asked = clubevents.Asked(semester=str(self.semesters.get(row["term_id"]) or ""), month=f"{day.year}-{day.month:02d}",
                                 event=int(event_id))
        return asked.href()


def open_book(identity: Identity, today: date | None = None) -> Book:
    scope = scope_of(identity)
    bundle = repo.load_bundle()
    money = bundle.transactions
    if scope.scoped:
        money = money[pd.to_numeric(money["budget_category"], errors="coerce").isin(scope.lines)]
    try:
        rejections = repo.load_link_rejections()
    except Exception:  # noqa: BLE001 - as on the Streamlit page: rejections are an extra guard, not a requirement
        rejections = None
    terms = bundle.terms
    semesters = dict(zip(terms["TermID"], terms["Semester"])) if not terms.empty else {}
    return Book(scope=scope, money=money, events=repo.load_events(), links=repo.load_event_links(),
                committees=repo.load_committees(), rejections=rejections, semesters=semesters, today=today or date.today())


def turned_down(book: Book) -> pd.DataFrame:
    """The pairs somebody turned down, plus those the days or the hour rule out (timing.py), as the shared code reads them."""
    def make() -> pd.DataFrame:
        out = pd.DataFrame(sorted(timing.misfits(book.money, book.events)), columns=["transaction_id", "event_id"]).assign(reason=None)
        real = book.rejections
        return out if real is None or real.empty else pd.concat([real, out], ignore_index=True)

    return memo.kept(("charges.turned-down", book.scope.scoped, tuple(sorted(book.scope.lines))), make)


def built(book: Book, start: date, end: date, **more) -> cl.ViewModel:
    """
    `charge_links.build` with the days and hours respected: a guess that can't be right is not made, and one stored
    before this rule is a weak guess that says why, so no "confirm all" can take it.
    """
    full = cl.build(book.money, book.events, book.links, start, end, committees=book.committees, rejections=turned_down(book), **more)
    for charge in list(full.charges.values()):
        event = book.event(charge.event_id) if charge.state == cl.INFERRED else None
        if event is not None and not (fits := timing.fit_event(charge.details, charge.day, event)).ok:
            full.charges[charge.id] = replace(charge, confidence=min(charge.confidence or 0.3, 0.3), confidence_label=events_domain.LOW,
                                              reason=fits.says)
    return full


# --- What the address asks for -------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    month: tuple[int, int] | None = None
    committee: int | None = None     # one committee's charges (anyone but a VP)
    show: str = "review"
    look: str = "map"                # "table": the month's open charges as rows to tick (the treasurer's)
    charge: int | None = None        # the charge whose panel is open
    step: str = ""                   # "dispute" or "unlink": that panel's second step
    event: int | None = None         # the event whose panel is open (what it cost, and what may belong to it)
    done: bool = False               # the review ran out of charges: the panel says so
    bulk: bool = False               # the bulk confirm, waiting for "Yes"

    def href(self, **changes) -> str:
        now = {**self.__dict__, **changes}
        query: list[tuple[str, str]] = []
        if now["month"]:
            query.append(("month", f"{now['month'][0]}-{now['month'][1]:02d}"))
        if now["committee"] is not None:
            query.append(("committee", str(now["committee"])))
        if now["show"] != "review":
            query.append(("show", now["show"]))
        if now["look"] == "table":
            query.append(("look", "table"))
        if now["charge"] is not None:
            query.append(("charge", str(now["charge"])))
            if now["step"]:
                query.append(("step", now["step"]))
        elif now["event"] is not None:
            query.append(("event", str(now["event"])))
        elif now["done"]:
            query.append(("done", "1"))
        elif now["bulk"]:
            query.append(("bulk", "1"))
        return ROUTE + (f"?{urlencode(query)}" if query else "")

    def closed(self) -> str:
        """This view with no panel open and nothing waiting."""
        return self.href(charge=None, step="", event=None, done=False, bulk=False)

    def at(self, charge_id: int) -> str:
        """This view with that charge's panel open."""
        return self.href(charge=charge_id, step="", event=None, done=False, bulk=False)


def _whole(raw: object) -> int | None:
    text = str(raw or "").strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 else None


def _month(raw: object) -> tuple[int, int] | None:
    text = str(raw or "")
    if len(text) == 7 and text[4] == "-" and text[:4].isdigit() and text[5:].isdigit() and 1 <= int(text[5:]) <= 12:
        return int(text[:4]), int(text[5:])
    return None


def read(params, identity: Identity) -> Asked:
    """
    What a query string asks for. A VP naming a committee that is not theirs is
    refused here (`who.lines_for`); their own changes nothing, since their picture
    is always their own committee's.
    """
    committee = _whole(params.get("committee"))
    if identity.committee_scoped:
        if committee is not None:
            who.lines_for(identity, committee)
        committee = None
    show = str(params.get("show") or "review")
    step = str(params.get("step") or "")
    return Asked(
        month=_month(params.get("month")), committee=committee, show=show if show in SHOWS else "review",
        look="table" if params.get("look") == "table" and identity.can_write else "map",
        charge=_whole(params.get("charge")), step=step if step in STEPS else "", event=_whole(params.get("event")),
        done=params.get("done") == "1", bulk=params.get("bulk") == "1",
    )


# --- What a person may do to a charge ------------------------------------------------------


def may_move(scope: Scope, charge: cl.ChargeItem) -> bool:
    """The treasurer: any charge. A VP: only one nobody has confirmed (unlinked, suggested or guessed)."""
    return scope.is_treasurer or (scope.can_act and charge.state != cl.CONFIRMED)


def may_confirm(scope: Scope, charge: cl.ChargeItem) -> bool:
    return (scope.can_act and charge.tier in cl.UNCONFIRMED_TIERS
            and (not scope.scoped or (charge.committee_id is not None and charge.committee_id in scope.lines)))


def may_accept(book: Book, charge: cl.ChargeItem) -> bool:
    """A suggestion (nothing stored yet) that this person may say yes to: their own charge, an event they may book to."""
    scope = book.scope
    return (scope.can_act and charge.state == cl.SUGGESTED and book.money_ok(charge.event_id)
            and (not scope.scoped or (charge.committee_id is not None and charge.committee_id in scope.lines)))


def may_reject(scope: Scope, charge: cl.ChargeItem) -> bool:
    """
    "Not this event" in one click: a suggestion, or the treasurer's no to a guess.
    A VP's no to a stored link goes to the treasurer with a reason instead (the dispute step).
    """
    if not scope.can_act or charge.event_id is None:
        return False
    return charge.state == cl.SUGGESTED or (charge.state == cl.INFERRED and not scope.scoped)


def link_choices(book: Book, charge: cl.ChargeItem) -> list[int]:
    """Events within a month of the charge that this person may book it to, closest first; any already over when it was bought come last."""
    days = pd.to_datetime(book.events["event_date"], errors="coerce").dt.date
    near = book.events[(days >= charge.day - timedelta(days=30)) & (days <= charge.day + timedelta(days=30))]
    found = [int(e) for e in near["event_id"] if book.money_ok(int(e)) and int(e) != charge.event_id]
    over = {e: book.event_day(e) < charge.day and not timing.fit_event(charge.details, charge.day, book.event(e)).ok for e in found}
    return sorted(found, key=lambda e: (over[e], abs((book.event_day(e) - charge.day).days), e))


def alternatives(book: Book, charge: cl.ChargeItem, limit: int = 3) -> list[tuple[int, float]]:
    """Up to `limit` other events nearby, best first, never a pair that was turned down, only ones this person may book to."""
    if not book.scope.can_act or not may_move(book.scope, charge):
        return []
    allowed = {int(e) for e in book.events["event_id"] if book.money_ok(int(e))}
    return cl.runner_ups(book.money, charge.id, book.events, book.committees, exclude_event=charge.event_id,
                         rejected=turned_down(book), allowed_event_ids=allowed, limit=limit)


def targets(book: Book, full: cl.ViewModel, charge: cl.ChargeItem) -> set[int]:
    """
    Every event the page offers for this charge: the cards it can be dropped on
    (the month's events), the panel's list (within a month of the charge), its
    likely events, and the suggested event itself.
    """
    if not may_move(book.scope, charge):
        return set()
    offered = set(link_choices(book, charge)) | {event for event, _ in alternatives(book, charge)}
    offered |= {event_id for event_id in full.events if event_id != charge.event_id}
    if charge.state == cl.SUGGESTED and charge.event_id is not None:
        offered.add(charge.event_id)
    return {event_id for event_id in offered if book.money_ok(event_id)}


# --- The month as a table ------------------------------------------------------------------


def to_link(full: cl.ViewModel) -> list[cl.ChargeItem]:
    """Every charge nobody has settled, clearest matches first; the ones a VP turned down, waiting on the treasurer, last."""
    queue = cl.review_queue(full)
    waiting = sorted((c for c in full.charges.values() if c.state in (cl.INFERRED, cl.SUGGESTED, cl.UNLINKED) and c.id not in set(queue)),
                     key=lambda c: (c.day, c.id))
    return [full.charges[i] for i in queue] + waiting


def _guess(charge: cl.ChargeItem) -> int | None:
    return charge.event_id if charge.state in (cl.INFERRED, cl.SUGGESTED) else None


def table_events(book: Book, charge: cl.ChargeItem) -> list[int]:
    """The events a row of the table offers: its guess, then the others within a month, closest first."""
    guess = _guess(charge)
    return ([guess] if guess is not None else []) + [e for e in link_choices(book, charge) if e != guess]


def _link_table(book: Book, full: cl.ViewModel, asked: Asked) -> list[dict]:
    rows = []
    for charge in to_link(full):
        guess = _guess(charge)
        turned_down = charge.rejected_event_id
        rows.append({
            "charge": charge.id, "event": guess, "event_name": book.event_name(guess) if guess is not None else "",
            "ticked": guess is not None and turned_down is None and charge.confidence_label == "High",
            "date": f"{charge.day:%b} {charge.day.day}", "purchase": charge.label, "amount": charge.amount,
            "confidence": (charge.confidence_label or "Low") if guess is not None else "No guess",
            "why": (f"The VP says this was not {book.event_title(turned_down)}." if turned_down is not None
                    else charge.reason or "" if guess is not None else "No event nearby looks likely."),
            "choices": [{"id": e, "name": book.event_name(e)} for e in table_events(book, charge)],
            "href": asked.at(charge.id),
        })
    return rows


# --- The page ------------------------------------------------------------------------------


def _committees(book: Book) -> list[int]:
    lines = pd.to_numeric(book.money["budget_category"], errors="coerce").dropna()
    present = {categories.current_committee_id(line) for line in lines} - {None}
    return sorted(present, key=lambda c: categories.committee_name(c))


def _charge(charge: cl.ChargeItem, event: cl.EventItem | None, asked: Asked, *, book: Book, note: str | None) -> dict:
    scope = book.scope
    return {
        "id": charge.id, "label": charge.label, "amount": _money(charge.amount), "day": _dow(charge.day),
        "category": charge.category, "state": charge.state, "tier": charge.tier, "word": words.state_text(charge),
        "event": charge.event_id if charge.event_id is not None and charge.state != cl.UNLINKED else None,
        "committee": charge.color_key, "selected": charge.id == asked.charge, "weak": charge.tier == cl.T_WEAK,
        "draggable": scope.can_act and may_move(scope, charge), "confirmable": may_confirm(scope, charge),
        # Saying yes to a suggestion links it: the box's button does that in one click.
        "accept": charge.event_id if may_accept(book, charge) else None,
        "note": note, "tip": words.tooltip(charge), "aria": words.aria_label(charge, event),
        "href": asked.at(charge.id),
    }


def _event(event: cl.EventItem, book: Book, asked: Asked) -> dict:
    facts = [_dow(event.day)] + ([f"{event.attendance} came"] if event.attendance is not None else [])
    label = f"{event.title}, {_dow(event.day)}, {event.committee or 'no committee'}."
    if event.money_visible:
        label += (f" {_money(event.confirmed_total or 0, False)} confirmed, {_money(event.inferred_total or 0, False)} "
                  f"not yet confirmed, {cl.plural(event.confirmed_count + event.inferred_count, 'charge')}.")
    else:
        label += " Money hidden."
    droppable = book.scope.can_act and book.money_ok(event.id)
    return {
        "id": event.id, "title": event.title, "facts": " · ".join(facts), "committee": event.committee or "No committee",
        "color": event.color_key, "money_visible": event.money_visible,
        "confirmed": _money(event.confirmed_total, False) if event.confirmed_total else "",
        "inferred": _money(event.inferred_total, False) if event.inferred_total else "",
        "owner": event.committee or "its committee", "droppable": droppable,
        "tip": event.title + (" · " + event.location if event.location else ""), "aria": label,
        # A card opens the event's own panel: what it cost, and the open charges that may belong to it.
        "href": asked.href(event=event.id, charge=None, step="", done=False, bulk=False),
    }


def view(book: Book, asked: Asked) -> dict:
    """
    One month as the page shows it. `full` is the whole month's picture and `model`
    the part the Show filter keeps; the write routes check against `full`.
    """
    scope = book.scope
    if book.events.empty:
        return {"state": "no-events"}
    months = cl.months_with_data(book.money, book.events)
    if (book.today.year, book.today.month) not in months:
        months = sorted([*months, (book.today.year, book.today.month)])
    month = asked.month if asked.month in months else cl.default_month(book.money, book.events, book.today)
    at = months.index(month) if month in months else len(months) - 1
    month = months[at]

    present = [] if scope.scoped else _committees(book)
    committee = asked.committee if asked.committee in present else None
    if scope.scoped:
        scope_ids, scope_label = scope.my_ids, scope.title
    elif committee is None:
        scope_ids, scope_label = None, "All committees"
    else:
        # The committee's own line plus any retired line that folds into it.
        scope_ids = {committee} | {line for line, (owner, _) in categories.RETIRED_LINES.items() if owner == committee}
        scope_label = categories.committee_name(committee)
    asked = Asked(**{**asked.__dict__, "month": month, "committee": committee})

    start, end = cl.month_range(*month)
    # The month's picture takes a fifth of a second or more to build and only changes when the data does, so it is
    # kept (memo.py): per month, per committee shown, and per scope, so a VP's picture is never anyone else's.
    full = memo.kept(
        ("charges.month", scope.scoped, tuple(sorted(scope.lines)), None if scope_ids is None else tuple(sorted(scope_ids)), month),
        lambda: built(book, start, end, scope_ids=scope_ids, money_ids=scope.my_ids))
    model = cl.filtered(full, SHOWS[asked.show][1])
    month_word = calendar.month_name[month[1]]

    done = cl.progress(full)
    # What is left: for someone who can answer, the review queue (a charge waiting on the treasurer is not in it).
    queue = cl.review_queue(full) if scope.can_act else []
    left = queue if scope.can_act else [c.id for c in full.charges.values() if c.state in (cl.INFERRED, cl.SUGGESTED, cl.UNLINKED)]
    waiting = done["total"] - done["done"] - len(left)
    detail = f"{done['done']} of {done['total']} done in {month_word}"
    if left:
        detail += f". ${sum(full.charges[i].amount for i in left):,.0f} still to match"
    if waiting:
        detail += f". {waiting} waiting on the treasurer"
    review = {
        "headline": f"{cl.plural(len(left), 'charge')} to review" if left else f"{month_word} is done", "detail": detail + ".",
        "start": asked.at(queue[0]) if queue else "",
    }
    picture = cl.money_picture(full)
    # A part with no charges in it is left out.
    parts = [(key, name) for key, name in (("confirmed", "Confirmed"), ("filed", "No event needed"), ("unconfirmed", "Not yet confirmed"),
                                           ("suggestion", "Suggestions"), ("none", "Not on an event")) if picture[key][1]]
    total = sum(picture[key][0] for key, _ in parts) or 1.0
    strip = {
        "parts": [{"key": key, "name": name, "amount": _money(picture[key][0], False), "count": cl.plural(picture[key][1], "charge"),
                   "width": f"{picture[key][0] / total * 100:.2f}", "drawn": picture[key][0] > 0} for key, name in parts],
        "says": f"{month_word} charges by status: " + "; ".join(
            f"{name} {_money(picture[key][0], False)}, {cl.plural(picture[key][1], 'charge')}" for key, name in parts),
    }

    table = None
    if not scope.scoped and committee is None and full.charges:
        table = [{
            "name": row["name"], "confirmed": row["confirmed"], "unconfirmed": row["unconfirmed"], "review": row["review"],
            "oldest": "" if row["oldest"] is None else cl.plural(row["oldest"], "day"),
            "href": asked.href(committee=row["id"], charge=None, event=None, done=False, bulk=False) if row["id"] in present else "",
        } for row in cl.committee_table(full, book.today)]

    notes = {c.id: f"Not {book.event_title(c.rejected_event_id)}: sent to the treasurer "
                   f"{cl.age_text(c.rejected_at, book.today) or 'already'}"
             for c in model.charges.values() if c.rejected_event_id is not None}
    notes.update({c.id: c.filed_note for c in model.charges.values() if c.filed_note})

    def drawn(charge_id: int) -> dict:
        charge = model.charges[charge_id]
        return _charge(charge, model.events.get(charge.event_id), asked, book=book, note=notes.get(charge_id))

    cards = {event_id: _event(event, book, asked) for event_id, event in model.events.items()}
    weeks = []
    for week in model.weeks:
        if not week.charge_ids and not week.event_ids:
            weeks.append({"empty": True, "span": words.week_span(week.start)})
            continue
        strong = [i for i in cl.week_strong_ids(model, week) if may_confirm(scope, model.charges[i])]
        weeks.append({
            "empty": False, "label": week.label, "start": week.start.isoformat(), "strong": strong,
            "counts": f"{cl.plural(len(week.charge_ids), 'charge')} · {cl.plural(len(week.event_ids), 'event')}",
            "charges": [drawn(i) for i in week.charge_ids], "events": [cards[i] for i in week.event_ids],
        })

    # The narrow-screen layout: every event with its charges under it, then the charges on no event.
    by_event: dict[int, list[dict]] = {}
    loose: list[dict] = []
    for charge in sorted(model.charges.values(), key=lambda c: (c.day, c.id)):
        on_event = charge.event_id is not None and charge.state != cl.UNLINKED and charge.event_id in model.events
        (by_event.setdefault(charge.event_id, []) if on_event else loose).append(drawn(charge.id))
    groups = [{"event": cards[event.id], "charges": by_event.get(event.id, [])}
              for event in sorted(model.events.values(), key=lambda e: (e.day, e.id))]

    # Every strong and probable match in the month at once (never a weak guess). It asks first.
    bulk = None
    ids = cl.bulk_ids(full, scope.my_ids) if scope.can_act else []
    if ids:
        weak = cl.weak_ids(full, scope.my_ids)
        summary = cl.bulk_summary(full, ids)
        bulk = {
            "ids": ids, "label": f"Confirm {len(ids)} likely",
            "tip": f"Confirm every strong and probable match at once: ${summary['total']:,.0f}. It asks first.",
            "asking": asked.bulk, "href": asked.href(bulk=True, charge=None, event=None, done=False) + "#review",
            "question": f"Confirm {cl.plural(len(ids), 'link')} worth ${summary['total']:,.0f} in {month_word}?",
            "rest": (", ".join(f"{name} {n} (${amount:,.0f})" for name, (n, amount) in summary["by_committee"].items()) + ". "
                     + (f"{cl.plural(len(weak), 'weak guess', 'weak guesses')} left for you to check. " if weak else "")
                     + "Confirmed links count as what each event cost."),
        }

    return {
        "state": "map", "asked": asked, "full": full, "model": model, "month_word": month_word, "scope_label": scope_label,
        "months": [{"value": f"{y}-{m:02d}", "name": f"{calendar.month_name[m]} {y}", "on": (y, m) == month} for y, m in months],
        "earlier": asked.href(month=months[at - 1], charge=None, event=None, done=False, bulk=False) if at > 0 else "",
        "later": asked.href(month=months[at + 1], charge=None, event=None, done=False, bulk=False) if at < len(months) - 1 else "",
        "committees": [{"id": c, "name": categories.committee_name(c)} for c in present], "committee": committee,
        "shows": [{"key": key, "label": label, "on": key == asked.show,
                   "href": asked.href(show=key, charge=None, event=None, done=False, bulk=False)}
                  for key, (label, _) in SHOWS.items()],
        "looks": [{"label": label, "on": key == asked.look, "href": asked.href(look=key, show="review", charge=None, event=None, done=False, bulk=False)}
                  for key, label in (("map", "Map"), ("table", "Table"))] if scope.is_treasurer else [],
        "to_link": _link_table(book, full, asked) if asked.look == "table" and scope.is_treasurer else None,
        "review": review if full.charges else None, "queue": queue, "strip": strip if full.charges else None,
        "table": table, "weeks": weeks, "groups": groups, "loose": loose, "bulk": bulk,
        "nothing": not full.charges and not full.events,
        # The key shows a sample of each line that is on screen; a charge on no event has no line.
        "legend": [{"tier": tier, "text": f"{cl.TIER_GLYPHS[tier]} {cl.TIER_WORDS[tier]}"} for tier in cl.TIERS
                   if tier not in (cl.T_NONE, cl.T_FILED) and any(c.tier == tier for c in model.charges.values())],
    }


# --- One charge ----------------------------------------------------------------------------


def _history(charge_id: int) -> list[str]:
    """What happened to this charge's link, newest first (`repo.load_link_history`), as the Streamlit dialog words it."""
    try:
        frame = repo.load_link_history(charge_id)
    except Exception:  # noqa: BLE001 - history is a nicety, never a reason to break the panel
        return []
    if frame is None or frame.empty:
        return []

    def said(row: dict, name: str):
        value = row.get(name)
        return value if value is not None and not pd.isna(value) and str(value).strip() else None

    lines = []
    for row in frame.to_dict("records")[:5]:
        after, before = said(row, "new_value"), said(row, "old_value")
        action = str(after) if after else f"unlinked from {before}" if before else "Changed"
        text = action[:1].upper() + action[1:]
        if said(row, "actor"):
            text += f" by {row['actor']}"
        when = pd.to_datetime(said(row, "changed_at"), errors="coerce")
        if not pd.isna(when):
            text += f" on {_dow(when.date())}"
        lines.append(text)
    return lines


MATCH_LEAD = {cl.T_CONFIRMED: "Confirmed for", cl.T_STRONG: "Strong match", cl.T_PROBABLE: "Probable match",
              cl.T_WEAK: "Weak guess", cl.T_SUGGESTION: "Possible match"}


def panel(book: Book, seen: dict, asked: Asked) -> dict:
    """
    The open charge, as one question: which event was this for? Top to bottom:
    the charge, its best match with yes and no, the next-likeliest events, then
    the other answers (another event, or no event at all).
    """
    scope, full, queue = book.scope, seen["full"], seen["queue"]
    charge = full.charges.get(asked.charge)
    if charge is None:
        return {"missing": True}
    event = full.events.get(charge.event_id) if charge.event_id is not None else None
    score = charge.match_score
    committee = categories.committee_name(charge.committee_id) if charge.committee_id is not None else None
    linked = charge.state in (cl.INFERRED, cl.CONFIRMED)
    out = {
        "missing": False, "id": charge.id, "label": charge.label, "amount": _money(charge.amount),
        "when": f"{_dow(charge.day)}, {charge.category}", "category": charge.category,
        "details": charge.details or "(no bank text)", "history": _history(charge.id),
        "rejected": (f"Not {book.event_title(charge.rejected_event_id)}: sent to the treasurer "
                     f"{cl.age_text(charge.rejected_at, book.today) or 'already'}.") if charge.rejected_event_id is not None else "",
        "event_name": book.event_name(charge.event_id) if charge.event_id is not None else "",
        "event_title": book.event_title(charge.event_id), "can_act": scope.can_act, "step": "",
        "match": None, "filed": None, "likely": None, "more": None, "locked": False, "left": "", "skip": "",
    }
    if asked.step == "dispute" and scope.scoped and scope.can_act and linked:
        return out | {"step": "dispute"}
    if asked.step == "unlink" and scope.is_treasurer and linked:
        return out | {"step": "unlink"}

    if event is not None:
        why = (cl.plain_why(charge.reason, "the event", committee=None if scope.scoped else committee, likely=charge.likely)
               if charge.reason else "")
        out["match"] = {
            "lead": MATCH_LEAD[charge.tier], "title": event.title, "line": _dow(event.day) + (f". {why}" if why else ""),
            "score": f"match score {score:.2f}" if score is not None and charge.tier != cl.T_CONFIRMED else "",
            "confirm": may_confirm(scope, charge), "accept": event.id if may_accept(book, charge) else None,
            "unlink": charge.state == cl.CONFIRMED and scope.is_treasurer,
            # A VP's no to a stored link goes to the treasurer with a reason; any other no is one click.
            "dispute": linked and scope.scoped and scope.can_act, "reject": may_reject(scope, charge),
        }
    elif charge.state == cl.FILED:
        out["filed"] = {"label": charge.filed_label or "", "note": charge.filed_note, "unfile": scope.can_act}

    if scope.can_act and may_move(scope, charge):
        likely = alternatives(book, charge, 3 if charge.event_id is None else 2) if charge.state not in (cl.FILED, cl.CONFIRMED) else []
        if likely:
            out["likely"] = {"lead": "Or one of these" if event is not None else "Likely events",
                             "events": [{"id": event_id, "title": book.event_title(event_id), "day": _dow(book.event_day(event_id))}
                                        for event_id, _ in likely]}
        # With nothing to go on, the kinds of spending are open on the likeliest one; otherwise they wait to be asked for.
        nothing = charge.state == cl.UNLINKED and not likely
        first = [event_id for event_id, _ in alternatives(book, charge)]
        choices = first + [event_id for event_id in link_choices(book, charge) if event_id not in first]
        out["more"] = {
            "lead": "No event matched. What was it?" if nothing else "Something else?", "open": nothing,
            "labels": list(cl.NO_EVENT_LABELS), "label": charge.filed_label or cl.likely_label(charge.details),
            "note": charge.filed_note, "most": cl.NOTE_MAX,
            "choices": [{"id": event_id, "name": book.event_name(event_id)} for event_id in choices],
            "placeholder": "Events within a month" + (" (your committee's)" if scope.scoped else ""),
        }
    elif scope.scoped and scope.can_act:
        out["locked"] = True

    if charge.id in queue:
        out["left"] = f"{len(queue)} left in {seen['month_word']}"
        following = cl.next_to_review(queue, charge.id)
        out["skip"] = asked.at(following) if following is not None else ""
    return out


def finished(seen: dict) -> dict:
    """The review ran out of charges: say so, and offer the way out."""
    whose = "" if seen["scope_label"] == "All committees" else f" for {seen['scope_label']}"
    return {"finished": True, "text": f"Every charge in {seen['month_word']} is settled{whose}."}


# --- One event -----------------------------------------------------------------------------


def _likely_tick(charge: cl.ChargeItem, event_id: int) -> bool:
    """Whether a possible charge starts ticked: it already points at this event, and not weakly."""
    return charge.event_id == event_id and (charge.tier in (cl.T_STRONG, cl.T_PROBABLE) or charge.confidence_label in ("High", "Medium"))


def event_offer(book: Book, event_id: int) -> tuple[cl.ViewModel, list[cl.ChargeItem]]:
    """
    The charges an event's panel offers, as this person sees them: first the ones the
    rules guessed onto it, then the open charges within three weeks that it could
    explain, best first. The route that saves the ticks checks them against this.
    """
    day = book.event_day(event_id)
    near = built(book, day - timedelta(days=EVENT_REACH), day + timedelta(days=EVENT_REACH), money_ids=book.scope.my_ids)
    guessed = sorted((c for c in near.charges.values() if c.event_id == event_id and c.state == cl.INFERRED), key=lambda c: (c.day, c.id))
    refused = turned_down(book)
    possible = cl.possible_charges(book.money, event_id, book.events, near, book.committees, rejected=refused[refused["event_id"] == event_id])
    taken = {c.id for c in guessed}
    return near, guessed + [near.charges[charge_id] for charge_id, _ in possible if charge_id not in taken]


def event_panel(book: Book, seen: dict, asked: Asked) -> dict:
    """One event: what it has cost so far, and the open charges that could belong to it."""
    full = seen["full"]
    if asked.event not in full.events or book.event(asked.event) is None:
        return {"missing": True}
    event_id = asked.event
    near, offered = event_offer(book, event_id)
    event = near.events.get(event_id)
    visible = event is not None and event.money_visible
    settled = sorted((c for c in near.charges.values() if c.event_id == event_id and c.state == cl.CONFIRMED), key=lambda c: (c.day, c.id))
    where = event.location if event is not None and event.location else ""
    order = [e.id for e in sorted(full.events.values(), key=lambda e: (e.day, e.id)) if e.money_visible]
    following = order[order.index(event_id) + 1] if event_id in order and order.index(event_id) + 1 < len(order) else None
    return {
        "missing": False, "id": event_id, "title": book.event_title(event_id),
        "when": _dow(book.event_day(event_id)) + (f", {where}" if where else ""), "visible": visible,
        "settled": [{"label": c.label, "amount": _money(c.amount)} for c in settled] if visible else [],
        "total": _money(sum(c.amount for c in settled)),
        "offered": [{"id": c.id, "amount": _money(c.amount), "label": c.label, "day": _dow(c.day), "ticked": _likely_tick(c, event_id)}
                    for c in offered] if visible else [],
        "may": book.scope.can_act and book.money_ok(event_id),
        "next": asked.href(event=following, charge=None, step="", done=False, bulk=False) if following is not None else "",
        "next_name": book.event_name(following) if following is not None else "",
        "calendar": book.calendar_href(event_id),
    }
