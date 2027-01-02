"""
scripts/prod/scramble_staging.py: live's data becomes practice data before it reaches staging.

Everyone here is made up. What must hold:

  * no name, address or note from the dump is in what is loaded, and sign-in tables are left out;
  * the same person is the same made-up person everywhere, so paid and unpaid still add up;
  * a coffee stays a coffee and a deposit a deposit; dues keep their price; transfers cancel;
  * anything not understood, or not decided on, refuses the whole copy.
"""

from __future__ import annotations

import re
import sys
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts" / "prod"))
import scramble_staging as sc  # noqa: E402

from ais_fmd.domain import roster  # noqa: E402

KEY = b"k" * 32
SCHEMA = '''
CREATE TABLE IF NOT EXISTS "public"."transactions" (
    "transactionid" integer NOT NULL,
    "transaction_date" "date" NOT NULL,
    "amount" numeric(12,2),
    "details" "text",
    "budget_category" integer,
    "purpose" "text",
    "account" "text",
    "source_file" "text",
    "natural_key" "text",
    "created_at" timestamp with time zone,
    "sponsor_name" "text"
);

CREATE TABLE IF NOT EXISTS "public"."members" (
    "member_id" integer NOT NULL,
    "term_id" "text" NOT NULL,
    "full_name" "text" NOT NULL,
    "match_key" "text" NOT NULL,
    "alt_keys" "text",
    "preferred_name" "text",
    "claims_paid" boolean,
    "email" "text",
    "ufid" "text",
    "notes" "text" NOT NULL
);

CREATE TABLE IF NOT EXISTS "public"."transaction_flags" (
    "flag_id" integer NOT NULL,
    "transaction_id" integer,
    "flagged_by" "text",
    "note" "text",
    "status" "text"
);

CREATE TABLE IF NOT EXISTS "public"."stagingtransactions" (
    "details" "text"
);
'''
ROWS = [
    # id, date, amount, details, committee, purpose, account
    (1, "2026-09-01", "85.00", "ZELLE FROM TESSA QUIMBY ON 09/01 REF # AB12 DUES", 1, "Dues", "Wells Fargo"),
    (2, "2026-09-02", "85.00", "ZELLE FROM MARGO QUIMBY ON 09/02 REF # AB13 WENDELL QUIMBY DUES", 1, "Dues", "Wells Fargo"),
    (3, "2026-09-03", "-6.45", "PURCHASE AUTHORIZED ON 09/03 CORNER COFFEE GAINESVILLE FL S386230123456 CARD 4417", 5, "Food & Drink", "Wells Fargo"),
    (4, "2026-09-10", "-7.10", "PURCHASE AUTHORIZED ON 09/10 CORNER COFFEE GAINESVILLE FL S386230123999 CARD 4417", 5, "Food & Drink", "Wells Fargo"),
    (5, "2026-09-11", "-600.00", "ZELLE TO TESSA QUIMBY ON 09/11 REF # AB14 VENUE; it''s paid", 18, "Formal", "Wells Fargo"),
    (6, "2026-09-12", "40.00", "3000132 | formal ticket | Orla Fennimore | UF AIS", 18, "Formal", "Venmo"),
    (7, "2026-09-12", "40.00", "3000133 | formal ticket | Wendell Quimby | UF AIS", 18, "Formal", "Venmo"),
    (8, "2026-09-13", "-500.00", "VENMO CASHOUT 88112233", 3, "Transfers", "Venmo"),
    (9, "2026-09-13", "500.00", "VENMO CASHOUT 88112233", 3, "Transfers", "Wells Fargo"),
    (10, "2026-09-14", "-20.00", "gas money for orla, ask her roommate", 5, "Misc.", "Venmo"),
    (11, "2026-09-15", "-31.00", "corner coffee catering\nsecond line -- with a dash", 5, "Food & Drink", "Venmo"),
]


def value(v):
    return str(v) if isinstance(v, int) else "NULL" if v is None else f"'{v}'"


