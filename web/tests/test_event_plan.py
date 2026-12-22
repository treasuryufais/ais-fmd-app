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
from ais_fmd.domain import event_explain, game_schedule
from ais_fmd.domain import event_recommender as recommender
from ais_fmd.domain import events as events_domain

from .conftest import OTHER_COMMITTEE, OWN_COMMITTEE, PEOPLE, session_cookie

PAGE = "/events/plan"
TODAY = date(2026, 12, 1)          # Fall 2026 is on; Spring 2027 is next, and Fall 2027 has football
FALL, SPRING = "Fall 2027", "Spring 2027"
OPENERS, EVERYONE = ["vp", "president", "treasurer", "admin"], ["member", "vp", "president", "treasurer", "admin"]
EDITORS = ["vp", "treasurer", "admin"]
WRITES = ["save", "delete", "move", "pick", "skip", "restore", "tune", "share", "undo", "games", "games/fetch", "explain"]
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
             semester: str = FALL) -> int:
    """An event already in a committee's plan."""
    result, planned_id = repo.save_planned_event(
        committee, semester, {"title": title, "event_date": day, "estimated_cost": cost, "fixed_cost": cost, "per_head_cost": 0,
                              "expected_attendance": 20, "source": "manual"}, (committee,), "tests")
    assert not result.error, result.error
    data.forget()
    return int(planned_id)


def _typed(**changes) -> dict:
    """The editor's fields, filled in."""
    return {"title": "Trivia night", "day": "2027-09-14", "start": "19:00", "end": "21:00", "place": "The Social",
            "people": "20", "head": "5", "fixed": "30", "note": "Bring a team."} | changes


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
    assert "We suggested Fall 2027 from" in text and "GBM #1" in text and "Suggestions · 7" in text
    assert 'aria-current="page">Plan</a>' in answer.text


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
    assert 'name="committee"' in theirs and "from Membership's past semesters" in theirs
    own = _text(_now(visit, "vp").get(_here("vp")))
    assert 'name="committee"' not in own and "Plan Membership's events" in own and "from your committee's past semesters" in own


def test_a_vp_asking_for_another_committee_is_refused(visit, history):
    browser = visit("vp")
    _refused(browser.get(PAGE, params={"semester": FALL, "committee": OTHER_COMMITTEE}), 403, "That is another committee's page.")
    assert browser.get(PAGE, params={"semester": FALL, "committee": OWN_COMMITTEE}).status_code == 200


@pytest.mark.parametrize("action", ["save", "delete", "move", "pick", "skip", "restore", "tune", "share", "undo", "explain"])
def test_a_vp_sending_a_form_from_another_committees_page_is_refused(visit, history, action):
    theirs = _planned(committee=OTHER_COMMITTEE)
    back = _here("treasurer", committee=OTHER_COMMITTEE)
    answer = _post(visit("vp"), action, back, key=GBM1, ref=f"p:{theirs}", id=f"p:{theirs}", date="2027-09-07", share="50",
                   people="5", head="1", fixed="1", **{k: v for k, v in _typed().items() if k != "people" and k != "head" and k != "fixed"})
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


@pytest.mark.parametrize("action", ["save", "delete", "move", "pick", "skip", "restore", "tune", "share", "undo", "games", "games/fetch"])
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


def test_a_spring_has_no_football(visit, history):
    text = visit("treasurer").get(_here(semester=SPRING)).text
    assert "No football in this semester" in text and 'action="/events/plan/games"' not in text


def test_the_month_stays_inside_the_semester(visit, history):
    browser = visit("treasurer")
    assert ">August 2027</h2>" in browser.get(_here()).text                        # the first suggestion's month
    assert ">December 2027</h2>" in browser.get(_here(month=(2031, 1))).text
    assert ">August 2027</h2>" in browser.get(_here(month=(2020, 1))).text
    assert ">October 2027</h2>" in browser.get(PAGE, params={"semester": FALL, "month": "2027-10"}).text
    assert ">August 2027</h2>" in browser.get(PAGE, params={"semester": FALL, "month": "soon"}).text


