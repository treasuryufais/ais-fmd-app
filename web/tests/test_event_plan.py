"""Events > Plan: the page, and who may add to, change or undo a committee's plan."""

from __future__ import annotations

import dataclasses
import html
import re
from datetime import date, timedelta

import pandas as pd
import pytest

import data
import eventplan
import identity as who
from ais_fmd.auth import Identity, Role
from ais_fmd.data import repositories as repo
from ais_fmd.domain import event_explain, game_schedule, plan_costs
from ais_fmd.domain import event_recommender as recommender
from ais_fmd.domain import events as events_domain

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE, session_cookie, uploaded

PAGE = "/events/plan"
TODAY = date(2026, 12, 1)          # Fall 2026 is on; Spring 2027 is next, and Fall 2027 has football
FALL, SPRING = "Fall 2027", "Spring 2027"
OPENERS, EVERYONE = ["vp", "president", "treasurer", "admin"], ["member", "vp", "president", "treasurer", "admin"]
EDITORS = ["vp", "treasurer", "admin"]
WRITES = ["save", "delete", "move", "pick", "skip", "restore", "share", "undo", "games", "games/fetch", "explain"]
TABLES = ("planned_events", "event_plan_settings", "game_schedule", "event_ideas", "event_link_rejections", "event_links", "events")


def _wipe() -> None:
    """A reseed leaves these tables alone, so the tests empty them themselves."""
    with data.backend()._connect() as connection:  # noqa: SLF001 - there is no shared call that empties these
        for table in TABLES:
            connection.execute(f"DELETE FROM {table}")
        connection.commit()
    data.forget()


@pytest.fixture(scope="module", autouse=True)
def _sample_again():
    yield
    data.reseed()


@pytest.fixture(autouse=True)
def _a_fixed_today(monkeypatch):
    """The page picks its semesters from today's date; the tests hold the day still."""
    data.backend()
    _wipe()
    real = eventplan.open_book
    monkeypatch.setattr(eventplan, "open_book",
                        lambda identity, asked, session=None, today=None: real(identity, asked, session, today or TODAY))
    monkeypatch.setattr(event_explain, "available", lambda: False)
    yield
    _wipe()


def _day(start: date, week: int, weekday: int) -> date:
    return start - timedelta(days=start.weekday()) + timedelta(weeks=week, days=weekday)


@pytest.fixture
def history() -> None:
    """
    Four semesters of made-up Membership events, some with a purchase of the
    committee's own linked to them: enough for the page to suggest the next one.
    """
    terms = repo.load_bundle().terms
    starts = {str(r.TermID): pd.Timestamp(r.start_date).date() for r in terms.itertuples()}
    rows = []
    for term in ("SP25", "FA25", "SP26", "FA26"):
        held = [(2, 1, "GBM 1 - Kickoff", "18:00", "Hough Hall 140", 58), (5, 1, "GBM 2", "18:00", "Hough Hall 140", 49),
                (8, 1, "GBM 3 - KPMG", "18:00", "Hough Hall 140", 52), (11, 1, "GBM 4", "18:00", "Hough Hall 140", 44),
                (5, 1, "Post-GBM Social", "20:00", "The Social", 30), (11, 1, "Post-GBM Social", "20:00", "The Social", 26),
                (7, 3, "Bowling Mixer", "19:00", "Alley Gatorz", 35), (13, 4, "Basketball game outing", "19:00", "O'Connell Center", 20)]
        held.append((4, 5, "UF/Tennessee Tailgate", "12:00", "Plaza of the Americas", 60) if term.startswith("FA")
                    else (12, 5, "Semi-formal", "20:00", "The Wooly", 70))
        if term == "FA25":
            held.append((9, 3, "Karaoke Night", "21:00", "Rockeys", 25))
        for week, weekday, title, start, place, people in held:
            rows.append(events_domain.Event(
                event_date=_day(starts[term], week, weekday), title=title, start_time=start, location=place, attendance=people,
                committee_id=OWN_COMMITTEE, term_id=term, source="upload: schedule.xlsx").as_row())
    stored = repo.sync_events(rows, "tests")
    assert not stored.error and stored.updated == len(rows)
    data.forget()

    events = repo.load_events()
    events = events[~events["title"].str.contains("Basketball")]      # a free outing: nothing was ever spent on it
    money = repo.load_bundle().transactions
    money = money[pd.to_numeric(money["amount"]) < 0].copy()
    money = money[recommender._owned_by(money, OWN_COMMITTEE)]  # noqa: SLF001 - the charges the page counts as Membership's
    money["day"] = pd.to_datetime(money["transaction_date"]).dt.date
    taken: set[int] = set()
    pairs = []
    for event in events.sort_values("event_date").itertuples():
        when = pd.Timestamp(event.event_date).date()
        near = money[(money["day"] >= when - timedelta(days=10)) & (money["day"] <= when + timedelta(days=10))
                     & ~money["transactionid"].isin(taken)]
        if near.empty:
            continue
        # The nearest charge, and the lowest id among equals: an unstable sort breaks the tie differently by machine.
        near = near.assign(away=near["day"].map(lambda d: abs((d - when).days))).sort_values(["away", "transactionid"], kind="stable")
        pick = near.iloc[0]
        taken.add(int(pick["transactionid"]))
        pairs.append((int(pick["transactionid"]), int(event.event_id)))
    assert pairs and not repo.link_transactions_to_events(pairs, "tests", None).error
    data.forget()


def _book(person: str = "treasurer", semester: str = FALL, session: dict | None = None, **asked) -> eventplan.Book:
    """The plan as this person's page is built from it."""
    data.forget()
    committee = None if PEOPLE[person].committee_scoped else asked.pop("committee", OWN_COMMITTEE)
    return eventplan.open_book(PEOPLE[person], eventplan.Asked(semester=semester, committee=committee, **asked), session or {}, TODAY)


def _wk(kind: str, n: int = 1, semester: str = FALL) -> str:
    """A suggestion's short name on the page."""
    return eventplan.wk(f"{OWN_COMMITTEE}|{semester}|{kind}|{n}")


GBM = [_wk("GBM", n) for n in (1, 2, 3, 4)]
GBM1, GBM2 = GBM[0], GBM[1]
MIXER = _wk("Mixer")


def _here(person: str = "treasurer", semester: str = FALL, **more) -> str:
    """The address this person's forms are sent from."""
    committee = None if PEOPLE[person].committee_scoped else more.pop("committee", OWN_COMMITTEE)
    return eventplan.Asked(semester=semester, committee=committee, **more).href()


def _post(browser, action: str, back: str, **fields):
    sent = {"back": back} | {k: [str(x) for x in v] if isinstance(v, (list, tuple)) else str(v) for k, v in fields.items()}
    return browser.post(f"{PAGE}/{action}", data=sent)


def _text(answer) -> str:
    return html.unescape(answer.text)


def _said(browser, answer) -> str:
    """The page a write sent the browser on to."""
    assert answer.status_code == 303, (answer.status_code, _text(answer)[:400])
    return _text(browser.get(answer.headers["location"]))


def _refused(answer, status: int, words: str) -> None:
    assert answer.status_code == status, (answer.status_code, _text(answer)[:300])
    assert words in _text(answer)


def _now(visit, person: str):
    """Someone else at the same browser: the last person's session, which the site set again as it answered, goes first."""
    visit(person).cookies.clear()
    return visit(person)


def _plan(semester: str = FALL, committee: int = OWN_COMMITTEE) -> list[dict]:
    data.forget()
    frame = repo.load_planned_events((committee,), semester)
    return [] if frame.empty else frame.sort_values(["event_date", "planned_event_id"]).to_dict("records")


def _settings(semester: str = FALL) -> dict:
    data.forget()
    return repo.load_event_plan_settings(OWN_COMMITTEE, semester)


def _games(semester: str = FALL) -> list[tuple]:
    data.forget()
    frame = repo.load_game_schedule(semester)
    return [("" if pd.isna(r["game_date"]) else str(r["game_date"])[:10], r["opponent"], r["venue"], r["source"])
            for r in frame.to_dict("records")]


def _planned(title: str = "Trivia night", day: str = "2027-09-14", cost: float = 120.0, committee: int = OWN_COMMITTEE,
             semester: str = FALL, by: str = "tests") -> int:
    """An event already in a committee's plan."""
    result, planned_id = repo.save_planned_event(
        committee, semester, {"title": title, "event_date": day, "estimated_cost": cost, "fixed_cost": cost, "per_head_cost": 0,
                              "expected_attendance": 20, "source": "manual"}, (committee,), by)
    assert not result.error, result.error
    data.forget()
    return int(planned_id)


def _typed(**changes) -> dict:
    """The editor's fields, filled in."""
    return {"title": "Trivia night", "day": "2027-09-14", "start": "19:00", "end": "21:00", "place": "The Social",
            "people": "20", "rough": "130", "note": "Bring a team."} | changes


def _loosen(monkeypatch, committee: int) -> None:
    """
    The route's own checks, as if a mistake there let this person through to this
    committee's plan with leave to edit it. The repository is still told who they are.
    """
    loose = eventplan.Scope(scoped=False, committee_id=None, can_edit=True, can_games=True, read_only=False)
    as_read = eventplan.read
    monkeypatch.setattr(eventplan, "scope_of", lambda identity: loose)
    monkeypatch.setattr(eventplan, "read", lambda params, identity: dataclasses.replace(
        as_read(params, PEOPLE["treasurer"]), semester=FALL, committee=committee))


# --- Opening the page ----------------------------------------------------------------------


@pytest.mark.parametrize("person", OPENERS)
def test_officers_and_up_open_the_plan(visit, history, person):
    answer = visit(person).get(_here(person))
    assert answer.status_code == 200
    text = _text(answer)
    assert "rough budget for Fall 2027" in text and ">GBM</b>" in text and f"Suggestions ({len(_rows(text))})" in text
    for label in ("Rough budget</dt>", "Spent</dt>", "Planned</dt>", "<dt>Left after"):
        assert label in text
    # A view of Events, or for a VP the first half of My Plan.
    # A VP's plan is a page of its own; for everyone else it is a view of Events.
    assert ('aria-current="page">Plan</a>' in answer.text) is (person != "vp") and ('class="subtabs"' in answer.text) is (person != "vp")
    assert ("<h1>My Plan</h1>" in answer.text) == (person == "vp")


