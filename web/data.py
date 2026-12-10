"""
The Transactions page's data.

The money logic (folding retired lines,
semesters, readable merchant names, event matching) is the app's own Python,
imported unchanged from `ais_fmd`. Only the screens are new.

Read-only by construction: nothing here calls a write method. And it refuses to
start against anything but the sample data or the FMD Staging copy, so a stray
live key can never reach it.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# FMD Staging: the keys come from web/.env (copied from .env.example and
# never committed). Without that file, the site shows the sample data.
_env_file = ROOT / "web" / ".env"
if _env_file.exists():
    for _line in _env_file.read_text().splitlines():
        _name, _sep, _value = _line.partition("=")
        if _sep and _name.strip() and not _name.lstrip().startswith("#") and _value.strip():
            os.environ.setdefault(_name.strip(), _value.strip().strip('"'))

# Sample mode keeps its own SQLite file so the real sandbox database is untouched.
os.environ.setdefault("AIS_FMD_SANDBOX_DB", str(ROOT / "web" / ".sandbox" / "dev.db"))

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


def _backend():
    backend = get_backend()
    if SOURCE == "sample" and backend.fetch_transactions().empty:
        from ais_fmd.data.seed import seed

        seed(backend)
    return backend


BACKEND = _backend()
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
        terms = BACKEND.fetch_terms()
        tagged = attach_semester(fold_transactions(BACKEND.fetch_transactions()), terms)
        _cache = Snapshot(
            transactions=tagged,
            semesters=ordered_semesters(terms),
            events=BACKEND.fetch_events(),
            links=BACKEND.fetch_event_links(),
            committees=BACKEND.fetch_committees(),
            loaded=time.time(),
        )
    return _cache


STATUSES = ("all", "needs", "done")
KINDS = ("all", "in", "out")


def query(
    semester: str | None = None,
    status: str = "all",
    kind: str = "all",
    q: str = "",
    page: int = 1,
    size: int = 200,
) -> dict:
    """One filtered, paginated page of transactions, ready for any front end."""
    snap = snapshot()
    view = snap.transactions
    semester = semester if semester is not None else (snap.semesters[-1] if snap.semesters else "All")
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

    view = view.sort_values(["transaction_date", "transactionid"], ascending=False)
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
        "counts": counts,
        "all_total": len(snap.transactions),
        "total": total,
        "page": page,
        "pages": pages,
        "size": size,
        "money_in": round(money_in, 2),
        "money_out": round(money_out, 2),
        "rows": _rows(shown, snap),
        "committees": [{"id": c.id, "label": committee_label(c.id), "name": c.name} for c in COMMITTEES if current_committee_id(c.id) == c.id],
        "purposes": list(PURPOSES),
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
        for s in events_domain.suggest_links(frame, snap.events, snap.links, snap.committees)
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
