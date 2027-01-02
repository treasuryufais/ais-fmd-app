"""
Turn a dump of live into practice data, before any of it reaches FMD Staging.

`supabase_push.py seed-staging` passes the dump's data.sql through `scramble` and
loads only the result. Real names are never written to staging, not even briefly.

What Mason asked for (2026-12-23): personal information and costs are scrambled,
"smart" enough that a coffee tab does not become $1,000 or a merch order $20.
Committee names, event names, budgets and dues prices stay real.

  people     One made-up name per person, the same one everywhere they appear
             (roster, payments, reimbursements), so paid and unpaid still add up.
  bank text  Rebuilt, never edited: a card purchase keeps its merchant, a person's
             payment keeps its direction, and the rest becomes a plain phrase.
  amounts    Each moves by up to 12%, by the same factor for one merchant, plus up
             to 2% per row. Dues keep their price. One ticket price stays one
             price. Transfers all share a factor, so they still cancel out.
  free text  Notes, reasons and messages are replaced, not searched for names.
  sign-in    The auth and storage schemas (password hashes, sessions, tokens)
             are left out altogether.

It fails closed. POLICY names every column of every public table. A table or a
column it does not name, a statement it does not recognise, or a real name or
address found in the finished text all raise `ScrambleRefused`, and nothing is
loaded. The key behind the made-up names is random for each run and kept nowhere.

Totals stay near the real ones by design. This hides who paid and what exactly was
paid; it does not hide roughly what a committee spends.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from ais_fmd.domain import plan_details  # noqa: E402
from ais_fmd.domain.details import tidy  # noqa: E402
from ais_fmd.domain.dues import extract_payer  # noqa: E402
from ais_fmd.domain.roster import (  # noqa: E402
    _best_member,
    _find_member_in_text,
    _scored_hits,
    extract_memo,
    match_key,
    members_from_rows,
    normalize_name,
)

DUES, TRANSFERS = 1, 3
SPREAD, JITTER = 0.12, 0.02


class ScrambleRefused(RuntimeError):
    """Something was not understood, or a real name was still there. Nothing is loaded."""


# --- Reading the dump --------------------------------------------------------------


@dataclass(frozen=True)
class Raw:
    """A bare SQL word or number (NULL, true, 12.50), kept exactly as written."""

    text: str


NULL = Raw("NULL")
_INSERT = re.compile(r'INSERT INTO "(\w+)"\."(\w+)" \(([^)]*)\)(?: OVERRIDING SYSTEM VALUE)? VALUES\s*')
_BARE = re.compile(r"[A-Za-z0-9_.+-]+")
_SETVAL = re.compile(r"""SELECT pg_catalog\.setval\('"(\w+)"\."\w+"', \d+, (?:true|false)\)""")
_PLAIN = re.compile(r"(?:SET |SELECT pg_catalog\.set_config\(|RESET )")


def statements(sql: str) -> list[str]:
    """Split on semicolons outside quotes, dropping comment lines and psql backslash commands."""
    out, start, i, n = [], 0, 0, len(sql)
    kept: list[str] = []
    while i < n:
        ch = sql[i]
        if ch == "'":
            i += 1
            while True:
                j = sql.find("'", i)
                if j < 0:
                    raise ScrambleRefused("The dump ends inside a quoted value.")
                if sql[j + 1:j + 2] == "'":
                    i = j + 2
                    continue
                i = j + 1
                break
            continue
        at_line_start = i == 0 or sql[i - 1] == "\n"
        if sql.startswith("--", i) or (ch == "\\" and at_line_start):
            kept.append(sql[start:i])
            end = sql.find("\n", i)
            i = start = n if end < 0 else end + 1
            continue
        if ch == ";":
            kept.append(sql[start:i])
            text = "".join(kept).strip()
            if text:
                out.append(text)
            kept, i = [], i + 1
            start = i
            continue
        i += 1
    if "".join([*kept, sql[start:]]).strip():
        raise ScrambleRefused("The dump ends in the middle of a statement.")
    return out


def rows_of(body: str, table: str) -> list[list[str | Raw]]:
    """The value tuples of one INSERT. Only plain quoted text and bare words are understood."""
    rows, i, n = [], 0, len(body)

    def skip(k: int) -> int:
        while k < n and body[k] in " \t\r\n":
            k += 1
        return k

    while True:
        i = skip(i)
        if body[i:i + 1] != "(":
            raise ScrambleRefused(f"Unexpected text where a row of {table} should start.")
        i, row = i + 1, []
        while True:
            i = skip(i)
            if body[i:i + 1] == "'":
                parts, i = [], i + 1
                while True:
                    j = body.index("'", i)
                    parts.append(body[i:j])
                    if body[j + 1:j + 2] == "'":
                        parts.append("'")
                        i = j + 2
                        continue
                    i = j + 1
                    break
                row.append("".join(parts))
            else:
                word = _BARE.match(body, i)
                if not word or body[word.end():word.end() + 1] == "'":
                    raise ScrambleRefused(f"A value in {table} is written in a way this script does not read.")
                row.append(Raw(word.group()))
                i = word.end()
            i = skip(i)
            mark = body[i:i + 1]
            i += 1
            if mark == ")":
                break
            if mark != ",":
                raise ScrambleRefused(f"A row of {table} is not separated the way this script expects.")
        rows.append(row)
        i = skip(i)
        if i >= n:
            return rows
        if body[i] != ",":
            raise ScrambleRefused(f"Unexpected text after a row of {table}.")
        i += 1


def written(value: str | Raw) -> str:
    return value.text if isinstance(value, Raw) else "'" + value.replace("'", "''") + "'"


def schema_columns(schema_sql: str) -> dict[str, dict[str, bool]]:
    """Every public table: column -> whether it is NOT NULL."""
    tables = {}
    for match in re.finditer(r'CREATE TABLE (?:IF NOT EXISTS )?"public"\."(\w+)" \((.*?)\n\);', schema_sql, re.S):
        tables[match.group(1)] = {c: "NOT NULL" in rest for c, rest in
                                  re.findall(r'^\s+"(\w+)" ([^\n]*)', match.group(2), re.M)}
    return tables


# --- What happens to each column ---------------------------------------------------

KEEP = "keep"          # not personal and not a cost
BLANK = "blank"        # emptied (NULL, or '' where the column may not be NULL)
ACTOR = "actor"        # who did it: a made-up staging address, steady per person
COST = "cost"          # an amount outside the ledger: moved by one factor per committee
TITLE = "title"        # an event or idea name: kept unless it names a member
NOTE = "note"          # free text: replaced by one plain sentence where there was any
PLAN_KEY = "plan key"  # a suggestion's key and what is stored after it: the owner's name comes off, then as a title
BUILT = "built"        # made by the table's own function below
DROP_ROWS = "drop"     # the table is left empty

NOTE_TEXT = "Practice text. The real note is not copied to staging."


def _keep(*names: str) -> dict[str, str]:
    return {name: KEEP for name in names}


POLICY: dict[str, dict[str, str] | str] = {
    "committees": _keep("CommitteeID", "Committee_Name", "Committee_Type"),
    "terms": {**_keep("TermID", "Semester", "start_date", "end_date", "locked", "locked_at", "dues_rates",
                      "dues_rates_verified", "sponsorship_goal", "dues_early_price", "dues_late_price",
                      "dues_increase_date", "dues_late_cutoff"), "locked_by": ACTOR},
    "committeebudgets": _keep("committeebudgetid", "termid", "committeeid", "budget_amount"),
    "budget_buffers": {**_keep("termid", "committeeid", "buffer_percent", "buffer_amount", "updated_at"),
                       "updated_by": ACTOR},
    # Officer Access: who can sign in to staging, and as what. Kept, or nobody could.
    # Only the Treasurer's Settings page shows it.
    "profiles": _keep("email", "display_name", "role", "committee_id", "created_at", "created_by"),
    "members": {**_keep("member_id", "term_id", "claims_paid", "committee_id", "uploaded_at"),
                "full_name": BUILT, "match_key": BUILT, "alt_keys": BLANK, "preferred_name": BLANK,
                "email": BUILT, "ufid": BLANK, "notes": BLANK, "source_file": BLANK, "uploaded_by": ACTOR},
    "transactions": {**_keep("transactionid", "transaction_date", "budget_category", "purpose", "account",
                             "created_at"),
                     "amount": BUILT, "details": BUILT, "source_file": BUILT, "natural_key": BUILT,
                     "sponsor_name": BUILT},
    "uploaded_files": {**_keep("id", "uploaded_at", "row_count"), "file_name": BUILT, "uploaded_by": ACTOR},
    "transaction_audit": {**_keep("audit_id", "transaction_id", "action", "field", "changed_at"),
                          "old_value": BUILT, "new_value": BUILT, "actor": ACTOR},
    "transaction_flags": {**_keep("flag_id", "transaction_id", "booked_to_committee_id", "status", "flagged_at",
                                  "resolved_at", "kind", "event_id"),
                          "flagged_by": ACTOR, "note": NOTE, "resolved_by": ACTOR, "resolution_note": NOTE},
    "spend_reviews": {**_keep("review_id", "transaction_id", "booked_committee_id", "verdict",
                              "suggested_committee_id", "confidence", "status", "run_id", "model",
                              "prompt_version", "reviewed_at", "resolved_at"),
                      "reason": NOTE, "message_to_vp": NOTE, "resolved_by": ACTOR, "resolution_note": NOTE},
    "llm_runs": {**_keep("run_id", "purpose", "model", "status", "started_at", "finished_at", "rows_planned",
                         "calls_planned", "calls_made", "input_tokens", "output_tokens", "cache_read_tokens",
                         "cache_write_tokens", "reserved_usd", "cost_usd"),
                 "started_by": ACTOR, "error": BLANK},
    "events": {**_keep("event_id", "term_id", "event_date", "start_time", "end_time", "audience", "status",
                       "committee_id", "attendance", "attendance_source", "source", "synced_at"),
               "external_key": TITLE, "title": TITLE, "location": BLANK, "owner": BLANK, "description": BLANK,
               "calendar_id": BLANK, "synced_by": ACTOR},
    "event_links": {**_keep("transaction_id", "event_id", "linked_at", "status", "confidence", "confirmed_at"),
                    "linked_by": ACTOR, "reason": NOTE, "confirmed_by": ACTOR},
    "event_link_rejections": {**_keep("transaction_id", "event_id", "rejected_at", "cleared_at"),
                              "rejected_by": ACTOR, "reason": NOTE, "cleared_by": ACTOR},
    "event_ideas": {**_keep("committee_id", "season", "done", "source"), "idea": TITLE},
    "event_plan_settings": {**_keep("committee_id", "semester", "budget_share", "dismissed_keys", "updated_at"),
                            "updated_by": ACTOR},
    "game_schedule": {**_keep("semester", "game_date", "opponent", "venue", "sport", "source", "fetched_at"),
                      "note": BLANK, "updated_by": ACTOR},
    "planned_events": {**_keep("planned_event_id", "committee_id", "semester", "event_date", "kind",
                               "expected_attendance", "updated_at", "start_time", "end_time", "source"),
                       "title": TITLE, "suggestion_key": PLAN_KEY, "estimated_cost": COST, "fixed_cost": COST,
                       "per_head_cost": COST, "note": BLANK, "location": BLANK, "updated_by": ACTOR},
    "budget_requests": {**_keep("request_id", "committee_id", "semester", "requested_at"),
                        "amount": COST, "reason": NOTE, "requested_by": ACTOR},
    "committee_plan_lines": {**_keep("line_id", "committee_id", "semester", "purpose", "updated_at"),
                             "amount": COST, "note": BLANK, "updated_by": ACTOR},
    # Copies of bank text under another name, or real balances: nothing on staging needs them.
    "stagingtransactions": DROP_ROWS,
    "labeled_examples": DROP_ROWS,
    "merchants": DROP_ROWS,
    "statement_balances": DROP_ROWS,
}
AUDIT_VALUES_KEPT = {"budget_category", "purpose"}

# --- Made-up people ----------------------------------------------------------------

FIRST = """Adele Alton Anika Arlo Astrid Baxter Beatrix Birgit Bram Calla Cedric Clio Conrad Cosima Dalia Darius
Delphine Desmond Edith Elio Enid Ezra Farah Felix Flora Gideon Greta Gustav Hattie Hollis Ingrid Ivo Jasper Joan
Jorah Kaia Kendrick Lars Leona Linus Lottie Magnus Maren Mateus Mirela Nadia Nestor Odette Orson Petra Quentin
Ramona Reuben Rosalind Saskia Silas Soren Tabitha Thaddeus Ursula Vera Viggo Willa Xavier Yara Yusuf Zelda""".split()
LAST = """Abernathy Alcott Ashdown Barlowe Bexley Birchall Blackwood Bramwell Calder Carrow Chatham Colfax Cranmer
Dashwood Denholm Draycott Eastlake Ellery Fairbairn Farrow Fenwick Garrick Glenister Goodwin Hadley Harcourt
Hawthorne Heathcote Holloway Inglewood Jessop Kestrel Kingsley Lanford Larkin Lindqvist Lockhart Marchetti Marlowe
Merriweather Montrose Northcote Oakden Ormsby Pemberton Penhale Pickering Quill Radcliffe Ravenel Rookwood
Sedgwick Sinclair Stanhope Tarrant Thackeray Thornbury Underhill Vance Wainwright Westcott Whitlock Winslow
Yardley""".split()

_ZELLE_TO = re.compile(r"zelle\s+to\s+(.+?)\s+(?:on\s+\d{1,2}/\d{1,2}|ref\s*#)", re.I)
_CARD = re.compile(r"^(PURCHASE RETURN|RECURRING PAYMENT|PURCHASE)\s+AUTHORIZED ON\s+(\d{2}/\d{2})\b", re.I)
_CLUB = {"uf ais", "ais", "uf ais fmd"}
# Bank phrases that name nobody. Only the phrase is kept; whatever followed it is not.
PHRASES = ("MOBILE DEPOSIT", "EDEPOSIT", "ONLINE TRANSFER", "INSTANT PMT", "ATM WITHDRAWAL", "INTEREST PAYMENT",
           "MONTHLY SERVICE FEE", "OVERDRAFT FEE", "VENMO CASHOUT", "VENMO", "STRIPE", "PAYPAL", "ATM")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _text(value: str | Raw) -> str:
    return "" if isinstance(value, Raw) else value


@dataclass
class Scrambler:
    key: bytes
    real: set[str] = field(default_factory=set)             # normalised real names, two words or more
    members: list = field(default_factory=list)
    merchants: list[str] = field(default_factory=list)      # seen on card purchases, longest first
    people: dict[str, str] = field(default_factory=dict)    # normalised real name -> made-up name
    taken: set[str] = field(default_factory=set)

    def _number(self, *parts: object) -> int:
        joined = "\x1f".join(str(p) for p in parts).encode()
        return int.from_bytes(hmac.new(self.key, joined, hashlib.sha256).digest()[:8], "big")

    def _factor(self, spread: float, *parts: object) -> Decimal:
        """A steady factor within the spread, and never so close to 1 that the amount is the real one."""
        n = self._number(*parts)
        size = spread * (0.25 + 0.75 * ((n >> 1) % 10_000) / 9_999)
        return Decimal(str(round(1 + (size if n & 1 else -size), 6)))

    def person(self, real_name: str) -> str:
        """The made-up name for a real one. Two words, unique, and nobody real."""
        who = normalize_name(real_name) or real_name.strip().lower()
        if who not in self.people:
            for attempt in range(10_000):
                n = self._number("person", who, attempt)
                name = f"{FIRST[n % len(FIRST)]} {LAST[(n >> 16) % len(LAST)]}"
                if name not in self.taken and normalize_name(name) not in self.real:
                    break
            else:
                raise ScrambleRefused("Ran out of made-up names. Add more to FIRST and LAST.")
            self.taken.add(name)
            self.people[who] = name
        return self.people[who]

    def names_someone(self, text: str) -> bool:
        tokens = set(normalize_name(text).split())
        return len(tokens) > 1 and any(set(name.split()) <= tokens for name in self.real)

    def actor(self, value: str) -> str:
        return f"officer{self._number('actor', value.lower()) % 9000 + 1000}@example.com"

    def file_name(self, value: str) -> str:
        return f"statement-{self._number('file', value) % 900000 + 100000}.csv"

    # --- One transaction -------------------------------------------------------------

    def merchant(self, details: str) -> str:
        name = tidy(details).removeprefix("Refund: ").removesuffix(" (recurring)")
        name = " ".join(re.sub(r"\S*\d{3,}\S*|[^\w\s&'.-]", " ", name).split())
        return "" if not name or self.names_someone(name) else name

    def ledger_text(self, row: dict[str, str | Raw]) -> tuple[str, tuple, bool]:
        """(the new bank text, what its amount's factor hangs on, whether rows may differ a little)"""
        raw = " ".join(_text(row["details"]).split())
        amount = Decimal(row["amount"].text) if row["amount"] != NULL else Decimal(0)
        incoming = amount > 0
        purpose = _text(row["purpose"]) or "Payment"
        category = getattr(row["budget_category"], "text", "")

        card = _CARD.match(raw)
        if card:
            merchant = self.merchant(raw) or "Local vendor"
            return (f"{card.group(1).upper()} AUTHORIZED ON {card.group(2)} {merchant.upper()} CARD 0000",
                    ("merchant", merchant.lower()), True)

        piped = [p.strip() for p in raw.split("|")] if raw.count("|") >= 2 else []
        others = [p for p in piped[2:] if p and p.lower() not in _CLUB]
        zelle_to = _ZELLE_TO.search(raw)
        name = (others[0] if others else "") or (zelle_to.group(1) if zelle_to else "") or extract_payer(raw) or ""
        # The roster decides whose payment it is, in the Dues page's order (`roster.match_payments`): the memo
        # first, because a parent pays and the memo names the member, then the payer. A memo naming several
        # members is credited to nobody there, so it goes to a payer who is on no roster here.
        hits = _scored_hits(extract_memo(raw), self.members)
        member = _best_member(hits)
        if member is None and len(hits) > 1:
            name = "Paid Jointly"
        elif member is None:
            member = _find_member_in_text(name, self.members)
        real = member.full_name if member else name
        if real and real.lower() not in _CLUB:
            fake = self.person(member.match_key if member else real)
            when = _text(row["transaction_date"])[5:10].replace("-", "/")
            if piped or _text(row["account"]).lower() == "venmo":
                sides = f"{fake} | UF AIS" if incoming else f"UF AIS | {fake}"
                text = f"{self._number('txn', row['transactionid'].text) % 10**10:010d} | {purpose} | {sides}"
            else:
                text = f"ZELLE {'FROM' if incoming else 'TO'} {fake.upper()} ON {when} REF # PRACTICE"
            # One price charged to many people stays one price; what one person is paid back moves with them.
            return (text, ("price", category, str(amount)), False) if incoming else (text, ("person", fake), True)

        upper = f" {raw.upper()} "
        for merchant in self.merchants:
            if f" {merchant.upper()} " in upper:
                return merchant.upper(), ("merchant", merchant.lower()), True
        for phrase in PHRASES:
            if raw.upper().startswith(phrase):
                return phrase, ("phrase", phrase, category), True
        return f"{purpose} ({'money in' if incoming else 'money out'})", ("other", purpose), True

    def ledger_amount(self, row: dict[str, str | Raw], hangs_on: tuple, jitter: bool) -> Raw:
        if row["amount"] == NULL:
            return NULL
        amount = Decimal(row["amount"].text)
        category = getattr(row["budget_category"], "text", "")
        if amount == 0 or (category == str(DUES) and amount > 0):
            return row["amount"]                 # the price list is public, and paid or unpaid is read from it
        if category == str(TRANSFERS):
            hangs_on, jitter = ("transfers",), False
        return self.moved(amount, hangs_on, row["transactionid"].text if jitter else None)

    def moved(self, amount: Decimal, hangs_on: tuple, row_id: str | None) -> Raw:
        new = amount * self._factor(SPREAD, "amount", *hangs_on)
        if row_id is not None:
            new *= self._factor(JITTER, "row", row_id)
        # A round figure stays round: a $600 deposit does not become $571.38.
        step = Decimal("0.01") if amount % 1 else Decimal(5) if abs(amount) >= 100 and amount % 5 == 0 else Decimal(1)
        new = (new / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step
        return Raw(f"{new or amount:.2f}")

    # --- Whole tables ------------------------------------------------------------------

    def built(self, table: str, row: dict[str, str | Raw]) -> dict[str, str | Raw]:
        if table == "members":
            fake = self.person(_text(row["match_key"]) or _text(row["full_name"]))
            return {"full_name": fake, "match_key": match_key(fake),
                    "email": NULL if row["email"] == NULL else fake.lower().replace(" ", ".") + "@example.com"}
        if table == "transactions":
            text, hangs_on, jitter = self.ledger_text(row)
            return {"details": NULL if row["details"] == NULL else text,
                    "amount": self.ledger_amount(row, hangs_on, jitter),
                    "source_file": NULL if row["source_file"] == NULL else self.file_name(_text(row["source_file"])),
                    # Unique in the table, and made from the row's number so nothing real can be tested against it.
                    "natural_key": NULL if row["natural_key"] == NULL else hashlib.sha1(
                        self.key + row["transactionid"].text.encode()).hexdigest(),
                    "sponsor_name": NULL if not _text(row["sponsor_name"]) else
                    f"Sponsor {self._number('sponsor', _text(row['sponsor_name']).lower()) % 900 + 100}"}
        if table == "uploaded_files":
            return {"file_name": self.file_name(_text(row["file_name"]))}
        if table == "transaction_audit":
            kept = _text(row["field"]) in AUDIT_VALUES_KEPT
            return {c: row[c] if kept else NULL for c in ("old_value", "new_value")}
        raise ScrambleRefused(f"No rule builds {table}.")

    def row(self, table: str, row: dict[str, str | Raw], not_null: dict[str, bool]) -> list[str | Raw]:
        policy = POLICY[table]
        built = self.built(table, row) if BUILT in policy.values() else {}
        out = []
        for column, value in row.items():
            what = policy[column]
            if what == BUILT:
                value = built[column]
            elif what == BLANK:
                value = "" if not_null.get(column) else NULL
            elif value == NULL or what == KEEP:
                pass
            elif what == ACTOR:
                value = self.actor(_text(value))
            elif what == NOTE:
                value = NOTE_TEXT if _text(value) else value
            elif what == COST:
                value = self.moved(Decimal(value.text), ("plan", getattr(row["committee_id"], "text", "")), None)
            elif what in (TITLE, PLAN_KEY):
                if what == PLAN_KEY:
                    value = plan_details.without_owner(_text(value)) or NULL
                if self.names_someone(_text(value)):
                    value = f"Event {self._number('title', _text(value)) % 9000 + 1000}"
            out.append(value)
        return out


# --- The whole dump ------------------------------------------------------------------


def check_policy(tables: dict[str, dict[str, bool]]) -> None:
    """Every column of every public table has a decision, or nothing is copied."""
    missing = sorted(set(tables) - set(POLICY))
    if missing:
        raise ScrambleRefused(f"No decision about table(s) {', '.join(missing)}. Add them to POLICY in {Path(__file__).name}.")
    for table, columns in tables.items():
        if POLICY[table] != DROP_ROWS and set(columns) - set(POLICY[table]):
            raise ScrambleRefused(f"No decision about {table}: {', '.join(sorted(set(columns) - set(POLICY[table])))}. "
                                  f"Add them to POLICY in {Path(__file__).name}.")


def scramble(data_sql: str, schema_sql: str, key: bytes) -> tuple[str, Counter]:
    """The dump's data as practice data, and how many rows each table got."""
    tables = schema_columns(schema_sql)
    if "transactions" not in tables:
        raise ScrambleRefused("The schema has no public.transactions table. This is not a dump of the app's database.")
    check_policy(tables)

    plan: list[tuple[str, object]] = []
    data: dict[str, list[dict[str, str | Raw]]] = {}
    for statement in statements(data_sql):
        insert = _INSERT.match(statement)
        setval = _SETVAL.fullmatch(statement)
        if insert:
            schema, table = insert.group(1), insert.group(2)
            if schema != "public":
                continue                             # sign-in and storage: never copied
            if table not in tables:
                raise ScrambleRefused(f"The data has a table the schema does not: {table}.")
            if POLICY[table] == DROP_ROWS:
                continue
            columns = re.findall(r'"(\w+)"', insert.group(3))
            if set(columns) - set(POLICY[table]):
                raise ScrambleRefused(f"No decision about {table}: {', '.join(sorted(set(columns) - set(POLICY[table])))}.")
            rows = rows_of(statement[insert.end():], table)
            if any(len(r) != len(columns) for r in rows):
                raise ScrambleRefused(f"A row of {table} does not have the {len(columns)} values its statement names.")
            found = [dict(zip(columns, r)) for r in rows]
            data.setdefault(table, []).extend(found)
            plan.append((insert.group(0).rstrip(), (table, found)))
        elif setval:
            if setval.group(1) == "public":
                plan.append((statement, None))
        elif _PLAIN.match(statement):
            plan.append((statement, None))
        else:
            raise ScrambleRefused(f"A statement this script does not read: {statement[:40].splitlines()[0]}...")
    if not data.get("transactions"):
        raise ScrambleRefused("The dump has no transactions.")

    s = Scrambler(key)
    roster = [{c: _text(v) for c, v in row.items() if c != "claims_paid"} for row in data.get("members", [])]
    s.members = members_from_rows(pd.DataFrame(roster)) if roster else []
    details = [" ".join(_text(row["details"]).split()) for row in data["transactions"]]
    known = [text for m in s.members for text in (m.full_name, m.preferred_name, *m.alt_keys)]
    for text in details:
        if not _CARD.match(text):
            zelle_to = _ZELLE_TO.search(text)
            known += [extract_payer(text) or "", zelle_to.group(1) if zelle_to else ""]
            if text.count("|") >= 3:
                known.append(text.split("|")[3])
    s.real = {name for name in map(normalize_name, known) if len(name.split()) > 1}
    found_merchants = {s.merchant(text) for text in details if _CARD.match(text) and "*" not in text}
    s.merchants = sorted((m for m in found_merchants if len(m) >= 4), key=lambda m: (-len(m), m))

    counts: Counter = Counter()
    lines = []
    for text, rows in plan:
        if rows is None:
            lines.append(text + ";")
            continue
        table, found = rows
        done = [s.row(table, row, tables[table]) for row in found]
        if table != "profiles":
            verify(table, done, s)
        counts[table] += len(done)
        lines.append(text + "\n" + ",\n".join("\t(" + ", ".join(map(written, r)) + ")" for r in done) + ";")
    return "\n\n".join(lines) + "\n", counts


def verify(table: str, rows: list[list[str | Raw]], s: Scrambler) -> None:
    """A second look at the finished rows, not trusting how they were made. Says where, never what."""
    for row in rows:
        for value in row:
            if isinstance(value, Raw) or not value:
                continue
            if any(not address.endswith("@example.com") for address in _EMAIL.findall(value)):
                raise ScrambleRefused(f"A real email address was still in {table} after scrambling.")
            if s.names_someone(value):
                raise ScrambleRefused(f"A real name was still in {table} after scrambling.")
