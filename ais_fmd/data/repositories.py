"""
The one caching layer.

FINDING (caching). The original had two. `utils.py` loaders were correctly
decorated with `@st.cache_data(ttl=300)`, and then all four pages wrapped them
in a second, un-TTL'd `@st.cache_data`. The outer cache never expired, so the
inner TTL never fired -- data refreshed only when something called the global
`st.cache_data.clear()`, which wipes every cached function for every user at
once. Four separate wrappers also meant four copies of the transaction table
resident at the same time.

Here there is exactly one cached read per table, keyed on a process-global
version counter. A write bumps the counter, which invalidates precisely the data
that changed for everyone, without nuking unrelated caches.

Since 2026-12-23 the everyday saves (confirm a charge, close a flag, plan an
event) don't bump it: they are shown at once over the cached tables and written
in the background (data/outbox.py), so one click no longer re-reads everything.
"""

from __future__ import annotations

import functools
import time
from dataclasses import dataclass

import pandas as pd
import streamlit as st

from .. import auth
from ..config.categories import current_booking
from ..domain import plan_costs
from . import outbox, predict
from .backend import Backend, TransactionChange, UpdateResult, UploadReceipt, get_backend
from .fold import fold_budgets, fold_transactions, retired_budgets_to_clear


@st.cache_resource(show_spinner=False)
def _version_holder() -> dict:
    """Process-global version counter. Shared across sessions, unlike session_state."""
    return {"value": 0}


def data_version() -> int:
    return _version_holder()["value"]


def invalidate() -> None:
    """Called after every write. Granular by design -- no global cache clear."""
    _version_holder()["value"] += 1


def view_version() -> tuple[int, int]:
    """
    Changes whenever the tables a page would read change: a write that was
    waited for (`data_version`), or a background save shown early or taken back.
    """
    return data_version(), outbox.changes()


@st.cache_resource(show_spinner=False)
def backend() -> Backend:
    """
    The backend object holds no user identity, so caching it per process is safe.

    This is the distinction the original missed: caching a *connection factory*
    is fine, caching an object that carries an authenticated session is not
    (FINDING F1).
    """
    return get_backend()


# --- Cached reads ------------------------------------------------------------
# Each takes the version counter so a bump invalidates it.

@st.cache_data(ttl=300, show_spinner=False)
def _committees(version: int) -> pd.DataFrame:
    return backend().fetch_committees()


@st.cache_data(ttl=300, show_spinner=False)
def _terms(version: int) -> pd.DataFrame:
    return backend().fetch_terms()


@st.cache_data(ttl=300, show_spinner=False)
def _budgets(version: int) -> pd.DataFrame:
    # Retired lines read as their committee until migration 017 runs (data/fold.py).
    return fold_budgets(backend().fetch_budgets())


@st.cache_data(ttl=300, show_spinner=False)
def _transactions(version: int) -> tuple[float, pd.DataFrame]:
    # Retired lines read as their committee until migration 017 runs (data/fold.py).
    return time.time(), fold_transactions(backend().fetch_transactions())


@st.cache_data(ttl=300, show_spinner=False)
def _uploaded_files(version: int) -> pd.DataFrame:
    return backend().fetch_uploaded_files()


@st.cache_data(ttl=300, show_spinner=False)
def _merchants(version: int) -> pd.DataFrame:
    return backend().fetch_merchants()


@st.cache_data(ttl=60, show_spinner=False)
def _audit(version: int, limit: int) -> pd.DataFrame:
    return backend().fetch_audit(limit)


@st.cache_data(ttl=300, show_spinner=False)
def _statement_balances(version: int) -> pd.DataFrame:
    return backend().fetch_statement_balances()


@st.cache_data(ttl=300, show_spinner=False)
def _members(version: int, term_id: str | None) -> pd.DataFrame:
    return backend().fetch_members(term_id)


@st.cache_data(ttl=300, show_spinner=False)
def _profiles(version: int) -> pd.DataFrame:
    return backend().fetch_profiles()


# --- Public API --------------------------------------------------------------

def load_committees() -> pd.DataFrame:
    return _committees(data_version())


def load_terms() -> pd.DataFrame:
    return _terms(data_version())


def load_budgets() -> pd.DataFrame:
    return _budgets(data_version())


def load_transactions() -> pd.DataFrame:
    read_at, frame = _transactions(data_version())
    return outbox.apply("transactions", frame, read_at)


def load_uploaded_files() -> pd.DataFrame:
    return _uploaded_files(data_version())


def load_merchants() -> pd.DataFrame:
    return _merchants(data_version())


def load_members(term_id: str | None = None) -> pd.DataFrame:
    return _members(data_version(), term_id)


