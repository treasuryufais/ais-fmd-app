"""Treasury: who gets it, the Budgets figures and their save, the terms table, and the exports."""

from __future__ import annotations

import html
import io
import re

import pandas as pd
import pytest

import data
import treasury
from ais_fmd.config.categories import BUDGETED_COMMITTEE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult

PAGE = "/treasury"
TERMS = "/treasury/terms"
TREASURER = "treasurer@example.test"
TERM = "FA26"


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture
def fresh_sample():
    """For a test that really writes: the sample data is put back afterwards."""
    yield
    data.reseed()


@pytest.fixture
def never_written(monkeypatch):
    calls: list[tuple] = []

    def upsert(term_id, allocations, actor):
        calls.append((term_id, dict(allocations), actor))
        return UpdateResult(updated=1, unchanged=len(allocations) - 1)

    monkeypatch.setattr(repo, "upsert_budgets", upsert)
    return calls


def _stored(term: str = TERM) -> dict[int, float]:
    budgets = repo.load_budgets()
    scoped = budgets[budgets["termid"] == term]
    return {int(c): float(a) for c, a in zip(scoped["committeeid"], scoped["budget_amount"])}


def _form(term: str = TERM, **changes: str) -> dict[str, str]:
    stored = _stored(term)
    fields = {"term": term, "buffer": "0"} | {f"budget-{cid}": f"{stored.get(cid, 0.0):.2f}" for cid in BUDGETED_COMMITTEE_IDS}
    return fields | {name.replace("_", "-"): value for name, value in changes.items()}


def _text(body: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body)))


def _values(body: str) -> dict[int, str]:
    return {int(cid): value for cid, value in re.findall(r'name="budget-(\d+)" value="([^"]*)"', body)}


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp"])
def test_a_member_and_a_vp_are_refused_everything(visit, never_written, person):
    browser = visit(person)
    for route in (PAGE, PAGE + "/terms", PAGE + "/export", PAGE + "/export/transactions.csv", PAGE + "/export/audit_log.csv"):
        assert browser.get(route).status_code == 403, route
    assert browser.post(PAGE + "/budgets", data=_form()).status_code == 403 and never_written == []


def test_the_president_reads_everything_and_saves_nothing(visit, never_written):
    browser = visit("president")
    body = browser.get(PAGE).text
    assert "this page is read-only for you" in body and 'action="/treasury/budgets"' not in body and "Save budgets" not in body
    assert body.count(" disabled") >= len(BUDGETED_COMMITTEE_IDS) and _values(body) == _values(visit("treasurer").get(PAGE).text)
    visit("president")
    assert browser.get(PAGE + "/terms").status_code == 200 and browser.get(PAGE + "/export").status_code == 200
    assert browser.get(PAGE + "/export/transactions.csv").status_code == 200
    assert browser.post(PAGE + "/budgets", data=_form()).status_code == 403 and never_written == []


def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president(visit):
    import app as site
    import identity as who

    before = _stored()
    site.app.dependency_overrides[who.writer] = who.current
    try:
        answer = visit("president").post(PAGE + "/budgets", data=_form(budget_9="1.00"))
        assert answer.status_code == 502 and "Could not save budgets" in answer.text and "read-only" in answer.text
    finally:
        site.app.dependency_overrides.clear()
    data.forget()
    assert _stored() == before


def test_a_post_from_another_site_is_refused(visit, never_written):
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert visit("treasurer").post(PAGE + "/budgets", data=_form(), headers=headers).status_code == 403
    assert never_written == []


# --- Budgets -----------------------------------------------------------------------------


def test_budgets_opens_on_the_newest_term_with_what_is_stored(visit):
    body = visit("treasurer").get(PAGE).text
    terms = repo.load_terms()
    newest = treasury.term_ids(terms)[0]
    assert re.search(rf'<option value="{newest}" selected>', body)
    stored = _stored(newest)
    assert _values(body) == {cid: f"{stored.get(cid, 0.0):.2f}" for cid in BUDGETED_COMMITTEE_IDS}
    text = _text(body)
    assert f"Total budgeted ${sum(stored.get(c, 0.0) for c in BUDGETED_COMMITTEE_IDS):,.2f}" in text
    for cid in BUDGETED_COMMITTEE_IDS:
        assert committee_name(cid) in text
    assert "Spent $" in text and "last term $" in text and "Save budgets" in text


def test_the_term_asked_for_is_shown_and_an_unknown_one_falls_back(visit):
    browser = visit("treasurer")
    older = treasury.term_ids(repo.load_terms())[-1]
    body = browser.get(f"{PAGE}?term={older}").text
    assert re.search(rf'<option value="{older}" selected>', body) and "last term $" not in body, "the first term has none before it"
    assert _text(body).count("Last term $0.00") == 1
    newest = treasury.term_ids(repo.load_terms())[0]
    assert re.search(rf'<option value="{newest}" selected>', browser.get(f"{PAGE}?term=ZZ99").text)


