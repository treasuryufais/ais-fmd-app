"""What members pay toward a cost comes off it: formal tickets and merch. Nothing else does, and Passport stands alone."""

import pandas as pd
import pytest

from ais_fmd.data import fold
from ais_fmd.domain import budgets, committee_plan, committee_report, event_ideas, member_payments, pace, scenarios, vp_history, vp_metrics

TERMS = pd.DataFrame([
    {"TermID": "FA26", "Semester": "Fall 2026", "start_date": "2026-08-01", "end_date": "2026-12-12"},
    {"TermID": "SP27", "Semester": "Spring 2027", "start_date": "2027-01-04", "end_date": "2027-05-05"},
])
BUDGETS = pd.DataFrame([
    {"committeebudgetid": 1, "termid": "FA26", "committeeid": 5, "budget_amount": 1000.0},
    {"committeebudgetid": 2, "termid": "FA26", "committeeid": 9, "budget_amount": 300.0},
    {"committeebudgetid": 3, "termid": "SP27", "committeeid": 5, "budget_amount": 1000.0},
])


def ledger(*rows):
    return pd.DataFrame([
        {"transactionid": n, "transaction_date": pd.Timestamp(day), "amount": amount, "details": "x",
         "budget_category": committee, "purpose": purpose, "account": "Wells Fargo"}
        for n, (day, amount, committee, purpose) in enumerate(rows, 1)
    ]).astype({"budget_category": "Int64"})


FALL = ledger(
    ("2026-09-01", -400.0, 5, "Food & Drink"),
    ("2026-10-20", -100.0, 5, "Formal"),
    ("2026-10-25", 80.0, 5, "Formal"),
    ("2026-11-05", 170.0, 5, "Formal"),
    ("2026-11-10", -100.0, 5, "Formal"),
    ("2026-10-01", -500.0, 9, "Merch"),
    ("2026-10-02", 120.0, 9, "Merch"),
)


def spent(frame, committee="Membership", semester="Fall 2026"):
    table = budgets.budget_vs_actual(frame, BUDGETS, TERMS, semester).set_index("Committee_Name")
    return float(table.loc[committee, "Spent"])


def test_tickets_and_merch_come_off_what_they_paid_for():
    assert spent(FALL) == pytest.approx(400)              # formal cost 200, members paid 250
    assert spent(FALL, "Marketing") == pytest.approx(380)  # merch cost 500, members paid 120


def test_money_past_the_bill_is_added_to_the_budget():
    row = budgets.budget_vs_actual(FALL, BUDGETS, TERMS, "Fall 2026").set_index("Committee_Name").loc["Membership"]
    assert (row["Budget"], row["Surplus"], row["Remaining"]) == pytest.approx((1050, 50, 650))
    history = budgets.historical_budget_vs_actual(FALL, BUDGETS, TERMS, "Membership").set_index("Semester")
    assert history.loc["Fall 2026", "Budget"] == pytest.approx(1050)
    found = vp_metrics.rollup(budgets.budget_vs_actual(FALL, BUDGETS, TERMS, "Fall 2026"), ["Membership"])
    assert (found["budget"], found["allotted"], found["surplus"]) == pytest.approx((1050, 1000, 50))
    assert BUDGETS["budget_amount"].tolist() == [1000.0, 300.0, 1000.0]


def test_tickets_sold_before_the_bill_are_not_spare_money():
    early = ledger(("2026-10-25", 80.0, 5, "Formal"), ("2026-09-01", -10.0, 5, "Food & Drink"))
    assert spent(early) == pytest.approx(10) and member_payments.surplus(early).empty
    # A bill and nothing for two weeks: only then is what is left over free to spend.
    assert member_payments.surplus(FALL, as_of=pd.Timestamp("2026-11-23")).empty
    assert member_payments.surplus(FALL, as_of=pd.Timestamp("2026-11-24"))["surplus"].tolist() == [50.0]