def load_profiles() -> pd.DataFrame:
    return _profiles(data_version())


def load_audit(limit: int = 500) -> pd.DataFrame:
    return _audit(data_version(), limit)


def load_statement_balances() -> pd.DataFrame:
    return _statement_balances(data_version())


def load_merchant_memory():
    from ..domain.categorize.merchants import MerchantMemory

    frame = load_merchants()
    records = frame.to_dict("records") if not frame.empty else []
    return MerchantMemory.from_records(records)


@dataclass
class DataBundle:
    """Everything a page needs, loaded once."""

    committees: pd.DataFrame
    terms: pd.DataFrame
    budgets: pd.DataFrame
    transactions: pd.DataFrame


def load_bundle() -> DataBundle:
    return DataBundle(
        committees=load_committees(),
        terms=load_terms(),
        budgets=load_budgets(),
        transactions=load_transactions(),
    )


# --- Writes (each invalidates) -----------------------------------------------
#
# Every write below is wrapped so a read-only identity (the President) is refused
# here, whatever the page does. Pages also hide their edit controls, but this is
# the one place that cannot be forgotten. No identity in the session (a script or
# test calling the repository directly) is not blocked: every page checks the role
# before it renders, so a signed-in write always has one.

READ_ONLY_MESSAGE = "You have read-only access, so nothing was changed."


def _is_read_only() -> bool:
    try:
        identity = st.session_state.get(auth.SESSION_KEY)
    except Exception:  # noqa: BLE001 - no session at all (a plain script)
        return False
    return bool(getattr(identity, "read_only", False))


def _update_refusal() -> UpdateResult:
    return UpdateResult(error=READ_ONLY_MESSAGE)


def _upload_refusal() -> UploadReceipt:
    return UploadReceipt(error=READ_ONLY_MESSAGE)


def _receipt_refusal() -> tuple[int | None, UpdateResult]:
    return None, UpdateResult(error=READ_ONLY_MESSAGE)


def _blocked_when_read_only(refusal, *, in_background: bool = False):
    def decorate(write):
        @functools.wraps(write)
        def guarded(*args, **kwargs):
            if _is_read_only():
                return refusal()
            if not in_background:
                outbox.drain()   # queued saves land first, so this one builds on them
            return write(*args, **kwargs)

        return guarded

    return decorate


def _save(label: str, run, patches: dict, *, count: int = 1) -> UpdateResult:
    """
    Show the change now and write it in the background (data/outbox.py), or
    write it here and wait when there is no running app. `run` must not touch
    the session: it is called from another thread. A failed save re-reads every
    table, because part of it may have landed.
    """
    if not outbox.enabled():
        result = run()
        if result.updated:
            invalidate()
        return result
    holder = _version_holder()

    def settled(op: outbox.Op) -> None:
        if op.state == outbox.FAILED:
            holder["value"] += 1

    outbox.submit(label, run, patches, settled)
    return UpdateResult(updated=count)


def _charges(count: int) -> str:
    return "1 charge" if count == 1 else f"{count} charges"


@_blocked_when_read_only(_upload_refusal)
def insert_transactions(records: list[dict], file_name: str, actor: str) -> UploadReceipt:
    # Retired budget lines (config/categories.RETIRED_LINES) are stored under
    # the committee they folded into, whatever the categorizer called them.
    records = [_current(record) for record in records]
    receipt = backend().insert_transactions(records, file_name, actor)
    if receipt.ok:
        invalidate()
    return receipt


def _current(record: dict) -> dict:
    if record.get("budget_category") is None or record.get("budget_category") != record.get("budget_category"):
        return record
    committee_id, purpose = current_booking(record.get("budget_category"), record.get("purpose"))
    return {**record, "budget_category": committee_id, "purpose": purpose}


def _current_change(change: TransactionChange) -> TransactionChange:
    if change.budget_category is None:
        return change
    committee_id, purpose = current_booking(change.budget_category, change.purpose)
    return TransactionChange(change.transaction_id, purpose=purpose, budget_category=committee_id)


@_blocked_when_read_only(_update_refusal, in_background=True)
def update_transactions(changes: list[TransactionChange], actor: str) -> UpdateResult:
    changes = [_current_change(c) for c in changes]
    store = backend()
    return _save(f"categorizing {_charges(len(changes))}", lambda: store.update_transactions(changes, actor),
                 {"transactions": predict.bookings(changes)}, count=len(changes))