def test_saving_sends_every_committees_amount_under_the_writers_name(visit, never_written):
    browser = visit("treasurer")
    answer = browser.post(PAGE + "/budgets", data=_form(budget_9="$1,250.5", budget_8="999", extra="1"))
    assert answer.status_code == 303 and answer.headers["location"] == f"{PAGE}?term={TERM}"
    (term, sent, actor), = never_written
    assert (term, actor) == (TERM, TREASURER) and set(sent) == set(BUDGETED_COMMITTEE_IDS), "a retired line is never sent"
    assert sent[9] == 1250.5 and sent[5] == _stored()[5]
    body = browser.get(f"{PAGE}?term={TERM}").text
    assert f"Saved. 1 allocation(s) changed, {len(BUDGETED_COMMITTEE_IDS) - 1} already matched." in body
    assert "Saved." not in browser.get(PAGE).text, "said once"


@pytest.mark.parametrize("typed, said", [
    ("-1", "A budget cannot be less than zero."),
    ("lots", "Enter an amount in dollars"),
    ("", "Enter an amount in dollars"),
    ("NaN", "Enter an amount in dollars"),
    ("Infinity", "Enter an amount in dollars"),
    ("10.005", "Use at most two decimal places."),
    ("99999999", "That is more than $1,000,000."),
    ("12 34", "Enter an amount in dollars"),
    ("=1+1", "Enter an amount in dollars"),
])
def test_an_amount_that_is_not_one_saves_nothing(visit, never_written, typed, said):
    answer = visit("treasurer").post(PAGE + "/budgets", data=_form(budget_5=typed, budget_9="1234.00"))
    assert answer.status_code == 422 and "Not saved" in answer.text and said in _text(answer.text)
    assert never_written == []
    kept = _values(answer.text)
    assert kept[5] == typed and kept[9] == "1234.00", "what was typed comes back, right and wrong"
    assert 'aria-invalid="true"' in answer.text


def test_a_committee_left_out_is_a_problem_never_a_zero(visit, never_written):
    fields = _form()
    del fields["budget-7"]
    answer = visit("treasurer").post(PAGE + "/budgets", data=fields)
    assert answer.status_code == 422 and "This amount was not sent." in answer.text and never_written == []


@pytest.mark.parametrize("term", ["", "ZZ99", "FA26 ", "fa26", "'; drop table terms; --"])
def test_a_term_the_site_does_not_have_is_refused(visit, never_written, term):
    answer = visit("treasurer").post(PAGE + "/budgets", data=_form() | {"term": term})
    assert answer.status_code == (303 if term.strip() == TERM else 422)
    assert (never_written == []) == (term.strip() != TERM)


def test_too_many_fields_is_refused(visit, never_written):
    answer = visit("treasurer").post(PAGE + "/budgets", data=_form() | {f"x{i}": "1" for i in range(20)})
    assert answer.status_code == 400 and never_written == []


def test_a_save_that_fails_says_so_and_keeps_what_was_typed(visit, monkeypatch):
    monkeypatch.setattr(repo, "upsert_budgets", lambda *a: UpdateResult(error="OperationalError: database is locked"))
    answer = visit("treasurer").post(PAGE + "/budgets", data=_form(budget_9="1234.00"))
    assert answer.status_code == 502 and "Could not save budgets" in answer.text and "database is locked" in answer.text
    assert _values(answer.text)[9] == "1234.00"


def test_a_real_save_changes_one_allocation_and_audits_it(visit, fresh_sample):
    browser = visit("treasurer")
    before = _stored()
    assert browser.post(PAGE + "/budgets", data=_form(budget_9="1000")).status_code == 303
    after = _stored()
    assert after[9] == 1000.0 and {c: a for c, a in after.items() if c != 9} == {c: a for c, a in before.items() if c != 9}
    entry = repo.load_audit(5).iloc[0]
    assert (entry["action"], entry["actor"], entry["field"]) == ("budget", TREASURER, f"{TERM}/committee 9")
    assert float(entry["old_value"]) == before[9] and float(entry["new_value"]) == 1000.0
    text = _text(browser.get(f"{PAGE}?term={TERM}").text)
    assert "Saved. 1 allocation(s) changed, 6 already matched." in text
    assert f"Total budgeted ${sum(after[c] for c in BUDGETED_COMMITTEE_IDS):,.2f}" in text
    # The same figures sent again change nothing.
    assert browser.post(PAGE + "/budgets", data=_form()).status_code == 303
    assert "Saved. 0 allocation(s) changed, 7 already matched." in browser.get(PAGE).text


# --- What the VPs asked for --------------------------------------------------------------

NEXT, NEXT_TERM, MEMBERSHIP = "Spring 2027", "SP27", 5
VP = "membership@example.test"
WHY = "Two more socials than last spring & a <b>bigger</b> end-of-term dinner."


def _asked(body: str) -> str:
    """The requests card, as text."""
    found = re.search(r'<section class="card asked".*?</section>', body, re.S)
    return _text(found.group(0)) if found else ""


def test_with_no_requests_budgets_says_so_and_home_lists_none(visit):
    browser = visit("treasurer")
    page = browser.get(PAGE).text
    assert "No committee has sent a budget request for Fall 2026." in page and 'class="card asked"' not in page
    assert "budget request" not in browser.get("/").text


def _switch(visit, person: str):
    """Someone else at the same browser. A page that answered the last person leaves their session behind."""
    visit(person).cookies.clear()
    return visit(person)


