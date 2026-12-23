"""My Transactions: a VP's own committee's ledger, its download, and flagging a charge as not theirs."""

from __future__ import annotations

import html
import io
import re

import pandas as pd
import pytest

import data
import identity as who
from ais_fmd.auth import Identity, Role
from ais_fmd.config import vp_committees
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain.details import tidy
from ais_fmd.domain.money import format_currency
from ais_fmd.domain.terms import attach_semester
from routes import my_transactions as page_module

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, session_cookie

PAGE = "/committee/transactions"
DOWNLOAD = PAGE + "/download.csv"
FLAG = PAGE + "/flag"
VP = "membership@example.test"
NOTE = "This was bought for the Consulting kickoff, not for us."
EVERYONE_ELSE = ["member", "president", "treasurer", "admin"]


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture
def fresh_sample():
    """For a test that really writes: the sample data is put back afterwards."""
    yield
    data.reseed()


def _booked_to(committee: int, semester: str | None = None) -> pd.DataFrame:
    bundle = repo.load_bundle()
    rows = attach_semester(bundle.transactions, bundle.terms)
    rows = rows[rows["budget_category"] == committee]
    if semester:
        rows = rows[rows["Semester"] == semester]
    return rows.sort_values("transaction_date", ascending=False)


def _a_charge(committee: int = OWN_COMMITTEE, which: int = 0) -> int:
    rows = _booked_to(committee)
    return int(rows[rows["amount"] < 0]["transactionid"].iloc[which])


def _flags() -> pd.DataFrame:
    data.forget()
    return repo.load_flags(None)


def _metrics(text: str) -> list[str]:
    return re.findall(r'class="metric-value">([^<]*)<', text)


def _table_rows(text: str) -> list[str]:
    body = re.search(r'<section class="card mytxn".*?<tbody>(.*?)</tbody>', text, re.S)
    return re.findall(r"<tr>(.*?)</tr>", body.group(1), re.S) if body else []


def _csv(response) -> pd.DataFrame:
    return pd.read_csv(io.StringIO(response.text))


def _switch(visit, person: str):
    """The same browser as someone else: the cookie the last answer set is dropped first."""
    browser = visit(person)
    browser.cookies.clear()
    return visit(person)


def _post(browser, charge, note=NOTE, **more):
    return browser.post(FLAG, data={"charge": str(charge), "note": note, **more})


# --- Who gets the page -------------------------------------------------------------------


def test_a_vp_opens_their_own_committees_ledger(visit):
    answer = visit("vp").get(PAGE)
    assert answer.status_code == 200
    assert "Every charge and deposit booked to Membership." in answer.text
    assert "Includes charges through" in answer.text
    assert 'aria-current="page"' in answer.text


@pytest.mark.parametrize("person", EVERYONE_ELSE)
@pytest.mark.parametrize("route", [PAGE, DOWNLOAD])
def test_nobody_but_a_vp_reads_it(visit, person, route):
    answer = visit(person).get(route)
    assert answer.status_code == 403
    # A Member is told the page needs a VP; anyone above one, that it is a VP's own page.
    assert "<table" not in answer.text and "metric-value" not in answer.text and not answer.text.startswith("Date,")


@pytest.mark.parametrize("person", EVERYONE_ELSE)
def test_nobody_but_a_vp_flags_through_it(visit, person):
    before = len(_flags())
    assert _post(visit(person), _a_charge()).status_code == 403
    assert len(_flags()) == before


def test_a_vp_with_no_committee_is_told_to_ask_the_treasurer(client):
    nobody = Identity("new-vp@example.test", Role.OFFICER, None)
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(nobody, "sample")}))
    answer = client.get(PAGE)
    assert answer.status_code == 200
    assert "No committee assigned to your account" in answer.text and "Officer Access" in answer.text
    assert "<table" not in answer.text
    assert client.get(DOWNLOAD).status_code == 404
    assert _post(client, _a_charge()).status_code == 403


def test_an_empty_ledger_says_so(visit, monkeypatch):
    bundle = repo.load_bundle()
    empty = type(bundle)(**{**bundle.__dict__, "transactions": bundle.transactions.iloc[0:0]})
    monkeypatch.setattr(repo, "load_bundle", lambda: empty)
    answer = visit("vp").get(PAGE)
    assert answer.status_code == 200 and "No transactions yet" in answer.text


