"""
The hidden buffer on Treasury > Budgets.

The Treasurer types each committee's real budget and a percent. The site saves the budget less
that share, which is what the VP sees on every page, and keeps what was held back in a table no
VP page reads. These tests are mostly about that last part: who sees which number.
"""

from __future__ import annotations

import html
import re
from decimal import Decimal

import pandas as pd
import pytest

import data
import nav
import treasury
from ais_fmd.auth import Role
from ais_fmd.config.categories import BUDGET_LINE_IDS, committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain.budgets import budget_vs_actual
from routes import home

PAGE, TERM, TREASURER = "/treasury", "FA26", "treasurer@example.test"
MEMBERSHIP = 5
REAL, SHOWN, HELD = "5432.10", "4,888.89", "543.21"       # 10% of 5,432.10 held back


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
def buffer_never_written(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("no buffer may be written here")

    monkeypatch.setattr(repo, "save_budget_buffers", boom)


def _text(body: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body)))


def _switch(visit, person: str):
    """Someone else at the same browser. A page that answered the last person leaves their session behind."""
    visit(person).cookies.clear()
    return visit(person)


def _boxes(body: str) -> dict[str, str]:
    """The Budgets form as the page drew it: the term, the buffer, and every committee's box."""
    form = body[body.index('action="/treasury/budgets"'):]
    return dict(re.findall(r'name="([\w-]+)" value="([^"]*)"', form[: form.index("</form>")]))


def _stored(term: str = TERM) -> dict[int, float]:
    data.forget()
    budgets = repo.load_budgets()
    scoped = budgets[budgets["termid"] == term]
    return {int(c): float(a) for c, a in zip(scoped["committeeid"], scoped["budget_amount"])}


def _held(term: str = TERM) -> dict[int, float]:
    data.forget()
    rows = repo.load_budget_buffers()
    rows = rows[rows["termid"] == term] if not rows.empty else rows
    return {int(c): float(a) for c, a in zip(rows.get("committeeid", []), rows.get("buffer_amount", []))}


def _set(browser, percent: str = "10", **changes: str):
    fields = _boxes(browser.get(f"{PAGE}?term={TERM}").text) | {"buffer": percent}
    fields |= {name.replace("_", "-"): value for name, value in changes.items()}
    return browser.post(PAGE + "/budgets", data=fields)


# --- Off until it is set ------------------------------------------------------------------

def test_it_is_off_until_set_and_saving_without_it_writes_no_buffer(visit, fresh_sample, buffer_never_written):
    browser = visit("treasurer")
    page = browser.get(PAGE).text
    before = _stored()
    assert _boxes(page)["buffer"] == "0" and "Off. Each amount below is the budget its VP sees." in _text(page)
    assert "VP sees $" not in page and "VPs see $" not in page
    assert _set(browser, "0", budget_9="1000").status_code == 303
    assert _stored() == before | {9: 1000.0}, "with no buffer a budget is saved exactly as typed"


# --- Setting it ---------------------------------------------------------------------------

