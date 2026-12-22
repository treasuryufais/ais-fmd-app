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
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlencode

import pandas as pd

import boot  # noqa: F401
import clubevents
import identity as who
from ais_fmd.auth import Identity
from ais_fmd.config import categories, vp_committees
from ais_fmd.data import repositories as repo
from ais_fmd.domain import charge_links as cl
from ais_fmd.ui import charge_map as words     # only its text: labels, tooltips and how a status reads

ROUTE = "/events/charges"
SHOWS = {"review": ("Needs review", cl.FILTER_REVIEW), "confirmed": ("Confirmed", cl.FILTER_CONFIRMED),
         "all": ("All", cl.FILTER_ALL)}
STEPS = ("dispute", "unlink")
UNDO = "charges_undo"            # the one reversible last change, in the session: {"tid", "event_id", "text", "by"}
MOST_REASON = 200           # what the backend keeps of an unlink's reason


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


# --- What the address asks for -------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    month: tuple[int, int] | None = None
    committee: int | None = None     # one committee's charges (anyone but a VP)
    show: str = "review"
    charge: int | None = None        # the charge whose panel is open
    step: str = ""                   # "dispute" or "unlink": that panel's second step
    to: int | None = None            # an event picked for the open charge by clicking its card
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
        if now["charge"] is not None:
            query.append(("charge", str(now["charge"])))
            if now["step"]:
                query.append(("step", now["step"]))
            if now["to"] is not None:
                query.append(("to", str(now["to"])))
        elif now["bulk"]:
            query.append(("bulk", "1"))
        return ROUTE + (f"?{urlencode(query)}" if query else "")

    def closed(self) -> str:
        """This view with no panel open and nothing waiting."""
        return self.href(charge=None, step="", to=None, bulk=False)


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
        charge=_whole(params.get("charge")), step=step if step in STEPS else "", to=_whole(params.get("to")),
        bulk=params.get("bulk") == "1",
    )


# --- What a person may do to a charge ------------------------------------------------------


def may_move(scope: Scope, charge: cl.ChargeItem) -> bool:
    """The treasurer: any charge. A VP: only one nobody has confirmed (unlinked, suggested or guessed)."""
    return scope.is_treasurer or (scope.can_act and charge.state != cl.CONFIRMED)


def may_confirm(scope: Scope, charge: cl.ChargeItem) -> bool:
    return (scope.can_act and charge.tier in cl.UNCONFIRMED_TIERS
            and (not scope.scoped or (charge.committee_id is not None and charge.committee_id in scope.lines)))


def link_choices(book: Book, charge: cl.ChargeItem) -> list[int]:
    """Events within a month of the charge that this person may book it to, closest first."""
    days = pd.to_datetime(book.events["event_date"], errors="coerce").dt.date
    near = book.events[(days >= charge.day - timedelta(days=30)) & (days <= charge.day + timedelta(days=30))]
    found = [int(e) for e in near["event_id"] if book.money_ok(int(e)) and int(e) != charge.event_id]
    return sorted(found, key=lambda e: (abs((book.event_day(e) - charge.day).days), e))


def alternatives(book: Book, charge: cl.ChargeItem) -> list[tuple[int, float]]:
    """Up to two other events nearby, best first, never a pair that was disputed, only ones this person may book to."""
    if not book.scope.can_act or not may_move(book.scope, charge):
        return []
    allowed = {int(e) for e in book.events["event_id"] if book.money_ok(int(e))}
    return cl.runner_ups(book.money, charge.id, book.events, book.committees, exclude_event=charge.event_id,
                         rejected=book.rejections, allowed_event_ids=allowed)


def targets(book: Book, full: cl.ViewModel, charge: cl.ChargeItem) -> set[int]:
    """
    Every event the page offers for this charge: the cards it can be dropped on
    (the month's events), the panel's list (within a month of the charge), the
    "other events nearby", and the suggested event itself.
    """
    if not may_move(book.scope, charge):
        return set()
    offered = set(link_choices(book, charge)) | {event for event, _ in alternatives(book, charge)}
    offered |= {event_id for event_id in full.events if event_id != charge.event_id}
    if charge.state == cl.SUGGESTED and charge.event_id is not None:
        offered.add(charge.event_id)
    return {event_id for event_id in offered if book.money_ok(event_id)}


# --- The page ------------------------------------------------------------------------------


def _committees(book: Book) -> list[int]:
    lines = pd.to_numeric(book.money["budget_category"], errors="coerce").dropna()
    present = {categories.current_committee_id(line) for line in lines} - {None}
    return sorted(present, key=lambda c: categories.committee_name(c))