def dump(rows=ROWS, extra=""):
    lines = ",\n".join(f"\t({i}, '{d}', {a}, '{t}', {c}, '{p}', '{acc}', 'Checking (8).csv', 'real-key-{i}', "
                       f"'2026-10-19 20:00:00+00', NULL)" for i, d, a, t, c, p, acc in rows)
    return f'''SET session_replication_role = replica;

--
-- PostgreSQL database dump; with a semicolon and an it's in a comment
--

\\restrict abc

SELECT pg_catalog.set_config('search_path', '', false);

INSERT INTO "auth"."users" ("id", "email", "encrypted_password") VALUES
\t('1', 'tessa.quimby@school.test', 'hash;with a semicolon');

INSERT INTO "public"."members" ("member_id", "term_id", "full_name", "match_key", "alt_keys", "preferred_name", "claims_paid", "email", "ufid", "notes") VALUES
\t(1, 'FA26', 'Tessa Quimby', 'quimby tessa', 'quimby tess', 'Tess', true, 'tessa.quimby@school.test', '12345678', 'rides with Orla'),
\t(2, 'FA26', 'Wendell Quimby', 'quimby wendell', '', NULL, false, NULL, NULL, '');

INSERT INTO "public"."transactions" ("transactionid", "transaction_date", "amount", "details", "budget_category", "purpose", "account", "source_file", "natural_key", "created_at", "sponsor_name") VALUES
{lines};

INSERT INTO "public"."transaction_flags" ("flag_id", "transaction_id", "flagged_by", "note", "status") VALUES
\t(1, 3, 'wendell@school.test', 'this was Orla''s coffee', 'open'),
\t(2, 4, NULL, NULL, 'resolved');

INSERT INTO "public"."stagingtransactions" ("details") VALUES
\t('ZELLE FROM TESSA QUIMBY ON 09/01');
{extra}
SELECT pg_catalog.setval('"auth"."refresh_tokens_id_seq"', 99, true);

SELECT pg_catalog.setval('"public"."transactions_transactionid_seq"', 11, true);

RESET ALL;
'''


def table(sql, name):
    for statement in sc.statements(sql):
        insert = sc._INSERT.match(statement)
        if insert and insert.group(2) == name:
            columns = re.findall(r'"(\w+)"', insert.group(3))
            return [dict(zip(columns, row)) for row in sc.rows_of(statement[insert.end():], name)]
    return []


@pytest.fixture(scope="module")
def done():
    return sc.scramble(dump(), SCHEMA, KEY)[0]


@pytest.fixture(scope="module")
def ledger(done):
    return {int(r["transactionid"].text): r for r in table(done, "transactions")}


def amount(row):
    return Decimal(row["amount"].text)


def test_nothing_personal_is_left(done):
    low = done.lower()
    for real in ("quimby", "tessa", "wendell", "margo", "orla", "fennimore", "school.test", "12345678", "ab12",
                 "4417", "88112233", "roommate", "checking (8)", "real-key", "hash;with"):
        assert real not in low, real


def test_sign_in_tables_and_old_copies_are_left_out(done):
    assert '"auth"' not in done
    assert "stagingtransactions" not in done
    assert '"public"."transactions_transactionid_seq"' in done


def test_a_person_is_the_same_person_everywhere(done, ledger):
    tessa, wendell = (r["full_name"] for r in table(done, "members"))
    assert tessa != wendell
    assert tessa.upper() in ledger[1]["details"]          # paid dues
    assert tessa.upper() in ledger[5]["details"]          # was paid back
    assert wendell in ledger[7]["details"]                # bought a ticket on Venmo


def test_paid_and_unpaid_come_out_the_same(done, ledger):
    """A parent paid for Wendell, and the memo said so. He must still read as paid."""
    rows = [{c: sc._text(v) for c, v in r.items() if c != "claims_paid"} for r in table(done, "members")]
    dues = pd.DataFrame([{"transaction_date": ledger[i]["transaction_date"], "amount": float(amount(ledger[i])),
                          "details": ledger[i]["details"]} for i in (1, 2)])
    found = roster.reconcile(dues, roster.members_from_rows(pd.DataFrame(rows)))
    assert [m.member.full_name for m in found.matches] == [r["full_name"] for r in rows]


def test_amounts_move_a_little_and_never_change_size(ledger):
    for i, _, real, *_ in ROWS:
        real, now = Decimal(real), amount(ledger[i])
        assert (now > 0) == (real > 0)
        assert abs(now - real) <= abs(real) * Decimal("0.16") + 1, i
    assert amount(ledger[3]) != Decimal("-6.45")
    assert amount(ledger[5]) % 5 == 0 and amount(ledger[5]) != -600     # a round deposit stays round


def test_dues_one_price_and_transfers_hold(ledger):
    assert amount(ledger[1]) == amount(ledger[2]) == 85
    assert amount(ledger[6]) == amount(ledger[7])                       # one ticket price stays one price
    assert amount(ledger[8]) + amount(ledger[9]) == 0