@_blocked_when_read_only(_update_refusal)
def upsert_budgets(term_id: str, allocations: dict[int, float], actor: str) -> UpdateResult:
    # The form shows each committee's folded total, so a saved figure replaces
    # its retired lines' amounts too: they go to 0 rather than being added on
    # top again at the next read. A no-op once migration 017 has run.
    allocations = {**allocations, **retired_budgets_to_clear(backend().fetch_budgets(), term_id, allocations)}
    result = backend().upsert_budgets(term_id, allocations, actor)
    if result.updated:
        invalidate()
    return result


@st.cache_data(ttl=300, show_spinner=False)
def _budget_buffers(version: int) -> pd.DataFrame:
    return backend().fetch_budget_buffers()


def load_budget_buffers() -> pd.DataFrame:
    """
    The treasurer's hidden buffer per committee and term. `load_budgets` is what a
    VP sees; the real budget is that plus `buffer_amount`. Only the Treasurer's and
    President's pages may read this. Raises where the table does not exist yet.
    """
    return _budget_buffers(data_version())


@_blocked_when_read_only(_update_refusal)
def save_budget_buffers(term_id: str, percent: float, amounts: dict[int, float], actor: str) -> UpdateResult:
    result = backend().save_budget_buffers(term_id, percent, amounts, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def insert_term(term_id: str, semester: str, start_date: str, end_date: str, actor: str) -> UpdateResult:
    result = backend().insert_term(term_id, semester, start_date, end_date, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def upsert_merchants(rules: list[dict], actor: str) -> UpdateResult:
    result = backend().upsert_merchants(rules, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def record_statement_balance(balance: dict, actor: str) -> UpdateResult:
    result = backend().record_statement_balance(balance, actor)
    if result.updated:
        invalidate()
    return result


# --- Reimbursements, receipts, locking ---------------------------------------

@st.cache_data(ttl=60, show_spinner=False)
def _reimbursements(version: int) -> pd.DataFrame:
    return backend().fetch_reimbursements()


@st.cache_data(ttl=60, show_spinner=False)
def _receipts(version: int) -> pd.DataFrame:
    return backend().fetch_receipts()


def load_reimbursements() -> pd.DataFrame:
    return _reimbursements(data_version())


def load_receipts() -> pd.DataFrame:
    return _receipts(data_version())


@_blocked_when_read_only(_update_refusal)
def create_reimbursement(request: dict, actor: str) -> UpdateResult:
    result = backend().create_reimbursement(request, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def decide_reimbursement(request_id: int, status: str, actor: str, note: str = "") -> UpdateResult:
    result = backend().decide_reimbursement(request_id, status, actor, note)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def link_reimbursement(request_id: int, transaction_id: int, actor: str) -> UpdateResult:
    result = backend().link_reimbursement_to_transaction(request_id, transaction_id, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_receipt_refusal)
def store_receipt(receipt: dict, actor: str) -> tuple[int | None, UpdateResult]:
    receipt_id, result = backend().store_receipt(receipt, actor)
    if result.updated:
        invalidate()
    return receipt_id, result


@_blocked_when_read_only(_update_refusal)
def set_term_lock(term_id: str, locked: bool, actor: str) -> UpdateResult:
    result = backend().set_term_lock(term_id, locked, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def set_term_dues_rates(
    term_id: str, rates: str, verified: bool, actor: str
) -> UpdateResult:
    """Record what a term charged for dues. Invalidates so the schedule rebuilds."""
    result = backend().set_term_dues_rates(term_id, rates, verified, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def set_term_dues_schedule(
    term_id: str,
    early_price: float | None,
    late_price: float | None,
    increase_date: str | None,
    late_cutoff: str | None,
    actor: str,
) -> UpdateResult:
    """Record a term's dues price change and late cutoff (see domain/dues_checks.py)."""
    result = backend().set_term_dues_schedule(
        term_id, early_price, late_price, increase_date, late_cutoff, actor
    )
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def set_term_sponsorship_goal(
    term_id: str, goal: float | None, actor: str
) -> UpdateResult:
    """Record the sponsorship dollar goal for a term."""
    result = backend().set_term_sponsorship_goal(term_id, goal, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def set_transaction_sponsor_name(
    transaction_id: int, sponsor_name: str | None, actor: str
) -> UpdateResult:
    """Record who a sponsorship transaction was actually from."""
    result = backend().set_transaction_sponsor_name(transaction_id, sponsor_name, actor)
    if result.updated:
        invalidate()
    return result


@st.cache_data(ttl=60, show_spinner=False)
def _labeled_examples(version: int) -> pd.DataFrame:
    return backend().fetch_labeled_examples()


def load_labeled_examples() -> pd.DataFrame:
    """M19 training labels: ledger imports plus every review-queue decision."""
    return _labeled_examples(data_version())


@_blocked_when_read_only(_update_refusal, in_background=True)
def record_labels(examples: list[dict], actor: str) -> UpdateResult:
    store = backend()
    return _save("saving the training log", lambda: store.insert_labeled_examples(examples, actor), {},
                 count=len(examples))


# --- Cached derived computations ---------------------------------------------
#
# FINDING (performance). Every *read* above is cached against the version
# counter, and then nothing cached the work built on top of them. Measured with
# scripts/profile_hotpath.py on 513 transactions:
#
#     alerts.evaluate            389 ms
#     reconcile.reconcile_all    301 ms
#     quality.run_all_checks      62 ms
#
# Streamlit re-runs the whole script on every widget interaction, so Home paid
# ~363 ms and Alerts & Reports ~389 ms of that per click -- and roughly 300 ms
# of the second figure is `reconcile_all` running a *second* time, because
# `_reconciliation_alerts` calls it internally. On a shared-CPU host, 2-3x that.
#
# These three are the whole problem, and they are pure functions of data the
# version counter already tracks, so caching them needs no new invalidation
# logic. Keyed on `version` for the same reason the reads are: a write bumps it
# and every derived figure recomputes exactly once.
#
# These take no data arguments and load what they need themselves, deliberately.
# Passing the frames in would put them in the cache key, and Streamlit hashes a
# DataFrame by value -- so every call would walk the whole transactions table to
# decide whether it could skip walking the whole transactions table. Every
# caller was passing unfiltered frames straight from the loaders above anyway,
# so the version counter alone identifies the answer exactly.
#
# A caller that genuinely needs one of these over a *filtered* frame should call
# the domain function directly and accept the cost; nothing does today.

@st.cache_data(ttl=300, show_spinner=False)
def _cached_alerts(version: tuple[int, int], semester: str | None):
    from ..domain import alerts as alerts_domain

    bundle = load_bundle()
    return alerts_domain.evaluate(
        bundle.transactions,
        bundle.budgets,
        bundle.terms,
        load_statement_balances(),
        semester=semester,
    )


@st.cache_data(ttl=300, show_spinner=False)
def _cached_quality(version: tuple[int, int]):
    from ..domain import quality

    bundle = load_bundle()
    return quality.run_all_checks(bundle.transactions, bundle.budgets, bundle.terms)


@st.cache_data(ttl=300, show_spinner=False)
def _cached_reconciliation(version: tuple[int, int]):
    from ..domain import reconcile

    return reconcile.reconcile_all(load_transactions(), load_statement_balances())


def evaluate_alerts(semester: str | None = None):
    """`domain.alerts.evaluate` over the current data, memoized until the next write."""
    return _cached_alerts(view_version(), semester)


def run_quality_checks():
    """`domain.quality.run_all_checks` over the current data, memoized until the next write."""
    return _cached_quality(view_version())


def reconcile_all():
    """`domain.reconcile.reconcile_all` over the current data, memoized until the next write."""
    return _cached_reconciliation(view_version())


# --- "This isn't ours" flags --------------------------------------------------

@st.cache_data(ttl=60, show_spinner=False)
def _flags(version: int, committee_ids: tuple[int, ...] | None) -> tuple[float, pd.DataFrame]:
    return time.time(), backend().fetch_flags(committee_ids)


def load_flags(committee_ids: tuple[int, ...] | None = None) -> pd.DataFrame:
    """
    Flags, open first. Pass a VP's `committee_ids` to get only flags on charges
    booked to their lines; `None` is every flag, for the treasurer.

    Raises if the backend cannot answer (for example the table has not been
    created yet); callers check before drawing the feature rather than assuming.
    """
    scope = None if committee_ids is None else tuple(int(i) for i in committee_ids)
    read_at, frame = _flags(data_version(), scope)
    return outbox.apply("flags", frame, read_at, scope)


@st.cache_data(ttl=60, show_spinner=False)
def _flags_moved_into(version: int, committee_ids: tuple[int, ...]) -> pd.DataFrame:
    return backend().fetch_flags_moved_into(committee_ids)


def load_flags_moved_into(committee_ids: tuple[int, ...]) -> pd.DataFrame:
    """
    Charges moved into these budget lines after another committee flagged them.
    Only the charge comes back, never who flagged it or where it came from (see
    `Backend.fetch_flags_moved_into`).
    """
    return _flags_moved_into(data_version(), tuple(int(i) for i in committee_ids))


@_blocked_when_read_only(_update_refusal)
def create_flag(
    transaction_id: int, allowed_committee_ids: tuple[int, ...], note: str, actor: str
) -> UpdateResult:
    result = backend().create_flag(transaction_id, allowed_committee_ids, note, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal, in_background=True)
def resolve_flag(flag_id: int, status: str, actor: str, note: str = "") -> UpdateResult:
    store = backend()
    return _save("closing a flag", lambda: store.resolve_flag(flag_id, status, actor, note),
                 {"flags": predict.flag_closed(flag_id, status, actor, note)})


@_blocked_when_read_only(_update_refusal, in_background=True)
def move_flagged_charge(
    flag_id: int, new_committee_id: int, actor: str, note: str = ""
) -> UpdateResult:
    """The treasurer's "not theirs" verdict: move the charge and close the flag."""
    flags = load_flags()
    match = flags[flags["flag_id"].astype(int) == int(flag_id)] if not flags.empty else flags
    patches = {"flags": predict.flag_closed(flag_id, "resolved", actor, note)}
    if not match.empty:
        patches["transactions"] = predict.booked_to(int(match.iloc[0]["transaction_id"]), new_committee_id)
    store = backend()
    return _save("moving a flagged charge",
                 lambda: store.move_flagged_charge(flag_id, new_committee_id, actor, note), patches)


# --- Model runs and spend reviews ---------------------------------------------
# Not cached: the run lock and the monthly spend must be read fresh, and both
# tables are small.

def load_spend_reviews() -> pd.DataFrame:
    """Raises if the table does not exist yet (migration 013); callers check."""
    read_at = time.time()
    return outbox.apply("spend_reviews", backend().fetch_spend_reviews(), read_at)


def model_month_summary() -> tuple[float, float, int]:
    from ..domain import model_runs

    return model_runs.month_summary(backend())


def _run_refusal():
    from ..domain.model_runs import RunReport

    return RunReport(refusal=_update_refusal().error)


@_blocked_when_read_only(_run_refusal)
def run_spend_review(actor: str):
    """One metered spend review over the charges not yet reviewed."""
    from ..domain import model_runs

    report = model_runs.run_spend_review(backend(), actor, load_transactions(), load_terms())
    if report.started:
        invalidate()
    return report


@_blocked_when_read_only(lambda: (None, _run_refusal()))
def run_categorizer(actor: str, records: list[dict], dues=None):
    """One metered categorizer pass over an upload's new rows."""
    from ..domain import model_runs

    return model_runs.run_categorizer(backend(), actor, records, dues=dues)


@_blocked_when_read_only(_update_refusal, in_background=True)
def resolve_spend_review(review_id: int, status: str, actor: str, note: str = "") -> UpdateResult:
    store = backend()
    return _save("closing a review", lambda: store.resolve_spend_review(review_id, status, actor, note),
                 {"spend_reviews": predict.review_closed(review_id, status, actor, note)})


# --- Roster and access list ---------------------------------------------------
# Pages used to call these on `backend()` directly, which skipped the read-only
# check above. Going through here keeps that check in one place. They do not
# invalidate; their pages call `invalidate()` themselves, as before.

@_blocked_when_read_only(_update_refusal)
def replace_members(
    term_id: str, members: list[dict], source_file: str, actor: str
) -> UpdateResult:
    return backend().replace_members(term_id, members, source_file, actor)


@_blocked_when_read_only(_update_refusal)
def add_member_alias(term_id: str, match_key: str, alias_key: str, actor: str) -> UpdateResult:
    return backend().add_member_alias(term_id, match_key, alias_key, actor)


# --- Events (domain/events.py) ---------------------------------------------------

@st.cache_data(ttl=300, show_spinner=False)
def _events(version: int, term_id: str | None) -> pd.DataFrame:
    return backend().fetch_events(term_id)


@st.cache_data(ttl=300, show_spinner=False)
def _event_links(version: int) -> tuple[float, pd.DataFrame]:
    return time.time(), backend().fetch_event_links()


def load_events(term_id: str | None = None) -> pd.DataFrame:
    return _events(data_version(), term_id)


def load_event_links() -> pd.DataFrame:
    read_at, frame = _event_links(data_version())
    return outbox.apply("event_links", frame, read_at)


@_blocked_when_read_only(_update_refusal)
def sync_events(events: list[dict], actor: str) -> UpdateResult:
    result = backend().sync_events(events, actor)
    if result.updated or result.unchanged:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def set_event_attendance(event_id: int, attendance: int | None, source: str, actor: str) -> UpdateResult:
    result = backend().set_event_attendance(event_id, attendance, source, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal, in_background=True)
def link_transactions_to_events(
    pairs: list[tuple[int, int]], actor: str, allowed_committee_ids: tuple[int, ...] | None = None
) -> UpdateResult:
    """Link as confirmed. None = treasurer; a VP passes their budget lines, checked by the backend."""
    scope = None if allowed_committee_ids is None else tuple(int(i) for i in allowed_committee_ids)
    store = backend()
    return _save(
        f"linking {_charges(len(pairs))}", lambda: store.link_transactions_to_events(pairs, actor, scope),
        {"event_links": predict.links_set(pairs, actor),
         "link_rejections": predict.rejections_cleared([t for t, _ in pairs], 0)}, count=len(pairs))


@_blocked_when_read_only(_update_refusal, in_background=True)
def unlink_transaction_from_event(transaction_id: int, actor: str, reason: str = "") -> UpdateResult:
    store = backend()
    return _save("unlinking a charge", lambda: store.unlink_transaction_from_event(transaction_id, actor, reason),
                 {"event_links": predict.links_removed([transaction_id])})


@st.cache_data(ttl=300, show_spinner=False)
def _link_rejections(version: int) -> tuple[float, pd.DataFrame]:
    return time.time(), backend().load_link_rejections()


def load_link_rejections() -> pd.DataFrame:
    """Active (not cleared) VP rejections of a charge-to-event link."""
    read_at, frame = _link_rejections(data_version())
    return outbox.apply("link_rejections", frame, read_at)


def open_suggestions(suggestions: list) -> list:
    """Event suggestions minus the ones somebody already turned down, and charges filed as needing no event."""
    from ..domain import events as events_domain

    try:
        return events_domain.keep_open_suggestions(suggestions, load_link_rejections())
    except Exception:  # noqa: BLE001 - a database from before the table: nothing was turned down
        return suggestions


@_blocked_when_read_only(_update_refusal, in_background=True)
def reject_event_match(
    transaction_id: int, event_id: int, actor: str,
    allowed_committee_ids: tuple[int, ...] | None = None, reason: str = "",
) -> UpdateResult:
    """This charge isn't for that event (event_id 0: for no event at all, with a label and note in `reason`)."""
    store = backend()
    return _save(
        "saving a charge as needing no event" if int(event_id) == 0 else "turning down a match",
        lambda: store.reject_event_match(transaction_id, event_id, actor, allowed_committee_ids, reason),
        {"event_links": predict.links_removed([transaction_id], None if int(event_id) == 0 else event_id),
         "link_rejections": predict.rejection_added(transaction_id, event_id, actor, reason)})


@_blocked_when_read_only(_update_refusal, in_background=True)
def clear_event_rejection(
    transaction_id: int, event_id: int, actor: str, allowed_committee_ids: tuple[int, ...] | None = None,
) -> UpdateResult:
    store = backend()
    return _save("putting a charge back in review",
                 lambda: store.clear_event_rejection(transaction_id, event_id, actor, allowed_committee_ids),
                 {"link_rejections": predict.rejections_cleared([transaction_id], event_id)})


def load_link_history(transaction_id: int) -> pd.DataFrame:
    """One charge's event-link audit rows, newest first. Not cached: read when a dialog opens."""
    return backend().load_link_history(int(transaction_id))


@_blocked_when_read_only(_update_refusal, in_background=True)
def resolve_event_dispute(
    flag_id: int, verdict: str, actor: str, *, event_id: int | None = None, note: str = ""
) -> UpdateResult:
    """Treasurer's verdict on a disputed link: 'restore', 'relink' (to event_id) or 'leave'."""
    flags = load_flags()
    match = flags[flags["flag_id"].astype(int) == int(flag_id)] if not flags.empty else flags
    patches = {"flags": predict.flag_closed(flag_id, "resolved", actor, note)}
    if not match.empty:
        charge, old = int(match.iloc[0]["transaction_id"]), match.iloc[0].get("event_id")
        target = old if verdict == "restore" else event_id if verdict == "relink" else None
        if target is not None and not pd.isna(target):
            patches["event_links"] = predict.links_set([(charge, int(target))], actor)
            if verdict == "restore":
                patches["link_rejections"] = predict.rejections_cleared([charge], int(target))
    store = backend()
    return _save("answering a disputed charge",
                 lambda: store.resolve_event_dispute(flag_id, verdict, actor, event_id=event_id, note=note), patches)


@_blocked_when_read_only(_update_refusal)
def record_inferred_links(links: list[dict], actor: str) -> UpdateResult:
    """Rule-matched links from seeding history; never overwrite an existing link."""
    result = backend().record_inferred_links(links, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal, in_background=True)
def confirm_event_links(
    transaction_ids: list[int], allowed_committee_ids: tuple[int, ...] | None, actor: str
) -> UpdateResult:
    """Mark links confirmed. None = treasurer (any charge); a VP passes their budget lines."""
    store = backend()
    return _save(f"confirming {_charges(len(transaction_ids))}",
                 lambda: store.confirm_event_links(transaction_ids, allowed_committee_ids, actor),
                 {"event_links": predict.links_confirmed(transaction_ids, actor)}, count=len(transaction_ids))


@_blocked_when_read_only(_update_refusal)
def dispute_event_link(
    transaction_id: int, allowed_committee_ids: tuple[int, ...], note: str, actor: str
) -> UpdateResult:
    """Remove the link and send the charge to the treasurer as an open flag with the VP's reason."""
    result = backend().dispute_event_link(transaction_id, allowed_committee_ids, note, actor)
    if result.updated:
        invalidate()
    return result

# --- Committee plans and budget requests --------------------------------------

@st.cache_data(ttl=60, show_spinner=False)
def _plan_lines(version: int, committee_ids: tuple[int, ...] | None, semester: str | None) -> pd.DataFrame:
    return backend().fetch_plan_lines(committee_ids, semester)


def load_plan_lines(
    committee_ids: tuple[int, ...] | None = None, semester: str | None = None
) -> pd.DataFrame:
    """
    Plan lines (category and amount). Raises if the backend cannot store plans
    yet (migration 014 not run); callers check before drawing the feature.
    """
    scope = None if committee_ids is None else tuple(int(i) for i in committee_ids)
    return _plan_lines(data_version(), scope, semester)


@st.cache_data(ttl=60, show_spinner=False)
def _planned_events(
    version: int, committee_ids: tuple[int, ...] | None, semester: str | None
) -> tuple[float, pd.DataFrame]:
    return time.time(), plan_costs.unpack_frame(backend().fetch_planned_events(committee_ids, semester))


def load_planned_events(
    committee_ids: tuple[int, ...] | None = None, semester: str | None = None
) -> pd.DataFrame:
    """Events a committee plans to hold. Raises where the backend cannot store them (migration 018)."""
    scope = None if committee_ids is None else tuple(int(i) for i in committee_ids)
    read_at, frame = _planned_events(data_version(), scope, semester)
    return outbox.apply("planned_events", frame, read_at, scope, semester)


@_blocked_when_read_only(_update_refusal)
def replace_planned_events(
    committee_id: int,
    semester: str,
    events: list[dict],
    allowed_committee_ids: tuple[int, ...],
    actor: str,
) -> UpdateResult:
    result = backend().replace_planned_events(committee_id, semester, events, allowed_committee_ids, actor)
    if result.updated:
        invalidate()
    return result


def _stored_costs(store, event: dict, row_id: int | None, committee_id: int, semester: str) -> tuple:
    """(suggestion key, cost items) to store: whichever `event` leaves out stays as saved."""
    key, items = event.get("suggestion_key"), event.get("cost_items")
    if row_id is not None and not ("suggestion_key" in event and "cost_items" in event):
        rows = store.fetch_planned_events((int(committee_id),), semester)
        match = rows[rows["planned_event_id"].astype(int) == int(row_id)] if not rows.empty else rows
        saved_key, saved_items = plan_costs.unpack(match.iloc[0]["suggestion_key"]) if not match.empty else (None, [])
        key = key if "suggestion_key" in event else saved_key
        items = items if "cost_items" in event else saved_items
    return key, items


@_blocked_when_read_only(lambda *a, **k: (_update_refusal(), None), in_background=True)
def save_planned_event(
    committee_id: int,
    semester: str,
    event: dict,
    allowed_committee_ids: tuple[int, ...],
    actor: str,
) -> tuple[UpdateResult, int | None]:
    """Add one planned event, or update it when event["planned_event_id"] is set. Own committee only."""
    store = backend()
    given = event.get("planned_event_id")
    adding = given is None
    row_id = outbox.temporary_id() if adding else int(given)

    def run() -> UpdateResult:
        sent = {k: v for k, v in event.items() if k != "cost_items"}
        real = None if adding else outbox.real_id(row_id)
        if not adding:
            sent["planned_event_id"] = real
        if "cost_items" in event or "suggestion_key" in event:
            sent["suggestion_key"] = plan_costs.pack(*_stored_costs(store, event, real, committee_id, semester))
        result, new_id = store.save_planned_event(committee_id, semester, sent, allowed_committee_ids, actor)
        if adding and new_id is not None:
            outbox.resolved(row_id, new_id)
        return result

    what = str(event.get("title") or "").strip()
    result = _save(f"{'adding' if adding else 'saving'} {what or 'a planned event'}", run,
                   {"planned_events": predict.plan_saved(row_id, committee_id, semester, event)})
    return result, None if result.error else outbox.real_id(row_id)


@_blocked_when_read_only(_update_refusal, in_background=True)
def delete_planned_event(planned_event_id: int, allowed_committee_ids: tuple[int, ...], actor: str) -> UpdateResult:
    store = backend()
    return _save(
        "removing a planned event",
        lambda: store.delete_planned_event(outbox.real_id(planned_event_id), allowed_committee_ids, actor),
        {"planned_events": predict.plan_deleted(planned_event_id)})


@st.cache_data(ttl=60, show_spinner=False)
def _event_plan_settings(version: int, committee_id: int, semester: str) -> tuple[float, dict]:
    return time.time(), backend().fetch_event_plan_settings(committee_id, semester)


def load_event_plan_settings(committee_id: int, semester: str) -> dict:
    """{"budget_share": 0.8, "dismissed_keys": [...]} -- the defaults when nothing is saved."""
    read_at, value = _event_plan_settings(data_version(), int(committee_id), semester)
    return dict(outbox.apply("event_plan_settings", value, read_at, int(committee_id), semester))


@_blocked_when_read_only(_update_refusal, in_background=True)
def save_event_plan_settings(
    committee_id: int, semester: str, settings: dict, allowed_committee_ids: tuple[int, ...], actor: str
) -> UpdateResult:
    store = backend()
    return _save(
        "saving your plan settings",
        lambda: store.save_event_plan_settings(committee_id, semester, settings, allowed_committee_ids, actor),
        {"event_plan_settings": predict.plan_settings(committee_id, semester, settings)})


@st.cache_data(ttl=60, show_spinner=False)
def _game_schedule(version: int, semester: str) -> pd.DataFrame:
    return backend().fetch_game_schedule(semester)


def load_game_schedule(semester: str) -> pd.DataFrame:
    """The semester's games (game_date NULL = date to be announced); empty when none are saved."""
    return _game_schedule(data_version(), semester).copy()


@_blocked_when_read_only(_update_refusal)
def save_game_schedule(semester: str, rows: list[dict], actor: str) -> UpdateResult:
    """Replace the semester's games. Treasurer-only is enforced by the page."""
    result = backend().save_game_schedule(semester, rows, actor)
    if result.updated:
        invalidate()
    return result


@st.cache_data(ttl=60, show_spinner=False)
def _event_ideas(version: int, committee_id: int, season: str) -> pd.DataFrame:
    return backend().fetch_event_ideas(committee_id, season)


def load_event_ideas(committee_id: int, season: str) -> pd.DataFrame:
    """A committee's idea list for a season (idea, done); empty when none was loaded."""
    return _event_ideas(data_version(), int(committee_id), season).copy()


@st.cache_data(ttl=60, show_spinner=False)
def _budget_requests(
    version: int, committee_ids: tuple[int, ...] | None, semester: str | None
) -> pd.DataFrame:
    return backend().fetch_budget_requests(committee_ids, semester)


def load_budget_requests(
    committee_ids: tuple[int, ...] | None = None, semester: str | None = None
) -> pd.DataFrame:
    """Budget requests; `None` committees is every committee's, for the treasurer."""
    scope = None if committee_ids is None else tuple(int(i) for i in committee_ids)
    return _budget_requests(data_version(), scope, semester)


@_blocked_when_read_only(_update_refusal)
def replace_plan_lines(
    committee_id: int,
    semester: str,
    lines: list[dict],
    allowed_committee_ids: tuple[int, ...],
    actor: str,
) -> UpdateResult:
    result = backend().replace_plan_lines(committee_id, semester, lines, allowed_committee_ids, actor)
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def save_budget_request(
    committee_id: int,
    semester: str,
    amount: float,
    reason: str,
    allowed_committee_ids: tuple[int, ...],
    actor: str,
) -> UpdateResult:
    result = backend().save_budget_request(
        committee_id, semester, amount, reason, allowed_committee_ids, actor
    )
    if result.updated:
        invalidate()
    return result


@_blocked_when_read_only(_update_refusal)
def upsert_profile(
    email: str, role: str, committee_id: int | None, display_name: str, actor: str
) -> UpdateResult:
    return backend().upsert_profile(email, role, committee_id, display_name, actor)


@_blocked_when_read_only(_update_refusal)
def remove_profile(email: str) -> UpdateResult:
    return backend().remove_profile(email)


def locked_semesters() -> set[str]:
    """Names of terms currently closed to edits."""
    terms = load_terms()
    if terms.empty or "locked" not in terms.columns:
        return set()
    return set(terms[terms["locked"].fillna(0).astype(int) == 1]["Semester"].dropna())


def is_file_uploaded(file_name: str) -> bool:
    frame = load_uploaded_files()
    if frame.empty or "file_name" not in frame.columns:
        return False
    return bool((frame["file_name"] == file_name).any())
