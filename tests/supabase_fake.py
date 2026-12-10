"""
An in-memory stand-in for the supabase-py client, for testing SupabaseBackend.

The sandbox cannot reach Supabase, and must not. This fake answers the subset of
the PostgREST query builder the backend uses (`table().select/insert/update/
upsert/delete`, `eq/in_/is_`, `order`, `range`, `limit`, `maybe_single`,
`execute`) against Python lists, and it enforces the parts of the live schema
that SQLite does not, so a write that Postgres would refuse fails here too:

  * every payload must survive `json.dumps` (no `date`, numpy or NaN values);
  * migration 018/019 CHECKs on `planned_events`, `game_schedule`,
    `event_links` and `transaction_flags`;
  * `events.term_id` references `terms`;
  * `event_plan_settings.dismissed_keys` is jsonb, so it must arrive as a list,
    not as a JSON string;
  * primary keys and `on_conflict` keys are unique.

It is a test double, not a database: no joins, no transactions.
"""

from __future__ import annotations

import json
import math
from types import SimpleNamespace


class APIError(Exception):
    """What postgrest-py raises for a refused request."""


# Primary keys, and the identity column a table fills in on insert.
KEYS = {
    "events": ("event_id",),
    "event_links": ("transaction_id",),
    "event_link_rejections": ("transaction_id", "event_id"),
    "transaction_flags": ("flag_id",),
    "transaction_audit": ("audit_id",),
    "planned_events": ("planned_event_id",),
    "event_plan_settings": ("committee_id", "semester"),
    "game_schedule": ("semester", "opponent", "sport"),
    "event_ideas": ("committee_id", "season", "idea"),
    "transactions": ("transactionid",),
    "terms": ("TermID",),
}
IDENTITY = {
    "events": "event_id",
    "transaction_flags": "flag_id",
    "transaction_audit": "audit_id",
    "planned_events": "planned_event_id",
    "transactions": "transactionid",
}
UNIQUE = {"events": [("external_key",)]}
DEFAULTS = {
    "event_links": {"status": "confirmed", "linked_at": "2026-12-05T00:00:00+00:00"},
    "transaction_flags": {"kind": "committee", "status": "open"},
    "planned_events": {"estimated_cost": 0, "source": "manual"},
    "event_plan_settings": {"budget_share": 0.8},
    "event_link_rejections": {"rejected_at": "2026-12-05T00:00:00+00:00", "cleared_at": None},
}


def _check(table: str, row: dict, db: "FakeSupabase") -> None:
    def fail(message: str):
        raise APIError(f"{table}: {message}")

    if table == "planned_events":
        title = row.get("title")
        if not isinstance(title, str) or not 1 <= len(title) <= 120:
            fail("violates check constraint on title (1-120 characters)")
        if row.get("note") is not None and len(row["note"]) > 200:
            fail("violates check constraint on note (<= 200 characters)")
        if row.get("location") is not None and len(row["location"]) > 120:
            fail("violates check constraint on location")
        for column in ("estimated_cost", "fixed_cost", "per_head_cost", "expected_attendance"):
            if row.get(column) is not None and row[column] < 0:
                fail(f"violates check constraint on {column} (>= 0)")
        if row.get("estimated_cost") is None:
            fail("null value in estimated_cost")
        if row.get("source") not in ("manual", "suggested"):
            fail("violates check constraint on source")
    elif table == "events":
        term = row.get("term_id")
        if term is not None and term not in {t["TermID"] for t in db.tables.get("terms", [])}:
            fail(f"insert or update violates foreign key constraint events_term_id_fkey ({term})")
        if not row.get("title") or not row.get("event_date"):
            fail("null value in a NOT NULL column")
    elif table == "event_links":
        if row.get("status") not in ("confirmed", "inferred"):
            fail("violates check constraint on status")
        confidence = row.get("confidence")
        if confidence is not None and not 0 <= confidence <= 1:
            fail("violates check constraint on confidence")
    elif table == "transaction_flags":
        if row.get("kind") not in ("committee", "event_link"):
            fail("violates check constraint on kind")
    elif table == "event_plan_settings":
        if not 0 <= float(row.get("budget_share", 0.8)) <= 1:
            fail("violates check constraint on budget_share")
        keys = row.get("dismissed_keys")
        if keys is not None and not isinstance(keys, list):
            fail("dismissed_keys is jsonb: send a list, not a JSON string")
    elif table == "game_schedule":
        if row.get("venue") not in ("home", "away", "neutral"):
            fail("violates check constraint on venue")
        if row.get("source") not in ("ai", "manual", "seed"):
            fail("violates check constraint on source")
        if len(row.get("opponent") or "") > 60 or (row.get("note") and len(row["note"]) > 200):
            fail("violates a length check")


def _ensure_json(payload) -> None:
    def walk(value):
        if isinstance(value, float) and math.isnan(value):
            raise APIError("NaN is not valid JSON")
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    try:
        json.dumps(payload)
    except TypeError as exc:
        raise APIError(f"payload is not JSON-serialisable: {exc}") from exc
    walk(payload)


