"""
Transactions > Import & review: a statement from the file to the books.

What these hold the page to: reading a file writes nothing and never reaches the
model; the rows that are saved are the rows that were read, whatever the browser
sends back; only a writer can save or start a metered run; and a committee or
purpose the page could not have offered saves nothing at all.
"""

from __future__ import annotations

import html
import re

import pandas as pd
import pytest

import aicheck
import data
import upload
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UploadReceipt
from ais_fmd.domain import dues, model_runs
from ais_fmd.domain.categorize.llm import LLMOutcome
from ais_fmd.domain.categorize.pipeline import categorize_records
from ais_fmd.domain.categorize.predicates import Classification
from routes import importer

PAGE = "/transactions/import"
TREASURER = "treasurer@example.test"
FILE = "checking-2027-01.csv"

# In file order: a card on the roster (Consulting), a charge the rules score onto a
# retired budget line (Meeting Food, now Operations), two look-alikes nothing
# matches, and a deposit nothing matches.
NEW = [
    ("01/04/2027", -64.10, "PURCHASE AUTHORIZED ON 01/03 PUBLIX SUPER MAR GAINESVILLE FL S228321568999 CARD 4831"),
    ("01/05/2027", -31.75, "PURCHASE AUTHORIZED ON 01/04 THE TOP RESTAURANT GAINESVILLE FL S386400 CARD 7788"),
    ("01/06/2027", -48.00, "PURCHASE AUTHORIZED ON 01/05 CANVA* SUBSCRIPTION 555-0199 CA S586401 CARD 7788"),
    ("01/07/2027", -48.00, "PURCHASE AUTHORIZED ON 01/06 CANVA* SUBSCRIPTION 555-0199 CA S586402 CARD 7788"),
    ("01/08/2027", 250.00, "DEPOSIT CORPORATE SPONSORSHIP REF99001"),
]
ROSTER, SCORED, CANVA, CANVA_TOO, DEPOSIT = range(5)


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


def _csv(rows) -> bytes:
    return "".join(f'"{when}","{amount:.2f}","*","","{details}"\n' for when, amount, details in rows).encode()


def _stored(count: int = 2) -> list[tuple[str, float, str]]:
    """Rows already in the books, as the bank would export them again."""
    newest = repo.load_transactions().sort_values(["transaction_date", "transactionid"]).tail(count)
    return [(f"{pd.Timestamp(r.transaction_date):%m/%d/%Y}", float(r.amount), str(r.details)) for r in newest.itertuples()]


def _statement() -> bytes:
    return _csv(NEW + _stored())


def _send(browser, content: bytes | None = None, name: str = FILE, **more):
    return browser.post(PAGE, files={"statement": (name, _statement() if content is None else content, "text/csv")}, **more)


def _sealed(page: str) -> str:
    return html.unescape(re.search(r'name="staged" value="([^"]+)"', page).group(1))


def _made(rows: list[dict], *, by: str = TREASURER, **more) -> dict:
    """A staged statement written by hand, for rows the sample rules never produce."""
    filled = []
    for number, row in enumerate(rows):
        filled.append({
            "date": f"2027-01-{number + 4:02d}", "amount": -20.0 - number, "account": "Wells Fargo", "key": f"made-{number}",
            "details": f"PURCHASE AUTHORIZED ON 01/0{number + 3} MADE UP SHOP {number} GAINESVILLE FL CARD 7788",
            "committee": None, "purpose": None, "rule": "", "source": "none", "haiku": None,
        } | row)
        if filled[-1]["committee"] is None:
            filled[-1] = {"options": [], "tag": "No suggestion", "why": "Nothing pointed anywhere."} | filled[-1]
    return {"by": by, "file": FILE, "notes": [], "warnings": [], "span": "Mon Jan 4 – Fri Jan 8, 2027", "in_file": len(filled),
            "dupes": [], "rows": filled, "haiku": None, "skip": False} | more


def _post(browser, path: str, staged: dict | str, **fields):
    sealed = staged if isinstance(staged, str) else upload.seal(staged)
    return browser.post(PAGE + path, data={"staged": sealed, **{name.replace("_", "-"): value for name, value in fields.items()}})


def _bar(page: str) -> str:
    bar = page.split('id="statusbar"', 1)[1].split(">", 1)[1].split("</section>", 1)[0]
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", bar)).split())


def _books() -> tuple[int, int]:
    data.forget()
    return len(repo.load_transactions()), len(repo.load_uploaded_files())


@pytest.fixture
def fresh_sample():
    """For a test that really writes: the sample data is put back afterwards."""
    yield
    data.reseed()


@pytest.fixture
def never_written(monkeypatch):
    """Fails the test if anything is inserted or a metered run is started."""
    def boom(*_a, **_k):
        raise AssertionError("this request must not write or reach the model")

    monkeypatch.setattr(importer.repo, "insert_transactions", boom)
    monkeypatch.setattr(upload.repo, "run_categorizer", boom)


@pytest.fixture
def inserted(monkeypatch):
    """Stands in for the shared insert: what would have been written, to which file, by whom."""
    calls = []

    def insert(records, file_name, actor):
        calls.append((records, file_name, actor))
        return UploadReceipt(inserted=len(records), file_name=file_name, committed=True)

    monkeypatch.setattr(importer.repo, "insert_transactions", insert)
    return calls


# --- Choosing a file ---------------------------------------------------------------------


def test_the_treasurer_gets_the_upload_form_and_the_statements_in_the_books(visit, never_written):
    page = visit("treasurer").get(PAGE).text
    assert re.search(r'href="/transactions/import"\s+aria-current="page"', page)
    assert "New statement Stage 1 of 4 1 Import Choose a file" in _bar(page)
    assert 'enctype="multipart/form-data"' in page and 'type="file" name="statement" accept=".csv,.xlsx,.xls"' in page
    listed = page.split("Your statements", 1)[1]
    assert "<b>sandbox_seed.csv</b>" in listed and f"{len(repo.load_transactions())} rows" in listed
    assert "still need you" in listed and "Not run" in listed


