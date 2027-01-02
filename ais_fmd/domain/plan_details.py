"""
Who runs a planned event, how far along it is, and what has been asked for.

  owner                 the person responsible, as typed
  stage                 "idea", "calendar" (the other VPs can see it) or "final"
  room_requested        ticked on their own, so both can be true at any stage
  marketing_requested

Where they live: `planned_events` has no columns for them, so they ride in `suggestion_key` beside the cost items,
as `plan_costs` explains. The stored text is the key, then `#plan=`, then `#costs=`. `pack` / `unpack` are called in
one place (data/repositories.py); everything else sees plain columns, and moving them to real ones changes only that.

An event at "calendar" or "final" is on the Events calendar for every VP. `shared` is what they are given: its name,
committee, date, time and place. Its cost, note, owner and head count stay with its own committee and the treasurer.
"""

from __future__ import annotations

import json

import pandas as pd

from . import plan_costs

MARK = "\n#plan="
IDEA, CALENDAR, FINAL = "idea", "calendar", "final"
STAGES = {IDEA: "Idea", CALENDAR: "On calendar", FINAL: "Finalized"}
SENT = (CALENDAR, FINAL)
MAX_OWNER = 60
FIELDS = ("owner", "stage", "room_requested", "marketing_requested")
SHARED = ("planned_event_id", "committee_id", "semester", "event_date", "title", "start_time", "end_time", "location",
          "stage", "club_event_id")


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, float) and pd.isna(value))


def clean(details: object) -> dict:
    """The four fields, typed and bounded, from a row or a dict that may be missing any of them."""
    get = details.get if hasattr(details, "get") else (lambda _name: None)
    owner, stage = get("owner"), get("stage")
    return {
        "owner": "" if _blank(owner) else " ".join(str(owner).split())[:MAX_OWNER],
        "stage": stage if isinstance(stage, str) and stage in STAGES else IDEA,
        **{k: not _blank(get(k)) and bool(get(k)) for k in ("room_requested", "marketing_requested")},
    }


def pack(key: object, items: object, details: object) -> str | None:
    """The one text an event's key, cost items and details are stored as."""
    now = clean(details)
    kept = {k: v for k, v in now.items() if v and v != IDEA}
    text = ("" if _blank(key) else str(key)) + (MARK + json.dumps(kept, separators=(",", ":")) if kept else "")
    return plan_costs.pack(text, items)


def _split(stored: object) -> tuple[str | None, str]:
    """(the stored text without the details, the details as written)."""
    if _blank(stored):
        return None, ""
    head, mark, rest = str(stored).partition(MARK)
    if not mark:
        return head, ""
    raw, costs, items = rest.partition(plan_costs.MARK)
    return head + costs + items, raw


def unpack(stored: object) -> tuple[str | None, dict]:
    """(the key with its cost items still in it, the details)."""
    rest, raw = _split(stored)
    try:
        found = json.loads(raw) if raw else {}
    except ValueError:
        found = {}
    return rest or None, clean(found if isinstance(found, dict) else {})


def without_owner(stored: object) -> str | None:
    """The stored text with nobody's name in it: a practice copy of the data has no use for who ran what."""
    rest, details = unpack(stored)
    key, items = plan_costs.unpack(rest)
    return pack(key, items, details | {"owner": ""}) if stored else None


def unpack_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Planned events as stored, with the details and the cost items as columns of their own."""
    if frame is None or "suggestion_key" not in getattr(frame, "columns", ()):
        return frame
    frame = frame.copy()
    pairs = [unpack(v) for v in frame["suggestion_key"]]
    frame["suggestion_key"] = pd.Series([p[0] for p in pairs], index=frame.index, dtype=object)
    for name in FIELDS:
        frame[name] = pd.Series([p[1][name] for p in pairs], index=frame.index, dtype=object)
    return plan_costs.unpack_frame(frame)


def stage_of(row: object) -> str:
    """An event made from one already on the club calendar is on the calendar, whatever its plan says."""
    stage = clean(row)["stage"]
    return CALENDAR if stage == IDEA and plan_costs.club_event_id(row.get("suggestion_key")) is not None else stage


def shared(planned: pd.DataFrame | None) -> pd.DataFrame:
    """The dated events that were sent to the calendar, with only what every VP may see of them."""
    if planned is None or planned.empty:
        return pd.DataFrame(columns=list(SHARED))
    rows = []
    for row in planned.to_dict("records"):
        stage = clean(row)["stage"]
        if stage in SENT and pd.notna(pd.to_datetime(row.get("event_date"), errors="coerce")):
            rows.append({k: row.get(k) for k in SHARED} | {"stage": stage, "club_event_id": plan_costs.club_event_id(row.get("suggestion_key"))})
    return pd.DataFrame(rows, columns=list(SHARED)).astype({"club_event_id": object})
