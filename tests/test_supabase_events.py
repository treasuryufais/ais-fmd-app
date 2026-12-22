"""
SupabaseBackend's events and event-planner methods, against a mocked client.

Nothing here reaches Supabase: `tests/supabase_fake.py` stands in for the
client and enforces the live schema's CHECKs, foreign key and jsonb column, so
a payload Postgres would refuse fails here. What must hold, as in SQLite:

  * calendar sync adds and updates by external_key, keeps recorded attendance,
    and skips (and names) events whose term is not set up;
  * linking, confirming and disputing are scoped to a VP's own lines, with
    retired lines counted as the committee they fold into;
  * an inferred link never overwrites a link or re-creates a rejected pair;
  * planned events stay inside 018's CHECKs, and only the owning committee can
    change them;
  * planner settings store dismissed keys as a jsonb list.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest

from ais_fmd.data.sqlite_backend import SqliteBackend
from tests.supabase_fake import FakeSupabase, backend_with

MEMBERSHIP, OPERATIONS, MARKETING = 5, 6, 9
TREASURER = "treasurer@sandbox.local"
VP = "vp@sandbox.local"


def seeded() -> FakeSupabase:
    return FakeSupabase(
        terms=[{"TermID": "FA26"}],
        events=[
            {"event_id": 1, "external_key": "e1", "term_id": "FA26", "event_date": "2026-09-10",
             "title": "Social", "committee_id": MEMBERSHIP, "attendance": 40, "attendance_source": "form"},
            {"event_id": 2, "external_key": "e2", "term_id": "FA26", "event_date": "2026-09-12",
             "title": "Brunch", "committee_id": MEMBERSHIP},
            {"event_id": 3, "external_key": "e3", "term_id": "FA26", "event_date": "2026-09-14",
             "title": "Photo shoot", "committee_id": MARKETING},
            {"event_id": 4, "external_key": "e4", "term_id": "FA26", "event_date": "2026-09-15",
             "title": "GBM", "committee_id": OPERATIONS},
        ],
        transactions=[
            {"transactionid": 101, "budget_category": MEMBERSHIP, "amount": -40.0},
            {"transactionid": 102, "budget_category": MEMBERSHIP, "amount": -25.5},
            {"transactionid": 103, "budget_category": MARKETING, "amount": -60.0},
            {"transactionid": 104, "budget_category": 8, "amount": -30.0},  # retired GBM food -> Operations
            {"transactionid": 105, "budget_category": None, "amount": -10.0},
        ],
    )


def link_of(fake, transaction_id):
    return next((r for r in fake.rows("event_links") if r["transaction_id"] == transaction_id), None)


# --- Calendar sync and attendance ---------------------------------------------------


def test_sync_adds_updates_and_keeps_recorded_attendance():
    fake = seeded()
    backend = backend_with(fake)
    result = backend.sync_events(
        [
            {"external_key": "e1", "term_id": "FA26", "event_date": date(2026, 9, 11), "title": "Social (moved)",
             "committee_id": MEMBERSHIP, "attendance": None, "attendance_source": None},
            {"external_key": "new", "term_id": "FA26", "event_date": "2026-10-01", "title": "Mixer",
             "committee_id": MEMBERSHIP, "attendance": 12, "attendance_source": "schedule"},
        ],
        TREASURER,
    )
    assert result.error is None and (result.updated, result.unchanged) == (1, 1)
    e1 = next(r for r in fake.rows("events") if r["external_key"] == "e1")
    assert e1["title"] == "Social (moved)" and e1["event_date"] == "2026-09-11"
    assert (e1["attendance"], e1["attendance_source"]) == (40, "form")  # kept, not blanked
    assert e1["synced_by"] == TREASURER
    new = next(r for r in fake.rows("events") if r["external_key"] == "new")
    assert new["attendance"] == 12 and new["event_id"] == 5


def test_sync_skips_and_names_events_whose_term_is_not_set_up():
    fake = seeded()
    result = backend_with(fake).sync_events(
        [
            {"external_key": "ok", "term_id": "FA26", "event_date": "2026-10-01", "title": "A"},
            {"external_key": "bad", "term_id": "SP27", "event_date": "2027-02-01", "title": "B"},
        ],
        TREASURER,
    )
    assert result.updated == 1
    assert "SP27 (1)" in result.error and "Treasury" in result.error
    assert {r["external_key"] for r in fake.rows("events")} >= {"ok"}
    assert "bad" not in {r["external_key"] for r in fake.rows("events")}


def test_fetch_events_filters_by_term_and_orders_by_date():
    fake = seeded()
    fake.tables["events"].append(
        {"event_id": 9, "external_key": "x", "term_id": None, "event_date": "2026-08-01", "title": "Old"}
    )
    backend = backend_with(fake)
    assert list(backend.fetch_events("FA26")["event_id"]) == [1, 2, 3, 4]
    assert list(backend.fetch_events()["event_id"])[0] == 9


def test_set_event_attendance_clears_the_source_with_the_count():
    fake = seeded()
    backend = backend_with(fake)
    assert backend.set_event_attendance(2, 33, "door count", TREASURER).updated == 1
    assert backend.set_event_attendance(1, None, "door count", TREASURER).updated == 1
    assert backend.set_event_attendance(99, 5, "x", TREASURER).updated == 0
    rows = {r["event_id"]: r for r in fake.rows("events")}
    assert (rows[2]["attendance"], rows[2]["attendance_source"]) == (33, "door count")
    assert (rows[1]["attendance"], rows[1]["attendance_source"]) == (None, None)


# --- Linking, with the server-side committee scope ---------------------------------


def test_the_treasurer_links_and_moves_any_charge():
    fake = seeded()
    backend = backend_with(fake)
    assert backend.link_transactions_to_events([(103, 1), (101, 1)], TREASURER).updated == 2
    moved = backend.link_transactions_to_events([(101, 2)], TREASURER)
    assert moved.updated == 1 and link_of(fake, 101)["event_id"] == 2
    assert link_of(fake, 101)["status"] == "confirmed" and link_of(fake, 101)["confirmed_by"] == TREASURER
    audit = [r for r in fake.rows("transaction_audit") if r["transaction_id"] == 101]
    assert audit[-1]["old_value"] == "Social" and audit[-1]["new_value"] == "Brunch (2026-09-12)"
    assert backend.link_transactions_to_events([(101, 999)], TREASURER).failed == [101]


def test_a_vp_cannot_link_another_committees_charge_or_event():
    fake = seeded()
    backend = backend_with(fake)
    result = backend.link_transactions_to_events(
        [(103, 1), (101, 3), (105, 1), (101, 1)], VP, (MEMBERSHIP,)
    )
    assert result.updated == 1 and sorted(result.failed) == [101, 103, 105]
    assert "3 charge(s) weren't linked" in result.error
    assert link_of(fake, 103) is None and link_of(fake, 101)["event_id"] == 1


def test_a_vp_cannot_overwrite_a_confirmed_link_but_may_correct_an_inferred_one():
    fake = seeded()
    fake.tables["event_links"] = [
        {"transaction_id": 101, "event_id": 1, "status": "confirmed", "linked_by": TREASURER},
        {"transaction_id": 102, "event_id": 1, "status": "inferred", "linked_by": "seed"},
    ]
    backend = backend_with(fake)
    result = backend.link_transactions_to_events([(101, 2), (102, 2)], VP, (MEMBERSHIP,))
    assert result.failed == [101] and result.updated == 1
    assert link_of(fake, 101)["event_id"] == 1
    assert (link_of(fake, 102)["event_id"], link_of(fake, 102)["status"]) == (2, "confirmed")


def test_a_charge_on_a_retired_line_counts_as_the_committee_it_folds_into():
    fake = seeded()
    backend = backend_with(fake)
    assert backend.link_transactions_to_events([(104, 4)], VP, (OPERATIONS,)).updated == 1
    assert backend.link_transactions_to_events([(104, 1)], VP, (MEMBERSHIP,)).failed == [104]
    assert fake.rows("transactions")[3]["budget_category"] == 8  # stored value untouched


def test_unlink_removes_the_link_and_audits_the_reason():
    fake = seeded()
    fake.tables["event_links"] = [{"transaction_id": 101, "event_id": 1, "status": "confirmed"}]
    backend = backend_with(fake)
    assert backend.unlink_transaction_from_event(101, TREASURER, "wrong event").updated == 1
    assert link_of(fake, 101) is None
    assert fake.rows("transaction_audit")[-1]["new_value"] == "unlinked: wrong event"
    assert backend.unlink_transaction_from_event(101, TREASURER).unchanged == 1


# --- Inferred links -----------------------------------------------------------------


def test_inferred_links_never_overwrite_or_recreate_a_rejected_pair():
    fake = seeded()
    fake.tables["event_links"] = [{"transaction_id": 101, "event_id": 1, "status": "confirmed"}]
    fake.tables["event_link_rejections"] = [
        {"transaction_id": 102, "event_id": 1, "cleared_at": None},
        {"transaction_id": 103, "event_id": 3, "cleared_at": "2026-11-01T00:00:00+00:00"},  # restored since
    ]
    result = backend_with(fake).record_inferred_links(
        [
            {"transaction_id": 101, "event_id": 2, "confidence": 0.9, "reason": "date"},  # already linked
            {"transaction_id": 102, "event_id": 1, "confidence": 0.9},  # rejected pair
            {"transaction_id": 102, "event_id": 2, "confidence": 0.8},  # another event is fine
            {"transaction_id": 103, "event_id": 3, "confidence": 0.7},  # rejection cleared
            {"transaction_id": 104, "event_id": 999, "confidence": 0.5},  # unknown event
            {"transaction_id": 103, "event_id": 1, "confidence": 0.6},  # repeat in batch: first wins
        ],
        "seed",
    )
    assert (result.updated, result.unchanged) == (2, 4)
    assert link_of(fake, 101)["status"] == "confirmed" and link_of(fake, 101)["event_id"] == 1
    assert (link_of(fake, 102)["event_id"], link_of(fake, 102)["status"]) == (2, "inferred")
    assert link_of(fake, 103)["event_id"] == 3 and link_of(fake, 104) is None


# --- Confirm, dispute, resolve ------------------------------------------------------


def test_confirm_is_scoped_and_leaves_a_bulk_summary():
    fake = seeded()
    fake.tables["event_links"] = [
        {"transaction_id": 101, "event_id": 1, "status": "inferred"},
        {"transaction_id": 102, "event_id": 1, "status": "inferred"},
        {"transaction_id": 103, "event_id": 3, "status": "inferred"},
        {"transaction_id": 104, "event_id": 4, "status": "confirmed"},
    ]
    backend = backend_with(fake)
    result = backend.confirm_event_links([101, 102, 103, 999], (MEMBERSHIP,), VP)
    assert result.updated == 2 and sorted(result.failed) == [103, 999]
    assert link_of(fake, 103)["status"] == "inferred"
    assert fake.rows("transaction_audit")[-1]["new_value"] == "bulk confirm: 2 links, $65.50"
    treasurer = backend.confirm_event_links([103, 104], None, TREASURER)
    assert (treasurer.updated, treasurer.unchanged) == (1, 1)


def test_a_dispute_removes_the_link_rejects_the_pair_and_opens_a_flag():
    fake = seeded()
    fake.tables["event_links"] = [{"transaction_id": 101, "event_id": 1, "status": "confirmed"}]
    backend = backend_with(fake)
    assert "not linked to one of your" in backend.dispute_event_link(101, (MARKETING,), "Not ours.", VP).error
    result = backend.dispute_event_link(101, (MEMBERSHIP,), "That was for the brunch.", VP)
    assert result.updated == 1, result.error
    assert link_of(fake, 101) is None
    rejection = fake.rows("event_link_rejections")[0]
    assert (rejection["transaction_id"], rejection["event_id"], rejection["rejected_by"]) == (101, 1, VP)
    flag = fake.rows("transaction_flags")[0]
    assert flag["kind"] == "event_link" and flag["event_id"] == 1 and flag["status"] == "open"
    assert flag["booked_to_committee_id"] == MEMBERSHIP
    assert flag["note"].startswith("Disputed link to Social (2026-09-10): ")
    assert list(backend.load_link_rejections()["transaction_id"]) == [101]


def test_filing_a_charge_as_needing_no_event_drops_a_guess_and_linking_it_later_unfiles_it():
    fake = seeded()
    fake.tables["event_links"] = [{"transaction_id": 101, "event_id": 1, "status": "inferred"}]
    backend = backend_with(fake)
    assert backend.reject_event_match(101, 0, VP, (MARKETING,), "Payback").error, "not their charge"
    assert backend.reject_event_match(101, 0, VP, (MEMBERSHIP,), "Payback: pizza").updated == 1
    assert link_of(fake, 101) is None
    assert fake.rows("transaction_audit")[-1]["new_value"] == "no event needed: Payback: pizza"
    guess = [{"transaction_id": 101, "event_id": 2, "confidence": 0.9}]
    assert backend.record_inferred_links(guess, "seed").updated == 0, "a filed charge is never guessed again"
    assert backend.link_transactions_to_events([(101, 1)], TREASURER).updated == 1
    assert backend.load_link_rejections().empty


def test_a_confirmed_link_is_not_turned_down_by_a_vp_and_a_guess_is():
    fake = seeded()
    fake.tables["event_links"] = [{"transaction_id": 101, "event_id": 1, "status": "confirmed"}]
    backend = backend_with(fake)
    assert "confirmed" in backend.reject_event_match(101, 1, VP, (MEMBERSHIP,)).error
    assert "confirmed" in backend.reject_event_match(101, 0, VP, (MEMBERSHIP,), "Payback").error
    assert link_of(fake, 101) is not None
    fake.tables["event_links"][0]["status"] = "inferred"
    assert backend.reject_event_match(101, 1, VP, (MEMBERSHIP,)).updated == 1 and link_of(fake, 101) is None
    assert backend.clear_event_rejection(101, 1, VP, (MEMBERSHIP,)).updated == 1
    assert backend.load_link_rejections().empty


def test_a_failed_flag_insert_keeps_the_link():
    fake = seeded()
    fake.tables["event_links"] = [{"transaction_id": 101, "event_id": 1, "status": "confirmed"}]
    fake.fail_on = {("transaction_flags", "insert")}
    result = backend_with(fake).dispute_event_link(101, (MEMBERSHIP,), "Wrong one.", VP)
    assert result.error and link_of(fake, 101) is not None  # never a vanished link with no flag


@pytest.mark.parametrize("verdict, target, linked_to, rejection_cleared", [
    ("restore", None, 1, True),
    ("relink", 2, 2, False),
    ("leave", None, None, False),
])
def test_the_treasurers_verdict_on_a_dispute(verdict, target, linked_to, rejection_cleared):
    fake = seeded()
    fake.tables["event_links"] = [{"transaction_id": 101, "event_id": 1, "status": "confirmed"}]
    backend = backend_with(fake)
    backend.dispute_event_link(101, (MEMBERSHIP,), "Not this one.", VP)
    flag_id = fake.rows("transaction_flags")[0]["flag_id"]
    result = backend.resolve_event_dispute(flag_id, verdict, TREASURER, event_id=target)
    assert result.updated == 1, result.error
    link = link_of(fake, 101)
    assert (link["event_id"] if link else None) == linked_to
    if link:
        assert link["status"] == "confirmed"
    assert (fake.rows("event_link_rejections")[0]["cleared_at"] is not None) == rejection_cleared
    flag = fake.rows("transaction_flags")[0]
    assert flag["status"] == "resolved" and flag["resolved_by"] == TREASURER
    assert backend.resolve_event_dispute(flag_id, verdict, TREASURER, event_id=target).unchanged == 1


def test_resolve_refuses_a_committee_flag_and_unknown_verdicts():
    fake = seeded()
    fake.tables["transaction_flags"] = [{"flag_id": 7, "transaction_id": 101, "kind": "committee", "status": "open"}]
    backend = backend_with(fake)
    assert "not a disputed event link" in backend.resolve_event_dispute(7, "leave", TREASURER).error
    assert "Unknown verdict" in backend.resolve_event_dispute(7, "maybe", TREASURER).error
    assert "does not exist" in backend.resolve_event_dispute(70, "leave", TREASURER).error


def test_link_history_is_newest_first():
    fake = seeded()
    backend = backend_with(fake)
    backend.link_transactions_to_events([(101, 1)], TREASURER)
    backend.link_transactions_to_events([(101, 2)], TREASURER)
    history = backend.load_link_history(101)
    assert list(history["new_value"]) == ["Brunch (2026-09-12)", "Social (2026-09-10)"]
    assert backend.load_link_history(555).empty


# --- Planned events -----------------------------------------------------------------


def test_save_update_and_delete_a_planned_event_inside_the_checks():
    fake = FakeSupabase()
    backend = backend_with(fake)
    result, pid = backend.save_planned_event(
        MEMBERSHIP, "Fall 2026",
        {"title": "  " + "T" * 130, "event_date": date(2026, 10, 3), "estimated_cost": 120,
         "note": "n" * 250, "fixed_cost": 50, "per_head_cost": 2.5, "expected_attendance": 28,
         "source": "suggested", "suggestion_key": "k1"},
        (MEMBERSHIP,), VP,
    )
    assert result.updated == 1 and pid == 1, result.error
    row = fake.rows("planned_events")[0]
    assert len(row["title"]) == 120 and len(row["note"]) == 200 and row["event_date"] == "2026-10-03"

    # A drag sends only the new date; everything else is kept.
    moved, same = backend.save_planned_event(
        MEMBERSHIP, "Fall 2026", {"planned_event_id": pid, "event_date": "2026-10-10"}, (MEMBERSHIP,), VP
    )
    assert moved.updated == 1 and same == pid
    assert row["event_date"] == "2026-10-10" and row["per_head_cost"] == 2.5 and row["source"] == "suggested"

    # Another committee can neither edit nor delete it.
    other, _ = backend.save_planned_event(
        MARKETING, "Fall 2026", {"planned_event_id": pid, "title": "Mine now"}, (MARKETING,), VP
    )
    assert "not in your committee's plan" in other.error
    assert "not in your committee's plan" in backend.delete_planned_event(pid, (MARKETING,), VP).error
    assert backend.delete_planned_event(pid, (MEMBERSHIP,), VP).updated == 1
    assert fake.rows("planned_events") == []


@pytest.mark.parametrize("event, message", [
    ({"title": "   "}, "needs a title"),
    ({"title": "Gala", "estimated_cost": -1}, "negative"),
    ({"title": "Gala", "per_head_cost": -0.5}, "negative"),
    ({"title": "Gala", "expected_attendance": -3}, "negative"),
])
def test_a_planned_event_postgres_would_refuse_is_refused_first(event, message):
    fake = FakeSupabase()
    result, pid = backend_with(fake).save_planned_event(MEMBERSHIP, "Fall 2026", event, (MEMBERSHIP,), VP)
    assert message in result.error and pid is None and fake.calls == []


def test_planning_for_another_committee_is_refused():
    backend = backend_with(FakeSupabase())
    result, _ = backend.save_planned_event(MARKETING, "Fall 2026", {"title": "X"}, (MEMBERSHIP,), VP)
    assert "own committee" in result.error
    assert "own committee" in backend.replace_planned_events(MARKETING, "Fall 2026", [], (MEMBERSHIP,), VP).error
    assert "own committee" in backend.save_event_plan_settings(MARKETING, "Fall 2026", {}, (MEMBERSHIP,), VP).error


def test_replace_planned_events_checks_every_row_before_deleting():
    fake = FakeSupabase(planned_events=[
        {"planned_event_id": 1, "committee_id": MEMBERSHIP, "semester": "Fall 2026", "title": "Old",
         "estimated_cost": 10, "source": "manual"},
        {"planned_event_id": 2, "committee_id": MARKETING, "semester": "Fall 2026", "title": "Theirs",
         "estimated_cost": 10, "source": "manual"},
    ])
    backend = backend_with(fake)
    refused = backend.replace_planned_events(
        MEMBERSHIP, "Fall 2026", [{"title": "Good"}, {"title": ""}], (MEMBERSHIP,), VP
    )
    assert refused.error and [r["title"] for r in fake.rows("planned_events")] == ["Old", "Theirs"]
    done = backend.replace_planned_events(
        MEMBERSHIP, "Fall 2026",
        [{"title": "B", "event_date": "2026-10-02"}, {"title": "A"}, {"title": "C", "event_date": "2026-09-30"}],
        (MEMBERSHIP,), VP,
    )
    assert done.updated == 3
    frame = backend.fetch_planned_events((MEMBERSHIP,), "Fall 2026")
    assert list(frame["title"]) == ["C", "B", "A"]  # dated first, undated last
    assert list(backend.fetch_planned_events(None, "Fall 2026")["committee_id"]) == [5, 5, 5, 9]
    assert backend.fetch_planned_events((), None).empty


# --- Planner settings, game schedule, idea lists ---------------------------------------


def test_planner_settings_store_dismissed_keys_as_a_jsonb_list():
    fake = FakeSupabase()
    backend = backend_with(fake)
    assert backend.fetch_event_plan_settings(MEMBERSHIP, "Fall 2026") == {"budget_share": 0.8, "dismissed_keys": []}
    saved = backend.save_event_plan_settings(
        MEMBERSHIP, "Fall 2026", {"budget_share": 0.65, "dismissed_keys": ["b", "a", "b"]}, (MEMBERSHIP,), VP
    )
    assert saved.updated == 1, saved.error
    assert fake.rows("event_plan_settings")[0]["dismissed_keys"] == ["a", "b"]
    assert backend.fetch_event_plan_settings(MEMBERSHIP, "Fall 2026") == {"budget_share": 0.65, "dismissed_keys": ["a", "b"]}
    backend.save_event_plan_settings(MEMBERSHIP, "Fall 2026", {"budget_share": 0.7}, (MEMBERSHIP,), VP)
    assert len(fake.rows("event_plan_settings")) == 1
    assert "between 0% and 100%" in backend.save_event_plan_settings(
        MEMBERSHIP, "Fall 2026", {"budget_share": 1.5}, (MEMBERSHIP,), VP
    ).error


def test_a_jsonb_string_from_an_older_write_still_reads():
    fake = FakeSupabase(event_plan_settings=[
        {"committee_id": MEMBERSHIP, "semester": "Fall 2026", "budget_share": 0.5, "dismissed_keys": json.dumps(["x"])}
    ])
    assert backend_with(fake).fetch_event_plan_settings(MEMBERSHIP, "Fall 2026")["dismissed_keys"] == ["x"]


def test_the_game_schedule_is_replaced_and_cleaned():
    fake = FakeSupabase(game_schedule=[
        {"semester": "Fall 2026", "opponent": "Old", "sport": "football", "venue": "home", "source": "manual"},
        {"semester": "Spring 2027", "opponent": "Keep", "sport": "football", "venue": "home", "source": "manual"},
    ])
    backend = backend_with(fake)
    result = backend.save_game_schedule(
        "Fall 2026",
        [
            {"opponent": "  Rival   State ", "game_date": date(2026, 9, 5), "venue": "Home", "source": "ai"},
            {"opponent": "TBA Tech", "game_date": None, "venue": "away", "note": float("nan")},
            {"opponent": "nan"},
            {"opponent": "Rival State", "game_date": "2026-09-06", "venue": "home"},  # repeat: last wins
        ],
        TREASURER,
    )
    assert result.updated == 2, result.error
    frame = backend.fetch_game_schedule("Fall 2026")
    assert list(frame["opponent"]) == ["Rival State", "TBA Tech"]  # dated first, TBA last
    assert frame.iloc[0]["game_date"] == "2026-09-06" and frame.iloc[1]["note"] is None
    assert [r["opponent"] for r in fake.rows("game_schedule") if r["semester"] == "Spring 2027"] == ["Keep"]
    assert "venue must be" in backend.save_game_schedule("Fall 2026", [{"opponent": "X", "venue": "moon"}], TREASURER).error


def test_an_idea_list_is_replaced_per_committee_and_season():
    fake = FakeSupabase(event_ideas=[
        {"committee_id": MEMBERSHIP, "season": "Fall", "idea": "Old", "done": False, "source": "seed"},
        {"committee_id": MEMBERSHIP, "season": "Spring", "idea": "Keep", "done": False, "source": "seed"},
    ])
    backend = backend_with(fake)
    result = backend.replace_event_ideas(
        MEMBERSHIP, "Fall", [{"idea": "Bowling", "done": 1}, {"idea": " "}, {"idea": "Bowling"}, {"idea": "Trivia"}], "t"
    )
    assert result.error is None
    frame = backend.fetch_event_ideas(MEMBERSHIP, "Fall")
    assert list(frame["idea"]) == ["Bowling", "Trivia"]
    assert not frame.iloc[0]["done"]  # the repeat replaced the first, as INSERT OR REPLACE
    assert list(backend.fetch_event_ideas(MEMBERSHIP, "Spring")["idea"]) == ["Keep"]


# --- The same link scope in the SQLite backend ------------------------------------------


@pytest.fixture
def sqlite_db(tmp_path):
    path = tmp_path / "scope.db"
    backend = SqliteBackend(path)
    with sqlite3.connect(path) as db:
        for key, title, committee in (("s1", "Social", MEMBERSHIP), ("s2", "Shoot", MARKETING), ("s3", "GBM", OPERATIONS)):
            db.execute(
                "INSERT INTO events (external_key, event_date, title, committee_id, source, synced_by) "
                "VALUES (?, '2026-09-10', ?, ?, 'test', 'test')", (key, title, committee),
            )
        for tag, committee in (("m", MEMBERSHIP), ("k", MARKETING), ("r", 8), ("c", MEMBERSHIP)):
            db.execute(
                "INSERT INTO transactions (transaction_date, details, amount, account, budget_category, natural_key) "
                "VALUES ('2026-09-10', ?, -20, 'Wells Fargo', ?, ?)", (f"SCOPE {tag}", committee, f"scope-{tag}"),
            )
    txn = {r["details"][-1]: int(r["transactionid"]) for _, r in backend.fetch_transactions().iterrows()}
    event = {r["title"]: int(r["event_id"]) for _, r in backend.fetch_events().iterrows()}
    backend.link_transactions_to_events([(txn["c"], event["Social"])], TREASURER)  # confirmed
    return backend, txn, event


def test_sqlite_link_scope_matches_supabase(sqlite_db):
    backend, txn, event = sqlite_db
    result = backend.link_transactions_to_events(
        [
            (txn["k"], event["Social"]),   # another committee's charge
            (txn["m"], event["Shoot"]),    # another committee's event
            (txn["c"], event["Social"]),   # already confirmed
            (txn["m"], event["Social"]),   # fine
        ],
        VP, (MEMBERSHIP,),
    )
    assert result.updated == 1
    assert sorted(result.failed) == sorted([txn["k"], txn["m"], txn["c"]])
    assert "3 charge(s) weren't linked" in result.error
    assert backend.link_transactions_to_events([(txn["r"], event["GBM"])], VP, (OPERATIONS,)).updated == 1
    assert backend.link_transactions_to_events([(txn["k"], event["Social"])], TREASURER).updated == 1


EVENT_METHODS = (
    "fetch_events", "sync_events", "set_event_attendance", "fetch_event_links",
    "link_transactions_to_events", "unlink_transaction_from_event", "load_link_rejections",
    "load_link_history", "resolve_event_dispute", "record_inferred_links", "confirm_event_links",
    "dispute_event_link", "reject_event_match", "clear_event_rejection", "fetch_planned_events", "replace_planned_events", "save_planned_event",
    "delete_planned_event", "fetch_event_plan_settings", "save_event_plan_settings",
    "fetch_game_schedule", "save_game_schedule", "fetch_event_ideas", "replace_event_ideas",
)


@pytest.mark.parametrize("name", EVENT_METHODS)
def test_no_event_method_falls_back_to_the_unsupported_stub(name):
    from ais_fmd.data.backend import Backend
    from ais_fmd.data.supabase_backend import SupabaseBackend

    assert getattr(SupabaseBackend, name) is not getattr(Backend, name)
