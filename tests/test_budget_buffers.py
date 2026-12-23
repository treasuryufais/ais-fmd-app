"""
The treasurer's hidden buffer (2026-12-22): what is held back on top of a
committee's budget for a term.

`committeebudgets.budget_amount` stays the figure a VP sees. The buffer is its own
table, which nothing else reads, so these tests are about the boundary: it saves,
it is audited, and it never rides along on the budgets a VP page loads.

Everything here is invented sandbox data.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ais_fmd.data import repositories as repo
from ais_fmd.data.backend import Backend
from ais_fmd.data.sqlite_backend import SqliteBackend

from tests.test_views import seeded_db, use_db  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
TREASURER = "treasurer@example.test"
TERM, MEMBERSHIP, CONSULTING = "FA26", 5, 7


@pytest.fixture
def backend(seeded_db, use_db):  # noqa: F811
    use_db(seeded_db)
    return SqliteBackend()


def test_a_buffer_is_saved_per_committee_and_term_and_saving_again_replaces_it(backend):
    assert backend.fetch_budget_buffers().empty
    first = backend.save_budget_buffers(TERM, 10, {MEMBERSHIP: 500.0, CONSULTING: 400.0}, TREASURER)
    assert first.ok and first.updated == 2

    again = backend.save_budget_buffers(TERM, 10, {MEMBERSHIP: 500.0, CONSULTING: 250.0}, TREASURER)
    assert again.updated == 1 and again.unchanged == 1, "only the figure that moved is written"

    saved = backend.fetch_budget_buffers()
    assert len(saved) == 2
    held = dict(zip(saved["committeeid"], saved["buffer_amount"]))
    assert held == {MEMBERSHIP: 500.0, CONSULTING: 250.0}
    assert set(saved["buffer_percent"]) == {10.0} and set(saved["termid"]) == {TERM}
    assert set(saved["updated_by"]) == {TREASURER}


def test_a_changed_percent_is_a_change_even_when_the_dollars_are_the_same(backend):
    backend.save_budget_buffers(TERM, 10, {MEMBERSHIP: 0.0}, TREASURER)
    again = backend.save_budget_buffers(TERM, 15, {MEMBERSHIP: 0.0}, TREASURER)
    assert again.updated == 1
    assert float(backend.fetch_budget_buffers().iloc[0]["buffer_percent"]) == 15.0


def test_a_buffer_never_touches_the_budget_a_vp_sees(backend):
    before = backend.fetch_budgets()
    backend.save_budget_buffers(TERM, 10, {MEMBERSHIP: 500.0}, TREASURER)
    after = backend.fetch_budgets()
    assert before.equals(after)
    assert not [column for column in after.columns if "buffer" in column.lower()]


def test_saving_a_buffer_is_in_the_audit_log(backend):
    backend.save_budget_buffers(TERM, 10, {MEMBERSHIP: 500.0}, TREASURER)
    audit = backend.fetch_audit()
    row = audit[audit["action"] == "budget buffer"].iloc[-1]
    assert row["actor"] == TREASURER and row["field"] == f"{TERM}/committee {MEMBERSHIP}"
    assert float(row["new_value"]) == 500.0


def test_the_data_layer_reads_and_saves_it_and_a_reset_clears_it(backend):
    assert repo.save_budget_buffers(TERM, 12.5, {MEMBERSHIP: 125.0}, TREASURER).updated == 1
    loaded = repo.load_budget_buffers()
    assert float(loaded.iloc[0]["buffer_amount"]) == 125.0 and float(loaded.iloc[0]["buffer_percent"]) == 12.5
    backend.reset()
    assert SqliteBackend().fetch_budget_buffers().empty


def test_a_backend_without_the_table_says_so_and_saves_nothing():
    class Bare(Backend):
        name = "bare"

    Bare.__abstractmethods__ = frozenset()
    bare = Bare()
    with pytest.raises(NotImplementedError):
        bare.fetch_budget_buffers()
    assert bare.save_budget_buffers(TERM, 10, {MEMBERSHIP: 1.0}, TREASURER).error


def test_the_live_backend_implements_it_and_the_migration_keeps_it_locked_down():
    source = (ROOT / "ais_fmd" / "data" / "supabase_backend.py").read_text(encoding="utf-8")
    for method in ("fetch_budget_buffers", "save_budget_buffers"):
        assert f"def {method}(" in source, f"SupabaseBackend does not implement {method}"

    files = sorted((ROOT / "supabase" / "migrations").glob("*_budget_buffers.sql"))
    assert len(files) == 1
    sql = files[0].read_text(encoding="utf-8").lower()
    assert "create table if not exists public.budget_buffers" in sql
    assert "enable row level security" in sql
    assert "revoke all on public.budget_buffers from anon, authenticated" in sql
    # It adds a table and nothing else: no existing table is altered, and no stored row is rewritten.
    statements = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    body = "\n".join(statements)
    assert "committeebudgets" not in body and "transactions" not in body
    for word in ("drop ", "delete ", "update ", "truncate"):
        assert word not in body