def test_the_address_holds_the_tier_and_the_two_switches(visit, history):
    browser = visit("treasurer")
    plain = _text(browser.get(_here()))
    assert "Basketball game" not in plain and "Show free outings (1)" in plain and 'aria-checked="true"' not in plain
    free = _text(browser.get(_here(free=True, tier="occasional")))
    assert "Basketball game" in free and "No cost yet" in free and 'aria-current="page">Occasional' in free
    assert free.count('aria-checked="true"') == 1 and "Suggestions · 8" in free
    rare = _text(browser.get(_here(one_offs=True, tier="rare")))
    assert 'aria-current="page">Tried once or twice' in rare and rare.count('aria-checked="true"') == 1 and "Nothing here." in rare
    assert 'aria-current="page">Staples' in _text(browser.get(PAGE, params={"semester": FALL, "tier": "sideways"}))


def test_a_budget_typed_in_is_planned_against_and_never_saved(visit, history):
    browser = visit("treasurer")
    assert "against an assumed budget of $5,371." in _text(browser.get(_here()))
    assert "against an assumed budget of $1,000." in _text(browser.get(_here(budget=1000.0)))
    assert "against an assumed budget of $5,371." in _text(browser.get(_here()))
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
    assert f"Your plan · 1 event, ${cost:,.2f}" in text and "Suggestions · 6" in text
    assert GBM1 not in _book(person).by_wk


def test_on_a_narrow_screen_a_change_lands_on_the_half_that_shows_it(visit, history):
    browser, here = visit("vp"), _here("vp", view="suggestions")
    assert "view=suggestions" not in _post(browser, "pick", here, key=GBM1).headers["location"]          # the calendar, on its chip
    assert "view=suggestions" not in _post(browser, "pick", here, key=GBM[1:]).headers["location"]       # the plan's list
    assert _post(browser, "skip", here, key=MIXER).headers["location"].endswith("&view=suggestions#suggestions")


def test_a_suggestion_cannot_be_added_twice(visit, history):
    browser = visit("vp")
    assert _post(browser, "pick", _here("vp"), key=GBM1).status_code == 303
    _refused(_post(browser, "pick", _here("vp"), key=GBM1), 409, "The plan has changed since you opened it.")
    assert len(_plan()) == 1


def test_adding_all_of_a_kinds_dates(visit, history):
    browser = visit("vp")
    answer = _post(browser, "pick", _here("vp"), key=GBM)
    assert answer.headers["location"].endswith("#yourplan")
    text = _said(browser, answer)
    assert "Added 4 GBM events to your plan." in text and 'title="Undo: added 4 GBM events"' in text
    assert [r["title"] for r in _plan()] == ["GBM #1", "GBM #2", "GBM #3", "GBM #4"]


def test_add_all_that_fit_asks_first(visit, history):
    browser = visit("treasurer")
    offered, _ = eventplan.addable(_book())
    assert len(offered) == 7
    asking = _text(browser.get(_here(addall=True)))
    total = sum(r.estimated_cost for r in offered)
    assert f"Adds 7 events, ${total:,.2f}. Add them?" in asking and "Yes, add them" in asking and _plan() == []
    assert "Yes, add them" not in _text(browser.get(_here()))
    text = _said(browser, _post(browser, "pick", _here(), bulk=1, key=[eventplan.wk(r.key) for r in offered]))
    assert "Added 7 events to your plan." in text and len(_plan()) == 7 and "Add all that fit (0 · $0.00)" in text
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
        130.0, 30.0, 5.0, 20)
    text = _said(browser, answer)
    assert "Added Trivia night." in text and 'title="Undo: added Trivia night"' in text
    assert "Undid: added Trivia night." in _said(browser, _post(browser, "undo", _here(person))) and _plan() == []


