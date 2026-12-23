"""
The Transactions page's data.

The money logic (folding retired lines,
semesters, readable merchant names, event matching) is the app's own Python,
imported unchanged from `ais_fmd`. Only the screens are new.

Read-only so far: nothing here calls a write method. And it refuses to start
against anything but the sample data or the FMD Staging copy, so a stray live key
can never reach it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from functools import lru_cache

import pandas as pd

import boot  # noqa: F401  (import path, web/.env, the Streamlit stand-in)

from ais_fmd import settings  # noqa: E402
from ais_fmd.config.categories import COMMITTEES, PURPOSES, committee_label, current_committee_id  # noqa: E402
from ais_fmd.data.backend import get_backend  # noqa: E402
from ais_fmd.data.fold import fold_transactions  # noqa: E402
from ais_fmd.domain import events as events_domain  # noqa: E402
from ais_fmd.domain.details import tidy  # noqa: E402
from ais_fmd.domain.terms import attach_semester, ordered_semesters  # noqa: E402
from ais_fmd.ui import txn_display as show  # noqa: E402


def _guard() -> str:
    """Which data this is. Refuses the live database outright."""
    if settings.is_sandbox():
        return "sample"
    url = settings.supabase_url()
    if settings.LIVE_SUPABASE_REF in url or settings.STAGING_SUPABASE_REF not in url:
        raise SystemExit(
            "The new site only reads sample data or FMD Staging until cutover. "
            "SUPABASE_URL must be the staging project's URL."
        )
    return "staging"


SOURCE = _guard()


@lru_cache(maxsize=1)
def backend():
    """
    The database, opened on first use rather than at import.

    Sample mode writes a SQLite file, which a read-only host cannot do. There the
    request is refused before it gets here (identity.current), so importing this
    module must not touch the disk.
    """
    found = get_backend()
    if SOURCE == "sample" and found.fetch_transactions().empty:
        from ais_fmd.data.seed import seed

        seed(found)
    return found


def reseed() -> dict:
    """Sample mode only: wipe and regenerate the local SQLite file."""
    if SOURCE != "sample":
        raise RuntimeError("Only the sample data can be reseeded.")
    from ais_fmd.data.seed import seed

    summary = seed(backend())
    forget()
    return summary


def forget() -> None:
    """
    Drop everything read from the database, so the next page reads it again: this
    module's snapshot and the shared loaders' cache (Home and Dues read through those).
    """
    global _cache
    _cache = None
    from ais_fmd.data import repositories as repo

    repo.invalidate()


COMMITTEE_NAMES = {c.id: c.name for c in COMMITTEES}


@dataclass
class Snapshot:
    transactions: pd.DataFrame
    semesters: list[str]
    events: pd.DataFrame
    links: pd.DataFrame
    committees: pd.DataFrame
    loaded: float


_cache: Snapshot | None = None


def snapshot(max_age: float = 120) -> Snapshot:
    """Everything the page reads, cached for two minutes like the app's own cache."""
    global _cache
    if _cache is None or time.time() - _cache.loaded > max_age:
        db = backend()
        terms = db.fetch_terms()
        tagged = attach_semester(fold_transactions(db.fetch_transactions()), terms)
        _cache = Snapshot(
            transactions=tagged,
            semesters=ordered_semesters(terms),
            events=db.fetch_events(),
            links=db.fetch_event_links(),
            committees=db.fetch_committees(),
            loaded=time.time(),
        )
    return _cache


STATUSES = ("all", "needs", "done")
KINDS = ("all", "in", "out")
SORTS = ("date", "amount", "details", "committee", "purpose")
NEWEST_FIRST = "-date"


def _ordered(view: pd.DataFrame, sort: str) -> pd.DataFrame:
    """
    The matching rows in the order asked for. Newest first is the page's own order,
    made with the same call as the Streamlit page so the two list ties alike. Any
    other order is laid over that one, so equal rows stay newest first, and a blank
    goes last whichever way.
    """
    view = view.sort_values("transaction_date", ascending=False)
    key, descending = sort.removeprefix("-"), sort.startswith("-")
    if key not in SORTS or sort == NEWEST_FIRST:
        return view
    if key == "date":
        values = pd.to_datetime(view["transaction_date"], errors="coerce")
    elif key == "amount":
        values = view["amount"]
    elif key == "committee":
        values = view["budget_category"]
    elif key == "details":
        values = view["details"].map(tidy).str.casefold()
    else:
        text = view["purpose"].astype("string").str.strip()
        values = text.where(text.str.len() > 0).str.casefold()
    order = values.reset_index(drop=True).sort_values(ascending=not descending, na_position="last", kind="stable").index
    return view.iloc[order]


def usual_semester(snap: Snapshot) -> str:
    """
    The semester the list opens on: the latest one with transactions in it, which is
    `terms.default_semester`'s rule. Streamlit's Transactions page opens on the last
    term defined instead, so it opens empty whenever next term has been set up ahead.
    """
    if not snap.semesters:
        return "All"
    held = set(snap.transactions["Semester"].dropna().unique()) if "Semester" in snap.transactions.columns else set()
    return next((s for s in reversed(snap.semesters) if s in held), snap.semesters[-1])


