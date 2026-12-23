"""
Needs attention > AI check flags: that a run starts only from the button and only
for a writer, that what the model wrote is shown as text, and that closing a flag
changes the flag and nothing else.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone

import pytest

import aicheck
import data
from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import UpdateResult
from ais_fmd.domain import model_runs
from routes import review

PAGE = "/transactions/review"
LIST = PAGE + "?view=ai"
TREASURER = "treasurer@example.test"


@pytest.fixture(autouse=True)
def _sample_data():
    data.backend()
    data.forget()


@pytest.fixture
def reviewed():
    """One finished run in the test database: two charges that fit, and three flags of different kinds."""
    backend = data.backend()
    transactions = repo.load_transactions()
    selection = model_runs.select_for_review(transactions, repo.load_terms(), repo.load_spend_reviews(), None)
    spending = selection.eligible[selection.eligible["budget_category"] != 1].head(4).to_dict("records")
    dues = selection.eligible[selection.eligible["budget_category"] == 1].head(1).to_dict("records")
    now = datetime.now(timezone.utc)
    run_id, started = backend.start_llm_run(
        purpose="spend_review", model="made-up-for-a-test", actor=TREASURER, rows_planned=5, calls_planned=1,
        reserved_usd=0.01, stale_before=(now - timedelta(hours=1)).isoformat(), started_at=now.isoformat(),
    )
    assert started.ok

    def one(row, verdict, *, suggested=None, confidence=0.8, reason="", message=None):
        return {"transaction_id": int(row["transactionid"]), "booked_committee_id": int(row["budget_category"]), "verdict": verdict,
                "suggested_committee_id": suggested, "confidence": confidence, "reason": reason, "message_to_vp": message,
                "status": "resolved" if verdict == "fits" else "open", "run_id": run_id, "model": "made-up-for-a-test", "prompt_version": "test"}

    made = [
        one(spending[0], "fits", confidence=0.93, reason="Ordinary for this committee."),
        one(spending[1], "question", confidence=0.71, reason="Larger than <b>usual</b> here.", message="Hi, what was this <i>charge</i> for?"),
        one(spending[2], "other_committee", suggested=7, confidence=0.64, reason="Reads like a client dinner.", message="Was this Consulting's?"),
        one(spending[3], "fits", confidence=0.88, reason="Matches the profile."),
        one(dues[0], "question", confidence=0.55, reason="Not on this term's price list."),
    ]
    assert backend.insert_spend_reviews(made, TREASURER).updated == 5
    assert backend.finish_llm_run(run_id=run_id, status="done", calls_made=1, input_tokens=1200, output_tokens=300,
                                  cache_read_tokens=0, cache_write_tokens=0, cost_usd=0.0031, error=None).ok
    data.forget()
    reviews = repo.load_spend_reviews().set_index("transaction_id")["review_id"].astype(int).to_dict()
    yield {"run": run_id, "question": reviews[made[1]["transaction_id"]], "other": reviews[made[2]["transaction_id"]],
           "mine": reviews[made[4]["transaction_id"]], "fits": reviews[made[0]["transaction_id"]]}
    data.reseed()


@pytest.fixture
def never_run(monkeypatch):
    """A page load must never start a run or close a flag."""
    def boom(*_a, **_k):
        raise AssertionError("a read wrote something")

    monkeypatch.setattr(review.repo, "run_spend_review", boom)
    monkeypatch.setattr(review.repo, "resolve_spend_review", boom)


def _flash(browser) -> tuple[str, str]:
    page = browser.get(LIST).text
    found = re.search(r'<p class="notice (\w+) flash" role="status">(.*?)</p>', page, re.S)
    return (found.group(1), html.unescape(found.group(2))) if found else ("", "")


def _card(page: str, review_id: int) -> str:
    return page.split(f'id="check-{review_id}"', 1)[1].split("</li>", 1)[0]


# --- Reading -----------------------------------------------------------------------------


def test_the_page_says_how_much_there_is_to_check_and_what_has_been_spent(visit, reviewed, never_run):
    transactions = repo.load_transactions()
    selection = model_runs.select_for_review(transactions, repo.load_terms(), repo.load_spend_reviews(), None)
    page = visit("treasurer").get(LIST).text
    assert f'<span class="metric-value">{selection.count:,}</span>' in page
    assert '<span class="metric-value">$0.0031</span>' in page and "Capped at $2.00." in page
    assert '<span class="metric-value">5</span>' in page, "already checked"
    assert '<b class="n">3</b><b>AI check flags</b>' in page and "3 flag(s) to look at" in page
    assert "It never changes a booking." in page


def test_with_the_model_off_there_is_no_run_button(visit, reviewed, never_run):
    page = visit("treasurer").get(LIST).text
    assert "The model is switched off here, so no review can run." in page and 'action="/transactions/review/check"' not in page


def test_with_the_model_on_the_button_says_how_many_and_the_most_it_can_cost(visit, reviewed, never_run, monkeypatch):
    monkeypatch.setattr(aicheck.settings, "llm_enabled", lambda: True)
    page = visit("treasurer").get(LIST).text
    assert 'action="/transactions/review/check"' in page
    said = re.search(r"Check (\d+) charge\(s\) with Haiku · at most \$(\d+\.\d{3})", page)
    assert said and int(said.group(1)) > 0 and float(said.group(2)) > 0
    # The President is told what is waiting and is given no button.
    theirs = visit("president").get(LIST).text
    assert 'action="/transactions/review/check"' not in theirs and "ready for the treasurer to check" in theirs


def test_with_nothing_left_to_check_it_says_so(visit, reviewed, never_run, monkeypatch):
    monkeypatch.setattr(aicheck.settings, "llm_enabled", lambda: True)
    plan = aicheck.model_runs.spend_review_plan
    monkeypatch.setattr(aicheck.model_runs, "spend_review_plan", lambda s, t, terms: ([], None, plan(s, t, terms)[2]))
    page = visit("treasurer").get(LIST).text
    assert "Every eligible charge has been checked." in page and 'action="/transactions/review/check"' not in page


def test_an_open_flag_shows_the_verdict_the_reason_and_the_draft_as_text(visit, reviewed, never_run):
    page = visit("treasurer").get(LIST).text
    card = _card(page, reviewed["question"])
    assert "Ask the VP (71%)" in card and "Larger than &lt;b&gt;usual&lt;/b&gt; here." in card and "<b>usual</b>" not in card
    assert '<pre class="draft">Hi, what was this &lt;i&gt;charge&lt;/i&gt; for?</pre>' in card
    assert re.search(r'name="answer-\d+" value="resolved"', card) and re.search(r'name="answer-\d+" value="dismissed"', card)
    other = _card(page, reviewed["other"])
    assert html.unescape(other).count("Looks like another committee's: Consulting (64%)") == 1


def test_a_flag_with_no_draft_is_for_the_treasurer_and_never_reads_nan(visit, reviewed, never_run):
    card = _card(visit("treasurer").get(LIST).text, reviewed["mine"])
    assert "For you, not a VP: check it against the bank record or the roster." in card
    assert "Draft to the VP" not in card and "nan" not in card.lower()


def test_a_runs_own_table_lists_everything_it_checked_flags_first(visit, reviewed, never_run):
    page = visit("treasurer").get(LIST + f"&run={reviewed['run']}").text
    assert "What Haiku checked — 5 charge(s), 3 flagged" in page
    table = page.split("What Haiku checked", 1)[1].split("</table>", 1)[0]
    verdicts = [html.unescape(v) for v in re.findall(r'data-label="Haiku\'s verdict"><span>(.*?)</span>', table)]
    assert sorted(verdicts[:3]) == ["Another committee's: Consulting", "Ask the VP", "Question for you"] and verdicts[3:] == ["Fits", "Fits"]
    assert "71%" in table and "&lt;b&gt;usual&lt;/b&gt;" in table
    for other in ("", "&run=99999", "&run=abc", "&run=-1", "&run=" + "9" * 30):
        assert "What Haiku checked" not in visit("treasurer").get(LIST + other).text


def test_what_is_never_sent_is_listed_with_its_reasons(visit, reviewed, never_run):
    listed = visit("treasurer").get(LIST).text.split("What is never sent", 1)[1]
    for reason in ("no committee", "older than the review window", "in a closed term", "flagged by a VP", "already reviewed"):
        assert f"— {reason}" in listed


def test_a_deployment_without_the_reviews_table_says_so(visit, monkeypatch, never_run):
    def missing():
        raise RuntimeError("no such table: spend_reviews")

    monkeypatch.setattr(repo, "load_spend_reviews", missing)
    page = visit("treasurer").get(LIST).text
    assert "The AI check is not set up on this deployment yet." in page and 'action="/transactions/review/check"' not in page


def test_the_president_reads_the_flags_and_gets_no_buttons(visit, reviewed, never_run):
    page = visit("president").get(LIST).text
    main = page.split("<main", 1)[1]
    assert f'id="check-{reviewed["question"]}"' in main and 'method="post"' not in main and 'name="answer-' not in main and "The rest are fine as booked" not in main


@pytest.mark.parametrize("person", ["member", "vp"])
def test_a_member_and_a_vp_are_refused(visit, person, never_run):
    assert visit(person).get(LIST).status_code == 403


# --- Starting a run ----------------------------------------------------------------------


@pytest.mark.parametrize("person", ["member", "vp", "president"])
def test_nobody_but_a_writer_can_start_a_run_or_close_a_flag(visit, reviewed, never_run, person):
    browser = visit(person)
    assert browser.post(f"{PAGE}/check").status_code == 403
    assert browser.post(f"{PAGE}/checks", data={f"answer-{reviewed['question']}": "resolved"}).status_code == 403


def test_a_run_or_a_close_from_another_site_is_refused(visit, reviewed, never_run):
    browser = visit("treasurer")
    for headers in ({"Origin": "https://elsewhere.example"}, {"Sec-Fetch-Site": "cross-site"}):
        assert browser.post(f"{PAGE}/check", headers=headers).status_code == 403
        assert browser.post(f"{PAGE}/checks", data={f"answer-{reviewed['question']}": "resolved"}, headers=headers).status_code == 403


def test_a_run_is_started_under_the_writers_name_and_its_table_follows(visit, monkeypatch):
    started = []

    def run(actor):
        started.append(actor)
        return model_runs.RunReport(started=True, run_id=12, rows_sent=8, saved=8, flagged=2, cost_usd=0.0042)

    monkeypatch.setattr(review.repo, "run_spend_review", run)
    browser = visit("treasurer")
    done = browser.post(f"{PAGE}/check")
    assert done.status_code == 303 and done.headers["location"] == "/transactions/review?view=ai&run=12"
    assert started == [TREASURER]
    assert _flash(browser) == ("good", "Checked 8 charge(s) for $0.0042; 2 flagged.")


def test_a_run_that_was_refused_says_why_and_shows_no_table(visit, monkeypatch):
    monkeypatch.setattr(review.repo, "run_spend_review", lambda actor: model_runs.RunReport(refusal="This month's model budget is used up."))
    browser = visit("treasurer")
    assert browser.post(f"{PAGE}/check").headers["location"] == LIST
    assert _flash(browser) == ("warn", "Nothing was sent. This month's model budget is used up.")


def test_a_run_with_failed_batches_says_what_stays_unchecked(visit, monkeypatch):
    report = model_runs.RunReport(started=True, run_id=3, saved=10, flagged=1, cost_usd=0.01, batches_failed=2, errors=["timeout", "bad JSON", "third"])
    monkeypatch.setattr(review.repo, "run_spend_review", lambda actor: report)
    browser = visit("treasurer")
    browser.post(f"{PAGE}/check")
    assert _flash(browser) == ("warn", "Checked 10 charge(s) for $0.0100; 1 flagged. 2 batch(es) failed and stay unchecked (timeout; bad JSON).")


def test_with_the_model_off_the_shared_run_refuses_and_nothing_is_sent(visit, reviewed):
    before = len(repo.load_spend_reviews())
    browser = visit("treasurer")
    browser.post(f"{PAGE}/check")
    kind, text = _flash(browser)
    assert kind == "warn" and text.startswith("Nothing was sent.") and len(repo.load_spend_reviews()) == before


def test_with_the_routes_gate_taken_away_the_data_layer_still_refuses_the_president(visit, reviewed):
    import app as site
    import identity as who

    site.app.dependency_overrides[who.writer] = who.current
    try:
        browser = visit("president")
        browser.post(f"{PAGE}/check")
        assert _flash(browser)[1].startswith("Nothing was sent.")
        browser.post(f"{PAGE}/checks", data={f"answer-{reviewed['question']}": "resolved"})
        kind, text = _flash(browser)
        assert kind == "error" and text.startswith("Could not close 1 of 1:") and "read-only" in text
    finally:
        site.app.dependency_overrides.clear()
    data.forget()
    assert int((repo.load_spend_reviews()["status"] == "open").sum()) == 3


# --- Closing a flag ----------------------------------------------------------------------


@pytest.mark.parametrize("status", ["resolved", "dismissed"])
def test_closing_a_flag_passes_the_choice_and_the_name(visit, monkeypatch, status):
    closed = []
    monkeypatch.setattr(review.repo, "resolve_spend_review", lambda *a, **k: closed.append((a, k)) or UpdateResult(updated=1))
    browser = visit("treasurer")
    done = browser.post(f"{PAGE}/checks", data={f"answer-7": status})
    assert done.status_code == 303 and done.headers["location"] == LIST
    assert closed == [((7, status, TREASURER), {})] and _flash(browser) == ("good", "Closed 1.")


@pytest.mark.parametrize("status", ["open", "deleted", "resolved; drop"])
def test_a_flag_can_only_be_closed_one_of_the_two_ways(visit, monkeypatch, status, never_run):
    assert visit("treasurer").post(f"{PAGE}/checks", data={f"answer-7": status}).status_code == 422


def test_no_answer_or_a_field_that_names_no_flag_closes_nothing(visit, monkeypatch, never_run):
    closed = []
    monkeypatch.setattr(review.repo, "resolve_spend_review", lambda *a, **k: closed.append(a) or UpdateResult(updated=1))
    browser = visit("treasurer")
    for sent in ({}, {"answer-7": ""}, {"answer-seven": "resolved"}):
        assert browser.post(f"{PAGE}/checks", data=sent).status_code == 303 and closed == []
        assert _flash(browser) == ("warn", "Choose an answer on at least one flag first. Nothing was changed.")


def test_the_flags_take_one_answer_each_and_one_bar_closes_them(visit, reviewed, never_run, monkeypatch):
    page = visit("treasurer").get(LIST).text
    main = page.split("<main", 1)[1]
    card = _card(page, reviewed["question"])
    assert re.findall(r'name="answer-\d+" value="(\w+)"', card) == ["dismissed", "resolved"]
    assert "<span>Fine as booked</span>" in card and "<span>I handled it</span>" in card and "checked" not in card
    assert main.count('<form id="decide"') == 1 and 'action="/transactions/review/checks"' in main
    assert ">Apply answers</button>" in main and "The rest are fine as booked" in main and "batch.js" in page
    closed = []
    monkeypatch.setattr(review.repo, "resolve_spend_review", lambda *a, **k: closed.append(a) or UpdateResult(updated=1))
    browser = visit("treasurer")
    browser.post(f"{PAGE}/checks", data={f"answer-{reviewed['question']}": "dismissed", f"answer-{reviewed['other']}": "resolved"})
    assert sorted(closed) == sorted([(reviewed["question"], "dismissed", TREASURER), (reviewed["other"], "resolved", TREASURER)])
    assert _flash(browser) == ("good", "Closed 2.")


def test_a_flag_already_closed_and_a_failure_are_each_said(visit, monkeypatch):
    browser = visit("treasurer")
    monkeypatch.setattr(review.repo, "resolve_spend_review", lambda *a, **k: UpdateResult(unchanged=1))
    browser.post(f"{PAGE}/checks", data={f"answer-7": "resolved"})
    assert _flash(browser) == ("warn", "That flag was already closed, so nothing was changed.")
    monkeypatch.setattr(review.repo, "resolve_spend_review", lambda *a, **k: UpdateResult(error="OperationalError: database is locked"))
    browser.post(f"{PAGE}/checks", data={f"answer-7": "resolved"})
    assert _flash(browser) == ("error", "Could not close 1 of 1: OperationalError: database is locked")


def test_a_real_close_changes_the_flag_and_no_booking(visit, reviewed):
    reviews = repo.load_spend_reviews().set_index("review_id")
    charge = int(reviews.loc[reviewed["other"], "transaction_id"])
    booked_before = data.shown_bookings({charge})
    audit_before = len(repo.load_audit(2000))
    browser = visit("treasurer")
    browser.post(f"{PAGE}/checks", data={f"answer-{reviewed['other']}": "dismissed"})
    assert _flash(browser) == ("good", "Closed 1.")
    after = repo.load_spend_reviews().set_index("review_id")
    assert after.loc[reviewed["other"], "status"] == "dismissed" and after.loc[reviewed["other"], "resolved_by"] == TREASURER
    assert data.shown_bookings({charge}) == booked_before and len(repo.load_audit(2000)) == audit_before
    page = browser.get(LIST).text
    assert f'id="check-{reviewed["other"]}"' not in page and '<b class="n">2</b><b>AI check flags</b>' in page
    # Pressed again: nothing to close.
    browser.post(f"{PAGE}/checks", data={f"answer-{reviewed['other']}": "resolved"})
    assert _flash(browser)[0] == "warn" and repo.load_spend_reviews().set_index("review_id").loc[reviewed["other"], "status"] == "dismissed"