# --- Only the VP's own committee -----------------------------------------------------------


def test_every_row_and_figure_is_the_vps_own_committees(visit):
    mine = _booked_to(OWN_COMMITTEE)
    answer = visit("vp").get(PAGE, params={"semester": "All"})
    assert _metrics(answer.text) == [
        format_currency(float(-mine.loc[mine["amount"] < 0, "amount"].sum())),
        format_currency(float(mine.loc[mine["amount"] > 0, "amount"].sum())),
        f"{len(mine):,}",
    ]
    assert len(_table_rows(answer.text)) == len(mine)
    assert f"{len(mine):,} of {len(mine):,} transactions match." in answer.text
    # Nothing of another committee's: one of its merchants that Membership never used is absent.
    theirs = set(_booked_to(OTHER_COMMITTEE)["details"].map(tidy)) - set(mine["details"].map(tidy))
    assert theirs and not any(html.escape(name) in answer.text for name in theirs)


@pytest.mark.parametrize("route", [PAGE, DOWNLOAD])
@pytest.mark.parametrize("name", ["committee", "line"])
def test_a_vp_naming_another_committee_is_refused(visit, route, name):
    browser = visit("vp")
    assert browser.get(route, params={name: OWN_COMMITTEE}).status_code == 200
    refused = browser.get(route, params={name: OTHER_COMMITTEE})
    assert refused.status_code == 403
    assert "another committee" in refused.text


def test_the_download_holds_only_the_vps_own_rows(visit):
    mine = _booked_to(OWN_COMMITTEE)
    answer = visit("vp").get(DOWNLOAD, params={"semester": "All"})
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/csv")
    assert answer.headers["content-disposition"] == 'attachment; filename="membership_transactions.csv"'
    assert answer.headers["cache-control"] == "no-store"
    table = _csv(answer)
    assert list(table.columns) == ["Date", "Amount", "Purpose", "Details"]
    assert len(table) == len(mine)
    assert round(float(table["Amount"].sum()), 2) == round(float(mine["amount"].sum()), 2)
    assert list(table["Date"]) == [str(pd.Timestamp(day).date()) for day in mine["transaction_date"]]


def test_a_committee_with_two_budget_lines_gets_a_line_column_and_filter(visit, monkeypatch):
    monkeypatch.setattr(vp_committees, "budget_ids_for", lambda cid: () if cid is None else (OWN_COMMITTEE, OTHER_COMMITTEE))
    both = len(_booked_to(OWN_COMMITTEE)) + len(_booked_to(OTHER_COMMITTEE))
    browser = visit("vp")
    answer = browser.get(PAGE, params={"semester": "All"})
    assert 'name="line"' in answer.text and 'data-label="Line"' in answer.text
    assert _metrics(answer.text)[2] == f"{both:,}"
    one = browser.get(PAGE, params={"semester": "All", "line": OTHER_COMMITTEE})
    assert _metrics(one.text)[2] == f"{len(_booked_to(OTHER_COMMITTEE)):,}"
    assert "Line" in _csv(browser.get(DOWNLOAD, params={"semester": "All"})).columns
    # A line that is neither of theirs is still refused.
    assert browser.get(PAGE, params={"line": 9}).status_code == 403


# --- Filters, order and pages --------------------------------------------------------------


def test_it_opens_on_the_current_semester(visit):
    answer = visit("vp").get(PAGE)
    chosen = re.search(r'<select class="control" name="semester">.*?<option selected>([^<]*)<', answer.text, re.S).group(1)
    assert chosen != "All"
    assert _metrics(answer.text)[2] == f"{len(_booked_to(OWN_COMMITTEE, chosen)):,}"
    assert 'name="line"' not in answer.text


@pytest.mark.parametrize("kind, keep", [("income", lambda a: a > 0), ("expense", lambda a: a < 0)])
def test_the_type_filter(visit, kind, keep):
    mine = _booked_to(OWN_COMMITTEE)
    answer = visit("vp").get(PAGE, params={"semester": "All", "type": kind})
    assert _metrics(answer.text)[2] == f"{int(mine['amount'].map(keep).sum()):,}"
    assert f'<option value="{kind}" selected>' in answer.text


