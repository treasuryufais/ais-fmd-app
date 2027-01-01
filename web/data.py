"""
The Transactions page's data.

The money logic (folding retired lines,
semesters, readable merchant names, event matching) is the app's own Python,
imported unchanged from `ais_fmd`. Only the screens are new.

It refuses to start against anything but the sample data, the FMD Staging copy, or
(on the host's production deployment only, see `_guard`) the live books, so a stray
live key on a laptop or a preview can never reach them.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache

import pandas as pd

import boot  # noqa: F401  (import path, web/.env, the Streamlit stand-in)

from ais_fmd import settings  # noqa: E402
from ais_fmd.config.categories import COMMITTEES, PURPOSES, committee_label, current_committee_id  # noqa: E402
from ais_fmd.domain import events as events_domain  # noqa: E402
from ais_fmd.domain.details import tidy  # noqa: E402
from ais_fmd.domain.terms import attach_semester, ordered_semesters  # noqa: E402
from ais_fmd.ui import txn_display as show  # noqa: E402


# The word Mason sets, on the host's Production environment only, to say "this one is the real books".
LIVE_SWITCH = "AIS_FMD_DATA"


def _on_production_host() -> bool:
    """
    True only on the host's production deployment that has also been told, in words, to use live.

    Two things must agree, because either alone can be set by mistake:
      - VERCEL_ENV is "production". The host sets it itself; a preview deployment says "preview" and a
        laptop has none, so neither can pass however its other settings read.
      - AIS_FMD_DATA is "live", which is set on the Production environment and nowhere else.
    """
    return (os.environ.get("VERCEL_ENV", "").strip().lower() == "production"
            and os.environ.get(LIVE_SWITCH, "").strip().lower() == "live")


def _guard() -> str:
    """Which data this is: "sample", "staging" or "live". Refuses live anywhere but the production site."""
    if settings.is_sandbox():
        return "sample"
    url = settings.supabase_url()
    names_live, names_staging = settings.LIVE_SUPABASE_REF in url, settings.STAGING_SUPABASE_REF in url
    if names_staging and not names_live:
        return "staging"
    if names_live and not names_staging and _on_production_host():
        return "live"
    raise SystemExit(
        "This site reads sample data or FMD Staging. The live books are read by the production "
        "deployment only (see web/DEPLOY.md). SUPABASE_URL must be the staging project's URL here."
    )


SOURCE = _guard()


@lru_cache(maxsize=1)
def backend():
    """
    The database, opened on first use rather than at import.

    Sample mode writes a SQLite file, which a read-only host cannot do. There the
    request is refused before it gets here (identity.current), so importing this
    module must not touch the disk.
    """
    # The same object the shared loaders read through (`repositories.backend`), so the site keeps one
    # connection open to the database and not two.
    from ais_fmd.data import repositories as repo

    found = repo.backend()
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


# --- A table this database does not have --------------------------------------------------
#
# A feature whose migration has not been run here has no table. The shared loaders raise for
# that and remember nothing, so a page that offers the feature "where it can be stored" asked
# the database on every visit and was told no each time: two refused requests a visit to
# Treasury on FMD Staging, 150 ms of nothing. A table does not appear by itself, so a missing
# one is remembered for five minutes or until the next save. Only that answer is remembered:
# a read that failed for any other reason is asked again at once.

ABSENT_FOR = 300.0
_absent: dict[str, float] = {}      # what was asked for -> when it was found missing


def table_missing(error: BaseException) -> bool:
    """The database said the table is not there (PostgREST, Postgres or SQLite), as against failing to answer."""
    said = str(error).lower()
    return getattr(error, "code", None) in ("PGRST205", "42P01") or "no such table" in said or "could not find the table" in said


def unless_absent(name: str, load):
    """`load()`, or None when it fails. A table found missing is not asked for again for ABSENT_FOR seconds."""
    found = _absent.get(name)
    if found is not None and time.monotonic() - found < ABSENT_FOR:
        return None
    try:
        answer = load()
    except Exception as error:  # noqa: BLE001 - the page carries on without the feature either way
        if table_missing(error):
            _absent[name] = time.monotonic()
        return None
    _absent.pop(name, None)
    return answer


def forget() -> None:
    """
    Drop everything read from the database, so the next page reads it again: this
    module's snapshot and the shared loaders' cache (Home and Dues read through those).
    """
    global _cache, _ahead
    _cache = None
    _ahead = None
    _absent.clear()
    from ais_fmd.data import repositories as repo

    repo.invalidate()
    import memo

    memo.forget()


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


def snapshot(max_age: float = 60) -> Snapshot:
    """
    Everything the Transactions pages read.

    Built from the shared loaders, which keep each table for five minutes, so going
    from Home to Transactions does not read the transactions a second time. The
    snapshot itself (the tables with their semesters worked out) is kept for a minute.
    """
    global _cache
    if _cache is None or time.time() - _cache.loaded > max_age:
        from ais_fmd.data import repositories as repo

        backend()                                  # sample mode: seeds the file on first use
        terms = repo.load_terms()
        _cache = Snapshot(
            transactions=attach_semester(repo.load_transactions(), terms),
            semesters=ordered_semesters(terms),
            events=repo.load_events(),
            links=repo.load_event_links(),
            committees=repo.load_committees(),
            loaded=time.time(),
        )
    return _cache


# --- Reading ahead -------------------------------------------------------------------------------
#
# A page asks for its tables one after another. On the hosted database each answer takes about a
# fifth of a second (the transactions nearer one), so a page that needs eight waits two seconds when
# nothing is remembered yet. Asked for together they take as long as the slowest one. So before a
# page is drawn, the tables nearly every page reads are fetched at once into the shared loaders'
# memory, and the page then finds them there.

READ_AHEAD_EVERY = 301.0      # just past the five minutes the shared loaders keep a table
_ahead: tuple[int, float] | None = None      # (the data version read ahead for, when it finished)
_ahead_lock = threading.Lock()


def _ahead_reads() -> list:
    from ais_fmd.data import repositories as repo

    # What Home, Events, Charges, Treasury, Alerts and the Transactions pages open with. A roster or a
    # committee's flags depend on which term or committee is asked for, so those stay with their page.
    return [repo.load_transactions, repo.load_terms, repo.load_committees, repo.load_budgets, repo.load_events,
            repo.load_event_links, repo.load_statement_balances, repo.load_link_rejections, repo.load_uploaded_files,
            repo.load_budget_buffers]


def _quietly(read) -> None:
    try:
        read()
    except Exception:  # noqa: BLE001 - a table that is not there yet is the page's to report, not this one's
        pass


def read_ahead() -> bool:
    """
    Fetch the common tables together if they are not remembered. True when it read.

    Only for the hosted database: the sample file answers in microseconds, and its
    connection belongs to one thread. Runs again after a save (the loaders forget
    everything then) and once the loaders' five minutes are up.
    """
    global _ahead
    if SOURCE == "sample":
        return False
    from ais_fmd.data import repositories as repo

    def fresh() -> bool:
        return _ahead is not None and _ahead[0] == repo.data_version() and time.monotonic() - _ahead[1] < READ_AHEAD_EVERY

    if fresh():
        return False
    with _ahead_lock:
        if fresh():               # someone else read ahead while this request waited
            return False
        version = repo.data_version()
        reads = _ahead_reads()
        if reads:
            with ThreadPoolExecutor(max_workers=len(reads)) as pool:
                list(pool.map(_quietly, reads))
        _ahead = (version, time.monotonic())
    return True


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
    return {int(s.transaction_id): int(s.event_id) for s in _still_open(_suggested(frame, snap))}


def _suggested(frame: pd.DataFrame, snap: Snapshot) -> list:
    """
    The calendar's guesses for these charges. Scoring every charge against every event is most of
    what a page of transactions costs, and the answer is the same until the data changes, so it is
    kept by which charges were asked about (`memo`). Not to be changed by whoever asks.
    """
    import memo
    import timing

    asked = tuple(frame["transactionid"].astype(int))
    return memo.kept(("transactions.suggestions", hash(asked), len(asked)),
                     lambda: timing.sensible(events_domain.suggest_links(frame, snap.events, snap.links, snap.committees), frame, snap.events))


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
    suggested = {s.transaction_id: s for s in _still_open(_suggested(frame, snap))}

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