def test_a_vps_request_reaches_the_treasurer_with_its_reason_until_it_is_answered(visit, fresh_sample):
    sent = _switch(visit, "vp").post("/committee/plan/request", data={"amount": "4400", "reason": WHY})
    assert sent.status_code == 303
    data.forget()

    # A VP asks for next semester before its term exists. The request is counted, not lost.
    browser = _switch(visit, "treasurer")
    page = browser.get(PAGE).text
    assert f"1 budget request for {NEXT} ({committee_name(MEMBERSHIP)}), which has no term yet." in _text(page)
    assert 'class="card asked"' not in page
    home = browser.get("/").text
    assert re.match(rf"\s*\d+\s+request_quote\s+1 budget request for {NEXT}", _text(home).split("Needs you", 1)[1]), "first on Home"
    assert 'href="/treasury"' in home

    # Once the term is added, it sits beside the boxes that answer it, on that term and no other.
    added = browser.post(f"{TERMS}/add", data={"id": NEXT_TERM, "semester": NEXT, "start": "2027-01-04", "end": "2027-04-30"})
    assert added.status_code == 303
    page = browser.get(f"{PAGE}?term={NEXT_TERM}").text
    card = _asked(page)
    assert "What committees asked for 1" in card and f"for {NEXT}, $4,400.00 in all" in card
    assert f"{committee_name(MEMBERSHIP)} $4,400.00 Not set yet {WHY}" in card and VP in card
    assert html.escape(WHY) in page and "<b>bigger</b>" not in page          # the VP's words are text, never markup
    assert re.search(rf'id="note-{MEMBERSHIP}">[^<]*· asked for \$4,400\.00<', page)
    assert "which has no term yet" not in page
    assert 'class="card asked"' not in browser.get(f"{PAGE}?term={TERM}").text
    assert f'href="/treasury?term={NEXT_TERM}"' in browser.get("/").text

    # The President reads it and is handed no chore; a VP is refused the page as before.
    president = _switch(visit, "president")
    assert WHY in _asked(president.get(f"{PAGE}?term={NEXT_TERM}").text)
    assert "budget request" not in president.get("/").text
    assert _switch(visit, "vp").get(f"{PAGE}?term={NEXT_TERM}").status_code == 403

    # Setting that committee's budget is the answer: the card says how it compares, and Home lets go of it.
    browser = _switch(visit, "treasurer")
    assert browser.post(PAGE + "/budgets", data=_form(NEXT_TERM, **{f"budget_{MEMBERSHIP}": "4000"})).status_code == 303
    card = _asked(browser.get(f"{PAGE}?term={NEXT_TERM}").text)
    assert f"{committee_name(MEMBERSHIP)} $4,400.00 $4,000.00 $400.00 less than asked" in card and "Not set yet" not in card
    assert "budget request" not in browser.get("/").text


def test_requests_that_cannot_be_read_never_stop_budgeting(visit, monkeypatch):
    def missing(*_a, **_k):
        raise RuntimeError("relation budget_requests does not exist")

    monkeypatch.setattr(repo, "load_budget_requests", missing)
    browser = visit("treasurer")
    page = browser.get(PAGE)
    assert page.status_code == 200 and "Allocations by committee" in page.text
    assert "budget request" not in page.text and browser.get("/").status_code == 200


# --- Terms and Export --------------------------------------------------------------------


def test_the_terms_view_lists_every_term_newest_first(visit):
    body = visit("treasurer").get(TERMS).text
    ids = re.findall(r'<th scope="row"><a href="/treasury/terms\?term=(\w+)#settings"', body)
    assert ids == treasury.term_ids(repo.load_terms())
    text = _text(body)
    assert "Term ID Semester Start End Status Dues rates Rates confirmed" in text and "Fall 2026 2026-08-15 2026-12-18 open" in text


def test_export_lists_the_six_tables_with_their_sizes(visit):
    text = _text(visit("treasurer").get(PAGE + "/export").text)
    tables = treasury.exports()
    assert list(tables) == list(treasury.EXPORTS)
    for name, frame in tables.items():
        assert f"{name} ({len(frame):,})" in text


@pytest.mark.parametrize("name", treasury.EXPORTS)
def test_each_export_downloads_as_the_table_it_names(visit, name):
    answer = visit("treasurer").get(f"{PAGE}/export/{name}.csv")
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/csv")
    assert answer.headers["content-disposition"] == f'attachment; filename="{name}.csv"'
    assert answer.headers["cache-control"] == "no-store"
    frame = pd.read_csv(io.BytesIO(answer.content))
    expected = treasury.exports()[name]
    assert list(frame.columns) == [str(c) for c in expected.columns] and len(frame) == len(expected)


@pytest.mark.parametrize("name", ["members", "profiles", "secrets", "..%2Fapp", "transactions.csv"])
def test_nothing_else_can_be_exported(visit, name):
    assert visit("treasurer").get(f"{PAGE}/export/{name}.csv").status_code == 404


# --- Terms: who, and what the view shows -------------------------------------------------

TERM_POSTS = {
    "rates": {"term": TERM, "rates": "40.00"},
    "prices": {"term": TERM, "early": "40", "late": "55", "increase": "2026-09-01", "cutoff": ""},
    "goal": {"term": TERM, "goal": "5000"},
    "lock": {"term": TERM, "to": "closed"},
    "sponsors": {"semester": "Fall 2026"},
    "add": {"id": "SP27", "semester": "Spring 2027", "start": "2027-01-04", "end": "2027-04-30"},
}