def test_the_president_may_read_a_file_and_is_given_nothing_that_saves(visit, never_written):
    browser = visit("president")
    assert "read-only for you" in browser.get(PAGE).text
    page = _send(browser).text
    main = page.split("<main", 1)[1]
    assert "Stage 3 of 4" in _bar(page) and "have no committee. The treasurer chooses one here before saving" in main
    assert "<form" not in main and "<select" not in main and 'name="staged"' not in main and "Save 5" not in main
    assert "Consulting" in main and "Meeting Food" in main, "how the rules sorted it is still shown"


@pytest.mark.parametrize("person", ["member", "vp"])
def test_a_member_and_a_vp_are_refused_everything(visit, never_written, person):
    browser = visit(person)
    staged = upload.seal(_made([{}], by=browser.cookies and "membership@example.test"))
    assert browser.get(PAGE).status_code == 403 and _send(browser).status_code == 403
    for path in ("/review", "/ask", "/save"):
        assert _post(browser, path, staged).status_code == 403


def test_a_post_from_another_site_is_refused(visit, never_written):
    browser = visit("treasurer")
    staged = upload.seal(_made([{}]))
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert _send(browser, headers=headers).status_code == 403
        for path in ("/review", "/ask", "/save"):
            assert browser.post(PAGE + path, data={"staged": staged}, headers=headers).status_code == 403


# --- Reading a file ----------------------------------------------------------------------


def test_reading_a_file_sorts_it_and_writes_nothing(visit, never_written):
    before = _books()
    answer = _send(visit("treasurer"))
    page = answer.text
    assert answer.status_code == 200 and _books() == before
    assert _bar(page) == (f"{FILE} Stage 3 of 4 ✓ Import (done) 5 new · 2 already in ✓ Categorize (done) 2 by rules · Haiku not used "
                          "3 Review 3 need you 4 AI check After saving")
    assert f"{FILE}: Mon Jan 4 – Fri Jan 8, 2027" not in page, "the dates span the whole file, the stored rows included"
    assert "3 of 3 still need a committee." in page and page.count('class="card outline row') == 3
    assert "2 row(s) already in the books — skipped" in page
    assert "<b>3</b> row(s) still need you. Save now and they wait in Needs attention." in page
    assert "Save 5 · 3 go to Needs attention" in page
    # The rows live in the page, signed for the person who read the file.
    staged = upload.unseal(_sealed(page), TREASURER)
    assert [row["amount"] for row in staged["rows"]] == [amount for _when, amount, _details in NEW]
    assert upload.unseal(_sealed(page), "someone.else@example.test") is None


def test_what_the_rules_booked_can_be_corrected_and_a_retired_line_shows_where_it_folded(visit, never_written):
    page = _send(visit("treasurer")).text
    rules = page.split('id="by-rules"', 1)[1].split("</details>", 1)[0]
    assert "2 booked by the card roster or one of the treasurer's rules." in rules
    roster, scored = rules.split("<tr>")[2:4]
    assert "Card 4831 · Consulting VPs" in roster and "Card roster" in roster
    assert re.search(r'name="committee-0".*?<option value="7" selected>Consulting</option>', roster, re.S)
    assert re.search(r'name="purpose-0".*?<option value="Professional Development" selected>', roster, re.S)
    # Scored onto Meeting Food, a line that folded into Operations: shown as it will be stored.
    assert "Evidence score" in scored and re.search(r'name="committee-1".*?<option value="6" selected>Operations</option>', scored, re.S)
    assert re.search(r'name="purpose-1".*?<option value="Meeting Food" selected>', scored, re.S)


def test_look_alike_rows_sit_together_largest_first(visit, never_written):
    page = _send(visit("treasurer")).text
    cards = re.findall(r'<li class="card outline row[^"]*" data-row="(\d+)"', page)
    assert cards == [str(DEPOSIT), str(CANVA), str(CANVA_TOO)]
    strip = page.split('class="together"', 1)[1].split("</div>", 1)[0]
    assert f'data-group="{CANVA},{CANVA_TOO}" hidden' in strip and "2 Canva charges on the same card in this upload." in strip
    assert "Book all 2 as" in strip


def test_the_glance_adds_up_what_would_be_saved(visit, never_written):
    page = _send(visit("treasurer")).text
    glance = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page.split('id="glance"', 1)[1].split("</section>", 1)[0])).split())
    assert "Money in +$250.00 Money out −$191.85 Not booked yet +$154.00" in glance
    assert "Not booked yet +$154.00 Consulting −$64.10 Operations −$31.75" in glance


def test_a_file_whose_rows_are_all_in_the_books_has_nothing_to_do(visit, never_written):
    answer = _send(visit("treasurer"), _csv(_stored(4)))
    assert answer.status_code == 200
    assert "0 new · 4 already in" in _bar(answer.text) and "Nothing to review" in _bar(answer.text)
    assert "Every row in this file is already in the books." in answer.text
    assert 'action="/transactions/import/save"' not in answer.text and 'type="file"' in answer.text