def test_adding_a_suggestion_with_changes_keeps_the_figures_it_was_shown_with(visit, history):
    """A cost per head such as $3.7916 is shown as 3.79; sent back untouched it still costs what the card said, as on Streamlit."""
    browser = visit("vp")
    rec = _book("vp").by_wk[GBM1]
    shown = f"{rec.per_head_cost:.2f}"
    assert rec.per_head_cost != float(shown) and rec.fixed_cost == 0          # the history's figure is not a whole cent
    text = _said(browser, _post(browser, "save", _here("vp"), ref=f"s:{GBM1}", **_typed(
        title="Kickoff GBM", day="2027-09-02", people="60", head=shown, fixed="0.00")))
    (row,) = _plan()
    assert float(row["estimated_cost"]) == round(60 * rec.per_head_cost, 2)
    assert (row["title"], str(row["event_date"])[:10], row["source"], row["suggestion_key"], row["kind"]) == (
        "Kickoff GBM", "2027-09-02", "suggested", rec.key, "GBM")
    assert "Added Kickoff GBM." in text and GBM1 not in _book("vp").by_wk
    # A figure that was changed is taken as typed.
    _said(browser, _post(browser, "save", _here("vp"), ref=f"s:{GBM2}", **_typed(title="GBM two", day="2027-09-21", people="60", head="4", fixed="10")))
    assert float(_plan()[1]["estimated_cost"]) == 250.0


def test_editing_a_planned_event_and_undoing_it(visit, history):
    browser = visit("treasurer")
    planned = _planned()
    answer = _post(browser, "save", _here(), ref=f"p:{planned}", **_typed(title="Trivia finals", day="2027-10-05", people="40", head="2.5", fixed="10"))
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
    ({"start": "7pm"}, "Times need to look like 18:30, or be left empty."),
    ({"end": "25:00"}, "Times need to look like 18:30, or be left empty."),
    ({"people": "a few"}, "People expected has to be a whole number from 0 to 5,000."),
    ({"people": "5001"}, "People expected has to be a whole number from 0 to 5,000."),
    ({"head": "-1"}, "$ per person has to be between $0 and $1,000."),
    ({"head": "nan"}, "$ per person has to be between $0 and $1,000."),
    ({"fixed": "50001"}, "Fixed $ has to be between $0 and $50,000."),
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
    assert answer.headers["location"].endswith("#yourplan")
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
    assert "<b>Thu Sep 23" in text and 'title="Undo: moved the GBM #2 suggestion"' in text and _plan() == []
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
    assert "Undid: moved the GBM #2 suggestion." in text and "<b>Thu Sep 23" not in text and "<b>Tue Sep 21" in text


# --- Skipping --------------------------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_skipping_restoring_and_undoing_both(visit, history, person):
    browser, here = visit(person), _here(person)
    key = lambda n: f"{OWN_COMMITTEE}|{FALL}|GBM|{n}"  # noqa: E731
    answer = _post(browser, "skip", here, key=GBM1)
    assert answer.headers["location"].endswith("#suggestions")
    text = _said(browser, answer)
    assert "Skipped GBM #1. Undo last change brings it back." in text and "Suggestions · 6" in text and "Restore skipped (1)" in text
    assert _settings()["dismissed_keys"] == [key(1)]
    assert "Undid: skipped GBM #1." in _said(browser, _post(browser, "undo", here)) and _settings()["dismissed_keys"] == []

    rest = [k for k in _book(person).by_wk if k in GBM]
    assert "Skipped 4 GBM events." in _said(browser, _post(browser, "skip", here, key=rest))
    assert _settings()["dismissed_keys"] == [key(n) for n in (1, 2, 3, 4)]
    text = _said(browser, _post(browser, "restore", here))
    assert "Restored 4 skipped suggestions." in text and "Suggestions · 7" in text and _settings()["dismissed_keys"] == []
    assert "Undid: restored the skipped suggestions." in _said(browser, _post(browser, "undo", here))
    assert _settings()["dismissed_keys"] == [key(n) for n in (1, 2, 3, 4)] and _settings()["budget_share"] == 0.8


