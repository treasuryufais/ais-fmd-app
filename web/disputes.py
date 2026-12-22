"""
What "Needs attention > Disputed by VPs" reads: the open "This isn't ours" flags,
each beside the charge it is about, and the last few that were closed.

Two kinds of flag arrive here. A VP says a charge belongs to another committee
(the treasurer keeps it, moves it, or closes the flag), or a VP says a charge is
not for the event it was linked to (the treasurer restores the link, links it to
another event, or leaves it unlinked). A flag by itself changes nothing: only the
treasurer's verdict does, through the shared write paths, so closed terms and the
audit trail still apply.

The wording and the small rules here (which events are offered, how old a flag is,
the VP's own words) follow `ais_fmd/ui/flags.py`, which cannot be imported outside
Streamlit. Nothing here writes.
"""

from __future__ import annotations

import pandas as pd

import boot  # noqa: F401
from ais_fmd.config.categories import COMMITTEES, committee_label, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import flags as flags_domain
from ais_fmd.domain.money import format_currency
from ais_fmd.ui import txn_display as show

# The treasurer's verdict on a committee flag, and on a disputed event link.
VERDICTS = {
    "keep": "It's theirs: keep it where it is",
    "move": "It isn't theirs: move it to another committee",
    "fixed": "I already fixed it elsewhere: just close the flag",
}
LINK_VERDICTS = {"restore": "Restore the link", "relink": "Link to another event", "leave": "Leave it unlinked"}
LINK_WINDOW_DAYS = 30
RECENT = 10
MAX_REPLY = flags_domain.MAX_NOTE_LENGTH


def load() -> pd.DataFrame | None:
    """Every flag, or None when this deployment cannot store them yet."""
    try:
        return repo.load_flags(None)
    except Exception:  # noqa: BLE001 - a missing table is a deployment state, not an error
        return None


def _events() -> pd.DataFrame:
    try:
        return repo.load_events()
    except Exception:  # noqa: BLE001 - events not stored on this deployment
        return pd.DataFrame()


def _long_day(value: object) -> str:
    stamp = pd.Timestamp(value)
    return f"{stamp:%a %b} {stamp.day}"


def _age(value: object) -> str:
    try:
        days = (pd.Timestamp.today().normalize() - pd.Timestamp(value).normalize()).days
    except (TypeError, ValueError):
        return ""
    if pd.isna(days):
        return ""
    if days <= 0:
        return "today"
    return "1 day ago" if days == 1 else f"{days} days ago"


def _vp_reason(note: object) -> str:
    """The VP's own words: the note minus the 'Disputed link to X (date): ' lead-in."""
    text = str(note or "")
    if text.startswith("Disputed link to ") and "): " in text:
        return text.split("): ", 1)[1]
    return text


def _number(value: object) -> int | None:
    return None if value is None or pd.isna(value) else int(value)


def other_events(row: dict, events: pd.DataFrame) -> dict[int, str]:
    """The committee's events within 30 days of the charge, other than the disputed one."""
    if events.empty or pd.isna(row.get("transaction_date")):
        return {}
    committee = row.get("booked_to_committee_id")
    day = pd.Timestamp(row["transaction_date"]).normalize()
    dates = pd.to_datetime(events["event_date"], errors="coerce")
    near = events[(dates - day).abs() <= pd.Timedelta(days=LINK_WINDOW_DAYS)]
    if pd.notna(committee):
        near = near[near["committee_id"].eq(committee).fillna(False)]
    disputed = row.get("event_id")
    if pd.notna(disputed):
        near = near[near["event_id"] != disputed]
    near = near.assign(_day=pd.to_datetime(near["event_date"])).sort_values("_day")
    return {int(r["event_id"]): f"{_long_day(r['_day'])} · {r['title']}" for _, r in near.iterrows()}


