"""
What "Transactions > Import & review" works with: one bank export, read into rows,
set against the books, sorted by the rules, and then carried from request to
request until it is saved.

The site keeps nothing between requests, and neither does the host it will run
on, so the statement travels with the page. `stage` reads the file once; `seal`
turns the result into a signed text that the page holds in a hidden field; every
later request (`unseal`) starts from that text and never from anything else the
browser says about the rows. The signature is the site's own key, it expires, and
it names who uploaded the file. What a person may change before saving, a row's
committee and purpose, arrives as ordinary form fields and is checked in `settle`.

Parsing, the rules, deduplication, the metered Haiku run and the insert are the
shared code's, called as ais_fmd/views/ImportStatement.py calls them. The wording
follows that page.
"""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal, InvalidOperation

import pandas as pd
from itsdangerous import BadData, URLSafeTimedSerializer

import boot  # noqa: F401
import attention
import identity as who
from ais_fmd import settings
from ais_fmd.config.categories import ACCOUNTS, PURPOSES, committee_name, current_booking, current_committee_id
from ais_fmd.data import repositories as repo
from ais_fmd.domain import dues, model_runs
from ais_fmd.domain.categorize.pipeline import AUTO_APPLY_THRESHOLD, categorize_frame, categorize_records
from ais_fmd.domain.categorize.predicates import COMMITTEE_PURPOSE
from ais_fmd.domain.dedupe import split_new_and_duplicate
from ais_fmd.domain.parsers import wells_fargo
from ais_fmd.ui import txn_display as show

SOURCE_NAME = "Wells Fargo checking"
FILENAME_HINT = "checking"
KINDS = (".csv", ".xlsx", ".xls")
MOST_BYTES = 4 * 1024 * 1024        # under the host's 4.5 MB limit on one request
MOST_ROWS = 750                     # new rows reviewed in one go: the page for them stays near 2 MB, under the host's 4.5
HOURS = 12                          # how long an uploaded statement can wait to be saved
NO_PURPOSE = "-"                    # the Purpose picker's "None"; a blank means "from the committee"
THRESHOLD = f"{AUTO_APPLY_THRESHOLD:.0%}"
_NO_SUGGESTION = ("No suggestion", "No rule or rostered card matched this one, and nothing else pointed anywhere.")
_BOOKED_BY_RULES = {"rule", "scored"}


class Unreadable(Exception):
    """The file could not be turned into rows. Nothing was staged."""

    def __init__(self, headline: str, detail: str, warnings: list[str] | None = None, file: str = ""):
        super().__init__(headline)
        self.headline, self.detail, self.warnings, self.file = headline, detail, list(warnings or []), file


# --- Reading the file ------------------------------------------------------------------


def name_of(raw: object) -> str:
    """The file's own name, without a path or anything unprintable. It is stored and shown."""
    name = str(raw or "").replace("\\", "/").split("/")[-1]
    return " ".join("".join(ch for ch in name if ch.isprintable()).split())[:200]


def _empty(value: object) -> bool:
    return value is None or (isinstance(value, float) and pd.isna(value)) or value == ""


def _schedule():
    return dues.schedule_from_terms(repo.load_terms())


def _row(record: dict, proposal) -> dict:
    committee = None if _empty(record.get("budget_category")) else int(record["budget_category"])
    purpose = None if _empty(record.get("purpose")) else str(record["purpose"]).strip() or None
    if committee is not None:
        # A retired budget line is stored under the committee it folded into, as the insert stores it.
        committee, purpose = current_booking(committee, purpose)
    row = {
        "date": str(record["transaction_date"])[:10],
        "amount": float(record["amount"]),
        "details": str(record["details"]),
        "account": str(record["account"]),
        "key": str(record["natural_key"]),
        "committee": committee,
        "purpose": purpose,
        "rule": str(record.get("match_rule") or ""),
        "source": str(record.get("match_source") or "none"),
        "haiku": None,
    }
    if committee is None:
        options, (tag, why) = [], _NO_SUGGESTION
        if proposal is not None and proposal.winner is not None:
            contested = proposal.conflicting()
            tag = f"{proposal.confidence:.0%} · {'contested' if contested else 'weak evidence'}"
            why = proposal.explain()
            for option in [proposal.winner, *[committee_id for committee_id, _score in contested]]:
                if int(option) not in options:
                    options.append(int(option))
        row.update(options=options[:3], tag=tag, why=why)
    return row