def test_a_member_does_not_open_it(visit):
    assert visit("member").get(PAGE).status_code == 403


@pytest.mark.parametrize("action", WRITES)
def test_a_member_cannot_send_any_form(visit, history, action):
    assert _post(visit("member"), action, _here(), key=GBM1, ref="new", id=f"s:{GBM1}", date="2027-09-07").status_code == 403
    assert _plan() == [] and _games() == [] and _settings()["dismissed_keys"] == []


def test_it_opens_on_the_next_semester_and_offers_the_ones_after(visit):
    text = visit("treasurer").get(PAGE).text
    assert '<option value="Spring 2027" selected>' in text
    assert re.findall(r'<option value="((?:Fall|Spring) \d{4})"', text) == ["Fall 2026", "Spring 2027", "Fall 2027", "Spring 2028"]
    assert '<option value="Spring 2027" selected>' in visit("treasurer").get(PAGE, params={"semester": "Fall 1999"}).text


def test_the_treasurer_picks_a_committee_and_a_vp_sees_their_own(visit, history):
    theirs = _text(visit("treasurer").get(_here()))
    assert 'name="committee"' in theirs and "Membership's rough budget for Fall 2027" in theirs
    own = _text(_now(visit, "vp").get(_here("vp")))
    assert 'name="committee"' not in own and "Plan Membership's events" in own and "Your rough budget for Fall 2027" in own


def test_a_vp_asking_for_another_committee_is_refused(visit, history):
    browser = visit("vp")
    _refused(browser.get(PAGE, params={"semester": FALL, "committee": OTHER_COMMITTEE}), 403, "That is another committee's page.")
    assert browser.get(PAGE, params={"semester": FALL, "committee": OWN_COMMITTEE}).status_code == 200


@pytest.mark.parametrize("action", ["save", "delete", "move", "pick", "skip", "restore", "share", "undo", "explain"])
def test_a_vp_sending_a_form_from_another_committees_page_is_refused(visit, history, action):
    theirs = _planned(committee=OTHER_COMMITTEE)
    back = _here("treasurer", committee=OTHER_COMMITTEE)
    answer = _post(visit("vp"), action, back, key=GBM1, ref=f"p:{theirs}", id=f"p:{theirs}", date="2027-09-07", share="50", **_typed())
    _refused(answer, 403, "That is another committee's page.")
    assert _plan() == [] and len(_plan(committee=OTHER_COMMITTEE)) == 1 and _settings()["dismissed_keys"] == []


def test_a_vp_with_no_committee_is_told_so(client, history):
    nobody = Identity("unassigned@example.test", Role.OFFICER, None)
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(nobody, "sample")}))
    answer = client.get(PAGE)
    assert answer.status_code == 200 and "No committee assigned to your account" in answer.text
    _refused(_post(client, "pick", _here("vp"), key=GBM1), 409, "The plan has changed since you opened it.")


def test_the_president_sees_it_view_only(visit, history):
    planned = _planned()
    browser = visit("president")
    text = _text(browser.get(_here("president")))
    assert "View only" in text and "Only the committee's VP and the treasurer edit the plan." in text
    for form in ("pick", "skip", "undo", "move", "restore", "games", "save", "delete"):
        assert f'action="/events/plan/{form}"' not in text
    assert "Add event" not in text and "pc-add" not in text and ">View</a>" in text
    editor = re.search(r"<dialog.*?</dialog>", _text(browser.get(_here("president", open=f"p:{planned}"))), re.S).group(0)
    assert ">Event</h2>" in editor and '<fieldset class="editfields" disabled>' in editor and "Save changes" not in editor
    assert "Delete event" not in editor
    assert "no longer in the plan" in _text(browser.get(_here("president", open="new")))


@pytest.mark.parametrize("action", ["save", "delete", "move", "pick", "skip", "restore", "share", "undo", "games", "games/fetch"])
def test_the_president_changes_nothing(visit, history, action):
    planned = _planned()
    answer = _post(visit("president"), action, _here("president"), key=GBM1, ref=f"p:{planned}", id=f"p:{planned}",
                   date="2027-09-07", share="50", opponent="Tennessee", venue="home", **_typed())
    _refused(answer, 403, "Read-only access.")
    assert [r["title"] for r in _plan()] == ["Trivia night"] and str(_plan()[0]["event_date"])[:10] == "2027-09-14"
    assert _games() == [] and _settings() == {"budget_share": 0.8, "dismissed_keys": []}


def test_only_the_treasurer_is_offered_the_game_form(visit, history):
    assert 'action="/events/plan/games"' in visit("treasurer").get(_here()).text
    assert 'action="/events/plan/games"' not in _now(visit, "vp").get(_here("vp")).text


def test_a_spring_has_no_football_and_lists_basketball_at_home(visit, history):
    text = _text(visit("treasurer").get(_here(semester=SPRING)))
    assert 'action="/events/plan/games"' not in text and "Fetch with AI" not in text
    games = game_schedule.basketball_home_games(date(2027, 1, 1), date(2027, 5, 31))
    assert games and f"Men's basketball ({len(games)})" in text and f"Game days · {len(games)}" in text
    assert f'open=game%3A{games[0]["date"].isoformat()}' in text and games[0]["opponent"] in text
    assert "No games listed for this semester yet." in _text(visit("treasurer").get(_here(semester="Spring 2028")))


def test_the_month_stays_inside_the_semester(visit, history):
    browser = visit("treasurer")
    assert ">August 2027</h2>" in browser.get(_here()).text                        # the first suggestion's month
    assert ">December 2027</h2>" in browser.get(_here(month=(2031, 1))).text
    assert ">August 2027</h2>" in browser.get(_here(month=(2020, 1))).text
    assert ">October 2027</h2>" in browser.get(PAGE, params={"semester": FALL, "month": "2027-10"}).text
    assert ">August 2027</h2>" in browser.get(PAGE, params={"semester": FALL, "month": "soon"}).text


def _rows(text: str) -> dict[str, str]:
    """The suggestions list: each row's words, by its title."""
    listed = text.split('<div class="suglist">', 1)[1].split("</ul>", 1)[0]
    return {re.search(r"<b>([^<]*)</b>", row)[1]: " ".join(re.sub(r"<[^>]+>", " ", row).split()) for row in re.findall(r"<li data-find.*?</li>", listed, re.S)}


@pytest.mark.parametrize("person", ["treasurer", "vp", "president"])
def test_suggestions_are_one_list_with_when_and_what_it_cost(visit, history, person):
    text = _text(visit(person).get(_here(person)))
    rows = _rows(text)
    assert f"Suggestions ({len(rows)})" in text and {"GBM", "Basketball game"} <= set(rows)
    assert re.search(r"Last held \w{3} \d+, 2026", rows["GBM"]) and "4 dates to add" in rows["GBM"] and re.search(r"Average \$\d", rows["GBM"])
    # Nothing matched to it is said as that, never as free.
    assert "No charges linked" in rows["Basketball game"] and "$0" not in " ".join(rows.values())
    assert 'id="sugfind"' in text and "No past event matches that." in text
    for gone in ("Staples", "Show one-off ideas", "Show free outings", "sg-card", "planviews"):
        assert gone not in text


def test_a_rows_costs_are_the_charges_linked_to_its_past_events(history):
    book = _book()
    for rec in book.recs:
        row = eventplan._row(rec.kind or rec.title, [rec], book.asked)  # noqa: SLF001
        linked = [float(r[3] or 0) for r in sorted(rec.profile.evidence_rows, key=lambda r: r[0], reverse=True)]
        costs = [c for c in linked if c > 0]
        if costs:
            assert row["also"] == f"Average {eventplan.whole(sum(costs) / len(costs))}"
            assert row["cost"] == (f"Last {eventplan.whole(linked[0])}" if linked[0] else "Last: none linked")
        else:
            assert row["cost"] == "No charges linked"


def test_a_doubted_estimate_still_opens_on_the_average_the_list_shows(history):
    book = _book()
    rec = book.by_wk[MIXER]
    average = eventplan._average(rec)  # noqa: SLF001
    assert average > 0
    book.by_wk[MIXER] = dataclasses.replace(rec, excluded_from_total=True)
    form = eventplan.editor(book, dataclasses.replace(book.asked, open=f"s:{MIXER}"))
    assert form["v"]["rough"] == f"{average:.2f}"
    # With no charge linked to any past one there is no average to start from.
    bare = dataclasses.replace(rec, excluded_from_total=True, profile=dataclasses.replace(rec.profile, evidence_rows=()))
    book.by_wk[MIXER] = bare
    assert eventplan.editor(book, dataclasses.replace(book.asked, open=f"s:{MIXER}"))["v"]["rough"] == ""


def test_an_old_address_with_the_groups_and_switches_still_opens(visit, history):
    answer = visit("treasurer").get(PAGE, params={"semester": FALL, "tier": "rare", "view": "suggestions", "one_offs": "1", "free": "1"})
    assert answer.status_code == 200 and "tier=" not in answer.text and "one_offs" not in answer.text


def test_a_budget_typed_in_is_planned_against_and_never_saved(visit, history):
    browser = visit("treasurer")
    assert "Rough budget</dt>" in _text(browser.get(_here())) and "<dd>$5,371</dd>" in _text(browser.get(_here()))
    assert "<dd>$1,000</dd>" in _text(browser.get(_here(budget=1000.0)))
    assert "<dd>$5,371</dd>" in _text(browser.get(_here()))
    assert _settings() == {"budget_share": 0.8, "dismissed_keys": []}


def test_the_editor_opens_from_the_address(visit, history):
    browser = visit("treasurer")
    planned = _planned()

    def editor(opened: str) -> str:
        found = re.search(r"<dialog.*?</dialog>", _text(browser.get(PAGE, params={"semester": FALL, "committee": 5, "open": opened})), re.S)
        return found.group(0) if found else ""

    assert ">Suggested event</h2>" in editor(f"s:{GBM1}") and 'value="GBM #1"' in editor(f"s:{GBM1}") and "Add to plan" in editor(f"s:{GBM1}")
    assert ">Add an event</h2>" in editor("new:2027-09-14") and 'name="day" min="2027-08-15" max="2027-12-15" required value="2027-09-14"' in editor("new:2027-09-14")
    assert ">Edit event</h2>" in editor(f"p:{planned}") and 'value="Trivia night"' in editor(f"p:{planned}") and "Delete event" in editor(f"p:{planned}")
    assert "This event is no longer in the plan." in editor("p:999999") and "This event is no longer in the plan." in editor("s:0123456789")
    assert editor("p:1; drop") == "" and editor("elsewhere") == ""


