"""
How far the treasurer's statement uploads reach, for deciding when a planned event stops being an estimate.

Mason, 2026-12-23: a past event stays planned money until the statements holding its charges are uploaded, which
he does at the start of every week. Going by the date alone, an event's estimate left "Planned" the morning after
while its real cost was not in "Spent" yet, so for up to a week a committee looked richer than it was.
"""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

import pandas as pd

from ais_fmd.data import repositories as repo

CAMPUS = ZoneInfo("America/New_York")
WAITING = "Waiting for transaction log"
WAITING_LONG = "Waiting for the treasurer's transaction log. Its estimate counts as planned until then."


def open_from(today: date) -> date:
    """
    The first day the uploads have not caught up with: a planned event on or after it still counts as planned.

    An event is caught up with once a statement has been uploaded on a later day than the event's own. An upload
    on the day itself does not count, since that evening's charges cannot be in it. With no upload on record
    nothing is caught up with. Never later than today, so an event still to come is always planned.
    """
    files = repo.load_uploaded_files()
    if files is None or files.empty or "uploaded_at" not in files.columns:
        return date.min
    latest = pd.to_datetime(files["uploaded_at"], errors="coerce", utc=True, format="ISO8601").max()       # stored in UTC
    return date.min if pd.isna(latest) else min(latest.tz_convert(CAMPUS).date(), today)


def waiting(day: date | None, today: date, opens: date) -> bool:
    """The event's day has passed and its charges are not in the books yet. `opens` is `open_from(today)`."""
    return day is not None and opens <= day < today