def query(
    semester: str | None = None,
    status: str = "all",
    kind: str = "all",
    q: str = "",
    page: int = 1,
    size: int = 200,
    sort: str = NEWEST_FIRST,
) -> dict:
    """One filtered, paginated page of transactions, ready for any front end."""
    snap = snapshot()
    view = snap.transactions
    semester = semester if semester is not None else usual_semester(snap)
    if semester != "All":
        view = view[view["Semester"] == semester]

    needs = view["budget_category"].isna() | view["purpose"].isna()
    counts = {"all": len(view), "needs": int(needs.sum()), "done": int((~needs).sum())}
    if status == "needs":
        view = view[needs]
    elif status == "done":
        view = view[~needs]

    if kind == "in":
        view = view[view["amount"] > 0]
    elif kind == "out":
        view = view[view["amount"] < 0]

    if q.strip():
        wanted = q.strip()
        view = view[
            view["details"].str.contains(wanted, case=False, na=False, regex=False)
            | view["details"].map(tidy).str.contains(wanted, case=False, na=False, regex=False)
        ]

    sort = sort if sort.removeprefix("-") in SORTS else NEWEST_FIRST
    view = _ordered(view, sort)
    money_in = float(view.loc[view["amount"] > 0, "amount"].sum())
    money_out = float(view.loc[view["amount"] < 0, "amount"].sum())
    total = len(view)
    pages = max(1, (total - 1) // size + 1)
    page = min(max(1, page), pages)
    shown = view.iloc[(page - 1) * size : page * size]

    return {
        "source": SOURCE,
        "semester": semester,
        "semesters": ["All"] + snap.semesters,
        "status": status,
        "kind": kind,
        "q": q,
        "sort": sort,
        "counts": counts,
        "all_total": len(snap.transactions),
        "total": total,
        "page": page,
        "pages": pages,
        "size": size,
        "money_in": round(money_in, 2),
        "money_out": round(money_out, 2),
        "net": round(money_in + money_out, 2),
        "rows": _rows(shown, snap),
        "committees": [{"id": c.id, "label": committee_label(c.id), "name": c.name} for c in COMMITTEES if current_committee_id(c.id) == c.id],
        "purposes": list(PURPOSES),
        "committee_ids": {c.id for c in COMMITTEES if current_committee_id(c.id) == c.id},
    }


def shown_bookings(ids: set[int]) -> dict[int, tuple[int | None, str | None]]:
    """
    (committee, purpose) of each of these transactions as the list shows it. An
    edit is compared with this, not with the stored row: a retired budget line is
    shown as the committee it folded into, and saving a page must not rewrite such
    a row merely because it was on screen.
    """
    frame = snapshot().transactions
    frame = frame[frame["transactionid"].astype(int).isin(ids)]
    out = {}
    for r in frame.itertuples():
        committee = None if pd.isna(r.budget_category) else int(r.budget_category)
        purpose = None if pd.isna(r.purpose) or not str(r.purpose).strip() else str(r.purpose).strip()
        out[int(r.transactionid)] = (committee, purpose)
    return out


def _still_open(suggestions: list) -> list:
    """Minus the matches somebody turned down on Events > Charges, and charges filed there as needing no event."""
    from ais_fmd.data import repositories as repo

    return repo.open_suggestions(suggestions)


def suggested_events(ids: set[int]) -> dict[int, int]:
    """
    The event the matcher suggests for each of these transactions, where it has one
    and nothing is confirmed yet. Worked out here from the data, never taken from
    the page, so a tick can only confirm what the matcher itself proposed.
    """
    snap = snapshot()
    frame = snap.transactions[snap.transactions["transactionid"].astype(int).isin(ids)]
    return {
        int(s.transaction_id): int(s.event_id)
        for s in _still_open(events_domain.suggest_links(frame, snap.events, snap.links, snap.committees))
    }


def _rows(frame: pd.DataFrame, snap: Snapshot) -> list[dict]:
    if frame.empty:
        return []
    titles = {}
    if not snap.events.empty:
        for event in snap.events.itertuples():
            titles[int(event.event_id)] = show.display_title(event.title)
    confirmed = (
        dict(zip(snap.links["transaction_id"].astype(int), snap.links["event_id"].astype(int)))
        if not snap.links.empty
        else {}
    )
    suggested = {
        s.transaction_id: s
        for s in _still_open(events_domain.suggest_links(frame, snap.events, snap.links, snap.committees))
    }

    rows = []
    for r in frame.itertuples():
        tid = int(r.transactionid)
        committee = None if pd.isna(r.budget_category) else int(r.budget_category)
        if tid in confirmed:
            event, match = titles.get(confirmed[tid], ""), "Confirmed"
        elif tid in suggested:
            event, match = titles.get(suggested[tid].event_id, ""), suggested[tid].confidence
        else:
            event, match = "", ""
        when = pd.to_datetime(r.transaction_date)
        rows.append(
            {
                "id": tid,
                "date": when.strftime("%Y-%m-%d"),
                "month": when.strftime("%B %Y"),
                "merchant": show.merchant(r.details),
                "card": show.card_line(r.details, r.transaction_date, r.amount),
                "details": tidy(r.details),
                "raw": str(r.details or ""),
                "amount": float(r.amount),
                "committee_id": committee,
                "committee": COMMITTEE_NAMES.get(committee, "") if committee else "",
                "committee_label": committee_label(committee) if committee else "",
                "purpose": None if pd.isna(r.purpose) or not str(r.purpose).strip() else str(r.purpose),
                "event": event,
                "match": match,
            }
        )
    return rows