@pytest.fixture
def terms_never_written(monkeypatch):
    calls: list[tuple] = []
    for name in ("set_term_dues_rates", "set_term_dues_schedule", "set_term_sponsorship_goal", "set_term_lock",
                 "set_transaction_sponsor_name", "insert_term"):
        monkeypatch.setattr(repo, name, lambda *a, _name=name: calls.append((_name, *a)) or UpdateResult(updated=1))
    return calls


def _term(term: str = TERM) -> dict:
    return treasury.settings(repo.load_terms(), term)


def _sponsor_ids(semester: str = "Fall 2026") -> list[int]:
    return [int(i) for i in treasury.payments(repo.load_terms(), semester)["transactionid"]]


def _card(body: str, part: str) -> str:
    """One section of the Terms view, by its id."""
    start = body.index(f'id="{part}"')
    return body[start: body.index("</section>", start)]


def _boxes(body: str, part: str) -> dict[str, str]:
    return dict(re.findall(r'name="([\w-]+)" value="([^"]*)"', _card(body, part)))


@pytest.mark.parametrize("person", ["member", "vp"])
@pytest.mark.parametrize("form", TERM_POSTS)
def test_a_member_and_a_vp_cannot_change_a_term(visit, terms_never_written, person, form):
    assert visit(person).post(f"{TERMS}/{form}", data=TERM_POSTS[form]).status_code == 403
    assert terms_never_written == []


@pytest.mark.parametrize("form", TERM_POSTS)
def test_the_president_cannot_change_a_term(visit, terms_never_written, form):
    assert visit("president").post(f"{TERMS}/{form}", data=TERM_POSTS[form]).status_code == 403
    assert terms_never_written == []


def test_the_president_reads_the_terms_view_with_nothing_to_send(visit):
    browser = visit("president")
    for address in (TERMS, f"{TERMS}?history=table"):
        body = browser.get(address).text
        assert "this page is read-only for you" in body and 'action="/treasury/terms/' not in body
        assert "Add a term" not in body and 'name="sponsor-' not in body
        assert "Dues rates for FA26" in body and f'name="rates" value="{_term()["rates"]}"' in body
    assert "Individual payments" in body and "DEPOSIT" in body, "the payments are read, not edited"


@pytest.mark.parametrize("form", TERM_POSTS)
def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president_on_terms(visit, form):
    import app as site
    import identity as who

    before = repo.load_terms().to_dict("records")
    fields = dict(TERM_POSTS[form])
    if form == "sponsors":
        fields[f"sponsor-{_sponsor_ids()[0]}"] = "Somebody"
    site.app.dependency_overrides[who.writer] = who.current
    try:
        answer = visit("president").post(f"{TERMS}/{form}", data=fields)
        assert answer.status_code == 502 and "read-only" in answer.text
    finally:
        site.app.dependency_overrides.clear()
    data.forget()
    assert repo.load_terms().to_dict("records") == before
    assert set(treasury.payments(repo.load_terms(), "Fall 2026")["Sponsor"]) == {""}


@pytest.mark.parametrize("form", TERM_POSTS)
def test_a_term_post_from_another_site_is_refused(visit, terms_never_written, form):
    answer = visit("treasurer").post(f"{TERMS}/{form}", data=TERM_POSTS[form], headers={"Origin": "https://elsewhere.example"})
    assert answer.status_code == 403 and terms_never_written == []


def test_the_terms_view_shows_what_is_stored_for_the_term_asked_for(visit):
    browser = visit("treasurer")
    body = browser.get(TERMS).text
    newest = treasury.term_ids(repo.load_terms())[0]
    assert f"Dues rates for {newest}" in body and re.search(rf'<option value="{newest}" selected>', body)
    body = browser.get(f"{TERMS}?term=SP25").text
    assert "Dues rates for SP25" in body and "Close or reopen SP25" in body
    assert _boxes(body, "rates")["rates"] == "35.00,52.50" and "checked" not in _card(body, "rates")
    assert _boxes(body, "prices") == {"term": "SP25", "early": "", "increase": "", "late": "", "cutoff": ""}
    assert _boxes(body, "goal") == {"term": "SP25", "goal": ""}
    assert _boxes(body, "lock") == {"term": "SP25", "to": "closed"} and "Close term" in _card(body, "lock")
    assert f"Dues rates for {newest}" in browser.get(f"{TERMS}?term=ZZ99").text, "an unknown term falls back"


def test_the_history_is_a_chart_until_the_table_is_asked_for(visit):
    browser = visit("treasurer")
    chart = browser.get(TERMS).text
    assert 'class="chart"' in chart and "cdn.plot.ly" in chart and "Individual payments" not in chart
    table = browser.get(f"{TERMS}?history=table").text
    assert 'class="chart"' not in table and "cdn.plot.ly" not in table
    text = _text(table)
    assert "Semester Goal Raised % of Goal Payments" in text
    frame = treasury.history(repo.load_terms())
    for row in treasury.history_rows(frame):
        assert f"{row['semester']} {row['goal']} {row['raised']} {row['percent']} {row['payments']}" in text
        if row["payments"]:
            assert f"{row['semester']} — {row['payments']} payment(s)" in text
    assert table.count('name="sponsor-') == int(frame["Payments"].sum())
    assert "<details class=\"payfold\" open" not in table
    assert "<details class=\"payfold\" open" in browser.get(f"{TERMS}?history=table&payments=Fall+2026").text
    assert 'class="chart"' in browser.get(f"{TERMS}?history=nonsense").text