def test_restoring_with_nothing_skipped_is_refused(visit, history):
    _refused(_post(visit("treasurer"), "restore", _here()), 409, "Nothing is skipped.")


# --- Figures typed into a suggestion ---------------------------------------------------------


def test_figures_typed_into_a_suggestion_are_this_persons_until_added(visit, history):
    browser = visit("treasurer")
    rec = _book().by_wk[GBM1]
    was = f"About ${rec.estimated_cost:,.2f}"
    answer = _post(browser, "tune", _here(), key=GBM1, people=80, head=f"{rec.per_head_cost:.2f}", fixed="0.00")
    assert answer.headers["location"].endswith(f"#sg-{GBM1}")
    text = _said(browser, answer)
    cost = round(80 * rec.per_head_cost, 2)
    assert f"GBM #1: about ${cost:,.2f}. Not in your plan until you add it." in text and f"About ${cost:,.2f}" in text
    assert _plan() == [] and _book().by_wk[GBM1].expected_attendance == 51          # stored nowhere but this visit
    theirs = _text(_now(visit, "vp").get(_here("vp")))
    assert f"About ${cost:,.2f}" not in theirs and was in theirs

    browser = _now(visit, "treasurer")
    assert _post(browser, "tune", _here(), key=GBM1, people=80, head="5", fixed="20").status_code == 303
    _said(browser, _post(browser, "pick", _here(), key=GBM1))
    (row,) = _plan()
    assert (int(row["expected_attendance"]), float(row["per_head_cost"]), float(row["fixed_cost"]), float(row["estimated_cost"])) == (80, 5.0, 20.0, 420.0)
    # Taking the add back brings the suggestion back as it was typed.
    text = _said(browser, _post(browser, "undo", _here()))
    assert "About $420.00" in text and _plan() == []


def test_a_cost_typed_into_a_doubtful_suggestion_stays_out_of_the_totals_until_it_is_added(visit, history):
    """As on Streamlit: the shared fit leaves a kind with a cost to check out of the totals whatever is typed in."""
    browser, here = visit("treasurer"), _here(semester=SPRING)
    formal = _wk("Semi-formal", semester=SPRING)
    assert eventplan.no_cost(_book(semester=SPRING).by_wk[formal])
    assert "1 suggestion with no cost yet is left out of these figures." in _text(browser.get(here))
    text = _said(browser, _post(browser, "tune", here, key=formal, people=70, head="4", fixed="50"))
    assert "Semi-formal: $330.00 noted. It still shows as no cost yet and stays out of the totals" in text
    assert "1 suggestion with no cost yet is left out of these figures." in text
    _said(browser, _post(browser, "pick", here, key=formal))
    (row,) = _plan(SPRING)
    assert (row["title"], float(row["estimated_cost"]), int(row["expected_attendance"])) == ("Semi-formal", 330.0, 70)


@pytest.mark.parametrize("fields, status", [
    ({"key": GBM1, "people": "lots", "head": "1", "fixed": "1"}, 422), ({"key": GBM1, "people": "5", "head": "1001", "fixed": "1"}, 422),
    ({"key": GBM1, "people": "5", "head": "1"}, 422), ({"key": [GBM1, GBM2], "people": "5", "head": "1", "fixed": "1"}, 400),
    ({"people": "5", "head": "1", "fixed": "1"}, 400), ({"key": "0123456789", "people": "5", "head": "1", "fixed": "1"}, 409),
])
def test_figures_that_cannot_be_read_change_nothing(visit, history, fields, status):
    browser = visit("treasurer")
    was = f"About ${_book().by_wk[GBM1].estimated_cost:,.2f}"
    assert _post(browser, "tune", _here(), **fields).status_code == status
    assert was in _text(browser.get(_here()))


# --- The share of the budget -----------------------------------------------------------------