@pytest.mark.parametrize("name, content, said", [
    ("notes.txt", b"not a statement", "Choose the CSV or Excel export from Wells Fargo."),
    ("checking.pdf.exe", _csv(NEW), "Choose the CSV or Excel export from Wells Fargo."),
    ("empty.csv", b"", "EmptyDataError"),
    ("two-columns.csv", b"a,b\n1,2\n", "Expected at least 3 columns, found 2."),
    ("checking.xlsx", b"this is not a workbook", "Could not read the file"),
])
def test_a_file_that_cannot_be_read_says_why(visit, never_written, name, content, said):
    before = _books()
    answer = _send(visit("treasurer"), content, name)
    assert answer.status_code == 422 and said in html.unescape(answer.text) and _books() == before
    assert "This file couldn't be read" in _bar(answer.text) and 'type="file"' in answer.text


def test_an_excel_export_is_read_the_same_way(visit, never_written):
    import io

    book = io.BytesIO()
    pd.DataFrame([[when, amount, "*", "", details] for when, amount, details in NEW]).to_excel(book, header=False, index=False)
    page = _send(visit("treasurer"), book.getvalue(), "checking-2027-01.xlsx").text
    assert "5 new · 0 already in" in _bar(page) and "2 by rules" in _bar(page)
    assert [row["amount"] for row in upload.unseal(_sealed(page), TREASURER)["rows"]] == [amount for _when, amount, _details in NEW]


def test_sending_no_file_asks_for_one(visit, never_written):
    answer = visit("treasurer").post(PAGE, files={"statement": ("", b"", "text/csv")})
    assert answer.status_code == 422 and "No file was chosen" in answer.text and "Choose a file" in _bar(answer.text)


def test_a_file_over_the_limit_is_refused(visit, never_written, monkeypatch):
    monkeypatch.setattr(upload, "MOST_BYTES", 400)
    answer = _send(visit("treasurer"), _csv(NEW * 4))
    assert answer.status_code == 413 and "That file is too large." in answer.text


def test_more_new_rows_than_one_review_holds_is_refused(visit, never_written, monkeypatch):
    monkeypatch.setattr(upload, "MOST_ROWS", 4)
    answer = _send(visit("treasurer"))
    assert answer.status_code == 422 and "It has 5 new rows and the most is 4." in answer.text


def test_the_files_name_is_its_own_name_and_shown_as_text(visit, never_written):
    assert upload.name_of("C:\\Users\\t\\Downloads\\checking.csv") == "checking.csv"
    assert upload.name_of("../../etc/checking\x00\n.csv") == "checking.csv"
    assert len(upload.name_of("x" * 500 + ".csv")) == 200 and upload.name_of(None) == ""
    marked = [("01/09/2027", -5.00, "COFFEE <script>alert(1)</script> SHOP CARD 7788"), *NEW]
    page = _send(visit("treasurer"), _csv(marked), "<b>checking</b>.csv").text
    assert "<script>alert" not in page and "&lt;script&gt;alert(1)" in page
    assert upload.unseal(_sealed(page), TREASURER)["file"] == "b>.csv" and "b&gt;.csv" in page


def test_a_file_named_like_one_already_uploaded_says_so(visit, never_written):
    page = _send(visit("treasurer"), name="sandbox_seed.csv").text
    assert "sandbox_seed.csv was uploaded before. Re-uploading is safe: rows already in the books are skipped." in html.unescape(page)
    assert "The file name doesn't contain 'checking'; the contents are checked instead." in html.unescape(page)


# --- The statement between requests ------------------------------------------------------


def test_a_statement_is_only_read_back_if_this_site_signed_it_for_this_person_lately(monkeypatch):
    staged = _made([{}])
    sealed = upload.seal(staged)
    assert upload.unseal(sealed, TREASURER) == staged
    assert upload.unseal(sealed, "president@example.test") is None
    assert upload.unseal(sealed[:30] + ("A" if sealed[30] != "A" else "B") + sealed[31:], TREASURER) is None
    for junk in ("", None, "not-a-statement", upload._signer().dumps(["a", "list"]), upload._signer().dumps({"by": TREASURER})):
        assert upload.unseal(junk, TREASURER) is None
    monkeypatch.setattr(upload, "HOURS", -1)
    assert upload.unseal(sealed, TREASURER) is None, "an old upload has to be read again"


@pytest.mark.parametrize("path", ["/review", "/ask", "/save"])
def test_a_statement_that_cannot_be_read_back_saves_nothing(visit, never_written, path):
    browser = visit("treasurer")
    theirs = upload.seal(_made([{"committee": 7, "purpose": None, "source": "rule"}], by="treasurer"))
    for sealed in ("", "made-up", theirs):
        answer = browser.post(PAGE + path, data={"staged": sealed})
        assert answer.status_code == 422 and "That statement can no longer be read." in answer.text


def test_rows_the_browser_adds_or_changes_are_not_what_is_saved(visit, inserted):
    """Only the signed rows are written: an amount, a date or a row sent as a field is not read at all."""
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    browser.post(PAGE + "/save", data={"staged": sealed, "amount-0": "999999", "details-0": "SOMETHING ELSE", "date-0": "2020-01-01",
                                       "committee-99": "7", "rows": "100"})
    records, file_name, actor = inserted[0]
    assert [(r["transaction_date"], r["amount"], r["details"]) for r in records] == [
        (f"2027-01-0{4 + n}", amount, details) for n, (_when, amount, details) in enumerate(NEW)]
    assert (file_name, actor) == (FILE, TREASURER)
    assert all(set(r) == {"transaction_date", "amount", "details", "account", "budget_category", "purpose", "natural_key"} for r in records)


# --- What a choice saves -----------------------------------------------------------------


def _one(staged: dict, index: int = 0, **fields) -> dict:
    final, problems = upload.settle(staged, {name.replace("_", "-"): value for name, value in fields.items()})
    assert problems == []
    return final[index]


