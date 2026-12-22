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
    fields = {"term": term} | {f"budget-{cid}": f"{stored.get(cid, 0.0):.2f}" for cid in BUDGETED_COMMITTEE_IDS}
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


# --- Terms and Export --------------------------------------------------------------------


def test_the_terms_view_lists_every_term_newest_first(visit):
    body = visit("treasurer").get(PAGE + "/terms").text
    ids = re.findall(r'<th scope="row">(\w+)</th>', body)
    assert ids == treasury.term_ids(repo.load_terms())
    text = _text(body)
    assert "Term ID Semester Start End Status Dues rates Rates confirmed" in text and "Fall 2026 2026-08-15 2026-12-18 open" in text
    assert "have not been moved to the new site yet" in text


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
