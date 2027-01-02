"""
What the committees have sent from their plans to the calendar, for every VP to see (Mason, January 2027).

An event is sent once its stage is On calendar or Finalized. Anyone from a VP up is shown its name, committee, day,
time, place and stage: the shared code gives nothing else of it (`plan_details.SHARED`), so a page built on this
cannot show another committee's cost or notes. An event already on the club calendar is left to the club calendar.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

import attendance
from ais_fmd.data import repositories as repo
from ais_fmd.domain import plan_details

NOT_FINAL = "Not final yet"


@dataclass(frozen=True)
class Sent:
    id: int
    semester: str
    day: date
    title: str
    committee_id: int
    start: str
    end: str
    place: str
    final: bool

    @property
    def status(self) -> str:
        return plan_details.STAGES[plan_details.FINAL] if self.final else NOT_FINAL


def _text(value: object) -> str:
    return "" if value is None or pd.isna(value) else str(value).strip()


def load(events: pd.DataFrame, semester: str | None = None) -> list[Sent]:
    """Every sent event not on the club calendar already, by day. The caller has settled who may see them."""
    try:
        shared = repo.load_shared_plans(semester)
    except Exception:  # noqa: BLE001 - a site that can't store plans still has a calendar
        return []
    known = set(events["external_key"].dropna()) if not events.empty and "external_key" in events.columns else set()
    ids = set(events["event_id"].astype(int)) if not events.empty else set()
    out = []
    for row in shared.to_dict("records"):
        made_from = row["club_event_id"]
        if attendance.key_of(row) in known or (pd.notna(made_from) and int(made_from) in ids):
            continue
        out.append(Sent(id=int(row["planned_event_id"]), semester=_text(row["semester"]), day=pd.to_datetime(row["event_date"]).date(),
                        title=_text(row["title"]), committee_id=int(row["committee_id"]), start=_text(row["start_time"]),
                        end=_text(row["end_time"]), place=_text(row["location"]), final=row["stage"] == plan_details.FINAL))
    return sorted(out, key=lambda s: (s.day, s.start or "99", s.title.lower()))