def test_a_semester_with_no_dates_says_so(visit, monkeypatch):
    monkeypatch.setattr(eventplan.event_ideas, "guess_window", lambda semester: None)
    browser = visit("treasurer")
    answer = browser.get(_here(semester=SPRING))
    assert answer.status_code == 200 and "Can't tell the dates of this semester" in _text(answer) and "under Treasury" in answer.text
    _refused(_post(browser, "save", _here(semester=SPRING), ref="new", **_typed(day="2027-02-02")), 409, "The plan has changed")
    assert _plan(SPRING) == []


def test_a_site_that_cannot_store_plans_says_so(visit, monkeypatch):
    def missing(*_):
        raise RuntimeError("no such table: planned_events")

    monkeypatch.setattr(repo, "load_planned_events", missing)
    answer = visit("treasurer").get(_here())
    assert answer.status_code == 200 and "Event plans can't be saved on this site yet" in _text(answer)


def test_the_prototype_is_gone(visit):
    assert visit("treasurer").post(PAGE + "/act", data={"type": "undo"}).status_code in (404, 405)


# --- Adding suggestions --------------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_adding_a_suggestion_as_it_stands(visit, history, person):
    browser = visit(person)
    rec = _book(person).by_wk[GBM1]
    cost = round(rec.estimated_cost, 2)
    answer = _post(browser, "pick", _here(person), key=GBM1)
    (row,) = _plan()
    assert answer.headers["location"].endswith(f"&month=2027-08#ev-p:{int(row['planned_event_id'])}")
    assert (row["title"], str(row["event_date"])[:10], row["source"], row["suggestion_key"]) == (
        "GBM #1", "2027-08-31", "suggested", f"{OWN_COMMITTEE}|{FALL}|GBM|1")
    assert float(row["estimated_cost"]) == cost > 0 and int(row["expected_attendance"]) == rec.expected_attendance == 51
    text = _said(browser, answer)
    assert "Added GBM #1 to your plan." in text and 'title="Undo: added GBM #1"' in text
    assert f"Your plan · 1 event, ${cost:,.2f}" in text and "3 dates to add" in _rows(text)["GBM"]
    assert GBM1 not in _book(person).by_wk


def test_a_suggestion_cannot_be_added_twice(visit, history):
    browser = visit("vp")
    assert _post(browser, "pick", _here("vp"), key=GBM1).status_code == 303
    _refused(_post(browser, "pick", _here("vp"), key=GBM1), 409, "The plan has changed since you opened it.")
    assert len(_plan()) == 1


def test_adding_all_of_a_kinds_dates(visit, history):
    browser = visit("vp")
    answer = _post(browser, "pick", _here("vp"), key=GBM)
    assert answer.headers["location"].endswith("#view")
    text = _said(browser, answer)
    assert "Added 4 GBM events to your plan." in text and 'title="Undo: added 4 GBM events"' in text
    assert [r["title"] for r in _plan()] == ["GBM #1", "GBM #2", "GBM #3", "GBM #4"]


def test_add_all_that_fit_asks_first(visit, history):
    browser = visit("treasurer")
    offered, _ = eventplan.addable(_book())
    assert len(offered) == 7
    asking = _text(browser.get(_here(addall=True)))
    total = sum(r.estimated_cost for r in offered)
    assert f"Adds 7 events, ${total:,.2f}. Leaves out" in asking and "Add them?" in asking and "Yes, add them" in asking and _plan() == []
    assert "Yes, add them" not in _text(browser.get(_here()))
    text = _said(browser, _post(browser, "pick", _here(), bulk=1, key=[eventplan.wk(r.key) for r in offered]))
    assert "Added 7 events to your plan." in text and len(_plan()) == 7 and "Add all that fit" not in text
    after = _said(browser, _post(browser, "undo", _here()))
    assert "Undid: added 7 suggestions." in after and _plan() == []


def test_add_all_takes_only_what_the_page_offered(visit, history):
    browser = visit("treasurer")
    book = _book(semester=SPRING)
    offered = [eventplan.wk(r.key) for r in eventplan.addable(book)[0]]
    left_out = _wk("Semi-formal", semester=SPRING)                   # one doubtful payment: on the page, never in the bulk add
    assert left_out in book.by_wk and left_out not in offered
    _refused(_post(browser, "pick", _here(semester=SPRING), bulk=1, key=offered + [left_out]), 409, "The plan has changed")
    assert _plan(SPRING) == []


@pytest.mark.parametrize("keys, status", [([], 400), ([GBM1, GBM1], 400), (["0123456789"], 409), ([GBM1, "nonsense"], 409)])
def test_a_form_naming_no_suggestion_or_an_unknown_one_adds_nothing(visit, history, keys, status):
    browser = visit("treasurer")
    for action in ("pick", "skip"):
        assert _post(browser, action, _here(), key=keys).status_code == status
    assert _plan() == [] and _settings()["dismissed_keys"] == []


def test_only_this_pages_own_address_is_read_from_a_form(visit, history):
    """Anything else in `back` is ignored, so the form lands on the default plan, where a Fall suggestion does not exist."""
    browser = visit("treasurer")
    for back in ("https://elsewhere.example/events/plan?semester=Fall+2027&committee=5", "/events/charges?semester=Fall+2027", ""):
        _refused(_post(browser, "pick", back, key=GBM1), 409, "The plan has changed")
    assert _plan() == [] and _plan(SPRING) == []


# --- The backend, when a route lets someone through ----------------------------------------


def test_the_backend_refuses_a_vp_planning_for_another_committee(visit, history, monkeypatch):
    theirs = _planned(committee=OTHER_COMMITTEE)
    _loosen(monkeypatch, OTHER_COMMITTEE)
    browser = visit("vp")
    back = _here("treasurer", committee=OTHER_COMMITTEE)
    _refused(_post(browser, "save", back, ref="new", **_typed()), 403, "You can only plan for your own committee.")
    _refused(_post(browser, "save", back, ref=f"p:{theirs}", **_typed(title="Ours now")), 403, "That could not be changed.")
    _refused(_post(browser, "move", back, id=f"p:{theirs}", date="2027-09-21"), 403, "That could not be changed.")
    _refused(_post(browser, "delete", back, ref=f"p:{theirs}"), 403, "not in your committee's plan")
    _refused(_post(browser, "share", back, share=10), 403, "You can only plan for your own committee.")
    (row,) = _plan(committee=OTHER_COMMITTEE)
    assert (row["title"], str(row["event_date"])[:10]) == ("Trivia night", "2027-09-14")
    data.forget()
    assert repo.load_event_plan_settings(OTHER_COMMITTEE, FALL) == {"budget_share": 0.8, "dismissed_keys": []}


def test_the_backend_refuses_the_president(visit, history, monkeypatch):
    planned = _planned()
    _loosen(monkeypatch, OWN_COMMITTEE)
    browser = visit("president")
    for answer in (_post(browser, "pick", _here(), key=GBM1), _post(browser, "save", _here(), ref="new", **_typed()),
                   _post(browser, "delete", _here(), ref=f"p:{planned}"), _post(browser, "skip", _here(), key=GBM1),
                   _post(browser, "move", _here(), id=f"p:{planned}", date="2027-09-21")):
        _refused(answer, 403, repo.READ_ONLY_MESSAGE)
    assert [str(r["event_date"])[:10] for r in _plan()] == ["2027-09-14"] and _settings()["dismissed_keys"] == []


def test_a_vp_cannot_reach_another_committees_planned_event(visit, history):
    theirs = _planned(committee=OTHER_COMMITTEE)
    browser = visit("vp")
    _refused(_post(browser, "delete", _here("vp"), ref=f"p:{theirs}"), 409, "The plan has changed")
    _refused(_post(browser, "move", _here("vp"), id=f"p:{theirs}", date="2027-09-21"), 409, "The plan has changed")
    _refused(_post(browser, "save", _here("vp"), ref=f"p:{theirs}", **_typed()), 409, "The plan has changed")
    assert "no longer in the plan" in _text(browser.get(_here("vp", open=f"p:{theirs}")))
    assert [r["title"] for r in _plan(committee=OTHER_COMMITTEE)] == ["Trivia night"] and _plan() == []


# --- The editor ----------------------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_adding_an_event_by_hand(visit, history, person):
    browser = visit(person)
    answer = _post(browser, "save", _here(person), ref="new", **_typed())
    (row,) = _plan()
    assert answer.headers["location"].endswith(f"&month=2027-09#ev-p:{int(row['planned_event_id'])}")
    assert (row["title"], str(row["event_date"])[:10], row["source"], row["start_time"], row["end_time"], row["location"]) == (
        "Trivia night", "2027-09-14", "manual", "19:00", "21:00", "The Social")
    assert (float(row["estimated_cost"]), float(row["fixed_cost"]), float(row["per_head_cost"]), int(row["expected_attendance"])) == (
        130.0, 130.0, 0.0, 20)
    assert row["cost_items"] == [] and row["suggestion_key"] is None
    text = _said(browser, answer)
    assert "Added Trivia night." in text and 'title="Undo: added Trivia night"' in text
    assert "Undid: added Trivia night." in _said(browser, _post(browser, "undo", _here(person))) and _plan() == []


def test_adding_a_suggestion_with_changes(visit, history):
    """The + on a suggestion opens it filled in; what is saved is what the form held, tied to the suggestion it came from."""
    browser = visit("vp")
    rec = _book("vp").by_wk[GBM1]
    editor = re.search(r"<dialog.*?</dialog>", _text(browser.get(_here("vp", open=f"s:{GBM1}"))), re.S).group(0)
    assert f'name="rough" id="roughcost" min="0" max="50000" step="0.01" inputmode="decimal" value="{rec.estimated_cost:.2f}"' in editor
    text = _said(browser, _post(browser, "save", _here("vp"), ref=f"s:{GBM1}", **_typed(
        title="Kickoff GBM", day="2027-09-02", people="60", rough="245.5")))
    (row,) = _plan()
    assert (float(row["estimated_cost"]), float(row["fixed_cost"]), float(row["per_head_cost"])) == (245.5, 245.5, 0.0)
    assert (row["title"], str(row["event_date"])[:10], row["source"], row["suggestion_key"], row["kind"]) == (
        "Kickoff GBM", "2027-09-02", "suggested", rec.key, "GBM")
    assert "Added Kickoff GBM." in text and GBM1 not in _book("vp").by_wk


