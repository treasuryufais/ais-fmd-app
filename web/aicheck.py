"""
What "Needs attention > AI check flags" reads: the spend review. How many charges
a run would send and the most it could cost, what the last run checked, and the
flags still open.

A run only ever starts from the button on the page, never from a page load, and
the button says how many charges it will send and the most it can cost before it
is pressed. Verdicts are suggestions: nothing here changes a booking or sends a
message. The draft to a VP is shown for the treasurer to copy.

Which charges may be sent, the plan and its ceiling, and the month's spend are the
shared code's (`ais_fmd/domain/model_runs.py`). The wording follows
`ais_fmd/ui/spend_review.py`, which cannot be imported outside Streamlit.
"""

from __future__ import annotations

import pandas as pd

import boot  # noqa: F401
import disputes
from ais_fmd import settings
from ais_fmd.config.categories import committee_name
from ais_fmd.data import repositories as repo
from ais_fmd.domain import model_runs
from ais_fmd.ui import txn_display as show

CLOSINGS = {"dismissed": "Fine as booked", "resolved": "I handled it"}
_OPEN_LABELS = {"question": "Ask the VP", "other_committee": "Looks like another committee's"}
_TABLE_LABELS = {"fits": "Fits", "question": "Ask the VP", "other_committee": "Another committee's"}


def _spent(spent: float) -> str:
    # Four places below a dollar: a whole month of Haiku is fractions of a cent.
    return "$0.00" if not spent else (f"${spent:,.4f}" if spent < 1 else f"${spent:,.2f}")


def _run(rows: list, plan, eligible: int) -> dict:
    """What the run button says, or why there is none."""
    if not settings.llm_enabled():
        return {"state": "off"}
    if not rows:
        return {"state": "done"}
    ceiling = plan.reservation_usd(settings.llm_model(), settings.llm_max_output_tokens())
    return {"state": "ready", "count": len(rows), "ceiling": f"{ceiling:.3f}", "later": eligible - len(rows)}


def _checked(reviews: pd.DataFrame, transactions: pd.DataFrame, run_id: int | None) -> dict | None:
    """Every charge one run checked, flags first: not just the flags."""
    if run_id is None or reviews.empty or "run_id" not in reviews.columns:
        return None
    checked = reviews[pd.to_numeric(reviews["run_id"], errors="coerce") == int(run_id)]
    if checked.empty:
        return None
    merged = checked.merge(
        transactions[["transactionid", "transaction_date", "amount", "details"]],
        left_on="transaction_id", right_on="transactionid", how="left",
    )
    rows = []
    for row in merged.to_dict("records"):
        verdict = _TABLE_LABELS.get(row["verdict"], row["verdict"])
        if row["verdict"] == "question" and int(row["booked_committee_id"]) == 1:
            verdict = "Question for you"
        if pd.notna(row.get("suggested_committee_id")):
            verdict += f": {committee_name(row['suggested_committee_id'])}"
        confidence = pd.to_numeric(row.get("confidence"), errors="coerce")
        rows.append({
            "date": "" if pd.isna(row["transaction_date"]) else f"{pd.Timestamp(row['transaction_date']):%Y-%m-%d}",
            "amount": None if pd.isna(row["amount"]) else float(row["amount"]),
            "details": " ".join(str(row["details"]).split())[:110],
            "booked": committee_name(row["booked_committee_id"]),
            "verdict": verdict,
            "confidence": None if pd.isna(confidence) else round(float(confidence) * 100),
            "reason": "" if pd.isna(row.get("reason")) else str(row["reason"] or ""),
            "flag": row["verdict"] != "fits",
        })
    rows.sort(key=lambda r: (not r["flag"], r["date"]))
    return {"rows": rows, "flagged": sum(1 for r in rows if r["flag"])}


def _flags(open_reviews: pd.DataFrame, transactions: pd.DataFrame) -> list[dict]:
    if open_reviews.empty:
        return []
    charges = transactions.set_index("transactionid")
    cards = []
    for review in open_reviews.to_dict("records"):
        tid = int(review["transaction_id"])
        if tid not in charges.index:
            continue
        charge = charges.loc[tid]
        verdict = _OPEN_LABELS.get(review["verdict"], review["verdict"])
        if pd.notna(review.get("suggested_committee_id")):
            verdict += f": {committee_name(review['suggested_committee_id'])}"
        confidence = review.get("confidence")
        message = review.get("message_to_vp")
        cards.append({
            "id": int(review["review_id"]),
            "amount": show.signed_money(charge["amount"]),
            "money_in": show.is_money_in(charge["amount"]),
            "merchant": show.merchant(charge["details"]),
            "day": show.day(charge["transaction_date"]),
            "card": show.card_line(charge["details"], charge["transaction_date"], charge["amount"]),
            "tag": f"Booked to {committee_name(review['booked_committee_id']) or 'no committee'}",
            "verdict": verdict + (f" ({float(confidence):.0%})" if pd.notna(confidence) else ""),
            # Model output: shown as text, like everything else on the card.
            "reason": "" if pd.isna(review.get("reason")) else str(review["reason"] or ""),
            "message": "" if message is None or pd.isna(message) else str(message),
        })
    return cards


def view(transactions: pd.DataFrame, run_id: int | None = None) -> dict:
    """Everything the AI check list shows. `stored` is False where reviews cannot be kept (migration 013)."""
    try:
        reviews = repo.load_spend_reviews()
    except Exception:  # noqa: BLE001 - migration 013 not run: the feature stays hidden
        return {"stored": False}

    terms = repo.load_terms()
    selection = model_runs.select_for_review(transactions, terms, reviews, disputes.load())
    rows, _baseline, plan = model_runs.spend_review_plan(selection, transactions, terms)
    spent, cap, _runs_today = repo.model_month_summary()
    open_reviews = reviews[reviews["status"] == "open"] if not reviews.empty else reviews
    return {
        "stored": True,
        "to_check": selection.count,
        "spent": _spent(spent),
        "cap": f"${cap:,.2f}",
        "already": selection.skipped.get("already reviewed", 0),
        "run": _run(rows, plan, selection.count),
        "checked": _checked(reviews, transactions, run_id),
        "open": len(open_reviews),
        "flags": _flags(open_reviews, transactions),
        "never_sent": list(selection.skipped.items()),
    }


def summary(report: model_runs.RunReport) -> tuple[str, str]:
    """What a finished run is said to have done: (kind, text)."""
    if not report.started:
        return "warn", f"Nothing was sent. {report.refusal or ''}".strip()
    text = f"Checked {report.saved} charge(s) for ${report.cost_usd:.4f}; {report.flagged} flagged."
    if report.batches_failed:
        text += f" {report.batches_failed} batch(es) failed and stay unchecked ({'; '.join(report.errors[:2])})."
        return "warn", text
    return "good", text
