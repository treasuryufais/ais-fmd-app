"""
What "Needs attention" reads: the rows with no committee and what the categorizer
proposes for each, as the Streamlit Review Queue works them out.

Which rows are listed, the period (anchored on the newest transaction, not on
today), the suggestions (the current card roster and rules, never the model) and
the look-alike grouping are the shared code's; this module only arranges them for
a template. Nothing here writes.

Stored categorizations are the record: only rows with NO committee are ever
listed here, and `open_rows` is what the save checks a choice against.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

import boot  # noqa: F401
from ais_fmd.config.categories import COMMITTEES, committee_name, retired_purpose
from ais_fmd.data import repositories as repo
from ais_fmd.domain import dues
from ais_fmd.domain.categorize.pipeline import categorize_records
from ais_fmd.ui import txn_display as show

PERIODS = {"year": ("Past year", 365), "6m": ("Past 6 months", 182), "90d": ("Past 90 days", 90), "all": ("Everything", None)}
SHOWS = {
    "all": "Everything",
    "proposed": "Flagged: scored but uncertain",
    "resolvable": "Resolvable now",
    "none": "No signal at all",
}
ORDERS = {"amount": "Largest amount first", "confidence": "Most confident suggestion first", "oldest": "Oldest first"}
FEWEST, MOST, USUAL = 5, 50, 12
SETTLED = {"rule", "scored", "llm"}     # sources the rules can book without a person


@dataclass(frozen=True)
class Filters:
    period: str = "year"
    show: str = "all"
    order: str = "amount"
    count: int = USUAL
    history: bool = False

    @classmethod
    def read(cls, params) -> "Filters":
        count = params.get("n", "")
        return cls(
            period=params.get("period") if params.get("period") in PERIODS else "year",
            show=params.get("show") if params.get("show") in SHOWS else "all",
            order=params.get("order") if params.get("order") in ORDERS else "amount",
            count=min(MOST, max(FEWEST, int(count))) if count.isdigit() else USUAL,
            history=params.get("history") == "1",
        )

    def query(self, **changes) -> dict:
        """These filters as address parameters, the page's own choices left out."""
        now = {"period": self.period, "show": self.show, "order": self.order, "n": self.count,
               "history": "1" if self.history else "", **changes}
        quiet = {"period": "year", "show": "all", "order": "amount", "n": USUAL, "history": ""}
        return {name: value for name, value in now.items() if value != quiet[name]}


def committees() -> list[tuple[int, str]]:
    """The committees a row can be booked to, as the Streamlit page lists them."""
    return [(c.id, c.name) for c in COMMITTEES]


def _blank(transactions: pd.DataFrame) -> pd.Series:
    return transactions["budget_category"].isna()


def _before_this_app(transactions: pd.DataFrame) -> pd.Series:
    if "source_file" in transactions.columns:
        return transactions["source_file"].isna()
    return pd.Series(False, index=transactions.index)


def counts(transactions: pd.DataFrame) -> dict:
    """The three numbers across the top: what is waiting, by kind, in every period."""
    try:
        flags = repo.load_flags(None)
        disputes = 0 if flags.empty else int((flags["status"] == "open").sum())
    except Exception:  # noqa: BLE001 - this deployment cannot store flags yet
        disputes = 0
    try:
        reviews = repo.load_spend_reviews()
        ai = 0 if reviews.empty else int((reviews["status"] == "open").sum())
    except Exception:  # noqa: BLE001 - migration 013 not run
        ai = 0
    return {
        "uncategorized": int((_blank(transactions) & ~_before_this_app(transactions)).sum()),
        "disputes": disputes,
        "ai": ai,
    }


def suggested(records: list[dict]) -> list[dict]:
    """
    Each record with what the categorizer proposes for it: the committee, the rule
    in words, where it came from, how sure, and up to three committees to offer.
    Rules only: no gate is passed, so nothing is sent to the model. Each record is
    judged by itself, so asking about one row gives what the full list showed.
    """
    run = categorize_records(records, dues=dues.schedule_from_terms(repo.load_terms()))
    held = run.held_for_review
    out = []
    for position, item in enumerate(run.classifications):
        proposal = held.get(position)
        if item.is_assigned or proposal is None:
            committee, rule, source, confidence = item.committee_id, item.rule, item.source, item.confidence
            rivals: list = []
        else:
            committee, rule, source = proposal.as_classification().committee_id, proposal.explain(), "proposed"
            confidence = proposal.confidence
            rivals = [cid for cid, _ in proposal.conflicting()]
        options = [int(committee)] if committee is not None and not pd.isna(committee) else []
        options += [int(cid) for cid in rivals if int(cid) not in options]
        out.append({
            **records[position],
            "suggested_committee": committee,
            "match_rule": rule,
            "match_source": source,
            "confidence": float(confidence),
            "contested": bool(rivals),
            "options": options[:3],
            "magnitude": abs(float(records[position]["amount"])),
        })
    return out