def test_a_row_with_no_committee_takes_the_one_chosen_and_that_committees_purpose():
    staged = _made([{"options": [8, 5], "tag": "62% · contested", "why": "Meeting Food scored 2.5."}])
    assert _one(staged) == {"committee": None, "purpose": None, "chose": False}
    assert _one(staged, pick_0="5") == {"committee": 5, "purpose": "Food & Drink", "chose": True}
    assert _one(staged, committee_0="7") == {"committee": 7, "purpose": "Professional Development", "chose": True}
    assert _one(staged, committee_0="11")["purpose"] is None, "a committee with no purpose of its own"
    # A suggestion on a retired line is booked as the import books it: its committee, the line's name as purpose.
    assert _one(staged, pick_0="8") == {"committee": 6, "purpose": "Meeting Food", "chose": True}
    assert _one(staged, pick_0="5", purpose_0="-") == {"committee": 5, "purpose": None, "chose": True}
    assert _one(staged, pick_0="8", purpose_0="Marketing") == {"committee": 6, "purpose": "Marketing", "chose": True}
    assert _one(staged, pick_0="5", committee_0="5")["committee"] == 5, "the same committee sent both ways is one choice"
    assert _one(staged, purpose_0="Marketing") == {"committee": None, "purpose": None, "chose": False}, "a purpose alone books nothing"


@pytest.mark.parametrize("fields, said", [
    ({"pick-0": "5", "committee-0": "7"}, "two committees were chosen"),
    ({"committee-0": "999"}, "that is not one of the committees"),
    ({"committee-0": "8"}, "that is not one of the committees"),       # a retired line, not offered on this row
    ({"pick-0": "7; drop"}, "that is not one of the committees"),
    ({"pick-0": "5", "purpose-0": "Bribes"}, "that is not one of the purposes"),
    ({"committee-1": "999"}, "that is not one of the committees"),
    ({"committee-1": "5", "purpose-1": "Bribes"}, "that is not one of the purposes"),
    ({"committee-2": "0"}, "that is not one of the committees"),
])
def test_a_choice_the_page_could_not_have_offered_is_a_problem(fields, said):
    staged = _made([{}, {"committee": 7, "purpose": "Professional Development", "source": "rule"},
                    {"committee": 5, "purpose": "Food & Drink", "source": "llm",
                     "haiku": {"pick": 5, "confidence": 90, "reason": "A social.", "booked": True}}])
    final, problems = upload.settle(staged, fields)
    assert len(problems) == 1 and said in problems[0] and problems[0].startswith("Row ")
    assert [row["committee"] for row in final] == [None, 7, 5], "the row keeps what it had"


def test_a_row_the_rules_booked_can_be_moved_given_another_purpose_or_cleared():
    staged = _made([{"committee": 7, "purpose": "Professional Development", "source": "rule"}])
    assert _one(staged) == {"committee": 7, "purpose": "Professional Development", "chose": False}
    assert _one(staged, committee_0="7", purpose_0="Professional Development")["purpose"] == "Professional Development"
    # As the Streamlit table did: a new committee keeps the purpose shown unless that is changed too.
    assert _one(staged, committee_0="5", purpose_0="Professional Development") == {"committee": 5, "purpose": "Professional Development", "chose": False}
    assert _one(staged, committee_0="5", purpose_0="Food & Drink") == {"committee": 5, "purpose": "Food & Drink", "chose": False}
    assert _one(staged, committee_0="7", purpose_0="-")["purpose"] is None
    assert _one(staged, committee_0="") == {"committee": None, "purpose": None, "chose": False}


def test_a_row_haiku_booked_keeps_haikus_purpose_unless_the_committee_is_corrected():
    staged = _made([{"committee": 5, "purpose": "Formal", "source": "llm", "rule": "Model: the spring formal",
                     "haiku": {"pick": 5, "confidence": 91, "reason": "the spring formal", "booked": True}}])
    assert _one(staged, committee_0="5") == {"committee": 5, "purpose": "Formal", "chose": False}
    assert _one(staged, committee_0="7") == {"committee": 7, "purpose": "Professional Development", "chose": False}
    assert _one(staged, committee_0="") == {"committee": None, "purpose": None, "chose": False}


def test_what_was_chosen_comes_back_chosen_and_the_figures_follow(visit, never_written):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    page = browser.post(PAGE + "/review", data={
        "staged": sealed, f"committee-{DEPOSIT}": "11", f"committee-{CANVA}": "9", f"purpose-{CANVA}": "Marketing",
        f"committee-{ROSTER}": "5", f"purpose-{ROSTER}": "Food & Drink", f"committee-{SCORED}": ""}, headers={"HX-Request": "true"}).text
    assert "3 Review 2 need you" in _bar(page)
    assert "1 of 3 still need a committee." in page and "Save 5 · 2 go to Needs attention" in page
    assert re.search(rf'name="committee-{DEPOSIT}".*?<option value="11" selected>', page, re.S)
    assert re.search(rf'name="purpose-{CANVA}".*?<option value="Marketing" selected>', page, re.S)
    assert re.search(rf'name="committee-{ROSTER}".*?<option value="5" selected>Membership', page, re.S)
    assert re.search(rf'name="committee-{SCORED}".*?<option value="6"\s*>Operations', page, re.S), "a cleared row is shown cleared"
    glance = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page.split('id="glance"', 1)[1].split("</section>", 1)[0])).split())
    assert "Not booked yet −$79.75 Sponsorship / Donation +$250.00 Membership −$64.10 Marketing −$48.00" in glance


# --- Saving ------------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_nobody_but_a_writer_can_save_or_ask_haiku(visit, never_written, person):
    browser = visit(person)
    staged = _made([{"committee": 7, "source": "rule"}], by=f"{person}@example.test")
    assert _post(browser, "/save", staged).status_code == 403 and _post(browser, "/ask", staged).status_code == 403