def test_the_real_budget_is_typed_and_the_vp_is_shown_it_less_the_buffer(visit, fresh_sample):
    browser = visit("treasurer")
    before = _stored()
    assert _set(browser, "10", **{f"budget_{MEMBERSHIP}": REAL}).status_code == 303

    # What is stored as the budget is what the VP sees; what was held back is kept apart, to the cent.
    shown, held = _stored(), _held()
    assert shown[MEMBERSHIP] == 4888.89 and held[MEMBERSHIP] == 543.21
    for cid in BUDGET_LINE_IDS:
        if cid != MEMBERSHIP:
            assert round(shown[cid] + held.get(cid, 0.0), 2) == before[cid], "every other real budget is what it was"
            if cid == 16:
                assert cid not in held, "nothing is held back from Passport"
                continue
            assert held[cid] == float((Decimal(str(before[cid])) * Decimal("0.1")).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP"))
    entry = repo.load_audit(40)
    assert "budget buffer" in set(entry["action"]) and set(entry[entry["action"] == "budget buffer"]["actor"]) == {TREASURER}

    # The page works in real budgets and says what the VPs see.
    page = browser.get(f"{PAGE}?term={TERM}").text
    text = _text(page)
    boxes = _boxes(page)
    assert boxes["buffer"] == "10" and boxes[f"budget-{MEMBERSHIP}"] == REAL
    assert "VPs see 10% less than the figures here." in text
    real_total = sum(shown[c] + held.get(c, 0.0) for c in BUDGET_LINE_IDS)
    seen_total = sum(shown[c] for c in BUDGET_LINE_IDS)
    assert f"Total budgeted ${real_total:,.2f}" in text and f"VPs see ${seen_total:,.2f}" in text
    assert f"VPs see ${seen_total:,.2f} in all, and ${real_total - seen_total:,.2f} is held back." in text
    assert re.search(rf'id="note-{MEMBERSHIP}">VP sees \${re.escape(SHOWN)} · ', page)

    # Saving the page as it stands changes nothing, so the figures do not creep.
    assert browser.post(PAGE + "/budgets", data=_boxes(page)).status_code == 303
    assert "Saved. 0 allocation(s) changed, 8 already matched." in browser.get(PAGE).text
    assert (_stored(), _held()) == (shown, held)

    # Back to 0: the VP sees the whole budget again, and nothing is held.
    assert _set(browser, "0").status_code == 303
    assert _stored()[MEMBERSHIP] == 5432.10 and set(_held().values()) == {0.0}
    assert "Off. Each amount below is the budget its VP sees." in _text(browser.get(PAGE).text)


@pytest.mark.parametrize("real, percent", [("100.05", "10"), ("0.01", "50"), ("3333.33", "12.5"), ("1", "0.1"), ("999999.99", "33.3")])
def test_what_is_shown_and_what_is_held_always_add_up_to_the_cent(real, percent):
    shown, held = treasury.split({1: float(real)}, Decimal(percent))
    assert Decimal(str(shown[1])) + Decimal(str(held[1])) == Decimal(real)
    assert held[1] >= 0 and shown[1] >= 0


@pytest.mark.parametrize("typed, said", [
    ("ten", "Enter a percentage, such as 10 or 12.5."),
    ("-5", "The buffer cannot be less than zero."),
    ("51", "That is more than 50%. Check the figure."),
    ("10.55", "Use at most one decimal place."),
    ("nan", "Enter a percentage, such as 10 or 12.5."),
])
def test_a_percent_that_makes_no_sense_saves_nothing(visit, monkeypatch, buffer_never_written, typed, said):
    def boom(*_a, **_k):
        raise AssertionError("no budget may be written here")

    monkeypatch.setattr(repo, "upsert_budgets", boom)
    answer = _set(visit("treasurer"), typed)
    assert answer.status_code == 422 and said in _text(answer.text) and 'id="err-buffer"' in answer.text
    assert _boxes(answer.text)["buffer"] == typed, "what was typed comes back"


def test_a_form_without_the_buffer_box_is_refused_not_read_as_zero(visit, monkeypatch, buffer_never_written):
    monkeypatch.setattr(repo, "upsert_budgets", lambda *_a, **_k: pytest.fail("no budget may be written here"))
    browser = visit("treasurer")
    fields = _boxes(browser.get(PAGE).text)
    del fields["buffer"]
    answer = browser.post(PAGE + "/budgets", data=fields)
    assert answer.status_code == 422 and "The buffer was not sent." in _text(answer.text)


def test_if_the_buffer_cannot_be_recorded_the_page_says_what_state_it_left(visit, monkeypatch, fresh_sample):
    monkeypatch.setattr(repo, "save_budget_buffers", lambda *_a, **_k: UpdateResult(error="connection lost"))
    answer = _set(visit("treasurer"), "10", **{f"budget_{MEMBERSHIP}": REAL})
    text = _text(answer.text)
    assert answer.status_code == 502 and "The buffer was not saved" in text and "Save again. connection lost" in text
    assert _boxes(answer.text)[f"budget-{MEMBERSHIP}"] == REAL, "the real figure typed is kept, so saving again puts it right"


# --- Who sees which number ------------------------------------------------------------------

def _pages_for(role: Role) -> list[str]:
    return [tab.route for page in nav.PAGES for tab in page.tabs if tab.role <= role and tab.route != PAGE]


def test_a_vp_and_a_member_see_the_smaller_budget_and_no_sign_of_a_buffer(visit, fresh_sample):
    assert _set(visit("treasurer"), "10", **{f"budget_{MEMBERSHIP}": REAL}).status_code == 303
    data.forget()

    vp = _switch(visit, "vp")
    assert f"${float(SHOWN.replace(',', '')):,.0f}" in _text(vp.get("/committee").text), "the VP's own page shows the budget less the buffer"
    for person, role in (("vp", Role.OFFICER), ("member", Role.MEMBER)):
        browser = _switch(visit, person)
        seen = 0
        for route in _pages_for(role):
            answer = browser.get(route)
            if answer.status_code != 200:
                continue
            seen += 1
            body = _text(answer.text).lower()
            assert "buffer" not in body, f"{person} is told of a buffer on {route}"
            assert "5,432" not in body and "543.21" not in body, f"{person} sees a real figure on {route}"
        assert seen >= 3, "the pages were really read"

    # Treasury itself stays shut to both, to read and to write.
    for person in ("vp", "member"):
        browser = _switch(visit, person)
        assert browser.get(PAGE).status_code == 403
        assert browser.post(PAGE + "/budgets", data={"term": TERM, "buffer": "0"}).status_code == 403
    assert _held()[MEMBERSHIP] == 543.21


def test_the_president_reads_the_real_figures_and_cannot_change_them(visit, fresh_sample):
    assert _set(visit("treasurer"), "10", **{f"budget_{MEMBERSHIP}": REAL}).status_code == 303
    president = _switch(visit, "president")
    page = president.get(PAGE).text
    assert re.search(r'name="buffer" value="10"[^>]*disabled', page, re.S)
    assert re.search(rf'name="budget-{MEMBERSHIP}" value="{re.escape(REAL)}"', page) and f"VP sees ${SHOWN}" in _text(page)
    assert president.post(PAGE + "/budgets", data={"term": TERM, "buffer": "0"}).status_code == 403
    assert _held()[MEMBERSHIP] == 543.21


# --- Home: inside the buffer, or truly over ---------------------------------------------------

def _watch(budget: float, spent: float, held: dict | None) -> str:
    table = pd.DataFrame([{"Committee_Name": "Membership", "Budget": budget, "Spent": spent, "Remaining": budget - spent,
                           "Used": 100 * spent / budget, "Pace": 1.0, "Runs out": None, "Status": "over"}])
    return home._pace_rows(table, 0.5, held=held)["rows"][0]["detail"]


def test_home_tells_inside_the_buffer_from_truly_over():
    assert _watch(900, 950, {"Membership": 100.0}).endswith("· over, inside the buffer ($50.00 of $100.00 left)")
    assert _watch(900, 1000, {"Membership": 100.0}).endswith("· over, inside the buffer ($0.00 of $100.00 left)")
    assert _watch(900, 1000.01, {"Membership": 100.0}).endswith("· truly over: past the real budget of $1,000.00")
    assert _watch(900, 950, None).endswith("· over budget") and _watch(900, 950, {}).endswith("· over budget")
    assert "buffer" not in _watch(900, 800, {"Membership": 100.0}), "under what the VP sees, there is nothing to say"


def test_only_the_treasurer_and_president_are_told_on_home(visit, fresh_sample):
    data.forget()
    terms = repo.load_terms()
    actual = budget_vs_actual(repo.load_transactions(), repo.load_budgets(), terms, "Fall 2026")
    spent = float(actual[actual["Committee_Name"] == committee_name(MEMBERSHIP)]["Spent"].iloc[0])
    assert spent > 100
    # A real budget just above what was spent: over what the VP sees, inside the buffer.
    assert _set(visit("treasurer"), "10", **{f"budget_{MEMBERSHIP}": f"{spent * 1.02:.2f}"}).status_code == 303
    data.forget()
    for person in ("treasurer", "president"):
        text = _text(_switch(visit, person).get("/").text)
        assert "over, inside the buffer" in text, person
        # The cash projection counts the real budgets until the term is over; after that it counts no budget at all.
        assert ("hidden buffer included" in text) != ("so no more spending is assumed" in text), person
    text = _text(_switch(visit, "member").get("/").text)
    assert "buffer" not in text.lower() and "· over budget" in text
    assert _switch(visit, "vp").get("/").status_code == 303, "a VP has no Home: they land on My Committee"


# --- A database without the table --------------------------------------------------------------

def test_without_its_table_budgets_work_as_before_and_the_page_says_why(visit, monkeypatch, buffer_never_written):
    def missing(*_a, **_k):
        raise RuntimeError("relation budget_buffers does not exist")

    sent: list[dict] = []
    monkeypatch.setattr(repo, "load_budget_buffers", missing)
    monkeypatch.setattr(repo, "upsert_budgets", lambda term, amounts, actor: sent.append(dict(amounts)) or UpdateResult(updated=1))
    browser = visit("treasurer")
    page = browser.get(PAGE).text
    assert 'name="buffer"' not in page and "A hidden buffer cannot be set on this database yet" in _text(page)
    fields = _boxes(page) | {f"budget-{MEMBERSHIP}": "1234.56", "buffer": "10"}      # a typed-in buffer is not obeyed
    assert browser.post(PAGE + "/budgets", data=fields).status_code == 303
    assert sent[0][MEMBERSHIP] == 1234.56
    assert browser.get("/").status_code == 200
    assert "cannot be set" not in _switch(visit, "president").get(PAGE).text, "the President has nothing to set"


def test_nothing_is_held_back_from_passport():
    # The ISOM department is meant to pay for it, so its budget is shown whole.
    shown, held = treasury.split({5: 100.0, 16: 500.0}, Decimal("10"))
    assert shown == {5: 90.0, 16: 500.0} and held == {5: 10.0}
