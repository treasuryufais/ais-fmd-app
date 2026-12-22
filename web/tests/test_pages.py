"""The pages that exist so far: Transactions and the shell around them."""

from __future__ import annotations

import re

import pytest


def _matching(fragment: str) -> int:
    """The number in "654 of 967 transactions match."."""
    return int(re.search(r"([\d,]+) of [\d,]+ transactions match", fragment).group(1).replace(",", ""))


def test_transactions_lists_the_sample_ledger(visit):
    page = visit("treasurer").get("/transactions")
    assert page.status_code == 200
    assert "<h1>Transactions</h1>" in page.text
    assert "transactions match." in page.text and "<table" in page.text
    # The hub's three views, the current one marked.
    assert 'href="/transactions/import"' in page.text and 'href="/transactions/review"' in page.text
    assert '<a href="/transactions" aria-current="page">All transactions</a>' in page.text


def test_only_someone_who_can_save_gets_the_edit_controls(visit):
    writer = visit("treasurer").get("/transactions").text
    assert 'name="committee-' in writer and 'id="saveform"' in writer and 'id="save"' in writer
    for reader in ("member", "president"):
        page = visit(reader).get("/transactions").text
        assert "<table" in page
        assert 'name="committee-' not in page and 'name="purpose-' not in page and 'name="confirm-' not in page
        assert 'id="saveform"' not in page and 'id="save"' not in page


def test_a_member_sees_no_view_switcher_on_transactions(visit):
    page = visit("member").get("/transactions").text
    assert 'class="subtabs"' not in page and "/transactions/import" not in page


def test_filters_narrow_the_table_and_stay_in_the_address(visit):
    browser = visit("treasurer")
    everything = browser.get("/transactions/table", params={"semester": "All"})
    income = browser.get("/transactions/table", params={"semester": "All", "kind": "in"})
    assert everything.headers["HX-Push-Url"] == "/transactions?semester=All"
    assert income.headers["HX-Push-Url"] == "/transactions?semester=All&kind=in"
    assert "<html" not in income.text
    assert _matching(income.text) < _matching(everything.text)
    nothing = browser.get("/transactions/table", params={"q": "no merchant is called this"})
    assert "Nothing matches these filters" in nothing.text


def test_the_list_opens_on_the_latest_term_with_transactions_in_it(visit, monkeypatch):
    """A term set up ahead of time has nothing in it yet; the page does not open there (Streamlit's does)."""
    import dataclasses

    import data

    real = data.snapshot()
    latest = real.semesters[-1]
    ahead = dataclasses.replace(real, semesters=[*real.semesters, "Spring 2099"])
    monkeypatch.setattr(data, "snapshot", lambda max_age=120: ahead)
    assert data.usual_semester(ahead) == latest
    page = visit("treasurer").get("/transactions").text
    assert f"<option selected>{latest}</option>" in page and "<option >Spring 2099</option>" in page
    assert "Nothing matches these filters" not in page
    # Asked for by name, the empty term still shows, empty.
    assert "Nothing matches these filters" in visit("treasurer").get("/transactions", params={"semester": "Spring 2099"}).text
    assert data.usual_semester(dataclasses.replace(real, semesters=[])) == "All"
    assert data.usual_semester(dataclasses.replace(real, transactions=real.transactions.iloc[0:0])) == latest


def test_a_nonsense_filter_falls_back_instead_of_failing(visit):
    assert visit("treasurer").get("/transactions", params={"status": "??", "kind": "sideways", "page": "x"}).status_code == 200


def test_no_page_is_still_waiting_to_be_moved():
    """Every page and hub view has its own module now; the stand-in for unmoved ones serves nothing."""
    import nav
    from routes import pending

    assert all(tab.built for page in nav.PAGES + nav.VP_ONLY for tab in page.tabs)
    assert pending.router.routes == []