def test_saving_writes_the_rows_with_the_choices_under_the_writers_name(visit, inserted):
    browser = visit("admin")
    sealed = _sealed(_send(browser).text)
    done = browser.post(PAGE + "/save", data={
        "staged": sealed, f"committee-{DEPOSIT}": "11", f"committee-{CANVA}": "9", f"purpose-{CANVA}": "-",
        f"committee-{ROSTER}": "5", f"purpose-{ROSTER}": "Food & Drink"})
    assert done.status_code == 303 and done.headers["location"] == PAGE + "?saved=1"
    records, file_name, actor = inserted[0]
    assert (file_name, actor, len(inserted)) == (FILE, "treasurer", 1)
    assert [(r["budget_category"], r["purpose"]) for r in records] == [
        (5, "Food & Drink"), (6, "Meeting Food"), (9, None), (None, None), (11, None)]


def test_a_bad_choice_saves_nothing_and_keeps_what_was_chosen(visit, inserted):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    answer = browser.post(PAGE + "/save", data={"staged": sealed, f"committee-{DEPOSIT}": "11", f"committee-{CANVA}": "999"})
    assert answer.status_code == 422 and inserted == []
    assert f"Nothing was saved. Row {CANVA + 1} (Canva): that is not one of the committees." in html.unescape(answer.text)
    assert re.search(rf'name="committee-{DEPOSIT}".*?<option value="11" selected>', answer.text, re.S)
    assert _sealed(answer.text), "the statement is still on the page to correct and save"


def test_a_failed_save_says_nothing_was_written_and_keeps_the_page(visit, monkeypatch):
    monkeypatch.setattr(importer.repo, "insert_transactions",
                        lambda *a, **k: UploadReceipt(error="OperationalError: database is locked"))
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    answer = browser.post(PAGE + "/save", data={"staged": sealed, f"committee-{DEPOSIT}": "11"})
    assert answer.status_code == 502
    assert "Saving failed — nothing was written. OperationalError: database is locked" in html.unescape(answer.text)
    assert re.search(rf'name="committee-{DEPOSIT}".*?<option value="11" selected>', answer.text, re.S)
    assert browser.get(PAGE + "?saved=1").text.count("Upload another statement") == 0


def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president(visit):
    import app as site
    import identity as who

    before = _books()
    site.app.dependency_overrides[who.writer] = who.current
    try:
        browser = visit("president")
        staged = _made([{"committee": 7, "purpose": None, "source": "rule"}], by="president@example.test")
        answer = _post(browser, "/save", staged)
        assert answer.status_code == 502 and "nothing was written" in answer.text and "read-only" in answer.text
        asked = _post(browser, "/ask", staged | {"rows": _made([{}])["rows"]})
        assert asked.status_code == 200 and "Nothing was sent." in asked.text
    finally:
        site.app.dependency_overrides.clear()
    assert _books() == before


def test_too_many_fields_is_refused_before_anything_is_read(visit, never_written, monkeypatch):
    monkeypatch.setattr(importer, "MOST_FIELDS", 3)
    answer = visit("treasurer").post(PAGE + "/save", data={"staged": "x", "a": "1", "b": "2", "c": "3", "d": "4"})
    assert answer.status_code == 413


def test_a_real_save_lands_in_the_books_once(visit, fresh_sample):
    rows_before, files_before = _books()
    audit_before = len(repo.load_audit(5000))
    browser = visit("treasurer")
    export = _statement()
    sealed = _sealed(_send(browser, export).text)
    choices = {"staged": sealed, f"committee-{DEPOSIT}": "11", f"committee-{CANVA}": "9", f"committee-{ROSTER}": "5", f"purpose-{ROSTER}": "Food & Drink"}
    assert browser.post(PAGE + "/save", data=choices).headers["location"] == PAGE + "?saved=1"

    assert _books() == (rows_before + 5, files_before + 1)
    mine = repo.load_transactions()
    mine = mine[mine["source_file"] == FILE].sort_values("transaction_date")
    stored = [(None if pd.isna(c) else int(c), None if pd.isna(p) else p) for c, p in zip(mine["budget_category"], mine["purpose"])]
    assert stored == [(5, "Food & Drink"), (6, "Meeting Food"), (9, None), (None, None), (11, None)]
    marker = repo.load_uploaded_files().set_index("file_name").loc[FILE]
    assert marker["uploaded_by"] == TREASURER and int(marker["row_count"]) == 5
    log = repo.load_audit(5000).head(len(repo.load_audit(5000)) - audit_before)
    assert set(log["action"]) == {"insert"} and set(log["actor"]) == {TREASURER} and len(log) == 5

    # Stage 4: what was saved, read back from the books.
    done = browser.get(PAGE + "?saved=1").text
    assert f"Saved 5 transaction(s) from {FILE}." in done
    assert _bar(done).startswith(f"{FILE} Stage 4 of 4 ✓ Import (done) 5 new · 2 already in ✓ Categorize (done) 2 by rules · Haiku not used "
                                 "✓ Review (done) Saved · 1 in Needs attention 4 AI check")
    assert '<a class="btn" href="/transactions/review?view=uncategorized">1 waiting in Needs attention</a>' in done
    assert "Upload another statement" in done and "What is never sent" in done, "the AI check is on the page"
    start = browser.get(PAGE).text
    assert "New statement" in _bar(start) and f"<b>{FILE}</b>" in start and "1 still need you" in start

    # Sent a second time (the back button), the database's own index refuses every row.
    again = browser.post(PAGE + "/save", data=choices)
    assert again.status_code == 303 and _books() == (rows_before + 5, files_before + 1)
    assert f"Saved 0 transaction(s) from {FILE}. 5 rejected as duplicates by the database." in browser.get(PAGE + "?saved=1").text
    # And read again from the file, there is nothing new in it.
    assert "Every row in this file is already in the books." in _send(browser, export).text


