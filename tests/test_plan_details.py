"""Who runs a planned event, its stage and its requests: kept beside the cost items, and shared only as far as they should be."""

from __future__ import annotations

import pandas as pd
import pytest

from ais_fmd.data import repositories as repo
from ais_fmd.domain import plan_costs, plan_details
from tests.supabase_fake import FakeSupabase, backend_with

MEMBERSHIP, TERM = 5, "Spring 2027"
ITEMS = [{"name": "Pizza", "each": 15, "count": 10}]
FULL = {"owner": "Pat Example", "stage": "final", "room_requested": True, "marketing_requested": False}
NONE = {"owner": "", "stage": "idea", "room_requested": False, "marketing_requested": False}


@pytest.mark.parametrize("key", ["5|Spring 2027|GBM|1", None])
@pytest.mark.parametrize("items", [ITEMS, []])
@pytest.mark.parametrize("details", [FULL, NONE])
def test_everything_stored_together_comes_back_apart(key, items, details):
    rest, found = plan_details.unpack(plan_details.pack(key, items, details))
    back, costs = plan_costs.unpack(rest)
    assert back == key and found == details and plan_costs.total(costs) == plan_costs.total(items)


def test_an_event_with_nothing_to_say_is_stored_as_it_always_was():
    assert plan_details.pack("k", [], {}) == "k" and plan_details.pack(None, [], NONE) is None
    assert plan_details.pack("k", ITEMS, {}) == plan_costs.pack("k", ITEMS)


@pytest.mark.parametrize("raw", ["{broken", "[1, 2]", '"text"', '{"stage":"sent","owner":null,"room_requested":0}'])
def test_details_nobody_can_read_are_none_at_all_and_the_costs_survive(raw):
    rest, found = plan_details.unpack(f"k{plan_details.MARK}{raw}{plan_costs.pack('', ITEMS)}")
    assert found == NONE and plan_costs.unpack(rest)[0] == "k" and plan_costs.total(plan_costs.unpack(rest)[1]) == 150


def test_an_owner_is_one_short_line_and_cannot_pass_for_a_marker():
    typed = f"  Pat{plan_costs.MARK}[]  \n Example " + "x" * 200
    rest, found = plan_details.unpack(plan_details.pack("k", ITEMS, {"owner": typed}))
    assert found["owner"].startswith("Pat #costs=[] Example") and len(found["owner"]) == plan_details.MAX_OWNER
    assert plan_costs.total(plan_costs.unpack(rest)[1]) == 150


def test_only_sent_and_dated_events_are_shared_and_never_what_they_cost():
    row = {"committee_id": MEMBERSHIP, "semester": TERM, "event_date": "2027-02-01", "title": "Trivia", "start_time": "19:00",
           "end_time": None, "location": "Hall", "estimated_cost": 91.0, "note": "secret", "expected_attendance": 40, "owner": "Pat",
           "cost_items": ITEMS, "suggestion_key": "k"}
    rows = [{**row, "planned_event_id": n, "stage": stage, "event_date": day} for n, (stage, day) in enumerate(
        [("idea", "2027-02-01"), ("calendar", "2027-02-01"), ("final", "2027-02-02"), ("final", None), (None, "2027-02-01")])]
    rows[1]["suggestion_key"] = plan_costs.club_key(77)
    out = plan_details.shared(pd.DataFrame(rows))
    assert list(out["planned_event_id"]) == [1, 2] and tuple(out.columns) == plan_details.SHARED
    assert out["club_event_id"].iloc[0] == 77 and pd.isna(out["club_event_id"].iloc[1])
    assert not {"estimated_cost", "note", "owner", "expected_attendance", "cost_items"} & set(out.columns)
    assert plan_details.shared(None).empty and plan_details.shared(pd.DataFrame()).empty


def test_an_event_made_from_a_club_one_is_on_the_calendar_already():
    assert plan_details.stage_of({"suggestion_key": plan_costs.club_key(3)}) == "calendar"
    assert plan_details.stage_of({"suggestion_key": plan_costs.club_key(3), "stage": "final"}) == "final"
    assert plan_details.stage_of({"suggestion_key": "k"}) == "idea"


def test_an_item_list_that_lost_its_line_break_is_still_read():
    """What the live backend stored for an event with items and no suggestion behind it."""
    lost = plan_costs.pack(None, ITEMS).strip()
    assert plan_costs.unpack(lost) == (None, plan_costs.clean_items(ITEMS))
    assert plan_costs.unpack(lost, 150)[1] and plan_costs.unpack(lost, 90) == (None, []), "a cost typed since then wins"


@pytest.fixture(params=["sqlite", "supabase"])
def store(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        from ais_fmd.data.sqlite_backend import SqliteBackend
        made = SqliteBackend(tmp_path / "plan.db")
    else:
        made = backend_with(FakeSupabase(planned_events=[]))
    monkeypatch.setattr(repo, "backend", lambda: made)
    repo.invalidate()
    yield made
    repo.invalidate()


def _save(event: dict) -> int:
    result, saved = repo.save_planned_event(MEMBERSHIP, TERM, event, (MEMBERSHIP,), "vp@sandbox.local")
    assert not result.error
    return saved


def _row() -> dict:
    return repo.load_planned_events((MEMBERSHIP,), TERM).iloc[0].to_dict()


def test_details_outlive_every_save_that_does_not_mention_them(store):
    saved = _save({"title": "Trivia", "event_date": "2027-02-01", "estimated_cost": 150, "cost_items": ITEMS, **FULL})
    _save({"planned_event_id": saved, "event_date": "2027-02-08"})                                        # a drag
    _save({"planned_event_id": saved, "title": "Trivia night", "suggestion_key": "k", "cost_items": ITEMS})  # the old app's form
    row = _row()
    assert {k: row[k] for k in FULL} == FULL and row["suggestion_key"] == "k" and row["title"] == "Trivia night"
    _save({"planned_event_id": saved, "stage": "calendar"})
    row = _row()
    assert row["stage"] == "calendar" and row["owner"] == FULL["owner"] and plan_costs.total(row["cost_items"]) == 150
    _save({"planned_event_id": saved, "owner": "", "room_requested": False, "stage": "idea"})
    assert {k: _row()[k] for k in NONE} == NONE


def test_shared_plans_read_every_committee(store):
    _save({"title": "Trivia", "event_date": "2027-02-01", "estimated_cost": 150, "stage": "calendar"})
    _save({"title": "Only an idea", "event_date": "2027-02-02"})
    out = repo.load_shared_plans(TERM)
    assert list(out["title"]) == ["Trivia"] and "estimated_cost" not in out.columns