def test_bank_text_is_rebuilt_in_the_banks_shape(ledger):
    assert ledger[3]["details"] == "PURCHASE AUTHORIZED ON 09/03 CORNER COFFEE CARD 0000"
    assert ledger[8]["details"] == "VENMO CASHOUT"
    assert ledger[10]["details"] == "Misc. (money out)"                 # free text: gone, whoever it named
    assert ledger[11]["details"] == "CORNER COFFEE"                     # a merchant seen on the card is kept


def test_notes_are_replaced_only_where_there_was_one(done):
    first, second = table(done, "transaction_flags")
    assert first["note"] == sc.NOTE_TEXT and first["flagged_by"].endswith("@example.com")
    assert second["note"] == second["flagged_by"] == sc.NULL
    assert table(done, "members")[0]["notes"] == ""                     # NOT NULL, so emptied and not NULL


def test_another_run_makes_other_people():
    again = table(sc.scramble(dump(), SCHEMA, b"z" * 32)[0], "members")
    assert again != table(sc.scramble(dump(), SCHEMA, KEY)[0], "members")


@pytest.mark.parametrize("schema, data, said", [
    (SCHEMA.replace('"sponsor_name" "text"', '"sponsor_name" "text",\n    "phone" "text"'), dump(), "transactions: phone"),
    (SCHEMA + 'CREATE TABLE IF NOT EXISTS "public"."diaries" (\n    "entry" "text"\n);\n', dump(), "diaries"),
    (SCHEMA, dump(extra='COPY "public"."members" ("full_name") FROM stdin;'), "does not read"),
    (SCHEMA, dump(extra='DELETE FROM "public"."members";'), "does not read"),
    (SCHEMA, dump(rows=[]).replace("VALUES\n;", "VALUES\n\t(E'x');", 1), "written in a way"),
    ("", dump(), "not a dump"),
])
def test_anything_not_understood_refuses_the_copy(schema, data, said):
    with pytest.raises(sc.ScrambleRefused, match=said):
        sc.scramble(data, schema, KEY)


@pytest.mark.parametrize("leak", ["thanks Tessa Quimby", "write to tessa@school.test"])
def test_the_last_look_catches_a_real_name_or_address(monkeypatch, leak):
    """Even if a rule were wrong: here the note rule is broken on purpose."""
    monkeypatch.setattr(sc, "NOTE_TEXT", leak)
    with pytest.raises(sc.ScrambleRefused, match="still in transaction_flags") as refused:
        sc.scramble(dump(), SCHEMA, KEY)
    assert "essa" not in str(refused.value)                             # the message says where, never what


def test_every_column_the_repository_creates_has_a_decision():
    """A new migration with a new column must say what happens to it, or seed-staging stops."""
    for path in sorted((REPO / "supabase" / "migrations").glob("*.sql")):
        sql = re.sub(r"--[^\n]*", "", path.read_text())
        for name, body in re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(?:public\.)?(\w+)\s*\((.*?)\n\);", sql, re.S | re.I):
            policy = sc.POLICY[name]
            columns = re.findall(r"^\s+([a-z_]+)\s+(?:text|integer|bigint|bigserial|serial|numeric|date|timestamptz|boolean|jsonb|double)",
                                 body, re.M | re.I)
            assert policy == sc.DROP_ROWS or set(columns) <= set(policy), (path.name, name, set(columns) - set(policy))


def test_a_planned_events_owner_is_not_copied_but_its_plan_is():
    from ais_fmd.domain import plan_details
    made = sc.Scrambler(KEY)
    stored = plan_details.pack("5|GBM", [{"name": "Pizza", "each": 15, "count": 10}], {"owner": "Zelda", "stage": "final"})
    columns = {c: "" for c in sc.POLICY["planned_events"]} | {
        "suggestion_key": stored, "title": "GBM", "committee_id": sc.Raw("5"),
        **{c: sc.NULL for c in ("estimated_cost", "fixed_cost", "per_head_cost")}}
    row = dict(zip(columns, made.row("planned_events", columns, {})))
    assert "Zelda" not in row["suggestion_key"]
    rest, details = plan_details.unpack(row["suggestion_key"])
    assert details["stage"] == "final" and rest.startswith("5|GBM") and "Pizza" in rest
    empty = dict(zip(columns, made.row("planned_events", columns | {"suggestion_key": sc.NULL}, {})))
    assert empty["suggestion_key"] == sc.NULL
