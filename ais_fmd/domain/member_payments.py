"""
Money that comes back for a cost, and the costs that stand apart from a budget.

Members buy formal tickets and merch. The club fronts the bill and gets some or
all of it back, so counting the whole bill as "Spent" made a committee look over
budget when it was not. The treasurer's rules (2026-12-26), for one committee, one
semester and one purpose at a time:

- Formal (semi-formal too) and merch (`config/categories.PAID_BY_MEMBERS`) are
  apart from the budget. What members did not cover counts as spent. What they paid
  past the cost is a surplus, added to the committee's budget for other events.
- A surplus counts once a bill has posted and nothing more has come in or gone out
  for `SETTLE_DAYS`: tickets are sold before the venue is paid, and money that is
  about to be spent on the formal is not spare.
- Passport (`OWN_LINES`) is a budget line of its own. The ISOM department is meant to
  pay for it, so its costs are never in Membership's figures; what the department
  pays back comes off its own line.
- Nothing else offsets a cost. Dues and sponsorships are income for the whole club.

Nothing stored changes. Screens that also show the money coming in (the
money-flow chart, a term's income and expenses) keep the whole bill, or the same
dollars would be counted twice.
"""

from __future__ import annotations

from datetime import timedelta

import pandas as pd

from ..config.categories import BUDGETED_COMMITTEE_IDS, OWN_LINES, PAID_BY_MEMBERS
from .money import format_currency

SETTLE_DAYS = 14

_PAID = {name.lower(): name for name in (*PAID_BY_MEMBERS, *OWN_LINES)}
_OWN = {name.lower(): line for name, line in OWN_LINES.items()}
_COLUMNS = ["budget_category", "purpose", "cost", "paid", "offset"]


def _amounts(frame: pd.DataFrame) -> pd.Series:
    return pd.to_numeric(frame["amount"], errors="coerce").fillna(0.0).astype(float)


def _shared(frame: pd.DataFrame) -> pd.Series:
    """The purpose, for rows on a cost someone pays back; missing for every other row."""
    if "purpose" not in frame.columns or "budget_category" not in frame.columns:
        return pd.Series(None, index=frame.index, dtype=object)
    names = frame["purpose"].astype("string").str.strip().str.lower().map(_PAID).astype(object)
    budgeted = frame["budget_category"].isin(BUDGETED_COMMITTEE_IDS).fillna(False).astype(bool)
    return names.where(budgeted & names.notna(), None)


def _keys(frame: pd.DataFrame, purposes: pd.Series) -> pd.DataFrame:
    keys = pd.DataFrame({"budget_category": frame["budget_category"].astype(int), "purpose": purposes})
    if "Semester" in frame.columns:
        # One semester's tickets never pay another semester's bill.
        keys["Semester"] = frame["Semester"].astype("string").fillna("").astype(object)
    return keys


def own_line_rows(frame: pd.DataFrame) -> pd.Series:
    """Which rows belong to a budget line of their own (Passport)."""
    if frame is None or frame.empty or not {"purpose", "budget_category"} <= set(frame.columns):
        return pd.Series(False, index=getattr(frame, "index", None), dtype=bool)
    names = [str(name).strip().lower() for name in frame["purpose"]]
    lines = [_OWN.get(name) for name in names]
    return pd.Series([line is not None and not pd.isna(at) and int(at) in (line.committee_id, line.line_id)
                      for line, at in zip(lines, frame["budget_category"])], index=frame.index, dtype=bool)


def without_own_lines(frame: pd.DataFrame) -> pd.DataFrame:
    """A committee's own rows, without the ones on a line of their own."""
    return frame if frame is None or frame.empty else frame[~own_line_rows(frame)]


def offsets(frame: pd.DataFrame) -> pd.DataFrame:
    """
    One row per committee and purpose (and semester, when `frame` carries one)
    that was paid back at all: cost, paid, and `offset`, the part that comes off.
    """
    if frame is None or frame.empty:
        return pd.DataFrame(columns=_COLUMNS)
    purposes = _shared(frame)
    rows = frame[purposes.notna()]
    if rows.empty:
        return pd.DataFrame(columns=_COLUMNS)
    keys = _keys(rows, purposes[rows.index])
    by = list(keys.columns)
    amounts = _amounts(rows)
    grouped = keys.assign(cost=-amounts.clip(upper=0), paid=amounts.clip(lower=0)).groupby(by, as_index=False).sum()
    grouped["offset"] = grouped[["cost", "paid"]].min(axis=1)
    return grouped[grouped["paid"] > 0].reset_index(drop=True)


def net_charges(frame: pd.DataFrame) -> pd.DataFrame:
    """
    The money-out rows of `frame`, with what was paid back already taken off, and
    Passport's under its own line. Each charge for a shared cost is reduced by the
    same share, so any way of adding them up agrees. For totals only: a list of
    charges shows the real amounts.
    """
    if frame is None or frame.empty:
        return frame
    amounts = _amounts(frame)
    out = frame[amounts < 0].copy()
    taken = offsets(frame)
    taken = taken[taken["offset"] > 0]
    if out.empty:
        return out
    if taken.empty:
        return _on_own_lines(out)
    by = [c for c in taken.columns if c not in ("cost", "paid", "offset")]
    share = {tuple(row[k] for k in by): 1.0 - row["offset"] / row["cost"] for _, row in taken.iterrows()}
    purposes = _shared(out)
    touched = out[purposes.notna()]
    if touched.empty:
        return _on_own_lines(out)
    keys = _keys(touched, purposes[touched.index])[by]
    factors = pd.Series([share.get(tuple(key), 1.0) for key in keys.itertuples(index=False)], index=touched.index)
    out["amount"] = _amounts(out)
    out.loc[touched.index, "amount"] = out.loc[touched.index, "amount"] * factors
    return _on_own_lines(out)