def open_rows(ids: set[int]) -> dict[int, dict]:
    """
    Of these transactions, the ones with no committee now, each with its suggestion.
    The save books only these: a row that has a committee is never touched from here.
    """
    transactions = repo.load_transactions()
    wanted = transactions[_blank(transactions) & transactions["transactionid"].astype(int).isin(ids)]
    return {int(row["transactionid"]): row for row in suggested(wanted.to_dict("records"))}


def offer(committee_id: int) -> str:
    """
    A suggested committee as its button reads. A suggestion on a retired budget
    line names the committee it folded into and the purpose it keeps ("Operations ·
    Meeting Food"), because that is what choosing it stores.
    """
    kept = retired_purpose(committee_id)
    return committee_name(committee_id) + (f" · {kept}" if kept else "")


def _card(row: dict) -> dict:
    source = str(row["match_source"])
    if source == "proposed":
        tag = f"{row['confidence']:.0%} · {'contested' if row['contested'] else 'weak evidence'}"
        why = str(row["match_rule"])
    elif row["match_rule"] and source in SETTLED:
        tag = f"{show.how_booked(source, row['match_rule'])} · {row['confidence']:.0%}"
        why = str(row["match_rule"])
    else:
        tag, why = "No suggestion", "No card on the roster or rule matched this one."
    origin = row.get("source_file")
    return {
        "id": int(row["transactionid"]),
        "amount": show.signed_money(row["amount"]),
        "money_in": show.is_money_in(row["amount"]),
        "merchant": show.merchant(row["details"]),
        "day": show.day(row["transaction_date"]),
        "card": show.card_line(row["details"], row["transaction_date"], row["amount"]),
        "tag": tag,
        "why": why + (f" · from {origin}" if isinstance(origin, str) and origin else ""),
        "bank_line": " ".join(str(row["details"] or "").split()),
        "options": [(cid, offer(cid)) for cid in row["options"]],
        "group": None,
    }


def queue(filters: Filters, transactions: pd.DataFrame) -> dict:
    """
    The Uncategorized list for these filters. `state` says which of the page's
    shapes this is: "period" (nothing unresolved in the period), "view" (nothing
    under this Show choice) or "rows".
    """
    blank, old = _blank(transactions), _before_this_app(transactions)
    history_blanks = int((blank & old).sum())
    pending = transactions[blank & (filters.history | ~old)]
    total_pending = int(blank.sum())
    total_resolved = len(transactions) - total_pending

    hidden = 0
    days = PERIODS[filters.period][1]
    if days is not None and not pending.empty:
        dated = pd.to_datetime(pending["transaction_date"], errors="coerce")
        # Anchored on the newest transaction, not today: a statement imported after
        # a gap would otherwise show an empty queue and read as "all clear".
        latest = dated.max()
        if pd.notna(latest):
            before = len(pending)
            pending = pending[dated >= latest - pd.Timedelta(days=days)]
            hidden = before - len(pending)

    out = {
        "history_blanks": history_blanks,
        "hidden": hidden,
        "summary": [PERIODS[filters.period][0].lower(), SHOWS[filters.show].lower(), ORDERS[filters.order].lower()],
        "state": "rows",
    }
    if pending.empty:
        return {**out, "state": "period"}

    out.update(
        awaiting=len(pending),
        total_pending=total_pending,
        categorized=total_resolved,
        coverage=(total_resolved / len(transactions) * 100) if len(transactions) else 0.0,
    )
    rows = pd.DataFrame(suggested(pending.to_dict("records")))
    out["resolvable"] = int(rows["match_source"].isin(SETTLED).sum())
    out["proposed"] = int((rows["match_source"] == "proposed").sum())

    if filters.show == "proposed":
        rows = rows[rows["match_source"] == "proposed"]
    elif filters.show == "resolvable":
        rows = rows[rows["match_source"].isin(SETTLED)]
    elif filters.show == "none":
        rows = rows[rows["match_source"] == "none"]
    if rows.empty:
        return {**out, "state": "view"}

    if filters.order == "amount":
        rows = rows.sort_values("magnitude", ascending=False)
    elif filters.order == "confidence":
        rows = rows.sort_values(["confidence", "magnitude"], ascending=[False, False])
    else:
        rows = rows.sort_values("transaction_date")
    out["matching"] = len(rows)
    out["confidences"] = [value for value in rows["confidence"].tolist() if value > 0]
    batch = rows.head(filters.count)

    # Look-alike charges (same merchant, same card) sit together, in the order
    # their largest member comes up.
    batch = batch.assign(_group=[show.group_key(d) for d in batch["details"]])
    first_seen = {key: index for index, key in reversed(list(enumerate(batch["_group"])))}
    batch = batch.assign(_order=batch["_group"].map(first_seen)).sort_values("_order", kind="stable")

    cards = []
    for _, members in batch.groupby("_group", sort=False):
        group = [_card(member) for member in members.to_dict("records")]
        if len(group) > 1:
            group[0]["group"] = {
                "count": len(group),
                "merchant": group[0]["merchant"],
                "ids": [card["id"] for card in group],
                "option": group[0]["options"][0] if group[0]["options"] else None,
            }
        cards.extend(group)
    return {**out, "cards": cards}
