"""
What each background save will do to the tables already in memory.

Every function here returns a patch for `outbox.submit`: given a table (and the
arguments it was read with), it returns the table as it will be once the save
lands. A patch may run over a table that already has the change, so each one
must give the same answer the second time.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

import pandas as pd

from . import outbox


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _set(frame: pd.DataFrame, mask: pd.Series, values: dict) -> pd.DataFrame:
    """`frame` with `values` written into the masked rows, in columns that exist."""
    if not mask.any():
        return frame
    frame = frame.copy()
    for column, value in values.items():
        if column in frame.columns:
            series = frame[column].astype(object)
            series[mask] = value
            try:
                # Back to what the column was, so later arithmetic and sorting behave the same.
                series = series.astype(frame[column].dtype)
            except (TypeError, ValueError):
                pass
            frame[column] = series
    return frame


def _append(frame: pd.DataFrame, rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return frame
    columns = list(frame.columns) or list(rows[0])
    extra = pd.DataFrame([{c: row.get(c) for c in columns} for row in rows], columns=columns)
    if frame.empty:
        return extra
    whole = pd.concat([frame.astype(object), extra.astype(object)], ignore_index=True)
    for column in frame.columns:
        try:
            whole[column] = whole[column].astype(frame[column].dtype)
        except (TypeError, ValueError):
            pass
    return whole


# --- Charges and their events ---------------------------------------------------

def links_confirmed(ids: list[int], actor: str) -> Callable:
    wanted, at = {int(i) for i in ids}, _now()

    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        mask = frame["transaction_id"].astype(int).isin(wanted)
        return _set(frame, mask, {"status": "confirmed", "confirmed_by": actor, "confirmed_at": at})
    return patch


def links_set(pairs: list[tuple[int, int]], actor: str) -> Callable:
    wanted, at = {int(t): int(e) for t, e in pairs}, _now()

    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        if not frame.empty:
            frame = frame[~frame["transaction_id"].astype(int).isin(wanted)]
        return _append(frame, [
            {"transaction_id": t, "event_id": e, "linked_by": actor, "linked_at": at, "status": "confirmed",
             "confidence": None, "reason": None, "confirmed_by": actor, "confirmed_at": at}
            for t, e in wanted.items()
        ])
    return patch


def links_removed(ids: list[int], event_id: int | None = None) -> Callable:
    """Those charges' links gone; with `event_id`, only when they point there."""
    wanted = {int(i) for i in ids}

    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        mask = frame["transaction_id"].astype(int).isin(wanted)
        if event_id is not None:
            mask &= frame["event_id"].astype(int) == int(event_id)
        return frame[~mask]
    return patch


def rejection_added(transaction_id: int, event_id: int, actor: str, reason: str | None) -> Callable:
    at = _now()

    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        return _append(rejections_cleared([transaction_id], event_id)(frame), [
            {"transaction_id": int(transaction_id), "event_id": int(event_id), "rejected_by": actor,
             "reason": (reason or "").strip() or None, "rejected_at": at}])
    return patch


def rejections_cleared(ids: list[int], event_id: int) -> Callable:
    wanted = {int(i) for i in ids}

    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        mask = frame["transaction_id"].astype(int).isin(wanted) & (frame["event_id"].astype(int) == int(event_id))
        return frame[~mask]
    return patch


# --- The ledger's categories -------------------------------------------------------

def bookings(changes: list) -> Callable:
    wanted = {int(c.transaction_id): c for c in changes}

    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        ids = frame["transactionid"].astype(int)
        mask = ids.isin(wanted)
        if not mask.any():
            return frame
        frame = frame.copy()
        frame["purpose"] = [wanted[i].purpose if i in wanted else p
                            for i, p in zip(ids, frame["purpose"].astype(object))]
        booked = [wanted[i].budget_category if i in wanted else b
                  for i, b in zip(ids, frame["budget_category"].astype(object))]
        dtype = frame["budget_category"].dtype
        frame["budget_category"] = pd.Series(booked, index=frame.index, dtype=object)
        try:
            frame["budget_category"] = frame["budget_category"].astype(dtype)
        except (TypeError, ValueError):
            pass
        return frame
    return patch


def booked_to(transaction_id: int, committee_id: int) -> Callable:
    """Only the committee changes; the purpose stays what it was."""
    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        return _set(frame, frame["transactionid"].astype(int) == int(transaction_id),
                    {"budget_category": int(committee_id)})
    return patch


# --- Flags and model reviews ----------------------------------------------------------

def flag_closed(flag_id: int, status: str, actor: str, note: str) -> Callable:
    at = _now()

    def patch(frame: pd.DataFrame, *scope) -> pd.DataFrame:
        if frame.empty:
            return frame
        return _set(frame, frame["flag_id"].astype(int) == int(flag_id),
                    {"status": status, "resolved_at": at, "resolved_by": actor,
                     "resolution_note": (note or "").strip() or None})
    return patch


def review_closed(review_id: int, status: str, actor: str, note: str) -> Callable:
    at = _now()

    def patch(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        return _set(frame, frame["review_id"].astype(int) == int(review_id),
                    {"status": status, "resolved_at": at, "resolved_by": actor,
                     "resolution_note": (note or "").strip() or None})
    return patch


# --- The event plan --------------------------------------------------------------------

def _in_scope(committee_id: int, semester: str, scope, wanted_semester) -> bool:
    return (scope is None or int(committee_id) in scope) and (wanted_semester is None or wanted_semester == semester)


def plan_saved(row_id: int, committee_id: int, semester: str, event: dict) -> Callable:
    """A planned event added (`row_id` temporary) or changed (only the fields given)."""
    fields = {k: v for k, v in event.items() if k != "planned_event_id"}

    def patch(frame: pd.DataFrame, scope, wanted_semester) -> pd.DataFrame:
        if not _in_scope(committee_id, semester, scope, wanted_semester):
            return frame
        known = {int(row_id), outbox.real_id(row_id)}
        if not frame.empty:
            mask = frame["planned_event_id"].astype(int).isin(known)
            if mask.any():
                frame = frame.copy()
                for column, value in fields.items():
                    if column in frame.columns:
                        frame[column] = frame[column].astype(object)
                        for index in frame.index[mask]:
                            frame.at[index, column] = value
                return frame
        if row_id > 0:
            return frame   # it was removed since
        return _append(frame, [{"planned_event_id": outbox.real_id(row_id), "committee_id": int(committee_id),
                                "semester": semester, "source": "manual", **fields}])
    return patch


def plan_deleted(row_id: int) -> Callable:
    def patch(frame: pd.DataFrame, scope, wanted_semester) -> pd.DataFrame:
        if frame.empty:
            return frame
        return frame[~frame["planned_event_id"].astype(int).isin({int(row_id), outbox.real_id(row_id)})]
    return patch


def plan_settings(committee_id: int, semester: str, settings: dict) -> Callable:
    def patch(value: dict, wanted_committee: int, wanted_semester: str) -> dict:
        if int(wanted_committee) != int(committee_id) or wanted_semester != semester:
            return value
        return {**value, "budget_share": float(settings.get("budget_share", 0.8)),
                "dismissed_keys": sorted({str(k) for k in settings.get("dismissed_keys") or []})}
    return patch