def test_search_reads_the_tidy_name_and_the_bank_text(visit):
    mine = _booked_to(OWN_COMMITTEE)
    name = tidy(mine["details"].iloc[0])
    wanted = int((mine["details"].map(tidy).str.contains(name, case=False, regex=False)
                  | mine["details"].str.contains(name, case=False, regex=False)).sum())
    browser = visit("vp")
    answer = browser.get(PAGE, params={"semester": "All", "q": name.upper()})
    assert _metrics(answer.text)[2] == f"{wanted:,}" and wanted >= 1
    assert f"{wanted:,} of {len(mine):,} transactions match." in answer.text
    nothing = browser.get(PAGE, params={"semester": "All", "q": "no such merchant (.*"})
    assert nothing.status_code == 200 and "Nothing matches these filters" in nothing.text
    assert _metrics(nothing.text) == ["$0.00", "$0.00", "0"]


def test_bank_text_shows_the_description_as_the_bank_wrote_it(visit):
    newest = _booked_to(OWN_COMMITTEE)["details"].iloc[0]
    browser = visit("vp")
    plain = _table_rows(browser.get(PAGE, params={"semester": "All"}).text)[0]
    raw = _table_rows(browser.get(PAGE, params={"semester": "All", "raw": "1"}).text)[0]
    assert f">{html.escape(tidy(newest))}</td>" in plain
    assert f">{html.escape(str(newest))}</td>" in raw
    table = _csv(browser.get(DOWNLOAD, params={"semester": "All", "raw": "1"}))
    assert table["Details"].iloc[0] == str(newest)


def test_sorting_by_amount_and_the_download_follows_it(visit):
    mine = _booked_to(OWN_COMMITTEE)
    browser = visit("vp")
    answer = browser.get(PAGE, params={"semester": "All", "sort": "amount"})
    first = _table_rows(answer.text)[0]
    assert f'data-label="Amount">{format_currency(float(mine["amount"].min()))}<'.replace("$-", "-$") in first.replace("$-", "-$")
    table = _csv(browser.get(DOWNLOAD, params={"semester": "All", "sort": "-amount"}))
    assert float(table["Amount"].iloc[0]) == float(mine["amount"].max())
    assert 'name="sort" form="mine-pick" value="amount"' in answer.text


def test_choices_the_page_does_not_offer_fall_back_to_its_own(visit):
    browser = visit("vp")
    usual = browser.get(PAGE)
    odd = browser.get(PAGE, params={"semester": "Winter 1999", "type": "sideways", "sort": "drop table", "page": "-4", "raw": "yes"})
    assert odd.status_code == 200
    assert _metrics(odd.text) == _metrics(usual.text)
    assert _table_rows(odd.text) == _table_rows(usual.text)


def test_long_lists_come_a_page_at_a_time(visit, monkeypatch):
    monkeypatch.setattr(page_module, "PAGE_SIZE", 10)
    mine = _booked_to(OWN_COMMITTEE)
    pages = (len(mine) - 1) // 10 + 1
    browser = visit("vp")
    first = browser.get(PAGE, params={"semester": "All"})
    assert len(_table_rows(first.text)) == 10
    assert f"Page 1 of {pages}" in first.text
    assert 'href="/committee/transactions?semester=All&amp;page=2"' in first.text
    last = browser.get(PAGE, params={"semester": "All", "page": "9999"})
    assert f"Page {pages} of {pages}" in last.text
    assert len(_table_rows(last.text)) == len(mine) - 10 * (pages - 1)
    # The figures and the download are of the whole list, not the page.
    assert _metrics(last.text)[2] == f"{len(mine):,}"
    assert len(_csv(browser.get(DOWNLOAD, params={"semester": "All", "page": "2"}))) == len(mine)


def test_the_download_link_carries_the_filters(visit):
    answer = visit("vp").get(PAGE, params={"semester": "All", "type": "expense", "q": "hana", "raw": "1"})
    assert 'href="/committee/transactions/download.csv?semester=All&amp;type=expense&amp;q=hana&amp;raw=1"' in answer.text


# --- "This isn't ours": flagging a charge --------------------------------------------------