class Query:
    def __init__(self, db: "FakeSupabase", table: str):
        self.db, self.table = db, table
        self.action = "select"
        self.columns: list[str] | None = None
        self.payload = None
        self.filters: list = []
        self.orders: list[tuple[str, bool]] = []
        self.window: tuple[int, int] | None = None
        self.single = False
        self.on_conflict: str = ""
        self.ignore_duplicates = False

    # --- verbs
    def select(self, columns: str = "*"):
        self.columns = None if columns.strip() == "*" else [c.strip() for c in columns.split(",")]
        return self

    def insert(self, rows):
        _ensure_json(rows)
        self.action, self.payload = "insert", rows
        return self

    def upsert(self, rows, *, on_conflict: str = "", ignore_duplicates: bool = False, **_):
        _ensure_json(rows)
        self.action, self.payload = "upsert", rows
        self.on_conflict, self.ignore_duplicates = on_conflict, ignore_duplicates
        return self

    def update(self, values: dict):
        _ensure_json(values)
        self.action, self.payload = "update", values
        return self

    def delete(self):
        self.action = "delete"
        return self

    # --- filters and modifiers
    def eq(self, column, value):
        self.filters.append(lambda row: row.get(column) == value)
        return self

    def neq(self, column, value):
        self.filters.append(lambda row: row.get(column) != value)
        return self

    def in_(self, column, values):
        allowed = list(values)
        self.filters.append(lambda row: row.get(column) in allowed)
        return self

    def is_(self, column, value):
        assert value == "null", "the fake only supports is_(column, 'null')"
        self.filters.append(lambda row: row.get(column) is None)
        return self

    def order(self, column, *, desc: bool = False, **_):
        self.orders.append((column, desc))
        return self

    def range(self, start: int, end: int):
        self.window = (start, end)
        return self

    def limit(self, count: int):
        self.window = (0, count - 1)
        return self

    def maybe_single(self):
        self.single = True
        return self

    # --- execution
    def _matching(self) -> list[dict]:
        rows = [row for row in self.db.tables.setdefault(self.table, []) if all(f(row) for f in self.filters)]
        for column, desc in reversed(self.orders):
            # Postgres: ascending puts NULL last, descending puts it first.
            present = [r for r in rows if r.get(column) is not None]
            missing = [r for r in rows if r.get(column) is None]
            present.sort(key=lambda r: r[column], reverse=desc)
            rows = missing + present if desc else present + missing
        return rows

    def _project(self, row: dict) -> dict:
        return dict(row) if self.columns is None else {c: row.get(c) for c in self.columns}

    def execute(self):
        self.db.calls.append((self.table, self.action))
        if self.db.fail_on and (self.table, self.action) in self.db.fail_on:
            raise APIError(f"{self.table} {self.action} failed (injected)")
        handler = getattr(self, f"_do_{self.action}")
        data = handler()
        if self.single:
            if not data:
                return None  # supabase-py 2.x: maybe_single() with no row gives None
            if len(data) > 1:
                raise APIError("multiple rows returned for maybe_single")
            return SimpleNamespace(data=data[0])
        return SimpleNamespace(data=data)

    def _do_select(self):
        rows = self._matching()
        if self.window:
            rows = rows[self.window[0]: self.window[1] + 1]
        return [self._project(r) for r in rows]

    def _key(self, row: dict, columns) -> tuple:
        return tuple(row.get(c) for c in columns)

    def _store(self, row: dict) -> dict:
        table = self.db.tables.setdefault(self.table, [])
        new = {**DEFAULTS.get(self.table, {}), **row}
        identity = IDENTITY.get(self.table)
        if identity and new.get(identity) is None:
            self.db.sequence[self.table] = self.db.sequence.get(self.table, 0) + 1
            new[identity] = self.db.sequence[self.table]
        _check(self.table, new, self.db)
        for columns in [KEYS.get(self.table, ())] + UNIQUE.get(self.table, []):
            if columns and any(self._key(r, columns) == self._key(new, columns) for r in table):
                raise APIError(f"duplicate key value violates unique constraint on {self.table} {columns}")
        table.append(new)
        return new

    def _do_insert(self):
        rows = self.payload if isinstance(self.payload, list) else [self.payload]
        return [dict(self._store(row)) for row in rows]

    def _do_upsert(self):
        rows = self.payload if isinstance(self.payload, list) else [self.payload]
        if len({tuple(sorted(r)) for r in rows}) > 1:
            raise APIError("all rows of one upsert must have the same columns")
        conflict = tuple(c.strip() for c in self.on_conflict.split(",") if c.strip()) or KEYS[self.table]
        table = self.db.tables.setdefault(self.table, [])
        out = []
        for row in rows:
            existing = next((r for r in table if self._key(r, conflict) == self._key(row, conflict)), None)
            if existing is None:
                out.append(dict(self._store(row)))
            elif not self.ignore_duplicates:
                merged = {**existing, **row}
                _check(self.table, merged, self.db)
                existing.update(row)
                out.append(dict(existing))
        return out

    def _do_update(self):
        changed = []
        for row in self._matching():
            _check(self.table, {**row, **self.payload}, self.db)
            row.update(self.payload)
            changed.append(dict(row))
        return changed

    def _do_delete(self):
        doomed = self._matching()
        ids = {id(r) for r in doomed}
        self.db.tables[self.table] = [r for r in self.db.tables[self.table] if id(r) not in ids]
        return [dict(r) for r in doomed]


class FakeSupabase:
    def __init__(self, **tables: list[dict]):
        self.tables: dict[str, list[dict]] = {name: [dict(r) for r in rows] for name, rows in tables.items()}
        self.sequence: dict[str, int] = {}
        for name, column in IDENTITY.items():
            existing = [r.get(column) or 0 for r in self.tables.get(name, [])]
            self.sequence[name] = max(existing, default=0)
        self.calls: list[tuple[str, str]] = []
        self.fail_on: set[tuple[str, str]] = set()

    def table(self, name: str) -> Query:
        return Query(self, name)

    def rows(self, name: str) -> list[dict]:
        return self.tables.get(name, [])


def backend_with(fake: FakeSupabase):
    """A SupabaseBackend wired to `fake`, without touching settings or the network."""
    from ais_fmd.data.supabase_backend import SupabaseBackend

    backend = SupabaseBackend.__new__(SupabaseBackend)
    backend._admin_client = fake
    return backend