def test_a_committee_with_no_budget_set_gets_none_from_a_surplus():
    row = budgets.budget_vs_actual(FALL, BUDGETS[BUDGETS["committeeid"] == 9], TERMS, "Fall 2026")
    assert float(row.set_index("Committee_Name").loc["Membership", "Budget"]) == 0


def test_passport_is_a_line_of_its_own():
    frame = pd.concat([FALL, ledger(("2026-09-20", -90.0, 5, "ISOM Passport"), ("2026-11-20", 30.0, 5, "ISOM Passport"))], ignore_index=True)
    own = pd.concat([BUDGETS, pd.DataFrame([{"committeebudgetid": 9, "termid": "FA26", "committeeid": 16, "budget_amount": 200.0}])])
    table = budgets.budget_vs_actual(frame, own, TERMS, "Fall 2026").set_index("Committee_Name")
    assert (table.loc["Passport", "Budget"], table.loc["Passport", "Spent"]) == pytest.approx((200, 60))
    assert table.loc["Membership", "Spent"] == pytest.approx(400) and table.loc["Membership", "Budget"] == pytest.approx(1050)
    # A department paying more than Passport cost is not Membership's to spend.
    paid = pd.concat([frame, ledger(("2026-11-21", 500.0, 5, "ISOM Passport"))], ignore_index=True)
    assert budgets.budget_vs_actual(paid, own, TERMS, "Fall 2026")["Surplus"].sum() == pytest.approx(50)
    mine = frame[frame["budget_category"] == 5]
    line = vp_metrics.cumulative_spend(mine, pd.Timestamp("2026-08-01"), pd.Timestamp("2026-12-12"), pd.Timestamp("2026-12-01"))
    assert float(line["spent"].iloc[-1]) == pytest.approx(400)
    assert "Passport cost $90.00" in member_payments.own_line_sentence(mine)


def test_passports_budget_is_never_folded_into_memberships():
    stored = pd.DataFrame([{"termid": "FA26", "committeeid": 5, "budget_amount": 2000.0},
                           {"termid": "FA26", "committeeid": 16, "budget_amount": 500.0},
                           {"termid": "FA26", "committeeid": 18, "budget_amount": 100.0}])
    read = fold.fold_budgets(stored).set_index("committeeid")["budget_amount"]
    assert read.to_dict() == {5: 2100.0, 16: 500.0}
    assert fold.retired_budgets_to_clear(stored, "FA26", {5: 2100.0}) == {18: 0.0}


@pytest.mark.parametrize("kind, title, purpose", [
    ("Semi-formal", "Fall semi", "Formal"), (None, "Spring Formal", "Formal"), ("Passport outing", "Pumpkins", "ISOM Passport"),
    (None, "Merch order", "Merch"), ("Social", "Bowling", None), (None, "Road trip to Tampa", None),
])
def test_which_planned_events_the_budget_does_not_pay_for(kind, title, purpose):
    assert event_ideas.paid_apart(kind, title) == purpose


@pytest.mark.parametrize("purpose", ["Dues", "Sponsorship / Donation", "Refunded", "Food & Drink", "Road Trip", "Social Events", None])
def test_other_money_in_never_lowers_spending(purpose):
    frame = ledger(("2026-09-01", -400.0, 5, "Food & Drink"), ("2026-09-02", 300.0, 5, purpose))
    assert spent(frame) == pytest.approx(400)


def test_a_payment_only_pays_for_its_own_committee_purpose_and_semester():
    frame = ledger(
        ("2026-10-20", -100.0, 5, "Formal"),
        ("2026-10-20", 60.0, 9, "Formal"),
        ("2026-10-20", 60.0, 5, "Social Events"),
        ("2027-02-20", 60.0, 5, "Formal"),
        ("2027-02-21", -100.0, 5, "Formal"),
    )
    assert spent(frame) == pytest.approx(100)
    assert spent(frame, semester="Spring 2027") == pytest.approx(40)
    history = budgets.historical_budget_vs_actual(frame, BUDGETS, TERMS, "Membership").set_index("Semester")["Spent"]
    assert history["Fall 2026"] == pytest.approx(100) and history["Spring 2027"] == pytest.approx(40)