def test_the_profile_menu_holds_the_admin_pages_for_those_who_have_them(visit):
    # Settings opens on Officer Access, its first view. The President has only the Audit Log there.
    treasurer = visit("treasurer").get("/transactions").text
    assert 'href="/settings"' in treasurer and 'href="/reconciliation"' in treasurer
    president = visit("president").get("/transactions").text
    assert 'href="/settings/audit"' in president and 'href="/settings"' not in president
    member = visit("member").get("/transactions").text
    assert 'href="/reconciliation"' in member and 'href="/settings' not in member


def test_static_files_are_served_from_the_site_itself(client):
    assert client.get("/static/fmd.css").status_code == 200
    assert "htmx" in client.get("/static/htmx.min.js").text
    page = client.get("/transactions").text
    assert "/static/htmx.min.js" in page and "cdn.jsdelivr.net" not in page


def test_reseeding_the_sample_data_keeps_the_site_working(client):
    assert client.post("/profile/reseed", headers={"Referer": "http://localhost/transactions"}).headers["location"] == "/transactions"
    assert "<table" in client.get("/transactions").text


# --- Transactions: order, totals, and what a reader is told -------------------------------


def _cells(fragment: str, label: str) -> list[str]:
    return [cell.strip() for cell in re.findall(rf'<td[^>]*data-label="{label}"[^>]*>([^<]*)<', fragment.split("<tfoot>")[0])]


def _amounts(fragment: str) -> list[float]:
    return [float(cell.replace("$", "").replace(",", "")) for cell in _cells(fragment, "Amount")]


def test_the_list_opens_newest_first_and_says_so(visit):
    table = visit("member").get("/transactions/table").text
    dates = _cells(table, "Date")
    assert dates == sorted(dates, reverse=True) and len(dates) > 20
    assert re.search(r'<th scope="col" aria-sort="descending">\s*<a class="sort" href="/transactions\?semester=Fall\+2026&amp;sort=date"', table)


def test_any_column_heading_reorders_every_matching_row_not_just_the_page(visit):
    browser = visit("member")
    largest = browser.get("/transactions/table", params={"semester": "All", "sort": "-amount"})
    smallest = browser.get("/transactions/table", params={"semester": "All", "sort": "amount"})
    assert _amounts(largest.text) == sorted(_amounts(largest.text), reverse=True)
    assert _amounts(smallest.text) == sorted(_amounts(smallest.text))
    assert min(_amounts(largest.text)) >= max(_amounts(smallest.text))     # page 1 of each end, not one page shuffled
    assert largest.headers["HX-Push-Url"] == "/transactions?semester=All&sort=-amount"
    second = browser.get("/transactions/table", params={"semester": "All", "sort": "-amount", "page": "2"})
    assert max(_amounts(second.text)) <= min(_amounts(largest.text))
    assert second.headers["HX-Push-Url"] == "/transactions?semester=All&sort=-amount&page=2"


def test_names_sort_without_regard_to_case_and_blanks_go_last(visit):
    browser = visit("member")
    details = _cells(browser.get("/transactions/table", params={"sort": "details"}).text, "Details")
    assert details == sorted(details, key=str.casefold)
    for way in ("purpose", "-purpose"):
        purposes = _cells(browser.get("/transactions/table", params={"sort": way}).text, "Purpose")
        filled = [p for p in purposes if p != "—"]
        assert purposes[: len(filled)] == filled and "—" in purposes, "a blank purpose belongs at the end"
        assert filled == sorted(filled, key=str.casefold, reverse=way.startswith("-"))


def test_the_order_travels_with_the_filters_and_a_nonsense_one_is_dropped(visit):
    browser = visit("treasurer")
    table = browser.get("/transactions/table", params={"sort": "-amount", "kind": "out"}).text
    assert '<input type="hidden" name="sort" form="filters" value="-amount">' in table
    assert "kind=out&amp;sort=amount" in table                 # the Amount heading now points the other way
    assert "kind=out&amp;sort=-date" not in table              # newest first is the page's own order: left out
    for nonsense in ("event", "--amount", "amount;drop", "<b>"):
        answer = browser.get("/transactions/table", params={"sort": nonsense})
        assert answer.status_code == 200 and '<input type="hidden" name="sort" form="filters" value="">' in answer.text
        assert "sort=" not in answer.headers["HX-Push-Url"]