def _link_card(row: dict, events: pd.DataFrame) -> dict:
    event_id = _number(row.get("event_id"))
    title = None
    if event_id is not None and not events.empty:
        match = events[events["event_id"] == event_id]
        if not match.empty:
            title = f"{match.iloc[0]['title']} ({_long_day(match.iloc[0]['event_date'])})"
    has_charge = pd.notna(row.get("amount"))
    return {
        "id": int(row["flag_id"]),
        "kind": "link",
        "transaction_id": int(row["transaction_id"]),
        "has_charge": bool(has_charge),
        "merchant": show.merchant(row.get("details")) if has_charge else "",
        "amount": format_currency(abs(float(row["amount"]))) if has_charge else "",
        "day": _long_day(row["transaction_date"]) if has_charge else "",
        "month": f"{pd.Timestamp(row['transaction_date']):%Y-%m}" if has_charge else "",
        "pointed": title or "an event",
        "can_restore": event_id is not None,
        "reason": _vp_reason(row.get("note")),
        "flagged_by": str(row.get("flagged_by") or ""),
        "age": _age(row.get("flagged_at")),
        "others": list(other_events(row, events).items()),
    }


def _committee_card(row: dict) -> dict:
    current = _number(row.get("budget_category"))
    flagged = _number(row.get("booked_to_committee_id"))
    current_name = committee_name(current) or "no committee"
    moved = current != flagged
    return {
        "id": int(row["flag_id"]),
        "kind": "committee",
        "transaction_id": int(row["transaction_id"]),
        "amount": show.signed_money(row.get("amount")),
        "money_in": show.is_money_in(row.get("amount")),
        "merchant": show.merchant(row.get("details")),
        "day": show.day(row.get("transaction_date")),
        "card": show.card_line(row.get("details"), row.get("transaction_date"), row.get("amount")),
        "current": current,
        "current_name": current_name,
        "tag": f"Booked to {current_name}",
        "note": str(row.get("note") or ""),
        "flagged_by": str(row.get("flagged_by") or ""),
        # A charge that moved after it was flagged cannot be moved again from here.
        "moved_since": moved,
        "was_in": committee_name(flagged) or "no committee",
        "verdicts": [(key, label) for key, label in VERDICTS.items() if not (moved and key == "move")],
        "destinations": [(c.id, committee_label(c.id)) for c in COMMITTEES if c.id != current],
    }


def view(transactions: pd.DataFrame) -> dict:
    """Everything the Disputed by VPs list shows. `stored` is False where flags cannot be kept."""
    flags = load()
    if flags is None:
        return {"stored": False}
    if flags.empty:
        return {"stored": True, "links": [], "committee": [], "closed": [], "open": 0}

    open_flags = flags[flags["status"] == flags_domain.OPEN]
    is_link = open_flags["kind"].eq("event_link") if "kind" in open_flags.columns else pd.Series(False, index=open_flags.index)
    events = _events()

    links = flags_domain.with_charges(open_flags[is_link], transactions)
    if not links.empty:
        # Oldest first: the one that has waited longest is on top.
        links = links.sort_values("flagged_at", kind="stable")
    committee = flags_domain.with_charges(open_flags[~is_link], transactions)

    closed = flags_domain.with_charges(flags[flags["status"] != flags_domain.OPEN].head(RECENT), transactions)
    recent = [
        {
            "closed": "" if pd.isna(pd.to_datetime(r["resolved_at"], errors="coerce")) else f"{pd.to_datetime(r['resolved_at']):%Y-%m-%d}",
            "charge_date": "" if pd.isna(r["transaction_date"]) else f"{pd.Timestamp(r['transaction_date']):%Y-%m-%d}",
            "amount": None if pd.isna(r["amount"]) else float(r["amount"]),
            "outcome": flags_domain.vp_status_label(r["status"]),
            "note": str(r["note"] or ""),
            "reply": "" if pd.isna(r.get("resolution_note")) else str(r["resolution_note"] or ""),
        }
        for r in closed.to_dict("records")
    ]
    return {
        "stored": True,
        "open": len(open_flags),
        "links": [_link_card(r, events) for r in links.to_dict("records")],
        "committee": [_committee_card(r) for r in committee.to_dict("records")],
        "closed": recent,
    }


def find(cards: dict, flag_id: int) -> dict | None:
    """The open flag with this id among what `view` returned, if it is still open."""
    for card in [*cards.get("links", []), *cards.get("committee", [])]:
        if card["id"] == flag_id:
            return card
    return None
