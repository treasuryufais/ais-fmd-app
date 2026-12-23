"""
Work a page did a moment ago, kept while the data has not changed.

Home draws ten charts and runs every alert each time it is opened, from tables that
are themselves remembered for five minutes. The answer is the same until a save
changes the data (the shared version counter moves), the day turns, or two minutes
pass, so it is kept that long. What is kept is handed to the template as it is and
must not be changed by whoever asks for it.
"""

from __future__ import annotations

import threading
import time
from datetime import date
from typing import Callable

import boot  # noqa: F401

from ais_fmd.data import repositories as repo  # noqa: E402

KEEP_SECONDS = 120.0
MOST = 48                # entries; a semester for each kind of viewer is a handful
_kept: dict[tuple, tuple[float, object]] = {}
_lock = threading.Lock()


def kept(key: tuple, make: Callable[[], object]):
    """`make()`, or what it answered for this key while the data, the day and the last KEEP_SECONDS are the same."""
    if KEEP_SECONDS <= 0:          # the tests swap the page's parts out between two visits, so they keep nothing
        return make()
    full = (repo.view_version(), date.today(), key)
    now = time.monotonic()
    with _lock:
        hit = _kept.get(full)
    if hit is not None and now - hit[0] < KEEP_SECONDS:
        return hit[1]
    made = make()
    with _lock:
        if len(_kept) >= MOST:
            _kept.clear()
        _kept[full] = (now, made)
    return made


def forget() -> None:
    with _lock:
        _kept.clear()