def test_a_cost_can_be_a_list_of_items_that_adds_itself_up(visit, history):
    browser = visit("vp")
    rec = _book("vp").by_wk[GBM2]
    answer = _post(browser, "save", _here("vp"), ref=f"s:{GBM2}", item_name=["Pizza", "", "Drinks"], item_each=["15", "", "2.50"],
                   item_count=["10", "1", "20"], **_typed(title="GBM two", day="2027-09-21", rough="999"))
    _said(browser, answer)
    (row,) = _plan()
    # With items, their total is the cost: the rough figure is not read, and the empty line is dropped.
    assert float(row["estimated_cost"]) == 200.0 and float(row["fixed_cost"]) == 200.0
    assert row["cost_items"] == [{"name": "Pizza", "each": 15.0, "count": 10}, {"name": "Drinks", "each": 2.5, "count": 20}]
    assert row["suggestion_key"] == rec.key                  # the list rides with the key in storage and comes back apart
    planned = int(row["planned_event_id"])
    page = _text(browser.get(_here("vp", open=f"p:{planned}")))
    editor = re.search(r"<dialog.*?</dialog>", page, re.S).group(0)
    assert "Itemize the cost (2)" in editor and 'name="item_name" maxlength="60" placeholder="Pizza" value="Drinks"' in editor
    assert "Total of your items" in editor and "$200.00" in editor and " readonly" in editor
    assert "(2 items)" in page                               # the plan's table says the cost is itemized
    # Moving it keeps the list; clearing the list goes back to the rough figure.
    assert _post(browser, "move", _here("vp"), id=f"p:{planned}", date="2027-09-22").status_code == 303
    assert len(_plan()[0]["cost_items"]) == 2 and _plan()[0]["suggestion_key"] == rec.key
    _said(browser, _post(browser, "save", _here("vp"), ref=f"p:{planned}", item_name=["", ""], item_each=["", ""], item_count=["1", "1"],
                         **_typed(title="GBM two", day="2027-09-22", rough="80")))
    (row,) = _plan()
    assert row["cost_items"] == [] and float(row["estimated_cost"]) == 80.0 and row["suggestion_key"] == rec.key
    # Undo puts the list back.
    assert "Undid: edited GBM two." in _said(browser, _post(browser, "undo", _here("vp")))
    assert len(_plan()[0]["cost_items"]) == 2 and float(_plan()[0]["estimated_cost"]) == 200.0


@pytest.mark.parametrize("names, eaches, counts, status", [
    (["Pizza"], ["-1"], ["2"], 422), (["Pizza"], ["50001"], ["2"], 422), (["Pizza"], ["15"], ["two"], 422),
    (["Pizza"], ["15"], ["5001"], 422), (["P" * 61], ["15"], ["1"], 422),
    (["Pizza", "Soda"], ["15"], ["1", "1"], 400), (["Pizza"] * 60, ["1"] * 60, ["1"] * 60, 400),
])
def test_items_the_editor_cannot_read_save_nothing(visit, history, names, eaches, counts, status):
    browser = visit("treasurer")
    answer = _post(browser, "save", _here(), ref="new", item_name=names, item_each=eaches, item_count=counts, **_typed())
    assert answer.status_code == status and _plan() == []
    if status == 422:
        editor = re.search(r"<dialog.*?</dialog>", _text(answer), re.S).group(0)
        assert "Each item needs a name" in editor and f'value="{names[0]}"' in editor      # the line is still there to fix


def test_editing_a_planned_event_and_undoing_it(visit, history):
    browser = visit("treasurer")
    planned = _planned()
    answer = _post(browser, "save", _here(), ref=f"p:{planned}", **_typed(title="Trivia finals", day="2027-10-05", people="40", rough="110"))
    assert answer.headers["location"].endswith(f"&month=2027-10#ev-p:{planned}")
    text = _said(browser, answer)
    (row,) = _plan()
    assert "Saved Trivia finals." in text and 'title="Undo: edited Trivia night"' in text
    assert (row["title"], str(row["event_date"])[:10], float(row["estimated_cost"]), row["source"]) == ("Trivia finals", "2027-10-05", 110.0, "manual")
    after = _said(browser, _post(browser, "undo", _here()))
    (row,) = _plan()
    assert "Undid: edited Trivia night." in after and 'title="Nothing to undo yet."' in after
    assert (row["title"], str(row["event_date"])[:10], float(row["estimated_cost"]), int(row["planned_event_id"])) == (
        "Trivia night", "2027-09-14", 120.0, planned)


@pytest.mark.parametrize("changes, words", [
    ({"start": "half seven"}, "Times need to look like 6:30 PM or 18:30, or be left empty."),
    ({"end": "25:00"}, "Times need to look like 6:30 PM or 18:30, or be left empty."),
    ({"people": "a few"}, "People expected has to be a whole number from 0 to 5,000."),
    ({"people": "5001"}, "People expected has to be a whole number from 0 to 5,000."),
    ({"rough": "-1"}, "Cost has to be between $0 and $50,000."),
    ({"rough": "nan"}, "Cost has to be between $0 and $50,000."),
    ({"rough": "50001"}, "Cost has to be between $0 and $50,000."),
    ({"day": ""}, "Pick a date for the event."),
    ({"day": "2028-03-01"}, "isn't in Fall 2027"),
    ({"title": "   "}, "Every event needs a name."),
    ({"title": "T" * 130}, "is too long a name"),
    ({"place": "P" * 130}, "Keep the location under 120 characters."),
    ({"note": "N" * 500}, "Keep the note under 200 characters."),
])
def test_what_the_editor_refuses(visit, history, changes, words):
    browser = visit("treasurer")
    answer = _post(browser, "save", _here(), ref="new", **_typed(**changes))
    _refused(answer, 422, words)
    editor = re.search(r"<dialog.*?</dialog>", _text(answer), re.S).group(0)
    assert 'role="alert"' in editor
    for name, value in _typed(**changes).items():                        # what was typed is still there
        assert name == "note" or f'value="{value}"' in editor, name
    assert _plan() == []


@pytest.mark.parametrize("ref, status", [("", 400), ("p:", 400), ("idea:x", 400), ("p:999999", 409), ("s:0123456789", 409)])
def test_the_editor_needs_something_real_to_save_to(visit, history, ref, status):
    assert _post(visit("treasurer"), "save", _here(), ref=ref, **_typed()).status_code == status
    assert _plan() == []


def test_deleting_asks_first_and_undo_brings_it_back(visit, history):
    browser = visit("vp")
    planned = _planned()
    asking = _text(browser.get(_here("vp", open=f"p:{planned}", step="delete")))
    assert "Delete Trivia night? It was planned at $120.00." in asking and _plan() != []
    answer = _post(browser, "delete", _here("vp"), ref=f"p:{planned}")
    assert answer.headers["location"].endswith("#view")
    text = _said(browser, answer)
    assert "Deleted Trivia night." in text and 'title="Undo: deleted Trivia night"' in text and _plan() == []
    assert "Undid: deleted Trivia night." in _said(browser, _post(browser, "undo", _here("vp")))
    (row,) = _plan()
    assert (row["title"], str(row["event_date"])[:10], float(row["estimated_cost"]), row["source"]) == ("Trivia night", "2027-09-14", 120.0, "manual")


@pytest.mark.parametrize("ref, status", [("", 400), ("new", 400), ("p:x", 400), (f"s:{GBM1}", 400), ("p:999999", 409)])
def test_deleting_needs_a_planned_event(visit, history, ref, status):
    _planned()
    assert _post(visit("treasurer"), "delete", _here(), ref=ref).status_code == status
    assert len(_plan()) == 1


# --- Moving ----------------------------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_moving_a_planned_event_and_undoing_it(visit, history, person):
    browser = visit(person)
    planned = _planned()
    answer = _post(browser, "move", _here(person), id=f"p:{planned}", date="2027-10-07")
    assert answer.headers["location"].endswith(f"&month=2027-10#ev-p:{planned}")
    text = _said(browser, answer)
    assert "Moved Trivia night to Thu Oct 7." in text and str(_plan()[0]["event_date"])[:10] == "2027-10-07"
    after = _post(browser, "undo", _here(person))
    assert after.headers["location"].endswith(f"&month=2027-09#ev-p:{planned}")
    assert "Undid: moved Trivia night." in _said(browser, after) and str(_plan()[0]["event_date"])[:10] == "2027-09-14"
    assert (_plan()[0]["title"], float(_plan()[0]["estimated_cost"])) == ("Trivia night", 120.0)


def test_a_day_outside_the_semester_moves_nothing(visit, history):
    browser = visit("treasurer")
    planned = _planned()
    for target in (f"p:{planned}", f"s:{GBM1}"):
        text = _said(browser, _post(browser, "move", _here(), id=target, date="2028-01-10"))
        assert "That day isn't in Fall 2027 (Sun Aug 15 to Wed Dec 15)." in text
    assert str(_plan()[0]["event_date"])[:10] == "2027-09-14" and 'title="Nothing to undo yet."' in text
    assert _post(browser, "move", _here(), id=f"p:{planned}", date="2027-09-14").status_code == 303      # where it already is
    assert 'title="Nothing to undo yet."' in browser.get(_here()).text


@pytest.mark.parametrize("target, day, status", [
    ("", "2027-09-07", 400), ("x:1", "2027-09-07", 400), ("p:", "2027-09-07", 400), (f"s:{GBM1}", "next week", 400),
    ("p:999999", "2027-09-07", 409), ("p:one", "2027-09-07", 409), ("s:0123456789", "2027-09-07", 409),
])
def test_a_move_the_page_never_offered_is_refused(visit, history, target, day, status):
    assert _post(visit("treasurer"), "move", _here(), id=target, date=day).status_code == status
    assert _plan() == []