def test_each_charge_has_a_link_that_opens_the_flag_form_on_it(visit):
    charge = _a_charge()
    browser = visit("vp")
    answer = browser.get(PAGE, params={"semester": "All"})
    assert f'href="/committee/transactions?semester=All&amp;flag={charge}#flag"' in answer.text
    assert '<details class="payfold flagbox" id="flag" >' in answer.text
    opened = browser.get(PAGE, params={"semester": "All", "flag": charge})
    assert '<details class="payfold flagbox" id="flag" open>' in opened.text
    assert f'<option value="{charge}" selected>' in opened.text
    assert '<input type="hidden" name="back" value="/committee/transactions?semester=All">' in opened.text


def test_a_flag_is_stored_for_the_treasurer_and_changes_no_booking(visit, fresh_sample):
    charge = _a_charge()
    audit_before = len(repo.load_audit(5000))
    browser = visit("vp")
    answer = _post(browser, charge, back=PAGE + "?semester=All")
    assert (answer.status_code, answer.headers["location"]) == (303, PAGE + "?semester=All#flag")

    flags = _flags()
    assert len(flags) == 1
    stored = flags.iloc[0]
    assert (int(stored["transaction_id"]), stored["status"], stored["flagged_by"], stored["note"]) == (charge, "open", VP, NOTE)
    row = repo.load_bundle().transactions.set_index("transactionid").loc[charge]
    assert int(row["budget_category"]) == OWN_COMMITTEE
    log = repo.load_audit(5000)
    assert len(log) == audit_before + 1
    entry = log[log["action"] == "flag"].iloc[0]
    assert (int(entry["transaction_id"]), entry["actor"]) == (charge, VP)

    after = browser.get(answer.headers["location"])
    assert "Flagged. The treasurer will see it in their review queue." in after.text
    assert "Your flagged charges" in after.text and html.escape(NOTE) in after.text
    mine = next(r for r in _table_rows(after.text) if f"flag={charge}#" not in r and "With the treasurer" in r)
    assert "Flag it" not in mine
    assert f'<option value="{charge}"' not in after.text
    # And it is in the treasurer's queue.
    queue = _switch(visit, "treasurer").get("/transactions/review", params={"view": "disputes"})
    assert html.escape(NOTE) in queue.text


def test_flagging_the_same_charge_twice_keeps_one_flag(visit, fresh_sample):
    charge = _a_charge()
    browser = visit("vp")
    assert _post(browser, charge).status_code == 303
    again = _post(browser, charge, note="Flagging the same charge a second time.")
    assert again.status_code == 303
    assert "already flagged and waiting for the treasurer" in browser.get(again.headers["location"]).text
    flags = _flags()
    assert len(flags) == 1 and flags.iloc[0]["note"] == NOTE


@pytest.mark.parametrize("note, says", [
    ("", "at least 5 characters"),
    ("   no  ", "at least 5 characters"),
    ("x" * 501, "500"),
])
def test_a_note_that_will_not_do_is_refused_and_kept(visit, note, says):
    charge = _a_charge(which=3)
    answer = _post(visit("vp"), charge, note=note, back=PAGE + "?semester=All&type=expense")
    assert answer.status_code == 422
    assert "Not flagged" in answer.text and says in answer.text
    assert len(_flags()) == 0
    # The page comes back as it was filtered, open at the form, with what was typed.
    assert '<details class="payfold flagbox" id="flag" open>' in answer.text
    assert f'<option value="{charge}" selected>' in answer.text
    assert f">{html.escape(note)}</textarea>" in answer.text
    assert '<option value="expense" selected>' in answer.text


@pytest.mark.parametrize("charge", ["", "abc", "12.5", "-3", "1" * 13, "٣"])
def test_a_charge_that_is_not_a_number_is_refused(visit, charge):
    answer = _post(visit("vp"), charge)
    assert answer.status_code == 422 and "Choose which charge you mean." in answer.text
    assert len(_flags()) == 0


def test_a_vp_cannot_flag_another_committees_charge(visit):
    answer = _post(visit("vp"), _a_charge(OTHER_COMMITTEE))
    assert answer.status_code == 403
    assert "not booked to your committee" in answer.text
    assert len(_flags()) == 0