def _charge(charge: cl.ChargeItem, event: cl.EventItem | None, asked: Asked, *, scope: Scope, note: str | None) -> dict:
    return {
        "id": charge.id, "label": charge.label, "amount": _money(charge.amount), "day": _dow(charge.day),
        "category": charge.category, "state": charge.state, "tier": charge.tier, "word": words.state_text(charge),
        "event": charge.event_id if charge.event_id is not None and charge.state != cl.UNLINKED else None,
        "committee": charge.color_key, "selected": charge.id == asked.charge, "weak": charge.tier == cl.T_WEAK,
        "draggable": scope.can_act and may_move(scope, charge), "confirmable": may_confirm(scope, charge),
        "note": note, "tip": words.tooltip(charge), "aria": words.aria_label(charge, event),
        "href": asked.href(charge=charge.id, step="", to=None, bulk=False),
    }


def _event(event: cl.EventItem, book: Book, asked: Asked, picking: cl.ChargeItem | None) -> dict:
    facts = [_dow(event.day)] + ([f"{event.attendance} came"] if event.attendance is not None else [])
    label = f"{event.title}, {_dow(event.day)}, {event.committee or 'no committee'}."
    if event.money_visible:
        label += (f" {_money(event.confirmed_total or 0, False)} confirmed, {_money(event.inferred_total or 0, False)} "
                  f"not yet confirmed, {cl.plural(event.confirmed_count + event.inferred_count, 'charge')}.")
    else:
        label += " Money hidden."
    droppable = book.scope.can_act and book.money_ok(event.id)
    # With a charge open that may be moved, a card picks that event for it; otherwise it leads to the calendar.
    pick = picking is not None and droppable and event.id != picking.event_id
    return {
        "id": event.id, "title": event.title, "facts": " · ".join(facts), "committee": event.committee or "No committee",
        "color": event.color_key, "money_visible": event.money_visible,
        "confirmed": _money(event.confirmed_total, False) if event.confirmed_total else "",
        "inferred": _money(event.inferred_total, False) if event.inferred_total else "",
        "owner": event.committee or "its committee", "droppable": droppable,
        "tip": event.title + (" · " + event.location if event.location else ""), "aria": label,
        "href": asked.href(to=event.id, step="") if pick else book.calendar_href(event.id),
        "picks": pick,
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
    full = cl.build(book.money, book.events, book.links, start, end, committees=book.committees, scope_ids=scope_ids,
                    money_ids=scope.my_ids, rejections=book.rejections)
    model = cl.filtered(full, SHOWS[asked.show][1])
    month_word = calendar.month_name[month[1]]

    done = cl.progress(full)
    reviewable = done["need_you"] + done["unlinked"]
    picture = cl.money_picture(full)
    total = sum(amount for amount, _ in picture.values()) or 1.0
    parts = [("confirmed", "Confirmed"), ("unconfirmed", "Not yet confirmed"), ("suggestion", "Suggestions"), ("none", "Not on an event")]
    strip = {
        "parts": [{"key": key, "name": name, "amount": _money(picture[key][0], False), "count": cl.plural(picture[key][1], "charge"),
                   "width": f"{picture[key][0] / total * 100:.2f}", "drawn": picture[key][0] > 0} for key, name in parts],
        "says": f"{month_word} charges by status: " + "; ".join(
            f"{name} {_money(picture[key][0], False)}, {cl.plural(picture[key][1], 'charge')}" for key, name in parts),
    }
    tiers = {tier: sum(1 for c in full.charges.values() if c.tier == tier) for tier in cl.TIERS}

    table = None
    if not scope.scoped and committee is None and full.charges:
        table = [{
            "name": row["name"], "confirmed": row["confirmed"], "unconfirmed": row["unconfirmed"], "review": row["review"],
            "oldest": "" if row["oldest"] is None else cl.plural(row["oldest"], "day"),
            "href": asked.href(committee=row["id"], charge=None, bulk=False) if row["id"] in present else "",
        } for row in cl.committee_table(full, book.today)]

    notes = {c.id: f"Not this event: {book.event_title(c.rejected_event_id)} — sent to the treasurer "
                   f"{cl.age_text(c.rejected_at, book.today) or 'already'}"
             for c in model.charges.values() if c.rejected_event_id is not None}
    open_charge = full.charges.get(asked.charge) if asked.charge is not None else None
    picking = open_charge if open_charge is not None and scope.can_act and may_move(scope, open_charge) else None

    def drawn(charge_id: int) -> dict:
        charge = model.charges[charge_id]
        return _charge(charge, model.events.get(charge.event_id), asked, scope=scope, note=notes.get(charge_id))

    cards = {event_id: _event(event, book, asked, picking) for event_id, event in model.events.items()}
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

    bulk = None
    if scope.can_act:
        ids = cl.bulk_ids(model, scope.my_ids)
        weak = cl.weak_ids(model, scope.my_ids)
        summary = cl.bulk_summary(model, ids)
        noun = "strong & probable match" + ("" if len(ids) == 1 else "es")
        bulk = {
            "ids": ids,
            "label": (f"Confirm {len(ids)} {noun} · ${summary['total']:,.0f} · {scope_label} · {month_word}"
                      if ids else "No strong or probable matches to confirm"),
            "asking": asked.bulk and bool(ids), "href": asked.href(bulk=True, charge=None) + "#bulk",
            "question": (
                f"Confirm {len(ids)} links worth ${summary['total']:,.0f} in {month_word}? By status: "
                + ", ".join(f"{n} {name} (${amount:,.0f})" for name, (n, amount) in summary["by_tier"].items())
                + ". By committee: "
                + ", ".join(f"{name} {n} (${amount:,.0f})" for name, (n, amount) in summary["by_committee"].items()) + ". "
                + (f"Weak guesses ({len(weak)}) are left for you to check one by one. " if weak else "")
                + "A confirmed link counts as what the event cost, so only do this once you've looked."),
        }

    return {
        "state": "map", "asked": asked, "full": full, "model": model, "month_word": month_word, "scope_label": scope_label,
        "months": [{"value": f"{y}-{m:02d}", "name": f"{calendar.month_name[m]} {y}", "on": (y, m) == month} for y, m in months],
        "earlier": asked.href(month=months[at - 1], charge=None, bulk=False) if at > 0 else "",
        "later": asked.href(month=months[at + 1], charge=None, bulk=False) if at < len(months) - 1 else "",
        "committees": [{"id": c, "name": categories.committee_name(c)} for c in present], "committee": committee,
        "shows": [{"key": key, "label": label, "on": key == asked.show, "href": asked.href(show=key, charge=None, bulk=False)}
                  for key, (label, _) in SHOWS.items()],
        "confirmed": done["confirmed"], "total": cl.plural(done["total"], "charge"), "reviewable": reviewable,
        "strip": strip if full.charges else None,
        "tiers": " · ".join(f"{cl.TIER_WORDS[t]} {tiers[t]}" for t in cl.TIERS if tiers[t]),
        "table": table, "weeks": weeks, "groups": groups, "loose": loose, "bulk": bulk,
        "nothing": not full.charges and not full.events,
        "legend": [{"tier": tier, "text": f"{cl.TIER_GLYPHS[tier]} {cl.TIER_WORDS[tier]}"} for tier in cl.TIERS],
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


def panel(book: Book, seen: dict, asked: Asked) -> dict:
    """The open charge: why it was matched, what has happened to it, and what this person may do about it."""
    scope, full = book.scope, seen["full"]
    charge = full.charges.get(asked.charge)
    if charge is None:
        return {"missing": True, "title": "Charge"}
    event = full.events.get(charge.event_id) if charge.event_id is not None else None
    score = charge.match_score
    facts = [_dow(charge.day), charge.category]
    if event is not None:
        facts.append(f"{'on' if charge.state != cl.SUGGESTED else 'may belong to'} {event.title} ({_dow(event.day)})")
    committee = categories.committee_name(charge.committee_id) if charge.committee_id is not None else None
    linked = charge.state in (cl.INFERRED, cl.CONFIRMED)
    out = {
        "missing": False, "id": charge.id, "label": charge.label, "title": f"{charge.label} · {_money(charge.amount)}",
        "state": words.state_text(charge),
        "score": f"match score {score:.2f}" if score is not None and charge.tier != cl.T_CONFIRMED else "",
        "facts": " · ".join(facts), "details": charge.details or "(no bank text)", "history": _history(charge.id),
        "rejected": (f"{book.event_title(charge.rejected_event_id)}", cl.age_text(charge.rejected_at, book.today) or "already")
        if charge.rejected_event_id is not None else None,
        "why": cl.plain_why(charge.reason, event.title if event else None, committee=None if scope.scoped else committee,
                            likely=charge.likely) if charge.reason else "",
        "event_name": book.event_name(charge.event_id) if charge.event_id is not None else "",
        "event_title": book.event_title(charge.event_id), "can_act": scope.can_act, "step": "",
        "confirm": False, "accept": None, "dispute": False, "unlink": False, "others": [], "move": None, "locked": False,
    }
    if asked.step == "dispute" and scope.scoped and scope.can_act and linked:
        return out | {"step": "dispute"}
    if asked.step == "unlink" and scope.is_treasurer and linked:
        return out | {"step": "unlink"}
    if not scope.can_act:
        return out
    out["confirm"] = may_confirm(scope, charge)
    if charge.state == cl.SUGGESTED and event is not None and book.money_ok(event.id):
        out["accept"] = event.id
    out["dispute"] = linked and scope.scoped
    out["unlink"] = linked and scope.is_treasurer
    out["others"] = [{"id": event_id, "name": book.event_name(event_id), "score": f"match score {score_:.2f}"}
                     for event_id, score_ in alternatives(book, charge)]
    if may_move(scope, charge):
        choices = link_choices(book, charge)
        out["move"] = {
            "label": "Link to event" if charge.state in (cl.UNLINKED, cl.SUGGESTED) else "Move to another event",
            "choices": [{"id": event_id, "name": book.event_name(event_id)} for event_id in choices],
            "picked": asked.to if asked.to in choices else None,
            "placeholder": "Events within a month of this charge" + (" (your committee's)" if scope.scoped else ""),
        }
    else:
        out["locked"] = scope.scoped
    return out