def test_the_total_row_is_the_sum_of_everything_that_matches(visit):
    browser = visit("member")
    table = browser.get("/transactions/table").text            # one page: every matching row is on it
    assert "Page 1 of" not in table
    foot = table.split("<tfoot>")[1]
    net, money_in, money_out = [float((sign + value).replace(",", "")) for sign, value in re.findall(r"(-?)\$([\d,]+\.\d\d)", foot)]
    amounts = _amounts(table)
    assert sum(amounts) == pytest.approx(net, abs=0.01)
    assert sum(a for a in amounts if a > 0) == pytest.approx(money_in, abs=0.01)
    assert sum(a for a in amounts if a < 0) == pytest.approx(money_out, abs=0.01)
    # Across several pages it still covers every matching row, and says so.
    everything = browser.get("/transactions/table", params={"semester": "All"}).text
    assert "that match, not only this page" in everything.split("<tfoot>")[1]


def test_a_reader_is_told_the_page_is_read_only(visit):
    member = visit("member").get("/transactions").text
    assert "Read-only. Treasurer access is required to make changes." in member
    assert "You are signed in as President" not in member
    president = visit("president").get("/transactions").text
    assert "You are signed in as President: this page is read-only for you." in president
    assert "Read-only. Treasurer access is required to make changes." in president
    treasurer = visit("treasurer").get("/transactions").text
    assert "Read-only." not in treasurer and "You are signed in as President" not in treasurer


def test_a_blank_committee_or_purpose_reads_as_a_dash(visit):
    table = visit("member").get("/transactions/table", params={"status": "needs"}).text
    rows = list(zip(_cells(table, "Committee"), _cells(table, "Purpose")))
    assert rows and all("—" in row for row in rows)


@pytest.mark.parametrize("filters", [{}, {"semester": "All"}, {"status": "needs"}, {"semester": "All", "kind": "in", "q": "zelle"}])
def test_the_list_holds_the_rows_the_streamlit_page_would_in_its_order(visit, filters):
    # The Streamlit page's own steps (views/Transactions.py), on the shared loaders.
    from ais_fmd.data import repositories as repo
    from ais_fmd.domain.details import tidy
    from ais_fmd.domain.terms import attach_semester, ordered_semesters

    visit("member")                                             # the sample database is in place
    bundle = repo.load_bundle()
    view = attach_semester(bundle.transactions, bundle.terms)
    semester = filters.get("semester", ordered_semesters(bundle.terms)[-1])
    if semester != "All":
        view = view[view["Semester"] == semester]
    if filters.get("status") == "needs":
        view = view[view["budget_category"].isna() | view["purpose"].isna()]
    if filters.get("kind") == "in":
        view = view[view["amount"] > 0]
    if filters.get("q"):
        wanted = filters["q"]
        view = view[view["details"].str.contains(wanted, case=False, na=False, regex=False)
                    | view["details"].map(tidy).str.contains(wanted, case=False, na=False, regex=False)]
    view = view.sort_values("transaction_date", ascending=False).reset_index(drop=True)

    import data

    ours = data.query(**filters)
    assert ours["total"] == len(view)
    assert [row["id"] for row in ours["rows"]] == [int(i) for i in view["transactionid"].head(200)]


def test_the_radio_pill_style_does_not_reach_the_filter_forms():
    """`form.pick` is a filter form on five pages; a bare `.pick input` rule once hid the Audit Log's search box."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "static" / "fmd.css").read_text()
    for line in css.splitlines():
        if line.startswith(".pick input") or line.startswith(".pick span"):
            raise AssertionError(f"scope this to label.pick: {line[:60]}")
