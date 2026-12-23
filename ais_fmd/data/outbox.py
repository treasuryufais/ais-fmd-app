"""
Saves that happen in the background (2026-12-23).

A click used to wait for the database, then for every table to be read again.
Now a save the app can predict (confirm this charge, close that flag, add this
event) is shown at once and written afterwards, in order, by one worker thread.

How it stays truthful:

  * Each save carries a `patch` per table it changes: a function that makes the
    same change to the table already in memory. `apply` lays those patches over
    a table read before the save landed; a table read afterwards already has
    the change and gets no patch.
  * A save that fails (a closed term, no permission, no network) loses its
    patches, so what was on screen goes back, and the person who made it is
    told what and why, with "Try again" (`ui/saves.py`).
  * Anything that is NOT predictable (importing a statement, closing a term)
    still writes while the person waits, after `drain` lets queued saves finish.

Only in a running app: scripts and the headless page tests have no session to
report a late failure to, so there `enabled()` is False and saves happen inline.
"""

from __future__ import annotations

import itertools
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from .backend import UpdateResult

PENDING, DONE, FAILED = "pending", "done", "failed"
# Patches outlive every cached read (5 minutes at most) and then go.
KEEP_SECONDS = 900.0

_lock = threading.RLock()
_ops: list["Op"] = []
_ids = itertools.count(1)
_temp_ids = itertools.count(1)
_resolved: dict[int, int] = {}   # temporary row id -> the id the database gave it
_changes = 0                     # bumped whenever what `apply` would return changes
_pool: ThreadPoolExecutor | None = None
_force: bool | None = None       # tests switch the background on without a running app


@dataclass
class Op:
    label: str                                   # "confirming 3 charges", for the message if it fails
    run: Callable[[], UpdateResult]
    patches: dict[str, Callable[..., Any]]       # table -> (value, *args it was read with) -> value
    session: str | None
    on_done: Callable[["Op"], None] | None = None
    id: int = field(default_factory=lambda: next(_ids))
    state: str = PENDING
    error: str | None = None
    finished_at: float | None = None


def enabled() -> bool:
    if _force is not None:
        return _force
    try:
        from streamlit.runtime import Runtime, get_instance

        # The page tests stand a mock in for the runtime; only the real one counts.
        return type(get_instance()) is Runtime and session_id() is not None
    except Exception:  # noqa: BLE001 - no Streamlit running
        return False


def session_id() -> str | None:
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx

        context = get_script_run_ctx()
        return context.session_id if context else None
    except Exception:  # noqa: BLE001
        return None


def changes() -> int:
    return _changes


def temporary_id() -> int:
    """An id for a row the database hasn't numbered yet. Negative, so it can't meet a real one."""
    return -next(_temp_ids)


def real_id(row_id: int) -> int:
    """The database's id for a row first shown under a temporary one."""
    return _resolved.get(int(row_id), int(row_id))


def first_id(row_id: int) -> int:
    """The id a row was first shown under, so a redraw can tell it is the same one."""
    return next((t for t, real in _resolved.items() if real == int(row_id)), int(row_id))


def resolved(temporary: int, real: int) -> None:
    with _lock:
        _resolved[int(temporary)] = int(real)


def submit(label: str, run: Callable[[], UpdateResult], patches: dict[str, Callable[..., Any]],
           on_done: Callable[[Op], None] | None = None) -> Op:
    global _changes
    op = Op(label, run, patches, session_id(), on_done)
    with _lock:
        cutoff = time.time() - KEEP_SECONDS
        # A failure waits longer, for its owner to see it.
        _ops[:] = [o for o in _ops if o.state == PENDING
                   or (o.finished_at or 0) > (cutoff if o.state == DONE else cutoff - 3600)]
        _ops.append(op)
        _changes += 1
    _worker().submit(_execute, op)
    return op


def _worker() -> ThreadPoolExecutor:
    global _pool
    with _lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ais-saves")
        return _pool


def _execute(op: Op) -> None:
    global _changes
    try:
        result = op.run()
        error = result.error
        if not error and result.failed:
            error = "Some of it was refused."
    except Exception as exc:  # noqa: BLE001 - a failed save is reported, never lost
        error = f"{type(exc).__name__}: {exc}"
    with _lock:
        op.finished_at = time.time()
        op.error = error
        op.state = FAILED if error else DONE
        if error:
            _changes += 1
    if op.on_done is not None:
        op.on_done(op)


def apply(table: str, value: Any, read_at: float, *args) -> Any:
    """`value` (read at `read_at`) with every save it hasn't seen yet laid over it."""
    with _lock:
        waiting = [o for o in _ops if table in o.patches
                   and (o.state == PENDING or (o.state == DONE and (o.finished_at or 0) >= read_at))]
    for op in waiting:
        value = op.patches[table](value, *args)
    return value


def drain(timeout: float = 20.0) -> None:
    """Wait for queued saves, before a write that must come after them."""
    if _pool is None or threading.current_thread().name.startswith("ais-saves"):
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _lock:
            if not any(o.state == PENDING for o in _ops):
                return
        time.sleep(0.02)


def pending(session: str | None) -> int:
    with _lock:
        return sum(1 for o in _ops if o.state == PENDING and o.session == session)


def failures(session: str | None) -> list[Op]:
    with _lock:
        return [o for o in _ops if o.state == FAILED and o.session == session]


def dismiss(op_id: int) -> None:
    with _lock:
        _ops[:] = [o for o in _ops if o.id != op_id]


def retry(op_id: int) -> None:
    with _lock:
        op = next((o for o in _ops if o.id == op_id), None)
    if op is not None:
        dismiss(op_id)
        submit(op.label, op.run, op.patches, op.on_done)


def reset() -> None:
    """Forget everything (tests)."""
    drain()
    with _lock:
        _ops.clear()
        _resolved.clear()