@pytest.mark.parametrize("form", ["rates", "prices", "goal", "lock"])
@pytest.mark.parametrize("term", ["", "ZZ99", "fa26"])
def test_a_term_setting_for_a_term_the_site_does_not_have_is_refused(visit, terms_never_written, form, term):
    answer = visit("treasurer").post(f"{TERMS}/{form}", data=TERM_POSTS[form] | {"term": term})
    assert answer.status_code == 422 and terms_never_written == []


def test_too_many_fields_on_a_term_form_is_refused(visit, terms_never_written):
    answer = visit("treasurer").post(f"{TERMS}/goal", data=TERM_POSTS["goal"] | {f"x{i}": "1" for i in range(20)})
    assert answer.status_code == 400 and terms_never_written == []


# --- Terms: dues rates ---------------------------------------------------------------------


@pytest.mark.parametrize("typed, stored", [
    ("35.00,52.50", "35.00,52.50"), ("$52.5; 35", "35.00,52.50"), (" 40 ", "40.00"), ("35,35.00", "35.00"), ("", ""),
])
def test_rates_are_stored_in_order_under_the_writers_name(visit, terms_never_written, typed, stored):
    answer = visit("treasurer").post(f"{TERMS}/rates", data={"term": TERM, "rates": typed, "confirmed": "1"})
    assert answer.status_code == 303 and answer.headers["location"] == f"{TERMS}?term={TERM}#rates"
    assert terms_never_written == [("set_term_dues_rates", TERM, stored, True, TREASURER)]


def test_rates_are_unconfirmed_unless_the_box_is_ticked(visit, terms_never_written):
    visit("treasurer").post(f"{TERMS}/rates", data={"term": TERM, "rates": "35", "confirmed": "yes"})
    assert terms_never_written == [("set_term_dues_rates", TERM, "35.00", False, TREASURER)]


@pytest.mark.parametrize("typed", ["35, abc", "abc", "-35", "0", "35,0", "35.005", "5000", "NaN", "1,2,3,4,5,6,7,8,9", "=1+1"])
def test_a_rate_that_is_not_one_saves_nothing_and_is_never_dropped(visit, terms_never_written, typed):
    answer = visit("treasurer").post(f"{TERMS}/rates", data={"term": TERM, "rates": typed, "confirmed": "1"})
    assert answer.status_code == 422 and "Not saved" in answer.text and terms_never_written == []
    assert _boxes(answer.text, "rates")["rates"] == html.escape(typed) and 'aria-invalid="true"' in _card(answer.text, "rates")
    assert _boxes(answer.text, "goal")["goal"] == _term()["goal"], "the other forms still show what is stored"


def test_real_rates_are_saved_audited_and_said_once(visit, fresh_sample):
    browser = visit("treasurer")
    assert browser.post(f"{TERMS}/rates", data={"term": "SP25", "rates": "30, 45", "confirmed": "1"}).status_code == 303
    assert (_term("SP25")["rates"], _term("SP25")["confirmed"]) == ("30.00,45.00", True)
    entry = repo.load_audit(5).iloc[0]
    assert (entry["action"], entry["actor"], entry["field"]) == ("dues_rates", TREASURER, "SP25")
    assert (entry["old_value"], entry["new_value"]) == ("35.00,52.50 (unconfirmed)", "30.00,45.00")
    assert "Saved dues rates for SP25." in browser.get(f"{TERMS}?term=SP25").text
    assert browser.post(f"{TERMS}/rates", data={"term": "SP25", "rates": "45,30", "confirmed": "1"}).status_code == 303
    body = browser.get(f"{TERMS}?term=SP25").text
    assert "SP25 already had those rates." in body and 'class="notice info flash"' in body
    assert len(repo.load_audit(5)[repo.load_audit(5)["action"] == "dues_rates"]) == 1


def test_a_failed_save_of_a_term_setting_says_so(visit, monkeypatch):
    monkeypatch.setattr(repo, "set_term_dues_rates", lambda *a: UpdateResult(error="OperationalError: database is locked"))
    answer = visit("treasurer").post(f"{TERMS}/rates", data={"term": TERM, "rates": "41", "confirmed": "1"})
    assert answer.status_code == 502 and "Could not save the rates" in answer.text and "database is locked" in answer.text
    assert _boxes(answer.text, "rates")["rates"] == "41"


# --- Terms: dues price dates -------------------------------------------------------------


def test_price_dates_are_sent_as_numbers_and_days(visit, terms_never_written):
    fields = {"term": TERM, "early": "$50", "late": "65.00", "increase": "2026-08-19", "cutoff": "2026-08-31"}
    answer = visit("treasurer").post(f"{TERMS}/prices", data=fields)
    assert answer.status_code == 303 and answer.headers["location"] == f"{TERMS}?term={TERM}#prices"
    assert terms_never_written == [("set_term_dues_schedule", TERM, 50.0, 65.0, "2026-08-19", "2026-08-31", TREASURER)]