def stage(file_name: str, content: bytes, email: str) -> dict:
    """
    Read one export and sort it: rows already in the books set aside, the rest
    booked by the rules where they can be. Rules only: this never reaches the model.
    """
    lowered = file_name.lower()
    if not lowered.endswith(KINDS):
        raise Unreadable("Could not read the file", "Choose the CSV or Excel export from Wells Fargo.", file=file_name)
    try:
        if lowered.endswith(".csv"):
            raw = pd.read_csv(io.BytesIO(content), header=None)
        else:
            raw = pd.read_excel(io.BytesIO(content), header=None)
    except Exception as exc:  # noqa: BLE001 - whatever the reader made of it, the person is told
        raise Unreadable("Could not read the file", f"{type(exc).__name__}: {exc}"[:400], file=file_name) from None

    parsed = wells_fargo.parse(raw, source_file=file_name)
    if not parsed.ok:
        raise Unreadable(
            "This file was not imported", "\n\n".join(parsed.errors) or "No usable rows found.",
            warnings=parsed.warnings, file=file_name,
        )

    categorized, run = categorize_frame(parsed.rows, dues=_schedule())
    existing = repo.load_transactions()
    records = categorized.to_dict("records")
    for record in records:
        if isinstance(record.get("transaction_date"), pd.Timestamp):
            record["transaction_date"] = record["transaction_date"].strftime("%Y-%m-%d")
    dedupe = split_new_and_duplicate(records, existing.to_dict("records") if not existing.empty else [])
    if len(dedupe.new) > MOST_ROWS:
        raise Unreadable(
            "This file is too long to review in one go",
            f"It has {len(dedupe.new):,} new rows and the most is {MOST_ROWS:,}. "
            "Export a shorter range of dates and upload the parts one after another.",
            file=file_name,
        )
    proposals = {str(records[index].get("natural_key")): proposal for index, proposal in run.proposals.items()}

    notes = []
    if repo.is_file_uploaded(file_name):
        notes.append(f"{file_name} was uploaded before. Re-uploading is safe: rows already in the books are skipped.")
    if FILENAME_HINT not in lowered:
        notes.append(f"The file name doesn't contain '{FILENAME_HINT}'; the contents are checked instead.")
    span = ""
    if records:
        dates = pd.to_datetime([record["transaction_date"] for record in records], errors="coerce")
        span = f"{show.day(dates.min())} – {show.day(dates.max(), year=True)}"
    amounts = pd.to_numeric(parsed.rows["amount"], errors="coerce").fillna(0)
    return {
        "by": email,
        "file": file_name,
        # The whole file, rows already in the books included: its account, its first and last day and what its
        # rows add up to. With the bank's balance on the last day, that gives the balance on the first.
        "bank": {"account": str(parsed.rows["account"].iloc[0]), "first": str(parsed.rows["transaction_date"].min())[:10],
                 "last": str(parsed.rows["transaction_date"].max())[:10], "total": round(float(amounts.sum()), 2)},
        "notes": notes,
        "warnings": [str(warning) for warning in parsed.warnings],
        "span": span,
        "in_file": run.total,
        "dupes": [[str(r["transaction_date"])[:10], float(r["amount"]), str(r["details"])] for r in dedupe.duplicates],
        "rows": [_row(record, proposals.get(str(record.get("natural_key")))) for record in dedupe.new],
        "haiku": None,
        "skip": False,
    }


# --- Carrying it between requests ------------------------------------------------------


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(who.signing_key(), salt="fmd-import-statement")


def seal(staged: dict) -> str:
    return _signer().dumps(staged)


def unseal(text: object, email: str) -> dict | None:
    """The staged statement this text holds, if this site signed it for this person and it has not expired."""
    try:
        staged = _signer().loads(str(text or ""), max_age=HOURS * 3600)
    except BadData:
        return None
    if not isinstance(staged, dict) or staged.get("by") != email or not isinstance(staged.get("rows"), list):
        return None
    return staged


# --- Haiku -----------------------------------------------------------------------------


def _records(staged: dict) -> list[dict]:
    """The new rows as the categorizer takes them: what the bank said, and nothing decided since."""
    return [
        {"transaction_date": row["date"], "amount": row["amount"], "details": row["details"],
         "account": row["account"], "natural_key": row["key"]}
        for row in staged["rows"]
    ]


