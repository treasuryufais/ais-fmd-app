"""
The membership roster for one semester: reading an uploaded list, and the six
lists that set the roster beside the dues payments (`ais_fmd/views/Roster.py`).

Reading names, matching payments and proposing near-misses are the shared
domain's (`ais_fmd/domain/roster.py`), called as the Streamlit page calls them.

A list that has been read but not saved rides in the page as a signed field, as
a statement does on Import & review: the site keeps nothing between requests.
Saving replaces the semester's whole roster, so the preview comes first.
"""

from __future__ import annotations

import io

import pandas as pd
from itsdangerous import BadData, URLSafeTimedSerializer

import identity as who
import tables
import upload
from ais_fmd.domain import roster as roster_domain
from ais_fmd.domain.money import format_currency

KINDS = (".csv", ".xlsx")
MOST_BYTES = 1024 * 1024
MOST_MEMBERS = 2000
HOURS = 12
SHOWN = 10                      # members shown before saving, as on the Streamlit page

VIEWS = ("unpaid", "likely", "claims", "credited", "unmatched", "repeats")

PEOPLE = [
    tables.Column("member", "Member"),
    tables.Column("email", "Email"),
    tables.Column("ufid", "UFID"),
    tables.Column("says", "Says they paid"),
]
PAYMENTS = [
    tables.Column("date", "Date", "date"),
    tables.Column("amount", "Amount", "money"),
    tables.Column("payer", "Paid by"),
    tables.Column("credited", "Credited to"),
    tables.Column("matched", "Matched on"),
    tables.Column("behalf", "On behalf of"),
]
REPEATS = [
    tables.Column("member", "Member"),
    tables.Column("payments", "Payments", "count"),
    tables.Column("total", "Total", "money"),
]
COLUMNS = {"unpaid": PEOPLE, "claims": PEOPLE, "credited": PAYMENTS, "unmatched": PAYMENTS, "repeats": REPEATS}


class Unreadable(Exception):
    """A membership list that cannot be used, said the way the page will say it."""

    def __init__(self, headline: str, detail: str = "", warnings: list[str] | None = None):
        super().__init__(headline)
        self.headline, self.detail, self.warnings = headline, detail, warnings or []


# --- Reading a list ----------------------------------------------------------------------


def stage(file_name: str, content: bytes, semester: str, term_id: str, email: str) -> dict:
    """
    The members in an uploaded list, ready to show and to save. Writes nothing.

    Every cell is read as text. Read as numbers, a UFID loses its leading zero
    and an empty cell becomes the word "nan"; the Streamlit page stores both.
    """
    lowered = file_name.lower()
    if not lowered.endswith(KINDS):
        raise Unreadable("Could not read that file", "Choose the membership sheet as a CSV or Excel (.xlsx) file.")
    try:
        if lowered.endswith(".csv"):
            raw = pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False)
        else:
            raw = pd.read_excel(io.BytesIO(content), dtype=str, keep_default_na=False)
    except Exception as problem:  # noqa: BLE001 - a bad file must not take the page down
        raise Unreadable("Could not read that file", f"{type(problem).__name__}: {problem}"[:300]) from None

    parsed = roster_domain.parse_roster(raw)
    if not parsed.ok:
        raise Unreadable("Roster not imported", " ".join(parsed.errors)[:600], parsed.warnings)
    if len(parsed.members) > MOST_MEMBERS:
        raise Unreadable("Roster not imported", f"That list has {len(parsed.members):,} names. The most is {MOST_MEMBERS:,}.")
    return {
        "by": email, "file": file_name, "semester": semester, "term": term_id,
        "column": parsed.name_column, "warnings": parsed.warnings,
        "members": [
            [m.full_name, m.match_key, list(m.alt_keys), m.preferred_name, bool(m.claims_paid), m.email, m.ufid]
            for m in parsed.members
        ],
    }


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(who.signing_key(), salt="fmd-roster-list")


def seal(staged: dict) -> str:
    return _signer().dumps(staged)


def unseal(text: object, email: str) -> dict | None:
    """The list this text holds, if this site signed it for this person and it has not expired."""
    try:
        staged = _signer().loads(str(text or ""), max_age=HOURS * 3600)
    except BadData:
        return None
    if not isinstance(staged, dict) or staged.get("by") != email or not isinstance(staged.get("members"), list):
        return None
    return staged


def to_store(staged: dict) -> list[dict]:
    """The staged members as `repo.replace_members` takes them."""
    return [
        {"full_name": name, "match_key": key, "alt_keys": tuple(alt), "preferred_name": preferred,
         "claims_paid": bool(claims), "email": email, "ufid": ufid}
        for name, key, alt, preferred, claims, email, ufid in staged["members"]
    ]


def preview(staged: dict, stored: int) -> dict:
    members = staged["members"]
    return {
        "file": staged["file"], "semester": staged["semester"], "count": len(members), "column": staged["column"],
        "warnings": staged["warnings"], "stored": stored,
        "first": [{"name": m[0], "email": m[5], "ufid": m[6]} for m in members[:SHOWN]],
        "more": max(0, len(members) - SHOWN),
    }