def test_four_empty_boxes_clear_the_price_dates(visit, terms_never_written):
    visit("treasurer").post(f"{TERMS}/prices", data={"term": TERM, "early": "", "late": "", "increase": "", "cutoff": ""})
    assert terms_never_written == [("set_term_dues_schedule", TERM, None, None, None, None, TREASURER)]


@pytest.mark.parametrize("change, field, said", [
    ({"late": ""}, "late", "Fill in both prices, or neither."),
    ({"early": ""}, "early", "Fill in both prices, or neither."),
    ({"increase": ""}, "increase", "The checks need the last day of the early price."),
    ({"early": "-1"}, "early", "A price cannot be less than zero."),
    ({"late": "lots"}, "late", "Enter an amount in dollars"),
    ({"early": "50.005"}, "early", "Use at most two decimal places."),
    ({"late": "99999"}, "late", "That is more than $1,000."),
    ({"increase": "2026-02-30"}, "increase", "That is not a day on the calendar."),
    ({"increase": "08/19/2026"}, "increase", "Enter a date as YYYY-MM-DD"),
    ({"increase": "20260819"}, "increase", "Enter a date as YYYY-MM-DD"),
    ({"cutoff": "2016-08-31"}, "cutoff", "That is more than a year from Fall 2026"),
    ({"cutoff": "2036-08-31"}, "cutoff", "That is more than a year from Fall 2026"),
])
def test_price_dates_that_do_not_add_up_save_nothing(visit, terms_never_written, change, field, said):
    fields = {"term": TERM, "early": "50", "late": "65", "increase": "2026-08-19", "cutoff": "2026-08-31"} | change
    answer = visit("treasurer").post(f"{TERMS}/prices", data=fields)
    assert answer.status_code == 422 and said in _text(answer.text) and terms_never_written == []
    kept = _boxes(answer.text, "prices")
    assert {name: kept[name] for name in change} == change, "what was typed comes back"
    assert f'id="err-prices-{field}"' in answer.text


def test_real_price_dates_are_saved_and_audited(visit, fresh_sample):
    browser = visit("treasurer")
    fields = {"term": "SP26", "early": "35", "late": "52.5", "increase": "2026-01-20", "cutoff": ""}
    assert browser.post(f"{TERMS}/prices", data=fields).status_code == 303
    stored = _term("SP26")
    assert (stored["early"], stored["late"], stored["increase"], stored["cutoff"]) == ("35.00", "52.50", "2026-01-20", "")
    entry = repo.load_audit(5).iloc[0]
    assert (entry["action"], entry["actor"], entry["field"]) == ("dues_schedule", TREASURER, "SP26")
    body = browser.get(f"{TERMS}?term=SP26").text
    assert "Saved dues price dates for SP26." in body
    assert _boxes(body, "prices") == {"term": "SP26", "early": "35.00", "increase": "2026-01-20", "late": "52.50", "cutoff": ""}
    assert browser.post(f"{TERMS}/prices", data=fields).status_code == 303
    assert "SP26 already had those dates." in browser.get(f"{TERMS}?term=SP26").text


# --- Terms: sponsorship goal -------------------------------------------------------------


@pytest.mark.parametrize("typed, stored", [("5000", 5000.0), ("$2,500.50", 2500.5), ("0", 0.0), ("", None)])
def test_a_goal_is_an_amount_and_an_empty_box_is_no_goal(visit, terms_never_written, typed, stored):
    answer = visit("treasurer").post(f"{TERMS}/goal", data={"term": TERM, "goal": typed})
    assert answer.status_code == 303 and answer.headers["location"] == f"{TERMS}?term={TERM}#goal"
    assert terms_never_written == [("set_term_sponsorship_goal", TERM, stored, TREASURER)]


@pytest.mark.parametrize("typed", ["lots", "-5", "10.005", "99999999", "NaN", "Infinity"])
def test_a_goal_that_is_not_an_amount_saves_nothing(visit, terms_never_written, typed):
    answer = visit("treasurer").post(f"{TERMS}/goal", data={"term": TERM, "goal": typed})
    assert answer.status_code == 422 and terms_never_written == [] and _boxes(answer.text, "goal")["goal"] == typed


def test_a_real_goal_is_saved_audited_and_cleared_again(visit, fresh_sample):
    browser = visit("treasurer")
    assert browser.post(f"{TERMS}/goal", data={"term": TERM, "goal": "6000"}).status_code == 303
    assert _term()["goal"] == "6000.00"
    entry = repo.load_audit(5).iloc[0]
    assert (entry["action"], entry["actor"], entry["old_value"], entry["new_value"]) == ("sponsorship_goal", TREASURER, "(none)", "$6,000.00")
    text = _text(browser.get(f"{TERMS}?term={TERM}&history=table").text)
    assert "Saved the sponsorship expected in FA26." in text and "Fall 2026 $6,000.00" in text
    assert browser.post(f"{TERMS}/goal", data={"term": TERM, "goal": ""}).status_code == 303
    assert _term()["goal"] == "" and "Fall 2026 —" in _text(browser.get(f"{TERMS}?history=table").text)


# --- Terms: closing and reopening --------------------------------------------------------