def test_the_saved_page_needs_a_save(visit, never_written):
    assert "New statement" in _bar(visit("treasurer").get(PAGE + "?saved=1").text)


# --- Haiku -------------------------------------------------------------------------------


def _answers(staged: dict, picks: dict[int, tuple[int | None, float, str]]):
    """A finished run over this statement's rows in which Haiku answered `picks` (row: committee, confidence, reason)."""
    clean = upload._records(staged)
    run = categorize_records(clean, dues=dues.schedule_from_terms(repo.load_terms()))
    for index, (committee, confidence, reason) in picks.items():
        answer = Classification(committee_id=committee, purpose="Food & Drink" if committee == 5 else None,
                                rule=f"Model: {reason}", confidence=confidence, source="llm")
        run.llm.classifications[index] = answer
        if committee is not None and confidence >= 0.75:
            run.classifications[index] = answer
    run.llm = LLMOutcome(classifications=run.llm.classifications, batches_attempted=1)
    report = model_runs.RunReport(started=True, run_id=4, rows_sent=len(run.residual), saved=len(picks), cost_usd=0.0021)
    return run, report


def test_reading_a_file_never_reaches_the_model_even_when_it_is_on(visit, never_written, monkeypatch):
    monkeypatch.setattr(upload.settings, "llm_enabled", lambda: True)
    browser = visit("treasurer")
    page = _send(browser).text
    assert "Stage 2 of 4" in _bar(page) and "3 left after the rules" in _bar(page)
    assert "Ask Haiku about the 3 row(s) the rules left?" in page
    assert re.search(r'formaction="/transactions/import/ask">Ask Haiku about 3 row\(s\) · at most \$\d+\.\d{3}</button>', page)
    for label, value in (("Rows in the file", "7"), ("Already in the books, skipped", "2"), ("New, booked by the rules", "2 of 5"), ("Rules couldn&#39;t settle", "3")):
        assert re.search(rf'{label}</span><span class="metric-value">{value}<', page)
    assert "Haiku this month" in page and 'action="/transactions/import/save"' not in page
    # Skipping goes on to the review, where Haiku can still be asked.
    skipped = browser.post(PAGE + "/review", data={"staged": _sealed(page), "skip": "1"}).text
    assert "Stage 3 of 4" in _bar(skipped) and "Haiku didn't run for this upload." in html.unescape(skipped)
    assert 'formaction="/transactions/import/ask">Ask Haiku about 3 row(s)' in skipped
    assert upload.unseal(_sealed(skipped), TREASURER)["skip"] is True
    # The President is offered the skip and not the run.
    theirs = _send(visit("president")).text
    assert "Skip, I'll do them" in html.unescape(theirs) and "formaction" not in theirs and "<form" in theirs


def test_with_the_model_off_there_is_no_haiku_step(visit, never_written):
    page = _send(visit("treasurer")).text
    assert "Stage 3 of 4" in _bar(page) and "Haiku is switched off here, so the rules' results are all there is." in html.unescape(page)
    assert 'formaction="/transactions/import/ask"' not in page


def test_asking_haiku_books_what_it_is_sure_of_and_suggests_the_rest(visit, monkeypatch):
    asked = []
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    staged = upload.unseal(sealed, TREASURER)

    def run(actor, records, dues=None):
        asked.append((actor, records))
        return _answers(staged, {CANVA: (9, 0.91, "design <b>software</b>"), CANVA_TOO: (9, 0.62, "probably design software"), DEPOSIT: (None, 0.2, "")})

    monkeypatch.setattr(upload.repo, "run_categorizer", run)
    page = browser.post(PAGE + "/ask", data={"staged": sealed}).text
    actor, records = asked[0]
    assert actor == TREASURER and len(asked) == 1
    assert all(set(record) == {"transaction_date", "amount", "details", "account", "natural_key"} for record in records), "nothing decided is sent"
    assert "Haiku answered 3 of 3 row(s) for $0.0021." in page
    assert "2 by rules · 1 by Haiku" in _bar(page) and "2 need you" in _bar(page)

    booked = page.split('id="by-haiku"', 1)[1].split("</details>", 1)[0]
    assert "Haiku was at least 75% sure of these 1 and booked them." in booked
    assert "91%" in booked and "design &lt;b&gt;software&lt;/b&gt;" in booked and "<b>software</b>" not in booked
    assert re.search(rf'name="committee-{CANVA}".*?<option value="9" selected>Marketing', booked, re.S)
    # The one it was unsure of stays with the person, Haiku's pick offered first.
    unsure = page.split(f'data-row="{CANVA_TOO}"', 1)[1].split("</li>", 1)[0]
    assert "Haiku 62%" in unsure and "probably design software" in unsure
    assert re.search(rf'name="pick-{CANVA_TOO}" value="9"\s*><span>Marketing', unsure)
    assert "No suggestion" in page.split(f'data-row="{DEPOSIT}"', 1)[1].split("</li>", 1)[0]

    again = upload.unseal(_sealed(page), TREASURER)
    assert again["rows"][CANVA]["committee"] == 9 and again["rows"][CANVA]["source"] == "llm" and again["haiku"]["rows"] == 3
    # The same statement is not sent twice.
    second = browser.post(PAGE + "/ask", data={"staged": _sealed(page)}).text
    assert "Haiku has already looked at this statement. Nothing was sent." in second and len(asked) == 1