def test_a_charge_that_does_not_exist_is_refused_the_same_way(visit):
    answer = _post(visit("vp"), 99_999_999)
    assert answer.status_code == 403 and "not booked to your committee" in answer.text
    assert len(_flags()) == 0


def test_with_the_route_check_gone_the_backend_still_refuses_another_committees_charge(visit, monkeypatch):
    monkeypatch.setattr(page_module, "_is_mine", lambda mine, charge: True)
    answer = _post(visit("vp"), _a_charge(OTHER_COMMITTEE))
    assert answer.status_code == 403
    assert "That charge is not booked to your committee, so you cannot flag it." in answer.text
    assert len(_flags()) == 0


def test_naming_another_committee_on_the_flag_address_is_refused(visit):
    answer = visit("vp").post(FLAG, params={"committee": OTHER_COMMITTEE}, data={"charge": str(_a_charge(OTHER_COMMITTEE)), "note": NOTE})
    assert answer.status_code == 403 and "another committee" in answer.text
    assert len(_flags()) == 0


@pytest.mark.parametrize("headers", [{"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}])
def test_a_flag_sent_from_another_site_is_refused(visit, headers):
    answer = visit("vp").post(FLAG, data={"charge": str(_a_charge()), "note": NOTE}, headers=headers)
    assert answer.status_code == 403
    assert len(_flags()) == 0


def test_a_form_with_too_many_fields_is_refused(visit):
    fields = {"charge": str(_a_charge()), "note": NOTE} | {f"extra{n}": "x" for n in range(8)}
    answer = visit("vp").post(FLAG, data=fields)
    assert answer.status_code == 400 and "Nothing was flagged." in answer.text
    assert len(_flags()) == 0


def test_a_flag_that_fails_to_save_says_so_and_keeps_the_note(visit, monkeypatch):
    monkeypatch.setattr(repo, "create_flag", lambda *a, **k: UpdateResult(error="The database did not answer."))
    charge = _a_charge()
    answer = _post(visit("vp"), charge)
    assert answer.status_code == 502
    assert "Not flagged" in answer.text and "The database did not answer." in answer.text
    assert f">{html.escape(NOTE)}</textarea>" in answer.text and f'<option value="{charge}" selected>' in answer.text


@pytest.mark.parametrize("back", ["https://elsewhere.example/x", "//elsewhere.example", "/committee/transactions/../../settings",
                                  "/treasury", "/committee/transactions?x=//y", "/committee/transactions\\@elsewhere.example"])
def test_after_a_flag_it_returns_only_to_this_page(visit, fresh_sample, back):
    answer = _post(visit("vp"), _a_charge(), back=back)
    assert (answer.status_code, answer.headers["location"]) == (303, PAGE + "#flag")


def test_a_deployment_that_cannot_store_flags_says_to_tell_the_treasurer(visit, monkeypatch):
    def missing(*_a, **_k):
        raise RuntimeError("no such table: transaction_flags")

    monkeypatch.setattr(repo, "load_flags", missing)
    browser = visit("vp")
    answer = browser.get(PAGE)
    assert answer.status_code == 200
    assert "tell the treasurer" in answer.text
    assert 'id="flag"' not in answer.text and "Flag it" not in answer.text
    assert browser.get(DOWNLOAD).status_code == 200


def test_a_charge_the_treasurer_has_answered_can_be_flagged_again(visit, fresh_sample):
    charge = _a_charge()
    browser = visit("vp")
    _post(browser, charge)
    flag_id = int(_flags().iloc[0]["flag_id"])
    kept = _switch(visit, "treasurer").post("/transactions/review/flags", data={f"verdict-{flag_id}": "keep", f"reply-{flag_id}": "It is yours: the receipt names your chair."})
    assert kept.status_code == 303
    page = _switch(visit, "vp").get(PAGE, params={"semester": "All"})
    assert "Treasurer kept it as booked" in page.text and "It is yours: the receipt names your chair." in page.text
    assert f'<option value="{charge}"' in page.text
    assert _post(visit("vp"), charge, note="Asking once more, with the receipt this time.").status_code == 303
    assert sorted(_flags()["status"]) == ["dismissed", "open"]
