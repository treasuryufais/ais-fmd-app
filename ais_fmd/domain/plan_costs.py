"""
What a planned event costs, as a list of things to buy.

A VP either itemizes ("Pizza, 10 at $15") or types one rough figure. The items
win when there are any; otherwise the rough figure is the estimate.

Where the list lives: `planned_events` has no column for it, and adding one
means a live database migration. Until then it rides in `suggestion_key`, which
is free text, after a marker the key itself never contains. `pack` / `unpack`
are called in one place (data/repositories.py), so everything else sees a clean
`suggestion_key` and a `cost_items` list, and moving it to a real column later
changes only that file.
"""

from __future__ import annotations

import json

import pandas as pd

MARK = "\n#costs="
MAX_ITEMS = 40
MAX_NAME = 60
MAX_EACH = 50_000.0
MAX_COUNT = 5000

CLUB_PREFIX = "club:"   # suggestion_key of a plan row made from an event already on the club calendar


def clean_items(items: object) -> list[dict]:
    """[{name, each, count}], typed and bounded. Lines with neither a name nor a price are dropped."""
    out = []
    for item in items if isinstance(items, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or "").split())[:MAX_NAME]
        each = pd.to_numeric(item.get("each"), errors="coerce")
        count = pd.to_numeric(item.get("count"), errors="coerce")
        each = 0.0 if pd.isna(each) else min(max(round(float(each), 2), 0.0), MAX_EACH)
        count = 1 if pd.isna(count) else int(min(max(count, 0), MAX_COUNT))
        if name or each > 0:
            out.append({"name": name or "Item", "each": each, "count": count})
    return out[:MAX_ITEMS]


def total(items: object) -> float:
    return round(sum(i["each"] * i["count"] for i in clean_items(items)), 2)


def estimate(items: object, rough: float | None) -> float:
    """The event's cost: the items added up when there are any, else the rough figure."""
    cleaned = clean_items(items)
    return total(cleaned) if cleaned else round(float(rough or 0.0), 2)


def pack(suggestion_key: object, items: object) -> str | None:
    key = "" if suggestion_key is None or (isinstance(suggestion_key, float) and pd.isna(suggestion_key)) \
        else str(suggestion_key).split(MARK)[0]
    cleaned = clean_items(items)
    if cleaned:
        return key + MARK + json.dumps(cleaned, separators=(",", ":"))
    return key or None


def unpack(stored: object, cost: object = None) -> tuple[str | None, list[dict]]:
    """
    (key, items). `cost` is the event's stored estimate, when the caller has it.

    Until 2027-01-01 the live backend trimmed the text, and an event with items and no key lost the line break its
    list starts with. That list is read all the same, unless the estimate was typed over since and no longer matches.
    """
    if stored is None or (isinstance(stored, float) and pd.isna(stored)):
        return None, []
    text = str(stored)
    trimmed = text.startswith(MARK.strip())
    key, _, raw = ("\n" + text if trimmed else text).partition(MARK)
    try:
        items = clean_items(json.loads(raw)) if raw else []
    except ValueError:
        items = []
    if trimmed and items and cost is not None and abs(total(items) - float(pd.to_numeric(cost, errors="coerce") or 0)) >= 0.01:
        items = []
    return key or None, items


def unpack_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or "suggestion_key" not in getattr(frame, "columns", ()):
        return frame
    frame = frame.copy()
    costs = frame["estimated_cost"] if "estimated_cost" in frame.columns else [None] * len(frame)
    pairs = [unpack(v, c) for v, c in zip(frame["suggestion_key"], costs)]
    frame["suggestion_key"] = pd.Series([p[0] for p in pairs], index=frame.index, dtype=object)
    frame["cost_items"] = pd.Series([p[1] for p in pairs], index=frame.index, dtype=object)
    return frame


def club_key(event_id: int) -> str:
    return f"{CLUB_PREFIX}{int(event_id)}"


def club_event_id(suggestion_key: object) -> int | None:
    text = str(suggestion_key or "")
    tail = text[len(CLUB_PREFIX):]
    return int(tail) if text.startswith(CLUB_PREFIX) and tail.isdigit() else None
