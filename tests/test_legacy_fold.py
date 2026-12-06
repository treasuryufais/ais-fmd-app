"""
The live database still stores money under the retired budget lines until
migration 017 runs. These tests pin that the app reads it as the seven
committees -- no money dropped from totals -- and that saving budgets does not
double-count the retired lines afterwards.
"""

from __future__ import annotations

import pandas as pd

from ais_fmd.data.fold import fold_budgets, fold_transactions, retired_budgets_to_clear
from ais_fmd.domain.budgets import spending_by_committee
from ais_fmd.domain.pace import budget_totals

TERMS = pd.DataFrame(
    {
        "TermID": ["F26"],
        "Semester": ["Fall 2026"],
        "start_date": ["2026-08-24"],
        "end_date": ["2026-12-18"],
    }
)


def _live_transactions() -> pd.DataFrame:
    # 8 Meeting Food, 15 Technology, 18 Formal are retired; 6 and 5 are current.
    return pd.DataFrame(
        {
            "transactionid": [1, 2, 3, 4, 5, 6],
            "transaction_date": pd.to_datetime(["2026-09-01"] * 6),
            "amount": [-100.0, -40.0, -250.0, -60.0, -30.0, 500.0],
            "budget_category": pd.array([8, 15, 18, 6, 5, 1], dtype="Int64"),
            "purpose": [None, "", "Venue deposit", "GBM", None, None],
            "details": ["a", "b", "c", "d", "e", "f"],
        }
    )


def _live_budgets() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "committeebudgetid": [10, 11, 12, 13, 14],
            "termid": ["F26"] * 5,
            "committeeid": [6, 8, 15, 5, 18],
            "budget_amount": [1000.0, 300.0, 200.0, 2000.0, None],
        }
    )


def test_retired_transactions_read_as_their_committee():
    folded = fold_transactions(_live_transactions())
    assert list(folded["budget_category"]) == [6, 6, 5, 6, 5, 1]


def test_retired_line_name_fills_only_a_blank_purpose():
    folded = fold_transactions(_live_transactions())
    assert list(folded["purpose"][:4]) == ["Meeting Food", "Technology", "Venue deposit", "GBM"]


def test_fold_never_changes_the_frame_it_was_given():
    original = _live_transactions()
    fold_transactions(original)
    assert list(original["budget_category"]) == [8, 15, 18, 6, 5, 1]


def test_no_spending_is_dropped_from_committee_totals():
    raw = _live_transactions()
    spent = spending_by_committee(fold_transactions(raw)).set_index("Committee_Name")["Spent"]
    assert spent["Operations"] == 200.0  # 100 Meeting Food + 40 Technology + 60 own
    assert spent["Membership"] == 280.0  # 250 Formal + 30 own
    assert spent.sum() == -raw.loc[raw["amount"] < 0, "amount"].sum()


def test_retired_budgets_are_added_to_their_committee():
    folded = fold_budgets(_live_budgets()).set_index("committeeid")["budget_amount"]
    assert folded[6] == 1500.0  # 1000 + 300 Meeting Food + 200 Technology
    assert folded[5] == 2000.0  # a blank Formal budget adds nothing and blanks nothing
    assert set(folded.index) == {5, 6}


def test_folded_budget_keeps_the_committees_own_row_id():
    folded = fold_budgets(_live_budgets()).set_index("committeeid")
    assert folded.loc[6, "committeebudgetid"] == 10


def test_term_budget_total_includes_retired_lines():
    assert budget_totals(fold_budgets(_live_budgets()), TERMS) == {"Fall 2026": 3500.0}


def test_already_folded_data_passes_through_untouched():
    clean = fold_transactions(_live_transactions())
    assert fold_transactions(clean) is clean
    budgets = fold_budgets(_live_budgets())
    assert fold_budgets(budgets) is budgets


def test_saving_a_committee_budget_zeroes_its_retired_lines():
    clear = retired_budgets_to_clear(_live_budgets(), "F26", {6: 1500.0, 5: 2000.0})
    assert clear == {8: 0.0, 15: 0.0}  # Formal is blank already, nothing to clear


def test_saving_other_terms_or_committees_clears_nothing():
    assert retired_budgets_to_clear(_live_budgets(), "S27", {6: 1.0}) == {}
    assert retired_budgets_to_clear(_live_budgets(), "F26", {9: 1.0}) == {}


def test_saved_budget_then_reads_back_exactly_as_entered():
    stored = _live_budgets()
    allocations = {6: 1800.0}
    allocations.update(retired_budgets_to_clear(stored, "F26", allocations))
    for committee_id, amount in allocations.items():
        stored.loc[stored["committeeid"] == committee_id, "budget_amount"] = amount
    assert fold_budgets(stored).set_index("committeeid").loc[6, "budget_amount"] == 1800.0
