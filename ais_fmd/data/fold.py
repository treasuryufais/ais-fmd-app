"""
Read-time fold of the retired budget lines into the seven committees.

Migration 017 moves stored rows off the retired lines (config/categories
RETIRED_LINES). Until it runs, the live database still holds transactions and
budgets under the old IDs, and every screen that filters on
BUDGETED_COMMITTEE_IDS would silently drop that money. These functions give
the screens the same picture 017 would, without writing anything:

- a transaction on a retired line reads as its committee, and the line's name
  fills a blank purpose ("Meeting Food");
- budgets on retired lines are added to their committee's budget for the term,
  except a line with a budget of its own (Passport, config/categories OWN_LINES).

Stored rows are never changed here. After 017 runs there are no retired IDs
left and both functions return their input unchanged.
"""

from __future__ import annotations

import pandas as pd

from ..config.categories import OWN_LINE_NAMES, RETIRED_LINES, current_committee_id, retired_purpose

RETIRED_IDS: frozenset[int] = frozenset(RETIRED_LINES)
# Retired as a place to book charges, but its budget still stands by itself.
FOLDED_BUDGET_IDS: frozenset[int] = RETIRED_IDS - frozenset(OWN_LINE_NAMES)


def _retired_mask(series: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    return numeric.isin(RETIRED_IDS)


def _folded_budget_mask(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").isin(FOLDED_BUDGET_IDS)


def fold_transactions(frame: pd.DataFrame) -> pd.DataFrame:
    """Transactions as they read after 017: retired lines shown as their committee."""
    if frame is None or frame.empty or "budget_category" not in frame.columns:
        return frame
    retired = _retired_mask(frame["budget_category"])
    if not retired.any():
        return frame

    out = frame.copy()
    old_ids = out.loc[retired, "budget_category"]
    if "purpose" in out.columns:
        blank = out.loc[retired, "purpose"].isna() | (
            out.loc[retired, "purpose"].astype(str).str.strip() == ""
        )
        fill_at = blank[blank].index
        out.loc[fill_at, "purpose"] = old_ids.loc[fill_at].map(retired_purpose)
    out.loc[retired, "budget_category"] = old_ids.map(current_committee_id).to_numpy()
    return out


def fold_budgets(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Budgets as they read after 017: one row per (term, committee), with each
    retired line's amount added to its committee's. Blank amounts add as
    nothing; a committee whose every row is blank stays blank.
    """
    if frame is None or frame.empty or not {"termid", "committeeid", "budget_amount"} <= set(frame.columns):
        return frame
    retired = _folded_budget_mask(frame["committeeid"])
    if not retired.any():
        return frame

    out = frame.copy()
    out["committeeid"] = out["committeeid"].where(~retired, out["committeeid"].map(current_committee_id))
    out["budget_amount"] = pd.to_numeric(out["budget_amount"], errors="coerce")
    # Keep the committee's own row first, so its other columns (its row ID)
    # survive the merge rather than a retired line's.
    out["_retired"] = retired.to_numpy()
    out = out.sort_values(["termid", "committeeid", "_retired"], kind="stable")
    others = [c for c in out.columns if c not in {"termid", "committeeid", "budget_amount", "_retired"}]
    aggregations = {"budget_amount": lambda s: s.sum(min_count=1)}
    aggregations.update({c: "first" for c in others})
    folded = out.groupby(["termid", "committeeid"], as_index=False, sort=False).agg(aggregations)
    return folded[[c for c in frame.columns if c in folded.columns]].reset_index(drop=True)


def retired_budgets_to_clear(
    stored: pd.DataFrame, term_id: str, allocations: dict[int, float]
) -> dict[int, float]:
    """
    Retired-line budget rows to zero when the treasurer saves `allocations`.

    The Budgets form shows each committee's folded total (its own row plus its
    retired lines), so a saved figure replaces that whole total: the committee's
    row takes the figure and its retired lines go to 0. Without this, the
    retired amounts would be added on top again at the next read.
    """
    if stored is None or stored.empty or not {"termid", "committeeid", "budget_amount"} <= set(stored.columns):
        return {}
    rows = stored[(stored["termid"] == term_id) & _folded_budget_mask(stored["committeeid"])]
    clear: dict[int, float] = {}
    for _, row in rows.iterrows():
        line = int(row["committeeid"])
        amount = pd.to_numeric(row["budget_amount"], errors="coerce")
        if RETIRED_LINES[line][0] in allocations and pd.notna(amount) and float(amount) != 0.0:
            clear[line] = 0.0
    return clear