def _on_own_lines(charges: pd.DataFrame) -> pd.DataFrame:
    own = own_line_rows(charges)
    if own.any():
        lines = charges.loc[own, "purpose"].astype("string").str.strip().str.lower().map(lambda p: _OWN[p].line_id)
        charges.loc[own, "budget_category"] = lines.astype(int).to_numpy()
    return charges


def surplus(frame: pd.DataFrame, *, as_of: pd.Timestamp | None = None, settled_only: bool = True) -> pd.DataFrame:
    """
    What members paid past the cost of formal or merch: budget_category | purpose |
    (Semester) | cost | paid | surplus | from. `from` is the day it joins the budget,
    `SETTLE_DAYS` after the last payment or charge; `settled_only=False` also returns
    the ones still waiting for that day.
    """
    rows = offsets(frame)
    rows = rows[rows["purpose"].isin(PAID_BY_MEMBERS) & (rows["cost"] > 0) & (rows["paid"] - rows["cost"] >= 0.005)].copy()
    if rows.empty:
        return rows.assign(surplus=pd.Series(dtype=float), **{"from": pd.Series(dtype="datetime64[ns]")})
    purposes = _shared(frame)
    moved = frame[purposes.notna()]
    keys = _keys(moved, purposes[moved.index])
    by = list(keys.columns)
    last = keys.assign(day=pd.to_datetime(moved["transaction_date"], errors="coerce")).groupby(by)["day"].max()
    rows["surplus"] = rows["paid"] - rows["cost"]
    rows["from"] = [last.get(tuple(row[k] for k in by)) + timedelta(days=SETTLE_DAYS) for _, row in rows.iterrows()]
    now = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.today()
    return rows[rows["from"] <= now].reset_index(drop=True) if settled_only else rows.reset_index(drop=True)


def net_spent(frame: pd.DataFrame) -> float:
    """What `frame` counts as spent once what was paid back comes off."""
    if frame is None or frame.empty:
        return 0.0
    return float(-_amounts(net_charges(frame)).sum()) + 0.0


def running_spent(frame: pd.DataFrame, dates: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    """
    `net_spent` as it stood at the end of each of `days`. The line can step down:
    that is the day members paid the club back.
    """
    total = pd.Series(0.0, index=days)
    if frame is None or frame.empty:
        return total
    amounts = _amounts(frame)
    purposes = _shared(frame)

    def by_day(values: pd.Series) -> pd.Series:
        return values.groupby(dates[values.index]).sum().reindex(days, fill_value=0.0).cumsum()

    plain = amounts[purposes.isna() & (amounts < 0)]
    if not plain.empty:
        total = total + by_day(-plain)
    shared = frame[purposes.notna()]
    if not shared.empty:
        keys = _keys(shared, purposes[shared.index]).drop(columns="Semester", errors="ignore")
        for _, group in keys.groupby(["budget_category", "purpose"]):
            total = total + by_day(-amounts[group.index]).clip(lower=0)
    return total


def sentence(frame: pd.DataFrame, *, as_of: pd.Timestamp | None = None) -> str:
    """
    "Members paid $250.00 for Formal, which cost $200.00. ..." for one
    committee's semester; "" when members paid for nothing. Whoever reads Spent
    needs to know the charges below it add up to more.
    """
    rows = offsets(frame)
    rows = rows[rows["purpose"].isin(PAID_BY_MEMBERS)]
    if rows.empty:
        return ""
    waiting = surplus(frame, settled_only=False)
    now = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.today()
    parts = []
    for purpose, row in rows.groupby("purpose")[["cost", "paid"]].sum().iterrows():
        cost, paid = float(row["cost"]), float(row["paid"])
        said = f"Members paid {format_currency(paid)} for {purpose}"
        if cost <= 0:
            parts.append(f"{said}. No bill has posted for it yet.")
            continue
        said += f", which cost {format_currency(cost)}."
        extra = waiting[waiting["purpose"] == purpose]
        if not extra.empty:
            over, day = format_currency(float(extra["surplus"].sum())), extra["from"].max()
            said += (f" The {over} left over is added to the budget for other events." if day <= now else
                     f" {over} is left over so far. It joins the budget on {day:%b} {day.day} if nothing more posts for it.")
        elif cost - paid >= 0.005:
            said += f" The other {format_currency(cost - paid)} counts as Spent."
        parts.append(said)
    return " ".join(parts)


def own_line_sentence(frame: pd.DataFrame) -> str:
    """"Passport cost $90.00. It has its own budget..." for the committee that runs it; "" when nothing was spent."""
    if frame is None or frame.empty:
        return ""
    parts = []
    for purpose, line in OWN_LINES.items():
        rows = frame[own_line_rows(frame) & (frame["purpose"].astype("string").str.strip().str.lower() == purpose.lower())]
        amounts = _amounts(rows) if not rows.empty else pd.Series(dtype=float)
        cost, paid = float(-amounts[amounts < 0].sum()), float(amounts[amounts > 0].sum())
        if cost or paid:
            back = f"has paid {format_currency(paid)} back" if paid else "has not paid any of it back yet"
            parts.append(f"{line.name} cost {format_currency(cost)}. It has its own budget, so it is not in Spent; {line.payer} {back}.")
    return " ".join(parts)