def plan(staged: dict) -> dict | None:
    """The one metered run that could be made for this statement now: how many rows, and the most it can cost."""
    if staged.get("haiku") is not None or not settings.llm_enabled():
        return None
    if all(row["committee"] is not None for row in staged["rows"]):
        return None
    planned = model_runs.categorizer_plan(categorize_records(_records(staged), dues=_schedule()))
    if planned.rows == 0:
        return None
    ceiling = planned.reservation_usd(settings.llm_model(), settings.llm_max_output_tokens())
    return {"rows": planned.rows, "ceiling": f"{ceiling:.3f}"}


def ask(staged: dict, decided: set[int], actor: str):
    """
    One metered run over the rows the rules left. Returns (the statement with
    Haiku's answers on it, the run's report). Rows the treasurer has already
    chosen a committee for (`decided`) keep that choice: Haiku's answer is shown
    on them as a suggestion and books nothing.
    """
    model_run, report = repo.run_categorizer(actor, _records(staged), dues=_schedule())
    if not report.started:
        return staged, report
    rows = [dict(row) for row in staged["rows"]]
    for index, _record in model_run.residual:
        row = rows[index]
        if row["committee"] is not None:
            continue
        answer = model_run.llm.classifications.get(index)
        final = model_run.classifications[index]
        haiku = {"pick": None, "confidence": None, "reason": "", "booked": False}
        if answer is not None:
            haiku.update(
                pick=None if answer.committee_id is None else int(answer.committee_id),
                confidence=round(answer.confidence * 100),
                reason=answer.rule.removeprefix("Model: ").removeprefix("Model"),
            )
        if final.is_assigned and final.source == "llm" and index not in decided:
            committee, purpose = current_booking(final.committee_id, final.purpose)
            row.update(committee=committee, purpose=purpose, rule=str(final.rule or ""), source="llm")
            haiku["booked"] = True
        row["haiku"] = haiku
    note = (
        f"Haiku answered {report.saved} of {report.rows_sent} row(s) for ${report.cost_usd:.4f}."
        + (f" Problems: {'; '.join(report.errors[:2])}" if report.errors else "")
    )
    told = {"rows": report.rows_sent, "kind": "warn" if report.batches_failed else "good", "note": note}
    return {**staged, "rows": rows, "haiku": told}, report


# --- What would be saved ---------------------------------------------------------------


def _offer(row: dict) -> tuple[list[int], str, str]:
    """Up to three committees to offer on a row with none, best first, with a tag and the reason."""
    options, tag, why = list(row.get("options") or []), row.get("tag") or _NO_SUGGESTION[0], row.get("why") or _NO_SUGGESTION[1]
    haiku = row.get("haiku")
    if haiku and haiku.get("pick") is not None:
        options = [haiku["pick"], *[option for option in options if option != haiku["pick"]]][:3]
        tag, why = f"Haiku {haiku['confidence']}%", haiku.get("reason") or "Haiku's best guess."
    return options, tag, why


def _needs(row: dict) -> bool:
    return row["committee"] is None


def _by_haiku(row: dict) -> bool:
    return row["committee"] is not None and bool(row.get("haiku") and row["haiku"].get("booked"))