@pytest.mark.parametrize("to", ["", "toggle", "locked", "1"])
def test_a_lock_must_name_the_state_wanted(visit, terms_never_written, to):
    assert visit("treasurer").post(f"{TERMS}/lock", data={"term": TERM, "to": to}).status_code == 422
    assert terms_never_written == []


def test_closing_a_term_twice_does_not_reopen_it_and_its_payments_cannot_be_renamed(visit, fresh_sample):
    browser = visit("treasurer")
    assert browser.post(f"{TERMS}/lock", data={"term": TERM, "to": "closed"}).status_code == 303
    body = browser.get(f"{TERMS}?term={TERM}&history=table").text
    assert "FA26 is now closed." in body and _term()["locked"]
    assert _boxes(body, "lock") == {"term": TERM, "to": "open"} and "Reopen term" in _card(body, "lock")
    assert "data-confirm" not in _card(body, "lock"), "reopening does not ask"
    entry = repo.load_audit(5).iloc[0]
    assert (entry["action"], entry["actor"], entry["field"]) == ("lock", TREASURER, TERM)

    assert browser.post(f"{TERMS}/lock", data={"term": TERM, "to": "closed"}).status_code == 303
    assert "FA26 was already closed." in browser.get(TERMS).text and _term()["locked"]

    # Its sponsorship payments are shown, not offered for editing, and a crafted post is refused.
    ids = _sponsor_ids()
    assert not any(f'name="sponsor-{i}"' in body for i in ids) and "FA26 is closed. Reopen it above" in body
    answer = browser.post(f"{TERMS}/sponsors", data={"semester": "Fall 2026", f"sponsor-{ids[0]}": "Somebody"})
    assert answer.status_code == 409 and "This term is closed" in answer.text
    data.forget()
    assert set(treasury.payments(repo.load_terms(), "Fall 2026")["Sponsor"]) == {""}

    assert browser.post(f"{TERMS}/lock", data={"term": TERM, "to": "open"}).status_code == 303
    body = browser.get(TERMS).text
    assert "FA26 is now open." in body and not _term()["locked"] and "data-confirm" in _card(body, "lock")


# --- Terms: sponsor names ----------------------------------------------------------------


def test_only_the_names_that_changed_are_sent(visit, terms_never_written):
    first, second = _sponsor_ids()[:2]
    answer = visit("treasurer").post(f"{TERMS}/sponsors", data={
        "semester": "Fall 2026", f"sponsor-{first}": "  Gator   Analytics LLC ", f"sponsor-{second}": ""})
    assert answer.status_code == 303
    assert answer.headers["location"] == f"{TERMS}?term={TERM}&history=table&payments=Fall+2026#payments"
    assert terms_never_written == [("set_transaction_sponsor_name", first, "Gator Analytics LLC", TREASURER)]


def test_no_change_writes_nothing_and_says_so(visit, terms_never_written):
    browser = visit("treasurer")
    assert browser.post(f"{TERMS}/sponsors", data={"semester": "Fall 2026", f"sponsor-{_sponsor_ids()[0]}": ""}).status_code == 303
    assert terms_never_written == [] and "No sponsor names were changed." in browser.get(TERMS).text


def test_a_payment_that_is_not_this_semesters_sponsorship_cannot_be_named(visit, terms_never_written):
    browser = visit("treasurer")
    other = _sponsor_ids("Spring 2026")[0]
    for key in (f"sponsor-{other}", "sponsor-1", "sponsor-abc", "sponsor-", "sponsor-99999999"):
        answer = browser.post(f"{TERMS}/sponsors", data={"semester": "Fall 2026", key: "Somebody"})
        assert answer.status_code == 422, key
    assert browser.post(f"{TERMS}/sponsors", data={"semester": "Fall 1999"}).status_code == 422
    assert terms_never_written == []


def test_a_sponsor_name_that_is_too_long_saves_none_of_them(visit, terms_never_written):
    first, second = _sponsor_ids()[:2]
    answer = visit("treasurer").post(f"{TERMS}/sponsors", data={
        "semester": "Fall 2026", f"sponsor-{first}": "x" * 121, f"sponsor-{second}": "Fine Co"})
    assert answer.status_code == 422 and "At most 120 characters." in answer.text and terms_never_written == []
    assert f'name="sponsor-{second}" value="Fine Co"' in answer.text and '<details class="payfold" open' in answer.text


def test_a_real_sponsor_name_is_saved_audited_and_shown(visit, fresh_sample):
    browser = visit("treasurer")
    first = _sponsor_ids()[0]
    name = "Gator <b>Analytics</b> & Co"
    assert browser.post(f"{TERMS}/sponsors", data={"semester": "Fall 2026", f"sponsor-{first}": name}).status_code == 303
    stored = treasury.payments(repo.load_terms(), "Fall 2026")
    assert stored[stored["transactionid"] == first]["Sponsor"].iloc[0] == name
    entry = repo.load_audit(5).iloc[0]
    assert entry["actor"] == TREASURER and int(entry["transaction_id"]) == first
    body = browser.get(f"{TERMS}?history=table&payments=Fall+2026").text
    assert "Saved 1 sponsor name." in body and f'value="{html.escape(name)}"' in body and "<b>Analytics</b>" not in body