# --- The roster beside the payments ------------------------------------------------------


def reconcile(bundle, semester: str, stored: pd.DataFrame) -> roster_domain.Reconciliation:
    return roster_domain.reconcile(
        roster_domain.semester_dues_rows(bundle.transactions, bundle.terms, semester),
        roster_domain.members_from_rows(stored),
    )


def likely(result: roster_domain.Reconciliation) -> list[dict]:
    """Each unpaid member beside the one payment that names them with another spelling."""
    return [
        {
            "member": member.display_name, "key": member.match_key,
            "amount": float(payment.amount), "payer": payment.payer_name,
            "memo": roster_domain.extract_memo(payment.details) or "",
            "alias": roster_domain.suggested_alias(payment, member),
        }
        for payment, member in result.suggestions()
    ]


def _people(members) -> list[dict]:
    return [
        {"member": m.display_name, "email": m.email, "ufid": m.ufid, "says": "yes" if m.claims_paid else ""}
        for m in members
    ]


def _payments(matches) -> list[dict]:
    rows = []
    for m in matches:
        when = pd.to_datetime(m.transaction_date, errors="coerce")
        rows.append({
            "date": None if pd.isna(when) else when,
            "date_text": "" if pd.isna(when) else f"{when:%b} {when.day}, {when.year}",
            "amount": float(m.amount), "payer": m.payer_name,
            "credited": m.member.full_name if m.member else "",
            "matched": m.matched_on or "no match", "behalf": "yes" if m.on_behalf_of else "",
        })
    return rows


def _plural(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def view(result: roster_domain.Reconciliation, which: str, asked: str | None, link) -> dict:
    """
    Everything the page shows for a stored roster. `link(view=, order=)` is the page
    with those two changed.
    """
    summary = result.summary()
    pairs = likely(result)
    notes: list[tuple[str, str]] = []
    if summary["unmatched_payments"]:
        notes.append(("warn", (
            f"**{summary['unmatched_payments']}** dues payment(s) totalling "
            f"{format_currency(summary['unmatched_amount'])} name nobody on this roster. The money is counted "
            "as income; the person is unknown. Either they are missing from the list, or the memo needs a human "
            "to read it."
        )))
    if summary["on_behalf"]:
        notes.append(("", (
            f"**{summary['on_behalf']}** payment(s) were credited to someone other than the sender, because the "
            "memo named them."
        )))
    if pairs:
        notes.append(("", (
            f"**{len(pairs)}** unpaid member(s) look like they match a payment whose name is spelled differently. "
            "Nothing has been credited — see the **Likely matches** tab."
        )))
    if summary["disputed"]:
        notes.append(("warn", (
            f"**{summary['disputed']}** member(s) certified on the form that they paid, but no payment could be "
            "found for them."
        )))

    labels = {
        "unpaid": "Has not paid", "likely": f"Likely matches ({len(pairs)})",
        "claims": f"Says they paid ({summary['disputed']})", "credited": "Credited payments",
        "unmatched": "Unmatched payments", "repeats": "Paid more than once",
    }
    context = {
        "figures": [
            ("On the roster", f"{summary['expected']:,}"), ("Paid", f"{summary['paid']:,}"),
            ("Outstanding", f"{summary['unpaid']:,}"), ("Collection rate", f"{summary['rate']:.0f}%"),
            ("Collected", format_currency(summary["collected"])),
        ],
        "notes": notes,
        "views": [{"key": key, "label": labels[key], "href": link(view=key, order=""), "current": key == which} for key in VIEWS],
        "view": which,
    }
    if which == "likely":
        return context | {"pairs": pairs}

    if which == "unpaid":
        rows = _people(result.unpaid)
    elif which == "claims":
        rows = _people(result.disputed)
    elif which == "repeats":
        rows = [{"member": member.full_name, "payments": int(count), "total": float(total)}
                for member, count, total in result.duplicates()]
    else:
        credited = which == "credited"
        rows = [row for row in _payments(result.matches) if bool(row["credited"]) == credited]
    columns = COLUMNS[which]
    rows, spec = tables.order(rows, columns, asked)
    context |= {
        "rows": rows, "headers": tables.headers(columns, spec, lambda order: link(view=which, order=order)),
        "count": len(rows),
    }
    if which in ("credited", "unmatched"):
        context["total"] = sum(row["amount"] for row in rows)
        context["counted"] = _plural(len(rows), "payment", "payments")
    elif which == "repeats":
        context["total"] = sum(row["total"] for row in rows)
        context["total_payments"] = sum(row["payments"] for row in rows)
    else:
        context["counted"] = _plural(len(rows), "member", "members")
    return context


# --- The two lists as files --------------------------------------------------------------

_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _plain(value: object) -> str:
    """A cell that a spreadsheet will show as text, never run as a formula."""
    text = str(value or "")
    return "'" + text if text.startswith(_FORMULA) else text


def as_csv(result: roster_domain.Reconciliation, which: str) -> bytes:
    frame = roster_domain.unpaid_frame(result) if which == "unpaid" else roster_domain.disputed_frame(result)
    return frame.map(_plain).to_csv(index=False).encode("utf-8")


name_of = upload.name_of