def settle(staged: dict, posted: dict[str, str]) -> tuple[list[dict], list[str]]:
    """
    Each new row's committee and purpose as they would be saved now, after every
    choice the page sent, and anything sent that the page could not have offered.
    A row the page sent nothing for is saved as it was staged.

    Fields, by the row's place in the statement: `pick-<n>` (a suggested committee)
    and `committee-<n>` (the full list) choose the committee, `purpose-<n>` the purpose.
    """
    offered = {committee_id for committee_id, _name in attention.committees()}
    final, problems = [], []
    for index, row in enumerate(staged["rows"]):
        committee, purpose, chose = row["committee"], row["purpose"], False
        where = f"Row {index + 1} ({show.merchant(row['details'])})"
        picked = {value for value in (posted.get(f"pick-{index}", ""), posted.get(f"committee-{index}", "")) if value}
        wanted = posted.get(f"purpose-{index}")
        if _needs(row):
            if len(picked) > 1:
                problems.append(f"{where}: two committees were chosen.")
            elif picked:
                raw = picked.pop()
                if not raw.isdigit() or len(raw) > 6 or int(raw) not in offered | set(_offer(row)[0]):
                    problems.append(f"{where}: that is not one of the committees.")
                elif wanted in (None, ""):
                    # As the import books a suggestion on a retired line: its committee, the line's name as purpose.
                    committee, purpose = current_booking(int(raw), COMMITTEE_PURPOSE.get(int(raw), "") or None)
                    chose = True
                elif wanted == NO_PURPOSE:
                    committee, purpose, chose = current_committee_id(int(raw)), None, True
                elif wanted in PURPOSES:
                    committee, purpose, chose = current_committee_id(int(raw)), wanted, True
                else:
                    problems.append(f"{where}: that is not one of the purposes.")
        elif f"committee-{index}" in posted:
            raw = posted[f"committee-{index}"]
            if raw == "":
                committee, purpose = None, None     # cleared: it waits in Needs attention
            elif not raw.isdigit() or len(raw) > 6 or int(raw) not in offered | {row["committee"]}:
                problems.append(f"{where}: that is not one of the committees.")
            elif _by_haiku(row):
                # Haiku's own purpose stays with Haiku's own pick; a corrected one takes the committee's.
                if int(raw) != row["committee"]:
                    committee, purpose = int(raw), COMMITTEE_PURPOSE.get(int(raw)) or None
            else:
                committee = int(raw)
                if wanted in (None, row["purpose"]):
                    pass
                elif wanted in ("", NO_PURPOSE):
                    purpose = None
                elif wanted in PURPOSES:
                    purpose = wanted
                else:
                    problems.append(f"{where}: that is not one of the purposes.")
                    committee = row["committee"]
        final.append({"committee": committee, "purpose": purpose, "chose": chose})
    return final, problems


def to_insert(staged: dict, final: list[dict]) -> list[dict]:
    return [
        {
            "transaction_date": row["date"], "amount": row["amount"], "details": row["details"],
            "account": row["account"], "budget_category": settled["committee"], "purpose": settled["purpose"],
            "natural_key": row["key"],
        }
        for row, settled in zip(staged["rows"], final)
    ]


def tally(staged: dict, final: list[dict]) -> dict:
    """How the new rows got their committees: by the rules, by Haiku, by the person, or not yet."""
    rows = staged["rows"]
    left = sum(1 for settled in final if settled["committee"] is None)
    by_you = sum(1 for settled in final if settled["chose"])
    by_haiku = sum(1 for row, settled in zip(rows, final) if _by_haiku(row) and settled["committee"] is not None)
    return {
        "new": len(rows),
        "duplicates": len(staged["dupes"]),
        "left": left,
        "by_you": by_you,
        "by_haiku": by_haiku,
        "by_rules": max(len(rows) - left - by_you - by_haiku, 0),
        "rules_booked": sum(1 for row in rows if row["committee"] is not None and not _by_haiku(row)),
        "haiku_used": staged.get("haiku") is not None,
    }


# --- The status bar --------------------------------------------------------------------


def _stage(label: str, state: str, sub: str = "", fill: float = 0.0, needs: bool = False) -> dict:
    return {"label": label, "state": state, "sub": sub, "fill": round(max(0.0, min(1.0, fill)) * 100),
            "needs": needs and state == "active"}


def bar(title: str, right: str, stages: list[dict]) -> dict:
    return {"title": title, "right": right, "stages": stages}


def bar_start() -> dict:
    return bar("New statement", "Stage 1 of 4", [
        _stage("Import", "active", "Choose a file", 0.15),
        _stage("Categorize", "upcoming", "Rules, then Haiku"),
        _stage("Review", "upcoming", "Anything left for a person"),
        _stage("AI check", "upcoming", "After saving"),
    ])


def bar_unreadable(file: str) -> dict:
    return bar(file or "New statement", "Stage 1 of 4", [
        _stage("Import", "active", "This file couldn't be read", 0.15, needs=True),
        _stage("Categorize", "upcoming"), _stage("Review", "upcoming"), _stage("AI check", "upcoming"),
    ])


def _ai_stage(reviews_kept: bool, checked: int, flags_open: int) -> dict:
    if not reviews_kept:
        return _stage("AI check", "upcoming", "Not available here yet")
    if checked == 0:
        return _stage("AI check", "active", "Ready to run" if settings.llm_enabled() else "Haiku is switched off here")
    if flags_open:
        return _stage("AI check", "active", f"{flags_open} flag(s) to look at", 0.5, needs=True)
    return _stage("AI check", "done", f"{checked} checked · all clear")