@pytest.mark.parametrize("person", EDITORS)
def test_the_share_of_the_budget_is_saved_with_what_was_skipped(visit, history, person):
    browser, here = visit(person), _here(person)
    assert _post(browser, "skip", here, key=MIXER).status_code == 303
    text = _said(browser, _post(browser, "share", here, share=60))
    assert "Planned events now aim for 60% of the budget." in text and "Target 60%" in text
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
    planned = _planned()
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
    assert "Tailgate · vs Tennessee" in _text(browser.get(_here(month=(2027, 9))))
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
    assert "Explain this" not in browser.get(_here("vp")).text
    monkeypatch.setattr(event_explain, "available", lambda: True)
    assert "Explain this" in browser.get(_here("vp")).text


def test_explain_this_answers_on_the_page(visit, history, monkeypatch):
    asked = []
    monkeypatch.setattr(event_explain, "explain", lambda rec, **k: asked.append((rec.title, k["actor"])) or "Held every third Tuesday.")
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
    assert "From your idea list (1)" in text and "Plan: Kayaking at Lake Wauburg" in text and "Done already" not in text
    assert 'value="Kayaking at Lake Wauburg"' in _text(browser.get(_here("vp", open="idea:0")))
    assert "From your idea list" not in _text(_now(visit, "treasurer").get(_here(committee=OTHER_COMMITTEE)))
    assert "Plan: Kayaking" not in _text(_now(visit, "president").get(_here("president")))      # listed, with nothing to press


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
    return day - timedelta(days=day.weekday())


@pytest.mark.parametrize("person", OPENERS)
def test_everyone_who_opens_the_plan_gets_the_whole_semester(visit, history, person):
    text = _text(visit(person).get(_here(person, span="semester")))
    assert ">Fall 2027 · Sun Aug 15 to Wed Dec 15</h2>" in text and 'aria-current="page">Semester</a>' in text
    cells = _cells(text)
    # Whole weeks around the term: Mon Aug 9 to Sun Dec 19, with every day of the term a day of its own.
    assert (len(cells), min(cells), max(cells)) == (19 * 7, "2027-08-09", "2027-12-19")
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
    text = _text(visit(person).get(_here(person, span="week", week=monday)))
    cells = _cells(text)
    assert list(cells) == [(monday + timedelta(days=n)).isoformat() for n in range(7)]
    assert 'aria-current="page">Week</a>' in text and _where(text, f"s:{GBM2}") == rec.event_date.isoformat()
    assert "6:00 PM · Hough Hall 140" in _grid(text)                    # a week has room for the time and the place
    assert f"span=week&week={monday - timedelta(days=7)}" in text and f"span=week&week={monday + timedelta(days=7)}" in text
    assert 'aria-label="Previous week"' in text and 'aria-label="Next week"' in text


def test_the_week_stays_inside_the_semester(visit, history):
    browser = visit("treasurer")
    first = _text(browser.get(_here(span="week", week=date(2020, 1, 6))))
    assert ">August 9 to 15, 2027</h2>" in first and 'aria-label="Previous week"' not in first
    assert [day for day, (_, drop) in _cells(first).items() if drop] == ["2027-08-15"]      # the one day of it in the term
    last = _text(browser.get(_here(span="week", week=date(2031, 1, 6))))
    assert ">December 13 to 19, 2027</h2>" in last and 'aria-label="Next week"' not in last
    assert [day for day, (_, drop) in _cells(last).items() if drop] == ["2027-12-13", "2027-12-14", "2027-12-15"]
    assert ">Aug 30 to Sep 5, 2027</h2>" in browser.get(_here(span="week", week=date(2027, 8, 30))).text
    # With no week named, it opens on the week of the first thing on the plan.
    opening = _cells(_text(browser.get(_here(span="week"))))
    assert min(opening) == _monday(min(rec.event_date for rec in _book().recs)).isoformat()


def test_changing_the_span_keeps_the_reader_near_where_they_were(visit, history):
    browser = visit("treasurer")
    october = _text(browser.get(_here(month=(2027, 10))))
    assert 'span=week&week=2027-09-27"' in october and 'span=semester"' in october        # the week October starts in
    week = _text(browser.get(_here(span="week", week=date(2027, 11, 8))))
    assert 'committee=5&month=2027-11"' in week and 'span=semester"' in week
    assert "span=" not in _here(month=(2027, 10)) and "month=" not in _here(span="semester", month=(2027, 10))


