"""
Dues > Roster: who gets it, reading a membership list, saving it, the six lists,
confirming a likely match, and the two downloads.

The sample data has no roster. Tests that only read are given one through
`repo.load_members`; tests that save use the sample database and put it back.
"""

from __future__ import annotations

import html
import io
import re

import pandas as pd
import pytest

import data
import membership
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain import dues as dues_domain
from ais_fmd.domain import roster as roster_domain
from ais_fmd.domain.terms import term_id_for_semester

PAGE = "/dues/roster"
SEMESTER = "Fall 2026"
HERE = PAGE + "?semester=Fall+2026"
TREASURER = "treasurer@example.test"
FILE = "members-fall-2026.csv"
CLAIM = "I certify that I have completed the dues transaction"
UNPAID = [("Marcus", "Bell", "Yes"), ("Lena", "Fischer", ""), ("Tomas", "Rivera", "Yes")]


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture
def fresh_sample():
    """
    For a test that really writes: the sample data is put back afterwards. Reseeding
    leaves the roster table alone, so the roster is emptied here first.
    """
    term = _term()
    yield
    data.backend().replace_members(term, [], "", "test")
    data.reseed()


def _term() -> str:
    return term_id_for_semester(repo.load_bundle().terms, SEMESTER)


def _payers() -> pd.DataFrame:
    bundle = repo.load_bundle()
    return dues_domain.payer_roster(bundle.transactions, bundle.terms, SEMESTER)


def _once() -> str:
    """A payer with exactly one payment: the only kind a near-miss can be proposed for."""
    payers = _payers()
    return str(payers[payers["Payments"] == 1]["Payer"].iloc[0])


def _sheet_rows() -> list[dict]:
    """
    A membership sheet for the sample's Fall 2026: every payer but two under their own
    name, the one-payment payer under a shortened first name, and three who never paid.
    """
    once = _once()
    names = [name for name in _payers()["Payer"] if name != once]
    rows = []
    for position, name in enumerate(names[:-2]):
        first, _, last = name.partition(" ")
        rows.append({"First Name": first, "Last Name": last, "UF Email": "" if position == 1 else f"{first.lower()}@ufl.example",
                     "UFID": f"0{position:07d}", CLAIM: "Yes"})
    first, _, last = once.partition(" ")
    rows.append({"First Name": first[:3], "Last Name": last, "UF Email": "short@ufl.example", "UFID": "09999999", CLAIM: ""})
    for first, last, says in UNPAID:
        rows.append({"First Name": first, "Last Name": last, "UF Email": f"{first.lower()}@ufl.example", "UFID": "", CLAIM: says})
    return rows


def _csv(rows: list[dict] | None = None) -> bytes:
    return pd.DataFrame(_sheet_rows() if rows is None else rows).to_csv(index=False).encode()


def _send(browser, content: bytes | None = None, name: str = FILE, semester: str = SEMESTER, **more):
    files = {"list": (name, _csv() if content is None else content, "text/csv")}
    return browser.post(PAGE, data={"semester": semester}, files=files, **more)


def _sealed(page: str) -> str:
    found = re.search(r'name="staged" value="([^"]+)"', page)
    assert found, "the page carries the list that was read"
    return html.unescape(found.group(1))


def _staged(by: str = TREASURER) -> dict:
    return membership.stage(FILE, _csv(), SEMESTER, _term(), by)


def _members_as_stored(staged: dict) -> pd.DataFrame:
    return pd.DataFrame([
        {"full_name": m["full_name"], "match_key": m["match_key"], "alt_keys": ",".join(m["alt_keys"]) or None,
         "preferred_name": m["preferred_name"] or None, "claims_paid": int(m["claims_paid"]),
         "email": m["email"] or None, "ufid": m["ufid"] or None}
        for m in membership.to_store(staged)
    ])


@pytest.fixture
def with_roster(monkeypatch):
    """Fall 2026 has the sheet above as its roster; every other term has none."""
    stored = _members_as_stored(_staged())
    term = _term()
    monkeypatch.setattr(repo, "load_members", lambda term_id=None: stored if term_id == term else stored.iloc[0:0])
    return stored