def _stored(file: str, transactions: pd.DataFrame, reviews: pd.DataFrame | None) -> tuple[int, int, int, int]:
    """(rows, rows with no committee, charges the AI check has seen, its flags still open) for one stored file."""
    if "source_file" not in transactions.columns:
        return 0, 0, 0, 0
    mine = transactions[transactions["source_file"] == file]
    checked = flags_open = 0
    if reviews is not None and not reviews.empty and not mine.empty:
        ids = set(pd.to_numeric(mine["transactionid"], errors="coerce").dropna().astype(int))
        theirs = reviews[pd.to_numeric(reviews["transaction_id"], errors="coerce").isin(ids)]
        checked, flags_open = len(theirs), int((theirs["status"] == "open").sum())
    return len(mine), int(mine["budget_category"].isna().sum()), checked, flags_open


def _reviews() -> pd.DataFrame | None:
    try:
        return repo.load_spend_reviews()
    except Exception:  # noqa: BLE001 - migration 013 not run: no AI check to show
        return None


LARGEST_BALANCE = Decimal("100000000")     # past this is a typing slip, not a club's bank account


def balance_typed(text: str) -> Decimal | None:
    """A balance as typed off the bank's app ("$1,234.56", "300"), or None if it is not one."""
    cleaned = str(text or "").strip().replace("$", "").replace(",", "").replace(" ", "")
    try:
        value = Decimal(cleaned) if cleaned else None
    except InvalidOperation:
        return None
    if value is None or not value.is_finite() or abs(value) >= LARGEST_BALANCE or value != value.quantize(Decimal("0.01")):
        return None
    return value


def bank_of(found: object) -> dict | None:
    """The file's account, days and total as `stage` wrote them, or None for anything else (an older staged statement)."""
    if not isinstance(found, dict):
        return None
    try:
        first, last = date.fromisoformat(str(found["first"])), date.fromisoformat(str(found["last"]))
        total = Decimal(str(found["total"]))
    except (KeyError, ValueError, InvalidOperation):
        return None
    account = str(found.get("account") or "")
    if account not in ACCOUNTS or first > last or not total.is_finite():
        return None
    return {"account": account, "first": first, "last": last, "total": total}


def balance_card(found: object, typed: str = "", problem: str = "") -> dict | None:
    """ "What did the bank say you had?": one number ties the file's whole period to the bank. None when there is no file to tie."""
    bank = bank_of(found)
    if bank is None:
        return None
    return {"day": show.day(bank["last"], year=True), "typed": typed, "problem": problem}


def done(saved: dict, transactions: pd.DataFrame) -> dict:
    """Stage 4: what was just saved, and where its AI check stands, read from the books."""
    reviews = _reviews()
    rows, blank, checked, flags_open = _stored(saved["file"], transactions, reviews)
    left = blank if rows else int(saved.get("left", 0))
    ai = _ai_stage(reviews is not None, checked, flags_open)
    return {
        "left": left,
        "bar": bar(saved["file"], "Finished" if ai["state"] == "done" else "Stage 4 of 4", [
            _stage("Import", "done", f"{saved['inserted']} new · {saved['duplicates']} already in"),
            _stage("Categorize", "done", f"{saved['by_rules']} by rules · "
                   + (f"{saved['by_haiku']} by Haiku" if saved.get("haiku_used") else "Haiku not used")),
            _stage("Review", "done", f"Saved · {left} in Needs attention" if left else "Saved · nothing left"),
            ai,
        ]),
    }


def statements(transactions: pd.DataFrame) -> list[dict]:
    """The last six statements in the books, with how far each has got."""
    files = repo.load_uploaded_files()
    if files.empty or "file_name" not in files.columns or "source_file" not in transactions.columns:
        return []
    reviews = _reviews()

    def cell(fill: float, text: str, *, finished: bool, needs: bool = False) -> dict:
        return {"fill": round(fill * 100), "text": text, "done": finished, "needs": needs}

    listed = []
    for file in files.head(6).to_dict("records"):
        total, blank, checked, flags_open = _stored(file["file_name"], transactions, reviews)
        if blank == 0:
            review = cell(1, "Done", finished=True)
        else:
            review = cell(1 - blank / max(total, 1), f"{blank} still need you", finished=False, needs=True)
        if reviews is None:
            ai = cell(0, "Not available yet", finished=False)
        elif checked == 0:
            ai = cell(0, "Not run", finished=False)
        elif flags_open:
            ai = cell(0.5, f"{flags_open} flag(s) open", finished=False, needs=True)
        else:
            ai = cell(1, f"{checked} checked · no flags open", finished=True)
        listed.append({
            "name": str(file["file_name"]), "when": show.day(file.get("uploaded_at")), "total": total,
            "imported": cell(1, "Done", finished=True), "review": review, "ai": ai,
        })
    return listed