def test_a_row_the_person_already_chose_keeps_that_choice_when_haiku_answers(visit, monkeypatch):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    staged = upload.unseal(sealed, TREASURER)
    monkeypatch.setattr(upload.repo, "run_categorizer", lambda actor, records, dues=None: _answers(
        staged, {CANVA: (9, 0.95, "design software"), CANVA_TOO: (8, 0.95, "catering for a meeting")}))
    page = browser.post(PAGE + "/ask", data={"staged": sealed, f"committee-{CANVA}": "7"}).text
    again = upload.unseal(_sealed(page), TREASURER)
    assert again["rows"][CANVA]["committee"] is None and again["rows"][CANVA]["haiku"] == {
        "pick": 9, "confidence": 95, "reason": "design software", "booked": False}
    # Haiku's pick on a retired line is booked where that line folded, as the insert would store it.
    assert (again["rows"][CANVA_TOO]["committee"], again["rows"][CANVA_TOO]["purpose"]) == (6, "Meeting Food")
    assert re.search(rf'name="committee-{CANVA}".*?<option value="7" selected>Consulting', page, re.S)
    final, problems = upload.settle(again, {f"committee-{CANVA}": "7"})
    assert problems == [] and final[CANVA]["committee"] == 7 and final[CANVA_TOO]["committee"] == 6
    counts = upload.tally(again, final)
    assert (counts["by_haiku"], counts["by_you"], counts["by_rules"], counts["left"]) == (1, 1, 2, 1)


def test_a_run_that_was_refused_says_why_and_changes_nothing(visit, monkeypatch):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    monkeypatch.setattr(upload.repo, "run_categorizer", lambda actor, records, dues=None: (
        None, model_runs.RunReport(refusal="This month's model budget is used up.")))
    page = browser.post(PAGE + "/ask", data={"staged": sealed, f"committee-{DEPOSIT}": "11"}).text
    assert "Nothing was sent. This month's model budget is used up." in html.unescape(page)
    assert upload.unseal(_sealed(page), TREASURER)["haiku"] is None
    assert re.search(rf'name="committee-{DEPOSIT}".*?<option value="11" selected>', page, re.S)
    # And with nothing stubbed, the shared run itself refuses while the model is off.
    monkeypatch.undo()
    assert "Nothing was sent." in browser.post(PAGE + "/ask", data={"staged": sealed}).text


def test_a_run_with_problems_is_said_as_a_warning(visit, monkeypatch):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    staged = upload.unseal(sealed, TREASURER)

    def run(actor, records, dues=None):
        model_run, report = _answers(staged, {CANVA: (9, 0.9, "design software")})
        report.batches_failed, report.errors = 1, ["batch 2 timed out", "batch 3 bad JSON", "a third"]
        return model_run, report

    monkeypatch.setattr(upload.repo, "run_categorizer", run)
    page = browser.post(PAGE + "/ask", data={"staged": sealed}).text
    assert '<p class="notice warn" role="status">Haiku answered 1 of 3 row(s) for $0.0021. Problems: batch 2 timed out; batch 3 bad JSON</p>' in page


# --- The statements already in the books -------------------------------------------------


def test_each_stored_statement_shows_how_far_it_has_got(fresh_sample, monkeypatch):
    transactions = repo.load_transactions()
    listed = upload.statements(transactions)[0]
    blank = int(transactions["budget_category"].isna().sum())
    assert listed["name"] == "sandbox_seed.csv" and listed["total"] == len(transactions)
    assert listed["imported"] == {"fill": 100, "text": "Done", "done": True, "needs": False}
    assert listed["review"]["text"] == f"{blank} still need you" and listed["review"]["needs"] and listed["ai"]["text"] == "Not run"

    charges = transactions[transactions["budget_category"].notna()].head(2)
    reviews = [{"transaction_id": int(row.transactionid), "booked_committee_id": int(row.budget_category), "verdict": verdict,
                "suggested_committee_id": None, "confidence": 0.8, "reason": "", "message_to_vp": None, "status": status,
                "run_id": None, "model": "made-up-for-a-test", "prompt_version": "test"}
               for row, (verdict, status) in zip(charges.itertuples(), [("fits", "resolved"), ("question", "open")])]
    assert data.backend().insert_spend_reviews(reviews, TREASURER).updated == 2
    data.forget()
    assert upload.statements(repo.load_transactions())[0]["ai"] == {"fill": 50, "text": "1 flag(s) open", "done": False, "needs": True}

    def missing():
        raise RuntimeError("no such table: spend_reviews")

    monkeypatch.setattr(repo, "load_spend_reviews", missing)
    assert upload.statements(repo.load_transactions())[0]["ai"]["text"] == "Not available yet"


def test_the_saved_page_opens_while_ai_flags_are_open(visit, fresh_sample):
    """
    Live, 2026-12-23: the first import on production saved its 131 rows and then showed
    "Internal Server Error". The page lists the open AI flags, and their answers were not passed to it.
    """
    charge = repo.load_transactions().query("budget_category.notna()").iloc[0]
    flag = {"transaction_id": int(charge.transactionid), "booked_committee_id": int(charge.budget_category), "verdict": "question",
            "suggested_committee_id": None, "confidence": 0.8, "reason": "Asked in a test", "message_to_vp": None, "status": "open",
            "run_id": None, "model": "made-up-for-a-test", "prompt_version": "test"}
    assert data.backend().insert_spend_reviews([flag], TREASURER).updated == 1
    data.forget()
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    assert browser.post(PAGE + "/save", data={"staged": sealed}).headers["location"] == PAGE + "?saved=1"
    done = browser.get(PAGE + "?saved=1")
    assert done.status_code == 200 and "Asked in a test" in done.text
    for label in aicheck.CLOSINGS.values():
        assert label in done.text


# --- What the bank said ------------------------------------------------------------------

BALANCE = PAGE + "/balance"


@pytest.fixture
def balances_never_written(monkeypatch):
    calls = []
    monkeypatch.setattr(importer.repo, "record_statement_balance", lambda *a, **k: calls.append((a, k)))
    return calls