@pytest.fixture
def never_written(monkeypatch):
    """The two writes, watched: a test that should write nothing checks this stays empty."""
    calls: list[tuple] = []

    def replace(term_id, members, source_file, actor):
        calls.append(("replace", term_id, members, source_file, actor))
        return UpdateResult(updated=len(members))

    def alias(term_id, match_key, alias_key, actor):
        calls.append(("alias", term_id, match_key, alias_key, actor))
        return UpdateResult(updated=1)

    monkeypatch.setattr(repo, "replace_members", replace)
    monkeypatch.setattr(repo, "add_member_alias", alias)
    return calls


def _text(page: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


def _column(page: str, label: str) -> list[str]:
    return [html.unescape(cell).strip() for cell in re.findall(rf'<td[^>]*data-label="{label}"[^>]*>(.*?)</td>', page, re.S)]


def _names(page: str) -> list[str]:
    body = page[page.index('<div id="list">'):]
    return [html.unescape(name) for name in re.findall(r'<th scope="row">(.*?)</th>', body) if name != "Total"]


# --- Who gets it -------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp"])
def test_a_member_and_a_vp_are_refused_everything(visit, never_written, with_roster, person):
    browser = visit(person)
    sealed = membership.seal(_staged(by=browser.cookies and f"{'member' if person == 'member' else 'membership'}@example.test"))
    assert browser.get(HERE).status_code == 403
    assert _send(browser).status_code == 403
    assert browser.post(PAGE + "/save", data={"staged": sealed}).status_code == 403
    assert browser.post(PAGE + "/alias", data={"semester": SEMESTER, "member": "x", "seen": "x"}).status_code == 403
    for name in ("unpaid", "claims"):
        assert browser.get(f"{PAGE}/{name}.csv?semester=Fall+2026").status_code == 403
    assert never_written == []


def test_the_president_reads_it_and_can_change_nothing(visit, never_written, with_roster):
    browser = visit("president")
    page = browser.get(HERE)
    assert page.status_code == 200 and "this page is read-only for you" in page.text
    assert "On the roster" in page.text and 'action="/dues/roster/save"' not in page.text

    likely = browser.get(HERE + "&view=likely").text
    assert "Likely matches (1)" in likely and 'action="/dues/roster/alias"' not in likely and ">Confirm<" not in likely

    read = _send(browser)
    assert read.status_code == 200 and "Read <b>" in read.text
    assert 'name="staged"' not in read.text and "Save roster for" not in read.text

    sealed = membership.seal(_staged(by="president@example.test"))
    assert browser.post(PAGE + "/save", data={"staged": sealed}).status_code == 403
    pair = membership.likely(membership.reconcile(repo.load_bundle(), SEMESTER, with_roster))[0]
    refused = browser.post(PAGE + "/alias", data={"semester": SEMESTER, "member": pair["key"], "seen": pair["alias"]})
    assert refused.status_code == 403 and never_written == []
    assert browser.get(f"{PAGE}/unpaid.csv?semester=Fall+2026").status_code == 200


def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president(visit, fresh_sample):
    import app as site
    import identity as who

    term = _term()
    site.app.dependency_overrides[who.writer] = who.current
    try:
        browser = visit("president")
        answer = browser.post(PAGE + "/save", data={"staged": membership.seal(_staged(by="president@example.test"))})
        assert answer.status_code == 502 and "Could not save the roster" in answer.text and "read-only" in answer.text
    finally:
        site.app.dependency_overrides.clear()
    data.forget()
    assert repo.load_members(term).empty


@pytest.mark.parametrize("person", ["treasurer", "admin"])
def test_the_treasurer_and_the_admin_get_the_whole_page(visit, with_roster, person):
    page = visit(person).get(HERE).text
    assert "this page is read-only" not in page and 'enctype="multipart/form-data"' in page
    assert 'action="/dues/roster/alias"' in visit(person).get(HERE + "&view=likely").text


def test_a_post_from_another_site_is_refused(visit, never_written, with_roster):
    browser = visit("treasurer")
    sealed = membership.seal(_staged())
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert _send(browser, headers=headers).status_code == 403
        assert browser.post(PAGE + "/save", data={"staged": sealed}, headers=headers).status_code == 403
        assert browser.post(PAGE + "/alias", data={"semester": SEMESTER, "member": "x", "seen": "x"}, headers=headers).status_code == 403
    assert never_written == []


# --- Before there is a roster ------------------------------------------------------------


def test_without_a_roster_the_page_asks_for_one(visit):
    page = visit("treasurer").get(HERE).text
    assert "No roster stored for Fall 2026" in page and "Upload a membership list above to see who has not paid." in page
    assert re.search(r'<details[^>]*id="upload"[^>]*open', page), "the upload is open when there is nothing else to show"
    assert "On the roster" not in page and 'class="tabs' not in page.split("<main", 1)[1].split('id="upload"', 1)[1]


def test_the_semester_asked_for_is_the_one_shown_and_an_unknown_one_falls_back(visit):
    browser = visit("treasurer")
    assert "No roster stored for Fall 2025" in browser.get(PAGE + "?semester=Fall+2025").text
    assert "No roster stored for Fall 2026" in browser.get(PAGE + "?semester=Winter+1999").text


# --- Reading a list ----------------------------------------------------------------------


def test_reading_a_list_shows_it_and_saves_nothing(visit, never_written):
    page = _send(visit("treasurer"))
    assert page.status_code == 200
    text = _text(page.text)
    count = len(_sheet_rows())
    assert f"Read {count} members from column First Name + Last Name ." in text
    assert f"The first 10 are shown; {count - 10} more were read." in text
    assert "Saving replaces the whole roster for Fall 2026 . A name not in this file is treated as having left." in text
    assert "Save roster for Fall 2026" in text and FILE in text
    staged = membership.unseal(_sealed(page.text), TREASURER)
    assert staged["semester"] == SEMESTER and staged["term"] == _term() and len(staged["members"]) == count
    assert never_written == [] and repo.load_members(_term()).empty


def test_every_cell_is_read_as_text(visit):
    """A UFID keeps its leading zero and an empty cell stays empty, where numbers would give 1234567 and "nan"."""
    staged = _staged()
    by_name = {m["full_name"]: m for m in membership.to_store(staged)}
    second = _sheet_rows()[1]
    member = by_name[f"{second['First Name']} {second['Last Name']}"]
    assert member["ufid"] == "00000001" and member["email"] == ""
    assert by_name["Marcus Bell"]["ufid"] == "" and by_name["Marcus Bell"]["claims_paid"] is True
    assert by_name["Lena Fischer"]["claims_paid"] is False
    assert "nan" not in {value for m in by_name.values() for value in (m["email"], m["ufid"], m["preferred_name"])}


def test_blank_and_repeated_names_are_skipped_and_said(visit, never_written):
    rows = _sheet_rows()
    page = _text(_send(visit("treasurer"), _csv(rows + [rows[0], {key: "" for key in rows[0]}])).text)
    assert "2 row(s) skipped: blank or duplicate names." in page and f"Read {len(rows)} members" in page


def test_a_preferred_name_becomes_another_way_to_match(visit):
    rows = [{"First Name": "Katherine", "Last Name": "Sullivan", "Preferred Name": "Kate", "Email": "k@ufl.example"}]
    staged = membership.stage("m.csv", _csv(rows), SEMESTER, _term(), TREASURER)
    member = membership.to_store(staged)[0]
    assert member["full_name"] == "Katherine Sullivan" and member["preferred_name"] == "Kate"
    assert roster_domain.match_key("Kate Sullivan") in member["alt_keys"]
    one_column = membership.stage("m.csv", _csv([{"Name": "Katherine Sullivan"}]), SEMESTER, _term(), TREASURER)
    assert one_column["column"] == "Name" and len(one_column["members"]) == 1


def test_an_excel_sheet_is_read_the_same_way(visit, never_written):
    book = io.BytesIO()
    pd.DataFrame(_sheet_rows()).to_excel(book, index=False)
    page = _send(visit("treasurer"), book.getvalue(), "members.xlsx")
    assert page.status_code == 200
    assert membership.unseal(_sealed(page.text), TREASURER)["members"] == _staged()["members"]


@pytest.mark.parametrize("content, name, said", [
    (pd.DataFrame([{"Email": "a@ufl.example", "UFID": "1"}]).to_csv(index=False).encode(), FILE, "No name column found."),
    (b"First Name,Last Name\n", FILE, "The file contains no rows."),
    (b"First Name,Last Name\n,\n", FILE, "No usable names found in the file."),
    (b"", FILE, "EmptyDataError"),
    (b"not a workbook", "members.xlsx", "Could not read that file"),
    (_csv([{"Name": "A B"}]), "members.txt", "Choose the membership sheet as a CSV or Excel (.xlsx) file."),
    (_csv([{"Name": "A B"}]), "members.xls", "Choose the membership sheet as a CSV or Excel (.xlsx) file."),
])
def test_a_list_that_cannot_be_used_says_why(visit, never_written, content, name, said):
    page = _send(visit("treasurer"), content, name)
    assert page.status_code == 422 and said in _text(page.text)
    assert 'name="staged"' not in page.text and never_written == []


def test_sending_no_file_asks_for_one(visit, never_written):
    page = visit("treasurer").post(PAGE, data={"semester": SEMESTER})
    assert page.status_code == 422 and "No file was chosen" in page.text and never_written == []


def test_a_file_too_large_is_refused(visit, never_written):
    page = _send(visit("treasurer"), b"Name\n" + b"A B\n" * (membership.MOST_BYTES // 4 + 10))
    assert page.status_code == 413 and "That file is too large." in page.text


def test_more_names_than_a_roster_holds_is_refused(visit, never_written, monkeypatch):
    monkeypatch.setattr(membership, "MOST_MEMBERS", 5)
    page = _send(visit("treasurer"))
    assert page.status_code == 422 and "The most is 5." in page.text and 'name="staged"' not in page.text


def test_a_semester_the_site_does_not_have_is_refused(visit, never_written):
    page = _send(visit("treasurer"), semester="Winter 1999")
    assert page.status_code == 422 and "That is not one of the semesters." in page.text


def test_what_a_file_says_is_shown_as_text(visit, never_written):
    rows = [{"Name": "<b>Bold</b> O'Neil", "Email": '"><script>alert(1)</script>', "UFID": "1"}]
    page = _send(visit("treasurer"), _csv(rows), '<img src=x onerror=alert(1)>.csv').text
    assert "<script>alert(1)" not in page and "<b>Bold</b>" not in page and "<img src=x" not in page
    assert "&lt;b&gt;Bold&lt;/b&gt;" in page


# --- Saving ------------------------------------------------------------------------------


def test_saving_replaces_the_roster_with_what_was_read_under_the_writers_name(visit, never_written):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    answer = browser.post(PAGE + "/save", data={"staged": sealed})
    assert answer.status_code == 303 and answer.headers["location"] == HERE
    (kind, term, members, source, actor), = never_written
    assert (kind, term, source, actor) == ("replace", _term(), FILE, TREASURER)
    assert members == membership.to_store(_staged())
    assert f"Saved {len(members)} members to Fall 2026." in browser.get(HERE).text
    assert "Saved" not in browser.get(HERE).text, "said once"


def test_only_the_signed_list_is_saved_whatever_else_is_sent(visit, never_written):
    browser = visit("treasurer")
    sealed = _sealed(_send(browser).text)
    answer = browser.post(PAGE + "/save", data={"staged": sealed, "semester": "Fall 2025", "term": "FA25", "members": "Mallory"})
    assert answer.status_code == 303
    (_kind, term, members, _source, _actor), = never_written
    assert term == _term() and "Mallory" not in {m["full_name"] for m in members}


@pytest.mark.parametrize("staged", ["", "nonsense", "tampered", "someone-else"])
def test_a_list_this_site_did_not_sign_for_this_person_saves_nothing(visit, never_written, staged):
    if staged == "tampered":
        staged = membership.seal(_staged())[:-6] + "abcdef"
    elif staged == "someone-else":
        staged = membership.seal(_staged(by="admin@example.test"))
    answer = visit("treasurer").post(PAGE + "/save", data={"staged": staged})
    assert answer.status_code == 422 and "That list can no longer be read." in answer.text and never_written == []


def test_a_list_read_for_a_term_that_has_changed_saves_nothing(visit, never_written):
    staged = _staged() | {"term": "SP99"}
    answer = visit("treasurer").post(PAGE + "/save", data={"staged": membership.seal(staged)})
    assert answer.status_code == 422 and never_written == []


def test_a_statement_signed_for_import_is_not_a_roster(visit, never_written):
    import upload

    forged = upload.seal({"by": TREASURER, "rows": [], "members": _staged()["members"], "semester": SEMESTER, "term": _term(), "file": FILE})
    assert visit("treasurer").post(PAGE + "/save", data={"staged": forged}).status_code == 422 and never_written == []


def test_a_save_that_fails_says_so_and_keeps_the_list(visit, monkeypatch):
    monkeypatch.setattr(repo, "replace_members", lambda *a: UpdateResult(error="database is locked <b>"))
    browser = visit("treasurer")
    answer = browser.post(PAGE + "/save", data={"staged": _sealed(_send(browser).text)})
    assert answer.status_code == 502 and "Could not save the roster" in answer.text
    assert "Nothing was changed. database is locked &lt;b&gt;" in answer.text and "Save roster for Fall 2026" in answer.text


def test_a_real_save_replaces_the_whole_roster(visit, fresh_sample):
    browser = visit("treasurer")
    term = _term()
    assert browser.post(PAGE + "/save", data={"staged": _sealed(_send(browser).text)}).status_code == 303
    stored = repo.load_members(term)
    assert len(stored) == len(_sheet_rows()) and set(stored["uploaded_by"]) == {TREASURER} and set(stored["source_file"]) == {FILE}
    page = _text(browser.get(HERE).text)
    assert f"On the roster {len(stored)}" in page and "Likely matches (1)" in page

    fewer = _csv(_sheet_rows()[:3])
    read = _send(browser, fewer)
    assert f"({len(stored)} members now)" in read.text
    assert browser.post(PAGE + "/save", data={"staged": _sealed(read.text)}).status_code == 303
    assert len(repo.load_members(term)) == 3, "a name not in the new file has left"
    assert repo.load_members("FA25").empty if term != "FA25" else True


# --- The roster beside the payments ------------------------------------------------------


def test_the_figures_and_the_notes(visit, with_roster):
    page = _text(visit("treasurer").get(HERE).text)
    result = membership.reconcile(repo.load_bundle(), SEMESTER, with_roster)
    summary = result.summary()
    on_roster = len(_sheet_rows())
    assert summary["expected"] == on_roster and summary["unpaid"] == 4 and summary["disputed"] == 2
    assert f"On the roster {on_roster} Paid {on_roster - 4} Outstanding 4 Collection rate {summary['rate']:.0f}%" in page
    assert f"Collected ${summary['collected']:,.2f}" in page
    assert f"{summary['unmatched_payments']} dues payment(s) totalling ${summary['unmatched_amount']:,.2f} name nobody on this roster." in page
    assert "1 unpaid member(s) look like they match a payment whose name is spelled differently." in page
    assert "2 member(s) certified on the form that they paid, but no payment could be found for them." in page
    for label in ("Has not paid", "Likely matches (1)", "Says they paid (2)", "Credited payments", "Unmatched payments", "Paid more than once"):
        assert label in page


def test_has_not_paid_is_the_chase_list(visit, with_roster):
    page = visit("treasurer").get(HERE).text
    once = _once()
    short = f"{once.split()[0][:3]} {once.split()[1]}"
    assert _names(page) == [short, "Marcus Bell", "Lena Fischer", "Tomas Rivera"], "the roster's own order"
    assert "4</b> members with no payment recorded." in page and "Download chase list (CSV)" in page
    assert _column(page, "Says they paid") == ["", "yes", "", "yes"]
    ordered = visit("treasurer").get(HERE + "&order=-member").text
    assert _names(ordered) == sorted(_names(page), reverse=True) and 'aria-sort="descending"' in ordered
    assert _column(ordered, "UFID")[_names(ordered).index(short)] == "09999999"


def test_says_they_paid_lists_those_with_no_payment_found(visit, with_roster):
    page = visit("treasurer").get(HERE + "&view=claims").text
    assert sorted(_names(page)) == ["Marcus Bell", "Tomas Rivera"] and "ticked the box on the membership form" in page
    assert "Download list (CSV)" in page


def test_credited_and_unmatched_split_the_payments(visit, with_roster):
    browser = visit("treasurer")
    result = membership.reconcile(repo.load_bundle(), SEMESTER, with_roster)
    credited = browser.get(HERE + "&view=credited").text
    unmatched = browser.get(HERE + "&view=unmatched").text
    assert len(_column(credited, "Paid by")) == sum(1 for m in result.matches if m.member)
    assert len(_column(unmatched, "Paid by")) == len(result.unmatched) and set(_column(unmatched, "Matched on")) == {"no match"}
    assert set(_column(credited, "Matched on")) <= {"payer", "memo"} and "" not in _column(credited, "Credited to")
    assert f"${sum(m.amount for m in result.unmatched):,.2f}</td>" in unmatched.split("<tfoot>")[1]
    assert "These payments could not be tied to anyone on the roster." in unmatched

    by_amount = _column(browser.get(HERE + "&view=credited&order=-amount").text.split("<tfoot>")[0], "Amount")
    amounts = [float(a.strip("$").replace(",", "")) for a in by_amount]
    assert amounts == sorted(amounts, reverse=True) and len(amounts) == len(_column(credited, "Paid by"))


def test_paid_more_than_once_counts_the_repeats(visit, with_roster):
    page = visit("treasurer").get(HERE + "&view=repeats").text
    result = membership.reconcile(repo.load_bundle(), SEMESTER, with_roster)
    assert _names(page) == [member.full_name for member, _count, _total in result.duplicates()]
    assert "Usually an installment or a correction" in page and "<tfoot>" in page


def test_a_view_or_an_order_the_page_does_not_have_falls_back(visit, with_roster):
    browser = visit("treasurer")
    plain = _names(browser.get(HERE).text)
    assert _names(browser.get(HERE + "&view=everything").text) == plain
    assert _names(browser.get(HERE + "&order=drop+table").text) == plain
    assert browser.get(HERE + "&view=likely&order=-amount").status_code == 200


def test_no_members_name_is_put_in_an_address(visit, with_roster):
    browser = visit("treasurer")
    for view in membership.VIEWS:
        page = browser.get(f"{HERE}&view={view}").text
        for address in re.findall(r'(?:href|action|hx-get)="([^"]+)"', page):
            for name in ("Bell", "Fischer", "Rivera", _once().split()[1]):
                assert name.lower() not in address.lower(), address


# --- Confirming a likely match -----------------------------------------------------------


def _pair(stored) -> dict:
    return membership.likely(membership.reconcile(repo.load_bundle(), SEMESTER, stored))[0]


def test_a_likely_match_shows_the_member_beside_the_payment(visit, with_roster):
    page = visit("treasurer").get(HERE + "&view=likely").text
    once = _once()
    assert _names(page) == [f"{once.split()[0][:3]} {once.split()[1]}"] and _column(page, "Paid by") == [once]
    assert "Nothing here is credited automatically" in page
    pair = _pair(with_roster)
    assert f'name="member" value="{pair["key"]}"' in page and f'name="seen" value="{pair["alias"]}"' in page


def test_confirming_teaches_the_roster_the_spelling_worked_out_here(visit, never_written, with_roster):
    browser = visit("treasurer")
    pair = _pair(with_roster)
    answer = browser.post(PAGE + "/alias", data={"semester": SEMESTER, "member": pair["key"], "seen": pair["alias"], "alias": "mallory"})
    assert answer.status_code == 303 and answer.headers["location"] == HERE + "&view=likely"
    assert never_written == [("alias", _term(), pair["key"], pair["alias"], TREASURER)]
    assert f"Taught the roster &#39;{_once()}&#39; = {pair['member']}." in browser.get(HERE + "&view=likely").text


@pytest.mark.parametrize("change", [{"seen": "mallory"}, {"member": "nobody here"}, {"member": "marcus bell"}, {"seen": ""}])
def test_a_match_the_page_is_not_offering_saves_nothing(visit, never_written, with_roster, change):
    pair = _pair(with_roster)
    fields = {"semester": SEMESTER, "member": pair["key"], "seen": pair["alias"]} | change
    answer = visit("treasurer").post(PAGE + "/alias", data=fields)
    assert answer.status_code == 409 and "That match is no longer open" in answer.text and never_written == []


def test_confirming_for_a_semester_the_site_does_not_have_is_refused(visit, never_written, with_roster):
    pair = _pair(with_roster)
    answer = visit("treasurer").post(PAGE + "/alias", data={"semester": "Winter 1999", "member": pair["key"], "seen": pair["alias"]})
    assert answer.status_code == 422 and never_written == []


def test_a_confirmation_that_fails_says_so(visit, monkeypatch, with_roster):
    monkeypatch.setattr(repo, "add_member_alias", lambda *a: UpdateResult(error="database is locked"))
    pair = _pair(with_roster)
    answer = visit("treasurer").post(PAGE + "/alias", data={"semester": SEMESTER, "member": pair["key"], "seen": pair["alias"]})
    assert answer.status_code == 502 and "Could not save that alias" in answer.text and "database is locked" in answer.text


def test_a_real_confirmation_credits_the_payment_from_then_on(visit, fresh_sample):
    browser = visit("treasurer")
    term = _term()
    assert browser.post(PAGE + "/save", data={"staged": _sealed(_send(browser).text)}).status_code == 303
    pair = _pair(repo.load_members(term))
    fields = {"semester": SEMESTER, "member": pair["key"], "seen": pair["alias"]}
    assert browser.post(PAGE + "/alias", data=fields).status_code == 303
    stored = repo.load_members(term).set_index("match_key")
    assert pair["alias"] in str(stored.loc[pair["key"], "alt_keys"])
    page = _text(browser.get(HERE + "&view=likely").text)
    assert "Likely matches (0)" in page and "Outstanding 3" in page and "No near-misses to resolve." in page
    # Sent again, there is nothing left to confirm.
    assert browser.post(PAGE + "/alias", data=fields).status_code == 409


# --- The two lists as files --------------------------------------------------------------


def test_the_chase_list_downloads_as_a_file(visit, with_roster):
    answer = visit("treasurer").get(f"{PAGE}/unpaid.csv?semester=Fall+2026")
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/csv")
    assert answer.headers["content-disposition"] == f'attachment; filename="unpaid-{_term()}.csv"'
    assert answer.headers["cache-control"] == "no-store"
    frame = pd.read_csv(io.BytesIO(answer.content), dtype=str, keep_default_na=False)
    assert list(frame.columns) == ["Member", "Email", "UFID", "Says they paid"] and len(frame) == 4
    assert {"Marcus Bell", "Lena Fischer", "Tomas Rivera"} <= set(frame["Member"])

    claims = visit("treasurer").get(f"{PAGE}/claims.csv?semester=Fall+2026")
    assert claims.headers["content-disposition"] == f'attachment; filename="disputed-{_term()}.csv"'
    assert sorted(pd.read_csv(io.BytesIO(claims.content))["Member"]) == ["Marcus Bell", "Tomas Rivera"]


def test_a_cell_that_looks_like_a_formula_is_written_as_text(visit, monkeypatch):
    rows = [{"Name": "=HYPERLINK(1) Smith", "Email": "+1@ufl.example", "UFID": "-5"}, {"Name": "Plain Person", "Email": "p@ufl.example", "UFID": "7"}]
    stored = _members_as_stored(membership.stage("m.csv", _csv(rows), SEMESTER, _term(), TREASURER))
    monkeypatch.setattr(repo, "load_members", lambda term_id=None: stored)
    frame = pd.read_csv(io.BytesIO(visit("treasurer").get(f"{PAGE}/unpaid.csv?semester=Fall+2026").content), dtype=str, keep_default_na=False)
    assert list(frame.iloc[0]) == ["'=HYPERLINK(1) Smith", "'+1@ufl.example", "'-5", ""]
    assert list(frame.iloc[1])[:3] == ["Plain Person", "p@ufl.example", "7"]


def test_there_is_no_file_without_a_roster(visit):
    assert visit("treasurer").get(f"{PAGE}/unpaid.csv?semester=Fall+2026").status_code == 404
    assert visit("treasurer").get(f"{PAGE}/everyone.csv?semester=Fall+2026").status_code in (404, 405)


def test_home_counts_who_paid_as_dues_does(visit, fresh_sample):
    """Home said 15 of 17 while Dues said 13 of 17: it had counted payers who aren't on the roster."""
    rows = [{"full_name": name, "match_key": roster_domain.match_key(name)} for name in ("Nobody Here", "Also Missing")]
    data.backend().replace_members(_term(), rows, "two.csv", "test")
    data.forget()
    browser = visit("treasurer")
    words = " ".join(re.sub(r"<[^>]+>", " ", browser.get("/", params={"semester": SEMESTER}).text).split())
    assert "0 / 2 paid" in words and "0 of 2" in browser.get("/dues", params={"semester": SEMESTER}).text