# --- The page --------------------------------------------------------------------------


def _line(row: dict) -> dict:
    return {
        "amount": show.signed_money(row["amount"]),
        "plain_amount": row["amount"],
        "money_in": show.is_money_in(row["amount"]),
        "merchant": show.merchant(row["details"]),
        "day": show.day(row["date"]),
        "card": show.card_line(row["details"], row["date"], row["amount"]),
        "bank_line": " ".join(row["details"].split()),
    }


def _meter() -> dict:
    spent, cap, _runs = repo.model_month_summary()
    share = (spent / cap) if cap else 0.0
    return {"spent": f"${spent:,.4f}" if spent < 1 else f"${spent:,.2f}", "cap": f"${cap:,.2f}",
            "width": round(max(2.0, min(100.0, share * 100)))}


def caption(staged: dict) -> str:
    return " · ".join([f"{staged['file']}: {staged['span']}" if staged["span"] else staged["file"], *staged["notes"]])


def view(staged: dict, posted: dict[str, str]) -> dict:
    """
    Everything the page shows for a staged statement: which screen it is on
    (`state`: "nothing", "ask" or "review"), the status bar, and the three lists
    with every choice sent so far applied.
    """
    rows = staged["rows"]
    duplicates = [{"day": show.day(when), "amount": amount, "merchant": show.merchant(details)}
                  for when, amount, details in staged["dupes"]]
    context = {"file": staged["file"], "caption": caption(staged), "warnings": staged["warnings"],
               "duplicates": duplicates, "sealed": seal(staged), "balance": None}
    if not rows:
        return context | {"state": "nothing", "balance": balance_card(staged.get("bank")), "bar": bar(staged["file"], staged["span"], [
            _stage("Import", "done", f"0 new · {len(duplicates)} already in"),
            _stage("Categorize", "done", "Nothing new to sort"),
            _stage("Review", "done", "Nothing to review"),
            _stage("AI check", "upcoming", "Nothing new to check"),
        ])}

    final, problems = settle(staged, posted)
    counts = tally(staged, final)
    planned = plan(staged)
    unresolved = sum(1 for row in rows if _needs(row))
    imported = _stage("Import", "done", f"{counts['new']} new · {counts['duplicates']} already in")

    if planned is not None and not staged.get("skip"):
        return context | {
            "state": "ask", "plan": planned, "meter": _meter(), "threshold": THRESHOLD,
            "metrics": [("Rows in the file", f"{staged['in_file']:,}"),
                        ("Already in the books, skipped", f"{counts['duplicates']:,}"),
                        ("New, booked by the rules", f"{counts['rules_booked']:,} of {counts['new']:,}"),
                        ("Rules couldn't settle", f"{unresolved:,}")],
            "bar": bar(staged["file"], "Stage 2 of 4", [
                imported,
                _stage("Categorize", "active", f"{unresolved} left after the rules", 0.9),
                _stage("Review", "upcoming", "Anything left for a person"),
                _stage("AI check", "upcoming", "After saving"),
            ]),
        }

    offered = attention.committees()
    names = dict(offered)

    def chosen(index: int) -> tuple[str, str]:
        """(the committee field's value, the purpose field's value) for a booked row, as last sent or as staged."""
        row = rows[index]
        committee = posted.get(f"committee-{index}", str(row["committee"]))
        purpose = posted.get(f"purpose-{index}", row["purpose"] or NO_PURPOSE)
        return committee, purpose or NO_PURPOSE

    # Needs you: look-alikes together, the largest first, as the Streamlit page orders them.
    groups: dict[str, list[int]] = {}
    for index, row in enumerate(rows):
        if _needs(row):
            groups.setdefault(show.group_key(row["details"]), []).append(index)
    ordered = sorted(groups.values(), key=lambda members: -max(abs(rows[i]["amount"]) for i in members))
    cards = []
    for members in ordered:
        members = sorted(members, key=lambda i: (rows[i]["date"], i))
        for position, index in enumerate(members):
            row = rows[index]
            options, tag, why = _offer(row)
            pick = posted.get(f"pick-{index}", "")
            card = _line(row) | {
                "i": index, "tag": tag, "why": why,
                "options": [(option, attention.offer(option)) for option in options],
                "pick": pick if pick in {str(option) for option in options} else "",
                "other": posted.get(f"committee-{index}", ""),
                "purpose": posted.get(f"purpose-{index}", ""),
                "booked": final[index]["committee"] is not None,
                "group": None,
            }
            if position == 0 and len(members) > 1:
                card["group"] = {"ids": members, "count": len(members), "merchant": card["merchant"],
                                 "option": (options[0], attention.offer(options[0])) if options else None}
            cards.append(card)

    def booked(index: int) -> dict:
        row = rows[index]
        committee, purpose = chosen(index)
        extra = row["committee"] if row["committee"] not in names else None
        return _line(row) | {
            "i": index, "committee": committee, "purpose": purpose,
            "now": committee_name(final[index]["committee"]) if final[index]["committee"] is not None else "",
            "now_purpose": final[index]["purpose"] or "",
            "extra": (extra, committee_name(extra)) if extra is not None else None,
            "extra_purpose": row["purpose"] if row["purpose"] and row["purpose"] not in PURPOSES else None,
            "how": show.how_booked(row["source"], row["rule"]), "why": row["rule"],
        }

    haiku_rows = []
    for index, row in enumerate(rows):
        if _by_haiku(row):
            haiku = row["haiku"]
            haiku_rows.append(booked(index) | {
                "pick": committee_name(haiku["pick"]) if haiku["pick"] is not None else "Couldn't tell",
                "confidence": haiku["confidence"], "reason": haiku["reason"],
            })
    rule_rows = [booked(index) for index, row in enumerate(rows)
                 if not _needs(row) and not _by_haiku(row) and row["source"] in _BOOKED_BY_RULES]

    money_in = sum(row["amount"] for row in rows if row["amount"] > 0)
    money_out = sum(row["amount"] for row in rows if row["amount"] < 0)
    unbooked = sum(row["amount"] for row, settled in zip(rows, final) if settled["committee"] is None)
    totals: dict[str, float] = {}
    for row, settled in zip(rows, final):
        if settled["committee"] is not None:
            name = committee_name(settled["committee"])
            totals[name] = totals.get(name, 0.0) + row["amount"]

    left, total = counts["left"], counts["new"]
    open_count = sum(1 for card in cards if not card["booked"])
    return context | {
        "state": "review", "problems": problems, "counts": counts, "plan": planned, "threshold": THRESHOLD,
        "haiku": staged.get("haiku"), "model_on": settings.llm_enabled(),
        "cards": cards, "open_count": open_count, "haiku_rows": haiku_rows, "rule_rows": rule_rows,
        "committees": offered, "purposes": list(PURPOSES), "no_purpose": NO_PURPOSE,
        "purpose_of": {str(committee_id): COMMITTEE_PURPOSE.get(committee_id, "") for committee_id, _name in offered}
        | {str(committee_id): purpose for committee_id, purpose in COMMITTEE_PURPOSE.items()},
        "glance": {
            "money_in": show.signed_money(money_in), "money_out": show.signed_money(money_out),
            "unbooked": show.signed_money(unbooked) if unbooked else "$0.00",
            "totals": [(name, show.signed_money(value)) for name, value in sorted(totals.items(), key=lambda item: -abs(item[1]))],
        },
        "left": left, "total": total,
        "save_label": f"Save {total} · {left} go to Needs attention" if left else f"Save {total} to the books",
        "bar": bar(staged["file"], "Stage 3 of 4", [
            imported,
            _stage("Categorize", "done", f"{counts['rules_booked']} by rules · "
                   + (f"{counts['by_haiku']} by Haiku" if counts["haiku_used"] else "Haiku not used")),
            _stage("Review", "active", f"{left} need you" if left else "Ready to save", (total - left) / total, needs=bool(left)),
            _stage("AI check", "upcoming", "After saving"),
        ]),
    }