def test_a_moved_suggestion_is_this_persons_until_they_add_it(visit, history):
    browser = visit("treasurer")
    answer = _post(browser, "move", _here(), id=f"s:{GBM2}", date="2027-09-23")
    assert answer.headers["location"].endswith(f"&month=2027-09#ev-s:{GBM2}")
    text = _said(browser, answer)
    assert "Moved the suggestion to Thu Sep 23 — not in your plan until you add it." in text
    assert 'value="2027-09-23"' in _text(browser.get(_here(open=f"s:{GBM2}"))) and 'title="Undo: moved the GBM #2 suggestion"' in text and _plan() == []
    # Nobody else's page moved, and the plan's own data did not change.
    assert _book().by_wk[GBM2].event_date == date(2027, 9, 21)
    # Adding it now adds it where it was dragged to.
    _said(browser, _post(browser, "pick", _here(), key=GBM2))
    assert [(r["title"], str(r["event_date"])[:10]) for r in _plan()] == [("GBM #2", "2027-09-23")]


def test_undoing_a_suggestions_move_puts_it_back(visit, history):
    browser = visit("vp")
    assert _post(browser, "move", _here("vp"), id=f"s:{GBM2}", date="2027-09-23").status_code == 303
    answer = _post(browser, "undo", _here("vp"))
    assert answer.headers["location"].endswith(f"#ev-s:{GBM2}")
    text = _said(browser, answer)
    assert "Undid: moved the GBM #2 suggestion." in text
    assert 'value="2027-09-21"' in _text(browser.get(_here("vp", open=f"s:{GBM2}")))


# --- Skipping --------------------------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_skipping_restoring_and_undoing_both(visit, history, person):
    browser, here = visit(person), _here(person)
    key = lambda n: f"{OWN_COMMITTEE}|{FALL}|GBM|{n}"  # noqa: E731
    answer = _post(browser, "skip", here, key=GBM1)
    assert answer.headers["location"].endswith("#suggestions")
    text = _said(browser, answer)
    assert "Skipped GBM #1. Undo last change brings it back." in text and "3 dates to add" in _rows(text)["GBM"] and "Bring back 1 skipped" in text
    assert _settings()["dismissed_keys"] == [key(1)]
    assert "Undid: skipped GBM #1." in _said(browser, _post(browser, "undo", here)) and _settings()["dismissed_keys"] == []

    rest = [k for k in _book(person).by_wk if k in GBM]
    assert "Skipped 4 GBM events." in _said(browser, _post(browser, "skip", here, key=rest))
    assert _settings()["dismissed_keys"] == [key(n) for n in (1, 2, 3, 4)]
    text = _said(browser, _post(browser, "restore", here))
    assert "Restored 4 skipped suggestions." in text and "4 dates to add" in _rows(text)["GBM"] and _settings()["dismissed_keys"] == []
    assert "Undid: restored the skipped suggestions." in _said(browser, _post(browser, "undo", here))
    assert _settings()["dismissed_keys"] == [key(n) for n in (1, 2, 3, 4)] and _settings()["budget_share"] == 0.8


def test_restoring_with_nothing_skipped_is_refused(visit, history):
    _refused(_post(visit("treasurer"), "restore", _here()), 409, "Nothing is skipped.")


# --- Suggestions: off the calendar until asked for, and opened before they are added -----------


def test_suggestions_stay_off_the_calendar_until_asked_for(visit, history):
    browser = visit("treasurer")
    plain = _text(browser.get(_here()))
    assert 'data-state="suggested"' not in plain and "</i>Suggested</span>" not in plain
    assert re.search(r'href="[^"]*suggest=1">Show them on the calendar</a>', plain)
    shown = _text(browser.get(_here(suggest=True, span="semester")))
    assert shown.count('data-state="suggested"') >= 7 and "</i>Suggested</span>" in shown
    assert 'href="/events/plan?semester=Fall+2027&committee=5&span=semester">Take them off the calendar</a>' in shown
    # The + opens the suggestion filled in; it adds nothing by itself.
    assert f'class="pc-pick" href="/events/plan?semester=Fall+2027&committee=5&span=semester&suggest=1&open=s%3A{GBM1}"' in shown
    assert "pc-pickform" not in shown and _plan() == []
    # A change made with them showing comes back with them showing.
    answer = _post(browser, "pick", _here(suggest=True), key=GBM1)
    assert "suggest=1" in answer.headers["location"] and len(_plan()) == 1


def test_a_semester_with_nothing_to_suggest_says_why(visit):
    text = _text(visit("treasurer").get(_here()))             # no history: nothing to learn from
    assert "Suggestions (0)" in text and "nothing to suggest" in text and "suggest=1" not in text and 'id="sugfind"' not in text


def _editor(text: str) -> str:
    return re.search(r"<dialog.*?</dialog>", text, re.S)[0]


def test_picking_one_opens_it_filled_in_with_its_history(visit, history):
    browser = visit("vp")
    text = _text(browser.get(_here("vp")))
    assert f'open=s%3A{GBM1}" data-opens-panel><b>GBM</b>' in text
    form = _editor(_text(browser.get(_here("vp", open=f"s:{GBM1}"))))
    assert 'value="GBM #1"' in form and 'name="people"' in form and 'value="51"' in form and "Past events</summary>" in form
    assert "Add all 4 dates as suggested" in form and "Stop suggesting GBM<" in form and form.count(f'name="key" value="{GBM1}"') == 2
    one = _editor(_text(browser.get(_here("vp", open=f"s:{MIXER}"))))
    assert "dates as suggested" not in one and "Stop suggesting" in one
    theirs = _editor(_text(_now(visit, "president").get(_here("president", open=f"s:{GBM1}"))))
    assert "Stop suggesting" not in theirs and "Add all" not in theirs and "Add to plan" not in theirs


def test_the_form_for_typing_figures_into_a_suggestion_is_gone(visit, history):
    assert _post(visit("treasurer"), "tune", _here(), key=GBM1, people=80, head="5", fixed="20").status_code in (404, 405)
    assert _book().by_wk[GBM1].expected_attendance == 51


# --- The share of the budget -----------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_the_share_of_the_budget_is_saved_with_what_was_skipped(visit, history, person):
    browser, here = visit(person), _here(person)
    assert _post(browser, "skip", here, key=MIXER).status_code == 303
    text = _said(browser, _post(browser, "share", here, share=60))
    assert "Planned events now aim for 60% of the budget." in text and "Plan up to here (60%)" in text
    assert _settings() == {"budget_share": 0.6, "dismissed_keys": [f"{OWN_COMMITTEE}|{FALL}|Mixer|1"]}


@pytest.mark.parametrize("share", ["101", "-5", "half", ""])
def test_a_share_outside_0_to_100_is_refused(visit, history, share):
    _refused(_post(visit("treasurer"), "share", _here(), share=share), 422, "The share has to be between 0% and 100%.")
    assert _settings()["budget_share"] == 0.8


# --- Undo ------------------------------------------------------------------------------------


def test_nothing_to_undo(visit, history):
    _refused(_post(visit("treasurer"), "undo", _here()), 409, "There is nothing to undo.")


def _with_undo(client, person: str, slot: dict) -> None:
    client.cookies.clear()
    client.cookies.set("fmd_session", session_cookie({who.SESSION_SAMPLE: who.to_session(PEOPLE[person], "sample"), eventplan.UNDO: slot}))


def test_an_undo_is_for_whoever_made_the_change_on_that_plan(client, history):
    planned = _planned(by=PEOPLE["treasurer"].email)
    slot = {"for": f"{PEOPLE['treasurer'].email}|{OWN_COMMITTEE}|{FALL}", "kind": "added", "label": "added Trivia night", "pids": [planned], "edits": {}}
    _with_undo(client, "vp", slot)                                   # the same browser, now someone else
    assert 'title="Nothing to undo yet."' in client.get(_here("vp")).text
    _refused(_post(client, "undo", _here("vp")), 409, "There is nothing to undo.")
    _with_undo(client, "treasurer", slot)                            # the same person, on another semester's plan
    _refused(_post(client, "undo", _here(semester=SPRING)), 409, "There is nothing to undo.")
    assert len(_plan()) == 1
    _with_undo(client, "treasurer", slot)
    assert "Undid: added Trivia night." in _said(client, _post(client, "undo", _here())) and _plan() == []


@pytest.mark.parametrize("slot", [
    {"kind": "revert", "label": "edited something"}, {"kind": "revert", "label": "x", "pid": 999999, "fields": {"title": "Gone"}},
    {"kind": "added", "label": "x", "pids": [999999]}, {"kind": "deleted", "label": "x"},
    {"kind": "sideways", "label": "x"}, {"kind": "ghost", "label": "x"},
])
def test_an_undo_that_no_longer_applies_says_so_and_changes_nothing(client, history, slot):
    planned = _planned()
    _with_undo(client, "treasurer", {"for": f"{PEOPLE['treasurer'].email}|{OWN_COMMITTEE}|{FALL}"} | slot)
    text = _said(client, _post(client, "undo", _here()))
    assert "Couldn't undo that." in text and 'title="Nothing to undo yet."' in text
    assert [(int(r["planned_event_id"]), r["title"]) for r in _plan()] == [(planned, "Trivia night")]


def test_an_undo_cannot_reach_another_committees_plan(client, history):
    theirs = _planned(committee=OTHER_COMMITTEE)
    owner = f"{PEOPLE['vp'].email}|{OWN_COMMITTEE}|{FALL}"
    for slot in ({"kind": "added", "label": "x", "pids": [theirs]}, {"kind": "revert", "label": "x", "pid": theirs, "fields": {"title": "Ours"}}):
        _with_undo(client, "vp", {"for": owner} | slot)
        assert "Couldn't undo that." in _said(client, _post(client, "undo", _here("vp")))
    assert [r["title"] for r in _plan(committee=OTHER_COMMITTEE)] == ["Trivia night"]


# --- Game days -------------------------------------------------------------------------------


@pytest.mark.parametrize("person", ["treasurer", "admin"])
def test_the_treasurer_types_the_games_in(visit, history, person):
    browser = visit(person)
    assert "Tailgate" not in _text(browser.get(_here()))
    answer = _post(browser, "games", _here(), date=["2027-09-25", "", ""], opponent=["  Tennessee ", "Georgia", ""], venue=["home", "neutral", "home"])
    assert answer.headers["location"].endswith("#games")
    text = _said(browser, answer)
    assert "Saved 2 games for Fall 2027." in text and "Game days · 2" in text
    assert "Tailgate · vs Tennessee" in _text(browser.get(_here(month=(2027, 9), suggest=True)))
    assert sorted(_games()) == [("", "Georgia", "neutral", "manual"), ("2027-09-25", "Tennessee", "home", "manual")]
    # Clearing an opponent takes that game off.
    _said(browser, _post(browser, "games", _here(), date=["2027-09-25", ""], opponent=["", "Georgia"], venue=["home", "neutral"]))
    assert _games() == [("", "Georgia", "neutral", "manual")]