def test_the_address_holds_the_span_and_the_week():
    def read(**params):
        return eventplan.read({k: str(v) for k, v in params.items()}, PEOPLE["treasurer"])

    assert read().span == "month" and read(span="semester").span == "semester" and read(span="year").span == "month"
    assert read(span="week", week="2027-09-23").week == date(2027, 9, 20)       # any day names its week
    assert read(span="week", week="soon").week is None and read(span="week", week="2027-13-40").week is None
    asked = eventplan.Asked(semester=FALL, committee=5, span="week", week=date(2027, 9, 20), tier="rare")
    assert asked.href() == "/events/plan?semester=Fall+2027&committee=5&span=week&week=2027-09-20&tier=rare"
    from urllib.parse import parse_qsl, urlsplit

    assert eventplan.read(dict(parse_qsl(urlsplit(asked.href()).query)), PEOPLE["treasurer"]) == asked


def test_only_someone_who_edits_the_plan_gets_days_to_drop_on(visit, history):
    _planned()
    for person in ("treasurer", "vp"):
        browser = _now(visit, person)
        august = _cells(_text(browser.get(_here(person, month=(2027, 8)))))
        # Before the term starts nothing lands; the first days of September, shown beside August, take a drop.
        assert august["2027-08-10"][1] is False and august["2027-08-15"][1] and august["2027-08-31"][1]
        assert august["2027-09-01"] == (["pc-day", "out", "near"], True) and august["2027-09-05"][1]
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
    back = _here(person, span="semester")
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
    planned = _planned()                                                  # Tue Sep 14, in the week of Sep 13
    week = _here(span="week", week=date(2027, 9, 13))
    answer = _post(browser, "move", week, id=f"p:{planned}", date="2027-09-21")        # Alt+Down: a week on
    assert answer.headers["location"].endswith(f"&span=week&week=2027-09-20#ev-p:{planned}")
    assert _where(_said(browser, answer), f"p:{planned}") == "2027-09-21"
    assert _post(browser, "undo", week).headers["location"].endswith(f"&span=week&week=2027-09-13#ev-p:{planned}")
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
    text = _text(visit("vp").get(_here("vp", span="semester")))
    agenda = text.split('<div class="pc-agenda">', 1)[1].split('<p class="caption small">', 1)[0]
    months = sorted({rec.event_date.replace(day=1) for rec in _book("vp").recs})
    assert re.findall(r'<h3 class="pc-agenda-month">(.*?)</h3>', agenda) == [f"{m:%B %Y}" for m in months]
    assert agenda.count('class="pc-agenda-day') == len({rec.event_date for rec in _book("vp").recs})
    week = _text(visit("vp").get(_here("vp", span="week", week=date(2027, 8, 9))))
    assert "Nothing on this week." in week and "pc-agenda-month" not in week


# --- Small parts -----------------------------------------------------------------------------


def test_a_figure_shown_to_the_cent_keeps_its_full_value():
    assert eventplan.kept(3.79, 3.7916) == 3.7916 and eventplan.kept(3.8, 3.7916) == 3.8
    assert eventplan.kept(0.0, 0.0) == 0.0 and eventplan.kept(None, 3.7916) is None


def test_an_address_reads_back_as_it_was_written():
    asked = eventplan.Asked(semester=FALL, committee=5, month=(2027, 10), tier="rare", view="suggestions", open="p:12", step="delete",
                            one_offs=True, free=True, budget=1250.5)
    from urllib.parse import parse_qsl, urlsplit

    again = eventplan.read(dict(parse_qsl(urlsplit(asked.href()).query)), PEOPLE["treasurer"])
    assert again == asked
    assert eventplan.read({"committee": "3", "open": "p:1'--", "budget": "-4", "step": "delete"}, PEOPLE["treasurer"]) == eventplan.Asked()