def _recorded() -> list[dict]:
    data.forget()
    frame = repo.load_statement_balances()
    return [] if frame.empty else frame[frame["source_file"] == FILE].to_dict("records")


def test_a_read_statement_knows_its_account_its_days_and_what_it_adds_up_to(never_written):
    staged = upload.stage(FILE, _csv(NEW), TREASURER)
    assert staged["bank"] == {"account": "Wells Fargo", "first": "2027-01-04", "last": "2027-01-08", "total": 58.15}
    assert upload.bank_of(staged["bank"])["total"] == upload.Decimal("58.15")
    for broken in (None, {}, staged["bank"] | {"account": "Somebody else's"}, staged["bank"] | {"first": "2027-02-01"},
                   staged["bank"] | {"total": "lots"}):
        assert upload.bank_of(broken) is None and upload.balance_card(broken) is None


@pytest.mark.parametrize("typed, read", [("4,512.07", "4512.07"), ("$300", "300"), (" 0 ", "0"), ("-12.5", "-12.5")])
def test_a_balance_is_read_as_dollars_and_cents(typed, read):
    assert upload.balance_typed(typed) == upload.Decimal(read)


@pytest.mark.parametrize("typed", ["", "lots", "12.345", "1e400", "NaN", "100000000"])
def test_anything_else_is_not_a_balance(typed):
    assert upload.balance_typed(typed) is None


def test_after_a_save_the_bank_balance_ties_the_file_to_the_bank(visit, fresh_sample):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser, _csv(NEW)).text)
    assert browser.post(PAGE + "/save", data={"staged": sealed}).headers["location"] == PAGE + "?saved=1"
    done = browser.get(PAGE + "?saved=1").text
    assert "What did the bank say you had?" in done and "Balance after the last charge in this file, Fri Jan 8, 2027" in done
    assert f'action="{BALANCE}"' in done and 'name="staged"' not in done.split('id="balance"')[1].split("</section>")[0]
    assert _recorded() == []

    # Whatever else the form carries, the account, the days and the total are the file's own.
    answer = browser.post(BALANCE, data={"balance": "$4,512.07", "account": "Venmo", "first": "2020-01-01", "total": "0"})
    assert answer.status_code == 303 and answer.headers["location"] == PAGE + "?saved=1"
    [row] = _recorded()
    assert (row["account"], str(row["period_start"])[:10], str(row["period_end"])[:10]) == ("Wells Fargo", "2027-01-04", "2027-01-08")
    assert (float(row["closing_balance"]), float(row["opening_balance"])) == (4512.07, 4453.92)
    assert "Wells Fargo" in browser.get(PAGE + "?saved=1").text, "what the check found is said on the page"

    # Typed again, it corrects the same period: one row, not two.
    assert browser.post(BALANCE, data={"balance": "4600"}).status_code == 303
    [row] = _recorded()
    assert float(row["closing_balance"]) == 4600.0


def test_a_file_with_nothing_new_still_takes_the_balance(visit, fresh_sample):
    browser = visit("treasurer")
    export = _csv(_stored(3))
    page = _send(browser, export).text
    card = page.split('id="balance"')[1].split("</section>")[0]
    assert "What did the bank say you had?" in card and 'name="staged"' in card
    staged = upload.unseal(_sealed(page), TREASURER)
    answer = browser.post(BALANCE, data={"staged": _sealed(page), "balance": "1000"})
    assert answer.status_code == 303 and answer.headers["location"] == PAGE
    [row] = _recorded()
    assert float(row["closing_balance"]) == 1000.0
    assert float(row["opening_balance"]) == pytest.approx(1000.0 - staged["bank"]["total"])
    assert str(row["period_end"])[:10] == staged["bank"]["last"]


@pytest.mark.parametrize("typed, said", [("", "Enter the balance first."), ("about 4k", "Enter the balance as dollars and cents")])
def test_a_balance_that_is_not_an_amount_saves_nothing_and_comes_back(visit, never_written, balances_never_written, typed, said):
    browser = visit("treasurer")
    page = _send(browser, _csv(_stored(3))).text
    answer = browser.post(BALANCE, data={"staged": _sealed(page), "balance": typed})
    assert answer.status_code == 422 and said in answer.text and balances_never_written == []
    assert f'name="balance" value="{typed}"' in answer.text and 'aria-invalid="true"' in answer.text


def test_with_no_statement_there_is_no_balance_to_record(visit, never_written, balances_never_written):
    browser = visit("treasurer")
    assert browser.post(BALANCE, data={"balance": "100"}).status_code == 409
    assert browser.post(BALANCE, data={"balance": "100", "staged": "not-signed-by-this-site"}).status_code == 422
    theirs = upload.seal(upload.stage(FILE, _csv(NEW), "someone-else@example.test"))
    assert browser.post(BALANCE, data={"balance": "100", "staged": theirs}).status_code == 422
    older = upload.seal(_made([{}]))                 # staged before balances were asked for: no span to tie
    assert browser.post(BALANCE, data={"balance": "100", "staged": older}).status_code == 409
    assert balances_never_written == []


@pytest.mark.parametrize("person", ["president", "vp", "member"])
def test_only_a_writer_records_a_balance(visit, never_written, balances_never_written, person):
    sealed = upload.seal(upload.stage(FILE, _csv(_stored(3)), "president@example.test"))
    assert visit(person).post(BALANCE, data={"staged": sealed, "balance": "100"}).status_code == 403
    assert balances_never_written == []


def test_the_president_reads_a_file_and_is_not_asked_for_a_balance(visit, never_written):
    page = _send(visit("president"), _csv(_stored(3))).text
    assert "Every row in this file is already in the books." in page and "What did the bank say you had?" not in page