@pytest.mark.parametrize("person", ["vp", "member"])
@pytest.mark.parametrize("action", ["games", "games/fetch"])
def test_only_the_treasurer_saves_games(visit, history, monkeypatch, person, action):
    monkeypatch.setattr(game_schedule, "fetch_schedule", lambda *a, **k: [{"date": date(2027, 9, 25), "opponent": "Tennessee", "venue": "home"}])
    answer = _post(visit(person), action, _here(person if person == "vp" else "treasurer"), date="2027-09-25", opponent="Tennessee", venue="home")
    assert answer.status_code == 403 and _games() == []


@pytest.mark.parametrize("semester, fields, status, words", [
    (SPRING, {"date": "2027-02-06", "opponent": "Tennessee", "venue": "home"}, 409, "There is no football in Spring 2027."),
    (FALL, {"date": "2027-09-25", "opponent": "Tennessee", "venue": "the moon"}, 400, "That is not a form from this page."),
    (FALL, {"date": "soon", "opponent": "Tennessee", "venue": "home"}, 400, "That is not a form from this page."),
    (FALL, {"date": ["2027-09-25", "2027-10-02"], "opponent": "Tennessee", "venue": "home"}, 400, "That is not a form from this page."),
    (FALL, {"date": "2028-02-06", "opponent": "Tennessee", "venue": "home"}, 422, "A game's date has to be inside the semester."),
])
def test_games_the_form_cannot_take(visit, history, semester, fields, status, words):
    _refused(_post(visit("treasurer"), "games", _here(semester=semester), **fields), status, words)
    assert _games(semester) == []


def test_fetching_the_games(visit, history, monkeypatch):
    browser = visit("treasurer")
    monkeypatch.setattr(game_schedule, "fetch_schedule", lambda *a, **k: None)
    text = _said(browser, _post(browser, "games/fetch", _here()))
    assert "The AI schedule lookup isn't available here (or found nothing)." in text and _games() == []
    monkeypatch.setattr(game_schedule, "fetch_schedule", lambda *a, **k: [
        {"date": date(2027, 9, 25), "opponent": "Tennessee", "venue": "home"}, {"date": None, "opponent": "Georgia", "venue": "neutral"}])
    assert "Saved 2 games for Fall 2027." in _said(browser, _post(browser, "games/fetch", _here()))
    assert sorted(_games()) == [("", "Georgia", "neutral", "ai"), ("2027-09-25", "Tennessee", "home", "ai")]
    _refused(_post(browser, "games/fetch", _here(semester=SPRING)), 409, "There is no football in Spring 2027.")


# --- Explain this ----------------------------------------------------------------------------


def test_explain_this_is_offered_only_where_it_can_run(visit, history, monkeypatch):
    browser = visit("vp")
    opened = _here("vp", open=f"s:{GBM1}")
    assert "Explain this" not in browser.get(opened).text
    monkeypatch.setattr(event_explain, "available", lambda: True)
    assert "Explain this" in browser.get(opened).text


def test_explain_this_answers_on_the_page(visit, history, monkeypatch):
    asked = []
    monkeypatch.setattr(event_explain, "explain", lambda rec, **k: asked.append((rec.title, k["actor"])) or "Held every third Tuesday.")
    monkeypatch.setattr(event_explain, "available", lambda: True)
    browser = visit("vp")
    answer = _post(browser, "explain", _here("vp"), key=GBM1)
    assert answer.status_code == 200 and asked == [("GBM #1", PEOPLE["vp"].email)]
    assert re.search(rf'id="why-{GBM1}" role="status">Held every third Tuesday\.</p>', answer.text)

    def broken(rec, **_):
        raise RuntimeError("the model is away")

    monkeypatch.setattr(event_explain, "explain", broken)
    assert "No explanation is available right now." in _post(browser, "explain", _here("vp"), key=GBM1).text
    assert _post(browser, "explain", _here("vp"), key=[GBM1, GBM2]).status_code == 400
    assert _post(browser, "explain", _here("vp"), key="0123456789").status_code == 409
    assert _plan() == []


# --- Membership's idea list ------------------------------------------------------------------


def test_memberships_idea_list_starts_an_event(visit, history, monkeypatch):
    ideas = pd.DataFrame({"idea": ["Kayaking at Lake Wauburg", "Done already"], "done": [False, True]})
    monkeypatch.setattr(repo, "load_event_ideas", lambda committee, season: ideas if (committee, season) == (5, "Fall") else ideas.iloc[0:0])
    browser = visit("vp")
    text = _text(browser.get(_here("vp")))
    assert "From your idea list" in _rows(text)["Kayaking at Lake Wauburg"] and "open=idea%3A0" in text and "Done already" not in text
    assert 'value="Kayaking at Lake Wauburg"' in _text(browser.get(_here("vp", open="idea:0")))
    assert "From your idea list" not in _text(_now(visit, "treasurer").get(_here(committee=OTHER_COMMITTEE)))
    assert "open=idea" not in _text(_now(visit, "president").get(_here("president")))      # listed, with nothing to press


# --- The semester and the week -----------------------------------------------------------------


def _grid(text: str) -> str:
    return text.split('<div class="pc-grid">', 1)[1].split('<div class="pc-agenda">', 1)[0]


def _cells(text: str) -> dict[str, tuple[list[str], bool]]:
    """Each day on the calendar, by date: its classes, and whether an event can be dropped on it."""
    found = re.finditer(r'<div class="(pc-day[^"]*)" data-date="([\d-]{10})"( data-drop)?', _grid(text))
    return {m[2]: (m[1].split(), bool(m[3])) for m in found}


def _where(text: str, ref: str) -> str:
    """The day whose cell holds this chip."""
    grid = _grid(text)
    return re.findall(r'data-date="([\d-]{10})"', grid[:grid.index(f'data-id="{ref}"')])[-1]


def _monday(day: date) -> date:
    return eventplan.week_start(day)


@pytest.mark.parametrize("person", OPENERS)
def test_everyone_who_opens_the_plan_gets_the_whole_semester(visit, history, person):
    text = _text(visit(person).get(_here(person, span="semester", suggest=True)))
    assert ">Fall 2027 · Sun Aug 15 to Wed Dec 15</h2>" in text and 'aria-current="page">Semester</a>' in text
    assert re.findall(r'<div class="pc-dow" aria-hidden="true">(\w+)</div>', text) == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    cells = _cells(text)
    # Whole weeks, Sunday to Saturday, around the term: Sun Aug 15 to Sat Dec 18, with every day of the term a day of its own.
    assert (len(cells), min(cells), max(cells)) == (18 * 7, "2027-08-15", "2027-12-18")
    inside = [day for day, (classes, _) in cells.items() if "out" not in classes]
    assert (min(inside), max(inside), len(inside)) == ("2027-08-15", "2027-12-15", 123)
    # Every suggestion of every month is on it at once, each on its own day.
    recs = _book(person).recs
    assert len({rec.event_date.month for rec in recs}) >= 3
    for rec in recs:
        assert _where(text, f"s:{eventplan.wk(rec.key)}") == rec.event_date.isoformat()
    # A chip shows the title alone there, so its tooltip carries the cost and the people.
    first = recs[0]
    assert re.search(rf'data-id="s:{eventplan.wk(first.key)}"[^>]*title="Suggestion, not planned yet: [^"]*\((\$[\d,]+|no cost yet), about \d+ people\)"', text)
    # The months are named where they start, and there is no month to step to.
    assert re.findall(r'<span class="pc-mon">(\w+)</span>', _grid(text)) == ["Aug", "Sep", "Oct", "Nov", "Dec"]
    assert "Previous month" not in text and "Next month" not in text and ">Today</a>" not in text


@pytest.mark.parametrize("person", OPENERS)
def test_everyone_who_opens_the_plan_gets_a_week(visit, history, person):
    rec = _book(person).by_wk[GBM2]
    monday = _monday(rec.event_date)
    text = _text(visit(person).get(_here(person, span="week", week=monday, suggest=True)))
    cells = _cells(text)
    assert list(cells) == [(monday + timedelta(days=n)).isoformat() for n in range(7)]
    assert 'aria-current="page">Week</a>' in text and _where(text, f"s:{GBM2}") == rec.event_date.isoformat()
    assert "6:00 PM · Hough Hall 140" in _grid(text)                    # a week has room for the time and the place
    assert f"span=week&week={monday - timedelta(days=7)}" in text and f"span=week&week={monday + timedelta(days=7)}" in text
    assert 'aria-label="Previous week"' in text and 'aria-label="Next week"' in text


def test_the_week_stays_inside_the_semester(visit, history):
    browser = visit("treasurer")
    first = _text(browser.get(_here(span="week", week=date(2020, 1, 6))))
    assert ">August 15 to 21, 2027</h2>" in first and 'aria-label="Previous week"' not in first
    assert len([day for day, (_, drop) in _cells(first).items() if drop]) == 7              # the term starts on a Sunday
    last = _text(browser.get(_here(span="week", week=date(2031, 1, 6))))
    assert ">December 12 to 18, 2027</h2>" in last and 'aria-label="Next week"' not in last
    assert [day for day, (_, drop) in _cells(last).items() if drop] == ["2027-12-12", "2027-12-13", "2027-12-14", "2027-12-15"]
    assert ">Aug 29 to Sep 4, 2027</h2>" in browser.get(_here(span="week", week=date(2027, 8, 30))).text
    # With no week named, it opens on the week of the first thing on the plan.
    opening = _cells(_text(browser.get(_here(span="week"))))
    assert min(opening) == _monday(min(rec.event_date for rec in _book().recs)).isoformat()


def test_changing_the_span_keeps_the_reader_near_where_they_were(visit, history):
    browser = visit("treasurer")
    october = _text(browser.get(_here(month=(2027, 10))))
    assert 'span=week&week=2027-09-26"' in october and 'span=semester"' in october        # the week October starts in
    week = _text(browser.get(_here(span="week", week=date(2027, 11, 8))))
    assert 'committee=5&month=2027-11"' in week and 'span=semester"' in week
    assert "span=" not in _here(month=(2027, 10)) and "month=" not in _here(span="semester", month=(2027, 10))