def test_dues_rows_with_a_shared_purpose_are_left_alone():
    # Line 1 is the Dues ledger, not a committee with a budget.
    frame = ledger(("2026-10-20", -100.0, 1, "Merch"), ("2026-10-21", 60.0, 1, "Merch"))
    assert member_payments.offsets(frame).empty


def test_the_pace_line_steps_down_when_members_pay_and_ends_at_spent():
    mine = FALL[FALL["budget_category"] == 5]
    line = vp_metrics.cumulative_spend(
        mine, pd.Timestamp("2026-08-01"), pd.Timestamp("2026-12-12"), pd.Timestamp("2026-12-01"),
    ).set_index("date")["spent"]
    assert line["2026-10-20"] == pytest.approx(500)
    assert line["2026-10-25"] == pytest.approx(420)
    assert line["2026-11-05"] == pytest.approx(400)
    assert line.iloc[-1] == pytest.approx(spent(FALL))


def test_every_way_of_adding_it_up_agrees():
    whole = spent(FALL)
    mine = FALL[FALL["budget_category"] == 5]
    start, end = pd.Timestamp("2026-08-01"), pd.Timestamp("2026-12-12")
    assert budgets.historical_budget_vs_actual(FALL, BUDGETS, TERMS, "Membership").iloc[0]["Spent"] == pytest.approx(whole)
    assert vp_history._spent_between(mine, start, end) == pytest.approx(whole)
    assert committee_plan.spending_by_purpose(mine, start, end)["Amount"].sum() == pytest.approx(whole)
    totals = pace.same_day_history(FALL, TERMS, ["Fall 2026"], None, BUDGETS)["Fall 2026"]
    assert totals["budgeted_spent"] == pytest.approx(whole + 380)
    assert totals["member_paid"] == pytest.approx(200 + 120)


def test_the_whole_clubs_income_and_expenses_do_not_change():
    totals = budgets.semester_totals(FALL, TERMS, "Fall 2026")
    assert totals["expenses"] == pytest.approx(1100) and totals["income"] == pytest.approx(370)


def test_screens_that_show_the_income_keep_the_whole_bill():
    steps = pace.flow_steps(FALL, TERMS, "Fall 2026")
    assert sum(amount for _, amount, kind in steps if kind != "net") == pytest.approx(steps[-1][1])
    assert ("Membership", -600.0, "out") in steps and not any(name == "Other spending" for name, _, _ in steps)
    base = scenarios.build_baseline(FALL, BUDGETS, TERMS, "Fall 2026")
    assert base.committee_spend[5] == pytest.approx(600) and base.other_expenses == pytest.approx(0)


def test_the_sentence_says_what_came_off_and_the_report_carries_it():
    mine = FALL[FALL["budget_category"] == 5]
    said = member_payments.sentence(mine)
    assert said == ("Members paid $250.00 for Formal, which cost $200.00. "
                    "The $50.00 left over is added to the budget for other events.")
    assert member_payments.sentence(mine[mine["amount"] < 0]) == ""
    html = committee_report.build_for_committee(FALL, BUDGETS, TERMS, 5, "Fall 2026", generated=pd.Timestamp("2026-12-26"))
    assert "Members paid $250.00 for Formal" in html
    early = member_payments.sentence(ledger(("2026-10-25", 80.0, 5, "Formal")))
    assert early == "Members paid $80.00 for Formal. No bill has posted for it yet."


def test_stored_rows_are_never_changed():
    before = FALL.copy(deep=True)
    spent(FALL), member_payments.net_charges(FALL)
    pd.testing.assert_frame_equal(FALL, before)