def test_sponsor_names_that_fail_to_save_say_how_many(visit, monkeypatch):
    monkeypatch.setattr(repo, "set_transaction_sponsor_name", lambda *a: UpdateResult(error="OperationalError: database is locked"))
    answer = visit("treasurer").post(f"{TERMS}/sponsors", data={"semester": "Fall 2026", f"sponsor-{_sponsor_ids()[0]}": "Acme"})
    assert answer.status_code == 502 and "0 saved, 1 not." in answer.text and "database is locked" in answer.text


def test_too_many_sponsor_fields_is_refused(visit, terms_never_written):
    answer = visit("treasurer").post(f"{TERMS}/sponsors", data={"semester": "Fall 2026"} | {f"x{i}": "1" for i in range(700)})
    assert answer.status_code == 400 and terms_never_written == []


# --- Terms: adding one -------------------------------------------------------------------


def test_a_new_term_is_sent_in_capitals_and_title_case(visit, terms_never_written):
    answer = visit("treasurer").post(f"{TERMS}/add", data={"id": " sp27 ", "semester": "spring 2027", "start": "2027-01-04", "end": "2027-04-30"})
    assert answer.status_code == 303 and answer.headers["location"] == f"{TERMS}?term=SP27"
    assert terms_never_written == [("insert_term", "SP27", "Spring 2027", "2027-01-04", "2027-04-30", TREASURER)]


@pytest.mark.parametrize("change, field, said", [
    ({"id": ""}, "id", "Term ID is required."),
    ({"id": "SP 27"}, "id", "Two to ten letters and digits"),
    ({"id": "S"}, "id", "Two to ten letters and digits"),
    ({"id": "SPRING-2027"}, "id", "Two to ten letters and digits"),
    ({"id": "fa26"}, "id", "There is already a term FA26."),
    ({"semester": ""}, "semester", "Semester name is required."),
    ({"semester": "Autumn 2027"}, "semester", "Start with Fall, Spring, Summer, or Winter."),
    ({"semester": "Spring"}, "semester", "Include a 4-digit year."),
    ({"semester": "fall 2026"}, "semester", "There is already a Fall 2026."),
    ({"semester": "Spring 2027 " + "x" * 40}, "semester", "At most 40 characters."),
    ({"start": ""}, "start", "Enter a date as YYYY-MM-DD"),
    ({"end": "2027-02-30"}, "end", "That is not a day on the calendar."),
    ({"end": "2027-01-04"}, "end", "End date must be after the start date."),
    ({"end": "2026-12-25"}, "end", "End date must be after the start date."),
    ({"end": "2029-01-04"}, "end", "A term cannot be longer than a year."),
    ({"start": "2026-12-01"}, "start", "Those dates overlap FA26 (2026-08-15 to 2026-12-18)."),
    ({"start": "2026-12-18"}, "start", "Those dates overlap FA26"),
    ({"start": "1999-01-04", "end": "1999-04-30"}, "start", "Check the year."),
])
def test_a_term_that_would_be_wrong_forever_is_not_added(visit, terms_never_written, change, field, said):
    fields = {"id": "SP27", "semester": "Spring 2027", "start": "2027-01-04", "end": "2027-04-30"} | change
    answer = visit("treasurer").post(f"{TERMS}/add", data=fields)
    assert answer.status_code == 422 and said in _text(answer.text) and terms_never_written == []
    assert f'id="err-add-{field}"' in answer.text
    kept = _boxes(answer.text, "add")
    assert {name: kept[name] for name in change} == {name: html.escape(value) for name, value in change.items()}


def test_a_real_term_is_added_audited_and_becomes_the_newest(visit, fresh_sample):
    browser = visit("treasurer")
    fields = {"id": "SP27", "semester": "Spring 2027", "start": "2027-01-04", "end": "2027-04-30"}
    assert browser.post(f"{TERMS}/add", data=fields).status_code == 303
    assert treasury.term_ids(repo.load_terms())[0] == "SP27"
    entry = repo.load_audit(5).iloc[0]
    assert (entry["action"], entry["actor"], entry["field"], entry["new_value"]) == ("term", TREASURER, "SP27", "Spring 2027 2027-01-04..2027-04-30")
    body = browser.get(TERMS).text
    assert "Added SP27." in body and "Dues rates for SP27" in body
    assert browser.post(f"{TERMS}/add", data=fields).status_code == 422, "the same term twice"
    assert re.search(r'<option value="SP27" selected>', browser.get(PAGE).text), "Budgets opens on it too"


def test_a_term_that_fails_to_add_says_so(visit, monkeypatch):
    monkeypatch.setattr(repo, "insert_term", lambda *a: UpdateResult(error="Term SP27 already exists."))
    fields = {"id": "SP27", "semester": "Spring 2027", "start": "2027-01-04", "end": "2027-04-30"}
    answer = visit("treasurer").post(f"{TERMS}/add", data=fields)
    assert answer.status_code == 502 and "Could not add the term" in answer.text and _boxes(answer.text, "add")["id"] == "SP27"


def test_after_the_real_writes_the_sample_terms_are_back(visit):
    assert treasury.term_ids(repo.load_terms()) == ["FA26", "SP26", "FA25", "SP25", "FA24"]
    assert not any(treasury.settings(repo.load_terms(), term)["locked"] for term in treasury.term_ids(repo.load_terms()))