def test_the_address_holds_the_span_and_the_week():
    def read(**params):
        return eventplan.read({k: str(v) for k, v in params.items()}, PEOPLE["treasurer"])

    assert read().span == "month" and read(span="semester").span == "semester" and read(span="year").span == "month"
    assert read(span="week", week="2027-09-23").week == date(2027, 9, 19)       # any day names its week, which starts on Sunday
    assert read(span="week", week="soon").week is None and read(span="week", week="2027-13-40").week is None
    asked = eventplan.Asked(semester=FALL, committee=5, span="week", week=date(2027, 9, 19))
    assert asked.href() == "/events/plan?semester=Fall+2027&committee=5&span=week&week=2027-09-19"
    from urllib.parse import parse_qsl, urlsplit

    assert eventplan.read(dict(parse_qsl(urlsplit(asked.href()).query)), PEOPLE["treasurer"]) == asked


def test_only_someone_who_edits_the_plan_gets_days_to_drop_on(visit, history):
    _planned()
    for person in ("treasurer", "vp"):
        browser = _now(visit, person)
        august = _cells(_text(browser.get(_here(person, month=(2027, 8)))))
        # Before the term starts nothing lands; the first days of September, shown beside August, take a drop.
        assert august["2027-08-10"][1] is False and august["2027-08-15"][1] and august["2027-08-31"][1]
        assert august["2027-09-01"] == (["pc-day", "out", "near"], True) and august["2027-09-04"][1]
        assert "2027-09-05" not in august                     # a Sunday: the next week's
        december = _cells(_text(browser.get(_here(person, month=(2027, 12)))))
        assert december["2027-11-30"] == (["pc-day", "out", "near"], True) and december["2027-12-15"][1]
        assert december["2027-12-16"][1] is False and december["2028-01-01"] == (["pc-day", "out", "we"], False)
        whole = _text(browser.get(_here(person, span="semester")))
        assert sum(drop for _, drop in _cells(whole).values()) == 123 and 'draggable="true"' in whole
    browser = _now(visit, "president")
    for more in ({"month": (2027, 9)}, {"span": "semester"}, {"span": "week", "week": date(2027, 9, 13)}):
        text = _text(browser.get(_here("president", **more)))
        assert "Trivia night" in _grid(text) and not any(drop for _, drop in _cells(text).values())
        assert 'draggable="true"' not in text and 'id="moveform"' not in text and "pc-add" not in text


@pytest.mark.parametrize("person", EDITORS)
def test_a_drag_across_months_in_the_semester_stays_in_the_semester(visit, history, person):
    browser = visit(person)
    planned = _planned()                                                  # Tue Sep 14
    back = _here(person, span="semester", suggest=True)
    answer = _post(browser, "move", back, id=f"p:{planned}", date="2027-11-18")
    assert answer.headers["location"] == f"{back}#ev-p:{planned}" and "month=" not in back
    text = _said(browser, answer)
    assert "Moved Trivia night to Thu Nov 18." in text and _where(text, f"p:{planned}") == "2027-11-18"
    assert str(_plan()[0]["event_date"])[:10] == "2027-11-18"
    after = _post(browser, "undo", back)
    assert after.headers["location"] == f"{back}#ev-p:{planned}"
    assert _where(_said(browser, after), f"p:{planned}") == "2027-09-14" and str(_plan()[0]["event_date"])[:10] == "2027-09-14"
    # A suggestion crosses months the same way, and is still only this person's until it is added.
    rec = _book(person).by_wk[GBM1]
    moved = _post(browser, "move", back, id=f"s:{GBM1}", date="2027-10-28")
    assert moved.headers["location"] == f"{back}#ev-s:{GBM1}" and rec.event_date.month != 10
    assert _where(_said(browser, moved), f"s:{GBM1}") == "2027-10-28" and len(_plan()) == 1


def test_a_move_out_of_the_week_or_the_month_follows_the_event(visit, history):
    browser = visit("treasurer")
    planned = _planned()                                                  # Tue Sep 14, in the week of Sun Sep 12
    week = _here(span="week", week=date(2027, 9, 12))
    answer = _post(browser, "move", week, id=f"p:{planned}", date="2027-09-21")        # Alt+Down: a week on
    assert answer.headers["location"].endswith(f"&span=week&week=2027-09-19#ev-p:{planned}")
    assert _where(_said(browser, answer), f"p:{planned}") == "2027-09-21"
    assert _post(browser, "undo", week).headers["location"].endswith(f"&span=week&week=2027-09-12#ev-p:{planned}")
    # Dropped on one of October's first days, shown beside September: the page turns to October.
    answer = _post(browser, "move", _here(month=(2027, 9)), id=f"p:{planned}", date="2027-10-02")
    assert answer.headers["location"].endswith(f"&month=2027-10#ev-p:{planned}")
    assert _where(_said(browser, answer), f"p:{planned}") == "2027-10-02"


@pytest.mark.parametrize("span", ["semester", "week"])
def test_a_day_outside_the_semester_moves_nothing_in_any_span(visit, history, span):
    browser = visit("treasurer")
    planned = _planned()
    back = _here(span=span, week=date(2027, 9, 13))
    for day in ("2027-08-14", "2027-12-16"):
        text = _said(browser, _post(browser, "move", back, id=f"p:{planned}", date=day))
        assert "That day isn't in Fall 2027 (Sun Aug 15 to Wed Dec 15)." in text
    assert str(_plan()[0]["event_date"])[:10] == "2027-09-14"


@pytest.mark.parametrize("span", ["semester", "week"])
def test_a_vp_asking_for_another_committees_semester_or_week_is_refused(visit, history, span):
    theirs = _planned(title="Their kickoff", committee=OTHER_COMMITTEE)
    browser = visit("vp")
    asked = {"semester": FALL, "committee": OTHER_COMMITTEE, "span": span, "week": "2027-09-13"}
    _refused(browser.get(PAGE, params=asked), 403, "That is another committee's page.")
    back = _here("treasurer", committee=OTHER_COMMITTEE, span=span, week=date(2027, 9, 13))
    _refused(_post(browser, "move", back, id=f"p:{theirs}", date="2027-11-02"), 403, "That is another committee's page.")
    # From their own page, naming the other committee's event: it is not on their plan, so there is nothing to move.
    own = _here("vp", span=span, week=date(2027, 9, 13))
    assert _post(browser, "move", own, id=f"p:{theirs}", date="2027-11-02").status_code == 409
    assert str(_plan(committee=OTHER_COMMITTEE)[0]["event_date"])[:10] == "2027-09-14" and _plan() == []
    assert "Their kickoff" not in _text(browser.get(own))


def test_the_vp_and_the_treasurer_work_on_the_one_plan(visit, history):
    vp = visit("vp")
    _said(vp, _post(vp, "pick", _here("vp"), key=GBM1))
    [added] = _plan()
    ref = f"p:{int(added['planned_event_id'])}"
    treasurer = _now(visit, "treasurer")
    theirs = _text(treasurer.get(_here(span="semester")))
    assert "This is Membership's one plan for Fall 2027. Its VP and the treasurer both see it and change it." in theirs
    assert _where(theirs, ref) == str(added["event_date"])[:10] and "Last changed by membership@example.test on " in theirs
    _said(treasurer, _post(treasurer, "move", _here(span="semester"), id=ref, date="2027-10-05"))
    vp = _now(visit, "vp")
    again = _text(vp.get(_here("vp", span="semester")))
    assert _where(again, ref) == "2027-10-05" and "Last changed by treasurer@example.test on " in again
    assert "This is Membership's one plan for Fall 2027." in again
    # The VP changes it once more; there is still the one event, and it is the same one.
    _said(vp, _post(vp, "move", _here("vp", span="semester"), id=ref, date="2027-10-07"))
    assert [(int(r["planned_event_id"]), str(r["event_date"])[:10]) for r in _plan()] == [(int(added["planned_event_id"]), "2027-10-07")]
    assert "Last changed by you on " in _text(vp.get(_here("vp")))
    # The President reads the same plan and changes nothing; another committee's plan is not touched.
    president = _text(_now(visit, "president").get(_here("president", span="semester")))
    assert _where(president, ref) == "2027-10-07" and "Its VP and the treasurer both see it and change it." in president
    assert _plan(committee=OTHER_COMMITTEE) == []


def test_on_a_phone_the_semester_is_one_list_with_a_heading_for_each_month(visit, history):
    text = _text(visit("vp").get(_here("vp", span="semester", suggest=True)))
    agenda = text.split('<div class="pc-agenda">', 1)[1].split('<p class="caption small">', 1)[0]
    months = sorted({rec.event_date.replace(day=1) for rec in _book("vp").recs})
    assert re.findall(r'<h3 class="pc-agenda-month">(.*?)</h3>', agenda) == [f"{m:%B %Y}" for m in months]
    assert agenda.count('class="pc-agenda-day') == len({rec.event_date for rec in _book("vp").recs})
    week = _text(visit("vp").get(_here("vp", span="week", week=date(2027, 8, 9))))
    assert "Nothing on this week." in week and "pc-agenda-month" not in week


# --- Small parts -----------------------------------------------------------------------------


def test_in_the_month_a_term_starts_it_is_still_the_one_being_planned():
    terms = repo.load_bundle().terms
    assert eventplan.semester_options(date(2026, 12, 1), terms)[1] == "Spring 2027"
    assert eventplan.semester_options(date(2027, 1, 10), terms)[1] == "Spring 2027"      # January: the spring in hand
    assert eventplan.semester_options(date(2027, 2, 1), terms)[1] == "Fall 2027"
    assert eventplan.semester_options(date(2027, 8, 20), terms)[1] == "Fall 2027"       # August: the fall in hand


def test_an_address_reads_back_as_it_was_written():
    asked = eventplan.Asked(semester=FALL, committee=5, month=(2027, 10), open="p:12", step="delete",
                            suggest=True, budget=1250.5)
    from urllib.parse import parse_qsl, urlsplit

    again = eventplan.read(dict(parse_qsl(urlsplit(asked.href()).query)), PEOPLE["treasurer"])
    assert again == asked
    assert eventplan.read({"committee": "3", "open": "p:1'--", "budget": "-4", "step": "delete"}, PEOPLE["treasurer"]) == eventplan.Asked()


# --- Budget, Spent, Planned, Left ------------------------------------------------------------


def test_the_top_says_what_is_spent_planned_and_left(visit, history):
    browser = visit("treasurer")
    _planned(cost=120.0)
    text = _text(browser.get(_here()))
    figures = {name.strip(): amount for name, _, amount in re.findall(r"<dt>(?:<i[^>]*></i>)?([^<]+)(.*?)</dt>\s*<dd>([^<]+)</dd>", text, re.S)}
    assert figures == {"Rough budget": "$5,371", "Spent": "$0", "Planned": "$120", "Left after the plan": "$5,251"}
    assert "Of a $5,371 rough budget: $0 spent, $120 planned, $5,251 left." in text
    book = _book()
    room = eventplan.whole(book.fit.target - book.spent - book.ahead)
    assert "Plan up to here (80%)" in text and f"You can plan about {room} more." in text
    assert "The treasurer hasn't set Membership's Fall 2027 budget yet, so this is what Membership had in" in text
    # Past the mark, and then past the budget.
    _planned(title="Retreat", day="2027-10-02", cost=4500.0)
    assert "past the 80% mark. It still fits the budget, with less kept for surprises." in _text(browser.get(_here()))
    _planned(title="Gala", day="2027-11-06", cost=1500.0)
    over = _text(browser.get(_here()))
    assert "<dt>Over budget " in over and "This plan costs more than the budget. Move, trim or remove something." in over
    assert f"over by {eventplan.whole(6120 - book.planning_budget)}." in over
    assert "Your plan costs more than the budget." in _text(_now(visit, "vp").get(_here("vp")))
    assert "The committee can plan" not in over


def test_a_past_event_is_planned_money_until_a_statement_is_uploaded_after_it(visit, history, monkeypatch):
    """Then its real charges are under Spent, so its estimate is not counted a second time (`statements.py`)."""
    _planned(title="Kickoff", day="2026-09-10", cost=500.0, semester="Fall 2026")
    _planned(title="Study night", day="2026-11-10", cost=70.0, semester="Fall 2026")
    here = _here(semester="Fall 2026")

    def figures(text: str) -> dict:
        return dict(re.findall(r"<dt>(?:<i[^>]*></i>)?([^<]+)</dt>\s*<dd>([^<]+)</dd>", text))

    # Uploaded between the two, and today is after both: the second is waiting.
    uploaded(monkeypatch, "2026-10-05 14:00:00")
    data.forget()
    book = _book(semester="Fall 2026")
    assert (book.planned_cost, book.ahead) == (570.0, 70.0) and book.spent > 0 and book.budget > 0
    text = _text(visit("treasurer").get(here))
    assert figures(text)["Planned"] == "$70" and figures(text)["Spent"] == eventplan.whole(book.spent) and "Budget" in figures(text)
    assert "Set by the treasurer for Fall 2026." in text
    assert text.count('<span class="mute">Waiting for transaction log</span>') == 1
    november = _text(visit("treasurer").get(here + "&month=2026-11"))
    assert 'pc-wait">Waiting for transaction log<' in november and ", waiting for transaction log" in november
    # Nothing uploaded at all: both still count.
    uploaded(monkeypatch)
    data.forget()
    assert _book(semester="Fall 2026").ahead == 570.0


# --- Club calendar events take costs ---------------------------------------------------------


def _club(title: str = "Case competition", day: date = date(2027, 10, 12), committee: int = OTHER_COMMITTEE) -> int:
    """An event already on the club calendar inside Fall 2027."""
    stored = repo.sync_events([events_domain.Event(
        event_date=day, title=title, start_time="17:30", location="Heavener Hall", attendance=40, committee_id=committee,
        term_id="FA27", source="upload: schedule.xlsx").as_row()], "tests")
    assert not stored.error
    data.forget()
    events = repo.load_events()
    return int(events[events["title"] == title]["event_id"].iloc[0])


@pytest.mark.parametrize("person", EDITORS)
def test_a_club_calendar_event_opens_and_takes_costs(visit, history, person):
    club = _club()
    browser = visit(person)
    here = _here(person, month=(2027, 10))
    text = _text(browser.get(here))
    assert f'data-id="c:{club}"' in text and f"open=c%3A{club}" in text and "Enter to add costs." in text
    editor = re.search(r"<dialog.*?</dialog>", _text(browser.get(_here(person, open=f"c:{club}"))), re.S).group(0)
    assert ">Add costs to this event</h2>" in editor and "Already on the club calendar." in editor
    assert 'value="Case competition"' in editor and 'value="2027-10-12"' in editor and 'value="17:30"' in editor
    assert 'value="Heavener Hall"' in editor and 'name="people" min="0" max="5000" step="1" inputmode="numeric" value="40"' in editor
    answer = _post(browser, "save", here, ref=f"c:{club}", item_name=["Catering"], item_each=["12"], item_count=["40"],
                   **_typed(title="Case competition", day="2027-10-12", start="17:30", end="", place="Heavener Hall", people="40", rough="0"))
    after = _said(browser, answer)
    (row,) = _plan()
    assert (row["suggestion_key"], row["source"], float(row["estimated_cost"])) == (plan_costs.club_key(club), "manual", 480.0)
    # One chip for it, not two; the plan says where it came from; the club calendar's own event is as it was.
    assert f'data-id="c:{club}"' not in after and f'data-id="p:{int(row["planned_event_id"])}"' in after
    assert "from the club calendar" in after
    events = repo.load_events()
    assert int(events[events["event_id"] == club]["committee_id"].iloc[0]) == OTHER_COMMITTEE
    # Opening it again, or saving it again, is the planned event: never a second one.
    again = re.search(r"<dialog.*?</dialog>", _text(browser.get(_here(person, open=f"c:{club}"))), re.S).group(0)
    assert ">Edit event</h2>" in again and f'name="ref" value="p:{int(row["planned_event_id"])}"' in again
    _said(browser, _post(browser, "save", here, ref=f"c:{club}", **_typed(title="Case competition", day="2027-10-12", rough="300")))
    (row,) = _plan()
    assert float(row["estimated_cost"]) == 300.0 and row["suggestion_key"] == plan_costs.club_key(club)


def test_a_club_event_that_is_not_there_saves_nothing(visit, history):
    browser = visit("treasurer")
    assert "This event is no longer in the plan." in _text(browser.get(_here(open="c:999999")))
    assert _post(browser, "save", _here(), ref="c:999999", **_typed()).status_code == 409 and _plan() == []
    outside = _club(title="Spring banquet", day=date(2028, 3, 3))           # on the club calendar, in another semester
    assert _post(browser, "save", _here(), ref=f"c:{outside}", **_typed()).status_code == 409 and _plan() == []


def test_the_president_reads_a_club_event_and_changes_nothing(visit, history):
    club = _club()
    browser = visit("president")
    assert "Enter to view." in _text(browser.get(_here("president", month=(2027, 10))))
    editor = re.search(r"<dialog.*?</dialog>", _text(browser.get(_here("president", open=f"c:{club}"))), re.S).group(0)
    assert ">Event</h2>" in editor and '<fieldset class="editfields" disabled>' in editor and "Add to plan" not in editor
    _refused(_post(browser, "save", _here("president"), ref=f"c:{club}", **_typed()), 403, "Read-only access.")
    assert _plan() == []


# --- Men's basketball at home ----------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_a_basketball_home_game_starts_an_event(visit, history, person):
    game = game_schedule.basketball_home_games(date(2027, 1, 1), date(2027, 5, 31))[0]
    ref = f"game:{game['date'].isoformat()}"
    browser = visit(person)
    here = _here(person, semester=SPRING)
    editor = re.search(r"<dialog.*?</dialog>", _text(browser.get(_here(person, semester=SPRING, open=ref))), re.S).group(0)
    assert ">Add an event</h2>" in editor and f'value="Basketball vs {game["opponent"]}"' in editor
    assert f'value="{game["date"].isoformat()}"' in editor and "O'Connell Center" in html.unescape(editor)
    answer = _post(browser, "save", here, ref=ref, **_typed(title=f"Basketball vs {game['opponent']}", day=game["date"].isoformat(),
                                                           start="", end="", place="O'Connell Center", rough="60"))
    after = _said(browser, answer)
    (row,) = _plan(SPRING)
    assert (row["suggestion_key"], row["source"], float(row["estimated_cost"])) == (ref, "manual", 60.0)
    # The game's line now opens the planned event, and saving from the game again edits it.
    assert f'open=p%3A{int(row["planned_event_id"])}" data-opens-panel title="In your plan. Open it to edit."' in after
    _said(browser, _post(browser, "save", here, ref=ref, **_typed(title="Watch party", day=game["date"].isoformat(), rough="75")))
    (row,) = _plan(SPRING)
    assert (row["title"], float(row["estimated_cost"]), row["suggestion_key"]) == ("Watch party", 75.0, ref)


def test_a_day_with_no_home_game_starts_nothing(visit, history):
    browser = visit("treasurer")
    assert "This event is no longer in the plan." in _text(browser.get(_here(semester=SPRING, open="game:2027-01-07")))
    assert _post(browser, "save", _here(semester=SPRING), ref="game:2027-01-07", **_typed(day="2027-01-07")).status_code == 409
    assert _plan(SPRING) == []


def test_the_president_sees_the_games_and_cannot_start_an_event_from_one(visit, history):
    game = game_schedule.basketball_home_games(date(2027, 1, 1), date(2027, 5, 31))[0]
    browser = visit("president")
    text = _text(browser.get(_here("president", semester=SPRING)))
    assert "Men's basketball (" in text and game["opponent"] in text and "open=game" not in text
    assert "This event is no longer in the plan." in _text(browser.get(_here("president", semester=SPRING, open=f"game:{game['date'].isoformat()}")))


def test_a_vp_cannot_cost_a_club_event_or_a_game_into_another_committees_plan(visit, history):
    club = _club()
    browser = visit("vp")
    back = _here("treasurer", committee=OTHER_COMMITTEE)
    _refused(_post(browser, "save", back, ref=f"c:{club}", **_typed()), 403, "That is another committee's page.")
    _refused(browser.get(PAGE, params={"semester": FALL, "committee": OTHER_COMMITTEE, "open": f"c:{club}"}), 403,
             "That is another committee's page.")
    assert _plan() == [] and _plan(committee=OTHER_COMMITTEE) == []
